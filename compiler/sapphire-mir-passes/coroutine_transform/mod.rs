//! Stackless coroutine state-machine lowering pass (`coroutine_transform`).
//!
//! Lowers every `FuncKind::Coroutine` function, `MirType::Coroutine` type,
//! `Terminator::Yield`, and `@intrinsic(Coroutine.{step,is_done,reset})` call
//! into concrete stack-allocated state structs and direct switch dispatch:
//!
//! - Each `FuncKind::Coroutine` producer `F` synthesizes a flat state struct
//!   `__CoroState_<F> { __state: int, __p0..__pK, __l0.. }` containing its
//!   parameters (retained for `.reset()`) and only locals live across a `yield`.
//! - All producers sharing the same `yield_type` `Y` are grouped into a closed
//!   tagged union struct `__CoroUnion_<Y> { __kind: int, __c0: __CoroState_0?, ... }`.
//!   Storing each state variant in an `Optional` slot means existing struct
//!   drop, RC retain, and interior-mutability logic automatically cleans up only
//!   the active coroutine frame on drop/overwrite/reset with zero heap allocation.
//! - Each `FuncKind::Coroutine` is rewritten in place into its `__coro_init`
//!   constructor returning `__CoroUnion_<Y>` (`FuncKind::Normal`).
//! - `@intrinsic(Coroutine.{step,is_done,reset})` calls lower into a `Switch`
//!   on `__kind` dispatching directly to `__coro_{step,is_done,reset}_<F>`.

mod body;
mod dispatch;
mod helpers;
mod liveness;

use std::collections::HashMap;

use sapphire_mir::{
    AggregateKind, BasicBlock, ConstValue, FieldDef, FuncId, FuncKind, LocalDecl, LocalId, Lvalue,
    MirFunction, MirProgram, MirType, MirTypeDef, MirVerificationError, Operand, Rvalue, Statement,
    Terminator, TypeDefId, TypeDefKind, TypeId,
};

use crate::util::intern_type;
use crate::MirPass;

use self::body::{build_coro_step_fn, CoroutineFrameLayout, LocalStorage};
use self::dispatch::{lower_coro_intrinsics, DispatchLookup};
use self::helpers::{
    analyze_param_usage, build_coro_is_done_fn, build_coro_reset_fn,
    collect_by_value_coro_yield_types, scalar_zero_const, type_contains_borrow,
    type_is_unique_ownership, verify_no_coroutine_layout_cycles,
};
use self::liveness::analyze_coroutine_liveness;

/// Initial value emitted in `__coro_init` for one non-param `__CoroState` field,
/// stored in exact struct field order so aggregate construction stays aligned.
#[derive(Clone, Copy)]
enum InitSlotKind {
    ScalarZero(TypeId),
    OptionalNone(TypeId),
    BoolFalse,
}

/// Lowered metadata for one `FuncKind::Coroutine` producer.
pub(super) struct LoweredCoroutine {
    pub func_id: FuncId,
    pub kind_index: i64,
    pub state_def_id: TypeDefId,
    pub state_type_id: TypeId,
    pub state_opt_tid: TypeId,
    pub step_func_id: FuncId,
    pub is_done_func_id: FuncId,
    pub reset_func_id: FuncId,
    param_opt_wrappers: Vec<Option<(TypeId, TypeId)>>,
    init_slots: Vec<InitSlotKind>,
}

/// Lowered closed-world union grouping all producers of a given `yield_type`.
pub(super) struct LoweredYieldGroup {
    pub union_def_id: TypeDefId,
    pub variants: Vec<LoweredCoroutine>,
}

/// Common primitive `TypeId`s shared across coroutine synthesis helpers.
#[derive(Clone, Copy)]
struct PrimitiveTypes {
    int: TypeId,
    bool: TypeId,
    void: TypeId,
}

/// Resolved yield-group signature passed into per-coroutine synthesis helpers.
#[derive(Clone, Copy)]
struct YieldSpec {
    yield_type: TypeId,
    yield_is_void: bool,
    step_return_type: TypeId,
}

