# Sapphire vs. C#

This document compares **Sapphire** and **C#** as programming languages,
examining how their type systems, null safety, mutability contracts, object
models, error handling, and memory management differ.

## 1. Overview and design philosophy

C# is a mature, statically typed multi-paradigm language that pairs
object-oriented programming with value types (`struct`, `ref struct`), generics,
pattern matching, and `async`/`await` on a managed runtime.

Sapphire shares C#'s emphasis on strong static typing, expressive syntax, named
and default arguments, and string interpolation, while taking a deliberately
different path on several recurring C# trade-offs:

* **Opt-in, advisory nullable reference types**: Even with nullable reference
  types enabled, `null` can still cross untyped boundaries, serialization, or
  `default!`, and value-type `T?` (`Nullable<T>`) behaves differently from
  reference-type `T?`.
* **Garbage collection and `IDisposable` ceremony**: Managed allocations rely on
  a tracing garbage collector, while deterministic cleanup requires implementing
  `IDisposable` and remembering `using` at every call site.
* **Class hierarchies, vtables, and shared mutable references**: Classes are
  heap-allocated with virtual dispatch, up-casting, and mutable-by-default
  aliasing unless opted out with `readonly` or `in`.
* **Throwable exceptions**: Unchecked exceptions (`try`/`catch`/`throw`) create
  non-local control flow and stack unwinding, pushing performance-sensitive APIs
  toward `Try*` + `out` parameter patterns.

Sapphire replaces classes, universal tracing GC, and throwable exceptions with
a **stack-first, lifetime-annotation-free** memory model, uniform compile-time
null safety (`T?` and `guard`), explicit mutability with **scope-bound
exclusivity**, zero-vtable traits, and deterministic block-scoped RAII.

## 2. Detailed language comparison

### 2.1 Null safety and `guard` vs. nullable reference types

C# splits nullability across two mechanisms: `Nullable<T>` for value types and
opt-in static flow analysis for nullable reference types (`string?`), which
remains advisory at runtime and can be bypassed with `!` or unannotated
libraries.

