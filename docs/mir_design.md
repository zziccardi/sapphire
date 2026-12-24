# Sapphire MIR design specification

This document specifies the **Sapphire Mid-level Intermediate Representation
(MIR)** and the staged architecture for compiling Sapphire (`.sp`) programs to
native machine code via Rust and LLVM.

Sapphire MIR is a **Sapphire-specific**, explicitly typed control-flow-graph
(CFG) representation. It is inspired by the mid-level CFG design used in
compilers like `rustc`, but it is designed specifically around Sapphire's type
system, deterministic RAII, lexical `Arena`s, lazy Copy-on-Write (CoW) `proto`
delegation, closed-world traits, and stackless `Coroutine<T>` state machines.

## Pipeline architecture and staged migration

Sapphire's native compiler adopts a two-stage migration anchored on a stable,
SemVer-versioned MIR contract:

1. **Stage 1 (Python frontend + Rust native backend):** The existing Python
   parser and semantic analyzer ([compiler.md](compiler.md)) lower the
   typed AST and `SemanticContext` into a canonical `.smir.json` file. The Rust
   workspace under `compiler/` verifies the MIR, executes mid-level passes,
   emits LLVM 18 IR, and links against `libsapphire_runtime.a`. The `sapphire`
   CLI integrates this pipeline directly via `-t native`, `-t llvm`,
   `--release`, `sapphire dump-mir`, and `sapphire test -t native`.
2. **Stage 2 (Pure Rust compiler):** The frontend (`sapphire-parser`,
   `sapphire-semantics`, and `sapphire-frontend-mir`) is ported to Rust and
   produces the exact same `MirProgram` in memory with zero serialization.
   Differential tests verify identical diagnostics and canonical MIR dumps
   against the Python frontend (which may be kept indefinitely as a reference
   oracle or scripting toolchain, or eventually retired).

```mermaid
flowchart LR
    subgraph Stage1["Stage 1: Python Frontend + Rust Native Backend"]
        SP1[".sp Source"] --> PY_FE["Python Parser and Semantics"]
        PY_FE --> PY_MIR["Python AST -> MIR Lowerer"]
        PY_MIR --> JSON[".smir.json (SemVer)"]
        JSON --> PASSES["Rust MIR Verifier and Passes"]
        PASSES --> LLVM["Rust LLVM Backend (.ll)"]
        LLVM --> BIN["Native Binary + libsapphire_runtime.a"]
    end

    subgraph Stage2["Stage 2: Pure Rust Frontend"]
        SP2[".sp Source"] --> RS_FE["sapphire-parser + sapphire-semantics"]
        RS_FE --> RS_MIR["sapphire-frontend-mir"]
        RS_MIR -. "Same MirProgram (in-memory)" .-> PASSES
    end
```

## Why a Sapphire-specific MIR

Lowering Sapphire directly from the AST to LLVM IR forces one pass to juggle
high-level syntax sugar (`guard`, `?.`, `??`, `match`, f-strings, named
arguments), deterministic cleanup across arbitrary exit paths, coroutine
splitting, and low-level ABI/alignment mechanics simultaneously. Conversely,
reusing `rustc`'s internal MIR (`rustc_middle::mir`) is unsuitable because:

* **Sapphire has first-class constructs Rust lacks:** lexical `Arena`
  allocation and LIFO registration (`ArenaRegister`), `proto` parent-chain
  delegation with lazy CoW shadowing, closed-world `[Trait]` tagged unions, and
  stackless `Coroutine<T>` with `.reset()`.
* **Sapphire omits Rust complexities we do not need:** explicit lifetime
  regions, exception unwinding / cleanup pads (Sapphire has no throwable
  exceptions), `Pin`, anonymous tuples, fat-pointer slices, and `unsafe`
  raw-pointer provenance rules.
* **Stability and debuggability:** A compact, purpose-built MIR (~15 statement
  and terminator variants) can be printed deterministically (`sapphire
  dump-mir`), verified structurally in milliseconds, and differential-tested
  across frontends without coupling to nightly `rustc` internals.

## Mapping `SemanticContext` into MIR

Sapphire's semantic analyzer already resolves types, dispatch targets,
evaluation order, ownership transfers, scope-bound exclusivity, and escape
checks into `SemanticContext` and `lowering_planner.py`. AST-to-MIR lowering
consumes these side-tables directly rather than re-running semantic inference:

| `SemanticContext` side-table | MIR lowering responsibility |
| :--- | :--- |
| `node_types` | Assigns a concrete `TypeId` to every local, temporary, and operand |
| `call_resolutions` (`eval_order_slots`, `var_param_slots`, `auto_borrow_arg_indices`) | Emits explicit left-to-right evaluation temps, `BorrowVar` for `var` parameters, and `Borrow` for immutable reference parameters |
| `member_resolutions` | Resolves instance/static/ancestor-qualified calls, auto-deref, and built-in `String`/`Array`/`Map`/`Coroutine`/`Enum`/`SharedRef`/`WeakRef` intrinsics |
| `struct_init_plans` | Emits `Rvalue::Aggregate(Struct)` in canonical field order with omitted defaults materialized |
| `canonical_struct_fields` | Populates `MirProgram.type_defs` with flattened struct and `proto` field layouts |
| `closure_captures` (`read`, `mutated`, `captured_types`) | Synthesizes a concrete capture-environment struct and lifts the lambda body into a top-level `MirFunction` |
| `block_destructibles`, `implicit_moves`, `borrowed_decls` | Emits `StartLocal`/`EndLocal`, classifies `Operand::Move` vs. `Operand::Copy` vs. local borrows, and feeds `drop_elaboration` |
| `return_lowering_plans` | Evaluates return expressions into `_0` before jumping to RAII teardown blocks when `needs_pre_raii_temp` is set |
| `guard_lowering_plans` | Lowers `guard` and multi-clause `if let`/`if var` chains into explicit conditional basic blocks |
| `string_concats` | Lowers string `+` to `Intrinsic::StringConcat` so `BinOp::Add` remains strictly numeric |
| `coroutine_yields` | Marks functions as `FuncKind::Coroutine` and lowers `yield` into `Terminator::Yield` |
| `default_trait_members` | Includes inherited/default trait method implementations in `MirProgram.functions` and `MirProgram.type_defs` |

## Type system representation

Every concrete type from `sapphire/semantics/types.py` maps into a closed
`MirType` table indexed by `TypeId`. In the table below, the second column is
the **Rust `MirType` enum variant in `sapphire-mir`** (mirrored 1:1 by the
Python `sapphire/mir/schema.py` dataclasses and `.smir.json` tags).
Monomorphization completes **before** MIR emission: `GenericTypeParameter`,
`InferredType`, unresolved `NoneType`, and `ErrorType` are forbidden in valid
MIR and rejected by `mir_verify`.

