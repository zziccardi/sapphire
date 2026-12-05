# Sapphire vs. Python

This document compares **Sapphire** and **Python** as programming languages,
examining how their type systems, mutability models, object architectures,
error handling, and memory semantics differ—and how Sapphire pairs Python-like
readability with compile-time safety.

## 1. Overview and design philosophy

Python is widely loved for its readability, low syntactic ceremony, and rapid
prototyping workflow. Sapphire deliberately adopts several of Python's most
ergonomic touches—including f-strings, `__init__` constructors, named and
default arguments, and clean control flow—and transpiles directly to readable
Python today alongside Lua, with a native compiler on the roadmap.

As Python codebases grow, however, dynamic execution introduces recurring
friction points:

* **Optional, unenforced typing**: Type hints (`str | None`, `list[int]`) are
  metadata ignored by the runtime unless external checkers (`mypy`, `pyright`)
  are configured and kept in sync—and untyped boundaries still leak `None` or
  wrong types at runtime.
* **Pervasive mutable aliasing**: Lists, dicts, and class instances pass by
  mutable reference everywhere, making it impossible to tell from a function
  signature whether a call mutates its arguments.
* **Hidden exception control flow**: Any function call can `raise` an
  undocumented exception and unwind the stack, turning error paths invisible at
  call sites.
* **Non-deterministic finalization**: Reference counting plus cyclic garbage
  collection makes `__del__` timing unpredictable, requiring `with` context
  managers for deterministic resource cleanup.

Sapphire preserves Python's approachable surface while moving type checking,
null safety, mutability contracts, **Scope-Bound Exclusivity**, and
deterministic cleanup to **compile time**.

## 2. Detailed language comparison

### 2.1 Static types and null safety vs. dynamic typing and `None`

In Python, type annotations are optional and unenforced at runtime. Passing
`None` where an object is expected—or mistyping an attribute name—produces a
runtime `AttributeError` or `TypeError` only when that branch executes.

