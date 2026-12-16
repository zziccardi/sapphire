# Sapphire vs. Swift

This document compares Sapphire's architecture and language design with
**Swift**, examining shared ergonomic features as well as differences in
memory management, polymorphism, and runtime predictability.

## 1. Overview and motivation

Swift introduced expressive syntax, value-type ergonomics, and null safety
to mainstream software development—popularizing language features such as
`guard` statements with scope promotion, optional binding, and named
parameters.

However, Swift's design reflects its role in application development across
Apple platforms, incorporating specific architectural trade-offs:

1. **Automatic Reference Counting (ARC) overhead**: Reference types (`class`)
   incur atomic retain/release overhead on assignments and copies. Cyclical
   references require manual `weak` and `unowned` annotations to avoid memory
   leaks.
2. **Dual object models & virtual method tables (vtables)**: Swift retains
   class hierarchies with dynamic method overriding via vtables, inducing
   cache misses, pointer chasing, and inhibiting compiler inlining.
3. **Existential container overhead (`any Protocol`)**: Dynamic polymorphism
   using protocol types relies on existential containers (inline buffer + heap
   fallback) and protocol witness tables, introducing allocation overhead and
   indirect dispatch.
4. **Throwable exceptions**: Error propagation uses `throws`, `try`, and
   `catch`, introducing non-local branch points and stack unwinding.
5. **Runtime heaviness & embedding friction**: Swift's extensive runtime, ABI
   resilience metadata, and multithreaded task pool make embedding into
   lightweight scripting engines, game loops, or simulation contexts
   non-trivial.

Sapphire adopts Swift-style syntax for optionals, `guard` statements, and named
arguments, while replacing class hierarchies, universal ARC, vtables, and
exceptions with a **stack-first memory model, lexical arenas, zero-vtable
delegation, and explicit fallibility**.

## 2. Detailed pain-point and architectural analysis

### 2.1 Automatic Reference Counting (ARC), retain cycles, and memory determinism

* **The Swift pain point**:
  Swift uses Automatic Reference Counting (ARC) to manage the lifetime of
  reference types (`class`). Every assignment, copy, or closure capture of a
  class instance emits atomic retain/release calls (`swift_retain` /
  `swift_release`). In multi-threaded programs or performance-critical loops,
  these atomic operations cause CPU cache synchronization stalls.

  Furthermore, bidirectional relationships (e.g. parent-child nodes, observer
  patterns, or delegate callbacks) form **retain cycles**, leading to silent
  memory leaks unless developers meticulously decorate references with `weak`
  or `unowned`. Destructors (`deinit`) execute only when reference counts drop
  to zero, leading to non-deterministic deallocation timings when instances are
  captured in background tasks.

