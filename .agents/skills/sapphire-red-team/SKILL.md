---
name: sapphire-red-team
description: Adversarial compiler verification and red-teaming workflow for Sapphire PRs and phases across Rust runtime (`sapphire-runtime`), LLVM 18 IR (`sapphire-llvm`), MIR passes (`sapphire-mir*`), Python/Lua parity, and Stage 2 Rust frontend crates (`sapphire-parser`, `sapphire-semantics`, `sapphire-frontend-mir`). Use when auditing a compiler PR, searching for soundness holes, UB, memory leaks, or cross-backend divergences before merging.
---
# Sapphire Compiler Adversarial Verification (Red Team)

Use this skill to **try to break** a compiler PR, phase, or crate before merge.
Run it in a **fresh subagent or fresh session** so your probes are not anchored
on the implementation author's assumptions.

Your goal is **evidence-backed counterexamples**, not speculative style
feedback: every reported finding must be paired with a minimal runnable
reproducer and observed failing output.

## 1. Mechanical Diff & Escape-Hatch Audit

Start by inspecting the target diff (`git diff origin/main...HEAD`) or crate
and grepping for high-risk tokens:

```bash
git diff origin/main...HEAD -- compiler/ sapphire/ testing/ tools/ | grep -E \
  "unsafe|allow\(|mem::forget|ManuallyDrop|transmute|from_raw_parts|\
vec!\[0_u8|panic!\(|assert!\(|noalias|readonly|noundef|inbounds|\
only_functions|expect_llvm_emit"
```

Verify each hit:

* `unsafe` appears **only** inside `compiler/sapphire-runtime/`, carries a
  concrete `// SAFETY:` justification, uses `ptr.as_ref()` / `ptr.as_mut()`
  or `NonNull::new(...)` rather than unchecked raw derefs, stages dynamically
  typed FFI elements in `AlignedStagingBuf` (never `Vec<u8>`), and routes all
  runtime failures through `panic_with_str` (never `panic!`/`assert!`).
* No `#[allow(...)]` suppresses safety, unwrap, or dead-code lints without a
  documented invariant.
* No PR silently narrowed `only_functions` in
  `testing/e2e/native_e2e_test.py`, added `expect_llvm_emit=False` in
  `tools/diff_compiler.py`, weakened test assertions, or added test-only
  fallback branches in production code.

## 2. Subsystem Attack Matrices

Select the attack vectors matching the modified subsystems and actively craft
minimal `.sp` programs or Rust unit tests trying to trigger each failure mode.

### A. Native runtime (`compiler/sapphire-runtime/`)

* **Stacked/Tree Borrows aliasing:** Two live `&mut` references or a `&mut`
  coexisting with a raw pointer into the same allocation (verify with
  `MIRIFLAGS="-Zmiri-disable-isolation" cargo +nightly miri test
  --manifest-path compiler/Cargo.toml -p sapphire-runtime`).
* **Self-aliasing & re-entrancy:** Mutating a container with an element read
  from itself (`arr.push(arr[0])`, `arr.insert(0, arr[len - 1])`,
  `map[k] = map.get(k)`), or invoking a user callback (`sort` comparator,
  `__del__`, `__copy__`) that inspects or triggers reallocation.
* **Allocation & integer overflow:** Capacity doubling near `isize::MAX`,
  `elem_size * cap` overflow, negative/OOB indices, and zero-sized elements
  (`elem_size == 0`, empty strings/arrays/maps).
* **Refcount & unwind balance:** Early returns, overwrite-on-insert in maps,
  `WeakRef` expiry (`strong == 0`), and `extern "C"` panic boundaries.

### B. LLVM 18 codegen (`compiler/sapphire-llvm/`)

* **`-O0` vs. `-O2` miscompilations (P0):** Any program whose output differs
  between `-O0` and `-O2` indicates LLVM UB—audit `noalias`, `readonly`,
  `noundef`, `dereferenceable(0)` on ZSTs, and `inbounds` `getelementptr`.
* **Stack growth & entry `alloca`s:** Loops creating temporary structs,
  optionals, protos, or closures must never emit non-entry `alloca`s.
* **C-ABI struct layout drift:** Any edit touching `#[repr(C)]` headers or
  LLVM struct constants must remain pinned by
  `compiler/sapphire-llvm/abi_layout_test.rs`.