Sapphire provides one uniform optional type (`T?` with `none`) enforced at
compile time across all types—with no null-forgiving operator—and pairs it with
`guard let ?=`, `if let ?=`, `?.`, and `??`
([docs/SPEC.md (Optionals and Null Safety)](SPEC.md#optionals-and-null-safety)):

```csharp
// C#: TryGetValue + nullable reference checks (advisory at runtime)
public sealed class User {
    public required string Name { get; init; }
    public string? Email { get; init; }
    public bool Active { get; set; }
}

static string ActiveEmail(Dictionary<string, User> users, string id) {
    if (!users.TryGetValue(id, out var user) || !user.Active) {
        return "unknown";
    }
    return user.Email ?? "unknown";
}
```

```sapphire
// Sapphire: Uniform compile-time optionals with guard promotion and ??
struct User {
  let name: String;
  let email: String?;
  var active: bool;
}

func active_email(users: [String: User], id: String): String {
  guard let user ?= users.get(id); user.active else {
    return "unknown";
  }
  return user.email ?? "unknown";
}
```

### 2.2 Explicit mutability and scope-bound exclusivity vs. reference types

In C#, class instances, arrays, and dictionaries pass by mutable reference by
default. Modifiers such as `readonly struct`, `in`, and `IReadOnlyList<T>` are
opt-in, and the compiler does not prevent two mutable references from aliasing
at a call site.

In Sapphire:

* **Constant reference by default**: Non-primitives (`struct`, `Array`, `Map`,
  `String`, `proto`) pass by read-only reference without pointer or `in`
  ceremony
  ([docs/SPEC.md (Calling Conventions)](SPEC.md#calling-conventions-vs-storage-semantics)).
* **Explicit `var` contracts**: Parameters that mutate caller state must be
  marked `var`, and mutating methods must be declared `var func`. Immutable
  `let` bindings cannot be passed to `var` parameters.
* **Scope-bound exclusivity**: Call-site aliasing checks statically reject
  conflicting mutable borrows (such as `apply_damage(unit, unit)` or
  `items.push(items[0])`), and collections are frozen during `for-in` and
  `.map()`/`.filter()` iteration
  ([docs/SPEC.md (Scope-Bound Aliasing Rules)](SPEC.md#scope-bound-aliasing-rules-call-site-reference-exclusivity)).

```csharp
// C#: Class parameters pass by mutable reference; aliasing is unchecked
public sealed class Unit {
    public int Hp { get; set; }
    public int Atk { get; init; }
}

static void ApplyDamage(Unit attacker, Unit defender) {
    defender.Hp -= attacker.Atk;
}
// ApplyDamage(goblin, goblin) compiles and silently aliases both parameters
```

```sapphire
// Sapphire: Const-ref default, explicit var, and compile-time exclusivity
struct Unit {
  var hp: int;
  let atk: int;
}

func apply_damage(attacker: Unit, var defender: Unit) {
  defender.hp -= attacker.atk;
}

func main() {
  let archer = Unit { hp = 60, atk = 14 };
  var goblin = Unit { hp = 35, atk = 6 };
  apply_damage(archer, goblin);
  // apply_damage(goblin, goblin);  // Compile-time aliasing error
}
```

### 2.3 Struct delegation and traits vs. classes and interfaces

C# separates heap-allocated `class` hierarchies (single inheritance, virtual
method tables, up-casting) from stack-allocated `struct` value types (which
cannot inherit from another struct and box to the heap when cast to a
non-generic `interface`).

Sapphire eliminates classes and vtables by default, separating structural reuse,
polymorphism, and opt-in prototypes:

1. **Syntactic delegation (`struct Child: Parent1, Parent2`)**: Inlines parent
   fields and auto-forwards methods statically at compile time with direct
   dispatch, while prohibiting struct up-casting (`Child as Parent`) to prevent
   object slicing
   ([docs/SPEC.md (Static Structural Inheritance)](SPEC.md#static-structural-inheritance)).
2. **Zero-vtable traits**: Explicit `impl Trait for Struct` contracts are
   checked at compile time without implicit interface boxing or vtable dispatch
   ([docs/SPEC.md (Traits)](SPEC.md#traits-compile-time-contracts-and-implicit-subtyping)).
3. **Opt-in prototypes (`proto` and `clone`)**: For live runtime template
   delegation, `proto` provides typed field delegation inside a lexical `Arena`
   with Copy-on-Write isolation
   ([docs/SPEC.md (Prototypal State Delegation)](SPEC.md#prototypal-state-delegation-proto-and-clone)).

```csharp
// C#: Class inheritance with vtable dispatch and heap allocation
public interface IRenderable {
    void Render();
}

public class Health {
    public int Hp { get; protected set; } = 100;
    public virtual void TakeDamage(int amount) => Hp -= amount;
}

public class Boss : Health, IRenderable {
    public int Phase { get; set; } = 1;
    public void Render() => Console.WriteLine($"Boss phase {Phase} ({Hp} HP)");
}
```

```sapphire
// Sapphire: Syntactic delegation and zero-vtable traits
trait Renderable {
  func render();
}

struct Health {
  var hp: int = 100;
}

impl Health {
  var func take_damage(amount: int) {
    self.hp -= amount;
  }
}

struct Boss: Health {
  var phase: int = 1;
}

impl Renderable for Boss {
  func render() {
    print(f"Boss phase {self.phase} ({self.hp} HP)");
  }
}
```

### 2.4 Deterministic RAII and arenas vs. garbage collection and `IDisposable`

C# manages heap memory with a generational tracing garbage collector. External
resources (files, sockets, native handles) require implementing `IDisposable`
and wrapping every owner in a `using` statement; omitting `using` delays cleanup
until a non-deterministic finalizer runs.

Sapphire uses a stack-first, lifetime-annotation-free memory model with
automatic deterministic teardown
([docs/SPEC.md (Memory Architecture)](SPEC.md#memory-architecture-arenas-and-smart-references)):

* **Block-scoped LIFO RAII**: Structs defining `func __del__()` run their
  destructors automatically in reverse declaration order on lexical block exit,
  loop iteration end, `return`, `break`, or `continue`—no `using` keyword needed
  at call sites
  ([docs/SPEC.md (Deterministic Destructors)](SPEC.md#deterministic-destructors-__del__)).
* **Lexical `Arena`s**: Dynamic `proto` graphs allocate inside an explicit `var`
  `Arena` and are bulk-freed in `O(1)` when the arena leaves scope, with
  compile-time escape checks preventing dangling references.
* **Explicit heap smart references**: Values that must outlive a lexical scope
  use move-only `Ref<T>` or deeply immutable `SharedRef<T>` / `WeakRef<T>`
  without GC pauses.

```csharp
// C#: Deterministic cleanup requires IDisposable + using at each call site
public sealed class ScopedLock(string label) : IDisposable {
    public string Label { get; } = label;
    public void Dispose() => Console.WriteLine($"Releasing {Label}");
}

static void Run() {
    using var guard = new ScopedLock("save_slot");
    Console.WriteLine($"Holding {guard.Label}");
}
```

```sapphire
// Sapphire: Automatic LIFO __del__() on lexical block exit
struct ScopedLock {
  let label: String;
}

impl ScopedLock {
  func __del__() {
    print(f"Releasing {self.label}");
  }
}

func main() {
  {
    let lock = ScopedLock { label = "save_slot" };
    print(f"Holding {lock.label}");
  }  // lock.__del__() runs deterministically here
}
```

### 2.5 Error handling: explicit fallibility vs. exceptions

C# uses unchecked exceptions (`try`/`catch`/`throw`) as its primary error
mechanism. Because thrown exceptions are not part of a method's signature,
callers can miss failure paths, and hot code often falls back to
`TryParse`-style `bool` + `out` parameter APIs to avoid exception-unwinding
overhead.

Sapphire omits throwable exceptions entirely
([docs/SPEC.md (Avoiding Throwable Exceptions)](SPEC.md#avoiding-throwable-exceptions)).
Fallible functions express failure directly in their return types—via optionals
(`T?`), multiple return values (`T, bool`), or `enum`s with exhaustive
`match`—keeping control flow local and visible:

```csharp
// C#: Exceptions unwind the stack; hot paths use TryParse + out params
static int ParsePort(string raw) {
    if (!int.TryParse(raw, out var value) || value < 1 || value > 65535) {
        throw new ArgumentOutOfRangeException(nameof(raw));
    }
    return value;
}

int port;
try {
    port = ParsePort("8080");
} catch (ArgumentOutOfRangeException) {
    port = 80;
}
```

```sapphire
// Sapphire: Explicit optional return with guard and ?? fallback
func parse_port(raw: String): int? {
  guard let value ?= raw.to_int(); value >= 1 && value <= 65535 else {
    return none;
  }
  return value;
}

func main() {
  let port = parse_port("8080") ?? 80;
  print(f"Listening on {port}");
}
```

### 2.6 Enums, exhaustive `match`, and coroutines vs. `switch` and `async`

C# `enum`s are named integer constants (arbitrary integer casts remain valid at
runtime, so `switch` expressions need a `_` discard arm to be safe), and C#
splits generators (`IEnumerable<T>` with `yield return`) from thread-pool
asynchrony (`async`/`await` returning `Task<T>`).

Sapphire pairs first-class `enum`s with compile-time exhaustive `match`
expressions ([docs/SPEC.md (Match Expressions)](SPEC.md#match-expressions)) and
provides statically typed stackless coroutines (`Coroutine<T>`) stepped
explicitly via `.step(): T?`, `.is_done()`, and `.reset()`, alongside
share-nothing thread isolation
([docs/SPEC.md (Coroutines)](SPEC.md#coroutines-coroutinet)):

```csharp
// C#: Enum values can hold arbitrary ints; switch needs a fallback arm
public enum Weather { Clear, Rain, Storm }

static double Visibility(Weather weather) => weather switch {
    Weather.Clear => 1.0,
    Weather.Rain  => 0.65,
    Weather.Storm => 0.25,
    _ => 0.25,
};
```

```sapphire
// Sapphire: First-class enum with compile-time exhaustive match
enum Weather {
  Clear,
  Rain,
  Storm,
}

func visibility(weather: Weather): float {
  return match weather {
    Weather.Clear -> 1.0,
    Weather.Rain  -> 0.65,
    Weather.Storm -> 0.25,
  };
}
```

### 2.7 Module encapsulation and API ergonomics

C# relies on namespaces, assemblies, six member access modifiers (`public`,
`private`, `protected`, `internal`, `protected internal`, `private protected`),
and property accessors (`{ get; private set; }`) to guard invariants.

Sapphire shares C#'s named arguments, default parameter values, and interpolated
strings (`f"..."` vs. `$"..."`), while keeping encapsulation concise:

* **Explicit `export { ... }` manifests**: All top-level declarations are
  module-private by default unless listed in a single `export` block, and
  mutable module-level `var` globals cannot be exported
  ([docs/SPEC.md (Module System)](SPEC.md#module-system-and-encapsulation)).
* **Construction-contract encapsulation**: Structs with an `__init__`
  constructor allow external reads directly while locking field writes to
  `var func` methods inside the defining module—eliminating boilerplate
  `{ get; private set; }` properties
  ([docs/SPEC.md (Member Encapsulation)](SPEC.md#member-encapsulation-via-construction-contract)).

## 3. Explicit trade-offs: what Sapphire gives up vs. C#

Sapphire makes deliberate concessions where C# prioritizes enterprise
application platforms and managed runtime breadth:

| Dimension | C# | Sapphire | Rationale / concession in Sapphire |
| :--- | :--- | :--- | :--- |
| **Ecosystem and BCL** | Extensive .NET Base Class Library, NuGet packages, and enterprise tooling. | Focused standard library plus `@extern`/`@export` host interop. | **Trade-off:** Sapphire relies on host interop rather than duplicating the .NET BCL. |
| **Async and LINQ** | Built-in `async`/`await`, `Task`, thread pool, and LINQ query operators. | Deterministic single-threaded `Coroutine<T>` and collection `.map`/`.filter`/`.reduce`. | **Trade-off:** No managed thread-pool task scheduler or deferred query-expression DSL. In exchange, stepping is deterministic with zero scheduling jitter. |
| **Reflection and dynamic loading** | Runtime reflection, custom attributes, expression trees, and dynamic assembly loading. | Static compile-time types, generics, and closed-world traits. | **Trade-off:** No runtime type metadata or dynamic code emission. In exchange, binaries and codegen stay lean and statically analyzable. |
| **Open class hierarchies** | Full `class` inheritance, `virtual`/`override`, and runtime interface casting. | No classes; syntactic struct delegation with no up-casting and closed-world traits. | **Trade-off:** Cannot build open runtime subclass hierarchies. In exchange, vtable overhead, boxing, and object slicing are eliminated. |
| **Native/JIT toolchain maturity** | Decades of RyuJIT, NativeAOT, profiler, and IDE maturity. | Transpiles to Python and Lua today with `--dev` hot-reload; native AOT/LLVM backend on the roadmap. | **Trade-off:** Sapphire currently prioritizes language stability and fast iteration while its native compiler matures. |

## 4. Feature summary matrix

| Feature | C# | Sapphire |
| :--- | :--- | :--- |
| **Null safety** | `Nullable<T>` + opt-in advisory nullable reference types | Uniform compile-time optionals (`T?`), `none`, `guard ?=`, `?.`, `??` |
| **Mutability** | Mutable references by default; opt-in `readonly` / `in` | Const-ref default, explicit `var` and `var func` |
| **Aliasing safety** | Unchecked at compile time | Scope-bound exclusivity and iteration freezes |
| **Object model** | `class` (heap, vtables) + `struct` (value, interface boxing) | Flat `struct` delegation, zero-vtable `trait`s, opt-in `proto` |
| **Memory and cleanup** | Generational tracing GC + `IDisposable` / `using` | Stack-first block-scoped LIFO RAII (`__del__`) and lexical `Arena`s |
| **Error handling** | Unchecked exceptions (`try`/`catch`/`throw`) or `Try*` + `out` | Optionals (`T?`), multi-returns, `guard`, exhaustive `match` |
| **Enums and matching** | Integer-backed `enum`, `switch` expressions with `_` | First-class `enum` and compile-time exhaustive `match` |
| **Concurrency** | `async`/`await` on thread pool + `yield return` iterators | Deterministic `Coroutine<T>` and share-nothing isolates |
| **Encapsulation** | Six access modifiers + `{ get; private set; }` properties | Private by default, `export { ... }`, `__init__` write lock |
| **String formatting** | Interpolated strings (`$"Score: {score}"`) | F-strings (`f"Score: {score}"`) |
| **Function arguments** | Positional, named, and default arguments | Positional, named, and default arguments |

## 5. When to choose which

* **Choose C#** when building cross-platform backend services, desktop or cloud
  applications, or large enterprise systems that rely on the .NET runtime,
  `async`/`await`, LINQ, and the NuGet ecosystem.
* **Choose Sapphire** when you want C#-level static typing and expressive syntax
  without GC pauses, `IDisposable`/`using` boilerplate, advisory nullability, or
  class vtable overhead—backed by uniform compile-time null safety, scope-bound
  exclusivity, deterministic block-scoped RAII, and opt-in prototypes.
