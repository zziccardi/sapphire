//! CFG-based RAII drop-elaboration MIR pass (`drop_elaboration`).
//!
//! Performs forward initialization dataflow analysis over every function's CFG
//! to insert deterministic LIFO `Statement::Drop` statements at `EndLocal`
//! boundaries and before overwriting live `needs_drop` lvalues. Stack drop
//! flags (`Statement::SetDropFlag`) are synthesized only for locals whose
//! initialization state is `Maybe` at a drop site (e.g., conditional moves or
//! loop re-initialization).

use std::collections::{HashMap, HashSet, VecDeque};

use sapphire_mir::{
    BasicBlock, BlockId, Callee, LocalDecl, LocalId, Lvalue, MirFunction, MirProgram, MirSpan,
    MirType, MirVerificationError, Operand, Projection, Rvalue, Statement, Terminator, TypeDefKind,
    TypeId,
};

use crate::MirPass;

/// Forward initialization state of one tracked `needs_drop` local.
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
            elaborate_function(func, &ctx, &mut bool_type_id);
        }

        if let Some(created_bool) = bool_type_id {
            if (created_bool as usize) >= program.types.len() {
                program.types.push(MirType::Bool);
            }
        }
        Ok(())
    }
}

/// Read-only view of program type/global tables during per-function analysis.
struct TypeLookup<'a> {
    types: &'a [MirType],
    type_defs: &'a [sapphire_mir::MirTypeDef],
    globals: &'a [sapphire_mir::MirGlobal],
    type_needs_drop: &'a [bool],
}

impl TypeLookup<'_> {
    fn type_needs_drop(&self, type_id: TypeId) -> bool {
        self.type_needs_drop
            .get(type_id as usize)
            .copied()
            .unwrap_or(false)
    }

    /// Resolves the concrete `TypeId` targeted by an `Lvalue` and its projections.
    fn resolve_lvalue_type(&self, func: &MirFunction, lvalue: &Lvalue) -> Option<TypeId> {
        let mut current = if let Some(global_id) = lvalue.global_id {
            self.globals.get(global_id as usize)?.type_id
        } else {
            func.locals.get(lvalue.local as usize)?.type_id
        };
        for projection in &lvalue.projections {
            current = self.step_projection(current, projection)?;
        }
        Some(current)
    }

    fn step_projection(&self, current: TypeId, projection: &Projection) -> Option<TypeId> {
        let mir_type = self.types.get(current as usize)?;
        match (mir_type, projection) {
            (
                MirType::Borrow { inner, .. }
                | MirType::Ref { inner }
                | MirType::SharedRef { inner },
                Projection::Deref,
            )
            | (MirType::Optional { inner }, Projection::UnwrapOptional) => Some(*inner),
            (MirType::Struct { def_id }, Projection::Field { index }) => {
                let def = self.type_defs.get(*def_id as usize)?;
                if let TypeDefKind::Struct { fields, .. } = &def.kind {
                    fields.get(*index as usize).map(|field| field.type_id)
                } else {
                    None
                }
            }
            (MirType::MultiReturn { types }, Projection::Field { index }) => {
                types.get(*index as usize).copied()
            }
            (
                MirType::Array { elem } | MirType::FixedArray { elem, .. },
                Projection::Index { .. },
            ) => Some(*elem),
            _ => None,
        }
    }
}

fn find_bool_type_id(program: &MirProgram) -> Option<TypeId> {
    program
        .types
        .iter()
        .position(|mir_type| matches!(mir_type, MirType::Bool))
        .and_then(|idx| u32::try_from(idx).ok())
}

fn compute_type_drop_table(program: &MirProgram) -> Vec<bool> {
    let mut table = vec![false; program.types.len()];
    let mut visiting = HashSet::new();
    for (index, slot) in table.iter_mut().enumerate() {
        if let Ok(type_id) = u32::try_from(index) {
            visiting.clear();
            *slot = type_needs_drop_recursive(program, type_id, &mut visiting);
        }
    }
    table
}

