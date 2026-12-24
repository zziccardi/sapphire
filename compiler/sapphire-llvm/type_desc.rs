//! On-demand LLVM `SpTypeDesc` constant and thunk generator for `CoW` collections.
//!
//! Each element, key, or value `TypeId` used in an `Array`, `FixedArray`, or
//! `Map` gets a single deduplicated `@sp.td.<type_id>` constant global matching
//! `sapphire_runtime::type_desc::SpTypeDesc`. Primitive and handle types bind
//! directly to exported `sp_td_*` runtime callbacks; composite types
//! (`Optional`, `Struct`, `FixedArray`) synthesize compact internal LLVM thunks.

use std::collections::HashMap;
use std::fmt::Write;

use sapphire_mir::{MirProgram, MirType, TypeDefId, TypeDefKind, TypeId};

use crate::codegen::drops::{type_needs_drop, type_needs_rc_retain};
use crate::emitter::{func_symbol, is_string_backed_enum, llvm_mem_type, StringPool};
use crate::error::LlvmCodegenError;
use crate::layout::{
    compute_proto_payload_layout, compute_type_layout, lookup_proto_def, lookup_struct_def,
};

const TYPE_DESC_LLVM_TYPE: &str = "{ i64, i64, ptr, ptr, ptr, ptr, ptr, ptr, ptr }";
const PROTO_FIELD_DESC_LLVM_TYPE: &str = "{ i64, ptr }";
const PROTO_DESC_LLVM_TYPE: &str = "{ i64, i64, i64, ptr, i8, ptr }";

/// Deduplicated pool of `@sp.td.<type_id>` descriptors and synthesized thunks.
#[derive(Debug, Default)]
pub(crate) struct TypeDescPool {
    interned: HashMap<TypeId, String>,
    sort_cmps: HashMap<TypeId, String>,
    proto_descs: HashMap<TypeDefId, String>,
    copy_thunks: HashMap<TypeId, String>,
    thunks: String,
    globals: String,
}

impl TypeDescPool {
    pub(crate) fn new() -> Self {
        Self::default()
    }

    pub(crate) const fn is_empty(&self) -> bool {
        self.thunks.is_empty() && self.globals.is_empty()
    }

    /// Emits all synthesized thunk definitions and `@sp.td.*` constant globals.
    pub(crate) fn emit_definitions(&self, out: &mut String) {
        if !self.globals.is_empty() {
            out.push_str(&self.globals);
            out.push('\n');
        }
        if !self.thunks.is_empty() {
            out.push_str(&self.thunks);
            out.push('\n');
        }
    }