| Sapphire source type | Rust `MirType` enum variant (mirrored in Python/JSON) | Native LLVM / runtime representation |
| :--- | :--- | :--- |
| `int` | `Int` | `i64` |
| `float` | `Float` | `double` |
| `bool` | `Bool` | `i1` (stored in memory as `i8`) |
| `void` / none return | `Void` | Zero-sized `{}` / `void` |
| `String` | `String` | Opaque pointer to RC UTF-8 `SpString` (`sapphire-runtime`) |
| `T?` (and nested `T??`) | `Optional(TypeId)` | Tagged struct `{ i8 is_present, T payload }` (composes genuinely for `T??`) |
| `T1, T2` (multi-return only) | `MultiReturn(Vec<TypeId>)` | Flat aggregate return struct (never stored as a general tuple; immediately destructured per [SPEC.md](SPEC.md)) |
| `(Args...) -> Ret` | `Function { params, ret }` | Fat value `{ ptr fn_ptr, ptr env_ptr }` (`env_ptr = null` for non-capturing functions) |
| `struct` (value) | `Struct(TypeDefId)` | Flat aligned LLVM struct (inline stack layout; RVO/`sret` for large returns) |
| `proto` (arena-scoped) | `Proto(TypeDefId)` | Opaque pointer to arena-allocated `SpProto` header + shadow table |
| `enum` (int or `String`) | `Enum(TypeDefId)` | `i64` (int enum) or `SpString` handle (string enum) |
| `[T]` (dynamic) | `Array(TypeId)` | Opaque pointer to RC CoW `SpArray` |
| `[T; N]` (fixed) | `FixedArray { elem, len }` | Inline LLVM array `[N x T]` |
| `[K: V]` | `Map { key, val }` | Opaque pointer to RC CoW `SpMap` |
| `Arena` | `Arena` | Opaque pointer to `SpArena` bump allocator + LIFO drop list |
| `Range` | `Range` | Flat struct `{ i64 start, i64 end, i64 step }` (typically scalarized in loops) |
| `Coroutine<T>` | `Coroutine { id, yield_type }` | Flat state-machine struct synthesized by `coroutine_transform` |
| `Ref<T>` | `Ref(TypeId)` | Unique heap pointer `ptr` (`SpRef`) |
| `SharedRef<T>` | `SharedRef(TypeId)` | Pointer to non-atomic control block `{ u32 strong, u32 weak, T payload }` |
| `WeakRef<T>` | `WeakRef(TypeId)` | Pointer to same control block (`weak` count) |
| `Trait` (heterogeneous) | `TraitUnion(TraitId)` | Closed-world tagged union synthesized by `trait_lowering` |
| `Dynamic<Trait>` *(reserved)* | `DynamicTrait(TraitId)` | 2-word fat pointer `{ ptr data, ptr vtable }` (native roadmap, see [SPEC.md](SPEC.md)) |
| `borrow T` / `borrow var T` (internal) | `Borrow { inner, mutable }` | Non-null LLVM `ptr` (`readonly`/`noalias` per scope-bound exclusivity) |

## Core MIR data model

All IDs (`TypeId`, `TypeDefId`, `TraitId`, `FuncId`, `GlobalId`, `LocalId`,
`BlockId`) are dense zero-based `u32` indices into their enclosing tables.

### Versioning (SemVer)

`MirProgram.schema_version` uses **Semantic Versioning** (`"MAJOR.MINOR.PATCH"`,
starting at `"0.1.0"` and printed as `mir_version 0.1.0;`):

* **MAJOR:** Breaking structural change to IR nodes or JSON wire schema; the
  verifier rejects mismatched major versions.
* **MINOR:** Backwards-compatible additive fields or variants (with documented
  defaults so older Stage 1 `.smir.json` artifacts still load cleanly).
* **PATCH:** Non-structural documentation or canonical printer refinements.

### Program and declarations

```rust
pub const MIR_SCHEMA_VERSION: &str = "0.1.0";

pub struct MirProgram {
    pub schema_version: String,          // SemVer, e.g. "0.1.0"
    pub types: Vec<MirType>,
    pub type_defs: Vec<MirTypeDef>,      // Struct, Proto, Enum, Trait
    pub globals: Vec<MirGlobal>,         // Module-level let/var constants
    pub init_globals: Option<FuncId>,    // Synthesized initializer for non-scalar constant globals
    pub functions: Vec<MirFunction>,     // Normal, Test, Coroutine, Destructor, Closure, ExternC
    pub entry_point: Option<FuncId>,     // main() when building an executable
}

pub struct MirTypeDef {
    pub id: TypeDefId,
    pub name: String,
    pub kind: TypeDefKind,
}

pub enum TypeDefKind {
    Struct {
        fields: Vec<FieldDef>,           // Canonical flattened order
        destructor: Option<FuncId>,      // User __del__() if defined
        copy_hook: Option<FuncId>,       // User __copy__() if defined
        has_diamond_dtor: bool,          // Guards diamond parent destruction
        parent_dtors: Vec<FuncId>,       // Ordered parent destructors
        traits: Vec<TraitImplEntry>,     // Trait methods implemented by this struct
    },
    Proto {
        fields: Vec<FieldDef>,
        parent: Option<TypeDefId>,
        destructor: Option<FuncId>,
        traits: Vec<TraitImplEntry>,
    },
    Enum {
        is_string_backed: bool,
        variants: Vec<(String, ConstValue)>,
    },
    Trait {
        is_arena_safe: bool,             // True for `@arena_safe trait` (allows proto implementors)
        methods: Vec<TraitMethodSig>,    // Encodes `func` / `var func` / `static func` receiver mode
        // Complete closed-world set of concrete types implementing this trait.
        // Needed by `trait_lowering` to size tagged unions, assign tags, and
        // emit direct Switch method/drop dispatch jump tables.
        implementors: Vec<TypeDefId>,
    },
}
```

Module-level `let`/`var` globals holding scalar or plain-struct compile-time
constants lower directly to static LLVM globals. Module-level constant arrays,
maps, or formatted strings (permitted by [SPEC.md](SPEC.md)) are initialized in
a deterministic, compiler-synthesized `init_globals` function invoked once
before `main()` or `@test` execution.

### Functions, locals, and lvalues

Every `MirFunction` uses a uniform local slot convention:

* **`_0`** is always the **return lvalue** (typed `Void` for `void` functions).
* **`_1 ..= _N`** are the function parameters (with `_1` = `self` for instance
  methods).
* **`_(N+1) ..`** are user locals, compiler temporaries, and drop flags added
  during `drop_elaboration`.

Rather than introducing Rust's `Place` terminology, Sapphire MIR uses
**`Lvalue`**—matching Sapphire's existing semantic analyzer (`get_lvalue_path`,
`temporary_frozen_lvalues`) and [SPEC.md](SPEC.md). An `Lvalue` identifies a
concrete memory location (a local variable plus zero or more projections such
as field access, indexing, pointer dereference, or tagged-union payload access)
that can be assigned to, dropped, moved from, or borrowed.

