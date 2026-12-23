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
use crate::layout::{emit_struct_type_defs, lookup_struct_def, struct_type_symbol};
use crate::test_harness::{emit_entry_main, emit_test_harness};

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

impl IrEmitter for TextLlvmEmitter {
    fn emit_module(
        &self,
        program: &MirProgram,
        module_name: &str,
    ) -> Result<String, LlvmCodegenError> {
        let mut header = format!(
            "; ModuleID = \"{module_name}\"\n; sapphire_mir_version = \"{}\"\n",
            program.schema_version
        );
        if let Some(triple) = &self.target_triple {
            let _ = writeln!(header, "target triple = \"{triple}\"");
        }
        header.push('\n');

        let mut pool = StringPool::new();
        let mut body = String::new();

        emit_runtime_decls(&mut body, &mut pool);
        emit_struct_type_defs(program, &mut body)?;
        emit_globals(program, &mut body)?;

        for func in &program.functions {
            if matches!(func.kind, FuncKind::ExternC { .. }) {
                continue;
            }
            emit_function(program, func, &mut pool, &mut body)?;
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
        Ok(out)
    }
}

/// Deduplicated pool of NUL-terminated private LLVM string constants.
#[derive(Debug, Default)]
pub(crate) struct StringPool {
    entries: Vec<(String, String)>,
    index: HashMap<String, usize>,
}

impl StringPool {
    pub(crate) fn new() -> Self {
        Self::default()
    }

    pub(crate) const fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Interns `text` as a NUL-terminated private global and returns its `@name`.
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
        MirType::Int | MirType::Enum { .. } => Ok("i64".to_string()),
        MirType::Float => Ok("double".to_string()),
        MirType::Bool => Ok("i1".to_string()),
        MirType::Void => Ok("void".to_string()),
        MirType::Borrow { .. } => Ok("ptr".to_string()),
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
            "MIR type {other:?} is not supported by Phase 2 LLVM codegen"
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

/// Looks up the integer discriminant value of an `EnumVariant` constant.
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

fn emit_runtime_decls(out: &mut String, pool: &mut StringPool) {
    // Use POSIX `dprintf(2, ...)` rather than `fprintf(stderr, ...)` so the
    // generated IR stays portable across glibc (`stderr`) and macOS (`__stderrp`).
    let panic_format = pool.intern("Sapphire panic: %s\n");
    out.push_str("declare i32 @printf(ptr, ...)\n");
    out.push_str("declare i32 @dprintf(i32, ptr, ...)\n");
    out.push_str("declare i32 @strcmp(ptr, ptr)\n");
    out.push_str("declare void @exit(i32) noreturn\n");
    out.push_str("declare void @llvm.lifetime.start.p0(i64 immarg, ptr nocapture)\n");
    out.push_str("declare void @llvm.lifetime.end.p0(i64 immarg, ptr nocapture)\n\n");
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

fn emit_globals(program: &MirProgram, out: &mut String) -> Result<(), LlvmCodegenError> {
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
            Some(ConstValue::EnumVariant { def_id, variant }) => {
                resolve_enum_int_value(program, *def_id, variant)?.to_string()
            }
            Some(other) => {
                return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                    "global initializer {other:?} is not supported in Phase 1B"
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
