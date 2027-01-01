# LuaJIT internals and lowering

Sapphire's Lua backend (`-t lua`) emits standard Lua 5.1 source code so
programs run on both PUC-Rio Lua 5.1 and **LuaJIT 2.1** (including game engines
like Love2D). While any syntactically valid Lua 5.1 output is *correct*, raw
transpiler patterns that look harmless in PUC-Rio Lua—such as expression IIFE
closures, per-instance metatables, or vararg constructors—can cut LuaJIT
performance by 10x–100x by aborting trace compilation.

This page is the LuaJIT counterpart to our LLVM 18 IR primer in
[compiler/README.md](../compiler/README.md). It explains how LuaJIT 2.1
executes and compiles hot traces, how Sapphire's Lua backend lowers language
features to stay on LuaJIT's compiled fast paths, and how to read real LuaJIT
IR dumps and profile regressions.

## Pipeline and module map

```mermaid
flowchart LR
    sp[".sp Source"] --> fe["Python Frontend (AST + SemanticContext)"]
    fe --> lower["Shared Lowering Analysis (base_transpiler_lowering.py)"]
    lower --> emit["LuaTranspiler (lua_*.py)"]
    emit --> lua[".lua + _sapphire_runtime.lua + .lua.map"]
    lua --> vm["LuaJIT 2.1 Interpreter + Trace Recorder"]
    vm --> ir["LuaJIT SSA IR (SINK, LICM, CSE, Narrowing)"]
    ir --> mc["Native Machine Code"]
```

| Layer | Location | Role |
| :--- | :--- | :--- |
| **Shared lowering analysis** | [base_transpiler_lowering.py](../sapphire/code_gen/base_transpiler_lowering.py) | Unboxed `var` container analysis, `FieldCopyStrategy` classification, capture-free lambda hoisting eligibility, and statement-lifting plans shared by Lua and Python |
| **Lua codegen driver** | [lua_transpiler.py](../sapphire/code_gen/lua_transpiler.py) | Module scaffolding, `_G._SP_RT` singleton import, keyword mangling, `> 120` top-level `_MOD` spilling, and mixin composition |
| **Lua emitter mixins** | `sapphire/code_gen/lua_*.py` | Declarations, `impl` blocks, statements, control flow, expressions, calls, `match`, and zero-`FNEW` statement lifting |
| **Local helper cache pass** | [lua_rt_cache.py](../sapphire/code_gen/lua_rt_cache.py) | Lexical scanner promoting hot `_SP_RT._*` references (`>= 3` uses) to module-level `local` aliases |
| **Lua runtime assets** | `sapphire/code_gen/runtime/lua_*.lua` | Shared metatables, loop-free CoW/ref unwrappers, RAII teardown, UTF-8/ASCII strings, sorting, stateless iterators, and Love2D crash demangling |
| **Source maps** | [source_map.py](../sapphire/code_gen/source_map.py) | Source Map V3 (`.lua.map`) VLQ encoder and inline line table for Love2D stack-trace demangling |

## Inside the Lua backend

If you are reading or modifying Lua code generation, here is where each piece
lives under [sapphire/code_gen/](../sapphire/code_gen/):

* [lua_transpiler.py](../sapphire/code_gen/lua_transpiler.py) — Entrypoint
  `LuaTranspiler`, `_sp_load_runtime()` singleton loader, module-level
  `_MOD` spill logic, and source-map registration.
* [base_transpiler_lowering.py](../sapphire/code_gen/base_transpiler_lowering.py)
  — Backend-agnostic fixed-point analysis for unboxed container `var`
  parameters, `FieldCopyStrategy`, capture-free lambda hoisting, and
  `OptionalExtractPlan` / `MapGetOrInsertPlan`.
* [lua_decl_emitter.py](../sapphire/code_gen/lua_decl_emitter.py) and
  [lua_impl_emitter.py](../sapphire/code_gen/lua_impl_emitter.py) — Struct and
  prototype metatables, fixed-arity `Struct._new(...)`, field-wise
  `Struct._copy(v)`, optional vararg `Struct.init(...)`, `impl` methods, and
  `_SP_UNSET` default-parameter lowering.
* [lua_stmt_emitter.py](../sapphire/code_gen/lua_stmt_emitter.py) and
  [lua_control_flow_emitter.py](../sapphire/code_gen/lua_control_flow_emitter.py)
  — Variable bindings, assignments, compound-index writes, native numeric
  `for` loops, `if`/`guard`/`while`, and RAII teardown hooks.
* [lua_stmt_lifting.py](../sapphire/code_gen/lua_stmt_lifting.py) and
  [lua_match_lifting.py](../sapphire/code_gen/lua_match_lifting.py) —
  Straight-line statement lifting for `??`, `?:`, `?.` chains, optional
  `as T?` casts, `match` expressions, `clone` blocks, `opt.extract()`,
  `map.get_or_insert()`, and reordered named-argument calls.
* [lua_expr_emitter.py](../sapphire/code_gen/lua_expr_emitter.py),
  [lua_call_emitter.py](../sapphire/code_gen/lua_call_emitter.py), and
  [lua_match_emitter.py](../sapphire/code_gen/lua_match_emitter.py) —
  Expression emission, call-site ABI unboxing, `..` string-concat flattening,
  hoisted lambdas, `match` statements, and `yield`.
