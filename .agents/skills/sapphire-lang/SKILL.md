---
name: sapphire-lang
description: >-
  Reference guide for the custom Sapphire programming language (.sp files).
  Use when writing, editing, or refactoring Sapphire code, defining structs,
  protos, traits, coroutines, or enums, working with standard libraries
  (std.fs, std.math, std.os, std.testing, std.time, std.utf8), or calling
  Love2D engine bindings (lib.love2d.*).
---

# Sapphire language reference

Sapphire is a statically typed general-purpose programming language that
compiles to Python (default), Lua 5.1 / Love2D, and standalone Native
executables / LLVM 18 IR (`-t native`, `-t llvm`). It features zero-overhead
static structural delegation, trait-based polymorphism, prototypal delegation
with Copy-on-Write (`proto`/`clone` in `Arena`), a lifetime-annotation-free
local borrow checker, compile-time null safety, exhaustive pattern matching,
and stackless coroutines (`Coroutine<T>`).

For full specifications and formatting rules, see
[docs/SPEC.md](../../../docs/SPEC.md) and
[docs/style_guide.md](../../../docs/style_guide.md).

## 0. Rosetta Stone & agent verification loop

Quick translation from Rust, Swift, Python, and Lua muscle memory:

| Foreign habit | Idiomatic Sapphire |
| :--- | :--- |
| `nil` / `None` / `null` | `none` |
| `if let x = opt` / `let var x` | `if let x ?= opt` / `if var x ?= opt` |
| `.len()` / `len(x)` / `.is_empty()` | `.size()` / `.empty()` |
| `.append(v)` / `.delete(k)` | `.push(v)` / `.remove(k)` |
| `map.get_mut(k)` / `m.get(k) ?? {}` | `if var v ?= map.get(k) { ... }` |
| `arr = arr.sort()` / `.filter()` | `arr.sort(in_place = true);` |
| `out += chunk` in a loop | `parts.push(chunk);` + `parts.join("")` |
| `Child as Parent` | `trait` + `impl Trait for Child` |
| `super.m()` / `self.m()` in override | `Parent.m(self, ...)` |
| `match` value block / wildcard | `yield <expr>;`, `->`, trailing `,`, `... ->` |
| `if let x ?= opt { x.f(); }` | `opt?.f();` (or `let _ = opt?.f();`) |
| `if let x ?= x` / inner `let x` | Use a distinct name (`if let val ?= opt_x`); shadowing is forbidden |
| `var x = 1;` never mutated | `let x = 1;` (`var` only when mutated) |

**Agent verification loop** (run after every edit):

1. Check types and lints with strict JSON diagnostics:
   `sapphire check path/to/file.sp --json --deny-warnings`
   (and `-t lua` / `-t native` as needed). Fix **both** `errors` and
   `warnings`—do not stop on `"ok": true` if warnings remain.
2. When you hit an unfamiliar `E_*` or `W_*` code, run
   `sapphire explain <CODE>` for the exact rule and fix pattern instead of
   blindly inserting `copy`.
3. Run native tests across shipped backends:
   `sapphire test path/to/file_test.sp` and
   `sapphire test path/to/file_test.sp -t lua`.

## 1. Formatting and style rules (`style_guide.md`)

- **Line length**: Maximum **80 characters** per line.
- **Indentation**:
  - Block bodies: **2 spaces**.
  - Multi-line statement continuations: **4 spaces**.
  - Multi-line parameter lists or call arguments: prefer aligning with the
    opening `(` whenever it fits within 80 characters; break immediately after
    `(` with a **4-space hanging indent** only when `(`-alignment would exceed
    80 characters. When a call inside an `if`, `if let`, or `guard let` header
    breaks immediately after `(`, indent wrapped arguments **4 spaces relative
    to the start of the call expression**.
  - Multi-line constructor chaining (`: Parent1(...), Parent2(...)`): indent
    each parent initializer **4 spaces**, with `{` on the final parent line.
- **Vertical spacing**: Place one blank line between top-level declarations and
  between methods inside `impl` blocks. Inside functions, group related setup
  bindings together and separate distinct logical phases, `guard`
  preconditions, and sequential control-flow blocks with single blank lines.
- **Semicolons**: Every statement must end with `;`, except standalone control
  flow blocks ending in `}` (`if`, `while`, `for`, statement `match`, bare
  `{ ... }` RAII blocks) and `export { ... }` manifests.
- **Comments**: Two spaces before inline `//` comments. Supports `//` and
  `/* ... */`. Add simple descriptive comments above `struct`, `proto`,
  `enum`, `trait`, and function/method declarations, and inline comments
  explaining the *why* for nontrivial logic.
- **Naming, enums & clarity**: Avoid single-character identifiers and
  letter-omitting abbreviations (`context` over `ctx`, `value` over `val`),
  except obvious loop indices (`i`, `j`) or `x`/`y` on position structs when
  `col`/`row` are not clearer. Prefix booleans and predicates with `is_`,
  `are_`, `has_`, `did_`, or `should_`, alias colliding module imports with
  `_lib`, prefer `enum`s over magic string tags/modes, and use American English
  spelling. Keep functions short and cohesive (~50–60 lines max where
  practical) and group loosely related fields into focused sub-structs.
- **Named arguments**: Prefer named arguments for boolean/behavioral flags,
  `none` literals, optional/defaulted trailing parameters, multi-field
  constructors/factories, and adjacent same-typed parameters.
