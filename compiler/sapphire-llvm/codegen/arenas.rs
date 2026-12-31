//! LLVM 18 lowering for Phase 5C lexical `Arena`s, `proto` `CoW` delegation,
//! `clone`, and recursive `explicit_copy` (`copy val`) dispatch.

use sapphire_mir::{BlockId, ConstValue, Lvalue, MirType, Operand, TypeDefKind, TypeId};

use super::FunctionCodegen;
use crate::emitter::{func_symbol, llvm_mem_type, llvm_ssa_type};
use crate::error::LlvmCodegenError;
use crate::layout::{compute_proto_payload_layout, lookup_struct_def};
use crate::type_desc::type_needs_deep_explicit_copy;

impl FunctionCodegen<'_> {
    /// Dispatches Phase 5C `Arena*` and `Proto*` intrinsics.
    pub(super) fn try_emit_arena_or_proto_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
        next_block: BlockId,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "ArenaInit" => self.emit_arena_init(dest)?,
            "ArenaReset" => self.emit_arena_reset(args)?,
            "ProtoAlloc" => self.emit_proto_alloc(args, dest)?,
            "ProtoFieldPtr" => {
                self.emit_proto_field_ptr("@sp_proto_field_ptr_const", args, dest)?;
            }
            "ProtoFieldPtrMut" => {
                self.emit_proto_field_ptr("@sp_proto_field_ptr_mut", args, dest)?;
            }
            "ProtoSetField" => self.emit_proto_set_field(args)?,
            "ProtoGetParent" => self.emit_proto_get_parent(args, dest)?,
            _ => return Ok(false),
        }
        self.emit_line(format_args!("  br label %bb{next_block}"));
        Ok(true)
    }

    fn emit_arena_init(&mut self, dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let handle = self.next_temp("arena_init");
        self.emit_line(format_args!("  {handle} = call ptr @sp_arena_init()"));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&handle, &dest_ptr, dest_type_id)
    }

    fn emit_arena_reset(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let (slot_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "ArenaReset")?)?;
        let handle = self.next_temp("arena_h");
        self.emit_line(format_args!("  {handle} = load ptr, ptr {slot_ptr}"));
        self.emit_line(format_args!("  call void @sp_arena_reset(ptr {handle})"));
        Ok(())
    }

    fn emit_proto_alloc(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let MirType::Proto { def_id } = *self.mir_type(dest_type_id)? else {
            return Err(LlvmCodegenError::InvalidMirRef(
                "ProtoAlloc destination must have ProtoType".to_string(),
            ));
        };
        let (arena_slot, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "ProtoAlloc")?)?;
        let arena_handle = self.next_temp("proto_arena");
        self.emit_line(format_args!(
            "  {arena_handle} = load ptr, ptr {arena_slot}"
        ));

        let (payload_layout, field_offsets) =
            compute_proto_payload_layout(self.program, def_id, self.type_descs.target())?;
        let pdesc_sym = self
            .type_descs
            .intern_proto_desc(self.program, def_id, self.pool)?;

        let init_ptr = if payload_layout.size == 0 {
            "null".to_string()
        } else {
            let buf_ty = format!("[{} x i8]", payload_layout.size);
            let buf_ptr =
                self.emit_entry_alloca("proto_init", &buf_ty, Some(payload_layout.align.max(1)));
            let field_args = args.get(1..).unwrap_or(&[]);
            for (field_op, (offset, field_tid)) in field_args.iter().zip(field_offsets.iter()) {
                let val = self.emit_operand(field_op)?;
                let field_ptr = self.next_temp("pf_init");
                self.emit_line(format_args!(
                    "  {field_ptr} = getelementptr inbounds i8, ptr {buf_ptr}, i64 {offset}"
                ));
                self.store_ssa_to_ptr(&val.ssa, &field_ptr, *field_tid)?;
            }
            buf_ptr
        };

        let proto_handle = self.next_temp("proto_new");
        self.emit_line(format_args!(
            "  {proto_handle} = call ptr @sp_proto_alloc(ptr {arena_handle}, ptr {pdesc_sym}, ptr {init_ptr})"
        ));
        self.store_ssa_to_ptr(&proto_handle, &dest_ptr, dest_type_id)
    }

    fn emit_proto_field_ptr(
        &mut self,
        symbol: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (slot_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, symbol)?)?;
        let field_idx = extract_const_field_index(Self::require_arg(args, 1, symbol)?)?;
        let proto_handle = self.next_temp("proto_h");
        let field_ptr = self.next_temp("proto_fp");
        self.emit_line(format_args!("  {proto_handle} = load ptr, ptr {slot_ptr}"));
        self.emit_line(format_args!(
            "  {field_ptr} = call ptr {symbol}(ptr {proto_handle}, i32 {field_idx})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&field_ptr, &dest_ptr, dest_type_id)
    }

    fn emit_proto_set_field(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let (slot_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "ProtoSetField")?)?;
        let field_idx = extract_const_field_index(Self::require_arg(args, 1, "ProtoSetField")?)?;
        let proto_handle = self.next_temp("proto_sh");
        self.emit_line(format_args!("  {proto_handle} = load ptr, ptr {slot_ptr}"));
        let val = self.emit_operand(Self::require_arg(args, 2, "ProtoSetField")?)?;
        let val_ptr = if self.is_void(val.type_id) {
            "null".to_string()
        } else {
            let mem_ty = llvm_mem_type(self.program, val.type_id)?;
            let spill = self.emit_entry_alloca("proto_set", &mem_ty, None);
            self.store_ssa_to_ptr(&val.ssa, &spill, val.type_id)?;
            spill
        };
        self.emit_line(format_args!(
            "  call void @sp_proto_set_field(ptr {proto_handle}, i32 {field_idx}, ptr {val_ptr})"
        ));
        Ok(())
    }

    fn emit_proto_get_parent(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (slot_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "ProtoGetParent")?)?;
        let proto_handle = self.next_temp("proto_ph");
        let parent_ptr = self.next_temp("proto_par");
        self.emit_line(format_args!("  {proto_handle} = load ptr, ptr {slot_ptr}"));
        self.emit_line(format_args!(
            "  {parent_ptr} = call ptr @sp_proto_get_parent(ptr {proto_handle})"
        ));
        self.store_nullable_ptr_as_optional(&parent_ptr, dest)
    }

    /// Emits `Rvalue::CloneProto` into `dest_ptr` via `@sp_proto_clone`.
    pub(super) fn emit_clone_proto(
        &mut self,
        proto: &Operand,
        arena: Option<&Lvalue>,
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let proto_val = self.emit_operand(proto)?;
        let arena_handle = if let Some(arena_lv) = arena {
            let (arena_slot, _) = self.emit_lvalue_ptr(arena_lv)?;
            let handle = self.next_temp("clone_arena");
            self.emit_line(format_args!("  {handle} = load ptr, ptr {arena_slot}"));
            handle
        } else {
            "null".to_string()
        };
        let cloned = self.next_temp("proto_clone");
        self.emit_line(format_args!(
            "  {cloned} = call ptr @sp_proto_clone(ptr {}, ptr {arena_handle})",
            proto_val.ssa
        ));
        self.store_ssa_to_ptr(&cloned, dest_ptr, dest_type_id)
    }

    /// Deep-copies `src_ptr: *const T` into `dest_ptr: *mut T`, invoking custom
    /// `__copy__()` hooks and `@sp_ref_copy` recursively while preserving
    /// prototype handle identity.
    pub(super) fn emit_explicit_copy_ptr(
        &mut self,
        src_ptr: &str,
        dest_ptr: &str,
        type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        if !type_needs_deep_explicit_copy(self.program, type_id) {
            self.emit_rc_retain_value(src_ptr, type_id)?;
            let loaded = self.load_ssa_from_ptr(src_ptr, type_id)?;
            return self.store_ssa_to_ptr(&loaded, dest_ptr, type_id);
        }
        match self.mir_type(type_id)?.clone() {
            MirType::Ref { inner } => {
                let handle = self.next_temp("cp_ref_h");
                let copied = self.next_temp("cp_ref");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {src_ptr}"));
                if type_needs_deep_explicit_copy(self.program, inner) {
                    let copy_thunk = self.type_descs.intern_deep_copy_elem_thunk(
                        self.program,
                        inner,
                        self.pool,
                    )?;
                    self.emit_line(format_args!(
                        "  {copied} = call ptr @sp_ref_deep_copy(ptr {handle}, ptr {copy_thunk})"
                    ));
                } else {
                    self.emit_line(format_args!(
                        "  {copied} = call ptr @sp_ref_copy(ptr {handle})"
                    ));
                }
                self.store_ssa_to_ptr(&copied, dest_ptr, type_id)
            }
            MirType::Array { elem } => {
                let copy_thunk =
                    self.type_descs
                        .intern_deep_copy_elem_thunk(self.program, elem, self.pool)?;
                let handle = self.next_temp("cp_arr_h");
                let copied = self.next_temp("cp_arr");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {src_ptr}"));
                self.emit_line(format_args!(
                    "  {copied} = call ptr @sp_array_deep_copy(ptr {handle}, ptr {copy_thunk})"
                ));
                self.store_ssa_to_ptr(&copied, dest_ptr, type_id)
            }
            MirType::Map { value, .. } => {
                let copy_thunk =
                    self.type_descs
                        .intern_deep_copy_elem_thunk(self.program, value, self.pool)?;
                let handle = self.next_temp("cp_map_h");
                let copied = self.next_temp("cp_map");
                self.emit_line(format_args!("  {handle} = load ptr, ptr {src_ptr}"));
                self.emit_line(format_args!(
                    "  {copied} = call ptr @sp_map_deep_copy(ptr {handle}, ptr {copy_thunk})"
                ));
                self.store_ssa_to_ptr(&copied, dest_ptr, type_id)
            }
            MirType::Struct { def_id } => {
                self.emit_explicit_copy_struct(def_id, src_ptr, dest_ptr, type_id)
            }
            MirType::Optional { inner } => {
                self.emit_explicit_copy_optional(inner, src_ptr, dest_ptr, type_id)
            }
            MirType::FixedArray { elem, length } => {
                self.emit_explicit_copy_fixed_array(elem, length, src_ptr, dest_ptr, type_id)
            }
            _ => {
                self.emit_rc_retain_value(src_ptr, type_id)?;
                let loaded = self.load_ssa_from_ptr(src_ptr, type_id)?;
                self.store_ssa_to_ptr(&loaded, dest_ptr, type_id)
            }
        }
    }

    fn emit_explicit_copy_struct(
        &mut self,
        def_id: u32,
        src_ptr: &str,
        dest_ptr: &str,
        struct_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let type_def = lookup_struct_def(self.program, def_id)?;
        let TypeDefKind::Struct {
            fields, copy_hook, ..
        } = &type_def.kind
        else {
            unreachable!();
        };
        if let Some(copy_func_id) = *copy_hook {
            let copy_func = self
                .program
                .functions
                .iter()
                .find(|func| func.id == copy_func_id)
                .ok_or_else(|| {
                    LlvmCodegenError::InvalidMirRef(format!(
                        "invalid copy_hook FuncId {copy_func_id}"
                    ))
                })?;
            let copy_symbol = func_symbol(copy_func);
            let return_type = llvm_ssa_type(self.program, struct_type_id)?;
            let copied = self.next_temp("copy");
            self.emit_line(format_args!(
                "  {copied} = call {return_type} {copy_symbol}(ptr {src_ptr})"
            ));
            return self.store_ssa_to_ptr(&copied, dest_ptr, struct_type_id);
        }
        let struct_ty = llvm_mem_type(self.program, struct_type_id)?;
        let field_tids: Vec<TypeId> = fields.iter().map(|f| f.type_id).collect();
        for (i, field_tid) in field_tids.into_iter().enumerate() {
            let fs = self.next_temp("cps_src");
            let fd = self.next_temp("cps_dst");
            self.emit_line(format_args!(
                "  {fs} = getelementptr inbounds {struct_ty}, ptr {src_ptr}, i32 0, i32 {i}"
            ));
            self.emit_line(format_args!(
                "  {fd} = getelementptr inbounds {struct_ty}, ptr {dest_ptr}, i32 0, i32 {i}"
            ));
            self.emit_explicit_copy_ptr(&fs, &fd, field_tid)?;
        }
        Ok(())
    }

    fn emit_explicit_copy_optional(
        &mut self,
        inner: TypeId,
        src_ptr: &str,
        dest_ptr: &str,
        opt_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let opt_ty = llvm_mem_type(self.program, opt_type_id)?;
        let src_tag_p = self.next_temp("cpo_stp");
        let dst_tag_p = self.next_temp("cpo_dtp");
        let tag = self.next_temp("cpo_tag");
        let has_val = self.next_temp("cpo_has");
        let some_lbl = self.next_label("cpo_some");
        let none_lbl = self.next_label("cpo_none");
        let done_lbl = self.next_label("cpo_done");
        self.emit_line(format_args!(
            "  {src_tag_p} = getelementptr inbounds {opt_ty}, ptr {src_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!(
            "  {dst_tag_p} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  {tag} = load i8, ptr {src_tag_p}"));
        self.emit_line(format_args!("  {has_val} = icmp ne i8 {tag}, 0"));
        self.emit_line(format_args!(
            "  br i1 {has_val}, label %{some_lbl}, label %{none_lbl}"
        ));
        self.emit_line(format_args!("{some_lbl}:"));
        self.emit_line(format_args!("  store i8 {tag}, ptr {dst_tag_p}"));
        let src_val_p = self.next_temp("cpo_svp");
        let dst_val_p = self.next_temp("cpo_dvp");
        self.emit_line(format_args!(
            "  {src_val_p} = getelementptr inbounds {opt_ty}, ptr {src_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {dst_val_p} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_explicit_copy_ptr(&src_val_p, &dst_val_p, inner)?;
        self.emit_line(format_args!("  br label %{done_lbl}"));
        self.emit_line(format_args!("{none_lbl}:"));
        self.emit_line(format_args!(
            "  store {opt_ty} zeroinitializer, ptr {dest_ptr}"
        ));
        self.emit_line(format_args!("  br label %{done_lbl}"));
        self.emit_line(format_args!("{done_lbl}:"));
        Ok(())
    }

    fn emit_explicit_copy_fixed_array(
        &mut self,
        elem: TypeId,
        length: i64,
        src_ptr: &str,
        dest_ptr: &str,
        arr_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        if length <= 0 {
            return Ok(());
        }
        let arr_ty = llvm_mem_type(self.program, arr_type_id)?;
        let idx_slot = self.emit_entry_alloca("cpfa_i", "i64", None);
        let hdr_lbl = self.next_label("cpfa_hdr");
        let body_lbl = self.next_label("cpfa_body");
        let done_lbl = self.next_label("cpfa_done");
        self.emit_line(format_args!("  store i64 0, ptr {idx_slot}"));
        self.emit_line(format_args!("  br label %{hdr_lbl}"));
        self.emit_line(format_args!("{hdr_lbl}:"));
        let idx = self.next_temp("cpfa_cur");
        let cond = self.next_temp("cpfa_cond");
        self.emit_line(format_args!("  {idx} = load i64, ptr {idx_slot}"));
        self.emit_line(format_args!("  {cond} = icmp slt i64 {idx}, {length}"));
        self.emit_line(format_args!(
            "  br i1 {cond}, label %{body_lbl}, label %{done_lbl}"
        ));
        self.emit_line(format_args!("{body_lbl}:"));
        let es = self.next_temp("cpfa_s");
        let ed = self.next_temp("cpfa_d");
        self.emit_line(format_args!(
            "  {es} = getelementptr inbounds {arr_ty}, ptr {src_ptr}, i64 0, i64 {idx}"
        ));
        self.emit_line(format_args!(
            "  {ed} = getelementptr inbounds {arr_ty}, ptr {dest_ptr}, i64 0, i64 {idx}"
        ));
        self.emit_explicit_copy_ptr(&es, &ed, elem)?;
        let next = self.next_temp("cpfa_next");
        self.emit_line(format_args!("  {next} = add i64 {idx}, 1"));
        self.emit_line(format_args!("  store i64 {next}, ptr {idx_slot}"));
        self.emit_line(format_args!("  br label %{hdr_lbl}"));
        self.emit_line(format_args!("{done_lbl}:"));
        Ok(())
    }
}

fn extract_const_field_index(operand: &Operand) -> Result<u32, LlvmCodegenError> {
    let Operand::Const {
        value: ConstValue::Int { value },
        ..
    } = operand
    else {
        return Err(LlvmCodegenError::InvalidMirRef(
            "Proto field intrinsic expects constant integer field index".to_string(),
        ));
    };
    u32::try_from(*value).map_err(|_| {
        LlvmCodegenError::InvalidMirRef(format!("Proto field index {value} out of u32 range"))
    })
}
