//! LLVM 18 textual IR emitter, type mapper, and string literal pool.
//!
//! Sits behind the minimal [`IrEmitter`] trait (ADR-3 in `docs/mir_design.md`)
//! so textual `.ll` emission is the zero-C++-dependency default while allowing
//! an optional `inkwell` adapter behind a future Cargo feature flag.

use std::collections::HashMap;
use std::fmt::Write;

use sapphire_mir::{
    ConstValue, FuncKind, MirFunction, MirGlobal, MirProgram, MirType, TypeDefKind, TypeId,
};

use crate::codegen::emit_function;
use crate::error::LlvmCodegenError;
use crate::layout::{
    emit_struct_type_defs, lookup_struct_def, struct_type_symbol, TargetDataLayout,
};
use crate::test_harness::{emit_entry_main, emit_test_harness};
use crate::type_desc::TypeDescPool;

/// Backend abstraction lowering a verified `MirProgram` into LLVM IR text.
pub trait IrEmitter {
    /// Emits an LLVM 18 module header and lowered definitions for `program`.
    fn emit_module(
        &self,
        program: &MirProgram,
        module_name: &str,
    ) -> Result<String, LlvmCodegenError>;
}

/// Textual LLVM 18 IR emitter (opaque pointers, scalar, struct & control-flow codegen).
#[derive(Debug, Default, Clone)]
pub struct TextLlvmEmitter {
    pub target_triple: Option<String>,
    /// When true, emits a C `main(argc, argv)` JSON test runner invoking all
    /// `FuncKind::Test` functions in declaration order.
    pub emit_test_harness: bool,
}

fn sanitize_header_text(raw: &str) -> String {
    let mut sanitized = String::with_capacity(raw.len());
    for ch in raw.chars() {
        match ch {
            '\r' | '\n' | '\0' => sanitized.push(' '),
            '\\' | '"' => sanitized.push('_'),
            ch if ch.is_control() => sanitized.push(' '),
            other => sanitized.push(other),
        }
    }
    sanitized
}

impl IrEmitter for TextLlvmEmitter {
    fn emit_module(
        &self,
        program: &MirProgram,
        module_name: &str,
    ) -> Result<String, LlvmCodegenError> {
        let safe_module_name = sanitize_header_text(module_name);
        let safe_schema_version = sanitize_header_text(&program.schema_version);
        let mut header = format!(
            "; ModuleID = \"{safe_module_name}\"\n; sapphire_mir_version = \"{safe_schema_version}\"\n",
        );
        if let Some(triple) = &self.target_triple {
            let safe_triple = sanitize_header_text(triple);
            let _ = writeln!(header, "target triple = \"{safe_triple}\"");
        }
        header.push('\n');

        let target = TargetDataLayout::from_triple(self.target_triple.as_deref());
        let mut pool = StringPool::new();
        let mut type_descs = TypeDescPool::with_target(target);
        let mut body = String::new();

        emit_runtime_decls(&mut body, &mut pool);
        emit_struct_type_defs(program, target, &mut body)?;
        emit_globals(program, &mut pool, &mut body)?;

        for func in &program.functions {
            if matches!(func.kind, FuncKind::ExternC { .. }) {
                continue;
            }
            emit_function(program, func, &mut pool, &mut type_descs, &mut body)?;
            body.push('\n');
        }

        if self.emit_test_harness {
            emit_test_harness(program, &mut pool, &mut body)?;
        } else if let Some(entry_id) = program.entry_point {
            emit_entry_main(program, entry_id, &mut body)?;
        }

        let mut out = header;
        pool.emit_definitions(&mut out);
        if !pool.is_empty() {
            out.push('\n');
        }
        out.push_str(&body);
        if !type_descs.is_empty() {
            out.push('\n');
            type_descs.emit_definitions(&mut out);
        }
        Ok(out)
    }
}

// LLVM layout constants for immortal static `SpStringHeader` constants, pinned
// against `sapphire_runtime::string::SpStringHeader` in `abi_layout_test.rs`.
pub(crate) const STRING_HEADER_LLVM_FIELDS: &str = "i64, i64";
pub(crate) const STRING_HEADER_ALIGN: usize = 8;

