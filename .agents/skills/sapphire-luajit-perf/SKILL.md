---
name: sapphire-luajit-perf
description: >-
  LuaJIT and Python codegen performance invariants, profiling commands
  (jit.p, jit.v, jit.dump), trace-abort avoidance, runtime fast-paths, and
  benchmarking workflow for Sapphire transpilers.
---

# Sapphire LuaJIT and Python codegen performance

Use this skill when profiling, optimizing, or refactoring hot codegen paths
or runtime preambles in `sapphire/code_gen/`.

## 1. Profiling LuaJIT and Love2D

* Inspect VM states (`Compiled`, `Interpreted`, `C code`, `GC`) and per-line
  hotspots:

  ```bash
  luajit -jp=vlF path/to/script.lua
  ```

* Identify trace compilation aborts (such as `NYI: bytecode FNEW`,
  `NYI: bytecode UCLO`, or `inner loop in root trace`):

  ```bash
  luajit -jv path/to/script.lua
  ```

* Inspect IR/mcode for a specific hot trace with `luajit -jdump`.
* Time hot paths with `love.timer.getTime()` in Love2D or LuaJIT FFI
  `clock_gettime(CLOCK_MONOTONIC)` in headless `luajit` benchmarks.
* Never use `debug.sethook` when profiling JIT-compiled code: Lua debug hooks
  disable or abort LuaJIT trace compilation, skewing measurements toward
  interpreter overhead.

## 2. Transpiler invariants for Python and LuaJIT

* **No statement-level IIFE closures**: Never emit `(function(...) ... end)()`
  in Lua or `(lambda ...)(...)` in Python statement-level expression paths.
  Both `FNEW` (closure creation) and `UCLO` (upvalue close) are NYI in
  LuaJIT 2.1, aborting trace compilation and creating per-iteration GC
  pressure. Lift `??`, `?:`, optional `?.` member/call/intrinsics, optional
  primitive `as T?` casts, and `CloneNode` blocks into straight-line `local`
  + `if` blocks in Lua and walrus/straight-line forms in Python.
* **Zero-copy source idioms**: Keep hot `.sp` loops copy-free via
  `if var v ?= map.get(k)`, scoped `var` local borrows (`var x = arr[i]` /
  `var x = map.get(k)`), `for var v in arr`, `for var k, v in map`, and
  `for k, _ in map` (instead of `.keys()` snapshot arrays or copy-out /
  write-back).
* **Shared Lua metatables and direct Python `__dict__`**: Prototype, CoW
  proxy, and smart-ref metatables in `sapphire/code_gen/runtime/` (loaded by
  `lua_runtime_core.py` / `lua_runtime.py`) must be shared module-level
  constants keyed by cross-module `_G._SP_K_*` tokens (never allocated per
  instance). In Python, `SapphireObject` stores own fields directly in
  `__dict__` without a custom `__setattr__` hook, and eligible non-proto
  single-inheritance structs emit `__slots__`.
* **Deterministic Python RAII (`_sapphire_destroy`)**: Emit
  `def _sapphire_destroy(self):` (not `def __del__(self):`) on user structs so
  they stay off CPython's GC finalizer queue; reserve `__del__` for runtime
  wrappers (`Arena`, `_SapphireRef`, `_SapphireSharedRef`). Emit diamond
  destruction guards (`_sapphire_destroyed_classes_`) only for structs in
  `_diamond_destructible_structs`.
* **Fixed-arity constructors, optional defaults, and unboxed multi-return**:
  Emit fixed-arity `Struct._new(...)` and non-`@export` optional-default
  functions in Lua (padding omitted optional non-`none` defaults with
  `_SP_RT._SP_UNSET`, never sending `_SP_UNSET` to `@extern` or `= none`
  params, while keeping `_SP_UNSET` checks in `Struct._new` for all optional
  fields with explicit defaults including `= none`). Unbox multi-return
  `ReturnNode` and multi-yield `MatchExprNode` into multiple locals, spill
  Lua modules exceeding 120 top-level declarations into `local _MOD = {}`, and
  hoist Python coroutine generators (`_sp_gen_*`) to module/class scope.
* **Loop-free runtime fast-paths**: Keep hot runtime helpers (`_unwrap_read`,
  `_unwrap_write`) loop-free on the common fast-path
  (`type(obj) ~= "table" or getmetatable(obj) == nil`) and isolate `while`
  loops in `*_slow` helpers so plain tables/arrays/maps never trigger
  `inner loop in root trace` aborts.
* **Native numeric `for` loops (`FORL`) and stateless iterators**: Lower
  direct `for v in range(...)` and `for v in arr` loops to native Lua numeric
  `for` statements rather than allocating closure/table iterators (reserving
  `_SP_RT._sapphire_range` for first-class `Range` values), and keep
  `_SP_RT._sapphire_iter_array` / `_SP_RT._sapphire_iter_map` stateless.
* **Runtime singletons and structural metatable flags**: Always cache `_SP_RT`
  in `_G._SP_RT` across both `_sp_load_runtime()` and inline
  `LUA_RUNTIME_PREAMBLE` so all Lua modules share identical function prototypes
  for LuaJIT trace sharing, and check `mt.__is_cow` / `mt.__is_arena` /
  `mt.__is_some` rather than module-local metatable identity. In Python,
  `python_runtime.py` mirrors this via
  `sys.modules["_sapphire_runtime_singleton_"]` so standalone modules share
  identical runtime classes and sentinels.
