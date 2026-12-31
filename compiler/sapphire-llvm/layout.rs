//! Deterministic C-ABI struct, optional, and aggregate layout for LLVM 18 IR.

use std::collections::HashSet;
use std::fmt::Write;

use sapphire_mir::{MirProgram, MirType, MirTypeDef, TypeDefId, TypeDefKind, TypeId};

use crate::emitter::{is_string_backed_enum, llvm_mem_type, sanitize_symbol};
use crate::error::LlvmCodegenError;

/// Size and alignment (in bytes) of an in-memory LLVM representation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TypeLayout {
    pub size: u64,
    pub align: u64,
}

/// Target pointer and scalar ABI layout parameters used by LLVM codegen.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TargetDataLayout {
    pub pointer_size: u64,
    pub pointer_align: u64,
    pub i64_align: u64,
    pub f64_align: u64,
}

impl TargetDataLayout {
    /// Standard 64-bit Unix LP64 layout (Linux x86\_64/ARM64, macOS ARM64).
    #[must_use]
    pub const fn lp64() -> Self {
        Self {
            pointer_size: 8,
            pointer_align: 8,
            i64_align: 8,
            f64_align: 8,
        }
    }

    /// Resolves ABI layout parameters from an optional LLVM target triple.
    #[must_use]
    pub fn from_triple(triple: Option<&str>) -> Self {
        match triple {
            Some(t) if t.starts_with("wasm32") => Self {
                pointer_size: 4,
                pointer_align: 4,
                i64_align: 8,
                f64_align: 8,
            },
            _ => Self::lp64(),
        }
    }
}

/// Rounds `offset` up to the next multiple of `align` (a non-zero power of two).
#[must_use]
pub const fn align_up(offset: u64, align: u64) -> u64 {
    if align <= 1 {
        return offset;
    }
    let remainder = offset % align;
    if remainder == 0 {
        offset
    } else {
        offset.saturating_add(align - remainder)
    }
}

fn checked_align_up(offset: u64, align: u64) -> Result<u64, LlvmCodegenError> {
    if align <= 1 {
        return Ok(offset);
    }
    let remainder = offset % align;
    if remainder == 0 {
        Ok(offset)
    } else {
        offset.checked_add(align - remainder).ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!(
                "layout alignment overflow aligning {offset} to {align}"
            ))
        })
    }
}

/// Returns the named LLVM struct type identifier for `type_def` (e.g. `%sp.s_0_Point`).
pub(crate) fn struct_type_symbol(type_def: &MirTypeDef) -> String {
    format!("%sp.s_{}_{}", type_def.id, sanitize_symbol(&type_def.name))
}

/// Looks up a `TypeDefKind::Struct` entry by `def_id`.
pub(crate) fn lookup_struct_def(
    program: &MirProgram,
    def_id: TypeDefId,
) -> Result<&MirTypeDef, LlvmCodegenError> {
    let type_def = program
        .type_defs
        .iter()
        .find(|entry| entry.id == def_id)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("invalid struct TypeDefId {def_id}"))
        })?;
    if !matches!(type_def.kind, TypeDefKind::Struct { .. }) {
        return Err(LlvmCodegenError::InvalidMirRef(format!(
            "TypeDefId {def_id} ('{}') is not a Struct",
            type_def.name
        )));
    }
    Ok(type_def)
}

/// Looks up a `TypeDefKind::Proto` entry by `def_id`.
pub(crate) fn lookup_proto_def(
    program: &MirProgram,
    def_id: TypeDefId,
) -> Result<&MirTypeDef, LlvmCodegenError> {
    let type_def = program
        .type_defs
        .iter()
        .find(|entry| entry.id == def_id)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("invalid proto TypeDefId {def_id}"))
        })?;
    if !matches!(type_def.kind, TypeDefKind::Proto { .. }) {
        return Err(LlvmCodegenError::InvalidMirRef(format!(
            "TypeDefId {def_id} ('{}') is not a Proto",
            type_def.name
        )));
    }
    Ok(type_def)
}