    /// Emits a deduplicated `SpSortCmpTrampoline` adapter for comparator closure `fn_type_id`.
    pub(crate) fn intern_sort_cmp_trampoline(
        &mut self,
        program: &MirProgram,
        fn_type_id: TypeId,
    ) -> Result<String, LlvmCodegenError> {
        if let Some(sym) = self.sort_cmps.get(&fn_type_id) {
            return Ok(sym.clone());
        }
        let Some(MirType::Function { params, .. }) = program.types.get(fn_type_id as usize) else {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "Array.sort_by comparator TypeId {fn_type_id} is not a FunctionType"
            )));
        };
        if params.len() != 2 {
            return Err(LlvmCodegenError::InvalidMirRef(format!(
                "Array.sort_by comparator expects 2 params, got {}",
                params.len()
            )));
        }
        let symbol = format!("@sp.sort_cmp_{fn_type_id}");
        self.sort_cmps.insert(fn_type_id, symbol.clone());

        let mut body = String::new();
        let mut call_args = Vec::with_capacity(3);
        call_args.push("ptr %env_data".to_string());
        for (idx, &param_tid) in params.iter().enumerate() {
            let raw_ptr = if idx == 0 { "%a_ptr" } else { "%b_ptr" };
            let param_mir = program.types.get(param_tid as usize).ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!(
                    "invalid comparator param TypeId {param_tid}"
                ))
            })?;
            match param_mir {
                MirType::Borrow { .. } => call_args.push(format!("ptr {raw_ptr}")),
                MirType::Bool => {
                    let _ = writeln!(body, "  %rb_{idx} = load i8, ptr {raw_ptr}");
                    let _ = writeln!(body, "  %arg_{idx} = trunc i8 %rb_{idx} to i1");
                    call_args.push(format!("i1 %arg_{idx}"));
                }
                _ => {
                    let mem_ty = llvm_mem_type(program, param_tid)?;
                    let _ = writeln!(body, "  %arg_{idx} = load {mem_ty}, ptr {raw_ptr}");
                    call_args.push(format!("{mem_ty} %arg_{idx}"));
                }
            }
        }
        let _ = writeln!(
            self.thunks,
            "define internal i64 {symbol}(ptr %a_ptr, ptr %b_ptr, ptr %fn_ptr, ptr %env_data) {{\n\
             entry:\n\
             {body}\
             \x20 %res = call i64 %fn_ptr({})\n\
             \x20 ret i64 %res\n\
             }}",
            call_args.join(", ")
        );
        Ok(symbol)
    }

    /// Returns the LLVM global symbol (`@sp.td.<type_id>`) for `type_id`,
    /// emitting its descriptor and any needed composite thunks on first use.
    pub(crate) fn intern(
        &mut self,
        program: &MirProgram,
        type_id: TypeId,
        strings: &mut StringPool,
    ) -> Result<String, LlvmCodegenError> {
        if let Some(sym) = self.interned.get(&type_id) {
            return Ok(sym.clone());
        }
        let symbol = format!("@sp.td.{type_id}");
        self.interned.insert(type_id, symbol.clone());

        let layout = compute_type_layout(program, type_id)?;
        let mir_type = program
            .types
            .get(type_id as usize)
            .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))?
            .clone();

        let (retain, release, eq, hash, cmp, fmt_repr, fmt_str) =
            self.resolve_callbacks(program, type_id, &mir_type, strings)?;

        let _ = writeln!(
            self.globals,
            "{symbol} = private unnamed_addr constant {TYPE_DESC_LLVM_TYPE} {{ \
             i64 {}, i64 {}, ptr {retain}, ptr {release}, ptr {eq}, ptr {hash}, \
             ptr {cmp}, ptr {fmt_repr}, ptr {fmt_str} }}",
            layout.size,
            layout.align.max(1)
        );
        Ok(symbol)
    }

    #[allow(clippy::type_complexity)]
    fn resolve_callbacks(
        &mut self,
        program: &MirProgram,
        type_id: TypeId,
        mir_type: &MirType,
        strings: &mut StringPool,
    ) -> Result<(String, String, String, String, String, String, String), LlvmCodegenError> {
        match mir_type {
            MirType::Optional { inner } => {
                self.emit_optional_callbacks(program, type_id, *inner, strings)
            }
            MirType::Struct { def_id } => {
                self.emit_struct_callbacks(program, type_id, *def_id, strings)
            }
            MirType::FixedArray { elem, length } => {
                self.emit_fixed_array_callbacks(program, type_id, *elem, *length, strings)
            }
            _ => {
                let static_tuple = static_type_callbacks(program, mir_type)?;
                let [retain, release, eq, hash, cmp, fmt_repr, fmt_str] =
                    static_tuple.map(str::to_string);
                Ok((retain, release, eq, hash, cmp, fmt_repr, fmt_str))
            }
        }
    }

    #[allow(clippy::type_complexity)]
    fn emit_optional_callbacks(
        &mut self,
        program: &MirProgram,
        opt_type_id: TypeId,
        inner_id: TypeId,
        strings: &mut StringPool,
    ) -> Result<(String, String, String, String, String, String, String), LlvmCodegenError> {
        let inner_desc = self.intern(program, inner_id, strings)?;
        let opt_ty = llvm_mem_type(program, opt_type_id)?;
        let null = "null".to_string();

        let retain = if type_needs_rc_retain(program, inner_id) {
            let name = format!("@sp.td_retain_{opt_type_id}");
            self.emit_opt_lifecycle_thunk(&name, &opt_ty, &inner_desc, 2);
            name
        } else {
            null.clone()
        };
        let release = if type_needs_drop(program, inner_id) {
            let name = format!("@sp.td_release_{opt_type_id}");
            self.emit_opt_lifecycle_thunk(&name, &opt_ty, &inner_desc, 3);
            name
        } else {
            null.clone()
        };
        let eq = format!("@sp.td_eq_{opt_type_id}");
        self.emit_opt_eq_thunk(&eq, &opt_ty, &inner_desc);

        let fmt_repr = format!("@sp.td_fmt_repr_{opt_type_id}");
        self.emit_opt_fmt_thunk(&fmt_repr, &opt_ty, &inner_desc, 7);
        let fmt_str = format!("@sp.td_fmt_str_{opt_type_id}");
        self.emit_opt_fmt_thunk(&fmt_str, &opt_ty, &inner_desc, 8);

        Ok((retain, release, eq, null.clone(), null, fmt_repr, fmt_str))
    }

    fn emit_opt_lifecycle_thunk(
        &mut self,
        name: &str,
        opt_ty: &str,
        inner_desc: &str,
        field_idx: u32,
    ) {
        let _ = writeln!(self.thunks, "define internal void {name}(ptr %p) {{");
        self.thunks.push_str("entry:\n");
        let _ = writeln!(
            self.thunks,
            "  %tp = getelementptr inbounds {opt_ty}, ptr %p, i32 0, i32 0"
        );
        self.thunks.push_str("  %t = load i8, ptr %tp\n");
        self.thunks.push_str("  %has = icmp ne i8 %t, 0\n");
        self.thunks
            .push_str("  br i1 %has, label %some, label %done\n");
        self.thunks.push_str("some:\n");
        let _ = writeln!(
            self.thunks,
            "  %fpp = getelementptr inbounds {TYPE_DESC_LLVM_TYPE}, ptr {inner_desc}, i32 0, i32 {field_idx}"
        );
        self.thunks.push_str("  %fp = load ptr, ptr %fpp\n");
        self.thunks.push_str("  %ok = icmp ne ptr %fp, null\n");
        self.thunks
            .push_str("  br i1 %ok, label %call, label %done\n");
        self.thunks.push_str("call:\n");
        let _ = writeln!(
            self.thunks,
            "  %vp = getelementptr inbounds {opt_ty}, ptr %p, i32 0, i32 1"
        );
        self.thunks.push_str("  call void %fp(ptr %vp)\n");
        self.thunks.push_str("  br label %done\n");
        self.thunks.push_str("done:\n  ret void\n}\n");
    }

    fn emit_opt_eq_thunk(&mut self, name: &str, opt_ty: &str, inner_desc: &str) {
        let _ = writeln!(self.thunks, "define internal i1 {name}(ptr %a, ptr %b) {{");
        self.thunks.push_str("entry:\n");
        let _ = writeln!(
            self.thunks,
            "  %ta_p = getelementptr inbounds {opt_ty}, ptr %a, i32 0, i32 0\n  \
             %tb_p = getelementptr inbounds {opt_ty}, ptr %b, i32 0, i32 0\n  \
             %ta = load i8, ptr %ta_p\n  %tb = load i8, ptr %tb_p\n  \
             %same = icmp eq i8 %ta, %tb\n  \
             br i1 %same, label %tags_eq, label %ret_false\n\
             tags_eq:\n  %is_none = icmp eq i8 %ta, 0\n  \
             br i1 %is_none, label %ret_true, label %both_some\n\
             both_some:\n  \
             %fpp = getelementptr inbounds {TYPE_DESC_LLVM_TYPE}, ptr {inner_desc}, i32 0, i32 4\n  \
             %fp = load ptr, ptr %fpp\n  \
             %has_fp = icmp ne ptr %fp, null\n  \
             br i1 %has_fp, label %call_eq, label %ret_true\n\
             call_eq:\n  \
             %va = getelementptr inbounds {opt_ty}, ptr %a, i32 0, i32 1\n  \
             %vb = getelementptr inbounds {opt_ty}, ptr %b, i32 0, i32 1\n  \
             %eq = call i1 %fp(ptr %va, ptr %vb)\n  ret i1 %eq\n\
             ret_true:\n  ret i1 true\n\
             ret_false:\n  ret i1 false\n}}\n"
        );
    }

    fn emit_opt_fmt_thunk(&mut self, name: &str, opt_ty: &str, inner_desc: &str, field_idx: u32) {
        let _ = writeln!(self.thunks, "define internal ptr {name}(ptr %p) {{");
        let _ = writeln!(
            self.thunks,
            "entry:\n  \
             %tp = getelementptr inbounds {opt_ty}, ptr %p, i32 0, i32 0\n  \
             %t = load i8, ptr %tp\n  %has = icmp ne i8 %t, 0\n  \
             br i1 %has, label %some, label %none_bb\n\
             some:\n  \
             %fpp = getelementptr inbounds {TYPE_DESC_LLVM_TYPE}, ptr {inner_desc}, i32 0, i32 {field_idx}\n  \
             %fp = load ptr, ptr %fpp\n  %has_fp = icmp ne ptr %fp, null\n  \
             br i1 %has_fp, label %call, label %none_bb\n\
             call:\n  \
             %vp = getelementptr inbounds {opt_ty}, ptr %p, i32 0, i32 1\n  \
             %s = call ptr %fp(ptr %vp)\n  ret ptr %s\n\
             none_bb:\n  %ns = call ptr @sp_string_none()\n  ret ptr %ns\n}}\n"
        );
    }

    #[allow(clippy::type_complexity)]
    fn emit_struct_callbacks(
        &mut self,
        program: &MirProgram,
        struct_type_id: TypeId,
        def_id: u32,
        strings: &mut StringPool,
    ) -> Result<(String, String, String, String, String, String, String), LlvmCodegenError> {
        let struct_def = lookup_struct_def(program, def_id)?;
        let TypeDefKind::Struct {
            fields,
            destructor,
            copy_hook,
            parent_destructors,
            ..
        } = &struct_def.kind
        else {
            unreachable!();
        };
        let struct_ty = llvm_mem_type(program, struct_type_id)?;
        let fields_cloned = fields.clone();
        let dtor = *destructor;
        let copy_fn = *copy_hook;
        let parent_dtors = parent_destructors.clone();
        let mut field_descs = Vec::with_capacity(fields_cloned.len());
        for field in &fields_cloned {
            field_descs.push(self.intern(program, field.type_id, strings)?);
        }

        let null = "null".to_string();
        let retain = if let Some(copy_fid) = copy_fn {
            let name = format!("@sp.td_retain_{struct_type_id}");
            let func = program.functions.get(copy_fid as usize).ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!("invalid copy_hook FuncId {copy_fid}"))
            })?;
            let sym = func_symbol(func);
            // Custom `__copy__` produces a fresh owned value (including any
            // user side effects and nested RC retains); overwrite the CoW copy
            // slot in place with the returned struct.
            let _ = writeln!(
                self.thunks,
                "define internal void {name}(ptr %p) {{\nentry:\n  \
                 %copied = call {struct_ty} {sym}(ptr %p)\n  \
                 store {struct_ty} %copied, ptr %p\n  \
                 ret void\n}}\n"
            );
            name
        } else if type_needs_rc_retain(program, struct_type_id) {
            let name = format!("@sp.td_retain_{struct_type_id}");
            self.emit_struct_retain_thunk(&name, &struct_ty, &fields_cloned, &field_descs, program);
            name
        } else {
            null.clone()
        };
        let release = if type_needs_drop(program, struct_type_id) {
            let name = format!("@sp.td_release_{struct_type_id}");
            self.emit_struct_release_thunk(
                &name,
                &struct_ty,
                &fields_cloned,
                &field_descs,
                dtor,
                &parent_dtors,
                program,
            )?;
            name
        } else {
            null.clone()
        };
        let eq = format!("@sp.td_eq_{struct_type_id}");
        self.emit_struct_eq_thunk(&eq, &struct_ty, &field_descs);

        Ok((
            retain,
            release,
            eq,
            null.clone(),
            null.clone(),
            null.clone(),
            null,
        ))
    }

    fn emit_struct_retain_thunk(
        &mut self,
        name: &str,
        struct_ty: &str,
        fields: &[sapphire_mir::FieldDef],
        field_descs: &[String],
        program: &MirProgram,
    ) {
        let _ = writeln!(self.thunks, "define internal void {name}(ptr %p) {{");
        self.thunks.push_str("entry:\n");
        for (idx, (field, desc)) in fields.iter().zip(field_descs.iter()).enumerate() {
            if !type_needs_rc_retain(program, field.type_id) {
                continue;
            }
            let _ = writeln!(
                self.thunks,
                "  %fpp_{idx} = getelementptr inbounds {TYPE_DESC_LLVM_TYPE}, ptr {desc}, i32 0, i32 2\n  \
                 %fp_{idx} = load ptr, ptr %fpp_{idx}\n  \
                 %ok_{idx} = icmp ne ptr %fp_{idx}, null\n  \
                 br i1 %ok_{idx}, label %call_{idx}, label %next_{idx}\n\
                 call_{idx}:\n  \
                 %fld_{idx} = getelementptr inbounds {struct_ty}, ptr %p, i32 0, i32 {idx}\n  \
                 call void %fp_{idx}(ptr %fld_{idx})\n  \
                 br label %next_{idx}\n\
                 next_{idx}:"
            );
        }
        self.thunks.push_str("  ret void\n}\n");
    }

    #[allow(clippy::too_many_arguments)]
    fn emit_struct_release_thunk(
        &mut self,
        name: &str,
        struct_ty: &str,
        fields: &[sapphire_mir::FieldDef],
        field_descs: &[String],
        destructor: Option<u32>,
        parent_destructors: &[u32],
        program: &MirProgram,
    ) -> Result<(), LlvmCodegenError> {
        let _ = writeln!(self.thunks, "define internal void {name}(ptr %p) {{");
        self.thunks.push_str("entry:\n");
        for dtor_fid in destructor
            .into_iter()
            .chain(parent_destructors.iter().copied())
        {
            let func = program.functions.get(dtor_fid as usize).ok_or_else(|| {
                LlvmCodegenError::InvalidMirRef(format!("invalid destructor FuncId {dtor_fid}"))
            })?;
            let sym = func_symbol(func);
            let _ = writeln!(self.thunks, "  call void {sym}(ptr %p)");
        }
        for (idx, (field, desc)) in fields.iter().zip(field_descs.iter()).enumerate().rev() {
            if !type_needs_drop(program, field.type_id) {
                continue;
            }
            let _ = writeln!(
                self.thunks,
                "  %fpp_{idx} = getelementptr inbounds {TYPE_DESC_LLVM_TYPE}, ptr {desc}, i32 0, i32 3\n  \
                 %fp_{idx} = load ptr, ptr %fpp_{idx}\n  \
                 %ok_{idx} = icmp ne ptr %fp_{idx}, null\n  \
                 br i1 %ok_{idx}, label %call_{idx}, label %next_{idx}\n\
                 call_{idx}:\n  \
                 %fld_{idx} = getelementptr inbounds {struct_ty}, ptr %p, i32 0, i32 {idx}\n  \
                 call void %fp_{idx}(ptr %fld_{idx})\n  \
                 br label %next_{idx}\n\
                 next_{idx}:"
            );
        }
        self.thunks.push_str("  ret void\n}\n");
        Ok(())
    }

    fn emit_struct_eq_thunk(&mut self, name: &str, struct_ty: &str, field_descs: &[String]) {
        let _ = writeln!(self.thunks, "define internal i1 {name}(ptr %a, ptr %b) {{");
        self.thunks.push_str("entry:\n");
        for (idx, desc) in field_descs.iter().enumerate() {
            let _ = writeln!(
                self.thunks,
                "  %fpp_{idx} = getelementptr inbounds {TYPE_DESC_LLVM_TYPE}, ptr {desc}, i32 0, i32 4\n  \
                 %fp_{idx} = load ptr, ptr %fpp_{idx}\n  \
                 %has_{idx} = icmp ne ptr %fp_{idx}, null\n  \
                 br i1 %has_{idx}, label %cmp_{idx}, label %next_{idx}\n\
                 cmp_{idx}:\n  \
                 %fa_{idx} = getelementptr inbounds {struct_ty}, ptr %a, i32 0, i32 {idx}\n  \
                 %fb_{idx} = getelementptr inbounds {struct_ty}, ptr %b, i32 0, i32 {idx}\n  \
                 %eq_{idx} = call i1 %fp_{idx}(ptr %fa_{idx}, ptr %fb_{idx})\n  \
                 br i1 %eq_{idx}, label %next_{idx}, label %ret_false\n\
                 next_{idx}:"
            );
        }
        self.thunks
            .push_str("  ret i1 true\nret_false:\n  ret i1 false\n}\n");
    }

    #[allow(clippy::type_complexity)]
    fn emit_fixed_array_callbacks(
        &mut self,
        program: &MirProgram,
        arr_type_id: TypeId,
        elem_id: TypeId,
        length: i64,
        strings: &mut StringPool,
    ) -> Result<(String, String, String, String, String, String, String), LlvmCodegenError> {
        let elem_desc = self.intern(program, elem_id, strings)?;
        let arr_ty = llvm_mem_type(program, arr_type_id)?;
        let null = "null".to_string();

        let retain = if type_needs_rc_retain(program, elem_id) {
            let name = format!("@sp.td_retain_{arr_type_id}");
            self.emit_fixed_loop_thunk(&name, &arr_ty, &elem_desc, length, 2, false);
            name
        } else {
            null.clone()
        };
        let release = if type_needs_drop(program, elem_id) {
            let name = format!("@sp.td_release_{arr_type_id}");
            self.emit_fixed_loop_thunk(&name, &arr_ty, &elem_desc, length, 3, true);
            name
        } else {
            null.clone()
        };
        let fmt = format!("@sp.td_fmt_{arr_type_id}");
        let _ = writeln!(
            self.thunks,
            "define internal ptr {fmt}(ptr %p) {{\nentry:\n  \
             %s = call ptr @sp_raw_array_format(ptr {elem_desc}, ptr %p, i64 {length})\n  \
             ret ptr %s\n}}\n"
        );
        Ok((
            retain,
            release,
            null.clone(),
            null.clone(),
            null,
            fmt.clone(),
            fmt,
        ))
    }

    fn emit_fixed_loop_thunk(
        &mut self,
        name: &str,
        arr_ty: &str,
        elem_desc: &str,
        length: i64,
        field_idx: u32,
        reverse: bool,
    ) {
        let _ = writeln!(self.thunks, "define internal void {name}(ptr %p) {{");
        let _ = writeln!(
            self.thunks,
            "entry:\n  \
             %fpp = getelementptr inbounds {TYPE_DESC_LLVM_TYPE}, ptr {elem_desc}, i32 0, i32 {field_idx}\n  \
             %fp = load ptr, ptr %fpp\n  %has = icmp ne ptr %fp, null\n  \
             br i1 %has, label %loop_init, label %done\n\
             loop_init:\n  %idx_slot = alloca i64\n  store i64 {}, ptr %idx_slot\n  \
             br label %loop_hdr\n\
             loop_hdr:\n  %idx = load i64, ptr %idx_slot\n  %cond = icmp {} i64 %idx, {}\n  \
             br i1 %cond, label %loop_body, label %done\n\
             loop_body:\n  \
             %ep = getelementptr inbounds {arr_ty}, ptr %p, i64 0, i64 %idx\n  \
             call void %fp(ptr %ep)\n  \
             %next = add i64 %idx, {}\n  store i64 %next, ptr %idx_slot\n  \
             br label %loop_hdr\n\
             done:\n  ret void\n}}\n",
            if reverse { length - 1 } else { 0 },
            if reverse { "sge" } else { "slt" },
            if reverse { 0 } else { length },
            if reverse { -1 } else { 1 },
        );
    }
}

