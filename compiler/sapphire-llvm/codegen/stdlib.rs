//! LLVM 18 lowering for Phase 4C `std.{math, fs, os, time, utf8, testing}` intrinsics.

use sapphire_mir::{BlockId, Lvalue, MirType, Operand, TypeId};

use super::FunctionCodegen;
use crate::emitter::llvm_mem_type;
use crate::error::LlvmCodegenError;

impl FunctionCodegen<'_> {
    /// Dispatches Phase 4C `Std*.*` intrinsics (except `StdMath.abs`, handled inline).
    pub(super) fn try_emit_stdlib_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
        next_block: BlockId,
    ) -> Result<bool, LlvmCodegenError> {
        let handled = if name.starts_with("StdMath.") && name != "StdMath.abs" {
            self.emit_std_math_intrinsic(name, args, dest)?
        } else if name.starts_with("StdFs.") {
            self.emit_std_fs_intrinsic(name, args, dest)?
        } else if name.starts_with("StdOs.") {
            self.emit_std_os_intrinsic(name, args, dest)?
        } else if name.starts_with("StdTime.") {
            self.emit_std_time_intrinsic(name, args, dest)?
        } else if name.starts_with("StdUtf8.") {
            self.emit_std_utf8_intrinsic(name, args, dest)?
        } else if name == "StdTesting.fail" {
            self.emit_std_testing_fail(args)?;
            // `sp_testing_fail` is `noreturn`, so emit `unreachable` instead of `br`.
            return Ok(true);
        } else if name == "StdTesting.expect_fail" {
            self.emit_std_testing_expect_fail(args)?;
            true
        } else {
            false
        };
        if handled {
            if name == "StdOs.exit" {
                self.emit_line(format_args!("  unreachable"));
            } else {
                self.emit_line(format_args!("  br label %bb{next_block}"));
            }
        }
        Ok(handled)
    }

    /// Loads an `*const SpStringHeader` from a borrowed string operand.
    fn load_borrowed_string_handle(
        &mut self,
        operand: &Operand,
    ) -> Result<String, LlvmCodegenError> {
        let val = self.emit_operand(operand)?;
        let handle = self.next_temp("std_s");
        self.emit_line(format_args!("  {handle} = load ptr, ptr {}", val.ssa));
        Ok(handle)
    }

    /// Stores a nullable `*mut SpStringHeader` result into an `Optional<String>` dest.
    fn store_nullable_string_opt(
        &mut self,
        ptr_ssa: &str,
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let is_some = self.next_temp("sopt_ok");
        let tag_byte = self.next_temp("sopt_tag");
        let opt_with_tag = self.next_temp("sopt_a");
        let opt_val = self.next_temp("sopt_b");
        self.emit_line(format_args!("  {is_some} = icmp ne ptr {ptr_ssa}, null"));
        self.emit_line(format_args!("  {tag_byte} = zext i1 {is_some} to i8"));
        self.emit_line(format_args!(
            "  {opt_with_tag} = insertvalue {{ i8, ptr }} undef, i8 {tag_byte}, 0"
        ));
        self.emit_line(format_args!(
            "  {opt_val} = insertvalue {{ i8, ptr }} {opt_with_tag}, ptr {ptr_ssa}, 1"
        ));
        self.store_ssa_to_ptr(&opt_val, &dest_ptr, dest_type_id)
    }

    /// Stores `(has_val: i1, out_slot: ptr)` into an `Optional<T>` destination.
    fn store_bool_out_opt(
        &mut self,
        has_val: &str,
        out_slot: &str,
        elem_type_id: TypeId,
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let opt_llvm = llvm_mem_type(self.program, dest_type_id)?;
        let tag_byte = self.next_temp("o_tag");
        let tag_ptr = self.next_temp("o_tp");
        let val_ptr = self.next_temp("o_vp");
        self.emit_line(format_args!("  {tag_byte} = zext i1 {has_val} to i8"));
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {opt_llvm}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  store i8 {tag_byte}, ptr {tag_ptr}"));
        self.emit_line(format_args!(
            "  {val_ptr} = getelementptr inbounds {opt_llvm}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        let loaded = self.load_ssa_from_ptr(out_slot, elem_type_id)?;
        self.store_ssa_to_ptr(&loaded, &val_ptr, elem_type_id)
    }

    /// Extracts `(has_val: i1, payload)` from an `Optional<i64>` or `Optional<double>` SSA value.
    fn extract_scalar_opt(
        &mut self,
        operand: &Operand,
        llvm_elem: &str,
    ) -> Result<(String, String), LlvmCodegenError> {
        let val = self.emit_operand(operand)?;
        let tag = self.next_temp("opt_t");
        let has = self.next_temp("opt_h");
        let raw_payload = self.next_temp("opt_raw");
        let payload = self.next_temp("opt_v");
        let zero = if llvm_elem == "double" { "0.0" } else { "0" };
        self.emit_line(format_args!(
            "  {tag} = extractvalue {{ i8, {llvm_elem} }} {}, 0",
            val.ssa
        ));
        self.emit_line(format_args!("  {has} = icmp ne i8 {tag}, 0"));
        self.emit_line(format_args!(
            "  {raw_payload} = extractvalue {{ i8, {llvm_elem} }} {}, 1",
            val.ssa
        ));
        self.emit_line(format_args!(
            "  {payload} = select i1 {has}, {llvm_elem} {raw_payload}, {llvm_elem} {zero}"
        ));
        Ok((has, payload))
    }

    fn emit_std_math_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "StdMath.min" | "StdMath.max" => {
                let lhs = self.emit_operand(Self::require_arg(args, 0, name)?)?;
                let rhs = self.emit_operand(Self::require_arg(args, 1, name)?)?;
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                let is_float = matches!(self.mir_type(dest_type_id)?, MirType::Float);
                let (callee, ty) = match (name, is_float) {
                    ("StdMath.min", false) => ("@sp_math_min_int", "i64"),
                    ("StdMath.min", true) => ("@sp_math_min_float", "double"),
                    ("StdMath.max", false) => ("@sp_math_max_int", "i64"),
                    _ => ("@sp_math_max_float", "double"),
                };
                let res = self.next_temp("m_mm");
                self.emit_line(format_args!(
                    "  {res} = call {ty} {callee}({ty} {}, {ty} {})",
                    lhs.ssa, rhs.ssa
                ));
                self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)?;
            }
            "StdMath.safe_div" => {
                let lhs = self.emit_operand(Self::require_arg(args, 0, name)?)?;
                let rhs = self.emit_operand(Self::require_arg(args, 1, name)?)?;
                let (_, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                let MirType::Optional { inner } = *self.mir_type(dest_type_id)? else {
                    return Err(LlvmCodegenError::InvalidMirRef(
                        "StdMath.safe_div destination must be Optional".to_string(),
                    ));
                };
                let is_float = matches!(self.mir_type(inner)?, MirType::Float);
                let (callee, ty) = if is_float {
                    ("@sp_math_safe_div_float", "double")
                } else {
                    ("@sp_math_safe_div_int", "i64")
                };
                let out_slot = self.emit_entry_alloca("sdiv_out", ty, None);
                let ok = self.next_temp("sdiv_ok");
                self.emit_line(format_args!("  store {ty} zeroinitializer, ptr {out_slot}"));
                self.emit_line(format_args!(
                    "  {ok} = call i1 {callee}({ty} {}, {ty} {}, ptr {out_slot})",
                    lhs.ssa, rhs.ssa
                ));
                self.store_bool_out_opt(&ok, &out_slot, inner, dest)?;
            }
            "StdMath.sqrt" | "StdMath.log" | "StdMath.pow" | "StdMath.ceil" | "StdMath.floor" => {
                self.emit_std_math_float_intrinsic(name, args, dest)?;
            }
            _ => return Ok(false),
        }
        Ok(true)
    }

    fn emit_std_math_float_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        match name {
            "StdMath.sqrt" => {
                let arg = self.emit_operand(Self::require_arg(args, 0, name)?)?;
                let (_, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                let MirType::Optional { inner } = *self.mir_type(dest_type_id)? else {
                    return Err(LlvmCodegenError::InvalidMirRef(
                        "StdMath.sqrt destination must be Optional<float>".to_string(),
                    ));
                };
                let out_slot = self.emit_entry_alloca("sqrt_out", "double", None);
                let ok = self.next_temp("sqrt_ok");
                self.emit_line(format_args!("  store double 0.0, ptr {out_slot}"));
                self.emit_line(format_args!(
                    "  {ok} = call i1 @sp_math_sqrt(double {}, ptr {out_slot})",
                    arg.ssa
                ));
                self.store_bool_out_opt(&ok, &out_slot, inner, dest)
            }
            "StdMath.log" => {
                let x_val = self.emit_operand(Self::require_arg(args, 0, name)?)?;
                let (has_base, base_val) =
                    self.extract_scalar_opt(Self::require_arg(args, 1, name)?, "double")?;
                let (_, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                let MirType::Optional { inner } = *self.mir_type(dest_type_id)? else {
                    return Err(LlvmCodegenError::InvalidMirRef(
                        "StdMath.log destination must be Optional<float>".to_string(),
                    ));
                };
                let out_slot = self.emit_entry_alloca("log_out", "double", None);
                let ok = self.next_temp("log_ok");
                self.emit_line(format_args!("  store double 0.0, ptr {out_slot}"));
                self.emit_line(format_args!(
                    "  {ok} = call i1 @sp_math_log(double {}, i1 {has_base}, double {base_val}, ptr {out_slot})",
                    x_val.ssa
                ));
                self.store_bool_out_opt(&ok, &out_slot, inner, dest)
            }
            "StdMath.pow" => {
                let base = self.emit_operand(Self::require_arg(args, 0, name)?)?;
                let exp = self.emit_operand(Self::require_arg(args, 1, name)?)?;
                let res = self.next_temp("mpow");
                self.emit_line(format_args!(
                    "  {res} = call double @sp_math_pow(double {}, double {})",
                    base.ssa, exp.ssa
                ));
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
            }
            _ => {
                let arg = self.emit_operand(Self::require_arg(args, 0, name)?)?;
                let callee = if name == "StdMath.ceil" {
                    "@sp_math_ceil"
                } else {
                    "@sp_math_floor"
                };
                let res = self.next_temp("mcf");
                self.emit_line(format_args!(
                    "  {res} = call i64 {callee}(double {})",
                    arg.ssa
                ));
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
            }
        }
    }

    fn emit_std_fs_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "StdFs.read_file" => {
                let path = self.load_borrowed_string_handle(Self::require_arg(args, 0, name)?)?;
                let raw = self.next_temp("fs_rd");
                self.emit_line(format_args!(
                    "  {raw} = call ptr @sp_fs_read_file(ptr {path})"
                ));
                self.store_nullable_string_opt(&raw, dest)?;
            }
            "StdFs.write_file" => {
                let path = self.load_borrowed_string_handle(Self::require_arg(args, 0, name)?)?;
                let content =
                    self.load_borrowed_string_handle(Self::require_arg(args, 1, name)?)?;
                let ok = self.next_temp("fs_wr");
                self.emit_line(format_args!(
                    "  {ok} = call i1 @sp_fs_write_file(ptr {path}, ptr {content})"
                ));
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                self.store_ssa_to_ptr(&ok, &dest_ptr, dest_type_id)?;
            }
            "StdFs.remove" | "StdFs.exists" => {
                let path = self.load_borrowed_string_handle(Self::require_arg(args, 0, name)?)?;
                let callee = if name == "StdFs.remove" {
                    "@sp_fs_remove_file"
                } else {
                    "@sp_fs_exists"
                };
                let ok = self.next_temp("fs_b");
                self.emit_line(format_args!("  {ok} = call i1 {callee}(ptr {path})"));
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                self.store_ssa_to_ptr(&ok, &dest_ptr, dest_type_id)?;
            }
            _ => return Ok(false),
        }
        Ok(true)
    }

    fn emit_std_os_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "StdOs.args" => {
                let arr = self.next_temp("os_args");
                self.emit_line(format_args!("  {arr} = call ptr @sp_os_args()"));
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                self.store_ssa_to_ptr(&arr, &dest_ptr, dest_type_id)?;
            }
            "StdOs.get_env" => {
                let key = self.load_borrowed_string_handle(Self::require_arg(args, 0, name)?)?;
                let raw = self.next_temp("os_env");
                self.emit_line(format_args!("  {raw} = call ptr @sp_os_get_env(ptr {key})"));
                self.store_nullable_string_opt(&raw, dest)?;
            }
            "StdOs.set_env" => {
                let key = self.load_borrowed_string_handle(Self::require_arg(args, 0, name)?)?;
                let val = self.load_borrowed_string_handle(Self::require_arg(args, 1, name)?)?;
                self.emit_line(format_args!(
                    "  call void @sp_os_set_env(ptr {key}, ptr {val})"
                ));
            }
            "StdOs.exit" => {
                let code = self.emit_operand(Self::require_arg(args, 0, name)?)?;
                self.emit_line(format_args!("  call void @sp_os_exit(i64 {})", code.ssa));
            }
            _ => return Ok(false),
        }
        Ok(true)
    }

    fn emit_std_time_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "StdTime.now" => {
                let ts = self.next_temp("t_now");
                self.emit_line(format_args!("  {ts} = call double @sp_time_now()"));
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                self.store_ssa_to_ptr(&ts, &dest_ptr, dest_type_id)?;
            }
            "StdTime.sleep" => {
                let secs = self.emit_operand(Self::require_arg(args, 0, name)?)?;
                self.emit_line(format_args!(
                    "  call void @sp_time_sleep(double {})",
                    secs.ssa
                ));
            }
            _ => return Ok(false),
        }
        Ok(true)
    }

    fn emit_std_utf8_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "StdUtf8.size" => {
                let text = self.load_borrowed_string_handle(Self::require_arg(args, 0, name)?)?;
                let (_, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                let MirType::Optional { inner } = *self.mir_type(dest_type_id)? else {
                    return Err(LlvmCodegenError::InvalidMirRef(
                        "StdUtf8.size destination must be Optional<int>".to_string(),
                    ));
                };
                let out_slot = self.emit_entry_alloca("u8sz_out", "i64", None);
                let ok = self.next_temp("u8sz_ok");
                self.emit_line(format_args!("  store i64 0, ptr {out_slot}"));
                self.emit_line(format_args!(
                    "  {ok} = call i1 @sp_utf8_size(ptr {text}, ptr {out_slot})"
                ));
                self.store_bool_out_opt(&ok, &out_slot, inner, dest)?;
            }
            "StdUtf8.offset" => self.emit_std_utf8_offset(args, dest)?,
            "StdUtf8.sub" => {
                let text = self.load_borrowed_string_handle(Self::require_arg(args, 0, name)?)?;
                let start = self.emit_operand(Self::require_arg(args, 1, name)?)?;
                let (has_end, end_val) =
                    self.extract_scalar_opt(Self::require_arg(args, 2, name)?, "i64")?;
                let res = self.next_temp("u8sub");
                self.emit_line(format_args!(
                    "  {res} = call ptr @sp_utf8_sub(ptr {text}, i64 {}, i1 {has_end}, i64 {end_val})",
                    start.ssa
                ));
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)?;
            }
            _ => return Ok(false),
        }
        Ok(true)
    }

    fn emit_std_utf8_offset(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let text =
            self.load_borrowed_string_handle(Self::require_arg(args, 0, "StdUtf8.offset")?)?;
        let n_val = self.emit_operand(Self::require_arg(args, 1, "StdUtf8.offset")?)?;
        let (has_i, i_val) =
            self.extract_scalar_opt(Self::require_arg(args, 2, "StdUtf8.offset")?, "i64")?;
        let (_, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let MirType::Optional { inner } = *self.mir_type(dest_type_id)? else {
            return Err(LlvmCodegenError::InvalidMirRef(
                "StdUtf8.offset destination must be Optional<int>".to_string(),
            ));
        };
        let out_slot = self.emit_entry_alloca("u8off_out", "i64", None);
        let ok = self.next_temp("u8off_ok");
        self.emit_line(format_args!("  store i64 0, ptr {out_slot}"));
        self.emit_line(format_args!(
            "  {ok} = call i1 @sp_utf8_offset(ptr {text}, i64 {}, i1 {has_i}, i64 {i_val}, ptr {out_slot})",
            n_val.ssa
        ));
        self.store_bool_out_opt(&ok, &out_slot, inner, dest)
    }

    fn emit_std_testing_fail(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let msg =
            self.load_borrowed_string_handle(Self::require_arg(args, 0, "StdTesting.fail")?)?;
        self.emit_line(format_args!("  call void @sp_testing_fail(ptr {msg})"));
        self.emit_line(format_args!("  unreachable"));
        Ok(())
    }

    fn emit_std_testing_expect_fail(&mut self, args: &[Operand]) -> Result<(), LlvmCodegenError> {
        let msg = self.load_borrowed_string_handle(Self::require_arg(
            args,
            0,
            "StdTesting.expect_fail",
        )?)?;
        self.emit_line(format_args!(
            "  call void @sp_testing_record_failure(ptr {msg})"
        ));
        Ok(())
    }
}
