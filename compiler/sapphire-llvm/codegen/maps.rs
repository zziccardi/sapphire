//! LLVM 18 IR lowering for `Map<K, V>` intrinsics.

use sapphire_mir::{Lvalue, MirType, Operand};

use crate::emitter::llvm_mem_type;
use crate::error::LlvmCodegenError;

use super::FunctionCodegen;

impl FunctionCodegen<'_> {
    pub(super) fn emit_map_init(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let MirType::Map { key, value } = *self.mir_type(dest_type_id)? else {
            return Err(LlvmCodegenError::InvalidMirRef(
                "Map.init destination must be Map<K, V>".to_string(),
            ));
        };
        let key_desc = self.type_descs.intern(self.program, key, self.pool)?;
        let val_desc = self.type_descs.intern(self.program, value, self.pool)?;
        if !args.len().is_multiple_of(2) {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "Map.init expects an even number of key/value args, got {}",
                args.len()
            )));
        }
        let pair_count = args.len() / 2;
        let handle = self.next_temp("map_init");
        self.emit_line(format_args!(
            "  {handle} = call ptr @sp_map_new(ptr {key_desc}, ptr {val_desc}, i64 {pair_count})"
        ));
        self.store_ssa_to_ptr(&handle, &dest_ptr, dest_type_id)?;
        for [key_op, val_op] in args.as_chunks::<2>().0 {
            let (k_ptr, _) = self.spill_operand_to_stack(key_op)?;
            let (v_ptr, _) = self.spill_operand_to_stack(val_op)?;
            self.emit_line(format_args!(
                "  call void @sp_map_insert(ptr {dest_ptr}, ptr {k_ptr}, ptr {v_ptr}, ptr null)"
            ));
        }
        Ok(())
    }

    pub(super) fn emit_map_query(
        &mut self,
        symbol: &str,
        ret_ty: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(Self::require_arg(args, 0, symbol)?)?;
        let res = self.next_temp("mq");
        self.emit_line(format_args!(
            "  {res} = call {ret_ty} {symbol}(ptr {handle})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    pub(super) fn emit_map_contains(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) =
            self.load_collection_handle(Self::require_arg(args, 0, "Map.contains")?)?;
        let (key_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 1, "Map.contains")?)?;
        let res = self.next_temp("mcont");
        self.emit_line(format_args!(
            "  {res} = call i1 @sp_map_contains(ptr {handle}, ptr {key_ptr})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    pub(super) fn emit_map_get_opt(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(Self::require_arg(args, 0, "Map.get")?)?;
        let (key_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 1, "Map.get")?)?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let opt_ty = llvm_mem_type(self.program, dest_type_id)?;
        let payload_ptr = self.next_temp("mget_vp");
        let tag_ptr = self.next_temp("mget_tp");
        let ok = self.next_temp("mget_ok");
        let tag_byte = self.next_temp("mget_tb");
        self.emit_line(format_args!(
            "  store {opt_ty} zeroinitializer, ptr {dest_ptr}"
        ));
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {ok} = call i1 @sp_map_get_opt(ptr {handle}, ptr {key_ptr}, ptr {payload_ptr})"
        ));
        self.emit_line(format_args!("  {tag_byte} = zext i1 {ok} to i8"));
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  store i8 {tag_byte}, ptr {tag_ptr}"));
        Ok(())
    }

    pub(super) fn emit_map_get_checked(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) =
            self.load_collection_handle(Self::require_arg(args, 0, "Map.get_checked")?)?;
        let (key_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 1, "Map.get_checked")?)?;
        let (dest_ptr, _) = self.emit_lvalue_ptr(dest)?;
        self.emit_line(format_args!(
            "  call void @sp_map_get_checked(ptr {handle}, ptr {key_ptr}, ptr {dest_ptr})"
        ));
        Ok(())
    }

    pub(super) fn emit_map_elem_ptr_mut(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "Map.elem_ptr_mut")?)?;
        let (key_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 1, "Map.elem_ptr_mut")?)?;
        let res = self.next_temp("mep");
        self.emit_line(format_args!(
            "  {res} = call ptr @sp_map_elem_ptr_mut(ptr {map_slot}, ptr {key_ptr})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    pub(super) fn emit_map_get_ptr_mut(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "Map.get_ptr_mut")?)?;
        let (key_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 1, "Map.get_ptr_mut")?)?;
        let raw_ptr = self.next_temp("mgpm");
        self.emit_line(format_args!(
            "  {raw_ptr} = call ptr @sp_map_get_ptr_mut(ptr {map_slot}, ptr {key_ptr})"
        ));
        self.store_nullable_ptr_as_optional(&raw_ptr, dest)
    }

    pub(super) fn emit_map_insert(
        &mut self,
        symbol: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, symbol)?)?;
        let (key_ptr, _) = self.spill_operand_to_stack(Self::require_arg(args, 1, symbol)?)?;
        let (val_ptr, _) = self.spill_operand_to_stack(Self::require_arg(args, 2, symbol)?)?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let out_arg = if self.is_void(dest_type_id) {
            "null"
        } else {
            dest_ptr.as_str()
        };
        self.emit_line(format_args!(
            "  call void {symbol}(ptr {map_slot}, ptr {key_ptr}, ptr {val_ptr}, ptr {out_arg})"
        ));
        Ok(())
    }

    pub(super) fn emit_map_remove(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "Map.remove")?)?;
        let (key_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 1, "Map.remove")?)?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let opt_ty = llvm_mem_type(self.program, dest_type_id)?;
        let payload_ptr = self.next_temp("mrem_vp");
        let tag_ptr = self.next_temp("mrem_tp");
        let ok = self.next_temp("mrem_ok");
        let tag_byte = self.next_temp("mrem_tb");
        self.emit_line(format_args!(
            "  store {opt_ty} zeroinitializer, ptr {dest_ptr}"
        ));
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {ok} = call i1 @sp_map_remove(ptr {map_slot}, ptr {key_ptr}, ptr {payload_ptr})"
        ));
        self.emit_line(format_args!("  {tag_byte} = zext i1 {ok} to i8"));
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  store i8 {tag_byte}, ptr {tag_ptr}"));
        Ok(())
    }

    pub(super) fn emit_map_clear(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "Map.clear")?)?;
        self.emit_line(format_args!("  call void @sp_map_clear(ptr {map_slot})"));
        Ok(())
    }

    pub(super) fn emit_map_ensure_unique(
        &mut self,
        args: &[Operand],
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "Map.ensure_unique")?)?;
        self.emit_line(format_args!(
            "  call void @sp_map_ensure_unique(ptr {map_slot})"
        ));
        Ok(())
    }

    pub(super) fn emit_map_iter_next_index(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) =
            self.load_collection_handle(Self::require_arg(args, 0, "Map.iter_next_index")?)?;
        let start = self.emit_operand(Self::require_arg(args, 1, "Map.iter_next_index")?)?;
        let res = self.next_temp("midx");
        self.emit_line(format_args!(
            "  {res} = call i64 @sp_map_iter_next_index(ptr {handle}, i64 {})",
            start.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    pub(super) fn emit_map_entry_read(
        &mut self,
        symbol: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(Self::require_arg(args, 0, symbol)?)?;
        let idx = self.emit_operand(Self::require_arg(args, 1, symbol)?)?;
        let (dest_ptr, _) = self.emit_lvalue_ptr(dest)?;
        self.emit_line(format_args!(
            "  call void {symbol}(ptr {handle}, i64 {}, ptr {dest_ptr})",
            idx.ssa
        ));
        Ok(())
    }

    pub(super) fn emit_map_entry_val_ptr_const(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_hdr, _) =
            self.load_collection_handle(Self::require_arg(args, 0, "Map.entry_val_ptr")?)?;
        let idx = self.emit_operand(Self::require_arg(args, 1, "Map.entry_val_ptr")?)?;
        let res = self.next_temp("mevpc");
        self.emit_line(format_args!(
            "  {res} = call ptr @sp_map_entry_val_ptr_const(ptr {map_hdr}, i64 {})",
            idx.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    pub(super) fn emit_map_entry_val_ptr_mut(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) = self.emit_borrowed_collection_ptr(Self::require_arg(
            args,
            0,
            "Map.entry_val_ptr_mut",
        )?)?;
        let idx = self.emit_operand(Self::require_arg(args, 1, "Map.entry_val_ptr_mut")?)?;
        let res = self.next_temp("mevp");
        self.emit_line(format_args!(
            "  {res} = call ptr @sp_map_entry_val_ptr_mut(ptr {map_slot}, i64 {})",
            idx.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    pub(super) fn emit_map_eq(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (lhs, _) = self.load_collection_handle(Self::require_arg(args, 0, "Map.eq")?)?;
        let (rhs, _) = self.load_collection_handle(Self::require_arg(args, 1, "Map.eq")?)?;
        let res = self.next_temp("meq");
        self.emit_line(format_args!(
            "  {res} = call i1 @sp_map_eq(ptr {lhs}, ptr {rhs})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }
}
