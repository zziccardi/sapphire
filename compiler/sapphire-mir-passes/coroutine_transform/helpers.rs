//! Helper analyses and small synthesized coroutine methods (`__coro_is_done`,
//! `__coro_reset`, cycle checks, and parameter mutation/ownership inspection).

use std::collections::{HashMap, HashSet};

use sapphire_mir::{
    BasicBlock, BinOp, Callee, ConstValue, FuncId, FuncKind, LocalDecl, LocalId, Lvalue,
    MirFunction, MirProgram, MirSpan, MirType, MirVerificationError, Operand, Projection, Rvalue,
    Statement, Terminator, TypeDefKind, TypeId,
};

use super::body::{frame_field_lvalue, CoroutineFrameLayout};

/// Returns a zero constant operand for a `DirectScalar` (`int`/`float`/`bool`).
pub(super) const fn scalar_zero_const(mir_type: &MirType, type_id: TypeId) -> Operand {
    let value = match mir_type {
        MirType::Float => ConstValue::Float { value: 0.0 },
        MirType::Bool => ConstValue::Bool { value: false },
        _ => ConstValue::Int { value: 0 },
    };
    Operand::Const { value, type_id }
}

/// Usage flags collected for each coroutine parameter across the original body.
#[derive(Default, Clone, Copy)]
pub(super) struct ParamUsage {
    pub mutated: bool,
    pub moved: bool,
}

fn mark_operand_usage(
    op: &Operand,
    param_set: &HashSet<LocalId>,
    usage: &mut HashMap<LocalId, ParamUsage>,
) {
    match op {
        Operand::Move { lvalue }
            if lvalue.global_id.is_none()
                && lvalue.projections.is_empty()
                && param_set.contains(&lvalue.local) =>
        {
            usage.entry(lvalue.local).or_default().moved = true;
        }
        Operand::BorrowVar { lvalue }
            if lvalue.global_id.is_none() && param_set.contains(&lvalue.local) =>
        {
            usage.entry(lvalue.local).or_default().mutated = true;
        }
        _ => {}
    }
}

fn mark_rvalue_usage(
    rv: &Rvalue,
    param_set: &HashSet<LocalId>,
    usage: &mut HashMap<LocalId, ParamUsage>,
) {
    match rv {
        Rvalue::Use { operand }
        | Rvalue::UnaryOp { operand, .. }
        | Rvalue::Cast { operand, .. }
        | Rvalue::MakeClosure { env: operand, .. }
        | Rvalue::MakeTraitUnion { value: operand, .. }
        | Rvalue::MakeDynamicTrait { value: operand, .. } => {
            mark_operand_usage(operand, param_set, usage);
        }
        Rvalue::BinaryOp { lhs, rhs, .. } => {
            mark_operand_usage(lhs, param_set, usage);
            mark_operand_usage(rhs, param_set, usage);
        }
        Rvalue::Aggregate { fields, .. } => {
            for f in fields {
                mark_operand_usage(f, param_set, usage);
            }
        }
        Rvalue::CloneProto {
            proto, overrides, ..
        } => {
            mark_operand_usage(proto, param_set, usage);
            for ov in overrides {
                mark_operand_usage(&ov.value, param_set, usage);
            }
        }
        Rvalue::Tag { .. } | Rvalue::ExplicitCopy { .. } => {}
    }
}

/// Scans `orig_func` to determine which parameters are mutated or moved out.
pub(super) fn analyze_param_usage(orig_func: &MirFunction) -> HashMap<LocalId, ParamUsage> {
    let param_set: HashSet<LocalId> = orig_func.params.iter().copied().collect();
    let mut usage: HashMap<LocalId, ParamUsage> = HashMap::new();
    for block in &orig_func.blocks {
        for stmt in &block.statements {
            if let Statement::Assign { lvalue, rvalue, .. } = stmt {
                if lvalue.global_id.is_none() && param_set.contains(&lvalue.local) {
                    // Writing through `(*self).field` mutates the referent, not the borrow param itself.
                    if !matches!(lvalue.projections.first(), Some(Projection::Deref)) {
                        usage.entry(lvalue.local).or_default().mutated = true;
                    }
                }
                mark_rvalue_usage(rvalue, &param_set, &mut usage);
            }
        }
        match &block.terminator {
            Terminator::Call {
                callee, args, dest, ..
            } => {
                if let Callee::Indirect { operand } = callee {
                    mark_operand_usage(operand, &param_set, &mut usage);
                }
                for arg in args {
                    mark_operand_usage(arg, &param_set, &mut usage);
                }
                if dest.global_id.is_none()
                    && param_set.contains(&dest.local)
                    && !matches!(dest.projections.first(), Some(Projection::Deref))
                {
                    usage.entry(dest.local).or_default().mutated = true;
                }
            }
            Terminator::Switch { value, .. } | Terminator::Yield { value, .. } => {
                mark_operand_usage(value, &param_set, &mut usage);
            }
            _ => {}
        }
    }
    usage
}