/// Borrowed `self` `TypeId`s for a synthesized `__CoroState` struct.
#[derive(Clone, Copy)]
struct StateBorrows {
    mut_tid: TypeId,
    imm_tid: TypeId,
}

/// Mutable lowering state threaded through coroutine frame/method synthesis.
struct CoroutineLowerCtx<'a> {
    program: &'a mut MirProgram,
    prims: PrimitiveTypes,
    next_func_id: &'a mut FuncId,
    synth_functions: &'a mut Vec<MirFunction>,
}

type CoroutineCollection = (Vec<TypeId>, HashMap<TypeId, Vec<FuncId>>);

/// MIR pass transforming `FuncKind::Coroutine` bodies into stackless state machines.
#[derive(Debug, Default)]
pub struct CoroutineTransformPass;

impl MirPass for CoroutineTransformPass {
    fn name(&self) -> &'static str {
        "coroutine_transform"
    }

    fn run(&self, program: &mut MirProgram) -> Result<(), MirVerificationError> {
        let has_coros = program
            .functions
            .iter()
            .any(|func| matches!(func.kind, FuncKind::Coroutine { .. }))
            || program
                .types
                .iter()
                .any(|ty| matches!(ty, MirType::Coroutine { .. }));
        if !has_coros {
            return Ok(());
        }

        let prims = PrimitiveTypes {
            int: intern_type(program, MirType::Int),
            bool: intern_type(program, MirType::Bool),
            void: intern_type(program, MirType::Void),
        };
        let (yield_order, producers_by_yield) = collect_coroutines(program)?;

        let mut groups: HashMap<TypeId, LoweredYieldGroup> = HashMap::new();
        let mut by_union_def: HashMap<TypeDefId, TypeId> = HashMap::new();
        let mut group_coro_deps: HashMap<TypeId, Vec<TypeId>> = HashMap::new();
        let mut synth_functions: Vec<MirFunction> = Vec::new();
        let mut next_func_id = u32::try_from(program.functions.len()).unwrap_or(0);

        for &yield_type in &yield_order {
            let producers = producers_by_yield
                .get(&yield_type)
                .cloned()
                .unwrap_or_default();
            let mut deps = Vec::new();
            let mut lower_ctx = CoroutineLowerCtx {
                program,
                prims,
                next_func_id: &mut next_func_id,
                synth_functions: &mut synth_functions,
            };
            let group = build_yield_group(&mut lower_ctx, yield_type, &producers, &mut deps)?;
            group_coro_deps.insert(yield_type, deps);
            by_union_def.insert(group.union_def_id, yield_type);
            groups.insert(yield_type, group);
        }

        verify_no_coroutine_layout_cycles(program, &yield_order, &group_coro_deps)?;

        rewrite_coroutine_types(program, &groups);
        rewrite_init_functions(program, &groups, prims);
        program.functions.extend(synth_functions);

        let lookup = DispatchLookup {
            types: &program.types,
            type_defs: &program.type_defs,
            globals: &program.globals,
            groups: &groups,
            by_union_def: &by_union_def,
            int_tid: prims.int,
        };
        for func in &mut program.functions {
            lower_coro_intrinsics(func, &lookup)?;
        }
        Ok(())
    }
}

fn collect_coroutines(program: &MirProgram) -> Result<CoroutineCollection, MirVerificationError> {
    let mut yield_order: Vec<TypeId> = Vec::new();
    let mut producers: HashMap<TypeId, Vec<FuncId>> = HashMap::new();

    for mir_type in &program.types {
        if let MirType::Coroutine { yield_type, .. } = mir_type {
            if !producers.contains_key(yield_type) {
                yield_order.push(*yield_type);
                producers.insert(*yield_type, Vec::new());
            }
        }
    }

    for func in &program.functions {
        if let FuncKind::Coroutine { yield_type, .. } = func.kind {
            if !matches!(
                program.types.get(func.return_type as usize),
                Some(MirType::Coroutine { yield_type: ret_y, .. }) if *ret_y == yield_type
            ) {
                return Err(MirVerificationError {
                    errors: vec![format!(
                        "coroutine_transform: function '{}' return type does not match yield_type {yield_type}",
                        func.name
                    )],
                });
            }
            if !producers.contains_key(&yield_type) {
                yield_order.push(yield_type);
            }
            producers.entry(yield_type).or_default().push(func.id);
        }
    }
    Ok((yield_order, producers))
}