* [lua_rt_cache.py](../sapphire/code_gen/lua_rt_cache.py) — Target-language
  lexical scanner (`scan_lua_rt_refs`) that caches frequent `_SP_RT._*` helpers
  in module-level locals without touching strings or comments.
* [intrinsics.py](../sapphire/code_gen/intrinsics.py) and
  [collection_intrinsics.py](../sapphire/code_gen/collection_intrinsics.py) —
  Table-driven lowering for `String`, `Array`, `Map`, `Range`, and `Enum`
  built-ins.
* Runtime assets in [sapphire/code_gen/runtime/](../sapphire/code_gen/runtime/):
  [lua_runtime_core.lua](../sapphire/code_gen/runtime/lua_runtime_core.lua)
  (cached stdlib locals, `_SP_NONE`/`_SP_UNSET` sentinels, loop-free
  unwrappers, CoW proxies, value equality, copy helpers),
  [lua_runtime_objects.lua](../sapphire/code_gen/runtime/lua_runtime_objects.lua)
  (`_sapphire_del`, `Arena`, `Ref`, `SharedRef`, `WeakRef`, coroutines),
  [lua_runtime_collections.lua](../sapphire/code_gen/runtime/lua_runtime_collections.lua)
  (ASCII/UTF-8 strings, array/map helpers, merge sort, stateless iterators),
  [lua_runtime_loader.lua](../sapphire/code_gen/runtime/lua_runtime_loader.lua)
  (relative module loader),
  [lua_sourcemap_demangler.lua](../sapphire/code_gen/runtime/lua_sourcemap_demangler.lua)
  (Love2D error handler), and
  [lua_dev_reload_watcher.lua](../sapphire/code_gen/runtime/lua_dev_reload_watcher.lua)
  (`--dev` hot-reload watcher).

## LuaJIT 2.1 primer for non-experts

You do not need prior VM or JIT compiler experience to read `luajit -jv` or
`luajit -jdump` output. Just as [compiler/README.md](../compiler/README.md)
introduces LLVM's virtual registers, basic blocks, and `mem2reg`, the concepts
below cover almost everything that governs LuaJIT 2.1 performance.

### Register-based bytecode and the assembly interpreter

LuaJIT first parses `.lua` source into compact 32-bit **register-based
bytecode** instructions (such as `ADDVV`, `TGETS`, `CALL`, `FORL`). Unlike
CPython's stack-based bytecode—which pushes and pops values on an evaluation
stack—each LuaJIT instruction addresses virtual local-variable slots (`#0`
through `#254`) directly inside the current function frame.

LuaJIT's interpreter is hand-written in assembly (via DynASM) with direct
threaded dispatch and inline fast paths for tables, numbers, and strings. Even
when code cannot be JIT-compiled (for example, across `coroutine.resume`), this
interpreter typically runs 2x–5x faster than CPython.

Lua 5.1 inherits a hard ceiling of **200 local variables per function or chunk**
(and 60 upvalues per closure) because bytecode register indices are 8-bit
fields. Exceeding that ceiling is a compile-time Lua syntax error (`too many
local variables`).

### NaN-boxed 64-bit values and type narrowing

Every runtime value in LuaJIT 2.1 fits in a single **64-bit tagged word** using
IEEE-754 **NaN-boxing**:

* A normal `double` (Lua `number`) is stored directly as its raw 64-bit
  floating-point bits—zero heap allocation and zero reference counting.
* All other types (`nil`, `false`, `true`, strings, tables, functions,
  userdata) encode a tag plus a 47-bit pointer inside unused quiet-NaN bit
  patterns.
* Inside compiled traces, LuaJIT performs **dual-number / integer narrowing**:
  loops whose numbers behave as 32-bit signed integers (`int`) compile down to
  native 32-bit integer arithmetic (`ADD`, `LE`) with overflow guards instead
  of floating-point operations.

| Sapphire type | Lua 5.1 representation | LuaJIT trace IR type | Notes |
| :--- | :--- | :--- | :--- |
| `int` / int-backed `enum` | Lua `number` (`double`) | `int` (narrowed) or `num` | Narrowed to 32-bit signed `int` in hot loops; falls back to `num` (`double`) outside 32-bit range |
| `float` | Lua `number` (`double`) | `num` | Unboxed IEEE-754 64-bit float |
| `bool` | Lua `boolean` | `bool` | Tagged immediate in NaN-boxed word |
| `String` | Interned Lua `string` | `str` | Deduplicated in VM string table; `==` is pointer equality `O(1)` |
| `Optional<T>` (`T?`) | Value or `nil` (or `_SP_NONE` in tables) | Guarded inner type or `nil` | Nested `T??` wraps `some(none)` in a `_SOME_MT` box |
| `struct` (plain value) | Table with shared class metatable | `tab` (often sunk with `}`) | Fixed fields created via `TDUP` template literal |
| `Array<T>` / `Map<K, V>` | Plain Lua table (`mt == nil`) | `tab` | 1-based array part (`1..n`) or hash part; `none` elements store `_SP_NONE` |
| `proto` / `Arena` / `Ref` | Table with shared runtime metatable | `tab` | Identified via structural metatable flags (`__is_proto`, `__is_arena`, `__is_ref`) |
| Function / closure | Lua `function` (`GCfunc`) | `fun` | Guarded by exact prototype/closure identity when inlined |

### Tracing JIT vs method JIT

