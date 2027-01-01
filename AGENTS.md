# AGENTS.md — Sapphire Project Agent Guide

This document is the primary operating guide for AI coding agents working in the **Sapphire** repository.

## 1. Project Overview & Status

**Sapphire** is a statically typed general-purpose programming language combining:
1. Systems-language safety and performance (zero-cost abstractions, monomorphization, deterministic memory).
2. Rapid prototyping ergonomics (opt-in prototypal state delegation, live hot-reloading).
3. Modern expressiveness (Swift-style optionals and `guard` clauses, Python-style f-strings and initializers).

* **Compiler Toolchain**: Compiles `.sp` files to **Python** (default), **Lua 5.1 / LuaJIT** (e.g. Love2D), and standalone **native executables / LLVM 18 IR** (`-t native`, `-t llvm`) via the Stage 1 Rust/LLVM backend (`compiler/`).
* **Tooling**: Built-in test runner (`sapphire test` across Python, Lua, and Native), LSP server (`sapphire/lsp`), and VS Code extension (`tools/vscode-extension`).
* **Roadmap**: Stage 2 ports the parser, semantic analyzer, and MIR lowerer to Rust (`compiler/`) while expanding multi-platform native ABI, DWARF debugging, and isolate concurrency (see [`docs/roadmap.md`](docs/roadmap.md)).

## 2. Core Philosophy & Language Non-Negotiables

When authoring Sapphire code or extending the compiler, always uphold these invariants:

* **Zero-vtable polymorphism by default**: Standard structs use syntactic delegation (composition + forwarding) and traits use compile-time monomorphization / closed tagged unions. Vtables are strictly isolated to `Dynamic<Trait>`.
* **No struct up-casting**: `Child as Parent` is prohibited to prevent object slicing.
* **Lifetime-annotation-free borrow checker (local borrow checker)**: Non-primitives pass by constant reference by default; mutable parameters require `var`. Because Sapphire omits first-class reference types (`&'a T` / `T&`), borrows are second-class (never stored in structs, collections, or return types) and checked intraprocedurally via non-lexical lifetimes (NLL), call-site exclusivity, and escape checks—preventing aliasing and dangling-reference bugs without lifetime annotations.
* **Deterministic resource management**: Structs support LIFO RAII via `__del__()` (making them move-only, with RVO). Dynamic prototypes (`proto` / `clone`) reside in lexically scoped `Arena`s with escape checking and copy-on-write on nested reference mutations.
* **No throwable exceptions**: No `try`/`catch`/`throw` in user code; use optionals (`T?`), multiple return values, `guard`, and `match`. Unrecoverable runtime invariant violations and invalid inputs to non-optional stdlib functions (`math.ceil`/`floor` on `NaN`/`Inf`, `os.set_env` invalid keys, `time.sleep` non-finite durations) intentionally panic / fail-fast across Python, Lua, and Native LLVM backends.
* **Idiomatic Sapphire & minimal annotations**: Avoid copying Rust naming or patterns (such as `_mut` suffixes) for their own sake—prefer Sapphire's own conventions (`var` bindings, `in_place = true` named arguments, zero lifetime syntax). Avoid introducing new `@` annotations unless an annotation-free default or reusing an existing annotation (such as `@extern`) is not cleaner. Before proposing stricter ownership or borrow-checking rules, audit existing `.sp` codebases (`sapphire/`, `samples/`, `testing/`) and verify native LLVM AOT safety invariants.
* **Formatting & module rules**: Max 80 chars per line, 2-space indent, explicit semicolons (`;`) on all statements (except `export { ... }` manifest blocks, which belong near the top of the file right after grouped imports), no redundant module aliases, avoid single-character identifiers (except obvious index loop variables like `i`/`j` or `x`/`y` on position structs when `col`/`row` are not clearer), short focused functions, descriptive comments on types/traits/functions (plus "why" comments on nontrivial logic), and no executable procedural statements at module scope.

For full syntax, types, and Love2D bindings, consult the `sapphire-lang` skill (`.agents/skills/sapphire-lang/SKILL.md`) and [`docs/SPEC.md`](docs/SPEC.md).

## 3. Repository & Documentation Map

