//! Function-level MIR-to-LLVM 18 IR code generation (Phase 1B scalars & CFG).

mod ops;
mod terminator;

use std::fmt::{self, Write};

use sapphire_mir::{
    AggregateKind, ConstValue, Lvalue, MirFunction, MirProgram, MirType, Operand, Projection,
    Rvalue, Statement, TypeId,
};

use crate::emitter::{
    func_symbol, global_symbol, llvm_float_hex, llvm_mem_type, llvm_ssa_type,
    resolve_enum_int_value, StringPool,
};
use crate::error::LlvmCodegenError;

/// Emits the full LLVM 18 function definition for `func` into `out`.
pub(crate) fn emit_function(
    program: &MirProgram,
    func: &MirFunction,
    pool: &mut StringPool,
    out: &mut String,
) -> Result<(), LlvmCodegenError> {
    let mut codegen = FunctionCodegen {
        program,
        func,
        pool,
        out,
        temp_counter: 0,
    };
    codegen.emit()
}

pub(super) struct FunctionCodegen<'a> {
    pub(super) program: &'a MirProgram,
    pub(super) func: &'a MirFunction,
    pub(super) pool: &'a mut StringPool,
    pub(super) out: &'a mut String,
    temp_counter: u32,
}

impl<'a> FunctionCodegen<'a> {
    pub(super) fn emit_line(&mut self, args: fmt::Arguments<'_>) {
        // Writing to an in-memory `String` is infallible (`fmt::Write` never errors).
        let _ = self.out.write_fmt(args);
        self.out.push('\n');
    }

    pub(super) fn next_temp(&mut self, prefix: &str) -> String {
        let id = self.temp_counter;
        self.temp_counter += 1;
        format!("%{prefix}_{id}")
    }

    pub(super) fn next_label(&mut self, prefix: &str) -> String {
        let id = self.temp_counter;
        self.temp_counter += 1;
        format!("{prefix}_{id}")
    }