Traditional JIT compilers (like V8 TurboFan or HotSpot C2) compile an entire
function or method at a time. LuaJIT 2.1 is a **tracing JIT**:

1. **Start in the interpreter**: Every function begins executing in LuaJIT's
   assembly interpreter.
2. **Detect hot loops and calls**: Each backward branch (`FORL`, `LOOP`,
   `ITERL`) increments a hotness counter. Once a loop crosses `hotloop`
   (default `56` iterations) or a function crosses `hotcall` (default `56`
   calls), LuaJIT enters **recording mode**.
3. **Record one concrete linear path**: Instead of analyzing every branch in a
   function, the recorder follows the *exact* instructions executed on the next
   iteration—stepping **straight through function calls** (automatic inlining)
   and taking whichever side of each `if` actually runs—until execution loops
   back to the trace start.
4. **Emit guards and snapshots**: Whenever the recorded path assumes a dynamic
   property (a variable is a `tab`, a field lives at hash slot `@1`, a called
   function equals prototype `demo.lua:2402`, a branch condition is true), the
   trace emits a **guard** (`>` in IR dumps) attached to a **snapshot** of the
   Lua register frame. If a guard ever fails at runtime, LuaJIT exits the
   machine code, restores the Lua stack from the snapshot, and resumes cleanly
   in the interpreter.
5. **Stitch side traces**: If the *same* guard exits repeatedly (`hotexit`,
   default `10`), LuaJIT records a **side trace** starting at that guard exit
   (for example, the `else` branch of an `if`) and jumps directly back to the
   parent trace (`-> 1`), forming a compact trace tree with zero interpreter
   overhead on both branches.

### LuaJIT SSA IR and loop peeling

If you have read LLVM IR in [compiler/README.md](../compiler/README.md),
LuaJIT's internal IR will feel immediately familiar: it is a linear **SSA
(Static Single Assignment)** instruction stream where every instruction has a
4-digit index (`0001`, `0002`, ...) and produces an immutable typed value.

Key symbols in `luajit -jdump=i` output:

* **`>`** — A **guard** instruction. If the check fails at runtime, execution
  exits through the attached snapshot.
* **`+`** — A value participating in a **`PHI`** loop-carried variable.
* **`}`** — A **sunk** allocation or store (removed from the hot loop and
  reconstructed only if a guard exits).
* **`------ LOOP ------------`** — **Loop peeling** boundary. LuaJIT unrolls
  the first iteration *above* the line (the prologue) so guards, upvalue loads,
  table-shape checks, and key lookups (`HREFK`) execute **once**, leaving only
  the minimal hot loop body *below* the line.
* **Common opcodes**:
  * `SLOAD` — Load a Lua stack slot (local/parameter).
  * `UREFO` / `ULOAD` — Resolve and load an upvalue (module-level `local`).
  * `FLOAD` / `FSTORE` — Load/store an internal VM object field (such as
    `tab.hmask`, `tab.node`, `tab.meta`).
  * `HREFK` — Hash-table lookup for a constant key at a specialized hash slot
    (`"x" @1`).
  * `HLOAD` / `HSTORE` — Read/write a table hash slot.
  * `AREF` / `ALOAD` / `ASTORE` — Index and read/write a table array slot.
  * `TDUP` — Duplicate a pre-built constant table template
    (`{ x = ..., y = ... }`).
  * `CONV` / `FPMATH` / `ADD` / `SUB` / `MUL` / `LE` / `EQ` — Conversions,
    arithmetic, and guarded comparisons.
  * `PHI` — Merges the prologue value (above `LOOP`) and back-edge value (below
    `LOOP`), directly analogous to LLVM's `phi` instruction.

### Key trace optimizations

Once a trace finishes recording, LuaJIT runs a fast pipeline of SSA passes
before emitting x86\_64 or ARM64 machine code:

* **Aggressive function inlining**: Because recording follows calls inline,
  helpers like `Vec2._new`, `add_step`, or `_unwrap_read` disappear completely
  into a single flat trace—guarded only by a single hoisted `fun EQ` check on
  the function prototype.
* **Loop-invariant code motion (LICM) and CSE**: Thanks to loop peeling,
  constant table lookups (`_SP_RT._sapphire_mod`, `Vec2._new`), table shape
  guards (`tab.hmask`), and hash slot addresses (`HREFK "x" @1`) hoist above
  `------ LOOP ------------`.
* **Allocation sinking (`SINK`) and load/store forwarding**: If a temporary
  table (such as `Vec2 { x = i, y = i * 2 }`) is created inside a loop, has its
  fields written and read, and never escapes the loop, LuaJIT marks the `TDUP`
  and its `HSTORE`/`FSTORE` instructions as **sunk (`}`)** and forwards field
  reads straight to the original SSA registers. The heap allocation vanishes
  completely unless a side exit triggers.
* **Array bounds-check elimination (`ABC`)**: Inside numeric `for i = 1, n`
  loops, LuaJIT proves array accesses stay within bounds and hoists or removes
  per-iteration checks.

### Tables, templates, and incremental GC

Every Lua table has two internal storage regions: a contiguous **array part**
(for dense integer keys `1..N`) and a **hash part** (for string keys, sparse
integers, and other keys).

* **Template duplication (`TDUP`)**: When a table literal specifies its keys up
  front (`{ x = x, y = y }`), LuaJIT compiles a constant template table with
  the exact hash size already allocated. At runtime, `TDUP` copies that shape
  in one step—unlike `{}` followed by `self.x = x; self.y = y`, which allocates
  an empty table and triggers incremental rehashing.
