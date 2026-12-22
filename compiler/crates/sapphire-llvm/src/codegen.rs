//! Function-level MIR-to-LLVM 18 IR code generation (Phase 1B scalars & CFG).

use std::fmt::Write;

use sapphire_mir::{
    AggregateKind, BinOp, Callee, ConstValue, Lvalue, MirFunction, MirProgram, MirType, Operand,
    Projection, Rvalue, Statement, Terminator, TypeId, UnOp,
};

use crate::emitter::{
    func_symbol, global_symbol, llvm_float_hex, llvm_mem_type, llvm_ssa_type,
    resolve_enum_int_value, StringPool,
};

/// Emits the full LLVM 18 function definition for `func` into `out`.
pub(crate) fn emit_function(
    program: &MirProgram,
    func: &MirFunction,
    pool: &mut StringPool,
    out: &mut String,
) -> Result<(), String> {
    let mut codegen = FunctionCodegen {
        program,
        func,
        pool,
        out,
        temp_counter: 0,
    };
    codegen.emit()
}

struct FunctionCodegen<'a> {
    program: &'a MirProgram,
    func: &'a MirFunction,
    pool: &'a mut StringPool,
    out: &'a mut String,
    temp_counter: u32,
}

impl<'a> FunctionCodegen<'a> {
    fn next_temp(&mut self, prefix: &str) -> String {
        let id = self.temp_counter;
        self.temp_counter += 1;
        format!("%{prefix}_{id}")
    }

    fn next_label(&mut self, prefix: &str) -> String {
        let id = self.temp_counter;
        self.temp_counter += 1;
        format!("{prefix}_{id}")
    }