fn build_yield_group(
    ctx: &mut CoroutineLowerCtx<'_>,
    yield_type: TypeId,
    producer_ids: &[FuncId],
    coro_deps: &mut Vec<TypeId>,
) -> Result<LoweredYieldGroup, MirVerificationError> {
    let yield_is_void = matches!(
        ctx.program.types.get(yield_type as usize),
        Some(MirType::Void)
    );
    let step_return_type = if yield_is_void {
        ctx.prims.void
    } else {
        intern_type(ctx.program, MirType::Optional { inner: yield_type })
    };
    let yield_spec = YieldSpec {
        yield_type,
        yield_is_void,
        step_return_type,
    };

    let mut variants = Vec::with_capacity(producer_ids.len());
    for (idx, &func_id) in producer_ids.iter().enumerate() {
        let orig_func = ctx
            .program
            .functions
            .get(func_id as usize)
            .cloned()
            .ok_or_else(|| MirVerificationError {
                errors: vec![format!("coroutine_transform: invalid FuncId {func_id}")],
            })?;
        let variant = lower_single_coroutine(
            ctx,
            &orig_func,
            i64::try_from(idx).unwrap_or(0),
            yield_spec,
            coro_deps,
        )?;
        variants.push(variant);
    }

    let union_def_id = u32::try_from(ctx.program.type_defs.len()).unwrap_or(0);
    let mut union_fields = Vec::with_capacity(variants.len() + 1);
    union_fields.push(FieldDef {
        name: "__kind".to_string(),
        type_id: ctx.prims.int,
        mutable: true,
    });
    for (idx, variant) in variants.iter().enumerate() {
        union_fields.push(FieldDef {
            name: format!("__c{idx}"),
            type_id: variant.state_opt_tid,
            mutable: true,
        });
    }
    ctx.program.type_defs.push(MirTypeDef {
        id: union_def_id,
        name: format!("__CoroUnion_{yield_type}"),
        kind: TypeDefKind::Struct {
            fields: union_fields,
            destructor: None,
            copy_hook: None,
            parent_destructors: Vec::new(),
            has_diamond_destructor: false,
            traits: Vec::new(),
        },
    });

    Ok(LoweredYieldGroup {
        union_def_id,
        variants,
    })
}

fn intern_state_types(
    program: &mut MirProgram,
    state_def_id: TypeDefId,
) -> (TypeId, TypeId, StateBorrows) {
    let state_type_id = intern_type(
        program,
        MirType::Struct {
            def_id: state_def_id,
        },
    );
    let state_opt_tid = intern_type(
        program,
        MirType::Optional {
            inner: state_type_id,
        },
    );
    let mut_tid = intern_type(
        program,
        MirType::Borrow {
            inner: state_type_id,
            mutable: true,
        },
    );
    let imm_tid = intern_type(
        program,
        MirType::Borrow {
            inner: state_type_id,
            mutable: false,
        },
    );
    (
        state_type_id,
        state_opt_tid,
        StateBorrows { mut_tid, imm_tid },
    )
}