/// Deduplicated pool of NUL-terminated C strings and immortal `SpString` literals.
#[derive(Debug, Default)]
pub(crate) struct StringPool {
    entries: Vec<(String, String)>,
    index: HashMap<String, usize>,
    sp_entries: Vec<(String, String)>,
    sp_index: HashMap<String, usize>,
}

impl StringPool {
    pub(crate) fn new() -> Self {
        Self::default()
    }

    pub(crate) const fn is_empty(&self) -> bool {
        self.entries.is_empty() && self.sp_entries.is_empty()
    }

    /// Interns `text` as a NUL-terminated private C string global and returns `@name`.
    pub(crate) fn intern(&mut self, text: &str) -> String {
        if let Some(&entry_index) = self.index.get(text) {
            return self.entries[entry_index].0.clone();
        }
        let entry_index = self.entries.len();
        let name = format!("@.str.{entry_index}");
        self.index.insert(text.to_string(), entry_index);
        self.entries.push((name.clone(), text.to_string()));
        name
    }

    /// Interns `text` as an immortal static `SpString` constant (`refcount = 0`).
    ///
    /// Layout matches `sapphire_runtime::string::SpStringHeader` followed by
    /// inline UTF-8 bytes and a trailing NUL terminator so retain/release are
    /// zero-cost no-ops without heap allocation or writes to `.rodata`.
    pub(crate) fn intern_sp_string(&mut self, text: &str) -> String {
        if let Some(&entry_index) = self.sp_index.get(text) {
            return self.sp_entries[entry_index].0.clone();
        }
        let entry_index = self.sp_entries.len();
        let name = format!("@.spstr.{entry_index}");
        self.sp_index.insert(text.to_string(), entry_index);
        self.sp_entries.push((name.clone(), text.to_string()));
        name
    }

    pub(crate) fn emit_definitions(&self, out: &mut String) {
        for (name, text) in &self.entries {
            let bytes = text.as_bytes();
            let len = bytes.len() + 1;
            let escaped = escape_llvm_bytes(bytes);
            let _ = writeln!(
                out,
                "{name} = private unnamed_addr constant [{len} x i8] c\"{escaped}\\00\", align 1"
            );
        }
        for (name, text) in &self.sp_entries {
            let bytes = text.as_bytes();
            let byte_len = bytes.len();
            let buf_len = byte_len + 1;
            let escaped = escape_llvm_bytes(bytes);
            let _ = writeln!(
                out,
                "{name} = private unnamed_addr constant {{ {STRING_HEADER_LLVM_FIELDS}, [{buf_len} x i8] }} {{ i64 0, i64 {byte_len}, [{buf_len} x i8] c\"{escaped}\\00\" }}, align {STRING_HEADER_ALIGN}"
            );
        }
    }
}

fn escape_llvm_bytes(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len());
    for &byte in bytes {
        if (0x20..=0x7E).contains(&byte) && byte != b'"' && byte != b'\\' {
            out.push(byte as char);
        } else {
            let _ = write!(out, "\\{byte:02X}");
        }
    }
    out
}

/// Sanitizes a Sapphire identifier for safe use inside an LLVM IR symbol name.
pub(crate) fn sanitize_symbol(name: &str) -> String {
    name.chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() || ch == '_' {
                ch
            } else {
                '_'
            }
        })
        .collect()
}

pub(crate) fn func_symbol(func: &MirFunction) -> String {
    format!("@sp_f_{}_{}", func.id, sanitize_symbol(&func.name))
}

pub(crate) fn global_symbol(global: &MirGlobal) -> String {
    format!("@sp_g_{}_{}", global.id, sanitize_symbol(&global.name))
}

/// Formats an IEEE-754 `f64` as an exact LLVM hex double constant (`0x...`).
///
/// Emitting the raw 64-bit IEEE-754 bit pattern guarantees bit-exact fidelity
/// for `-0.0`, subnormals, and edge constants without decimal rounding drift.
pub(crate) fn llvm_float_hex(value: f64) -> String {
    format!("0x{:016X}", value.to_bits())
}