const NULL_CB: [&str; 7] = ["null"; 7];
const INT_CB: [&str; 7] = [
    "null",
    "null",
    "@sp_td_int_eq",
    "@sp_td_int_hash",
    "@sp_td_int_cmp",
    "@sp_td_int_fmt",
    "@sp_td_int_fmt",
];
const FLOAT_CB: [&str; 7] = [
    "null",
    "null",
    "@sp_td_float_eq",
    "@sp_td_float_hash",
    "@sp_td_float_cmp",
    "@sp_td_float_fmt",
    "@sp_td_float_fmt",
];
const BOOL_CB: [&str; 7] = [
    "null",
    "null",
    "@sp_td_bool_eq",
    "@sp_td_bool_hash",
    "@sp_td_bool_cmp",
    "@sp_td_bool_fmt",
    "@sp_td_bool_fmt",
];
const STR_CB: [&str; 7] = [
    "@sp_td_str_retain",
    "@sp_td_str_release",
    "@sp_td_str_eq",
    "@sp_td_str_hash",
    "@sp_td_str_cmp",
    "@sp_td_str_fmt_repr",
    "@sp_td_str_fmt_str",
];
const STR_ENUM_CB: [&str; 7] = [
    "null",
    "null",
    "@sp_td_str_eq",
    "@sp_td_str_hash",
    "@sp_td_str_cmp",
    "@sp_td_str_fmt_repr",
    "@sp_td_str_fmt_str",
];
const ARRAY_CB: [&str; 7] = [
    "@sp_td_array_retain",
    "@sp_td_array_release",
    "@sp_td_array_eq",
    "null",
    "null",
    "@sp_td_array_fmt",
    "@sp_td_array_fmt",
];
const MAP_CB: [&str; 7] = [
    "@sp_td_map_retain",
    "@sp_td_map_release",
    "@sp_td_map_eq",
    "null",
    "null",
    "@sp_td_map_fmt",
    "@sp_td_map_fmt",
];
const CLOSURE_CB: [&str; 7] = [
    "@sp_td_closure_retain",
    "@sp_td_closure_release",
    "null",
    "null",
    "null",
    "@sp_td_closure_fmt",
    "@sp_td_closure_fmt",
];
const REF_CB: [&str; 7] = [
    "null",
    "@sp_td_ref_release",
    "null",
    "null",
    "null",
    "@sp_td_ref_fmt",
    "@sp_td_ref_fmt",
];
const SHARED_CB: [&str; 7] = [
    "@sp_td_shared_retain",
    "@sp_td_shared_release",
    "null",
    "null",
    "null",
    "@sp_td_shared_fmt",
    "@sp_td_shared_fmt",
];
const WEAK_CB: [&str; 7] = [
    "@sp_td_weak_retain",
    "@sp_td_weak_release",
    "null",
    "null",
    "null",
    "@sp_td_weak_fmt",
    "@sp_td_weak_fmt",
];
const PROTO_CB: [&str; 7] = [
    "null",
    "null",
    "@sp_td_proto_eq",
    "null",
    "null",
    "@sp_td_proto_fmt",
    "@sp_td_proto_fmt",
];