fn lower_single_coroutine(
    ctx: &mut CoroutineLowerCtx<'_>,
    orig_func: &MirFunction,
    kind_index: i64,
    yield_spec: YieldSpec,
    coro_deps: &mut Vec<TypeId>,
) -> Result<LoweredCoroutine, MirVerificationError> {
    let liveness = analyze_coroutine_liveness(orig_func);
    let state_def_id = u32::try_from(ctx.program.type_defs.len()).unwrap_or(0);
    let (state_type_id, state_opt_tid, state_borrows) =
        intern_state_types(ctx.program, state_def_id);

    let (state_fields, layout, initial_locals, param_opt_wrappers, init_slots) =
        build_frame_layout(
            ctx.program,
            orig_func,
            &liveness,
            yield_spec,
            ctx.prims,
            state_borrows,
        )?;

    for field in &state_fields {
        collect_by_value_coro_yield_types(ctx.program, field.type_id, coro_deps);
    }

    ctx.program.type_defs.push(MirTypeDef {
        id: state_def_id,
        name: format!("__CoroState_{}", orig_func.name),
        kind: TypeDefKind::Struct {
            fields: state_fields,
            destructor: None,
            copy_hook: None,
            parent_destructors: Vec::new(),
            has_diamond_destructor: false,
            traits: Vec::new(),
        },
    });

    let step_func_id = *ctx.next_func_id;
    let is_done_func_id = step_func_id + 1;
    let reset_func_id = step_func_id + 2;
    *ctx.next_func_id += 3;

    ctx.synth_functions.push(build_coro_step_fn(
        step_func_id,
        orig_func,
        &layout,
        initial_locals,
    ));
    ctx.synth_functions.push(build_coro_is_done_fn(
        is_done_func_id,
        &orig_func.name,
        &layout,
        orig_func.span.clone(),
    ));
    ctx.synth_functions.push(build_coro_reset_fn(
        reset_func_id,
        &orig_func.name,
        &layout,
        orig_func.span.clone(),
    ));

    Ok(LoweredCoroutine {
        func_id: orig_func.id,
        kind_index,
        state_def_id,
        state_type_id,
        state_opt_tid,
        step_func_id,
        is_done_func_id,
        reset_func_id,
        param_opt_wrappers,
        init_slots,
    })
}

struct FrameBuilder {
    fields: Vec<FieldDef>,
    storage: HashMap<LocalId, LocalStorage>,
    param_opt_wrappers: Vec<Option<(TypeId, TypeId)>>,
    init_slots: Vec<InitSlotKind>,
    optional_slots: Vec<(u32, TypeId)>,
    direct_scalar_slots: Vec<(u32, Operand)>,
    drop_flag_slots: Vec<(u32, LocalId)>,
    param_copies: Vec<(u32, LocalStorage)>,
    initial_locals: Vec<LocalDecl>,
}

impl FrameBuilder {
    fn alloc_working_slot(
        &mut self,
        program: &mut MirProgram,
        name: String,
        type_id: TypeId,
        needs_drop: bool,
    ) -> LocalStorage {
        let field_idx = u32::try_from(self.fields.len()).unwrap_or(0);
        let mir_ty = program.types.get(type_id as usize).cloned();
        let is_direct_scalar =
            !needs_drop && matches!(mir_ty, Some(MirType::Int | MirType::Float | MirType::Bool));
        if is_direct_scalar {
            let zero_op = scalar_zero_const(mir_ty.as_ref().unwrap_or(&MirType::Int), type_id);
            self.fields.push(FieldDef {
                name,
                type_id,
                mutable: true,
            });
            self.direct_scalar_slots.push((field_idx, zero_op));
            self.init_slots.push(InitSlotKind::ScalarZero(type_id));
            LocalStorage::DirectScalar { field_idx }
        } else {
            let opt_type = intern_type(program, MirType::Optional { inner: type_id });
            self.fields.push(FieldDef {
                name,
                type_id: opt_type,
                mutable: true,
            });
            self.optional_slots.push((field_idx, opt_type));
            self.init_slots.push(InitSlotKind::OptionalNone(opt_type));
            LocalStorage::OptionalSlot {
                field_idx,
                inner_type: type_id,
                opt_type,
            }
        }
    }