- **Parameter ordering**: Constant parameters precede mutable (`var`)
  parameters; parameters with default values come last.

## 2. Variables, functions, and local borrow checking

### Variables and mutability
- `let`: Immutable constant binding.
- `var`: Mutable variable binding or struct field.
- Module-level `let` bindings must be initialized with compile-time constant
  expressions (literals or plain struct literals, not function calls).
- **No shadowing**: Redeclaring an identifier in the same scope or shadowing
  any enclosing local, parameter, module declaration, import, built-in, or
  generic type parameter is a compile error (`E_DUPLICATE_SYMBOL`). Disjoint
  sibling scopes (sequential `for` loops, `if`/`else` branches), `_`, and
  implicit `clone { self... }` blocks remain valid.

```sapphire
let TILE_SIZE = 32;
var current_hp = 100;
var x, y = 10.0, 20.0;
```

### Functions and calling conventions
- Primitive scalars (`int`, `float`, `bool`, `none`) are passed by **value**.
- Non-primitive types (`struct`, `proto`, `String`, `Array`, `Map`, `Arena`)
  are passed by **constant reference (borrow)** by default.
- Prefix a parameter with `var` for exclusive mutable borrow (`var target: Unit`).
  Callers cannot pass `let` bindings to `var` parameters.
- **Primitive Copy vs. Scoped Local Borrows, Implicit Moves & Explicit `copy`**:
  - Primitives, `enum`s, immutable `String`, `Range`, `WeakRef<T>`, `proto`
    handles, and fixed `[T; N]` of copy types copy implicitly on assignment.
  - All regular `struct`s (even with only primitive fields), `trait` values,
    and dynamic collections (`[T]`, `[K: V]`) are never implicitly copied:
    - Local `let x = lvalue;` / `var x = lvalue;` (and `let`/`var x =
      container.get(k);`) creates an **NLL-checked scoped local borrow**
      (zero-copy; read-only for `let`, in-place mutable for `var`, parent
      frozen until last use; no whole-variable rebinding).
    - Owned non-RAII locals declared at the same loop depth **implicitly move**
      into owning sinks (`push`, struct/array/map literals, field/index writes,
      `return`). Explicit `move <ident>` remains optional documentation.
    - Independent duplicates or escaping borrows/fields/indices require
      explicit `copy <expr>` (invoking `func __copy__(): StructName` when
      defined).
  - **Zero-Copy Mutation Patterns** (no Rust `_mut` suffixes—use `var` and
    `in_place = true`):
    - In-place map/array entry mutation: `if var row ?= map.get(y) { row[x] = v; } else { map[y] = { x: v }; }` (avoid `var row = map.get(y) ?? {}; ... map[y] = row;`).
    - In-place element mutation: `arr[i].update(dt);`, `opt_arr[i]?.update(dt);`,
      `for var v in arr { v.update(dt); }`, or `for var k, v in map { v.update(dt); }`.
    - Key/value iteration without snapshot arrays: `for k, _ in map` /
      `for _, v in map` (reserve `.keys()` / `.values()` for loops that
      structurally mutate `map`).
    - Parent/child call-site overlap (`update(store.players[i], store)`): pass
      disjoint fields or `(i, var store)` instead of copying `players[i]` out.
  - RAII types (`__del__()`, `Ref<T>`, `Arena`, `Coroutine<T>`) and
    `SharedRef<T>` still require explicit `move <ident>`, `copy <expr>`, or
    `.share()`.
  - `copy` is strictly unary (`copy expr`) and rejected on `proto` (use
    `clone`), `SharedRef<T>` (use `.share()`), `Arena`, and `Coroutine<T>`.

```sapphire
func do_damage(attacker: Unit, var defender: Unit, bonus: int = 0): int, bool {
  let damage = attacker.stats.atk + bonus - defender.stats.def;
  defender.stats.hp = math.max(defender.stats.hp - damage, 0);
  return damage, damage > 0;
}

// Call site with named arguments:
let dmg, hit = do_damage(attacker = p1, defender = e1);
```

### Call-site exclusivity and aliasing invariants
Within a single function or method call, a reference path (e.g. `player` or
`entity_store`) or mutable `var` primitive `inout` parameter **cannot** be
passed as a mutable `var` argument if an overlapping canonical path is already
referenced (mutably or immutably, including as `self`) in the same call.
- **Subscript exclusivity**: Container projections cannot be passed to mutating
  methods on the same container (e.g. `arr.push(arr[0])` or inserting elements
  projected from the receiving collection is prohibited to prevent reallocation
  use-after-free).
- **Directional `proto` lineage exclusivity**: Mutably borrowing an ancestor
  prototype (`var base`) while borrowing a cloned descendant in the same call
  is an aliasing conflict; sibling clones and immutable dual borrows remain
  valid.
- **Deep immutability & `let Ref<T>` constness**: `SharedRef<T>` prohibits
  mutating methods and field mutations at any projection depth.
  `let r = Ref(...)` freezes inner fields and `var func` calls (use
  `var r = Ref(...)` when mutability is required).
- **Module-level `var` global reentrancy**: Module-level mutable `var` bindings
  cannot be exported; a module-private non-primitive `var` binding cannot be
  passed by reference if the callee reads or mutates it in its transitive call
  graph. Top-level non-aliased method calls (`submit_btn.render()`) and `let`
  constants remain valid.
