//! LLVM 18 textual IR codegen backend (`sapphire-llvm`).
//!
//! Sits behind a minimal [`IrEmitter`] trait (ADR-3 in `docs/mir_design.md`)
//! so textual `.ll` emission is the zero-C++-dependency default while allowing
//! an optional `inkwell` adapter behind a future Cargo feature flag.

#![forbid(unsafe_code)]

mod codegen;
pub mod emitter;
mod test_harness;

pub use emitter::{IrEmitter, TextLlvmEmitter};

#[cfg(test)]
#[path = "lib_test.rs"]
mod tests;