/// Maps a MIR type to its LLVM SSA value type (`Bool` is `i1`).
pub(crate) fn llvm_ssa_type(
    program: &MirProgram,
    type_id: TypeId,
) -> Result<String, LlvmCodegenError> {
    let mir_type = program
        .types
        .get(type_id as usize)
        .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))?;
    match mir_type {
        MirType::Int => Ok("i64".to_string()),
        MirType::Enum { def_id } => {
            if is_string_backed_enum(program, *def_id)? {
                Ok("ptr".to_string())
            } else {
                Ok("i64".to_string())
            }
        }
        MirType::Float => Ok("double".to_string()),
        MirType::Bool => Ok("i1".to_string()),
        MirType::Void => Ok("void".to_string()),
        MirType::String
        | MirType::Array { .. }
        | MirType::Map { .. }
        | MirType::Arena
        | MirType::Proto { .. }
        | MirType::Ref { .. }
        | MirType::SharedRef { .. }
        | MirType::WeakRef { .. }
        | MirType::Borrow { .. } => Ok("ptr".to_string()),
        MirType::Function { .. } => Ok("{ ptr, ptr }".to_string()),
        MirType::Range => Ok("{ i64, i64, i64 }".to_string()),
        MirType::FixedArray { elem, length } => {
            let elem_mem_type = llvm_mem_type(program, *elem)?;
            if elem_mem_type == "void" {
                return Ok("[0 x i8]".to_string());
            }
            Ok(format!("[{length} x {elem_mem_type}]"))
        }
        MirType::Struct { def_id } => {
            let type_def = lookup_struct_def(program, *def_id)?;
            Ok(struct_type_symbol(type_def))
        }
        MirType::Optional { inner } => {
            let inner_mem_type = llvm_mem_type(program, *inner)?;
            Ok(format!("{{ i8, {inner_mem_type} }}"))
        }
        MirType::MultiReturn { types } => {
            let mut parts = Vec::with_capacity(types.len());
            for &sub_type_id in types {
                parts.push(llvm_mem_type(program, sub_type_id)?);
            }
            Ok(format!("{{ {} }}", parts.join(", ")))
        }
        other => Err(LlvmCodegenError::UnsupportedConstruct(format!(
            "MIR type {other:?} is not supported by Phase 4A LLVM codegen"
        ))),
    }
}

/// Maps a MIR type to its LLVM in-memory storage type (`Bool` is stored as `i8`).
///
/// LLVM SSA comparisons produce `i1`, but byte-addressable storage in stack
/// slots, globals, and aggregates uses `i8` for stable C-ABI layout.
pub(crate) fn llvm_mem_type(
    program: &MirProgram,
    type_id: TypeId,
) -> Result<String, LlvmCodegenError> {
    let mir_type = program
        .types
        .get(type_id as usize)
        .ok_or_else(|| LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {type_id}")))?;
    match mir_type {
        MirType::Bool => Ok("i8".to_string()),
        _ => llvm_ssa_type(program, type_id),
    }
}

/// Returns `true` when enum `def_id` is string-backed rather than integer-backed.
pub(crate) fn is_string_backed_enum(
    program: &MirProgram,
    def_id: u32,
) -> Result<bool, LlvmCodegenError> {
    let type_def = program
        .type_defs
        .iter()
        .find(|entry| entry.id == def_id)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("invalid enum TypeDefId {def_id}"))
        })?;
    let TypeDefKind::Enum {
        is_string_backed, ..
    } = &type_def.kind
    else {
        return Err(LlvmCodegenError::InvalidMirRef(format!(
            "type '{}' is not an enum",
            type_def.name
        )));
    };
    Ok(*is_string_backed)
}