    fn classify_local(
        &mut self,
        program: &mut MirProgram,
        orig_func_name: &str,
        local: &LocalDecl,
        liveness: &liveness::CoroutineLiveness,
        bool_tid: TypeId,
    ) -> Result<(), MirVerificationError> {
        if !liveness.live_across_yield.contains(&local.id) {
            let new_id = u32::try_from(self.initial_locals.len()).unwrap_or(0);
            let mut cloned = local.clone();
            cloned.id = new_id;
            self.initial_locals.push(cloned);
            self.storage
                .insert(local.id, LocalStorage::Stack { local_id: new_id });
            return Ok(());
        }
        if type_contains_borrow(program, local.type_id) {
            return Err(MirVerificationError {
                errors: vec![format!(
                    "coroutine_transform: local _{} in '{}' has Borrow type live across yield",
                    local.id, orig_func_name
                )],
            });
        }
        if liveness.drop_flag_locals.contains(&local.id) {
            let field_idx = u32::try_from(self.fields.len()).unwrap_or(0);
            self.fields.push(FieldDef {
                name: format!("__f{}", local.id),
                type_id: bool_tid,
                mutable: true,
            });
            let shadow_local = u32::try_from(self.initial_locals.len()).unwrap_or(0);
            self.initial_locals
                .push(LocalDecl::temp(shadow_local, bool_tid));
            self.drop_flag_slots.push((field_idx, shadow_local));
            self.init_slots.push(InitSlotKind::BoolFalse);
            self.storage
                .insert(local.id, LocalStorage::DropFlag { shadow_local });
            return Ok(());
        }
        let slot = self.alloc_working_slot(
            program,
            format!("__l{}", local.id),
            local.type_id,
            local.needs_drop,
        );
        self.storage.insert(local.id, slot);
        Ok(())
    }
    fn register_params(
        &mut self,
        program: &mut MirProgram,
        orig_func: &MirFunction,
        void_tid: TypeId,
    ) {
        let param_usage = analyze_param_usage(orig_func);
        let mut working_params: Vec<(LocalId, usize, u32, TypeId, bool)> = Vec::new();
        for (idx, &param_id) in orig_func.params.iter().enumerate() {
            let param_decl = orig_func.locals.get(param_id as usize);
            let param_ty = param_decl.map_or(void_tid, |loc| loc.type_id);
            let param_needs_drop = param_decl.is_some_and(|loc| loc.needs_drop);
            let usage = param_usage.get(&param_id).copied().unwrap_or_default();
            let field_idx = u32::try_from(self.fields.len()).unwrap_or(0);

            if (usage.mutated || usage.moved) && type_is_unique_ownership(program, param_ty) {
                let opt_type = intern_type(program, MirType::Optional { inner: param_ty });
                self.fields.push(FieldDef {
                    name: format!("__p{idx}"),
                    type_id: opt_type,
                    mutable: true,
                });
                self.param_opt_wrappers.push(Some((param_ty, opt_type)));
                self.storage.insert(
                    param_id,
                    LocalStorage::OptionalSlot {
                        field_idx,
                        inner_type: param_ty,
                        opt_type,
                    },
                );
            } else {
                self.fields.push(FieldDef {
                    name: format!("__p{idx}"),
                    type_id: param_ty,
                    mutable: false,
                });
                self.param_opt_wrappers.push(None);
                if usage.mutated || usage.moved {
                    working_params.push((param_id, idx, field_idx, param_ty, param_needs_drop));
                } else {
                    self.storage
                        .insert(param_id, LocalStorage::Param { field_idx });
                }
            }
        }
        for (param_id, idx, init_field_idx, param_ty, param_needs_drop) in working_params {
            let working =
                self.alloc_working_slot(program, format!("__pw{idx}"), param_ty, param_needs_drop);
            self.param_copies.push((init_field_idx, working));
            self.storage.insert(param_id, working);
        }
    }
}

type FrameBuildResult = (
    Vec<FieldDef>,
    CoroutineFrameLayout,
    Vec<LocalDecl>,
    Vec<Option<(TypeId, TypeId)>>,
    Vec<InitSlotKind>,
);