* **No `nil` holes in arrays**: In Lua 5.1, assigning `nil` to a table slot
  deletes the key and breaks the `#arr` sequence length operator. Sapphire
  therefore stores `_SP_RT._SP_NONE` for `none` inside arrays, maps, and
  prototype overrides, converting back to `nil` at read boundaries.
* **GC pressure in games**: LuaJIT 2.1 uses an incremental mark-and-sweep
  collector. Even small per-frame allocations (wrapper tables, closure objects,
  temporary iterator tables) inside a 60–144 FPS Love2D update loop trigger
  frequent GC steps and frame-time spikes—making allocation sinking and
  zero-allocation lowering critical.

### Trace aborts and NYI bytecodes

When the trace recorder encounters a bytecode or C function that LuaJIT 2.1
does not compile ("**NYI**: Not Yet Implemented") or a structural limit, it
**aborts** the trace and falls back to the interpreter. Even one abort inside a
hot loop can prevent the *entire* loop from compiling.

| Abort message in `luajit -jv` | Root cause | How Sapphire avoids it |
| :--- | :--- | :--- |
| `NYI: bytecode FNEW` | Creating a closure (`function(...) ... end`) inside a hot path, including inline IIFEs `(function() ... end)()` | Statement lifting in `lua_stmt_lifting.py` and capture-free lambda hoisting (`_sp_fn_<N>`) |
| `NYI: bytecode UCLO` | Closing upvalues when a block containing a capturing closure exits | Eliminating statement-level closures and hoisting capture-free lambdas to module scope |
| `NYI: bytecode VARG` | Calling or recording a vararg `function(...)` body | Fixed-arity `Struct._new(...)`, fixed-arity optional defaults, and eliding vararg `Struct.init(...)` on internal structs |
| `inner loop in root trace` | Recording enters an inner loop (such as a `while` loop in a runtime helper) while compiling an outer root trace | Splitting `_unwrap_read` / `_unwrap_write` / `_unwrap_cow` into loop-free fast paths plus `*_slow` fallbacks |
| `NYI: C function ...` | Calling an un-JITed C API callback (such as `table.sort` with a Lua comparator or `coroutine.resume`) | Pure-Lua `_stable_sort_cmp` merge sort (fully JIT-compiled) and hoisted straight-line helpers |
| `leaving loop in root trace` / `blacklisted` | Repeatedly aborting on the same loop header blacklists it from future JIT attempts | Keeping loop bodies, iterators, and unwrappers trace-friendly on first record |
| `too many traces` (`maxtrace`) | Exhausting the default `1,000` trace budget (for example, duplicating runtime closures per module) | Sharing one VM-wide `_G._SP_RT` runtime singleton across all modules |

## Sapphire lowering and optimization strategies

Every lowering pattern below exists in `sapphire/code_gen/` to preserve LuaJIT
2.1 trace compilation, maximize allocation sinking, and keep Love2D frame times
predictable—while remaining 100% compliant with PUC-Rio Lua 5.1.

### Statement lifting to eliminate FNEW and UCLO

In an expression-oriented language like Sapphire, constructs such as `??`,
`?:`, optional chaining (`a?.b?.c`), optional primitive casts (`x as int?`),
`match` expressions, `clone` blocks, `opt.extract()`, `map.get_or_insert()`,
and out-of-order named-argument calls cannot always map to a single Lua 5.1
expression (note that Lua's `a and b or c` idiom is also unsound when `b` can
be `false` or `nil`).

A naive transpiler wraps those expressions in an immediately invoked function
expression (IIFE):

```lua
-- Naive pattern (AVOID): emits FNEW on every iteration and aborts LuaJIT!
local step_y = (function()
  local _v = dy
  if _v == nil then return 1 end
  return _v
end)()
```

Because `FNEW` (closure creation) and `UCLO` (upvalue close) are NYI in LuaJIT
2.1, that single IIFE aborts any enclosing loop trace and allocates a GC
closure object per iteration.

Instead, [lua_stmt_lifting.py](../sapphire/code_gen/lua_stmt_lifting.py) and
[lua_match_lifting.py](../sapphire/code_gen/lua_match_lifting.py) lift these
constructs *before* the enclosing statement into straight-line `do ... end`
blocks and `local` temporaries:

```lua
-- What Sapphire emits: straight-line branches, zero FNEW, fully trace-compiled.
local step_y
do
  local _sc_1 = dy
  if _sc_1 == nil then
    _sc_1 = 1
  end
  step_y = _sc_1
end
```

Similarly, reordered named-argument calls and struct literals where evaluation
order matters (`requires_eval_order_temps` from `SemanticContext`) evaluate
arguments into sequential `local` temporaries in source order before invoking
the callee—preserving left-to-right semantics with zero closures.

### Capture-free lambda hoisting and direct sorting

Inline lambdas inside hot loops (for example, `arr.sort(by = (a, b) -> a - b)`
or callbacks passed to helper functions) would also trigger `FNEW` if emitted
inside the loop body.

* **Module-scope hoisting**:
  [base_transpiler_lowering.py](../sapphire/code_gen/base_transpiler_lowering.py)
  checks `ClosureCaptures.has_local_captures` and `stack_borrow_symbols` in
  `SemanticContext`. Any `LambdaNode` inside a function or method body that
  captures no enclosing locals is hoisted to a module-level constant
  `local _sp_fn_1 = function(...) ... end` and referenced by name inside the
  loop—allocated once at module load, never per iteration.
