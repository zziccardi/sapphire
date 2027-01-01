---
name: sapphire-review-loop
description: >-
  Structured multi-pass Rule-of-Five convergence review workflow for Sapphire
  designs, /plan artifacts, compiler phases, PRs, and periodic repo-wide
  code-health audits. Use when asked to run Rule-of-Five or the convergence
  loop, before signing off on major plans/design docs, or before merging
  high-risk compiler PRs.
---

# Sapphire Rule-of-Five convergence review loop

Use this skill to run an escalating, multi-pass review loop on a design,
`/plan` artifact, compiler phase, or pull request. Trigger phrases include
"run Rule-of-Five" and "run the convergence loop".

LLMs reason breadth-first: pass 1 solves the problem in broad strokes, pass 2
catches local bugs, and passes 3–4 uncover deep cross-subsystem, adversarial,
and architectural flaws. Never repeat the same generic "review again" prompt;
shift the lens on every pass.

## 1. Tiered scope and anti-churn rules

Select the pass budget by change risk:

| Change tier | Pass budget | Typical scope |
| :--- | :--- | :--- |
| **Small** | 2 passes | Doc edits, isolated bug fixes, single-file helpers |
| **Medium** | 3 passes | New stdlib API, LSP/diagnostic feature, single backend |
| **Large / High-risk** | Up to 5 passes | Design docs, `/plan` artifacts, language features, borrow/arena/MIR/LLVM/runtime changes, Stage 2 crates |

Follow four guardrails across every tier:

* **Distinct lenses**: Each pass audits a different dimension, alternating
  in-the-small correctness with in-the-large architecture.
* **Evidence-backed edits only**: Only modify code or designs for a concrete
  reproducer, a violated documented invariant, or a measurable simplification
  (no speculative style churn).
* **Stop early on convergence**: If two consecutive distinct-lens passes yield
  zero substantive findings, stop and record convergence.
* **Fresh-context isolation**: Run Pass 3 (adversarial red-team) and Pass 4
  (architecture/code-health) in fresh subagents (`invoke_subagent`) so review
  is not anchored on the authoring context.

## 2. Design and plan convergence ladder

Run this ladder on major `/plan` artifacts and design docs before asking for
user sign-off (medium plans may stop after Passes 1, 2, and 5):

1. **Pass 1 — Philosophy and spec alignment**:
   * Audit against `AGENTS.md` §2 non-negotiables (zero-vtable polymorphism by
     default, no struct up-casting, lifetime-annotation-free local borrow
     checker, deterministic RAII, no throwable exceptions, minimal `@`
     annotations, idiomatic Sapphire over copied Rust/TypeScript patterns).
   * Audit existing `.sp` codebases (`sapphire/`, `samples/`, `testing/`) for
     compatibility and precedent.
2. **Pass 2 — Cross-subsystem ripple audit**:
   * Trace every touchpoint across `grammar/Sapphire.g4`, AST/LSP error
     recovery, shared semantic walkers (`ExprDataflowWalker`,
     `ScopedASTWalker`, borrow/arena/coroutine checkers), Python and LuaJIT
     transpilers (trace-abort invariants), MIR schema/passes, LLVM 18, and
     Stage 2 Rust frontend parity.
   * Verify no sibling pass silently skips new AST, expression, or type forms.
3. **Pass 3 — Adversarial edge-case stress test**:
   * Try to break the design on paper before writing code: RAII drop order,
     early `return`/`break`/`continue`, `none`/`false`/`0`/`NaN`/`-0.0`,
     zero-sized types, self-aliasing, nested `proto` CoW, `yield` suspension,
     and cross-module generic monomorphization.
4. **Pass 4 — Existential and simplification critique**:
   * Zoom out and ask whether the design is over-engineered: can we delete a
     layer, reuse an existing primitive, keep one obvious idiom (avoiding
     clever type-system escape hatches), or collapse a cross-language boundary?
5. **Pass 5 — Verification and decomposition check**:
   * Confirm phases are commit-sized and independently testable, with explicit
     colocated unit tests, `testing/e2e/*_test.sp` parity fixtures, `ErrorCode`
     trigger tests, and oracle commands inside **each** phase.