Sapphire enforces static types with local type inference and first-class
optionals (`T?`). Values cannot be empty unless explicitly marked optional, and
optionals must be unwrapped safely via `guard let ?=`, `if let ?=`, `?.`, or
`??` ([docs/SPEC.md (Optionals and Null Safety)](SPEC.md#optionals-and-null-safety)):

```python
# Python: Type hints are optional and unchecked at runtime
from dataclasses import dataclass

@dataclass
class User:
    name: str
    email: str | None
    active: bool

def active_email(users: dict[str, User], user_id: str) -> str:
    user = users.get(user_id)
    if user is None or not user.active or user.email is None:
        return "unknown"
    return user.email
```

```sapphire
// Sapphire: Compile-time null safety with guard promotion and ??
struct User {
  let name: String;
  let email: String?;
  var active: bool;
}

func active_email(users: [String: User], user_id: String): String {
  guard let user ?= users.get(user_id); user.active else {
    return "unknown";
  }
  return user.email ?? "unknown";
}
```

### 2.2 Explicit mutability and Scope-Bound Exclusivity vs. shared references

In Python, every mutable object (`list`, `dict`, class instance) is passed by
mutable reference. Nothing in a signature distinguishes a read-only helper from
one that mutates its input, mutating a collection during iteration causes
subtle bugs or `RuntimeError`, and default mutable arguments (`def f(xs=[]):`)
share state across calls.

In Sapphire:

* **Constant reference by default**: Non-primitive parameters (`struct`,
  `Array`, `Map`, `String`, `proto`) pass by read-only reference without
  pointer syntax
  ([docs/SPEC.md (Calling Conventions)](SPEC.md#calling-conventions-vs-storage-semantics)).
* **Explicit mutation contracts**: Functions that modify an argument must mark
  the parameter `var`, and mutating methods must be declared `var func`.
  Callers cannot pass `let` bindings to `var` parameters.
* **Scope-Bound Exclusivity**: The compiler rejects aliasing conflicts at call
  sites (such as passing the same mutable variable to two conflicting
  parameters or `items.push(items[0])`) and freezes collections during `for-in`
  and `.map()`/`.filter()` iteration
  ([docs/SPEC.md (Scope-Bound Aliasing Rules)](SPEC.md#scope-bound-aliasing-rules-call-site-reference-exclusivity)).
* **No accidental shared copies**: Local bindings create NLL-checked scoped
  borrows, and independent duplicates require explicit `copy`
  ([docs/SPEC.md (Variable Bindings)](SPEC.md#variable-bindings-let-and-var)).

```python
# Python: Unclear from the signature which argument is mutated;
# resolve_duel(unit, unit) silently aliases both parameters.
def resolve_duel(attacker, defender):
    defender.hp -= attacker.atk
```

```sapphire
// Sapphire: Mutation is explicit in the signature and aliasing is rejected
struct Unit {
  var hp: int;
  let atk: int;
}

func resolve_duel(attacker: Unit, var defender: Unit) {
  defender.hp -= attacker.atk;
}

func main() {
  let hero = Unit { hp = 100, atk = 18 };
  var slime = Unit { hp = 40, atk = 5 };
  resolve_duel(hero, slime);
  // resolve_duel(slime, slime);  // Compile-time aliasing error
}
```

### 2.3 Structs, syntactic delegation, and traits vs. dynamic classes

Python classes store fields in per-instance `__dict__` hash maps by default
(unless opting into `__slots__`), resolve methods dynamically via the runtime
MRO, allow runtime monkey-patching, and rely on duck typing (`typing.Protocol`
is checked only by external tools).

Sapphire separates **data layout**, **static code reuse**, **behavioral
polymorphism**, and **opt-in dynamic prototypes** into explicit constructs:

1. **Flat structs and syntactic delegation**: `struct Child: Parent1, Parent2`
   inlines parent fields and auto-forwards methods statically at compile time
   with zero vtables and no struct up-casting or object slicing
   ([docs/SPEC.md (Static Structural Inheritance)](SPEC.md#static-structural-inheritance)).
2. **Compile-time traits**: `trait Serializable` enforces contracts at compile
   time and dispatches statically via monomorphization or closed tagged unions
   for `[Trait]` collections, isolating vtables to explicit `Dynamic<Trait>`
   boundaries
   ([docs/SPEC.md (Traits)](SPEC.md#traits-compile-time-contracts-and-implicit-subtyping)).
3. **Opt-in prototypes (`proto` and `clone`)**: When you want dynamic template
   delegation, `proto` provides typed field delegation inside a lexical `Arena`
   with automatic **Copy-on-Write (CoW)** isolation on nested mutations
   ([docs/SPEC.md (Prototypal State Delegation)](SPEC.md#prototypal-state-delegation-proto-and-clone)).

```python
# Python: Dynamic class hierarchy with runtime attribute lookup and MRO
class Health:
    def __init__(self, hp: int = 100) -> None:
        self.hp = hp

    def take_damage(self, amount: int) -> None:
        self.hp -= amount

class Boss(Health):
    def __init__(self, hp: int = 500, phase: int = 1) -> None:
        super().__init__(hp)
        self.phase = phase
```

```sapphire
// Sapphire: Syntactic delegation with static dispatch and zero vtables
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

func main() {
  var boss = Boss { hp = 500, phase = 1 };
  boss.take_damage(amount = 25);
}
```

### 2.4 Error handling: explicit fallibility vs. exceptions

Python embraces EAFP ("Easier to Ask for Forgiveness than Permission") using
`try`/`except`/`raise`. Because exceptions are not part of a function's static
type signature, callers can easily miss failure modes, and stack unwinding
introduces non-local control flow.

Sapphire omits throwable exceptions entirely
([docs/SPEC.md (Avoiding Throwable Exceptions)](SPEC.md#avoiding-throwable-exceptions)).
Fallible operations encode failure in their return types—via optionals (`T?`),
multiple return values (`T, bool`), or `enum`s with exhaustive `match`—keeping
control flow local and explicit:

```python
# Python: Exceptions unwind the stack via non-local control flow
def parse_port(raw: str) -> int:
    value = int(raw)
    if not (1 <= value <= 65535):
        raise ValueError("port out of range")
    return value

try:
    port = parse_port("8080")
except ValueError:
    port = 80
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

### 2.5 Memory model and deterministic cleanup vs. reference counting and GC

Python manages all objects on a reference-counted heap backed by a cyclic
garbage collector. Because `__del__` finalizers run at unpredictable times (and
can be delayed or skipped during cycles or shutdown), deterministic cleanup
requires explicit `with` context managers (`__enter__`/`__exit__`).

Sapphire uses a stack-first, lifetime-annotation-free memory model with
deterministic teardown
([docs/SPEC.md (Memory Architecture)](SPEC.md#memory-architecture-arenas-and-smart-references)):

* **Deterministic LIFO RAII**: Structs defining `func __del__()` run their
  destructors automatically in reverse declaration order on lexical scope exit,
  `return`, `break`, or `continue`—no `with` blocks required
  ([docs/SPEC.md (Deterministic Destructors)](SPEC.md#deterministic-destructors-__del__)).
* **Lexical `Arena`s**: Dynamic `proto` graphs allocate inside a mutable
  `Arena` and are bulk-reclaimed at scope exit, with compile-time escape checks
  preventing dangling references.
* **Explicit heap smart references**: When data must outlive a lexical scope,
  `Ref<T>` provides move-only unique ownership and `SharedRef<T>` /
  `WeakRef<T>` provide deeply immutable shared ownership without reference
  cycles or hidden atomic refcounting.

```python
# Python: Context manager required for deterministic cleanup
with open("save.dat", "w") as handle:
    handle.write("ready")
```

```sapphire
// Sapphire: Deterministic LIFO __del__() on lexical block exit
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

### 2.6 Generators and coroutines

Python generators (`yield`, `next()`) are dynamically typed and terminate by
raising `StopIteration`.

Sapphire provides statically typed stackless coroutines (`Coroutine<T>` and
`Coroutine<void>`) stepped explicitly via `.step(): T?`, `.is_done()`, and
`.reset()`. The compiler statically ensures that move-only RAII resources and
escaping stack borrows cannot dangle across a `yield` suspension point
([docs/SPEC.md (Coroutines)](SPEC.md#coroutines-coroutinet)):

```python
# Python: Dynamically typed generator signaling end via StopIteration
def countdown(n: int):
    while n > 0:
        yield n
        n -= 1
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

### 2.7 Module encapsulation and API ergonomics

Sapphire shares Python's emphasis on readable call sites—f-strings
(`f"Score: {score}"`), named arguments (`move_by(dx = 4, dy = -2)`), default
parameter values, and multiple return values—while tightening module
boundaries:

* **Private by default**: Python relies on leading underscores (`_helper`) and
  convention (`__all__`), neither of which prevents external access. Sapphire
  keeps all module declarations private unless listed in a single explicit
  `export { ... }` manifest, and forbids exporting mutable module-level `var`
  globals
  ([docs/SPEC.md (Module System)](SPEC.md#module-system-and-encapsulation)).
* **No import-time side effects**: Executable procedural statements are
  disallowed at module scope; programs enter cleanly through `func main()`.
* **Construction-contract encapsulation**: Structs with an `__init__`
  constructor allow external reads but lock field mutations to `var func`
  methods in the defining module
  ([docs/SPEC.md (Member Encapsulation)](SPEC.md#member-encapsulation-via-construction-contract)).

## 3. Explicit trade-offs: what Sapphire gives up vs. Python

Sapphire intentionally trades some of Python's dynamic flexibility for static
guarantees and runtime predictability:

| Dimension | Python | Sapphire | Rationale / concession in Sapphire |
| :--- | :--- | :--- | :--- |
| **Ecosystem and stdlib** | Vast PyPI ecosystem and batteries-included standard library (data science, ML, web, async). | Focused standard library plus `@extern`/`@export` host interop. | **Trade-off:** Sapphire does not try to replace PyPI. In exchange, it stays compact and interoperates with host runtimes. |
| **Dynamic metaprogramming** | Runtime `eval`, metaclasses, decorators, monkey-patching, and arbitrary reflection. | Static compile-time types, generics, and explicit traits. | **Trade-off:** Runtime code generation and attribute injection are disallowed. In exchange, refactoring, IDE tooling, and performance are predictable. |
| **Interactive REPL** | First-class interactive REPL and notebook workflows. | File-based compilation, `sapphire check`, and `--dev` live hot-reloading. | **Trade-off:** No ad-hoc expression REPL. In exchange, module invariants and full type checking hold across every run. |
| **Untyped scripting** | Zero type annotations needed for quick throwaway scripts. | Static types required on function signatures and struct fields (inferred locally). | **Trade-off:** Slightly more upfront ceremony on function signatures. In exchange, entire classes of `None` and type bugs disappear at compile time. |
| **Runtime maturity** | Decades of CPython, PyPy, and C-extension maturity. | Transpiles to Python and Lua today; native AOT/LLVM backend on the roadmap. | **Trade-off:** Sapphire prioritizes language stability and fast iteration while its native compiler matures. |

## 4. Feature summary matrix

| Feature | Python | Sapphire |
| :--- | :--- | :--- |
| **Type checking** | Dynamic (optional external type hints) | Static (compile-time) with local inference |
| **Null handling** | Pervasive `None` (`AttributeError` at runtime) | Explicit `T?`, `none`, `guard ?=`, `?.`, `??` |
| **Mutability** | Mutable references everywhere | Const-ref default, explicit `var` and `var func` |
| **Aliasing safety** | Unchecked at compile time | Scope-Bound Exclusivity and iteration freezes |
| **Object model** | Dynamic classes (`__dict__`, MRO) | Flat `struct` delegation, `trait`s, opt-in `proto` |
| **Error handling** | Throwable exceptions (`try`/`except`/`raise`) | Optionals (`T?`), multi-returns, exhaustive `match` |
| **Memory and cleanup** | Reference counting + cyclic GC + `with` | Stack-first LIFO RAII (`__del__`) and lexical `Arena`s |
| **Coroutines** | Dynamic generators (`yield`, `StopIteration`) | Statically typed `Coroutine<T>` with `.step(): T?` |
| **Encapsulation** | Naming conventions (`_name`, `__all__`) | Private by default, `export { ... }`, `__init__` write lock |
| **String formatting** | F-strings (`f"{x}"`) | F-strings (`f"{x}"`) |
| **Function arguments** | Positional, named, and default arguments | Positional, named, and default arguments |

## 5. When to choose which

* **Choose Python** when you need interactive notebooks, data science or ML
  libraries, rapid throwaway automation, or direct access to the PyPI
  ecosystem.
* **Choose Sapphire** when you want Python-like readability—f-strings, named
  arguments, and clean syntax—backed by compile-time type and null safety,
  explicit mutability, Scope-Bound Exclusivity, deterministic RAII cleanup, and
  clean compilation to Python, Lua, and future native targets.