* `grammar/Sapphire.g4` — ANTLR4 grammar specification.
* `sapphire/` — Compiler, AST, semantic analyzer, MIR bridge, transpilers, CLI, and LSP (see `sapphire/AGENTS.md` and [`docs/compiler.md`](docs/compiler.md)).
* `compiler/` — Rust MIR passes, LLVM backend, and native runtime (`sapphire-runtime`) workspace (see `compiler/AGENTS.md` and [`docs/mir_design.md`](docs/mir_design.md)).
* `sapphire/lib/` — Sapphire standard library (`sapphire/lib/std/`) and Love2D bindings (`sapphire/lib/love2d/`).
* `samples/` & `testing/` — Sample programs (see [`samples/AGENTS.md`](samples/AGENTS.md)) and cross-backend E2E tests.
* `docs/` — Language docs (see [`docs/README.md`](docs/README.md), [`SPEC.md`](docs/SPEC.md), [`design.md`](docs/design.md), [`ownership.md`](docs/ownership.md), [`quickstart.md`](docs/quickstart.md), [`style_guide.md`](docs/style_guide.md), [`development.md`](docs/development.md), [`builtins.md`](docs/builtins.md), [`stdlib.md`](docs/stdlib.md), [`host_interop.md`](docs/host_interop.md), [`testing.md`](docs/testing.md), [`compiler.md`](docs/compiler.md), [`luajit.md`](docs/luajit.md), [`mir_design.md`](docs/mir_design.md), [`roadmap.md`](docs/roadmap.md), [`proposals.md`](docs/proposals.md), [`ai_agents.md`](docs/ai_agents.md), `*_comparison.md`, and [`docs/AGENTS.md`](docs/AGENTS.md)).
* `web/` — Astro documentation & playground site ([`web/AGENTS.md`](web/AGENTS.md)).
* `.agents/skills/` — On-demand agent skills: `sapphire-lang` (writing `.sp` code), `sapphire-compiler-feature` (end-to-end compiler/grammar/stdlib checklist), `sapphire-rust-compiler` (Rust MIR/LLVM/runtime workspace conventions and parity workflow), `sapphire-red-team` (adversarial compiler PR auditing across runtime, LLVM IR, MIR passes, and Stage 2 Rust frontend parity), `sapphire-review-loop` (tiered Rule-of-Five convergence review workflow for designs, PRs, and code-health audits), `sapphire-luajit-perf` (LuaJIT profiling and hot-path codegen invariants), `sapphire-lsp` (LSP and VS Code extension), and `sapphire-web` (Astro site and Pyodide playground).

## 4. Essential Commands

```bash
# Run Python compiler/LSP unit tests (parallel or serial)
pipenv run test-fast
pipenv run test

# Lint, typecheck & coverage (Python statement+branch gate and Lua stdlib report)
pipenv run lint
pipenv run typecheck
pipenv run coverage           # parallel unit tests + >=94% coverage + HTML report
pipenv run coverage-ci        # same without HTML generation (used by CI)
pipenv run coverage-diff      # >=95% line coverage on changed Python lines vs main
pipenv run coverage-diff-fast # targeted parallel coverage + >=95% diff gate
pipenv run coverage-lua
pipenv run coverage-rust-diff # >=90% line coverage on changed Rust lines vs main
# Note: invoke raw coverage CLI via `pipenv run python -m coverage ...`
# (`pipenv run coverage` executes the Pipfile script above).

# Run native Sapphire tests in parallel (Python & Lua 5.1)
pipenv run sapphire test -j 0
pipenv run sapphire test -t lua -j 0

# Type-check a Sapphire file and transitive imports
pipenv run sapphire check samples/overview.sp -t lua --json

# Transpile & execute a Sapphire program
pipenv run sapphire samples/overview.sp
pipenv run sapphire samples/overview.sp -t lua
```

## 5. General Agent Guardrails

* **Prefer `jj` over `git` directly**: Use Jujutsu (`jj`) rather than raw `git`
  commands for version control (`jj status`, `jj diff`, `jj log`, `jj new`,
  `jj commit`, `jj rebase`, `jj bookmark`, `jj git fetch`, `jj git push`)
  whenever `jj` is installed (`.agents/setup.sh` preinstalls `jj` and colocates
  it with `.git`; in a plain Git clone, run `jj git init --colocate` first).
  Only invoke `git` directly when `jj` is unavailable or a helper script expects
  a Git ref (for example, `tools/diff_coverage.py --base origin/main` compares
  against Git `HEAD`, which maps to `@-` in colocated `jj` after committing).
* **Sync with `main@origin` first**: Always fetch (`jj git fetch`) and start new
  feature work on top of the latest `main@origin` (`jj new main@origin`) rather
  than a stale local `main` bookmark. Create or update a bookmark on the
  committed change (`jj bookmark set <name> -r @-`), push with
  `jj git push -b <name>`, and pass `--head <name>` to `gh pr create` (since
  colocated `jj` keeps Git on a detached `HEAD`). Before opening a stacked PR,
  verify whether the base PR has already merged
  (`gh pr view <num> --json state`) and rebase onto `main@origin`
  (`jj rebase -s <rev> -d main@origin`) if so.
* **Test coverage before refactoring**: Before refactoring code, verify that
  existing tests sufficiently cover the affected behavior (and add missing
  unit/integration tests or pin deterministic baselines first) so refactors are
  validated safely.
