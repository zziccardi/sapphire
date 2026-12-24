//! LLVM 18 lowering for Phase 4B `Array`, `FixedArray`, and `Map` intrinsics.

use sapphire_mir::{BlockId, Lvalue, MirType, Operand, TypeId};

use super::FunctionCodegen;
use crate::emitter::llvm_mem_type;
use crate::error::LlvmCodegenError;

impl FunctionCodegen<'_> {
    /// Returns `(ptr_ssa, inner_type_id)` for a borrowed collection operand.
    pub(super) fn emit_borrowed_collection_ptr(
        &mut self,
        operand: &Operand,
    ) -> Result<(String, TypeId), LlvmCodegenError> {
        let value = self.emit_operand(operand)?;
        if matches!(operand, Operand::Borrow { .. } | Operand::BorrowVar { .. }) {
            return Ok((value.ssa, value.type_id));
        }
        let MirType::Borrow { inner, .. } = *self.mir_type(value.type_id)? else {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "expected borrowed collection operand, got {:?}",
                self.mir_type(value.type_id)?
            )));
        };
        Ok((value.ssa, inner))
    }

    /// Loads the `*mut SpArrayHeader` or `*mut SpMapHeader` handle from a borrowed slot.
    fn load_collection_handle(
        &mut self,
        operand: &Operand,
    ) -> Result<(String, TypeId), LlvmCodegenError> {
        let (slot_ptr, inner_id) = self.emit_borrowed_collection_ptr(operand)?;
        let handle = self.next_temp("chandle");
        self.emit_line(format_args!("  {handle} = load ptr, ptr {slot_ptr}"));
        Ok((handle, inner_id))
    }

    /// Spills an arbitrary MIR operand value onto a stack slot and returns `(ptr, type_id)`.
    pub(super) fn spill_operand_to_stack(
        &mut self,
        operand: &Operand,
    ) -> Result<(String, TypeId), LlvmCodegenError> {
        let value = self.emit_operand(operand)?;
        let mem_type = llvm_mem_type(self.program, value.type_id)?;
        let slot = self.next_temp("cspill");
        self.emit_line(format_args!("  {slot} = alloca {mem_type}"));
        self.store_ssa_to_ptr(&value.ssa, &slot, value.type_id)?;
        Ok((slot, value.type_id))
    }

    /// Dispatches Phase 4B `Array.*` and `Map.*` intrinsics.
    pub(super) fn try_emit_collection_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
        next_block: BlockId,
    ) -> Result<bool, LlvmCodegenError> {
        let handled = if name.starts_with("Array.") {
            self.emit_array_intrinsic(name, args, dest)?
        } else if name.starts_with("Map.") {
            self.emit_map_intrinsic(name, args, dest)?
        } else {
            false
        };
        if handled {
            self.emit_line(format_args!("  br label %bb{next_block}"));
        }
        Ok(handled)
    }

    fn emit_array_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "Array.init" => self.emit_array_init(args, dest)?,
            "Array.from_fixed" => self.emit_array_from_fixed(args, dest)?,
            "Array.size" => self.emit_array_query("@sp_array_size", "i64", args, dest)?,
            "Array.empty" => self.emit_array_query("@sp_array_empty", "i1", args, dest)?,
            "Array.push" => self.emit_array_push(args, dest)?,
            "Array.pop" => self.emit_array_pop(args, dest)?,
            "Array.get_checked" => self.emit_array_get_checked(args, dest)?,
            "Array.get" => self.emit_array_get_opt(args, dest)?,
            "Array.first" => self.emit_array_first_last(true, args, dest)?,
            "Array.last" => self.emit_array_first_last(false, args, dest)?,
            "Array.set" => self.emit_array_set(args)?,
            "Array.elem_ptr" => self.emit_array_elem_ptr_const(args, dest)?,
            "Array.elem_ptr_mut" => self.emit_array_elem_ptr_mut(args, dest)?,
            "Array.get_ptr_mut" => self.emit_array_get_ptr_mut(args, dest)?,
            "Array.insert" => self.emit_array_insert(args, dest)?,
            "Array.remove" => self.emit_array_remove(args, dest)?,
            "Array.clear" => self.emit_array_clear(args)?,
            "Array.contains" => self.emit_array_contains(args, dest)?,
            "Array.swap" => self.emit_array_swap(args)?,
            "Array.slice" => self.emit_array_slice(args, dest)?,
            "Array.reverse" => self.emit_array_reverse(args, dest)?,
            "Array.sort" => self.emit_array_sort(args, dest)?,
            "Array.sort_by" => self.emit_array_sort_by(args, dest)?,
            "Array.join" => self.emit_array_join(args, dest)?,
            "Array.eq" => self.emit_array_eq(args, dest)?,
            _ => return Ok(false),
        }
        Ok(true)
    }

    fn emit_map_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "Map.init" => self.emit_map_init(args, dest)?,
            "Map.size" => self.emit_map_query("@sp_map_size", "i64", args, dest)?,
            "Map.empty" => self.emit_map_query("@sp_map_empty", "i1", args, dest)?,
            "Map.contains" => self.emit_map_contains(args, dest)?,
            "Map.get" => self.emit_map_get_opt(args, dest)?,
            "Map.get_checked" => self.emit_map_get_checked(args, dest)?,
            "Map.elem_ptr_mut" => self.emit_map_elem_ptr_mut(args, dest)?,
            "Map.get_ptr_mut" => self.emit_map_get_ptr_mut(args, dest)?,
            "Map.insert" => self.emit_map_insert("@sp_map_insert", args, dest)?,
            "Map.get_or_insert" => self.emit_map_insert("@sp_map_get_or_insert", args, dest)?,
            "Map.remove" => self.emit_map_remove(args, dest)?,
            "Map.clear" => self.emit_map_clear(args)?,
            "Map.keys" => self.emit_map_query("@sp_map_keys", "ptr", args, dest)?,
            "Map.values" => self.emit_map_query("@sp_map_values", "ptr", args, dest)?,
            "Map.ensure_unique" => self.emit_map_ensure_unique(args)?,
            "Map.iter_next_index" => self.emit_map_iter_next_index(args, dest)?,
            "Map.entry_key" => self.emit_map_entry_read("@sp_map_entry_key", args, dest)?,
            "Map.entry_val" => self.emit_map_entry_read("@sp_map_entry_val", args, dest)?,
            "Map.entry_val_ptr" => self.emit_map_entry_val_ptr_const(args, dest)?,
            "Map.entry_val_ptr_mut" => self.emit_map_entry_val_ptr_mut(args, dest)?,
            "Map.eq" => self.emit_map_eq(args, dest)?,
            _ => return Ok(false),
        }
        Ok(true)
    }

    fn emit_array_init(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let MirType::Array { elem } = *self.mir_type(dest_type_id)? else {
            return Err(LlvmCodegenError::InvalidMirRef(
                "Array.init destination must be Array<T>".to_string(),
            ));
        };
        let type_desc = self.type_descs.intern(self.program, elem, self.pool)?;
        let handle = self.next_temp("arr_init");
        if args.is_empty() {
            self.emit_line(format_args!(
                "  {handle} = call ptr @sp_array_new(ptr {type_desc}, i64 0)"
            ));
        } else {
            let elem_ty = llvm_mem_type(self.program, elem)?;
            let count = args.len();
            let buf = self.next_temp("arr_buf");
            self.emit_line(format_args!("  {buf} = alloca [{count} x {elem_ty}]"));
            for (idx, arg) in args.iter().enumerate() {
                let val = self.emit_operand(arg)?;
                let slot = self.next_temp("arr_el");
                self.emit_line(format_args!(
                    "  {slot} = getelementptr inbounds [{count} x {elem_ty}], ptr {buf}, i64 0, i64 {idx}"
                ));
                self.store_ssa_to_ptr(&val.ssa, &slot, elem)?;
            }
            self.emit_line(format_args!(
                "  {handle} = call ptr @sp_array_from_raw(ptr {type_desc}, ptr {buf}, i64 {count}, i1 false)"
            ));
        }
        self.store_ssa_to_ptr(&handle, &dest_ptr, dest_type_id)
    }

    fn emit_array_from_fixed(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (fixed_ptr, fixed_id) = self.emit_borrowed_collection_ptr(&args[0])?;
        let MirType::FixedArray { elem, length } = *self.mir_type(fixed_id)? else {
            return Err(LlvmCodegenError::InvalidMirRef(
                "Array.from_fixed expects borrowed FixedArray".to_string(),
            ));
        };
        let type_desc = self.type_descs.intern(self.program, elem, self.pool)?;
        let handle = self.next_temp("arr_ff");
        self.emit_line(format_args!(
            "  {handle} = call ptr @sp_array_from_raw(ptr {type_desc}, ptr {fixed_ptr}, i64 {length}, i1 true)"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&handle, &dest_ptr, dest_type_id)
    }

    fn emit_array_query(
        &mut self,
        symbol: &str,
        ret_ty: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(&args[0])?;
        let res = self.next_temp("aq");
        self.emit_line(format_args!(
            "  {res} = call {ret_ty} {symbol}(ptr {handle})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_array_push(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let (elem_ptr, _) = self.spill_operand_to_stack(&args[1])?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let out_arg = if self.is_void(dest_type_id) {
            "null"
        } else {
            dest_ptr.as_str()
        };
        self.emit_line(format_args!(
            "  call void @sp_array_push(ptr {arr_slot}, ptr {elem_ptr}, ptr {out_arg})"
        ));
        Ok(())
    }

    fn emit_array_pop(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let opt_ty = llvm_mem_type(self.program, dest_type_id)?;
        let payload_ptr = self.next_temp("pop_valp");
        let tag_ptr = self.next_temp("pop_tagp");
        let ok = self.next_temp("pop_ok");
        let tag_byte = self.next_temp("pop_tagb");
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {ok} = call i1 @sp_array_pop(ptr {arr_slot}, ptr {payload_ptr})"
        ));
        self.emit_line(format_args!("  {tag_byte} = zext i1 {ok} to i8"));
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  store i8 {tag_byte}, ptr {tag_ptr}"));
        Ok(())
    }

    fn emit_array_get_checked(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let (dest_ptr, _) = self.emit_lvalue_ptr(dest)?;
        self.emit_line(format_args!(
            "  call void @sp_array_get_checked(ptr {handle}, i64 {}, ptr {dest_ptr})",
            idx.ssa
        ));
        Ok(())
    }

    fn emit_array_get_opt(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (recv_ptr, recv_id) = self.emit_borrowed_collection_ptr(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let opt_ty = llvm_mem_type(self.program, dest_type_id)?;
        let payload_ptr = self.next_temp("aget_valp");
        let tag_ptr = self.next_temp("aget_tagp");
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 0"
        ));

        if let MirType::FixedArray { elem, length } = *self.mir_type(recv_id)? {
            let arr_ty = llvm_mem_type(self.program, recv_id)?;
            let ge0 = self.next_temp("fget_ge0");
            let lt_len = self.next_temp("fget_lt");
            let in_bounds = self.next_temp("fget_ok");
            let ok_lbl = self.next_label("fget_hit");
            let miss_lbl = self.next_label("fget_miss");
            let done_lbl = self.next_label("fget_done");
            self.emit_line(format_args!("  {ge0} = icmp sge i64 {}, 0", idx.ssa));
            self.emit_line(format_args!(
                "  {lt_len} = icmp slt i64 {}, {length}",
                idx.ssa
            ));
            self.emit_line(format_args!("  {in_bounds} = and i1 {ge0}, {lt_len}"));
            self.emit_line(format_args!(
                "  br i1 {in_bounds}, label %{ok_lbl}, label %{miss_lbl}"
            ));
            self.emit_line(format_args!("{ok_lbl}:"));
            let elem_ptr = self.next_temp("fget_ep");
            self.emit_line(format_args!(
                "  {elem_ptr} = getelementptr inbounds {arr_ty}, ptr {recv_ptr}, i64 0, i64 {}",
                idx.ssa
            ));
            self.emit_rc_retain_value(&elem_ptr, elem)?;
            let loaded = self.load_ssa_from_ptr(&elem_ptr, elem)?;
            self.store_ssa_to_ptr(&loaded, &payload_ptr, elem)?;
            self.emit_line(format_args!("  store i8 1, ptr {tag_ptr}"));
            self.emit_line(format_args!("  br label %{done_lbl}"));
            self.emit_line(format_args!("{miss_lbl}:"));
            self.emit_line(format_args!("  store i8 0, ptr {tag_ptr}"));
            self.emit_line(format_args!("  br label %{done_lbl}"));
            self.emit_line(format_args!("{done_lbl}:"));
            return Ok(());
        }

        let handle = self.next_temp("aget_h");
        let ok = self.next_temp("aget_ok");
        let tag_byte = self.next_temp("aget_tagb");
        self.emit_line(format_args!("  {handle} = load ptr, ptr {recv_ptr}"));
        self.emit_line(format_args!(
            "  {ok} = call i1 @sp_array_get_opt(ptr {handle}, i64 {}, ptr {payload_ptr})",
            idx.ssa
        ));
        self.emit_line(format_args!("  {tag_byte} = zext i1 {ok} to i8"));
        self.emit_line(format_args!("  store i8 {tag_byte}, ptr {tag_ptr}"));
        Ok(())
    }

    fn emit_array_first_last(
        &mut self,
        is_first: bool,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (recv_ptr, recv_id) = self.emit_borrowed_collection_ptr(&args[0])?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let opt_ty = llvm_mem_type(self.program, dest_type_id)?;
        let payload_ptr = self.next_temp("afl_valp");
        let tag_ptr = self.next_temp("afl_tagp");
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        if let MirType::FixedArray { elem, length } = *self.mir_type(recv_id)? {
            if length == 0 {
                self.emit_line(format_args!("  store i8 0, ptr {tag_ptr}"));
                return Ok(());
            }
            let arr_ty = llvm_mem_type(self.program, recv_id)?;
            let idx = if is_first { 0 } else { length - 1 };
            let elem_ptr = self.next_temp("ffl_ep");
            self.emit_line(format_args!(
                "  {elem_ptr} = getelementptr inbounds {arr_ty}, ptr {recv_ptr}, i64 0, i64 {idx}"
            ));
            self.emit_rc_retain_value(&elem_ptr, elem)?;
            let loaded = self.load_ssa_from_ptr(&elem_ptr, elem)?;
            self.store_ssa_to_ptr(&loaded, &payload_ptr, elem)?;
            self.emit_line(format_args!("  store i8 1, ptr {tag_ptr}"));
            return Ok(());
        }
        let handle = self.next_temp("afl_h");
        let ok = self.next_temp("afl_ok");
        let tag_byte = self.next_temp("afl_tagb");
        let sym = if is_first {
            "@sp_array_first"
        } else {
            "@sp_array_last"
        };
        self.emit_line(format_args!("  {handle} = load ptr, ptr {recv_ptr}"));
        self.emit_line(format_args!(
            "  {ok} = call i1 {sym}(ptr {handle}, ptr {payload_ptr})"
        ));
        self.emit_line(format_args!("  {tag_byte} = zext i1 {ok} to i8"));
        self.emit_line(format_args!("  store i8 {tag_byte}, ptr {tag_ptr}"));
        Ok(())
    }

    fn emit_array_set(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let (elem_ptr, _) = self.spill_operand_to_stack(&args[2])?;
        self.emit_line(format_args!(
            "  call void @sp_array_set_checked(ptr {arr_slot}, i64 {}, ptr {elem_ptr})",
            idx.ssa
        ));
        Ok(())
    }

    fn emit_array_elem_ptr_const(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let arr_hdr = self.next_temp("aepc_h");
        let ptr_res = self.next_temp("aepc");
        self.emit_line(format_args!("  {arr_hdr} = load ptr, ptr {arr_slot}"));
        self.emit_line(format_args!(
            "  {ptr_res} = call ptr @sp_array_elem_ptr_const(ptr {arr_hdr}, i64 {})",
            idx.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&ptr_res, &dest_ptr, dest_type_id)
    }

    fn emit_array_elem_ptr_mut(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let ptr_res = self.next_temp("aep");
        self.emit_line(format_args!(
            "  {ptr_res} = call ptr @sp_array_elem_ptr_mut(ptr {arr_slot}, i64 {})",
            idx.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&ptr_res, &dest_ptr, dest_type_id)
    }

    fn emit_array_get_ptr_mut(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let raw_ptr = self.next_temp("agpm");
        self.emit_line(format_args!(
            "  {raw_ptr} = call ptr @sp_array_get_ptr_mut(ptr {arr_slot}, i64 {})",
            idx.ssa
        ));
        self.store_nullable_ptr_as_optional(&raw_ptr, dest)
    }

    pub(super) fn store_nullable_ptr_as_optional(
        &mut self,
        raw_ptr: &str,
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (dest_ptr, _) = self.emit_lvalue_ptr(dest)?;
        let is_non_null = self.next_temp("ptr_nn");
        let tag_byte = self.next_temp("ptr_tagb");
        let tag_ptr = self.next_temp("ptr_tagp");
        let val_ptr = self.next_temp("ptr_valp");
        self.emit_line(format_args!(
            "  {is_non_null} = icmp ne ptr {raw_ptr}, null"
        ));
        self.emit_line(format_args!("  {tag_byte} = zext i1 {is_non_null} to i8"));
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {{ i8, ptr }}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  store i8 {tag_byte}, ptr {tag_ptr}"));
        self.emit_line(format_args!(
            "  {val_ptr} = getelementptr inbounds {{ i8, ptr }}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!("  store ptr {raw_ptr}, ptr {val_ptr}"));
        Ok(())
    }

    fn emit_array_insert(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let (elem_ptr, _) = self.spill_operand_to_stack(&args[2])?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let out_arg = if self.is_void(dest_type_id) {
            "null"
        } else {
            dest_ptr.as_str()
        };
        self.emit_line(format_args!(
            "  call void @sp_array_insert(ptr {arr_slot}, i64 {}, ptr {elem_ptr}, ptr {out_arg})",
            idx.ssa
        ));
        Ok(())
    }

    fn emit_array_remove(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let opt_ty = llvm_mem_type(self.program, dest_type_id)?;
        let payload_ptr = self.next_temp("arem_valp");
        let tag_ptr = self.next_temp("arem_tagp");
        let ok = self.next_temp("arem_ok");
        let tag_byte = self.next_temp("arem_tagb");
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {ok} = call i1 @sp_array_remove(ptr {arr_slot}, i64 {}, ptr {payload_ptr})",
            idx.ssa
        ));
        self.emit_line(format_args!("  {tag_byte} = zext i1 {ok} to i8"));
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_ty}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  store i8 {tag_byte}, ptr {tag_ptr}"));
        Ok(())
    }

    fn emit_array_clear(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        self.emit_line(format_args!("  call void @sp_array_clear(ptr {arr_slot})"));
        Ok(())
    }

    fn emit_array_contains(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (recv_ptr, recv_id) = self.emit_borrowed_collection_ptr(&args[0])?;
        let (elem_ptr, _) = self.emit_borrowed_collection_ptr(&args[1])?;
        let res = self.next_temp("acont");
        if let MirType::FixedArray { elem, length } = *self.mir_type(recv_id)? {
            let type_desc = self.type_descs.intern(self.program, elem, self.pool)?;
            self.emit_line(format_args!(
                "  {res} = call i1 @sp_raw_array_contains(ptr {type_desc}, ptr {recv_ptr}, i64 {length}, ptr {elem_ptr})"
            ));
        } else {
            let handle = self.next_temp("acont_h");
            self.emit_line(format_args!("  {handle} = load ptr, ptr {recv_ptr}"));
            self.emit_line(format_args!(
                "  {res} = call i1 @sp_array_contains(ptr {handle}, ptr {elem_ptr})"
            ));
        }
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_array_swap(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let (recv_ptr, recv_id) = self.emit_borrowed_collection_ptr(&args[0])?;
        let idx_i = self.emit_operand(&args[1])?;
        let idx_j = self.emit_operand(&args[2])?;
        if let MirType::FixedArray { elem, length } = *self.mir_type(recv_id)? {
            let type_desc = self.type_descs.intern(self.program, elem, self.pool)?;
            self.emit_line(format_args!(
                "  call void @sp_raw_array_swap(ptr {type_desc}, ptr {recv_ptr}, i64 {length}, i64 {}, i64 {})",
                idx_i.ssa, idx_j.ssa
            ));
        } else {
            self.emit_line(format_args!(
                "  call void @sp_array_swap(ptr {recv_ptr}, i64 {}, i64 {})",
                idx_i.ssa, idx_j.ssa
            ));
        }
        Ok(())
    }

    fn emit_array_slice(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (recv_ptr, recv_id) = self.emit_borrowed_collection_ptr(&args[0])?;
        let start = self.emit_operand(&args[1])?;
        let end_opt = self.emit_operand(&args[2])?;
        let tag_byte = self.next_temp("aslice_tb");
        let has_end = self.next_temp("aslice_has");
        let end_val = self.next_temp("aslice_end");
        let res = self.next_temp("aslice_res");
        self.emit_line(format_args!(
            "  {tag_byte} = extractvalue {{ i8, i64 }} {}, 0",
            end_opt.ssa
        ));
        self.emit_line(format_args!("  {has_end} = icmp ne i8 {tag_byte}, 0"));
        self.emit_line(format_args!(
            "  {end_val} = extractvalue {{ i8, i64 }} {}, 1",
            end_opt.ssa
        ));
        if let MirType::FixedArray { elem, length } = *self.mir_type(recv_id)? {
            let type_desc = self.type_descs.intern(self.program, elem, self.pool)?;
            self.emit_line(format_args!(
                "  {res} = call ptr @sp_raw_array_slice(ptr {type_desc}, ptr {recv_ptr}, i64 {length}, i64 {}, i1 {has_end}, i64 {end_val})",
                start.ssa
            ));
        } else {
            let handle = self.next_temp("aslice_h");
            self.emit_line(format_args!("  {handle} = load ptr, ptr {recv_ptr}"));
            self.emit_line(format_args!(
                "  {res} = call ptr @sp_array_slice(ptr {handle}, i64 {}, i1 {has_end}, i64 {end_val})",
                start.ssa
            ));
        }
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_array_reverse(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (arr_slot, recv_id) = self.emit_borrowed_collection_ptr(&args[0])?;
        let in_place = self.emit_operand(&args[1])?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        if let MirType::FixedArray { elem, length } = *self.mir_type(recv_id)? {
            let type_desc = self.type_descs.intern(self.program, elem, self.pool)?;
            let ip_lbl = self.next_label("frev_ip");
            let cp_lbl = self.next_label("frev_cp");
            let done_lbl = self.next_label("frev_done");
            self.emit_line(format_args!(
                "  br i1 {}, label %{ip_lbl}, label %{cp_lbl}",
                in_place.ssa
            ));
            self.emit_line(format_args!("{ip_lbl}:"));
            self.emit_line(format_args!(
                "  call void @sp_raw_array_reverse(ptr {type_desc}, ptr {arr_slot}, i64 {length})"
            ));
            self.emit_rc_retain_value(&arr_slot, recv_id)?;
            let rev_val = self.load_ssa_from_ptr(&arr_slot, recv_id)?;
            self.store_ssa_to_ptr(&rev_val, &dest_ptr, dest_type_id)?;
            self.emit_line(format_args!("  br label %{done_lbl}"));
            self.emit_line(format_args!("{cp_lbl}:"));
            self.emit_rc_retain_value(&arr_slot, recv_id)?;
            let orig_val = self.load_ssa_from_ptr(&arr_slot, recv_id)?;
            self.store_ssa_to_ptr(&orig_val, &dest_ptr, dest_type_id)?;
            self.emit_line(format_args!(
                "  call void @sp_raw_array_reverse(ptr {type_desc}, ptr {dest_ptr}, i64 {length})"
            ));
            self.emit_line(format_args!("  br label %{done_lbl}"));
            self.emit_line(format_args!("{done_lbl}:"));
            return Ok(());
        }
        let res = self.next_temp("arev");
        self.emit_line(format_args!(
            "  {res} = call ptr @sp_array_reverse(ptr {arr_slot}, i1 {})",
            in_place.ssa
        ));
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_array_sort(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let reverse = self.emit_operand(&args[1])?;
        let in_place = self.emit_operand(&args[2])?;
        let res = self.next_temp("asort");
        self.emit_line(format_args!(
            "  {res} = call ptr @sp_array_sort(ptr {arr_slot}, i1 {}, i1 {})",
            reverse.ssa, in_place.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_array_join(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (recv_ptr, recv_id) = self.emit_borrowed_collection_ptr(&args[0])?;
        let sep_opt_ptr = self.emit_operand(&args[1])?;
        let tag_ptr = self.next_temp("ajoin_tp");
        let tag_byte = self.next_temp("ajoin_tb");
        let has_sep = self.next_temp("ajoin_has");
        let sep_valp = self.next_temp("ajoin_vp");
        let sep_handle = self.next_temp("ajoin_sep");
        let res = self.next_temp("ajoin_res");
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {{ i8, ptr }}, ptr {}, i32 0, i32 0",
            sep_opt_ptr.ssa
        ));
        self.emit_line(format_args!("  {tag_byte} = load i8, ptr {tag_ptr}"));
        self.emit_line(format_args!("  {has_sep} = icmp ne i8 {tag_byte}, 0"));
        self.emit_line(format_args!(
            "  {sep_valp} = getelementptr inbounds {{ i8, ptr }}, ptr {}, i32 0, i32 1",
            sep_opt_ptr.ssa
        ));
        self.emit_line(format_args!("  {sep_handle} = load ptr, ptr {sep_valp}"));
        if let MirType::FixedArray { elem, length } = *self.mir_type(recv_id)? {
            let type_desc = self.type_descs.intern(self.program, elem, self.pool)?;
            self.emit_line(format_args!(
                "  {res} = call ptr @sp_raw_array_join(ptr {type_desc}, ptr {recv_ptr}, i64 {length}, i1 {has_sep}, ptr {sep_handle})"
            ));
        } else {
            let handle = self.next_temp("ajoin_h");
            self.emit_line(format_args!("  {handle} = load ptr, ptr {recv_ptr}"));
            self.emit_line(format_args!(
                "  {res} = call ptr @sp_array_join(ptr {handle}, i1 {has_sep}, ptr {sep_handle})"
            ));
        }
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_array_eq(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (lhs, _) = self.load_collection_handle(&args[0])?;
        let (rhs, _) = self.load_collection_handle(&args[1])?;
        let res = self.next_temp("aeq");
        self.emit_line(format_args!(
            "  {res} = call i1 @sp_array_eq(ptr {lhs}, ptr {rhs})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    // ---- Map intrinsics -----------------------------------------------------

    fn emit_map_init(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let MirType::Map { key, value } = *self.mir_type(dest_type_id)? else {
            return Err(LlvmCodegenError::InvalidMirRef(
                "Map.init destination must be Map<K, V>".to_string(),
            ));
        };
        let key_desc = self.type_descs.intern(self.program, key, self.pool)?;
        let val_desc = self.type_descs.intern(self.program, value, self.pool)?;
        let pair_count = args.len() / 2;
        let handle = self.next_temp("map_init");
        self.emit_line(format_args!(
            "  {handle} = call ptr @sp_map_new(ptr {key_desc}, ptr {val_desc}, i64 {pair_count})"
        ));
        self.store_ssa_to_ptr(&handle, &dest_ptr, dest_type_id)?;
        for pair in args.as_chunks::<2>().0 {
            let (k_ptr, _) = self.spill_operand_to_stack(&pair[0])?;
            let (v_ptr, _) = self.spill_operand_to_stack(&pair[1])?;
            self.emit_line(format_args!(
                "  call void @sp_map_insert(ptr {dest_ptr}, ptr {k_ptr}, ptr {v_ptr}, ptr null)"
            ));
        }
        Ok(())
    }

    fn emit_map_query(
        &mut self,
        symbol: &str,
        ret_ty: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(&args[0])?;
        let res = self.next_temp("mq");
        self.emit_line(format_args!(
            "  {res} = call {ret_ty} {symbol}(ptr {handle})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_map_contains(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(&args[0])?;
        let (key_ptr, _) = self.emit_borrowed_collection_ptr(&args[1])?;
        let res = self.next_temp("mcont");
        self.emit_line(format_args!(
            "  {res} = call i1 @sp_map_contains(ptr {handle}, ptr {key_ptr})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_map_get_opt(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(&args[0])?;
        let (key_ptr, _) = self.emit_borrowed_collection_ptr(&args[1])?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let opt_ty = llvm_mem_type(self.program, dest_type_id)?;
        let payload_ptr = self.next_temp("mget_vp");
        let tag_ptr = self.next_temp("mget_tp");
        let ok = self.next_temp("mget_ok");
        let tag_byte = self.next_temp("mget_tb");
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

    fn emit_map_get_checked(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(&args[0])?;
        let (key_ptr, _) = self.emit_borrowed_collection_ptr(&args[1])?;
        let (dest_ptr, _) = self.emit_lvalue_ptr(dest)?;
        self.emit_line(format_args!(
            "  call void @sp_map_get_checked(ptr {handle}, ptr {key_ptr}, ptr {dest_ptr})"
        ));
        Ok(())
    }

    fn emit_map_elem_ptr_mut(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let (key_ptr, _) = self.emit_borrowed_collection_ptr(&args[1])?;
        let res = self.next_temp("mep");
        self.emit_line(format_args!(
            "  {res} = call ptr @sp_map_elem_ptr_mut(ptr {map_slot}, ptr {key_ptr})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_map_get_ptr_mut(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let (key_ptr, _) = self.emit_borrowed_collection_ptr(&args[1])?;
        let raw_ptr = self.next_temp("mgpm");
        self.emit_line(format_args!(
            "  {raw_ptr} = call ptr @sp_map_get_ptr_mut(ptr {map_slot}, ptr {key_ptr})"
        ));
        self.store_nullable_ptr_as_optional(&raw_ptr, dest)
    }

    fn emit_map_insert(
        &mut self,
        symbol: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let (key_ptr, _) = self.spill_operand_to_stack(&args[1])?;
        let (val_ptr, _) = self.spill_operand_to_stack(&args[2])?;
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

    fn emit_map_remove(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let (key_ptr, _) = self.emit_borrowed_collection_ptr(&args[1])?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let opt_ty = llvm_mem_type(self.program, dest_type_id)?;
        let payload_ptr = self.next_temp("mrem_vp");
        let tag_ptr = self.next_temp("mrem_tp");
        let ok = self.next_temp("mrem_ok");
        let tag_byte = self.next_temp("mrem_tb");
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

    fn emit_map_clear(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        self.emit_line(format_args!("  call void @sp_map_clear(ptr {map_slot})"));
        Ok(())
    }

    fn emit_map_ensure_unique(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        self.emit_line(format_args!(
            "  call void @sp_map_ensure_unique(ptr {map_slot})"
        ));
        Ok(())
    }

    fn emit_map_iter_next_index(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(&args[0])?;
        let start = self.emit_operand(&args[1])?;
        let res = self.next_temp("midx");
        self.emit_line(format_args!(
            "  {res} = call i64 @sp_map_iter_next_index(ptr {handle}, i64 {})",
            start.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_map_entry_read(
        &mut self,
        symbol: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (handle, _) = self.load_collection_handle(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let (dest_ptr, _) = self.emit_lvalue_ptr(dest)?;
        self.emit_line(format_args!(
            "  call void {symbol}(ptr {handle}, i64 {}, ptr {dest_ptr})",
            idx.ssa
        ));
        Ok(())
    }

    fn emit_map_entry_val_ptr_const(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_hdr, _) = self.load_collection_handle(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let res = self.next_temp("mevpc");
        self.emit_line(format_args!(
            "  {res} = call ptr @sp_map_entry_val_ptr_const(ptr {map_hdr}, i64 {})",
            idx.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_map_entry_val_ptr_mut(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (map_slot, _) = self.emit_borrowed_collection_ptr(&args[0])?;
        let idx = self.emit_operand(&args[1])?;
        let res = self.next_temp("mevp");
        self.emit_line(format_args!(
            "  {res} = call ptr @sp_map_entry_val_ptr_mut(ptr {map_slot}, i64 {})",
            idx.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_map_eq(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (lhs, _) = self.load_collection_handle(&args[0])?;
        let (rhs, _) = self.load_collection_handle(&args[1])?;
        let res = self.next_temp("meq");
        self.emit_line(format_args!(
            "  {res} = call i1 @sp_map_eq(ptr {lhs}, ptr {rhs})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }
}
