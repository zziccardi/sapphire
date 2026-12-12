# Language proposals and design decisions

This page tracks evaluated post-`0.1` language, standard library, and ergonomics
proposals along with their current verdicts grounded in Sapphire's core design
principles ([Core design ideas](design.md) and
[Language specification](SPEC.md)). Recording rejected and deferred decisions
here prevents duplicated RFC work and clarifies what belongs in `0.1.x`,
post-`0.1`, or the Phase 2 native AOT compiler.

## Summary of verdicts

| Proposal | Status | Target phase |
| :--- | :--- | :--- |
| [Generic trait bounds](#generic-trait-bounds) | Approved (needs RFC) | Post-0.1 |
| [Operator overloading](#operator-overloading) | Deferred (not planned) | Post-0.1 (if revisited) |
| [Typed tagged unions and `Result<T, E>`](#typed-tagged-unions-and-result) | Proposal (uncommitted) | Post-0.1 |
| [Value-type struct map and set keys](#value-type-struct-map-and-set-keys) | Deferred (needs RFC) | Post-0.1 |
| [Composite tuple map keys](#composite-tuple-map-keys) | Rejected | Never |
| [Optional ownership extraction (`opt.take()`)](#optional-ownership-extraction-opttake) | Approved (needs RFC) | Post-0.1 |
| [Static partial field moves and move-only local borrows](#static-partial-field-moves-and-move-only-local-borrows) | Deferred (needs RFC) | Post-0.1 |
| [Escaping closure value and move captures](#escaping-closure-value-and-move-captures) | Proposal (needs RFC) | Post-0.1 |
| [Non-owning `Ref<T>` borrows in function parameters](#non-owning-reft-borrows-in-function-parameters) | Proposal (uncommitted) | Post-0.1 |
| [Iterative mutable cursor rebinding](#iterative-mutable-cursor-rebinding) | Deferred | Ergonomics backlog |
| [Ternary scoped `let` borrows](#ternary-scoped-let-borrows) | Deferred | Ergonomics backlog |
| [Dynamic pairwise mutable collection access](#dynamic-pairwise-mutable-collection-access) | Proposal (uncommitted) | Ergonomics backlog |
| [First-class `Set<T>` collection](#first-class-set-collection) | Approved | Post-0.1 |
| [In-place mutating filter (`retain_mut`)](#in-place-mutating-filter) | Rejected as new method | Optional polish |
| [`std.random` seedable PRNG](#seedable-random-number-generator) | Approved | `0.1.x` candidate |
| [`std.net.url` parser](#url-parser-module) | Rejected for `0.1.x` stdlib | User-space / `@extern` |
| [Share-nothing isolate concurrency](#share-nothing-isolate-concurrency) | Deferred | Phase 2 (Native AOT) |
| [Native C ABI interoperability](#native-c-abi-interoperability) | Proposal (needs RFC) | Phase 2 (Native AOT) |

## Type system and generics

### Generic trait bounds

* **Status**: Approved (post-0.1, needs dedicated RFC).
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

### Operator overloading

* **Status**: Deferred (not planned for `0.1.x`; dunder-based if revisited).
* **Context**: Vector and matrix math in games or simulations (for example,
  `pos + vel * dt`) is the main motivation for user-defined operator
  overloading. However, Sapphire prioritizes syntactic predictability—ensuring
  operators like `+` or `*` do not hide unexpected allocations or side
  effects—and explicit named methods (such as `v1.add(v2)`) already dispatch
  statically with zero overhead.
* **Decision**: Omit general operator overloading for now and keep explicit
  named methods as the idiomatic pattern for struct math. Structural equality
  (`==`) on plain value structs is tracked separately as a prerequisite for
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

### Typed tagged unions and `Result`

* **Status**: Proposal (post-0.1, uncommitted).
* **Context**: Optionals (`T?`) and multiple return values (`T?, ErrorCode`)
  handle common fallible functions without throwable exceptions, while rich
  error payloads motivate algebraic sum types such as `Result<T, E>`.
* **Decision**: Neither `Result<T, E>` nor payload enums are committed yet.
  Current design direction leans toward **general typed tagged unions** rather
  than hard-coding only a special-cased `Result<T, E>` type. Because tagged
  unions cut across grammar, `match`/`guard` destructuring, RAII drop flags per
  active variant, arena escape analysis, recursive layout checks, and
  LuaJIT-friendly lowering, they remain a post-0.1 design milestone.

### Value-type struct map and set keys

* **Status**: Deferred (needs dedicated RFC).
* **Context**: Using small named value structs as map/set keys avoids manual
  string formatting (`f"{a}:{b}"`) and delimiter-collision hazards.
* **Decision**: Viable for post-0.1 exploration, but blocked on three
  prerequisites that must be specified together:
  1. **Structural equality (`==`) on structs**: Formalize value equality rules
     (including `__init__`-encapsulated structs and `float`/`NaN` fields).
  2. **Key immutability**: Restrict hashable struct keys to all-`let` keyable
     fields (or immutable copies) so keys cannot mutate inside a map.
  3. **Lua lowering cost**: Lua tables hash table keys by reference identity,
     so value-struct keys require either canonical serialization or a custom
     Lua hash-table runtime without regressing LuaJIT trace performance.

### Composite tuple map keys

* **Status**: **Rejected**.
* **Context**: Map keys are currently limited to `String`, `int`, and `enum`,
  prompting requests for anonymous tuple keys such as `(int, int)`.
* **Decision**: Directly contradicts
  [Anonymous tuples vs. lightweight named structs](SPEC.md#anonymous-tuples-vs-lightweight-named-structs).
  Sapphire intentionally omits general-purpose anonymous tuples because
  positional indexing (`tuple[0]`) hurts readability and refactor safety. Use
  named structs instead.

## Ownership, borrowing, and smart references

### Optional ownership extraction (`opt.take()`)

* **Status**: Approved (post-0.1, needs dedicated RFC).
* **Context**: Sapphire's `move` operator intentionally accepts only bare
  identifiers (`move x`), disallowing partial field moves such as `move
  self.head` to avoid per-field drop flags and partially moved struct states.
  However, without an atomic extraction primitive on mutable lvalues,
  `Ref<Node>?`-based linked lists (`push_front`, `pop_front`), queues, and BST
  deletions or rotations cannot move a node out of a field while leaving `none`
  (or a replacement value) behind.
* **Decision**: Specify in a post-0.1 RFC a built-in `.take(): T?` method on
  mutable `T?` lvalues (such as `self.head.take()`, covering nested `T??`
  boxing and boxed `var` parameters) alongside a companion `replace(var slot,
  new_val)` swap-out primitive for non-optional fields (including `self.field`
  and structs with `__del__()`). Both preserve whole-struct initialization
  invariants without partially moved states while unlocking idiomatic
  `Ref<T>`-owned recursive data structures.

### Static partial field moves and move-only local borrows

* **Status**: Deferred (post-0.1, needs dedicated RFC).
* **Context**: Moving an owned field out of a local non-`__del__` struct (`move
  s.field`) or taking a scoped local borrow of a move-only field (`var inner =
  holder.h;`) is currently disallowed because ownership tracking operates at
  whole-variable granularity and move-only bindings require explicit `move`.
* **Decision**: Defer both to a dedicated post-0.1 RFC so that partial field
  move rules (restricting to non-`__del__` structs, tracking moved fields until
  reassignment or scope exit, and avoiding undefined partially moved states)
  and scoped local borrows of move-only lvalues can be designed cleanly without
  complicating `0.1` drop flags or scope-bound exclusivity.

### Escaping closure value and move captures

* **Status**: Proposal (post-0.1, needs dedicated RFC).
* **Context**: Today, escaping closures may capture immutable Tier 1 `let`
  values (`int`, `float`, `bool`, `String`, `enum`, `Range`) and
  `SharedRef<T>`/`WeakRef<T>` handles by value, while capturing owned non-RAII
  structs or dynamic collections (`Point`, `[int]`, `[K: V]`) or `var`
  primitives is rejected with `E_BORROW_ESCAPE`.
* **Decision**: Evaluate explicit capture semantics in a post-0.1 RFC to allow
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

* **Status**: Proposal (post-0.1, uncommitted).
* **Context**: `Ref<T>` supports transparent dereferencing for method calls
  (`left_child.insert(value)` borrows the inner `T` as `self`), but passing a
  `Ref<T>` binding to a free function (`func helper(var node: Ref<T>)`) is
  currently rejected as a by-value transfer of a move-only type.
* **Decision**: Evaluate allowing either automatic `Ref<T>` dereference
  coercion into `T` / `var T` parameters (mirroring method-call dereferencing)
  or non-owning borrows of `Ref<T>` parameters while reserving ownership
  transfer for explicit `move` arguments. Keep `Ref<T>` move semantics explicit
  at call sites so ownership transfers remain visible.

### Iterative mutable cursor rebinding

* **Status**: Deferred (ergonomics backlog).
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

* **Status**: Deferred (ergonomics backlog).
* **Context**: `let chosen = cond ? configs[0] : fallback;` currently requires
  an explicit `copy` on non-trivial structs because scoped local borrows only
  track a single lvalue root.
* **Decision**: Conceptually aligned with scope-bound exclusivity for read-only
  `let` borrows (freezing both arms until `chosen`'s last use and lowering to a
  `const T*` natively), but requires extending `VariableSymbol` to track
  multiple borrow sources, freeze entries, and arena lineages. Defer until
  multi-source borrow tracking is designed alongside `match` expressions.

### Dynamic pairwise mutable collection access

* **Status**: Proposal (uncommitted, ergonomics backlog).
* **Context**: Sapphire permits simultaneous mutable borrows of provably
  distinct compile-time constant indices (`players[0], players[1]`,
  `scores["a"], scores["b"]`) and provides `arr.swap(i, j)` for swapping two
  dynamic indices. However, non-swap pairwise mutations at runtime indices
  (such as `resolve_collision(bodies[i], bodies[j])` or `transfer(accounts[i],
  accounts[j])`) are rejected by static call-site exclusivity because `i` and
  `j` might be equal at runtime.
* **Options evaluated**:
  1. **Status quo in `0.1.0` (no new collection API)**: Use `arr.swap(i, j)`
     for swaps, pass `(var arr, i, j)` into helper functions with an explicit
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

## Collections and standard library

### First-class `Set` collection

* **Status**: Approved (post-0.1).
* **Context**: Without a built-in set type, deduplication and membership tests
  rely on `[String: bool]` or `[int: bool]` maps, obscuring intent and omitting
  set algebra (`union`, `intersection`, `difference`).
* **Decision**: Add `Set<T>` with the same key constraints, `for-in` iteration
  freeze, and scope-bound exclusivity rules as `[K: V]`, lowering to Python
  `set`, Lua `{ [k] = true }`, and a contiguous hash set in the native backend.
* **Rejected syntax**: Do **not** add `{T}` type or literal syntax—curly braces
  are already overloaded across blocks, map literals (`{k: v}`), struct
  literals (`Point { x = 1 }`), and `export { ... }`. Use `Set<T>` with
  explicit constructors (`Set<T>()`, `Set.from([...])`).

### In-place mutating filter

* **Status**: Rejected as a new `retain_mut` method name.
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

* **Status**: Approved (`0.1.x` candidate).
* **Context**: Games, simulations, and property tests benefit from a
  cross-backend pseudorandom number generator (`std.random`).
* **Decision**: Add a seedable, deterministic `random.Rng(seed = ...)` struct
  rather than module-global mutable state—respecting Sapphire's module-global
  reentrancy rules and keeping tests reproducible. The chosen algorithm must
  produce identical sequences across Lua 5.1's 53-bit `double` numbers and
  Python's arbitrary-precision integers.

### URL parser module

* **Status**: Rejected for `0.1.x` standard library.
* **Context**: Service prototypes sometimes parse URLs (`std.net.url`) into
  structured fields.
* **Decision**: Sapphire intentionally ships a compact standard library and
  relies on `@extern` bindings for host ecosystem libraries
  ([Core design ideas](design.md#deliberate-omissions-and-trade-offs)).
  RFC 3986 / WHATWG URL parsing is edge-case-heavy and out of scope before core
  primitives such as JSON/serialization and path utilities land. Use `@extern`
  host bindings or a user-space `.sp` module.

## Concurrency and runtime

### Share-nothing isolate concurrency

* **Status**: Deferred to Phase 2 (Native AOT backend).
* **Context**: Parallel fan-out/fan-in patterns (`isolate.map`) are desirable
  for service workloads.
* **Decision**: [SPEC.md](SPEC.md) and
  [Roadmap and native backend](roadmap.md#share-nothing-isolate-concurrency)
  deliberately tie share-nothing isolates to the native AOT runtime. Shipping
  an isolate API on Python or single-threaded Lua 5.1 now would produce either
  a sequential shim or a leaky host-specific abstraction and risk locking in
  the wrong concurrency primitive before the native runtime exists.

## Native interoperability

### Native C ABI interoperability

* **Status**: Proposal (Phase 2, needs dedicated RFC once the native AOT
  compiler is built).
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
* **Required language and compiler changes** (to design in a Phase 2 RFC):
  1. **Bodyless `@extern` function and library declarations**: Extend the
     grammar to allow bodyless external C declarations (either module-level
     `@extern("SDL_Init") func sdl_init(flags: u32): i32;` or an
     `@extern("SDL3")` trait/namespace whose bodyless `static func` members
     bind directly to linker symbols), alongside calling-convention metadata
     (such as `"C"`) and library link configuration in `sapphire.toml`.
  2. **Fixed-width C scalar types and string bridging**: Today
     [SPEC.md](SPEC.md#primitive-scalar-types) defines only 64-bit `int`
     (`int64`) and `float` (`float64`) plus immutable UTF-8 `String`. Native C
     interop requires fixed-width numeric types (`i8`/`i16`/`i32`/`i64`,
     `u8`/`u16`/`u32`/`u64`, `f32`/`f64`, `usize`/`isize`, or C ABI aliases
     such as `c_int`/`c_char`) and explicit conversion between `String` and
     null-terminated C strings (`CStr`).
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
* **Non-goal — direct C++ ABI interoperability**: Do **not** attempt direct
  C++ ABI binding (templates, header-only inline methods, platform-specific
  name mangling, overloads, virtual/multiple inheritance layouts, C++
  copy/move constructors, or unwinding C++ exceptions across FFI frames), which
  effectively requires embedding a C++ compiler frontend such as Clang.
  Interoperate with C++ libraries and engines through flat C APIs or thin
  `extern "C"` shims.
* **Decision**: Keep `@extern` and `@export` scoped to Lua and Python host
  interoperability during `0.1.x`, and revisit these extensions in a dedicated
  Phase 2 RFC once the native Rust/LLVM compiler architecture and project
  manifest (`sapphire.toml`) are established.
