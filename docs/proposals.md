# Language proposals and design decisions

This page tracks evaluated post-`0.1` language, standard library, and ergonomics
proposals along with their current verdicts grounded in Sapphire's core design
principles ([Core design ideas](design.md) and
[Language specification](SPEC.md)). Recording evaluated and rejected decisions
here prevents duplicated design work and clarifies implementation priorities.

## Summary of verdicts

All non-rejected proposals remain uncommitted until implemented. Recommended
priorities weigh **real-world developer experience**—especially removing
ownership and scope-bound exclusivity friction—against **native
MIR/LLVM/runtime implementation cost** ([MIR design](mir_design.md)):

* **`P0` (Immediate DX and ownership wins):** Eliminates sharp real-world
  ownership or scope-bound exclusivity walls and false positives with zero or
  minimal MIR and native backend work (primarily frontend).
* **`P1` (High-value ergonomics and expressiveness):** Major everyday
  data-modeling, ergonomics, or standard-library multipliers with strong
  real-world demand and zero to moderate native backend work.
* **`P2` (Medium-priority polish and niche ergonomics):** Useful optimizations,
  targeted host/stdlib improvements, or higher-complexity ownership extensions
  that have clean workarounds or are largely superseded by `P0` primitives.
* **`P3` (Native platform capabilities and deferred exploration):** Large
  native-only subsystems requiring dedicated MIR/LLVM/runtime design, or
  exploratory ideas not currently planned.
* **`—` (Rejected):** Deliberately omitted as incompatible with Sapphire's
  core design principles.

Status labels track design readiness independently of priority: **`Ready`**
(direction and semantics are clear enough to implement directly), **`Needs
design`** (direction is desired, but syntax, edge cases, or lowering need a
design pass first), **`Under evaluation`** (still weighing whether the change
is worth adding), and **`Rejected`** (deliberately omitted).