```rust
pub struct MirFunction {
    pub id: FuncId,
    pub name: String,
    pub kind: FuncKind,
    pub params: Vec<LocalId>,
    pub return_type: TypeId,
    pub locals: Vec<LocalDecl>,
    pub blocks: Vec<BasicBlock>,         // bb0 is always the entry block
    pub span: SourceSpan,                // Source file + start/end line and column range
}

pub enum FuncKind {
    Normal,
    Test,                                // @test entry for `sapphire test -t native`
    Coroutine { yield_type: TypeId, state_def: Option<TypeDefId> },
    Destructor { owner: TypeDefId },
    Closure { env_def: TypeDefId },
    ExternC { symbol: String },
}

pub struct LocalDecl {
    pub id: LocalId,
    pub name: Option<String>,            // None for compiler temps
    pub type_id: TypeId,                 // Type of this local (`type` is a Rust keyword)
    pub mutable: bool,
    pub is_borrowed_local: bool,         // Zero-copy scoped local borrow (no drop)
    pub needs_drop: bool,                // True for RAII structs, Arena, Ref, SharedRef, RC collections
    // Source file + start/end line and column where this local was declared;
    // used for diagnostics, runtime panic messages, and debug info.
    pub span: SourceSpan,
}

pub struct Lvalue {
    pub local: LocalId,
    pub projections: Vec<Projection>,
    pub global_id: Option<GlobalId>,     // When Some(gid), bases lvalue on @global instead of _local
}

/// One navigation step applied to a base local variable to reach a nested
/// sub-location in memory. For example, `player.stats.hp` is represented as
/// base local `player` followed by two `Field` projections, and `arr[i]`
/// appends an `Index` projection.
pub enum Projection {
    Deref,                               // Dereference Borrow / BorrowVar / Ref / SharedRef
    Field(u32),                          // Struct/proto field or MultiReturn slot by canonical index
    Index(LocalId),                      // Indexing into [T] or [T; N]
    UnwrapOptional,                      // Access inner payload of Optional<T> (after checking Tag == 1)
    TraitVariant(u32),                   // Access concrete variant of closed-world TraitUnion
}
```

### Operands, rvalues, statements, and terminators

Short-circuiting boolean operators (`&&`, `||`) and optional chaining (`?.`,
`??`) are lowered directly to basic-block control flow during AST-to-MIR
lowering. Explicit `as` casts that widen `T as T?` or `Struct as Trait` lower
directly to `Rvalue::Aggregate(Optional)` or `Rvalue::MakeTraitUnion`, leaving
`Rvalue::Cast` strictly for primitive/enum conversions.

Key design details aligned with [SPEC.md](SPEC.md):

* **Why `Rvalue::Tag` exists (and why there is no `Rvalue::Len`):**
  `Rvalue::Tag(Lvalue)` reads the runtime discriminant integer of a tagged
  union so `Terminator::Switch` can branch on it. It is required for two
  Sapphire types: (1) `Optional<T>` (`0` = `none`, `1` = value present, used by
  `if let`, `guard let`, `?.`, and `??`), and (2) closed-world `TraitUnion`
  (`0`, `1`, ... per implementor, used by `trait_lowering` jump tables). By
  contrast, Sapphire has no dynamically-sized fat-pointer slices, so MIR does
  **not** need a `Len` rvalue: `[T; N]` length is a compile-time `int`
  constant, and `[T]`/`String` lengths use `@intrinsic(Array.size)` /
  `@intrinsic(String.size)`.
* **What `StartLocal`, `EndLocal`, and `NoOp` do:**
  * `StartLocal(LocalId)` (`start _n;`) and `EndLocal(LocalId)` (`end _n;`) are
    **not booleans**—they are zero-cost **stack-slot scope-lifetime markers**
    (statements). They serve two purposes: (1) `end _n;` marks the exact
    lexical scope boundary where `drop_elaboration` must insert LIFO `Drop`
    statements, and (2) during LLVM codegen they map directly to LLVM's
    `llvm.lifetime.start` and `llvm.lifetime.end` intrinsics so LLVM can safely
    reuse stack memory across non-overlapping scopes and loops.
  * `NoOp` (`noop;`) is a no-operation placeholder statement that emits zero
    LLVM instructions. In-place MIR passes (`drop_elaboration`,
    `coroutine_transform`) replace deleted statements with `NoOp` so remaining
    statement indices stay stable in `O(1)` during a pass; `mir_simplify`
    strips all `NoOp`s cleanly before LLVM codegen.
* **No per-`yield` drop edge on `Terminator::Yield`:** Unlike Rust generators,
  [SPEC.md](SPEC.md) statically prohibits holding move-only RAII types live
  across a `yield` suspension point. Consequently, `Terminator::Yield` only
  needs a single `resume` target (`yield move _val -> bb2;`); dropping or
  resetting a suspended coroutine simply drops any active RC fields stored in
  its synthesized state-machine struct.
* **Normative runtime checks in LLVM lowering:** To match [SPEC.md](SPEC.md)
  normative guarantees and avoid LLVM undefined behavior:
  * Integer `/` and `%` emit a zero-divisor check (`Terminator::Panic`) and
    guard `i64::MIN / -1` before `sdiv`/`srem` (truncating toward zero).
  * Floating-point `as int` checks that the operand is finite and in `i64`
    range before emitting LLVM's `fptosi` ("floating-point to signed integer")
    instruction—which produces undefined behavior (`poison`) in LLVM on `NaN`,
    `+inf`, `-inf`, or out-of-range values—panicking cleanly instead.
  * Matches on `String` (or `String`-backed `enum`) subjects lower to chained
    `@intrinsic(String.eq)` calls plus boolean `Switch` blocks; matches on
    `int`, `bool`, or `int`-backed `enum` subjects lower directly to a single
    `Terminator::Switch` (Sapphire enums are `int`-backed or `String`-backed
    only).

```rust
pub enum Operand {
    Copy(Lvalue),                        // Bitwise copy (primitives, enums, borrows)
    Move(Lvalue),                        // Ownership transfer (invalidates source for drop_elaboration)
    Const(ConstValue, TypeId),           // Int, Float, Bool, String, Void, None, FuncItem
    Borrow(Lvalue),                      // Immutable reference (borrow T)
    BorrowVar(Lvalue),                   // Exclusive mutable reference (borrow var T)
}

pub enum BinOp {
    Add, Sub, Mul, Div, Rem,             // Numeric only (String `+` lowers to Intrinsic::StringConcat)
    Eq, Ne, Lt, Le, Gt, Ge,
}

pub enum UnOp {
    Neg,                                 // Numeric negation
    Not,                                 // Logical negation on Bool
}

pub enum Rvalue {
    Use(Operand),
    BinaryOp { op: BinOp, lhs: Operand, rhs: Operand },
    UnaryOp { op: UnOp, operand: Operand },
    Cast { operand: Operand, target_type: TypeId },
    Aggregate { kind: AggregateKind, fields: Vec<Operand> },
    Tag(Lvalue),                         // Read runtime tag of Optional<T> or closed-world TraitUnion
    CloneProto {
        proto: Operand,
        arena: Option<Lvalue>,           // None defaults to `proto`'s owning arena per SPEC.md
        overrides: Vec<(u32, Operand)>,
    },
    ExplicitCopy(Lvalue),                // Explicit `copy expr` (invokes __copy__ / CoW / deep Ref copy)
    MakeClosure { func: FuncId, env: Operand },
    MakeTraitUnion { value: Operand, trait_id: TraitId, concrete_def: TypeDefId },
    MakeDynamicTrait { value: Operand, trait_id: TraitId, concrete_def: TypeDefId },
}

pub enum Statement {
    Assign { lvalue: Lvalue, rvalue: Rvalue, span: SourceSpan },
    StartLocal(LocalId),                 // Stack slot enters lexical scope (llvm.lifetime.start)
    EndLocal(LocalId),                   // Stack slot leaves lexical scope (llvm.lifetime.end)
    Drop { lvalue: Lvalue, flag: Option<LocalId>, span: SourceSpan },
    SetDropFlag { flag: LocalId, active: bool },
    ArenaRegister { arena: Lvalue, value: Lvalue, dtor: Option<FuncId> },
    NoOp,                                // In-place pass deletion placeholder (stripped by mir_simplify)
}

pub enum Terminator {
    Goto(BlockId),
    Switch { value: Operand, targets: Vec<(i64, BlockId)>, otherwise: BlockId },
    Call { callee: Callee, args: Vec<Operand>, dest: Lvalue, next: BlockId, span: SourceSpan },
    Yield { value: Operand, resume: BlockId, span: SourceSpan },
    Return,
    Panic { message: String, span: SourceSpan },
    Unreachable,
}

pub enum Callee {
    Direct(FuncId),                      // Static function, method, or monomorphized generic
    Indirect(Operand),                   // Function value / closure call
    TraitMethod { trait_id: TraitId, method_idx: u32 },
    Intrinsic(Intrinsic),                // Built-in String/Array/Map/Enum/Ref/Arena/std.* op
    ExternC { symbol: String },          // Native C-ABI extern call
}
```

