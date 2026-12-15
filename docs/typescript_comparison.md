# Sapphire vs. TypeScript

This document compares **Sapphire** and **TypeScript** as programming languages,
examining how their type systems, null safety, mutability models, object
architectures, error handling, and memory semantics differ.

## 1. Overview and design philosophy

TypeScript brought static type checking, structural interfaces, and null-safety
narrowing to the JavaScript ecosystem, making large codebases far easier to
refactor without abandoning familiar syntax.

Because TypeScript is a compile-time-erased superset of JavaScript, however, it
inherits several recurring trade-offs from its host semantics:

* **Erased types and unsound escape hatches**: Type annotations disappear at
  runtime; `any`, type assertions (`as T`), non-null assertions (`!`), and
  untyped boundaries can still introduce `undefined`, `null`, or wrong object
  shapes at runtime.
* **Two absence values and shallow `readonly`**: Developers juggle both `null`
  and `undefined`, `const` only freezes variable rebinding (not object or array
  mutation), and `readonly` is shallow and unchecked against aliasing.
* **Garbage collection and opt-in disposal**: JavaScript engines rely on tracing
  GC; deterministic resource cleanup requires `Symbol.dispose` plus explicit
  `using` declarations at every call site.
* **Single `number` type and untyped exceptions**: Standard `number` is always a
  64-bit IEEE-754 float (limiting exact integers to 53 bits without `bigint`),
  and `throw`/`try`/`catch` permits throwing any arbitrary value.

Sapphire keeps TypeScript's approachable, modern syntax while making types
sound end-to-end—adding uniform compile-time optionals (`T?` and `guard`),
explicit mutability with **scope-bound exclusivity**, distinct `int`/`float`
types, deterministic block-scoped RAII, and zero-vtable traits.

## 2. Detailed language comparison

### 2.1 Sound optionals and `guard` vs. `null`, `undefined`, and narrowing

TypeScript models absence through union types (`string | null | undefined`)
combined with optional chaining (`?.`), nullish coalescing (`??`), and
control-flow narrowing. Soundness depends on compiler flags (`strictNullChecks`,
`noUncheckedIndexedAccess`) and can be bypassed with `!`, `as`, or `any`.