| Priority | Proposal | Status |
| :--- | :--- | :--- |
| P0 | [Non-owning `Ref<T>` borrows in function parameters](#non-owning-reft-borrows-in-function-parameters) | Ready |
| P0 | [Branch-aware `if` and `else` NLL unfreezing](#branch-aware-if-and-else-nll-unfreezing) | Ready |
| P0 | [Field-path closure capture aliasing and local constant index disjointness](#field-path-closure-capture-aliasing-and-local-constant-index-disjointness) | Ready |
| P0 | [Consuming parameters and consuming optional unwraps](#consuming-parameters-and-consuming-optional-unwraps) | Needs design |
| P0 | [Optional ownership extraction (`opt.take()`)](#optional-ownership-extraction-opttake) | Needs design |
| P0 | [Move-only traits (`Trait` move-only by default vs. `@move_only trait`)](#move-only-traits) | Needs design |
| P0 | [Escaping closure value and move captures](#escaping-closure-value-and-move-captures) | Needs design |
| P0 | [Lazy and in-place `map.get_or_insert`](#lazy-and-in-place-mapget_or_insert) | Needs design |
| P1 | [First-class `Set<T>` collection](#first-class-set-collection) | Ready |
| P1 | [`std.random` seedable PRNG](#seedable-random-number-generator) | Ready |
| P1 | [CLI argument passthrough in `sapphire run`](#cli-argument-passthrough-in-sapphire-run) | Ready |
| P1 | [Tagged sum types (`union`)](#tagged-sum-types-union) | Needs design |
| P1 | [Generic trait bounds](#generic-trait-bounds) | Needs design |
| P1 | [Value-type struct map and set keys](#value-type-struct-map-and-set-keys) | Needs design |
| P1 | [Dynamic pairwise mutable collection access](#dynamic-pairwise-mutable-collection-access) | Needs design |
| P1 | [Ternary scoped `let` borrows](#ternary-scoped-let-borrows) | Needs design |
| P1 | [AOT UTF-8 string scanning (`chars()` and byte cursors)](#aot-utf-8-string-scanning-chars-and-byte-cursors) | Needs design |
| P1 | [Expanded `std.math` trigonometry and numeric helpers](#expanded-math-trigonometry-and-numeric-helpers) | Needs design |
| P1 | [Directory and path utilities (`std.fs` / `std.path`)](#directory-and-path-utilities) | Needs design |
| P1 | [JSON and structured serialization (`std.json`)](#json-and-structured-serialization) | Needs design |
| P2 | [Zero-allocation lowering for `map.keys()` and `map.values()` loops](#zero-allocation-lowering-for-mapkeys-and-mapvalues-loops) | Ready |
| P2 | [Opaque `@extern` host handles](#opaque-extern-host-handles) | Needs design |
| P2 | [Project manifest and package management (`sapphire.toml`)](#project-manifest-and-package-management) | Needs design |
| P2 | [Static partial field moves and move-only local borrows](#static-partial-field-moves-and-move-only-local-borrows) | Needs design |
| P2 | [Iterative mutable cursor rebinding](#iterative-mutable-cursor-rebinding) | Needs design |
| P2 | [Generic trait methods](#generic-trait-methods) | Needs design |
| P2 | [Concrete `impl` specialization (`impl Box<int>`)](#concrete-impl-specialization-impl-boxint) | Needs design |
| P2 | [Sub-second `std.time.now()` on Lua 5.1](#sub-second-stdtimenow-on-lua-51) | Needs design |
| P2 | [Flat hash-table `SpMap` and opt-in ordered maps](#flat-hash-table-spmap-and-opt-in-ordered-maps) | Needs design |
| P2 | [Explicit `copy` on null-coalescing borrows](#explicit-copy-on-null-coalescing-borrows) | Under evaluation |
| P2 | [In-place mutating filter (`filter` with `var` callback; `retain_mut` rejected)](#in-place-mutating-filter) | Under evaluation |
| P3 | [Fixed-width numeric types (`f32`, `i32`, `u8`, etc.)](#fixed-width-numeric-types) | Needs design |
| P3 | [Native C ABI interoperability](#native-c-abi-interoperability) | Needs design |
| P3 | [Native platform targets and debug info (Windows x64, WASM, DWARF/PDB)](#native-platform-targets-and-debug-info) | Needs design |
| P3 | [Open-boundary dynamic trait objects (`Dynamic<Trait>`)](#open-boundary-dynamic-trait-objects) | Needs design |
| P3 | [Share-nothing isolate concurrency](#share-nothing-isolate-concurrency) | Needs design |
| P3 | [Operator overloading](#operator-overloading) | Under evaluation |
| P3 | [Leading-underscore privacy (`_field`) and `__init__`](#leading-underscore-privacy-_field-and-__init__) | Under evaluation |
| — | [Composite tuple map keys](#composite-tuple-map-keys) | Rejected |
| — | [Trailing commas in call argument lists](#trailing-commas-in-call-argument-lists) | Rejected |
| — | [F-string format specifiers](#f-string-format-specifiers) | Rejected |
| — | [`std.net.url` parser](#url-parser-module) | Rejected |

## Type system and generics

### Generic trait bounds

* **Status**: Needs design.
* **Priority**: `P1` — Unlocks reusable generic algorithms and ordered
  containers (`sort`, `binary_search`, `BinarySearchTree`) without hardcoding
  `int` or threading comparator lambdas everywhere. Zero MIR or native backend
  changes are required because monomorphization completes before MIR emission.
* **Context**: Sapphire supports parametric generics (`struct RingBuffer<T>`,
  `func identity<T>(val: T): T`) via compile-time monomorphization, but type
  parameters cannot yet declare trait constraints such as `<T: Comparable>`. As
  a result, reference algorithms and ordered containers (`bubble_sort`,
  `quick_sort`, `merge_sort`, `binary_search`, `BinarySearchTree`) currently
  use concrete `int` types or explicit comparator lambdas.
* **Decision**: Add **definition-site checked** trait-bound generics
  (`func sort<T: Comparable>(var arr: [T])`), enforced once at the generic
  declaration during semantic analysis before monomorphization while preserving
  zero-vtable static dispatch:
  * **Definition-site body checking**: Generic bodies are type-checked once
    against their declared trait bounds rather than duck-typed at each
    instantiation site, surfacing errors immediately in the LSP and
    `sapphire check --json`. Unbounded `<T>` parameters remain valid for
    universal operations (passing by reference, moving, storing in structs or
    collections), while methods and operators require explicit bounds.
  * **In-place bound syntax**: Declare bounds directly on type parameters in
    generic functions, structs, traits, and `impl` blocks—using in-place
    binding (`impl Container<T: Equatable>`) to stay consistent with Sapphire's
    existing `impl Stack<T>` syntax rather than adopting Rust's redundant
    leading binder (`impl<T: Equatable> Container<T>`). Combine multiple bounds
    with `+` (for example, `func render<T: Drawable + Serializable>(item: T)`).
  * **Minimal built-in traits**: Keep built-in generic traits focused on core
    algorithmic contracts (`Comparable`, `Equatable`) for primitives (`int`,
    `float`, `String`) and user structs, rather than introducing a broad
    `std.ops` operator-trait hierarchy (see
    [Operator overloading](#operator-overloading)). Check bounds consistently
    across generic structs, `impl` blocks, and functions.
  * **Native LLVM backend optimization**: In the Phase 2 Rust/LLVM AOT
    compiler, monomorphized generic instantiations with identical ABI and
    machine representation (for example, helpers over distinct `Ref<T>`,
    `SharedRef<T>`, or `proto` handle types) may undergo LLVM
    function-equivalence coalescing (as in Carbon) to reduce binary size and
    compile time without affecting surface semantics.
* **Non-goals**: Do not introduce a secondary duck-typed `template` mode,
  facet/rewrite constraint machinery, or witness-table dynamic generic
  dispatch; dynamic vtables remain strictly isolated to `Dynamic<Trait>` at
  open native library boundaries.

### Generic trait methods

* **Status**: Needs design.
* **Priority**: `P2` — Parameterizing the enclosing trait (`trait Mapper<U>`)
  covers most real-world cases cleanly, so per-method type parameters can wait
  until generic trait bounds and `Dynamic<Trait>` object-safety rules settle.
  Zero native backend changes beyond post-monomorphization lowering.
* **Context**: Generic traits (`trait Container<T>`) are supported in `0.1`,
  but per-method type parameters on trait members
  (`trait Mapper { func map<U>(x: U): U; }`) are explicitly rejected at compile
  time (`E_INVALID_TRAIT_IMPL`).
* **Decision**: Defer generic trait methods until post-0.1 alongside generic
  trait bounds and object-safety rules for `Dynamic<Trait>`. Full support
  requires method-level type parameter scoping during trait declaration, impl
  conformance checking, call-site monomorphization across trait dispatch, and
  explicit object-safety rejection for `Dynamic<Trait>`. In `0.1`, parameterize
  the trait itself instead (`trait Mapper<U> { func map(x: U): U; }`).

### Concrete `impl` specialization (`impl Box<int>`)

* **Status**: Needs design.
* **Priority**: `P2` — Useful convenience for type-specific helpers, but free
  functions and generic trait bounds cover real-world code well; overlap and
  coherence rules should follow generic trait bounds. Pure frontend work with
  zero MIR changes.
* **Context**: In `0.1`, `impl` blocks for generic structs must be parametric
  over the struct's type parameters (for example, `impl Box<T>`). Writing a
  specialized block with concrete type arguments such as `impl Box<int>` is
  explicitly rejected at compile time rather than leaking specialized methods
  onto unrelated instantiations like `Box<String>`.
* **Decision**: Defer concrete inherent and trait `impl` specialization until
  post-0.1 alongside [Generic trait bounds](#generic-trait-bounds), so overlap
  rules, coherence checks, and method-resolution precedence between generic and
  specialized `impl` blocks can be specified cleanly in one design pass.

### Move-only traits

* **Status**: Needs design.
* **Priority**: `P0` — Major ownership blocker in real-world code: polymorphic
  types (game scenes, entities, stateful systems) routinely hold a
  `Coroutine<T>?`, `Ref<T>`, `Arena`, or `__del__()` handle, which today
  disqualifies them from implementing any `trait` without fake `__copy__` hooks
  or `SharedRef` wrappers. Zero native backend cost: `trait_lowering` already
  stores `TraitUnion` variants in `Optional` slots with per-variant RAII drops.
* **Context**: In `0.1`, trait values are copyable via explicit `copy` and
  cannot erase move-only ownership: implementing a `trait` for a move-only
  `struct` (defining `__del__()` or holding `Ref<T>`, `Arena`, or
  `Coroutine<T>`) is rejected at compile time so trait-typed bindings never
  cause duplicate destruction. Callers needing polymorphism over move-only
  types (such as game states holding `Coroutine?` fields) currently use generic
  `<T>` functions, fake `__copy__()` hooks, or `SharedRef` wrappers.
* **Design options**:
  1. **Move-only erased `Trait` values by default (Recommended — zero new
     annotations)**: Make type-erased `Trait` values move-only by default in
     post-`0.1`. Any struct (including RAII / `Coroutine?` structs) can then
     implement any `trait` without new annotations. Copying a *concrete*
     copyable struct *before* trait coercion (`EventData { initiator = copy
     player }`) continues to work unchanged; only copying an already-erased
     `Trait`-typed variable (`let b = copy entity;`) is rejected unless the
     trait explicitly defines a copy method. This avoids annotation bloat and
     preserves separate compilation in native AOT (no whole-program copyability
     analysis).
  2. **Additive `@move_only trait` fallback**: Mirror `@arena_safe trait` so
     only annotated traits allow move-only implementors and reject `copy` on
     erased values—useful only if strict `0.1` backwards compatibility on
     copying erased `Trait` values outweighs adding another trait annotation.
* **Decision**: Defer ahead of `0.1` stabilization; pair with
  [Generic trait bounds](#generic-trait-bounds) (`<T: Trait>`) in a dedicated
  design pass, keeping `Dynamic<Trait>` in Phase 2.

### Operator overloading

* **Status**: Under evaluation.
* **Priority**: `P3` — Not currently planned: explicit named methods already
  dispatch statically with zero overhead and preserve syntactic predictability.
  If revisited later, dunder hooks desugar purely in the frontend to direct MIR
  calls with zero native backend changes.
* **Context**: Vector and matrix math in games or simulations (for example,
  `pos + vel * dt`) is the main motivation for user-defined operator
  overloading. However, Sapphire prioritizes syntactic predictability—ensuring
  operators like `+` or `*` do not hide unexpected allocations or side
  effects—and explicit named methods (such as `v1.add(v2)`) already dispatch
  statically with zero overhead.
* **Decision**: Omit general operator overloading for now and keep explicit
  named methods as the idiomatic pattern for struct math. Built-in structural
  equality (`==`/`!=`) on plain value structs is implemented across all
  backends; hashing and map/set keyability remain tracked separately in
  [Value-type struct map and set keys](#value-type-struct-map-and-set-keys).
* **Design direction if revisited**: If operator overloading is later added,
  use **dunder hooks** inside `impl` blocks (`__add__`, `__sub__`, `__mul__`,
  `__div__`, `__mod__`, `__neg__`, `__eq__`) rather than a Rust-style `std.ops`
  trait hierarchy:
  * **Consistency with existing hooks**: Sapphire already uses dunders for all
    compiler lifecycle hooks (`__init__`, `__del__`, `__copy__`, `__proto__`)
    and defines no built-in operator traits.
  * **No extra trait machinery**: Avoids introducing built-in operator traits,
    associated types, or mandatory stdlib imports just to support arithmetic on
    a struct.
  * **Clean multi-target lowering**: Maps directly to Python dunder methods,
    Lua metatables, and static AST desugaring (`a.__add__(b)`) for native LLVM.
* **Guardrails if revisited**: Restrict overloading to core arithmetic, unary
  negation, and equality; strictly forbid overloading short-circuiting logic
  (`&&`, `||`), assignment (`=`), ternary (`? :`), optional chaining (`?.`),
  and member access (`.`).

### Tagged sum types (`union`)

* **Status**: Needs design.
* **Priority**: `P1` — Highest-value non-ownership expressiveness upgrade:
  replaces flat structs full of mutually exclusive optional fields for ASTs,
  state machines, command buffers, and `Result<T, E>` returns with exhaustive
  `match` and safe `if var` payload mutation. Can lower initially to tagged
  structs (mirroring `trait_lowering`) with zero native backend work, then
  adopt compact `{ i8, [N x i8] }` layout as a backend optimization.
* **Context**: Optionals (`T?`) and multiple return values (`T?, ErrorCode`)
  handle simple fallible functions without throwable exceptions, while real
  programs frequently model closed state machines, command buffers, AST nodes,
  and rich typed error returns (`Result<T, E>` patterns). Without algebraic sum
  types, callers fall back to flat structs full of mutually exclusive optional
  fields or manual tag-enum + optional-payload pairs.
* **Decision**: Lean toward committing to **general tagged sum types via a
  separate `union` keyword**, rather than overloading `enum` into Rust-style
  payload enums or hard-coding a special-cased `Result<T, E>` type:
  * **Keep `enum` lean and interop-friendly**: `enum` remains a lightweight
    `int`- or `String`-backed scalar type—directly hashable as `[Enum: V]` keys,
    castable via `as int`/`as String`, and 1:1 with host FFI constants.
  * **Unit and named-field variants only**: Payload variants always use named
    fields (`Variant { field: Type }`, `Ok { value: T }`) consistent with
    Sapphire's struct literals and named arguments, while unit variants require
    no braces. Tuple/single-value shorthand (`Ok(T)`) is omitted because it
    resembles function calls and conflicts with Sapphire's rejection of
    anonymous tuples.
  * **Pure data (no `impl` or `trait` initially)**: Like `enum`, `union` starts
    as pure data dispatched via `match`/`if let`/`guard let` and free functions,
    keeping behavior on `struct` and `proto` without introducing a third `impl`
    target (purely additive if revisited later).
  * **Exhaustive `match`, `if let`, `guard let`, and in-place `if var`**:
    * Adding a variant to a `union` flags every non-exhaustive `match` site at
      compile time unless `... ->` is explicitly written.
    * Single-variant unwrapping works with `if let` and `guard let` (for
      example, `guard let ConnectionState.Connected { host, latency_ms } ?=
      state else { return; }`).
    * In-place payload mutation uses `if var` / `guard var` at the binding
      level (`if var ConnectionState.Connecting { attempt } ?= state { attempt
      += 1; }`), freezing `state` against variant-tag reassignment for provably
      memory-safe LLVM IR payload pointers while keeping `match` arms immutable.
  * **Generic unions, RAII, and `@arena_safe`**: Generic unions (such as
    `union Result<T, E>`) infer omitted type parameters from contextual/return
    types (`return Result.Ok { value = 42 };`). Variants holding move-only /
    `__del__()` types propagate move-only ownership with per-tag drop dispatch;
    variants holding `proto`, `Arena`, or `@arena_safe` traits propagate arena
    dependencies and forbid `Ref<T>`/`SharedRef<T>` boxing.
  * **Zero-overhead lowering**: Lowers to a presized `{ _tag = <int>, ... }`
    table in Lua 5.1/LuaJIT, a slotted tagged object in Python, and an inline
    `{ i8, [N x i8] }` aggregate in LLVM IR (no heap boxing or vtables).
* **Proposed syntax** (unimplemented):
  ```sapphire
  union ConnectionState {
    Disconnected,
    Connecting { attempt: int },
    Connected { host: String, latency_ms: int },
    Failed { code: int, reason: String },
  }

  func describe(state: ConnectionState): String {
    return match state {
      ConnectionState.Disconnected -> "offline",
      ConnectionState.Connecting { attempt } ->
          f"connecting (try #{attempt})",
      ConnectionState.Connected { host, latency_ms } ->
          f"connected to {host} ({latency_ms}ms)",
      ConnectionState.Failed { code, reason } ->
          f"error {code}: {reason}",
    };
  }
  ```

### Leading-underscore privacy (`_field`) and `__init__`

* **Status**: Under evaluation.
* **Priority**: `P3` — Uncommitted pending real-world evaluation; `static func
  create(...)` factories already handle open plain data structs with computed
  defaults without churning construction-contract encapsulation. Pure frontend
  visibility rule if ever adopted.
* **Context**: Construction-contract encapsulation (omitting `__init__` for open
  plain data structs; defining `__init__` to lock fields against external
  mutation) is one of Sapphire's signature minimal design choices. However,
  open game entities and states that need both computed initialization defaults
  and external field mutation currently use `static func create(...)` factories
  rather than `func __init__`.
* **Options under evaluation**:
  1. **Preserve construction-contract encapsulation + style-guide convention**:
     Keep `__init__` whole-struct write-locking intact, recommend `_` prefixes
     in `style_guide.md` purely as a naming convention for non-exported
     top-level helpers, and keep `static func create(...)` for open plain data
     structs with computed defaults. Zero language churn.
  2. **Compiler-enforced leading-underscore privacy (`_field`, `_helper()`)**:
     Decouple `__init__` from whole-struct field-locking so unprefixed members
     stay public across modules while `_`-prefixed members (excluding `__init__`
     and `__del__`) are module-private, keeping `Struct { ... }` disabled when
     `__init__` is defined or a `_` field lacks a default.
* **Decision**: Uncommitted pending broader real-world evaluation; do not
  replace construction-contract encapsulation unless `static func create(...)`
  proves consistently painful across projects.

### Value-type struct map and set keys

* **Status**: Needs design.
* **Priority**: `P1` — High real-world DX win for games, spatial grids, and
  graph algorithms: replaces nested `[int: [int: T]]` maps and fragile
  `f"{x}:{y}"` string keys with typed value keys like `TileCoord`. Localized
  native backend cost: `SpMap` and `SpTypeDesc` already dispatch through
  `eq_fn` and `hash_fn`, requiring only struct hash thunk generation in
  `sapphire-llvm`.
* **Context**: Using small named value structs (such as `TileCoord { var x:
  int; var y: int; }`) as map/set keys avoids nested 2D maps
  (`[int: [int: bool]]`), manual string formatting (`f"{x}:{y}"`), and
  delimiter-collision hazards.
* **Proposed design**:
  1. **Flat non-inherited eligibility**: Restrict implicit keyability to flat,
     plain value `struct`s with **no inheritance** (`struct Child: Parent`), no
     `proto`, no `trait`, and no `__del__()`. Every field must have a hashable
     scalar or keyable type (`int`, `bool`, `String`, `enum`, or another
     keyable `struct`). Disallow `float` fields in keys (matching Sapphire's
     existing ban on bare `float` map keys due to `NaN`/`-0.0`), as well as
     `Arena`, `Ref<T>`, `SharedRef<T>`, `WeakRef<T>`, `Coroutine<T>`, closures,
     and mutable collections (`[T]`, `[K: V]`, `Set<T>`).
  2. **Value-snapshot key immutability**: Allow `var` fields on keyable structs
     (such as `PathNode`) rather than forcing duplicate all-`let` key structs.
     Inserting a key stores an isolated value copy whose fields cannot be
     mutated in place while inside the container, preserving hash stability.
  3. **Multi-target lowering** (building on built-in structural `==`/`!=` for
     plain value structs across Python, Lua, and Native LLVM):
     * **Python**: Add `__hash__` (`hash((self.x, self.y))`) alongside the
       synthesized structural `__eq__` on slotted keyable structs for native
       `O(1)` `dict`/`set` lookups.
     * **Lua 5.1 / LuaJIT**: Use a **bucketed Lua hash table** backed by
       compiler-generated integer `_hash(k)` and field-wise `_eq(a, b)`
       helpers (`{ [hash] = { {k, v}, ... } }`) rather than canonical string
       serialization—avoiding per-lookup string allocations (`SNEW` / GC
       pressure in hot loops) and delimiter-escaping edge cases.
     * **Native LLVM IR**: Pair existing structural `eq` with FNV-1a/FxHash
       `hash` functions directly over flat struct fields with zero allocations.

### Composite tuple map keys

* **Status**: **Rejected**.
* **Priority**: `—` (Rejected) — Contradicts Sapphire's deliberate omission of
  anonymous tuples; use named value-type structs once struct keys land.
* **Context**: Map keys are currently limited to `String`, `int`, and `enum`,
  prompting requests for anonymous tuple keys such as `(int, int)`.
* **Decision**: Directly contradicts
  [Anonymous tuples vs. lightweight named structs](SPEC.md#anonymous-tuples-vs-lightweight-named-structs).
  Sapphire intentionally omits general-purpose anonymous tuples because
  positional indexing (`tuple[0]`) hurts readability and refactor safety. Use
  named structs instead.

### Fixed-width numeric types

* **Status**: Needs design.
* **Priority**: `P3` — Unlocks compact native data layouts (`f32` vertex,
  physics, and audio buffers; `u8` byte/pixel arrays; `i32`/`u32` indices) and
  serves as a direct prerequisite for
  [Native C ABI interoperability](#native-c-abi-interoperability), while
  requiring coordinated changes across the frontend type system, MIR scalar
  representations, `sapphire-llvm`, and Python/Lua parity semantics.
* **Context**: Today [SPEC.md](SPEC.md#primitive-scalar-types) defines only
  64-bit `int` (`int64`) and `float` (`float64`). Keeping 64-bit `int` and
  `float` as the default numeric types avoids everyday width-suffix noise in
  gameplay and application code, but native games, GPU APIs, binary file
  formats, network protocols, and C libraries routinely require explicit
  32-bit floats (`f32`) and fixed-width signed/unsigned integers.
* **Design questions to resolve**:
  * **Type set and defaults**: Add explicit fixed-width scalars (`i8`, `i16`,
    `i32`, `i64`, `u8`, `u16`, `u32`, `u64`, `f32`, `f64`, and pointer-sized
    `isize`/`usize`) while keeping `int` (`i64`) and `float` (`f64`) as the
    ergonomic defaults for untyped literals and standard APIs.
  * **Explicit conversions and literal inference**: Disallow silent lossy
    narrowing (requiring explicit `as` casts or range-checked helpers) while
    allowing unsuffixed numeric literals (`0`, `1.0`, `255`) to infer their
    width from context when the value fits in range.
  * **Overflow and cross-backend parity**: Define consistent overflow behavior
    (fail-fast panic vs. explicit wrapping/saturating helpers) and `f32`
    rounding semantics across native LLVM, Python, and Lua 5.1/LuaJIT—including
    honest handling of `u64`/`i64` values beyond Lua 5.1's 53-bit IEEE-754
    `double` exact-integer ceiling.
  * **Collection and layout synergy**: Ensure `[u8]` and `[f32]` lower to dense
    packed buffers in `SpArray` on the native backend so byte slices and GPU
    vertex buffers have zero per-element padding overhead.

## Ownership, borrowing, and smart references

### Zero-allocation lowering for `map.keys()` and `map.values()` loops

* **Status**: Ready.
* **Priority**: `P2` — Nice automatic optimization with zero native backend
  changes (reuses existing `Map.iter_next_index` and `Map.entry_*` MIR
  intrinsics), but `for k, _ in map`, `for _, v in map`, and the existing
  semantic lint already give users a clean zero-allocation path today.
* **Context**: Writing `for k in map.keys() { ... }` or `for v in map.values()
  { ... }` allocates a temporary snapshot array before iterating, even when the
  loop body never structurally mutates `map`. In `0.1`, a semantic lint warns
  on non-mutating `.keys()` / `.values()` loops and recommends `for k, _ in
  map` / `for _, v in map`.
* **Decision**: Automatically lower `for k in map.keys() { ... }` to
  `for k, _ in map { ... }` and `for v in map.values() { ... }` to
  `for _, v in map { ... }` across Lua, Python, and native LLVM AOT whenever
  static analysis proves the loop body does not structurally mutate or alias
  `map`, while preserving snapshot-array semantics when the body *does* mutate
  `map` (such as removing keys during iteration).

### Lazy and in-place `map.get_or_insert`

* **Status**: Needs design.
* **Priority**: `P0` — High-frequency daily friction in nested maps and spatial
  grids: removes repetitive `if var row ?= map.get(y) { ... } else { map[y] =
  ...; }` boilerplate and prevents accidental copy-on-coalesce bugs from
  `map.get(y) ?? {}`. Lowers directly onto existing `Map.get_ptr_mut` and
  `Map.insert` MIR intrinsics (with an optional single-lookup native helper).
* **Context**: `Map` already provides `map.get_or_insert(key, default)`
  ([Built-in types and functions](builtins.md)), which evaluates `default`
  eagerly on every call and returns by value rather than binding an in-place
  mutable view. Updating nested maps (such as spatial grids `[int: [int: T]]`)
  without allocating on cache hits or copying values currently requires an
  `if var row ?= map.get(y) { row[x] = val; } else { map[y] = { x: val }; }`
  branch.
* **Decision**: Extend the existing `map.get_or_insert` method (rather than
  adding a separate `map.get(..., or_insert = ...)` or
  Rust-style `get_or_insert_mut` API) along two axes:
  * **Lazy default evaluation**: Evaluate making `default` lazy by default
    (compiler-desugared short-circuiting so `{}` or `Row {}` only allocates on
    a missing key), with an optional `lazy: bool = true` named argument (or
    thunk form) if eager evaluation is ever needed for side-effecting defaults.
  * **In-place mutable borrow binding**: Allow `var row = map.get_or_insert(y,
    {}); row[x] = val;` to bind a scoped mutable borrow backed by container
    freezing (mirroring `var row = map[y];`), requiring no returnable mutable
    reference types.

### Opaque `@extern` host handles

* **Status**: Needs design.
* **Priority**: `P2` — Strong ergonomics improvement specifically for Lua and
  Love2D host interop (eliminates dozens of `copy` calls on `O(1)` userdata
  handles such as `Image` and `Font`), but scoped to dynamic host bindings
  rather than pure Sapphire or native AOT workloads.
* **Context**: Host engine resource handles (`Image`, `Quad`, `Canvas`, `Font`
  in `lib.love2d.graphics`) are currently modeled as regular `trait`s (Tier 2),
  forcing explicit `copy` at dozens of sites in real-world Love2D codebases
  even though copying a host userdata reference is `O(1)` and aliases the
  underlying host object.
* **Decision**: Reuse the existing `@extern` annotation on host handle
  declarations (for example, `@extern trait Image { ... }`) to mark opaque
  `O(1)` reference-semantics host handles—adding **zero new annotations** and
  keeping `copy` strictly reserved for allocating deep copies. Do **not** add a
  `@trivial` annotation for user POD value structs (`Color`, `Rect`, `Vec2`):
  scoped local borrows and implicit moves already minimize `copy` boilerplate
  while keeping all user structs uniformly Tier 2.

### Explicit `copy` on null-coalescing borrows

* **Status**: Under evaluation.
* **Priority**: `P2` — Dependent follow-up to lazy/in-place
  `map.get_or_insert` (`P0`): once the zero-copy alternative exists, tightening
  `??` over borrowed views prevents silent copy-and-writeback bugs with pure
  frontend enforcement.
* **Context**: Expressions like `var row = map.get(y) ?? {};` cannot bind a
  scoped borrow (the RHS is a fresh owned temporary) and therefore emit a value
  copy on hits across both Lua and Python. In `0.1`, a semantic lint warns on
  coalesce-copy-and-writeback patterns without breaking existing code.
* **Decision**: Revisit whether `??` over borrowed Tier 2 views should require
  explicit `copy` once
  [Lazy and in-place `map.get_or_insert`](#lazy-and-in-place-mapget_or_insert)
  provides a concise zero-copy alternative.

### AOT UTF-8 string scanning (`chars()` and byte cursors)

* **Status**: Needs design.
* **Priority**: `P1` — Essential for idiomatic `O(n)` parsing, lexing, and text
  scanning on the native AOT backend without accidental quadratic `s[i]`
  indexing. Small, localized runtime addition over `SpString`'s contiguous
  UTF-8 byte buffer.
* **Context**: Sapphire `String` semantics (immutable UTF-8) need no language
  change for the native AOT backend, but indexed codepoint access (`s[i]`) is
  inherently `O(n)` on UTF-8 byte slices.
* **Decision**: Design a lightweight `chars()` iterator and/or byte-cursor
  stdlib API for `String` so native AOT scanning loops run in `O(n)` time
  without accidental quadratic indexing.

### Optional ownership extraction (`opt.take()`)

* **Status**: Needs design.
* **Priority**: `P0` — Core ownership blocker: `opt.take()` and `replace()`
  unlock `Ref<T>`-owned linked lists, queues, BST rotations, and RAII field
  swaps while preserving whole-struct initialization invariants—solving most
  real-world cases that would otherwise demand partial field moves. Minimal
  native backend cost: needs only a small `Mem.replace` / swap intrinsic in
  `sapphire-llvm` so `drop_elaboration` does not double-drop projected lvalues.
* **Context**: Sapphire's `move` operator intentionally accepts only bare
  identifiers (`move x`), disallowing partial field moves such as `move
  self.head` to avoid per-field drop flags and partially moved struct states.
  However, without an atomic extraction primitive on mutable lvalues,
  `Ref<Node>?`-based linked lists (`push_front`, `pop_front`), queues, and BST
  deletions or rotations cannot move a node out of a field while leaving `none`
  (or a replacement value) behind.
* **Decision**: Design a built-in `.take(): T?` method on
  mutable `T?` lvalues (such as `self.head.take()`, covering nested `T??`
  boxing and boxed `var` parameters) alongside a companion `replace(var slot,
  new_val)` swap-out primitive for non-optional fields (including `self.field`
  and structs with `__del__()`). Both preserve whole-struct initialization
  invariants without partially moved states while unlocking idiomatic
  `Ref<T>`-owned recursive data structures.

### Consuming parameters and consuming optional unwraps

* **Status**: Needs design.
* **Priority**: `P0` — Highest-impact ownership ergonomics upgrade: eliminates
  forced deep copies (such as recursive `clone_ref()` helpers) when factories,
  constructors, or sinks accept owned `Ref<T>`/RAII values or unwrap a `T?` via
  `guard move x ?= opt`. Zero native backend cost: `drop_elaboration` already
  tracks owned function parameters from function entry.
* **Context**: In `0.1`, all non-primitive parameters are borrowed (`p: T` or
  `var p: T`) and `if let` / `guard let` optional unwraps always produce
  borrowed bindings. As a result, helper constructors building recursive
  `Ref<T>` trees cannot move parameters into new nodes, and callers unwrapping
  a move-only `T?` via `guard let x ?= opt else { return; }` cannot move `x`
  into `SharedRef(move x)` or another owning sink without extra factory
  helpers or explicit deep copies.
* **Decision**: Design both features together:
  * **Consuming / owning parameters**: Explicit parameter-level ownership
    transfer (for example, `move` or `take` parameters) so factories and
    `__init__` constructors can accept owned `Ref<T>` or RAII values directly
    with zero copies while keeping default parameters borrowed.
  * **Consuming optional unwraps**: Explicit ownership-transferring unwrap
    syntax (for example, `guard move x ?= opt else { ... }` or `if move x ?=
    opt`) that consumes an owned optional local and binds `x` as an owned value.

### Static partial field moves and move-only local borrows

* **Status**: Needs design.
* **Priority**: `P2` — Substantially higher compiler complexity (requires
  extending `drop_elaboration` from whole-local tracking to per-field
  initialization states and drop flags) and largely superseded in day-to-day
  code once `opt.take()`, `replace()`, and consuming parameters/unwraps (`P0`)
  land.
* **Context**: Moving an owned field out of a local non-`__del__` struct (`move
  s.field`) or taking a scoped local borrow of a move-only field (`var inner =
  holder.h;`) is currently disallowed because ownership tracking operates at
  whole-variable granularity and move-only bindings require explicit `move`.
* **Decision**: Defer both to a dedicated design pass so that partial field
  move rules (restricting to non-`__del__` structs, tracking moved fields until
  reassignment or scope exit, and avoiding undefined partially moved states)
  and scoped local borrows of move-only lvalues can be designed cleanly without
  complicating `0.1` drop flags or scope-bound exclusivity.

### Escaping closure value and move captures

* **Status**: Needs design.
* **Priority**: `P0` — Frequently hit in UI callbacks, event handlers, and
  deferred actions that capture a config struct, collection, or `var` primitive
  and currently fail with `E_BORROW_ESCAPE`. Zero native backend cost: LLVM
  closures already allocate RC `SpTypeDesc`-backed environment structs.
* **Context**: Today, escaping closures may capture immutable Tier 1 `let`
  values (`int`, `float`, `bool`, `String`, `enum`, `Range`) and
  `SharedRef<T>`/`WeakRef<T>` handles by value, while capturing owned non-RAII
  structs or dynamic collections (`Point`, `[int]`, `[K: V]`) or `var`
  primitives is rejected with `E_BORROW_ESCAPE`.
* **Decision**: Design explicit capture semantics to allow
  moving owned non-RAII structs and dynamic collections into an escaping
  closure with zero hidden copy (marking the outer binding moved) and
  snapshotting `var` primitives by value.
* **Syntax considerations**: Prefer explicit **capture-list syntax**—such as
  `[move p, copy q] (x: int) -> ...`—over a leading prefix like `move (x: int)
  -> ...`, so the syntax clearly expresses moving *values into the closure*
  rather than moving the closure value itself, and makes per-variable capture
  modes (`move` vs. `copy`) explicit.
* **Non-goal**: Keep RAII/move-only types (`__del__()`, `Ref<T>`, `Arena`,
  `Coroutine<T>`) and arena-backed `proto` handles excluded from escaping
  closure move-captures so Sapphire continues to avoid Rust's
  `Fn`/`FnMut`/`FnOnce` callable-trait split.

### Non-owning `Ref<T>` borrows in function parameters

* **Status**: Ready.
* **Priority**: `P0` — Fixes a sharp, surprising inconsistency where `func
  helper(node: Ref<T>)` consumes `move r` at the call site yet still treats
  `node` as borrowed inside `helper`. Should ship directly alongside consuming
  parameters (`P0`) with zero native backend changes.
* **Context**: In `0.1`, `Ref<T>` already supports transparent auto-borrowing
  into `T` and `var T` parameters (`func inc(var n: Node)` called as `inc(r)`),
  as well as mutable `var node: Ref<T>` parameters without `move`. However,
  passing an lvalue `Ref<T>` to a non-`var` `func helper(node: Ref<T>)`
  parameter currently requires explicit `move r` at the call site (consuming
  the caller's `Ref<T>`) while still treating `node` as a borrowed parameter
  inside `helper` (rejecting `move node`).
* **Decision**: Resolve this inconsistency alongside
  [Consuming parameters and consuming optional unwraps](#consuming-parameters-and-consuming-optional-unwraps)
  so that non-`var` `Ref<T>` parameters borrow cleanly by default (matching all
  other non-primitive parameters), while explicit consuming parameters transfer
  ownership and allow moving out of the parameter inside the callee.

### Iterative mutable cursor rebinding

* **Status**: Needs design.
* **Priority**: `P2` — Helpful for iterative linked-structure traversal without
  recursion depth limits, but requires loop-carried re-borrow graph tracking;
  recursive `impl` traversal and indexed arrays remain practical workarounds in
  the short term.
* **Context**: Walking a mutable linked structure iteratively with `if var nxt
  ?= curr.next { curr = nxt; }` is rejected because `curr` remains frozen while
  `nxt` is live. Today, callers use recursive helper methods (such as
  `node.append(new_node)` on `proto ListNode`) instead of an iterative cursor
  loop, which can hit stack depth limits on very long chains.
* **Decision**: Defer iterative cursor re-borrowing until NLL borrow-graph
  tracking is extended for loop-carried re-borrows (alongside multi-source
  borrows). Document recursive `impl` traversal and indexed arrays as the
  recommended patterns in the meantime.

### Ternary scoped `let` borrows

* **Status**: Needs design.
* **Priority**: `P1` — Eliminates pointless `copy` boilerplate on read-only
  conditional selection (`let chosen = cond ? configs[0] : fallback;`). Pure
  frontend multi-source borrow tracking; MIR `Borrow` locals already accept
  pointers assigned from multiple CFG branches.
* **Context**: `let chosen = cond ? configs[0] : fallback;` currently requires
  an explicit `copy` on non-trivial structs because scoped local borrows only
  track a single lvalue root.
* **Decision**: Conceptually aligned with scope-bound exclusivity for read-only
  `let` borrows (freezing both arms until `chosen`'s last use and lowering to a
  `const T*` natively), but requires extending `VariableSymbol` to track
  multiple borrow sources, freeze entries, and arena lineages. Defer until
  multi-source borrow tracking is designed alongside `match` expressions.

### Dynamic pairwise mutable collection access

* **Status**: Needs design.
* **Priority**: `P1` — Unlocks standard simulation, physics, and pairwise
  entity loops (`for j in range(i + 1, n)` / `if i != j`) naturally with zero
  runtime overhead, no new collection APIs, and zero native backend changes
  (pure frontend flow-sensitive index narrowing).
* **Context**: Sapphire permits simultaneous mutable borrows of provably
  distinct compile-time constant indices (`players[0], players[1]`,
  `scores["a"], scores["b"]`) and provides `arr.swap(i, j)` for swapping two
  dynamic indices. However, non-swap pairwise mutations at runtime indices
  (such as `resolve_collision(bodies[i], bodies[j])` or `transfer(accounts[i],
  accounts[j])`) are rejected by static call-site exclusivity because `i` and
  `j` might be equal at runtime.
* **Options evaluated**:
  1. **Status quo in `0.1.0` (no new collection API)**: Use `arr.swap(i, j)`
     for swaps, pass `(i, j, var arr)` into helper functions with an explicit
     `if i == j` guard, or pass `copy arr[j]` when one side is read-only. Zero
     API or compiler surface added; mildly verbose for N-body physics or
     pairwise entity interaction loops.
  2. **Flow-sensitive `if i != j` / `i < j` index narrowing (preferred future
     direction)**: Track simple index inequality facts (`i != j`, `i < j`,
     `j > i`) across `if` / `guard` branches and nested `for j in range(i + 1,
     n)` loops (where neither index variable is mutated before the call).
     Allows writing `resolve_collision(bodies[i], bodies[j])` naturally with
     zero runtime overhead and zero new standard-library methods, while
     preserving lifetime-annotation-free syntax.
  3. **Scoped runtime-checked callback (`arr.with_pair_mut(i, j, (var a, var b)
     -> ...)`)**: Panics if `i == j` or out of bounds, freezes `arr` during the
     callback, and yields two mutable references without escaping. Deferred for
     now to avoid expanding the built-in `Array` method surface unnecessarily.
  4. **Rejected — lifetime-annotated slice splits (`split_at_mut`)**: Returning
     disjoint mutable sub-slices requires explicit lifetime relationships
     between the returned views and the parent array, contradicting Sapphire's
     lifetime-annotation-free memory model.
* **Decision**: Keep the `0.1.0` status quo (combined with constant-index
  disjointness and `arr.swap(i, j)`) for now without adding a new `Array`
  method. Revisit flow-sensitive `if i != j` / `range(i + 1, n)` narrowing
  first if real-world workloads show frequent friction.

### Branch-aware `if` and `else` NLL unfreezing

* **Status**: Ready.
* **Priority**: `P0` — Eliminates one of the most surprising false-positive
  scope-bound exclusivity rejections (`let b = a; if cond { a.x = 2; } else {
  print(b.x); }`). Pure frontend NLL improvement with high daily DX payoff and
  zero MIR or native backend changes.
* **Context**: In `0.1`, non-lexical lifetime (NLL) unfreezing tracks last use
  by linear statement index in a block plus terminating-branch unfreezing
  (`if cond { m.remove(k); return; }`). As a result, a non-terminating branch
  that does not use a scoped borrow (`let b = a; if cond { a.x = 2; } else {
  print(b.x); }`) still sees `a` as frozen because `b` is referenced in the
  sibling `else` branch.
* **Decision**: Extend NLL freeze tracking to be branch-aware across
  non-terminating `if` / `else` and `match` arms so a borrow used only in one
  arm does not freeze mutations in disjoint sibling arms.

### Field-path closure capture aliasing and local constant index disjointness

* **Status**: Ready.
* **Priority**: `P0` — Small, surgical pure-frontend precision fixes that
  remove frustrating false-positive aliasing rejections (`apply(p.b, () ->
  p.a)` and `f(arr[i], arr[j])` with immutable local indices) with zero MIR or
  native backend changes.
* **Context**: Two localized precision gaps remain in `0.1` call-site
  exclusivity:
  * **Closure capture granularity**: Passing a closure that reads `p.a`
    alongside a mutable argument `p.b` (`apply(p.b, () -> p.a)`) is currently
    rejected because closure-capture aliasing records the whole root `p` rather
    than disjoint field paths (`p.a`).
  * **Local constant indices**: Constant-index disjointness (`arr[0], arr[1]`)
    currently recognizes literals, enum keys, and module-level `let` constants,
    but not local immutable bindings (`let i = 0; let j = 1;`).
* **Decision**: Track captured field paths in closure-capture metadata and
  propagate immutable local constant initializers in constant-index
  disjointness checks as low-risk post-`0.1` compiler precision improvements.

## Collections and standard library

### First-class `Set` collection

* **Status**: Ready.
* **Priority**: `P1` — Everyday collection gap currently worked around with
  `[K: bool]` maps; pairs naturally with value-type struct keys (`P1`) for
  clean graph, grid, and deduplication code. Moderate, well-scoped native
  backend work (`MirType::Set` or thin `SpMap<T, Void>` backing plus `Set.*`
  intrinsics).
* **Context**: Without a built-in set type, deduplication and membership tests
  rely on `[String: bool]` or `[int: bool]` maps, obscuring intent and omitting
  set algebra.
* **Decision**: Add `Set<T>` with the same key constraints, `for-in` iteration
  freeze, and scope-bound exclusivity rules as `[K: V]`, lowering to Python
  `set`, Lua `{ [k] = true }`, and a contiguous hash set in the native backend.
* **Core API**: `.add(v)`, `.remove(v)`, `.contains(v)`, `.size()`, `.empty()`,
  `.clear()`, and concise set-algebra methods **`.union(other)`**,
  **`.intersect(other)`**, and **`.diff(other)`**.
* **Rejected syntax**: Do **not** add `{T}` type or literal syntax—curly braces
  are already overloaded across blocks, map literals (`{k: v}`), struct
  literals (`Point { x = 1 }`), and `export { ... }`. Use `Set<T>` with
  explicit constructors (`Set<T>()`, `Set([...])`).

### In-place mutating filter

* **Status**: Under evaluation.
* **Priority**: `P2` — Rejected as a separate `retain_mut` method name;
  optionally allowing `(var item: T) -> bool` on `filter(..., in_place = true)`
  is low-risk pure-frontend polish (already lowered as an inline MIR loop),
  though two passes remain clear and safe today.
* **Context**: `[T].filter(fn, in_place = true)` already works on owned
  `var [T]` arrays (including structs, `proto` handles, and move-only types),
  but its callback currently receives elements as immutable const-ref
  `(T) -> bool`, preventing single-pass mutation and filtering.
* **Decision**: Do not introduce a Rust-style `retain_mut` name that breaks
  Sapphire's uniform `in_place = true` API convention (`map`, `filter`,
  `reverse`, `sort`). Two passes (`for var item in arr` followed by
  `arr.filter(..., in_place = true)`) remain clear and safe; if single-pass
  mutation proves necessary, extend `.filter(..., in_place = true)` to accept
  `(var item: T) -> bool` callbacks while keeping container freeze enforced.

### Seedable random number generator

* **Status**: Ready.
* **Priority**: `P1` — High practical value for games, simulations, and
  reproducible property tests across Python, Lua, and native AOT with minimal
  implementation cost (pure `.sp` or thin deterministic `StdRandom.*`
  intrinsics).
* **Context**: Games, simulations, and property tests benefit from a
  cross-backend pseudorandom number generator (`std.random`).
* **Decision**: Add a seedable, deterministic `random.Rng(seed = ...)` struct
  rather than module-global mutable state—respecting Sapphire's module-global
  reentrancy rules and keeping tests reproducible. The chosen algorithm must
  produce identical sequences across Lua 5.1's 53-bit `double` numbers and
  Python's arbitrary-precision integers.

### Expanded math trigonometry and numeric helpers

* **Status**: Needs design.
* **Priority**: `P1` — Frequently needed in games, graphics, and simulations
  (`sin`, `cos`, `atan2`, `PI`, `clamp`, `round`, `lerp`), with trivial native
  backend cost (thin `StdMath.*` wrappers in `sapphire-runtime`).
* **Context**: In `0.1.0`, `std.math` provides nine core numeric functions
  (`abs`, `sqrt`, `min`, `max`, `safe_div`, `log`, `pow`, `ceil`, `floor`).
  Game development (including Love2D projects) and simulations routinely need
  trigonometry (`sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `atan2`),
  constants (`PI`, `TAU`, `E`), and common helpers (`clamp`, `round`, `trunc`,
  `lerp`).
* **Design questions to resolve**:
  * **Minimal core surface vs. bloat**: Decide which functions and constants
    belong in `std.math` versus user-space helpers.
  * **Generic `<T>` vs. `float` signatures**: Determine whether `clamp` and
    `round`/`trunc` stay generic over `int`/`float` while trig functions and
    `lerp` accept `float` directly.
  * **Domain and non-finite semantics**: Align out-of-domain inputs (for
    example, `asin`/`acos` outside `[-1, 1]`) and `NaN`/`±Inf` handling with
    Sapphire's fail-fast / optional conventions (`math.sqrt` returning `float?`
    vs. `math.ceil`/`floor` panicking on non-finite or out-of-range values).
  * **Cross-backend parity**: Guarantee consistent rounding tie-breaking and
    edge-case behavior across Python, Lua 5.1/LuaJIT, and the planned native
    backend.

### Directory and path utilities

* **Status**: Needs design.
* **Priority**: `P1` — Essential for CLI tools, build scripts, and real-world
  file processing; pure lexical `std.path` needs zero backend changes and
  native `std.fs` directory helpers wrap Rust's `std::fs` directly (most design
  effort is plain Lua 5.1 portability).
* **Context**: `std.fs` in `0.1.0` supports whole-file `read_file`,
  `write_file`, `remove_file`, and `exists`, but provides no directory
  operations (`mkdir`, `list_dir`, `is_dir`, `remove_dir`) or path manipulation
  utilities (`join`, `basename`, `dirname`, `extension`, `normalize`).
* **Design questions to resolve**:
  * **Module split**: Decide whether pure lexical path helpers live in a
    dedicated `std.path` module (usable anywhere, including browser/sandboxed
    hosts) while OS-backed directory operations extend `std.fs`.
  * **Plain Lua 5.1 portability**: Standard Lua 5.1 ships no built-in directory
    traversal or `mkdir` primitives outside Love2D (`love.filesystem`) or
    LuaJIT FFI. Design a portable strategy across Linux, macOS, and Windows
    without introducing shell-injection risks or silently diverging from Python
    and native AOT semantics.
  * **Error and return conventions**: Keep failure reporting explicit without
    exceptions (for example, `list_dir(path): [String]?` and
    `mkdir(path): bool`) and specify symlink, trailing-slash, and Windows
    separator (`\` vs. `/`) behavior.

### JSON and structured serialization

* **Status**: Needs design.
* **Priority**: `P1` — High-demand standard library primitive for game save
  files, level/asset definitions, configuration files, and CLI/web tooling
  across Python, Lua, and native targets without external host dependencies.
* **Context**: Sapphire's compact `0.1` standard library includes file I/O
  (`std.fs`) and UTF-8 helpers (`std.utf8`), but provides no built-in JSON
  parser or encoder. Today users either write ad-hoc parsers in `.sp` or bind
  host-specific libraries (`json` in Python, third-party Lua JSON modules) that
  break cross-backend portability.
* **Design questions to resolve**:
  * **Dynamic value representation**: Decide whether `std.json` represents
    arbitrary parsed JSON via an opaque `JsonValue` struct with typed accessors
    (`as_int()`, `as_string()`, `get(key)`) or waits for / migrates onto
    [Tagged sum types (`union`)](#tagged-sum-types-union) for exhaustive
    `match`-based inspection.
  * **Exception-free parse errors**: Return structured parse failures without
    throwable exceptions (for example, `JsonValue?, JsonError` multiple return
    values or a `union` result with line/column diagnostics).
  * **Typed struct serialization without runtime reflection**: Evaluate opt-in
    serialization traits or compile-time codec generation for plain `struct`s
    and `enum`s while keeping Sapphire free of hidden runtime reflection
    metadata.
  * **Cross-backend parity**: Guarantee identical UTF-8 string escaping,
    integer vs. floating-point formatting, and fail-fast/error handling for
    non-finite numbers (`NaN`/`Inf`) across Python, Lua, and native LLVM.

### URL parser module

* **Status**: **Rejected**.
* **Priority**: `—` (Rejected) — Out of scope for the compact core standard
  library; use `@extern` host bindings or a user-space `.sp` module.
* **Context**: Service prototypes sometimes parse URLs (`std.net.url`) into
  structured fields.
* **Decision**: Sapphire intentionally ships a compact standard library and
  relies on `@extern` bindings for host ecosystem libraries
  ([Core design ideas](design.md#deliberate-omissions-and-trade-offs)).
  RFC 3986 / WHATWG URL parsing is edge-case-heavy and out of scope before core
  primitives such as JSON/serialization and path utilities land. Use `@extern`
  host bindings or a user-space `.sp` module.

### Sub-second `std.time.now()` on Lua 5.1

* **Status**: Needs design.
* **Priority**: `P2` — Targeted Lua 5.1 fidelity improvement for profiling and
  benchmarking outside Love2D; Python and the native Rust runtime already
  report sub-second timestamps.
* **Context**: Under plain Lua 5.1 (outside Love2D), `std.time.now()` falls
  back to `os.time()`, which has 1-second resolution, whereas Python's
  `time.time()` reports sub-millisecond timestamps.
* **Decision**: Evaluate optional high-resolution clock fallbacks (such as
  LuaJIT FFI `clock_gettime` or a dedicated monotonic timer helper) post-0.1
  while keeping standard Lua 5.1 compatibility intact.

## Syntax, formatting, and tooling

### Trailing commas in call argument lists

* **Status**: **Rejected**.
* **Priority**: `—` (Rejected) — Intentionally omitted to keep call-site
  grammar unambiguous and visually distinct from data literals.
* **Context**: Struct literals (`Point { x = 1, }`) and collection literals
  (`[1, 2,]`) permit trailing commas, whereas function and method call argument
  lists (`foo(a = 1, b = 2)`) do not.
* **Decision**: Intentionally omit trailing commas in function and method call
  argument lists to keep call-site grammar unambiguous and visually distinct
  from data literals.

### F-string format specifiers

* **Status**: **Rejected**.
* **Priority**: `—` (Rejected) — Avoids embedding a formatting mini-language
  that diverges across Python, Lua 5.1, and native AOT.
* **Context**: Formatting floating-point values in f-strings (for example,
  `f"{elapsed:.2f}ms"`) is common in Python.
* **Decision**: Keep f-strings simple (`{expr}` interpolation only) with no
  embedded formatting mini-language, avoiding cross-backend format-specifier
  divergence across Python, Lua 5.1, and native AOT.

### CLI argument passthrough in `sapphire run`

* **Status**: Ready.
* **Priority**: `P1` — Quick, high-convenience CLI ergonomics win for writing
  and testing scripts (`sapphire run file.sp -- <args...>`) without manual
  build-and-invoke steps; pure CLI driver work with zero language or MIR
  impact.
* **Context**: `sapphire run file.sp` currently accepts only compiler/runner
  options and cannot forward script arguments after `--` into `std.os.args()`,
  requiring `sapphire build` plus manual `python3`/`lua` invocation to test
  CLI flags.
* **Decision**: Evaluate adding `sapphire run file.sp -- <script args...>`
  passthrough in a post-0.1 CLI release.

### Project manifest and package management

* **Status**: Needs design.
* **Priority**: `P2` — Foundational tooling and ecosystem milestone enabling
  multi-package workspaces, declarative build-target presets, and native linker
  configuration (a prerequisite for
  [Native C ABI interoperability](#native-c-abi-interoperability)) with zero
  MIR or runtime changes.
* **Context**: Today `sapphire` resolves imports relative to the entry file or
  repository root and requires passing target, output, and release flags on
  every CLI invocation. Multi-module games, reusable libraries, and native C
  library bindings need a declarative project manifest (`sapphire.toml`) so
  builds, tests, and editor tooling share one source of truth.
* **Design questions to resolve**:
  * **Manifest schema (`sapphire.toml`)**: Specify package metadata (name,
    version, edition/compiler constraint), source roots, binary/library entry
    points, default target (`python`, `lua`, `love2d`, `native`), and build
    profiles (`dev`, `release`).
  * **Workspaces and dependency resolution**: Start with deterministic local
    path dependencies, workspace members, and a lockfile (`sapphire.lock`)
    before layering in git or registry packages so imports stay reproducible
    without complex implicit search paths.
  * **Native linker and binding configuration**: Define how native builds
    declare linked system libraries, library search paths, and platform-scoped
    linker flags (for example, linking `SDL3` or `sqlite3` on Linux, macOS, and
    Windows).
  * **CLI and LSP integration**: Make `sapphire build`, `sapphire run`,
    `sapphire test`, `sapphire check`, and `sapphire lsp` discover
    `sapphire.toml` automatically so zero-flag project workflows work across
    terminals and IDEs.

## Concurrency and runtime

### Open-boundary dynamic trait objects

* **Status**: Needs design.
* **Priority**: `P3` — Needed only for separate compilation units and dynamic
  plugin boundaries in Phase 2; closed-world monomorphization and `TraitUnion`
  cover single-program polymorphism today. MIR schema stubs (`DynamicTrait`,
  `MakeDynamicTrait`) are already wired, leaving vtable and fat-pointer
  lowering in `sapphire-llvm` for Phase 2.
* **Context**: In Sapphire's closed-world model, direct trait parameters
  monomorphize and `[Trait]` collections lower to closed tagged unions with zero
  vtables. Crossing separate compilation units or dynamic shared libraries
  (`.so`/`.dylib`) where the full set of implementors is unknown at compile time
  requires an explicit opt-in dynamic dispatch boundary.
* **Decision**: Reserve virtual method tables strictly for an explicit
  `Dynamic<Trait>` wrapper in the native AOT compiler—a 2-word fat pointer
  (data pointer + static immutable vtable pointer) that auto-forwards trait
  methods across ABI/plugin boundaries without introducing implicit vtables
  anywhere else in the language. To remain lifetime-annotation-free and
  use-after-free-free:
  * **Scoped borrow form (`Dynamic(local_value)`)**: Treated as a strictly
    **non-escaping borrow** tied to `local_value`'s lexical scope and LIFO
    lifetime (cannot be returned, stored in outer scopes, or outlive the
    source binding).
  * **Escaping / stored form (`Dynamic(move ref_val)` or
    `Dynamic(shared_ref.share())`)**: Long-lived dynamic trait objects stored
    in collections or crossing plugin boundaries must be heap-owned via unique
    `Ref<T>` or `SharedRef<T>` so the backing allocation outlives the call
    frame.

### Share-nothing isolate concurrency

* **Status**: Needs design.
* **Priority**: `P3` — High long-term value for multi-core service workloads,
  but intentionally deferred to Phase 2 because it requires a dedicated native
  runtime subsystem (threads, channels, and `Send`-like transferability checks)
  with no clean Python or single-threaded Lua 5.1 equivalent.
* **Context**: Parallel fan-out/fan-in patterns (`isolate.map`) are desirable
  for service workloads.
* **Decision**: [SPEC.md](SPEC.md#concurrency-and-thread-isolation-model) and
  [Roadmap and native backend](roadmap.md#share-nothing-isolate-concurrency)
  deliberately tie share-nothing isolates to the native AOT runtime. Shipping
  an isolate API on Python or single-threaded Lua 5.1 now would produce either
  a sequential shim or a leaky host-specific abstraction and risk locking in
  the wrong concurrency primitive before the native runtime exists. When
  implemented in Phase 2, channel transfers must enforce the `Send`-like
  transferability rule in [SPEC.md](SPEC.md#concurrency-and-thread-isolation-model),
  rejecting any value or `Ref<T>` payload that transitively contains an
  `Arena`, `proto`, `SharedRef<T>`, `WeakRef<T>`, `Coroutine<T>`, or escaping
  closure capturing isolate-local state.

## Native interoperability

### Native C ABI interoperability

* **Status**: Needs design.
* **Priority**: `P3` — Critical for Phase 2 native ecosystem adoption (SDL3,
  Vulkan, SQLite, C shims), but requires substantial coordinated work across
  the frontend, MIR schema (building on
  [Fixed-width numeric types](#fixed-width-numeric-types), plus raw pointers,
  `@repr("C")`, and C function pointers), `sapphire-llvm`, and
  [Project manifest and package management](#project-manifest-and-package-management)
  linker configuration.
* **Context**: Today's `@extern` and `@export` annotations
  ([Host interop & Love2D](host_interop.md),
  [SPEC.md](SPEC.md#host-runtime-interoperability-and-annotations)) target
  dynamic host runtimes (Lua globals and Python modules): `@extern` attaches to
  typed variable declarations (`@extern var love: LoveEngine;`), `@export`
  renames exported callbacks or trait methods, and top-level `func`
  declarations require a body. The Phase 2 native backend
  ([Roadmap and native backend](roadmap.md#c-abi-interoperability-and-standalone-targets))
  aims to bind directly to C libraries (such as SDL3, Vulkan, GLFW, SQLite,
  FMOD Core, or C shims over C++ engines and middleware like Godot GDExtension,
  `joltc`, and `cimgui`) without glue layers.
* **What already translates cleanly**:
  * **`@export("symbol")` on top-level functions**: Maps directly to emitting
    unmangled `extern "C"` symbols for native engine callbacks and plugin entry
    points.
  * **Trait namespaces and `@export("c_name")` aliasing**: Group C library
    functions under a Sapphire namespace, expose typed overloads over one C
    symbol, and model opaque C handles (`SDL_Window*`, `sqlite3*`).
  * **Parameter conventions**: Default const-ref parameters map naturally to
    `const T*`, and `var` parameters map to mutable `T*` out-parameters or
    in-place struct pointers.
* **Required language and compiler changes** (to design in Phase 2):
  1. **Bodyless `@extern` function and library declarations**: Extend the
     grammar to allow bodyless external C declarations (either module-level
     `@extern("SDL_Init") func sdl_init(flags: u32): i32;` or an
     `@extern("SDL3")` trait/namespace whose bodyless `static func` members
     bind directly to linker symbols), alongside calling-convention metadata
     (such as `"C"`) and library link configuration in `sapphire.toml`.
  2. **C ABI scalar aliases and string bridging**: Build on
     [Fixed-width numeric types](#fixed-width-numeric-types) with platform C
     ABI aliases (`c_int`, `c_char`, `c_long`, `c_size_t`) and explicit
     conversion between immutable UTF-8 `String` and null-terminated C strings
     (`CStr`).
  3. **Raw and opaque pointer types**: Add explicit non-owning pointer types
     (such as `RawPtr<T>`, `ConstRawPtr<T>`, and `OpaquePtr`, nullable via
     `?`) for C pointers, byte buffers, and opaque handles without overloading
     owned `Ref<T>` or lexical `Arena` handles.
  4. **Guaranteed C struct layout (`@repr("C")`)**: Because the native backend
     may reorder ordinary struct fields to minimize alignment padding
     ([Roadmap and native backend](roadmap.md#unboxed-stack-layout-and-guaranteed-rvo)),
     structs crossing the C ABI require an opt-in layout annotation
     (`@repr("C")`, and optionally `@packed` or explicit alignment) preserving
     C field order and ABI padding.
  5. **Non-capturing C function pointers**: Support passing stateless,
     non-capturing Sapphire functions as plain C function pointers (with C
     calling convention) for callback APIs (`qsort`, timer/audio hooks,
     custom allocators), distinct from capturing Sapphire closures.
  6. **Explicit FFI safety boundary**: Foreign C calls can violate nullability,
     scope-bound exclusivity, immutability, and arena-escape invariants.
     Establish a clear trust boundary—either explicit `unsafe` blocks/functions
     or restricting raw FFI calls to dedicated `@extern` binding modules—so
     application code stays memory-safe and wraps C resources behind RAII
     `__del__()` structs.
  7. **C-specific edge cases**: Decide how to handle C variadic functions
     (e.g. `printf`, `ioctl`—likely restricted to `@extern` declarations or
     fixed-arity wrappers) and C preprocessor macros/constants (typically
     surfaced via generated bindings or small companion headers).
  8. **C-header binding generation (exploration, e.g. SDL3)**: Explore
     automated binding generation from C headers (emitting Sapphire `@extern`
     declarations, `@repr("C")` structs, enums, and macro constants) using a
     large real-world C library such as **SDL3** as a concrete validation
     target so developers do not have to hand-maintain thousands of C bindings.
* **Non-goal — direct C++ ABI interoperability**: Do **not** attempt direct
  C++ ABI binding (templates, header-only inline methods, platform-specific
  name mangling, overloads, virtual/multiple inheritance layouts, C++
  copy/move constructors, or unwinding C++ exceptions across FFI frames), which
  effectively requires embedding a C++ compiler frontend such as Clang.
  Interoperate with C++ libraries and engines through flat C APIs or thin
  `extern "C"` shims.
* **Decision**: Keep `@extern` and `@export` scoped to Lua and Python host
  interoperability during `0.1.x`, and revisit these extensions in a dedicated
  Phase 2 design once the native Rust/LLVM compiler architecture and project
  manifest (`sapphire.toml`) are established.

### Native platform targets and debug info

* **Status**: Needs design.
* **Priority**: `P3` — Essential for shipping standalone native applications
  and games commercially beyond 64-bit Unix (Linux x86\_64 and macOS ARM64),
  requiring target-aware layout/ABI lowering and debug-info emission in
  `sapphire-llvm` and `sapphire-runtime`.
* **Context**: The Stage 1 native backend ([Native compiler](native_compiler.md))
  hardcodes 64-bit Unix **LP64** struct layout and ABI assumptions, emits
  textual LLVM 18 IR without source-level debug metadata, and shells out to
  `clang` without cross-language link-time optimization (LTO). Commercial
  desktop and web game distribution requires first-class Windows x64 binaries,
  WebAssembly builds, and step-through native debugging.
* **Design questions to resolve**:
  * **Windows x64 (LLP64) and target-aware layouts**: Replace hardcoded LP64
    layout calculations in `compiler/sapphire-llvm/layout.rs` and manual
    `sapphire-runtime` `declare` signatures with target-triple data layouts
    and cross-OS struct-by-value calling conventions (Windows x64 ABI alongside
    System V AMD64 and AAPCS64), validated in cross-OS CI.
  * **WebAssembly (`wasm32`) via LLVM**: Support emitting `wasm32` targets
    paired with a WASI / browser-compatible subset of `sapphire-runtime` for
    web game exports and zero-Python playground execution.
  * **Native debug info (DWARF and PDB)**: Emit LLVM debug metadata (`!dbg`,
    `DICompileUnit`, `DISubprogram`, `DILocalVariable`) so `lldb`/`gdb` (DWARF
    on Linux and macOS) and Windows debuggers (CodeView/PDB) step through `.sp`
    source lines and inspect local variables.
  * **In-process LLVM and cross-language LTO**: Evaluate optional in-process
    LLVM emission (`inkwell`) and LTO across `libsapphire_runtime.a` to reduce
    incremental native compile latency and inline hot `SpString`/`SpMap`
    runtime calls.

### Flat hash-table `SpMap` and opt-in ordered maps

* **Status**: Needs design.
* **Priority**: `P2` — Improves cache locality and lookup throughput for
  native `[K: V]` maps while keeping the language specification aligned with
  unspecified default iteration order.
* **Context**: [Language specification](SPEC.md#backend-defined-behaviors)
  specifies that `[K: V]` iteration order is unspecified across backends
  (Python 3.7+ is insertion-ordered, Lua 5.1/LuaJIT is hash-bucket order). The
  initial native `SpMap` runtime uses a PEP-468-style compact entry array plus
  separate index table with per-process randomized SipHash-1-3.
* **Proposal**:
  1. Refactor default `[K: V]` native storage to a flat SwissTable-style open
     addressing table (akin to `absl::flat_hash_map` / `hashbrown`) with
     SIMD-friendly control bytes and randomized hashing for faster lookups and
     fewer indirections when insertion order is not required.
  2. When deterministic insertion order is desired, evaluate an explicit
     constructor option (e.g., `Map<K, V>(ordered = true)` defaulting to
     `ordered = false`) or a dedicated `OrderedMap<K, V>` type backed by the
     compact index-table representation.
* **Decision**: Retain the randomized SipHash-1-3 PEP-468 `SpMap` for `0.1.x`
  stability and revisit the flat SwissTable backend + opt-in `ordered` API in
  a dedicated Phase 2 runtime RFC.