Built-in `Intrinsic` groups map one-to-one with
`sapphire/code_gen/intrinsics.py`, `collection_intrinsics.py`, and
`sapphire/lib/std/` (using `Init` rather than `New` to match Sapphire's
`__init__` convention):

* **Global:** `Assert`, `FormatValue`, `StringConcat`, `Print`
* **String:** `Eq`, `Size`, `Empty`, `Contains`, `Find`, `Slice`, `Split`,
  `Strip`, `Upper`, `Lower`, `ToInt`, `ToFloat`, `ToBool`, `From`
* **Array:** `Init`, `FromFixed`, `Size`, `Empty`, `Push`, `Pop`, `Get`, `Set`,
  `Insert`, `Remove`, `Clear`, `Contains`, `First`, `Last`, `Swap`, `Slice`,
  `Reverse`, `Sort`, `Join`, `Map`, `Filter`, `Reduce`
* **Map:** `Init`, `Size`, `Empty`, `Get`, `GetOrInsert`, `Insert`, `Remove`,
  `Clear`, `Contains`, `Keys`, `Values`
* **Memory / smart refs / arena / proto:** `ArenaInit`, `ArenaReset`,
  `RefInit`, `SharedRefInit`, `SharedRefShare`, `SharedRefDowngrade`,
  `WeakRefUpgrade`, `ProtoAlloc`, `ProtoGetField`, `ProtoSetField`,
  `ProtoGetParent` (for `p.__proto__`)
* **Standard library:** `StdMath(*)`, `StdFs(*)`, `StdOs(*)`, `StdTime(*)`,
  `StdUtf8(*)`, `StdTesting(*)`

## Canonical textual format

Sapphire MIR defines a standardized, **output-only** canonical textual format
emitted by `sapphire dump-mir` and the Rust `sapphire-mir` printer. It is not
parsed back into the compiler (Stage 1 exchanges `.smir.json`; Stage 2 passes
`MirProgram` in memory), so there is no textual parser to maintain. Its purpose
is threefold:

* **Readable differential testing:** Comparing compact, deterministic CFG dumps
  across the Python and Rust frontends is far clearer than diffing verbose JSON
  files.
* **Golden unit tests for MIR passes:** Pass tests (`drop_elaboration`,
  `trait_lowering`, `coroutine_transform`) can assert against concise,
  human-readable snapshots.
* **Pass debugging:** Developers and agents can inspect `sapphire dump-mir`
  before and after any pass without reading raw LLVM IR.

### Design conventions

To stay immediately legible to Sapphire developers, the printer mirrors
Sapphire's own syntax rather than Rust's:

* Functions use `func name(_1: T): Ret` (and `: T1, T2` for multi-return), with
  uniform prefix modifiers for special function kinds (`test func`, `coro func`,
  `dtor func`, `closure func`, `extern "C" func`).
* Locals use `let` (immutable) and `var` (mutable), never `let mut`, with
  `String` and `void` matching Sapphire's type names.
* Qualified names use `.` (`Resource.open`, `WeaponType.SWORD`), never `::`.
* Trait signatures follow Sapphire's implicit-`self` syntax (`func`, `var func`,
  `static func`) with no Rust `Self` keyword.
* Modifiers precede mutability consistently: `global let` / `global var` and
  `borrow` / `borrow var`.
* Multi-way switches use Sapphire's `match` punctuation—curly braces `{ ... }`,
  `->` arm arrows, and `...` for the fallback arm
  (`switch copy _1 { true -> bb3, ... -> bb2 };`).
* Constants print as plain Sapphire literals (`42`, `3.14`, `true`, `"hi"`,
  `none`), while all lifetime and ownership actions use concise, consistent
  verbs (`copy`, `move`, `borrow`, `borrow var`, `start`, `end`, `drop`).

### Complete MIR text syntax reference

Every element of `MirProgram` has one canonical printed form:

#### Top-level items

Type-level metadata attributes (`dtor`, `copy`, `diamond_dtor`, `arena_safe`,
`impls`) appear consistently inside `[...]` immediately before the `{ ... }`
body:

```text
mir_version 0.1.0;

struct Stats { hp: int, atk: int };
struct File [dtor: File.__del__, copy: File.__copy__] { fd: int };
struct Diamond [dtor: Diamond.__del__, diamond_dtor] { x: int };

proto Goblin: UnitArchetype { name: String, stats: Stats };

enum WeaponType: int { SWORD = 0, AXE = 1 };
enum Color: String { RED = "red", BLUE = "blue" };

// [impls: ...] lists every concrete implementor in the closed-world program so
// `trait_lowering` can compute union sizes, assign tags, and emit jump tables.
trait Combatant [arena_safe, impls: Hero, Goblin] {
  func get_hp(): int;
  var func take_damage(int): void;
}

global let TILE_SIZE: int = 32;
global var frame_count: int = 0;

test func test_add(): int { ... }
func add(_1: int, _2: int): int { ... }
func divmod(_1: int, _2: int): int, int { ... }
coro func ticker(_1: int): Coroutine<int> { ... }
dtor func File.__del__(_1: borrow var File): void { ... }
closure func __closure_0(_1: borrow __Env_0, _2: int): int { ... }
extern "C" func c_sin(_1: float): float;
```

#### Types and locals

* **Types:** `int`, `float`, `bool`, `void`, `String`, `T?`, `T1, T2`
  (multi-return only), `(T1, T2) -> R`, `StructName`, `ProtoName`, `EnumName`,
  `[T]`, `[T; N]`, `[K: V]`, `Arena`, `Range`, `Coroutine<T>`, `Ref<T>`,
  `SharedRef<T>`, `WeakRef<T>`, `Trait`, `Dynamic<Trait>`, `borrow T`,
  `borrow var T`.