## 3. Implementation and PR convergence ladder

Run this ladder after implementation compiles and core tests pass (small tasks
run Passes 1 and 2; medium tasks run Passes 1, 2, and 5):

1. **Pass 1 — Deterministic gates first** (author context):
   * Clear all mechanical checks before spending LLM review effort:
     `pipenv run lint`, `pipenv run typecheck`, `tools/code_quality_test.py`,
     `pipenv run coverage-diff-fast`, and (when `compiler/` changes)
     `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`,
     `pipenv run coverage-rust-diff`, and `tools/diff_compiler.py`.
2. **Pass 2 — In-the-small diff and parity audit** (author context):
   * Inspect the full diff line-by-line against the relevant domain skill
     (`sapphire-compiler-feature`, `sapphire-rust-compiler`,
     `sapphire-luajit-perf`, `sapphire-lsp`, or `sapphire-web`).
   * Verify Python/Lua/Native parity, temporary `needs_drop` / RAII teardown,
     `SemanticContext` purity, LuaJIT trace-safety invariants, `// SAFETY:`
     justifications, and diagnostic source spans.
3. **Pass 3 — Adversarial red-team pass** (fresh `self` subagent):
   * Invoke a fresh subagent with `.agents/skills/sapphire-red-team/SKILL.md`
     to actively build minimal `.sp` or Rust counterexamples targeting UB,
     `-O0` vs. `-O2` miscompilations, Miri aliasing, ASan/LSan leaks, fuzzer
     crashes, and semantic false-accepts.
   * Fix every reproduced finding and add a permanent regression test.
4. **Pass 4 — In-the-large architecture and code-health audit** (fresh
   `research` subagent):
   * Step back from correctness to inspect maintainability and bloat: files
     or functions approaching `tools/code_quality_test.py` limits, duplicated
     helpers, layer-boundary leaks, brittle regex/heuristic workarounds, and
     missing "why, not what" comments.
   * Refactor while tests stay green and re-verify gates.
5. **Pass 5 — Convergence and landing-the-plane audit** (author context):
   * Confirm every finding from Passes 2–4 has a permanent regression test.
   * Confirm no test or oracle gate was weakened (`only_functions`,
     `expect_llvm_emit`, skipped tests, or lowered coverage).
   * Confirm docs, skills, and `testing/diagnostics/` golden snapshots match,
     `.coverage` artifacts are removed, and a final scan finds zero new
     substantive issues. If Pass 4 made nontrivial refactors, run one more
     quick Pass 2/3 verification before declaring convergence.

## 4. Periodic repo-wide code-health pass

Separate from per-PR convergence loops, periodically run a dedicated
code-health audit across `sapphire/`, `compiler/`, `tools/`, and `docs/` to
catch slow accretion that no single PR triggers:

* Files approaching size ceilings (`tools/code_quality_test.py`) or functions
  with high complexity that should be split by responsibility.
* Duplicated helpers, redundant subsystems, or diverging Python/Lua/Rust
  invariants.
* Dead code, unused fixtures, stale temporary artifacts, or drifting docs and
  agent skills.
* Missing test baselines (verify or add tests *before* refactoring).

Land code-health cleanups as small, focused, behavior-preserving commits with
full gate verification.

## 5. Convergence log format

Record a compact summary table in the `/plan` artifact (before user sign-off)
or PR description (before merge) so reviewers can see what each pass checked:

```markdown
| Pass | Lens | Context | Findings / action |
| :--- | :--- | :--- | :--- |
| 1 | Deterministic gates | Author | Fixed 2 clippy lints; 96% diff coverage |
| 2 | Diff and parity audit | Author | Added missing Lua `_nested_opt_wraps` |
| 3 | Adversarial red-team | Fresh subagent | Fixed `-O2` leak; added e2e regression |
| 4 | Architecture and bloat | Fresh subagent | Extracted shared helper (-85 LOC) |
| 5 | Convergence and landing | Author | Zero new findings; docs/snapshots synced |
```
