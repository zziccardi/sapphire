# Compiler & Toolchain Guidelines (`sapphire/`)

These rules supplement the root `AGENTS.md` when working on the Sapphire
compiler, semantic analyzer, transpilers, and LSP in `sapphire/`.

For detailed task checklists, load the relevant skill on demand:
* `sapphire-compiler-feature` — End-to-end grammar, AST, semantics, codegen,
  stdlib, TextMate grammar, and parity test workflow.
* `sapphire-luajit-perf` — LuaJIT profiling (`jit.p`/`jit.v`/`jit.dump`),
  trace-abort avoidance, runtime fast-paths, and benchmarking.
* `sapphire-lsp` — LSP (`sapphire/lsp/`) and VS Code extension invariants.
* `sapphire-review-loop` — Tiered Rule-of-Five multi-pass convergence reviews
  for major designs, compiler PRs, and periodic code-health audits.

## 1. Compiler Pipeline

```text
[.sp Source]
     │
     ▼ (ANTLR Lexer & Parser)
[Concrete Parse Tree]
     │
     ▼ (sapphire/parser/ast_builder.py)
[Abstract Syntax Tree (AST)]
     │
     ▼ (sapphire/semantics/type_checker.py, borrow_checker.py, arena_checker.py, generics_checker.py, ...)
[Typed AST, SemanticContext & Symbol Table]
     │
     ▼ (sapphire/code_gen/transpiler_registry.py)
     ├──> Python Transpiler (python_transpiler.py) ──> [.py file]
     ├──> Lua Transpiler (lua_transpiler.py)       ──> [.lua file + .lua.map]
     └──> Native AOT / LLVM IR (sapphire/mir/ → compiler/) ──> [native bin / .ll]
```

* **Adding a target backend**: Decorate with
  `@TranspilerRegistry.register(aliases=[...], display_name=..., default_extension=...)`.
  `BaseTranspiler.__init_subclass__` enforces `@abstractmethod` completeness.
* **Modifying `grammar/Sapphire.g4`**: Follow `sapphire-compiler-feature`
  (regenerate ANTLR via `pipenv run antlr`, update AST/semantics/Python+Lua
  emitters, regenerate TextMate grammar, and add e2e/parity tests).

## 2. Core Semantic & Runtime Invariants

* **Slotted models & `SemanticContext`**: `ASTNode`, `SourceSpan`, `NamedSpan`
  use `@dataclass(..., slots=True)` (`eq=False` on `ASTNode`); `Symbol`, `Type`,
  `StructField`, `StructMethod` use `__slots__`. Never monkey-patch attributes
  or traverse via `__dict__`/`vars()` (use `iter_fields()` / `dataclasses.fields()`).
  Store all semantics-to-codegen metadata in `SemanticContext` and query types
  via `self.get_inferred_type(node)`.
* **Static typing over dynamic lookup**: Prefer declared fields and
  `isinstance(...)` over `getattr`/`hasattr`/`setattr` (reserve dynamic lookup
  for `visit_<Class>` dispatch, `iter_fields()`, and external boundaries). Use
  `BaseTranspiler`'s `scoped_buffer` / `capture_expr` instead of sub-transpilers.
* **Diagnostics, error codes & layer boundaries**: Core diagnostics and typed
  `DiagnosticData` payloads live in `sapphire/common/diagnostics.py`, stable
  `ErrorCode` constants live in `sapphire/common/error_codes.py`, long
  explanation prose lives in `sapphire/common/error_explanations.py` (re-exported
  from `error_codes.py`), and `BUILTIN_MODULES` lives in
  `sapphire/common/builtins.py`. Enforced by `tools/code_quality_test.py`:
  `sapphire/common/` must never import from `parser`, `semantics`, `code_gen`,
  `mir`, `lsp`, or `cli`, and `sapphire/semantics/` must never import from
  `code_gen` or `cli`. Pass explicit `code=ErrorCode.E_*` and structured
  `data=...` directly at semantic emission sites rather than relying on English
  prose scraping; in `TypeChecker._make_diagnostic()`, run
  `_infer_diagnostic_metadata()` before `classify_error_code()`.
* **Syntax conventions**: Generic trait impls use `impl Trait for Struct<T>`
  (never `impl<T>`); constructors use `__init__`/`.init` (never `new`); built-in
  string type is `String`.
