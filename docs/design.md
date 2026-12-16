# Core design ideas

Sapphire is a statically typed general-purpose programming language that pairs
systems-style memory safety with dynamic prototyping ergonomics. Today's
toolchain compiles `.sp` files to readable Python and Lua (including host
environments such as Love2D) while enforcing a strict static type, ownership,
and arena-safety model designed from day one to lower cleanly to native code.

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
without garbage collection, but lifetime annotations (`'a`) and borrow-checker
friction around graphs can slow iteration. Sapphire explores a middle ground
centered on **scope-bound exclusivity** and **owned value storage**:

* **Const-ref by default**: Non-primitive arguments (`struct`, `proto`,
  `String`, arrays, maps) pass by constant reference automatically without `&`
  sigils. Mutable parameters require an explicit `var` modifier, and mutating
  methods require `var func`.
* **Call-site reference exclusivity**: Within any call, a reference path
  (including member chains like `player.pos` and subscript projections like
  `items[i]`) cannot be passed mutably if an overlapping path is also borrowed
  in the same call. Active `for-in` loops and collection callbacks freeze the
  source container against structural mutation (`push`, `remove`, `clear`).
* **Owned fields, scoped local borrows, implicit moves & explicit `copy`**:
  Struct fields and collections always hold owned values, eliminating lifetime
  parameters on types altogether. Locally, binding a regular `struct` or
  dynamic collection (`let b = a;` / `var b = a;`) creates a zero-copy
  NLL-checked scoped borrow (freezing the source until `b`'s last use), owned
  non-RAII locals implicitly move into owning sinks (`push`, literals, field
  writes, `return`), and independent duplicates require explicit `copy <expr>`
  (invoking `func __copy__()` when defined).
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

## Deliberate omissions and trade-offs

Every language design is shaped as much by what it leaves out as by what it
includes. In the initial release, Sapphire makes several explicit trade-offs:

* **Transpiled backends first**: Today's production targets are Python and Lua
  (with an experimental LLVM IR generator). This enables immediate host
  interoperability and fast iteration on semantics, while deferring bare-metal
  native lowering (unboxed stack layouts, RVO, closed tagged unions, and
  isolate concurrency) to the [native backend roadmap](roadmap.md).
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
* [Roadmap and native backend](roadmap.md) — High-level overview of what ships
  in `0.1.0` today vs. the planned native AOT compiler.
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
