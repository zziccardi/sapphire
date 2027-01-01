# Distinctive language and compiler internals

Most of Sapphire's day-to-day ergonomics deliberately build on proven
programming-language mechanisms: second-class borrows in the lineage of Swift
and Hylo, deterministic RAII from C++ and Rust, structural composition from Go,
and readable scripting syntax from Python and Lua.

What makes Sapphire technically unusual lies at the **intersections** of those
mechanisms—where live prototypal delegation meets zero-GC static memory safety,
where a lifetime-annotation-free borrow checker pushes for higher precision
without new syntax, and where one strict systems specification compiles cleanly
to both a tracing JIT (LuaJIT 2.1) and native LLVM 18.

This document collects the concrete static analyses, MIR transforms, native
runtime layouts, and lowering passes behind those distinctive parts of the
compiler. For the high-level language rationale, see
[Core design ideas](design.md).

## Statically safe CoW prototypes in lexical arenas

Prototypal delegation (as in Self, JavaScript, and Lua) has historically lived
inside dynamically typed, garbage-collected runtimes. Bringing live
parent-chain delegation (`proto` / `clone`) into a statically typed, zero-GC,
LLVM-compiled language introduces three interlocking challenges: preventing
hidden aliasing across prototype chains, preventing dangling parent pointers
without lifetime annotations, and tearing down partially shadowed fields
deterministically.

### Directional prototype lineage exclusivity

When `elite` is cloned from `base`, any field that `elite` has not locally
shadowed reads **live** through its parent pointer to `base`. That creates an
aliasing channel between two syntactically distinct variables: if a function
receives `var base` and `elite` in the same call, mutating `base.speed` inside
the callee silently mutates `elite.speed` while `elite` is borrowed read-only—
violating borrow exclusivity and invalidating LLVM `readonly` / `noalias`
assumptions.

Sapphire resolves this statically with **directional prototype-lineage
exclusivity**:

* **Ancestor mutation while borrowing a descendant is rejected**
  (`E_BORROW_ALIAS`): mutably borrowing `base` while any known `clone`
  descendant `elite` is borrowed (immutably or mutably) in the same call fails
  at compile time.
* **Descendant mutation while reading an ancestor is allowed**: mutably
  borrowing `elite` while reading `base` is sound, because Copy-on-Write (CoW)
  shadows writes locally on `elite` without modifying `base`.

```sapphire
struct Stats {
  var speed: float = 4.0;
  var armor: int = 2;
}

proto Goblin {
  var stats: Stats;
  var health: int = 50;
}

func buff_and_compare(var target: Goblin, reference: Goblin): float {
  target.stats.armor += 5;
  return target.stats.speed - reference.stats.speed;
}

func main() {
  var arena = Arena();
  var base = Goblin { stats = Stats {} } in arena;
  var elite = clone base {
    self.health = 150;
  };

  // Live delegation: unshadowed `base.stats.speed` flows to `elite`.
  base.stats.speed = 5.5;

  // Allowed: mutating `elite` triggers CoW isolation; `base` is untouched.
  let diff = buff_and_compare(target = elite, reference = base);
  print(f"diff={diff}, base={base.stats.armor}, elite={elite.stats.armor}");

  // Rejected with E_BORROW_ALIAS (ancestor mutated while descendant borrowed):
  // buff_and_compare(target = base, reference = elite);
}
```

Inside the semantic analyzer, [`_ProtoAncestorsWalker`](../sapphire/semantics/borrow_checker.py)
tracks transitive prototype ancestor names through variables, struct fields,
arrays, maps, conditionals, and `match` expressions. During call-site aliasing
validation (`BorrowChecker._check_borrow_conflicts` and
`_check_inline_rvalue_proto_conflicts`), the checker rejects both direct
variable pairs (`(var base, elite)`) and inline rvalues carrying a cloned
descendant (such as `[elite]` or `clone base { ... }`) passed alongside a
mutable borrow of `base`.

### Static arena generation tracking for loop resets