* **Prototypes & Lua 5.1 sentinels**: Inspect own storage (`__dict__` / `rawget`)
  for per-instance lifecycle flags on `SapphireObject`, and inherit arena
  ownership (`__arena__` in Python / `_arena_owners` in Lua) on implicit
  `clone`. In Lua 5.1, use `_SP_NONE` (`_SP_RT._SP_NONE`) instead of raw
  `nil` for Sapphire `none` in tables/arrays/overrides, avoid `a and b or c`
  when `b` can be `false`/`nil`, avoid Lua 5.3+ `math.type`/`//`, normalize
  `-0.0` with `+ 0` in integer helpers, and keep helpers in the shared
  `_SP_RT` singleton (`_G._SP_RT`).
* **Unified semantic walkers & checker frame isolation**: Extend
  `ExprDataflowWalker` (`sapphire/semantics/expr_dataflow_walker.py`) for
  expression/match-arm dataflow analyses and `ScopedASTWalker`
  (`sapphire/parser/ast_walker.py`) for lexically-scoped statement scans rather
  than copy-pasting ad-hoc AST walkers. When adding or extending expression or
  type forms (`MatchExprNode`, `RefType`, `SharedRefType`, `CoroutineType`,
  positional/named intrinsic args), update `ExprDataflowWalker` /
  `ScopedASTWalker` and audit sibling semantic walkers
  (`BorrowChecker.collect_expr_*`, `ArenaChecker._collect_*`,
  `_scan_lambda_capture_modes`, `_resolve_*_unwrap`,
  `_resolve_generic_nominal_type`). Isolate nested function/lambda/method/generic
  `TypeChecker` state through `scoped_checker_frame(...)` (`CheckerFrame` in
  `semantic_context.py`) rather than manual attribute save/restore tuples, and
  transactionally roll back both `self.errors` and `self.diagnostics` on
  speculative semantic checks.
* **Single-source string escapes**: Route all regular string and f-string
  escape decoding through `sapphire/common/string_escapes.py` (never duplicate
  escape parsers in `ast_builder.py` or `borrow_checker.py` path keys).
* **RAII, moves & emitter isolation**: Schedule caller-side teardown for
  consumed call moves in both regular and lifted call emitters
  (`_record_consumed_call_moves` / `_drain_pending_destroy_moved_vars`),
  gating on `_call_takes_arg_ownership` so owning sinks (`Ref`, `SharedRef`,
  and struct constructors) transfer ownership instead of triggering post-call
  teardown. Guard Python plain-local container fast-paths (`.clear()`,
  `m[k] = v`) with `not self._type_needs_destructor(recv_t)` so RAII element
  destructors are never bypassed. Enforce `Map` keys strictly as
  `String | int | enum` (rejecting `float` keys statically, including via
  generic instantiations) and static global-vs-`var` exclusivity in
  `BorrowChecker`. Plain value `struct`s, closed-world traits, and containers
  compare structurally across Python, Lua, and Native AOT without identity
  short-circuits that break IEEE-754 `NaN` self-inequality, while `proto`,
  `Ref<T>`, `SharedRef<T>`, and `WeakRef<T>` compare by handle/control-block
  identity; in Lua equality paths (including `match` arms on `StructType`,
  `TraitType`, and `GenericTypeParameter`) route through `_SP_RT._sapphire_eq`
  and unwrap only `_unwrap_cow` / `_unwrap_opt_type` (never `_unwrap_read` or
  `_unwrap_ref_opt_type`).
  Pre-evaluate non-literal returns before RAII teardown. Never mutate AST nodes
  or `SemanticContext` during codegen — use `scoped_lifted_exprs(...)` /
  `scoped_non_optional_member(...)` for temporary receiver or argument
  bindings. Always isolate nested function/lambda emitter state through
  `scoped_function_state()` (`FunctionFrame`) rather than ad-hoc tuple
  snapshots, and never run regex `.sub(...)` passes over emitted target code
  buffers (use a target-language lexical scanner such as `_scan_lua_rt_refs`).
  Keep runtime preamble source files in `sapphire/code_gen/runtime/` as real
  `.py`/`.lua` assets loaded via `load_runtime_asset(...)` rather than giant
  triple-quoted strings. Resolve `var`-param lowering analyses by parameter
  name (not positional index), isolate multi-clause `guard` bindings so outer
  identifiers remain visible in `else` branches on both Python and Lua, retain
  captured `SharedRef<T>` values across escaping closures and coroutines,
  snapshot and restore emitter state across branches/lambdas, pop newly bound
  locals from `_identifier_map`, and apply `_nested_opt_wraps` /
  `_SapphireSome(...)` in collection literals and struct/proto field defaults
  as well as assignments/returns. Preserve explicit `copy` lowering on optional
  values (`T?`) when the inner type defines `__copy__`, has RAII destructors,
  or contains `Ref`/`SharedRef` fields so custom copy logic and ref-count
  increments are never elided.