* **Pure-Lua merge sort without wrapper closures**: Lua 5.1's `table.sort`
  invokes Lua comparators across a C-API boundary, which aborts LuaJIT traces.
  [lua_runtime_collections.lua](../sapphire/code_gen/runtime/lua_runtime_collections.lua)
  implements a stable pure-Lua merge sort (`_stable_sort_cmp`) that calls the
  hoisted comparator directly with zero wrapper closures and zero C-boundary
  crossings, letting LuaJIT compile and inline the comparison loop.

### Fixed-arity presized constructors and TDUP templates

External Lua callers may invoke `Point.init(10, 20)` or
`Point.init({ x = 10, y = 20 })`, which requires a vararg `...` signature.
Inside compiled Sapphire code, however, the compiler already knows every field
name, order, and default statically:

* **`Struct._new(...)` with `TDUP`**:
  [lua_decl_emitter.py](../sapphire/code_gen/lua_decl_emitter.py) emits a
  fixed-arity constructor `Struct._new(x, y)` returning
  `_sp_setmt({ x = x, y = y }, Struct)`. Because the table literal lists every
  key statically, LuaJIT emits a single `TDUP` instruction—enabling allocation
  sinking when the struct does not escape.
* **`_SP_UNSET` sentinel for optional defaults**: Omitted optional parameters
  with explicit defaults pad with `_SP_RT._SP_UNSET` rather than using varargs
  `select("#", ...)`, distinguishing an explicit `none` (`nil`) argument from
  an omitted argument while staying fixed-arity (never passing `_SP_UNSET` to
  `@extern` host functions or `= none` parameters).
* **Vararg `init` elision and flat inheritance**: In modules with an `export`
  manifest, non-exported internal structs elide the vararg `Struct.init(...)`
  wrapper altogether. Multi-parent struct methods flatten directly onto the
  child metatable so method dispatch hits a single table lookup instead of
  walking a metatable chain.

### Unboxed container var parameters

Lua passes local variables by value, so a Sapphire `var` parameter that can be
reassigned inside a callee (`func swap(var a: int, var b: int)`) must
ordinarily be boxed into a 1-element table (`{a}`) at the call site and written
back afterward.

For mutable container types (`Struct` non-proto, `Array`, `Map`), Lua tables
are *already* passed by reference. If the callee only mutates fields or
elements (`pos.x += dx`, `arr.push(v)`) and never reassigns, moves, captures,
or forwards the parameter into a boxed slot, the 1-element wrapper table is
pure waste—and an extra pointer indirection that blocks LuaJIT from hoisting
`HREFK` lookups out of loops.

[base_transpiler_lowering.py](../sapphire/code_gen/base_transpiler_lowering.py)
runs a fixed-point analysis across statically resolved non-trait functions and
methods:

* **Unboxed**: Non-optional `Struct` (non-proto), `Array`, and `Map` `var`
  parameters that are never directly reassigned, moved, captured, or forwarded
  to a boxed slot pass directly as plain Lua tables (`add_step(pos, 1, opt_y)`).
* **Boxed (uniform ABI)**: Primitives, `String`, `Enum`, `Optional`, `Trait`,
  `proto`, smart refs, indirect function values, and `__init__` constructors
  keep the uniform 1-element box ABI. Cross-module method decisions inspect
  only `method.method_type` and its AST declaration so caller and callee always
  agree on the ABI independently.

### Loop-free runtime fast paths

Sapphire supports CoW `proto` proxies (`_LazyCoWProxy`), `Ref<T>`, and
`SharedRef<T>`, which may wrap underlying tables. Runtime helpers like
`_unwrap_read(obj)`, `_unwrap_write(obj)`, and `_unwrap_cow(obj)` must peel
arbitrarily nested wrappers in the general case using a `while` loop.

If that `while` loop lived directly in `_unwrap_read`, then calling
`_unwrap_read` on a plain struct or array inside a hot loop would make LuaJIT
enter a `while` header during root-trace recording—triggering an
`inner loop in root trace` abort even when the loop runs zero times.

[lua_runtime_core.lua](../sapphire/code_gen/runtime/lua_runtime_core.lua)
isolates the loop in a cold `*_slow` helper while keeping the hot entry point
completely loop-free:

```lua
local function _unwrap_read(obj)
  if _type(obj) ~= "table" or _getmetatable(obj) == nil then
    return obj
  end
  return _unwrap_read_slow(obj)
end
```

On the common path (plain arrays, maps, primitives, strings), LuaJIT inlines
`_unwrap_read` into two fast guards and zero loops.

### Shared runtime singleton, structural flags, and local caching

LuaJIT specializes inlined calls on **exact function prototype identity**, not
just function name or source text.

* **VM-wide `_G._SP_RT` singleton**: Both multi-file `_sp_load_runtime()` and
  standalone embedded preambles cache the runtime table in `_G._SP_RT`. Every
  module shares the exact same runtime function prototypes, preventing
  duplicate closures, enabling cross-module trace sharing, and avoiding
  `maxtrace` budget exhaustion.