Sapphire has a single empty value (`none`), no `any` escape hatch, and enforces
`T?` uniformly across every lookup and call site—adding `guard let ?=` for flat
early-exit narrowing alongside `?.` and `??`
([docs/SPEC.md (Optionals and Null Safety)](SPEC.md#optionals-and-null-safety)):

```typescript
// TypeScript: Narrowing over undefined/null depends on strict compiler flags
interface User {
  readonly name: string;
  readonly email: string | null;
  active: boolean;
}

function activeEmail(users: Map<string, User>, id: string): string {
  const user = users.get(id);
  if (user === undefined || !user.active) {
    return "unknown";
  }
  return user.email ?? "unknown";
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

### 2.2 Mutability and scope-bound exclusivity vs. `const` and `readonly`

In TypeScript, `const` only prevents reassigning the binding itself—the object
or array behind it remains freely mutable. `readonly` properties and
`ReadonlyArray<T>` are shallow and can be aliased by a mutable reference
pointing to the same object.

In Sapphire:

* **Constant reference by default**: Non-primitives (`struct`, `Array`, `Map`,
  `String`, `proto`) pass by read-only reference automatically
  ([docs/SPEC.md (Calling Conventions)](SPEC.md#calling-conventions-vs-storage-semantics)).
* **Explicit `var` contracts**: Functions that mutate an argument must mark the
  parameter `var`, and mutating methods must be declared `var func`. Immutable
  `let` bindings cannot be passed to `var` parameters.
* **Scope-bound exclusivity**: Call-site aliasing rules statically reject
  conflicting mutable borrows (such as `apply_damage(goblin, goblin)` or
  `items.push(items[0])`) and freeze collections during `for-in` and
  `.map()`/`.filter()` iteration
  ([docs/SPEC.md (Scope-Bound Aliasing Rules)](SPEC.md#scope-bound-aliasing-rules-call-site-reference-exclusivity)).

```typescript
// TypeScript: const does not prevent object mutation; aliasing is unchecked
interface Unit {
  hp: number;
  readonly atk: number;
}

function applyDamage(attacker: Readonly<Unit>, defender: Unit): void {
  defender.hp -= attacker.atk;
}
// applyDamage(goblin, goblin) compiles and silently aliases both parameters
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

### 2.3 Structs, traits, and `proto` vs. classes, interfaces, and JS prototypes

TypeScript layers structural interfaces and `class` syntax over JavaScript's
prototype-based object model. Every object is heap-allocated, class inheritance
permits up-casting and dynamic method overriding, and prototypal delegation
(`Object.create`) shares nested mutable objects silently unless manually cloned.

Sapphire separates **flat value layout**, **polymorphic contracts**, and
**opt-in prototypes**:

1. **Syntactic delegation (`struct Child: Parent1, Parent2`)**: Inlines parent
   fields and forwards methods statically at compile time with zero vtables and
   no struct up-casting
   ([docs/SPEC.md (Static Structural Inheritance)](SPEC.md#static-structural-inheritance)).
2. **Explicit zero-vtable traits**: `impl Trait for Struct` checks contracts
   statically without structural accidental matching or runtime prototype
   lookups
   ([docs/SPEC.md (Traits)](SPEC.md#traits-compile-time-contracts-and-implicit-subtyping)).
3. **Typed prototypes with Copy-on-Write (`proto` and `clone`)**: When live
   template delegation is desired, `proto` allocates inside a lexical `Arena`
   and automatically isolates nested mutations via Copy-on-Write
   ([docs/SPEC.md (Prototypal State Delegation)](SPEC.md#prototypal-state-delegation-proto-and-clone)).

```typescript
// TypeScript: Class inheritance over JS prototype chains + structural interface
interface Renderable {
  render(): void;
}

class Health {
  hp = 100;
  takeDamage(amount: number): void {
    this.hp -= amount;
  }
}

class Boss extends Health implements Renderable {
  phase = 1;
  render(): void {
    console.log(`Boss phase ${this.phase} (${this.hp} HP)`);
  }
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

### 2.4 Error handling: explicit fallibility vs. `try`/`catch` exceptions

TypeScript uses JavaScript's `throw`/`try`/`catch` mechanism. Because any value
can be thrown and exception types are not declared in function signatures,
caught values default to `unknown`, requiring runtime `instanceof` checks and
creating invisible stack-unwinding edges.

Sapphire omits throwable exceptions entirely
([docs/SPEC.md (Avoiding Throwable Exceptions)](SPEC.md#avoiding-throwable-exceptions)).
Fallible operations encode failure directly in their return types—via optionals
(`T?`), multiple return values (`T, bool`), or `enum`s with exhaustive `match`:

```typescript
// TypeScript: Untyped exceptions unwind the stack; catch receives unknown
function parsePort(raw: string): number {
  const value = Number.parseInt(raw, 10);
  if (!Number.isInteger(value) || value < 1 || value > 65535) {
    throw new Error("port out of range");
  }
  return value;
}

let port = 80;
try {
  port = parsePort("8080");
} catch {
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

### 2.5 Memory model and deterministic RAII vs. garbage collection and `using`

TypeScript executes on a tracing garbage-collected JavaScript runtime. Explicit
resource management (`using` with `Symbol.dispose`) is opt-in per call site;
forgetting `using` leaves resources open until manual cleanup or GC.

Sapphire uses a stack-first, lifetime-annotation-free memory model with
automatic deterministic teardown
([docs/SPEC.md (Memory Architecture)](SPEC.md#memory-architecture-arenas-and-smart-references)):

* **Block-scoped LIFO RAII**: Structs defining `func __del__()` run their
  destructors automatically in reverse declaration order on block exit, loop
  iteration end, `return`, `break`, or `continue`
  ([docs/SPEC.md (Deterministic Destructors)](SPEC.md#deterministic-destructors-__del__)).
* **Lexical `Arena`s**: Dynamic `proto` graphs live in a mutable `Arena` and are
  bulk-reclaimed in `O(1)` at scope exit with compile-time escape checking.
* **Explicit heap smart references**: Values that must outlive a lexical scope
  use move-only `Ref<T>` or deeply immutable `SharedRef<T>` / `WeakRef<T>`.

```typescript
// TypeScript: Explicit try/finally or `using` + Symbol.dispose per call site
class ScopedLock implements Disposable {
  constructor(readonly label: string) {}
  [Symbol.dispose](): void {
    console.log(`Releasing ${this.label}`);
  }
}

{
  using lock = new ScopedLock("save_slot");
  console.log(`Holding ${lock.label}`);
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

### 2.6 Enums, exhaustive `match`, and numeric precision

TypeScript represents all `number` values as 64-bit IEEE-754 floats (requiring
`bigint` for 64-bit integers) and checks `switch` exhaustiveness indirectly via
a `never` helper function rather than a built-in `match` expression.

Sapphire distinguishes `int` from `float` statically and provides first-class
`enum`s with compile-time exhaustive `match` expressions
([docs/SPEC.md (Match Expressions)](SPEC.md#match-expressions)):

```typescript
// TypeScript: String union + switch with manual never exhaustiveness check
type Weather = "clear" | "rain" | "storm";

function assertNever(value: never): never {
  throw new Error(`Unexpected: ${value}`);
}

function visibility(weather: Weather): number {
  switch (weather) {
    case "clear": return 1.0;
    case "rain":  return 0.65;
    case "storm": return 0.25;
    default:      return assertNever(weather);
  }
}
```

```sapphire
// Sapphire: First-class enum with built-in exhaustive match expression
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

### 2.7 Execution model: stackless coroutines vs. event loop and `async`/`await`

TypeScript inherits JavaScript's single-threaded event loop, `Promise`s,
`async`/`await`, and generator functions (`function*`), which excel at
asynchronous I/O and UI event handling.

Sapphire provides statically typed stackless coroutines (`Coroutine<T>` and
`Coroutine<void>`) stepped explicitly via `.step(): T?`, `.is_done()`, and
`.reset()`, with compile-time checks preventing RAII resources or escaping
borrows from dangling across `yield`—paired with share-nothing thread isolation
([docs/SPEC.md (Coroutines)](SPEC.md#coroutines-coroutinet)):

```typescript
// TypeScript: Generator returning IteratorResult<number, void>
function* countdown(start: number): Generator<number, void, void> {
  for (let n = start; n > 0; n--) {
    yield n;
  }
}
```

```sapphire
// Sapphire: Statically typed Coroutine<int> stepped via .step(): int?
func countdown(start: int): Coroutine<int> {
  var n = start;
  while n > 0 {
    yield n;
    n -= 1;
  }
}

func main() {
  var gen = countdown(3);
  while !gen.is_done() {
    if let tick ?= gen.step() {
      print(f"Tick {tick}");
    }
  }
}
```

## 3. Explicit trade-offs: what Sapphire gives up vs. TypeScript

Sapphire makes deliberate concessions where TypeScript optimizes for the web and
JavaScript ecosystem:

| Dimension | TypeScript | Sapphire | Rationale / concession in Sapphire |
| :--- | :--- | :--- | :--- |
| **Web and npm ecosystem** | Native browser target (via JS emission) and the massive npm registry. | Targets Python and Lua today with `@extern`/`@export` host interop; native AOT/LLVM on the roadmap. | **Trade-off:** Sapphire does not target browsers or npm directly. In exchange, it enforces sound runtime semantics without JS quirks. |
| **Type-level programming** | Structural typing, union/intersection algebra, mapped, conditional, and template-literal types. | Nominal structs, generics, optionals (`T?`), enums, and explicit traits. | **Trade-off:** No type-level string manipulation or structural duck-typing. In exchange, type errors stay simple and compilation stays fast and predictable. |
| **Gradual typing over JS** | Incremental adoption file-by-file over existing JavaScript with `any` escape hatches. | Sound static typing across all modules with no `any` type. | **Trade-off:** Cannot mix untyped code inside the same type system. In exchange, compile-time type and null guarantees hold without holes. |
| **Built-in async I/O** | First-class `Promise` and `async`/`await` over the JS event loop. | Deterministic frame-steppable `Coroutine<T>` plus share-nothing thread isolates. | **Trade-off:** No microtask-scheduled async I/O runtime built in. In exchange, execution order is explicit and deterministic. |
| **Tooling maturity** | Ubiquitous IDE support, bundlers, linters, and language server ecosystem. | Emerging toolchain (transpiler, native test runner, LSP server, VS Code extension). | **Trade-off:** Younger ecosystem while Sapphire's native compiler and tooling mature. |

## 4. Feature summary matrix

| Feature | TypeScript | Sapphire |
| :--- | :--- | :--- |
| **Type soundness** | Erased at runtime; `any`, `as`, and `!` escape hatches | Enforced static types; no `any` or `!` bypass |
| **Null safety** | `null` + `undefined` (flag-dependent) | Single `none`, uniform `T?`, `guard ?=`, `?.`, `??` |
| **Numbers** | IEEE-754 float `number` (+ separate `bigint`) | Distinct `int` and `float` types |
| **Mutability** | Rebinding-only `const`; shallow `readonly` | Const-ref default, explicit `var` and `var func` |
| **Aliasing safety** | Unchecked at compile time | Scope-bound exclusivity and iteration freezes |
| **Object model** | Structural interfaces, JS classes, prototype chains | Flat `struct` delegation, `trait`s, CoW `proto` in `Arena` |
| **Error handling** | Untyped `throw`/`try`/`catch` (`unknown`) | Optionals (`T?`), multi-returns, `guard`, exhaustive `match` |
| **Memory and cleanup** | Tracing GC + opt-in `using` (`Symbol.dispose`) | Stack-first LIFO RAII (`__del__`) and lexical `Arena`s |
| **Enums and matching** | Union types + `switch` (manual `never` check) | First-class `enum` and compile-time exhaustive `match` |
| **Coroutines / async** | Event loop `async`/`await` + `function*` generators | Statically typed `Coroutine<T>` with `.step(): T?` |
| **Encapsulation** | ES module `export` + `private`/`protected` class fields | Private by default, `export { ... }`, `__init__` write lock |

## 5. When to choose which

* **Choose TypeScript** when building browser front-ends, full-stack web
  applications, or tools that depend directly on JavaScript runtimes, npm
  packages, and structural type-level APIs.
* **Choose Sapphire** when you want modern static typing and clean syntax
  without erased-type loopholes, `null`/`undefined` splits, GC pauses, or
  mutable-aliasing bugs—backed by sound optionals, scope-bound exclusivity,
  deterministic RAII cleanup, and opt-in Copy-on-Write prototypes.