Every `proto` instance lives inside an explicit lexical `Arena`, and clones
inherit a parent pointer that must never outlive the parent's arena. Standard
lexical-scope and LIFO declaration-order checks handle nested blocks, but game
and simulation loops also need to **reset** a per-frame arena
(`frame_arena = Arena();`) without introducing region parameters (`'arena`).

[`arena_deps.py`](../sapphire/semantics/arena_deps.py) and
[`arena_escape.py`](../sapphire/semantics/arena_escape.py) solve this by
tagging every inferred arena dependency with a compile-time
`ArenaDepEntry(name, arena_generation, sym)`:

* Each `Arena` binding starts at generation `0`. Reassigning or resetting
  `frame_arena = Arena();` increments its static `arena_generation`.
* Assigning, returning, or dereferencing a `proto` (or a container/struct
  holding one) checks that every referenced arena still has the same
  generation and has not been moved; stale handles from a prior generation fail
  with `E_ARENA_ESCAPE`.
* Clearing or rebinding outer containers (`items.clear()`) before resetting
  `frame_arena` drops the old generation dependency, letting frame arenas reset
  cleanly in loops.
* Structs that own both an `Arena` field (declared first for LIFO drop order)
  and `proto` fields allocated in that arena track internal dependencies with a
  `_SELF_OWNED_SENTINEL`; moving or returning the struct remaps that sentinel
  onto the destination binding's generation so self-contained arena structs can
  move safely across scopes without `Pin` or lifetime annotations.

### Native SpProto layout and shadowed-only LIFO teardown

On the Stage 1 native LLVM backend,
[`compiler/sapphire-runtime/proto.rs`](../compiler/sapphire-runtime/proto.rs)
compiles live prototype chains and CoW into a zero-GC, bump-allocated C-ABI
representation verified under `cargo miri`:

```text
SpArena chunk (bump-allocated)
+---------------------------------------------------------------+
| SpProtoHeader                                                 |
|   parent: *mut SpProtoHeader      (null for root instances)   |
|   owning_arena: *mut SpArena      (default target for clone)  |
|   desc: *const SpProtoDesc        (static .rodata field table)|
|   shadow_mask: u64                (inline bitset, fields 0..63)|
|   shadow_extra: *mut u64          (arena overflow bitset >63) |
|   shadow_extra_words: u32                                     |
+---------------------------------------------------------------+
| Aligned inline payload (flattened proto fields)               |
+---------------------------------------------------------------+
```

Five runtime operations keep allocation, reads, writes, and teardown minimal:

1. **Root allocation (`sp_proto_alloc`):** Bump-allocates `[SpProtoHeader |
   payload]` in `arena`, copies `init_payload`, sets all shadow bits to `1`,
   and registers `sp_proto_drop_thunk` on `arena` only if `desc.has_any_drop`
   or `desc.user_dtor` is present.
2. **`O(1)` cloning (`sp_proto_clone`):** Bump-allocates the block in
   `target_arena` (defaulting to `parent.owning_arena`) with `shadow_mask = 0`
   and zero payload copies—unshadowed payload bytes stay untouched until a
   field is written.
3. **Live delegated reads (`sp_proto_field_ptr_const`):** Tests the field's
   shadow bit and walks `parent` on miss until a shadowed ancestor (or root) is
   found, returning a direct pointer into that ancestor's payload.
4. **Lazy CoW mutation (`sp_proto_field_ptr_mut` and `sp_proto_set_field`):**
   Mutable borrows of an unshadowed field copy the ancestor's current bytes
   into the clone's local slot, invoke `SpTypeDesc::retain_elem` to bump nested
   RC handles (`String`, CoW `[T]`/`[K: V]`, `SharedRef`), and set the shadow
   bit. Direct overwrites (`sp_proto_set_field`) avoid copying from the parent
   altogether and stage any previously shadowed value into an
   `AlignedStagingBuf` before installing `new_val` and calling `release_elem`—
   keeping self-overwrite and reentrant drops memory-safe.
5. **Partial shadowed-only LIFO teardown (`sp_proto_drop_thunk`):** When the
   owning `SpArena` resets or drops, it runs registered drop thunks in LIFO
   order. Each thunk iterates fields in reverse index order and calls
   `release_elem` **only** for fields whose shadow bit is `1`, preventing
   double-drops of inherited parent fields while freeing all locally shadowed
   RC handles before reclaiming the bump chunks in `O(1)`.

