//! Closed-world trait lowering pass (`trait_lowering`).
//!
//! Lowers every `MirType::TraitUnion`, `Rvalue::MakeTraitUnion`,
//! `Projection::TraitVariant`, and `Callee::TraitMethod` into concrete
//! monomorphic MIR constructs so `mir_verify(post_trait_lowering=true)` and
//! LLVM codegen see only standard structs, optionals, switches, and direct
//! calls:
//!
//! - Each `Trait` with implementors `[I_0, ..., I_{k-1}]` synthesizes a tagged
//!   struct `__TraitUnion_<Trait> { __tag: int, __v0: I_0?, ..., __v{k-1}: I_{k-1}? }`.
//!   Representing each variant slot as `Optional<I_i>` means existing struct
//!   drop, RC retain, `ExplicitCopy`, `SpTypeDesc`, and interior-mutability
//!   analysis automatically visit only the active variant without unsafe union
//!   casts or uninitialized slot reads.
//! - `MakeTraitUnion(val, T, I_j)` wraps `val` in `Some(val)` at field `j + 1`
//!   and `none` in all other variant slots, storing `__tag = j`.
//! - `Callee::TraitMethod` becomes a `Switch` on `__tag` projecting the active
//!   variant (`Field(j + 1)` -> `UnwrapOptional`) and directly calling `I_j`'s
//!   concrete method.

use std::collections::{HashMap, HashSet};

use sapphire_mir::{
    AggregateKind, BasicBlock, BlockId, Callee, ConstValue, FieldDef, FuncId, LocalDecl, Lvalue,
    MirFunction, MirGlobal, MirProgram, MirSpan, MirType, MirTypeDef, MirVerificationError,
    Operand, Projection, ReceiverKind, Rvalue, Statement, SwitchTarget, Terminator, TraitImplEntry,
    TraitMethodSig, TypeDefId, TypeDefKind, TypeId,
};

use crate::MirPass;

/// Lowering metadata synthesized for a single closed-world `Trait` definition.
struct LoweredTrait {
    trait_name: String,
    union_struct_def_id: TypeDefId,
    implementors: Vec<TypeDefId>,
    variant_inner_types: Vec<TypeId>,
    variant_opt_types: Vec<TypeId>,
    impl_methods: Vec<Vec<FuncId>>,
    method_sigs: Vec<TraitMethodSig>,
}

/// Whole-program trait lowering plan built before rewriting functions.
struct TraitLoweringPlan {
    int_type_id: TypeId,
    traits: HashMap<TypeDefId, LoweredTrait>,
    union_struct_defs: HashSet<TypeDefId>,
}

/// Extracted fields of a `Terminator::Call` targeting `Callee::TraitMethod`.
struct TraitCallSite {
    trait_def: TypeDefId,
    method_index: u32,
    args: Vec<Operand>,
    dest: Lvalue,
    next_block: BlockId,
    span: MirSpan,
}

/// Pass that eliminates `TraitUnion` and `Callee::TraitMethod` via closed-world
/// tagged structs and `Switch` dispatch tables.
#[derive(Debug, Default)]
pub struct TraitLoweringPass;

impl MirPass for TraitLoweringPass {
    fn name(&self) -> &'static str {
        "trait_lowering"
    }

    fn run(&self, program: &mut MirProgram) -> Result<(), MirVerificationError> {
        if !program_has_trait_constructs(program) {
            return Ok(());
        }

        let plan = build_lowering_plan(program)?;
        rewrite_type_table(program, &plan);
        let types = program.types.clone();
        let type_defs = program.type_defs.clone();
        let globals = program.globals.clone();
        for func in &mut program.functions {
            lower_function(func, &types, &type_defs, &globals, &plan)?;
        }
        Ok(())
    }
}

