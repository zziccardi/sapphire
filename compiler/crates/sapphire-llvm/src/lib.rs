//! LLVM 18 textual IR codegen backend (`sapphire-llvm`).
//!
//! Sits behind a minimal `IrEmitter` trait (ADR-3 in `docs/mir_design.md`) so
//! textual `.ll` emission is the zero-C++-dependency default while allowing an
//! optional `inkwell` adapter behind a future Cargo feature flag.

#![forbid(unsafe_code)]

use std::fmt::Write;

use sapphire_mir::MirProgram;

/// Backend abstraction lowering a verified `MirProgram` into LLVM IR text.
pub trait IrEmitter {
    /// Emits an LLVM 18 module header and lowered definitions for `program`.
    fn emit_module(&self, program: &MirProgram, module_name: &str) -> Result<String, String>;
}

/// Phase 0 textual LLVM 18 IR emitter skeleton (full lowering begins in Phase 1B).
#[derive(Debug, Default)]
pub struct TextLlvmEmitter {
    pub target_triple: Option<String>,
}

impl IrEmitter for TextLlvmEmitter {
    fn emit_module(&self, program: &MirProgram, module_name: &str) -> Result<String, String> {
        let mut out = format!(
            "; ModuleID = \"{module_name}\"\n; sapphire_mir_version = \"{}\"\n",
            program.schema_version
        );
        if let Some(triple) = &self.target_triple {
            let _ = writeln!(out, "target triple = \"{triple}\"");
        }
        Ok(out)
    }
}

#[cfg(test)]
#[path = "lib_test.rs"]
mod tests;