* **Locals:** `let _n: T;` (immutable) or `var _n: T;` (mutable), with optional
  canonical inline metadata tags `// borrowed` (`is_borrowed_local`) and
  `// needs_drop`.

#### Lvalues, operands, and rvalues

| IR construct | Canonical MIR text |
| :--- | :--- |
| Lvalue: local / global / deref / field / multi-return slot / index / optional unwrap / trait variant | `_n`, `@name`, `*_p`, `_p.field`, `_p.0`, `_p[_i]`, `(_p as value)`, `(_p as Hero)` |
| Operand: literal | `42`, `3.14`, `true`, `false`, `"hi"`, `none`, `void`, `WeaponType.SWORD` |
| Operand: copy / move / borrow / mutable borrow | `copy _p`, `move _p`, `borrow _p`, `borrow var _p` |
| `BinaryOp` (numeric and comparison) | `copy _1 + copy _2`, `-`, `*`, `/`, `%`, `==`, `!=`, `<`, `<=`, `>`, `>=` |
| `UnaryOp` | `-copy _1`, `!copy _1` |
| `Cast` (primitive and enum conversions) | `copy _1 as float` |
| `Aggregate` (struct, multi-return, array, fixed array, map, optional) | `Stats { hp = copy _1, atk = copy _2 }`, `return_pack(copy _1, copy _2)`, `[copy _1, copy _2]`, `[copy _1, copy _2; 2]`, `{ copy _k: copy _v }`, `optional(move _1)` |
| `Tag` (optional or closed-world trait discriminant) | `tag(_p)` |
| `CloneProto` (same arena or explicit `in _arena`) | `clone borrow _base { stats = move _2 }`, `clone borrow _base in _arena { stats = move _2 }` |
| `ExplicitCopy` (`copy expr`) | `explicit_copy _p` |
| `MakeClosure` | `closure __closure_0(move _env)` |
| `MakeTraitUnion` / `MakeDynamicTrait` | `trait_union(move _1 as Combatant)`, `dynamic_trait(move _1 as Dynamic<Combatant>)` |

#### Statements and terminators

| IR construct | Canonical MIR text |
| :--- | :--- |
| `Assign` | `_p = <rvalue>;` |
| `StartLocal` / `EndLocal` (stack-slot scope bounds) | `start _n;` / `end _n;` |
| `Drop` (unconditional / drop-flag guarded) | `drop _p;` / `drop _p if _flag;` |
| `SetDropFlag` | `drop_flag _flag = true;` / `drop_flag _flag = false;` |
| `ArenaRegister` | `arena_register _arena, _val;` / `arena_register _arena, _val, dtor Foo.__del__;` |
| `NoOp` (pass deletion placeholder; removed before codegen) | `noop;` |
| `Goto` | `goto bb1;` |
| `Switch` | `switch copy _1 { true -> bb3, ... -> bb2 };` or `switch copy _tag { 0 -> bb1, 1 -> bb2, ... -> bb3 };` |
| `Call` (direct, indirect, trait, intrinsic, extern C) | `_d = call Foo.bar(borrow _1) -> bb1;`, `_d = call (*_fn)(copy _1) -> bb1;`, `_d = call Combatant.get_hp(borrow _1) -> bb1;`, `_d = call @intrinsic(String.slice)(borrow _s, copy _i, none) -> bb1;`, `_d = call @extern("c_sin")(copy _x) -> bb1;` |
| `Yield` | `yield move _val -> bb2;` or `yield void -> bb2;` |
| `Return` / `Panic` / `Unreachable` | `return;`, `panic "index out of bounds";`, `unreachable;` |

### Mapping every Sapphire construct to MIR text

The table below defines how every Sapphire language feature lowers into the
canonical MIR text format:

| Sapphire construct | Lowered MIR text pattern |
| :--- | :--- |
| `let x = 1; var y = 2;` | `let _1: int; var _2: int;` with `start _1; _1 = 1; start _2; _2 = 2;` |
| Scoped local borrow `let b = s;` / `var b = s;` | `let _b: borrow S; // borrowed` with `_b = borrow _s;` (or `borrow var _s`) |
| `struct` literal `Stats { hp = 20 }` | `_1 = Stats { hp = 20, atk = 0 };` (canonical field order, defaults filled) |
| `struct` constructor `Weapon(dmg = 10)` | `_1 = call Weapon.__init__(10) -> bb1;` |
| `struct Child: Parent` and `Parent.update(self, dt)` | Flattened `Child` fields; static `_t = call Parent.update(borrow var _1, copy _2) -> bb1;` |
| `static let` / `static func` | `global let Struct.CONST: T = ...;` / `call Struct.create(...) -> bb1;` |
| `proto` alloc `Unit { name = "G" } in arena` | `_p = call @intrinsic(ProtoAlloc)(borrow var _arena, "G") -> bb1;` + `arena_register _arena, _p;` |
| `clone base { self.hp = 30; }` and `p.__proto__` | `_c = clone borrow _base { hp = 30 };` (or `in _arena`); `_par = call @intrinsic(ProtoGetParent)(borrow _p) -> bb1;` |
| `enum` literal and cast `Dir.NORTH as int` | `_1 = Dir.NORTH; _2 = copy _1 as int;` |
| `trait` call (monomorphized vs. heterogeneous `[Trait]`) | Direct `call Hero.draw(borrow _h)` or `call Combatant.draw(borrow _obj)` (lowered by `trait_lowering` to `switch tag(_obj) { 0 -> bb1, ... -> bbN };`) |
| `if cond { ... } else { ... }` | `switch copy _cond { true -> bb_then, ... -> bb_else };` |
| `if let x ?= opt { ... }` / `if var x ?= m.get(k) { ... }` | `_tag = tag(_opt); switch copy _tag { 1 -> bb_present, ... -> bb_none };` binding `_x = copy (_opt as value)` (or `borrow var` via `Map.get`) |
| `guard let x ?= opt; x > 0 else { return; }` | Chained `switch` blocks branching to `bb_else` (with LIFO `drop`/`end` + `return`) or falling through to `bb_ok` |
| `while cond { ... }` / `break` / `continue` | `bb_head` (`switch`), `bb_body`, `goto bb_head;` (`continue`), `goto bb_exit;` (`break`) |
| `for i in range(0, n)` / `for x in arr` | Lowered to explicit index/iterator counter `var _i: int;`, `bb_head` bounds `switch`, `bb_body`, increment, `goto bb_head;` |
| `match x { A, B -> 1, ... -> 2 }` (expr or stmt) | `switch copy _x { 0 -> bb1, 1 -> bb1, ... -> bb2 };` (or chained `String.eq` for `String` subjects), writing arm values (`yield expr;`) to `_res` |
| Short-circuit `a && b` / `a || b` and `cond ? t : f` | CFG `switch copy _a { true -> bb_rhs, ... -> bb_false };` merging into `_res` (never an eager `BinOp`) |
| Optional chaining `a?.b()?.c` and `x ?? fallback` | `switch tag(_a) { 1 -> bb_step, ... -> bb_none };` short-circuiting to `none` or evaluating `bb_fallback` |
| String `+` and f-strings `f"hp={hp}"` | `_s1 = call @intrinsic(FormatValue)(copy _hp) -> bb1; _s2 = call @intrinsic(StringConcat)("hp=", move _s1) -> bb2;` |
| `[a, b]`, `[a, b; 2]`, `{ k: v }`, `arr[i]` | `Aggregate` literals; `arr[i]` emits bounds check (`switch ... { true -> bb_ok, ... -> bb_oob }` with `panic "index out of bounds";`) or `@intrinsic(Array.get)` |
| Named / defaulted args and multi-return `let a, b = f(...)` | Left-to-right eval temps, defaults materialized, `_tmp = call f(...) -> bb1; _a = move _tmp.0; _b = move _tmp.1;` |
| `var` parameter (`func do_damage(a: Unit, var b: Unit)`) | Call `do_damage(p1, e1)` lowers to `_r = call do_damage(borrow _p1, borrow var _e1) -> bb1;` |
| `move x` and `copy expr` (`__copy__`) | `move _x` operand; `_dup = explicit_copy _expr;` (or `call T.__copy__(borrow _expr)`) |
| RAII `__del__()` and live `var` reassignment | `drop_elaboration` inserts `drop _x;` / `drop _x if _flag;` in LIFO order and before overwriting live `var` lvalues |
| `Ref(v)`, `SharedRef(v)`, `.share()`, `.downgrade()`, `.upgrade()` | `@intrinsic(RefInit)`, `@intrinsic(SharedRefInit)`, `@intrinsic(SharedRefShare)`, `@intrinsic(SharedRefDowngrade)`, `@intrinsic(WeakRefUpgrade)` |
| Closures `x -> x + k` | Synthesizes `struct __Env_0 { k: int }`, `closure func __closure_0(...)`, and `_f = closure __closure_0(move _env);` |
| `Coroutine<T>` (`yield`, `.step()`, `.is_done()`, `.reset()`) | Raw MIR `coro func` with `yield move _v -> bb2;`; `coroutine_transform` rewrites into state struct + `__coro_step` / `__coro_reset` |
| `@extern`, `@export`, `@test`, and `std.*` | `extern "C" func ...;`, `test func ...`, `@intrinsic(StdMath.sqrt)` / `@intrinsic(StdFs.read_file)` etc. |

