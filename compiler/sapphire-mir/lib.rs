//! Sapphire Mid-level Intermediate Representation (MIR).
//!
//! Defines the Sapphire-specific CFG intermediate representation specified in
//! `docs/mir_design.md`, together with SemVer-checked `.smir.json`
//! serialization, a canonical Sapphire-aligned textual printer, and a
//! structural verifier.

#![forbid(unsafe_code)]

pub mod ir;
pub mod printer;
pub mod types;
pub mod verifier;

pub use ir::{
    AggregateKind, BasicBlock, BinOp, Callee, CloneOverride, FuncKind, LocalDecl, Lvalue,
    MirFunction, MirGlobal, MirProgram, MirSpan, Operand, Projection, Rvalue, Statement,
    SwitchTarget, Terminator, UnOp, MIR_SCHEMA_MAJOR, MIR_SCHEMA_VERSION,
};
pub use printer::print_mir;
pub use types::{
    intrinsic_arity_range, is_known_intrinsic, BlockId, ConstValue, EnumVariantDef, FieldDef,
    FuncId, GlobalId, LocalId, MirType, MirTypeDef, ReceiverKind, TraitImplEntry, TraitMethodSig,
    TypeDefId, TypeDefKind, TypeId, KNOWN_INTRINSICS,
};
pub use verifier::{assert_valid_mir, verify_mir, MirVerificationError, VerifyOptions};
