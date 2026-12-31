//! LLVM 18 lowering for Phase 5B heap smart references (`Ref<T>`, `SharedRef<T>`, `WeakRef<T>`).

use sapphire_mir::{BlockId, Lvalue, MirType, Operand};

use super::FunctionCodegen;
use crate::error::LlvmCodegenError;

impl FunctionCodegen<'_> {
    /// Dispatches Phase 5B `RefInit`, `SharedRef*`, and `WeakRefUpgrade` intrinsics.
    pub(super) fn try_emit_ref_intrinsic(
        &mut self,
        name: &str,
        args: &[Operand],
        dest: &Lvalue,
        next_block: BlockId,
    ) -> Result<bool, LlvmCodegenError> {
        match name {
            "RefInit" => self.emit_ref_init(args, dest)?,
            "SharedRefInit" => self.emit_shared_ref_init(args, dest)?,
            "SharedRefShare" => self.emit_shared_ref_op("@sp_shared_retain", args, dest)?,
            "SharedRefDowngrade" => self.emit_shared_ref_op("@sp_shared_downgrade", args, dest)?,
            "WeakRefUpgrade" => self.emit_weak_ref_upgrade(args, dest)?,
            _ => return Ok(false),
        }
        self.emit_line(format_args!("  br label %bb{next_block}"));
        Ok(true)
    }

    fn emit_ref_init(&mut self, args: &[Operand], dest: &Lvalue) -> Result<(), LlvmCodegenError> {
        let (val_ptr, val_type_id) =
            self.spill_operand_to_stack(Self::require_arg(args, 0, "RefInit")?)?;
        let type_desc = self
            .type_descs
            .intern(self.program, val_type_id, self.pool)?;
        let handle = self.next_temp("ref_init");
        self.emit_line(format_args!(
            "  {handle} = call ptr @sp_ref_init(ptr {type_desc}, ptr {val_ptr})"
        ));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&handle, &dest_ptr, dest_type_id)
    }

    fn emit_shared_ref_init(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        let val = self.emit_operand(Self::require_arg(args, 0, "SharedRefInit")?)?;
        let handle = self.next_temp("sref_init");
        if matches!(self.mir_type(val.type_id)?, MirType::Ref { .. }) {
            // Promoting `Ref<T>` -> `SharedRef<T>` moves payload bytes directly
            // and frees the old unique-ref header without running `T.__del__`.
            self.emit_line(format_args!(
                "  {handle} = call ptr @sp_shared_from_ref(ptr {})",
                val.ssa
            ));
        } else {
            let mem_type = crate::emitter::llvm_mem_type(self.program, val.type_id)?;
            let slot = self.emit_entry_alloca("sref_spill", &mem_type, None);
            self.store_ssa_to_ptr(&val.ssa, &slot, val.type_id)?;
            let type_desc = self
                .type_descs
                .intern(self.program, val.type_id, self.pool)?;
            self.emit_line(format_args!(
                "  {handle} = call ptr @sp_shared_init(ptr {type_desc}, ptr {slot})"
            ));
        }
        self.store_ssa_to_ptr(&handle, &dest_ptr, dest_type_id)
    }

    fn emit_shared_ref_op(
        &mut self,
        symbol: &str,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (slot_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, symbol)?)?;
        let handle = self.next_temp("sref_h");
        let res = self.next_temp("sref_op");
        self.emit_line(format_args!("  {handle} = load ptr, ptr {slot_ptr}"));
        self.emit_line(format_args!("  {res} = call ptr {symbol}(ptr {handle})"));
        let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(dest)?;
        self.store_ssa_to_ptr(&res, &dest_ptr, dest_type_id)
    }

    fn emit_weak_ref_upgrade(
        &mut self,
        args: &[Operand],
        dest: &Lvalue,
    ) -> Result<(), LlvmCodegenError> {
        let (slot_ptr, _) =
            self.emit_borrowed_collection_ptr(Self::require_arg(args, 0, "WeakRefUpgrade")?)?;
        let handle = self.next_temp("wref_h");
        let upgraded = self.next_temp("wref_up");
        self.emit_line(format_args!("  {handle} = load ptr, ptr {slot_ptr}"));
        self.emit_line(format_args!(
            "  {upgraded} = call ptr @sp_weak_upgrade(ptr {handle})"
        ));
        self.store_nullable_ptr_as_optional(&upgraded, dest)
    }
}
