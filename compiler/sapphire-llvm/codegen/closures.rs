//! LLVM 18 lowering for Phase 5A fat closures, indirect calls, and `Array.sort_by`.
//!
//! Each Sapphire `FunctionType` value is represented as `{ ptr, ptr }` holding
//! `(fn_ptr, env_ptr)`. Captureless closures carry a null `env_ptr` with zero
//! heap allocation; capturing closures allocate an RC `SpClosureEnvHeader`.

use sapphire_mir::{BlockId, FuncId, Lvalue, MirType, Operand, TypeId};

use super::FunctionCodegen;
use crate::emitter::{func_symbol, llvm_ssa_type};
use crate::error::LlvmCodegenError;
use crate::layout::compute_type_layout_with_target;

// LLVM layout constants for fat closure values `{ fn_ptr, env_ptr }`, pinned
// against `sapphire_runtime::closure::SpClosureValue` in `abi_layout_test.rs`.
pub(crate) const CLOSURE_VALUE_LLVM_TYPE: &str = "{ ptr, ptr }";
pub(crate) const CLOSURE_FIELD_FN: u32 = 0;
pub(crate) const CLOSURE_FIELD_ENV: u32 = 1;

impl FunctionCodegen<'_> {
    /// Emits `Rvalue::MakeClosure { func_id, env }` into `dest_ptr` (`{ ptr, ptr }`).
    pub(super) fn emit_make_closure(
        &mut self,
        func_id: FuncId,
        env: &Operand,
        dest_ptr: &str,
        _dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let callee_func = self
            .program
            .functions
            .iter()
            .find(|func| func.id == func_id)
            .ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!("invalid closure FuncId {func_id}"))
            })?;
        let fn_symbol = func_symbol(callee_func);

        let (env_src_ptr, env_type_id) = match env {
            Operand::Move { lvalue } | Operand::Copy { lvalue } => {
                let (ptr, tid) = self.emit_lvalue_ptr(lvalue)?;
                if matches!(env, Operand::Copy { .. }) {
                    self.emit_rc_retain_value(&ptr, tid)?;
                }
                (ptr, tid)
            }
            other => self.spill_operand_to_stack(other)?,
        };

        let env_layout =
            compute_type_layout_with_target(self.program, env_type_id, self.type_descs.target())?;
        let env_hdr = if env_layout.size == 0 {
            "null".to_string()
        } else {
            let env_desc = self
                .type_descs
                .intern(self.program, env_type_id, self.pool)?;
            let alloc_tmp = self.next_temp("cl_env");
            self.emit_line(format_args!(
                "  {alloc_tmp} = call ptr @sp_closure_env_alloc(ptr {env_desc}, ptr {env_src_ptr})"
            ));
            alloc_tmp
        };

        let fn_slot = self.next_temp("cl_fnp");
        let env_slot = self.next_temp("cl_envp");
        self.emit_line(format_args!(
            "  {fn_slot} = getelementptr inbounds {CLOSURE_VALUE_LLVM_TYPE}, ptr {dest_ptr}, i32 0, i32 {CLOSURE_FIELD_FN}"
        ));
        self.emit_line(format_args!("  store ptr {fn_symbol}, ptr {fn_slot}"));
        self.emit_line(format_args!(
            "  {env_slot} = getelementptr inbounds {CLOSURE_VALUE_LLVM_TYPE}, ptr {dest_ptr}, i32 0, i32 {CLOSURE_FIELD_ENV}"
        ));
        self.emit_line(format_args!("  store ptr {env_hdr}, ptr {env_slot}"));
        Ok(())
    }

    /// Loads `(fn_ptr, env_data, fn_type_id, owned_env_hdr)` from a closure operand.
    fn load_closure_parts(
        &mut self,
        operand: &Operand,
    ) -> Result<(String, String, TypeId, Option<String>), LlvmCodegenError> {
        let (closure_ptr, fn_type_id, is_owned) =
            if matches!(operand, Operand::Borrow { .. } | Operand::BorrowVar { .. }) {
                let (ptr, tid) = self.emit_borrowed_collection_ptr(operand)?;
                (ptr, tid, false)
            } else {
                let value = self.emit_operand(operand)?;
                if let MirType::Borrow { inner, .. } = *self.mir_type(value.type_id)? {
                    (value.ssa, inner, false)
                } else {
                    let mem_type = crate::emitter::llvm_mem_type(self.program, value.type_id)?;
                    let slot = self.emit_entry_alloca("cl_spill", &mem_type, None);
                    self.store_ssa_to_ptr(&value.ssa, &slot, value.type_id)?;
                    (slot, value.type_id, true)
                }
            };
        let fn_slot = self.next_temp("ic_fnp");
        let fn_ptr = self.next_temp("ic_fn");
        let env_slot = self.next_temp("ic_envp");
        let env_hdr = self.next_temp("ic_hdr");
        let env_data = self.next_temp("ic_data");
        self.emit_line(format_args!(
            "  {fn_slot} = getelementptr inbounds {CLOSURE_VALUE_LLVM_TYPE}, ptr {closure_ptr}, i32 0, i32 {CLOSURE_FIELD_FN}"
        ));
        self.emit_line(format_args!("  {fn_ptr} = load ptr, ptr {fn_slot}"));
        self.emit_line(format_args!(
            "  {env_slot} = getelementptr inbounds {CLOSURE_VALUE_LLVM_TYPE}, ptr {closure_ptr}, i32 0, i32 {CLOSURE_FIELD_ENV}"
        ));
        self.emit_line(format_args!("  {env_hdr} = load ptr, ptr {env_slot}"));
        self.emit_line(format_args!(
            "  {env_data} = call ptr @sp_closure_env_data(ptr {env_hdr})"
        ));
        let owned_hdr = if is_owned { Some(env_hdr) } else { None };
        Ok((fn_ptr, env_data, fn_type_id, owned_hdr))
    }

    /// Emits `Terminator::Call` with `Callee::Indirect`.
    pub(super) fn emit_indirect_call(
        &mut self,
        callee: &Operand,
        args: &[Operand],
        dest: &Lvalue,
        next_block: BlockId,
    ) -> Result<(), LlvmCodegenError> {
        let (fn_ptr, env_data, fn_type_id, owned_env_hdr) = self.load_closure_parts(callee)?;
        let MirType::Function { return_type, .. } = *self.mir_type(fn_type_id)? else {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "Callee::Indirect operand must be FunctionType, got {:?}",
                self.mir_type(fn_type_id)?
            )));
        };
        let llvm_ret = llvm_ssa_type(self.program, return_type)?;

        let mut arg_strings = Vec::with_capacity(args.len() + 1);
        arg_strings.push(format!("ptr {env_data}"));
        for arg in args {
            let arg_val = self.emit_operand(arg)?;
            arg_strings.push(format!("{} {}", arg_val.llvm_type, arg_val.ssa));
        }

        if self.is_void(return_type) {
            self.emit_line(format_args!(
                "  call void {fn_ptr}({})",
                arg_strings.join(", ")
            ));
            if let Some(hdr) = owned_env_hdr {
                self.emit_line(format_args!(
                    "  call void @sp_closure_env_release(ptr {hdr})"
                ));
            }
        } else {
            let result = self.next_temp("icall");
            self.emit_line(format_args!(
                "  {result} = call {llvm_ret} {fn_ptr}({})",
                arg_strings.join(", ")
            ));
            if let Some(hdr) = owned_env_hdr {
                self.emit_line(format_args!(
                    "  call void @sp_closure_env_release(ptr {hdr})"
                ));
            }
            let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
            self.store_ssa_to_ptr(&result, &dest_ptr, dest_type_id)?;
        }
        self.emit_line(format_args!("  br label %bb{next_block}"));
        Ok(())
    }

    /// Emits `@intrinsic(Array.sort_by)` using a deduplicated comparator trampoline.
    pub(super) fn emit_array_sort_by(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (arr_slot, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "Array.sort_by")?)?;
        let (fn_ptr, env_data, fn_type_id, owned_env_hdr) =
            self.load_closure_parts(Self::require_arg(args, 1, "Array.sort_by")?)?;
        let trampoline = self
            .type_descs
            .intern_sort_cmp_trampoline(self.program, fn_type_id)?;
        let reverse = self.emit_operand(Self::require_arg(args, 2, "Array.sort_by")?)?;
        let in_place = self.emit_operand(Self::require_arg(args, 3, "Array.sort_by")?)?;
        let res = self.next_temp("asort_by");
        self.emit_line(format_args!(
            "  {res} = call ptr @sp_array_sort_by(ptr {arr_slot}, ptr {trampoline}, ptr {fn_ptr}, ptr {env_data}, i1 {}, i1 {})",
            reverse.ssa, in_place.ssa
        ));
        if let Some(hdr) = owned_env_hdr {
            self.emit_line(format_args!(
                "  call void @sp_closure_env_release(ptr {hdr})"
            ));
        }
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }
}