fn static_type_callbacks(
    program: &MirProgram,
    mir_type: &MirType,
) -> Result<[&'static str; 7], LlvmCodegenError> {
    Ok(match mir_type {
        MirType::Enum { def_id } if is_string_backed_enum(program, *def_id)? => STR_ENUM_CB,
        MirType::Int | MirType::Enum { .. } => INT_CB,
        MirType::Float => FLOAT_CB,
        MirType::Bool => BOOL_CB,
        MirType::String => STR_CB,
        MirType::Array { .. } => ARRAY_CB,
        MirType::Map { .. } => MAP_CB,
        MirType::Function { .. } => CLOSURE_CB,
        MirType::Ref { .. } => REF_CB,
        MirType::SharedRef { .. } => SHARED_CB,
        MirType::WeakRef { .. } => WEAK_CB,
        MirType::Proto { .. } => PROTO_CB,
        _ => NULL_CB,
    })
}

/// Returns `true` when `copy val` must invoke custom `__copy__()` hooks or
/// deep-copy `Ref<T>` boxes anywhere inside `type_id`.
pub(crate) fn type_needs_deep_explicit_copy(program: &MirProgram, type_id: TypeId) -> bool {
    let mut visiting = std::collections::HashSet::new();
    type_needs_deep_explicit_copy_inner(program, type_id, &mut visiting)
}