/// Looks up the integer discriminant value of an int-backed `EnumVariant`.
pub(crate) fn resolve_enum_int_value(
    program: &MirProgram,
    def_id: u32,
    variant: &str,
) -> Result<i64, LlvmCodegenError> {
    let type_def = program
        .type_defs
        .iter()
        .find(|entry| entry.id == def_id)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("invalid enum TypeDefId {def_id}"))
        })?;
    let TypeDefKind::Enum {
        is_string_backed: false,
        variants,
    } = &type_def.kind
    else {
        return Err(LlvmCodegenError::UnsupportedConstruct(format!(
            "type '{}' is not an int-backed enum",
            type_def.name
        )));
    };
    for variant_def in variants {
        if variant_def.name == variant {
            if let ConstValue::Int { value } = variant_def.value {
                return Ok(value);
            }
        }
    }
    Err(LlvmCodegenError::InvalidMirRef(format!(
        "unknown variant '{variant}' on enum '{}'",
        type_def.name
    )))
}

/// Looks up the UTF-8 string value of a string-backed `EnumVariant`.
pub(crate) fn resolve_enum_string_value(
    program: &MirProgram,
    def_id: u32,
    variant: &str,
) -> Result<String, LlvmCodegenError> {
    let type_def = program
        .type_defs
        .iter()
        .find(|entry| entry.id == def_id)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("invalid enum TypeDefId {def_id}"))
        })?;
    let TypeDefKind::Enum {
        is_string_backed: true,
        variants,
    } = &type_def.kind
    else {
        return Err(LlvmCodegenError::UnsupportedConstruct(format!(
            "type '{}' is not a string-backed enum",
            type_def.name
        )));
    };
    for variant_def in variants {
        if variant_def.name == variant {
            if let ConstValue::String { value } = &variant_def.value {
                return Ok(value.clone());
            }
        }
    }
    Err(LlvmCodegenError::InvalidMirRef(format!(
        "unknown variant '{variant}' on enum '{}'",
        type_def.name
    )))
}

fn emit_runtime_decls(out: &mut String, pool: &mut StringPool) {
    // Use POSIX `dprintf(2, ...)` rather than `fprintf(stderr, ...)` so the
    // generated IR stays portable across glibc (`stderr`) and macOS (`__stderrp`).
    let panic_format = pool.intern("Sapphire panic: %s\n");
    out.push_str("declare i32 @printf(ptr, ...)\n");
    out.push_str("declare i32 @dprintf(i32, ptr, ...)\n");
    out.push_str("declare i32 @strcmp(ptr, ptr)\n");
    out.push_str("declare void @exit(i32) noreturn\n");
    out.push_str("declare void @llvm.lifetime.start.p0(i64 immarg, ptr nocapture)\n");
    out.push_str("declare void @llvm.lifetime.end.p0(i64 immarg, ptr nocapture)\n");
    // `sapphire-runtime` C-ABI String helpers (Phase 4A).
    out.push_str("declare ptr @sp_string_retain(ptr)\n");
    out.push_str("declare void @sp_string_release(ptr)\n");
    out.push_str("declare ptr @sp_string_concat(ptr, ptr)\n");
    out.push_str("declare zeroext i1 @sp_string_eq(ptr, ptr)\n");
    out.push_str("declare i64 @sp_string_cmp(ptr, ptr)\n");
    out.push_str("declare i64 @sp_string_size(ptr)\n");
    out.push_str("declare zeroext i1 @sp_string_empty(ptr)\n");
    out.push_str("declare zeroext i1 @sp_string_contains(ptr, ptr)\n");
    out.push_str("declare zeroext i1 @sp_string_starts_with(ptr, ptr)\n");
    out.push_str("declare zeroext i1 @sp_string_ends_with(ptr, ptr)\n");
    out.push_str("declare ptr @sp_string_upper(ptr)\n");
    out.push_str("declare ptr @sp_string_lower(ptr)\n");
    out.push_str("declare ptr @sp_string_strip(ptr, i1 zeroext, ptr)\n");
    out.push_str("declare ptr @sp_string_slice(ptr, i64, i1 zeroext, i64)\n");
    out.push_str("declare i64 @sp_string_find(ptr, ptr, i64, i1 zeroext, ptr)\n");
    out.push_str("declare i64 @sp_string_to_int(ptr, i64, ptr)\n");
    out.push_str("declare double @sp_string_to_float(ptr, ptr)\n");
    out.push_str("declare i8 @sp_string_to_bool(ptr, ptr)\n");
    out.push_str("declare ptr @sp_string_from_int(i64)\n");
    out.push_str("declare ptr @sp_string_from_float(double)\n");
    out.push_str("declare ptr @sp_string_from_bool(i1 zeroext)\n");
    out.push_str("declare ptr @sp_string_none()\n");
    out.push_str("declare ptr @sp_string_split(ptr, i1 zeroext, ptr)\n");
    out.push_str("declare ptr @sp_format_repr_string(ptr)\n");
    out.push_str("declare void @sp_print_string(ptr)\n");
    out.push_str("declare void @sp_test_print_json_string(ptr, ptr)\n");
    out.push_str("declare void @sp_test_print_json_float(ptr, double)\n");
    // `sapphire-runtime` C-ABI CoW Array, Map & TypeDesc helpers (Phase 4B).
    emit_collection_runtime_decls(out);
    // `sapphire-runtime` C-ABI std.{math, fs, os, time, utf8, testing} (Phase 4C).
    emit_stdlib_runtime_decls(out);
    out.push('\n');
    let _ = writeln!(out, "define internal void @sp_panic(ptr %msg) noreturn {{");
    out.push_str("entry:\n");
    let _ = writeln!(
        out,
        "  %ignored = call i32 (i32, ptr, ...) @dprintf(i32 2, ptr {panic_format}, ptr %msg)"
    );
    out.push_str("  call void @exit(i32 1)\n");
    out.push_str("  unreachable\n");
    out.push_str("}\n\n");
}