    pub(super) fn mir_type(&self, type_id: TypeId) -> Result<&'a MirType, LlvmCodegenError> {
        self.program
            .types
            .get(type_id as usize)
            .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))
    }

    pub(super) fn is_void(&self, type_id: TypeId) -> bool {
        matches!(
            self.program.types.get(type_id as usize),
            Some(MirType::Void)
        )
    }

    pub(super) fn is_bool(&self, type_id: TypeId) -> bool {
        matches!(
            self.program.types.get(type_id as usize),
            Some(MirType::Bool)
        )
    }

    fn emit(&mut self) -> Result<(), LlvmCodegenError> {
        let return_type = llvm_ssa_type(self.program, self.func.return_type)?;
        let symbol = func_symbol(self.func);
        let mut param_signatures = Vec::with_capacity(self.func.params.len());
        for (i, &param_id) in self.func.params.iter().enumerate() {
            let local = self.func.locals.get(param_id as usize).ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!("invalid param LocalId _{param_id}"))
            })?;
            let param_type = llvm_ssa_type(self.program, local.type_id)?;
            param_signatures.push(format!("{param_type} %arg_{i}"));
        }

        self.emit_line(format_args!(
            "define internal {return_type} {symbol}({}) {{",
            param_signatures.join(", ")
        ));
        self.out.push_str("entry:\n");

        // Emit entry-block `alloca` slots for all non-void locals rather than
        // building SSA phi nodes directly; LLVM's `mem2reg` promotes them to
        // registers cleanly at `-O2` while keeping lowering simple and uniform.
        for local in &self.func.locals {
            if self.is_void(local.type_id) {
                continue;
            }
            let mem_type = llvm_mem_type(self.program, local.type_id)?;
            self.emit_line(format_args!("  %loc_{} = alloca {mem_type}", local.id));
        }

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
            self.emit_line(format_args!("bb{}:", block.id));
            for statement in &block.statements {
                self.emit_statement(statement)?;
            }
            self.emit_terminator(&block.terminator)?;
        }

        self.out.push_str("}\n");
        Ok(())
    }

    pub(super) fn store_ssa_to_ptr(
        &mut self,
        value: &str,
        ptr: &str,
        type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        if self.is_void(type_id) {
            return Ok(());
        }
        // Booleans live in SSA as `i1` (for `br i1`/`icmp`) but in memory as `i8`
        // so stack slots, globals, and aggregates have byte-aligned ABI layout.
        if self.is_bool(type_id) {
            let extended = self.next_temp("bext");
            self.emit_line(format_args!("  {extended} = zext i1 {value} to i8"));
            self.emit_line(format_args!("  store i8 {extended}, ptr {ptr}"));
            return Ok(());
        }
        let mem_type = llvm_mem_type(self.program, type_id)?;
        self.emit_line(format_args!("  store {mem_type} {value}, ptr {ptr}"));
        Ok(())
    }

    pub(super) fn load_ssa_from_ptr(
        &mut self,
        ptr: &str,
        type_id: TypeId,
    ) -> Result<String, LlvmCodegenError> {
        if self.is_void(type_id) {
            return Ok(String::new());
        }
        if self.is_bool(type_id) {
            let raw = self.next_temp("braw");
            let value = self.next_temp("bval");
            self.emit_line(format_args!("  {raw} = load i8, ptr {ptr}"));
            self.emit_line(format_args!("  {value} = trunc i8 {raw} to i1"));
            return Ok(value);
        }
        let mem_type = llvm_mem_type(self.program, type_id)?;
        let value = self.next_temp("ld");
        self.emit_line(format_args!("  {value} = load {mem_type}, ptr {ptr}"));
        Ok(value)
    }

    /// Computes `(llvm_ptr_expr, resulting_type_id)` for an `Lvalue`.
    pub(super) fn emit_lvalue_ptr(
        &mut self,
        lvalue: &Lvalue,
    ) -> Result<(String, TypeId), LlvmCodegenError> {
        let (mut ptr, mut current_type_id) = if let Some(global_id) = lvalue.global_id {
            let global = self
                .program
                .globals
                .iter()
                .find(|entry| entry.id == global_id)
                .ok_or_else(|| {
                    LlvmCodegenError::InvalidMirRef(format!("invalid GlobalId @{global_id}"))
                })?;
            (global_symbol(global), global.type_id)
        } else {
            let local = self.func.locals.get(lvalue.local as usize).ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!("invalid LocalId _{}", lvalue.local))
            })?;
            (format!("%loc_{}", local.id), local.type_id)
        };

        for projection in &lvalue.projections {
            match projection {
                Projection::Field { index } => {
                    let current_type = self.mir_type(current_type_id)?;
                    let MirType::MultiReturn { types } = current_type else {
                        return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                            "Field projection on {current_type:?} is not supported in Phase 1B"
                        )));
                    };
                    let field_type_id = *types.get(*index as usize).ok_or_else(|| {
                        LlvmCodegenError::InvalidMirRef(format!(
                            "MultiReturn field index {index} out of range"
                        ))
                    })?;
                    let aggregate_type = llvm_mem_type(self.program, current_type_id)?;
                    let field_ptr = self.next_temp("gep");
                    self.emit_line(format_args!(
                        "  {field_ptr} = getelementptr inbounds {aggregate_type}, ptr {ptr}, i32 0, i32 {index}"
                    ));
                    ptr = field_ptr;
                    current_type_id = field_type_id;
                }
                other => {
                    return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                        "Lvalue projection {other:?} is not supported in Phase 1B"
                    )));
                }
            }
        }
        Ok((ptr, current_type_id))
    }

    pub(super) fn emit_operand(
        &mut self,
        operand: &Operand,
    ) -> Result<(String, TypeId), LlvmCodegenError> {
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
                        return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                            "Constant {other:?} is not supported in Phase 1B LLVM codegen"
                        )));
                    }
                };
                Ok((const_str, *type_id))
            }
            other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Operand {other:?} is not supported in Phase 1B LLVM codegen"
            ))),
        }
    }

    fn emit_statement(&mut self, statement: &Statement) -> Result<(), LlvmCodegenError> {
        match statement {
            Statement::Assign { lvalue, rvalue, .. } => {
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(lvalue)?;
                self.emit_rvalue_into(rvalue, &dest_ptr, dest_type_id)
            }
            Statement::StartLocal { .. } | Statement::EndLocal { .. } | Statement::NoOp => Ok(()),
            other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Statement {other:?} is not supported in Phase 1B LLVM codegen"
            ))),
        }
    }

    fn emit_rvalue_into(
        &mut self,
        rvalue: &Rvalue,
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        match rvalue {
            Rvalue::Use { operand } => {
                let (value, _type_id) = self.emit_operand(operand)?;
                self.store_ssa_to_ptr(&value, dest_ptr, dest_type_id)
            }
            Rvalue::UnaryOp { op, operand } => {
                let (value, type_id) = self.emit_operand(operand)?;
                let result = self.emit_unary_op(*op, &value, type_id)?;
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
            } => self.emit_multireturn_aggregate(fields, dest_ptr, dest_type_id),
            other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Rvalue {other:?} is not supported in Phase 1B LLVM codegen"
            ))),
        }
    }

    fn emit_multireturn_aggregate(
        &mut self,
        fields: &[Operand],
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let aggregate_type = llvm_mem_type(self.program, dest_type_id)?;
        let mut current = "undef".to_string();
        for (i, field_operand) in fields.iter().enumerate() {
            let (value, type_id) = self.emit_operand(field_operand)?;
            let (slot_type, slot_value) = if self.is_bool(type_id) {
                let extended = self.next_temp("mbext");
                self.emit_line(format_args!("  {extended} = zext i1 {value} to i8"));
                ("i8".to_string(), extended)
            } else {
                (llvm_mem_type(self.program, type_id)?, value)
            };
            let next = self.next_temp("mr");
            self.emit_line(format_args!(
                "  {next} = insertvalue {aggregate_type} {current}, {slot_type} {slot_value}, {i}"
            ));
            current = next;
        }
        self.store_ssa_to_ptr(&current, dest_ptr, dest_type_id)
    }
}

#[cfg(test)]
#[path = "../codegen_test.rs"]
mod tests;