* **Preserve documentation & comments**: Do not delete or mangle docstrings,
  inline architectural comments, or existing specs. Update `docs/SPEC.md`,
  `docs/ownership.md`, `docs/compiler.md`, `docs/mir_design.md`, or
  `docs/builtins.md` when modifying language semantics or built-ins, and record
  deferred or rejected language features in `docs/proposals.md` (summary table +
  dedicated subsection). Avoid prematurely renaming established documentation
  files until a transition is finalized.
* **Markdown conventions**: Keep lines ≤ 80 characters (except links and
  `docs/releases/*.md`, where unwrapped paragraphs and bullets avoid hard
  `<br>` breaks on GitHub Releases), use sentence case for headings, avoid
  horizontal rules (`---`), and ensure any edited complete Sapphire sample in
  Markdown compiles cleanly.
* **Phased planning**: For cross-cutting compiler or specification initiatives
  spanning multiple subsystems, structure plans into small, independently
  testable phases (targeting 1–2 related proposals per PR when independent) and
  pause after each phase for review unless asked to run continuously. Prefer
  sequential single-agent execution (1 branch/PR per phase, 1 commit per fix)
  for coupled compiler, semantics, and codegen phases; only parallelize truly
  disjoint surfaces (e.g., `web/` vs. `sapphire/lsp/`).
* **Rule-of-Five convergence reviews**: When asked to "run Rule-of-Five" or
  "run the convergence loop" (and by default on high-risk compiler, language,
  MIR/LLVM, or Stage 2 PRs), load the `sapphire-review-loop` skill
  (`.agents/skills/sapphire-review-loop/SKILL.md`). Use tiered pass budgets
  (2 passes for small fixes, 3 for medium changes, up to 5 for major designs
  and high-risk PRs), shift review lenses on every pass, isolate adversarial
  red-team and architecture/code-health passes in fresh subagents, stop early
  when two consecutive distinct-lens passes find zero substantive issues, and
  record a compact convergence log table. Periodically run its standalone
  code-health pass to keep agent-driven bloat in check.
* **When to update `testing/`**:
  * Add or extend native `testing/e2e/*_test.sp` fixtures (registered in
    `testing/e2e/_expectations.py`) whenever adding or modifying any Sapphire
    construct, built-in method, operator, stdlib API, or cross-feature
    interaction that affects `.sp` runtime behavior or Python/Lua parity. Never
    treat Python-only unit tests or Lua transpile-only substring checks as
    sufficient runtime parity coverage.
  * Name all Python test modules `*_test.py` (never `test_*.py`, which
    `pipenv run test` and `tools/parallel_test.py` do not discover). Because
    `testing/e2e/.gitignore` ignores generated `*.py` outputs, explicitly
    whitelist new Python harnesses (`!<name>_test.py`) there. Never import
    `*_test.py` modules from production code under `sapphire/` or `tools/`
    (place shared helpers/fixtures in non-test modules such as
    `tools/native_runner.py` or `sapphire/mir/test_fixtures.py`).
  * `testing/e2e/native_e2e_test.py` and `tools/diff_compiler.py --phase e2e`
    derive their fixture lists dynamically from `EXPECTATIONS` so new E2E
    suites are automatically covered under Native `-O0`/`-O2` and ASan+UBSan
    without silent omissions.
  * When cross-backend parity tests uncover a divergence pinned by a legacy test
    (e.g., silent skip vs. fail-fast panic, missing container RAII teardown, or
    host object-identity `==` on value structs), flag it for review rather than
    assuming the legacy test captures desired behavior; once confirmed as a
    host-runtime leak or transpiler bug, plan fixing Python/Lua to preserve
    write-once portability across interpreted and native backends rather than
    leaving permanent exclusions.
  * Update golden snapshots in `testing/diagnostics/` whenever diagnostic
    wording, error codes, or CLI diagnostic formatting changes.
  * Verify `testing/perf/bench_transpilers.py` benchmarks still compile and
    match Python/Lua parity (`testing/perf/bench_transpilers_test.py`) when
    modifying syntax, semantics, hot codegen paths, or runtime helpers. Lua and
    Python codegen changes share `BaseTranspilerLoweringMixin`
    (`base_transpiler_lowering.py`) and must preserve runtime singleton & trace
    invariants (`_G._SP_RT` / `_sapphire_runtime_singleton_`, no hot-path
    `FNEW` closures/IIFEs, unboxed non-reassigned container `var` parameters,
    and specialized composite `Struct._copy` / `Struct._sp_copy`; see the
    `sapphire-luajit-perf` skill).
  * Unit tests in `sapphire/` alone are sufficient when a change is strictly
    internal to CLI/driver/filesystem behavior (e.g., temporary output paths)
    with no `.sp` runtime impact.
