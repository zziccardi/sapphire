//! Core MIR program, function, lvalue, statement, and terminator definitions.

use serde::{Deserialize, Serialize};

use crate::types::{
    BlockId, ConstValue, FuncId, GlobalId, LocalId, MirType, MirTypeDef, TypeDefId, TypeId,
};

/// Current `SemVer` version of the Sapphire MIR schema.
pub const MIR_SCHEMA_VERSION: &str = "0.1.0";

/// Expected `SemVer` major version corresponding to `MIR_SCHEMA_VERSION`.
///
/// Kept as a typed constant so the verifier can reject incompatible major
/// versions without runtime string-parsing fallbacks.
pub const MIR_SCHEMA_MAJOR: u32 = 0;

/// Source file and line/column range for diagnostics, panics, and debug info.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct MirSpan {
    #[serde(default)]
    pub file: String,
    #[serde(default)]
    pub start_line: u32,
    #[serde(default)]
    pub start_column: u32,
    #[serde(default)]
    pub end_line: u32,
    #[serde(default)]
    pub end_column: u32,
}

impl MirSpan {
    /// Constructs an empty synthetic span in `const` contexts.
    #[must_use]
    pub const fn empty() -> Self {
        Self {
            file: String::new(),
            start_line: 0,
            start_column: 0,
            end_line: 0,
            end_column: 0,
        }
    }
}

/// Module-level `let` or `var` constant global.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MirGlobal {
    pub id: GlobalId,
    pub name: String,
    pub type_id: TypeId,
    pub mutable: bool,
    pub initializer: Option<ConstValue>,
    pub span: MirSpan,
}

/// Classification of a `MirFunction`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum FuncKind {
    /// Standard function or method (`func`).
    Normal,
    /// `@test` entry point (`test func`).
    Test,
    /// Stackless coroutine (`coro func`).
    Coroutine {
        yield_type: TypeId,
        state_def: Option<TypeDefId>,
    },
    /// User `__del__` destructor (`dtor func`).
    Destructor { owner: TypeDefId },
    /// Lifted closure body (`closure func`).
    Closure { env_def: TypeDefId },
    /// External C-ABI declaration (`extern "C" func`).
    ExternC { symbol: String },
}

/// Declaration of a local variable, parameter, or temporary slot.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LocalDecl {
    pub id: LocalId,
    pub name: Option<String>,
    /// Type of this local (`type` is a Rust keyword).
    pub type_id: TypeId,
    pub mutable: bool,
    pub is_borrowed_local: bool,
    pub needs_drop: bool,
    /// Source location where this local was declared.
    pub span: MirSpan,
}

impl LocalDecl {
    /// Constructs an anonymous mutable temporary or return slot (`_0`, `_1`, ...).
    #[must_use]
    pub const fn temp(id: LocalId, type_id: TypeId) -> Self {
        Self {
            id,
            name: None,
            type_id,
            mutable: true,
            is_borrowed_local: false,
            needs_drop: false,
            span: MirSpan::empty(),
        }
    }

    /// Constructs a named local variable or parameter with default drop/borrow flags.
    #[must_use]
    pub fn named(id: LocalId, name: impl Into<String>, type_id: TypeId, mutable: bool) -> Self {
        Self {
            id,
            name: Some(name.into()),
            type_id,
            mutable,
            is_borrowed_local: false,
            needs_drop: false,
            span: MirSpan::empty(),
        }
    }
}

/// One navigation step applied to a base local variable to reach a nested
/// sub-location in memory.
///
/// For example, `player.stats.hp` is represented as base local `player`
/// followed by two `Field` projections, and `arr[i]` appends an `Index`
/// projection.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum Projection {
    /// Dereference a `Borrow`, `Ref`, or `SharedRef`.
    Deref,
    /// Access a struct/proto field or `MultiReturn` slot by canonical index.
    Field { index: u32 },
    /// Index into an array using a local integer index.
    Index { local: LocalId },
    /// Access the inner payload of `Optional<T>` after verifying `Tag == 1`.
    UnwrapOptional,
    /// Access a concrete variant of a closed-world `TraitUnion`.
    TraitVariant { index: u32 },
}

/// Concrete memory location: base local or global plus zero or more projections.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Lvalue {
    pub local: LocalId,
    pub projections: Vec<Projection>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub global_id: Option<GlobalId>,
}

impl Lvalue {
    /// Constructs a plain local lvalue with no projections.
    #[must_use]
    pub const fn local(id: LocalId) -> Self {
        Self {
            local: id,
            projections: Vec::new(),
            global_id: None,
        }
    }

    /// Constructs a module-global lvalue with no projections.
    #[must_use]
    pub const fn global(id: GlobalId) -> Self {
        Self {
            local: 0,
            projections: Vec::new(),
            global_id: Some(id),
        }
    }

    /// Returns `Some(local_id)` when this lvalue refers to a local (not a module global).
    #[must_use]
    pub const fn as_local(&self) -> Option<LocalId> {
        if self.global_id.is_none() {
            Some(self.local)
        } else {
            None
        }
    }
}

/// Value input to an rvalue, call, switch, or yield.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum Operand {
    /// Bitwise copy of an implicitly copyable lvalue.
    Copy { lvalue: Lvalue },
    /// Ownership transfer out of an lvalue.
    Move { lvalue: Lvalue },
    /// Compile-time constant literal.
    Const { value: ConstValue, type_id: TypeId },
    /// Immutable reference (`borrow _p`).
    Borrow { lvalue: Lvalue },
    /// Exclusive mutable reference (`borrow var _p`).
    BorrowVar { lvalue: Lvalue },
}

