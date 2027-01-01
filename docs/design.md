# Core design ideas

Sapphire is a statically typed general-purpose programming language that pairs
systems-style memory safety with dynamic prototyping ergonomics. Its toolchain
compiles `.sp` files to readable Python and Lua (including host environments
such as Love2D) as well as standalone native binaries via its Stage 1 Rust/LLVM
backend, enforcing one strict static type, ownership, and arena-safety model
across every target.

Rather than re-listing every grammar rule from the
[language specification](SPEC.md), this page walks through the six design ideas
that define Sapphire's character—and the deliberate trade-offs it makes.

## Typed, opt-in prototypes in lexical arenas

Most languages force a binary choice between rigid, statically typed structs and
untyped dynamic prototype objects. Game engines, simulations, and UI systems
frequently want both: strict types for core logic, and live archetype
inheritance ("an elite goblin inherits everything from a base goblin except its
health, and tuning the base goblin's speed updates every live clone").

Sapphire makes prototypal delegation **opt-in**, **statically typed**, and
**data-only** through `proto` and `clone`:

```sapphire
struct Stats {
  var speed: float = 4.0;
  var armor: int = 2;
}

proto Goblin {
  var stats: Stats;
  var health: int = 50;
  let name: String;
}

func main() {
  var arena = Arena();

  var base = Goblin {
    name = "Goblin",
    stats = Stats { speed = 4.0, armor = 2 }
  } in arena;

  var elite = clone base {
    self.health = 150;  // Local property shadowing
  };

  // Live delegation: base updates flow to clones that did not shadow the field
  base.stats.speed = 5.5;
  print(f"{elite.name}: {elite.health} HP, speed {elite.stats.speed}");

  // Copy-on-write: mutating a nested field on a clone isolates the prototype
  elite.stats.armor = 10;
  print(f"Base armor: {base.stats.armor}, elite armor: {elite.stats.armor}");
}
```

Three design constraints keep prototypes predictable and fast:

* **Data-only delegation**: Only fields delegate dynamically through
  `__proto__`. Methods remain statically dispatched on the concrete type, so
  `proto` types never introduce virtual-method tables.
* **Copy-on-write (CoW) isolation**: Mutating a nested reference field on a
  clone shallow-copies that nested object onto the clone first, preventing
  accidental cross-instance mutation of the base prototype.
* **Lexical `Arena` lifetimes**: Every `proto` instance lives inside an explicit
  mutable `Arena` (`in arena`). The compiler enforces scope and reverse
  declaration (LIFO) outlives checks so prototype handles cannot escape their
  arena, and directional lineage exclusivity prevents mutating a base prototype
  while borrowing one of its clones in the same call.

Try it live:
[Scoped Arenas & Live Prototypes in the playground](https://sapphire-lang.org/playground/?sample=arena_demo).

## Lifetime-annotation-free memory safety

Rust proves that compile-time ownership eliminates whole classes of memory bugs
without garbage collection, but first-class references (`&'a T`) require
lifetime annotations and add borrow-checker friction around graphs. Sapphire
takes a deliberate middle ground centered on a **lifetime-annotation-free
borrow checker** (**local borrow checker** for short) and **owned value
storage**:

* **Second-class borrows (no first-class reference types)**: Unlike Rust's
  first-class, lifetime-polymorphic borrow checker or C++'s unchecked `T&`
  references, Sapphire omits reference types from structs, collections, and
  function return types. Keeping borrows strictly local to a function body or
  call is what eliminates `'a` lifetime annotations without sacrificing static
  memory safety.
* **Const-ref by default**: Non-primitive arguments (`struct`, `proto`,
  `String`, arrays, maps) pass by constant reference automatically without `&`
  sigils. Mutable parameters require an explicit `var` modifier, and mutating
  methods require `var func`.
* **Call-site exclusivity and container freezes**: Within any call, a borrowed
  path (including member chains like `player.pos` and subscript projections
  like `items[i]`) cannot be passed mutably if an overlapping path is also
  borrowed in the same call. Active `for-in` loops and collection callbacks
  freeze the source container against structural mutation (`push`, `remove`,
  `clear`).
* **Owned fields, NLL local borrows, implicit moves & explicit `copy`**:
  Struct fields and collections always hold owned values, eliminating lifetime
  parameters on types altogether. Locally, binding a regular `struct` or
  dynamic collection (`let b = a;` / `var b = a;`) creates a zero-copy
  non-lexical-lifetime (NLL) local borrow (freezing the source until `b`'s last
  use), owned non-RAII locals implicitly move into owning sinks (`push`,
  literals, field writes, `return`), and independent duplicates require
  explicit `copy <expr>` (invoking `func __copy__()` when defined).
* **Deterministic LIFO RAII**: Structs defining `func __del__()` become
  move-only, require explicit `move x` transfers, and run destructors in reverse
  declaration order across scope exits, reassignments, early returns, and
  conditional branches (via drop flags).

```sapphire
struct FileHandle {
  let path: String;
  var open: bool = true;
}

impl FileHandle {
  var func close() {
    if self.open {
      self.open = false;
      print(f"Closed {self.path}");
    }
  }

  func __del__() {
    self.close();
  }
}

func borrow_handle(var handle: FileHandle) {
  print(f"Using {handle.path}");
}

func main() {
  var log_file = FileHandle { path = "session.log" };
  borrow_handle(handle = log_file);
  let transferred = move log_file;
  print(f"Owner now holds {transferred.path}");
}
```

For recursive data structures and objects that must outlive a lexical scope,
Sapphire provides unique heap ownership (`Ref<T>`), deeply immutable
reference-counted sharing (`SharedRef<T>`), and cycle-safe `WeakRef<T>`. Mutable
cyclic graphs live inside lexical `Arena`s rather than runtime-checked
`RefCell` wrappers.

Try it live:
[Deterministic RAII & `__del__` in the playground](https://sapphire-lang.org/playground/?sample=raii_resource_demo).

## Syntactic delegation without up-casting or vtables

Classical OOP couples data reuse with runtime polymorphism through inheritance
hierarchies, vtables, and implicit up-casting. Languages that ban inheritance
entirely avoid those traps but push developers into tedious manual method
forwarding.

Sapphire splits the two concerns cleanly:

* **Multi-parent syntactic delegation**: `struct Player: Position, Health`
  inlines parent fields and auto-forwards parent methods at compile time.
  Up-casting (`player as Position`) is statically prohibited, preventing object
  slicing and dispatch ambiguity.
* **Zero-vtable traits**: Behavioral polymorphism belongs exclusively to
  `trait`s. Traits support default method bodies, transitive inheritance across
  delegated structs, and partial child overrides (`impl Trait for Child` need
  only list overridden methods). Explicit `<T>` generics monomorphize
  statically today; direct trait parameters are checked statically and erased
  on the transpiled backends (with full native monomorphization on the AOT
  roadmap).

```sapphire
struct Position {
  var x: float = 0.0;
  var y: float = 0.0;
}

impl Position {
  var func move_by(dx: float, dy: float) {
    self.x += dx;
    self.y += dy;
  }
}

struct Health {
  var hp: int = 100;
}

struct Player: Position, Health {
  let name: String;
}

trait Damageable {
  var func take_damage(amount: int);

  func is_alive(): bool {
    return true;
  }
}

impl Damageable for Player {
  var func take_damage(amount: int) {
    self.hp = self.hp > amount ? self.hp - amount : 0;
  }

  func is_alive(): bool {
    return self.hp > 0;
  }
}

func apply_hit(var target: Damageable, dmg: int) {
  target.take_damage(amount = dmg);
  print(f"Alive: {target.is_alive()}");
}

func main() {
  var hero = Player { name = "Aria", x = 4.0, y = 8.0 };
  hero.move_by(dx = 2.0, dy = -1.0);  // Forwarded from Position
  apply_hit(target = hero, dmg = 35);
  print(f"{hero.name} at ({hero.x}, {hero.y}) has {hero.hp} HP");
}
```

### Struct delegation vs. prototypes

Both `struct Child: Parent1, Parent2` and `proto` / `clone` use the word
*delegation*, but they solve different problems at different stages:

| Aspect | `struct Child: Parent1, Parent2` | `proto` + `clone` |
| :--- | :--- | :--- |
| **When it happens** | Compile time (type-level) | Runtime (instance-level) |
| **What is shared** | Fields **and** inherent/trait methods (static dispatch) | **Data-only** live field values (`__proto__`); methods stay static on the type |
| **Parents** | Multiple parent structs | Single live prototype instance (`__proto__`) |
| **Live updates** | No—each instance owns its own inlined fields | Yes—edits to `base` flow live to unshadowed fields on clones (CoW on nested edits) |
| **Allocation** | Standard owned value (no `Arena` needed) | Must live inside a scoped `Arena` (`in arena`) |

Try it live:
[Multi-Parent Structural Delegation in the playground](https://sapphire-lang.org/playground/?sample=multi_parent_delegation_demo).

## Construction-contract encapsulation

Instead of per-member visibility keywords (`public`, `private`, `protected`,
`internal`), Sapphire uses two simple structural rules:

1. **Module-level export manifests**: Everything in a file is private by
   default unless listed in a single `export { ... }` manifest block, giving
   readers and reviewers one place to inspect a module's public surface.
2. **Constructor-enforced invariants**: A `struct` without `__init__` is a
   transparent plain-data record whose fields can be constructed with
   `Point { x = 1.0, y = 2.0 }` and mutated directly on `var` bindings. Adding
   an `__init__` constructor opts into encapsulation: external modules must
   construct instances through `StructName(...)` and mutate state through
   explicit `var func` methods rather than writing fields directly. (`proto`
   types intentionally omit `__init__`—using `Proto { ... } in arena`, `clone`,
   or `static func` factories instead—so runtime `clone` field shadowing never
   conflicts with constructor-enforced invariants.)

```sapphire
// Plain data record: direct curly-brace init and direct field mutation
struct Point {
  var x: float = 0.0;
  var y: float = 0.0;
}

// Constructed type: __init__ enforces invariants; curly-brace init disallowed
struct BoundedCounter {
  var value: int;
  let limit: int;
}

impl BoundedCounter {
  func __init__(limit: int) {
    self.value = 0;
    self.limit = limit > 0 ? limit : 1;
  }

  var func increment() {
    if self.value < self.limit {
      self.value += 1;
    }
  }
}

func main() {
  var p = Point { x = 3.0, y = 4.0 };
  p.x = 5.0;

  var counter = BoundedCounter(limit = 2);
  counter.increment();
  print(f"Point x={p.x}, counter={counter.value}/{counter.limit}");
}
```

## Expressive, exception-free control flow

Sapphire omits throwable exceptions (`try`/`catch`/`throw`) so control flow
never hides unwinding jumps. In their place, the language combines several
ergonomic constructs so explicit error handling stays concise:

* **Optionals (`T?`) and `none`**: Null pointers do not exist; optional values
  are handled with safe chaining (`?.`), nil-coalescing (`??`), and conditional
  unwrapping (`if let ?=`, `if var ?=`).
* **Swift-style `guard` clauses**: `guard let x ?= opt; x > 0 else { return; }`
  checks preconditions up front, promotes unwrapped bindings into the enclosing
  scope, and statically verifies that the `else` block exits.
* **Exhaustive `match` expressions**: Value-producing `match` expressions check
  exhaustiveness over enums, booleans, and optionals, with explicit `yield`
  inside multi-statement block arms.
* **Readable call sites**: Named arguments, default parameter values, f-string
  interpolation, and multiple return destructuring keep call sites
  self-documenting.

```sapphire
enum Status {
  Ready,
  Cooldown,
  Defeated,
}

func describe_turn(target_hp: int?, status: Status): String {
  guard let hp ?= target_hp; hp > 0 else {
    return "No active target";
  }

  return match status {
    Status.Ready -> f"Ready to act ({hp} HP)",
    Status.Cooldown -> f"Recovering ({hp} HP)",
    Status.Defeated -> "Defeated",
  };
}

func main() {
  print(describe_turn(target_hp = 42, status = Status.Ready));
  print(describe_turn(target_hp = none, status = Status.Cooldown));
}
```

Try it live:
[Pattern Matching & Enums in the playground](https://sapphire-lang.org/playground/?sample=match_demo).

## Host interop and live iteration

A new language is most useful when it meets existing ecosystems where they are.
Sapphire models external host environments directly inside its type system:

* **`@extern` and `@export`**: Bind host globals and libraries with `@extern`,
  describe host APIs with traits, and export callbacks directly (such as
  `@export("love.update")`) with zero wrapper overhead.
* **Source maps and stack-trace demangling**: Transpiled Lua builds emit
  Source Map v3 files (`.lua.map`) and embed compact line-mapping tables so
  runtime errors—including Love2D's graphical crash screen—report original
  `.sp` filenames, line numbers, and source snippets.
* **Live development & hot-reloading (`--dev`)**: File watching incrementally
  re-transpiles modules on save; on Lua/Love2D, it patches struct and prototype
  methods in place without discarding live state and triggers `@on_reload`
  lifecycle hooks (on Python and standalone Lua, it automatically restarts the
  process).

See [Host interop and Love2D](host_interop.md) for full examples targeting both
Lua and Python hosts.

## Design lineage and what is unique

Evaluating a new language is easier when it is clear what builds on proven
ideas from existing languages and what explores genuinely new ground.

### Thoughtful synthesis from prior art

Much of Sapphire's day-to-day ergonomics deliberately combines well-tested
mechanisms rather than reinventing syntax for its own sake:

* **Optionals, `guard`, and value-oriented APIs (Swift):** `T?`, safe chaining
  (`?.`), nil-coalescing (`??`), `guard let ?=`, named arguments, and
  exclusivity-based mutation rules draw directly from Swift's readability and
  safety ergonomics.
* **Deterministic RAII, moves, and exhaustive `match` (Rust and C++):**
  Block-scoped LIFO `__del__` teardown, move-only resource types, explicit
  ownership transfer (`move`), and value-producing exhaustive `match`
  expressions follow proven zero-GC systems patterns—without Rust's `'a`
  lifetime annotations or C++'s implicit copies and exceptions.
* **Syntactic struct composition (Go):** Multi-parent struct delegation
  (`struct Player: Position, Health`) brings concise field and method
  forwarding without class hierarchies, vtables, or struct up-casting.
* **Readable scripting ergonomics (Python and Lua):** F-string interpolation,
  clean module imports, lightweight prototypes, and direct host-runtime
  bindings make Sapphire comfortable for rapid iteration.
* **Closed-world traits and stackless coroutines:** Compiling heterogeneous
  trait collections to closed tagged unions and `Coroutine<T>` generators to
  flat state machines draws on established whole-program compilation
  techniques.

### Genuinely distinctive to Sapphire

Where Sapphire steps beyond recombining familiar features is in four cohesive
design choices:

* **Statically typed, data-only, CoW prototypes in lexical arenas:**
  Prototypal delegation has historically lived inside dynamically typed,
  garbage-collected languages. Pairing live parent-chain field delegation and
  path-copying Copy-on-Write (`proto` / `clone`) with zero-vtable static
  methods, compile-time lexical `Arena` escape checks, and directional lineage
  exclusivity (blocking mutation of a base prototype while borrowing one of its
  clones in the same call) is rare among systems languages.
* **Automatic interprocedural `self`-field projection:** Rather than requiring
  view-type annotations or forcing awkward workarounds when a mutating method
  only touches disjoint fields, Sapphire analyzes which fields of `self` each
  `var func` accesses so calls like `self.record(item)` compile cleanly while
  borrowing another field of `self`.
* **Construction-contract encapsulation:** Sapphire drops `public`, `private`,
  and `protected` member modifiers altogether. Module visibility lives in one
  `export { ... }` manifest, and per-type field encapsulation is governed
  purely by whether a struct defines `__init__` (opaque invariants) or omits it
  (transparent data record).
* **One static systems model from scripting hosts to native LLVM:** Designing a
  single ownership, exclusivity, and arena specification that targets
  trace-friendly LuaJIT (with live `--dev` hot-reloading), Python, and zero-GC
  native LLVM 18 binaries—validated for semantic and panic parity across all
  three—gives developers one language across rapid host prototyping and
  standalone native builds (see [native_compiler.md](native_compiler.md) and
  [distinctive_internals.md](distinctive_internals.md)).

## Deliberate omissions and trade-offs

Every language design is shaped as much by what it leaves out as by what it
includes. Sapphire makes several explicit trade-offs:

* **No first-class reference types (`&'a T` / `T&`)**: Sapphire's borrow
  checker is deliberately **second-class**: borrows exist as function
  parameters, local NLL bindings, optional unwraps, and non-escaping
  closures/coroutines, never as storable types inside struct fields,
  collections, or function return values. Omitting first-class references is
  what makes lifetime-annotation-free memory safety possible without C++-style
  dangling pointers—trading away custom zero-copy interior-reference getters
  and sub-slice views in exchange for zero `'a` annotations.
* **Transpiled backends first, staged native compilation:** Sapphire shipped
  production Python and Lua transpilers first to enable immediate host
  interoperability and fast semantic iteration on a real work-in-progress game
  codebase, then built its Stage 1 Rust/LLVM 18 native backend on top of the
  same verified frontend and MIR (see [native_compiler.md](native_compiler.md)
  and [roadmap.md](roadmap.md)).
* **Scalar and string-backed enums**: `enum` types are integer- or
  string-backed rather than algebraic payload types. Fallible functions that
  need richer failure detail than `T?` return multiple values (e.g.
  `Value?, ErrorCode`). See
  [Language proposals and design decisions](proposals.md) for post-`0.1`
  sum-type proposals.
* **Unbounded monomorphized generics**: Generic declarations (`struct Stack<T>`,
  `func id<T>`) do not use definition-site trait bounds (`<T: Trait>`); like C++
  templates or Zig comptime generics, type errors inside generic bodies are
  checked at each concrete instantiation site.
* **No throwable exceptions or shared-memory threads**: Fallibility is explicit
  in function signatures, and concurrency is designed around share-nothing
  isolates rather than shared mutable memory with locks.
* **Compact standard library**: Sapphire ships a small cross-backend standard
  library (`std.math`, `std.fs`, `std.os`, `std.time`, `std.utf8`,
  `std.testing`) and relies on `@extern` bindings for host-runtime libraries.

## Further reading

* [Quickstart](quickstart.md) — Install Sapphire and run your first program.
* [Distinctive language and compiler internals](distinctive_internals.md) —
  Concrete static analyses, native `SpProto` and `Coroutine` lowering, and
  trace-preserving LuaJIT codegen behind Sapphire's distinctive ideas.
* [Native compiler and verification](native_compiler.md) — Why Sapphire started
  with a full Python/Lua compiler, its five-layer LLVM verification stack, and
  honest trade-offs.
* [Roadmap and native backend](roadmap.md) — Current Stage 1 native status,
  Stage 2 pure-Rust frontend plans, and post-0.1 exploration.
* [Language proposals and design decisions](proposals.md) — Authoritative list
  of evaluated post-`0.1` language and stdlib proposals.
* [Language specification](SPEC.md) — Complete formal rules for syntax, types,
  ownership, arenas, traits, and coroutines.
* [Host interop and Love2D](host_interop.md) — Binding Lua and Python host APIs,
  source maps, and `--dev` live hot-reloading.
* [AI agents and human readability](ai_agents.md) — Explicit syntax,
  `sapphire check --json`, and honest trade-offs for agent workflows.
* Language comparisons: [C++](cpp_comparison.md), [C#](csharp_comparison.md),
  [Go](go_comparison.md), [Lua](lua_comparison.md),
  [Python](python_comparison.md), [Rust](rust_comparison.md),
  [Swift](swift_comparison.md), and [TypeScript](typescript_comparison.md).