## Worked example: Sapphire to MIR

Consider a Sapphire function combining an RAII resource, a `guard` clause, and
a conditional move into a sink:

```sapphire
func process(flag: bool, send: bool): int {
  var res = Resource.open("log.txt");
  guard flag else {
    return -1;
  }
  if send {
    consume(move res);
  }
  return 0;
}
```

### Raw MIR (output of AST-to-MIR lowering)

Before `drop_elaboration`, the CFG makes control flow, `start` / `end`
stack-slot scope bounds (`StartLocal` / `EndLocal`), and `move` transfers
explicit, while leaving drop placement to the dedicated Rust pass:

```text
func process(_1: bool, _2: bool): int {
  var _0: int;
  var _3: Resource;             // res (needs_drop)
  let _4: String;               // temp "log.txt"
  let _5: void;                 // consume() result

  bb0: {
    start _3;
    start _4;
    _4 = "log.txt";
    _3 = call Resource.open(borrow _4) -> bb1;
  }

  bb1: {
    end _4;
    switch copy _1 { true -> bb3, ... -> bb2 };
  }

  bb2: {                        // guard else branch
    _0 = -1;
    end _3;
    return;
  }

  bb3: {                        // after guard
    switch copy _2 { true -> bb4, ... -> bb5 };
  }

  bb4: {                        // if send { consume(move res); }
    start _5;
    _5 = call consume(move _3) -> bb5;
  }

  bb5: {                        // merge and return 0
    _0 = 0;
    end _3;
    return;
  }
}
```

### Post-`drop_elaboration` MIR

`drop_elaboration` discovers that `_3` is definitely live on `bb2` (no drop
flag needed) and conditionally moved on `bb4` (synthesizes `bool` drop flag
`_6`):

```text
func process(_1: bool, _2: bool): int {
  var _0: int;
  var _3: Resource;
  let _4: String;
  let _5: void;
  var _6: bool;                 // synthesized drop flag for _3

  bb0: {
    start _3;
    drop_flag _6 = false;
    start _4;
    _4 = "log.txt";
    _3 = call Resource.open(borrow _4) -> bb1;
  }

  bb1: {
    drop_flag _6 = true;        // _3 is now initialized
    drop _4;                    // release String ref
    end _4;
    switch copy _1 { true -> bb3, ... -> bb2 };
  }

  bb2: {                        // definitely live: unconditional drop
    _0 = -1;
    drop _3;
    end _3;
    return;
  }

  bb3: {
    switch copy _2 { true -> bb4, ... -> bb5 };
  }

  bb4: {
    drop_flag _6 = false;       // moved out before calling consume()
    start _5;
    _5 = call consume(move _3) -> bb5;
  }

  bb5: {                        // conditionally live: guarded by flag _6
    _0 = 0;
    drop _3 if _6;
    end _3;
    return;
  }
}
```

## MIR verification and pass pipeline

Every `MirProgram` passes through a fixed, deterministic sequence of passes in
`compiler/sapphire-mir-passes/`:

```mermaid
flowchart TD
    IN["MirProgram (from JSON or Rust frontend)"] --> V1["1. mir_verify (pre-passes)"]
    V1 --> DE["2. drop_elaboration"]
    DE --> TR["3. trait_lowering"]
    TR --> CO["4. coroutine_transform"]
    CO --> OPT["5. mir_simplify"]
    OPT --> V2["6. mir_verify (post-passes)"]
    V2 --> CG["sapphire-llvm (LLVM 18 IR)"]
```

### `mir_verify` structural invariants

Executed immediately after deserialization/lowering and again after all MIR
passes:

* `schema_version` has a compatible SemVer major version.
* Every `TypeId`, `TypeDefId`, `FuncId`, `LocalId`, and `BlockId` is in bounds.
* No unresolved `GenericTypeParameter`, `InferredType`, or `ErrorType` exists.
* `MirType::MultiReturn` appears **only** as a function return type (`_0`) or
  an immediate `Call` destination temporary (never stored in structs, arrays,
  maps, or user locals).
* `Projection::UnwrapOptional` targets only `MirType::Optional`;
  `Projection::TraitVariant(i)` targets only `MirType::TraitUnion` with `i` in
  bounds of `Trait.implementors`.
* `@arena_safe` traits are never boxed in `Ref<T>`/`SharedRef<T>`, and `proto`
  types only appear in `implementors` of `@arena_safe` traits.
* Every reachable `BasicBlock` ends with a valid `Terminator`.
* Return lvalue `_0` is definitely assigned on every path reaching `Return`
  (except when `return_type` is `Void`).
* Operand types match statement/rvalue/callee parameter types.
* Post-`trait_lowering`: no unresolved `MirType::TraitUnion` or
  `Callee::TraitMethod` remains.