- Avoid cyclic back-pointers (such as `entity.entity_store = self`) where an
  entity method mutates its owning container.

## 3. Types, optionals, and casts

### Primitive types and casts (`as`)
- Primitives (passed by value): `int`, `float`, `bool`, `none`, `void`.
  (`String` is an immutable built-in reference type passed by constant reference
  by default.)
- `int` widens implicitly to `float`.
- Explicit infallible casts use `as`:
  - Numeric: `(damage as float)`, `(x as int)` (panics on `NaN`, `±Inf`, or
    floats outside signed 64-bit integer range `[-2^63, 2^63 - 1]`).
  - Enum to underlying primitive: `(WeaponType.SWORD as String)` (`int`-backed
    enums cast to `int` or `String`; `String`-backed enums cast to `String`
    only).
- **Built-in `assert`, `String.slice`, and `std.utf8`**:
  - `assert(cond: bool, msg: String = "assertion failed"): void` checks runtime
    invariants.
  - `String.slice(start: int, end: int? = none): String` returns a 0-indexed
    half-open UTF-8 character (codepoint) slice `[start, end)` (negative
    indices supported, out-of-range bounds clamped). For fallible UTF-8
    validation (`utf8.size(s): int?`), 1-based byte offsets
    (`utf8.offset(s, n, i = none): int?`), or explicit UTF-8 character slicing
    (`utf8.sub(s, start_char, end_char = none): String`), `import std.utf8;`.
- **Prohibited with `as`**:
  - String parsing (`"123" as int` is forbidden; use `"123".to_int()`,
    `.to_float()`, `.to_bool()` returning optionals).
  - Struct up-casting (`enemy as Character` is strictly prohibited; use traits).

### Strings, collections, and standard library
- **Strings (`String`)**: Immutable UTF-8 reference type (passed by constant
  reference; implicitly copyable).
  - Methods: `.size()`, `.empty()`, `.lower()`, `.upper()`,
    `.strip(chars = none)`, `.split(sep = none)`, `.contains(sub)`,
    `.starts_with(prefix)`, `.ends_with(suffix)`,
    `.find(sub, start = 0, reverse = false)` (returns `int?`),
    `.slice(start, end = none)`, `.to_int(radix = 10)` (`int?`),
    `.to_float()` (`float?`), `.to_bool()` (`bool?`), plus `String.from(v)`.
- **Arrays (`[T]`, fixed-size `[T; N]`, or legacy `Array<T>`)**: 0-indexed.
  `arr[i]` panics and `arr.get(i)` returns `none` for indices `< 0` or
  `>= size()`; `.slice()`, `.insert()`, `.remove()`, and `.swap()` wrap
  negative indices from the end. Fixed-size arrays (`let rgb: [int; 3] =
  [255, 128, 0];`) reject length-changing mutators and check constant indices at
  compile time.
  - Methods: `.size()`, `.empty()`, `.first()`, `.last()`, `.push(v)`, `.pop()`,
    `.insert(i, v)`, `.remove(i)`, `.clear()`, `.contains(v)`,
    `.join(sep = ", ")`, `.swap(i, j)`, `.map(fn, in_place = false)`,
    `.filter(fn, in_place = false)`, `.reduce(initial, fn, reverse = false)`,
    `.reverse(in_place = false)`, `.slice(start, end = none)`, and
    `.sort(by = none, reverse = false, in_place = false)` (where `by` is an
    optional `(T, T) -> int` comparator returning `< 0`, `0`, or `> 0`). Prefer
    built-in `.sort(by = ..., in_place = true)`, `.reverse(in_place = true)`,
    and `.slice(...)` over hand-rolled loops.
- **Maps (`[K: V]`)**: Keys must be `String`, `int`, or `enum`.
  - `map[k]` panics on missing key; `map.get(k)` returns `V?`.
  - Methods: `.size()`, `.empty()`, `.contains(k)`, `.keys()`, `.values()`,
    `.insert(k, v)`, `.get_or_insert(k, default)`, `.remove(k)`, `.clear()`.
- **Standard library (`sapphire/lib/std/`)**:
  - `std.math`: generic `math.abs<T>`, `math.min<T>`, `math.max<T>`,
    `math.safe_div<T>`, `math.floor<T>`, `math.ceil<T>`, `math.sqrt<T>`,
    `math.pow<T>`, and `math.log<T>(x, base = none)` over both `int` and
    `float`—use `math.abs(x)` directly for floats rather than custom helpers.
  - `std.fs`: `fs.read_file(path): String?`, `fs.write_file(path, content):
    bool`, `fs.remove_file(path): bool`, `fs.exists(path): bool`.
  - `std.os`: `os.args(): [String]`, `os.get_env(name): String?`,
    `os.set_env(name, value)`, `os.exit(code = 0)`.
  - `std.time`: `time.now(): float`, `time.sleep(seconds)`.
  - `std.utf8`: `utf8.size(s): int?`, `utf8.offset(s, n, i = none): int?`,
    `utf8.sub(s, start_char, end_char = none): String`.
  - `std.testing`: `TestCase` trait, `assert_*`/`expect_*`, and `fail`.

