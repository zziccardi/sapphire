//! CFG-based RAII drop-elaboration MIR pass (`drop_elaboration`).
//!
//! Performs forward initialization dataflow analysis over every function's CFG
//! to insert deterministic LIFO `Statement::Drop` statements at `EndLocal`
//! boundaries and before overwriting live `needs_drop` lvalues. Stack drop
//! flags (`Statement::SetDropFlag`) are synthesized only for locals (or
//! `__init__` fields / `init_globals` globals) whose initialization state is
//! `Maybe` at a drop site (e.g., conditional moves or loop re-initialization).

mod helpers;

use std::collections::{HashMap, VecDeque};

use sapphire_mir::{
    BasicBlock, BlockId, LocalDecl, LocalId, Lvalue, MirFunction, MirProgram, MirSpan, MirType,
    MirVerificationError, Operand, Rvalue, Statement, Terminator, TypeId,
};

use crate::MirPass;

use self::helpers::{
    alloc_temp_local, call_may_alias_lvalue, collect_moved_rvalue, collect_moved_terminator,
    compute_predecessor_counts, compute_type_drop_table, find_bool_type_id,
    rvalue_may_alias_lvalue, shift_block_ids, terminator_successors, SlotLayout, TypeLookup,
};

/// Forward initialization state of one tracked `needs_drop` slot.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum InitState {
    /// Definitely uninitialized or already moved out on all reaching paths.
    Uninit,
    /// Definitely initialized on all reaching paths.
    Init,
    /// Initialized on some reaching paths and uninitialized on others.
    Maybe,
}

impl InitState {
    const fn join(self, other: Self) -> Self {
        match (self, other) {
            (Self::Uninit, Self::Uninit) => Self::Uninit,
            (Self::Init, Self::Init) => Self::Init,
            _ => Self::Maybe,
        }
    }
}

/// Statements to run on the `Call -> next_block` return edge (deferred
/// pre-overwrite drop + move from temporary + post-call drop-flag activation).
struct PostCallAction {
    caller_idx: usize,
    next_block: BlockId,
    stmts: Vec<Statement>,
    replacement_dest: Option<Lvalue>,
}

/// MIR pass that elaborates RAII drops and minimal stack drop flags.
#[derive(Debug, Default)]
pub struct DropElaborationPass;

impl MirPass for DropElaborationPass {
    fn name(&self) -> &'static str {
        "drop_elaboration"
    }

    fn run(&self, program: &mut MirProgram) -> Result<(), MirVerificationError> {
        let mut bool_type_id = find_bool_type_id(program);
        let type_needs_drop = compute_type_drop_table(program);
        let type_defs = program.type_defs.clone();
        let types = program.types.clone();
        let globals = program.globals.clone();
        let init_globals_id = program.init_globals;

        for func in &mut program.functions {
            if func.blocks.is_empty() {
                continue;
            }
            let ctx = TypeLookup {
                types: &types,
                type_defs: &type_defs,
                globals: &globals,
                type_needs_drop: &type_needs_drop,
            };
            let is_init_globals = init_globals_id == Some(func.id);
            elaborate_function(func, &ctx, is_init_globals, &mut bool_type_id);
        }

        if let Some(created_bool) = bool_type_id {
            if (created_bool as usize) >= program.types.len() {
                program.types.push(MirType::Bool);
            }
        }
        Ok(())
    }
}

/// Simulates one block's statements and terminator on `state`, recording which
/// tracked slots encounter `InitState::Maybe` at a drop point.
fn simulate_block(
    func: &MirFunction,
    block: &BasicBlock,
    slots: &SlotLayout,
    ctx: &TypeLookup<'_>,
    state: &mut [InitState],
    mut needs_flag: Option<&mut [bool]>,
) {
    let mut moved = Vec::new();
    for stmt in &block.statements {
        match stmt {
            Statement::StartLocal { local } => {
                if slots
                    .tracked_locals
                    .get(*local as usize)
                    .copied()
                    .unwrap_or(false)
                {
                    state[*local as usize] = InitState::Uninit;
                }
            }
            Statement::Assign { lvalue, rvalue, .. } => {
                moved.clear();
                collect_moved_rvalue(rvalue, func, slots, ctx, &mut moved);
                for &slot in &moved {
                    state[slot] = InitState::Uninit;
                }
                if let Some(slot) = slots.slot_for_lvalue(func, lvalue) {
                    if state[slot] == InitState::Maybe {
                        if let Some(flags) = needs_flag.as_deref_mut() {
                            flags[slot] = true;
                        }
                    }
                    state[slot] = InitState::Init;
                }
            }
            Statement::EndLocal { local } => {
                if slots
                    .tracked_locals
                    .get(*local as usize)
                    .copied()
                    .unwrap_or(false)
                {
                    let idx = *local as usize;
                    if state[idx] == InitState::Maybe {
                        if let Some(flags) = needs_flag.as_deref_mut() {
                            flags[idx] = true;
                        }
                    }
                    state[idx] = InitState::Uninit;
                }
            }
            Statement::Drop { .. }
            | Statement::SetDropFlag { .. }
            | Statement::ArenaRegister { .. }
            | Statement::NoOp => {}
        }
    }

    moved.clear();
    collect_moved_terminator(&block.terminator, func, slots, ctx, &mut moved);
    for &slot in &moved {
        state[slot] = InitState::Uninit;
    }
    if let Terminator::Call { dest, .. } = &block.terminator {
        if let Some(slot) = slots.slot_for_lvalue(func, dest) {
            if state[slot] == InitState::Maybe {
                if let Some(flags) = needs_flag {
                    flags[slot] = true;
                }
            }
            state[slot] = InitState::Init;
        }
    }
}