* Post-`coroutine_transform`: no `Terminator::Yield` remains.

### `drop_elaboration`

* Runs forward dataflow analysis over the CFG to classify each `needs_drop`
  local at every program point as `Uninitialized`, `Initialized`, or `Maybe`.
* Inserts LIFO `Statement::Drop` in reverse declaration order at `EndLocal`
  boundaries (block exit, early `return`, `break`, and `continue`).
* Emits stack drop flags **only** when a local's drop state is `Maybe`
  (conditional move or loop re-initialization).
* Inserts pre-overwrite `Drop` before reassigning a live `var` local or `var`
  parameter.
* Emits diamond-inheritance destructor guards only for `has_diamond_dtor`
  structs, matching the Python and Lua backends.
* Drops struct fields in reverse declaration order immediately after calling
  the struct's user `__del__()` hook.

### `trait_lowering`

* Direct trait-typed function parameters are monomorphized before or during
  lowering (zero runtime dispatch overhead).
* Heterogeneous trait storage (`[Trait]`, `[K: Trait]`, `Trait?`, struct fields
  of trait type) lowers to a closed-world tagged union
  `{ u16 tag, [max_size x u8] payload }` using the `Trait.implementors` list
  recorded on each `MirTypeDef`.
* `Callee::TraitMethod` on a tagged union lowers to a `Switch` jump table
  dispatching directly to each concrete method (and similarly for tagged-union
  `Drop` dispatch when mixing move-only, arena-owning, and plain structs).
* `Dynamic<Trait>` (reserved for future open-boundary plugins) lowers to a
  2-word fat pointer `{ ptr data, ptr vtable }` pointing to an immutable static
  vtable.

### `coroutine_transform`

* Operates on `FuncKind::Coroutine` functions containing `Terminator::Yield`
  and `@intrinsic(Coroutine.{step,is_done,reset})` calls.
* Computes exact backward liveness across every `Yield` point (Sapphire's
  semantic analyzer already guarantees no move-only RAII resource is live
  across a `yield`).
* Synthesizes a flat state-machine struct `__CoroState_<name>` holding
  `__state: int`, saved parameters (for `.reset()`), direct scalar fields,
  and `Optional<T>` slots for cross-yield RC/aggregate locals. Dropping or
  resetting a suspended coroutine drops any active optional slots cleanly.
* Groups all coroutine producers sharing a `yield_type` `Y` into a closed
  tagged union struct `__CoroUnion_<Y> { __kind: int, __c0: __CoroState_0?, ... }`
  so variables and fields of nominal type `Coroutine<Y>` remain stack-allocated
  with zero heap allocation and automatic active-variant RAII teardown.
* Rewrites each `FuncKind::Coroutine` in place into its constructor returning
  `__CoroUnion_<Y>`, synthesizes `__coro_step_<name>`, `__coro_is_done_<name>`,
  and `__coro_reset_<name>`, and lowers `@intrinsic(Coroutine.*)` calls into
  closed-world `Switch` dispatch on `__kind`.

### `mir_simplify`

* Prunes unreachable basic blocks left behind by constant switches or early
  returns, collapses trivial `Goto`-only chains, and removes all `NoOp`
  placeholder statements left by earlier in-place passes before LLVM emission.

## Native runtime ABI (`sapphire-runtime`)

Compiled as a Rust `staticlib` (`libsapphire_runtime.a`) exposing a small,
versioned `extern "C"` ABI linked into every native Sapphire binary:

* **Memory safety and verification:** Core runtime data structures (`SpString`,
  `SpArray`, `SpMap`, `SpArena`, `SpProto`, `SpSharedRef`/`SpWeakRef`) are
  unit-tested under **`cargo miri test -p sapphire-runtime`** to catch aliasing
  or undefined-behavior bugs directly, and all compiled E2E binaries are tested
  under AddressSanitizer and UndefinedBehaviorSanitizer.