/// Computes the C-ABI payload layout and per-field byte offsets for `Proto` `def_id`.
pub(crate) fn compute_proto_payload_layout(
    program: &MirProgram,
    def_id: TypeDefId,
    target: TargetDataLayout,
) -> Result<(TypeLayout, Vec<(u64, TypeId)>), LlvmCodegenError> {
    let type_def = lookup_proto_def(program, def_id)?;
    let TypeDefKind::Proto { fields, .. } = &type_def.kind else {
        unreachable!();
    };
    let mut offset = 0_u64;
    let mut max_align = 1_u64;
    let mut field_offsets = Vec::with_capacity(fields.len());
    for field in fields {
        let field_layout = compute_type_layout_with_target(program, field.type_id, target)?;
        let field_align = field_layout.align.max(1);
        let field_offset = checked_align_up(offset, field_align)?;
        field_offsets.push((field_offset, field.type_id));
        offset = field_offset.checked_add(field_layout.size).ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!(
                "proto '{}' payload layout overflow",
                type_def.name
            ))
        })?;
        max_align = max_align.max(field_align);
    }
    Ok((
        TypeLayout {
            size: checked_align_up(offset, max_align)?,
            align: max_align,
        },
        field_offsets,
    ))
}

/// Computes the C-ABI size and alignment of `type_id` in memory for LP64 targets.
///
/// # Errors
/// Returns [`LlvmCodegenError::InvalidMirRef`] on unknown/cyclic/overflowing
/// type or struct IDs, or [`LlvmCodegenError::UnsupportedConstruct`] on types
/// not yet supported by the native backend.
pub fn compute_type_layout(
    program: &MirProgram,
    type_id: TypeId,
) -> Result<TypeLayout, LlvmCodegenError> {
    compute_type_layout_with_target(program, type_id, TargetDataLayout::lp64())
}

/// Computes the C-ABI size and alignment of `type_id` in memory for `target`.
///
/// # Errors
/// Returns [`LlvmCodegenError::InvalidMirRef`] on unknown/cyclic/overflowing
/// type or struct IDs, or [`LlvmCodegenError::UnsupportedConstruct`] on types
/// not yet supported by the native backend.
pub fn compute_type_layout_with_target(
    program: &MirProgram,
    type_id: TypeId,
    target: TargetDataLayout,
) -> Result<TypeLayout, LlvmCodegenError> {
    let mut visiting = HashSet::new();
    compute_type_layout_inner(program, type_id, target, &mut visiting)
}

fn compute_type_layout_inner(
    program: &MirProgram,
    type_id: TypeId,
    target: TargetDataLayout,
    visiting: &mut HashSet<TypeId>,
) -> Result<TypeLayout, LlvmCodegenError> {
    if !visiting.insert(type_id) {
        return Err(LlvmCodegenError::InvalidMirRef(format!(
            "cyclic layout involving TypeId {type_id}"
        )));
    }
    let result = compute_type_layout_body(program, type_id, target, visiting);
    visiting.remove(&type_id);
    result
}

fn compute_fixed_array_layout(
    program: &MirProgram,
    elem: TypeId,
    length: i64,
    target: TargetDataLayout,
    visiting: &mut HashSet<TypeId>,
) -> Result<TypeLayout, LlvmCodegenError> {
    let elem_layout = compute_type_layout_inner(program, elem, target, visiting)?;
    let count = u64::try_from(length).map_err(|_| {
        LlvmCodegenError::InvalidMirRef(format!("negative FixedArray length {length}"))
    })?;
    let size = elem_layout.size.checked_mul(count).ok_or_else(|| {
        LlvmCodegenError::InvalidMirRef(format!(
            "FixedArray size overflow ({} * {count})",
            elem_layout.size
        ))
    })?;
    Ok(TypeLayout {
        size,
        align: elem_layout.align.max(1),
    })
}

fn compute_optional_layout(
    program: &MirProgram,
    type_id: TypeId,
    inner: TypeId,
    target: TargetDataLayout,
    visiting: &mut HashSet<TypeId>,
) -> Result<TypeLayout, LlvmCodegenError> {
    // Optional<T> lays out as `{ i8, T }`: a 1-byte presence tag followed
    // by the aligned payload so nested `T??` composes naturally.
    let payload_layout = compute_type_layout_inner(program, inner, target, visiting)?;
    let align = payload_layout.align.max(1);
    let payload_offset = checked_align_up(1, align)?;
    let end = payload_offset
        .checked_add(payload_layout.size)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!(
                "Optional layout size overflow for TypeId {type_id}"
            ))
        })?;
    Ok(TypeLayout {
        size: checked_align_up(end, align)?,
        align,
    })
}