fn program_has_trait_constructs(program: &MirProgram) -> bool {
    if program
        .type_defs
        .iter()
        .any(|td| matches!(td.kind, TypeDefKind::Trait { .. }))
        || program
            .types
            .iter()
            .any(|t| matches!(t, MirType::TraitUnion { .. }))
    {
        return true;
    }
    program.functions.iter().any(|func| {
        func.blocks.iter().any(|bb| {
            matches!(
                bb.terminator,
                Terminator::Call {
                    callee: Callee::TraitMethod { .. },
                    ..
                }
            ) || bb.statements.iter().any(|stmt| {
                matches!(
                    stmt,
                    Statement::Assign {
                        rvalue: Rvalue::MakeTraitUnion { .. },
                        ..
                    }
                )
            })
        })
    })
}

fn intern_type(program: &mut MirProgram, target: MirType) -> TypeId {
    if let Some((idx, _)) = program
        .types
        .iter()
        .enumerate()
        .find(|(_, existing)| **existing == target)
    {
        return u32::try_from(idx).unwrap_or(0);
    }
    let next_id = u32::try_from(program.types.len()).unwrap_or(0);
    program.types.push(target);
    next_id
}

fn lookup_impl_methods(
    program: &MirProgram,
    impl_def_id: TypeDefId,
    trait_def_id: TypeDefId,
    expected_count: usize,
) -> Result<Vec<FuncId>, MirVerificationError> {
    let impl_def =
        program
            .type_defs
            .get(impl_def_id as usize)
            .ok_or_else(|| MirVerificationError {
                errors: vec![format!(
                    "trait_lowering: invalid implementor TypeDefId {impl_def_id}"
                )],
            })?;
    let traits: &[TraitImplEntry] = match &impl_def.kind {
        TypeDefKind::Struct { traits, .. } | TypeDefKind::Proto { traits, .. } => traits,
        other => {
            return Err(MirVerificationError {
                errors: vec![format!(
                    "trait_lowering: implementor '{}' has non-struct/proto kind {other:?}",
                    impl_def.name
                )],
            });
        }
    };
    let entry = traits
        .iter()
        .find(|entry| entry.trait_def == trait_def_id)
        .ok_or_else(|| MirVerificationError {
            errors: vec![format!(
                "trait_lowering: '{}' is missing TraitImplEntry for trait def {trait_def_id}",
                impl_def.name
            )],
        })?;
    if entry.methods.len() < expected_count {
        return Err(MirVerificationError {
            errors: vec![format!(
                "trait_lowering: '{}' provides {} methods for trait def {trait_def_id}, expected {expected_count}",
                impl_def.name,
                entry.methods.len()
            )],
        });
    }
    Ok(entry.methods.clone())
}

fn build_single_trait_plan(
    program: &mut MirProgram,
    int_type_id: TypeId,
    trait_def: TypeDefId,
    trait_name: String,
    method_sigs: Vec<TraitMethodSig>,
    implementors: Vec<TypeDefId>,
) -> Result<LoweredTrait, MirVerificationError> {
    let mut fields = vec![FieldDef {
        name: "__tag".to_string(),
        type_id: int_type_id,
        mutable: true,
    }];
    let mut variant_inner_types = Vec::with_capacity(implementors.len());
    let mut variant_opt_types = Vec::with_capacity(implementors.len());
    let mut impl_methods = Vec::with_capacity(implementors.len());

    for (variant_idx, &impl_def_id) in implementors.iter().enumerate() {
        let is_proto = matches!(
            program.type_defs.get(impl_def_id as usize).map(|d| &d.kind),
            Some(TypeDefKind::Proto { .. })
        );
        let inner_mir = if is_proto {
            MirType::Proto {
                def_id: impl_def_id,
            }
        } else {
            MirType::Struct {
                def_id: impl_def_id,
            }
        };
        let inner_tid = intern_type(program, inner_mir);
        let opt_tid = intern_type(program, MirType::Optional { inner: inner_tid });
        variant_inner_types.push(inner_tid);
        variant_opt_types.push(opt_tid);
        fields.push(FieldDef {
            name: format!("__v{variant_idx}"),
            type_id: opt_tid,
            mutable: true,
        });
        impl_methods.push(lookup_impl_methods(
            program,
            impl_def_id,
            trait_def,
            method_sigs.len(),
        )?);
    }

    let union_struct_def_id = u32::try_from(program.type_defs.len()).unwrap_or(0);
    program.type_defs.push(MirTypeDef {
        id: union_struct_def_id,
        name: format!("__TraitUnion_{trait_name}"),
        kind: TypeDefKind::Struct {
            fields,
            destructor: None,
            copy_hook: None,
            has_diamond_destructor: false,
            parent_destructors: Vec::new(),
            traits: Vec::new(),
        },
    });
    Ok(LoweredTrait {
        trait_name,
        union_struct_def_id,
        implementors,
        variant_inner_types,
        variant_opt_types,
        impl_methods,
        method_sigs,
    })
}

