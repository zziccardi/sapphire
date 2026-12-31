//! Function-level MIR-to-LLVM 18 IR code generation (scalars, structs, optionals & CFG).
//!
//! See `compiler/README.md` for an LLVM 18 IR primer (entry-block `alloca` +
//! `mem2reg` vs. manual `phi` nodes, opaque `ptr`, `getelementptr`, and SROA).

mod arenas;
pub(crate) mod closures;
mod collections;
pub(crate) mod drops;
mod maps;
mod ops;
mod optionals;
mod refs;
mod stdlib;
mod strings;
mod terminator;

use std::fmt::{self, Write};

use sapphire_mir::{
    AggregateKind, ConstValue, Lvalue, MirFunction, MirProgram, MirType, Operand, Projection,
    Rvalue, Statement, TypeDefKind, TypeId,
};

use crate::emitter::{
    func_symbol, global_symbol, is_string_backed_enum, llvm_float_hex, llvm_mem_type,
    llvm_ssa_type, resolve_enum_int_value, resolve_enum_string_value, StringPool,
};
use crate::error::LlvmCodegenError;
use crate::layout::lookup_struct_def;
use crate::type_desc::TypeDescPool;

/// Lowered SSA value paired with its LLVM IR type string and MIR `TypeId`.
pub(super) struct OperandValue {
    pub(super) ssa: String,
    pub(super) llvm_type: String,
    pub(super) type_id: TypeId,
}

/// Emits the full LLVM 18 function definition for `func` into `out`.
pub(crate) fn emit_function(
    program: &MirProgram,
    func: &MirFunction,
    pool: &mut StringPool,
    type_descs: &mut TypeDescPool,
    out: &mut String,
) -> Result<(), LlvmCodegenError> {
    let mut body_out = String::new();
    let mut codegen = FunctionCodegen {
        program,
        func,
        pool,
        type_descs,
        out: &mut body_out,
        entry_allocas: String::new(),
        temp_counter: 0,
    };
    codegen.emit(out)
}

pub(super) struct FunctionCodegen<'a> {
    pub(super) program: &'a MirProgram,
    pub(super) func: &'a MirFunction,
    pub(super) pool: &'a mut StringPool,
    pub(super) type_descs: &'a mut TypeDescPool,
    pub(super) out: &'a mut String,
    entry_allocas: String,
    temp_counter: u32,
}

impl<'a> FunctionCodegen<'a> {
    pub(super) fn emit_line(&mut self, args: fmt::Arguments<'_>) {
        // Writing to an in-memory `String` is infallible (`fmt::Write` never errors).
        let _ = self.out.write_fmt(args);
        self.out.push('\n');
    }

    /// Emits a temporary `alloca` into the function's entry block so loop bodies
    /// never accumulate dynamic stack frames at `-O0`.
    pub(super) fn emit_entry_alloca(
        &mut self,
        prefix: &str,
        llvm_type: &str,
        align: Option<u64>,
    ) -> String {
        let name = self.next_temp(prefix);
        if let Some(a) = align {
            let _ = writeln!(
                self.entry_allocas,
                "  {name} = alloca {llvm_type}, align {a}"
            );
        } else {
            let _ = writeln!(self.entry_allocas, "  {name} = alloca {llvm_type}");
        }
        name
    }

    pub(super) fn next_temp(&mut self, prefix: &str) -> String {
        let id = self.temp_counter;
        self.temp_counter += 1;
        format!("%{prefix}_{id}")
    }