/// Runs forward worklist dataflow to compute entry `InitState` per block.
fn analyze_init_states(
    func: &MirFunction,
    slots: &SlotLayout,
    ctx: &TypeLookup<'_>,
) -> (Vec<InitState>, Vec<Option<Vec<InitState>>>, Vec<bool>) {
    let block_count = func.blocks.len();
    let mut block_in: Vec<Option<Vec<InitState>>> = vec![None; block_count];

    let mut entry_state = vec![InitState::Uninit; slots.total_slots];
    for &param_id in &func.params {
        if slots
            .tracked_locals
            .get(param_id as usize)
            .copied()
            .unwrap_or(false)
        {
            entry_state[param_id as usize] = InitState::Init;
        }
    }
    block_in[0] = Some(entry_state.clone());

    let mut queue = VecDeque::new();
    queue.push_back(0_usize);
    while let Some(block_idx) = queue.pop_front() {
        let Some(mut state) = block_in[block_idx].clone() else {
            continue;
        };
        simulate_block(func, &func.blocks[block_idx], slots, ctx, &mut state, None);
        for succ in terminator_successors(&func.blocks[block_idx].terminator) {
            let succ_idx = succ as usize;
            if succ_idx >= block_count {
                continue;
            }
            let changed = match &mut block_in[succ_idx] {
                None => {
                    block_in[succ_idx] = Some(state.clone());
                    true
                }
                Some(existing) => {
                    let mut updated = false;
                    for (slot, &incoming) in existing.iter_mut().zip(state.iter()) {
                        let joined = slot.join(incoming);
                        if joined != *slot {
                            *slot = joined;
                            updated = true;
                        }
                    }
                    updated
                }
            };
            if changed {
                queue.push_back(succ_idx);
            }
        }
    }

    let mut needs_flag = vec![false; slots.total_slots];
    for (block_idx, maybe_in) in block_in.iter().enumerate() {
        if let Some(mut state) = maybe_in.clone() {
            simulate_block(
                func,
                &func.blocks[block_idx],
                slots,
                ctx,
                &mut state,
                Some(&mut needs_flag),
            );
        }
    }
    (entry_state, block_in, needs_flag)
}

fn ensure_bool_type(bool_type_id: &mut Option<TypeId>, current_type_count: usize) -> TypeId {
    if let Some(existing) = *bool_type_id {
        return existing;
    }
    let next_id = u32::try_from(current_type_count).unwrap_or(0);
    *bool_type_id = Some(next_id);
    next_id
}

fn allocate_drop_flags(
    func: &mut MirFunction,
    needs_flag: &[bool],
    bool_type_id: &mut Option<TypeId>,
    current_type_count: usize,
) -> HashMap<usize, LocalId> {
    let mut flag_map = HashMap::new();
    for (slot_idx, &required) in needs_flag.iter().enumerate() {
        if !required {
            continue;
        }
        let bool_tid = ensure_bool_type(bool_type_id, current_type_count);
        let flag_id = u32::try_from(func.locals.len()).unwrap_or(0);
        let owner_span = func
            .locals
            .get(slot_idx)
            .map_or_else(|| func.span.clone(), |l| l.span.clone());
        func.locals.push(LocalDecl {
            id: flag_id,
            name: None,
            type_id: bool_tid,
            mutable: true,
            is_borrowed_local: false,
            needs_drop: false,
            span: owner_span,
        });
        flag_map.insert(slot_idx, flag_id);
    }
    flag_map
}

