//! Scalar unary, binary, checked division/modulo, and cast LLVM lowering.

use sapphire_mir::{BinOp, MirType, TypeId, UnOp};

use super::FunctionCodegen;
use crate::error::LlvmCodegenError;

impl FunctionCodegen<'_> {
    pub(super) fn emit_unary_op(
        &mut self,
        un_op: UnOp,
        value: &str,
        operand_type_id: TypeId,
    ) -> Result<String, LlvmCodegenError> {
        let result = self.next_temp("un");
        match (un_op, self.mir_type(operand_type_id)?) {
            (UnOp::Neg, MirType::Int) => {
                self.emit_line(format_args!("  {result} = sub i64 0, {value}"));
            }
            (UnOp::Neg, MirType::Float) => {
                self.emit_line(format_args!("  {result} = fneg double {value}"));
            }
            (UnOp::Not, MirType::Bool) => {
                self.emit_line(format_args!("  {result} = xor i1 {value}, true"));
            }
            (op, mir_type) => {
                return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "Unsupported unary op {op:?} on {mir_type:?}"
                )));
            }
        }
        Ok(result)
    }

    pub(super) fn emit_binary_op(
        &mut self,
        bin_op: BinOp,
        lhs: &str,
        rhs: &str,
        operand_type_id: TypeId,
    ) -> Result<String, LlvmCodegenError> {
        let mir_type = self.mir_type(operand_type_id)?;
        match mir_type {
            MirType::Int => Ok(self.emit_int_binary_op(bin_op, lhs, rhs)),
            MirType::Float => Ok(self.emit_float_binary_op(bin_op, lhs, rhs)),
            MirType::Enum { def_id } => {
                let is_str = crate::emitter::is_string_backed_enum(self.program, *def_id)?;
                if is_str {
                    let eq_val = self.next_temp("secmp");
                    self.emit_line(format_args!(
                        "  {eq_val} = call i1 @sp_string_eq(ptr {lhs}, ptr {rhs})"
                    ));
                    return match bin_op {
                        BinOp::Eq => Ok(eq_val),
                        BinOp::Ne => {
                            let ne_val = self.next_temp("senecmp");
                            self.emit_line(format_args!("  {ne_val} = xor i1 {eq_val}, true"));
                            Ok(ne_val)
                        }
                        other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                            "Unsupported string-enum binary op {other:?}"
                        ))),
                    };
                }
                let result = self.next_temp("ecmp");
                let predicate = match bin_op {
                    BinOp::Eq => "eq",
                    BinOp::Ne => "ne",
                    other => {
                        return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                            "Unsupported enum binary op {other:?}"
                        )));
                    }
                };
                self.emit_line(format_args!(
                    "  {result} = icmp {predicate} i64 {lhs}, {rhs}"
                ));
                Ok(result)
            }
            MirType::Bool => {
                let result = self.next_temp("bcmp");
                let predicate = match bin_op {
                    BinOp::Eq => "eq",
                    BinOp::Ne => "ne",
                    other => {
                        return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                            "Unsupported bool binary op {other:?}"
                        )));
                    }
                };
                self.emit_line(format_args!(
                    "  {result} = icmp {predicate} i1 {lhs}, {rhs}"
                ));
                Ok(result)
            }
            MirType::Proto { .. }
            | MirType::Ref { .. }
            | MirType::SharedRef { .. }
            | MirType::WeakRef { .. } => {
                let result = self.next_temp("pcmp");
                let predicate = match bin_op {
                    BinOp::Eq => "eq",
                    BinOp::Ne => "ne",
                    other => {
                        return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                            "Unsupported handle binary op {other:?}"
                        )));
                    }
                };
                self.emit_line(format_args!(
                    "  {result} = icmp {predicate} ptr {lhs}, {rhs}"
                ));
                Ok(result)
            }
            other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Unsupported binary op {bin_op:?} on {other:?}"
            ))),
        }
    }

    fn emit_int_binary_op(&mut self, bin_op: BinOp, lhs: &str, rhs: &str) -> String {
        if matches!(bin_op, BinOp::Div | BinOp::Rem) {
            return self.emit_checked_int_div_rem(bin_op, lhs, rhs);
        }
        let result = self.next_temp("ibin");
        let instruction = match bin_op {
            BinOp::Add => "add",
            BinOp::Sub => "sub",
            BinOp::Mul => "mul",
            BinOp::Eq => "icmp eq",
            BinOp::Ne => "icmp ne",
            BinOp::Lt => "icmp slt",
            BinOp::Le => "icmp sle",
            BinOp::Gt => "icmp sgt",
            BinOp::Ge => "icmp sge",
            BinOp::Div | BinOp::Rem => unreachable!(),
        };
        self.emit_line(format_args!("  {result} = {instruction} i64 {lhs}, {rhs}"));
        result
    }

    fn emit_checked_int_div_rem(&mut self, bin_op: BinOp, lhs: &str, rhs: &str) -> String {
        let is_zero = self.next_temp("div0");
        let zero_label = self.next_label("div_zero");
        let nonzero_label = self.next_label("div_nz");
        let overflow_label = self.next_label("div_ovf");
        let ok_label = self.next_label("div_ok");

        let zero_message = if bin_op == BinOp::Div {
            self.pool.intern("integer division by zero")
        } else {
            self.pool.intern("integer modulo by zero")
        };
        let overflow_message = self.pool.intern("integer division overflow");

        self.emit_line(format_args!("  {is_zero} = icmp eq i64 {rhs}, 0"));
        self.emit_line(format_args!(
            "  br i1 {is_zero}, label %{zero_label}, label %{nonzero_label}"
        ));
        self.emit_line(format_args!("{zero_label}:"));
        self.emit_line(format_args!("  call void @sp_panic(ptr {zero_message})"));
        self.out.push_str("  unreachable\n");

        // Guard `INT64_MIN / -1` and `INT64_MIN % -1` before `sdiv`/`srem`:
        // LLVM defines signed division overflow as immediate UB (x86_64 SIGFPE).
        self.emit_line(format_args!("{nonzero_label}:"));
        let is_min = self.next_temp("ismin");
        let is_neg_one = self.next_temp("isneg1");
        let is_overflow = self.next_temp("isovf");
        self.emit_line(format_args!(
            "  {is_min} = icmp eq i64 {lhs}, -9223372036854775808"
        ));
        self.emit_line(format_args!("  {is_neg_one} = icmp eq i64 {rhs}, -1"));
        self.emit_line(format_args!(
            "  {is_overflow} = and i1 {is_min}, {is_neg_one}"
        ));
        self.emit_line(format_args!(
            "  br i1 {is_overflow}, label %{overflow_label}, label %{ok_label}"
        ));
        self.emit_line(format_args!("{overflow_label}:"));
        self.emit_line(format_args!(
            "  call void @sp_panic(ptr {overflow_message})"
        ));
        self.out.push_str("  unreachable\n");

        self.emit_line(format_args!("{ok_label}:"));
        let result = self.next_temp("idiv");
        let instruction = if bin_op == BinOp::Div { "sdiv" } else { "srem" };
        self.emit_line(format_args!("  {result} = {instruction} i64 {lhs}, {rhs}"));
        result
    }

    fn emit_float_binary_op(&mut self, bin_op: BinOp, lhs: &str, rhs: &str) -> String {
        let result = self.next_temp("fbin");
        let instruction = match bin_op {
            BinOp::Add => "fadd",
            BinOp::Sub => "fsub",
            BinOp::Mul => "fmul",
            BinOp::Div => "fdiv",
            BinOp::Rem => "frem",
            BinOp::Eq => "fcmp oeq",
            BinOp::Ne => "fcmp une",
            BinOp::Lt => "fcmp olt",
            BinOp::Le => "fcmp ole",
            BinOp::Gt => "fcmp ogt",
            BinOp::Ge => "fcmp oge",
        };
        self.emit_line(format_args!(
            "  {result} = {instruction} double {lhs}, {rhs}"
        ));
        result
    }

    fn require_int_backed_enum(&self, def_id: u32, context: &str) -> Result<(), LlvmCodegenError> {
        if crate::emitter::is_string_backed_enum(self.program, def_id)? {
            return Err(LlvmCodegenError::UnsupportedConstruct(context.to_string()));
        }
        Ok(())
    }

    pub(super) fn emit_cast(
        &mut self,
        value: &str,
        source_type_id: TypeId,
        target_type_id: TypeId,
    ) -> Result<String, LlvmCodegenError> {
        let source_type = self.mir_type(source_type_id)?.clone();
        let target_type = self.mir_type(target_type_id)?.clone();
        match (source_type, target_type) {
            (MirType::Enum { def_id }, MirType::Int) => {
                self.require_int_backed_enum(def_id, "Cannot cast string-backed enum to int")?;
                Ok(value.to_string())
            }
            (MirType::Int, MirType::Enum { def_id }) => {
                self.require_int_backed_enum(def_id, "Cannot cast int to string-backed enum")?;
                Ok(value.to_string())
            }
            (MirType::Int, MirType::Int)
            | (MirType::Float, MirType::Float)
            | (MirType::Bool, MirType::Bool)
            | (MirType::String, MirType::String) => Ok(value.to_string()),
            (MirType::Enum { def_id }, MirType::Float) => {
                self.require_int_backed_enum(def_id, "Cannot cast string-backed enum to float")?;
                let result = self.next_temp("itof");
                self.emit_line(format_args!("  {result} = sitofp i64 {value} to double"));
                Ok(result)
            }
            (MirType::Int, MirType::Float) => {
                let result = self.next_temp("itof");
                self.emit_line(format_args!("  {result} = sitofp i64 {value} to double"));
                Ok(result)
            }
            (MirType::Float, MirType::Int) => Ok(self.emit_checked_float_to_int(value)),
            (MirType::Bool, MirType::Int) => {
                let result = self.next_temp("btoi");
                self.emit_line(format_args!("  {result} = zext i1 {value} to i64"));
                Ok(result)
            }
            (MirType::Int, MirType::Bool) => {
                let result = self.next_temp("itob");
                self.emit_line(format_args!("  {result} = icmp ne i64 {value}, 0"));
                Ok(result)
            }
            (MirType::Enum { def_id }, MirType::String) => {
                let result = self.next_temp("etos");
                if crate::emitter::is_string_backed_enum(self.program, def_id)? {
                    self.emit_line(format_args!(
                        "  {result} = call ptr @sp_string_retain(ptr {value})"
                    ));
                } else {
                    self.emit_line(format_args!(
                        "  {result} = call ptr @sp_string_from_int(i64 {value})"
                    ));
                }
                Ok(result)
            }
            (MirType::Int, MirType::String) => {
                let result = self.next_temp("itos");
                self.emit_line(format_args!(
                    "  {result} = call ptr @sp_string_from_int(i64 {value})"
                ));
                Ok(result)
            }
            (MirType::Float, MirType::String) => {
                let result = self.next_temp("ftos");
                self.emit_line(format_args!(
                    "  {result} = call ptr @sp_string_from_float(double {value})"
                ));
                Ok(result)
            }
            (MirType::Bool, MirType::Float) => {
                let result = self.next_temp("btof");
                self.emit_line(format_args!("  {result} = uitofp i1 {value} to double"));
                Ok(result)
            }
            (MirType::Bool, MirType::String) => {
                let result = self.next_temp("btos");
                self.emit_line(format_args!(
                    "  {result} = call ptr @sp_string_from_bool(i1 {value})"
                ));
                Ok(result)
            }
            (source, target) => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Unsupported cast from {source:?} to {target:?} in Phase 5A"
            ))),
        }
    }

    fn emit_checked_float_to_int(&mut self, value: &str) -> String {
        // LLVM `fptosi` produces a poison value on NaN, ±inf, or out-of-range
        // doubles. Both `+2^63` (`0x43E0000000000000`) and `-2^63`
        // (`0xC3E0000000000000`) are exact powers of two in IEEE-754 f64, so
        // checking `value >= +2^63 || value < -2^63 || isnan(value)` is exact.
        let is_nan = self.next_temp("fnan");
        let too_high = self.next_temp("fhi");
        let too_low = self.next_temp("flo");
        let is_nan_or_high = self.next_temp("fbad1");
        let is_out_of_range = self.next_temp("fbad");
        let panic_label = self.next_label("cast_panic");
        let ok_label = self.next_label("cast_ok");
        let message = self
            .pool
            .intern("cannot cast non-finite or out-of-range float to int");

        self.emit_line(format_args!("  {is_nan} = fcmp uno double {value}, 0.0"));
        self.emit_line(format_args!(
            "  {too_high} = fcmp oge double {value}, 0x43E0000000000000"
        ));
        self.emit_line(format_args!(
            "  {too_low} = fcmp olt double {value}, 0xC3E0000000000000"
        ));
        self.emit_line(format_args!(
            "  {is_nan_or_high} = or i1 {is_nan}, {too_high}"
        ));
        self.emit_line(format_args!(
            "  {is_out_of_range} = or i1 {is_nan_or_high}, {too_low}"
        ));
        self.emit_line(format_args!(
            "  br i1 {is_out_of_range}, label %{panic_label}, label %{ok_label}"
        ));
        self.emit_line(format_args!("{panic_label}:"));
        self.emit_line(format_args!("  call void @sp_panic(ptr {message})"));
        self.out.push_str("  unreachable\n");
        self.emit_line(format_args!("{ok_label}:"));
        let result = self.next_temp("ftoi");
        self.emit_line(format_args!("  {result} = fptosi double {value} to i64"));
        result
    }
}