    fn mir_type(&self, type_id: TypeId) -> Result<&'a MirType, String> {
        self.program
            .types
            .get(type_id as usize)
            .ok_or_else(|| format!("invalid TypeId {type_id}"))
    }

    fn is_void(&self, type_id: TypeId) -> bool {
        matches!(
            self.program.types.get(type_id as usize),
            Some(MirType::Void)
        )
    }

    fn is_bool(&self, type_id: TypeId) -> bool {
        matches!(
            self.program.types.get(type_id as usize),
            Some(MirType::Bool)
        )
    }

    fn emit(&mut self) -> Result<(), String> {
        let return_type = llvm_ssa_type(self.program, self.func.return_type)?;
        let symbol = func_symbol(self.func);
        let mut param_signatures = Vec::with_capacity(self.func.params.len());
        for (i, &param_id) in self.func.params.iter().enumerate() {
            let local = self
                .func
                .locals
                .get(param_id as usize)
                .ok_or_else(|| format!("invalid param LocalId _{param_id}"))?;
            let param_type = llvm_ssa_type(self.program, local.type_id)?;
            param_signatures.push(format!("{param_type} %arg_{i}"));
        }

        let _ = writeln!(
            self.out,
            "define internal {return_type} {symbol}({}) {{",
            param_signatures.join(", ")
        );
        self.out.push_str("entry:\n");

        // Allocate stack slots for all non-void locals (promoted by mem2reg).
        for local in &self.func.locals {
            if self.is_void(local.type_id) {
                continue;
            }
            let mem_type = llvm_mem_type(self.program, local.type_id)?;
            let _ = writeln!(self.out, "  %loc_{} = alloca {mem_type}", local.id);
        }

        // Store incoming parameter values into their local stack slots.
        for (i, &param_id) in self.func.params.iter().enumerate() {
            let local = &self.func.locals[param_id as usize];
            if self.is_void(local.type_id) {
                continue;
            }
            self.store_ssa_to_ptr(
                &format!("%arg_{i}"),
                &format!("%loc_{param_id}"),
                local.type_id,
            )?;
        }
        self.out.push_str("  br label %bb0\n");

        for block in &self.func.blocks {
            let _ = writeln!(self.out, "bb{}:", block.id);
            for statement in &block.statements {
                self.emit_statement(statement)?;
            }
            self.emit_terminator(&block.terminator)?;
        }

        self.out.push_str("}\n");
        Ok(())
    }

    fn store_ssa_to_ptr(&mut self, value: &str, ptr: &str, type_id: TypeId) -> Result<(), String> {
        if self.is_void(type_id) {
            return Ok(());
        }
        if self.is_bool(type_id) {
            let extended = self.next_temp("bext");
            let _ = writeln!(self.out, "  {extended} = zext i1 {value} to i8");
            let _ = writeln!(self.out, "  store i8 {extended}, ptr {ptr}");
            return Ok(());
        }
        let mem_type = llvm_mem_type(self.program, type_id)?;
        let _ = writeln!(self.out, "  store {mem_type} {value}, ptr {ptr}");
        Ok(())
    }

    fn load_ssa_from_ptr(&mut self, ptr: &str, type_id: TypeId) -> Result<String, String> {
        if self.is_void(type_id) {
            return Ok(String::new());
        }
        if self.is_bool(type_id) {
            let raw = self.next_temp("braw");
            let value = self.next_temp("bval");
            let _ = writeln!(self.out, "  {raw} = load i8, ptr {ptr}");
            let _ = writeln!(self.out, "  {value} = trunc i8 {raw} to i1");
            return Ok(value);
        }
        let mem_type = llvm_mem_type(self.program, type_id)?;
        let value = self.next_temp("ld");
        let _ = writeln!(self.out, "  {value} = load {mem_type}, ptr {ptr}");
        Ok(value)
    }

    /// Computes `(llvm_ptr_expr, resulting_type_id)` for an `Lvalue`.
    fn emit_lvalue_ptr(&mut self, lvalue: &Lvalue) -> Result<(String, TypeId), String> {
        let (mut ptr, mut current_type_id) = if let Some(global_id) = lvalue.global_id {
            let global = self
                .program
                .globals
                .iter()
                .find(|entry| entry.id == global_id)
                .ok_or_else(|| format!("invalid GlobalId @{global_id}"))?;
            (global_symbol(global), global.type_id)
        } else {
            let local = self
                .func
                .locals
                .get(lvalue.local as usize)
                .ok_or_else(|| format!("invalid LocalId _{}", lvalue.local))?;
            (format!("%loc_{}", local.id), local.type_id)
        };

        for projection in &lvalue.projections {
            match projection {
                Projection::Field { index } => {
                    let current_type = self.mir_type(current_type_id)?;
                    let MirType::MultiReturn { types } = current_type else {
                        return Err(format!(
                            "Field projection on {current_type:?} is not supported in Phase 1B"
                        ));
                    };
                    let field_type_id = *types
                        .get(*index as usize)
                        .ok_or_else(|| format!("MultiReturn field index {index} out of range"))?;
                    let aggregate_type = llvm_mem_type(self.program, current_type_id)?;
                    let field_ptr = self.next_temp("gep");
                    let _ = writeln!(
                        self.out,
                        "  {field_ptr} = getelementptr inbounds {aggregate_type}, ptr {ptr}, i32 0, i32 {index}"
                    );
                    ptr = field_ptr;
                    current_type_id = field_type_id;
                }
                other => {
                    return Err(format!(
                        "Lvalue projection {other:?} is not supported in Phase 1B"
                    ));
                }
            }
        }
        Ok((ptr, current_type_id))
    }

    fn emit_operand(&mut self, operand: &Operand) -> Result<(String, TypeId), String> {
        match operand {
            Operand::Copy { lvalue } | Operand::Move { lvalue } => {
                let (ptr, type_id) = self.emit_lvalue_ptr(lvalue)?;
                let value = self.load_ssa_from_ptr(&ptr, type_id)?;
                Ok((value, type_id))
            }
            Operand::Const { value, type_id } => {
                let const_str = match value {
                    ConstValue::Int { value } => value.to_string(),
                    ConstValue::Float { value } => llvm_float_hex(*value),
                    ConstValue::Bool { value } => {
                        if *value {
                            "true".to_string()
                        } else {
                            "false".to_string()
                        }
                    }
                    ConstValue::Void => String::new(),
                    ConstValue::EnumVariant { def_id, variant } => {
                        resolve_enum_int_value(self.program, *def_id, variant)?.to_string()
                    }
                    other => {
                        return Err(format!(
                            "Constant {other:?} is not supported in Phase 1B LLVM codegen"
                        ));
                    }
                };
                Ok((const_str, *type_id))
            }
            other => Err(format!(
                "Operand {other:?} is not supported in Phase 1B LLVM codegen"
            )),
        }
    }

    fn emit_statement(&mut self, statement: &Statement) -> Result<(), String> {
        match statement {
            Statement::Assign { lvalue, rvalue, .. } => {
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(lvalue)?;
                self.emit_rvalue_into(rvalue, &dest_ptr, dest_type_id)
            }
            Statement::StartLocal { .. } | Statement::EndLocal { .. } | Statement::NoOp => Ok(()),
            other => Err(format!(
                "Statement {other:?} is not supported in Phase 1B LLVM codegen"
            )),
        }
    }

    fn emit_rvalue_into(
        &mut self,
        rvalue: &Rvalue,
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), String> {
        match rvalue {
            Rvalue::Use { operand } => {
                let (value, _type_id) = self.emit_operand(operand)?;
                self.store_ssa_to_ptr(&value, dest_ptr, dest_type_id)
            }
            Rvalue::UnaryOp { op, operand } => {
                let (value, type_id) = self.emit_operand(operand)?;
                let result = self.next_temp("un");
                match (op, self.mir_type(type_id)?) {
                    (UnOp::Neg, MirType::Int) => {
                        let _ = writeln!(self.out, "  {result} = sub i64 0, {value}");
                    }
                    (UnOp::Neg, MirType::Float) => {
                        let _ = writeln!(self.out, "  {result} = fneg double {value}");
                    }
                    (UnOp::Not, MirType::Bool) => {
                        let _ = writeln!(self.out, "  {result} = xor i1 {value}, true");
                    }
                    (un_op, mir_type) => {
                        return Err(format!("Unsupported unary op {un_op:?} on {mir_type:?}"));
                    }
                }
                self.store_ssa_to_ptr(&result, dest_ptr, dest_type_id)
            }
            Rvalue::BinaryOp { op, lhs, rhs } => {
                let (lhs_value, lhs_type_id) = self.emit_operand(lhs)?;
                let (rhs_value, _rhs_type_id) = self.emit_operand(rhs)?;
                let result = self.emit_binary_op(*op, &lhs_value, &rhs_value, lhs_type_id)?;
                self.store_ssa_to_ptr(&result, dest_ptr, dest_type_id)
            }
            Rvalue::Cast {
                operand,
                target_type,
            } => {
                let (value, source_type_id) = self.emit_operand(operand)?;
                let result = self.emit_cast(&value, source_type_id, *target_type)?;
                self.store_ssa_to_ptr(&result, dest_ptr, dest_type_id)
            }
            Rvalue::Aggregate {
                aggregate_kind: AggregateKind::MultiReturn,
                fields,
            } => {
                let aggregate_type = llvm_mem_type(self.program, dest_type_id)?;
                let mut current = "undef".to_string();
                for (i, field_operand) in fields.iter().enumerate() {
                    let (value, type_id) = self.emit_operand(field_operand)?;
                    let (slot_type, slot_value) = if self.is_bool(type_id) {
                        let extended = self.next_temp("mbext");
                        let _ = writeln!(self.out, "  {extended} = zext i1 {value} to i8");
                        ("i8".to_string(), extended)
                    } else {
                        (llvm_mem_type(self.program, type_id)?, value)
                    };
                    let next = self.next_temp("mr");
                    let _ = writeln!(
                        self.out,
                        "  {next} = insertvalue {aggregate_type} {current}, {slot_type} {slot_value}, {i}"
                    );
                    current = next;
                }
                self.store_ssa_to_ptr(&current, dest_ptr, dest_type_id)
            }
            other => Err(format!(
                "Rvalue {other:?} is not supported in Phase 1B LLVM codegen"
            )),
        }
    }

    fn emit_binary_op(
        &mut self,
        bin_op: BinOp,
        lhs: &str,
        rhs: &str,
        operand_type_id: TypeId,
    ) -> Result<String, String> {
        let mir_type = self.mir_type(operand_type_id)?;
        match mir_type {
            MirType::Int => Ok(self.emit_int_binary_op(bin_op, lhs, rhs)),
            MirType::Float => Ok(self.emit_float_binary_op(bin_op, lhs, rhs)),
            MirType::Enum { .. } => {
                let result = self.next_temp("ecmp");
                let predicate = match bin_op {
                    BinOp::Eq => "eq",
                    BinOp::Ne => "ne",
                    other => {
                        return Err(format!("Unsupported enum binary op {other:?}"));
                    }
                };
                let _ = writeln!(self.out, "  {result} = icmp {predicate} i64 {lhs}, {rhs}");
                Ok(result)
            }
            MirType::Bool => {
                let result = self.next_temp("bcmp");
                let predicate = match bin_op {
                    BinOp::Eq => "eq",
                    BinOp::Ne => "ne",
                    other => {
                        return Err(format!("Unsupported bool binary op {other:?}"));
                    }
                };
                let _ = writeln!(self.out, "  {result} = icmp {predicate} i1 {lhs}, {rhs}");
                Ok(result)
            }
            other => Err(format!("Unsupported binary op {bin_op:?} on {other:?}")),
        }
    }

    fn emit_int_binary_op(&mut self, bin_op: BinOp, lhs: &str, rhs: &str) -> String {
        if matches!(bin_op, BinOp::Div | BinOp::Rem) {
            return self.emit_checked_int_div_rem(bin_op, lhs, rhs);
        }
        let result = self.next_temp("ibin");
        match bin_op {
            BinOp::Add => {
                let _ = writeln!(self.out, "  {result} = add i64 {lhs}, {rhs}");
            }
            BinOp::Sub => {
                let _ = writeln!(self.out, "  {result} = sub i64 {lhs}, {rhs}");
            }
            BinOp::Mul => {
                let _ = writeln!(self.out, "  {result} = mul i64 {lhs}, {rhs}");
            }
            BinOp::Eq => {
                let _ = writeln!(self.out, "  {result} = icmp eq i64 {lhs}, {rhs}");
            }
            BinOp::Ne => {
                let _ = writeln!(self.out, "  {result} = icmp ne i64 {lhs}, {rhs}");
            }
            BinOp::Lt => {
                let _ = writeln!(self.out, "  {result} = icmp slt i64 {lhs}, {rhs}");
            }
            BinOp::Le => {
                let _ = writeln!(self.out, "  {result} = icmp sle i64 {lhs}, {rhs}");
            }
            BinOp::Gt => {
                let _ = writeln!(self.out, "  {result} = icmp sgt i64 {lhs}, {rhs}");
            }
            BinOp::Ge => {
                let _ = writeln!(self.out, "  {result} = icmp sge i64 {lhs}, {rhs}");
            }
            BinOp::Div | BinOp::Rem => unreachable!(),
        }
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

        let _ = writeln!(self.out, "  {is_zero} = icmp eq i64 {rhs}, 0");
        let _ = writeln!(
            self.out,
            "  br i1 {is_zero}, label %{zero_label}, label %{nonzero_label}"
        );
        let _ = writeln!(self.out, "{zero_label}:");
        let _ = writeln!(self.out, "  call void @sp_panic(ptr {zero_message})");
        self.out.push_str("  unreachable\n");

        // Guard INT64_MIN / -1 and INT64_MIN % -1 to prevent x86_64 SIGFPE UB.
        let _ = writeln!(self.out, "{nonzero_label}:");
        let is_min = self.next_temp("ismin");
        let is_neg_one = self.next_temp("isneg1");
        let is_overflow = self.next_temp("isovf");
        let _ = writeln!(
            self.out,
            "  {is_min} = icmp eq i64 {lhs}, -9223372036854775808"
        );
        let _ = writeln!(self.out, "  {is_neg_one} = icmp eq i64 {rhs}, -1");
        let _ = writeln!(self.out, "  {is_overflow} = and i1 {is_min}, {is_neg_one}");
        let _ = writeln!(
            self.out,
            "  br i1 {is_overflow}, label %{overflow_label}, label %{ok_label}"
        );
        let _ = writeln!(self.out, "{overflow_label}:");
        let _ = writeln!(self.out, "  call void @sp_panic(ptr {overflow_message})");
        self.out.push_str("  unreachable\n");

        let _ = writeln!(self.out, "{ok_label}:");
        let result = self.next_temp("idiv");
        let instruction = if bin_op == BinOp::Div { "sdiv" } else { "srem" };
        let _ = writeln!(self.out, "  {result} = {instruction} i64 {lhs}, {rhs}");
        result
    }

    fn emit_float_binary_op(&mut self, bin_op: BinOp, lhs: &str, rhs: &str) -> String {
        let result = self.next_temp("fbin");
        match bin_op {
            BinOp::Add => {
                let _ = writeln!(self.out, "  {result} = fadd double {lhs}, {rhs}");
            }
            BinOp::Sub => {
                let _ = writeln!(self.out, "  {result} = fsub double {lhs}, {rhs}");
            }
            BinOp::Mul => {
                let _ = writeln!(self.out, "  {result} = fmul double {lhs}, {rhs}");
            }
            BinOp::Div => {
                let _ = writeln!(self.out, "  {result} = fdiv double {lhs}, {rhs}");
            }
            BinOp::Rem => {
                let _ = writeln!(self.out, "  {result} = frem double {lhs}, {rhs}");
            }
            BinOp::Eq => {
                let _ = writeln!(self.out, "  {result} = fcmp oeq double {lhs}, {rhs}");
            }
            BinOp::Ne => {
                let _ = writeln!(self.out, "  {result} = fcmp une double {lhs}, {rhs}");
            }
            BinOp::Lt => {
                let _ = writeln!(self.out, "  {result} = fcmp olt double {lhs}, {rhs}");
            }
            BinOp::Le => {
                let _ = writeln!(self.out, "  {result} = fcmp ole double {lhs}, {rhs}");
            }
            BinOp::Gt => {
                let _ = writeln!(self.out, "  {result} = fcmp ogt double {lhs}, {rhs}");
            }
            BinOp::Ge => {
                let _ = writeln!(self.out, "  {result} = fcmp oge double {lhs}, {rhs}");
            }
        }
        result
    }

    fn emit_cast(
        &mut self,
        value: &str,
        source_type_id: TypeId,
        target_type_id: TypeId,
    ) -> Result<String, String> {
        let source_type = self.mir_type(source_type_id)?;
        let target_type = self.mir_type(target_type_id)?;
        match (source_type, target_type) {
            (MirType::Int | MirType::Enum { .. }, MirType::Int)
            | (MirType::Float, MirType::Float)
            | (MirType::Bool, MirType::Bool)
            | (MirType::Int, MirType::Enum { .. }) => Ok(value.to_string()),
            (MirType::Int | MirType::Enum { .. }, MirType::Float) => {
                let result = self.next_temp("itof");
                let _ = writeln!(self.out, "  {result} = sitofp i64 {value} to double");
                Ok(result)
            }
            (MirType::Float, MirType::Int) => {
                // Guard NaN, +inf, -inf, and out-of-i64-range values before fptosi.
                // 2^63 = 0x43E0000000000000, -2^63 = 0xC3E0000000000000.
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

                let _ = writeln!(self.out, "  {is_nan} = fcmp uno double {value}, 0.0");
                let _ = writeln!(
                    self.out,
                    "  {too_high} = fcmp oge double {value}, 0x43E0000000000000"
                );
                let _ = writeln!(
                    self.out,
                    "  {too_low} = fcmp olt double {value}, 0xC3E0000000000000"
                );
                let _ = writeln!(self.out, "  {is_nan_or_high} = or i1 {is_nan}, {too_high}");
                let _ = writeln!(
                    self.out,
                    "  {is_out_of_range} = or i1 {is_nan_or_high}, {too_low}"
                );
                let _ = writeln!(
                    self.out,
                    "  br i1 {is_out_of_range}, label %{panic_label}, label %{ok_label}"
                );
                let _ = writeln!(self.out, "{panic_label}:");
                let _ = writeln!(self.out, "  call void @sp_panic(ptr {message})");
                self.out.push_str("  unreachable\n");
                let _ = writeln!(self.out, "{ok_label}:");
                let result = self.next_temp("ftoi");
                let _ = writeln!(self.out, "  {result} = fptosi double {value} to i64");
                Ok(result)
            }
            (MirType::Bool, MirType::Int) => {
                let result = self.next_temp("btoi");
                let _ = writeln!(self.out, "  {result} = zext i1 {value} to i64");
                Ok(result)
            }
            (MirType::Int, MirType::Bool) => {
                let result = self.next_temp("itob");
                let _ = writeln!(self.out, "  {result} = icmp ne i64 {value}, 0");
                Ok(result)
            }
            (source, target) => Err(format!(
                "Unsupported cast from {source:?} to {target:?} in Phase 1B"
            )),
        }
    }

    fn emit_terminator(&mut self, terminator: &Terminator) -> Result<(), String> {
        match terminator {
            Terminator::Goto { target } => {
                let _ = writeln!(self.out, "  br label %bb{target}");
                Ok(())
            }
            Terminator::Switch {
                value,
                targets,
                otherwise,
            } => {
                let (cond_value, type_id) = self.emit_operand(value)?;
                if self.is_bool(type_id) {
                    let true_block = targets
                        .iter()
                        .find(|entry| entry.value != 0)
                        .map_or(*otherwise, |entry| entry.target);
                    let false_block = targets
                        .iter()
                        .find(|entry| entry.value == 0)
                        .map_or(*otherwise, |entry| entry.target);
                    let _ = writeln!(
                        self.out,
                        "  br i1 {cond_value}, label %bb{true_block}, label %bb{false_block}"
                    );
                    return Ok(());
                }
                let _ = writeln!(
                    self.out,
                    "  switch i64 {cond_value}, label %bb{otherwise} ["
                );
                for entry in targets {
                    let _ = writeln!(
                        self.out,
                        "    i64 {}, label %bb{}",
                        entry.value, entry.target
                    );
                }
                self.out.push_str("  ]\n");
                Ok(())
            }
            Terminator::Call {
                callee: Callee::Direct { func_id },
                args,
                dest,
                next_block,
                ..
            } => {
                let callee_func = self
                    .program
                    .functions
                    .iter()
                    .find(|func| func.id == *func_id)
                    .ok_or_else(|| format!("invalid callee FuncId {func_id}"))?;
                let callee_symbol = func_symbol(callee_func);
                let return_type = llvm_ssa_type(self.program, callee_func.return_type)?;

                let mut arg_strings = Vec::with_capacity(args.len());
                for arg in args {
                    let (arg_value, arg_type_id) = self.emit_operand(arg)?;
                    let arg_type = llvm_ssa_type(self.program, arg_type_id)?;
                    arg_strings.push(format!("{arg_type} {arg_value}"));
                }

                if self.is_void(callee_func.return_type) {
                    let _ = writeln!(
                        self.out,
                        "  call void {callee_symbol}({})",
                        arg_strings.join(", ")
                    );
                } else {
                    let result = self.next_temp("call");
                    let _ = writeln!(
                        self.out,
                        "  {result} = call {return_type} {callee_symbol}({})",
                        arg_strings.join(", ")
                    );
                    let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
                    self.store_ssa_to_ptr(&result, &dest_ptr, dest_type_id)?;
                }
                let _ = writeln!(self.out, "  br label %bb{next_block}");
                Ok(())
            }
            Terminator::Return => {
                if self.is_void(self.func.return_type) {
                    self.out.push_str("  ret void\n");
                } else {
                    let return_type = llvm_ssa_type(self.program, self.func.return_type)?;
                    let value = self.load_ssa_from_ptr("%loc_0", self.func.return_type)?;
                    let _ = writeln!(self.out, "  ret {return_type} {value}");
                }
                Ok(())
            }
            Terminator::Panic { message, .. } => {
                let message_symbol = self.pool.intern(message);
                let _ = writeln!(self.out, "  call void @sp_panic(ptr {message_symbol})");
                self.out.push_str("  unreachable\n");
                Ok(())
            }
            Terminator::Unreachable => {
                self.out.push_str("  unreachable\n");
                Ok(())
            }
            other => Err(format!(
                "Terminator {other:?} is not supported in Phase 1B LLVM codegen"
            )),
        }
    }
}

#[cfg(test)]
#[path = "codegen_test.rs"]
mod tests;