## Precision in the lifetime-annotation-free borrow checker

Because Sapphire omits first-class reference types (`&'a T` / `T&`), borrows
are **second-class** (local bindings, parameters, optional unwraps, and
non-escaping closures) and never require `'a` lifetime syntax. That design sits
in the same family as Swift's Law of Exclusivity and Hylo's mutable value
semantics.

Where Sapphire pushes further than a minimal whole-variable exclusivity check
is in three static analyses that recover fine-grained borrowing ergonomics
automatically.

### Automatic interprocedural self-field projection

In languages that borrow the entire `self` receiver on mutating methods,
passing another field of `self` into a `var func` method on `self` fails even
when the method never touches that field (the problem that motivates view-type
proposals in Rust).

Sapphire eliminates most of those false conflicts automatically without view
annotations:

```sapphire
struct Entry {
  var amount: int;
}

struct Ledger {
  var pending: [Entry];
  var log: [int];
}

impl Ledger {
  var func record(amount: int) {
    self.log.push(amount);
  }

  var func flush_first() {
    if var first ?= self.pending.get(0) {
      // Compiles cleanly: `record` only touches `self.log`, which is disjoint
      // from the active `if var` freeze on `self.pending`.
      self.record(first.amount);
      first.amount = 0;
    }
  }
}

func main() {
  var ledger = Ledger { pending = [Entry { amount = 41 }], log = [] };
  ledger.flush_first();
  print(f"logged={ledger.log[0]}");
}
```

In Pass 3.5 (`_analyze_method_self_fields` in
[`sapphire/semantics/effect_scanner.py`](../sapphire/semantics/effect_scanner.py)),
the compiler computes a bounded `self.<field>` access summary for every struct
method:

1. **Direct scan:** Walks each method body, recording every `self.<field>`
   access in `fields` and every `self.<method>(...)` call in `calls`.
2. **Conservative escape fallback:** If bare `self` appears anywhere outside
   `self.<field>` or `self.<method>(...)` (for instance, passed to a free
   function, stored, or returned), or if a method has no body, its summary is
   set to `None` (opaque whole-`self` borrow).
3. **Fixed-point propagation:** Iterates over `self.<method>(...)` edges until
   convergence, unioning transitive callee field sets (or collapsing to `None`
   if any transitive callee is opaque or unresolved, such as a trait method).
4. **Projected borrow and freeze checks:** When checking a method call in
   [`BorrowChecker._collect_receiver_borrow`](../sapphire/semantics/borrow_checker.py),
   if the callee has a non-empty bounded `method_fields` set, the checker emits
   per-field borrow paths (`[*canon_path, field_name]`) and checks active
   `if var` / `guard var` freezes against those specific fields instead of
   blocking all of `self`.

### Path-granular closures, constant-offset indices, and reentrancy

Three companion rules extend path granularity across closures, collections, and
module globals:

* **Field-granular closure captures with borrow groups:**
  [`ExprClosureCaptures`](../sapphire/semantics/borrow_checker.py) records both
  captured root variables and exact `(root, field_path)` tuples for reads and
  mutations. Passing a closure reading or mutating `pair.a` alongside a mutable
  `var` argument `pair.b` compiles cleanly. Each closure's emitted borrows
  share a `borrow_group` ID so a single closure touching overlapping internal
  paths (such as `arr[0]` and `arr[i]`) does not falsely conflict with itself
  while still conflicting with other arguments, receivers, or closures in the
  same call.
* **Compile-time constant-offset index exclusivity:**
  [`const_index_segment`](../sapphire/semantics/const_eval.py) canonicalizes
  provably constant subscripts into distinct path tokens—non-negative integer
  literals and constant integer arithmetic over immutable `let` bindings
  (`[#int:N]`), string literals (`[#str:...]`), and enum variants
  (`[#enum:...]`). Distinct tokens (such as `arr[0]` and `arr[1]`, or
  `let j = i + 1;`) are proven non-overlapping. Crucially, negative integer
  indices deliberately degrade to the dynamic wildcard `"[]"` because negative
  indexing wraps from the end and can alias non-negative indices (for example,
  `arr[-1]` aliases `arr[0]` when `arr.size() == 1`).
