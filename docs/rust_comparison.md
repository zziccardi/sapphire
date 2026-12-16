# Sapphire vs. Rust

This document compares Sapphire's architecture and language design with
**Rust**, focusing on memory management, polymorphism, ergonomics, and
compilation model.

## 1. Overview and motivation

Rust demonstrates that compile-time ownership and affine types can provide
memory safety and deterministic performance without garbage collection.
However, mechanisms such as explicit lifetime annotations (`'a`), borrow
checker constraints on cyclic or self-referential structures, the lack of
structural code reuse, and long compilation times can add friction during
development and prototyping.

Sapphire targets a different balance:
* **Lifetime-annotation-free memory safety**: Non-primitives are borrowed by
  constant reference at call sites by default; local `let`/`var` bindings of
  structs and dynamic collections create zero-copy NLL-checked scoped borrows,
  while struct fields and collections store owned values (via implicit
  owning-sink moves, explicit `move`, or explicit `copy`), replacing `'a`
  lifetime annotations with scope-bound exclusivity, scoped borrow/iteration
  freezes, and lexical/LIFO escape checks.
* **Prototyping & dynamic ergonomics**: Opt-in prototypal state delegation
  (`proto` / `clone`) in mutable lexical `Arena`s simplifies mutable graph and
  entity modeling, while `Ref<T>` and deeply read-only `SharedRef<T>` handle
  heap topologies without `Rc<RefCell<T>>` panics.
* **API clarity**: Modern ergonomics such as Swift-style `guard` statements,
  named arguments, and explicit optionals reduce syntactic noise.

## 2. Detailed pain-point analysis

### 2.1 Lifetime annotations (`'a`) and borrow-checker constraints

* **The Rust pain point**:
  Rust requires developers to explicitly annotate references with lifetimes
  (`&'a T`, `<'a, 'b: 'a>`) whenever references cross function boundaries or
  reside inside structs. Adding a borrowed reference can require propagating
  lifetime parameters onto enclosing structs and functions. Additionally, safe
  Rust strictly forbids returning references to data created inside an inner
  block or moving values while borrowed.
