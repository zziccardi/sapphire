# Sapphire vs. Go

This document compares **Sapphire** and **Go** as programming languages,
examining their shared emphasis on simplicity and composition alongside key
differences in null safety, mutability, memory management, error handling, and
concurrency.

## 1. Overview and design philosophy

Go proved that a statically typed language can remain small, readable, and fast
to learn by omitting class hierarchies, exceptions, and complex lifetime
annotations in favor of structs, composition, and interfaces.

Sapphire shares that preference for straightforward code and composition over
inheritance, but addresses several recurring friction points in Go:

* **Pervasive `nil` and zero-value traps**: Pointers (`*T`), slices, maps, and
  interfaces can all be `nil` (including typed-`nil` interfaces), leading to
  runtime panics when forgotten.
* **Repetitive `if err != nil` checks**: Without first-class optionals,
  `guard`, or sum-type pattern matching, error and absence checks repeat manual
  branching throughout a function.
* **No read-only reference contract**: Passing `*T`, slices, or maps gives the
  callee unrestricted write access, and aliased mutations are unchecked at
  compile time.
* **Garbage collection and function-scoped `defer`**: Tracing GC adds runtime
  pauses and allocation tracking overhead, while `defer` runs only when the
  enclosing function exits rather than at block or loop boundaries.

Sapphire keeps Go's low-ceremony feel while adding compile-time null safety,
explicit mutability with **Scope-Bound Exclusivity**, deterministic
block-scoped RAII and lexical `Arena`s, zero-vtable traits, and exhaustive
`match`.

## 2. Detailed language comparison

### 2.1 Optionals and `guard` vs. `nil` pointers and `if err != nil`

In Go, pointers, interfaces, slices, and maps default to `nil`, and fallible
functions conventionally return `(T, error)` or `(T, bool)` checked with
explicit `if` blocks at every step.

