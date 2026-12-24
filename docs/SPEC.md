# Sapphire language specification

This document establishes the foundational design, syntax rules, and
architectural specifications for **Sapphire**, a general-purpose programming
language. Sapphire prioritizes predictability, type safety, explicit function
signatures, and highly ergonomic prototypal inheritance without traditional
class-based OOP boilerplate or virtual method table (vtable) performance
penalties.

For code style, formatting, and naming guidelines, see the separate
[style guide](style_guide.md).

## Design philosophy & value proposition

Sapphire occupies a unique niche in the language ecosystem: it combines the
**safety and bare-metal performance of a systems language** (incorporating
zero-cost abstractions and monomorphization similar to Rust) with the
**rapid prototyping ergonomics** of dynamic languages (like JavaScript or Lua)
and the **expressive API clarity** of modern languages (like Swift). While
designed as a general-purpose systems language, Sapphire's deterministic
performance, lexical memory arenas, and live-reload capabilities make it
especially well-suited for interactive applications, simulation, and game
engines.

Unlike other performance-oriented languages, Sapphire distinguishes itself
through six key pillars:
* **Zero-overhead static & dynamic reuse**: Inheritance is treated as
  compile-time syntactic delegation (composition and generated forwarding),
  completely eliminating virtual-method tables (vtables), pointer-chasing, and
  object-slicing risks. Dynamic prototypal delegation is opt-in and data-only,
  and uses copy-on-write (CoW) to protect prototypes.
* **Scope-bound exclusivity**: Non-primitive types are passed by **constant
  reference** by default. Call-site reference exclusivity (aliasing rules) and
  scoped local borrows eliminate data corruption from unexpected mutations
  lifetime-annotation-free—without Rust-style `'a` syntax.
* **Deterministic resource management**: Structs support deterministic RAII via
  `__del__()` destructors with return-value optimization (RVO).
  Dynamic prototypes and managed objects reside in explicit, lexically scoped
  `Arena`s with escape-checking.
* **Ergonomic, expressive API clarity**: Functions feature explicit signatures
  with named arguments and default values. Control flow emphasizes safety
  through Swift-style optionals (`?`), safe unwrapping (`if let ?=`), guard
  clauses (`guard ... else`), and exhaustive pattern-matching (`match`).
* **Predictable multi-target compilation**: Sapphire compiles to efficient,
  readable code across multiple execution targets (defaulting to Python and
  Lua 5.1/LuaJIT for game frameworks like Love2D), while enforcing strict
  compile-time type checks and deterministic semantics across all backends.
* **Auditability and machine verifiability**: Explicit mutability (`let`/`var`,
  `func`/`var func`), explicit `export` manifests, strict compile-time checks,
  and structured JSON diagnostics (`sapphire check --json`) make code concise
  to review and reliable to verify—whether written by humans or AI coding
  agents (see [AI agents and human readability](ai_agents.md)).

## Program entry and module structure

Sapphire enforces an explicit, declarative module structure. Executable
procedural statements (`for`, `while`, `if`, `match` statements, and standalone
expression statements such as function calls) are prohibited at module scope.
All execution logic must reside inside functions.

Standalone applications define an explicit `func main()` entry point, which
serves as the sole entry point upon execution:

```sapphire
let MAX_RETRIES = 3;

func main() {
  var count = 0;
  while count < MAX_RETRIES {
    print(f"Attempt: {count + 1}");
    count += 1;
  }
}
```

Files interoperating with external host engines (such as Love2D) expose
entry points via exported callback annotations (e.g., `@export("love.update")`),
and test suites define test functions using `@test`.

### Compile-time constant expressions

Variables declared at module scope (`let` and `var`) must be initialized with
**compile-time constant expressions** that can be resolved statically without
runtime execution or dynamic allocations:

* **Supported constant expressions**:
  * Literal primitive values (`int`, `float`, `bool`, `String`, `none`).
  * Constant unary (`-`, `+`, `!`) and binary operations (`+`, `-`, `*`, `/`,
    `%`, `&&`, `||`, comparisons) over constant expressions (division or modulo
    by zero is rejected at compile time).
  * String interpolation where all interpolated values are constant
    expressions.
  * Ternary expressions (`cond ? a : b`) where condition and branches are
    constant expressions.
  * Explicit type casts (`as`) on constant expressions (e.g. `10 as float`;
    casting non-finite floats such as `Inf` or `NaN` to `int` is rejected at
    compile time).
  * Enum variants (e.g. `Direction.North`).
  * Homogeneous array and map literals containing only constant expressions.
  * Plain data struct initializers (`Point { x = 0.0, y = 0.0 }`) where fields
    are constant expressions.
  * Previously declared module-level `let` constants (same-file or imported)
    and struct `static let` constants (`StructName.CONST`), which may also be
    used in struct field and parameter default expressions.
* **Prohibited at module scope**:
  * Function and method calls (`compute()`).
  * Memory arena allocations (`in my_arena`).
  * Dynamic prototype cloning (`clone base`).
  * Move expressions (`move x`), copy expressions (`copy x`), and lambda
    expressions.

Module-level `let` constants are deeply immutable. Module-level `var` variables
are supported for file-private state (such as game-loop coordinates), but
cannot be exported across modules (`export { my_var }` produces a compile-time
error) to avoid shared mutable state between modules.

## Types, literals, and string interpolation

### Primitive scalar types

Sapphire provides a core set of statically verified primitive scalar types.
All primitive scalars are passed by value:

* **`int`**: 64-bit signed two's complement integer (`int64`).
* **`float`**: 64-bit IEEE-754 double-precision floating-point number
  (`float64`).
* **`bool`**: Boolean logical values, either `true` or `false`.
* **`none`**: The unit value literal representing the absence of a value or an
  empty optional state (`let x: int? = none;`). In type annotations, `none`
  is a reserved literal token.
* **`void`**: The semantic unit type designating functions and coroutines that
  return no value (`func f(): void`, `Coroutine<void>`).

### String literals and interpolation

Strings are immutable UTF-8 text sequences. Sapphire supports Python-style
string interpolation using the `f"..."` prefix and binary `+` concatenation:

* **Syntax**: `f"literal {expression} literal"`
* **String concatenation**: Binary `+` (and `+=`) performs string
  concatenation only when **both** operands are `String` (e.g.
  `"Hello " + name`). Concatenating a `String` with a non-`String` operand is a
  compile-time error; use `f"..."` interpolation or `String.from(...)` instead.
* **Nested quotes**: Expressions inside interpolation braces support nested
  quotes directly without escaping (e.g. `f"Hello {user.get("name")}"`).
* **Brace escaping**: Double curly braces `{{` and `}}` within an f-string
  evaluate to literal `{` and `}` characters.
* **Automatic type coercion**: Primitive types (`int`, `float`, `bool`),
  `none`, and `enum` variants are automatically coerced to strings inside
  `{expression}`.
* **Structs**: User-defined `struct` types cannot be interpolated directly and
  cause a compile-time error; explicit conversion methods (e.g.
  `{player.to_string()}`) must be called.