fn emit_stdlib_runtime_decls(out: &mut String) {
    out.push_str(concat!(
        "declare i64 @sp_math_abs_int(i64)\n",
        "declare double @sp_math_abs_float(double)\n",
        "declare i64 @sp_math_min_int(i64, i64)\n",
        "declare double @sp_math_min_float(double, double)\n",
        "declare i64 @sp_math_max_int(i64, i64)\n",
        "declare double @sp_math_max_float(double, double)\n",
        "declare zeroext i1 @sp_math_sqrt(double, ptr)\n",
        "declare zeroext i1 @sp_math_safe_div_int(i64, i64, ptr)\n",
        "declare zeroext i1 @sp_math_safe_div_float(double, double, ptr)\n",
        "declare zeroext i1 @sp_math_log(double, i1 zeroext, double, ptr)\n",
        "declare double @sp_math_pow(double, double)\n",
        "declare i64 @sp_math_ceil(double)\n",
        "declare i64 @sp_math_floor(double)\n",
        "declare ptr @sp_fs_read_file(ptr)\n",
        "declare zeroext i1 @sp_fs_write_file(ptr, ptr)\n",
        "declare zeroext i1 @sp_fs_remove_file(ptr)\n",
        "declare zeroext i1 @sp_fs_exists(ptr)\n",
        "declare void @sp_os_set_args(i32, ptr)\n",
        "declare ptr @sp_os_args()\n",
        "declare ptr @sp_os_get_env(ptr)\n",
        "declare void @sp_os_set_env(ptr, ptr)\n",
        "declare void @sp_os_exit(i64) noreturn\n",
        "declare double @sp_time_now()\n",
        "declare void @sp_time_sleep(double)\n",
        "declare zeroext i1 @sp_utf8_size(ptr, ptr)\n",
        "declare zeroext i1 @sp_utf8_offset(ptr, i64, i1 zeroext, i64, ptr)\n",
        "declare ptr @sp_utf8_sub(ptr, i64, i1 zeroext, i64)\n",
        "declare void @sp_testing_fail(ptr) noreturn\n",
        "declare void @sp_testing_record_failure(ptr)\n",
        "declare void @sp_testing_reset()\n",
        "declare void @sp_testing_check_failures(ptr)\n",
    ));
}