fn build_lowering_plan(
    program: &mut MirProgram,
) -> Result<TraitLoweringPlan, MirVerificationError> {
    let int_type_id = intern_type(program, MirType::Int);
    let raw_traits: Vec<(TypeDefId, String, Vec<TraitMethodSig>, Vec<TypeDefId>)> = program
        .type_defs
        .iter()
        .filter_map(|td| {
            let TypeDefKind::Trait {
                methods,
                implementors,
                ..
            } = &td.kind
            else {
                return None;
            };
            Some((
                td.id,
                td.name.clone(),
                methods.clone(),
                implementors.clone(),
            ))
        })
        .collect();

    let mut traits = HashMap::new();
    let mut union_struct_defs = HashSet::new();
    for (trait_def, trait_name, method_sigs, implementors) in raw_traits {
        let lowered = build_single_trait_plan(
            program,
            int_type_id,
            trait_def,
            trait_name,
            method_sigs,
            implementors,
        )?;
        union_struct_defs.insert(lowered.union_struct_def_id);
        traits.insert(trait_def, lowered);
    }

    Ok(TraitLoweringPlan {
        int_type_id,
        traits,
        union_struct_defs,
    })
}

fn rewrite_type_table(program: &mut MirProgram, plan: &TraitLoweringPlan) {
    for mir_type in &mut program.types {
        if let MirType::TraitUnion { def_id } = *mir_type {
            if let Some(lowered) = plan.traits.get(&def_id) {
                *mir_type = MirType::Struct {
                    def_id: lowered.union_struct_def_id,
                };
            }
        }
    }
}

fn rewrite_lvalue_projections(lvalue: &mut Lvalue) {
    if !lvalue
        .projections
        .iter()
        .any(|proj| matches!(proj, Projection::TraitVariant { .. }))
    {
        return;
    }
    let mut rewritten = Vec::with_capacity(lvalue.projections.len() + 1);
    for proj in lvalue.projections.drain(..) {
        match proj {
            Projection::TraitVariant { index } => {
                rewritten.push(Projection::Field { index: index + 1 });
                rewritten.push(Projection::UnwrapOptional);
            }
            other => rewritten.push(other),
        }
    }
    lvalue.projections = rewritten;
}

fn rewrite_operand_projections(operand: &mut Operand) {
    match operand {
        Operand::Copy { lvalue }
        | Operand::Move { lvalue }
        | Operand::Borrow { lvalue }
        | Operand::BorrowVar { lvalue } => rewrite_lvalue_projections(lvalue),
        Operand::Const { .. } => {}
    }
}