fn type_needs_drop_recursive(
    program: &MirProgram,
    type_id: TypeId,
    visiting: &mut HashSet<TypeId>,
) -> bool {
    if !visiting.insert(type_id) {
        return false;
    }
    let Some(mir_type) = program.types.get(type_id as usize) else {
        return false;
    };
    match mir_type {
        MirType::Optional { inner } | MirType::FixedArray { elem: inner, .. } => {
            type_needs_drop_recursive(program, *inner, visiting)
        }
        MirType::Struct { def_id } => struct_def_needs_drop(program, *def_id, visiting),
        MirType::String
        | MirType::Array { .. }
        | MirType::Map { .. }
        | MirType::Function { .. }
        | MirType::Arena
        | MirType::Ref { .. }
        | MirType::SharedRef { .. }
        | MirType::WeakRef { .. }
        | MirType::TraitUnion { .. }
        | MirType::DynamicTrait { .. }
        | MirType::Coroutine { .. } => true,
        _ => false,
    }
}

fn struct_def_needs_drop(
    program: &MirProgram,
    def_id: u32,
    visiting: &mut HashSet<TypeId>,
) -> bool {
    let Some(type_def) = program.type_defs.get(def_id as usize) else {
        return false;
    };
    let TypeDefKind::Struct {
        fields,
        destructor,
        parent_destructors,
        ..
    } = &type_def.kind
    else {
        return false;
    };
    if destructor.is_some() || !parent_destructors.is_empty() {
        return true;
    }
    fields
        .iter()
        .any(|field| type_needs_drop_recursive(program, field.type_id, visiting))
}

/// Identifies tracked `needs_drop` locals in `func` (excluding `_0` return slot
/// and borrowed locals).
fn tracked_locals(func: &MirFunction, ctx: &TypeLookup<'_>) -> Vec<bool> {
    func.locals
        .iter()
        .map(|decl| {
            decl.id != 0
                && !decl.is_borrowed_local
                && (decl.needs_drop || ctx.type_needs_drop(decl.type_id))
        })
        .collect()
}

/// Visits every `Operand::Move` referencing a plain local in `operand`.
fn collect_moved_operand(operand: &Operand, tracked: &[bool], out: &mut Vec<LocalId>) {
    if let Operand::Move { lvalue } = operand {
        if lvalue.global_id.is_none()
            && lvalue.projections.is_empty()
            && tracked.get(lvalue.local as usize).copied().unwrap_or(false)
        {
            out.push(lvalue.local);
        }
    }
}

fn collect_moved_rvalue(rvalue: &Rvalue, tracked: &[bool], out: &mut Vec<LocalId>) {
    match rvalue {
        Rvalue::Use { operand }
        | Rvalue::UnaryOp { operand, .. }
        | Rvalue::Cast { operand, .. } => {
            collect_moved_operand(operand, tracked, out);
        }
        Rvalue::BinaryOp { lhs, rhs, .. } => {
            collect_moved_operand(lhs, tracked, out);
            collect_moved_operand(rhs, tracked, out);
        }
        Rvalue::Aggregate { fields, .. } => {
            for field_op in fields {
                collect_moved_operand(field_op, tracked, out);
            }
        }
        Rvalue::CloneProto {
            proto, overrides, ..
        } => {
            collect_moved_operand(proto, tracked, out);
            for item in overrides {
                collect_moved_operand(&item.value, tracked, out);
            }
        }
        Rvalue::MakeClosure { env, .. } => collect_moved_operand(env, tracked, out),
        Rvalue::MakeTraitUnion { value, .. } | Rvalue::MakeDynamicTrait { value, .. } => {
            collect_moved_operand(value, tracked, out);
        }
        Rvalue::Tag { .. } | Rvalue::ExplicitCopy { .. } => {}
    }
}

