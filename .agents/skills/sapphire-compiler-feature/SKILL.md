---
name: sapphire-compiler-feature
description: >-
  End-to-end checklist for adding or modifying a Sapphire language feature,
  grammar rule, semantic check, transpiler pass, or stdlib API across Python
  and Lua backends, tests, VS Code grammar, and documentation.
---

# Sapphire compiler feature workflow

Use this checklist whenever adding or modifying Sapphire syntax, semantics,
diagnostics, code generation, or standard library APIs.

## 1. Grammar and AST

When modifying `grammar/Sapphire.g4`:

1. Regenerate all four ANTLR4 outputs in `sapphire/parser/gen/`
   (`SapphireLexer.py`, `SapphireParser.py`, `SapphireListener.py`,
   `SapphireVisitor.py`):

   ```bash
   pipenv run antlr
   ```

2. Update `sapphire/parser/ast.py` and `sapphire/parser/ast_builder.py`:
   * Every `ASTNode` subclass uses `@dataclass(eq=False, slots=True)`.
   * Any `init=False` `ASTNode` subclass must declare all instance fields as
     class-body annotations and call `self._init_base_fields()` at the start
     of `__init__`.
   * Store parser/LSP positions in `SourceSpan` / `NamedSpan` (never ad-hoc
     `*_line`/`*_column` or `*_info` dicts).
   * Traverse AST nodes via `node.iter_fields()` or `dataclasses.fields(node)`
     (never `node.__dict__` or `vars(node)`).
   * Keep `ASTBuilder` resilient to ANTLR error-recovered parse trees (guard
     `tree is None`, optional tokens before `.getSymbol()`, and token lists
     before `[0]` indexing) because the LSP runs it on incomplete code.
   * Route all `"..."` and `f"..."` escape decoding (`\n`, `\t`, `\r`, `\0`,
     `\xNN`, `\uXXXX`, and preserved unknown escapes) through
     `sapphire/common/string_escapes.py` (never duplicate escape decoders).

3. Regenerate the VS Code TextMate grammar, keep
   `web/src/lib/sapphire_highlight.ts` keywords/types synchronized with
   `grammar/Sapphire.g4`, and verify no drift:

   ```bash
   python3 tools/vscode-extension/scripts/generate_grammar.py
   pipenv run python -m unittest discover -s tools/vscode-extension/scripts -p "*_test.py"
   ```

## 2. Semantics and diagnostics

* Update `sapphire/semantics/type_checker.py`, `symbol_table.py`,
  `semantic_context.py`, and focused visitor/checker mixins.
* **Unified semantic walkers & checker frame isolation**: Extend
  `ExprDataflowWalker` (`sapphire/semantics/expr_dataflow_walker.py`) for
  expression/match-arm dataflow passes and `ScopedASTWalker`
  (`sapphire/parser/ast_walker.py`) for lexically-scoped scans. When adding or
  modifying expression or type forms (`MatchExprNode`, `RefType`,
  `SharedRefType`, `CoroutineType`, positional/named intrinsic args), update
  the shared walkers and audit `borrow_checker.py`, `arena_checker.py`,
  `control_flow_visitor.py`, and `type_resolver.py` together so no pass
  silently skips the new form. Isolate nested `TypeChecker` state via
  `scoped_checker_frame(...)` (`CheckerFrame`) rather than ad-hoc attribute
  save/restore tuples.
* Transactionally roll back both `self.errors` and `self.diagnostics` whenever
  a speculative semantic check is reverted.
* Store all semantics-to-codegen metadata in `SemanticContext` (slotted
  records: `CallResolution`, `MemberResolution` with `MemberKind`,
  `StructInitializerPlan`, `ClosureCaptures`, `ReturnLoweringPlan`, and
  `GuardLoweringPlan` populated by `lowering_planner.py`) rather than
  monkey-patching AST nodes.