### Null safety and optionals
- Nullable type: `T?`. Empty literal is `none` (never `nil`).
- Optional chaining: `target?.get_name()` (evaluates to `String?`; nested
  optionals flatten to `T?`, never `T??`, on both property and method access).
  - **Prefer `?.` over single-statement unwraps**: Write `engine?.update(dt);`
    and `grid.get(row)?.get(col) ?? false` instead of single-statement
    `if let`/`if var` wrappers. Explicitly discard non-`void` `?.` results with
    `let _ = opt?.method();` to avoid the discarded-optional warning.
  - **Mutating `?.` receiver rule**: `var func` calls through `?.` work on
    mutable lvalue receivers (`self.active?.step()`), whereas mutating calls on
    temporary `.get(k)` results require `if var v ?= map.get(k) { v.mut(); }`.
  - **Multi-hop chains**: Because each `?.` expression evaluates to `T?`, every
    subsequent property or method access in a chain **must** also use `?.`
    (e.g. `outcome.defeated_character?.get_unit()?.name ?? ""`, never
    `outcome.defeated_character?.get_unit().name`).
- Nil-coalescing & direct equality: `val ?? fallback`; compare `T?` directly
  with `T` (`current_state == State.MENU`, `actual != expected`) instead of
  unwrapping just to compare.
- Multi-binding `if let ?=` and `guard let ?=`:
  Use `let` for immutable bindings and `var` (never `let var`) when the
  unwrapped value needs to be mutated:
  ```sapphire
  guard let path ?= self.current_path; path.size() > 0 else {
    return;
  }

  if let node ?= path.get(idx); idx < path.size() {
    self.move_to_tile(node.x, node.y);
  }

  if var res ?= result {
    res.total_rounds += 1;
  }
  ```
- **Iteration & unwrap freeze**:
  - Collections are frozen against mutation during `for-in` loops and
    `.map()`/`.filter()`/`.reduce()`/`.sort()` callbacks.
  - In-place unwrapping (`if var target ?= ...` and
    `guard var target ?= ... else { return; }`) requires a **mutable source
    lvalue** (e.g. `self.active_item`, `var opt`) **or** `.get(k)` / `.first()`
    / `.last()` on a mutable `Map` or `Array` lvalue (`if var row ?=
    grid.get(y)`, `guard var sources ?= map.get(k) else { ... }`).
    - Prefer `if var v ?= container.get(k)` / `guard var v ?= container.get(k)`
      over `contains(k)` + `container[k]` to perform a single lookup.
    - Non-lvalue temporaries (e.g. `foo().get(k)`, `make_opt()`) and `.get(k)`
      on immutable containers are rejected at compile time.
  - Both `if var` and `guard var` freeze the source optional path or container
    lvalue while `target` is live, and both share:
    - **Field-disjoint** mutations on `self` (mutating other fields or calling
      `var func` methods that do not touch `active_item`).
    - **Post-last-use (non-lexical lifetime) unfreezing**: once the last
      statement referencing `target` finishes, the source path/container is
      unfrozen for subsequent statements (e.g., `self.finish()`). When mutating
      an outer container based on the unwrapped element (e.g., pruning an empty
      row), capture a boolean before closing the unwrap or finishing the last
      use (`var empty = false; if var row ?= m.get(k) { row.remove(x); empty =
      row.empty(); } if empty { m.remove(k); }`).
    - **Terminating early-return branch unfreezing**: inside an `if var` or
      `guard var` scope, a nested terminating branch (e.g., `if cond {
      self.finish(); return; }`) that does not reference `target` temporarily
      unfreezes the source path for that branch while keeping the freeze active
      after it.
  - **Optional chaining before indexing**: Do not chain `?.` directly into
    `?[idx]` (`a?.b?[0]` is not supported—check non-empty / unwrap with
    `if let` first).
- **Static array bounds**: Fixed-size array bounds are checked statically, and
  non-fixed-size arrays (`var arr: [T] = [];`) automatically invalidate their
  static size when passed to a `var` parameter or mutated via `.push()`,
  `.pop()`, `.insert()`, `.remove()`, or `.clear()`.

## 4. Control flow, pattern matching, and coroutines

### Pattern matching (`match`)
- Arms use `->` and **must** be separated by commas `,`.
- Multiple comma-separated patterns can share a single arm body
  (`Pattern1, Pattern2 -> body,`).
- Wildcard fallback is `... ->`.
- In value-producing `match` expressions, multi-statement block arms `{ ... }`
  **must** output their value via `yield <expr>;`.
- In statement-only `match` blocks (no assignment), `yield` suspends the
  enclosing `Coroutine<T>`.

```sapphire
func get_multiplier(weapon: WeaponType): float {
  return match weapon {
    WeaponType.SWORD -> 1.2,
    WeaponType.AXE   -> {
      print("Axe equipped");
      yield 1.0;
    },
    ...              -> 1.0,
  };
}
```

### Closures and escape restrictions
- Non-escaping closures (such as callbacks passed to `.map()`, `.filter()`, or
  invoked synchronously within their lexical scope) may borrow surrounding
  stack bindings freely.
- Closures that **escape**—returned from a function, stored in an outer scope,
  stored in an earlier LIFO variable, or boxed in `Ref`/`SharedRef`—**cannot**
  capture local stack non-primitives or local `var` bindings. Immutable Tier 1
  `let` values (`int`, `float`, `bool`, `String`, `enum`, `Range`,
  `WeakRef<T>`) are copied by value and `SharedRef<T>` handles are implicitly
  retained (`.share()`).