* **Interprocedural module-global reentrancy:**
  `_propagate_transitive_global_accesses` in
  [`effect_scanner.py`](../sapphire/semantics/effect_scanner.py) computes a
  transitive read/write/dynamic-call summary for module-level `var` globals.
  Passing a module global as a parameter to any function that transitively
  mutates that global (or accesses it at all while passed as `var`) is rejected
  with `E_BORROW_ALIAS`, closing a classic aliasing hole in second-class
  reference systems.

## Closed-world nominal Coroutine union lowering

Stackless coroutines in systems languages typically face an awkward trade-off:
either expose unnameable opaque state-machine types plus self-referential
pinning (`Pin` in Rust), or emit LLVM `llvm.coro.*` intrinsics and rely on
heuristic heap-elision passes (`CoroElide`) that can silently fall back to
malloc.

Sapphire's native MIR pass
[`coroutine_transform`](../compiler/sapphire-mir-passes/coroutine_transform/mod.rs)
takes a different approach built on two deliberate language constraints—no
first-class stored borrows across `yield`, and a static prohibition on holding
move-only RAII types live across a `yield`:

```mermaid
flowchart LR
    F1["coro func counter(n: int)"] --> S1["__CoroState_counter"]
    F2["coro func range_step(a: int)"] --> S2["__CoroState_range_step"]
    S1 --> U["__CoroUnion_int (__kind + Optional state slots)"]
    S2 --> U
    U --> D["step / is_done / reset -> Switch on __kind"]
```

1. **Exact cross-yield liveness:** Backward liveness analysis identifies only
   the locals live across at least one `Terminator::Yield`, keeping frame sizes
   minimal.
2. **Parameter retention for `.reset()`:** `analyze_param_usage` in
   [`helpers.rs`](../compiler/sapphire-mir-passes/coroutine_transform/helpers.rs)
   inspects whether each parameter is mutated or moved in the body so initial
   arguments are preserved inside `__CoroState_<F>` to support zero-allocation
   `coro.reset()`.
3. **Closed-world nominal union with `Optional` variant slots:** Every
   coroutine producer yielding type `Y` becomes one variant of a single
   stack-allocated struct `__CoroUnion_<Y> { __kind: int, __c0:
   __CoroState_0?, ... }`. Wrapping each state variant in `Optional` means the
   existing struct drop, RC retain, and overwrite machinery automatically tears
   down **only** the active coroutine frame when a `Coroutine<Y>` drops,
   resets, or is overwritten—with zero heap allocation and no `Pin`.
4. **Static layout cycle check:** `verify_no_coroutine_layout_cycles` rejects
   recursive by-value coroutine frame cycles before LLVM layout computation,
   and all `@intrinsic(Coroutine.{step,is_done,reset})` calls lower to direct
   `Switch` dispatch on `__kind`.

See [MIR design specification](mir_design.md) (`coroutine_transform` and
ADR-4) for the full pass contract.

## Treating a tracing JIT as a first-class compilation target

Most transpilers targeting Lua or JavaScript prioritize syntactic simplicity
and routinely emit patterns (IIFE closures, vararg wrappers, generic `pairs()`
deep copies, C-callback sorts) that silently abort tracing JITs.

Sapphire's Lua backend instead treats **LuaJIT 2.1's trace-recorder invariants**
as a first-class compilation target while remaining 100% valid Lua 5.1. Four
lowering strategies (shared in part with Python via
[`base_transpiler_lowering.py`](../sapphire/code_gen/base_transpiler_lowering.py))
carry most of the weight:

* **Interprocedural fixed-point ABI unboxing for `var` containers:** Because
  Lua passes local variables by value, mutable `var` parameters normally need a
  1-element wrapper table (`{x}`) and post-call write-back. A fixed-point
  call-graph analysis identifies every non-optional `struct` (non-proto),
  `Array`, and `Map` `var` parameter that is never directly reassigned, moved,
  captured, or forwarded into a boxed slot, passing the plain Lua table
  directly so LuaJIT can hoist hash-slot lookups (`HREFK`) out of peeled loops.