    /// Returns `args[idx]` or `LlvmCodegenError::InvalidMirRef` when an
    /// intrinsic call supplies fewer arguments than expected.
    pub(super) fn require_arg<'b>(
        args: &'b [Operand],
        idx: usize,
        intrinsic: &str,
    ) -> Result<&'b Operand, LlvmCodegenError> {
        args.get(idx).ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!(
                "intrinsic '{intrinsic}' missing argument at index {idx} (got {})",
                args.len()
            ))
        })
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

    fn emit(&mut self, module_out: &mut String) -> Result<(), LlvmCodegenError> {
        if self.func.blocks.is_empty() {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "function '{}' (FuncId {}) has no basic blocks",
                self.func.name, self.func.id
            )));
        }
        let return_type = llvm_ssa_type(self.program, self.func.return_type)?;
        let symbol = func_symbol(self.func);
        let mut param_signatures = Vec::with_capacity(self.func.params.len());
        for (i, &param_id) in self.func.params.iter().enumerate() {
            let local = self.func.locals.get(param_id as usize).ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!("invalid param LocalId _{param_id}"))
            })?;
            let is_closure_env =
                matches!(self.func.kind, sapphire_mir::FuncKind::Closure { .. }) && i == 0;
            param_signatures.push(drops::format_param_signature(
                self.program,
                local.type_id,
                i,
                is_closure_env,
                self.type_descs.target(),
            )?);
        }

        let _ = writeln!(
            module_out,
            "define internal {return_type} {symbol}({}) {{",
            param_signatures.join(", ")
        );
        module_out.push_str("entry:\n");

        // Emit entry-block `alloca` slots for all non-void locals rather than
        // building SSA phi nodes directly; LLVM's `mem2reg` promotes them to
        // registers cleanly at `-O2` while keeping lowering simple and uniform.
        for local in &self.func.locals {
            if self.is_void(local.type_id) {
                continue;
            }
            let mem_type = llvm_mem_type(self.program, local.type_id)?;
            let _ = writeln!(module_out, "  %loc_{} = alloca {mem_type}", local.id);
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

        module_out.push_str(&self.entry_allocas);
        module_out.push_str(self.out);
        module_out.push_str("}\n");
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
            (ptr, current_type_id) = self.emit_projection_ptr(&ptr, current_type_id, projection)?;
        }
        Ok((ptr, current_type_id))
    }

    fn emit_projection_ptr(
        &mut self,
        base_ptr: &str,
        current_type_id: TypeId,
        projection: &Projection,
    ) -> Result<(String, TypeId), LlvmCodegenError> {
        match projection {
            Projection::Deref => match *self.mir_type(current_type_id)? {
                MirType::Borrow { inner, .. } => {
                    // A borrowed local holds the target address inside its `alloca ptr`
                    // slot, so dereferencing loads that pointer before further field
                    // `getelementptr` steps or loads/stores.
                    let deref_ptr = self.next_temp("deref");
                    self.emit_line(format_args!("  {deref_ptr} = load ptr, ptr {base_ptr}"));
                    Ok((deref_ptr, inner))
                }
                MirType::Ref { inner } => {
                    let handle = self.next_temp("ref_h");
                    let data_ptr = self.next_temp("ref_data");
                    self.emit_line(format_args!("  {handle} = load ptr, ptr {base_ptr}"));
                    self.emit_line(format_args!(
                        "  {data_ptr} = call ptr @sp_ref_data(ptr {handle})"
                    ));
                    Ok((data_ptr, inner))
                }
                MirType::SharedRef { inner } => {
                    let handle = self.next_temp("sref_h");
                    let data_ptr = self.next_temp("sref_data");
                    self.emit_line(format_args!("  {handle} = load ptr, ptr {base_ptr}"));
                    self.emit_line(format_args!(
                        "  {data_ptr} = call ptr @sp_shared_data(ptr {handle})"
                    ));
                    Ok((data_ptr, inner))
                }
                ref other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "Deref projection on {other:?} is not supported in Phase 5B"
                ))),
            },
            Projection::Field { index } => {
                self.emit_field_projection_ptr(base_ptr, current_type_id, *index)
            }
            Projection::Index { local } => {
                self.emit_index_projection_ptr(base_ptr, current_type_id, *local)
            }
            Projection::UnwrapOptional => self.emit_unwrap_optional_ptr(base_ptr, current_type_id),
            other @ Projection::TraitVariant { .. } => Err(LlvmCodegenError::UnsupportedConstruct(
                format!("Lvalue projection {other:?} is not supported in Phase 4B"),
            )),
        }
    }

    fn emit_field_projection_ptr(
        &mut self,
        base_ptr: &str,
        current_type_id: TypeId,
        index: u32,
    ) -> Result<(String, TypeId), LlvmCodegenError> {
        let field_type_id = match self.mir_type(current_type_id)? {
            MirType::MultiReturn { types } => *types.get(index as usize).ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!(
                    "MultiReturn field index {index} out of range"
                ))
            })?,
            MirType::Struct { def_id } => {
                let type_def = lookup_struct_def(self.program, *def_id)?;
                let TypeDefKind::Struct { fields, .. } = &type_def.kind else {
                    unreachable!();
                };
                fields
                    .get(index as usize)
                    .ok_or_else(|| {
                        LlvmCodegenError::InvalidMirRef(format!(
                            "Struct '{}' field index {index} out of range",
                            type_def.name
                        ))
                    })?
                    .type_id
            }
            other => {
                return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "Field projection on {other:?} is not supported in Phase 2"
                )));
            }
        };
        // Use `getelementptr inbounds` with the named struct or aggregate type so
        // LLVM computes exact target-ABI byte offsets for each field (`i32 0`
        // steps through `base_ptr` to element 0; `i32 {index}` selects the field).
        let aggregate_type = llvm_mem_type(self.program, current_type_id)?;
        let field_ptr = self.next_temp("field_ptr");
        self.emit_line(format_args!(
            "  {field_ptr} = getelementptr inbounds {aggregate_type}, ptr {base_ptr}, i32 0, i32 {index}"
        ));
        Ok((field_ptr, field_type_id))
    }

    pub(super) fn emit_operand(
        &mut self,
        operand: &Operand,
    ) -> Result<OperandValue, LlvmCodegenError> {
        match operand {
            Operand::Copy { lvalue } => {
                let (ptr, type_id) = self.emit_lvalue_ptr(lvalue)?;
                // Copying an RC-managed value (`String`, `CoW` collections, or
                // aggregates containing them) increments refcounts so both source
                // and destination can be dropped independently.
                self.emit_rc_retain_value(&ptr, type_id)?;
                let ssa = self.load_ssa_from_ptr(&ptr, type_id)?;
                let llvm_type = llvm_ssa_type(self.program, type_id)?;
                Ok(OperandValue {
                    ssa,
                    llvm_type,
                    type_id,
                })
            }
            Operand::Move { lvalue } => {
                let (ptr, type_id) = self.emit_lvalue_ptr(lvalue)?;
                let ssa = self.load_ssa_from_ptr(&ptr, type_id)?;
                let llvm_type = llvm_ssa_type(self.program, type_id)?;
                Ok(OperandValue {
                    ssa,
                    llvm_type,
                    type_id,
                })
            }
            Operand::Borrow { lvalue } | Operand::BorrowVar { lvalue } => {
                let (ptr, inner_type_id) = self.emit_lvalue_ptr(lvalue)?;
                Ok(OperandValue {
                    ssa: ptr,
                    llvm_type: "ptr".to_string(),
                    type_id: inner_type_id,
                })
            }
            Operand::Const { value, type_id } => {
                let ssa = self.emit_const_value(value)?;
                let llvm_type = llvm_ssa_type(self.program, *type_id)?;
                Ok(OperandValue {
                    ssa,
                    llvm_type,
                    type_id: *type_id,
                })
            }
        }
    }

    fn emit_const_value(&mut self, value: &ConstValue) -> Result<String, LlvmCodegenError> {
        match value {
            ConstValue::Int { value } => Ok(value.to_string()),
            ConstValue::Float { value } => Ok(llvm_float_hex(*value)),
            ConstValue::Bool { value } => Ok(if *value { "true" } else { "false" }.to_string()),
            ConstValue::String { value } => Ok(self.pool.intern_sp_string(value)),
            ConstValue::Void => Ok(String::new()),
            ConstValue::None => Ok("zeroinitializer".to_string()),
            ConstValue::EnumVariant { def_id, variant } => {
                if is_string_backed_enum(self.program, *def_id)? {
                    let text = resolve_enum_string_value(self.program, *def_id, variant)?;
                    Ok(self.pool.intern_sp_string(&text))
                } else {
                    Ok(resolve_enum_int_value(self.program, *def_id, variant)?.to_string())
                }
            }
            other @ ConstValue::FuncItem { .. } => Err(LlvmCodegenError::UnsupportedConstruct(
                format!("Constant {other:?} is not supported in Phase 4A LLVM codegen"),
            )),
        }
    }

    fn emit_statement(&mut self, statement: &Statement) -> Result<(), LlvmCodegenError> {
        match statement {
            Statement::Assign { lvalue, rvalue, .. } => {
                let (dest_ptr, dest_type_id) = self.emit_lvalue_ptr(lvalue)?;
                self.emit_rvalue_into(rvalue, &dest_ptr, dest_type_id)
            }
            Statement::StartLocal { local } => self.emit_lifetime_marker(*local, true),
            Statement::EndLocal { local } => self.emit_lifetime_marker(*local, false),
            Statement::SetDropFlag { flag, active } => self.emit_set_drop_flag(*flag, *active),
            Statement::Drop { lvalue, flag, .. } => self.emit_drop_statement(lvalue, *flag),
            Statement::NoOp => Ok(()),
            other @ Statement::ArenaRegister { .. } => Err(LlvmCodegenError::UnsupportedConstruct(
                format!("Statement {other:?} is scheduled for Phase 5C LLVM codegen"),
            )),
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
                let value = self.emit_operand(operand)?;
                self.store_ssa_to_ptr(&value.ssa, dest_ptr, dest_type_id)
            }
            Rvalue::UnaryOp { op, operand } => {
                let value = self.emit_operand(operand)?;
                let result = self.emit_unary_op(*op, &value.ssa, value.type_id)?;
                self.store_ssa_to_ptr(&result, dest_ptr, dest_type_id)
            }
            Rvalue::BinaryOp { op, lhs, rhs } => {
                let lhs_value = self.emit_operand(lhs)?;
                let rhs_value = self.emit_operand(rhs)?;
                let result =
                    self.emit_binary_op(*op, &lhs_value.ssa, &rhs_value.ssa, lhs_value.type_id)?;
                self.store_ssa_to_ptr(&result, dest_ptr, dest_type_id)
            }
            Rvalue::Cast {
                operand,
                target_type,
            } => {
                let value = self.emit_operand(operand)?;
                let result = self.emit_cast(&value.ssa, value.type_id, *target_type)?;
                self.store_ssa_to_ptr(&result, dest_ptr, dest_type_id)
            }
            Rvalue::Aggregate {
                aggregate_kind: AggregateKind::MultiReturn,
                fields,
            } => self.emit_multireturn_aggregate(fields, dest_ptr, dest_type_id),
            Rvalue::Aggregate {
                aggregate_kind: AggregateKind::Struct { def_id },
                fields,
            } => self.emit_struct_aggregate(*def_id, fields, dest_ptr, dest_type_id),
            Rvalue::Aggregate {
                aggregate_kind: AggregateKind::Optional { .. },
                fields,
            } => self.emit_optional_aggregate(fields, dest_ptr, dest_type_id),
            Rvalue::Aggregate {
                aggregate_kind: AggregateKind::FixedArray { elem_type, length },
                fields,
            } => {
                self.emit_fixed_array_aggregate(*elem_type, *length, fields, dest_ptr, dest_type_id)
            }
            Rvalue::Tag { lvalue } => self.emit_optional_tag(lvalue, dest_ptr, dest_type_id),
            Rvalue::ExplicitCopy { lvalue } => {
                self.emit_explicit_copy(lvalue, dest_ptr, dest_type_id)
            }
            Rvalue::MakeClosure { func_id, env } => {
                self.emit_make_closure(*func_id, env, dest_ptr, dest_type_id)
            }
            Rvalue::CloneProto {
                proto,
                arena,
                overrides,
            } => {
                if !overrides.is_empty() {
                    return Err(LlvmCodegenError::UnsupportedConstruct(
                        "CloneProto overrides are not lowered directly in LLVM codegen".to_string(),
                    ));
                }
                self.emit_clone_proto(proto, arena.as_ref(), dest_ptr, dest_type_id)
            }
            other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Rvalue {other:?} is not supported in Phase 5C LLVM codegen"
            ))),
        }
    }

    pub(super) fn lvalue_type_id(&self, lvalue: &Lvalue) -> Result<TypeId, LlvmCodegenError> {
        let mut current_type_id = if let Some(global_id) = lvalue.global_id {
            self.program
                .globals
                .iter()
                .find(|entry| entry.id == global_id)
                .ok_or_else(|| {
                    LlvmCodegenError::InvalidMirRef(format!("invalid GlobalId @{global_id}"))
                })?
                .type_id
        } else {
            self.func
                .locals
                .get(lvalue.local as usize)
                .ok_or_else(|| {
                    LlvmCodegenError::InvalidMirRef(format!("invalid LocalId _{}", lvalue.local))
                })?
                .type_id
        };
        for projection in &lvalue.projections {
            current_type_id = self.step_projection_type(current_type_id, projection)?;
        }
        Ok(current_type_id)
    }

    fn step_projection_type(
        &self,
        current_type_id: TypeId,
        projection: &Projection,
    ) -> Result<TypeId, LlvmCodegenError> {
        match projection {
            Projection::Deref => match *self.mir_type(current_type_id)? {
                MirType::Borrow { inner, .. }
                | MirType::Ref { inner }
                | MirType::SharedRef { inner } => Ok(inner),
                ref other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "Deref projection on {other:?} is not supported in Phase 5B"
                ))),
            },
            Projection::Field { index } => match self.mir_type(current_type_id)? {
                MirType::MultiReturn { types } => {
                    types.get(*index as usize).copied().ok_or_else(|| {
                        LlvmCodegenError::InvalidMirRef(format!(
                            "MultiReturn field index {index} out of range"
                        ))
                    })
                }
                MirType::Struct { def_id } => {
                    let type_def = lookup_struct_def(self.program, *def_id)?;
                    let TypeDefKind::Struct { fields, .. } = &type_def.kind else {
                        unreachable!();
                    };
                    fields
                        .get(*index as usize)
                        .map(|f| f.type_id)
                        .ok_or_else(|| {
                            LlvmCodegenError::InvalidMirRef(format!(
                                "Struct '{}' field index {index} out of range",
                                type_def.name
                            ))
                        })
                }
                other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "Field projection on {other:?} is not supported in Phase 2"
                ))),
            },
            Projection::Index { .. } => match *self.mir_type(current_type_id)? {
                MirType::FixedArray { elem, .. } => Ok(elem),
                ref other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "Index projection on {other:?} is not supported"
                ))),
            },
            Projection::UnwrapOptional => match *self.mir_type(current_type_id)? {
                MirType::Optional { inner } => Ok(inner),
                ref other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "UnwrapOptional projection on non-optional {other:?}"
                ))),
            },
            other @ Projection::TraitVariant { .. } => Err(LlvmCodegenError::UnsupportedConstruct(
                format!("Lvalue projection {other:?} is not supported in Phase 4B"),
            )),
        }
    }

    fn emit_index_projection_ptr(
        &mut self,
        base_ptr: &str,
        current_type_id: TypeId,
        index_local: u32,
    ) -> Result<(String, TypeId), LlvmCodegenError> {
        let MirType::FixedArray { elem, length } = *self.mir_type(current_type_id)? else {
            return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Index projection on {:?} is not supported",
                self.mir_type(current_type_id)?
            )));
        };
        let arr_ty = llvm_mem_type(self.program, current_type_id)?;
        let idx_val = self.next_temp("fidx");
        let ge0 = self.next_temp("fidx_ge0");
        let lt_len = self.next_temp("fidx_lt");
        let in_bounds = self.next_temp("fidx_ok");
        let ok_lbl = self.next_label("fidx_inb");
        let oob_lbl = self.next_label("fidx_oob");
        let msg = self.pool.intern("Array index out of bounds");
        self.emit_line(format_args!(
            "  {idx_val} = load i64, ptr %loc_{index_local}"
        ));
        self.emit_line(format_args!("  {ge0} = icmp sge i64 {idx_val}, 0"));
        self.emit_line(format_args!(
            "  {lt_len} = icmp slt i64 {idx_val}, {length}"
        ));
        self.emit_line(format_args!("  {in_bounds} = and i1 {ge0}, {lt_len}"));
        self.emit_line(format_args!(
            "  br i1 {in_bounds}, label %{ok_lbl}, label %{oob_lbl}"
        ));
        self.emit_line(format_args!("{oob_lbl}:"));
        self.emit_line(format_args!("  call void @sp_panic(ptr {msg})"));
        self.emit_line(format_args!("  unreachable"));
        self.emit_line(format_args!("{ok_lbl}:"));
        let elem_ptr = self.next_temp("felem");
        self.emit_line(format_args!(
            "  {elem_ptr} = getelementptr inbounds {arr_ty}, ptr {base_ptr}, i64 0, i64 {idx_val}"
        ));
        Ok((elem_ptr, elem))
    }

    fn emit_fixed_array_aggregate(
        &mut self,
        elem_type: TypeId,
        length: i64,
        fields: &[Operand],
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let arr_ty = llvm_mem_type(self.program, dest_type_id)?;
        let expected = usize::try_from(length).unwrap_or(0);
        if fields.len() != expected {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "FixedArray aggregate expects {expected} elements, got {}",
                fields.len()
            )));
        }
        let mut evaluated = Vec::with_capacity(fields.len());
        for field_operand in fields {
            evaluated.push(self.emit_operand(field_operand)?);
        }
        for (idx, value) in evaluated.iter().enumerate() {
            let slot = self.next_temp("finit");
            self.emit_line(format_args!(
                "  {slot} = getelementptr inbounds {arr_ty}, ptr {dest_ptr}, i64 0, i64 {idx}"
            ));
            self.store_ssa_to_ptr(&value.ssa, &slot, elem_type)?;
        }
        Ok(())
    }

    fn emit_struct_aggregate(
        &mut self,
        def_id: u32,
        fields: &[Operand],
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let type_def = lookup_struct_def(self.program, def_id)?;
        let TypeDefKind::Struct {
            fields: field_defs, ..
        } = &type_def.kind
        else {
            unreachable!();
        };
        if fields.len() != field_defs.len() {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "Struct '{}' aggregate expects {} fields, got {}",
                type_def.name,
                field_defs.len(),
                fields.len()
            )));
        }
        let field_tids: Vec<TypeId> = field_defs.iter().map(|f| f.type_id).collect();
        let mut evaluated = Vec::with_capacity(fields.len());
        for field_operand in fields {
            evaluated.push(self.emit_operand(field_operand)?);
        }
        let struct_llvm_type = llvm_mem_type(self.program, dest_type_id)?;
        for (i, (value, field_tid)) in evaluated.iter().zip(field_tids.iter()).enumerate() {
            let field_ptr = self.next_temp("sinit");
            self.emit_line(format_args!(
                "  {field_ptr} = getelementptr inbounds {struct_llvm_type}, ptr {dest_ptr}, i32 0, i32 {i}"
            ));
            self.store_ssa_to_ptr(&value.ssa, &field_ptr, *field_tid)?;
        }
        Ok(())
    }

    fn emit_explicit_copy(
        &mut self,
        lvalue: &Lvalue,
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let (src_ptr, src_type_id) = self.emit_lvalue_ptr(lvalue)?;
        let _ = dest_type_id;
        self.emit_explicit_copy_ptr(&src_ptr, dest_ptr, src_type_id)
    }

    fn emit_multireturn_aggregate(
        &mut self,
        fields: &[Operand],
        dest_ptr: &str,
        dest_type_id: TypeId,
    ) -> Result<(), LlvmCodegenError> {
        let aggregate_type = llvm_mem_type(self.program, dest_type_id)?;
        // Build the multi-return aggregate functionally in SSA form: start from
        // `undef` and chain `insertvalue` to produce a new value per populated slot.
        let mut current = "undef".to_string();
        for (i, field_operand) in fields.iter().enumerate() {
            let value = self.emit_operand(field_operand)?;
            let (slot_type, slot_value) = if self.is_bool(value.type_id) {
                let extended = self.next_temp("mbext");
                self.emit_line(format_args!("  {extended} = zext i1 {} to i8", value.ssa));
                ("i8".to_string(), extended)
            } else {
                (llvm_mem_type(self.program, value.type_id)?, value.ssa)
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

#[cfg(test)]
#[path = "../codegen_structs_test.rs"]
mod structs_tests;

#[cfg(test)]
#[path = "../codegen_optionals_test.rs"]
mod optionals_tests;

#[cfg(test)]
#[path = "../codegen_drop_test.rs"]
mod drop_tests;

#[cfg(test)]
#[path = "../codegen_strings_test.rs"]
mod strings_tests;

#[cfg(test)]
#[path = "../codegen_collections_test.rs"]
mod collections_tests;

#[cfg(test)]
#[path = "../codegen_stdlib_test.rs"]
mod stdlib_tests;

#[cfg(test)]
#[path = "../codegen_closures_test.rs"]
mod closures_tests;

#[cfg(test)]
#[path = "../codegen_refs_test.rs"]
mod refs_tests;

#[cfg(test)]
#[path = "../codegen_arenas_test.rs"]
mod arenas_tests;