* Define stable `ErrorCode` constants in `sapphire/common/error_codes.py`, long
  explanation prose in `sapphire/common/error_explanations.py`, built-in module
  names in `sapphire/common/builtins.py`, and core diagnostic types plus typed
  `DiagnosticData` quick-fix payloads in `sapphire/common/diagnostics.py`.
  Respect layer boundaries (`common/` never imports upward; `semantics/` never
  imports `code_gen/` or `cli/`). Pass explicit `code=ErrorCode.E_*` and
  structured `data=...` directly at semantic error emission sites rather than
  scraping diagnostic prose in LSP providers, and add an end-to-end
  `TypeChecker` trigger test in `sapphire/common/error_codes_test.py` for every
  new or modified `ErrorCode`.
* In `TypeChecker._make_diagnostic()`, always run
  `_infer_diagnostic_metadata()` before falling back to
  `classify_error_code()` so fix-it hints are preserved.
* Pass `node=` on every `checker.error(...)` call (including declaration and
  struct-layout passes) so CLI snippets and LSP squiggles always have spans.
* In module resolution (`module_resolver.py`), prioritize `lib_dir` for
  `std.*` / `lib.std.*` so local `std/` directories cannot shadow stdlib, but
  keep `lib.love2d.*` resolvable from project-local directories for custom
  engine overrides.
* When adding new generic export forms (structs, functions, or traits), update
  `DeclarationPass._exports_have_generic_struct` so `_module_cache` does not
  drop live `_imported_module_sessions` required for cross-module
  monomorphization.
* In `TypeChecker`, `self.moved_symbols` stores `VariableSymbol` instances
  (not string names): check `sym not in self.moved_symbols and not sym.is_moved`.
* Update `testing/diagnostics/` golden snapshots whenever diagnostic
  wording, error codes, or CLI formatting changes.

## 3. Code generation (Python and Lua 5.1)

* Update `sapphire/code_gen/base_transpiler.py` (along with
  `base_transpiler_lowering.py` for shared lowering analyses and
  `base_transpiler_raii.py` if RAII/layout metadata changes) plus both Python
  and Lua emitters:
  * Python: `python_transpiler.py`, `python_expr_emitter.py`,
    `python_stmt_emitter.py`, `python_stmt_lifting.py`,
    `python_control_flow_emitter.py`.
  * Lua 5.1: `lua_transpiler.py`, `lua_expr_emitter.py`,
    `lua_stmt_emitter.py`, `lua_stmt_lifting.py`,
    `lua_control_flow_emitter.py`.
* Adding a new backend: decorate with
  `@TranspilerRegistry.register(aliases=[...], display_name=..., default_extension=...)`.
  `BaseTranspiler.__init_subclass__` enforces `@abstractmethod` completeness.
* Keep both backends strictly in parity:
  * Never mutate AST nodes or `SemanticContext` in place during transpilation
    (use `scoped_lifted_exprs(...)` and `scoped_non_optional_member(...)`).
  * Isolate nested lambda/function state via `scoped_function_state()`
    (`FunctionFrame`) rather than manual attribute tuples, and keep runtime
    preambles in `sapphire/code_gen/runtime/` as real `.py`/`.lua` assets.
  * Never rewrite emitted code buffers with regex `.sub(...)`; use a
    target-language lexical scanner so strings and comments stay untouched.
  * Evaluate non-trivial receivers/indices once into temporaries, and invoke
    `_record_consumed_call_moves` in lifted call emitters as well as normal
    call emitters.
  * Resolve `var`-param analyses by parameter name, isolate multi-clause
    `guard` bindings so outer identifiers stay visible in `else` branches on
    both backends, and retain captured `SharedRef<T>` values across escaping
    closures and coroutines.
  * Apply `_nested_opt_wraps` inside array/map literals as well as
    assignments and returns, and unwrap in `_sapphire_del` / `_sapphire_copy`.
  * In Lua 5.1, use `_SP_NONE` (`_SP_RT._SP_NONE`) instead of raw `nil` for
    Sapphire `none` in tables/arrays/overrides, avoid `a and b or c` when `b`
    can be `false`/`nil`, avoid Lua 5.3+ `math.type` or `//`, and add `+ 0`
    on both branches of integer-returning helpers to normalize `-0.0`.