* **Copy-on-Write collections (`SpArray`, `SpMap`):** Non-atomic reference
  counts (`u32`, single-threaded per Sapphire's share-nothing isolate model)
  with type descriptors `{ elem_size, elem_align, drop_fn, clone_fn }`.
  Copying a collection increments the refcount in `O(1)`; mutating when
  `refcount > 1` clones the buffer first.
* **Lexical `Arena` (`SpArena`):** Contiguous bump-allocated chunks paired with
  a compact LIFO destructor vector `(ptr, dtor_fn)`. Resetting or dropping the
  arena runs registered destructors in LIFO order and reclaims all chunks in
  `O(1)`.
* **Prototypes (`SpProto`):** Arena-allocated header storing `{ parent_ptr,
  owning_arena, type_desc, shadow_bitmask, own_fields }`. Field reads check
  `shadow_bitmask` first and walk `parent_ptr` on miss (preserving live parent
  mutations); `p.__proto__` returns `parent_ptr` as `T?`; nested
  struct/collection mutations perform recursive path-copying CoW into the
  child's own arena.
* **Fail-fast panics (`sp_panic`):** Prints Sapphire filename, line, column,
  and error message to `stderr` and exits with a non-zero status code—matching
  Python and Lua fail-fast semantics for out-of-bounds indexing, failed
  unwraps, division by zero, non-finite `float as int`, `math.ceil`/`floor` on
  `NaN`/`Inf`, invalid `os.set_env` keys, and non-finite `time.sleep`
  durations.
* **Standard library (`std.*`):** Native Rust implementations of `std.math`,
  `std.fs`, `std.os`, `std.time`, `std.utf8`, and `std.testing` matching
  [stdlib.md](stdlib.md).

## Architecture decision records

### ADR-1: Monorepo `compiler/` workspace, flat crate layout, naming, and style

* **Decision:** Place the Rust Cargo workspace at `compiler/Cargo.toml` (with
  a dedicated `compiler/AGENTS.md` enforcing crate conventions) using flat
  crate directories directly under `compiler/sapphire-*` (no intermediate
  `crates/` or `src/` directories; each crate's `Cargo.toml` sets explicit
  `[lib] path = "lib.rs"` or `[[bin]]` `path = "main.rs"` targets), name the
  semantic analyzer crate **`sapphire-semantics`**, name the native runtime
  crate **`sapphire-runtime`** (output `libsapphire_runtime.a`), and follow the
  [Google Rust Style Guide](https://google.github.io/styleguide/rustguide.html)
  across all Rust crates.
* **Rationale:**
  * `compiler/` stays accurate whether `sapphire/` remains in the repository
    indefinitely (e.g., as a reference oracle, Pyodide playground backend, or
    scripting transpiler) or whether the Rust workspace eventually becomes the
    sole compiler—unlike `native/`, which would become misleading once the Rust
    workspace also owns the frontend, LSP, or optional Lua/Python emitters.
  * Placing crates directly at `compiler/sapphire-*` with flat roots matches
    the two-level depth of `sapphire/<pkg>/` in the monorepo: `compiler/`
    already isolates the Rust workspace from root directories (`docs/`,
    `tools/`, `testing/`, `web/`), and explicit `[lib]`/`[[bin]]` paths keep
    Cargo, `rust-analyzer`, `clippy`, and `rustfmt` working without extra
    `crates/` or `src/` nesting (while avoiding Cargo-reserved root names such
    as `tests/`, `benches/`, `examples/`, and `build.rs` for library
    submodules).
  * `sapphire-semantics` and `sapphire-runtime` avoid cryptic abbreviations and
    align directly with existing repo naming (`sapphire/semantics/`,
    `_sapphire_runtime.py`, `_sapphire_runtime.lua`).
  * Adopting the Google Rust Style Guide (alongside `rustfmt` and `clippy -D
    warnings`) establishes consistent formatting, documentation, naming, and
    error-handling conventions across human and AI contributors.

### ADR-2: Stage 1 wire format (JSON vs. Protobuf vs. MessagePack vs. CBOR)

Because cross-language serialization is **strictly temporary for Stage 1**
(disappearing completely once Stage 2 passes `MirProgram` in memory inside
Rust), we evaluated four wire formats:

| Format | Encoding | Human-readable | Schema codegen | Pros | Cons |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **JSON** | Text | Yes | No (round-trip tests) | Built into Python stdlib (`json`) and Rust (`serde_json`); clean tagged enums; zero build dependencies; readable diffs | Larger on disk; slower parse on very large modules |
| **Protobuf (`proto3`) + `textproto`** | Compact binary + text | Via `textproto` | Yes (`.proto` -> Python + Rust) | Single schema generates both languages; compact and fast binary wire format | Requires `protoc` in dev and CI; `proto3` models algebraic sum types awkwardly via nested `oneof` wrappers |
| **MessagePack** | Compact binary ("binary JSON") | No (needs decoder CLI) | No | Same JSON data model packed into compact bytes (~30–50% smaller, ~3–5x faster); ~5-line `serde` swap (`rmp-serde` + `msgpack`) | Not readable in diffs; adds a Python dependency |
| **CBOR (RFC 8949)** | Compact binary ("binary JSON" + semantic tags) | No (diagnostic CLI) | No | IETF standard with semantic tags and raw byte strings; ~5-line `serde` swap (`ciborium` + `cbor2`) | Not readable in diffs; adds a Python dependency |

* **Decision:** Use **canonical, SemVer-versioned JSON (`.smir.json`)** for
  Stage 1, paired with a human-readable `sapphire dump-mir` printer and
  automated Python-vs-Rust round-trip tests in `tools/diff_compiler.py`.
* **Rationale:** Zero build-toolchain overhead (`protoc` is unnecessary for a
  temporary bridge), exact 64-bit integer fidelity between Python `json` and
  Rust `serde_json`, trivial debugging of compiler bugs, and an effortless
  `serde` swap to MessagePack or CBOR if Stage 1 compile speed ever becomes a
  bottleneck.

### ADR-3: LLVM emission strategy (textual `.ll` first vs. optional `inkwell`)

* **Decision:** Emit clean **LLVM 18 textual IR (`.ll`)** from `sapphire-llvm`
  behind a small internal `IrEmitter` trait and invoke `clang`/`llc` to
  optimize and link native executables. Keep an optional `inkwell` (`llvm-sys`)
  adapter as a future Cargo feature (`--features inkwell`) rather than a
  mandatory dependency.
* **Why textual `.ll` first:**
  * Completely avoids `llvm-sys` C++ header, version-pinning, and cross-OS
    linking friction (`llvm-18-dev`, `libpolly`, platform-specific C++ stdlib
    quirks) so `cargo build` and `cargo test` stay fast and reliable on Linux,
    macOS, and Windows.
  * Textual `.ll` files are immediately readable by humans and AI agents for
    diffing, golden unit testing, and inspecting `mem2reg` / RVO output.
  * `clang` handles target triples, system linker flags, and sanitizer runtimes
    (`-fsanitize=address,undefined`) out of the box.
* **What an optional `inkwell` adapter buys later:**
  1. **Faster multi-file compile times** by eliminating `.ll` text formatting,
     re-parsing, and external `opt`/`llc` process spawns.
  2. **In-process ORC JIT execution** for fast `sapphire run` and `sapphire
     test -t native` iterations without linking temporary binaries to disk.
  3. **Self-contained single-binary distribution** with LLVM statically linked,
     removing any runtime dependency on `clang`/`llc` being installed on
     `PATH`.
  4. **Programmatic typed IR validation** during Rust IR construction rather
     than at external `opt`/`clang` parse time.

### ADR-4: Coroutine lowering (MIR state-machine pass vs. `llvm.coro.*`)

* **Decision:** Lower `Coroutine<T>` in a dedicated Rust MIR pass
  (`coroutine_transform`) that synthesizes a flat state-machine struct and
  explicit `step()` / `is_done()` / `reset()` functions.
* **Rationale:**
  * Directly fulfills the native design goal in [roadmap.md](roadmap.md):
    compile-time-known, zero-heap-allocation coroutine frames.
  * Supports Sapphire's `Coroutine.reset()` cleanly by storing initial
    parameters in the frame struct and resetting the state discriminant.
  * Eliminates reliance on LLVM's `CoroSplit` / `CoroElide` pass-pipeline
    ordering and heap-elision heuristics, which can silently fall back to heap
    allocations or break across LLVM releases.
  * Works naturally with Sapphire's existing static check prohibiting live RAII
    resources across `yield` points.

### ADR-5: Canonical textual MIR format (output-only, Sapphire-aligned syntax)

* **Decision:** Standardize a deterministic, **output-only** canonical textual
  format emitted by `sapphire dump-mir` and `sapphire-mir` using
  Sapphire-aligned syntax (`func`, `test func`, `let`/`var`, `: Type`, `.`,
  `borrow var`, `switch ... { pat -> bb, ... -> bb }`, `start`/`end`,
  `drop ... if ...`) rather than Rust MIR syntax (`fn`, `let mut`, `::`,
  `Place`, `Some`, `StorageLive`, `switchInt`). Do **not** build a textual MIR
  parser.
* **Rationale:**
  * A standardized pretty-printer makes MIR pass golden tests, pass debugging,
    and Stage 1 vs. Stage 2 frontend differential diffs dramatically more
    readable than raw `.smir.json` dumps.
  * Keeping it output-only avoids the maintenance burden of a second parser
    (since `.smir.json` handles Stage 1 interchange and Stage 2 passes
    `MirProgram` in memory).
  * Matching Sapphire's own keywords, lvalue terminology, and punctuation
    eliminates unnecessary mental translation when inspecting lowered Sapphire
    programs.

## Related documentation

* [Native compiler and verification](native_compiler.md) — Staged Python-oracle
  architecture, five-layer LLVM verification strategy, and known limits.
* [Compiler architecture](compiler.md) — Current compiler pipeline (ANTLR4,
  AST, semantic passes, Python/Lua backends, source maps, and benchmark
  harness).
* [roadmap.md](roadmap.md) — Native AOT roadmap and post-0.1 language
  exploration.
* [SPEC.md](SPEC.md) — Full Sapphire language specification.
* [ownership.md](ownership.md) — Mutability, scope-bound exclusivity, RAII, and
  lexical arenas.
