//! Deep explicit-copy element thunk emission for `TypeDescPool`.

use std::fmt::Write;

use sapphire_mir::{MirProgram, MirType, TypeDefId, TypeDefKind, TypeId};

use crate::codegen::drops::type_needs_rc_retain;
use crate::emitter::{func_symbol, llvm_mem_type, StringPool};
use crate::error::LlvmCodegenError;
use crate::layout::lookup_struct_def;
use crate::type_desc::{type_needs_deep_explicit_copy, TypeDescPool, TYPE_DESC_LLVM_TYPE};

impl TypeDescPool {
    /// Interns a `void(ptr %src, ptr %dst)` element deep-copy thunk for
    /// `sp_array_deep_copy`, `sp_map_deep_copy`, and `sp_ref_deep_copy`.
    pub(crate) fn intern_deep_copy_elem_thunk(
        &mut self,
        program: &MirProgram,
        elem_tid: TypeId,
        strings: &mut StringPool,
    ) -> Result<String, LlvmCodegenError> {
        if let Some(sym) = self.copy_thunks.get(&elem_tid) {
            return Ok(sym.clone());
        }
        let symbol = format!("@sp.copy_elem_{elem_tid}");
        self.copy_thunks.insert(elem_tid, symbol.clone());

        let mut entry_allocas = String::new();
        let mut body = String::new();
        let mut temp_idx = 0_u32;
        self.emit_deep_copy_elem_body(
            program,
            elem_tid,
            "%src",
            "%dst",
            &mut temp_idx,
            &mut entry_allocas,
            &mut body,
            strings,
        )?;
        let _ = writeln!(
            self.thunks,
            "define internal void {symbol}(ptr %src, ptr %dst) {{\nentry:\n{entry_allocas}{body}  ret void\n}}\n"
        );
        Ok(symbol)
    }