- **Trait adapters over escaping closures**: Passing a closure that captures a
  local struct (`() -> { store.draw_sorted_entities(); }`) into another struct
  returned from the same function triggers an escape error (`E_BORROW_ESCAPE`).
  Define a behavioral `trait` (e.g. `EntityDrawer`) implemented by the struct
  and pass the struct as that trait instead.

### Coroutines (`Coroutine<T>`)
Stackless coroutines represent generators (`Coroutine<T>`) or steppable tasks
(`Coroutine<void>`):
- Suspend with `yield <expr>;` or `yield;`.
- Advance with `.step()` (requires a `var` coroutine; returns `T?` for
  `Coroutine<T>` or `void` for `Coroutine<void>`), query completion with
  `.is_done()`, and reset with `.reset()` (requires `var`).
- **No `var` parameters on coroutines**: Coroutine functions cannot take `var`
  parameters (mutations cannot write back across suspensions); prefer
  generators yielding target data (`Coroutine<PathNode>`) or a `var func`
  method on the receiver struct.
- **Declaration order for stored coroutines**: When storing a `Coroutine<T>`
  in a local struct (`ctrl.turn_coroutine = run_turn(path)`), declare borrowed
  inputs (`let path = ...`) **before** the receiver struct (`var ctrl = ...`)
  to satisfy LIFO borrow-escape checks.
- **Stack-borrow escape restriction**: A coroutine invocation borrowing
  non-primitive reference arguments (or `self` on methods) cannot be returned
  or assigned to a variable that outlives any borrowed argument.
- **Suspension (`yield`) RAII safety**: Move-only RAII types (`__del__()`,
  `Arena`, `Ref<T>`, `Coroutine<T>`) cannot remain live across a `yield`
  suspension point. Execute RAII resources inside an inner `{ ... }` block that
  exits before `yield`, or move ownership before `yield`.

```sapphire
impl Enemy {
  var func run_turn(path: [PathNode]): Coroutine<void> {
    for i in range(1, path.size()) {
      let node = path[i];
      self.move_to_tile(node.x, node.y);
      while self.is_moving {
        yield;
      }
    }
    self.end_turn();
  }
}
```

## 5. Structs, traits, protos, and arenas

### Structs and mutating methods (`var func`)
- All methods are declared inside `impl StructName { ... }`.
- `self` is **immutable by default**. Any method that modifies `self` **must**
  be declared as `var func`.
- Static methods use `static func` (`self` is unavailable).
- **Static constants (`static let`)**: Structs may declare immutable
  type-scoped compile-time constants (`static let SPEED_THRESHOLD = 5;`),
  accessed via `Struct.CONST` (and inherited by `Child.CONST`). They occupy
  zero instance layout bytes (cannot be passed to `Struct { ... }` or read on
  instances), require compile-time constant initializers, and disallow
  `static var`.
- **Finite inline struct layout**: Non-`proto` `struct`s cannot directly or
  mutually contain themselves unboxed (`var next: Node?` is a compile error).
  Break cycles with `proto` in an `Arena`, `Ref<T>`, `SharedRef<T>`, or dynamic
  `[T]`.
- **RAII destructors (`func __del__()`)**: Executed in LIFO order on scope exit
  or live `var` reassignment; `self` cannot escape `__del__()`.

### Construction-contract encapsulation (`__init__` vs. plain structs)
1. **Plain Data Structs (no `__init__`)**:
   - Instantiated with curly braces: `Stats { hp = 20, atk = 8 }`.
   - Empty marker/factory structs (`struct MyFactory {}`) are valid—never add
     placeholder fields like `var dummy: int = 0;`.
   - Fields can be freely read and mutated on `var` instances across modules.
   - Ideal for data components or host-interop structs using factory functions
     (`static func create(...): Enemy`).
2. **Constructed Structs (`func __init__`)**:
   - Available on `struct` types only (`proto` types cannot define `__init__`
     and use `Proto { ... } in arena`, `clone`, or `static func` factories
     taking `var arena: Arena`).
   - Instantiated with parentheses: `Weapon(dmg = 10)`. Curly braces are
     disallowed.
   - **Definite initialization**: Inside `__init__`, reading/compound-assigning
     an uninitialized `self.<field>`, calling `self.<method>()` or passing
     `self` before all required fields are initialized, and early `return;`
     with uninitialized fields are rejected at compile time.
   - **Field mutation lockout**: Fields cannot be mutated directly outside the
     defining module; external callers must use `var func` mutators.

### Static structural inheritance vs. polymorphic traits
- `struct Child: Parent` inlines parent fields and forwards parent methods.
  Inheritance is strictly same-kind (`struct` inherits only from `struct`;
  `proto` inherits only from `proto`—compose plain `struct`s as fields).
- If `Parent` defines `__init__`, `Child.__init__` must chain it via colon
  syntax: `func __init__(...): Parent(...) { ... }`.
- **No duplicate `impl` methods & qualified ancestor dispatch**: Implementing
  a trait method via `impl Trait for Struct` already exposes that method on
  `Struct`; do not redefine it in `impl Struct`. When child structs override
  methods like `update(dt)` or `draw()`, invoke the ancestor implementation
  statically using `Parent.method(self, ...)` or
  `mod.Parent.method(self, ...)` (e.g. `character.Character.update(self, dt)`).
  **Never call `self.method()`** inside a trait `impl` on a child struct when
  the method shares a name with an ancestor method (e.g. `impl CameraTarget
  for Player { func get_height_offset() ... }`): the trait `impl` overrides the
  ancestor method, so `self.get_height_offset()` tail-recursively calls itself
  forever at runtime. Always use `character.Character.get_height_offset(self)`.