/// Returns `true` if values of `type_id` have unique ownership (cannot be
/// safely duplicated by a shallow `Operand::Copy` without double-free).
pub(super) fn type_is_unique_ownership(program: &MirProgram, type_id: TypeId) -> bool {
    let mut visiting = HashSet::new();
    type_is_unique_inner(program, type_id, &mut visiting)
}

fn type_is_unique_inner(
    program: &MirProgram,
    type_id: TypeId,
    visiting: &mut HashSet<TypeId>,
) -> bool {
    if !visiting.insert(type_id) {
        return false;
    }
    let Some(mir_ty) = program.types.get(type_id as usize) else {
        return false;
    };
    match mir_ty {
        MirType::Ref { .. }
        | MirType::Arena
        | MirType::Coroutine { .. }
        | MirType::TraitUnion { .. }
        | MirType::DynamicTrait { .. } => true,
        MirType::Optional { inner } | MirType::FixedArray { elem: inner, .. } => {
            type_is_unique_inner(program, *inner, visiting)
        }
        MirType::Struct { def_id } => {
            let Some(def) = program.type_defs.get(*def_id as usize) else {
                return false;
            };
            let TypeDefKind::Struct {
                fields,
                destructor,
                parent_destructors,
                ..
            } = &def.kind
            else {
                return false;
            };
            destructor.is_some()
                || !parent_destructors.is_empty()
                || fields
                    .iter()
                    .any(|f| type_is_unique_inner(program, f.type_id, visiting))
        }
        _ => false,
    }
}

/// Returns `true` if `type_id` is or directly wraps a `MirType::Borrow`
/// (which cannot safely outlive a `__coro_step` stack frame).
pub(super) fn type_contains_borrow(program: &MirProgram, type_id: TypeId) -> bool {
    let mut visiting = HashSet::new();
    type_contains_borrow_inner(program, type_id, &mut visiting)
}

fn type_contains_borrow_inner(
    program: &MirProgram,
    type_id: TypeId,
    visiting: &mut HashSet<TypeId>,
) -> bool {
    if !visiting.insert(type_id) {
        return false;
    }
    match program.types.get(type_id as usize) {
        Some(MirType::Borrow { .. }) => true,
        Some(MirType::Optional { inner } | MirType::FixedArray { elem: inner, .. }) => {
            type_contains_borrow_inner(program, *inner, visiting)
        }
        Some(MirType::Struct { def_id }) => {
            let Some(def) = program.type_defs.get(*def_id as usize) else {
                return false;
            };
            let TypeDefKind::Struct { fields, .. } = &def.kind else {
                return false;
            };
            fields
                .iter()
                .any(|f| type_contains_borrow_inner(program, f.type_id, visiting))
        }
        _ => false,
    }
}

/// Verifies that no lowered `__CoroUnion_<Y>` transitively contains itself
/// by value through `__CoroState` fields (which would yield an infinite layout).
pub(super) fn verify_no_coroutine_layout_cycles(
    program: &MirProgram,
    yield_order: &[TypeId],
    group_coro_deps: &HashMap<TypeId, Vec<TypeId>>,
) -> Result<(), MirVerificationError> {
    let mut state: HashMap<TypeId, u8> = HashMap::new();
    for &y_tid in yield_order {
        if has_yield_cycle(y_tid, group_coro_deps, &mut state) {
            return Err(MirVerificationError {
                errors: vec![format!(
                    "coroutine_transform: recursive by-value Coroutine state cycle involving yield_type {y_tid} (box nested coroutines in Ref<...>)"
                )],
            });
        }
    }
    let _ = program;
    Ok(())
}

fn has_yield_cycle(
    node: TypeId,
    deps: &HashMap<TypeId, Vec<TypeId>>,
    state: &mut HashMap<TypeId, u8>,
) -> bool {
    match state.get(&node).copied() {
        Some(1) => return true,
        Some(2) => return false,
        _ => {}
    }
    state.insert(node, 1);
    if let Some(neighbors) = deps.get(&node) {
        for &next in neighbors {
            if has_yield_cycle(next, deps, state) {
                return true;
            }
        }
    }
    state.insert(node, 2);
    false
}