* **Shared metatables and structural flags**: Prototype, CoW, `Arena`, `Ref`,
  `SharedRef`, and `_SOME_MT` metatables are module-level constants keyed by
  cross-module `_G._SP_K_*` sentinel tables—never allocated per instance.
  Runtime checks inspect structural flags (`mt.__is_cow`, `mt.__is_arena`,
  `mt.__is_some`, `mt.__is_proto`, `mt.__sp_value_struct`) rather than
  module-local metatable identity.
* **Lexical module-local `_SP_RT` caching**:
  [lua_rt_cache.py](../sapphire/code_gen/lua_rt_cache.py) scans generated user
  code with a real Lua lexical scanner (`scan_lua_rt_refs`, skipping strings,
  long brackets `[=[...]=]`, and comments). Any hot helper in `HOT_RT_ALIASES`
  (such as `_SP_RT._setmetatable`, `_SP_RT._unwrap_read`,
  `_SP_RT._sapphire_array_at_val`) used `>= 3` times in a module is hoisted to
  a module-level `local` (`local _sp_setmt = _SP_RT._setmetatable`), replacing
  repeated `TGETS` table lookups with direct `UGET` upvalue loads.

### Native numeric loops and stateless iterators

In LuaJIT, numeric `for i = a, b, step do ... end` compiles to the dedicated
`FORI`/`FORL` bytecode pair with built-in 32-bit integer narrowing and
bounds-check elimination, whereas a closure-returning iterator allocates an
object per loop and triggers `FNEW`.

* Direct `for i in range(...)` and `for v in arr` loops lower straight to
  native Lua numeric `for` loops (reserving `_SP_RT._sapphire_range` for
  first-class `Range` values).
* When iterator protocol dispatch *is* needed (such as `for k, v in map` or
  generic iterables), `_SP_RT._sapphire_iter_array` and
  `_SP_RT._sapphire_iter_map` return stateless `(fn, state, init)` triplets
  with zero per-loop closure allocation.

### Specialized field-wise struct copies

A generic deep-copy helper (`_SP_RT._sapphire_copy`) must allocate a cycle
tracking table (`seen = {}`) and iterate fields dynamically with `pairs()`,
which allocates on every call and defeats LuaJIT's hash-slot specialization.

For acyclic value structs,
[base_transpiler_lowering.py](../sapphire/code_gen/base_transpiler_lowering.py)
classifies each field into a `FieldCopyStrategy` (`DIRECT`,
`NESTED_STRUCT_COPY`, `FLAT_ARRAY`, `FLAT_MAP`, or `DEEP_COPY`), and
[lua_decl_emitter.py](../sapphire/code_gen/lua_decl_emitter.py) emits a
specialized `Struct._copy(v)` method:

```lua
function Vec2._copy(v)
  if v == Vec2 then return v end
  v = _SP_RT._unwrap_read(v)
  return _sp_setmt({ x = v.x, y = v.y }, Vec2)
end
```

`Vec2._copy` allocates no `seen` table, uses zero `pairs()` loops, and emits a
`TDUP` template literal that LuaJIT can inline and sink just like `Vec2._new`.

### Strings, multi-return unboxing, and module local spilling

Four additional lowerings remove subtle Lua 5.1 bottlenecks:

* **ASCII fast paths and zero-alloc UTF-8 sizing**:
  [lua_runtime_collections.lua](../sapphire/code_gen/runtime/lua_runtime_collections.lua)
  scans bytes directly (`_is_ascii`, `_sapphire_string_size`) with numeric
  `for` loops over `string.byte` instead of allocating offset tables or
  capturing Lua patterns on ASCII strings.
* **Flattened string concatenation**: Chained `+` string expressions flatten
  into a single Lua `a .. b .. c` (`CAT`) bytecode instruction so LuaJIT
  allocates one result buffer instead of `N - 1` intermediate strings.
* **Unboxed multi-returns and multi-yields**: Multi-value `return a, b` and
  multi-yield `match` arms unpack directly into multiple Lua locals rather than
  boxing results in temporary tables.
* **200-local module spill (`_MOD`)**: Because Lua 5.1 caps each chunk at 200
  locals, [lua_transpiler.py](../sapphire/code_gen/lua_transpiler.py) spills
  top-level declarations into `local _MOD = {}` whenever a module exceeds `120`
  top-level declarations, leaving generous headroom for loop and lifted
  temporaries.

### Writing LuaJIT-friendly Sapphire code

The transpiler handles low-level LuaJIT hygiene automatically, and a few
idiomatic Sapphire patterns help it keep hot loops completely allocation-free:

* Prefer `if var v ?= map.get(k)` and scoped `var` local borrows
  (`var row = grid[i]`) over copy-out / mutate / write-back patterns.
* Prefer `for var v in arr`, `for var k, v in map`, and `for k, _ in map` over
  building temporary `.keys()` or `.values()` snapshot arrays inside hot loops.
* Keep hot game-loop data in plain `struct` types (which lower to `TDUP` tables
  and sink cleanly) and reserve `proto` / `Arena` for dynamic entity
  hierarchies that actually need prototype delegation.
* Avoid allocating capturing closures inside tight per-frame loops; prefer
  passing context via unboxed `var` struct parameters or capture-free lambdas
  (which Sapphire hoists automatically).

## Worked examples: Sapphire to Lua to LuaJIT IR

Both examples below were compiled with `sapphire build -t lua --no-sourcemap`
and executed under LuaJIT 2.1.