* **Source maps & subprocess I/O**: Defer `LuaTranspiler` source-map
  registration to the first non-whitespace `emit()` (ignoring `line <= 0`).
  Exchange `sapphire test` results via structured JSON files (never regex-parse
  stdout).
* **Stdlib fail-fast contract**: Fallible `T?`/`bool` APIs in `sapphire/lib/std/`
  return `None`/`nil`/`false` on expected failure; non-optional APIs panic
  consistently across Python and Lua on invalid inputs.
* **Performance & LSP**: No statement-level IIFE closures in Python or Lua,
  keep hot runtime unwrappers loop-free, and emit `_sapphire_destroy` (not
  `__del__`) on Python user structs (full rules in `sapphire-luajit-perf`).
  For `sapphire/lsp/` and `tools/vscode-extension/`, follow `sapphire-lsp`.

## 3. Python code quality standards

* **Python 3.12 idioms**: Target Python `>=3.12` (keeping Pyodide v0.27.5 /
  CPython 3.12 compatibility—no 3.13+ syntax or stdlib). Use
  `from __future__ import annotations`, PEP 585/604 annotations (`list[...]`,
  `T | None`, `isinstance(x, A | B)`), PEP 695 generics and `type` aliases,
  `@typing.override` on subclass overrides (enforced via Pyright
  `reportImplicitOverride`), `StrEnum` for string enums,
  `@dataclass(slots=True)` on all dataclasses, `ClassVar` on mutable class
  attributes, `match`/`case` for multi-branch AST/symbol dispatch, and
  `pathlib.Path` (enforced via Ruff `PTH`) for non-test production paths. Keep
  `os.path`/`open()` inside embedded subprocess code templates (e.g.,
  `_PYTHON_HARNESS_TEMPLATE`) that run without `Path` imported, and update
  `unittest.mock.patch` targets (`os.path.*`/`builtins.open` → `pathlib.Path.*`)
  when migrating callers so tests never write to tracked repo files. Maintain
  2-space indent and ≤ 80-char lines (`pipenv run lint` covers `sapphire/`,
  `tools/`, and `testing/`; `pipenv run typecheck` checks all non-test modules).
  Avoid wildcard imports and import-time `sys.path` mutations.
* **Descriptive naming & legacy TODOs**: Avoid needlessly short identifier
  abbreviations across Python functions, parameters, fields, and locals (e.g.,
  prefer `type_id` over `tid`, `context` over `ctx`, `return_type` over
  `ret_ty`; short index names like `i`/`j` are fine). When adding new code
  beside legacy code that uses abbreviated names, follow the full naming
  convention in new code and add a brief `# TODO:` to clean up legacy neighbors
  rather than copying the abbreviation.
* **Typed mixins & protocols**: Use `if TYPE_CHECKING:` host base classes
  (`_TypeCheckerBase`, `_PythonTranspilerBase`, `_LuaTranspilerBase`, and
  `_MirLowererHost` in `sapphire/mir/_lowerer_host.py`) on mixins so they
  inherit the full host surface without duplicating `if TYPE_CHECKING:` stub
  blocks (capped at ≤ 40 LOC per class by `tools/code_quality_test.py`). Keep
  direct base lists compact (≤ 6 direct bases per class, enforced by
  `tools/code_quality_test.py`; prefer composition over wide mixin hierarchies).
  Type static helper passes against `TypeChecker` / narrow `Protocol`
  interfaces rather than `checker: Any` + `getattr`. Never embed internal
  roadmap phase labels (e.g., `"Phase 4A"`) in user-facing `MirLoweringError`
  messages. When extracting a new mixin, register it in the host class's base
  list and preserve `@override` on any method moved across sibling mixins.
* **Module, function & complexity guardrails**: Enforced by Ruff `C901` and
  `tools/code_quality_test.py` (`tools/code_quality_baseline.json` shrinking
  ratchet). Avoid running `ruff format` wholesale on legacy
  `sapphire/code_gen/*.py` files (it unwraps hand-wrapped docstrings past 80
  chars and creates diff churn)—edit surgically, extract cohesive helpers
  rather than expanding baseline-capped visitors, and run
  `tools/code_quality_test.py` early:
  * ≤ ~1,000 LOC soft / 1,100 LOC hard cap per non-test module (excluding
    `sapphire/parser/gen/` and declarative catalog/runtime templates `ast.py`,
    `sapphire/code_gen/runtime/`, and `lua_runtime_collections.py`). Re-export
    public symbols from original modules when splitting, and keep top-level
    `_get_cli_version()` in `sapphire/cli/sapphire.py` (inspected via AST by
    `tools/verify_release_version.py`).
  * ≤ 80 LOC per helper and ≤ 120 LOC per `visit_*` AST visitor; keep
    cyclomatic complexity within the Ruff `C901` ceiling
    (`max-complexity = 20`).
  * Reuse shared AST walkers (`iter_child_nodes` / `ScopedASTWalker` in
    `sapphire/parser/ast_walker.py`) or `match`/`case` instead
    of writing new 12+ branch ad-hoc `isinstance` walkers.
  * Add concise "why, not what" inline `#` comments on nontrivial business
    logic, cross-pass invariants, and backend asymmetries (every function
    with ≥ 60 LOC and CC ≥ 12 must include at least one non-directive inline
    comment). Never put opaque ticket IDs (`SEM-*`, `FP-*`, `PG-*`, `LUA-*`,
    `PYG-*`) in production comments or docstrings (enforced by
    `tools/code_quality_test.py`); explain the invariant directly in prose.