fn build_frame_layout(
    program: &mut MirProgram,
    orig_func: &MirFunction,
    liveness: &liveness::CoroutineLiveness,
    yield_spec: YieldSpec,
    prims: PrimitiveTypes,
    state_borrows: StateBorrows,
) -> Result<FrameBuildResult, MirVerificationError> {
    let mut builder = FrameBuilder {
        fields: vec![FieldDef {
            name: "__state".to_string(),
            type_id: prims.int,
            mutable: true,
        }],
        storage: HashMap::new(),
        param_opt_wrappers: Vec::with_capacity(orig_func.params.len()),
        init_slots: Vec::new(),
        optional_slots: Vec::new(),
        direct_scalar_slots: Vec::new(),
        drop_flag_slots: Vec::new(),
        param_copies: Vec::new(),
        initial_locals: vec![
            LocalDecl::temp(0, yield_spec.step_return_type),
            LocalDecl::named(1, "self", state_borrows.mut_tid, false),
        ],
    };

    builder.register_params(program, orig_func, prims.void);

    for local in &orig_func.locals {
        if local.id == 0 || builder.storage.contains_key(&local.id) {
            continue;
        }
        builder.classify_local(program, &orig_func.name, local, liveness, prims.bool)?;
    }

    let layout = CoroutineFrameLayout {
        yield_type: yield_spec.yield_type,
        yield_is_void: yield_spec.yield_is_void,
        step_return_type: yield_spec.step_return_type,
        int_type_id: prims.int,
        bool_type_id: prims.bool,
        void_type_id: prims.void,
        state_borrow_mut_tid: state_borrows.mut_tid,
        state_borrow_imm_tid: state_borrows.imm_tid,
        storage: builder.storage,
        optional_slots: builder.optional_slots,
        direct_scalar_slots: builder.direct_scalar_slots,
        drop_flag_slots: builder.drop_flag_slots,
        param_copies: builder.param_copies,
    };
    Ok((
        builder.fields,
        layout,
        builder.initial_locals,
        builder.param_opt_wrappers,
        builder.init_slots,
    ))
}

fn rewrite_coroutine_types(program: &mut MirProgram, groups: &HashMap<TypeId, LoweredYieldGroup>) {
    for mir_type in &mut program.types {
        if let MirType::Coroutine { yield_type, .. } = *mir_type {
            if let Some(group) = groups.get(&yield_type) {
                *mir_type = MirType::Struct {
                    def_id: group.union_def_id,
                };
            }
        }
    }
}

fn rewrite_init_functions(
    program: &mut MirProgram,
    groups: &HashMap<TypeId, LoweredYieldGroup>,
    prims: PrimitiveTypes,
) {
    let types = &program.types;
    for group in groups.values() {
        for variant in &group.variants {
            let Some(func) = program.functions.get_mut(variant.func_id as usize) else {
                continue;
            };
            rewrite_single_init_fn(func, group, variant, types, prims);
        }
    }
}

/// Mutable builder context for initializing `__CoroState` fields in `__coro_init`.
struct InitStateEmitter<'a> {
    locals: &'a mut Vec<LocalDecl>,
    stmts: &'a mut Vec<Statement>,
    types: &'a [MirType],
    prims: PrimitiveTypes,
    span: &'a sapphire_mir::MirSpan,
}

fn rewrite_single_init_fn(
    func: &mut MirFunction,
    group: &LoweredYieldGroup,
    variant: &LoweredCoroutine,
    types: &[MirType],
    prims: PrimitiveTypes,
) {
    let span = func.span.clone();
    let mut new_locals = vec![LocalDecl::temp(0, func.return_type)];
    let mut new_params = Vec::with_capacity(func.params.len());
    for &old_param_id in &func.params {
        let new_id = u32::try_from(new_locals.len()).unwrap_or(0);
        let mut decl = func
            .locals
            .get(old_param_id as usize)
            .cloned()
            .unwrap_or_else(|| LocalDecl::temp(new_id, prims.void));
        decl.id = new_id;
        new_locals.push(decl);
        new_params.push(new_id);
    }

    let state_local = u32::try_from(new_locals.len()).unwrap_or(0);
    new_locals.push(LocalDecl::temp(state_local, variant.state_type_id));
    let opt_state_local = u32::try_from(new_locals.len()).unwrap_or(0);
    new_locals.push(LocalDecl::temp(opt_state_local, variant.state_opt_tid));

    let mut init_stmts = Vec::new();
    let mut emitter = InitStateEmitter {
        locals: &mut new_locals,
        stmts: &mut init_stmts,
        types,
        prims,
        span: &span,
    };
    let state_fields = build_init_state_fields(&mut emitter, &new_params, variant);
    let union_fields = build_init_union_fields(group, variant, opt_state_local, prims.int);

    init_stmts.extend([
        Statement::Assign {
            lvalue: Lvalue::local(state_local),
            rvalue: Rvalue::Aggregate {
                aggregate_kind: AggregateKind::Struct {
                    def_id: variant.state_def_id,
                },
                fields: state_fields,
            },
            span: span.clone(),
        },
        Statement::Assign {
            lvalue: Lvalue::local(opt_state_local),
            rvalue: Rvalue::Aggregate {
                aggregate_kind: AggregateKind::Optional {
                    inner_type: variant.state_type_id,
                },
                fields: vec![Operand::Move {
                    lvalue: Lvalue::local(state_local),
                }],
            },
            span: span.clone(),
        },
        Statement::Assign {
            lvalue: Lvalue::local(0),
            rvalue: Rvalue::Aggregate {
                aggregate_kind: AggregateKind::Struct {
                    def_id: group.union_def_id,
                },
                fields: union_fields,
            },
            span,
        },
    ]);

    func.kind = FuncKind::Normal;
    func.params = new_params;
    func.locals = new_locals;
    func.blocks = vec![BasicBlock {
        id: 0,
        statements: init_stmts,
        terminator: Terminator::Return,
    }];
}