### Example 1: Inlining, statement lifting, and unboxed var parameters

Given this Sapphire program combining a mutable `var` struct parameter,
null-coalescing (`??`), a ternary optional (`?:`), and a `range()` loop:

```sapphire
struct Vec2 {
  var x: int;
  var y: int;
}

func add_step(var pos: Vec2, dx: int, dy: int?) {
  let step_y = dy ?? 1;
  pos.x += dx;
  pos.y += step_y;
}

func run_loop(n: int): int {
  var pos = Vec2 { x = 0, y = 0 };
  for i in range(0, n) {
    let opt_y: int? = i % 2 == 0 ? 2 : none;
    add_step(pos, 1, opt_y);
  }
  return pos.x + pos.y;
}

func main() {
  print(f"{run_loop(10000)}");
}
```

Sapphire lowers the hot functions into the following Lua 5.1 (omitting the
runtime header and external `Vec2.init(...)` wrapper):

```lua
function Vec2._new(x, y)
  if x == nil then x = 0 end
  if y == nil then y = 0 end
  return _sp_setmt({ x = x, y = y }, Vec2)
end

function add_step(pos, dx, dy)
  local step_y
  do
    local _sc_1 = dy
    if _sc_1 == nil then
      _sc_1 = 1
    end
    step_y = _sc_1
  end
  do
    local _cobj_1 = pos
    _cobj_1.x = _cobj_1.x + dx
  end
  do
    local _cobj_2 = pos
    _cobj_2.y = _cobj_2.y + step_y
  end
end

function run_loop(n)
  local pos = Vec2._new(0, 0)
  for i = (0), (n) - 1 do
    local opt_y
    do
      local _sc_2
      if (_SP_RT._sapphire_mod(i, 2) == 0) then
        _sc_2 = 2
      else
        _sc_2 = nil
      end
      opt_y = _sc_2
    end
    add_step(pos, 1, opt_y)
  end
  return (pos.x + pos.y)
end
```

Notice four lowering wins visible right in the Lua source:
1. `pos` is passed directly to `add_step(pos, 1, opt_y)` with **no `{pos}`
   box**.
2. Both `dy ?? 1` and `i % 2 == 0 ? 2 : none` are statement-lifted with **zero
   closures (`FNEW`)**.
3. `for i in range(0, n)` lowers directly to a native Lua numeric `for` loop
   (`FORL`).
4. `Vec2._new` uses a presized `{ x = x, y = y }` `TDUP` literal and the cached
   module-local `_sp_setmt`.

Running `luajit -jv demo.lua` confirms **zero trace aborts**:

```text
[TRACE   1 demo.lua:2424 loop]
[TRACE   2 (1/8) demo.lua:2431 -> 1]
```

Trace 1 compiles the root loop on the even-`i` path (`opt_y = 2`), and Trace 2
attaches cleanly as a side trace at guard snapshot `1/8` for the odd-`i` path
(`opt_y = nil` -> `step_y = 1`), jumping straight back into Trace 1 (`-> 1`).

Inspecting Trace 1 with `luajit -jdump=i demo.lua` shows the peeled SSA IR:

```text
---- TRACE 1 start demo.lua:2424
---- TRACE 1 IR
0001 >  int SLOAD  #5    CRI
0002 >  int LE     0001  +2147483646
0003    int SLOAD  #4    CI
...
0026 >  tab SLOAD  #3    T
0027 >  fun EQ     0025  demo.lua:2402       -- guard add_step prototype once
0028    int FLOAD  0026  tab.hmask
0029 >  int EQ     0028  +1                  -- guard pos hash size once
0030    p64 FLOAD  0026  tab.node
0031 >  p64 HREFK  0030  "x"  @1             -- resolve pos.x slot once
0032 >  num HLOAD  0031
0033  + num ADD    0032  +1
0034    num HSTORE 0031  0033
0035 >  p64 HREFK  0030  "y"  @0             -- resolve pos.y slot once
0036 >  num HLOAD  0035
0037  + num ADD    0036  +2
0038    num HSTORE 0035  0037
0039  + int ADD    0003  +1
0040 >  int LE     0039  0001
0041 ------ LOOP ------------                -- hot loop body starts here
0042    num CONV   0039  num.int
0043    num MUL    0042  +0.5
0044 >  num GE     0043  +0
0045    num FPMATH 0043  floor
0046    num ADD    0045  0045
0047    num SUB    0042  0046
0048 >  num EQ     0047  +0                  -- even/odd branch (exits to Trace 2)
0049  + num ADD    0033  +1                  -- pos.x += 1 in a CPU register
0050    num HSTORE 0031  0049                -- direct store to hoisted slot 0031
0051  + num ADD    0037  +2                  -- pos.y += 2 in a CPU register
0052    num HSTORE 0035  0051                -- direct store to hoisted slot 0035
0053  + int ADD    0039  +1                  -- 32-bit int induction variable
0054 >  int LE     0053  0001
0055    int PHI    0039  0053
0056    num PHI    0033  0049
0057    num PHI    0037  0051
---- TRACE 1 stop -> loop
```

Look at lines `0041`–`0057` inside `------ LOOP ------------`:
* `add_step` is completely inlined—no call frame, no argument marshaling.
* Both hash-table lookups (`HREFK "x" @1` and `HREFK "y" @0`) and the
  `_sapphire_mod` function lookup hoisted above the loop.