fn collect_moved_terminator(term: &Terminator, tracked: &[bool], out: &mut Vec<LocalId>) {
    match term {
        Terminator::Call { callee, args, .. } => {
            if let Callee::Indirect { operand } = callee {
                collect_moved_operand(operand, tracked, out);
            }
            for arg in args {
                collect_moved_operand(arg, tracked, out);
            }
        }
        Terminator::Switch { value, .. } | Terminator::Yield { value, .. } => {
            collect_moved_operand(value, tracked, out);
        }
        Terminator::Goto { .. }
        | Terminator::Return
        | Terminator::Panic { .. }
        | Terminator::Unreachable => {}
    }
}

fn terminator_successors(term: &Terminator) -> Vec<BlockId> {
    match term {
        Terminator::Goto { target } => vec![*target],
        Terminator::Switch {
            targets, otherwise, ..
        } => {
            let mut succs: Vec<BlockId> = targets.iter().map(|entry| entry.target).collect();
            succs.push(*otherwise);
            succs
        }
        Terminator::Call { next_block, .. }
        | Terminator::Yield {
            resume: next_block, ..
        } => {
            vec![*next_block]
        }
        Terminator::Return | Terminator::Panic { .. } | Terminator::Unreachable => Vec::new(),
    }
}

/// Simulates one block's statements and terminator on `state`, recording which
/// tracked locals encounter `InitState::Maybe` at a drop point.
fn simulate_block(
    block: &BasicBlock,
    tracked: &[bool],
    state: &mut [InitState],
    mut needs_flag: Option<&mut [bool]>,
) {
    let mut moved = Vec::new();
    for stmt in &block.statements {
        match stmt {
            Statement::StartLocal { local } => {
                if tracked.get(*local as usize).copied().unwrap_or(false) {
                    state[*local as usize] = InitState::Uninit;
                }
            }
            Statement::Assign { lvalue, rvalue, .. } => {
                moved.clear();
                collect_moved_rvalue(rvalue, tracked, &mut moved);
                for local in &moved {
                    state[*local as usize] = InitState::Uninit;
                }
                if lvalue.global_id.is_none()
                    && lvalue.projections.is_empty()
                    && tracked.get(lvalue.local as usize).copied().unwrap_or(false)
                {
                    let idx = lvalue.local as usize;
                    if state[idx] == InitState::Maybe {
                        if let Some(flags) = needs_flag.as_deref_mut() {
                            flags[idx] = true;
                        }
                    }
                    state[idx] = InitState::Init;
                }
            }
            Statement::EndLocal { local } => {
                if tracked.get(*local as usize).copied().unwrap_or(false) {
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
    collect_moved_terminator(&block.terminator, tracked, &mut moved);
    for local in &moved {
        state[*local as usize] = InitState::Uninit;
    }
    if let Terminator::Call { dest, .. } = &block.terminator {
        if dest.global_id.is_none()
            && dest.projections.is_empty()
            && tracked.get(dest.local as usize).copied().unwrap_or(false)
        {
            let idx = dest.local as usize;
            if state[idx] == InitState::Maybe {
                if let Some(flags) = needs_flag {
                    flags[idx] = true;
                }
            }
            state[idx] = InitState::Init;
        }
    }
}

/// Runs forward worklist dataflow to compute entry `InitState` per block.
fn analyze_init_states(
    func: &MirFunction,
    tracked: &[bool],
) -> (Vec<Option<Vec<InitState>>>, Vec<bool>) {
    let block_count = func.blocks.len();
    let local_count = func.locals.len();
    let mut block_in: Vec<Option<Vec<InitState>>> = vec![None; block_count];

    let mut entry_state = vec![InitState::Uninit; local_count];
    for &param_id in &func.params {
        if tracked.get(param_id as usize).copied().unwrap_or(false) {
            entry_state[param_id as usize] = InitState::Init;
        }
    }
    block_in[0] = Some(entry_state);

    let mut queue = VecDeque::new();
    queue.push_back(0_usize);
    while let Some(block_idx) = queue.pop_front() {
        let Some(mut state) = block_in[block_idx].clone() else {
            continue;
        };
        simulate_block(&func.blocks[block_idx], tracked, &mut state, None);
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

    let mut needs_flag = vec![false; local_count];
    for (block_idx, maybe_in) in block_in.iter().enumerate() {
        if let Some(mut state) = maybe_in.clone() {
            simulate_block(
                &func.blocks[block_idx],
                tracked,
                &mut state,
                Some(&mut needs_flag),
            );
        }
    }
    (block_in, needs_flag)
}

/// Checks whether `lvalue` is a direct field of `*self` (`(*_1).field`) inside
/// a struct `__init__` constructor, where the first write initializes zeroed
/// storage rather than overwriting a previously live RAII value.
fn is_init_self_field(func: &MirFunction, lvalue: &Lvalue) -> Option<u32> {
    if !func.name.ends_with(".__init__") || lvalue.global_id.is_some() || lvalue.local != 1 {
        return None;
    }
    match lvalue.projections.as_slice() {
        [Projection::Deref, Projection::Field { index }] => Some(*index),
        _ => None,
    }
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
) -> HashMap<LocalId, LocalId> {
    let mut flag_map = HashMap::new();
    for (local_idx, &required) in needs_flag.iter().enumerate() {
        if !required {
            continue;
        }
        let bool_tid = ensure_bool_type(bool_type_id, current_type_count);
        let flag_id = u32::try_from(func.locals.len()).unwrap_or(0);
        let owner_local = u32::try_from(local_idx).unwrap_or(0);
        let owner_span = func.locals[local_idx].span.clone();
        func.locals.push(LocalDecl {
            id: flag_id,
            name: None,
            type_id: bool_tid,
            mutable: true,
            is_borrowed_local: false,
            needs_drop: false,
            span: owner_span,
        });
        flag_map.insert(owner_local, flag_id);
    }
    flag_map
}

fn emit_drop_for_state(
    out: &mut Vec<Statement>,
    local: LocalId,
    state: InitState,
    flag_map: &HashMap<LocalId, LocalId>,
    span: MirSpan,
) {
    match state {
        InitState::Init => out.push(Statement::Drop {
            lvalue: Lvalue::local(local),
            flag: None,
            span,
        }),
        InitState::Maybe => {
            if let Some(&flag) = flag_map.get(&local) {
                out.push(Statement::Drop {
                    lvalue: Lvalue::local(local),
                    flag: Some(flag),
                    span,
                });
            }
        }
        InitState::Uninit => {}
    }
}

/// Rewrites one reachable block using its entry `InitState` and synthesized
/// drop flags, returning any `(target_block, flag_to_activate)` edge update
/// required after a `Call` terminator.
fn rewrite_block(
    func: &MirFunction,
    block_idx: usize,
    ctx: &TypeLookup<'_>,
    tracked: &[bool],
    flag_map: &HashMap<LocalId, LocalId>,
    state: &mut [InitState],
    init_written_fields: &mut HashSet<u32>,
) -> (Vec<Statement>, Option<(BlockId, LocalId)>) {
    let block = &func.blocks[block_idx];
    let mut out = Vec::with_capacity(block.statements.len() + 4);
    if block_idx == 0 {
        // Initialize every drop flag once at function entry so conditionally
        // skipped scopes never read an uninitialized boolean stack slot.
        let mut sorted_flags: Vec<(LocalId, LocalId)> = flag_map
            .iter()
            .map(|(&owner, &flag)| (owner, flag))
            .collect();
        sorted_flags.sort_unstable_by_key(|&(owner, _)| owner);
        for (owner, flag) in sorted_flags {
            let active = state.get(owner as usize).copied() == Some(InitState::Init);
            out.push(Statement::SetDropFlag { flag, active });
        }
    }

    let mut moved = Vec::new();
    for stmt in &block.statements {
        rewrite_statement(
            func,
            stmt,
            ctx,
            tracked,
            flag_map,
            state,
            init_written_fields,
            &mut moved,
            &mut out,
        );
    }

    let post_call_flag = rewrite_terminator_prefix(
        func,
        &block.terminator,
        ctx,
        tracked,
        flag_map,
        state,
        &mut moved,
        &mut out,
    );
    (out, post_call_flag)
}

#[allow(clippy::too_many_arguments)]
fn rewrite_statement(
    func: &MirFunction,
    stmt: &Statement,
    ctx: &TypeLookup<'_>,
    tracked: &[bool],
    flag_map: &HashMap<LocalId, LocalId>,
    state: &mut [InitState],
    init_written_fields: &mut HashSet<u32>,
    moved: &mut Vec<LocalId>,
    out: &mut Vec<Statement>,
) {
    match stmt {
        Statement::StartLocal { local } => {
            out.push(stmt.clone());
            if tracked.get(*local as usize).copied().unwrap_or(false) {
                state[*local as usize] = InitState::Uninit;
                if let Some(&flag) = flag_map.get(local) {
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
        } => {
            moved.clear();
            collect_moved_rvalue(rvalue, tracked, moved);
            for &src_local in moved.iter() {
                state[src_local as usize] = InitState::Uninit;
                if let Some(&flag) = flag_map.get(&src_local) {
                    out.push(Statement::SetDropFlag {
                        flag,
                        active: false,
                    });
                }
            }
            emit_pre_overwrite_drop(
                func,
                lvalue,
                span,
                ctx,
                tracked,
                flag_map,
                state,
                init_written_fields,
                out,
            );
            out.push(stmt.clone());
            if lvalue.global_id.is_none()
                && lvalue.projections.is_empty()
                && tracked.get(lvalue.local as usize).copied().unwrap_or(false)
            {
                state[lvalue.local as usize] = InitState::Init;
                if let Some(&flag) = flag_map.get(&lvalue.local) {
                    out.push(Statement::SetDropFlag { flag, active: true });
                }
            }
        }
        Statement::EndLocal { local } => {
            if tracked.get(*local as usize).copied().unwrap_or(false) {
                let span = func.locals[*local as usize].span.clone();
                emit_drop_for_state(out, *local, state[*local as usize], flag_map, span);
                if let Some(&flag) = flag_map.get(local) {
                    out.push(Statement::SetDropFlag {
                        flag,
                        active: false,
                    });
                }
                state[*local as usize] = InitState::Uninit;
            }
            out.push(stmt.clone());
        }
        _ => out.push(stmt.clone()),
    }
}

#[allow(clippy::too_many_arguments)]
fn emit_pre_overwrite_drop(
    func: &MirFunction,
    lvalue: &Lvalue,
    span: &MirSpan,
    ctx: &TypeLookup<'_>,
    tracked: &[bool],
    flag_map: &HashMap<LocalId, LocalId>,
    state: &[InitState],
    init_written_fields: &mut HashSet<u32>,
    out: &mut Vec<Statement>,
) {
    if lvalue.global_id.is_none() && lvalue.projections.is_empty() {
        if tracked.get(lvalue.local as usize).copied().unwrap_or(false) {
            emit_drop_for_state(
                out,
                lvalue.local,
                state[lvalue.local as usize],
                flag_map,
                span.clone(),
            );
        }
        return;
    }
    let Some(target_type) = ctx.resolve_lvalue_type(func, lvalue) else {
        return;
    };
    if !ctx.type_needs_drop(target_type) {
        return;
    }
    if let Some(field_idx) = is_init_self_field(func, lvalue) {
        // First assignment to `self.<field>` inside `__init__` populates fresh
        // zero-initialized storage and must not invoke a destructor on it.
        if init_written_fields.insert(field_idx) {
            return;
        }
    }
    out.push(Statement::Drop {
        lvalue: lvalue.clone(),
        flag: None,
        span: span.clone(),
    });
}

#[allow(clippy::too_many_arguments)]
fn rewrite_terminator_prefix(
    func: &MirFunction,
    terminator: &Terminator,
    ctx: &TypeLookup<'_>,
    tracked: &[bool],
    flag_map: &HashMap<LocalId, LocalId>,
    state: &mut [InitState],
    moved: &mut Vec<LocalId>,
    out: &mut Vec<Statement>,
) -> Option<(BlockId, LocalId)> {
    moved.clear();
    collect_moved_terminator(terminator, tracked, moved);
    for &src_local in moved.iter() {
        state[src_local as usize] = InitState::Uninit;
        if let Some(&flag) = flag_map.get(&src_local) {
            out.push(Statement::SetDropFlag {
                flag,
                active: false,
            });
        }
    }
    let Terminator::Call {
        dest,
        next_block,
        span,
        ..
    } = terminator
    else {
        return None;
    };
    if dest.global_id.is_none() && dest.projections.is_empty() {
        if tracked.get(dest.local as usize).copied().unwrap_or(false) {
            emit_drop_for_state(
                out,
                dest.local,
                state[dest.local as usize],
                flag_map,
                span.clone(),
            );
            state[dest.local as usize] = InitState::Init;
            return flag_map.get(&dest.local).map(|&flag| (*next_block, flag));
        }
    } else if let Some(target_type) = ctx.resolve_lvalue_type(func, dest) {
        if ctx.type_needs_drop(target_type) {
            out.push(Statement::Drop {
                lvalue: dest.clone(),
                flag: None,
                span: span.clone(),
            });
        }
    }
    None
}

fn elaborate_function(
    func: &mut MirFunction,
    ctx: &TypeLookup<'_>,
    bool_type_id: &mut Option<TypeId>,
) {
    let tracked = tracked_locals(func, ctx);
    let (block_in, needs_flag) = analyze_init_states(func, &tracked);
    let flag_map = allocate_drop_flags(func, &needs_flag, bool_type_id, ctx.types.len());

    let mut post_call_flags: Vec<(usize, BlockId, LocalId)> = Vec::new();
    let mut new_statements: Vec<Option<Vec<Statement>>> = vec![None; func.blocks.len()];
    let mut init_written_fields = HashSet::new();

    for (block_idx, maybe_in) in block_in.iter().enumerate() {
        let Some(mut state) = maybe_in.clone() else {
            continue;
        };
        let (stmts, post_flag) = rewrite_block(
            func,
            block_idx,
            ctx,
            &tracked,
            &flag_map,
            &mut state,
            &mut init_written_fields,
        );
        new_statements[block_idx] = Some(stmts);
        if let Some((next_bb, flag)) = post_flag {
            post_call_flags.push((block_idx, next_bb, flag));
        }
    }

    for (block_idx, maybe_stmts) in new_statements.into_iter().enumerate() {
        if let Some(stmts) = maybe_stmts {
            func.blocks[block_idx].statements = stmts;
        }
    }

    // Apply post-call `SetDropFlag(true)` on the unique `call -> next_block`
    // edge (splitting the edge if `next_block` has multiple predecessors).
    let pred_counts = compute_predecessor_counts(&func.blocks);
    for (caller_idx, next_bb, flag) in post_call_flags {
        let next_idx = next_bb as usize;
        if pred_counts.get(next_idx).copied().unwrap_or(0) <= 1 {
            func.blocks[next_idx]
                .statements
                .insert(0, Statement::SetDropFlag { flag, active: true });
        } else {
            let split_id = u32::try_from(func.blocks.len()).unwrap_or(0);
            func.blocks.push(BasicBlock {
                id: split_id,
                statements: vec![Statement::SetDropFlag { flag, active: true }],
                terminator: Terminator::Goto { target: next_bb },
            });
            if let Terminator::Call { next_block, .. } = &mut func.blocks[caller_idx].terminator {
                *next_block = split_id;
            }
        }
    }
}

fn compute_predecessor_counts(blocks: &[BasicBlock]) -> Vec<usize> {
    let mut counts = vec![0; blocks.len()];
    for block in blocks {
        for succ in terminator_successors(&block.terminator) {
            if let Some(slot) = counts.get_mut(succ as usize) {
                *slot += 1;
            }
        }
    }
    counts
}

#[cfg(test)]
#[path = "drop_elaboration_test.rs"]
mod tests;