* **Built-in methods & conversions**: `String.from(value)` converts primitives
  (`int`, `float`, `bool`), enums, or `String` values to `String`. String
  instances provide `.size()`, `.empty()`, `.lower()`, `.upper()`, `.strip()`,
  `.split()`, `.contains()`, `.starts_with()`, `.ends_with()`, `.find()`,
  `.slice()`, `.to_int()`, `.to_float()`, and `.to_bool()`. For full method
  specifications, see [built-in string methods](builtins.md#built-in-methods)
  and [string operations](builtins.md#operations-and-capabilities).

```sapphire
let name = "Hero";
let speed = 60;
let msg = f"Hello {name}, speed: {speed}!";
let escaped = f"Literal braces: {{count}}";
let concat = "Greetings, " + name;
```

### Collection types and literals

* **Array literals (`[T]` and fixed-size `[T; N]`)**: Arrays are ordered,
  strongly typed, homogeneous sequences defined as comma-separated values inside
  square brackets. Dynamic arrays use `[T]` (or legacy alias `Array<T>`);
  fixed-size arrays use `[T; N]` where `N` is a compile-time integer constant
  and reject length-changing mutators (`push`, `pop`, `insert`, `remove`,
  `clear`, `filter(..., in_place = true)`):
  ```sapphire
  let numbers: [int] = [10, 20, 30];
  let rgb: [int; 3] = [255, 128, 0];
  ```
  Arrays support functional transformations and mutating operations such as
  `.map()`, `.filter()`, `.reduce()`, `.push()`, `.pop()`, `.swap()`, and
  `.sort()`. For the full method suite, see
  [built-in array methods](builtins.md#built-in-methods-1).
* **Map literals (`[K: V]`)**: Maps (also accepted via legacy alias `Map<K, V>`)
  are strongly typed key-value dictionaries defined inside curly braces
  (`{key: value}`). Keys must be `String`, `int`, or an `enum` type:
  ```sapphire
  let scores: [String: int] = {"alice": 100, "bob": 95};
  ```
  For map operations and query methods, see
  [built-in map methods](builtins.md#built-in-methods-2).
* **Range type (`Range`)**: Created via the built-in `range()` function for
  numeric sequences in `for-in` loops:
  ```sapphire
  let r: Range = range(0, 10, step = 2);
  ```
  For full `range` signatures and iteration semantics, see
  [the range function](builtins.md#the-range-function).

## Variables, operators, & expressions

### Variable bindings (`let` and `var`)

Variables are immutable constants by default to encourage safety. Mutability
must be explicitly declared:

* **`let`**: Declares an immutable constant binding.
* **`var`**: Declares a mutable variable binding.
* **Type inference**: Variable types are inferred by default from their initial
  value expressions unless explicitly annotated with `: Type`.
* **Implicit type-widening**: The type system automatically coerces and widens
  `int` values to `float` where appropriate. An `int` expression can be assigned
  to a `float` variable or passed as a `float` parameter.
* **Multi-variable declarations & assignments**: Multiple variables can be
  declared or assigned simultaneously using comma separation:
  ```sapphire
  var x, y = 10.0, 20.0;
  x, y = 30.0, 40.0;
  ```
* **Definite assignment**: Uninitialized local variables of types without an
  implicit zero-default (such as function types `var f: (int) -> int;`,
  `struct`s, `Ref<T>`, or `Coroutine<T>`) must be definitely assigned on every
  control-flow path before they are read.

### Value semantics, scoped local borrows & explicit copy

Sapphire unifies local variable bindings with function parameters so expensive
copies are always explicit while zero-copy borrows and moves stay ergonomic:

* **Implicitly copyable (primitive) types**: Primitive scalars (`int`, `float`,
  `bool`, `none`), `enum` variants, immutable `String` and `Range`,
  `WeakRef<T>`, arena-backed `proto` handles (1-word pointer into an `Arena`),
  and fixed arrays (`[T; N]`) or optionals (`T?`) of implicitly copyable types
  duplicate implicitly on assignment at `O(1)` / fixed cost.
* **All `struct`s, `trait` values, and dynamic collections (`[T]`, `[K: V]`)**:
  Never implicitly copied (regardless of whether a `struct` contains only
  primitive fields):
  * **Scoped local borrows (`let x = lvalue;` / `var x = lvalue;`)**: Binding a
    non-primitive, non-move-only lvalue (variable, field chain, or array/map
    index) into a local `let` or `var` creates an **NLL-checked scoped borrow**
    (zero-copy; read-only for `let`, in-place mutable for `var`). The parent
    lvalue is frozen against conflicting mutations/moves until the binding's
    last use in the block (mutable `var` borrows freeze both reads and writes
    on overlapping paths, while immutable `let` borrows permit concurrent reads
    and block writes or moves). Borrowing an immutable root as `var`,
    reassigning the borrowed binding itself (`p = other;`), moving out of it,
    or returning it without `copy` are compile-time errors.
  * **Implicit move at owning sinks**: Storing an owned, non-RAII,
    non-`SharedRef` local (declared at the same loop depth) into an owning sink
    (struct literal, array/map literal, `push`/`insert`, field/index write, or
    `return`) implicitly transfers ownership with zero copy and marks the local
    as moved. Explicit `move <ident>` remains valid as optional documentation.
  * **Explicit `copy <expr>`**: Creating an independent duplicate (or escaping
    a borrowed parameter, borrowed local, global, outer-loop variable, field, or
    collection element) requires `copy <expr>` (`let dst = copy src;`).
* **Move-only RAII types & `SharedRef<T>`**: RAII types (`Ref<T>`, `Arena`,
  `Coroutine<T>`, any `struct` defining `__del__()`) and `SharedRef<T>` are
  never implicitly moved or copied; callers must use explicit `move <ident>`,
  `copy <expr>` (when copyable), or `s.share()`.
* **Whole-binding moves only**: Ownership transfers (`move x`) operate strictly
  on whole local-variable bindings (`let` or `var`). Partial moves out of
  struct fields (`move obj.field`), collection elements (`move arr[i]`), or
  borrowed bindings are rejected at compile time. In contrast, `copy <expr>`
  only borrows its operand immutably and accepts locals, borrowed parameters,
  fields (`copy obj.items`), and collection indices (`copy arr[i]`).

### Operator precedence & associativity

Sapphire operators follow standard mathematical precedence, evaluated from
highest to lowest:

| Category | Operators | Associativity |
| :--- | :--- | :--- |
| **Postfix / Primary** | `()`, `[]`, `.`, `?.` | Left-to-right |
| **Unary** | `-`, `+`, `!` | Right-to-left |
| **Ownership / Clone** | `clone`, `move`, `copy` | Right-to-left |
| **Type Cast** | `as` | Left-to-right |
| **Multiplicative** | `*`, `/`, `%` | Left-to-right |
| **Additive / Concat** | `+`, `-` | Left-to-right |
| **Relational** | `<`, `<=`, `>`, `>=` | Left-to-right |
| **Equality** | `==`, `!=` | Left-to-right |
| **Nil-Coalescing** | `??` | Left-to-right |
| **Logical AND** | `&&` | Left-to-right |
| **Logical OR** | `\|\|` | Left-to-right |
| **Ternary** | `? :` | Right-to-left |

Assignment statements use `=`, `+=`, `-=`, `*=`, `/=`, or `%=`. Assignments are
strictly statements in Sapphire rather than value-producing expressions.

### Core operators

* **Arithmetic**: `+` (addition), `-` (subtraction), `*` (multiplication),
  `/` (division), `%` (remainder).
  * **Integer `/` and `%`**: Both truncate toward zero so
    `(a / b) * b + (a % b) == a` holds identically across all backends (e.g.,
    `-7 / 3 == -2` and `-7 % 3 == -1`). Integer division or remainder by `0`
    raises a runtime panic.
  * **Floating-point `/` and `%`**: Follow IEEE-754 semantics (`1.0 / 0.0`
    yields `+inf`, `-1.0 / 0.0` yields `-inf`, `0.0 / 0.0` and `x % 0.0` yield
    `NaN`; `%` computes truncated remainder matching `fmod`).
* **Unary**: `-` (negation), `+` (unary plus), `!` (logical NOT).
* **Comparison**: `==` (equality), `!=` (inequality), `<` (less than),
  `<=` (less or equal), `>` (greater than), `>=` (greater or equal). Operands
  must have compatible types. `==` and `!=` compare primitives, strings, enums,
  optionals, arrays, maps, and plain value `struct`s structurally (field by
  field), while reference and handle types (`proto`, `Ref<T>`, `SharedRef<T>`,
  `WeakRef<T>`) compare by identity. Floating-point `NaN` follows IEEE-754
  (`NaN != NaN` is `true`, including inside value structs; all ordered
  comparisons with `NaN` are `false`). Default `Array.sort()` uses a canonical
  total order placing `NaN` strictly after `+inf` (at the end for ascending
  sort, at the start for descending sort).
* **Logical**: `&&` (short-circuiting AND), `||` (short-circuiting OR).

### Ternary expressions (the `? :` operator)

Sapphire supports inline conditional expressions using `? :`:

```sapphire
let label = score >= 60 ? "Pass" : "Fail";
```

* **Expression context only**: Scoped strictly as an inline expression.
* **Condition type safety**: The condition must evaluate to a boolean.
* **Branch compatibility**: The true and false branches must evaluate to
  compatible types. If one branch evaluates to `none`, the result type is
  inferred as an optional `T?`.
* **Mandatory parentheses for nested ternaries**: Unparenthesized nested
  ternaries produce a compile-time `SemanticError`. Nested ternaries must be
  explicitly disambiguated with parentheses:
  ```sapphire
  let status = x > 0 ? "Positive" : (x < 0 ? "Negative" : "Zero");
  ```

### Type casting (the `as` operator)

The `as` operator performs infallible, compile-time guaranteed static
conversions:

* **Numeric & boolean conversions**: Widening and narrowing between `int`,
  `float` (truncating toward zero; casting `NaN`, `±inf`, or any finite float
  outside signed 64-bit integer range `[-2^63, 2^63 - 1]` to `int` raises a
  runtime panic), and `bool`.
* **Enum conversions**: Static conversion from an `int`-backed enum variant to
  `int` or `String` (`Direction.North as int` or `Direction.North as String`),
  and from a `String`-backed enum variant to `String` (`DrawMode.Fill as
  String`). Casting a `String`-backed enum to `int` is rejected at compile time.
* **Compatible type widening**: Explicit widening between already-compatible
  types (such as `T as T?` or `Struct as Trait`).

#### Prohibited conversions with the `as` operator

The `as` operator is strictly restricted to infallible conversions:
1. **Fallible string parsing**: Parsing strings into primitive types (e.g.
   `"123" as int`) is rejected at compile time; use the `.to_int()`,
   `.to_float()`, or `.to_bool()` instance methods on `String` which return
   optionals (`int?`, `float?`, `bool?`). For complete API signatures, see
   [built-in string methods](builtins.md#built-in-methods).
2. **Struct up-casting**: Up-casting child struct instances to parent struct
   types (e.g. `cat as Animal`) is statically prohibited to eliminate object
   slicing and dispatch ambiguity.

### Collection access and indexing

* **Array indexing (`[T]` and `[T; N]`)**:
  * **Standard indexing (`array[i]`)**: Reads element at 0-based non-negative
    index `i` and returns `T`. Negative constant indices and constant
    out-of-bounds indices on `[T; N]` are rejected at compile time; dynamic
    negative or out-of-bounds indexing halts with a runtime panic.
  * **Safe lookup (`array.get(i)`, `array.first()`, `array.last()`)**: Return
    optional `T?` (or `T??` for `[T?]`), safely evaluating to `none` when
    `i < 0`, `i >= size()`, or the array is empty.
* **Map indexing**:
  * **Standard indexing (`map[key]`)**: Reads value for `key` and returns `V`.
    Dynamic missing-key access panics at runtime.
  * **Safe lookup (`map.get(key)`)**: Returns optional `V?`, evaluating to
    `none` if the key is absent.
* **Collection built-in methods**: `Array` and `Map` instances support a rich
  set of querying and mutating methods (`size()`, `empty()`, `contains()`,
  `insert()`, `remove()`, `clear()`, `map()`, `filter()`, `reduce()`, etc.).
  For comprehensive documentation and signatures, see
  [built-in array methods](builtins.md#built-in-methods-1) and
  [built-in map methods](builtins.md#built-in-methods-2).

## Optionals and null safety

Sapphire completely forbids null pointers. Instead, it supports type-safe
optionals utilizing the `?` modifier and a `none` keyword representing the
empty state.

```sapphire
var target: Enemy? = none;
let damage: int? = 15;
```

### Safe unwrapping (`if let ?=`)

To unwrap optionals safely, Sapphire provides the conditional unwrapping
operator `?=` used within conditional headers:

```sapphire
if let active_target ?= target {
  // active_target is guaranteed to be non-optional Enemy within this block
} else {
  // Executed if target is none
}
```

* **Immutable unwrap (`if let ?=` / `guard let ?=`)**: For implicitly copyable
  types (`int`, `float`, `bool`, `String`, `enum`, `Range`, `WeakRef<T>`,
  `proto` handles, and `[T; N]` of copy types), `let` binds an immutable value
  snapshot (allowing `target` to be reassigned inside the block). For
  non-copyable types (regular `struct`s, dynamic collections, and move-only
  resources), `let` binds a scoped immutable borrow (preventing `move` or
  escaping without `copy`, and freezing move-only source lvalues against
  reassignment or `move` for the duration of the binding's scope).
* **In-place mutable unwrap (`if var ?=` / `guard var ?=`)**: Requires a
  mutable source lvalue (a variable, field, direct index expression, or
  `container.get(k)` on a mutable `Map` or `Array` lvalue) and binds an
  in-place mutable reference to the inner payload. While the unwrapped `var`
  binding is live, the source path or container is statically frozen against
  direct reassignment (`target = none;`), `move`, structural mutation
  (`remove`/`clear`), or conflicting borrows, preventing dangling interior
  pointers. Field-disjoint mutations, `if var` / `guard var` mutations occurring
  after the unwrapped binding's last use in the block (non-lexical lifetime
  unfreezing), and mutations inside terminating early-return branches that do
  not reference the unwrapped binding are permitted.
  - Arbitrary rvalue temporaries (such as general function call results) and
    immutable `let` sources remain rejected at compile time; use `if let` /
    `guard let` to read them.

### Optional chaining (`?.`)

To safely traverse properties or invoke methods on an optional instance without
manual unwrapping, Sapphire provides the optional chaining operator `?.`:

```sapphire
let name: String? = target?.get_name();
```

* **Short-circuiting**: If the receiver is `none`, property access and method
  calls are short-circuited, and the entire expression evaluates to `none`.
* **Static type rules**: Accessing a property or method of type `T` on an
  optional `Receiver?` via `?.` evaluates to `T?` (optional chaining flattens
  so `?.` never adds redundant optional layers). Outside of `?.`, optional
  types compose genuinely (`T??`): containers holding optional values
  (`[K: V?].get(k)`, `[T?].get(i)` / `.pop()` / `.remove(i)`) and coroutines
  yielding optionals (`Coroutine<T?>.step()`) return `T??`, distinguishing an
  absent outer result (`none`) from a present outer result holding an inner
  `none`.

### Nil-coalescing operator (`??`)

The binary coalescing operator `??` provides a default fallback value when
evaluating an optional:

```sapphire
let active_enemy: Enemy = target ?? default_enemy;
```

The right-hand operand must evaluate to a type compatible with the optional's
underlying base type.

### Pattern matching on optionals

Optional values can be matched directly using `match` expressions by pattern
matching on `none`, concrete literal values, or the default wildcard `...`:

```sapphire
let status = match target {
  none -> "No target",
  ... -> "Target acquired",
};
```

Match arm patterns evaluate expressions or the wildcard ellipsis (`...`). To
conditionally unwrap an optional and bind its inner non-optional value to a new
variable, use `if let ?=` or `guard let ?=`.

## Control flow & pattern matching

### Conditionals (`if`/`else`)

Sapphire supports conditional execution via `if`, `else if`, and `else`
blocks. Parentheses around conditions are optional:

```sapphire
let score = 85;
if score >= 90 {
  print("Grade: A");
} else if score >= 80 {
  print("Grade: B");
} else {
  print("Grade: C");
}
```

### Multi-binding `if` statements

`if` statement headers support declaring one or more variable bindings before
an optional boolean condition, separated by semicolons. Semicolons strictly
delimit variable bindings, while multiple condition checks must be composed
using boolean operators (`&&` or `||`):

```sapphire
if let active_target ?= target;
   let weapon ?= equipped_weapon;
   active_target.health > 50 && weapon.durability > 0 {
  // `active_target` and `weapon` unwrapped and verified against condition
}
```

Bindings and conditions evaluate sequentially from left to right. If any
unwrapping fails or the condition evaluates to `false`, evaluation immediately
short-circuits. If bindings in an `if` header do not use optional unwrapping
`?=`, they must be followed by a boolean condition expression. If partially
acquired resources define `__del__`, they are cleaned up in LIFO order upon
short-circuit failure.

### Guard statements (`guard else`)

Sapphire provides Swift-style `guard` statements to enforce function and loop
preconditions, avoid deeply nested blocks, and promote unwrapped variables
into the surrounding scope:

```sapphire
func process_user(users: [String: User], id: String): int {
  guard let user ?= users.get(id); user.is_active && user.score > 0 else {
    return -1;
  }

  // `user` is unwrapped as non-optional `User` in the outer scope
  return user.score * 10;
}
```

* **Semicolon binding separation**: Multiple variable bindings within a `guard`
  header are separated by semicolons (`let a ?= opt_a; let b ?= opt_b;`),
  followed by an optional boolean condition.
* **Scope promotion**: Variables unwrapped inside `guard` clauses are bound in
  the **surrounding outer scope** for all statements following the `guard`.
* **Control-flow termination**: The `else` block executes if any clause
  evaluates to `none` or `false`. The compiler statically verifies that every
  code path inside the `else` block terminates control flow via `return`,
  `break`, `continue`, a diverging `assert(false, ...)`, or an exhaustive
  `match` where every arm terminates. (Runtime invariants elsewhere can also use
  the built-in `assert(cond: bool, msg: String = "assertion failed"): void`.)

### Match expressions

Sapphire provides a first-class `match` construct for pattern matching,
supporting both safe value transformation (expressions) and side-effect
control flow (statements).

* **Syntax**: `match subject { pattern -> body, ... }`
* **Multi-pattern arms**: Multiple comma-separated patterns can share a single
  arm body (`Pattern1, Pattern2 -> body,`). Every pattern in a multi-pattern arm
  is type-checked against the subject and contributes to exhaustiveness.
* **Single-expression cases**: Cases with a single expression implicitly
  evaluate to that expression's value.
* **Multi-statement blocks**: In a value-producing `match` expression, cases
  using a block `{ ... }` **must** explicitly use `yield <expr>;` to output a
  value. Omitting `yield` in a value-producing block is a compile-time error.
  Using `return` inside a match block returns from the enclosing function.
* **Type consistency**: All arms of a value-producing `match` must yield
  compatible types `T`. If an arm yields `none`, the overall expression type
  is inferred as `T?`.
* **Side-effect statements**: When used strictly as a statement (e.g. without
  variable assignment), blocks do not require `yield` statements, and any
  `yield` statements inside block arms suspend the enclosing `Coroutine<T>`
  directly rather than returning a value from the `match` block.
* **Mandatory comma separators**: Every case branch (including multi-statement
  blocks ending in `}`) must be followed by a comma `,`.
* **Default case**: The wildcard pattern uses the ellipsis token `... ->`.
* **Exhaustiveness & enum shorthands**: The compiler statically verifies that
  all variants of `enum`, `bool`, and `optional` subjects are handled or an
  ellipsis `...` default branch is present. When matching an `enum` (or
  `Enum?`), variant patterns may be written either qualified (`Direction.North`)
  or unqualified (`North`).

```sapphire
// Value-producing match expression
let label = match status {
  HttpStatus.Ok -> "Success",
  HttpStatus.NotFound -> {
    log("Not found");
    yield "Resource Missing";
  },
  ... -> "Unknown Error",
};

// Side-effect-only usage
match direction {
  Direction.North -> {
    move_player(dx = 0, dy = -1);
  },
  Direction.South -> {
    move_player(dx = 0, dy = 1);
  },
  ... -> {
    log("Horizontal movement");
  },
}
```

### Control-flow loops

#### `while` loop

Executes a block of code as long as the condition evaluates to `true`:

```sapphire
var count = 5;
while count > 0 {
  print(String.from(count));
  count -= 1;
}
```

#### `for-in` loop

Iterates over elements in an array, entries in a map, or numeric sequences
generated by `range()`:

* **Scoping & mutability**: By default, loop variables are implicitly declared
  as immutable constants scoped to the loop block.
* **Array iteration**: Uses a single variable (`for item in array`).
* **Map iteration**: Uses dual key-value variables (`for key, val in map`).
* **Range iteration**: Uses a single integer loop variable over a half-open
  range generated by `range(stop)` or `range(start, stop, step)`:
  ```sapphire
  for i in range(0, 10, step = 2) {
    print(String.from(i));
  }
  ```
* **Mutable loop variables**: Declared with `var` before the binding list—for
  example, `for var item in items` (mutates elements of `items` in place) or
  `for var key, val in map` (key `key` remains immutable while value `val` is
  mutable in place).
* **Collection iteration freeze**: While iterating over an `Array` or `Map`
  (`for item in coll`, `for var item in coll`, `for k, v in map`,
  `for var k, v in map`), the source
  collection path `coll` is statically frozen as an active immutable borrow for
  the entire loop body (aside from in-place element mutation through `for var`).
  Invoking mutating collection methods (`push`, `pop`, `insert`, `remove`,
  `clear`), reassigning `coll`, moving `coll`, or passing `coll` to a `var`
  parameter inside the loop is rejected at compile time, preventing iterator
  invalidation and `realloc` use-after-free. The same freeze applies inside
  higher-order collection callbacks (`map`, `filter`, `reduce`, `sort`).

#### Loop control statements (`break` and `continue`)

* **`break;`**: Immediately terminates the innermost enclosing loop.
* **`continue;`**: Immediately terminates the current iteration and advances
  to the next iteration.
* **Scope restriction**: Using `break` or `continue` outside an enclosing loop
  produces a compile-time error.

## Functions, closures, and coroutines

### Function declarations and return types

Named functions must fully declare parameter types and explicit return types
using colon syntax:

```sapphire
func calculate_damage(attacker: Player, target: Enemy,
                      is_critical: bool = false): int {
  let base_dmg = attacker.attack_power - target.defense;
  let multiplier = is_critical ? 2 : 1;
  return base_dmg > 0 ? base_dmg * multiplier : 0;
}
```

* **Named parameters**: Callers may invoke functions using named arguments
  (e.g. `calculate_damage(attacker = p, target = e, is_critical = true)`).
  Positional arguments must precede any named arguments at a call site;
  unknown parameter names, duplicate bindings to the same parameter, and
  omitted required parameters are rejected at compile time.
* **Default parameters**: Parameters with default values must appear after
  positional parameters without defaults. Callers may omit trailing defaulted
  parameters or skip intermediate defaulted parameters using named arguments;
  reordered named arguments preserve strict left-to-right call-site
  evaluation order across all backends.
* **Void functions**: Functions returning nothing omit the return type or
  specify `: void`.
* **Definite return**: Every non-void, non-coroutine function must execute a
  `return` statement (or diverging exit such as `assert(false, ...)`) on every
  reachable control-flow path; falling off the end of a non-void function is a
  compile-time error.

### Calling conventions vs. storage semantics

Sapphire distinguishes clearly between **storage semantics** and
**calling conventions**:

* **Primitive scalars** (`int`, `float`, `bool`, `none`) are passed by
  **value** by default (when not declared with `var`).
* **Non-primitive types** (user-defined `struct`s, `proto`s, `trait`s, and
  collections `String`, `Array`, `Map`, `Arena`, `Range`) are passed by
  **constant reference (borrow)** by default to eliminate copy overhead without
  pointer syntax. The caller retains ownership, and the callee cannot mutate
  the value.
* **Value returns with RVO**: Returning a stack struct from a function is done
  by value with compiler-enforced Return-Value Optimization (RVO) copy elision,
  constructing the instance directly in the caller's stack frame. Returning
  borrowed references to local stack frames is statically prohibited.

### Call-site parameter modes: borrowing vs. moving

Callers have explicit control over parameter mutability and ownership transfer:

* **Constant borrow / value (default)**: Passing an identifier without
  modifiers passes primitives by value and non-primitives by constant
  reference. The caller retains ownership, and the callee cannot mutate the
  value.
* **Exclusive mutable `inout` borrow (`var`)**: Declared with `var` in the
  function signature (`func update(var target: Entity)`,
  `func increment(var count: int)`). Gives the callee exclusive mutable access
  with `inout` semantics—both in-place field/element mutations and
  whole-variable reassignments (`target = replacement;`, `count += 1;`)
  propagate back to the caller's binding. The caller retains ownership after
  the call completes. Callers cannot pass immutable `let` constants to `var`
  parameters, and mutable `var` parameters and local `var` borrows require
  **invariant** types (rejecting `int` to `var float`, `int` to `var int?` on
  lvalues, `[T; N]` to `var [T]`, `[Dog]` to `var [Animal]`, and `[int]` to
  `var [int?]`), with exceptions only for passing a concrete `var` struct to a
  `var target: Trait` parameter and fresh rvalues to `var x: T?`.
* **Ownership transfer (`move`)**: Callers pass `move <identifier>` (e.g.
  `consume(move resource)`). Ownership is transferred into the function, and
  the caller's variable is statically invalidated in the current scope. Moving
  is permitted on both `let` constants and `var` variables.
  * **No moving out of parameters**: Borrowed function parameters cannot be
    moved out of (`Cannot move out of borrowed parameter`).
  * **Branch-union move invalidation**: If a variable is moved inside any
    branch of an `if`/`else` chain or `match` expression (and not reassigned
    along that branch), it is statically invalidated after the construct.
  * **Variable reinitialization**: Reassigning a moved mutable variable (`var`)
    reinstates it in the current scope, enabling subsequent moves or reads.
  * **Shared references**: `SharedRef<T>` instances are deeply read-only shared
    borrows and cannot be passed to mutable `var` parameters.

### Scope-bound aliasing rules (call-site reference exclusivity)

To guarantee reference safety and eliminate data corruption without lifetime
annotations, the compiler enforces compile-time **scope-bound exclusivity**:

* **Covered paths**: Evaluated across all reference paths (`String`, `Array`,
  `Map`, `Arena`, and user-defined `struct`, `proto`, and `trait` types) **and**
  mutable `var` primitive `inout` parameters, with paths canonicalized through
  local borrow chains and `if var`/`guard var` unwraps.
* **Overlapping mutability restrictions**: Inside any single function or method
  call, a reference path (including member chains `player.pos` and collection
  subscript projections `items[i]`, `scores[key]`) cannot be passed as a
  mutable parameter (`var`) if any overlapping prefix or sub-path is already
  referenced (mutably or immutably) within the same call.
* **Implicit-receiver checking**: In a method call (`p.heal(...)` or mutating
  collection built-ins such as `items.push(items[0])` and
  `items.insert(0, items[0])`), the receiver is implicitly treated as a mutable
  argument, preventing buffer reallocation while element borrows are evaluated.
* **Collection subscript projection exclusivity**: When two arguments index
  into the same collection with dynamic (or identical constant) indices and at
  least one is passed mutably (`var`), the compiler cannot prove the slots are
  distinct and rejects the call. Passing two elements at **provably distinct
  compile-time constant indices** (such as `items[0]` and `items[1]`, or
  `scores["a"]` and `scores["b"]`) is permitted. To swap two elements at
  dynamic indices without triggering aliasing conflicts, use the built-in
  `items.swap(i, j)` method.
* **Directional prototype-lineage exclusivity**: Because `proto` clones read
  unshadowed fields live from their prototype chain, mutably borrowing a
  prototype ancestor (`var base`) in the same call that borrows (mutably or
  immutably) a known `clone` descendant of `base` is rejected at compile time.
  Borrowing distinct sibling clones (`var clone_a`, `var clone_b`) in the same
  call remains valid because mutations isolate locally via copy-on-write shadow
  state.
* **Module-level `var` global reentrancy**: Module-level `let` constants may be
  borrowed freely. Module-level mutable `var` bindings cannot be exported; a
  module-private non-primitive `var` binding cannot be passed mutably (`var`)
  if the callee's transitive call graph reads or mutates that global, nor
  passed by constant reference if the callee's transitive call graph mutates
  that global (or invokes a dynamic/higher-order target). Passing a global by
  constant reference when the callee only reads it is permitted.

```sapphire
// Rejected: 'player' is passed mutably as 'target' and as a const-ref as
// 'observer'.
execute_interaction(observer = player, target = player);

// Rejected: 'player' (receiver) is mutably passed, conflicting with its use
// as 'other'.
player.mutate(other = player);
```

### Multiple returns and destructuring

Functions can return multiple values separated by commas:

```sapphire
func get_player_status(): int, float, bool {
  return 100, 50.5, true;
}

func main() {
  let hp, mana, is_alive = get_player_status();
  print(f"HP={hp}, mana={mana}, alive={is_alive}");
}
```

Multiple return values are unwrapped immediately via destructuring assignments
and cannot be stored directly as an anonymous tuple object.

### First-class functions

Functions are first-class citizens. Function types use the arrow token (`->`):

```sapphire
var math_op: (int, int) -> int;
var callback: (String) -> void;
```

### Anonymous functions & closure capture semantics

Sapphire supports lambda expressions with single-parameter shorthand or
multi-parameter blocks:

```sapphire
// Single-parameter shorthand
let doubled = numbers.map(x -> x * 2);

// Multi-parameter block lambda
let add = (a: int, b: int) -> int {
  return a + b;
};
```

* **Lexical capture**: Closures capture surrounding local variables by
  constant borrowed reference by default (and copy immutable implicitly
  copyable `let` values such as `int`, `float`, `bool`, `String`, `enum`, and
  `Range` by value).
* **Escape safety & `SharedRef` retention**: Non-escaping closures invoked
  locally within their defining scope (such as collection `.map()`/`.filter()`
  predicates) may borrow surrounding stack variables freely. Closures that
  **escape**—returned from a function, stored into an outer scope, or assigned
  to a variable declared earlier in LIFO order than a captured stack
  binding—cannot capture local non-copyable stack values (including `trait`
  values and unique `Ref<T>`) or local `var` bindings. Escaping closures
  capturing an immutable `let` binding of type `SharedRef<T>` or
  `SharedRef<T>?` implicitly retain (`.share()` / increment strong count) the
  handle when the closure is created and release it when the closure is
  dropped.
* **Syntax disambiguation**:
  * An expression-body lambda returning a struct literal must parenthesize the
    struct literal (`(n: int) -> (Point {})`); without parentheses,
    `-> Point {}` parses as an explicit return type `Point` with an empty
    block body `{}`.
  * An empty `{}` in a value-producing `match` arm or lambda body is
    interpreted as an empty map literal when the expected type is a map
    (`[K: V]` or `[K: V]?`).
  * When comparison expressions containing `<` and `>` appear in adjacent call
    arguments before a parenthesized expression (e.g., `f((a < b), c > (d))`),
    parenthesize the first comparison so `< ... >(` is not parsed as a generic
    type-argument list.

### Coroutines (`Coroutine<T>`)

Sapphire provides native stackless coroutines for cooperative multitasking,
generators, and stateful sequences:

```sapphire
// Stateful task coroutine
func task_runner(): Coroutine<void> {
  print("Step 1");
  yield;
  print("Step 2");
}

// Generator stream coroutine
func fibonacci(count: int): Coroutine<int> {
  var a = 0;
  var b = 1;
  for i in range(count) {
    yield a;
    let next = a + b;
    a = b;
    b = next;
  }
}
```

* **Type declaration**: Parameterized by their yield type (`Coroutine<T>` for
  generators yielding values of type `T`, or `Coroutine<void>` for stateful
  routines).
* **Move-only handle**: `Coroutine<T>` owns an active state-machine frame and
  is strictly move-only (`var next_co = move co;`).
* **Stack-borrow, arena & `SharedRef` escape rules**: A coroutine invocation
  borrowing non-primitive reference arguments (including `trait` values and
  `proto` handles) or `self` on coroutine methods may be stepped locally within
  the borrowed bindings' lexical scope, but cannot be returned, boxed into
  `Ref<T>`/`SharedRef<T>`, or assigned to a target that outlives (by scope
  depth or LIFO declaration order) any borrowed argument or backing `Arena`.
  Mutable `var` parameters are not permitted on `Coroutine<T>`-returning
  functions, methods, or lambdas (use `Ref<T>`, a mutable struct handle, or a
  `var func` method receiver instead), because a suspended coroutine cannot
  write back to a caller's stack variable. Arena-free copyable arguments (`int`,
  `float`, `bool`, `String`, `enum`, `Range`, `WeakRef<T>`, and optionals
  thereof) passed to non-`var` parameters are copied by value into the
  coroutine frame—even when supplied from a local `var` binding—and do not
  create a stack borrow. Non-`var` parameters of type `SharedRef<T>` or
  `SharedRef<T>?` are implicitly retained (`.share()`) into the coroutine frame
  on creation and released when the coroutine is dropped.
* **Suspension (`yield`) RAII safety**: Local bindings of move-only RAII types
  (`struct`s with `__del__()`, `Arena`, `Ref<T>`, `Coroutine<T>`) cannot remain
  live across a `yield` suspension point. Scoped RAII resources inside a
  coroutine must execute inside an inner `{ ... }` block that exits and runs
  `__del__()` synchronously before the next `yield`, guaranteeing leak-free
  behavior if a suspended coroutine is `.reset()` or dropped before completion.
* **Yield statements**: `yield <expr>;` suspends execution and yields a value;
  `yield;` suspends execution for void coroutines.
* **Lifecycle methods** (`.step()` and `.reset()` require a mutable `var`
  coroutine receiver; `.is_done()` is read-only):
  * `.step()`: Advances the coroutine to the next yield or return. Returns `T?`
    for value-producing coroutines (evaluating to `none` once complete), or
    `void` for `Coroutine<void>`.
  * `.is_done()`: Returns `bool` indicating whether the routine has terminated.
  * `.reset()`: Restarts the coroutine from the beginning (returns `void`).

  For further details, see [coroutines](builtins.md#coroutine) in
  `builtins.md`.

## Structs and implementation blocks

### Struct declaration & `impl` blocks

The primary data layout tool is the `struct` keyword. To strictly separate data
layout from behavior, all methods (including constructors and destructors)
**must** be defined inside an explicit implementation (`impl`) block:

```sapphire
struct Weapon {
  var damage: int;
  var durability: int = 100;
  let name: String;
}

impl Weapon {
  func __init__(dmg: int, name: String = "Cool Sword") {
    self.damage = dmg;
    self.durability = 100;
    self.name = name;
  }

  var func use() {
    self.durability -= 1;
  }

  static func create_legendary(): Weapon {
    return Weapon(dmg = 250);
  }

  func get_name(): String {
    return self.name;
  }
}
```

* **Implicit `self`**: The `self` token is implicitly available within instance
  methods.
* **Immutable `self` by default**: Instance methods have an immutable `self`
  reference by default.
* **Mutating methods (`var func`)**: Non-static methods that modify properties
  of `self` must be explicitly declared using `var func`.
* **Static methods**: Declared using the `static` keyword. Inside static
  functions, `self` is unavailable.
* **Static constants (`static let`)**: Structs may declare immutable
  type-scoped compile-time constants using `static let`:
  ```sapphire
  struct CombatConstants {
    static let SPEED_THRESHOLD = 5;
    static let CRIT_MULTIPLIER: int = 3;
  }

  let threshold = CombatConstants.SPEED_THRESHOLD;
  ```
  * `static let` fields require a compile-time constant initializer and occupy
    zero bytes in struct instances (they are not accepted in struct literal
    initializers `Struct { ... }` and cannot be accessed on instances).
  * `static var` is disallowed to prevent hidden mutable global state.
  * Child structs inheriting from a parent struct (`struct Child: Parent`)
    inherit access to the parent's `static let` constants (`Child.CONST`).

### Struct instantiation & constructor enforcement

1. **Constructor instantiation (`StructName(...)`)**: When a `struct` defines
   an `__init__` constructor inside its `impl` block, instantiation **must**
   use constructor call syntax matching the constructor's parameters:
   ```sapphire
   let sword = Weapon(dmg = 45, name = "Broadsword");
   ```
   To protect class invariants and ensure required initialization logic
   executes, direct curly-brace literal syntax `Weapon { ... }` is strictly
   disallowed for structs that define `__init__`. (`proto` types cannot define
   `__init__` constructors; instantiate them via literal syntax
   `Proto { ... } in <arena>`, `clone`, or `static func` factory methods
   accepting `var arena: Arena`.)
2. **Curly-brace initializers (`StructName { ... }`)**: For plain data structs
   without custom `__init__` constructors, direct curly-brace initialization
   is the standard syntax:
   ```sapphire
   struct Point {
     var x: float;
     var y: float = 0.0;
   }

   let p = Point { x = 10.0 };
   ```

Fields declared with explicit default values, optional types (`T?`), `String`
(defaulting to `""`), or primitive scalar types (`int`, `float`, `bool`, which
default implicitly to `0`, `0.0`, `false`) may be omitted during
initialization. The compiler verifies that all other non-optional fields without
defaults are initialized. Inside `func __init__`, reading or compound-assigning
`self.<field>` before that field is initialized, calling an instance method on
`self` or passing bare `self` before all required fields are initialized, and
executing an early `return;` while any required field remains uninitialized are
all compile-time errors.

### Finite stack layout & recursive type indirection

Because standard `struct`s are unboxed values laid out inline on the call stack
and inside enclosing structures, every `struct` must have a finite, statically
computable byte size:

* **Prohibited unboxed recursion**: Direct or mutual self-referential cycles
  across `struct` fields, optional wrappers (`S?`), or fixed-size arrays
  (`[S; N]`)—such as `struct Node { var next: Node?; }`—are rejected at compile
  time.
* **Explicit indirection boundaries**: Recursive data structures (trees, linked
  lists, graphs, widget hierarchies) must break inline layout cycles via
  pointer or dynamic-buffer indirection: unique heap `Ref<Node>?`, shared
  read-only `SharedRef<Node>?` / `WeakRef<Node>?`, dynamic arrays `[Node]`,
  maps `[K: Node]`, or arena-allocated `proto Node` instances inside an
  `Arena`.

### Member encapsulation via construction contract

Sapphire omits member-level access control keywords (`public`, `private`) in
favor of construction-contract encapsulation:
* **Module-level encapsulation**: Visibility is defined at the file/module
  boundary using the `export { ... }` manifest block.
* **Plain data structs & `proto` types**: Structs without `__init__`
  constructors and `proto` archetypes expose their fields for direct reading
  and mutation on `var` bindings (and field shadowing inside `clone` blocks).
* **Constructed structs**: Structs declaring `__init__` constructors restrict
  field mutations outside their defining module, requiring callers to invoke
  explicit mutating methods (`var func`).

### Deterministic destructors (`__del__`)

Structs support deterministic RAII via destructors defined inside `impl` blocks:

```sapphire
impl FileHandle {
  func __del__() {
    if self.is_open {
      self.close();
    }
  }
}
```

* **LIFO destruction**: When variables exit their lexical block scope,
  destructors are invoked automatically in reverse order of declaration.
* **Move-only ownership**: Defining `__del__()` on a `struct` (or composing a
  field with `__del__()`) makes the struct **move-only**, preventing implicit
  copies that would cause double-destruction on scope exit.
* **Reassignment & conditional-move drop flags**: Reassigning a live `var`
  binding of a destructible type invokes `__del__()` on the outgoing value
  before storing the replacement. When a binding is moved conditionally inside
  an `if`/`else` or `match` branch, compiler-synthesized stack drop flags
  ensure `__del__()` executes at scope exit if and only if ownership was not
  transferred.
* **No `self` resurrection**: Inside `func __del__()`, `self` is strictly
  non-escaping: returning `self`, storing `self`, or moving out of `self` is
  rejected at compile time so partially destroyed memory never outlives
  teardown.
* **Early returns and loop exits**: The compiler injects destructor calls along
  all early return paths and loop control jumps (`break`, `continue`).
* **Copy elision**: When an instance is returned from a function by value, its
  destructor in the local frame is elided via Return-Value Optimization (RVO).

### Explicit deep copies (`copy` & `__copy__`)

Explicit detached value duplication uses the unary `copy <expr>` expression and
optional `func __copy__()` dunder hook:

```sapphire
struct Token {
  var id: int;
  var gen: int;
}

impl Token {
  func __copy__(): Token {
    return Token { id = self.id, gen = self.gen + 1 };
  }
}

func make_next(t: Token): Token {
  return copy t;
}
```

* **Auto-synthesis**: Plain `struct`s (without `__del__()` and with no ancestor
  defining `__del__()` or custom `__copy__()`) automatically support `copy` when
  all own and inherited fields are copyable. Dynamic collections (`[T]`,
  `[K: V]`), optionals (`T?`), and `Ref<T>` also support `copy` when their
  inner/element/value types are copyable (allocating a fresh `Ref<T>`).
* **Custom `__copy__()` hook**: Must take 0 parameters (`self` is implicitly
  immutable; `static` and `var func` are rejected) and return the enclosing
  struct type. Direct calls (`x.__copy__()`) are rejected. Defining `__copy__()`
  customizes explicit `copy <expr>` duplication (regular `struct`s are never
  implicitly copied on assignment) and allows RAII structs with `__del__()` to
  opt into explicit copying.
* **Inheritance**: If a parent struct defines `__copy__()` or `__del__()`, a
  child struct does not auto-synthesize `copy` and must define its own
  `func __copy__(): Child` if copying is desired.
* **Rejected types**: `copy` is rejected on `proto` instances (use `clone`),
  `SharedRef<T>` (use `.share()`), `Arena`, and `Coroutine<T>`. Reference
  handles (`proto` handles, `WeakRef<T>`) nested inside copied structs or
  collections preserve their identity.
* **Copying plain fields from a `proto`**: Deep-copying a plain `struct` field
  out of an arena-allocated `proto` (`copy enemy.pos`) yields an independent
  stack value that may safely escape the arena scope, provided the copied struct
  contains no `proto` fields. Copying a struct that holds a `proto` field
  preserves that field's arena dependency.

## Enums

Sapphire provides native support for integer-backed and string-backed
enumerations via the `enum` keyword:

```sapphire
enum Direction {
  North,
  East,
  South,
  West,
}

enum DrawMode {
  Fill = "fill",
  Line = "line",
  Default,  // Auto-assigned "Default"
}

enum HttpStatusCode {
  Ok = 200,
  Created = 201,
  BadRequest = 400,
  NotFound = 404,
  InternalError = 500,
}
```

* **Default values**: Integer enum members automatically increment starting at
  `0` unless explicitly assigned.
* **String enums**: Members can be assigned string literals. Subsequent
  unassigned members default to their identifier string.
* **Nominal typing**: Enums introduce named types into scope (`Direction`,
  `DrawMode`).
* **Strict primitive separation**: Implicit conversion to `int` or `String` is
  prohibited. Converting requires explicit static casting (`dir as int`,
  `mode as String`) or fallible conversion (`HttpStatusCode.from(200)`).

## Inheritance, traits, & polymorphism

### Static structural inheritance

Structures can inherit the field layout and methods of one or more parent
structures at compile time:

```sapphire
struct Position {
  var x: float;
  var y: float;
}

impl Position {
  var func move_by(dx: float, dy: float) {
    self.x += dx;
    self.y += dy;
  }
}

struct Health {
  var hp: int = 100;
  var max_hp: int = 100;
}

// Player inlines fields from Position & Health and forwards Position.move_by
struct Player: Position, Health {
  var name: String;
}
```

#### Multi-parent delegation rules

* **Field layout inlining**: Fields from all parent structures are inlined into
  the child structure in order of declaration.
* **Method forwarding**: Inherent methods and trait implementations from parent
  structures are forwarded statically at compile time. Child `impl` blocks may
  override parent methods (and call `Parent.method(self, ...)` via qualified
  ancestor dispatch). Conflicting inherited methods (both inherent and trait)
  across multiple parents produce a compile-time ambiguity error requiring an
  explicit child override.
* **Conflict prevention**: Duplicate field names across parents or between
  parent and child produce a compile-time `SemanticError`.
* **Same-kind inheritance**: `struct` types may only inherit from other
  `struct` types, and `proto` types may only inherit from other `proto` types
  (compose plain `struct`s as fields inside `proto`s instead).
* **Circular inheritance**: Circular struct delegation is strictly forbidden.

#### Constructor chaining & base initializers

When a child struct constructor initializes parents that define `__init__`,
it chains parent initializers using colon syntax on the constructor:

```sapphire
impl Player {
  func __init__(name: String, x: float, y: float, hp: int):
      Transform2D(x = x, y = y),
      Health(max_hp = hp) {
    self.name = name;
  }
}
```

* **Mandatory parent initialization**: If any parent struct defines an
  `__init__` constructor, the child constructor must explicitly chain-initialize
  that parent.
* **No `self` references**: Base initializer argument expressions cannot
  reference `self` (`References to 'self' are not allowed in base initializer
  arguments`).

#### Disallowed up-casting

Sapphire **strictly disallows up-casting** for statically inherited structures
(e.g. `let a: Animal = cat;` or `cat as Animal` is rejected at compile time).

* **Eliminates object slicing**: Child fields are never sliced away.
* **Eliminates method ambiguity**: Dispatches are statically known at compile
  time without vtables or dynamic lookups.
* **Separates concerns**: Static inheritance is strictly for *layout and code
  reuse*. Behavioral polymorphism is offloaded to **traits**.

#### Qualified ancestor static dispatch

Inside an instance method of a child `impl` block, an overriding method can
statically invoke an ancestor's implementation using qualified dispatch:
`Ancestor.method(self, ...)` or `mod.Ancestor.method(self, ...)`, provided
`Ancestor` is a transitive parent of the enclosing struct:

```sapphire
struct Base {
  var hp: int;
}

impl Base {
  var func take_damage(amount: int) {
    self.hp = self.hp - amount;
  }
}

struct Armored: Base {
  var armor: int;
}

impl Armored {
  var func take_damage(amount: int) {
    let reduced = amount - self.armor;
    if reduced > 0 {
      Base.take_damage(self, reduced);
    }
  }
}
```

* **Zero vtables**: The call resolves at compile time to the ancestor's `impl`
  function with `self` passed as the first positional argument.
* **No up-casting**: `let p: Base = self;` and `self as Base` remain rejected,
  and unbound method values such as `let f = Base.take_damage;` are disallowed.
* **Borrow & mutability safety**: Calling a `var func` ancestor method requires
  an enclosing `var func` method and enforces standard call-site reference
  exclusivity on `self`.

#### Syntactic delegation (transparent forwarding)

Under the hood, structural inheritance compiles to **syntactic delegation**
(field composition + generated forwarding methods). This incurs **zero
runtime performance penalty**:
* **Direct static calls**: Calls are resolved at compile time to direct
  branch/jump instructions with zero pointer chasing.
* **Compiler inlining**: Forwarding methods are prime candidates for complete
  inlining, vanishing into zero instruction overhead.
* **Compile-time offset calculation**: Pointer adjustments to sub-objects are
  calculated at compile time.

#### Static struct delegation vs. prototypal delegation

Static struct inheritance should not be confused with runtime
[prototypal state delegation (`proto` and `clone`)](#prototypal-state-delegation-proto-and-clone):

| Aspect | `struct Child: Parent1, Parent2` | `proto` + `clone` |
| :--- | :--- | :--- |
| **When it happens** | Compile time (type-level) | Runtime (instance-level) |
| **What is shared** | Fields **and** inherent/trait methods (static dispatch) | **Data-only** live field values (`__proto__`); methods stay static on the type |
| **Parents** | Multiple parent structs | Single live prototype instance (`__proto__`) |
| **Live updates** | No—each instance owns its own inlined fields | Yes—edits to `base` flow live to unshadowed fields on clones (CoW on nested edits) |
| **Allocation** | Standard owned value (no `Arena` needed) | Must live inside a scoped `Arena` (`in arena`) |

### Traits (compile-time contracts and implicit subtyping)

Traits define behavioral contracts without prescribing physical memory layouts:

```sapphire
trait Actor {
  func update();
}

impl Actor for Cat {
  func update() { /* Cat update */ }
}

impl Actor for Dog {
  func update() { /* Dog update */ }
}

func update_actor(actor: Actor): Actor {
  actor.update();
  return copy actor;
}
```

* **Explicit nominal conformance & transitive inheritance**: Any struct with an
  explicit `impl Trait for Struct` declaration—or inheriting from a parent
  struct that nominally implements the trait (including transitively across
  modules)—is implicitly assignable to targets expecting the trait type or
  `Trait?`.
* **Ownership & copyable implementors**: Trait values are non-implicitly-
  copyable (local bindings create NLL scoped borrows; explicit `copy` duplicates
  trait values). Move-only structs (defining `__del__()` or containing `Ref<T>`,
  `Arena`, or `Coroutine<T>`) cannot implement traits in `v0.1`; use generic
  `<T>` functions for move-only types.
* **Partial trait overrides**: A child struct (`struct Child: Parent`) may
  write an `impl Trait for Child { ... }` block containing *only* the methods
  it overrides; non-overridden methods are satisfied by inherited parent
  implementations (and may still call `Parent.method(self, ...)`).
* **Multi-parent trait conflict resolution**: If `struct Child: Parent1,
  Parent2` inherits conflicting implementations of the same trait method from
  multiple parents, the compiler rejects the ambiguity until `Child`
  explicitly overrides the method in `impl Trait for Child`.
* **Default trait method bodies**: Trait methods may provide a default body
  block (`func on_enter() {}` or `func total(): int { return self.raw(); }`)
  instead of a trailing `;`. Default bodies are type-checked once at the trait
  definition with `self` typed as the trait itself (respecting `var func` vs.
  immutable `func` mutability). Structs implementing the trait inherit any
  default methods they do not override. Overriding a default method must appear
  inside `impl Trait for Struct` (defining the same name in an inherent
  `impl Struct` is a compile-time error). Method resolution follows strict
  precedence: `Child impl Trait` > `Parent impl Trait` > `Trait default`. In
  native AOT compilation, default methods monomorphize per implementing struct
  with zero runtime vtable overhead.
* **Interface erasure**: Values viewed through a trait type can only access
  methods defined on that trait.
* **Generic traits vs. generic trait methods**: Traits themselves may declare
  type parameters (`trait Container<T>`), but individual trait methods cannot
  declare method-level type parameters (`func map<U>(x: U): U;`) in `0.1`;
  parameterize the trait instead (see
  [Generic trait methods](proposals.md#generic-trait-methods)).

### Trait dispatch models & compilation strategies

In the current multi-target transpiler toolchain (Python and Lua), trait
implementations are verified statically at compile time and erased at runtime:
functions accepting trait types (`func render(a: Actor)`) and heterogeneous
trait collections (`[Trait]`) enforce method presence statically and emit direct
calls on underlying instances without runtime boxing or vtable overhead.
Explicit `<T>` generic functions and structs monomorphize at compile time.

For native AOT lowering strategies (such as direct trait monomorphization and
contiguous closed-world trait collections), see
[Roadmap and native backend](roadmap.md).

### Explicit composition (data-oriented design)

Structs can explicitly compose other structs without inheritance, ideal for
Entity-Component-System (ECS) architectures:

```sapphire
struct PhysicsComponent {
  var velocity: Vector2;
  var mass: float;
}

struct Player {
  var physics: PhysicsComponent;
  var health: int;
}
```

## Generics and parametric polymorphism

Sapphire supports zero-overhead parametric polymorphism for structures,
implementation blocks, traits, and functions using angle brackets (`<T, U>`).

### Generic declaration syntax

```sapphire
struct Stack<T> {
  var items: [T];
}

impl Stack<T> {
  var func push(item: T) { /* ... */ }
}

trait Container<T> {
  func get(): T;
}

func identity<T>(item: T): T {
  return item;
}
```

Note: In `v0.1`, specialized concrete `impl` blocks (such as
`impl Stack<int> { ... }`) are not supported; `impl` headers must use the
generic type parameters of the target struct.

### Call-site type inference and explicit arguments

* **Type-argument inference**: Type arguments are contextually inferred from
  arguments: `let x = identity(42);` (inferred as `identity<int>(42)`).
* **Explicit type arguments**: Type arguments can be explicitly specified:
  `let s = Stack<int> { items = [10, 20] };`.

### Compile-time monomorphization

Generics incur zero runtime overhead. During compilation, the compiler tracks
concrete type combinations, monomorphizes generic AST nodes into specialized
concrete definitions, and emits unboxed concrete definitions for each type.

## Memory architecture, arenas, and smart references

Sapphire combines stack allocation, explicit lexical arenas, prototypal state
delegation, and smart references into a unified memory model.

### Stack-first memory model and deterministic RAII

1. **Stack allocation by default**: Standard `struct` instances are allocated
   directly on the stack with deterministic LIFO teardown. Destructors
   (`__del__()`) execute in reverse declaration order upon exiting lexical
   blocks.
2. **RVO value returns**: Structs returned from functions are constructed
   directly in the caller's stack frame via Return-Value Optimization (RVO)
   copy elision, eliding local destructors.
3. **Static use-after-free prevention**: Returning borrowed references to
   local stack structs is rejected at compile time.

### Explicit arena management

For arena-allocated `proto` graphs and dynamic lifecycles, Sapphire provides
explicit lexical arenas instantiated via `Arena()`:

```sapphire
var level_arena = Arena();
let goblin = Enemy { damage = 10, health = 100 } in level_arena;
```

* **Mutable `var` requirement for allocation**: Allocating a `proto` into an
  `Arena` (`Proto { ... } in arena` or `clone base in arena`) mutates the
  arena's bump pointer, and therefore requires a mutable `var` arena binding
  (`var level_arena = Arena();`), a mutable `var a: Arena` parameter, or a
  `var arena: Arena;` struct field accessed on a mutable receiver (`__init__`
  or `var func`). `Arena` itself is move-only.
* **Arena reassignment & move invalidation**: Reassigning a local `var` arena
  (`a = Arena();`) tears down the previous arena and advances `a` to a fresh
  generation; moving an arena (`move a`) transfers ownership out of `a`. Any
  local variable previously backed by that prior arena generation is statically
  invalidated upon subsequent reads. On structs owning a `var arena: Arena;`
  field, reassigning `self.arena` outside `__init__` is prohibited, and the
  `arena` field must be declared before any sibling `proto` fields so LIFO
  field teardown destroys dependent handles before tearing down the `Arena`.
* **Lexical `O(1)` bulk teardown (no `proto.__del__`)**: `proto` types cannot
  define `__del__()` destructors and cannot contain move-only RAII fields
  (`struct`s with `__del__()`, `Ref<T>`, `Arena`, or `Coroutine<T>`). When an
  `Arena` exits scope or is reassigned, all arena-allocated `proto` blocks are
  released together in `O(1)` bulk teardown without running per-proto
  destructors; external OS handles requiring RAII cleanup belong in stack or
  heap `struct`s.
* **The `in` allocation suffix (`proto`-only)**: Only `proto` literal
  allocations (`Proto { ... } in <arena>`) and `clone` expressions
  (`clone base in <arena>`) accept the `in <arena>` suffix. Standard `struct`
  values are always allocated on the stack (or heap-boxed via `Ref<T>` /
  `SharedRef<T>`).

### Prototypal state delegation (`proto` and `clone`)

Prototypal inheritance allows objects to delegate state to other objects at
runtime. Clones dynamically delegate field lookups to their prototype: changes
to the prototype propagate live to clones, while clones can selectively shadow
values.

Prototypal inheritance is opt-in and requires the `proto` keyword:

```sapphire
proto Enemy {
  var damage: int;
  var health: int;
}

impl Enemy {
  static func create(var arena: Arena, damage: int = 10,
                     health: int = 100): Enemy {
    return Enemy { damage = damage, health = health } in arena;
  }
}

func main() {
  var my_arena = Arena();

  // Protos require allocation within an explicit mutable arena
  var base_goblin = Enemy { damage = 10, health = 100 } in my_arena;

  // Or via a static factory accepting `var arena: Arena`
  let scout = Enemy.create(my_arena, damage = 6, health = 40);

  // Clones delegate state live to base_goblin
  let elite_goblin = clone base_goblin {
    self.health = 200;  // Shadowed locally
  };

  print(String.from(scout.damage));         // 6
  print(String.from(elite_goblin.damage));  // 10 (delegated to base_goblin)
  base_goblin.damage = 15;
  print(String.from(elite_goblin.damage));  // 15 (reflected live)
}
```

* **No `__init__` or `__del__` on `proto`**: `proto` types cannot define
  `__init__` constructors (or be instantiated with `Proto(...)` call syntax),
  cannot define `__del__()` destructors, and cannot store move-only RAII
  fields. Create root instances via curly-brace literals
  (`Proto { ... } in arena`) or `static func` factory methods accepting
  `var arena: Arena`.
* **Same-kind inheritance**: A `proto` may only inherit statically from other
  `proto` types (compose plain `struct`s as fields instead).

#### The `__proto__` property

Every `proto` instance exposes a read-only `__proto__` property:
* For instances created via `clone base`, `__proto__` evaluates to `base`
  (typed as optional `T?`).
* For root instances created directly in an arena, `__proto__` evaluates to
  `none`.
* Standard `struct` instances do not possess prototype tables or a `__proto__`
  property.

#### Copy-on-Write (CoW) state isolation and handle aliasing

To prevent unexpected cross-instance mutations, mutating a property or element
along any nested reference path of a cloned `proto` instance (e.g.,
`clone.inv.items[0].dmg = 99`) triggers **recursive path-copying Copy-on-Write
(CoW)**: the runtime lazily wraps nested reads in CoW proxies and, on mutation,
materializes and copies each shared link along the mutated path locally on the
clone, isolating the prototype at arbitrary nesting depth.

Because `proto` handles are implicitly copyable inside their owning `Arena`
(allowing cyclic entity graphs and ergonomic alias handles), two `proto`
variables may refer to the same arena slot. To preserve soundness on native AOT
backends without sacrificing `proto` ergonomics:
* Native AOT codegen must **never** emit LLVM `noalias` attributes on
  `proto`-typed or `proto`-containing `var` parameters.
* Iterating over a collection stored inside a `proto` (such as
  `for child in node.children`) pins the collection's CoW backing buffer for
  the duration of the loop so mutations through an aliased handle cannot
  invalidate the active iterator.

### Smart heap references (`Ref<T>`, `SharedRef<T>`, `WeakRef<T>`)

For long-lived objects, recursive data structures (trees, graphs), or instances
that must outlive lexical scopes, Sapphire provides first-class smart pointers:

* **Unique heap allocation (`Ref<T>`)**: Instantiated via `Ref(value)`.
  Exclusive owner of underlying heap memory. Strictly move-only (`let b = move
  a;`). Bypasses arena escape analysis, allowing instances to be returned
  freely from functions. Mutating the inner payload (`r.field = x` or calling
  `var func` methods) requires `r` to be declared with `var` (`var r =
  Ref(value)`).
* **Shared heap allocation (`SharedRef<T>`)**: Instantiated via `SharedRef(val)`
  or `SharedRef(move r)`. Reference-counted within the current isolate.
  Duplicate handles are created explicitly via `s.share()`. `SharedRef<T>` is
  **deeply immutable**: mutating fields, nested fields, or collections, calling
  `var func` methods, or passing `s` to `var` parameters is rejected at compile
  time (mutable cyclic graphs belong in a lexical `Arena`).
* **Heap self-containment**: Because `Ref<T>` and `SharedRef<T>` can outlive
  any lexical `Arena`, wrapping an arena-allocated `proto` or any value
  transitively holding an `Arena` dependency in `Ref(...)` or `SharedRef(...)`
  is rejected at compile time. Traits are **heap-safe by default** and checked
  locally: standard traits (including host resource handle traits) may be boxed
  in `Ref<T>` / `SharedRef<T>` without annotation, and cannot be implemented by
  a `proto`, an arena-holding struct, or a struct containing function-typed
  fields. To allow `proto` or arena-backed implementors, annotate the trait with
  `@arena_safe`; `@arena_safe` traits cannot be boxed in `Ref<T>` /
  `SharedRef<T>` or escape an arena scope. Unbounded generic type parameters
  remain rejected.
* **Weak observer (`WeakRef<T>`)**: Non-owning reference created via
  `s.downgrade()`. Prevents cycles. Safely upgraded to `SharedRef<T>?` via
  `if let active ?= w.upgrade() { ... }`.
* **Transparent dereferencing**: Member access (`r.field`) and method calls
  (`r.method()`) automatically dereference to the inner value.

### Arena escape analysis and static safety

The compiler enforces static scope-bound and LIFO escape rules for arenas:
* **Scope & same-scope LIFO outlives**: An arena-backed reference (or any
  struct/collection transitively storing one) cannot escape into a binding
  declared in an enclosing (outer) scope. Within the **same** lexical scope,
  if the target binding's type transitively runs a `__del__()` destructor on
  drop, the `Arena` must be declared **prior to** the target binding so
  reverse-declaration LIFO teardown destroys the target before tearing down the
  arena (plain destructor-less handles such as `Enemy?` or `[Enemy]` run no
  user code on drop and may be declared in either order in the same scope).
* **Cross-arena clone outlives**: When cloning into an explicit target arena
  (`clone base in target_arena`), `base`'s arena must outlive `target_arena` so
  live prototype delegation never dangles.
* **Call-site `var` sink & function-return escape**: Passing an inner-arena
  value—or a shorter-lived `Arena` (or struct owning one) itself, such as
  `spawn_into(outer_out, inner_a)`—into a call alongside an outer-scope mutable
  `var` sink capable of holding arena references is rejected at compile time.
  Likewise, returning an arena-backed value derived from a local arena (or
  returned by a helper taking a local `Arena` argument) is rejected.
* **Branch-sensitive resets & collection clearing**: Rebinding an `Arena`
  (`a = Arena();`) invalidates prior references into that arena; outer
  variables must be rebound or cleared (for example, `items.clear()` on a stack
  `Array` or `Map`) before the next arena reset or loop iteration. Arena
  tracking is snapshotted across `if`/`else`, `guard`, and `match` branches so
  resets or moves in one branch do not poison sibling branches.

### Concurrency and thread-isolation model

Sapphire enforces race-free native execution through a **share-nothing isolate**
concurrency model:
* **Thread-local memory & refcounts**: Lexical `Arena`s, non-atomic
  `SharedRef<T>` / `WeakRef<T>` reference counts, copy-on-write collection and
  prototype shadow buffers, `Coroutine<T>` frames, and module-level `var`
  globals are strictly thread-local to a single isolate and are never shared
  directly across OS threads.
* **Message-passing boundaries & transferability**: Concurrency across worker
  isolates uses explicit message passing—deep-copying plain copy values or
  transferring self-contained unique `Ref<T>` payloads across channel
  boundaries—eliminating data races, torn multi-word fat pointers/tagged
  unions, and atomic synchronization overhead on standard `SharedRef<T>` and
  `Arena` operations. A value or `Ref<T>` payload is transferable across an
  isolate boundary (`Send`-like) if and only if it transitively contains no
  `Arena`, `proto`, `SharedRef<T>`, `WeakRef<T>`, `Coroutine<T>`, or escaping
  closure capturing isolate-local state.

## Module system and encapsulation

### Private by default

All top-level declarations (`struct`, `enum`, `trait`, `func`, `let`, `var`)
are **module-private by default** and cannot be accessed outside their defining
file unless explicitly listed in an `export` manifest.

### Explicit export manifest (`export`)

A module defines its public API using an `export` manifest block:

```sapphire
// lib/graphics.sp
import lib.enums;

export {
  Image,
  new_image,
  new_image as create_image,
  enums.DrawMode,
}

struct Image {
  var handle: int;
}

func new_image(path: String): Image {
  return Image { handle = 1 };
}
```

* **Single-block enforcement**: Exactly one `export { ... }` block is permitted
  per file.
* **Top-level placement**: May be placed at the top or bottom of the module.
  Forward references to symbols defined later in the file are fully supported.
* **Aliasing & re-exporting**: Symbols can be exported under aliases using `as`,
  and imported symbols can be re-exported via dot paths.

### Type aliases (`let`)

Module-level immutable `let` bindings may bind a type name or imported type path
as a transparent type alias (for example, `let Vec = math_types.Vector2;` or
`let LocalAlias = MyStruct;`). Type aliases may be exported through
`export { ... }`; mutable `var` type aliases are rejected at compile time.

### Module imports (`import`)

```sapphire
import lib.graphics;
import lib.graphics as gfx;

func main() {
  let img = gfx.new_image("hero.png");
  print(f"Handle: {img.handle}");
}
```

### Transpilation semantics

* **Python target**: `std.*` and `lib.*` imports transpile to native
  `import ...`, while local user modules load via an isolated file-based loader
  (`_sapphire_import_local`) so user filenames (such as `types.sp` or `io.sp`)
  never collide with Python's standard library. Export manifests emit
  `__all__ = [...]`.
* **Lua 5.1 target**: `std.*` and `lib.*` imports transpile to
  `local mod = require(...)`, while local user modules load via an isolated
  loader (`_SP_RT._sapphire_require_local`) so user filenames (such as
  `string.sp` or `table.sp`) never collide with Lua's preloaded standard
  library. Export manifests emit a module table `local _M = {}` and append
  `return _M`.

## Host runtime interoperability and annotations

Sapphire supports native interoperability with scripting host engines (such as
**Love2D** in Lua 5.1 / LuaJIT environments):

### `@extern` (host variable and module binding)

Binds Sapphire variables to external host symbols or host modules provided by
the runtime environment:

```sapphire
@extern
var love: LoveEngine;

@extern("math")
var py_math: PyMath;
```

* **Declaration requirements**: Variable declarations marked with `@extern`
  must specify an explicit type annotation and cannot have an initializer
  expression (`@extern var x = 5;` is rejected).
* **Module import form (`@extern("module.name")`)**: On the Python backend,
  passing a dotted module path emits `import <module.name> as <name>` while
  exposing the binding under the declared Sapphire trait/type.

### `@export` (transpiled symbol renaming)

* **Global callback export**: `@export("love.update") func update(dt: float)`
  emits direct global callback paths (e.g. `function love.update(dt) ... end`).
  Concrete, non-optional mutable container `var` parameters (non-proto `struct`,
  `[T]`, `[K: V]`) are permitted when mutated in place without reassigning the
  parameter binding (for example, `@export("love.conf") func conf(var t:
  LoveConfig)`); primitive, optional, generic, or reassigned `var` parameters
  are rejected because host callers do not supply Sapphire reference boxes.
* **Trait method aliasing**: `@export("native_name")` placed on a trait method
  configures the transpiler to emit `native_name` instead of the Sapphire
  method identifier.

### Trait-based host interfaces and resource handles

External host APIs are defined cleanly using traits:

```sapphire
// Instance methods omit `static` (transpiles to Lua colon syntax)
trait Image {
  func getWidth(): float;
}

// Module functions use `static func` (transpiles to Lua dot syntax)
trait Graphics {
  @export("draw")
  static func drawImageAt(image: Image, x: float = 0.0, y: float = 0.0);

  static func setColor(r: float, g: float, b: float, a: float = 1.0);
  static func rectangle(mode: String, x: float, y: float, w: float, h: float);
}
```

### Live hot-reloading and `@on_reload` lifecycle hook

Sapphire provides development file watching via `sapphire run --dev` (and
`sapphire build --dev`):
* **In-place patching (Lua / Love2D)**: Structures and prototype metatables
  persist across reloads, updating method definitions without resetting
  application state.
* **`@on_reload` hook (Lua / Love2D)**: Functions annotated with `@on_reload`
  are automatically invoked on subsequent reloads of the containing module (not
  on initial module load), after any modified dependency modules have patched
  their export tables in place:
  ```sapphire
  @on_reload
  func handle_reload() {
    print("[Hot Reload] Game state patched successfully!");
  }
  ```
* **Auto-restart (Python & standalone Lua)**: On non-Love2D targets, `--dev`
  incrementally re-transpiles changed `.sp` files and restarts the child
  process automatically.

### Compiler diagnostics, error codes, and semantic lints

`sapphire check` (and `--json` mode) emits structured diagnostics carrying
stable `ErrorCode` identifiers (defined in `sapphire/common/error_codes.py` and
inspectable via `sapphire explain`) alongside non-fatal semantic lint warnings:

* **Double map lookup**: `if`/`guard map.contains(k)` followed by `map[k]` or
  `map.get(k)` (prefer `if let v ?= map.get(k)` or `guard let v ?= map.get(k)`).
* **Discarded optional result**: Expression statements returning `T?` whose
  value is silently ignored (suppressible with `let _ = ...;`; `.pop()`,
  `.remove()`, and `Coroutine.step()` are intentionally exempt).
* **Coalesce-copy-and-writeback**: `var row = map.get(k) ?? {}; ... map[k] =
  row;` (prefer `if var row ?= map.get(k)`).
* **Unaliased copy-out and write-back**: `var p = copy slot; ... slot = p;`
  (prefer direct mutation or a scoped mutable borrow).
* **Allocating `.keys()` / `.values()` loops**: `for k in map.keys()` or
  `for v in map.values()` without mutating `map` (prefer `for k, _ in map` or
  `for _, v in map`).
* **Non-fatal test size check before indexing**: `expect_eq(arr.size(), ...)` /
  `expect_true(!arr.empty())` before indexing `arr[i]` in tests (prefer fatal
  `assert_*` so out-of-bounds indexing does not crash after a soft failure).
* **Unidiomatic testing equality assertions**: `assert_true(a == b)` or
  `expect_false(x == none)` in `std.testing` (prefer `*_eq`, `*_ne`, `*_none`,
  or `*_not_none`).

## Normative vs. backend-defined semantics

Sapphire targets Python, Lua 5.1 / LuaJIT, and a future native AOT / LLVM
backend (see [docs/roadmap.md](roadmap.md#why-code-written-today-stays-portable)
for portability details). To keep programs predictable across targets, this
specification distinguishes **normative guarantees** (required identically on
every backend) from **backend-defined behaviors** (which may vary by host
runtime).

### Normative guarantees

Every conforming Sapphire backend must implement the following identically:

* **Integer `/` and `%`**: Both truncate toward zero so
  `(a / b) * b + (a % b) == a` holds for all signed operands. Division or
  remainder by `0` raises a runtime panic.
* **Signed `i64` arithmetic overflow (native AOT)**: On fixed-width 64-bit
  signed `i64` backends, overflow on `+`, `-`, `*`, unary `-`,
  `INT64_MIN / -1`, `INT64_MIN % -1`, and `math.abs(INT64_MIN)` raises a
  deterministic runtime panic and is never undefined behavior.
* **Floating-point `/`, `%`, `as int`, `math.ceil`, and `math.floor`**: `/` and
  `%` follow IEEE-754 (`1.0 / 0.0 -> +inf`, `-1.0 / 0.0 -> -inf`,
  `0.0 / 0.0 -> NaN`, `x % 0.0 -> NaN`, truncated remainder matching `fmod`).
  Converting a non-finite `float` (`NaN`, `±inf`) or any finite `float` outside
  signed 64-bit integer range `[-2^63, 2^63 - 1]` (i.e.,
  `n < -9223372036854775808.0` or `n >= 9223372036854775808.0`) via `as int`,
  `math.ceil`, or `math.floor` raises a runtime panic on all backends.
* **`NaN` comparisons and sorting**: `NaN != NaN` is `true` and ordered
  comparisons (`<`, `<=`, `>`, `>=`) with `NaN` evaluate to `false`. Default
  `Array.sort()` uses a canonical total order placing `NaN` strictly after
  `+inf` (last when ascending, first when descending).
* **Strict string concatenation**: `+` and `+=` concatenate strings only when
  both operands have type `String`; non-`String` formatting requires `f"..."` or
  `String.from(...)`.
* **Implicit zero-defaults**: Omitted struct fields and uninitialized local
  variables of type `int` (`0`), `float` (`0.0`), `bool` (`false`), `String`
  (`""`), and `T?` (`none`) initialize deterministically to their zero value.
* **Nested optionals (`T??`) vs. optional chaining (`?.`)**: `?.` flattens
  chained optional accesses, whereas `[K: V?].get(k)`, `[T?].get(i)` / `.pop()`
  / `.remove(i)`, `Coroutine<T?>.step()`, and explicit `T??` bindings preserve
  nesting so an absent outer `none` is distinct from a present outer value
  wrapping an inner `none`.
* **Evaluation order**: Function arguments (including reordered named
  arguments), binary operands, collection literals, struct initializers (in
  source field order), multi-variable assignments (`a, b = f(), g()`), and
  subscript assignments (`arr[i()] = val()`) evaluate strictly left-to-right.
* **Deterministic teardown & CoW isolation**: Struct `__del__` destructors and
  lexical `Arena`s run in reverse declaration (LIFO) order on every scope exit
  (with `O(1)` bulk arena release and no `proto.__del__()`), and nested
  mutations on cloned `proto` instances trigger recursive path-copying CoW.
* **Modular `@arena_safe` traits**: Traits are heap-safe by default; only
  `@arena_safe` traits may be implemented by `proto` or arena-holding structs,
  and `@arena_safe` traits cannot be boxed in `Ref<T>` / `SharedRef<T>`.

### Backend-defined behaviors

The following properties depend on the target runtime and should not be relied
upon for cross-backend determinism:

* **Integer width and host overflow**: Python uses arbitrary-precision integers;
  Lua 5.1 / LuaJIT stores numbers as IEEE-754 64-bit floats (exact integer
  precision up to `2^53`); native LLVM targets 64-bit signed `i64` with checked
  overflow panics (never UB).
* **Map iteration order**: Iteration order over `[K: V]` maps (`for k, v in m`,
  `m.keys()`, `m.values()`) is unspecified (insertion-ordered in Python 3.7+,
  hash-bucket order in Lua 5.1 / LuaJIT).
* **Float-to-string formatting**: Minor formatting differences such as `-0.0`
  rendering or trailing precision digits in `f"{x}"` / `String.from(x)` follow
  the host runtime.
* **Call stack limits**: Maximum recursion depth before stack overflow depends
  on the host VM or OS stack size.
* **Host interop (`@extern`)**: Behavior of `@extern` declarations and native
  host objects (e.g., Love2D resources) is defined by the host runtime.

### Native AOT UB-prevention guarantees

To ensure safe Sapphire code never encounters C/C++-style undefined behavior
when lowered by the planned Phase 2 native Rust/LLVM backend:

* **Infinite pure loops are not UB**: Side-effect-free infinite loops (such as
  `while true {}`) are well-defined non-termination, never undefined behavior;
  native LLVM codegen must opt out of LLVM's `mustprogress` forward-progress
  assumption.
* **Deterministic stack-overflow abort**: Unbounded recursion must abort
  deterministically via stack probes or guard pages rather than silently
  corrupting adjacent stack memory.
* **Explicit trusted ABI boundaries**: `@extern` native FFI declarations and
  native `--dev` hot-reload patching constitute explicit trusted ABI boundaries
  outside Sapphire's safe subset; native FFI and layout hot-reload tooling must
  validate or isolate ABI contracts explicitly.

## Compiler pipeline & toolchain architecture

### Source map generation & runtime stack trace demangling

When transpiling Sapphire code, the compiler tracks AST node position metadata
to generate source-map sidecars and runtime demanglers:

1. **Standard V3 source maps (`.lua.map`)**: Generated using Base64 VLQ encoding
   with embedded `sourcesContent` strings for IDE debugging.
2. **Runtime stack-trace demangling**: Embedded `_SP_LINE_MAP` lookup tables
   pair generated line numbers with original Sapphire lines and snippets.
3. **Love2D error-handler hook**: Intercepts uncaught runtime errors and
   translates host call stacks into original `.sp` filenames and line numbers on
   terminal logs and graphical crash screens.

## Architectural design decisions & trade-offs

### Isolating and minimizing virtual method tables (vtables)

Traditional object-oriented languages rely on virtual method tables (vtables)
for all dynamic dispatch, introducing pointer-chasing overhead (`this -> vptr
-> vtable -> func`) and inhibiting cross-module inlining.

Sapphire avoids vtables in standard operations:
* **Zero-vtable structural inheritance**: Struct inheritance is treated as
  compile-time syntactic delegation (composition + forwarding).
* **Compile-time trait contracts**: Behavioral polymorphism is statically
  verified at compile time and erased at runtime in the multi-target transpiler.
* **Data-only prototypal delegation**: Dynamic delegation (`clone`) delegates
  data fields in an `Arena`. Methods remain statically dispatched.

### Avoiding physical inheritance layouts

Flat physical inheritance forces parent and child fields together into a single
contiguous block, introducing:
* **Cache-line pollution**: Reading a subset of fields in data-oriented loops
  pulls in unrelated inherited fields.
* **Layout rigidity**: Rigid hierarchies prevent compilers from reordering
  fields across structures to minimize padding.
* **Tight coupling**: Modifying a base struct invalidates layout offsets across
  all descendants.

Sapphire decouples ergonomic structural inheritance from physical memory
representation via syntactic delegation and monomorphized traits.

### Avoiding throwable exceptions

Traditional exception mechanisms (`try`/`catch`/`throw`) introduce hidden
control-flow jumps and expensive stack-unwinding machinery. Sapphire omits
throwable exceptions in favor of:
* **Explicit fallibility**: Functions express fallibility in signatures using
  optionals (`T?`) or multiple return values (`T, bool`).
* **Deterministic performance**: Eliminating exception unwinding runtime
  machinery ensures predictable CPU execution paths.
* **Exhaustive error handling**: Combining enums with `match` expressions
  allows the compiler to enforce that all error variants are handled.
* **Resource safety without `finally`**: Lexical RAII and arena destruction
  guarantee that resources are automatically cleaned up on scope exit.
* **Fail-fast panics for contract violations**: While user code cannot throw or
  catch exceptions, unrecoverable runtime contract violations (such as
  out-of-bounds indexing, division by zero, non-finite float-to-`int`
  conversions, or invalid arguments to non-optional standard-library functions
  like `math.ceil`/`floor`, `os.set_env`, and `time.sleep`) halt immediately via
  a runtime panic, consistent with systems languages such as Rust.

### Module-level and construction-contract encapsulation

Rather than fine-grained access modifier keywords (`public`, `private`),
Sapphire relies on:
* **Single encapsulation boundary**: Visibility is defined at the file/module
  level using `export { ... }`.
* **Construction-contract safety**: Invariants are protected through
  constructors. Structs declaring `__init__` restrict field mutations outside
  their defining module, requiring mutations to invoke explicit methods.

### Anonymous tuples vs. lightweight named structs

Sapphire intentionally omits general-purpose anonymous tuple types
(`(int, String, bool)`) in favor of:
1. **Multiple return values for function returns**: `func pos(): float, float`
   destructured immediately at call sites via `let x, y = pos();`.
2. **Lightweight named structs for persistent compound data**: Defining a
   dedicated `struct Point { var x: float; var y: float; }`.

Unnamed positional elements (`tuple[0]`) degrade code readability and introduce
fragile indexing assumptions across refactors. Because Sapphire structs compile
to zero-cost contiguous memory, named structs provide superior clarity with
zero performance penalty.

### Eliminating dual-entry semantics in favor of explicit entry points

Early iterations of scripting languages often allow arbitrary procedural
statements at the root of a file alongside declarations. Sapphire explicitly
rejects this dual-entry pattern:
* **Elimination of import-time side effects**: Modules that execute procedural
  statements on import cause subtle ordering bugs, hidden global mutations, and
  unintended network or filesystem I/O during compilation or dependency-loading.
* **Deterministic static initialization**: Module-level variables are restricted
  to compile-time constant expressions. This prevents static initialization
  order fiascos where the value of a global depends on the arbitrary order of
  imported modules.
* **AOT and JIT compiler optimization**: Explicit entry points (`func main()`,
  test blocks, or engine callbacks) give the compiler unambiguous call graphs.
  Ahead-of-time (AOT) dead-code elimination, whole-program optimization, and
  deterministic runtime startup sequences require modules to be purely
  declarative.
* **Isolation of mutable state**: File-private mutable state (`var`) initialized
  with constant expressions cannot be exported across modules, preventing
  spooky action-at-a-distance and data races across compilation units.

### Post-0.1 language proposals

This specification documents only implemented `0.1.x` semantics. For evaluated
post-`0.1` language proposals and unimplemented features, see
[Language proposals and design decisions](proposals.md).