Sapphire eliminates raw pointers and untyped `nil`. Absence is encoded in the
type system (`T?` with `none`), unwrapped via `guard let ?=`, `if let ?=`,
`?.`, or `??`, and combined with multiple return values (`T, bool`) when extra
status is needed
([docs/SPEC.md (Optionals and Null Safety)](SPEC.md#optionals-and-null-safety)):

```go
// Go: Comma-ok lookup and nil pointer checks
type User struct {
	Name   string
	Active bool
	Score  int
}

func activeScore(users map[string]*User, id string) (int, bool) {
	u, ok := users[id]
	if !ok || u == nil || !u.Active {
		return 0, false
	}
	return u.Score, true
}
```

```sapphire
// Sapphire: Explicit optionals and guard promotion keep the happy path flat
struct User {
  let name: String;
  var active: bool;
  var score: int;
}

func active_score(users: [String: User], id: String): int? {
  guard let user ?= users.get(id); user.active else {
    return none;
  }
  return user.score;
}
```

### 2.2 Explicit mutability and Scope-Bound Exclusivity vs. pointers and slices

Go has no `const` references or read-only slices and maps. Passing `*Config` or
`[]Unit` permits the callee to mutate the caller's data, and mutating a slice
or map through aliased references is unchecked at compile time.

In Sapphire:

* **Constant reference by default**: Non-primitives (`struct`, `Array`, `Map`,
  `String`, `proto`) pass by read-only reference without pointer syntax (`*` or
  `&`)
  ([docs/SPEC.md (Calling Conventions)](SPEC.md#calling-conventions-vs-storage-semantics)).
* **Explicit `var` contracts**: Parameters that mutate caller state must be
  marked `var`, and mutating methods must be declared `var func`. Immutable
  `let` bindings cannot be passed to `var` parameters.
* **Scope-Bound Exclusivity**: Call-site aliasing rules statically reject
  conflicting mutable borrows (such as passing the same mutable variable twice
  or `items.push(items[0])`), and collections are frozen during `for-in`
  iteration
  ([docs/SPEC.md (Scope-Bound Aliasing Rules)](SPEC.md#scope-bound-aliasing-rules-call-site-reference-exclusivity)).

```go
// Go: Pointer receivers and parameters allow arbitrary mutation and aliasing
func applyDamage(attacker *Unit, defender *Unit) {
	defender.HP -= attacker.Atk
}
// applyDamage(u, u) compiles without warning and aliases attacker & defender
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

### 2.3 Struct delegation and traits vs. struct embedding and interfaces

Go promotes methods via struct embedding (`type Boss struct { Health }`) and
models polymorphism via structural interfaces (`interface { Render() }`).
However, Go interfaces are 2-word fat pointers (itable + data pointer) that
incur indirect dispatch and often force values to escape to the heap; embedded
methods also receive only the embedded inner struct as their receiver.

Sapphire separates structural composition from polymorphism with zero vtables
by default:

1. **Syntactic delegation (`struct Child: Parent1, Parent2`)**: Inlines parent
   fields and auto-forwards methods statically at compile time with direct
   dispatch, while prohibiting struct up-casting (`Child as Parent`) to prevent
   object slicing
   ([docs/SPEC.md (Static Structural Inheritance)](SPEC.md#static-structural-inheritance)).
2. **Zero-vtable traits**: Explicit `impl Trait for Struct` contracts dispatch
   statically via monomorphization, and heterogeneous `[Trait]` collections
   compile to contiguous closed tagged unions with direct branch tables. Vtable
   fat pointers are isolated to explicit `Dynamic<Trait>` at open library
   boundaries
   ([docs/SPEC.md (Traits)](SPEC.md#traits-compile-time-contracts-and-implicit-subtyping)).
3. **Opt-in prototypes (`proto` and `clone`)**: When live runtime template
   delegation is desired, `proto` provides typed field delegation inside a
   lexical `Arena` with Copy-on-Write isolation
   ([docs/SPEC.md (Prototypal State Delegation)](SPEC.md#prototypal-state-delegation-proto-and-clone)).

```go
// Go: Struct embedding + implicit interface (2-word fat pointer dispatch)
type Renderable interface {
	Render()
}

type Health struct{ HP int }
func (h *Health) TakeDamage(n int) { h.HP -= n }

type Boss struct {
	Health
	Phase int
}
```

```sapphire
// Sapphire: Compile-time syntactic delegation and zero-vtable traits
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

### 2.4 Memory model and deterministic RAII vs. garbage collection and `defer`

Go uses escape analysis plus a concurrent tracing garbage collector. Resource
cleanup relies on `defer`, which executes when the **enclosing function**
returns—not when an inner block or `for` loop iteration ends, so cleaning up
resources inside loops typically requires extracting a helper function.

Sapphire uses a stack-first, lifetime-annotation-free memory model with
deterministic block-scoped teardown
([docs/SPEC.md (Memory Architecture)](SPEC.md#memory-architecture-arenas-and-smart-references)):

* **Block-scoped LIFO RAII**: Structs defining `func __del__()` run their
  destructors deterministically in reverse declaration order at the end of any
  lexical `{ ... }` block, loop iteration, `return`, `break`, or `continue`
  ([docs/SPEC.md (Deterministic Destructors)](SPEC.md#deterministic-destructors-__del__)).
* **Lexical `Arena`s**: Dynamic `proto` graphs allocate into an explicit `var`
  `Arena` and are bulk-freed when the arena leaves scope, with compile-time
  escape checks preventing dangling references.
* **Explicit heap smart references**: Values that must outlive a lexical scope
  use move-only `Ref<T>` or deeply immutable `SharedRef<T>` / `WeakRef<T>`
  without GC pauses.

```go
// Go: defer runs at function exit, not loop-iteration exit
func processAll(paths []string) {
	for _, p := range paths {
		func() {
			f := openResource(p)
			defer f.Close()
			use(f)
		}()
	}
}
```

```sapphire
// Sapphire: __del__() runs deterministically at each loop iteration's end
struct Resource {
  let path: String;
}

impl Resource {
  func __del__() {
    print(f"Closed {self.path}");
  }
}

func process_all(paths: [String]) {
  for p in paths {
    let res = Resource { path = p };
    print(f"Using {res.path}");
  }  // res.__del__() runs here on every iteration
}
```

### 2.5 Enums and exhaustive `match` vs. `iota` constants and `switch`

Go has no sum types or first-class enums; developers use typed integer
constants with `iota`. Nothing stops a caller from passing an arbitrary integer
cast to that type, and `switch` statements are not checked for exhaustiveness
by the compiler.

Sapphire provides first-class `enum` declarations and compile-time exhaustive
`match` expressions, catching unhandled variants whenever a new case is added
([docs/SPEC.md (Match Expressions)](SPEC.md#match-expressions)):

```go
// Go: iota constants; missing cases in switch are not compile errors
type Weather int

const (
	WeatherClear Weather = iota
	WeatherRain
	WeatherStorm
)

func visibility(w Weather) float64 {
	switch w {
	case WeatherClear:
		return 1.0
	case WeatherRain:
		return 0.65
	default:
		return 0.25
	}
}
```

```sapphire
// Sapphire: First-class enum with compile-time exhaustive match
enum Weather {
  Clear,
  Rain,
  Storm,
}

func visibility(w: Weather): float {
  return match w {
    Weather.Clear -> 1.0,
    Weather.Rain  -> 0.65,
    Weather.Storm -> 0.25,
  };
}
```

### 2.6 Concurrency: goroutines and channels vs. coroutines and isolates

Go's flagship feature is lightweight M:N concurrency with `go` goroutines,
channels, and `select`. This excels for concurrent servers and I/O-bound
services, though shared memory across goroutines remains vulnerable to data
races (diagnosed at runtime with `-race`).

Sapphire optimizes for deterministic, jitter-free execution and data-race
freedom by construction:

* **Deterministic stackless coroutines (`Coroutine<T>`)**: Stepped explicitly
  with `.step(): T?`, `.is_done()`, and `.reset()`, ideal for frame-steppable
  simulations, state machines, and streaming generators, with compile-time
  checks preventing RAII values or escaping borrows across `yield`
  ([docs/SPEC.md (Coroutines)](SPEC.md#coroutines-coroutinet)).
* **Share-nothing thread isolation**: Arenas, `SharedRef<T>`, and module state
  are thread-local; cross-thread communication uses message passing, making
  data races impossible and eliminating atomic refcount overhead
  ([docs/SPEC.md (Memory Architecture)](SPEC.md#memory-architecture-arenas-and-smart-references)).

### 2.7 Module encapsulation and API ergonomics

Go ties symbol visibility to identifier capitalization (`Exported` vs.
`unexported`) and omits default and named function parameters (often prompting
config structs or functional-option closures).

Sapphire decouples visibility from naming and adds concise call-site syntax:

* **Explicit `export { ... }` manifests**: Modules are private by default with
  a single export list per file, and mutable module-level `var` bindings cannot
  be exported
  ([docs/SPEC.md (Module System)](SPEC.md#module-system-and-encapsulation)).
* **Construction-contract encapsulation**: Structs with `__init__` expose
  read-only field access externally while locking writes to `var func` methods
  in the defining module
  ([docs/SPEC.md (Member Encapsulation)](SPEC.md#member-encapsulation-via-construction-contract)).
* **Named and default parameters plus f-strings**: Functions support named
  arguments (`spawn(hp = 50, speed = 4.0)`), default values, and built-in
  string interpolation (`f"HP: {hp}"`).

## 3. Explicit trade-offs: what Sapphire gives up vs. Go

Sapphire makes deliberate concessions in areas where Go prioritizes cloud and
systems-service ergonomics:

| Dimension | Go | Sapphire | Rationale / concession in Sapphire |
| :--- | :--- | :--- | :--- |
| **Built-in M:N concurrency** | First-class `go` goroutines, channels, `select`, and `sync` primitives. | Deterministic single-threaded `Coroutine<T>` plus share-nothing thread isolates. | **Trade-off:** Sapphire does not schedule thousands of preemptive I/O goroutines over shared memory. In exchange, execution is deterministic and data races are structurally impossible. |
| **Native single-binary toolchain** | Mature native compiler with fast builds and trivial cross-compilation. | Transpiles to Python and Lua today; native AOT/LLVM backend on the roadmap. | **Trade-off:** Sapphire currently targets host runtimes and fast iteration (`--dev` hot-reload) while its native compiler matures. |
| **Open structural interfaces** | Any type with matching methods satisfies an interface implicitly across packages. | Explicit `impl Trait for Struct`; closed `[Trait]` tagged unions by default, opt-in `Dynamic<Trait>`. | **Trade-off:** Requires explicit `impl` blocks and opts into `Dynamic<Trait>` across open library boundaries. In exchange, accidental interface satisfaction is impossible and internal trait dispatch avoids vtables. |
| **Zero-effort heap escapes** | Escape analysis + tracing GC transparently heap-allocate values that outlive a scope. | Stack-first values, explicit lexical `Arena`s, and explicit `Ref<T>` / `SharedRef<T>`. | **Trade-off:** Developers choose when data lives in an `Arena` or smart heap reference. In exchange, cleanup is deterministic with no GC pauses. |
| **Networking and cloud stdlib** | Comprehensive `net/http`, `encoding/json`, `context`, and cloud ecosystem. | Focused standard library plus `@extern`/`@export` host interop. | **Trade-off:** Sapphire relies on host interop rather than duplicating Go's backend networking ecosystem. |

## 4. Feature summary matrix

| Feature | Go | Sapphire |
| :--- | :--- | :--- |
| **Null safety** | Nullable pointers, slices, maps, interfaces (`nil`) | Explicit optionals (`T?`), `none`, `guard ?=`, `?.`, `??` |
| **Error handling** | Multiple returns `(T, error)` + `if err != nil` | Optionals (`T?`), multi-returns, `guard`, exhaustive `match` |
| **Mutability** | Mutable pointers, slices, and maps; no const-ref | Const-ref default, explicit `var` and `var func` |
| **Aliasing safety** | Unchecked at compile time | Scope-Bound Exclusivity and iteration freezes |
| **Structural reuse** | Struct embedding (method promotion) | Syntactic delegation (`struct Child: Parent`) with no up-casting |
| **Polymorphism** | Implicit structural interfaces (fat pointers / itables) | Explicit `trait`s; zero-vtable `[Trait]`; opt-in `Dynamic<Trait>` |
| **Memory and cleanup** | Tracing GC + function-scoped `defer` | Stack-first block-scoped LIFO RAII (`__del__`) and `Arena`s |
| **Enums and matching** | `const` + `iota`, non-exhaustive `switch` | First-class `enum` and compile-time exhaustive `match` |
| **Concurrency** | M:N goroutines, channels, shared memory (`-race`) | Deterministic `Coroutine<T>` and share-nothing isolates |
| **Encapsulation** | Capitalization (`Exported` vs. `unexported`) | Private by default, `export { ... }`, `__init__` write lock |
| **Function arguments** | Positional only; no default or named arguments | Native positional, named, and default arguments |

## 5. When to choose which

* **Choose Go** when building networked backend services, CLIs, proxies, or
  distributed infrastructure where goroutines, single static binaries, and Go's
  networking standard library are the primary requirements.
* **Choose Sapphire** when you want Go-like simplicity and composition without
  `nil` panics, GC pauses, or `if err != nil` boilerplate—backed by
  compile-time null safety, explicit immutability, deterministic block-scoped
  RAII, exhaustive `match`, and opt-in prototypes.
