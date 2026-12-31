//! LLVM lowering for RAII drops, lifetime intrinsics, drop flags, and borrow
//! pointer parameter attributes (`noalias`, `readonly`, `noundef`, `nonnull`,
//! `align`, `dereferenceable`).

use std::collections::HashSet;
use std::fmt::Write;

use sapphire_mir::{LocalId, Lvalue, MirProgram, MirType, TypeDefKind, TypeId};

use super::FunctionCodegen;
use crate::emitter::{func_symbol, llvm_mem_type, llvm_ssa_type};
use crate::error::LlvmCodegenError;
use crate::layout::{compute_type_layout_with_target, lookup_struct_def, TargetDataLayout};

/// Returns `true` when values of `type_id` may contain interior-mutability or
/// aliased heap handles where LLVM's transitive `readonly` attribute would be
/// unsound on an immutable `borrow T` parameter.
#[must_use]
pub fn has_interior_mutability(program: &MirProgram, type_id: TypeId) -> bool {
    let mut visiting = HashSet::new();
    has_interior_mutability_inner(program, type_id, &mut visiting)
}

fn has_interior_mutability_inner(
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
            has_interior_mutability_inner(program, *inner, visiting)
        }
        MirType::Struct { def_id } => {
            let Some(def) = program.type_defs.get(*def_id as usize) else {
                return false;
            };
            let TypeDefKind::Struct { fields, .. } = &def.kind else {
                return false;
            };
            fields
                .iter()
                .any(|field| has_interior_mutability_inner(program, field.type_id, visiting))
        }
        MirType::Borrow { mutable: true, .. }
        | MirType::Ref { .. }
        | MirType::SharedRef { .. }
        | MirType::WeakRef { .. }
        | MirType::Function { .. }
        | MirType::Arena
        | MirType::Proto { .. }
        | MirType::TraitUnion { .. }
        | MirType::DynamicTrait { .. }
        | MirType::Coroutine { .. } => true,
        _ => false,
    }
}

/// Formats one LLVM parameter signature with soundness-backed pointer and
/// `noundef` attributes derived from Sapphire's borrow exclusivity rules.
pub(super) fn format_param_signature(
    program: &MirProgram,
    type_id: TypeId,
    arg_index: usize,
    is_closure_env: bool,
    target: TargetDataLayout,
) -> Result<String, LlvmCodegenError> {
    let mir_type = program
        .types
        .get(type_id as usize)
        .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))?;
    if let MirType::Borrow { inner, mutable } = mir_type {
        let layout = compute_type_layout_with_target(program, *inner, target)?;
        let mut attrs = String::from("ptr");
        // Closure environments are RC-shared across invocations, and borrows of
        // interior-mutable handles (`Proto`, `SharedRef`, `Arena`, `Function`)
        // can reach shared heap state through distinct parameters, so `noalias`
        // is only sound when neither applies.
        let safe_noalias = !is_closure_env && !has_interior_mutability(program, *inner);
        if *mutable {
            if safe_noalias {
                attrs.push_str(" noalias");
            }
        } else if safe_noalias {
            attrs.push_str(" noalias readonly");
        }
        attrs.push_str(" noundef");
        // Zero-sized borrows (e.g. captureless closure environments) may pass
        // `null`, so only emit `nonnull` / `dereferenceable` when `size > 0`.
        if layout.size > 0 {
            attrs.push_str(" nonnull");
            let _ = write!(attrs, " align {}", layout.align.max(1));
            let _ = write!(attrs, " dereferenceable({})", layout.size);
        }
        let _ = write!(attrs, " %arg_{arg_index}");
        return Ok(attrs);
    }
    if matches!(mir_type, MirType::Void) {
        return Err(LlvmCodegenError::InvalidMirRef(format!(
            "parameter {arg_index} cannot have Void type"
        )));
    }
    let param_type = llvm_ssa_type(program, type_id)?;
    Ok(format!("{param_type} noundef %arg_{arg_index}"))
}