fn build_init_state_fields(
    emitter: &mut InitStateEmitter<'_>,
    new_params: &[LocalId],
    variant: &LoweredCoroutine,
) -> Vec<Operand> {
    let mut fields = vec![Operand::Const {
        value: ConstValue::Int { value: 0 },
        type_id: emitter.prims.int,
    }];
    for (idx, &param_id) in new_params.iter().enumerate() {
        if let Some(Some((inner_type, opt_type))) = variant.param_opt_wrappers.get(idx).copied() {
            let opt_tmp = u32::try_from(emitter.locals.len()).unwrap_or(0);
            emitter.locals.push(LocalDecl::temp(opt_tmp, opt_type));
            emitter.stmts.push(Statement::Assign {
                lvalue: Lvalue::local(opt_tmp),
                rvalue: Rvalue::Aggregate {
                    aggregate_kind: AggregateKind::Optional { inner_type },
                    fields: vec![Operand::Move {
                        lvalue: Lvalue::local(param_id),
                    }],
                },
                span: emitter.span.clone(),
            });
            fields.push(Operand::Move {
                lvalue: Lvalue::local(opt_tmp),
            });
        } else {
            fields.push(Operand::Move {
                lvalue: Lvalue::local(param_id),
            });
        }
    }
    for &slot in &variant.init_slots {
        match slot {
            InitSlotKind::ScalarZero(scalar_tid) => {
                let mir_ty = emitter
                    .types
                    .get(scalar_tid as usize)
                    .unwrap_or(&MirType::Int);
                fields.push(scalar_zero_const(mir_ty, scalar_tid));
            }
            InitSlotKind::OptionalNone(opt_tid) => {
                fields.push(Operand::Const {
                    value: ConstValue::None,
                    type_id: opt_tid,
                });
            }
            InitSlotKind::BoolFalse => {
                fields.push(Operand::Const {
                    value: ConstValue::Bool { value: false },
                    type_id: emitter.prims.bool,
                });
            }
        }
    }
    fields
}

fn build_init_union_fields(
    group: &LoweredYieldGroup,
    variant: &LoweredCoroutine,
    opt_state_local: LocalId,
    int_tid: TypeId,
) -> Vec<Operand> {
    let mut fields = vec![Operand::Const {
        value: ConstValue::Int {
            value: variant.kind_index,
        },
        type_id: int_tid,
    }];
    for other in &group.variants {
        if other.kind_index == variant.kind_index {
            fields.push(Operand::Move {
                lvalue: Lvalue::local(opt_state_local),
            });
        } else {
            fields.push(Operand::Const {
                value: ConstValue::None,
                type_id: other.state_opt_tid,
            });
        }
    }
    fields
}

#[cfg(test)]
#[path = "../coroutine_transform_test.rs"]
mod tests;