* **Shared lowering analysis (`BaseTranspilerLoweringMixin`)**: Both
  `LuaTranspiler` and `PythonTranspiler` inherit
  `sapphire/code_gen/base_transpiler_lowering.py` for:
  * **Zero `FNEW` in eval-order, intrinsic, lambda, and sort paths**: Lift
    `requires_eval_order_temps` calls/struct literals in `lua_stmt_lifting.py`
    and reordered named-argument intrinsic calls in `lua_match_lifting.py`
    into straight-line `local` temps (never emit `(function(` IIFEs in
    `intrinsics.py`), hoist non-capturing lambdas inside functions and methods
    to module-scope `_sp_fn_<N>` bindings in both Lua and Python, and call
    comparators directly via `_stable_sort_cmp` without wrapper closures.
  * **Unboxed container `var` parameters**: Only box `var` parameters in Lua
    and Python that are primitives/optionals/traits/protos, directly
    reassigned/moved/captured, or cross an indirect/trait ABI boundary; pass
    non-reassigned container `var` parameters (structs, arrays, maps) directly
    by reference.
  * **Specialized composite struct copy, smart-ref/proto fast paths & hoisting**:
    Emit field-wise `Struct._copy(v)` (Lua) / `Struct._sp_copy(v)` (Python) for
    acyclic composite structs using `FieldCopyStrategy` (no `seen = {}` or
    reflective traversal), cache hot `_SP_RT` helpers (>= 3 uses, including
    loop-free `_unwrap_shared_ref`, `_unwrap_ref`, and 2-hop `_proto_get_ro`)
    as module-level locals in Lua via the lexical scanner `_scan_lua_rt_refs`
    (never regex `.sub` over emitted buffers), elide vararg `Struct.init(...)`
    for non-exported internal structs and overwritten pure defaults in
    `__init__` `Struct._new`, dispatch local `proto` methods statically via
    `ProtoType.method(recv, ...)`, hoist top-level/method coroutine bodies
    (`_sp_coro_<N>`) and non-escaping immutable constant container literals
    (`_sp_const_<N>`), and keep `_Coroutine:reset()` free of wrapper closures.

## 3. Codegen metadata and edge-case pitfalls

* `ExportStmtNode` lives on `program.export_block` (not
  `program.declarations`); inspect `program.export_block` whenever collecting
  exported symbols for constructor inlining or diamond destructor guards.
* Initialize transpiler metadata collections in `BaseTranspiler.__init__` and
  store layout/call metadata (`canonical_struct_fields`, `struct_init_plans`,
  `CallResolution`, `MemberResolution`) in `SemanticContext` (auto-bound from
  `ProgramNode.semantic_context` in `BaseTranspiler._collect_struct_metadata`
  so harnesses omitting `semantic_context` still work).
* Struct class aliases (`let Alias = MyStruct;`) infer `StructType` on the
  identifier; guard fast-path struct copy helpers (`_sp_copy` / `_copy`)
  against class objects (`v is Cls` / `v == Cls`) and skip known struct class
  identifiers in `_classify_value_copy`.
* Only fold multi-clause Python `guard` `else` blocks via `_guard_ok` when no
  clause binds an owned destructible struct (prevents `UnboundLocalError`
  when teardown runs after an earlier clause fails).
* Remove superseded emitter helpers and unused imports immediately when
  refactoring codegen paths so uncovered legacy branches do not trip the 93%
  Python statement+branch coverage gate.
* **Lambda hoisting capture check**: `ClosureCaptures` tracks `read`,
  `mutated`, and `value_reads` (exposing `has_local_captures`).
  `BaseTranspilerLoweringMixin._can_hoist_lambda()` uses
  `ClosureCaptures.has_local_captures` and `stack_borrow_symbols` as the single
  source of truth before hoisting a `LambdaNode` to module scope.
* **Cross-module `StructMethod` ABI purity & `__init__`**: Any cross-module
  calling-convention optimization (such as unboxing non-reassigned table `var`
  parameters) must depend solely on `method.method_type` and
  `method.method_type.ast_decl` (`StructMethod.ast_decl` is often `None`),
  never on the caller's `SemanticContext.call_resolutions`. Always exclude
  `__init__` (`_init_sapphire`), since `Struct._new` and `: Base(...)` require
  the uniform boxed ABI.
* **Function-depth tracking in both transpilers**: `visit_FuncDeclNode` and
  `_visit_ImplMemberNode_for_struct` in both `LuaTranspiler` and
  `PythonTranspiler` do not call `scoped_function_state()` (only
  `visit_LambdaNode` does); update `self._in_function_depth` across all three
  entrypoints.

## 4. Benchmarking

Run the cross-backend benchmark harness to measure Python and LuaJIT runtime
and `luajit -jv` trace-abort regressions:

```bash
pipenv run python testing/perf/bench_transpilers.py
pipenv run python testing/perf/bench_transpilers.py --save-baseline /tmp/perf_base.json
pipenv run python testing/perf/bench_transpilers.py --compare /tmp/perf_base.json
```
