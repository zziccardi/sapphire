# Ownership, borrowing, and arenas guide

<!--
  Audience: Approachable onboarding guide for programmers coming from
  garbage-collected / non-systems languages. Keep examples and rules accurate
  to the compiler, and defer exhaustive edge cases to docs/SPEC.md.
-->

If you are coming from Python, Lua, JavaScript, Go, or Swift, you are used to a
runtime garbage collector quietly tracking every object in memory. You never
have to think about who "owns" a list or when a file handle closes, because the
runtime figures it out later.

Sapphire takes a different approach so your code can run predictably fast
(including on a native compiler with no garbage collector) while still catching
memory bugs *before your program ever runs*. Better yet, Sapphire uses a
**lifetime-annotation-free borrow checker** (**local borrow checker** for
short): because Sapphire deliberately omits first-class reference types (like
Rust's `&'a T` or C++'s `T&`), borrows are **second-class**—they live inside a
function or call and can never be stored in structs, collections, or return
types—so you never write `'a` lifetime syntax.

This guide walks through Sapphire's memory rules step by step, explaining
**why** each rule exists and how to work with it idiomatically.

## The three golden rules

Nearly every memory-safety rule in Sapphire reduces to three simple principles:

1. **Read-only by default; mutation is marked `var`.** Nothing changes unless
   its variable, field, parameter, or method explicitly opts into `var`.
2. **One owner at a time, and expensive copies are explicit.** Passing a struct
   or array to a function borrows it for free. Moving it into a collection or
   duplicating it with `copy` makes ownership and cost visible in the code.
3. **You cannot mutate something while someone else is looking at it.** Under
   Sapphire's **local borrow checker**, while another variable, loop, or
   parameter is actively reading a value, the compiler freezes the original
   until that reader is finished.

## Why Sapphire has these rules

In garbage-collected languages, two bugs happen constantly:

* **Accidental aliasing:** You assign `b = a` (or pass `a` into a function),
  mutate `a` later, and `b` silently changes out from under you—or modifying a
  list while looping over it skips items or crashes.
* **Unpredictable cleanup:** Files, sockets, or GPU buffers stay open until a
  garbage collector happens to run, causing leaks or frame-rate stutters.

Sapphire's defaults were chosen to give you **fast, zero-overhead behavior by
default** (borrowing structs by reference instead of silently cloning megabytes
of data) while keeping **moves and deep copies explicit** whenever ownership
changes hands. Once you internalize these defaults, the compiler acts like a
pair programmer that catches aliasing and resource bugs at compile time.

## The four ownership tiers

Every type in Sapphire falls into one of four tiers based on how cheap it is to
copy and whether it owns external resources:

| Tier | Types | `let b = a;` / `var b = a;` | Pass to `func(x)` | Put in `arr.push(x)` |
| :--- | :--- | :--- | :--- | :--- |
| **1. Trivially copyable** | `int`, `float`, `bool`, `String`, `enum`, `Range`, `WeakRef<T>`, `@extern trait`, `[T; N]` / `T?` of Tier 1 | Copies value | Copies value | Copies value |
| **2. Copyable non-trivial** | Plain `struct`, `[T]`, `[K: V]` (no `__del__`, `Ref`, or `trait`) | Scoped borrow (`let` read-only, `var` mutable; freezes `a`) | Read-only borrow (free) | Moves local `x`; borrowed param needs `copy x` |
| **3. Move-only resources** | Structs with `__del__()`, `trait` values, `Ref<T>`, `Arena`, `Coroutine<T>`, structs/collections/optionals containing them | Compile error: write `move a` (or `copy a` if `__copy__` or `Ref<copyable>` exists) | Read-only borrow (free) | Requires explicit `move x` |
| **4. Explicit shared / arena** | `SharedRef<T>`, `proto` in `Arena` | `SharedRef`: `.share()` or `move`; `proto`: handle copy inside arena | Read-only borrow / handle | `SharedRef`: `.share()` or `move`; `proto`: stays in arena |

Why four tiers instead of one rule for everything?

* **Tier 1** values are tiny or immutable (`String` is immutable in Sapphire,
  and `WeakRef<T>` is a small non-owning handle), so copying them is always
  cheap and safe.
* **Tier 2** structs and collections can be arbitrarily large. Borrowing them
  by default means passing a 10,000-element array to `sum(nums)` costs nothing,
  while inserting into a collection (`arr.push(local)`) implicitly moves a
  local variable so you do not have to write `move` on every line.
* **Tier 3** values own a unique resource (like a file descriptor or a unique
  heap allocation `Ref<T>`). Allowing silent copies would run cleanup twice, so
  Sapphire requires you to write `move` explicitly (or `copy` when the type
  defines `__copy__()` or is a `Ref<T>` wrapping a copyable `T`).
* **Tier 4** covers opt-in reference counting (`SharedRef<T>`) and scoped bulk
  allocation (`proto` inside an `Arena`), where sharing is deliberate.

## Mutability and var everywhere

In Python or JavaScript, any variable or object attribute can be overwritten at
any time. In Sapphire, **read-only is the default** across all four places
where data lives:

* **Local variables:** `let x = 1;` is immutable; `var x = 1;` can be
  reassigned or mutated.
* **Struct fields:** `let id: int;` is set once at construction; `var hp: int;`
  can change later (only when the holding struct binding is also `var`).
* **Function parameters:** `func draw(p: Player)` borrows `p` read-only;
  `func heal(var p: Player)` grants exclusive write access.
* **Methods:** `func hp(): int` receives read-only `self`; `var func
  take_damage(amount: int)` receives mutable `self`.

**Why this rule exists:** Knowing at every function signature whether a call
can mutate its arguments makes large codebases dramatically easier to read, and
it lets the compiler prove that two read-only borrows never conflict.

```sapphire
struct Player {
  let name: String;
  var health: int = 100;
}

impl Player {
  func status(): String {
    return f"{self.name}: {self.health} HP";
  }

  var func heal(amount: int) {
    self.health += amount;
  }
}

func boost(var p: Player) {
  p.heal(25);
}

func main() {
  var hero = Player { name = "Aria" };
  boost(hero);
  print(hero.status());
}
```

If you see `E_IMMUTABLE_ASSIGN`, check whether the variable, parameter, field,
or method needs `var`.

## Scoped borrows and frozen values

When you bind an existing Tier 2 value to a new local variable, Sapphire does
not silently deep-copy the entire struct or array. Instead, it creates a
**scoped borrow**—a zero-copy view of the original value (`let` for read-only,
or `var` for in-place mutation of a mutable source):

```sapphire
struct Pos {
  var x: int;
  var y: int;
}

func main() {
  var a = Pos { x = 1, y = 2 };
  let b = a;              // read-only borrow: 'a' is frozen while 'b' is used
  print(f"{b.x}, {b.y}"); // last use of 'b' — borrow ends here!
  var alias = a;          // mutable borrow: edits 'a' in place without copying
  alias.x = 10;           // last use of 'alias' — borrow ends here!
  print(f"{a.x}, {a.y}");
}
```

**Why `a` is frozen until the borrow's last use:** If you mutated `a.x = 10`
*before* printing `b.x`, `b` would unexpectedly change even though `b` was
declared `let`. Worse, in a native compiler, growing an array through
`a.push(...)` while `b` points into `a`'s buffer would leave `b` pointing at
freed memory. A mutable borrow (`var alias = a;`) freezes `a` against both
reads and writes until `alias`'s last use, and `alias` itself cannot be
reassigned to a different value (`alias = other;` is rejected—edit fields on
`alias` or assign to `a` directly).

Sapphire uses **non-lexical lifetimes (NLL)** under the hood: the freeze does
not last until the closing `}` of the function—it ends immediately after the
last line that actually uses the borrowed binding. NLL is also **branch-aware**
across `if` / `else` and `match` arms: terminating early-exit branches (`if
cond { return; }`) and non-terminating sibling arms that do not touch the
borrowed binding (when the binding is not used after the branch or carried
across an enclosing loop) unfreeze automatically:

```sapphire
struct Box {
  var x: int;
}

func update_or_read(cond: bool) {
  var a = Box { x = 1 };
  let b = a;
  if cond {
    a.x = 2; // OK: 'b' is not used in this arm or after the if/else
  } else {
    print(f"{b.x}");
  }
}
```

When you want an independent snapshot that does *not* freeze `a`, use `copy`:

```sapphire
struct Pos {
  var x: int;
  var y: int;
}

func main() {
  var a = Pos { x = 1, y = 2 };
  let snapshot = copy a; // independent duplicate; 'a' is NOT frozen
  a.x = 99;
  print(f"now={a.x}, was={snapshot.x}");
}
```

### Freezing during loops and optional unwraps

The same rule protects collections and optionals while you iterate or unwrap
them:

* **`for x in items` and `for var x in items`:** `items` is frozen for the
  duration of the loop so you cannot `.push()`, `.pop()`, or resize it while
  iterating. Use `for var elem in arr` or `for var k, v in map` to mutate
  elements in place without copying.
  * To remove matching elements safely, use `items.filter(fn, in_place = true)`.
  * To spawn or add new items while iterating, push them into a separate
    staging array and append them after the loop finishes.
* **`if let` / `guard let` and `if var` / `guard var`:** Unwrapping an optional
  or container lookup (`map.get(k)`, `arr.get(i)`) borrows the value in place.
  `if let` / `guard let` on non-copyable types read-freezes the source against
  mutation or removal until the binding's last use; `if var` / `guard var`
  grants exclusive in-place mutation and freezes the source against both reads
  and writes until last use.

```sapphire
func main() {
  var nums = [1, 2, 3, 4, 5, 6];
  nums.filter(x -> x % 2 == 0, in_place = true);

  var extras: [int] = [];
  for n in nums {
    extras.push(n * 10);
  }
  for e in extras {
    nums.push(e);
  }
  print(f"count={nums.size()}");
}
```

If you try to mutate a frozen variable, the compiler emits `E_FROZEN_LVALUE`
with notes pointing to both where the borrow began and where it is last used.

### In-place mutation cheat sheet

Prefer zero-copy borrows and in-place idioms over copying values out of
containers and assigning them back (the compiler also emits lint warnings for
several of these antipatterns):

| Antipattern (copies or fails) | Idiomatic zero-copy Sapphire |
| :--- | :--- |
| `var row = (copy map.get(y)) ?? {}; row[x] = v; map[y] = row;` | `var row = map.get_or_insert(y, {}); row[x] = v;` (or `if var row ?= map.get(y) { ... }`) |
| `var p = copy arr[i]; p.update(dt); arr[i] = p;` | `arr[i].update(dt);` or `var p = arr[i]; p.update(dt);` |
| `var p = copy opt_arr[i]; p?.update(dt); opt_arr[i] = p;` | `opt_arr[i]?.update(dt);` or `if var p ?= opt_arr[i] { p.update(dt); }` |
| `for k in map.keys() { ... map[k] ... }` (read-only) | `for k, _ in map { ... }` or `for var k, v in map { v.update(dt); }` |
| `for i in range(arr.size()) { arr[i].update(dt); }` | `for var elem in arr { elem.update(dt); }` |
| `update(store.players[i], store)` (parent/child overlap) | Pass disjoint fields of `store`, or pass `(i, var store)` |
| `if let n ?= map.get(k) { map.remove(k); use(n.x); }` | Read `n.x` before `map.remove(k)` |

Note the distinction between **disjoint-field borrows** (`update(store.a,
store.b)`, which is allowed) and **parent-vs-child borrows**
(`update(store.players[i], store)`, which is always an aliasing violation
because `store` encompasses `store.players`).

### Passing local values vs. borrowed parameters into owning sinks

An **owning sink** is any place that takes ownership of a value—such as
`arr.push(x)`, `map[k] = x`, constructing a struct field `Box { item = x }`, or
returning `x` from a function.

* **Local variable (`var p = Pos { x = 1 }; arr.push(p);`):** For plain Tier 2
  locals, Sapphire **moves `p` automatically** into `arr` so you do not have to
  litter `move` on every `.push()` call. After that line, `p` is moved and
  cannot be used again (unless you write `arr.push(copy p)` instead).
* **Borrowed parameter (`func add_copy(p: Pos, var dst: [Pos])`):** A function
  parameter `p` is only *borrowed* from the caller—the function does not own
  `p`, so it cannot give `p` away to `dst`. Write `dst.push(copy p)` to store a
  duplicate explicitly.
* **Consuming parameter (`func store(move p: Pos, var dst: [Pos])`):** Declaring
  a parameter `move` (or `move var` for local mutability inside the callee)
  transfers ownership into the callee. Callers write `store(move p, dst)` for
  lvalues or pass fresh rvalues directly (`store(Pos { x = 1, y = 2 }, dst)`),
  and the callee can `move` the parameter into structs, collections, or return
  values—or let callee scope exit drop it cleanly. Tier 1 values (including
  `String`, which is an immutable `O(1)` handle) cannot be declared `move`.
* **Consuming optional unwraps (`guard let x ?= move opt`, `if var x ?=
  self.head.extract()`):** Placing `move opt` or an owned rvalue like
  `.extract()` on the right-hand side of `?=` moves the unwrapped payload into
  an owned local binding rather than borrowing the source optional.

```sapphire
struct Pos {
  var x: int;
  var y: int;
}

func add_copy(p: Pos, var dst: [Pos]) {
  dst.push(copy p);
}

func main() {
  var trail: [Pos] = [];
  let start = Pos { x = 0, y = 0 };
  add_copy(start, trail); // 'start' is still usable here
  trail.push(start);      // local 'start' moves into 'trail'
  print(f"points={trail.size()}");
}
```

## Call-site exclusivity

What happens if you pass the same variable twice to a function where at least
one parameter is mutable (`var`)?

```sapphire
// Rejected with E_BORROW_ALIAS:
// swap_hp(hero, hero);
```

**Why this rule exists:** Inside `func transfer(var a: Player, var b: Player)`,
the author naturally assumes `a` and `b` are two *different* players (or in
`func copy_stats(src: Player, var dst: Player)`, that mutating `dst` will not
corrupt `src` mid-function). Allowing two overlapping arguments when one is
`var` breaks those assumptions and causes subtle memory-corruption bugs.

Sapphire checks call-site exclusivity at **path granularity**:

* **Disjoint struct fields are allowed:** `bump_pair(rect.min, rect.max)` is
  valid because `.min` and `.max` are distinct fields.
* **Disjoint method fields on `self` are allowed:** Calling a `var func` method
  on `self` while passing another field (or unwrapped borrow) of `self` works
  automatically whenever that method only touches disjoint fields of `self`.
* **Disjoint closure captures are allowed:** Passing a closure alongside a
  mutable argument (`apply(pair.b, () -> pair.a)` or `apply(pair.b, () -> {
  pair.a += 1; })`) checks aliasing at field and constant-index path
  granularity rather than rejecting the whole enclosing struct.
* **Distinct constant indices are allowed:** `bump_pair(players[0],
  players[1])` and `bump_pair(scores["alice"], scores["bob"])` (as well as
  distinct enum keys, module-level `let` constants, and local immutable `let`
  indices including constant integer arithmetic like `let j = i + 1;`) are
  valid because the compiler proves the indices are distinct at compile time.
* **Dynamic indices (`players[i], players[j]`):** Because `i` and `j` are only
  known at runtime, they *might* be equal (`i == j`). The compiler rejects
  passing both to a `var` call with `E_BORROW_ALIAS`.
  * To swap two elements, use the built-in `players.swap(i, j)`.
  * For general pairwise updates (like collision resolution), pass both indices
    and the mutable array (`i, j, var players`) and check `if i == j` inside.
  * If one side is read-only, pass `copy players[j]`.

```sapphire
struct Fighter {
  var hp: int;
}

func trade_blows(var a: Fighter, var b: Fighter) {
  a.hp -= 10;
  b.hp -= 15;
}

func collide(i: int, j: int, var fighters: [Fighter]) {
  if i == j {
    return;
  }
  let dmg_i = fighters[j].hp / 2;
  let dmg_j = fighters[i].hp / 2;
  fighters[i].hp -= dmg_i;
  fighters[j].hp -= dmg_j;
}

func main() {
  var fighters = [Fighter { hp = 50 }, Fighter { hp = 60 }];
  // Distinct compile-time indices are provably non-overlapping:
  trade_blows(fighters[0], fighters[1]);
  // Built-in swap handles dynamic indices safely:
  fighters.swap(0, 1);
  // Passing (i, j, var fighters) handles arbitrary pairwise updates:
  collide(0, 1, fighters);
  print(f"{fighters[0].hp}, {fighters[1].hp}");
}
```

### Module-global reentrancy

If a module-level `var` global (such as `var roster: [Fighter]`) is passed by
reference to a function, the compiler also checks whether that function (or
anything it calls) accesses `roster` directly:

* Reading `roster` inside a callee while `roster` is passed as a **read-only**
  parameter is safe and allowed.
* **Mutating** `roster` inside a callee while `roster` is borrowed as a
  parameter—or reading/mutating it while borrowed as `var`—is rejected with
  `E_BORROW_ALIAS` to prevent hidden reentrant aliasing.

## Deterministic cleanup and explicit move

Some structs manage external resources such as open files, locks, or network
sockets. In Sapphire, you attach a cleanup hook with `func __del__()`:

* Cleanup runs automatically and deterministically when the variable's scope
  ends, in reverse declaration order (last declared, first cleaned up—called
  **LIFO** order).
* Defining `__del__()` makes the struct **move-only** (Tier 3). You cannot
  silently duplicate it, because two copies would run `__del__()` twice on the
  same resource.
* To transfer ownership to a new variable or collection, write `move handle`
  explicitly. After `move`, the compiler forbids using the old name
  (`E_USE_AFTER_MOVE`), and `__del__()` runs once when the final owner exits
  scope.

```sapphire
struct FileGuard {
  let path: String;
}

impl FileGuard {
  func __del__() {
    print(f"closing {self.path}");
  }
}

func inspect(f: FileGuard) {
  // Read-only borrow: does NOT move 'f' and does NOT run __del__ here.
  print(f"reading {f.path}");
}

func main() {
  let f = FileGuard { path = "save.dat" };
  inspect(f);
  let owned = move f; // ownership moves explicitly to 'owned'
  print(f"owned: {owned.path}");
} // 'owned.__del__()' runs deterministically here
```

You cannot `move` an outer variable inside a `for` or `while` loop body
without reassigning it before the next iteration—otherwise the second iteration
would attempt to move an already-moved value. Either reassign the outer `var`
before looping, declare the resource inside the loop body, or pass a borrow
instead.

## Closures and coroutines

Functions and coroutines can outlive the block where they were created, so
Sapphire enforces two straightforward rules to prevent dangling references:

### Escaping closures

* **Immediate callbacks** (like `arr.map(x -> x + offset)` or `arr.filter(...)`)
  run right away before the current function returns, so they can borrow outer
  local variables freely.
* **Escaping closures** (returned from a function or stored in a variable that
  outlives the block) can capture **Tier 1 immutable `let` values** (`int`,
  `float`, `bool`, `String`, `enum`, `Range`, `WeakRef<T>`, and fixed-size
  Tier 1 arrays) by value—and implicitly retain (`.share()`) captured
  `SharedRef<T>` / `SharedRef<T>?` handles on creation and release them on
  drop—but cannot implicitly capture `var` locals or non-copyable stack borrows
  (`E_BORROW_ESCAPE`).
* **Explicit capture lists (`[move cfg, copy count] (x: int) -> ...`):** To
  capture an owned non-RAII Tier 2 value (struct, array, map, `SharedRef<T>`)
  or snapshot a mutable `var` primitive into an escaping closure, list each
  capture explicitly with `move` or `copy`. Captured bindings are immutable
  inside the closure body (use `SharedRef<T>` for shared state across
  callbacks); RAII/move-only types (`__del__()`, `Ref<T>`, `Arena`,
  `Coroutine<T>`, `Trait`) and `proto` handles remain excluded.

```sapphire
func make_greeter(prefix: String): (String) -> String {
  let tag = prefix; // immutable String (Tier 1) is safe to capture
  return name -> f"{tag}: {name}";
}

func make_offset_adder(var start: int): (int) -> int {
  let cb = [copy start] (delta: int) -> start + delta;
  start = 999; // does not affect the snapshotted closure
  return cb;
}

func main() {
  let greet = make_greeter("Hello");
  var n = 10;
  let add = make_offset_adder(n);
  let msg = greet("Sapphire");
  print(f"{msg} {add(5)}");
}
```

### Coroutines and `yield`

A coroutine can pause at `yield` and might never be resumed by its caller.
Because of that:

1. A coroutine cannot hold a live **Tier 3 RAII resource** (with `__del__()`)
   across a `yield` statement—otherwise its destructor might never run
   (`E_INVALID_COROUTINE`). Wrap the resource in an inner `{ ... }` block so
   it cleans up *before* yielding.
2. A coroutine cannot take `var` parameters (mutations across suspensions
   cannot write back to a caller's stack slot; use a `var func` method receiver
   or yield updated values back to the caller instead), nor borrow a local
   stack variable or arena-backed `proto` and outlive the scope or `Arena` that
   owns it (`E_BORROW_ESCAPE` / `E_ARENA_ESCAPE`), nor be boxed into `Ref<T>` /
   `SharedRef<T>` while holding one. While a local coroutine holds a borrow,
   that source variable is frozen until the coroutine's last use. Arena-free
   copyable values (`int`, `float`, `bool`, `String`, `enum`, `Range`,
   `WeakRef<T>`, and optionals thereof) passed to non-`var` parameters are
   copied by value into the coroutine frame—even from a local `var`—and
   non-`var` `SharedRef<T>` / `SharedRef<T>?` parameters are implicitly retained
   (`.share()`) on creation and released on drop.

```sapphire
struct ScopeLog {
  let label: String;
}

impl ScopeLog {
  func __del__() {
    print(f"done {self.label}");
  }
}

func steps(): Coroutine<int> {
  {
    let log = ScopeLog { label = "step 1" };
    print(f"running {log.label}");
  } // 'log' cleans up cleanly before yielding
  yield 1;
  yield 2;
}

func main() {
  var co = steps();
  if let a ?= co.step() {
    print(f"got {a}");
  }
  if let b ?= co.step() {
    print(f"got {b}");
  }
}
```

## Lexical arenas and prototypes

Sometimes—especially in games, simulations, and rapid prototyping—you want
objects that inherit state dynamically from a template (`proto` and `clone`),
or graphs of nodes that all share one clear lifetime (like a level, a scene, or
a single frame) without paying per-object garbage-collection overhead.

Sapphire provides **lexical `Arena`s** for this:

1. Declare `var arena = Arena();`.
2. Allocate `proto` instances inside it using `Goblin { hp = 20 } in arena` (or
   `clone base { self.hp = 50; } in arena`, or a `static func` factory
   accepting `var arena: Arena`). `in <arena>` is strictly for `proto` types—
   standard `struct` values live on the stack or in `Ref<T>`/`SharedRef<T>`,
   and `proto` types cannot define `__init__` constructors, `__del__()`
   destructors, or move-only RAII fields (`Ref<T>`, `Arena`, `Coroutine<T>`, or
   `struct`s with `__del__()`).
3. Every `proto` allocated in `arena` lives as long as `arena` lives and is
   bulk-freed all at once in `O(1)` when `arena`'s scope exits.
4. Clones delegate unmodified fields to their parent template; mutating a
   nested field on a clone automatically performs **copy-on-write** so the
   template is never corrupted, and `for-in` loops over collections stored
   inside a `proto` pin the CoW backing buffer for the duration of the loop.

### Why arenas have escape rules

Because everything inside an `Arena` disappears the instant `arena` exits scope,
the compiler prevents **arena escapes** (`E_ARENA_ESCAPE`):

* You cannot return a `proto` allocated in a *local* arena—or pass a
  shorter-lived inner `Arena` into a helper alongside an outer `var` sink
  (`spawn_into(outer_list, inner_arena)`). Instead, pass `var arena: Arena`
  from the caller!
* You cannot clone a `proto` from a shorter-lived inner arena into a
  longer-lived outer arena (the clone's parent link would dangle when the inner
  arena closes).
* You cannot box an arena-backed `proto` inside a heap `Ref<T>` or
  `SharedRef<T>` (heap smart references can outlive the stack arena).
* Traits implemented by `proto` types (or structs holding `proto`, `Arena`, or
  function-typed fields) must be annotated `@arena_safe` so the compiler knows
  trait values of that type cannot be stored into long-lived heap containers.
* Deep-copying a plain `struct` field out of a `proto` (`copy enemy.pos`)
  yields an independent stack value that may safely escape the arena, whereas
  copying a `struct` that holds a `proto` handle preserves that handle's arena
  dependency.
* Resetting a frame arena (`frame_arena = Arena();`) inside a loop is allowed
  once any outer variables holding references into it are rebound or cleared
  (for example, `items.clear()`).
* If a same-scope variable has a `__del__()` destructor and holds a reference
  into an arena, declare the `Arena` **before** that variable so destructors
  run while the arena is still alive. (Plain variables without destructors can
  be declared in any order within the same scope.) Similarly, a `struct` can
  own a `var arena: Arena;` field alongside `proto` fields as long as the
  `Arena` field is declared first.

```sapphire
@arena_safe
trait Named {
  func describe(): String;
}

proto Enemy {
  var name: String = "Goblin";
  var hp: int = 20;
}

impl Named for Enemy {
  func describe(): String {
    return f"{self.name} ({self.hp} HP)";
  }
}

func spawn_boss(base: Enemy, var arena: Arena): Enemy {
  return clone base {
    self.name = "Goblin Chief";
    self.hp = 80;
  } in arena;
}

func main() {
  var level_arena = Arena();
  let grunt = Enemy {} in level_arena;
  let boss = spawn_boss(grunt, level_arena);
  print(grunt.describe());
  print(boss.describe());
} // all enemies in 'level_arena' are freed together here
```

## Heap smart references

When a value genuinely needs to live on the heap beyond a single stack frame
(such as recursive trees or shared configuration), Sapphire gives you three
explicit smart references:

* **`Ref<T>` (unique heap owner):** Owns one `T` on the heap. Move-only
  (Tier 3)—transfer ownership with `move r` (or promote to `SharedRef(move r)`).
  Member access (`r.field`), method calls (`r.foo()`), and passing `r` to a
  function expecting `T`, `var T`, `Ref<T>`, `Ref<T>?`, or `var Ref<T>` borrow
  without moving `r` (while explicit `move r` still transfers ownership to a
  call-scoped temporary). Mutating the inner value requires `var r = Ref(...)`.
* **`SharedRef<T>` (shared immutable owner):** Reference-counted heap wrapper.
  Contents are **deeply immutable** so sharing never causes data races or
  aliasing bugs. Create another handle explicitly with `s.share()`, or transfer
  ownership with `move s`.
* **`WeakRef<T>` (non-owning observer):** Created from a `SharedRef<T>` via
  `s.downgrade()`. Prevents reference cycles; call `w.upgrade()` to get a
  `SharedRef<T>?` optional that you safely unwrap with `if let` or `guard let`.

```sapphire
struct Config {
  let max_players: int;
}

func main() {
  let cfg = SharedRef(Config { max_players = 4 });
  let cfg_copy = cfg.share(); // explicit ref-count increment
  let weak = cfg.downgrade();
  if let strong ?= weak.upgrade() {
    print(f"max={strong.max_players}, copy={cfg_copy.max_players}");
  }
}
```

## Common compiler errors and fixes

Every Sapphire error includes a stable diagnostic code in brackets (for
example, `Semantic Error [E_FROZEN_LVALUE]`). You can inspect any code directly
from your terminal at any time:

```bash
sapphire explain E_FROZEN_LVALUE
sapphire explain --list
```

| Error code | What triggered it | Quick fix |
| :--- | :--- | :--- |
| `E_IMMUTABLE_ASSIGN` | Mutating a `let` binding/field, non-`var` parameter, or non-`var` method | Add `var` to the variable, field, parameter, or `var func` method |
| `E_OWNERSHIP_TRANSFER` | Implicitly copying a move-only value, `SharedRef`, or borrowed parameter into an owning sink | Write `move x`, `copy x`, or `x.share()` explicitly |
| `E_USE_AFTER_MOVE` | Reading or moving a variable after ownership already moved out | Use the new owner, borrow instead of moving, or duplicate with `copy` first |
| `E_FROZEN_LVALUE` | Mutating a variable while a scoped borrow, `for-in` loop, or `if`/`guard` unwrap is still active | Mutate after the borrow's last use, bind `copy x`, or use `.filter(..., in_place = true)` |
| `E_BORROW_ALIAS` | Passing overlapping mutable arguments (such as `arr[i], arr[j]`) or reentrant mutable globals in one call | Use `arr.swap(i, j)`, pass `(i, j, var arr)`, use distinct constant indices, or pass `copy x` |
| `E_BORROW_ESCAPE` | Escaping closure or stored coroutine borrows a `var` local or non-copyable stack value | Capture immutable Tier 1 values, wrap shared state in `SharedRef<T>`, or pass via parameters |
| `E_ARENA_ESCAPE` | Arena-backed `proto` escapes its `Arena`, mixes incompatible arenas, or implements a non-`@arena_safe` trait | Pass `var arena: Arena` from an outer scope, add `@arena_safe` to the trait, or use a plain `struct` |
| `E_INVALID_COROUTINE` | RAII resource with `__del__()` stays live across a `yield` | Scope the RAII variable inside an inner `{ ... }` block before `yield` |

For the formal specification of every rule covered here, see the
[Language specification](SPEC.md) and [Built-in types and functions](builtins.md).
