//! Rewrites `@intrinsic(Coroutine.{step,is_done,reset})` calls into closed-world
//! `Switch` dispatch on `__CoroUnion.__kind`.

use std::collections::HashMap;

use sapphire_mir::{
    BasicBlock, BlockId, Callee, FuncId, LocalDecl, Lvalue, MirFunction, MirGlobal, MirSpan,
    MirType, MirTypeDef, MirVerificationError, Operand, Projection, Rvalue, Statement,
    SwitchTarget, Terminator, TypeDefId, TypeDefKind, TypeId,
};

use super::{LoweredCoroutine, LoweredYieldGroup};

/// Read-only program tables needed while rewriting `Coroutine.*` call sites.
pub(super) struct DispatchLookup<'a> {
    pub types: &'a [MirType],
    pub type_defs: &'a [MirTypeDef],
    pub globals: &'a [MirGlobal],
    pub groups: &'a HashMap<TypeId, LoweredYieldGroup>,
    pub by_union_def: &'a HashMap<TypeDefId, TypeId>,
    pub int_tid: TypeId,
}

/// Extracted fields of a `Terminator::Call` targeting `Coroutine.*`.
struct CoroCallSite {
    method: CoroMethod,
    receiver: Operand,
    dest: Lvalue,
    next_block: BlockId,
    span: MirSpan,
}

#[derive(Clone, Copy)]
enum CoroMethod {
    Step,
    IsDone,
    Reset,
}

impl CoroMethod {
    fn from_intrinsic(name: &str) -> Option<Self> {
        match name {
            "Coroutine.step" => Some(Self::Step),
            "Coroutine.is_done" => Some(Self::IsDone),
            "Coroutine.reset" => Some(Self::Reset),
            _ => None,
        }
    }

    const fn is_mutable(self) -> bool {
        matches!(self, Self::Step | Self::Reset)
    }

    const fn select_func(self, variant: &LoweredCoroutine) -> FuncId {
        match self {
            Self::Step => variant.step_func_id,
            Self::IsDone => variant.is_done_func_id,
            Self::Reset => variant.reset_func_id,
        }
    }
}

/// Rewrites every `Coroutine.{step,is_done,reset}` call in `func` into a
/// `Switch` on `__kind` targeting the concrete `__coro_*` variant function.
pub(super) fn lower_coro_intrinsics(
    func: &mut MirFunction,
    lookup: &DispatchLookup<'_>,
) -> Result<(), MirVerificationError> {
    let mut extra_blocks: Vec<BasicBlock> = Vec::new();
    let mut next_block_id = u32::try_from(func.blocks.len()).unwrap_or(0);

    for block in &mut func.blocks {
        let Some(site) = extract_coro_call_site(&mut block.terminator)? else {
            continue;
        };
        let (recv_lvalue, needs_deref, union_def_id) =
            resolve_coro_receiver(&site.receiver, &func.locals, lookup)?;
        let yield_tid = lookup.by_union_def[&union_def_id];
        let group = &lookup.groups[&yield_tid];

        if group.variants.is_empty() {
            block.terminator = Terminator::Panic {
                message: "coro dispatch on uninhabited Coroutine".to_string(),
                span: site.span,
            };
            continue;
        }

        let kind_local = u32::try_from(func.locals.len()).unwrap_or(0);
        func.locals
            .push(LocalDecl::temp(kind_local, lookup.int_tid));
        block.statements.push(Statement::Assign {
            lvalue: Lvalue::local(kind_local),
            rvalue: Rvalue::Use {
                operand: Operand::Copy {
                    lvalue: project_union_field(&recv_lvalue, needs_deref, 0),
                },
            },
            span: site.span.clone(),
        });

        let (targets, panic_bb_id) = emit_coro_dispatch_arms(
            group,
            &site,
            &recv_lvalue,
            needs_deref,
            &mut next_block_id,
            &mut extra_blocks,
        );
        block.terminator = Terminator::Switch {
            value: Operand::Copy {
                lvalue: Lvalue::local(kind_local),
            },
            targets,
            otherwise: panic_bb_id,
        };
    }

    func.blocks.extend(extra_blocks);
    Ok(())
}

fn project_union_field(base: &Lvalue, needs_deref: bool, index: u32) -> Lvalue {
    let mut lv = base.clone();
    if needs_deref {
        lv.projections.push(Projection::Deref);
    }
    lv.projections.push(Projection::Field { index });
    lv
}

fn emit_coro_dispatch_arms(
    group: &LoweredYieldGroup,
    site: &CoroCallSite,
    recv_lvalue: &Lvalue,
    needs_deref: bool,
    next_block_id: &mut BlockId,
    extra_blocks: &mut Vec<BasicBlock>,
) -> (Vec<SwitchTarget>, BlockId) {
    let mut targets = Vec::with_capacity(group.variants.len());
    for (idx, variant) in group.variants.iter().enumerate() {
        let arm_bb_id = *next_block_id;
        *next_block_id += 1;
        targets.push(SwitchTarget {
            value: variant.kind_index,
            target: arm_bb_id,
        });
        let mut state_lv = project_union_field(
            recv_lvalue,
            needs_deref,
            u32::try_from(idx + 1).unwrap_or(1),
        );
        state_lv.projections.push(Projection::UnwrapOptional);
        let recv_arg = if site.method.is_mutable() {
            Operand::BorrowVar { lvalue: state_lv }
        } else {
            Operand::Borrow { lvalue: state_lv }
        };
        extra_blocks.push(BasicBlock {
            id: arm_bb_id,
            statements: Vec::new(),
            terminator: Terminator::Call {
                callee: Callee::Direct {
                    func_id: site.method.select_func(variant),
                },
                args: vec![recv_arg],
                dest: site.dest.clone(),
                next_block: site.next_block,
                span: site.span.clone(),
            },
        });
    }

    let panic_bb_id = *next_block_id;
    *next_block_id += 1;
    extra_blocks.push(BasicBlock {
        id: panic_bb_id,
        statements: Vec::new(),
        terminator: Terminator::Panic {
            message: "invalid coroutine kind tag".to_string(),
            span: site.span.clone(),
        },
    });
    (targets, panic_bb_id)
}