fn rewrite_rvalue_projections(rvalue: &mut Rvalue) {
    match rvalue {
        Rvalue::Use { operand }
        | Rvalue::UnaryOp { operand, .. }
        | Rvalue::Cast { operand, .. }
        | Rvalue::MakeClosure { env: operand, .. }
        | Rvalue::MakeDynamicTrait { value: operand, .. } => {
            rewrite_operand_projections(operand);
        }
        Rvalue::BinaryOp { lhs, rhs, .. } => {
            rewrite_operand_projections(lhs);
            rewrite_operand_projections(rhs);
        }
        Rvalue::Aggregate { fields, .. } => {
            for field_op in fields {
                rewrite_operand_projections(field_op);
            }
        }
        Rvalue::CloneProto {
            proto,
            arena,
            overrides,
        } => {
            rewrite_operand_projections(proto);
            if let Some(arena_lv) = arena {
                rewrite_lvalue_projections(arena_lv);
            }
            for ov in overrides {
                rewrite_operand_projections(&mut ov.value);
            }
        }
        Rvalue::ExplicitCopy { lvalue } | Rvalue::Tag { lvalue } => {
            rewrite_lvalue_projections(lvalue);
        }
        Rvalue::MakeTraitUnion { value, .. } => rewrite_operand_projections(value),
    }
}

struct ProgramTables<'a> {
    types: &'a [MirType],
    type_defs: &'a [MirTypeDef],
    globals: &'a [MirGlobal],
}

fn resolve_lvalue_type_id(
    lvalue: &Lvalue,
    locals: &[LocalDecl],
    tables: &ProgramTables<'_>,
) -> Option<TypeId> {
    let mut cur_tid = if let Some(global_id) = lvalue.global_id {
        tables.globals.get(global_id as usize)?.type_id
    } else {
        locals.get(lvalue.local as usize)?.type_id
    };
    for proj in &lvalue.projections {
        let mir_t = tables.types.get(cur_tid as usize)?;
        match (proj, mir_t) {
            (
                Projection::Deref,
                MirType::Borrow { inner, .. }
                | MirType::Ref { inner }
                | MirType::SharedRef { inner }
                | MirType::WeakRef { inner },
            )
            | (Projection::UnwrapOptional, MirType::Optional { inner })
            | (
                Projection::Index { .. },
                MirType::Array { elem: inner } | MirType::FixedArray { elem: inner, .. },
            ) => cur_tid = *inner,
            (
                Projection::Field { index },
                MirType::Struct { def_id } | MirType::Proto { def_id },
            ) => {
                let def = tables.type_defs.get(*def_id as usize)?;
                let (TypeDefKind::Struct { fields, .. } | TypeDefKind::Proto { fields, .. }) =
                    &def.kind
                else {
                    return None;
                };
                cur_tid = fields.get(*index as usize)?.type_id;
            }
            (Projection::Field { index }, MirType::MultiReturn { types }) => {
                cur_tid = *types.get(*index as usize)?;
            }
            _ => return None,
        }
    }
    Some(cur_tid)
}

fn is_lowered_trait_union_lvalue(
    lvalue: &Lvalue,
    locals: &[LocalDecl],
    tables: &ProgramTables<'_>,
    plan: &TraitLoweringPlan,
) -> bool {
    let Some(cur_tid) = resolve_lvalue_type_id(lvalue, locals, tables) else {
        return false;
    };
    matches!(
        tables.types.get(cur_tid as usize),
        Some(MirType::Struct { def_id }) if plan.union_struct_defs.contains(def_id)
    )
}

