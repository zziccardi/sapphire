//! LLVM 18 textual IR codegen backend (`sapphire-llvm`).
//!
//! Sits behind a minimal [`IrEmitter`] trait (ADR-3 in `docs/mir_design.md`)
//! so textual `.ll` emission is the zero-C++-dependency default while allowing
//! an optional `inkwell` adapter behind a future Cargo feature flag.
//!
//! New to LLVM 18 IR (SSA, `phi` nodes, `alloca`/`mem2reg`, opaque `ptr`,
//! `getelementptr`, parameter attributes)? See `compiler/README.md` for a
//! guided primer and worked Sapphire -> MIR -> `.ll` example.

#![forbid(unsafe_code)]

mod codegen;
pub mod emitter;
pub mod error;
pub mod layout;
mod test_harness;
mod type_desc;
mod type_desc_copy;

pub use emitter::{IrEmitter, TextLlvmEmitter};
pub use error::LlvmCodegenError;
pub use layout::{compute_type_layout, TypeLayout};

#[cfg(test)]
#[path = "lib_test.rs"]
mod tests;