- **Up-casting is prohibited**: A `Child` struct cannot be cast or assigned to
  `Parent` (`enemy as Character` or `[Entity]` storing `Enemy` is a compile
  error).
- **Use Traits for Polymorphism**: Define behavioral contracts with `trait` and
  `impl Trait for Struct`. Move-only structs (`__del__()`, `Ref<T>`, `Arena`,
  `Coroutine<T>`) cannot implement traits in `v0.1` (use generic `<T>`
  functions instead). Trait methods may declare optional default bodies
  (`{ ... }`), and child structs may partially override inherited trait methods
  while inheriting the remaining methods from their parent:
  ```sapphire
  trait Combatant {
    func get_unit(): Unit;
    var func set_hp(hp: int);
    func is_alive(): bool { return self.get_unit().hp > 0; }
  }
  ```

### Prototypal delegation (`proto` and `clone` in `Arena`)
For runtime state delegation and archetypes (both `struct` and `proto` types
can implement behavioral `trait`s via `impl Trait for ProtoName`; traits
implemented by `proto` types must carry `@arena_safe`):
- **`proto`-only `in <arena>`, no `proto` `__init__`/`__del__`, no move-only
  fields**: Only `proto` literal initializers (`Proto { ... } in arena`) and
  `clone` expressions accept `in <arena>`. Standard `struct`s live on the stack
  (or in `Ref<T>` / `SharedRef<T>`). `proto` types cannot define `__init__`
  constructors, `__del__()` destructors, or move-only RAII fields (`Ref<T>`,
  `Arena`, `Coroutine<T>`, or structs with `__del__()`); arenas perform `O(1)`
  bulk teardown. Use literal syntax, `clone`, or
  `static func create(var arena: Arena, ...): T`.
- **Mutable `var` required for allocation**: Allocating via `in <arena>` mutates
  the arena; local arenas, arena parameters (`var a: Arena`), and struct-owned
  arenas (`var arena: Arena;` on a mutable receiver) **must** be declared `var`.
- **Reassignment, field order, & escape rules**:
  - Reassigning (`a = Arena();`) or moving (`move a`) a local `Arena` destroys
    or transfers the prior arena and invalidates local variables backed by it.
  - Struct `Arena` fields cannot be reassigned after `__init__` and **must** be
    declared *before* dependent `proto` fields so LIFO teardown drops `proto`
    fields first.
  - Arena-backed values obey lexical + same-scope LIFO declaration order and
    cannot escape via returns, outer `var` sinks, or `Ref()`/`SharedRef()`.
  - **Move-only propagation**: Because `Arena` is move-only, place `var arena:
    Arena;` on a single-owner struct (not a struct shared across multiple
    subsystems) and construct child structs directly (`context = move ctx`)
    rather than partial-moving fields off an intermediate base struct.
  - **Local `@arena_safe` trait boundary**: Traits without `@arena_safe` are
    guaranteed heap-safe and may be boxed in `Ref<T>`/`SharedRef<T>`; traits
    annotated `@arena_safe` allow `proto` / arena-backed implementors (and
    structs with function-typed fields) and cannot be boxed in
    `Ref<T>`/`SharedRef<T>`.

```sapphire
var arena = Arena();
proto UnitArchetype {
  var name: String;
  var stats: Stats;
}
var base_goblin = UnitArchetype {
  name = "Goblin", stats = Stats { hp = 15 }
} in arena;
var elite_goblin = clone base_goblin {
  self.stats = Stats { hp = 30 };  // Copy-on-Write isolation
};
```

## 6. Modules, host interop, and Love2D bindings

### Exports, imports, and `@extern`
- **Top-of-file layout**: Place `import` statements at the top (grouped
  alphabetically: `std.*`, `lib.*`, project modules), followed immediately by a
  single `export { ... }` manifest near the top of the file—never at the bottom
  (everything not exported is module-private).
- **No redundant module aliases**: Never write `import std.math as math;` or
  `import foo.types as types;`. Only use `as <alias>` when the default module
  name collides with a descriptive local variable, parameter, or field name
  (e.g. `import samples.dungeon_autobattler.rng as rng_lib;`).
- Mutable module-level `var` bindings cannot be exported (`Cannot export
  mutable module-level variable`). Keep mutable globals module-private and
  export typed getter/setter functions (`is_combat_log_enabled()`,
  `set_combat_log_enabled(...)`) instead.
- Declare runtime globals with bare `@extern`, or auto-import a host
  Python/Lua module with `@extern("module.path")`:
  ```sapphire
  @extern
  var love: love2d.Love;

  @extern("my_host_mock")
  var host_mock: HostMock;
  ```

### Love2D bindings (`sapphire/lib/love2d/`) and trait rules
- **Subsystems on `Love`**: `audio`, `data`, `event`, `filesystem`, `font`,
  `graphics`, `image`, `joystick`, `keyboard`, `math`, `mouse`, `physics`,
  `sound`, `system`, `thread`, `timer`, `touch`, `video`, and `window` (plus
  `lib.love2d.conf` exporting `LoveConfig` / `WindowConfig` / `AudioConfig` /
  `ModulesConfig` for `@export("love.conf")`).
