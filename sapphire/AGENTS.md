# Compiler & Toolchain Guidelines (`sapphire/`)

These rules supplement the root `AGENTS.md` when working on the Sapphire compiler, semantic analyzer, transpilers, and LSP in `sapphire/`.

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
     └──> LLVM Transpiler (llvm_transpiler.py)     ──> [.ll IR] (experimental placeholder)
```

### Extending the Pipeline
* **Adding a target backend**: Decorate your transpiler class with `@TranspilerRegistry.register(aliases=[...], display_name=..., default_extension=...)` in `sapphire/code_gen/`. `BaseTranspiler.__init_subclass__` enforces `@abstractmethod` completeness at class definition time (pass `allow_abstract=True` or inherit `ABC` for intermediate abstract bases).
* **Keeping the toolchain in sync**: When modifying `grammar/Sapphire.g4`:
  1. Regenerate ANTLR files into `sapphire/parser/gen/`:
     ```bash
     pipenv run antlr
     ```
     Ensure all four generated files (`SapphireLexer.py`, `SapphireParser.py`, `SapphireListener.py`, `SapphireVisitor.py`) are updated.
  2. Update `sapphire/parser/ast.py` and `sapphire/parser/ast_builder.py`.
  3. Update `sapphire/semantics/type_checker.py` and `sapphire/semantics/symbol_table.py`.
  4. Update `sapphire/code_gen/base_transpiler.py` and the Python and Lua
     transpilers/emitters (`python_transpiler.py`, `python_expr_emitter.py`,
     `python_stmt_emitter.py`, `lua_transpiler.py`, `lua_expr_emitter.py`,
     `lua_stmt_emitter.py`). (`llvm_transpiler.py` is a frozen experimental
     placeholder superseded by the planned Rust/LLVM compiler; only update it if
     explicitly requested or if an abstract `BaseTranspiler` method signature
     changes.)
  5. Regenerate the VS Code TextMate grammar via `python3 tools/vscode-extension/scripts/generate_grammar.py`.
  6. Add or update unit tests in `sapphire/` and end-to-end tests in `testing/e2e/`.

## 2. Semantic & Runtime Invariants
* Preserve existing semantic and codegen helpers when adding orthogonal checks rather than rewriting unrelated passes.
* **Slotted AST, Symbol, Type, and `semantic_context.py` metadata models**: `ASTNode`, `SourceSpan`, `NamedSpan` (`sapphire/parser/ast.py`), and the metadata record dataclasses in `sapphire/semantics/semantic_context.py` (`CallResolution`, `MemberResolution`, `StructInitializerPlan`, `ClosureCaptures`) use `@dataclass(..., slots=True)` (`eq=False` on `ASTNode` for identity hashing in `dict[ASTNode, ...]` side-tables); `Symbol`, `Type`, `StructField`, and `StructMethod` use `__slots__`. Never monkey-patch undeclared attributes onto them. Any `init=False` `ASTNode` subclass must declare all instance fields as class-body annotations and call `self._init_base_fields()` at the start of `__init__`. Never traverse AST nodes via `node.__dict__` or `vars(node)` — use `node.iter_fields()` or `dataclasses.fields(node)`. Store parser/LSP positions in `SourceSpan`/`NamedSpan` (never ad-hoc `*_line`/`*_column`/`*_length` or `*_info` dicts).
* **Static typing over `getattr`/`hasattr`/`setattr`**: Prefer declared typed fields and `isinstance(...)` narrowing across parser, semantics, codegen, and LSP; reserve dynamic attribute lookup for visitor `visit_<Class>` dispatch, `ASTNode.iter_fields()` / `dataclasses.fields()`, `__abstractmethods__`, and external boundaries (`argparse.Namespace`, `pygls`). Store all semantics-to-codegen metadata in `SemanticContext` (auto-bound from `ProgramNode.semantic_context` when omitted), query types via `self.get_inferred_type(node)`, and use `BaseTranspiler`'s stackable `OutputBuffer` / `EmitterState` (`scoped_buffer`, `capture_expr`) instead of spawning sub-transpilers.
* Core diagnostics and stable `ErrorCode` constants live in `sapphire/common/diagnostics.py` and `sapphire/common/error_codes.py` — never import `sapphire.cli.*` from parser or semantics modules. In `TypeChecker._make_diagnostic()`, always run `_infer_diagnostic_metadata()` before falling back to `classify_error_code()` so fix-it hints are preserved.
* Follow Sapphire syntax conventions: generic trait impls use `impl Trait for Struct<T>` (never `impl<T>`); never use `new` for constructors or runtime helpers (use `__init__` / `.init`); the built-in string type is capitalized `String`.
* In Python and Lua runtime preambles, `SapphireObject` clones delegate missing lookups to `__proto__`; per-instance lifecycle flags (e.g. `_sapphire_disposed_`) must inspect own storage (`__dict__` / `object.__setattr__` in Python; `rawget`/`rawset` in Lua), and implicit `clone` must inherit the source object's `__arena`.
* In Lua 5.1 codegen and `sapphire/lib/std/*.lua`, never store raw `nil` for Sapphire `none` in tables, `[T?]` arrays, proto overrides, optional struct field overrides, or default-param checks — use the `_SP_NONE` sentinel (`_SP_RT.NONE`) and explicit unpack counts. Never use `a and b or c` as a ternary when `b` can be `false`/`nil`, do not rely on Lua 5.3+ `math.type` or `//`, and keep runtime helpers inside `local _SP_RT = {}` to stay well below Lua 5.1's 200-local limit.
* In `LuaTranspiler`, defer source-map registration in `visit()` via `_pending_source_mapping` and flush on the first non-whitespace `emit()` (after `newline()` has advanced `current_line`/`current_column`) to avoid off-by-one line mappings.
* For RAII values moved into non-constructor, non-intrinsic calls (`consume(move a)`), callers must schedule deterministic teardown via `_record_consumed_call_moves` / `_drain_pending_destroy_moved_vars` before nulling or returning (callees receive scoped borrows and never destroy parameters; CPython GC masks leaks that break Lua 5.1).
* Never mutate AST nodes in place during transpilation, always use lexical scope stacks for nested blocks across all backends (Python, Lua, LLVM), evaluate non-trivial receivers/indices once into temporaries, and capture shadowed host builtins (e.g. `abs`) before defining stdlib functions.
* **Emitter state isolation & local shadowing**: Snapshot and restore per-branch and per-nested-function emitter state (`_lifted_short_circuits`, `_lifted_matches`, `_in_del_repeat`) across multi-clause `guard` `else` blocks and lambdas, and pop newly bound `for`, `if let`, and `guard` local names from `_identifier_map` so Lua's `>120`-decl `_MOD.<name>` spill never shadows locals.
* **Pre-RAII return evaluation**: Only `LiteralNode` returns can skip pre-evaluation before RAII teardown; `IdentifierNode` returns must still be captured into a temporary first because a local `__del__()` can mutate globals or shared state.
* **Nested optionals (`T??`) & runtime sentinels**: Apply `_nested_opt_wraps` (`_SapphireSome` / `_SP_RT._some`) inside array and map literals as well as assignments/returns, unwrap them in `_sapphire_del` / `_sapphire_copy`, and identify internal Lua runtime tables (such as `_SharedRef` control blocks) via explicit private sentinel keys (`_sp_cb = true`) rather than duck-typing user field names.
* **Structured subprocess I/O**: CLI runners (`sapphire test`) must exchange pass/fail counts, test records, and `user_message` via structured JSON files rather than scraping `[ PASS ]`/`[ FAIL ]` or regex-parsing parenthesized messages from stdout.
* In `sapphire/lib/std/`, fallible APIs returning `T?` or `bool` must return `None`/`nil`/`false` on expected failure (e.g. `utf8.offset`, `fs.read_file`), whereas non-optional APIs must fail-fast/panic consistently across both Python and Lua on invalid inputs (`math.ceil`/`floor` on non-finite floats, `os.set_env` on empty/`=`/NUL keys, `time.sleep` on non-finite durations).
* In `TypeChecker`, `self.moved_symbols` stores `VariableSymbol` instances (not string names); check `sym not in self.moved_symbols and not sym.is_moved`.
* In `sapphire/lsp/`, use `create_server(workspace=...)` rather than a module-level server singleton, convert UTF-16 ↔ Unicode code-point columns at LSP boundaries, treat `end_column` as exclusive, clamp `<EOF>` syntax error spans to length `1`, keep semantic tokens strictly non-overlapping, resolve local declarations before globals, never overwrite open workspace buffers from disk, preserve valid token caches across transient syntax errors while clearing stale caches when a document becomes validly empty or closes (`did_close`) and evicting non-open dependency caches on `did_change_watched_files`, and use horizontal whitespace `[ \t]*` (not `\s*`) in receiver/call regexes so incomplete expressions on prior lines never merge across newlines.
* Keep `tools/vscode-extension/` compiled as CommonJS (`"module": "node16"` without `"type": "module"`) with `engines.vscode` compatible with `vscode-languageclient`, and keep `tools/vscode-extension/out/` untracked.

## 3. Python Code Quality Standards
* Target Python `>=3.12` with PEP 585/604 annotations (`list[...]`, `dict[...]`, `T | None`), 2-space indent, and ≤ 80-char lines on production code (enforced by `pipenv run lint` with Ruff `["E", "F", "B", "I", "W", "UP"]` and `pipenv run typecheck` with Pyright). Avoid wildcard imports (`import *`) and import-time `sys.path` mutations.
* **Typed mixins**: Use `if TYPE_CHECKING:` host base classes (`_TypeCheckerBase`, `_PythonTranspilerBase`, `_LuaTranspilerBase`) on visitor/emitter mixins. Inherit `_TypeCheckerBase` only on root mixins (`MemberAccessVisitorMixin`, `ControlFlowVisitorMixin`) so subclasses inherit it transitively without MRO conflicts.
* **Module size**: Aim for a soft maximum of ~1,000 lines per non-test implementation file in `sapphire/` (excluding `sapphire/parser/gen/`). Split larger analyzers or transpilers into cohesive mixins/helpers (e.g., `*_visitor.py`, `*_emitter.py`, `*_runtime.py`), and re-export public symbols from the original module for backward compatibility.
* **Function size & comments**: Aim for soft maximums of ~50–80 lines for standard functions/helpers and ~80–120 lines for AST visitors/dispatchers (splitting multi-responsibility blocks rather than adding `# 1. ...` section banners). Add inline comments for "why, not what": cross-pass `SemanticContext` side-tables, ownership/freeze/escape invariants, target-backend asymmetries (e.g. Lua 1-based indexing), and ordering constraints.

## 4. Testing & Verification Standards
* **No test masking via `self.skipTest()`**: Only skip tests if optional prerequisite binaries (e.g. `lua`) are genuinely absent from `PATH`. Never catch runtime errors or non-zero exit codes to call `self.skipTest()`; failures must fail with `self.fail()`.
* **Strict semantic checks**: Never wrap `TypeChecker().check(ast)` in blanket `try...except Exception: pass` in transpiler tests unless testing compile-time rejection.
* **Process & DI isolation**: `run_tests_python()` runs in an isolated subprocess (matching `run_tests_lua()`) — do not mutate `sys.path` or `sys.modules` in-process. Use `TranspilerRegistry.create_isolated()` / `TranspilerRegistry.scoped()` for backend registry tests, and pass `workspace=FakeWorkspace(...)` to `SapphireLanguageServer` / `create_server()` (never mock `ls.protocol._workspace`).
* **Shared test helpers & typed fixtures**: Prefer `parse_source()`, `parse_and_check()`, `check_source()`, `TypeCheckerTestBase`, and `FakeWorkspace` from `testing/test_utils.py` over duplicating lexer/parser boilerplate. Construct real `ASTNode`/`Symbol`/`Type`/`SemanticContext` instances (or `MagicMock(spec=...)`) in tests rather than ad-hoc dummy classes, `SimpleNamespace` mocks, or monkey-patching slotted AST nodes.
* **True backend verification**: Do not rely purely on substring matching. For LLVM IR, verify structural integrity via `llvmlite.binding.parse_assembly(ir).verify()` and assert execution output with MCJIT where feasible.
* **Cross-backend parity & `testing/` updates**: For every compiler/transpiler bug fix, semantic change, new language feature, or stdlib API affecting `.sp` runtime behavior, run both `pipenv run sapphire test` and `pipenv run sapphire test -t lua`, add or extend `testing/e2e/*_test.sp` (registered in `testing/e2e/_expectations.py`, enforced by `SemanticParityTest.test_all_e2e_tests_have_expectations`), and add parity tests in `sapphire/code_gen/transpiler_parity_test.py` covering edge values (`none`, `false`, `0`, `NaN`, negative indices, Unicode) plus negative compile-time tests for new semantic rules. Update `testing/diagnostics/` golden snapshots when diagnostic formatting or codes change; unit tests in `sapphire/` alone suffice for strictly CLI/driver/filesystem changes with no `.sp` runtime impact. In Lua 5.1, `-0.0 >= 0` is `true`, so integer-returning runtime/stdlib helpers (`_sapphire_cast_int`, `_sapphire_trunc`, `_sapphire_div`, `math.ceil`/`floor`) must add `+ 0` on both `>= 0` and `< 0` branches (and differential harnesses comparing `tostring()` output should normalize `-0.0`).
* **Runnable sample execution**: Non-host-bound scripts in `samples/` must execute cleanly with exit code 0 in `samples_compilation_test.py`.
* **Standard library & negative runtime coverage**: Additions to `sapphire/lib/std/` require unit tests for happy paths and boundary values. Verify runtime safety guards (`.get()` bounds checks, nil coalescing, coroutine exhaustion) in `testing/e2e/negative_runtime_test.sp`.
* **Modular test files & zero-dependency CI tooling**: Add new unit/regression tests to pass- or domain-specific modules (e.g., `type_checker_*_test.py`, `*_visitor_test.py`, `*_emitter_test.py`, `soundness_matrix_test.py`, `diagnostics_golden_test.py`) rather than growing monolithic files. Use `.sp.fixture` (not `.sp`) for intentionally failing CLI fixtures so `sapphire test` workspace discovery skips them. Note that `python -m unittest discover -s tools` skips hyphenated subdirectories like `tools/vscode-extension/scripts/` (not valid Python identifiers), so keep explicit `-s tools/vscode-extension/scripts` discovery in `Pipfile`. Prefer stdlib-only harnesses (`random.Random`, `ProcessPoolExecutor`, Lua `LUA_INIT` + `debug.sethook`) so CI on Python 3.14/3.15 and bare `lua5.1` stays dependency-free.
* **Coverage-hardening practices**: Statement lifting in Python/Lua codegen bypasses inline expression-emitter paths (`??`, `?.`, `as T?`, `clone ... { ... }`), so test those constructs inside single-expression lambdas as well as standalone statements. Deduplicate multi-branch helpers shared across passes or LSP providers (e.g. `resolve_member_chain` between completion and signature help) so branch coverage is not fragmented across copy-pasted loops, and keep automated drift tests for generated artifacts (such as the `Sapphire.g4` ↔ `sapphire.tmLanguage.json` check in `tools/vscode-extension/scripts/generate_grammar_test.py`).
* **Targeted coverage runs**: `pipenv run coverage` runs the full `Pipfile` script; for single-file coverage checks, invoke `pipenv run python -m coverage run ...`.
* **Cross-backend integration & verification commands**:
  ```bash
  pipenv run lint && pipenv run typecheck
  pipenv run test-fast
  pipenv run coverage && pipenv run coverage-lua
  pipenv run sapphire test && pipenv run sapphire test -t lua
  ```

## 5. LuaJIT codegen & profiling guidelines

### Profiling LuaJIT & Love2D
* Use `luajit -jp=vlF` (`jit.p`) to inspect VM states (`Compiled`, `Interpreted`, `C code`, `GC`) alongside per-line hotspot percentages.
* Use `luajit -jv` (`jit.v`) to identify trace compilation aborts (such as `NYI: bytecode FNEW`, `NYI: bytecode UCLO`, or `inner loop in root trace`) and `luajit -jdump` when inspecting IR/mcode for a specific hot trace.
* Time hot paths with `love.timer.getTime()` in Love2D or LuaJIT FFI `clock_gettime(CLOCK_MONOTONIC)` in headless `luajit` benchmarks.
* Never use `debug.sethook` when profiling JIT-compiled code: Lua debug hooks disable or abort LuaJIT trace compilation, skewing measurements toward interpreter overhead.

### Transpiler invariants for Python & LuaJIT

* **No statement-level IIFE closures**: Never emit `(function(...) ... end)()`
  in Lua or `(lambda ...)(...)` in Python statement-level expression paths. Both
  `FNEW` (closure creation) and `UCLO` (upvalue close) are NYI in LuaJIT 2.1,
  aborting trace compilation and creating per-iteration GC pressure. Lift `??`,
  `?:`, optional `?.` member/call/intrinsics, optional primitive `as T?` casts,
  and `CloneNode` blocks into straight-line `local` + `if` blocks in Lua and
  walrus/straight-line forms in Python.
* **Shared Lua metatables & direct Python `__dict__`**: Prototype, CoW proxy,
  and smart-ref metatables in `lua_runtime.py` must be shared module-level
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
* **Fixed-arity constructors, optional defaults & unboxed multi-return**: Emit
  fixed-arity `Struct._new(...)` and non-`@export` optional-default functions in
  Lua (padding omitted optional non-`none` defaults with `_SP_RT._SP_UNSET`,
  never sending `_SP_UNSET` to `@extern` or `= none` params, while keeping
  `_SP_UNSET` checks in `Struct._new` for all optional fields with explicit
  defaults including `= none`), unbox multi-return `ReturnNode` and multi-yield
  `MatchExprNode` into multiple locals, spill Lua modules exceeding 120
  top-level declarations into `local _MOD = {}`, and hoist Python coroutine
  generators (`_sp_gen_*`) to module/class scope.
* **Codegen metadata & edge-case pitfalls**:
  * `ExportStmtNode` lives on `program.export_block` (not
    `program.declarations`); inspect `program.export_block` whenever collecting
    exported symbols for constructor inlining or diamond destructor guards.
  * Initialize transpiler metadata collections in `BaseTranspiler.__init__` and
    store layout/call metadata (`canonical_struct_fields`, `struct_init_plans`,
    `CallResolution`, `MemberResolution`) in `SemanticContext` (auto-bound from
    `ProgramNode.semantic_context` in `BaseTranspiler._collect_struct_metadata`,
    so harnesses that omit `semantic_context` still work without monkey-patching
    slotted AST nodes).
  * Struct class aliases (`let Alias = MyStruct;`) infer `StructType` on the
    identifier; guard fast-path struct copy helpers (`_sp_copy` / `_copy`)
    against class objects (`v is Cls` / `v == Cls`) and skip known struct class
    identifiers in `_classify_value_copy`.
  * Only fold multi-clause Python `guard` `else` blocks via `_guard_ok` when no
    clause binds an owned destructible struct (to prevent `UnboundLocalError`
    when teardown runs after an earlier clause fails).
  * Remove superseded emitter helpers and unused imports immediately when
    refactoring codegen paths so uncovered legacy branches do not trip the 93%
    Python statement+branch coverage gate.
* **Loop-free runtime fast-paths**: Keep hot runtime helpers (`_unwrap_read`,
  `_unwrap_write`) loop-free on the common fast-path
  (`type(obj) ~= "table" or getmetatable(obj) == nil`) and isolate `while` loops
  in `*_slow` helpers so plain tables/arrays/maps never trigger
  `inner loop in root trace` aborts.
* **Native numeric `for` loops (`FORL`) & stateless iterators**: Lower direct
  `for v in range(...)` and `for v in arr` loops to native Lua numeric `for`
  statements rather than allocating closure/table iterators (reserving
  `_SP_RT._sapphire_range` for first-class `Range` values), and keep
  `_SP_RT._sapphire_iter_array` / `_SP_RT._sapphire_iter_map` stateless.
* **Benchmarking**: Run `pipenv run python testing/perf/bench_transpilers.py`
  (`--compare` / `--save-baseline`) to measure Python and LuaJIT runtime and
  `luajit -jv` trace-abort regressions.