fn emit_collection_runtime_decls(out: &mut String) {
    emit_type_desc_runtime_decls(out);
    emit_array_runtime_decls(out);
    emit_map_runtime_decls(out);
}

fn emit_type_desc_runtime_decls(out: &mut String) {
    out.push_str(concat!(
        "declare zeroext i1 @sp_td_int_eq(ptr, ptr)\n",
        "declare i64 @sp_td_int_hash(ptr)\n",
        "declare i64 @sp_td_int_cmp(ptr, ptr)\n",
        "declare ptr @sp_td_int_fmt(ptr)\n",
        "declare zeroext i1 @sp_td_float_eq(ptr, ptr)\n",
        "declare i64 @sp_td_float_hash(ptr)\n",
        "declare i64 @sp_td_float_cmp(ptr, ptr)\n",
        "declare ptr @sp_td_float_fmt(ptr)\n",
        "declare zeroext i1 @sp_td_bool_eq(ptr, ptr)\n",
        "declare i64 @sp_td_bool_hash(ptr)\n",
        "declare i64 @sp_td_bool_cmp(ptr, ptr)\n",
        "declare ptr @sp_td_bool_fmt(ptr)\n",
        "declare void @sp_td_str_retain(ptr)\n",
        "declare void @sp_td_str_release(ptr)\n",
        "declare zeroext i1 @sp_td_str_eq(ptr, ptr)\n",
        "declare i64 @sp_td_str_hash(ptr)\n",
        "declare i64 @sp_td_str_cmp(ptr, ptr)\n",
        "declare ptr @sp_td_str_fmt_repr(ptr)\n",
        "declare ptr @sp_td_str_fmt_str(ptr)\n",
        "declare void @sp_td_array_retain(ptr)\n",
        "declare void @sp_td_array_release(ptr)\n",
        "declare zeroext i1 @sp_td_array_eq(ptr, ptr)\n",
        "declare ptr @sp_td_array_fmt(ptr)\n",
        "declare void @sp_td_map_retain(ptr)\n",
        "declare void @sp_td_map_release(ptr)\n",
        "declare zeroext i1 @sp_td_map_eq(ptr, ptr)\n",
        "declare ptr @sp_td_map_fmt(ptr)\n",
        "declare ptr @sp_closure_env_alloc(ptr, ptr)\n",
        "declare ptr @sp_closure_env_data(ptr)\n",
        "declare void @sp_closure_env_retain(ptr)\n",
        "declare void @sp_closure_env_release(ptr)\n",
        "declare void @sp_td_closure_retain(ptr)\n",
        "declare void @sp_td_closure_release(ptr)\n",
        "declare ptr @sp_td_closure_fmt(ptr)\n",
        "declare ptr @sp_ref_init(ptr, ptr)\n",
        "declare ptr @sp_ref_data(ptr)\n",
        "declare ptr @sp_ref_copy(ptr)\n",
        "declare ptr @sp_ref_deep_copy(ptr, ptr)\n",
        "declare void @sp_ref_drop(ptr)\n",
        "declare ptr @sp_ref_format(ptr)\n",
        "declare ptr @sp_shared_init(ptr, ptr)\n",
        "declare ptr @sp_shared_from_ref(ptr)\n",
        "declare ptr @sp_shared_data(ptr)\n",
        "declare ptr @sp_shared_retain(ptr)\n",
        "declare void @sp_shared_release(ptr)\n",
        "declare ptr @sp_shared_downgrade(ptr)\n",
        "declare ptr @sp_shared_format(ptr)\n",
        "declare ptr @sp_weak_retain(ptr)\n",
        "declare void @sp_weak_release(ptr)\n",
        "declare ptr @sp_weak_upgrade(ptr)\n",
        "declare ptr @sp_weak_format(ptr)\n",
        "declare void @sp_td_ref_release(ptr)\n",
        "declare ptr @sp_td_ref_fmt(ptr)\n",
        "declare void @sp_td_shared_retain(ptr)\n",
        "declare void @sp_td_shared_release(ptr)\n",
        "declare ptr @sp_td_shared_fmt(ptr)\n",
        "declare void @sp_td_weak_retain(ptr)\n",
        "declare void @sp_td_weak_release(ptr)\n",
        "declare ptr @sp_td_weak_fmt(ptr)\n",
        "declare ptr @sp_arena_init()\n",
        "declare ptr @sp_arena_alloc(ptr, i64, i64)\n",
        "declare void @sp_arena_register_dtor(ptr, ptr, ptr)\n",
        "declare void @sp_arena_reset(ptr)\n",
        "declare void @sp_arena_drop(ptr)\n",
        "declare ptr @sp_proto_alloc(ptr, ptr, ptr)\n",
        "declare ptr @sp_proto_clone(ptr, ptr)\n",
        "declare ptr @sp_proto_get_parent(ptr)\n",
        "declare ptr @sp_proto_field_ptr_const(ptr, i32)\n",
        "declare ptr @sp_proto_field_ptr_mut(ptr, i32)\n",
        "declare void @sp_proto_set_field(ptr, i32, ptr)\n",
        "declare zeroext i1 @sp_td_proto_eq(ptr, ptr)\n",
        "declare ptr @sp_td_proto_fmt(ptr)\n",
    ));
}