- **Host API Traits (`@extern trait` with `static func`)**: Subsystem traits
  declare module functions with `static func` (transpiling to Lua dot syntax
  `love.graphics.rectangle(...)`).
- **Resource Handle Traits (`@extern trait` with implicit `self`)**: Handles
  such as `Image`, `Quad`, `Canvas`, `Font`, `Rasterizer`, `GlyphData`,
  `Shader`, `SpriteBatch`, `Mesh`, `ParticleSystem`, `Text`, `Source`,
  `SoundData`, `Decoder`, `ImageData`, `ByteData`, `Transform`, `BezierCurve`,
  `RandomGenerator`, `World`, `Body`, `Fixture`, `Shape`, `Joint`, `Contact`,
  `File`, `Cursor`, `Joystick`, `Thread`, `Channel`, `VideoStream`, and
  `TouchId` are opaque `O(1)` copyable handles using `func` without `self`
  (Lua colon syntax). Methods named `clone` in Love2D are aliased via
  `@export("clone")` (e.g., `cloneSource`, `cloneTransform`, `cloneByteData`).
- **String Enums (`lib.love2d.enums`)**: Full Love2D 11.x string enum set
  covering graphics (`DrawMode`, `FilterMode`, `WrapMode`, `AlignMode`,
  `ArcMode`, `HintingMode`, `BlendMode`, `BlendAlphaMode`, `LineStyle`,
  `LineJoin`, `StackType`, `StencilAction`, `CompareMode`, `MeshDrawMode`,
  `SpriteBatchUsage`, `ParticleInsertMode`, `AreaSpreadDistribution`,
  `CullMode`, `VertexWinding`, `MipmapMode`), audio, filesystem, window,
  physics (`BodyType`, `ShapeType`, `JointType`), data, image, keyboard
  (`KeyCode`, `Scancode`), gamepad (`GamepadButton`, `GamepadAxis`,
  `JoystickHat`), mouse (`CursorType`), and system (`PowerState`).
- **Polymorphic `physics` and `data` patterns**: `lib.love2d.physics` uses
  unified `Shape` and `Joint` handles (discriminate via `getType()`).
  `lib.love2d.data` provides typed helpers (`data.compress_string(love.data,
  ...)`, `data.encode_string`, etc.) that pin `ContainerType` to match the
  return type.
- **Quad-less `love.graphics.draw` (`drawImageAt` / `drawCanvasAt`)**: Never
  pass `none` (`nil`) as `quad` to `drawImage` / `drawCanvas` — Love2D rejects
  `nil` in argument #2 (`Quad expected, got nil`). Branch on `if let quad ?=
  opts.quad` and call `drawImageAt` / `drawCanvasAt` when `quad` is `none`.
- **Headless mocking**: Because `lib.love2d` traits are `@extern trait`s
  (cannot be implemented by user structs), mock Love2D in headless Lua tests
  via `@extern("my_love_mock")` returning a `love2d.Love` table.

## 7. Testing with `std.testing`

Test suites must be declared as `struct FooTestSuite {}` + `impl
testing.TestCase for FooTestSuite` (never `test FooTestSuite { ... }`). Because
`set_up()` and `tear_down()` mutate fields on `self`, declare them with
`var func`:

```sapphire
import std.testing;

struct MathTestSuite {
  var base: int;
}

impl testing.TestCase for MathTestSuite {
  var func set_up() {
    self.base = 10;
  }

  var func tear_down() {
    self.base = 0;
  }

