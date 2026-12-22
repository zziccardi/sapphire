//! LLVM 18 IR lowering for Sapphire optionals (`T?` and nested `T??`).
//!
//! Every `Optional<T>` lowers to the inline tagged aggregate `{ i8, <T> }`
//! where field 0 is the 1-byte presence tag (`0` = `none`, `1` = present) and
//! field 1 holds the aligned payload. Nested optionals (`T??`) compose naturally
//! as `{ i8, { i8, <T> } }` without special-casing or heap allocation.

use sapphire_mir::{Lvalue, MirType, Operand, TypeId};

use crate::emitter::llvm_mem_type;
use crate::error::LlvmCodegenError;

use super::FunctionCodegen;

impl FunctionCodegen<'_> {
    /// Projects an `Optional<T>` pointer to its payload slot (field 1) via
    /// `getelementptr inbounds`.
    pub(super) fn emit_unwrap_optional_ptr(
        &mut self,
        base_ptr: &str,
        current_type_id: TypeId,
    ) -> Result<(String, TypeId), LlvmCodegenError> {
        let MirType::Optional { inner } = *self.mir_type(current_type_id)? else {
            return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "UnwrapOptional projection on non-optional {:?}",
                self.mir_type(current_type_id)?
            )));
        };
        let optional_type = llvm_mem_type(self.program, current_type_id)?;
        let payload_ptr = self.next_temp("opt_val_ptr");
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {optional_type}, ptr {base_ptr}, i32 0, i32 1"
        ));
        Ok((payload_ptr, inner))
    }

    /// Writes a present `Optional<T>` aggregate (`tag = 1` + payload) directly
    /// into `dest_ptr` using `getelementptr inbounds`.
    pub(super) fn emit_optional_aggregate(
        &mut self,
        fields: &[Operand],
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let MirType::Optional { inner } = *self.mir_type(dest_type_id)? else {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "Optional aggregate destination TypeId {dest_type_id} is not Optional"
            )));
        };
        if fields.len() != 1 {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "Optional aggregate expects 1 payload operand, got {}",
                fields.len()
            )));
        }
        let payload = self.emit_operand(&fields[0])?;
        let optional_type = llvm_mem_type(self.program, dest_type_id)?;
        let tag_ptr = self.next_temp("opt_tag_ptr");
        let payload_ptr = self.next_temp("opt_pay_ptr");
        // Write presence tag 1 and payload directly into `dest_ptr` so nested
        // structs and optionals avoid redundant aggregate copies before SROA.
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {optional_type}, ptr {dest_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  store i8 1, ptr {tag_ptr}"));
        self.emit_line(format_args!(
            "  {payload_ptr} = getelementptr inbounds {optional_type}, ptr {dest_ptr}, i32 0, i32 1"
        ));
        self.store_ssa_to_ptr(&payload.ssa, &payload_ptr, inner)
    }

    /// Reads the presence discriminant (field 0) of an `Optional<T>` via
    /// `getelementptr inbounds` and stores it into `dest_ptr`.
    pub(super) fn emit_optional_tag(
        &mut self,
        lvalue: &Lvalue,
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let (opt_ptr, opt_type_id) = self.emit_lvalue_ptr(lvalue)?;
        if !matches!(self.mir_type(opt_type_id)?, MirType::Optional { .. }) {
            return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Tag rvalue on {:?} is not supported in Phase 2B",
                self.mir_type(opt_type_id)?
            )));
        }
        let optional_type = llvm_mem_type(self.program, opt_type_id)?;
        let tag_ptr = self.next_temp("tag_ptr");
        let raw_tag = self.next_temp("tag_raw");
        self.emit_line(format_args!(
            "  {tag_ptr} = getelementptr inbounds {optional_type}, ptr {opt_ptr}, i32 0, i32 0"
        ));
        self.emit_line(format_args!("  {raw_tag} = load i8, ptr {tag_ptr}"));
        if self.is_bool(dest_type_id) {
            let tag_bool = self.next_temp("tag_bool");
            self.emit_line(format_args!("  {tag_bool} = icmp ne i8 {raw_tag}, 0"));
            return self.store_ssa_to_ptr(&tag_bool, dest_ptr, dest_type_id);
        }
        let tag_int = self.next_temp("tag_i64");
        self.emit_line(format_args!("  {tag_int} = zext i8 {raw_tag} to i64"));
        self.store_ssa_to_ptr(&tag_int, dest_ptr, dest_type_id)
    }
}