* **Total zero-`FNEW` straight-line statement lifting:** Every expression
  construct without a direct Lua 5.1 equivalent (`??`, `?:`, `?.`, `as T?`,
  `match` expressions, `clone`, `opt.extract()`, `map.get_or_insert()`, and
  out-of-order named-argument evaluation) is lifted before the enclosing
  statement into `do ... end` blocks and locals rather than IIFE closures
  (`FNEW` / `UCLO` are NYI in LuaJIT 2.1). Capture-free lambdas hoist to module
  scope, and sorting uses a pure-Lua merge sort to avoid `table.sort`'s C-API
  callback abort.
* **Loop-free fast-path splitting in runtime helpers:** CoW and smart-ref
  unwrappers (`_unwrap_read`, `_unwrap_write`, `_unwrap_cow`) check for a plain
  table with no metatable and return immediately without entering a `while`
  loop—isolating the general unwrapping loop in a cold `*_slow` helper because
  even a zero-iteration loop inside a helper triggers LuaJIT's
  `inner loop in root trace` abort.
* **Static `FieldCopyStrategy` and `TDUP` allocation sinking:** Acyclic value
  structs classify each field statically (`DIRECT`, `NESTED_STRUCT_COPY`,
  `FLAT_ARRAY`, `FLAT_MAP`, `DEEP_COPY`) and emit fixed-key `TDUP` template
  literals in both `Struct._new(...)` and `Struct._copy(v)`, enabling LuaJIT's
  `SINK` pass to eliminate short-lived struct allocations entirely into CPU
  registers.

For full LuaJIT SSA IR dumps, loop-peeling walkthroughs, and profiling
commands, see [LuaJIT internals and lowering](luajit.md).

## Encapsulation contracts and bidirectional multi-backend verification

Two cross-cutting design choices tie the language and compiler together:

* **Construction-contract encapsulation without member modifiers:** Sapphire
  omits `public`, `private`, `protected`, and `internal`. A single top-of-file
  `export { ... }` manifest defines the module's public surface, and per-type
  encapsulation is governed solely by whether a `struct` defines `__init__`
  (external modules must construct via `Type(...)` and mutate via `var func`
  methods) or omits it (transparent plain-data record).
* **Bidirectional three-backend verification oracle:** Enforcing one strict
  ownership, arena, and fail-fast semantics across CPython, LuaJIT/Lua 5.1, and
  Native LLVM 18 (`-O0`/`-O2`/`-O3`, ASan/UBSan, Miri on `sapphire-runtime`,
  and grammar-guided 3-way differential fuzzing) works in both directions.
  Beyond catching LLVM lowering bugs, native execution exposed subtle
  host-runtime leaks in the earlier Python and Lua transpilers—such as skipped
  per-element RAII teardown on container exit and host object-identity `==` on
  value structs—which were then fixed across all three targets. See
  [Native compiler and verification](native_compiler.md) for the full
  five-layer validation stack.

## Related documentation

* [Core design ideas](design.md) — High-level language pillars, prior-art
  lineage, and deliberate omissions.
* [Ownership, borrowing, and arenas guide](ownership.md) — Approachable guide
  to mutability, the four ownership tiers, local borrow checking, and arenas.
* [Compiler architecture](compiler.md) — End-to-end frontend pipeline, semantic
  passes, and measured cross-backend benchmarks.
* [LuaJIT internals and lowering](luajit.md) — LuaJIT 2.1 primer, worked SSA IR
  dumps, and trace-profiling workflow.
* [Native compiler and verification](native_compiler.md) — Staged Python-oracle
  architecture, five-layer LLVM verification pyramid, and known trade-offs.
* [MIR design specification](mir_design.md) — Normative MIR data model, pass
  pipeline, native runtime ABI, and ADRs 1–5.
* [Language specification](SPEC.md) — Complete normative language rules.