fn lower_make_trait_union(
    dest: Lvalue,
    value: Operand,
    trait_and_concrete: (TypeDefId, TypeDefId),
    span: MirSpan,
    locals: &mut Vec<LocalDecl>,
    plan: &TraitLoweringPlan,
    out_stmts: &mut Vec<Statement>,
) -> Result<(), MirVerificationError> {
    let (trait_def, concrete_def) = trait_and_concrete;
    let lowered = plan
        .traits
        .get(&trait_def)
        .ok_or_else(|| MirVerificationError {
            errors: vec![format!("trait_lowering: unknown trait def {trait_def}")],
        })?;
    let variant_idx = lowered
        .implementors
        .iter()
        .position(|&impl_id| impl_id == concrete_def)
        .ok_or_else(|| MirVerificationError {
            errors: vec![format!(
                "trait_lowering: concrete def {concrete_def} is not an implementor of '{}'",
                lowered.trait_name
            )],
        })?;

    let opt_tid = lowered.variant_opt_types[variant_idx];
    let inner_tid = lowered.variant_inner_types[variant_idx];
    let opt_local = u32::try_from(locals.len()).unwrap_or(0);
    locals.push(LocalDecl::temp(opt_local, opt_tid));

    // Materialize `Some(value)` in a temporary local before assembling the
    // tagged union struct so ownership/RC retain of `value` stays exact.
    out_stmts.push(Statement::Assign {
        lvalue: Lvalue::local(opt_local),
        rvalue: Rvalue::Aggregate {
            aggregate_kind: AggregateKind::Optional {
                inner_type: inner_tid,
            },
            fields: vec![value],
        },
        span: span.clone(),
    });

    let mut fields = Vec::with_capacity(lowered.implementors.len() + 1);
    let tag_val = i64::try_from(variant_idx).unwrap_or(0);
    fields.push(Operand::Const {
        value: ConstValue::Int { value: tag_val },
        type_id: plan.int_type_id,
    });
    for (idx, &slot_opt_tid) in lowered.variant_opt_types.iter().enumerate() {
        if idx == variant_idx {
            fields.push(Operand::Move {
                lvalue: Lvalue::local(opt_local),
            });
        } else {
            fields.push(Operand::Const {
                value: ConstValue::None,
                type_id: slot_opt_tid,
            });
        }
    }

    out_stmts.push(Statement::Assign {
        lvalue: dest,
        rvalue: Rvalue::Aggregate {
            aggregate_kind: AggregateKind::Struct {
                def_id: lowered.union_struct_def_id,
            },
            fields,
        },
        span,
    });
    Ok(())
}

fn lower_block_statements(
    block: &mut BasicBlock,
    func_locals: &mut Vec<LocalDecl>,
    orig_locals: &[LocalDecl],
    tables: &ProgramTables<'_>,
    plan: &TraitLoweringPlan,
) -> Result<(), MirVerificationError> {
    let old_stmts = std::mem::take(&mut block.statements);
    let mut new_stmts = Vec::with_capacity(old_stmts.len());

    for mut stmt in old_stmts {
        match stmt {
            Statement::Assign {
                mut lvalue,
                mut rvalue,
                span,
            } => {
                rewrite_lvalue_projections(&mut lvalue);
                rewrite_rvalue_projections(&mut rvalue);
                match rvalue {
                    Rvalue::MakeTraitUnion {
                        value,
                        trait_def,
                        concrete_def,
                    } => {
                        lower_make_trait_union(
                            lvalue,
                            value,
                            (trait_def, concrete_def),
                            span,
                            func_locals,
                            plan,
                            &mut new_stmts,
                        )?;
                    }
                    Rvalue::Tag {
                        lvalue: mut target_lv,
                    } if is_lowered_trait_union_lvalue(&target_lv, orig_locals, tables, plan) => {
                        target_lv.projections.push(Projection::Field { index: 0 });
                        new_stmts.push(Statement::Assign {
                            lvalue,
                            rvalue: Rvalue::Use {
                                operand: Operand::Copy { lvalue: target_lv },
                            },
                            span,
                        });
                    }
                    other => new_stmts.push(Statement::Assign {
                        lvalue,
                        rvalue: other,
                        span,
                    }),
                }
            }
            Statement::Drop { ref mut lvalue, .. } => {
                rewrite_lvalue_projections(lvalue);
                new_stmts.push(stmt);
            }
            Statement::ArenaRegister {
                ref mut arena,
                ref mut value,
                ..
            } => {
                rewrite_lvalue_projections(arena);
                rewrite_lvalue_projections(value);
                new_stmts.push(stmt);
            }
            other => new_stmts.push(other),
        }
    }

    block.statements = new_stmts;
    Ok(())
}