fn compute_type_layout_body(
    program: &MirProgram,
    type_id: TypeId,
    target: TargetDataLayout,
    visiting: &mut HashSet<TypeId>,
) -> Result<TypeLayout, LlvmCodegenError> {
    let mir_type = program
        .types
        .get(type_id as usize)
        .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))?;
    let ptr_layout = TypeLayout {
        size: target.pointer_size,
        align: target.pointer_align,
    };
    let i64_layout = TypeLayout {
        size: 8,
        align: target.i64_align,
    };
    match mir_type {
        MirType::Int => Ok(i64_layout),
        MirType::Float => Ok(TypeLayout {
            size: 8,
            align: target.f64_align,
        }),
        MirType::Enum { def_id } => {
            if is_string_backed_enum(program, *def_id)? {
                Ok(ptr_layout)
            } else {
                Ok(i64_layout)
            }
        }
        MirType::String
        | MirType::Array { .. }
        | MirType::Map { .. }
        | MirType::Arena
        | MirType::Proto { .. }
        | MirType::Ref { .. }
        | MirType::SharedRef { .. }
        | MirType::WeakRef { .. }
        | MirType::Borrow { .. } => Ok(ptr_layout),
        MirType::Bool => Ok(TypeLayout { size: 1, align: 1 }),
        MirType::Void => Ok(TypeLayout { size: 0, align: 1 }),
        MirType::Range => Ok(TypeLayout {
            size: 24,
            align: target.i64_align,
        }),
        MirType::Function { .. } => Ok(TypeLayout {
            size: target.pointer_size.saturating_mul(2),
            align: target.pointer_align,
        }),
        MirType::FixedArray { elem, length } => {
            compute_fixed_array_layout(program, *elem, *length, target, visiting)
        }
        MirType::Struct { def_id } => {
            let type_def = lookup_struct_def(program, *def_id)?;
            let TypeDefKind::Struct { fields, .. } = &type_def.kind else {
                unreachable!();
            };
            let field_ids: Vec<TypeId> = fields.iter().map(|field| field.type_id).collect();
            compute_sequential_layout_inner(program, &field_ids, target, visiting)
        }
        MirType::Optional { inner } => {
            compute_optional_layout(program, type_id, *inner, target, visiting)
        }
        MirType::MultiReturn { types } => {
            compute_sequential_layout_inner(program, types, target, visiting)
        }
        other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
            "Layout for MIR type {other:?} is not supported in Phase 5C"
        ))),
    }
}

fn compute_sequential_layout(
    program: &MirProgram,
    member_type_ids: &[TypeId],
    target: TargetDataLayout,
) -> Result<TypeLayout, LlvmCodegenError> {
    let mut visiting = HashSet::new();
    compute_sequential_layout_inner(program, member_type_ids, target, &mut visiting)
}

fn compute_sequential_layout_inner(
    program: &MirProgram,
    member_type_ids: &[TypeId],
    target: TargetDataLayout,
    visiting: &mut HashSet<TypeId>,
) -> Result<TypeLayout, LlvmCodegenError> {
    let mut offset = 0_u64;
    let mut max_align = 1_u64;
    for &member_id in member_type_ids {
        let member_layout = compute_type_layout_inner(program, member_id, target, visiting)?;
        let member_align = member_layout.align.max(1);
        let aligned = checked_align_up(offset, member_align)?;
        offset = aligned.checked_add(member_layout.size).ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!(
                "sequential layout size overflow at TypeId {member_id}"
            ))
        })?;
        max_align = max_align.max(member_align);
    }
    Ok(TypeLayout {
        size: checked_align_up(offset, max_align)?,
        align: max_align,
    })
}

/// Emits named LLVM struct type definitions (`%sp.s_<id>_<name> = type { ... }`)
/// for every `Struct` in `program.type_defs`.
pub(crate) fn emit_struct_type_defs(
    program: &MirProgram,
    target: TargetDataLayout,
    out: &mut String,
) -> Result<(), LlvmCodegenError> {
    let mut emitted_any = false;
    for type_def in &program.type_defs {
        let TypeDefKind::Struct { fields, .. } = &type_def.kind else {
            continue;
        };
        let field_ids: Vec<TypeId> = fields.iter().map(|field| field.type_id).collect();
        let layout = compute_sequential_layout(program, &field_ids, target)?;
        let symbol = struct_type_symbol(type_def);
        if fields.is_empty() {
            // Zero-field structs use LLVM's empty aggregate `{}` so value passing
            // and `alloca` stay uniform without synthetic padding bytes.
            let _ = writeln!(
                out,
                "{symbol} = type {{}} ; size={} align={}",
                layout.size, layout.align
            );
        } else {
            let mut field_types = Vec::with_capacity(fields.len());
            for field in fields {
                field_types.push(llvm_mem_type(program, field.type_id)?);
            }
            let _ = writeln!(
                out,
                "{symbol} = type {{ {} }} ; size={} align={}",
                field_types.join(", "),
                layout.size,
                layout.align
            );
        }
        emitted_any = true;
    }
    if emitted_any {
        out.push('\n');
    }
    Ok(())
}

#[cfg(test)]
#[path = "layout_test.rs"]
mod tests;