fn emit_array_runtime_decls(out: &mut String) {
    out.push_str(concat!(
        "declare ptr @sp_array_new(ptr, i64)\n",
        "declare ptr @sp_array_from_raw(ptr, ptr, i64, i1 zeroext)\n",
        "declare ptr @sp_array_retain(ptr)\n",
        "declare void @sp_array_release(ptr)\n",
        "declare void @sp_array_ensure_unique(ptr)\n",
        "declare i64 @sp_array_size(ptr)\n",
        "declare zeroext i1 @sp_array_empty(ptr)\n",
        "declare void @sp_array_push(ptr, ptr, ptr)\n",
        "declare zeroext i1 @sp_array_pop(ptr, ptr)\n",
        "declare void @sp_array_get_checked(ptr, i64, ptr)\n",
        "declare zeroext i1 @sp_array_get_opt(ptr, i64, ptr)\n",
        "declare zeroext i1 @sp_array_first(ptr, ptr)\n",
        "declare zeroext i1 @sp_array_last(ptr, ptr)\n",
        "declare void @sp_array_set_checked(ptr, i64, ptr)\n",
        "declare ptr @sp_array_elem_ptr_const(ptr, i64)\n",
        "declare ptr @sp_array_elem_ptr_mut(ptr, i64)\n",
        "declare ptr @sp_array_get_ptr_mut(ptr, i64)\n",
        "declare void @sp_array_insert(ptr, i64, ptr, ptr)\n",
        "declare zeroext i1 @sp_array_remove(ptr, i64, ptr)\n",
        "declare void @sp_array_clear(ptr)\n",
        "declare zeroext i1 @sp_array_contains(ptr, ptr)\n",
        "declare void @sp_array_swap(ptr, i64, i64)\n",
        "declare ptr @sp_array_slice(ptr, i64, i1 zeroext, i64)\n",
        "declare ptr @sp_array_reverse(ptr, i1 zeroext)\n",
        "declare ptr @sp_array_sort(ptr, i1 zeroext, i1 zeroext)\n",
        "declare ptr @sp_array_sort_by(ptr, ptr, ptr, ptr, i1 zeroext, i1 zeroext)\n",
        "declare ptr @sp_array_deep_copy(ptr, ptr)\n",
        "declare ptr @sp_array_join(ptr, i1 zeroext, ptr)\n",
        "declare ptr @sp_array_format(ptr)\n",
        "declare zeroext i1 @sp_array_eq(ptr, ptr)\n",
        "declare zeroext i1 @sp_raw_array_contains(ptr, ptr, i64, ptr)\n",
        "declare void @sp_raw_array_swap(ptr, ptr, i64, i64, i64)\n",
        "declare void @sp_raw_array_reverse(ptr, ptr, i64)\n",
        "declare ptr @sp_raw_array_slice(ptr, ptr, i64, i64, i1 zeroext, i64)\n",
        "declare ptr @sp_raw_array_join(ptr, ptr, i64, i1 zeroext, ptr)\n",
        "declare ptr @sp_raw_array_format(ptr, ptr, i64)\n",
    ));
}

