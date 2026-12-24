//! Cross-yield backward liveness analysis for stackless coroutine lowering.
//!
//! Computes the exact set of non-parameter locals live across at least one
//! `Terminator::Yield` boundary, plus the subset of locals used as `Drop`
//! flags (`SetDropFlag` / `Drop.flag`), so `coroutine_transform` promotes only
//! cross-yield state into the flat `__CoroState` frame struct while keeping
//! intra-step RAII temporaries (such as `ScopedGuard` between yields) on the
//! stack of `__coro_step`.

use std::collections::{HashMap, HashSet};

use sapphire_mir::{
    BasicBlock, BlockId, Callee, LocalId, Lvalue, MirFunction, Operand, Projection, Rvalue,
    Statement, Terminator,
};

/// Result of analyzing a raw `FuncKind::Coroutine` CFG before state-machine
/// transformation.
pub(super) struct CoroutineLiveness {
    /// Non-`_0`, non-param locals live at the entry of at least one `Yield`
    /// resume target block.
    pub live_across_yield: HashSet<LocalId>,
    /// Locals referenced by `SetDropFlag` or `Drop.flag`.
    pub drop_flag_locals: HashSet<LocalId>,
}

/// Computes cross-yield live locals and drop-flag locals for `func`.
pub(super) fn analyze_coroutine_liveness(func: &MirFunction) -> CoroutineLiveness {
    let mut drop_flag_locals = HashSet::new();
    let mut use_sets: HashMap<BlockId, HashSet<LocalId>> = HashMap::new();
    let mut def_sets: HashMap<BlockId, HashSet<LocalId>> = HashMap::new();
    let mut succs: HashMap<BlockId, Vec<BlockId>> = HashMap::new();
    let mut yield_resumes: Vec<BlockId> = Vec::new();

    for block in &func.blocks {
        let mut uses = HashSet::new();
        let mut defs = HashSet::new();
        collect_block_use_def(block, &mut uses, &mut defs, &mut drop_flag_locals);
        if let Terminator::Yield { resume, .. } = block.terminator {
            yield_resumes.push(resume);
        }
        succs.insert(block.id, block_successors(&block.terminator));
        use_sets.insert(block.id, uses);
        def_sets.insert(block.id, defs);
    }

    let mut live_in: HashMap<BlockId, HashSet<LocalId>> = func
        .blocks
        .iter()
        .map(|bb| (bb.id, HashSet::new()))
        .collect();

    let mut changed = true;
    while changed {
        changed = false;
        for block in func.blocks.iter().rev() {
            let mut live_out = HashSet::new();
            if let Some(bb_succs) = succs.get(&block.id) {
                for succ in bb_succs {
                    if let Some(succ_in) = live_in.get(succ) {
                        live_out.extend(succ_in.iter().copied());
                    }
                }
            }
            let mut next_in = use_sets.get(&block.id).cloned().unwrap_or_default();
            let bb_defs = def_sets.get(&block.id);
            for local in live_out {
                if !bb_defs.is_some_and(|set| set.contains(&local)) {
                    next_in.insert(local);
                }
            }
            if live_in.get(&block.id) != Some(&next_in) {
                live_in.insert(block.id, next_in);
                changed = true;
            }
        }
    }

    let param_set: HashSet<LocalId> = func.params.iter().copied().collect();
    let mut live_across_yield = HashSet::new();
    for resume_bb in yield_resumes {
        if let Some(in_set) = live_in.get(&resume_bb) {
            for &local in in_set {
                if local != 0 && !param_set.contains(&local) {
                    live_across_yield.insert(local);
                }
            }
        }
    }

    CoroutineLiveness {
        live_across_yield,
        drop_flag_locals,
    }
}

fn block_successors(term: &Terminator) -> Vec<BlockId> {
    match term {
        Terminator::Goto { target } => vec![*target],
        Terminator::Switch {
            targets, otherwise, ..
        } => {
            let mut out: Vec<BlockId> = targets.iter().map(|t| t.target).collect();
            out.push(*otherwise);
            out
        }
        Terminator::Call { next_block, .. } => vec![*next_block],
        Terminator::Yield { resume, .. } => vec![*resume],
        Terminator::Return | Terminator::Panic { .. } | Terminator::Unreachable => Vec::new(),
    }
}

fn record_use(local: LocalId, uses: &mut HashSet<LocalId>, defs: &HashSet<LocalId>) {
    if !defs.contains(&local) {
        uses.insert(local);
    }
}