fn resolve_trait_receiver_lvalue(
    recv_op: &Operand,
    locals: &[LocalDecl],
    tables: &ProgramTables<'_>,
) -> Result<Lvalue, MirVerificationError> {
    match recv_op {
        Operand::Borrow { lvalue } | Operand::BorrowVar { lvalue } => Ok(lvalue.clone()),
        Operand::Copy { lvalue } | Operand::Move { lvalue } => {
            let mut resolved = lvalue.clone();
            let needs_deref = resolve_lvalue_type_id(lvalue, locals, tables).is_some_and(|tid| {
                matches!(
                    tables.types.get(tid as usize),
                    Some(MirType::Borrow { .. } | MirType::Ref { .. } | MirType::SharedRef { .. })
                )
            });
            if needs_deref {
                resolved.projections.push(Projection::Deref);
            }
            Ok(resolved)
        }
        Operand::Const { .. } => Err(MirVerificationError {
            errors: vec!["trait_lowering: TraitMethod receiver cannot be a constant".to_string()],
        }),
    }
}

#[allow(clippy::too_many_arguments)]
fn emit_trait_dispatch_arms(
    lowered: &LoweredTrait,
    call: &TraitCallSite,
    recv_base_lv: &Lvalue,
    rest_args: &[Operand],
    receiver_kind: ReceiverKind,
    is_mut: bool,
    extra_blocks: &mut Vec<BasicBlock>,
    next_block_id: &mut u32,
) -> Vec<SwitchTarget> {
    let mut targets = Vec::with_capacity(lowered.implementors.len());
    for (variant_idx, impl_methods) in lowered.impl_methods.iter().enumerate() {
        let concrete_func_id = impl_methods[call.method_index as usize];
        let arm_id = *next_block_id;
        *next_block_id += 1;

        let mut call_args = Vec::with_capacity(rest_args.len() + 1);
        if receiver_kind != ReceiverKind::Static {
            let mut variant_lv = recv_base_lv.clone();
            let field_idx = u32::try_from(variant_idx + 1).unwrap_or(1);
            variant_lv
                .projections
                .push(Projection::Field { index: field_idx });
            variant_lv.projections.push(Projection::UnwrapOptional);

            let self_arg = if is_mut {
                Operand::BorrowVar { lvalue: variant_lv }
            } else {
                Operand::Borrow { lvalue: variant_lv }
            };
            call_args.push(self_arg);
        }
        call_args.extend(rest_args.iter().cloned());

        extra_blocks.push(BasicBlock {
            id: arm_id,
            statements: Vec::new(),
            terminator: Terminator::Call {
                callee: Callee::Direct {
                    func_id: concrete_func_id,
                },
                args: call_args,
                dest: call.dest.clone(),
                next_block: call.next_block,
                span: call.span.clone(),
            },
        });
        targets.push(SwitchTarget {
            value: i64::try_from(variant_idx).unwrap_or(0),
            target: arm_id,
        });
    }
    targets
}