* `pos.x` and `pos.y` stay live in registers via `PHI` nodes (`0056`, `0057`),
  and the loop counter `i` narrowed to a 32-bit machine `int` (`0053`, `0055`).

### Example 2: Allocation sinking on short-lived structs

Now consider a loop that constructs a fresh `Vec2` struct on every iteration
without letting it escape:

```sapphire
struct Vec2 {
  var x: int;
  var y: int;
}

func sum_points(n: int): int {
  var total = 0;
  for i in range(0, n) {
    let p = Vec2 { x = i, y = i * 2 };
    total += p.x + p.y;
  }
  return total;
}

func main() {
  print(f"{sum_points(10000)}");
}
```

Because `Vec2._new` is fixed-arity and emits `_sp_setmt({ x = x, y = y }, Vec2)`
(`TDUP`), `luajit -jdump=i` produces the following hot loop body:

```text
0034 ------ LOOP ------------
...
0038    num CONV   0032  num.int
0039    num ADD    0038  0038                -- i * 2
0040 }  tab TDUP   {0x7ffb309c49f0}          -- SUNK: Vec2 table never allocated!
0041    p64 FLOAD  0040  tab.node
0042    p64 HREFK  0041  "x"  @1
0043 }  num HSTORE 0042  0038                -- SUNK: p.x store eliminated
0044    p64 HREFK  0041  "y"  @0
0045 }  num HSTORE 0044  0039                -- SUNK: p.y store eliminated
...
0049    p64 FREF   0040  tab.meta
0050 }  tab FSTORE 0049  0026                -- SUNK: setmetatable eliminated
0051    num ADD    0039  0038                -- p.x + p.y forwarded to registers!
0052  + num ADD    0051  0031                -- total += p.x + p.y
0053  + int ADD    0032  +1
0054 >  int LE     0053  0001
0055    int PHI    0032  0053
0056    num PHI    0031  0052
---- TRACE 1 stop -> loop
```

Every `}`-marked instruction (`TDUP`, both `HSTORE`s, and `tab.meta` `FSTORE`)
is **sunk** out of the compiled loop—directly mirroring how LLVM's `mem2reg`
and SROA eliminate stack structs in native builds. Across 10,000 iterations,
this loop performs **zero heap allocations** and executes purely in CPU
registers.

## Profiling, diagnosing aborts, and common commands

Always profile real LuaJIT execution before optimizing—intuition about what
the JIT compiles is often wrong.

```bash
# 1. Inspect trace compilation and catch aborts (NYI: FNEW, inner loop, etc.)
luajit -jv path/to/program.lua

# 2. Sample CPU time by VM state (Compiled, Interpreted, C code, GC) and line
luajit -jp=vlF path/to/program.lua

# 3. Dump LuaJIT bytecode + SSA IR (use =bim to include x86_64/ARM64 mcode)
luajit -jdump=bi path/to/program.lua

# 4. Transpile a Sapphire file to standalone Lua without source-map overhead
pipenv run sapphire build path/to/program.sp -t lua --no-sourcemap

# 5. Run the full Lua @test suite in parallel and verify Lua runtime coverage
pipenv run sapphire test -t lua -j 0
pipenv run coverage-lua

# 6. Benchmark Python, LuaJIT, and Native -O2 with trace-abort counts
pipenv run python testing/perf/bench_transpilers.py \
  --targets python,lua,native --runs 5 --native-profile release --markdown

# 7. Save and compare baselines around a Lua codegen change
pipenv run python testing/perf/bench_transpilers.py \
  --save-baseline /tmp/perf_base.json
pipenv run python testing/perf/bench_transpilers.py \
  --compare /tmp/perf_base.json
```

Practical profiling notes:

* **Reading `-jp=vlF` VM states**: Healthy hot loops spend most samples in
  `Compiled`. High `Interpreted` time points to trace aborts (re-run with
  `-jv`), high `C code` time points to C-API boundaries (such as `string`
  patterns or FFI/Love2D calls), and high `GC` time points to non-sunk table or
  string allocations in a hot loop.
* **Never profile LuaJIT with `debug.sethook`**: Lua debug hooks disable or
  abort trace compilation, distorting timings toward interpreter overhead. In
  Love2D, measure frame budgets with `love.timer.getTime()` (or `jit.p` from
  LuaJIT's built-in profiler module).
* **Cross-backend parity first**: Remember that CI tests Lua correctness on
  standard `lua5.1` as well as LuaJIT. Never emit LuaJIT-only FFI or Lua 5.2+
  syntax (`goto`, `//`, `bit32`) from `LuaTranspiler`—every optimization in
  `sapphire/code_gen/` must remain valid Lua 5.1.

## Related documentation

* [Compiler architecture](compiler.md) — Full compiler pipeline, semantic
  passes, Python/Lua/MIR backends, and measured benchmark table.
* [Native compiler and verification](native_compiler.md) — Staged Python-to-Rust
  native compiler strategy, five-layer LLVM verification pyramid, and
  trade-offs.
* [Native workspace README](../compiler/README.md) — Parallel LLVM 18 IR primer
  and worked Sapphire-to-MIR-to-`.ll` walkthrough.
* [Sapphire vs. Lua](lua_comparison.md) — Language-level comparison between
  Sapphire and Lua.
* [Host interop and Love2D](host_interop.md) — `@extern`, `@export`, Love2D
  bindings, source maps, and live `--dev` hot-reloading.