* **Sapphire's solution**:
  Sapphire achieves reference safety without lifetime annotations, and
  eliminates several borrow-checker friction points that still affect safe
  Rust:
  1. **Const-reference parameters, scoped local borrows & owned fields**:
     Non-primitive types (`struct`, `Array`, `Map`, `String`, `proto`) are
     passed to functions by **constant reference** by default without `&`
     syntax (`String` is immutable and trivially copyable on local binding).
     Local bindings (`let b = a;` / `var b = a;`) of regular structs and
     dynamic collections create zero-copy NLL-checked scoped local borrows
     (freezing the parent until last use), while struct fields and collections
     always hold owned values rather than stored stack borrows.
  2. **Interprocedural method `self`-field projection (beats Rust's lack of
     view types)**: In safe Rust, calling `self.helper(&self.a)` when
     `helper(&mut self, ...)` only mutates `self.b` fails because `&mut self`
     borrows the entire struct. Sapphire analyzes which fields of `self` each
     `var func` method actually touches, so calling `self.record(item)` while
     holding a borrow from `self.items.get(id)` or `for x in self.items {
     self.add_total(x); }` compiles cleanly whenever the fields are disjoint.
  3. **Call-site exclusivity, NLL unfreezing & collection freezes**: Instead
     of global `'a` lifetime subtyping, Sapphire enforces compile-time
     **scope-bound exclusivity** across member and subscript paths
     (`items.push(items[0])` is rejected), freezes collections during
     `for-in` / `for var` and `.map`/`.filter` iteration, read-freezes
     non-copyable `if let` / `guard let` unwraps, and blocks reentrant
     module-level `var` global aliasing
     ([docs/SPEC.md (Scope-Bound Aliasing Rules)](SPEC.md#scope-bound-aliasing-rules-call-site-reference-exclusivity)).
     Built-in terminating-branch unfreezing and RHS-before-LHS last-use
     relaxation handle Polonius-style early-return patterns
     (`if let v ?= m.get(k) { return v.x; } m[k] = ...;`) and same-container
     re-inserts (`assets["Player"] = elena.share();`) out of the box.
  4. **No `Fn`/`FnMut`/`FnOnce` split & ergonomic local closures**: All
     callables share one function type `(Args) -> Ret`. Non-escaping local
     closures require no trait bounds and permit sequential mutations to
     captured collections between calls (blocking only moves and simultaneous
     call-site aliasing).
  5. **By-value returns with RVO & zero lifetime syntax**: Returning
     references to local stack frames (or escaping stack-capturing
     closures/coroutines) is statically prohibited. Returning structs is done
     by value with **return-value optimization (RVO)** copy elision directly
     into the caller's stack frame on the planned native AOT backend
     ([docs/SPEC.md (Calling Conventions)](SPEC.md#calling-conventions-vs-storage-semantics)),
     with no `'a` lifetime parameters or subtyping anywhere in the language.
  6. **Collection & optional mutation ergonomics**: Sapphire supports in-place
     `for var elem in arr` / `for var k, v in map` loops, in-place
     `if var` / `guard var` borrows over `map.get(k)`, `arr.get(i)`, and
     optional struct fields, compile-time constant-index disjointness
     (`arr[0], arr[1]`, `scores["a"], scores["b"]`, enum keys, and module
     `let` constants), native `arr.swap(i, j)` (including move-only RAII types
     and negative indices), and `arr.filter(fn, in_place = true)` for in-place
     removal.

### 2.2 Graphs, cyclic structures, and self-referential data

* **The Rust pain point**:
  Creating graphs, trees with parent pointers, doubly linked lists, cyclic
  entity structures, or self-referential structs in safe Rust is constrained
  by borrow-checker rules. Managing cycles typically requires reference-counted
  wrappers (`Rc<RefCell<T>>` / `Arc<Mutex<T>>`), index-based arrays, `Pin`, or
  `unsafe` blocks.
* **Sapphire's solution**:
  1. **Opt-in prototypal state delegation (`proto` & `clone`)**: Prototypal
     inheritance allows runtime objects to delegate state to an active
     prototype
     ([docs/SPEC.md (Prototypal State Delegation)](SPEC.md#prototypal-state-delegation-proto-and-clone)).
     Clones dynamically delegate field reads to their prototype, allowing
     state sharing without reference counting or runtime `RefCell` panics.
  2. **Copy-on-Write (CoW) mutation safety**: When a clone mutates a nested
     reference field, Sapphire's runtime automatically intercepts the write,
     recursively materializes and copies each shared link along the mutated
     path on the clone, and applies the mutation—isolating the prototype at
     arbitrary nesting depth. Directional lineage exclusivity prevents mutating
     a base prototype while borrowing one of its clones in the same call.
  3. **Mutable lexical arenas (`var a = Arena()`), self-referential arena
     structs & smart heap references**: Mutable cyclic graphs and `proto`
     instances reside in explicit mutable arenas (`Entity { ... } in
     my_arena`), bulk-freeing in `O(1)` upon scope exit while scope/LIFO escape
     checks prevent dangling references
     ([docs/SPEC.md (Memory Architecture)](SPEC.md#memory-architecture-arenas-and-smart-references)).
     A `struct` can also own a `var arena: Arena;` field alongside sibling
     `proto` fields pointing into `self.arena` (validated via field-order LIFO
     teardown) and be returned by value without `Pin` or `unsafe`. For heap
     lifetimes outliving lexical scopes, `Ref<T>` provides unique ownership
     (with transparent auto-borrowing into `T` / `var T` parameters) and
     `SharedRef<T>` / `WeakRef<T>` provide deeply immutable shared DAG
     topologies.

### 2.3 Structural code reuse and forwarding boilerplate

* **The Rust pain point**:
  Rust intentionally avoids struct inheritance. While this avoids traditional
  OOP fragility, sharing common fields or behavior requires manual composition
  (embedding `struct Base` inside `struct Derived`) followed by writing
  forwarding methods for every method on `Base`.
* **Sapphire's solution**:
  1. **Syntactic delegation (`struct Child: Parent1, Parent2`)**: Sapphire
     permits structural inheritance syntax, but treats it strictly as
     **compile-time syntactic delegation**
     ([docs/SPEC.md (Static Structural Inheritance)](SPEC.md#static-structural-inheritance)).
     The compiler inlines/nests parent layouts and automatically generates
     method-forwarding wrappers.
  2. **Zero runtime dispatch penalty**: Because forwarding is resolved
     statically at compile time, the calls direct-dispatch with no pointer
     chasing, and are prime candidates for full inlining.
  3. **Strict prohibition of up-casting (`Child as Parent`)**: Sapphire
     forbids casting child structs to parent structs. This eliminates object
     slicing, eliminates method-dispatch ambiguities, and prevents accidental
     runtime indirection.

### 2.4 Polymorphism without vtables or object-safety constraints

* **The Rust pain point**:
  Dynamic polymorphism in Rust relies on trait objects (`dyn Trait`), which:
  - Incur vtable lookups and 2-word fat pointer overhead.
  - Suffer from strict "object safety" rules: traits cannot use generics or
    methods returning `Self`.
  - Prevent compiler inlining across dynamic call sites.
* **Sapphire's solution**:
  1. **Monomorphization by default**: Generic structs, functions, and
     implementations are fully monomorphized at compile time with zero runtime
     overhead
     ([docs/SPEC.md (Generics & Parametric Polymorphism)](SPEC.md#generics-and-parametric-polymorphism)).
  2. **Zero-vtable heterogeneous trait collections (`[Trait]`)**: An array
     typed as `[Renderable]` can store any struct implementing `Renderable`
     without vtables or fat pointers
     ([docs/SPEC.md (Traits)](SPEC.md#traits-compile-time-contracts-and-implicit-subtyping)).
     The native compiler synthesizes an internal closed tagged union (sum type)
     with contiguous memory layout and inlinable jump/branch tables to direct
     static function calls. *(In `0.1`, traits implemented by `proto` require
     `@arena_safe`, and move-only structs cannot implement traits yet—see
     [docs/proposals.md (Move-only traits)](proposals.md#move-only-traits).)*
  3. **Data-only dynamic delegation**: Methods on `proto` objects are
     dispatched statically based on concrete type; only state delegation is
     dynamic.

### 2.5 Compilation speed and iteration loops

* **The Rust pain point**:
  Rust's strict type system and compile times (monomorphization cascades and
  LLVM optimization passes) can slow down exploratory iteration. In domains
  like game development or simulations, tweaking logic, balance numbers, or
  component layouts often requires extensive recompilation.
* **Sapphire's solution**:
  1. **Live hot-reloading (`sapphire run --dev`)**: Sapphire natively watches
     source files, performs fast incremental recompilation, patches living
     in-memory prototypes and structs in place, and triggers `@on_reload`
     lifecycle callbacks without resetting runtime application state
     ([docs/SPEC.md (Live Hot-Reloading)](SPEC.md#live-hot-reloading-and-on_reload-lifecycle-hook)).
  2. **High-level expressiveness**:
     - Python-style string interpolation: `f"Player {name} has {hp} HP"`.
     - Named parameters with default values:
       `attack(defender = enemy, bonus = 10)`.
     - Multiple return values with destructuring: `let x, y = get_pos();`.
     - Clean entry point: Executable logic lives in `func main()` (or exported
       host callbacks) with module-level `let` constants evaluated at compile
       time.

### 2.6 Control flow and optional ergonomics

* **The Rust pain point**:
  Handling optional values and fallibility in Rust can lead to nested `match`
  or `if let` blocks. While Rust's `?` operator is powerful for early returns
  with `Result`, safe unwrapping of `Option` often requires `.as_ref()`
  conversions, and Rust lacks a construct like Swift's `guard` to promote
  unwrapped values into outer scope.
* **Sapphire's solution**:
  1. **Swift-style `guard` statements**:
     ```sapphire
     struct User {
       let is_active: bool;
       let score: int;
     }

     func process(users: [String: User], id: String): int {
       guard let user ?= users.get(id); user.is_active else {
         return -1;
       }
       // `user` is automatically promoted to non-optional User in outer scope
       return user.score;
     }
     ```
     `guard` keeps the "happy path" un-indented and cleanly exits early on
     precondition failures
     ([docs/SPEC.md (Guard Statements)](SPEC.md#guard-statements-guard-else)).
  2. **Rich optional syntax**:
     - Optional modifier (`T?`) with `none`.
     - Semicolon-separated init headers:
       `if let target ?= enemy; target.hp > 0 { ... }`.
     - Nil-coalescing fallback: `let active = target ?? default_player;`.
     - Optional chaining: `let name = target?.get_profile()?.name;`.
  3. **Deterministic cleanup without `try`/`finally`**:
     Deterministic RAII via `__del__()` destructors and lexical `{ ... }`
     blocks ensuring LIFO teardown without runtime exception overhead
     ([docs/SPEC.md (Deterministic Destructors)](SPEC.md#deterministic-destructors-__del__)).

## 3. Explicit trade-offs: what Sapphire gives up vs. Rust

Sapphire's design intentionally chooses ergonomics and simplicity in areas
where Rust chooses absolute fine-grained control:

| Dimension | Rust | Sapphire | Rationale / concession in Sapphire |
| :--- | :--- | :--- | :--- |
| **Heap memory granularity** | Individual heap allocations (`Box<T>`) freed immediately when dropped. | Stack-first + mutable lexical `Arena`s + `Ref<T>` / deeply read-only `SharedRef<T>`. | **Trade-off:** Individual objects within an `Arena` cannot be freed independently prior to whole-arena teardown, and `SharedRef<T>` forbids interior mutation. In exchange, lifetime annotations and `RefCell` panics are eliminated. |
| **Shared-memory concurrency** | Multi-threaded shared state via `Send`/`Sync` and `Arc<Mutex<T>>`. | Planned share-nothing thread-local isolates with message passing (native AOT roadmap). | **Trade-off:** Arenas, `SharedRef<T>`, and globals will not be shared directly across OS threads. In exchange, data races are impossible and standard refcounts avoid atomic overhead. |
| **Interior reference returns** | Can return references to struct fields using matching lifetimes (`fn get<'a>(&'a self) -> &'a Field`). | Statically forbidden (built-in `Array`/`Map` `.get()` support scoped `if var` borrows). | **Trade-off:** Custom containers cannot return zero-copy sub-field references from local stack allocations. In exchange, dangling references and lifetime parameters are eliminated. |
| **Partial moves & consuming params (`0.1`)** | `Option::take()`, `mem::replace`, partial struct moves, and by-value consuming params (`fn f(x: Box<T>)`). | Whole-binding `move x` and borrowed params in `0.1`; `opt.take()` and consuming params approved for post-`0.1`. | **Trade-off:** `Ref<T>`-owned linked lists and trees are less ergonomic in `0.1` (use `proto` in `Arena` for mutable graphs today); tracked in [docs/proposals.md](proposals.md). |
| **Escaping-closure captures (`0.1`)** | `move \|\|` closures can move owned structs and `Vec`s (`Fn`/`FnMut`/`FnOnce`). | Escaping closures capture Tier 1 `let` values and `SharedRef<T>` handles (no `FnOnce` split). | **Trade-off:** Capturing owned structs or `var` scalars in escaping closures requires wrapping in `SharedRef<T>` or extracting Tier 1 fields in `0.1`; explicit capture lists are tracked in [docs/proposals.md](proposals.md). |
| **Dynamic pairwise mutation** | `slice::split_at_mut` / `get_disjoint_mut` yield disjoint `&mut T` views at runtime indices. | `arr.swap(i, j)` and constant-index disjointness; general dynamic pairs pass indices and the mutable array (`func update(i: int, j: int, var arr: [Item])`). | **Trade-off:** Avoids lifetime-bound split slices in exchange for explicit index-based helpers (flow-sensitive `if i != j` narrowing is evaluated in [docs/proposals.md](proposals.md)). |
| **Dynamic proto indirection** | Flat memory layouts; all layout known statically. | Standard `struct`s are flat; `proto` types use lookup and shadow tables. | **Trade-off:** Cloned `proto` property lookups carry minor pointer-chasing overhead. In exchange, grants dynamic live state delegation. |
| **Closed vs. open polymorphism** | Trait objects (`dyn Trait`) can be extended across crates without recompilation (open set); `Drop` types implement traits freely. | Closed-world `trait` contracts with zero implicit vtables (`0.1` restricts traits to copyable implementors; move-only traits leaning approved post-`0.1`). | **Trade-off:** Internal collections require whole-program or module visibility of implementors for zero-vtable optimization, and RAII trait impls await post-`0.1`. |
| **Toolchain & native target** | Mature LLVM native compiler producing optimized machine code. | Transpiles to Python and Lua today; native Rust/LLVM AOT compiler planned (frozen `llvmlite` prototype). | **Trade-off:** Sapphire prioritizes fast prototyping, host engine integration, and syntax stabilization before finalizing its native Rust/LLVM compiler. |

## 4. Feature-by-feature comparison matrix

| Feature | Rust | Sapphire | Sapphire advantage / difference |
| :--- | :--- | :--- | :--- |
| **Reference syntax** | Explicit `&T`, `&mut T` | Passed by constant reference by default; `var` for mutable parameters | Clean syntax without visual pointer markers |
| **Lifetime annotations** | Mandatory for reference-holding structs and cross-scope borrows (`'a`) | None | Lifetime-annotation-free via scope-bound exclusivity, NLL scoped local borrows, and owned fields/collections |
| **Aliasing rules** | Static borrow checker (`&T` XOR `&mut T` across entire lifetimes) | Scope-bound exclusivity + NLL scoped local borrows + method `self`-field projection + collection freezes | Focused, predictable rules without `'a` cascades; disjoint `self`-field method calls work without view types |
| **Closures** | Three callable traits (`Fn`, `FnMut`, `FnOnce`) + `move \|\|` | Unified `(Args) -> Ret` type; non-escaping closures allow sequential container mutations | No `Fn`/`FnMut`/`FnOnce` split; escaping closures capture Tier 1 `let` values and `SharedRef<T>` |
| **Cyclic & self-referential data** | Requires `Rc<RefCell<T>>`, `Pin`, `unsafe`, or index arenas | Mutable `proto` in `var` `Arena` (or struct-owned `Arena`); read-only `SharedRef<T>` / `WeakRef<T>` | Direct state delegation and self-referential arena structs without `RefCell` panics or `Pin` |
| **Structural reuse** | Composition only; manual forwarding boilerplate | Syntactic delegation (`struct Child: Parent`) with auto-forwarding | Zero-vtable code reuse without forwarding boilerplate |
| **Up-casting** | Not allowed on structs; allowed via `dyn Trait` | Strictly forbidden (`Child as Parent` rejected) | Eliminates object slicing and method override ambiguity |
| **Dynamic dispatch** | Vtables via `dyn Trait` fat pointers | Zero implicit vtables; compile-time checked closed-world `trait` contracts | Eliminates vtable overhead in application code |
| **Iteration & dev loops** | Full native recompile; no hot reload | Live hot-reloading (`--dev`) with in-place struct and prototype method patching | Instant game/simulation tweaking without state loss |
| **Optional unwrapping** | `if let Some(x) = opt`, `match`, `?` | `if let` / `if var`, `guard let` / `guard var`, `??`, `?.` | Swift-style un-indented guard promotion and in-place `if var` / `guard var` container borrows |
| **Destructors & RAII** | `Drop::drop` | Move-only `__del__()` (with RVO & drop flags) and lexical `{ ... }` blocks | Deterministic LIFO scope destruction without exception overhead |
| **Collection mutation** | `slice::swap`, `split_at_mut`, `Vec::retain`, `iter_mut()` | `for var`, `if var ?= c.get(k)`, constant-index disjointness, `arr.swap(i, j)`, `arr.filter(..., in_place = true)` | Built-in zero-copy in-place loops, swaps (with negative indices), and functional in-place mutations |
| **Scriptability & embeddability** | Complex FFI; heavy binary footprint | Native Lua and Python transpilation; `@extern`, `@export` | Effortless integration into host scripting runtimes |