  @test
  func test_add() {
    self.expect_eq(self.base + 5, 15);
  }
}
```

### Unit testing best practices
- **Non-fatal `expect_*` vs. fatal `assert_*` / `fail`**: Use
  `testing.expect_eq`, `testing.expect_ne`, `testing.expect_almost_eq`,
  `testing.expect_true`, `testing.expect_false`, `testing.expect_none`, and
  `testing.expect_not_none` for normal test assertions. Reserve
  `testing.assert_*` (including `assert_almost_eq` and unwrapping
  `assert_not_none`) for preconditions needed to safely continue the test (e.g.
  checking collection `.size()` before indexing an element).
- **Unwrapping optionals in tests**: Use `let x = self.assert_not_none(opt);`
  (or `testing.assert_not_none(opt)`) to fatally assert non-`none` and bind the
  unwrapped `T` directly instead of `if let ... else { self.expect_true(false);
  }` boilerplate. Keep `if var ?=` when mutating an optional field in place.
  Use `self.fail("reason")` / `testing.fail("reason")` for unreachable branches
  or unexpected `match` arms.
- **Idiomatic equality assertions**: Prefer `expect_eq(a, b)` / `expect_ne(a,
  b)` (and `expect_none(x)` / `expect_not_none(x)`) over `expect_true(a == b)`
  for clearer failure diagnostics; the compiler warns on top-level `==`/`!=`
  inside `*_true`/`*_false`.
- **Self-documenting fixtures**: Pass plain structs with defaulted fields
  (e.g. `Stats { hp = 20, atk = 10 }`) and named arguments to test factory
  helpers instead of long positional number lists.
- **True `proto`/`clone` CoW tests**: When testing `proto` delegation in an
  `Arena`, leave inherited fields untouched inside the `clone` block so the
  system under test triggers Copy-on-Write mutation on the clone while the base
  prototype's state remains unchanged.

## 8. Performance and writing efficient Sapphire code

- **In-place nested container mutation (`if var`)**: Avoid copying an inner
  container out (`var row = copy ...; row[x] = true; grid[y] = row;`) inside a
  loop over columns, which turns row population into `O(W^2)` table copying.
  Mutate existing inner containers in place via `if var` (note that assigning an
  owned local container into `grid[y] = row` implicitly moves `row` with zero
  copy overhead, whereas mutating an existing entry in place via `if var` avoids
  both copying and re-hashing):
  ```sapphire
  func set_coord_flag(x: int, y: int, var grid: [int: [int: bool]]) {
    if var row ?= grid.get(y) {
      row[x] = true;
    } else {
      grid[y] = { x: true };
    }
  }
  ```
- **Prefer non-optional containers in hot loops**: Use `[T]` and `[K: V]`
  rather than `[T?]` or `[K: V?]` whenever elements are always present.
  Non-optional collections hit unwrapped Lua fast paths (no `none` sentinel
  wrapping/unwrapping on indexing or iteration) and use shallow copy fast paths
  when element types are immutable.
- **Keep hot data records as plain non-`proto` structs**: Non-`proto`,
  single-inheritance value structs with flat fields compile to Python
  `__slots__` classes, presized Lua table constructors, and direct field-copy
  helpers. Reserve `proto`/`clone` in an `Arena` for genuine archetype
  delegation and CoW sharing.
- **Hoist outer container lookups & accumulators out of inner loops**: Unwrap
  outer rows once before iterating columns (`if let row ?= data.get(y)` before
  `for x in range(width)`), and accumulate per-pass counts in a local `var`
  (writing back to a map key once after the loop) instead of reading and
  writing a map entry on every iteration.
- **Anti-pattern pairs (avoid → prefer)**:
  ```sapphire
  // 1. Pruning an outer map while an unwrap borrow is live:
  // Avoid: if var row ?= grid.get(k) { row.remove(x); grid.remove(k); }
  var is_empty = false;
  if var row ?= grid.get(k) {
    row.remove(x);
    is_empty = row.empty();
  }
  if is_empty { grid.remove(k); }

  // 2. Parent/child call-site overlap:
  // Avoid: update_unit(store.units[i], store);
  update_unit_at(i, store);  // pass (index, var store) or disjoint fields

  // 3. Ancestor dispatch inside a child trait impl:
  // Avoid: impl Target for Player { func height(): float { return self.height(); } }
  impl Target for Player {
    func height(): float { return Character.height(self); }
  }

  // 4. Escaping closure capturing a local struct:
  // Avoid: return () -> { store.draw(); };  // E_BORROW_ESCAPE
  // Prefer: define a behavioral `trait Drawer { func draw(); }` for `Store`.

  // 5. Loop string concatenation & in-place array transforms:
  // Avoid: var s = ""; for x in xs { s += x; }  /  arr = arr.sort();
  var parts: [String] = [];
  for x in xs { parts.push(x); }
  let joined = parts.join("");
  arr.sort(in_place = true);
  ```
- **Measuring performance in Love2D & LuaJIT**: Time hot paths with
  `love.timer.getTime()` (or FFI `clock_gettime` in headless `luajit`), inspect
  JIT compilation ratios and line hotspots with `luajit -jp=vlF` (`jit.p`), and
  check for trace compilation aborts with `luajit -jv` (`jit.v`). Avoid
  `debug.sethook` during performance profiling because it disables JIT traces.

## 9. Common cross-language pitfalls

Quick checklist of frequent mistakes when switching from Rust, Swift, Python,
or Lua:

- **Null literal**: Always use `none` (never `nil`, `None`, or `null`).
- **Optional unwrapping**: Use `?=` (`if let x ?= opt`, `guard var x ?= opt`),
  never `=`, and use `var` (never `let var`) for mutable bindings.
- **Semicolons & `match` commas**: Every statement ends with `;` (except
  standalone `if`/`while`/`for`/statement-`match` blocks and `export { ... }`
  manifests). Every `match` arm uses `->` and ends with `,`; wildcard is
  `... ->`; value-producing block arms return via `yield <expr>;`.
- **Parameter order**: Defaulted parameters must come last (enforced by the
  compiler); by style convention, place immutable parameters before mutable
  (`var`) parameters.
- **No struct up-casting**: `Child as Parent` is prohibited; use `trait`s.
- **Optional chaining**: Repeat `?.` on every hop after the first (`a?.b()?.c`);
  do not chain `?.` into `?[idx]` (unwrap with `if let` first).
- **Container unwrap freeze**: `if var v ?= m.get(k)` freezes `m` until the
  last use of `v`; capture a flag or finish using `v` before mutating `m`.
- **Module scope**: No executable procedural statements at module scope;
  module-level `let` initializers must be compile-time constant expressions.
- **No exceptions, fail-fast panics**: User code has no `try`/`catch`/`throw`
  (use `T?`, `guard`, and `match`). Invalid inputs to non-optional stdlib
  functions (e.g. `math.ceil`/`floor` on `NaN`/`Inf`, `os.set_env` with empty
  or `=`/NUL keys, `time.sleep` on non-finite durations) panic/fail-fast across
  both Python and Lua backends; fallible APIs returning `T?` return `none`.