fn type_needs_deep_explicit_copy_inner(
    program: &MirProgram,
    type_id: TypeId,
    visiting: &mut std::collections::HashSet<TypeId>,
) -> bool {
    if !visiting.insert(type_id) {
        return false;
    }
    let Some(mir_type) = program.types.get(type_id as usize) else {
        return false;
    };
    match mir_type {
        MirType::Ref { .. } => true,
        MirType::Array { elem }
        | MirType::FixedArray { elem, .. }
        | MirType::Optional { inner: elem } => {
            type_needs_deep_explicit_copy_inner(program, *elem, visiting)
        }
        MirType::Struct { def_id } => {
            let Some(def) = program.type_defs.get(*def_id as usize) else {
                return false;
            };
            let TypeDefKind::Struct {
                fields, copy_hook, ..
            } = &def.kind
            else {
                return false;
            };
            copy_hook.is_some()
                || fields
                    .iter()
                    .any(|f| type_needs_deep_explicit_copy_inner(program, f.type_id, visiting))
        }
        _ => false,
    }
}

impl TypeDescPool {
    /// Interns the static `SpProtoDesc` global (`@sp.pdesc.<def_id>`) for a `ProtoDef`.
    pub(crate) fn intern_proto_desc(
        &mut self,
        program: &MirProgram,
        def_id: TypeDefId,
        strings: &mut StringPool,
    ) -> Result<String, LlvmCodegenError> {
        if let Some(sym) = self.proto_descs.get(&def_id) {
            return Ok(sym.clone());
        }
        let desc_sym = format!("@sp.pdesc.{def_id}");
        self.proto_descs.insert(def_id, desc_sym.clone());

        let proto_def = lookup_proto_def(program, def_id)?;
        let TypeDefKind::Proto {
            fields, destructor, ..
        } = &proto_def.kind
        else {
            unreachable!();
        };
        let (payload_layout, field_offsets) = compute_proto_payload_layout(program, def_id)?;
        let has_any_drop = fields.iter().any(|f| type_needs_drop(program, f.type_id));
        let user_dtor_sym = if let Some(dtor_id) = destructor {
            let dtor_func = program
                .functions
                .iter()
                .find(|f| f.id == *dtor_id)
                .ok_or_else(|| {
                    LlvmCodegenError::InvalidMirRef(format!("invalid proto dtor FuncId {dtor_id}"))
                })?;
            func_symbol(dtor_func)
        } else {
            "null".to_string()
        };

        let fields_ptr = if field_offsets.is_empty() {
            "null".to_string()
        } else {
            let mut entries = Vec::with_capacity(field_offsets.len());
            for (offset, field_tid) in &field_offsets {
                let td_sym = self.intern(program, *field_tid, strings)?;
                entries.push(format!(
                    "{PROTO_FIELD_DESC_LLVM_TYPE} {{ i64 {offset}, ptr {td_sym} }}"
                ));
            }
            let arr_sym = format!("@sp.pfields.{def_id}");
            let _ = writeln!(
                self.globals,
                "{arr_sym} = private unnamed_addr constant [{} x {PROTO_FIELD_DESC_LLVM_TYPE}] [ {} ]",
                entries.len(),
                entries.join(", ")
            );
            arr_sym
        };

        let drop_flag = u8::from(has_any_drop);
        let _ = writeln!(
            self.globals,
            "{desc_sym} = private unnamed_addr constant {PROTO_DESC_LLVM_TYPE} {{ \
             i64 {}, i64 {}, i64 {}, ptr {fields_ptr}, i8 {drop_flag}, ptr {user_dtor_sym} }}",
            payload_layout.size,
            payload_layout.align.max(1),
            field_offsets.len()
        );
        Ok(desc_sym)
    }

