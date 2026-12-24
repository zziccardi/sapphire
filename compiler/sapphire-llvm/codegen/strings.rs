//! LLVM 18 lowering for Phase 4A `String`, `FormatValue`, and `Print` intrinsics.

use sapphire_mir::{BlockId, Lvalue, MirType, Operand, TypeId};

use super::FunctionCodegen;
use crate::emitter::{is_string_backed_enum, llvm_mem_type};
use crate::error::LlvmCodegenError;

impl FunctionCodegen<'_> {
    /// Evaluates a borrowed or direct `String` operand to its `*const SpStringHeader`.
    pub(super) fn emit_sp_string_handle(
        &mut self,
        operand: &Operand,
    ) -> Result<String, LlvmCodegenError> {
        let value = self.emit_operand(operand)?;
        let is_indirect = matches!(operand, Operand::Borrow { .. } | Operand::BorrowVar { .. })
            || matches!(self.mir_type(value.type_id)?, MirType::Borrow { .. });
        if is_indirect {
            let loaded = self.next_temp("sptr");
            self.emit_line(format_args!("  {loaded} = load ptr, ptr {}", value.ssa));
            Ok(loaded)
        } else {
            Ok(value.ssa)
        }
    }

    /// Dispatches Phase 4A string, formatting, and `Print` intrinsics.
    ///
    /// Returns `Ok(true)` if `name` was handled, `Ok(false)` otherwise.
    pub(super) fn try_emit_string_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
        next_block: BlockId,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "StringConcat" => self.emit_str_binary_ret_str("@sp_string_concat", args, dest)?,
            "String.eq" => self.emit_str_binary_ret_i1("@sp_string_eq", args, dest)?,
            "String.cmp" => self.emit_str_binary_ret_i64("@sp_string_cmp", args, dest)?,
            "String.contains" => self.emit_str_binary_ret_i1("@sp_string_contains", args, dest)?,
            "String.starts_with" => {
                self.emit_str_binary_ret_i1("@sp_string_starts_with", args, dest)?;
            }
            "String.ends_with" => {
                self.emit_str_binary_ret_i1("@sp_string_ends_with", args, dest)?;
            }
            "String.size" => self.emit_str_unary("@sp_string_size", "i64", args, dest)?,
            "String.empty" => self.emit_str_unary("@sp_string_empty", "i1", args, dest)?,
            "String.upper" => self.emit_str_unary("@sp_string_upper", "ptr", args, dest)?,
            "String.lower" => self.emit_str_unary("@sp_string_lower", "ptr", args, dest)?,
            "String.strip" => self.emit_str_strip(args, dest)?,
            "String.split" => self.emit_str_split(args, dest)?,
            "String.slice" => self.emit_str_slice(args, dest)?,
            "String.find" => self.emit_str_find(args, dest)?,
            "String.to_int" => self.emit_str_to_int(args, dest)?,
            "String.to_float" => self.emit_str_to_float(args, dest)?,
            "String.to_bool" => self.emit_str_to_bool(args, dest)?,
            "FormatValue" => self.emit_format_value(args, dest)?,
            "Print" => self.emit_print_string(args)?,
            _ => return Ok(false),
        }
        self.emit_line(format_args!("  br label %bb{next_block}"));
        Ok(true)
    }

    fn emit_str_unary(
        &mut self,
        symbol: &str,
        ret_llvm_type: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let arg = args.first().ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("{symbol} expects 1 argument"))
        })?;
        let handle = self.emit_sp_string_handle(arg)?;
        let result = self.next_temp("sres");
        self.emit_line(format_args!(
            "  {result} = call {ret_llvm_type} {symbol}(ptr {handle})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&result, &dest_ptr, dest_type_id)
    }

    fn emit_str_binary_ret_str(
        &mut self,
        symbol: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        self.emit_str_binary(symbol, "ptr", args, dest)
    }

    fn emit_str_binary_ret_i1(
        &mut self,
        symbol: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        self.emit_str_binary(symbol, "i1", args, dest)
    }

    fn emit_str_binary_ret_i64(
        &mut self,
        symbol: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        self.emit_str_binary(symbol, "i64", args, dest)
    }

    fn emit_str_binary(
        &mut self,
        symbol: &str,
        ret_llvm_type: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        if args.len() < 2 {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "{symbol} expects 2 arguments"
            )));
        }
        let lhs = self.emit_sp_string_handle(&args[0])?;
        let rhs = self.emit_sp_string_handle(&args[1])?;
        let result = self.next_temp("sres");
        self.emit_line(format_args!(
            "  {result} = call {ret_llvm_type} {symbol}(ptr {lhs}, ptr {rhs})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&result, &dest_ptr, dest_type_id)
    }

    fn emit_str_strip(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        if args.len() < 2 {
            return Err(LlvmCodegenError::InvalidMirRef(
                "String.strip expects 2 arguments".to_string(),
            ));
        }
        let text_handle = self.emit_sp_string_handle(&args[0])?;
        let chars_opt = self.emit_operand(&args[1])?;
        // `args[1]` is `borrow String?`, whose slot holds `{ i8, ptr }`.
        let tag_ptr = self.next_temp("strip_tagp");
        let tag_byte = self.next_temp("strip_tagb");
        let has_chars = self.next_temp("strip_has");
        let val_ptr = self.next_temp("strip_valp");
        let raw_chars = self.next_temp("strip_raw");
        let chars_handle = self.next_temp("strip_chars");
        let result = self.next_temp("strip_res");
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {{ i8, ptr }}, ptr {}, i32 0, i32 0",
            chars_opt.ssa
        ));
        self.emit_line(format_args!("  {tag_byte} = load i8, ptr {tag_ptr}"));
        self.emit_line(format_args!("  {has_chars} = icmp ne i8 {tag_byte}, 0"));
        self.emit_line(format_args!(
            "  {val_ptr} = getelementptr inbounds {{ i8, ptr }}, ptr {}, i32 0, i32 1",
            chars_opt.ssa
        ));
        self.emit_line(format_args!("  {raw_chars} = load ptr, ptr {val_ptr}"));
        self.emit_line(format_args!(
            "  {chars_handle} = select i1 {has_chars}, ptr {raw_chars}, ptr null"
        ));
        self.emit_line(format_args!(
            "  {result} = call ptr @sp_string_strip(ptr {text_handle}, i1 {has_chars}, ptr {chars_handle})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&result, &dest_ptr, dest_type_id)
    }

    fn emit_str_split(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        if args.len() < 2 {
            return Err(LlvmCodegenError::InvalidMirRef(
                "String.split expects 2 arguments".to_string(),
            ));
        }
        let text_handle = self.emit_sp_string_handle(&args[0])?;
        let sep_opt = self.emit_operand(&args[1])?;
        let tag_ptr = self.next_temp("split_tagp");
        let tag_byte = self.next_temp("split_tagb");
        let has_sep = self.next_temp("split_has");
        let val_ptr = self.next_temp("split_valp");
        let raw_sep = self.next_temp("split_raw");
        let sep_handle = self.next_temp("split_sep");
        let result = self.next_temp("split_res");
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {{ i8, ptr }}, ptr {}, i32 0, i32 0",
            sep_opt.ssa
        ));
        self.emit_line(format_args!("  {tag_byte} = load i8, ptr {tag_ptr}"));
        self.emit_line(format_args!("  {has_sep} = icmp ne i8 {tag_byte}, 0"));
        self.emit_line(format_args!(
            "  {val_ptr} = getelementptr inbounds {{ i8, ptr }}, ptr {}, i32 0, i32 1",
            sep_opt.ssa
        ));
        self.emit_line(format_args!("  {raw_sep} = load ptr, ptr {val_ptr}"));
        self.emit_line(format_args!(
            "  {sep_handle} = select i1 {has_sep}, ptr {raw_sep}, ptr null"
        ));
        self.emit_line(format_args!(
            "  {result} = call ptr @sp_string_split(ptr {text_handle}, i1 {has_sep}, ptr {sep_handle})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&result, &dest_ptr, dest_type_id)
    }

    fn emit_str_slice(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        if args.len() < 3 {
            return Err(LlvmCodegenError::InvalidMirRef(
                "String.slice expects 3 arguments".to_string(),
            ));
        }
        let text_handle = self.emit_sp_string_handle(&args[0])?;
        let start_val = self.emit_operand(&args[1])?;
        let end_opt = self.emit_operand(&args[2])?;
        let tag_byte = self.next_temp("slice_tagb");
        let has_end = self.next_temp("slice_has");
        let raw_end = self.next_temp("slice_raw");
        let end_val = self.next_temp("slice_end");
        let result = self.next_temp("slice_res");
        self.emit_line(format_args!(
            "  {tag_byte} = extractvalue {{ i8, i64 }} {}, 0",
            end_opt.ssa
        ));
        self.emit_line(format_args!("  {has_end} = icmp ne i8 {tag_byte}, 0"));
        self.emit_line(format_args!(
            "  {raw_end} = extractvalue {{ i8, i64 }} {}, 1",
            end_opt.ssa
        ));
        self.emit_line(format_args!(
            "  {end_val} = select i1 {has_end}, i64 {raw_end}, i64 0"
        ));
        self.emit_line(format_args!(
            "  {result} = call ptr @sp_string_slice(ptr {text_handle}, i64 {}, i1 {has_end}, i64 {end_val})",
            start_val.ssa
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&result, &dest_ptr, dest_type_id)
    }

    fn emit_str_find(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        if args.len() < 4 {
            return Err(LlvmCodegenError::InvalidMirRef(
                "String.find expects 4 arguments".to_string(),
            ));
        }
        let text_handle = self.emit_sp_string_handle(&args[0])?;
        let sub_handle = self.emit_sp_string_handle(&args[1])?;
        let start_val = self.emit_operand(&args[2])?;
        let rev_val = self.emit_operand(&args[3])?;
        let (dest_ptr, _dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let tag_ptr = self.next_temp("find_tagp");
        let val_ptr = self.next_temp("find_valp");
        let found_idx = self.next_temp("find_idx");
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {{ i8, i64 }}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!(
            "  {val_ptr} = getelementptr inbounds {{ i8, i64 }}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {found_idx} = call i64 @sp_string_find(ptr {text_handle}, ptr {sub_handle}, i64 {}, i1 {}, ptr {tag_ptr})",
            start_val.ssa, rev_val.ssa
        ));
        self.emit_line(format_args!("  store i64 {found_idx}, ptr {val_ptr}"));
        Ok(())
    }

    fn emit_str_to_int(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        if args.len() < 2 {
            return Err(LlvmCodegenError::InvalidMirRef(
                "String.to_int expects 2 arguments".to_string(),
            ));
        }
        let text_handle = self.emit_sp_string_handle(&args[0])?;
        let radix_val = self.emit_operand(&args[1])?;
        let (dest_ptr, _) = self.emit_lvalue_ptr(dest)?;
        let tag_ptr = self.next_temp("toint_tagp");
        let val_ptr = self.next_temp("toint_valp");
        let parsed = self.next_temp("toint_val");
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {{ i8, i64 }}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!(
            "  {val_ptr} = getelementptr inbounds {{ i8, i64 }}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {parsed} = call i64 @sp_string_to_int(ptr {text_handle}, i64 {}, ptr {tag_ptr})",
            radix_val.ssa
        ));
        self.emit_line(format_args!("  store i64 {parsed}, ptr {val_ptr}"));
        Ok(())
    }

    fn emit_str_to_float(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let arg = args.first().ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef("String.to_float expects 1 argument".to_string())
        })?;
        let text_handle = self.emit_sp_string_handle(arg)?;
        let (dest_ptr, _) = self.emit_lvalue_ptr(dest)?;
        let tag_ptr = self.next_temp("toflt_tagp");
        let val_ptr = self.next_temp("toflt_valp");
        let parsed = self.next_temp("toflt_val");
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {{ i8, double }}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!(
            "  {val_ptr} = getelementptr inbounds {{ i8, double }}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {parsed} = call double @sp_string_to_float(ptr {text_handle}, ptr {tag_ptr})"
        ));
        self.emit_line(format_args!("  store double {parsed}, ptr {val_ptr}"));
        Ok(())
    }

    fn emit_str_to_bool(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let arg = args.first().ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef("String.to_bool expects 1 argument".to_string())
        })?;
        let text_handle = self.emit_sp_string_handle(arg)?;
        let (dest_ptr, _) = self.emit_lvalue_ptr(dest)?;
        let tag_ptr = self.next_temp("tobool_tagp");
        let val_ptr = self.next_temp("tobool_valp");
        let parsed = self.next_temp("tobool_val");
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {{ i8, i8 }}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!(
            "  {val_ptr} = getelementptr inbounds {{ i8, i8 }}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.emit_line(format_args!(
            "  {parsed} = call i8 @sp_string_to_bool(ptr {text_handle}, ptr {tag_ptr})"
        ));
        self.emit_line(format_args!("  store i8 {parsed}, ptr {val_ptr}"));
        Ok(())
    }

    fn emit_print_string(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let arg = args.first().ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef("Print expects 1 argument".to_string())
        })?;
        let handle = self.emit_sp_string_handle(arg)?;
        self.emit_line(format_args!("  call void @sp_print_string(ptr {handle})"));
        Ok(())
    }

    fn emit_format_value(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let arg = args.first().ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef("FormatValue expects 1 argument".to_string())
        })?;
        let value = self.emit_operand(arg)?;
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let is_indirect = matches!(arg, Operand::Borrow { .. } | Operand::BorrowVar { .. })
            || matches!(self.mir_type(value.type_id)?, MirType::Borrow { .. });
        let actual_type_id = match self.mir_type(value.type_id)? {
            MirType::Borrow { inner, .. } => *inner,
            _ => value.type_id,
        };
        let owned_non_borrow = !is_indirect && !matches!(arg, Operand::Const { .. });
        self.emit_format_typed_into(
            &value.ssa,
            is_indirect,
            owned_non_borrow,
            actual_type_id,
            &dest_ptr,
            dest_type_id,
        )
    }

    fn emit_format_typed_into(
        &mut self,
        ssa: &str,
        is_indirect: bool,
        owned_non_borrow: bool,
        type_id: TypeId,
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let mir_type = self.mir_type(type_id)?.clone();
        let (arg_type, callee) = match mir_type {
            MirType::Optional { inner } => {
                let opt_ptr = if is_indirect {
                    ssa.to_string()
                } else {
                    let opt_mem = llvm_mem_type(self.program, type_id)?;
                    let slot = self.emit_entry_alloca("fmt_opt_spill", &opt_mem, None);
                    self.store_ssa_to_ptr(ssa, &slot, type_id)?;
                    slot
                };
                self.emit_format_optional_into(&opt_ptr, type_id, inner, dest_ptr, dest_type_id)?;
                if owned_non_borrow && crate::codegen::drops::type_needs_drop(self.program, type_id)
                {
                    self.emit_drop_value(&opt_ptr, type_id)?;
                }
                return Ok(());
            }
            MirType::FixedArray { elem, length } => {
                let arr_ptr = if is_indirect {
                    ssa.to_string()
                } else {
                    let arr_mem = llvm_mem_type(self.program, type_id)?;
                    let slot = self.emit_entry_alloca("fmt_fix_spill", &arr_mem, None);
                    self.store_ssa_to_ptr(ssa, &slot, type_id)?;
                    slot
                };
                let type_desc = self.type_descs.intern(self.program, elem, self.pool)?;
                let formatted = self.next_temp("fmt_fix");
                self.emit_line(format_args!(
                    "  {formatted} = call ptr @sp_raw_array_format(ptr {type_desc}, ptr {arr_ptr}, i64 {length})"
                ));
                if owned_non_borrow && crate::codegen::drops::type_needs_drop(self.program, type_id)
                {
                    self.emit_drop_value(&arr_ptr, type_id)?;
                }
                return self.store_ssa_to_ptr(&formatted, dest_ptr, dest_type_id);
            }
            MirType::Int => ("i64", "@sp_string_from_int"),
            MirType::Float => ("double", "@sp_string_from_float"),
            MirType::Bool => ("i1", "@sp_string_from_bool"),
            MirType::String => ("ptr", "@sp_string_retain"),
            MirType::Enum { def_id } => {
                if is_string_backed_enum(self.program, def_id)? {
                    ("ptr", "@sp_string_retain")
                } else {
                    ("i64", "@sp_string_from_int")
                }
            }
            MirType::Array { .. } => ("ptr", "@sp_array_format"),
            MirType::Map { .. } => ("ptr", "@sp_map_format"),
            MirType::Ref { .. } => ("ptr", "@sp_ref_format"),
            MirType::SharedRef { .. } => ("ptr", "@sp_shared_format"),
            MirType::WeakRef { .. } => ("ptr", "@sp_weak_format"),
            MirType::Proto { .. } => {
                let sym = self.pool.intern_sp_string("<proto>");
                return self.store_ssa_to_ptr(&sym, dest_ptr, dest_type_id);
            }
            other => {
                return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "FormatValue on {other:?} is not supported in Phase 5C"
                )));
            }
        };
        let value = if is_indirect {
            self.load_ssa_from_ptr(ssa, type_id)?
        } else {
            ssa.to_string()
        };
        let formatted = self.next_temp("fmt");
        self.emit_line(format_args!(
            "  {formatted} = call ptr {callee}({arg_type} {value})"
        ));
        if owned_non_borrow && crate::codegen::drops::type_needs_drop(self.program, type_id) {
            let spill_ty = llvm_mem_type(self.program, type_id)?;
            let slot = self.emit_entry_alloca("fmt_drop", &spill_ty, None);
            self.store_ssa_to_ptr(&value, &slot, type_id)?;
            self.emit_drop_value(&slot, type_id)?;
        }
        self.store_ssa_to_ptr(&formatted, dest_ptr, dest_type_id)
    }

    fn emit_format_optional_into(
        &mut self,
        opt_ptr: &str,
        opt_type_id: TypeId,
        inner_type_id: TypeId,
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let opt_llvm_type = llvm_mem_type(self.program, opt_type_id)?;
        let tag_ptr = self.next_temp("fopt_tagp");
        let tag_byte = self.next_temp("fopt_tagb");
        let is_some = self.next_temp("fopt_some");
        let some_label = self.next_label("fmt_opt_some");
        let none_label = self.next_label("fmt_opt_none");
        let done_label = self.next_label("fmt_opt_done");

        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_llvm_type}, ptr {opt_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  {tag_byte} = load i8, ptr {tag_ptr}"));
        self.emit_line(format_args!("  {is_some} = icmp ne i8 {tag_byte}, 0"));
        self.emit_line(format_args!(
            "  br i1 {is_some}, label %{some_label}, label %{none_label}"
        ));

        self.emit_line(format_args!("{some_label}:"));
        let val_ptr = self.next_temp("fopt_valp");
        self.emit_line(format_args!(
            "  {val_ptr} = getelementptr inbounds {opt_llvm_type}, ptr {opt_ptr}, i32 0, i32 1"
        ));
        self.emit_format_typed_into(&val_ptr, true, false, inner_type_id, dest_ptr, dest_type_id)?;
        self.emit_line(format_args!("  br label %{done_label}"));

        self.emit_line(format_args!("{none_label}:"));
        let none_sym = self.pool.intern_sp_string("None");
        self.store_ssa_to_ptr(&none_sym, dest_ptr, dest_type_id)?;
        self.emit_line(format_args!("  br label %{done_label}"));

        self.emit_line(format_args!("{done_label}:"));
        Ok(())
    }
}