* **Sapphire's solution**:
  Sapphire eliminates universal ARC in favor of a predictable, stack-first
  hierarchy with lexical arenas and caller-driven ownership
  ([docs/SPEC.md (Memory Architecture)](SPEC.md#memory-architecture-arenas-and-smart-references)):
  1. **Stack allocation by default**: User-defined `struct` instances are
     stack-allocated by default with deterministic LIFO teardown. Destructors
     (`func __del__()`) execute predictably upon scope exit or loop jumps
     (`break`/`continue`), and local returns use Return-Value Optimization
     (RVO) copy elision on the planned native AOT backend.
  2. **Lexical arenas (`Arena`)**: Dynamic prototypes live in explicit,
     lexically scoped arenas (`var arena = Arena(); let e = Entity { ... } in
     arena;`). When the arena exits its lexical block, all contained
     allocations are destroyed in bulk in `O(1)`. Compile-time
     **escape-checking** prevents inner-arena references from escaping into
     outer scopes or returning across function boundaries.
  3. **No retain cycles in prototypes**: Cloned prototypes (`clone base`)
     delegate state live to their prototype without reference-counting cycles.
  4. **Move semantics (`move`) & implicit owning-sink moves**: Owned non-RAII
     locals (structs, `[T]`, `[K: V]`) implicitly move into owning sinks
     (`push`, literals, field writes, `return`) with zero copying, while
     move-only RAII resources (`__del__()`, `Ref<T>`, `Arena`, `Coroutine<T>`)
     require explicit `move resource` transfers—statically invalidating the
     source variable and preventing use-after-move bugs at compile time.
  5. **Explicit smart pointers for general heap life**: When unconstrained heap
     lifetimes or graph structures are required, developers opt into explicit
     smart references (`Ref<T>` for move-only unique ownership, `SharedRef<T>`
     with explicit `.share()`, and non-owning `WeakRef<T>`), avoiding invisible
     ARC overhead across the entire codebase.

```sapphire
// Sapphire: Deterministic LIFO teardown and scoped lexical arena
proto Goblin {
  var hp: int = 100;
}

struct FileHandle {
  let path: String;
}

impl FileHandle {
  func __init__(path: String) {
    self.path = path;
  }

  func __del__() {
    print(f"Closed {self.path}");
  }
}

func main() {
  {
    var arena = Arena();

    // Allocated in arena; bulk-reclaimed when arena goes out of scope
    let goblin = Goblin { hp = 100 } in arena;
    let minion = clone goblin { self.hp = 50; };

    // FileHandle cleaned up deterministically via __del__() at block end
    let file = FileHandle("save.dat");
    print(f"{minion.hp} HP, saving to {file.path}");
  }  // <- arena and file destroyed here; zero retain-cycle overhead
}
```

### 2.2 Classes, object slicing, and virtual method tables (vtables)

* **The Swift pain point**:
  Swift maintains a dual object model: value-type `struct`s and reference-type
  `class`es. Classes support single inheritance, polymorphism, and dynamic
  method overriding. However, class method calls dispatch through virtual
  method tables (vtables) or dynamic metadata lookups. This introduces pointer
  indirection (`instance -> metadata -> vtable -> func`), causes
  instruction-cache misses, and inhibits interprocedural optimizations like
  function inlining.

  Additionally, subtyping permits up-casting (`let animal: Animal = dog`),
  conflating structural reuse with dynamic polymorphism and introducing
  object-slicing risks or dispatch confusion.

* **Sapphire's solution**:
  Sapphire completely eliminates classes and eliminates virtual method tables
  from standard structural code
  ([docs/SPEC.md (Minimizing Vtables)](SPEC.md#isolating-and-minimizing-virtual-method-tables-vtables)):
  1. **No classes**: All data types in Sapphire are `struct`s or `proto`s.
  2. **Syntactic delegation (auto-forwarding)**: Structural inheritance
     (`struct Child: Parent1, Parent2`) is compile-time syntactic sugar for
     composition and generated forwarding methods
     ([docs/SPEC.md (Syntactic Delegation)](SPEC.md#syntactic-delegation-transparent-forwarding)).
     The compiler inlines parent layouts and resolves forwarded calls directly
     to static functions, incurring zero runtime indirection and enabling full
     inlining.
  3. **Strict prohibition of struct up-casting**: Up-casting a child struct to
     a parent struct type (e.g. `cat as Animal`) is statically rejected at
     compile time
     ([docs/SPEC.md (Prohibited Conversions)](SPEC.md#prohibited-conversions-with-the-as-operator)).
     Object slicing is physically impossible.
  4. **Data-only prototypal state delegation**: Dynamic inheritance is
     restricted to data fields via `proto` and `clone`. Methods defined in
     `impl` blocks are always dispatched statically based on concrete types
     ([docs/SPEC.md (Prototypal State Delegation)](SPEC.md#prototypal-state-delegation-proto-and-clone)).

```swift
// Swift: Class inheritance with vtable dynamic dispatch
class Enemy {
  var health: Int = 100
  func takeDamage(amount: Int) { self.health -= amount } // Virtual dispatch
}
class Boss: Enemy {
  override func takeDamage(amount: Int) { super.takeDamage(amount: amount * 2) }
}
```

```sapphire
// Sapphire: Syntactic delegation; static resolution; zero vtables
struct Health {
  var hp: int = 100;
}

impl Health {
  var func take_damage(amount: int) {
    self.hp -= amount;
  }
}

// Child composes Health; compiler generates forwarding methods statically
struct Boss: Health {
  var phase: int = 1;
}

func main() {
  var boss = Boss { hp = 500, phase = 1 };
  boss.take_damage(amount = 20);  // Statically resolved; zero vtable lookup

  // Up-casting is rejected at compile time:
  // let h: Health = boss;  // Compile-time SemanticError
}
```

### 2.3 Protocol existentials (`any Protocol`) and witness table overhead

* **The Swift pain point**:
  Swift's protocol-oriented programming allows protocols to serve both as
  generic constraints (`<T: Renderable>`) and as dynamic types
  (`any Renderable`). When used as a dynamic type, Swift wraps the underlying
  value in an **existential container**:
  * An inline 3-word buffer (24 bytes on 64-bit platforms).
  * If the struct exceeds 24 bytes, Swift silently allocates heap memory to
    store the payload.
  * Method invocations dispatch indirectly through a Protocol Witness Table
    (PWT) and a Value Witness Table (VWT).

  Heterogeneous arrays (e.g. `[any Renderable]`) store arrays of existential
  containers, resulting in fragmented memory, pointer indirection, and
  unpredictable heap allocations.

* **Sapphire's solution**:
  Sapphire achieves zero-vtable heterogeneous trait collections without fat
  pointers or existential containers
  ([docs/SPEC.md (Traits)](SPEC.md#traits-compile-time-contracts-and-implicit-subtyping)):
  1. **Compiler-synthesized tagged unions (native AOT)**: In `0.1`, transpilers
     verify traits statically and erase them at runtime. On the planned native
     AOT backend, an array typed as `[Renderable]` does not use boxed
     containers or witness tables; instead, the compiler inspects all concrete
     struct types implementing `Renderable` and synthesizes an internal closed
     tagged union (sum type).
  2. **Contiguous memory & direct jump tables**: In native AOT builds,
     heterogeneous trait collections are stored contiguously in memory, and
     iteration and method calls compile into inlinable branch/jump tables that
     dispatch directly to concrete static functions.
  3. **No silent heap boxing**: Structs stored in trait collections never
     trigger silent heap promotions in the native memory model.

```swift
// Swift: Existential containers with witness table overhead
protocol Renderable {
  func render()
}
// Stores 40-byte existential containers; values larger than 24 bytes hit the heap
var items: [any Renderable] = [Circle(radius: 5.0), LargeMesh()]
for item in items {
  item.render() // Dynamic dispatch via Protocol Witness Table
}
```

```sapphire
// Sapphire: Zero-vtable heterogeneous collections via closed-world traits
trait Renderable {
  func render();
}

struct Circle {
  var radius: float;
}

impl Renderable for Circle {
  func render() {
    print(f"Circle({self.radius})");
  }
}

struct Rectangle {
  var w: float;
  var h: float;
}

impl Renderable for Rectangle {
  func render() {
    print(f"Rect({self.w}x{self.h})");
  }
}

func main() {
  let items: [Renderable] = [
    Circle { radius = 5.0 },
    Rectangle { w = 10.0, h = 4.0 },
  ];
  for item in items {
    item.render();
  }
}
```

### 2.4 Error handling: throwable exceptions vs. deterministic fallibility

* **The Swift pain point**:
  Swift uses an exception-like error-handling model based on `throws`, `try`,
  `catch`, and `rethrows`. Although modern Swift has introduced typed throws
  (`throws(MyError)`), error propagation still introduces:
  * **Hidden control flow jumps**: Any function call marked with `try` can
    abort execution and jump to an enclosing `catch` block or unwind the stack.
  * **Stack unwinding runtime overhead**: Exception handling requires runtime
    table lookups and metadata to unwind function frames and invoke ARC
    releases.
  * **Interoperability complexity**: Embedded scripting host runtimes (such as
    Lua) cannot handle unwinding exceptions cleanly across FFI boundaries.

* **Sapphire's solution**:
  Sapphire **completely omits throwable exceptions** (`try`/`catch`/`throw`)
  ([docs/SPEC.md (Avoiding Throwable Exceptions)](SPEC.md#avoiding-throwable-exceptions)):
  1. **Explicit, type-safe fallibility**: Functions model fallibility
     exclusively through optionals (`T?`), multiple return values (`T, bool`),
     and exhaustive `match` expressions.
  2. **Predictable CPU branching**: Without stack unwinding machinery, control
     flow remains entirely local and linear, making execution predictable and
     easily mapped to low-level target environments.
  3. **Deterministic RAII resource teardown**: Clean resource management does
     not depend on `finally` blocks or exception unwinding. Resources are
     cleaned up deterministically in LIFO order via struct `__del__()`
     destructors on lexical scope exit
     ([docs/SPEC.md (Deterministic Destructors)](SPEC.md#deterministic-destructors-__del__)).

```swift
// Swift: Exception unwinding with try/catch
func loadConfig(path: String) throws -> Config {
  guard fileExists(path) else { throw ConfigError.missing }
  return try parse(path)
}

do {
  let cfg = try loadConfig(path: "settings.json")
} catch {
  print("Failed: \(error)")
}
```

```sapphire
// Sapphire: Explicit fallibility via optionals and guard; no exceptions
struct Config {
  let path: String;
}

func load_config(path: String): Config? {
  guard !path.empty() else { return none; }
  return Config { path = path };
}

func main() {
  guard let cfg ?= load_config("settings.json") else {
    print("Failed to load config");
    return;
  }
  // `cfg` is promoted to non-optional Config in the outer scope
  print(f"Loaded {cfg.path}");
}
```

### 2.5 Access control: fine-grained specifiers vs. construction-contract encapsulation

* **The Swift pain point**:
  Swift provides six distinct access control levels: `open`, `public`,
  `package`, `internal` (default), `fileprivate`, and `private`. Developers
  must annotate individual struct fields, properties, initializers, and methods
  with these specifiers. This results in visual clutter, boilerplate
  member-wise initializers, and complex inheritance-visibility interactions
  (e.g. `open` vs. `public` for subclassing).

* **Sapphire's solution**:
  Sapphire intentionally omits member-level access control keywords in favor of
  a **module-manifest and construction-contract encapsulation model**
  ([docs/SPEC.md (Member Encapsulation)](SPEC.md#member-encapsulation-via-construction-contract) & [Module System](SPEC.md#module-system-and-encapsulation)):
  1. **Module-private by default**: All top-level symbols (`struct`, `enum`,
     `trait`, `func`) are private to their source file unless explicitly listed
     in a single `export { ... }` block.
  2. **Encapsulation via construction contracts**:
     * **Plain-old-data structs (no `__init__`)**: Structs without a custom
       constructor (e.g. `Vector2`, `Point`) have transparent, publicly
       readable and writable fields. No boilerplate getters and setters.
     * **Invariant-enforcing structs (with `__init__`)**: When a struct defines
       an `__init__` constructor, the compiler automatically protects its
       invariants. Its fields are **publicly readable, but module-write only**.
       External modules can read fields directly (`let dmg = weapon.damage;`),
       but cannot mutate them directly (`weapon.damage = 100;` triggers a
       compile-time error). Mutations must occur through methods declared in
       the struct's `impl` block.

```sapphire
// game/weapon.sp
export { Weapon }

struct Weapon {
  var durability: int;
  let name: String;
}

impl Weapon {
  func __init__(name: String, durability: int = 100) {
    self.name = name;
    self.durability = durability;
  }

  var func use() {
    self.durability -= 1;
  }
}
```

```sapphire
// main.sp (external module importing game/weapon.sp)
import game.weapon;

func main() {
  var blade = weapon.Weapon(name = "Excalibur");
  print(f"{blade.durability}");  // Allowed: fields are publicly readable
  // blade.durability = 0;  // Compile-time error: module-write only
  blade.use();              // Allowed: mutation through authorized var func
}
```

### 2.6 Concurrency and execution: multithreaded actors vs. frame-steppable coroutines

* **The Swift pain point**:
  Swift features a comprehensive structured concurrency system
  (`async`/`await`, `Task`, `TaskGroup`, and `actor` isolation). While powerful
  for I/O-bound networked applications and UI event loops, Swift's cooperative
  thread pool dynamically schedules tasks across OS worker threads. In
  simulations, physics engines, and game loops, this non-deterministic
  threading introduces scheduling jitter, lock contention, and frame-rate
  hitching.

* **Sapphire's solution**:
  Sapphire focuses on deterministic, single-threaded cooperative execution via
  first-class **coroutines** (`Coroutine<T>`) today, with **share-nothing
  worker isolates** planned for multi-core parallelism in the native AOT
  backend ([docs/SPEC.md (Coroutines)](SPEC.md#coroutines-coroutinet)):
  1. **Frame-steppable generators**: Declared with `Coroutine<T>` or
     `Coroutine<void>`. Use bare `yield;` to pause execution until the next
     tick, or `yield <expr>;` to stream values.
  2. **Explicit step control**: Stepped deterministically from simulation loops
     using `.step()`, `.is_done()`, and `.reset()`.
  3. **Zero thread-context switching**: Eliminates shared-memory race
     conditions, lock contention, and non-deterministic frame scheduling.

```sapphire
// Sapphire: Deterministic frame sequencing for simulations and animations
struct Npc {
  let name: String;
}

impl Npc {
  func walk_to(x: float, y: float) {
    print(f"{self.name} walks to ({x}, {y})");
  }

  func play_animation(clip: String) {
    print(f"{self.name} plays {clip}");
  }
}

func walk_and_wave(npc: Npc): Coroutine<void> {
  npc.walk_to(x = 100.0, y = 50.0);
  yield;  // Pauses here; resumes on next frame tick
  npc.play_animation("wave");
  yield;
}

func main() {
  let hero = Npc { name = "Aria" };
  var anim = walk_and_wave(hero);
  while !anim.is_done() {
    anim.step();  // Driven deterministically by the main loop
  }
}
```

### 2.7 Embeddability, scripting runtimes, and live hot-reloading

* **The Swift pain point**:
  Swift requires a substantial runtime layer, dynamic metadata tables, and the
  LLVM compiler toolchain. Embedding Swift as a guest scripting language inside
  a host engine or simulation runtime is difficult. Furthermore, Swift provides
  no native mechanism for live code hot-reloading without terminating process
  state.

* **Sapphire's solution**:
  Sapphire is designed specifically for scripting host interoperability and
  instant developer feedback
  ([docs/SPEC.md (Host Runtime Interoperability)](SPEC.md#host-runtime-interoperability-and-annotations)):
  1. **Native host annotations**: Host runtime symbols are bound effortlessly
     using `@extern var host: HostRuntime;` and callbacks are exported with
     `@export("on_tick") func update(dt: float)`.
  2. **Live hot-reloading (`sapphire run --dev`)**: In dev mode, Sapphire
     recompiles modified files on the fly, patches struct and prototype methods
     in place without losing active application state, and invokes `@on_reload`
     lifecycle hooks.
  3. **Multi-backend transpilation**: Compiles directly to clean Python and Lua
     with standard V3 source maps (`.lua.map`) and runtime call-stack
     demangling.

## 3. Explicit trade-offs: what Sapphire gives up vs. Swift

Sapphire makes deliberate engineering concessions to prioritize systems
performance, deterministic memory, and rapid simulation prototyping:

| Dimension | Swift | Sapphire | Rationale / concession in Sapphire |
| :--- | :--- | :--- | :--- |
| **Class-based OOP & subclassing** | Full support for `class` inheritance, virtual method overrides, and `super` dispatch. | **No classes**. Structural inheritance is syntactic delegation; up-casting is forbidden. | **Trade-off:** Cannot build deeply nested, open class hierarchies. In exchange, vtable overhead, object slicing, and cache misses are eliminated. |
| **Open-world dynamic polymorphism** | Open protocols (`any Protocol`) allow dynamic libraries to add conforming types at runtime. | Closed-world `trait` contracts (erased in `0.1` transpilers; closed tagged unions in the native AOT backend). | **Trade-off:** Storing heterogeneous traits requires module or whole-program visibility of implementors. In exchange, witness tables, heap boxing, and fat pointers are eliminated. |
| **Multithreaded structured concurrency** | Rich async/await runtime, actors, task groups, and OS thread pool scheduling. | Single-threaded, deterministic, frame-steppable coroutines (`Coroutine<T>`) today; share-nothing isolates planned on the native AOT roadmap. | **Trade-off:** Does not provide automated background thread-pool dispatching over shared memory. In exchange, delivers deterministic frame timing without thread jitter or data races. |
| **Universal ABI stability & SDK interop** | Stable ABI on Apple OS platforms, runtime metadata reflection, and direct C/C++/Obj-C interop. | Lightweight host annotations (`@extern`, `@export`); targets Python and Lua backends. | **Trade-off:** Lacks native binary ABI compatibility with Apple operating system frameworks. In exchange, embeds cleanly into lightweight scripting hosts. |
| **Ecosystem & toolchain maturity** | Industrial compiler (Clang/LLVM), comprehensive package manager (SPM), and massive ecosystem. | Emerging toolchain (transpilers targeting Python and Lua, testing harness, LSP server, VS Code extension). | **Trade-off:** Sapphire is in active development with a native Rust/LLVM compiler on the roadmap. |

## 4. Feature-by-feature comparison matrix

| Feature | Swift | Sapphire | Architectural divergence / Sapphire rationale |
| :--- | :--- | :--- | :--- |
| **Statement termination** | Newline-separated; semicolons optional | **Mandatory semicolon (`;`)** | Eliminates parsing ambiguities across multi-line expressions and blocks |
| **Variable declarations** | `let` (immutable), `var` (mutable) | `let` (immutable), `var` (mutable) | Identical constant-by-default philosophy |
| **Null representation** | `nil` | `none` | Clean null-safety without raw pointers |
| **Optional binding syntax** | `if let x = opt` or `if let x` | `if let x ?= opt` | Explicit `?=` unwrapping assignment operator |
| **Precondition enforcement** | `guard let x = opt else { ... }` | `guard let x ?= opt else { ... }` | Shared scope-promotion semantics; Sapphire uses semicolon binding delimiters and boolean operator condition combinations |
| **String interpolation** | `"Hello \(name)"` | `f"Hello {name}"` | Python-style f-strings with support for nested quotes and brace escaping |
| **Parameter semantics** | Value copy by default; `inout` for mutation | **Constant reference borrow** by default; `var` for mutable parameters | Avoids unnecessary struct copying without requiring reference punctuation |
| **Call-site aliasing rules** | Exclusive access memory law (dynamic/static) | Compile-time scope-bound exclusivity and NLL scoped local borrows | Guarantees mutable borrow exclusivity without lifetime syntax |
| **Ownership transfers** | Swift 5.9+ `consume` keyword on `~Copyable` | Implicit owning-sink moves for owned non-RAII locals; explicit `move resource` for RAII types | Statically invalidates source variable; compile-time use-after-move prevention |
| **Inheritance model** | Single class inheritance + Protocol conformance | Syntactic delegation (`struct Child: Parent`) + Traits | Composition with auto-generated forwarding; zero vtables |
| **Up-casting** | Allowed on classes (`dog as Animal`) | **Strictly prohibited** (`Child as Parent` rejected) | Completely prevents object slicing and method-dispatch ambiguities |
| **Dynamic polymorphism** | Existential containers + Protocol Witness Tables | Closed-world `trait` contracts (zero implicit vtables; native AOT tagged unions) | Contiguous memory model; zero witness-table or heap-boxing overhead |
| **Prototypal inheritance** | None | First-class opt-in `proto` and `clone` with Copy-on-Write | Rapid simulation and template-based object prototyping |
| **Memory hierarchy** | ARC for classes; stack/value copy for structs | Stack-first default; lexical `Arena`s; explicit `Ref<T>`, `SharedRef<T>`, `WeakRef<T>` | Deterministic LIFO scope destruction; zero universal retain/release overhead |
| **Destructors & RAII** | `deinit` on classes (run on ARC deallocation) | `func __del__()` on structs (run on lexical scope exit) | Deterministic RAII with native Return-Value Optimization (RVO) copy elision |
| **Error handling** | `throws`, `try`, `catch`, `rethrows` | Optionals (`T?`), multi-returns (`T, bool`), `match` | Zero throwable exceptions or stack unwinding; explicit typed fallibility |
| **Scoped resource cleanup** | `defer { ... }` | Lexical blocks & `guard let` (`__del__` RAII) | Deterministic LIFO teardown with safe fallible unwrapping |
| **Access control** | `open`, `public`, `package`, `internal`, `private` | File-private by default; single `export { ... }` manifest | Construction contracts govern field mutability; zero keyword clutter |
| **Concurrency / yielding** | Async/await, Actors, Task Groups (multithreaded) | Frame-steppable coroutines (`Coroutine<T>`, `yield`) today; share-nothing isolates planned | Deterministic, cooperative tick-based stepping without thread jitter |
| **Host interoperability** | Native C/C++/Obj-C bridging headers | `@extern`, `@export`, trait-based host bindings | Zero-overhead bindings to host scripting runtimes |
| **Development loops** | Native compilation via LLVM; no live hot-reload | Dev-mode live hot-reload (`sapphire run --dev`) | In-place struct and prototype method patching and `@on_reload` hooks without losing runtime state |
