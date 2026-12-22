//! Structured error types for LLVM 18 IR lowering (`sapphire-llvm`).

use std::fmt;

/// Errors returned while lowering verified MIR into LLVM 18 IR.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LlvmCodegenError {
    /// Referenced a `TypeId`, `TypeDefId`, `FuncId`, `GlobalId`, or `LocalId`
    /// that does not exist in the MIR tables.
    InvalidMirRef(String),
    /// Encountered a MIR type, rvalue, statement, or terminator scheduled for a
    /// later compiler phase.
    UnsupportedConstruct(String),
}

impl fmt::Display for LlvmCodegenError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidMirRef(message) | Self::UnsupportedConstruct(message) => {
                formatter.write_str(message)
            }
        }
    }
}

impl std::error::Error for LlvmCodegenError {}