#[allow(clippy::too_many_arguments)]
fn lower_trait_call_terminator(
    block: &mut BasicBlock,
    call: &TraitCallSite,
    locals: &mut Vec<LocalDecl>,
    tables: &ProgramTables<'_>,
    extra_blocks: &mut Vec<BasicBlock>,
    next_block_id: &mut u32,
    plan: &TraitLoweringPlan,
) -> Result<(), MirVerificationError> {
    let lowered = plan
        .traits
        .get(&call.trait_def)
        .ok_or_else(|| MirVerificationError {
            errors: vec![format!(
                "trait_lowering: unknown trait def {}",
                call.trait_def
            )],
        })?;
    let sig = lowered
        .method_sigs
        .get(call.method_index as usize)
        .ok_or_else(|| MirVerificationError {
            errors: vec![format!(
                "trait_lowering: method_index {} out of bounds for '{}'",
                call.method_index, lowered.trait_name
            )],
        })?;
    let Some((recv_op, rest_args)) = call.args.split_first() else {
        return Err(MirVerificationError {
            errors: vec![format!(
                "trait_lowering: TraitMethod call on '{}' missing receiver argument",
                lowered.trait_name
            )],
        });
    };

    if lowered.implementors.is_empty() {
        block.terminator = Terminator::Panic {
            message: format!("trait '{}' has no implementors", lowered.trait_name),
            span: call.span.clone(),
        };
        return Ok(());
    }

    let recv_base_lv = resolve_trait_receiver_lvalue(recv_op, locals, tables)?;
    let is_mut =
        sig.receiver_kind == ReceiverKind::Mutable || matches!(recv_op, Operand::BorrowVar { .. });

    let tag_local = u32::try_from(locals.len()).unwrap_or(0);
    locals.push(LocalDecl::temp(tag_local, plan.int_type_id));
    let mut tag_lv = recv_base_lv.clone();
    tag_lv.projections.push(Projection::Field { index: 0 });
    block.statements.push(Statement::Assign {
        lvalue: Lvalue::local(tag_local),
        rvalue: Rvalue::Use {
            operand: Operand::Copy { lvalue: tag_lv },
        },
        span: call.span.clone(),
    });

    let targets = emit_trait_dispatch_arms(
        lowered,
        call,
        &recv_base_lv,
        rest_args,
        sig.receiver_kind,
        is_mut,
        extra_blocks,
        next_block_id,
    );

    let otherwise_id = *next_block_id;
    *next_block_id += 1;
    extra_blocks.push(BasicBlock {
        id: otherwise_id,
        statements: Vec::new(),
        terminator: Terminator::Panic {
            message: format!("invalid trait union tag for '{}'", lowered.trait_name),
            span: call.span.clone(),
        },
    });

    block.terminator = Terminator::Switch {
        value: Operand::Copy {
            lvalue: Lvalue::local(tag_local),
        },
        targets,
        otherwise: otherwise_id,
    };
    Ok(())
}

fn rewrite_terminator_projections(terminator: &mut Terminator) {
    match terminator {
        Terminator::Switch { value, .. } | Terminator::Yield { value, .. } => {
            rewrite_operand_projections(value);
        }
        Terminator::Call {
            callee, args, dest, ..
        } => {
            if let Callee::Indirect { operand } = callee {
                rewrite_operand_projections(operand);
            }
            for arg in args {
                rewrite_operand_projections(arg);
            }
            rewrite_lvalue_projections(dest);
        }
        Terminator::Goto { .. }
        | Terminator::Return
        | Terminator::Panic { .. }
        | Terminator::Unreachable => {}
    }
}

fn lower_function(
    func: &mut MirFunction,
    types: &[MirType],
    type_defs: &[MirTypeDef],
    globals: &[MirGlobal],
    plan: &TraitLoweringPlan,
) -> Result<(), MirVerificationError> {
    if func.blocks.is_empty() {
        return Ok(());
    }
    let orig_locals = func.locals.clone();
    let tables = ProgramTables {
        types,
        type_defs,
        globals,
    };
    let mut next_block_id = u32::try_from(func.blocks.len()).unwrap_or(0);
    let mut extra_blocks = Vec::new();

    for block in &mut func.blocks {
        lower_block_statements(block, &mut func.locals, &orig_locals, &tables, plan)?;
        rewrite_terminator_projections(&mut block.terminator);

        if matches!(
            block.terminator,
            Terminator::Call {
                callee: Callee::TraitMethod { .. },
                ..
            }
        ) {
            let old_term = std::mem::replace(&mut block.terminator, Terminator::Unreachable);
            let Terminator::Call {
                callee:
                    Callee::TraitMethod {
                        trait_def,
                        method_index,
                    },
                args,
                dest,
                next_block,
                span,
            } = old_term
            else {
                unreachable!();
            };
            let call_site = TraitCallSite {
                trait_def,
                method_index,
                args,
                dest,
                next_block,
                span,
            };
            lower_trait_call_terminator(
                block,
                &call_site,
                &mut func.locals,
                &tables,
                &mut extra_blocks,
                &mut next_block_id,
                plan,
            )?;
        }
    }

    func.blocks.extend(extra_blocks);
    Ok(())
}

#[cfg(test)]
#[path = "trait_lowering_test.rs"]
mod tests;