* **Code quality & maintainability**:
  * Keep new helpers ≤ 80 LOC and `visit_*` visitors ≤ 120 LOC; stay within
    Ruff `C901` and `tools/code_quality_test.py` ceilings.
  * Annotate subclass overrides (`BaseTranspiler` backends, `ASTBuilder`) with
    `@typing.override`, use `@dataclass(slots=True)`, and prefer shared AST
    walkers or `match`/`case` over new ad-hoc `isinstance` chains.
  * Document cross-pass and backend-lowering invariants with concise "why, not
    what" inline comments and update `docs/compiler.md` when runtime lowering
    changes.

## 4. Standard library (`sapphire/lib/std/`)

* Fallible APIs returning `T?` or `bool` must return `None`/`nil`/`false` on
  expected failure (e.g., `utf8.offset`, `fs.read_file`).
* Non-optional APIs must fail-fast/panic consistently across both Python and
  Lua on invalid inputs (e.g., `math.ceil`/`floor` on `NaN`/`Inf`,
  `os.set_env` invalid keys, `time.sleep` non-finite durations).
* Capture shadowed host builtins (e.g., `abs`) before defining stdlib
  functions.
* Remember that `std/os.lua` captures `local _arg = arg` at load time and
  `std/time.lua` memoizes its clock offset on first `now()`; unit tests mocking
  `_G.arg` or `love.timer.getTime` must clear `package.loaded["std.os"]` /
  `package.loaded["std.time"]` before calling `require`.

## 5. Testing and coverage hardening

* Prefer shared fixtures (`parse_source`, `parse_and_check`, `check_source`,
  `TypeCheckerTestBase`) from `testing/test_utils.py`.
* Add unit tests to pass- or domain-specific modules (`type_checker_*_test.py`,
  `*_visitor_test.py`, `*_emitter_test.py`, `soundness_matrix_test.py`).
* Use `.sp.fixture` (not `.sp`) for intentionally failing CLI fixtures so
  `sapphire test` workspace discovery skips them.
* Statement lifting bypasses inline expression-emitter paths (`??`, `?.`,
  `as T?`, `clone ... { ... }`), so test new expression constructs inside
  single-expression lambdas as well as standalone statements.
* Add or extend native `testing/e2e/*_test.sp` coverage for every user-facing
  construct or cross-feature interaction and register every new file in
  `testing/e2e/_expectations.py`. Never treat Lua transpile-only substring
  assertions as sole runtime coverage; execute on both Python and Lua 5.1.
  When asserting that generated Lua user code omits an internal symbol
  (`assertNotIn`), strip `LUA_RUNTIME_PREAMBLE` first
  (`lua_code.replace(LUA_RUNTIME_PREAMBLE, "", 1)`) so shared runtime helpers
  do not trigger false failures.
* For `sapphire/lib/love2d/*.sp` changes, add Lua codegen and mock-host
  execution checks in `sapphire/semantics/stdlib_test.py`.
* Add edge-value parity tests (`none`, `false`, `0`, `NaN`, negative indices,
  Unicode) and negative compile-time tests in
  `sapphire/code_gen/transpiler_parity_test.py`, and verify benchmark parity
  via `testing/perf/bench_transpilers_test.py`.

## 6. Documentation and verification

* Update `docs/SPEC.md`, `docs/ownership.md`, `docs/compiler.md`,
  `docs/mir_design.md`, `docs/builtins.md`, `docs/stdlib.md`,
  `docs/proposals.md` (for deferred/rejected features), and
  `.agents/skills/sapphire-lang/SKILL.md` when syntax, semantics, or built-ins
  change.
* During multi-phase work, run fast targeted diff-coverage per phase
  (`pipenv run coverage-diff-fast` for Python; `pipenv run coverage-rust` +
  `pipenv run coverage-rust-diff` whenever `compiler/` changes), then run full
  verification once before opening a PR:

  ```bash
  pipenv run lint && pipenv run typecheck
  pipenv run coverage-ci && pipenv run coverage-diff
  pipenv run sapphire test -j 0
  pipenv run coverage-lua
  ```
