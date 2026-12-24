//! Type-drop analysis, lvalue resolution, move collection, and aliasing helpers
//! for `drop_elaboration`.

use std::collections::{HashMap, HashSet};

use sapphire_mir::{
    BasicBlock, BlockId, Callee, GlobalId, LocalId, Lvalue, MirFunction, MirProgram, MirType,
    Operand, Projection, Rvalue, Terminator, TypeDefKind, TypeId,
};

/// Read-only view of program type/global tables during per-function analysis.
pub(super) struct TypeLookup<'a> {
    pub(super) types: &'a [MirType],
    pub(super) type_defs: &'a [sapphire_mir::MirTypeDef],
    pub(super) globals: &'a [sapphire_mir::MirGlobal],
    pub(super) type_needs_drop: &'a [bool],
}

impl TypeLookup<'_> {
    pub(super) fn type_needs_drop(&self, type_id: TypeId) -> bool {
        self.type_needs_drop
            .get(type_id as usize)
            .copied()
            .unwrap_or(false)
    }

    /// Resolves the concrete `TypeId` targeted by an `Lvalue` and its projections.
    pub(super) fn resolve_lvalue_type(
        &self,
        func: &MirFunction,
        lvalue: &Lvalue,
    ) -> Option<TypeId> {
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

    /// Resolves whether an `Lvalue` requires RAII dropping, supporting
    /// `Projection::TraitVariant` even when the implementor type is not yet
    /// interned in `program.types`.
    pub(super) fn resolve_lvalue_needs_drop(&self, func: &MirFunction, lvalue: &Lvalue) -> bool {
        if let Some(tid) = self.resolve_lvalue_type(func, lvalue) {
            return self.type_needs_drop(tid);
        }
        let mut cur_mir = if let Some(global_id) = lvalue.global_id {
            self.globals
                .get(global_id as usize)
                .and_then(|g| self.types.get(g.type_id as usize))
                .cloned()
        } else {
            func.locals
                .get(lvalue.local as usize)
                .and_then(|l| self.types.get(l.type_id as usize))
                .cloned()
        };
        for projection in &lvalue.projections {
            let Some(mir_t) = cur_mir else {
                return false;
            };
            cur_mir = self.step_projection_mir(&mir_t, projection);
        }
        let Some(final_mir) = cur_mir else {
            return false;
        };
        self.mir_type_needs_drop(&final_mir)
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
            (
                MirType::Struct { def_id } | MirType::Proto { def_id },
                Projection::Field { index },
            ) => {
                let def = self.type_defs.get(*def_id as usize)?;
                match &def.kind {
                    TypeDefKind::Struct { fields, .. } | TypeDefKind::Proto { fields, .. } => {
                        fields.get(*index as usize).map(|field| field.type_id)
                    }
                    _ => None,
                }
            }
            (MirType::MultiReturn { types }, Projection::Field { index }) => {
                types.get(*index as usize).copied()
            }
            (
                MirType::Array { elem } | MirType::FixedArray { elem, .. },
                Projection::Index { .. },
            ) => Some(*elem),
            (MirType::TraitUnion { def_id }, Projection::TraitVariant { index }) => {
                let target_mir = self.resolve_trait_variant_mir(*def_id, *index)?;
                self.types
                    .iter()
                    .position(|t| *t == target_mir)
                    .and_then(|idx| u32::try_from(idx).ok())
            }
            _ => None,
        }
    }

    fn step_projection_mir(&self, current: &MirType, projection: &Projection) -> Option<MirType> {
        match (current, projection) {
            (
                MirType::Borrow { inner, .. }
                | MirType::Ref { inner }
                | MirType::SharedRef { inner },
                Projection::Deref,
            )
            | (MirType::Optional { inner }, Projection::UnwrapOptional) => {
                self.types.get(*inner as usize).cloned()
            }
            (
                MirType::Struct { def_id } | MirType::Proto { def_id },
                Projection::Field { index },
            ) => {
                let def = self.type_defs.get(*def_id as usize)?;
                let (TypeDefKind::Struct { fields, .. } | TypeDefKind::Proto { fields, .. }) =
                    &def.kind
                else {
                    return None;
                };
                let tid = fields.get(*index as usize)?.type_id;
                self.types.get(tid as usize).cloned()
            }
            (MirType::MultiReturn { types }, Projection::Field { index }) => {
                let tid = *types.get(*index as usize)?;
                self.types.get(tid as usize).cloned()
            }
            (
                MirType::Array { elem } | MirType::FixedArray { elem, .. },
                Projection::Index { .. },
            ) => self.types.get(*elem as usize).cloned(),
            (MirType::TraitUnion { def_id }, Projection::TraitVariant { index }) => {
                self.resolve_trait_variant_mir(*def_id, *index)
            }
            _ => None,
        }
    }

    fn resolve_trait_variant_mir(&self, trait_def_id: u32, index: u32) -> Option<MirType> {
        let def = self.type_defs.get(trait_def_id as usize)?;
        let TypeDefKind::Trait { implementors, .. } = &def.kind else {
            return None;
        };
        let &impl_id = implementors.get(index as usize)?;
        let impl_def = self.type_defs.get(impl_id as usize)?;
        match impl_def.kind {
            TypeDefKind::Proto { .. } => Some(MirType::Proto { def_id: impl_id }),
            _ => Some(MirType::Struct { def_id: impl_id }),
        }
    }

    fn mir_type_needs_drop(&self, mir_type: &MirType) -> bool {
        match mir_type {
            MirType::Optional { inner } | MirType::FixedArray { elem: inner, .. } => {
                self.type_needs_drop(*inner)
            }
            MirType::Struct { def_id } => {
                let Some(def) = self.type_defs.get(*def_id as usize) else {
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
                    || fields.iter().any(|f| self.type_needs_drop(f.type_id))
            }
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
}

/// Maps tracked locals plus virtual slots (`__init__` fields and `init_globals`
/// globals) into a unified slot-index space for CFG initialization dataflow.
pub(super) struct SlotLayout {
    pub(super) total_slots: usize,
    pub(super) tracked_locals: Vec<bool>,
    pub(super) init_field_slots: HashMap<u32, usize>,
    pub(super) init_global_slots: HashMap<GlobalId, usize>,
}

impl SlotLayout {
    pub(super) fn build(func: &MirFunction, ctx: &TypeLookup<'_>, is_init_globals: bool) -> Self {
        let tracked_locals: Vec<bool> = func
            .locals
            .iter()
            .map(|decl| {
                decl.id != 0
                    && !decl.is_borrowed_local
                    && (decl.needs_drop || ctx.type_needs_drop(decl.type_id))
            })
            .collect();
        let mut next_slot = func.locals.len();
        let mut init_field_slots = HashMap::new();
        let mut init_global_slots = HashMap::new();

        if func.name.ends_with(".__init__") {
            if let Some(self_local) = func.locals.get(1) {
                if let Some(MirType::Borrow { inner, .. }) =
                    ctx.types.get(self_local.type_id as usize)
                {
                    if let Some(MirType::Struct { def_id }) = ctx.types.get(*inner as usize) {
                        if let Some(def) = ctx.type_defs.get(*def_id as usize) {
                            if let TypeDefKind::Struct { fields, .. } = &def.kind {
                                for (idx, field) in fields.iter().enumerate() {
                                    if ctx.type_needs_drop(field.type_id) {
                                        if let Ok(field_idx) = u32::try_from(idx) {
                                            init_field_slots.insert(field_idx, next_slot);
                                            next_slot += 1;
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        if is_init_globals {
            for global in ctx.globals {
                if ctx.type_needs_drop(global.type_id) {
                    init_global_slots.insert(global.id, next_slot);
                    next_slot += 1;
                }
            }
        }

        Self {
            total_slots: next_slot,
            tracked_locals,
            init_field_slots,
            init_global_slots,
        }
    }

    pub(super) fn slot_for_lvalue(&self, func: &MirFunction, lvalue: &Lvalue) -> Option<usize> {
        if let Some(global_id) = lvalue.global_id {
            if lvalue.projections.is_empty() {
                return self.init_global_slots.get(&global_id).copied();
            }
            return None;
        }
        if lvalue.projections.is_empty() {
            let idx = lvalue.local as usize;
            return self
                .tracked_locals
                .get(idx)
                .copied()
                .unwrap_or(false)
                .then_some(idx);
        }
        if let Some(field_idx) = is_init_self_field(func, lvalue) {
            return self.init_field_slots.get(&field_idx).copied();
        }
        None
    }

    pub(super) fn moved_slot_for_lvalue(
        &self,
        func: &MirFunction,
        lvalue: &Lvalue,
        ctx: &TypeLookup<'_>,
    ) -> Option<usize> {
        if let Some(slot) = self.slot_for_lvalue(func, lvalue) {
            return Some(slot);
        }
        // Moving the payload out of a direct `Optional<T>` local consumes the
        // entire optional value so `EndLocal` must not double-drop it.
        if lvalue.global_id.is_none()
            && matches!(lvalue.projections.as_slice(), [Projection::UnwrapOptional])
        {
            let idx = lvalue.local as usize;
            if self.tracked_locals.get(idx).copied().unwrap_or(false) {
                let tid = func.locals.get(idx).map(|l| l.type_id)?;
                if matches!(ctx.types.get(tid as usize), Some(MirType::Optional { .. })) {
                    return Some(idx);
                }
            }
        }
        None
    }
}

/// Checks whether `lvalue` is a direct field of `*self` (`(*_1).field`) inside
/// a struct `__init__` constructor, where the first write initializes zeroed
/// storage rather than overwriting a previously live RAII value.
pub(super) fn is_init_self_field(func: &MirFunction, lvalue: &Lvalue) -> Option<u32> {
    if !func.name.ends_with(".__init__") || lvalue.global_id.is_some() || lvalue.local != 1 {
        return None;
    }
    match lvalue.projections.as_slice() {
        [Projection::Deref, Projection::Field { index }] => Some(*index),
        _ => None,
    }
}

pub(super) fn find_bool_type_id(program: &MirProgram) -> Option<TypeId> {
    program
        .types
        .iter()
        .position(|mir_type| matches!(mir_type, MirType::Bool))
        .and_then(|idx| u32::try_from(idx).ok())
}

pub(super) fn compute_type_drop_table(program: &MirProgram) -> Vec<bool> {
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

fn collect_moved_operand(
    operand: &Operand,
    func: &MirFunction,
    slots: &SlotLayout,
    ctx: &TypeLookup<'_>,
    out: &mut Vec<usize>,
) {
    if let Operand::Move { lvalue } = operand {
        if let Some(slot) = slots.moved_slot_for_lvalue(func, lvalue, ctx) {
            out.push(slot);
        }
    }
}

pub(super) fn collect_moved_rvalue(
    rvalue: &Rvalue,
    func: &MirFunction,
    slots: &SlotLayout,
    ctx: &TypeLookup<'_>,
    out: &mut Vec<usize>,
) {
    match rvalue {
        Rvalue::Use { operand }
        | Rvalue::UnaryOp { operand, .. }
        | Rvalue::Cast { operand, .. } => {
            collect_moved_operand(operand, func, slots, ctx, out);
        }
        Rvalue::BinaryOp { lhs, rhs, .. } => {
            collect_moved_operand(lhs, func, slots, ctx, out);
            collect_moved_operand(rhs, func, slots, ctx, out);
        }
        Rvalue::Aggregate { fields, .. } => {
            for field_op in fields {
                collect_moved_operand(field_op, func, slots, ctx, out);
            }
        }
        Rvalue::CloneProto {
            proto, overrides, ..
        } => {
            collect_moved_operand(proto, func, slots, ctx, out);
            for item in overrides {
                collect_moved_operand(&item.value, func, slots, ctx, out);
            }
        }
        Rvalue::MakeClosure { env, .. } => collect_moved_operand(env, func, slots, ctx, out),
        Rvalue::MakeTraitUnion { value, .. } | Rvalue::MakeDynamicTrait { value, .. } => {
            collect_moved_operand(value, func, slots, ctx, out);
        }
        Rvalue::Tag { .. } | Rvalue::ExplicitCopy { .. } => {}
    }
}

pub(super) fn collect_moved_terminator(
    term: &Terminator,
    func: &MirFunction,
    slots: &SlotLayout,
    ctx: &TypeLookup<'_>,
    out: &mut Vec<usize>,
) {
    match term {
        Terminator::Call { callee, args, .. } => {
            if let Callee::Indirect { operand } = callee {
                collect_moved_operand(operand, func, slots, ctx, out);
            }
            for arg in args {
                collect_moved_operand(arg, func, slots, ctx, out);
            }
        }
        Terminator::Switch { value, .. } | Terminator::Yield { value, .. } => {
            collect_moved_operand(value, func, slots, ctx, out);
        }
        Terminator::Goto { .. }
        | Terminator::Return
        | Terminator::Panic { .. }
        | Terminator::Unreachable => {}
    }
}

pub(super) fn terminator_successors(term: &Terminator) -> Vec<BlockId> {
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
        } => vec![*next_block],
        Terminator::Return | Terminator::Panic { .. } | Terminator::Unreachable => Vec::new(),
    }
}

fn lvalue_has_deref(lv: &Lvalue) -> bool {
    lv.projections
        .iter()
        .any(|p| matches!(p, Projection::Deref))
}

fn lvalue_may_alias(src: &Lvalue, dest: &Lvalue) -> bool {
    if lvalue_has_deref(src) || lvalue_has_deref(dest) {
        return true;
    }
    if dest.global_id.is_some() {
        return src.global_id == dest.global_id;
    }
    if src.global_id.is_none() && src.local == dest.local {
        return true;
    }
    src.projections
        .iter()
        .any(|p| matches!(p, Projection::Index { local } if *local == dest.local))
}

fn operand_may_alias(op: &Operand, dest: &Lvalue) -> bool {
    match op {
        Operand::Copy { lvalue }
        | Operand::Move { lvalue }
        | Operand::Borrow { lvalue }
        | Operand::BorrowVar { lvalue } => lvalue_may_alias(lvalue, dest),
        Operand::Const { .. } => false,
    }
}

/// Returns `true` if evaluating `rvalue` might read or alias `dest`, requiring
/// `rvalue` to be materialized into a temporary before dropping `dest`.
pub(super) fn rvalue_may_alias_lvalue(rvalue: &Rvalue, dest: &Lvalue) -> bool {
    match rvalue {
        Rvalue::Use { operand }
        | Rvalue::UnaryOp { operand, .. }
        | Rvalue::Cast { operand, .. }
        | Rvalue::MakeClosure { env: operand, .. }
        | Rvalue::MakeTraitUnion { value: operand, .. }
        | Rvalue::MakeDynamicTrait { value: operand, .. } => operand_may_alias(operand, dest),
        Rvalue::BinaryOp { lhs, rhs, .. } => {
            operand_may_alias(lhs, dest) || operand_may_alias(rhs, dest)
        }
        Rvalue::Aggregate { fields, .. } => fields.iter().any(|f| operand_may_alias(f, dest)),
        Rvalue::Tag { lvalue } | Rvalue::ExplicitCopy { lvalue } => lvalue_may_alias(lvalue, dest),
        Rvalue::CloneProto {
            proto,
            arena,
            overrides,
        } => {
            operand_may_alias(proto, dest)
                || arena.as_ref().is_some_and(|a| lvalue_may_alias(a, dest))
                || overrides.iter().any(|o| operand_may_alias(&o.value, dest))
        }
    }
}

/// Returns `true` if executing `callee(args)` might read or alias `dest`.
pub(super) fn call_may_alias_lvalue(callee: &Callee, args: &[Operand], dest: &Lvalue) -> bool {
    if dest.global_id.is_some() || !dest.projections.is_empty() {
        return true;
    }
    if let Callee::Indirect { operand } = callee {
        if operand_may_alias(operand, dest) {
            return true;
        }
    }
    args.iter().any(|arg| operand_may_alias(arg, dest))
}

pub(super) fn compute_predecessor_counts(blocks: &[BasicBlock]) -> Vec<usize> {
    let mut counts = vec![0; blocks.len()];
    if !counts.is_empty() {
        // Count the implicit function-entry edge into `bb0`.
        counts[0] = 1;
    }
    for block in blocks {
        for succ in terminator_successors(&block.terminator) {
            if let Some(slot) = counts.get_mut(succ as usize) {
                *slot += 1;
            }
        }
    }
    counts
}

pub(super) fn shift_block_ids(blocks: &mut [BasicBlock], delta: u32) {
    for block in blocks {
        block.id += delta;
        match &mut block.terminator {
            Terminator::Goto { target } => *target += delta,
            Terminator::Switch {
                targets, otherwise, ..
            } => {
                for entry in targets {
                    entry.target += delta;
                }
                *otherwise += delta;
            }
            Terminator::Call { next_block, .. }
            | Terminator::Yield {
                resume: next_block, ..
            } => *next_block += delta,
            Terminator::Return | Terminator::Panic { .. } | Terminator::Unreachable => {}
        }
    }
}

pub(super) fn alloc_temp_local(
    extra_locals: &mut Vec<sapphire_mir::LocalDecl>,
    base_len: usize,
    type_id: TypeId,
    span: sapphire_mir::MirSpan,
) -> LocalId {
    let id = u32::try_from(base_len + extra_locals.len()).unwrap_or(0);
    extra_locals.push(sapphire_mir::LocalDecl {
        id,
        name: None,
        type_id,
        mutable: true,
        is_borrowed_local: false,
        needs_drop: false,
        span,
    });
    id
}