* **Keep CI and release workflows in sync**: Reuse local composite actions under
  `.github/actions/` (`setup-python-env`, `setup-cargo-cache`, `install-antlr`,
  `smoke-test-native-release`) instead of duplicating setup steps across
  `.github/workflows/{ci,release,nightly-fuzz}.yml`, and keep `Pipfile` scripts
  and `docs/development.md` aligned. Extract any workflow script longer than
  ~15 lines into a tested module under `tools/` (e.g.,
  `tools/verify_release_version.py`, `tools/verify_vsix.mjs`) rather than
  inlining heredoc programs in YAML. Keep Pipenv virtualenvs outside the
  repository root (`~/.local/share/virtualenvs`, never `.venv`) so
  `sapphire test` workspace scans do not traverse installed packages, and key
  virtualenv caches on OS, arch, exact Python version, and `Pipfile` +
  `Pipfile.lock`. Keep workflow supply chains hardened: pin GitHub Actions to
  40-char commit SHAs, verify external download checksums (e.g., ANTLR JAR
  SHA-256) and pin CI CLI tool versions without `--skip-lock` fallbacks, pass
  untrusted GitHub context values (such as `github.base_ref`) via `env:`
  instead of inline `${{ ... }}` in `run:` scripts, scope elevated permissions
  (`pages: write`, `id-token: write`) to deploy jobs only, and keep `rust-miri`
  and `native-sanitizers` (ASan+UBSan) blocking.
* **Python/Rust coexistence**: Do not assume the Python compiler/transpiler
  pipeline will be retired; keep docs and plans neutral on long-term
  coexistence.
* **Pre-Completion Checklist**:
  * [ ] `pipenv run lint` (`sapphire/`, `tools/`, `testing/`) and
    `pipenv run typecheck` (including `sapphire/lib/`) pass with zero errors,
    and Biome (`npm run lint`) passes for edited `web/` or
    `tools/vscode-extension/` files (or run `pipenv run check-all` for Python +
    Rust + Web + VS Code together).
  * [ ] `pipenv run coverage-diff-fast` passes per phase (and
    `pipenv run coverage-rust` + `pipenv run coverage-rust-diff` whenever
    `compiler/` changes), and `pipenv run coverage-ci` +
    `pipenv run coverage-diff` pass before opening a PR with zero failures,
    zero errors, and no unexpected skipped tests. Remove `.coverage` after
    checking.
  * [ ] New or modified functions stay small, single-purpose, Python 3.12
    idiomatic, and include "why, not what" inline comments on nontrivial logic.
  * [ ] Affected e2e/integration tests pass across all relevant backends.
  * [ ] Every new or modified `ErrorCode` has an end-to-end `TypeChecker`
    trigger test in `sapphire/common/error_codes_test.py` (not only a synthetic
    `classify_error_code` string).
  * [ ] Any edited complete Sapphire sample code in Markdown files compiles
    correctly.
  * [ ] Newly created files adhere to repository naming and layout conventions.

## 6. Planning (`/plan`)

* Whenever `/plan` is used, always generate the plan as an artifact rather than
  outputting it only inline in chat.
* When updating an existing user-facing artifact (such as a plan or design doc),
  republish it via `write_to_file` (`Overwrite=true` with `ArtifactMetadata`)
  rather than only editing it in place with `replace_file_content`, so the UI
  artifact viewer refreshes to show the latest revision.
* Before finalizing a plan or starting a new change/branch, sync with
  `main@origin` (`jj git fetch` and `jj new main@origin` when the working copy
  is clean) so file counts, baselines, and affected paths reflect upstream.
* For major new compiler subsystems or IR contracts, draft and sign off on a
  dedicated design-doc artifact before starting implementation, and break phases
  into commit-sized sub-phases with colocated unit tests in each commit.
* Split distinct, large follow-on initiatives requiring their own design
  sign-off (such as separate compiler stages) into dedicated plan artifacts
  with approach trade-offs rather than bundling them into an active execution
  roadmap.
* Whenever a plan includes open questions or design trade-offs, include an
  explicit recommendation and concise rationale for each option rather than
  listing bare choices.
* Never start implementing or modifying workspace files after receiving plan
  comments or answers to open questions. Update the plan artifact to reflect
  the feedback, stop, and wait for explicit user confirmation (e.g., "proceed",
  "go ahead", "implement") before making code changes.
* For multi-phase plans, include explicit unit and/or E2E test additions and
  updates inside **each** phase rather than only in a trailing verification
  section.
* For transpiler/lowering changes, plan to document the runtime rationale in
  both inline code comments and the relevant `docs/` guide (e.g.,
  `docs/compiler.md`).
* For major compiler subsystem plans and design docs, run the
  `sapphire-review-loop` design convergence ladder and include its compact
  convergence log table before requesting user sign-off.