    #[allow(clippy::too_many_arguments)]
    fn emit_deep_copy_elem_body(
        &mut self,
        program: &MirProgram,
        type_id: TypeId,
        src_ptr: &str,
        dst_ptr: &str,
        temp_idx: &mut u32,
        entry_allocas: &mut String,
        body: &mut String,
        strings: &mut StringPool,
    ) -> Result<(), LlvmCodegenError> {
        let mir_type = program
            .types
            .get(type_id as usize)
            .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))?
            .clone();
        match mir_type {
            MirType::Ref { inner } => self
                .emit_deep_copy_ref_elem(program, inner, src_ptr, dst_ptr, temp_idx, body, strings),
            MirType::Optional { inner } if type_needs_deep_explicit_copy(program, inner) => self
                .emit_deep_copy_optional_elem(
                    program,
                    type_id,
                    inner,
                    src_ptr,
                    dst_ptr,
                    temp_idx,
                    entry_allocas,
                    body,
                    strings,
                ),
            MirType::Struct { def_id } => self.emit_deep_copy_struct_elem(
                program,
                type_id,
                def_id,
                src_ptr,
                dst_ptr,
                temp_idx,
                entry_allocas,
                body,
                strings,
            ),
            MirType::Array { elem } if type_needs_deep_explicit_copy(program, elem) => self
                .emit_deep_copy_collection_elem(
                    program,
                    elem,
                    "@sp_array_deep_copy",
                    src_ptr,
                    dst_ptr,
                    temp_idx,
                    body,
                    strings,
                ),
            MirType::Map { value, .. } if type_needs_deep_explicit_copy(program, value) => self
                .emit_deep_copy_collection_elem(
                    program,
                    value,
                    "@sp_map_deep_copy",
                    src_ptr,
                    dst_ptr,
                    temp_idx,
                    body,
                    strings,
                ),
            MirType::FixedArray { elem, length }
                if type_needs_deep_explicit_copy(program, elem) =>
            {
                self.emit_deep_copy_fixed_array_elem(
                    program,
                    type_id,
                    elem,
                    length,
                    src_ptr,
                    dst_ptr,
                    temp_idx,
                    entry_allocas,
                    body,
                    strings,
                )
            }
            _ => self.emit_deep_copy_shallow_elem(
                program, type_id, src_ptr, dst_ptr, temp_idx, body, strings,
            ),
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn emit_deep_copy_ref_elem(
        &mut self,
        program: &MirProgram,
        inner: TypeId,
        src_ptr: &str,
        dst_ptr: &str,
        temp_idx: &mut u32,
        body: &mut String,
        strings: &mut StringPool,
    ) -> Result<(), LlvmCodegenError> {
        let id = *temp_idx;
        *temp_idx += 1;
        let _ = writeln!(body, "  %h_{id} = load ptr, ptr {src_ptr}");
        if type_needs_deep_explicit_copy(program, inner) {
            let inner_thunk = self.intern_deep_copy_elem_thunk(program, inner, strings)?;
            let _ = writeln!(
                body,
                "  %c_{id} = call ptr @sp_ref_deep_copy(ptr %h_{id}, ptr {inner_thunk})"
            );
        } else {
            let _ = writeln!(body, "  %c_{id} = call ptr @sp_ref_copy(ptr %h_{id})");
        }
        let _ = writeln!(body, "  store ptr %c_{id}, ptr {dst_ptr}");
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    fn emit_deep_copy_collection_elem(
        &mut self,
        program: &MirProgram,
        elem_tid: TypeId,
        helper: &str,
        src_ptr: &str,
        dst_ptr: &str,
        temp_idx: &mut u32,
        body: &mut String,
        strings: &mut StringPool,
    ) -> Result<(), LlvmCodegenError> {
        let inner_thunk = self.intern_deep_copy_elem_thunk(program, elem_tid, strings)?;
        let id = *temp_idx;
        *temp_idx += 1;
        let _ = writeln!(body, "  %ch_{id} = load ptr, ptr {src_ptr}");
        let _ = writeln!(
            body,
            "  %cc_{id} = call ptr {helper}(ptr %ch_{id}, ptr {inner_thunk})"
        );
        let _ = writeln!(body, "  store ptr %cc_{id}, ptr {dst_ptr}");
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    fn emit_deep_copy_shallow_elem(
        &mut self,
        program: &MirProgram,
        type_id: TypeId,
        src_ptr: &str,
        dst_ptr: &str,
        temp_idx: &mut u32,
        body: &mut String,
        strings: &mut StringPool,
    ) -> Result<(), LlvmCodegenError> {
        let mem_ty = llvm_mem_type(program, type_id)?;
        let id = *temp_idx;
        *temp_idx += 1;
        let _ = writeln!(body, "  %v_{id} = load {mem_ty}, ptr {src_ptr}");
        let _ = writeln!(body, "  store {mem_ty} %v_{id}, ptr {dst_ptr}");
        if type_needs_rc_retain(program, type_id) {
            let td_sym = self.intern(program, type_id, strings)?;
            let _ = writeln!(
                body,
                "  %rfpp_{id} = getelementptr inbounds {TYPE_DESC_LLVM_TYPE}, ptr {td_sym}, i32 0, i32 2\n  \
                 %rfp_{id} = load ptr, ptr %rfpp_{id}\n  \
                 %rok_{id} = icmp ne ptr %rfp_{id}, null\n  \
                 br i1 %rok_{id}, label %rc_{id}, label %rd_{id}\n\
                 rc_{id}:\n  call void %rfp_{id}(ptr {dst_ptr})\n  br label %rd_{id}\n\
                 rd_{id}:"
            );
        }
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    fn emit_deep_copy_optional_elem(
        &mut self,
        program: &MirProgram,
        type_id: TypeId,
        inner: TypeId,
        src_ptr: &str,
        dst_ptr: &str,
        temp_idx: &mut u32,
        entry_allocas: &mut String,
        body: &mut String,
        strings: &mut StringPool,
    ) -> Result<(), LlvmCodegenError> {
        let opt_ty = llvm_mem_type(program, type_id)?;
        let id = *temp_idx;
        *temp_idx += 1;
        let _ = writeln!(
            body,
            "  %stp_{id} = getelementptr inbounds {opt_ty}, ptr {src_ptr}, i32 0, i32 0\n  \
             %dtp_{id} = getelementptr inbounds {opt_ty}, ptr {dst_ptr}, i32 0, i32 0\n  \
             %tag_{id} = load i8, ptr %stp_{id}\n  \
             %has_{id} = icmp ne i8 %tag_{id}, 0\n  \
             br i1 %has_{id}, label %os_{id}, label %on_{id}\nos_{id}:\n  \
             store i8 %tag_{id}, ptr %dtp_{id}\n  \
             %svp_{id} = getelementptr inbounds {opt_ty}, ptr {src_ptr}, i32 0, i32 1\n  \
             %dvp_{id} = getelementptr inbounds {opt_ty}, ptr {dst_ptr}, i32 0, i32 1"
        );
        let svp = format!("%svp_{id}");
        let dvp = format!("%dvp_{id}");
        self.emit_deep_copy_elem_body(
            program,
            inner,
            &svp,
            &dvp,
            temp_idx,
            entry_allocas,
            body,
            strings,
        )?;
        let _ = writeln!(
            body,
            "  br label %od_{id}\non_{id}:\n  store {opt_ty} zeroinitializer, ptr {dst_ptr}\n  br label %od_{id}\nod_{id}:"
        );
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    fn emit_deep_copy_fixed_array_elem(
        &mut self,
        program: &MirProgram,
        type_id: TypeId,
        elem: TypeId,
        length: i64,
        src_ptr: &str,
        dst_ptr: &str,
        temp_idx: &mut u32,
        entry_allocas: &mut String,
        body: &mut String,
        strings: &mut StringPool,
    ) -> Result<(), LlvmCodegenError> {
        if length <= 0 {
            return Ok(());
        }
        let arr_ty = llvm_mem_type(program, type_id)?;
        let id = *temp_idx;
        *temp_idx += 1;
        let _ = writeln!(entry_allocas, "  %fai_{id} = alloca i64");
        let _ = writeln!(
            body,
            "  store i64 0, ptr %fai_{id}\n  br label %fah_{id}\n\
             fah_{id}:\n  %fac_{id} = load i64, ptr %fai_{id}\n  \
             %fak_{id} = icmp slt i64 %fac_{id}, {length}\n  \
             br i1 %fak_{id}, label %fab_{id}, label %fad_{id}\n\
             fab_{id}:\n  \
             %fas_{id} = getelementptr inbounds {arr_ty}, ptr {src_ptr}, i64 0, i64 %fac_{id}\n  \
             %fap_{id} = getelementptr inbounds {arr_ty}, ptr {dst_ptr}, i64 0, i64 %fac_{id}"
        );
        let fas = format!("%fas_{id}");
        let fap = format!("%fap_{id}");
        self.emit_deep_copy_elem_body(
            program,
            elem,
            &fas,
            &fap,
            temp_idx,
            entry_allocas,
            body,
            strings,
        )?;
        let _ = writeln!(
            body,
            "  %fan_{id} = add i64 %fac_{id}, 1\n  store i64 %fan_{id}, ptr %fai_{id}\n  \
             br label %fah_{id}\nfad_{id}:"
        );
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    fn emit_deep_copy_struct_elem(
        &mut self,
        program: &MirProgram,
        type_id: TypeId,
        def_id: TypeDefId,
        src_ptr: &str,
        dst_ptr: &str,
        temp_idx: &mut u32,
        entry_allocas: &mut String,
        body: &mut String,
        strings: &mut StringPool,
    ) -> Result<(), LlvmCodegenError> {
        let sdef = lookup_struct_def(program, def_id)?;
        let TypeDefKind::Struct {
            fields, copy_hook, ..
        } = &sdef.kind
        else {
            unreachable!();
        };
        if let Some(copy_fid) = copy_hook {
            let copy_func = program
                .functions
                .iter()
                .find(|f| f.id == *copy_fid)
                .ok_or_else(|| {
                    LlvmCodegenError::InvalidMirRef(format!("invalid copy_hook FuncId {copy_fid}"))
                })?;
            let sym = func_symbol(copy_func);
            let mem_ty = llvm_mem_type(program, type_id)?;
            let id = *temp_idx;
            *temp_idx += 1;
            let _ = writeln!(body, "  %sc_{id} = call {mem_ty} {sym}(ptr {src_ptr})");
            let _ = writeln!(body, "  store {mem_ty} %sc_{id}, ptr {dst_ptr}");
            return Ok(());
        }
        let struct_ty = llvm_mem_type(program, type_id)?;
        let fields_cloned = fields.clone();
        for (fidx, field) in fields_cloned.iter().enumerate() {
            let id = *temp_idx;
            *temp_idx += 1;
            let fs = format!("%fs_{id}");
            let fd = format!("%fd_{id}");
            let _ = writeln!(
                body,
                "  {fs} = getelementptr inbounds {struct_ty}, ptr {src_ptr}, i32 0, i32 {fidx}"
            );
            let _ = writeln!(
                body,
                "  {fd} = getelementptr inbounds {struct_ty}, ptr {dst_ptr}, i32 0, i32 {fidx}"
            );
            self.emit_deep_copy_elem_body(
                program,
                field.type_id,
                &fs,
                &fd,
                temp_idx,
                entry_allocas,
                body,
                strings,
            )?;
        }
        Ok(())
    }
}