* **Numeric & cast edges:** `INT64_MIN / -1`, `INT64_MIN % -1`, div/mod by 0,
  `NaN` / `Inf` / `-0.0` equality and `float as int` casts.
* **RC/RAII leaks:** Temporaries inside `??`, `?.`, rvalue member access,
  multi-return duplicates (`return owned, owned;`), and closure captures under
  `SAPPHIRE_NATIVE_SANITIZERS=address,undefined`.

### C. MIR & passes (`sapphire/mir/`, `compiler/sapphire-mir*`)

* **Drop-flag edge cases:** Partial initialization, conditional `move` in one
  branch, reassignment of RAII locals inside loops, `break`/`continue`/early
  `return` out of nested scopes, and early `return` inside `__del__`.
* **Coroutines & traits:** Locals (enums, optionals, RAII) live across `yield`,
  partial stepping followed by `.reset()`, closed-world `TraitUnion` dispatch
  with zero-sized and multi-field implementors.
* **Verifier & printer resilience:** Deeply nested types/CFGs, cyclic structs,
  `@global` ID `0` vs. return local `_0` confusion, and pre-/post-pass
  `mir_verify` invariants.

### D. Planned Stage 2 Rust frontend (`sapphire-parser`, `sapphire-semantics`, `sapphire-frontend-mir`)

Once Stage 2 pure-Rust frontend crates exist under `compiler/`, treat the
Python frontend as the executable specification oracle:

* **Parser differential attacks:** Probe `<` generic args vs. less-than
  comparisons, `?` optional types vs. ternary expressions, `...` match
  wildcards, nested f-string interpolations, UTF-8 identifiers/strings,
  comments, deep nesting (stack-overflow safety), and syntax error recovery.
  Assert zero parser panics and identical accept/reject decisions vs. ANTLR4.
* **Semantic soundness attacks (false accepts = P0):** Actively construct
  *invalid* `.sp` programs that attempt to bypass:
  * local borrow checking (`borrow` vs. `borrow var` call-site exclusivity,
    NLL local borrows, and interprocedural `self`-field projection),
  * collection iteration freeze (mutating a container while iterating),
  * lexical `Arena` / LIFO declaration-order escape rules,
  * `Ref<T>` self-containment checks (blocking arena/proto leakage),
  * coroutine suspension checks (RAII resources live across `yield`),
  * finite inline `struct` layout checks (recursive value structs).
  Confirm Rust rejects every invalid program with the **exact same `ErrorCode`
  and source span** (`sapphire check --json`) as Python.
* **MIR lowering parity:** Confirm valid programs produce **byte-identical
  canonical MIR** between Python and Rust frontends via
  `tools/diff_compiler.py`.

## 3. Evidence-First Verification Commands

Validate every suspected bug immediately with the fastest matching oracle:

```bash
# Single-fixture Python vs. Lua vs. Native (-O0 & -O2) + ASan/UBSan + .ll dump
pipenv run python tools/diff_compiler.py --fixture <file.sp> --func <fn> \
  --opt both --asan --dump-ll

# Expanded differential fuzzing under ASan/UBSan
pipenv run python testing/e2e/fuzz_diff.py --cases 50 --seed <seed> \
  --opt both --asan

# Runtime UB & aliasing check under Miri
MIRIFLAGS="-Zmiri-disable-isolation" cargo +nightly miri test \
  --manifest-path compiler/Cargo.toml -p sapphire-runtime

# Frontend diagnostic JSON comparison (Python oracle; diff against Rust FE in Stage 2)
pipenv run sapphire check <repro.sp> -t native --json
```

## 4. Reporting & Regression Capture

Report findings in two strictly separated sections:

1. **Confirmed Findings (Reproduced):** For each bug, include severity
   (`P0` soundness/UB/miscompilation, `P1` parity/leak/panic mismatch, `P2`
   edge-case diagnostic drift), the minimal `.sp` or Rust reproducer, the
   exact failing command and observed vs. expected output, and the root cause
   file/line.
2. **Unconfirmed Risks / Audit Notes:** Briefly note any suspicious patterns
   that passed your probes, clearly labeled as unconfirmed so reviewers can
   triage them separately.

Every confirmed finding fixed in a PR must land alongside a permanent
regression test (`testing/e2e/`, `testing/diagnostics/`, or colocated
`*_test.rs`) so the bug class cannot regress.