## 4. Testing & verification standards

* **No test masking**: Never catch errors to call `self.skipTest()` (only skip
  when optional binaries like `lua` are absent from `PATH`), and never wrap
  `TypeChecker().check(ast)` in blanket `try...except: pass`.
* **Isolation & shared helpers**: Keep `run_tests_python()` in a subprocess;
  use `TranspilerRegistry.scoped()`, `FakeWorkspace`, and `testing/test_utils.py`
  helpers (`parse_source`, `parse_and_check`, `check_source`, `TypeCheckerTestBase`)
  with real AST/Symbol/Type instances (no `SimpleNamespace` mocks).
* **Cross-backend parity & modular tests**: Add unit tests to domain-specific
  `*_test.py` modules, use `.sp.fixture` for intentionally failing CLI fixtures,
  and register new `testing/e2e/*_test.sp` files in `testing/e2e/_expectations.py`.
  Pair any emitted-code assertion in `lua_transpiler_test.py` with real Lua 5.1
  execution (via `testing/e2e/` or `_run_both`)—never rely on Lua transpile-only
  checks as sole runtime coverage. Test lifted expression constructs inside
  single-expression lambdas as well as statements, and keep harnesses
  stdlib-only for CI portability. Never hardcode `"luajit"` in Python tests (CI
  installs `lua5.1`); resolve the runtime via
  `shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")` and
  only `skipTest` when none is on `PATH`.
* **Runtime template blind spot**: `lua_runtime*.py` and `python_runtime.py`
  report 100% Python coverage despite containing embedded runtime code—always
  exercise runtime helpers directly (e.g., >16 elements for Lua merge sort,
  `_LazyCoWProxy` dunders, `_SP_DEV_WATCHER`).
* **Stdlib dual-backend error parity**: Test both fallible (`NUL` bytes,
  invalid UTF-8, missing files) and fail-fast (`NaN`/`Inf`, i64 overflow,
  invalid env keys) stdlib inputs on both Python and Lua.
* **High-value in-process coverage**: When raising coverage or adding compiler,
  stdlib, or LSP fixes, prioritize high-value behavioral and cross-backend
  parity tests—never pad with trivial or no-op tests. Invoke `TypeChecker`,
  `transpile_file`, transpilers, or stdlib helpers in-process when testing
  `sapphire/` Python code (subprocess `sapphire run` calls do not record Python
  coverage). Run `pipenv run coverage-ci` before pushing PRs with substantial
  `sapphire/` changes and inspect `pipenv run python -m coverage report
  --precision=2` so Python 3.14 CI clears the `94%` gate with margin (and
  `pipenv run coverage-diff` clears `>=95%` on changed Python lines).
* **Parallel runner & multi-target compilation invariants**:
  * Keep `run_tests(..., jobs=1)` as the default so in-process
    `unittest.mock.patch` tests remain valid; pass `-j 0` for parallel `.sp`
    execution.
  * Register new slow integration/matrix `*_test.py` modules in
    `_HEAVY_TEST_MODULES` (`tools/parallel_test.py`) so LPT scheduling avoids
    multi-core straggler tails.
  * In multi-target compilation tests (e.g. `samples_compilation_test.py`),
    share a per-target temp root, `visited` set, and
    `transpile_file(..., _parsed_cache=...)`, and mirror `_sp_mod_<name>.py`
    mangling for stems in `sys.stdlib_module_names`.
* **Verification commands**:
  ```bash
  pipenv run lint && pipenv run typecheck
  pipenv run coverage-ci        # parallel unit/sample tests + >=94% coverage
  pipenv run coverage-diff      # >=95% line coverage on changed Python lines
  pipenv run sapphire test -j 0
  pipenv run sapphire test -t native -j 0
  pipenv run coverage-lua       # runs `sapphire test -t lua -j 0` + >=95% Lua cov
  ```