fn build_drop_for_state(
    lvalue: &Lvalue,
    slot: usize,
    state: InitState,
    flag_map: &HashMap<usize, LocalId>,
    span: MirSpan,
) -> Option<Statement> {
    match state {
        InitState::Init => Some(Statement::Drop {
            lvalue: lvalue.clone(),
            flag: None,
            span,
        }),
        InitState::Maybe => flag_map.get(&slot).map(|&flag| Statement::Drop {
            lvalue: lvalue.clone(),
            flag: Some(flag),
            span,
        }),
        InitState::Uninit => None,
    }
}

fn compute_pre_overwrite_drop(
    func: &MirFunction,
    lvalue: &Lvalue,
    span: &MirSpan,
    ctx: &TypeLookup<'_>,
    slots: &SlotLayout,
    flag_map: &HashMap<usize, LocalId>,
    state: &[InitState],
) -> Option<Statement> {
    if let Some(slot) = slots.slot_for_lvalue(func, lvalue) {
        return build_drop_for_state(lvalue, slot, state[slot], flag_map, span.clone());
    }
    if lvalue.global_id.is_none() && lvalue.projections.is_empty() {
        return None;
    }
    if ctx.resolve_lvalue_needs_drop(func, lvalue) {
        return Some(Statement::Drop {
            lvalue: lvalue.clone(),
            flag: None,
            span: span.clone(),
        });
    }
    None
}

fn build_entry_flag_inits(
    flag_map: &HashMap<usize, LocalId>,
    entry_state: &[InitState],
) -> Vec<Statement> {
    let mut sorted_flags: Vec<(usize, LocalId)> =
        flag_map.iter().map(|(&slot, &flag)| (slot, flag)).collect();
    sorted_flags.sort_unstable_by_key(|&(slot, _)| slot);
    sorted_flags
        .into_iter()
        .map(|(slot, flag)| Statement::SetDropFlag {
            flag,
            active: entry_state.get(slot).copied() == Some(InitState::Init),
        })
        .collect()
}

struct BlockRewriter<'a> {
    func: &'a MirFunction,
    ctx: &'a TypeLookup<'a>,
    slots: &'a SlotLayout,
    flag_map: &'a HashMap<usize, LocalId>,
    extra_locals: Vec<LocalDecl>,
}