fn extract_coro_call_site(
    term: &mut Terminator,
) -> Result<Option<CoroCallSite>, MirVerificationError> {
    let method = match term {
        Terminator::Call {
            callee: Callee::Intrinsic { name },
            args,
            ..
        } => {
            let Some(m) = CoroMethod::from_intrinsic(name) else {
                return Ok(None);
            };
            if args.is_empty() {
                return Err(MirVerificationError {
                    errors: vec![format!(
                        "coroutine_transform: intrinsic '{name}' requires receiver argument"
                    )],
                });
            }
            m
        }
        _ => return Ok(None),
    };
    let old = std::mem::replace(term, Terminator::Unreachable);
    let Terminator::Call {
        mut args,
        dest,
        next_block,
        span,
        ..
    } = old
    else {
        return Ok(None);
    };
    let receiver = args.remove(0);
    Ok(Some(CoroCallSite {
        method,
        receiver,
        dest,
        next_block,
        span,
    }))
}

fn resolve_coro_receiver(
    receiver: &Operand,
    locals: &[LocalDecl],
    lookup: &DispatchLookup<'_>,
) -> Result<(Lvalue, bool, TypeDefId), MirVerificationError> {
    let lvalue = match receiver {
        Operand::Borrow { lvalue }
        | Operand::BorrowVar { lvalue }
        | Operand::Copy { lvalue }
        | Operand::Move { lvalue } => lvalue.clone(),
        Operand::Const { .. } => {
            return Err(MirVerificationError {
                errors: vec!["coroutine_transform: constant coroutine receiver".to_string()],
            });
        }
    };

    let mut cur_tid = if let Some(global_id) = lvalue.global_id {
        lookup
            .globals
            .get(global_id as usize)
            .map(|g| g.type_id)
            .ok_or_else(|| MirVerificationError {
                errors: vec![format!(
                    "coroutine_transform: invalid receiver global {global_id}"
                )],
            })?
    } else {
        locals
            .get(lvalue.local as usize)
            .map(|loc| loc.type_id)
            .ok_or_else(|| MirVerificationError {
                errors: vec![format!(
                    "coroutine_transform: invalid receiver local _{}",
                    lvalue.local
                )],
            })?
    };

    for proj in &lvalue.projections {
        cur_tid = step_projection_tid(cur_tid, proj, lookup)?;
    }

    let (union_def_id, needs_deref) = match lookup.types.get(cur_tid as usize) {
        Some(MirType::Struct { def_id }) if lookup.by_union_def.contains_key(def_id) => {
            (*def_id, false)
        }
        Some(MirType::Borrow { inner, .. }) => match lookup.types.get(*inner as usize) {
            Some(MirType::Struct { def_id }) if lookup.by_union_def.contains_key(def_id) => {
                (*def_id, true)
            }
            _ => {
                return Err(MirVerificationError {
                    errors: vec![format!(
                        "coroutine_transform: receiver inner type {inner} is not a lowered Coroutine union"
                    )],
                });
            }
        },
        _ => {
            return Err(MirVerificationError {
                errors: vec![format!(
                    "coroutine_transform: receiver type {cur_tid} is not a lowered Coroutine union"
                )],
            });
        }
    };
    Ok((lvalue, needs_deref, union_def_id))
}

fn step_projection_tid(
    cur_tid: TypeId,
    proj: &Projection,
    lookup: &DispatchLookup<'_>,
) -> Result<TypeId, MirVerificationError> {
    match (lookup.types.get(cur_tid as usize), proj) {
        (
            Some(
                MirType::Borrow { inner, .. }
                | MirType::Ref { inner }
                | MirType::SharedRef { inner },
            ),
            Projection::Deref,
        )
        | (Some(MirType::Optional { inner }), Projection::UnwrapOptional) => Ok(*inner),
        (
            Some(MirType::Array { elem } | MirType::FixedArray { elem, .. }),
            Projection::Index { .. },
        ) => Ok(*elem),
        (
            Some(MirType::Struct { def_id } | MirType::Proto { def_id }),
            Projection::Field { index },
        ) => {
            if let Some(def) = lookup.type_defs.get(*def_id as usize) {
                if let TypeDefKind::Struct { fields, .. } | TypeDefKind::Proto { fields, .. } =
                    &def.kind
                {
                    if let Some(field) = fields.get(*index as usize) {
                        return Ok(field.type_id);
                    }
                }
            }
            Err(MirVerificationError {
                errors: vec![format!(
                    "coroutine_transform: invalid field index {index} on def {def_id}"
                )],
            })
        }
        (Some(MirType::MultiReturn { types }), Projection::Field { index }) => types
            .get(*index as usize)
            .copied()
            .ok_or_else(|| MirVerificationError {
                errors: vec![format!(
                    "coroutine_transform: invalid MultiReturn field index {index}"
                )],
            }),
        _ => Err(MirVerificationError {
            errors: vec![format!(
                "coroutine_transform: unsupported projection {proj:?} on type {cur_tid}"
            )],
        }),
    }
}