fn record_lvalue_read(lv: &Lvalue, uses: &mut HashSet<LocalId>, defs: &HashSet<LocalId>) {
    if lv.global_id.is_none() {
        record_use(lv.local, uses, defs);
    }
    for proj in &lv.projections {
        if let Projection::Index { local } = proj {
            record_use(*local, uses, defs);
        }
    }
}

fn record_lvalue_write(lv: &Lvalue, uses: &mut HashSet<LocalId>, defs: &mut HashSet<LocalId>) {
    for proj in &lv.projections {
        if let Projection::Index { local } = proj {
            record_use(*local, uses, defs);
        }
    }
    if lv.global_id.is_none() {
        if lv.projections.is_empty() {
            defs.insert(lv.local);
        } else {
            // Writing through a projection (field/index/deref) requires the base
            // local to already be live before this statement.
            record_use(lv.local, uses, defs);
        }
    }
}

fn record_operand(op: &Operand, uses: &mut HashSet<LocalId>, defs: &HashSet<LocalId>) {
    match op {
        Operand::Copy { lvalue }
        | Operand::Move { lvalue }
        | Operand::Borrow { lvalue }
        | Operand::BorrowVar { lvalue } => record_lvalue_read(lvalue, uses, defs),
        Operand::Const { .. } => {}
    }
}

fn record_rvalue(rv: &Rvalue, uses: &mut HashSet<LocalId>, defs: &HashSet<LocalId>) {
    match rv {
        Rvalue::Use { operand }
        | Rvalue::UnaryOp { operand, .. }
        | Rvalue::Cast { operand, .. }
        | Rvalue::MakeClosure { env: operand, .. }
        | Rvalue::MakeTraitUnion { value: operand, .. }
        | Rvalue::MakeDynamicTrait { value: operand, .. } => record_operand(operand, uses, defs),
        Rvalue::BinaryOp { lhs, rhs, .. } => {
            record_operand(lhs, uses, defs);
            record_operand(rhs, uses, defs);
        }
        Rvalue::Aggregate { fields, .. } => {
            for field in fields {
                record_operand(field, uses, defs);
            }
        }
        Rvalue::Tag { lvalue } | Rvalue::ExplicitCopy { lvalue } => {
            record_lvalue_read(lvalue, uses, defs);
        }
        Rvalue::CloneProto {
            proto,
            arena,
            overrides,
        } => {
            record_operand(proto, uses, defs);
            if let Some(arena_lv) = arena {
                record_lvalue_read(arena_lv, uses, defs);
            }
            for ov in overrides {
                record_operand(&ov.value, uses, defs);
            }
        }
    }
}

fn collect_block_use_def(
    block: &BasicBlock,
    uses: &mut HashSet<LocalId>,
    defs: &mut HashSet<LocalId>,
    drop_flags: &mut HashSet<LocalId>,
) {
    for stmt in &block.statements {
        match stmt {
            Statement::Assign { lvalue, rvalue, .. } => {
                record_rvalue(rvalue, uses, defs);
                record_lvalue_write(lvalue, uses, defs);
            }
            Statement::Drop { lvalue, flag, .. } => {
                record_lvalue_read(lvalue, uses, defs);
                if let Some(flag_id) = flag {
                    drop_flags.insert(*flag_id);
                    record_use(*flag_id, uses, defs);
                }
            }
            Statement::SetDropFlag { flag, .. } => {
                drop_flags.insert(*flag);
                defs.insert(*flag);
            }
            Statement::ArenaRegister { arena, value, .. } => {
                record_lvalue_read(arena, uses, defs);
                record_lvalue_read(value, uses, defs);
            }
            Statement::StartLocal { .. } | Statement::EndLocal { .. } | Statement::NoOp => {}
        }
    }
    match &block.terminator {
        Terminator::Switch { value, .. } | Terminator::Yield { value, .. } => {
            record_operand(value, uses, defs);
        }
        Terminator::Call {
            callee, args, dest, ..
        } => {
            if let Callee::Indirect { operand } = callee {
                record_operand(operand, uses, defs);
            }
            for arg in args {
                record_operand(arg, uses, defs);
            }
            record_lvalue_write(dest, uses, defs);
        }
        Terminator::Goto { .. }
        | Terminator::Return
        | Terminator::Panic { .. }
        | Terminator::Unreachable => {}
    }
}