    /// Interns a `void(ptr %src, ptr %dst)` element deep-copy thunk for `sp_array_deep_copy`.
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

        let mut body = String::new();
        let mut temp_idx = 0_u32;
        self.emit_deep_copy_elem_body(
            program,
            elem_tid,
            "%src",
            "%dst",
            &mut temp_idx,
            &mut body,
            strings,
        )?;
        let _ = writeln!(
            self.thunks,
            "define internal void {symbol}(ptr %src, ptr %dst) {{\nentry:\n{body}  ret void\n}}\n"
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
        body: &mut String,
        strings: &mut StringPool,
    ) -> Result<(), LlvmCodegenError> {
        let mir_type = program
            .types
            .get(type_id as usize)
            .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))?
            .clone();
        match mir_type {
            MirType::Ref { inner } => {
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
            MirType::Optional { inner } if type_needs_deep_explicit_copy(program, inner) => {
                let opt_ty = llvm_mem_type(program, type_id)?;
                let id = *temp_idx;
                *temp_idx += 1;
                let _ = writeln!(
                    body,
                    "  %stp_{id} = getelementptr inbounds {opt_ty}, ptr {src_ptr}, i32 0, i32 0\n  \
                     %dtp_{id} = getelementptr inbounds {opt_ty}, ptr {dst_ptr}, i32 0, i32 0\n  \
                     %tag_{id} = load i8, ptr %stp_{id}\n  store i8 %tag_{id}, ptr %dtp_{id}\n  \
                     %has_{id} = icmp ne i8 %tag_{id}, 0\n  \
                     br i1 %has_{id}, label %os_{id}, label %od_{id}\nos_{id}:\n  \
                     %svp_{id} = getelementptr inbounds {opt_ty}, ptr {src_ptr}, i32 0, i32 1\n  \
                     %dvp_{id} = getelementptr inbounds {opt_ty}, ptr {dst_ptr}, i32 0, i32 1"
                );
                let svp = format!("%svp_{id}");
                let dvp = format!("%dvp_{id}");
                self.emit_deep_copy_elem_body(program, inner, &svp, &dvp, temp_idx, body, strings)?;
                let _ = writeln!(body, "  br label %od_{id}\nod_{id}:");
                Ok(())
            }
            MirType::Struct { def_id } => self.emit_deep_copy_struct_elem(
                program, type_id, def_id, src_ptr, dst_ptr, temp_idx, body, strings,
            ),
            MirType::Array { elem } if type_needs_deep_explicit_copy(program, elem) => {
                let inner_thunk = self.intern_deep_copy_elem_thunk(program, elem, strings)?;
                let id = *temp_idx;
                *temp_idx += 1;
                let _ = writeln!(body, "  %ah_{id} = load ptr, ptr {src_ptr}");
                let _ = writeln!(
                    body,
                    "  %ac_{id} = call ptr @sp_array_deep_copy(ptr %ah_{id}, ptr {inner_thunk})"
                );
                let _ = writeln!(body, "  store ptr %ac_{id}, ptr {dst_ptr}");
                Ok(())
            }
            _ => {
                let mem_ty = llvm_mem_type(program, type_id)?;
                let id = *temp_idx;
                *temp_idx += 1;
                if type_needs_rc_retain(program, type_id) {
                    let td_sym = self.intern(program, type_id, strings)?;
                    let _ = writeln!(
                        body,
                        "  %rfpp_{id} = getelementptr inbounds {TYPE_DESC_LLVM_TYPE}, ptr {td_sym}, i32 0, i32 2"
                    );
                    let _ = writeln!(body, "  %rfp_{id} = load ptr, ptr %rfpp_{id}");
                    let _ = writeln!(body, "  call void %rfp_{id}(ptr {src_ptr})");
                }
                let _ = writeln!(body, "  %v_{id} = load {mem_ty}, ptr {src_ptr}");
                let _ = writeln!(body, "  store {mem_ty} %v_{id}, ptr {dst_ptr}");
                Ok(())
            }
        }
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
                body,
                strings,
            )?;
        }
        Ok(())
    }
}
