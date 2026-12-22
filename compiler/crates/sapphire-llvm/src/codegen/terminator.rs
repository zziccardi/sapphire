//! Control-flow terminator LLVM lowering: branches, switches, calls, and returns.

use sapphire_mir::{BlockId, Callee, FuncId, Lvalue, Operand, SwitchTarget, Terminator};

use super::FunctionCodegen;
use crate::emitter::{func_symbol, llvm_ssa_type};
use crate::error::LlvmCodegenError;

impl FunctionCodegen<'_> {
    pub(super) fn emit_terminator(
        &mut self,
        terminator: &Terminator,
    ) -> Result<(), LlvmCodegenError> {
        match terminator {
            Terminator::Goto { target } => {
                self.emit_line(format_args!("  br label %bb{target}"));
                Ok(())
            }
            Terminator::Switch {
                value,
                targets,
                otherwise,
            } => self.emit_switch(value, targets, *otherwise),
            Terminator::Call {
                callee: Callee::Direct { func_id },
                args,
                dest,
                next_block,
                ..
            } => self.emit_direct_call(*func_id, args, dest, *next_block),
            Terminator::Return => {
                if self.is_void(self.func.return_type) {
                    self.out.push_str("  ret void\n");
                } else {
                    let return_type = llvm_ssa_type(self.program, self.func.return_type)?;
                    let value = self.load_ssa_from_ptr("%loc_0", self.func.return_type)?;
                    self.emit_line(format_args!("  ret {return_type} {value}"));
                }
                Ok(())
            }
            Terminator::Panic { message, .. } => {
                let message_symbol = self.pool.intern(message);
                self.emit_line(format_args!("  call void @sp_panic(ptr {message_symbol})"));
                self.out.push_str("  unreachable\n");
                Ok(())
            }
            Terminator::Unreachable => {
                self.out.push_str("  unreachable\n");
                Ok(())
            }
            other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Terminator {other:?} is not supported in Phase 1B LLVM codegen"
            ))),
        }
    }

    fn emit_switch(
        &mut self,
        value: &Operand,
        targets: &[SwitchTarget],
        otherwise: BlockId,
    ) -> Result<(), LlvmCodegenError> {
        let (cond_value, type_id) = self.emit_operand(value)?;
        if self.is_bool(type_id) {
            let true_block = targets
                .iter()
                .find(|entry| entry.value != 0)
                .map_or(otherwise, |entry| entry.target);
            let false_block = targets
                .iter()
                .find(|entry| entry.value == 0)
                .map_or(otherwise, |entry| entry.target);
            self.emit_line(format_args!(
                "  br i1 {cond_value}, label %bb{true_block}, label %bb{false_block}"
            ));
            return Ok(());
        }
        self.emit_line(format_args!(
            "  switch i64 {cond_value}, label %bb{otherwise} ["
        ));
        for entry in targets {
            self.emit_line(format_args!(
                "    i64 {}, label %bb{}",
                entry.value, entry.target
            ));
        }
        self.out.push_str("  ]\n");
        Ok(())
    }

    fn emit_direct_call(
        &mut self,
        func_id: FuncId,
        args: &[Operand],
        dest: &Lvalue,
        next_block: BlockId,
    ) -> Result<(), LlvmCodegenError> {
        let callee_func = self
            .program
            .functions
            .iter()
            .find(|func| func.id == func_id)
            .ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!("invalid callee FuncId {func_id}"))
            })?;
        let callee_symbol = func_symbol(callee_func);
        let return_type = llvm_ssa_type(self.program, callee_func.return_type)?;

        let mut arg_strings = Vec::with_capacity(args.len());
        for arg in args {
            let (arg_value, arg_type_id) = self.emit_operand(arg)?;
            let arg_type = llvm_ssa_type(self.program, arg_type_id)?;
            arg_strings.push(format!("{arg_type} {arg_value}"));
        }

        if self.is_void(callee_func.return_type) {
            self.emit_line(format_args!(
                "  call void {callee_symbol}({})",
                arg_strings.join(", ")
            ));
        } else {
            let result = self.next_temp("call");
            self.emit_line(format_args!(
                "  {result} = call {return_type} {callee_symbol}({})",
                arg_strings.join(", ")
            ));
            let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
            self.store_ssa_to_ptr(&result, &dest_ptr, dest_type_id)?;
        }
        self.emit_line(format_args!("  br label %bb{next_block}"));
        Ok(())
    }
}