impl BlockRewriter<'_> {
    fn rewrite_block(
        &mut self,
        block_idx: usize,
        state: &mut [InitState],
        prepend_stmts: Vec<Statement>,
    ) -> (Vec<Statement>, Option<PostCallAction>) {
        let block = &self.func.blocks[block_idx];
        let mut out = Vec::with_capacity(block.statements.len() + prepend_stmts.len() + 4);
        out.extend(prepend_stmts);

        let mut moved = Vec::new();
        for stmt in &block.statements {
            self.rewrite_statement(stmt, state, &mut moved, &mut out);
        }

        let post_action = self.rewrite_terminator_prefix(
            block_idx,
            &block.terminator,
            state,
            &mut moved,
            &mut out,
        );
        (out, post_action)
    }

    fn rewrite_statement(
        &mut self,
        stmt: &Statement,
        state: &mut [InitState],
        moved: &mut Vec<usize>,
        out: &mut Vec<Statement>,
    ) {
        match stmt {
            Statement::StartLocal { local } => {
                out.push(stmt.clone());
                if self
                    .slots
                    .tracked_locals
                    .get(*local as usize)
                    .copied()
                    .unwrap_or(false)
                {
                    let idx = *local as usize;
                    state[idx] = InitState::Uninit;
                    if let Some(&flag) = self.flag_map.get(&idx) {
                        out.push(Statement::SetDropFlag {
                            flag,
                            active: false,
                        });
                    }
                }
            }
            Statement::Assign {
                lvalue,
                rvalue,
                span,
            } => self.rewrite_assign(lvalue, rvalue, span, state, moved, out),
            Statement::EndLocal { local } => {
                if self
                    .slots
                    .tracked_locals
                    .get(*local as usize)
                    .copied()
                    .unwrap_or(false)
                {
                    let idx = *local as usize;
                    let span = self.func.locals[idx].span.clone();
                    if let Some(drop_stmt) = build_drop_for_state(
                        &Lvalue::local(*local),
                        idx,
                        state[idx],
                        self.flag_map,
                        span,
                    ) {
                        out.push(drop_stmt);
                    }
                    if let Some(&flag) = self.flag_map.get(&idx) {
                        out.push(Statement::SetDropFlag {
                            flag,
                            active: false,
                        });
                    }
                    state[idx] = InitState::Uninit;
                }
                out.push(stmt.clone());
            }
            _ => out.push(stmt.clone()),
        }
    }

    fn rewrite_assign(
        &mut self,
        lvalue: &Lvalue,
        rvalue: &Rvalue,
        span: &MirSpan,
        state: &mut [InitState],
        moved: &mut Vec<usize>,
        out: &mut Vec<Statement>,
    ) {
        moved.clear();
        collect_moved_rvalue(rvalue, self.func, self.slots, self.ctx, moved);
        for &src_slot in moved.iter() {
            state[src_slot] = InitState::Uninit;
        }
        let pre_drop = compute_pre_overwrite_drop(
            self.func,
            lvalue,
            span,
            self.ctx,
            self.slots,
            self.flag_map,
            state,
        );
        let needs_temp = pre_drop.is_some() && rvalue_may_alias_lvalue(rvalue, lvalue);

        if needs_temp {
            if let Some(dest_tid) = self.ctx.resolve_lvalue_type(self.func, lvalue) {
                let tmp = alloc_temp_local(
                    &mut self.extra_locals,
                    self.func.locals.len(),
                    dest_tid,
                    span.clone(),
                );
                // Materialize the RHS into a temporary before dropping the old
                // destination so self-copy / self-borrow never reads freed memory.
                out.push(Statement::Assign {
                    lvalue: Lvalue::local(tmp),
                    rvalue: rvalue.clone(),
                    span: span.clone(),
                });
                for &src_slot in moved.iter() {
                    if let Some(&flag) = self.flag_map.get(&src_slot) {
                        out.push(Statement::SetDropFlag {
                            flag,
                            active: false,
                        });
                    }
                }
                if let Some(drop_stmt) = pre_drop {
                    out.push(drop_stmt);
                }
                out.push(Statement::Assign {
                    lvalue: lvalue.clone(),
                    rvalue: Rvalue::Use {
                        operand: Operand::Move {
                            lvalue: Lvalue::local(tmp),
                        },
                    },
                    span: span.clone(),
                });
                self.mark_slot_initialized(lvalue, state, out);
                return;
            }
        }

        for &src_slot in moved.iter() {
            if let Some(&flag) = self.flag_map.get(&src_slot) {
                out.push(Statement::SetDropFlag {
                    flag,
                    active: false,
                });
            }
        }
        if let Some(drop_stmt) = pre_drop {
            out.push(drop_stmt);
        }
        out.push(Statement::Assign {
            lvalue: lvalue.clone(),
            rvalue: rvalue.clone(),
            span: span.clone(),
        });
        self.mark_slot_initialized(lvalue, state, out);
    }

    fn mark_slot_initialized(
        &self,
        lvalue: &Lvalue,
        state: &mut [InitState],
        out: &mut Vec<Statement>,
    ) {
        if let Some(slot) = self.slots.slot_for_lvalue(self.func, lvalue) {
            state[slot] = InitState::Init;
            if let Some(&flag) = self.flag_map.get(&slot) {
                out.push(Statement::SetDropFlag { flag, active: true });
            }
        }
    }

    fn rewrite_terminator_prefix(
        &mut self,
        caller_idx: usize,
        terminator: &Terminator,
        state: &mut [InitState],
        moved: &mut Vec<usize>,
        out: &mut Vec<Statement>,
    ) -> Option<PostCallAction> {
        moved.clear();
        collect_moved_terminator(terminator, self.func, self.slots, self.ctx, moved);
        for &src_slot in moved.iter() {
            state[src_slot] = InitState::Uninit;
            if let Some(&flag) = self.flag_map.get(&src_slot) {
                out.push(Statement::SetDropFlag {
                    flag,
                    active: false,
                });
            }
        }
        let Terminator::Call {
            callee,
            args,
            dest,
            next_block,
            span,
        } = terminator
        else {
            return None;
        };

        let pre_drop = compute_pre_overwrite_drop(
            self.func,
            dest,
            span,
            self.ctx,
            self.slots,
            self.flag_map,
            state,
        );
        let dest_slot = self.slots.slot_for_lvalue(self.func, dest);
        if let Some(slot) = dest_slot {
            state[slot] = InitState::Init;
        }
        let dest_flag = dest_slot.and_then(|slot| self.flag_map.get(&slot).copied());

        if let Some(drop_stmt) = pre_drop {
            if call_may_alias_lvalue(callee, args, dest) {
                if let Some(dest_tid) = self.ctx.resolve_lvalue_type(self.func, dest) {
                    let tmp = alloc_temp_local(
                        &mut self.extra_locals,
                        self.func.locals.len(),
                        dest_tid,
                        span.clone(),
                    );
                    let mut edge_stmts = vec![
                        drop_stmt,
                        Statement::Assign {
                            lvalue: dest.clone(),
                            rvalue: Rvalue::Use {
                                operand: Operand::Move {
                                    lvalue: Lvalue::local(tmp),
                                },
                            },
                            span: span.clone(),
                        },
                    ];
                    if let Some(flag) = dest_flag {
                        edge_stmts.push(Statement::SetDropFlag { flag, active: true });
                    }
                    return Some(PostCallAction {
                        caller_idx,
                        next_block: *next_block,
                        stmts: edge_stmts,
                        replacement_dest: Some(Lvalue::local(tmp)),
                    });
                }
            }
            out.push(drop_stmt);
        }

        dest_flag.map(|flag| PostCallAction {
            caller_idx,
            next_block: *next_block,
            stmts: vec![Statement::SetDropFlag { flag, active: true }],
            replacement_dest: None,
        })
    }
}