pub(crate) fn type_needs_drop(program: &MirProgram, type_id: TypeId) -> bool {
    let mut visiting = HashSet::new();
    type_needs_drop_inner(program, type_id, &mut visiting)
}

fn type_needs_drop_inner(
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
        MirType::String
        | MirType::Array { .. }
        | MirType::Map { .. }
        | MirType::Function { .. }
        | MirType::Arena
        | MirType::Ref { .. }
        | MirType::SharedRef { .. }
        | MirType::WeakRef { .. } => true,
        MirType::Optional { inner } | MirType::FixedArray { elem: inner, .. } => {
            type_needs_drop_inner(program, *inner, visiting)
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
                    .any(|field| type_needs_drop_inner(program, field.type_id, visiting))
        }
        _ => false,
    }
}

pub(crate) fn type_needs_rc_retain(program: &MirProgram, type_id: TypeId) -> bool {
    let mut visiting = HashSet::new();
    type_needs_rc_retain_inner(program, type_id, &mut visiting)
}

fn type_needs_rc_retain_inner(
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
        MirType::String
        | MirType::Array { .. }
        | MirType::Map { .. }
        | MirType::Function { .. }
        | MirType::SharedRef { .. }
        | MirType::WeakRef { .. } => true,
        MirType::Optional { inner } | MirType::FixedArray { elem: inner, .. } => {
            type_needs_rc_retain_inner(program, *inner, visiting)
        }
        MirType::Struct { def_id } => {
            let Some(def) = program.type_defs.get(*def_id as usize) else {
                return false;
            };
            let TypeDefKind::Struct { fields, .. } = &def.kind else {
                return false;
            };
            fields
                .iter()
                .any(|field| type_needs_rc_retain_inner(program, field.type_id, visiting))
        }
        _ => false,
    }
}