/// Collects all `MirType::Coroutine { yield_type, .. }` reachable by value
/// (inline) from `type_id`.
pub(super) fn collect_by_value_coro_yield_types(
    program: &MirProgram,
    type_id: TypeId,
    out: &mut Vec<TypeId>,
) {
    let mut visiting = HashSet::new();
    collect_coro_deps_inner(program, type_id, &mut visiting, out);
}

fn collect_coro_deps_inner(
    program: &MirProgram,
    type_id: TypeId,
    visiting: &mut HashSet<TypeId>,
    out: &mut Vec<TypeId>,
) {
    if !visiting.insert(type_id) {
        return;
    }
    match program.types.get(type_id as usize) {
        Some(MirType::Coroutine { yield_type, .. }) => out.push(*yield_type),
        Some(MirType::Optional { inner } | MirType::FixedArray { elem: inner, .. }) => {
            collect_coro_deps_inner(program, *inner, visiting, out);
        }
        Some(MirType::Struct { def_id }) => {
            if let Some(def) = program.type_defs.get(*def_id as usize) {
                if let TypeDefKind::Struct { fields, .. } = &def.kind {
                    let field_tids: Vec<TypeId> = fields.iter().map(|f| f.type_id).collect();
                    for ftid in field_tids {
                        collect_coro_deps_inner(program, ftid, visiting, out);
                    }
                }
            }
        }
        _ => {}
    }
}

/// Builds `__coro_is_done_<name>(self: borrow State) -> bool`.
pub(super) fn build_coro_is_done_fn(
    func_id: FuncId,
    orig_name: &str,
    layout: &CoroutineFrameLayout,
    span: MirSpan,
) -> MirFunction {
    MirFunction {
        id: func_id,
        name: format!("__coro_is_done_{orig_name}"),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: layout.bool_type_id,
        locals: vec![
            LocalDecl::temp(0, layout.bool_type_id),
            LocalDecl::named(1, "self", layout.state_borrow_imm_tid, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::BinaryOp {
                    op: BinOp::Eq,
                    lhs: Operand::Copy {
                        lvalue: frame_field_lvalue(0, &[]),
                    },
                    rhs: Operand::Const {
                        value: ConstValue::Int { value: -1 },
                        type_id: layout.int_type_id,
                    },
                },
                span: span.clone(),
            }],
            terminator: Terminator::Return,
        }],
        span,
    }
}

/// Builds `__coro_reset_<name>(self: borrow var State) -> void`.
pub(super) fn build_coro_reset_fn(
    func_id: FuncId,
    orig_name: &str,
    layout: &CoroutineFrameLayout,
    span: MirSpan,
) -> MirFunction {
    let mut stmts = Vec::new();
    for &(field_idx, opt_tid) in &layout.optional_slots {
        let slot_lv = frame_field_lvalue(field_idx, &[]);
        stmts.push(Statement::Drop {
            lvalue: slot_lv.clone(),
            flag: None,
            span: span.clone(),
        });
        stmts.push(Statement::Assign {
            lvalue: slot_lv,
            rvalue: Rvalue::Use {
                operand: Operand::Const {
                    value: ConstValue::None,
                    type_id: opt_tid,
                },
            },
            span: span.clone(),
        });
    }
    for (field_idx, zero_op) in &layout.direct_scalar_slots {
        stmts.push(Statement::Assign {
            lvalue: frame_field_lvalue(*field_idx, &[]),
            rvalue: Rvalue::Use {
                operand: zero_op.clone(),
            },
            span: span.clone(),
        });
    }
    for &(field_idx, _) in &layout.drop_flag_slots {
        stmts.push(Statement::Assign {
            lvalue: frame_field_lvalue(field_idx, &[]),
            rvalue: Rvalue::Use {
                operand: Operand::Const {
                    value: ConstValue::Bool { value: false },
                    type_id: layout.bool_type_id,
                },
            },
            span: span.clone(),
        });
    }
    stmts.push(Statement::Assign {
        lvalue: frame_field_lvalue(0, &[]),
        rvalue: Rvalue::Use {
            operand: Operand::Const {
                value: ConstValue::Int { value: 0 },
                type_id: layout.int_type_id,
            },
        },
        span: span.clone(),
    });
    MirFunction {
        id: func_id,
        name: format!("__coro_reset_{orig_name}"),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: layout.void_type_id,
        locals: vec![
            LocalDecl::temp(0, layout.void_type_id),
            LocalDecl::named(1, "self", layout.state_borrow_mut_tid, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: stmts,
            terminator: Terminator::Return,
        }],
        span,
    }
}