/// Numeric and comparison binary operators in MIR.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum BinOp {
    Add,
    Sub,
    Mul,
    Div,
    Rem,
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
}

/// Unary operators in MIR.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum UnOp {
    Neg,
    Not,
}

/// Aggregate constructor kind for `Rvalue::Aggregate`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum AggregateKind {
    Struct {
        def_id: TypeDefId,
    },
    MultiReturn,
    Array {
        elem_type: TypeId,
    },
    FixedArray {
        elem_type: TypeId,
        length: i64,
    },
    Map {
        key_type: TypeId,
        value_type: TypeId,
    },
    Optional {
        inner_type: TypeId,
    },
}

/// Field override inside a `CloneProto` rvalue.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CloneOverride {
    pub field_index: u32,
    pub value: Operand,
}

/// Right-hand side of a `Statement::Assign`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum Rvalue {
    Use {
        operand: Operand,
    },
    BinaryOp {
        op: BinOp,
        lhs: Operand,
        rhs: Operand,
    },
    UnaryOp {
        op: UnOp,
        operand: Operand,
    },
    Cast {
        operand: Operand,
        target_type: TypeId,
    },
    Aggregate {
        aggregate_kind: AggregateKind,
        fields: Vec<Operand>,
    },
    /// Read runtime discriminant tag of `Optional<T>` or `TraitUnion`.
    Tag {
        lvalue: Lvalue,
    },
    CloneProto {
        proto: Operand,
        arena: Option<Lvalue>,
        overrides: Vec<CloneOverride>,
    },
    /// Explicit deep copy (`copy expr`).
    ExplicitCopy {
        lvalue: Lvalue,
    },
    MakeClosure {
        func_id: FuncId,
        env: Operand,
    },
    MakeTraitUnion {
        value: Operand,
        trait_def: TypeDefId,
        concrete_def: TypeDefId,
    },
    MakeDynamicTrait {
        value: Operand,
        trait_def: TypeDefId,
        concrete_def: TypeDefId,
    },
}

/// Straight-line statement inside a `BasicBlock`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum Statement {
    Assign {
        lvalue: Lvalue,
        rvalue: Rvalue,
        span: MirSpan,
    },
    /// Stack-slot scope start marker (`start _n;`, `llvm.lifetime.start`).
    StartLocal { local: LocalId },
    /// Stack-slot scope end marker (`end _n;`, `llvm.lifetime.end`).
    EndLocal { local: LocalId },
    /// Deterministic RAII or RC drop (`drop _p;` or `drop _p if _flag;`).
    Drop {
        lvalue: Lvalue,
        flag: Option<LocalId>,
        span: MirSpan,
    },
    /// Set synthesized boolean drop flag (`drop_flag _flag = true/false;`).
    SetDropFlag { flag: LocalId, active: bool },
    /// Register a `proto` allocation with an `Arena` for LIFO teardown.
    ArenaRegister {
        arena: Lvalue,
        value: Lvalue,
        destructor: Option<FuncId>,
    },
    /// In-place pass deletion placeholder (`noop;`), stripped before codegen.
    NoOp,
}

/// Target of a `Terminator::Call`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum Callee {
    Direct {
        func_id: FuncId,
    },
    Indirect {
        operand: Operand,
    },
    TraitMethod {
        trait_def: TypeDefId,
        method_index: u32,
    },
    Intrinsic {
        name: String,
    },
    ExternC {
        symbol: String,
    },
}

/// Single integer/boolean case in `Terminator::Switch`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SwitchTarget {
    pub value: i64,
    pub target: BlockId,
}

/// Control-flow terminator ending a `BasicBlock`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum Terminator {
    Goto {
        target: BlockId,
    },
    Switch {
        value: Operand,
        targets: Vec<SwitchTarget>,
        otherwise: BlockId,
    },
    Call {
        callee: Callee,
        args: Vec<Operand>,
        dest: Lvalue,
        next_block: BlockId,
        span: MirSpan,
    },
    Yield {
        value: Operand,
        resume: BlockId,
        span: MirSpan,
    },
    Return,
    Panic {
        message: String,
        span: MirSpan,
    },
    Unreachable,
}

/// Single basic block inside a `MirFunction` CFG.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BasicBlock {
    pub id: BlockId,
    pub statements: Vec<Statement>,
    pub terminator: Terminator,
}

/// Function, method, test, coroutine, destructor, closure, or extern decl.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MirFunction {
    pub id: FuncId,
    pub name: String,
    pub kind: FuncKind,
    pub params: Vec<LocalId>,
    pub return_type: TypeId,
    pub locals: Vec<LocalDecl>,
    pub blocks: Vec<BasicBlock>,
    pub span: MirSpan,
}

/// Complete self-contained MIR compilation unit.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MirProgram {
    pub schema_version: String,
    pub types: Vec<MirType>,
    pub type_defs: Vec<MirTypeDef>,
    pub globals: Vec<MirGlobal>,
    pub init_globals: Option<FuncId>,
    pub functions: Vec<MirFunction>,
    pub entry_point: Option<FuncId>,
}

impl Default for MirProgram {
    fn default() -> Self {
        Self {
            schema_version: MIR_SCHEMA_VERSION.to_string(),
            types: Vec::new(),
            type_defs: Vec::new(),
            globals: Vec::new(),
            init_globals: None,
            functions: Vec::new(),
            entry_point: None,
        }
    }
}

#[cfg(test)]
#[path = "ir_test.rs"]
mod tests;