impl FunctionCodegen<'_> {
    /// Emits `@llvm.lifetime.start.p0` or `@llvm.lifetime.end.p0` for `local`.
    pub(super) fn emit_lifetime_marker(
        &mut self,
        local: LocalId,
        is_start: bool,
    ) -> Result<(), LlvmCodegenError> {
        let decl = self.func.locals.get(local as usize).ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("invalid LocalId _{local} in lifetime marker"))
        })?;
        if self.is_void(decl.type_id) {
            return Ok(());
        }
        let layout =
            compute_type_layout_with_target(self.program, decl.type_id, self.type_descs.target())?;
        if layout.size == 0 {
            return Ok(());
        }
        let intrinsic = if is_start {
            "@llvm.lifetime.start.p0"
        } else {
            "@llvm.lifetime.end.p0"
        };
        self.emit_line(format_args!(
            "  call void {intrinsic}(i64 {}, ptr %loc_{local})",
            layout.size
        ));
        Ok(())
    }

    /// Stores `1` or `0` into a synthesized `i8` drop-flag local slot.
    pub(super) fn emit_set_drop_flag(
        &mut self,
        flag: LocalId,
        active: bool,
    ) -> Result<(), LlvmCodegenError> {
        if (flag as usize) >= self.func.locals.len() {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "invalid drop flag LocalId _{flag}"
            )));
        }
        let byte_val = u8::from(active);
        self.emit_line(format_args!("  store i8 {byte_val}, ptr %loc_{flag}"));
        Ok(())
    }

    /// Emits an unconditional or flag-guarded recursive RAII drop of `lvalue`.
    pub(super) fn emit_drop_statement(
        &mut self,
        lvalue: &Lvalue,
        flag: Option<LocalId>,
    ) -> Result<(), LlvmCodegenError> {
        let type_id = self.lvalue_type_id(lvalue)?;
        if !type_needs_drop(self.program, type_id) {
            return Ok(());
        }
        if let Some(flag_local) = flag {
            let flag_decl = self.func.locals.get(flag_local as usize).ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!("invalid drop flag LocalId _{flag_local}"))
            })?;
            let flag_val =
                self.load_ssa_from_ptr(&format!("%loc_{flag_local}"), flag_decl.type_id)?;
            let run_label = self.next_label("drop_run");
            let done_label = self.next_label("drop_done");
            self.emit_line(format_args!(
                "  br i1 {flag_val}, label %{run_label}, label %{done_label}"
            ));
            self.emit_line(format_args!("{run_label}:"));
            let (ptr, drop_type_id) = self.emit_lvalue_ptr(lvalue)?;
            self.emit_drop_value(&ptr, drop_type_id)?;
            self.emit_line(format_args!("  br label %{done_label}"));
            self.emit_line(format_args!("{done_label}:"));
            return Ok(());
        }
        let (ptr, drop_type_id) = self.emit_lvalue_ptr(lvalue)?;
        self.emit_drop_value(&ptr, drop_type_id)
    }

    /// Recursively emits destructor calls for `ptr: *mut T` where `T` is `type_id`.
    ///
    /// Struct teardown order matches Sapphire's Python and Lua backends:
    /// 1. Own `__del__()` (if defined)
    /// 2. Deduplicated ancestor `__del__()` hooks in reverse parent DFS order
    /// 3. Destructible fields in reverse declaration order (LIFO)
    pub(super) fn emit_drop_value(
        &mut self,
        ptr: &str,
        type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let mir_type = self
            .program
            .types
            .get(type_id as usize)
            .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))?
            .clone();
        match mir_type {
            MirType::String => {
                let handle = self.next_temp("dstr");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!("  call void @sp_string_release(ptr {handle})"));
                Ok(())
            }
            MirType::Array { .. } => {
                let handle = self.next_temp("darr");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!("  call void @sp_array_release(ptr {handle})"));
                Ok(())
            }
            MirType::Map { .. } => {
                let handle = self.next_temp("dmap");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!("  call void @sp_map_release(ptr {handle})"));
                Ok(())
            }
            MirType::Function { .. } => {
                let env_slot = self.next_temp("dfne");
                let env_ptr = self.next_temp("dfn_env");
                self.emit_line(format_args!(
                    "  {env_slot} = getelementptr inbounds {{ ptr, ptr }}, ptr {ptr}, i32 0, i32 1"
                ));
                self.emit_line(format_args!("  {env_ptr} = load ptr, ptr {env_slot}"));
                self.emit_line(format_args!(
                    "  call void @sp_closure_env_release(ptr {env_ptr})"
                ));
                Ok(())
            }
            MirType::Arena => {
                let handle = self.next_temp("darena");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!("  call void @sp_arena_drop(ptr {handle})"));
                Ok(())
            }
            MirType::Ref { .. } => {
                let handle = self.next_temp("dref");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!("  call void @sp_ref_drop(ptr {handle})"));
                Ok(())
            }
            MirType::SharedRef { .. } => {
                let handle = self.next_temp("dsref");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!("  call void @sp_shared_release(ptr {handle})"));
                Ok(())
            }
            MirType::WeakRef { .. } => {
                let handle = self.next_temp("dwref");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!("  call void @sp_weak_release(ptr {handle})"));
                Ok(())
            }
            MirType::FixedArray { elem, length } => {
                self.emit_drop_fixed_array(ptr, type_id, elem, length)
            }
            MirType::Optional { inner } => self.emit_drop_optional(ptr, type_id, inner),
            MirType::Struct { def_id } => self.emit_drop_struct(ptr, type_id, def_id),
            _ => Ok(()),
        }
    }

    /// Recursively retains all RC handles inside `ptr: *const T` for a copy.
    pub(super) fn emit_rc_retain_value(
        &mut self,
        ptr: &str,
        type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        if !type_needs_rc_retain(self.program, type_id) {
            return Ok(());
        }
        let mir_type = self
            .program
            .types
            .get(type_id as usize)
            .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))?
            .clone();
        match mir_type {
            MirType::String => {
                let handle = self.next_temp("rstr");
                let retained = self.next_temp("rstr_ok");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!(
                    "  {retained} = call ptr @sp_string_retain(ptr {handle})"
                ));
                Ok(())
            }
            MirType::Array { .. } => {
                let handle = self.next_temp("rarr");
                let retained = self.next_temp("rarr_ok");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!(
                    "  {retained} = call ptr @sp_array_retain(ptr {handle})"
                ));
                Ok(())
            }
            MirType::Map { .. } => {
                let handle = self.next_temp("rmap");
                let retained = self.next_temp("rmap_ok");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!(
                    "  {retained} = call ptr @sp_map_retain(ptr {handle})"
                ));
                Ok(())
            }
            MirType::Function { .. } => {
                let env_slot = self.next_temp("rfne");
                let env_ptr = self.next_temp("rfn_env");
                self.emit_line(format_args!(
                    "  {env_slot} = getelementptr inbounds {{ ptr, ptr }}, ptr {ptr}, i32 0, i32 1"
                ));
                self.emit_line(format_args!("  {env_ptr} = load ptr, ptr {env_slot}"));
                self.emit_line(format_args!(
                    "  call void @sp_closure_env_retain(ptr {env_ptr})"
                ));
                Ok(())
            }
            MirType::SharedRef { .. } => {
                let handle = self.next_temp("rsref");
                let retained = self.next_temp("rsref_ok");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!(
                    "  {retained} = call ptr @sp_shared_retain(ptr {handle})"
                ));
                Ok(())
            }
            MirType::WeakRef { .. } => {
                let handle = self.next_temp("rwref");
                let retained = self.next_temp("rwref_ok");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {ptr}"));
                self.emit_line(format_args!(
                    "  {retained} = call ptr @sp_weak_retain(ptr {handle})"
                ));
                Ok(())
            }
            MirType::FixedArray { elem, length } => {
                self.emit_retain_fixed_array(ptr, type_id, elem, length)
            }
            MirType::Optional { inner } => self.emit_retain_optional(ptr, type_id, inner),
            MirType::Struct { def_id } => self.emit_retain_struct(ptr, type_id, def_id),
            _ => Ok(()),
        }
    }

    fn emit_retain_optional(
        &mut self,
        ptr: &str,
        type_id: TypeId,
        inner: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let opt_llvm_type = llvm_mem_type(self.program, type_id)?;
        let tag_ptr = self.next_temp("ropt_tagp");
        let tag_val = self.next_temp("ropt_tag");
        let is_some = self.next_temp("ropt_some");
        let some_label = self.next_label("opt_ret_some");
        let done_label = self.next_label("opt_ret_done");
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_llvm_type}, ptr {ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  {tag_val} = load i8, ptr {tag_ptr}"));
        self.emit_line(format_args!("  {is_some} = icmp ne i8 {tag_val}, 0"));
        self.emit_line(format_args!(
            "  br i1 {is_some}, label %{some_label}, label %{done_label}"
        ));
        self.emit_line(format_args!("{some_label}:"));
        let payload_ptr = self.next_temp("ropt_valp");
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {opt_llvm_type}, ptr {ptr}, i32 0, i32 1"
        ));
        self.emit_rc_retain_value(&payload_ptr, inner)?;
        self.emit_line(format_args!("  br label %{done_label}"));
        self.emit_line(format_args!("{done_label}:"));
        Ok(())
    }

    fn emit_retain_struct(
        &mut self,
        ptr: &str,
        type_id: TypeId,
        def_id: u32,
    ) -> Result<(), LlvmCodegenError> {
        let struct_def = lookup_struct_def(self.program, def_id)?;
        let TypeDefKind::Struct { fields, .. } = &struct_def.kind else {
            unreachable!();
        };
        let struct_llvm_type = llvm_mem_type(self.program, type_id)?;
        for (index, field) in fields.iter().enumerate() {
            if !type_needs_rc_retain(self.program, field.type_id) {
                continue;
            }
            let field_ptr = self.next_temp("rfield");
            self.emit_line(format_args!(
                "  {field_ptr} = getelementptr inbounds {struct_llvm_type}, ptr {ptr}, i32 0, i32 {index}"
            ));
            self.emit_rc_retain_value(&field_ptr, field.type_id)?;
        }
        Ok(())
    }

    fn emit_drop_optional(
        &mut self,
        ptr: &str,
        opt_type_id: TypeId,
        inner_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        if !type_needs_drop(self.program, inner_type_id) {
            return Ok(());
        }
        let opt_llvm_type = llvm_mem_type(self.program, opt_type_id)?;
        let tag_ptr = self.next_temp("dopt_tagp");
        let tag_val = self.next_temp("dopt_tag");
        let is_some = self.next_temp("dopt_some");
        let some_label = self.next_label("opt_drop_some");
        let done_label = self.next_label("opt_drop_done");
        // Field 0 of `{ i8, T }` is the presence tag; field 1 is the payload.
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_llvm_type}, ptr {ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  {tag_val} = load i8, ptr {tag_ptr}"));
        self.emit_line(format_args!("  {is_some} = icmp ne i8 {tag_val}, 0"));
        self.emit_line(format_args!(
            "  br i1 {is_some}, label %{some_label}, label %{done_label}"
        ));
        self.emit_line(format_args!("{some_label}:"));
        let payload_ptr = self.next_temp("dopt_valp");
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {opt_llvm_type}, ptr {ptr}, i32 0, i32 1"
        ));
        self.emit_drop_value(&payload_ptr, inner_type_id)?;
        self.emit_line(format_args!("  br label %{done_label}"));
        self.emit_line(format_args!("{done_label}:"));
        Ok(())
    }

    fn emit_drop_struct(
        &mut self,
        ptr: &str,
        struct_type_id: TypeId,
        def_id: u32,
    ) -> Result<(), LlvmCodegenError> {
        let type_def = lookup_struct_def(self.program, def_id)?;
        let TypeDefKind::Struct {
            fields,
            destructor,
            parent_destructors,
            ..
        } = &type_def.kind
        else {
            unreachable!();
        };

        if let Some(dtor_fid) = *destructor {
            self.emit_dtor_call(dtor_fid, ptr)?;
        }
        for &parent_dtor_fid in parent_destructors {
            self.emit_dtor_call(parent_dtor_fid, ptr)?;
        }

        let struct_llvm_type = llvm_mem_type(self.program, struct_type_id)?;
        for (field_index, field) in fields.iter().enumerate().rev() {
            if !type_needs_drop(self.program, field.type_id) {
                continue;
            }
            let field_ptr = self.next_temp("dfld");
            // Compute the field address via `getelementptr` in reverse field
            // order so owned sub-resources tear down in LIFO order.
            self.emit_line(format_args!(
                "  {field_ptr} = getelementptr inbounds {struct_llvm_type}, ptr {ptr}, i32 0, i32 {field_index}"
            ));
            self.emit_drop_value(&field_ptr, field.type_id)?;
        }
        Ok(())
    }

    fn emit_drop_fixed_array(
        &mut self,
        ptr: &str,
        arr_type_id: TypeId,
        elem_type_id: TypeId,
        length: i64,
    ) -> Result<(), LlvmCodegenError> {
        if length <= 0 || !type_needs_drop(self.program, elem_type_id) {
            return Ok(());
        }
        let arr_ty = llvm_mem_type(self.program, arr_type_id)?;
        let idx_slot = self.emit_entry_alloca("dfix_i", "i64", None);
        let hdr_lbl = self.next_label("dfix_hdr");
        let body_lbl = self.next_label("dfix_body");
        let done_lbl = self.next_label("dfix_done");
        self.emit_line(format_args!("  store i64 {}, ptr {idx_slot}", length - 1));
        self.emit_line(format_args!("  br label %{hdr_lbl}"));
        self.emit_line(format_args!("{hdr_lbl}:"));
        let idx = self.next_temp("dfix_cur");
        let cond = self.next_temp("dfix_cond");
        self.emit_line(format_args!("  {idx} = load i64, ptr {idx_slot}"));
        self.emit_line(format_args!("  {cond} = icmp sge i64 {idx}, 0"));
        self.emit_line(format_args!(
            "  br i1 {cond}, label %{body_lbl}, label %{done_lbl}"
        ));
        self.emit_line(format_args!("{body_lbl}:"));
        let elem_ptr = self.next_temp("dfix_ep");
        self.emit_line(format_args!(
            "  {elem_ptr} = getelementptr inbounds {arr_ty}, ptr {ptr}, i64 0, i64 {idx}"
        ));
        self.emit_drop_value(&elem_ptr, elem_type_id)?;
        let next = self.next_temp("dfix_next");
        self.emit_line(format_args!("  {next} = sub i64 {idx}, 1"));
        self.emit_line(format_args!("  store i64 {next}, ptr {idx_slot}"));
        self.emit_line(format_args!("  br label %{hdr_lbl}"));
        self.emit_line(format_args!("{done_lbl}:"));
        Ok(())
    }

    fn emit_retain_fixed_array(
        &mut self,
        ptr: &str,
        arr_type_id: TypeId,
        elem_type_id: TypeId,
        length: i64,
    ) -> Result<(), LlvmCodegenError> {
        if length <= 0 || !type_needs_rc_retain(self.program, elem_type_id) {
            return Ok(());
        }
        let arr_ty = llvm_mem_type(self.program, arr_type_id)?;
        let idx_slot = self.emit_entry_alloca("rfix_i", "i64", None);
        let hdr_lbl = self.next_label("rfix_hdr");
        let body_lbl = self.next_label("rfix_body");
        let done_lbl = self.next_label("rfix_done");
        self.emit_line(format_args!("  store i64 0, ptr {idx_slot}"));
        self.emit_line(format_args!("  br label %{hdr_lbl}"));
        self.emit_line(format_args!("{hdr_lbl}:"));
        let idx = self.next_temp("rfix_cur");
        let cond = self.next_temp("rfix_cond");
        self.emit_line(format_args!("  {idx} = load i64, ptr {idx_slot}"));
        self.emit_line(format_args!("  {cond} = icmp slt i64 {idx}, {length}"));
        self.emit_line(format_args!(
            "  br i1 {cond}, label %{body_lbl}, label %{done_lbl}"
        ));
        self.emit_line(format_args!("{body_lbl}:"));
        let elem_ptr = self.next_temp("rfix_ep");
        self.emit_line(format_args!(
            "  {elem_ptr} = getelementptr inbounds {arr_ty}, ptr {ptr}, i64 0, i64 {idx}"
        ));
        self.emit_rc_retain_value(&elem_ptr, elem_type_id)?;
        let next = self.next_temp("rfix_next");
        self.emit_line(format_args!("  {next} = add i64 {idx}, 1"));
        self.emit_line(format_args!("  store i64 {next}, ptr {idx_slot}"));
        self.emit_line(format_args!("  br label %{hdr_lbl}"));
        self.emit_line(format_args!("{done_lbl}:"));
        Ok(())
    }

    fn emit_dtor_call(&mut self, func_id: u32, self_ptr: &str) -> Result<(), LlvmCodegenError> {
        let dtor_func = self
            .program
            .functions
            .get(func_id as usize)
            .ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!("invalid destructor FuncId {func_id}"))
            })?;
        let dtor_symbol = func_symbol(dtor_func);
        self.emit_line(format_args!("  call void {dtor_symbol}(ptr {self_ptr})"));
        Ok(())
    }
}