fn elaborate_function(
    func: &mut MirFunction,
    ctx: &TypeLookup<'_>,
    is_init_globals: bool,
    bool_type_id: &mut Option<TypeId>,
) {
    let slots = SlotLayout::build(func, ctx, is_init_globals);
    let (entry_state, block_in, needs_flag) = analyze_init_states(func, &slots, ctx);
    let flag_map = allocate_drop_flags(func, &needs_flag, bool_type_id, ctx.types.len());

    let bb0_has_back_edge = func
        .blocks
        .iter()
        .any(|b| terminator_successors(&b.terminator).contains(&0));
    let entry_flag_inits = build_entry_flag_inits(&flag_map, &entry_state);
    let needs_preheader = bb0_has_back_edge && !entry_flag_inits.is_empty();

    let mut post_actions: Vec<PostCallAction> = Vec::new();
    let mut new_statements: Vec<Option<Vec<Statement>>> = vec![None; func.blocks.len()];
    let extra_locals = {
        let mut rewriter = BlockRewriter {
            func,
            ctx,
            slots: &slots,
            flag_map: &flag_map,
            extra_locals: Vec::new(),
        };
        for (block_idx, maybe_in) in block_in.iter().enumerate() {
            let Some(mut state) = maybe_in.clone() else {
                continue;
            };
            let prepend = if block_idx == 0 && !needs_preheader {
                entry_flag_inits.clone()
            } else {
                Vec::new()
            };
            let (stmts, action) = rewriter.rewrite_block(block_idx, &mut state, prepend);
            new_statements[block_idx] = Some(stmts);
            if let Some(act) = action {
                post_actions.push(act);
            }
        }
        rewriter.extra_locals
    };

    func.locals.extend(extra_locals);
    for (block_idx, maybe_stmts) in new_statements.into_iter().enumerate() {
        if let Some(stmts) = maybe_stmts {
            func.blocks[block_idx].statements = stmts;
        }
    }

    apply_post_call_actions(func, post_actions);

    if needs_preheader {
        // When `bb0` is targeted by a back-edge, place one-time entry drop-flag
        // initialization in a dedicated pre-header so loops never clobber flags.
        shift_block_ids(&mut func.blocks, 1);
        func.blocks.insert(
            0,
            BasicBlock {
                id: 0,
                statements: entry_flag_inits,
                terminator: Terminator::Goto { target: 1 },
            },
        );
    }
}

fn apply_post_call_actions(func: &mut MirFunction, post_actions: Vec<PostCallAction>) {
    // Apply post-call edge actions (deferred drops, temp moves, and flag sets),
    // splitting the edge whenever `next_block` has multiple predecessors.
    let pred_counts = compute_predecessor_counts(&func.blocks);
    for action in post_actions {
        if let Some(new_dest) = action.replacement_dest {
            if let Terminator::Call { dest, .. } = &mut func.blocks[action.caller_idx].terminator {
                *dest = new_dest;
            }
        }
        let next_idx = action.next_block as usize;
        if pred_counts.get(next_idx).copied().unwrap_or(0) <= 1 {
            let existing = std::mem::take(&mut func.blocks[next_idx].statements);
            let mut merged = action.stmts;
            merged.extend(existing);
            func.blocks[next_idx].statements = merged;
        } else {
            let split_id = u32::try_from(func.blocks.len()).unwrap_or(0);
            func.blocks.push(BasicBlock {
                id: split_id,
                statements: action.stmts,
                terminator: Terminator::Goto {
                    target: action.next_block,
                },
            });
            if let Terminator::Call { next_block, .. } =
                &mut func.blocks[action.caller_idx].terminator
            {
                *next_block = split_id;
            }
        }
    }
}

#[cfg(test)]
#[path = "../drop_elaboration_test.rs"]
mod tests;
