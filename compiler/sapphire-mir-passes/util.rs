//! Shared MIR utility helpers reused across transformation passes.

use sapphire_mir::{
    BlockId, MirProgram, MirType, MirTypeDef, Projection, Terminator, TypeDefKind, TypeId,
};

/// Returns the existing `TypeId` for `target` in `program.types`, or appends
/// `target` and returns its newly assigned `TypeId`.
pub(crate) fn intern_type(program: &mut MirProgram, target: MirType) -> TypeId {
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

/// Returns the outgoing successor `BlockId`s of `terminator` in CFG order.
pub(crate) fn terminator_successors(terminator: &Terminator) -> Vec<BlockId> {
    match terminator {
        Terminator::Goto { target } => vec![*target],
        Terminator::Switch {
            targets, otherwise, ..
        } => {
            let mut succs: Vec<BlockId> = targets.iter().map(|arm| arm.target).collect();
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

/// Resolves the concrete `MirType` of a `TraitUnion` implementor variant.
pub(crate) fn resolve_trait_variant_mir(
    type_defs: &[MirTypeDef],
    trait_def_id: u32,
    index: u32,
) -> Option<MirType> {
    let def = type_defs.get(trait_def_id as usize)?;
    let TypeDefKind::Trait { implementors, .. } = &def.kind else {
        return None;
    };
    let &impl_id = implementors.get(index as usize)?;
    let impl_def = type_defs.get(impl_id as usize)?;
    match impl_def.kind {
        TypeDefKind::Proto { .. } => Some(MirType::Proto { def_id: impl_id }),
        _ => Some(MirType::Struct { def_id: impl_id }),
    }
}

/// Advances `current` by one `Projection` step, returning the resulting
/// interned `TypeId` if valid.
pub(crate) fn step_projection_type(
    types: &[MirType],
    type_defs: &[MirTypeDef],
    current: TypeId,
    projection: &Projection,
) -> Option<TypeId> {
    let mir_type = types.get(current as usize)?;
    match (mir_type, projection) {
        (
            MirType::Borrow { inner, .. }
            | MirType::Ref { inner }
            | MirType::SharedRef { inner }
            | MirType::WeakRef { inner },
            Projection::Deref,
        )
        | (MirType::Optional { inner }, Projection::UnwrapOptional) => Some(*inner),
        (MirType::Struct { def_id } | MirType::Proto { def_id }, Projection::Field { index }) => {
            let def = type_defs.get(*def_id as usize)?;
            match &def.kind {
                TypeDefKind::Struct { fields, .. } | TypeDefKind::Proto { fields, .. } => {
                    fields.get(*index as usize).map(|field| field.type_id)
                }
                _ => None,
            }
        }
        (MirType::MultiReturn { types: members }, Projection::Field { index }) => {
            members.get(*index as usize).copied()
        }
        (MirType::Array { elem } | MirType::FixedArray { elem, .. }, Projection::Index { .. }) => {
            Some(*elem)
        }
        (MirType::TraitUnion { def_id }, Projection::TraitVariant { index }) => {
            let target_mir = resolve_trait_variant_mir(type_defs, *def_id, *index)?;
            types
                .iter()
                .position(|ty| *ty == target_mir)
                .and_then(|idx| u32::try_from(idx).ok())
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "util_test.rs"]
mod tests;