fn emit_map_runtime_decls(out: &mut String) {
    out.push_str(concat!(
        "declare ptr @sp_map_new(ptr, ptr, i64)\n",
        "declare ptr @sp_map_retain(ptr)\n",
        "declare void @sp_map_release(ptr)\n",
        "declare void @sp_map_ensure_unique(ptr)\n",
        "declare i64 @sp_map_size(ptr)\n",
        "declare zeroext i1 @sp_map_empty(ptr)\n",
        "declare zeroext i1 @sp_map_contains(ptr, ptr)\n",
        "declare zeroext i1 @sp_map_get_opt(ptr, ptr, ptr)\n",
        "declare void @sp_map_get_checked(ptr, ptr, ptr)\n",
        "declare ptr @sp_map_elem_ptr_mut(ptr, ptr)\n",
        "declare ptr @sp_map_get_ptr_mut(ptr, ptr)\n",
        "declare void @sp_map_insert(ptr, ptr, ptr, ptr)\n",
        "declare void @sp_map_get_or_insert(ptr, ptr, ptr, ptr)\n",
        "declare zeroext i1 @sp_map_remove(ptr, ptr, ptr)\n",
        "declare void @sp_map_clear(ptr)\n",
        "declare ptr @sp_map_keys(ptr)\n",
        "declare ptr @sp_map_values(ptr)\n",
        "declare i64 @sp_map_iter_next_index(ptr, i64)\n",
        "declare void @sp_map_entry_key(ptr, i64, ptr)\n",
        "declare void @sp_map_entry_val(ptr, i64, ptr)\n",
        "declare ptr @sp_map_entry_val_ptr_const(ptr, i64)\n",
        "declare ptr @sp_map_entry_val_ptr_mut(ptr, i64)\n",
        "declare ptr @sp_map_format(ptr)\n",
        "declare zeroext i1 @sp_map_eq(ptr, ptr)\n",
        "declare ptr @sp_map_deep_copy(ptr, ptr)\n",
    ));
}

fn emit_globals(
    program: &MirProgram,
    pool: &mut StringPool,
    out: &mut String,
) -> Result<(), LlvmCodegenError> {
    if program.globals.is_empty() {
        return Ok(());
    }
    for global in &program.globals {
        let symbol = global_symbol(global);
        let mem_type = llvm_mem_type(program, global.type_id)?;
        // Globals without a compile-time constant initializer are populated at
        // startup by `init_globals`, so they must live in writable storage even
        // when declared `let` in Sapphire.
        let linkage = if global.mutable || global.initializer.is_none() {
            "internal global"
        } else {
            "internal constant"
        };
        let init_str = match &global.initializer {
            None | Some(ConstValue::None) => "zeroinitializer".to_string(),
            Some(ConstValue::Int { value }) => value.to_string(),
            Some(ConstValue::Float { value }) => llvm_float_hex(*value),
            Some(ConstValue::Bool { value }) => {
                if *value {
                    "1".to_string()
                } else {
                    "0".to_string()
                }
            }
            Some(ConstValue::String { value }) => pool.intern_sp_string(value),
            Some(ConstValue::EnumVariant { def_id, variant }) => {
                if is_string_backed_enum(program, *def_id)? {
                    let text = resolve_enum_string_value(program, *def_id, variant)?;
                    pool.intern_sp_string(&text)
                } else {
                    resolve_enum_int_value(program, *def_id, variant)?.to_string()
                }
            }
            Some(other) => {
                return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "global initializer {other:?} is not supported in Phase 4A"
                )));
            }
        };
        let _ = writeln!(out, "{symbol} = {linkage} {mem_type} {init_str}");
    }
    out.push('\n');
    Ok(())
}

#[cfg(test)]
#[path = "emitter_test.rs"]
mod tests;
