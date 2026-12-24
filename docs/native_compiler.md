# Native compiler and verification

Sapphire took an unconventional path to native code: instead of writing a
throwaway prototype compiler and rushing straight into LLVM, we first built a
complete, statically checked compiler targeting Python and Lua—dogfooding the
language spec and toolchain against a non-trivial work-in-progress game
codebase—and then kept that Python frontend as a live **Stage 1 oracle**
feeding a Rust/LLVM 18 backend across a versioned Mid-level Intermediate
Representation (`.smir.json`).

This page documents why we chose that staged architecture, how we validate
correctness across Python, Lua, and native LLVM binaries, and the honest
trade-offs and verification gaps that remain.

## Why build a complete Python and Lua compiler first

Most new systems languages either start directly in C++ on top of LLVM or write
a minimal bootstrap compiler and discard it as soon as basic syntax works.
Sapphire deliberately stayed on Python and Lua through `0.1.x` for three
reasons:

* **Stabilizing novel semantics before paying the LLVM tax:** Sapphire combines
  several non-standard static guarantees—scope-bound exclusivity without
  lifetime annotations, interprocedural `self`-field projection, lexical
  `Arena` outlives checks, and lazy Copy-on-Write (CoW) `proto` delegation.
  Iterating on those rules in Python while dogfooding them on a real
  work-in-progress Love2D game let us refine the ergonomics, diagnostics, and
  LSP workflows in hours rather than weeks.
* **An executable reference oracle:** Having two mature, non-LLVM execution
  targets (Python and Lua) already passing the full end-to-end test suite turns
  native backend bring-up from *"is the language rule wrong or is my LLVM IR
  wrong?"* into straightforward differential testing.
* **A clean, forced architectural seam:** Because Stage 1 crosses a
  Python-to-Rust process boundary via `.smir.json`, the MIR layer cannot reach
  back into AST nodes or semantic side-tables. Every type, layout, borrow, move,
  drop, and closure capture had to be made completely explicit—making the
  eventual Stage 2 pure-Rust frontend a drop-in replacement that can be diffed
  byte-for-byte against Python's canonical MIR output.

## Staged pipeline overview

Sapphire's native compiler is split across two stages anchored on the same
SemVer-versioned MIR contract ([mir_design.md](mir_design.md)):

```mermaid
flowchart LR
    sp[".sp Source"] --> py["Python Frontend (sapphire/)"]
    py --> py_lua["Python and Lua Backends"]
    py --> mir["Verified MIR (.smir.json)"]
    mir --> rs_passes["Rust MIR Verifier and Passes"]
    rs_passes --> llvm["Rust LLVM 18 Backend (.ll)"]
    llvm --> bin["clang + libsapphire_runtime.a -> Native Binary"]
```

* **Stage 1 (implemented in `compiler/`):** The Python frontend
  ([compiler.md](compiler.md)) lowers checked ASTs and `SemanticContext`
  side-tables into `.smir.json` (`sapphire dump-mir --json`), driven directly
  through the unified CLI (`sapphire run -t native`,
  `sapphire build -t native [--release]`, `sapphire build -t llvm`, and
  `sapphire test -t native`). The Rust workspace (`sapphire-mir`,
  `sapphire-mir-passes`, `sapphire-llvm`, `sapphire-native`, and
  `sapphire-runtime`) verifies the MIR, runs mid-level passes
  (`drop_elaboration`, `trait_lowering`, `coroutine_transform`,
  `mir_simplify`), emits LLVM 18 textual IR (`.ll`), and invokes `clang` to
  optimize and link against `libsapphire_runtime.a`. For an LLVM 18 IR primer
  and a worked Sapphire-to-MIR-to-`.ll` example, see
  [compiler/README.md](../compiler/README.md).
* **Stage 2 (planned):** Port the parser, semantic analyzer, and AST-to-MIR
  lowerer to Rust (`sapphire-parser`, `sapphire-semantics`,
  `sapphire-frontend-mir`) so `MirProgram` passes in memory with zero JSON
  serialization, while differential tests verify identical diagnostics and
  canonical MIR dumps against the Python frontend.

## Five-layer correctness validation strategy

Emitting LLVM IR that merely *compiles* is not enough—subtle memory, aliasing,
or optimizer bugs often pass unoptimized `-O0` tests and silently miscompile at
`-O2`. Sapphire validates native output across five independent layers:

| Layer | Mechanism | What it catches |
| :--- | :--- | :--- |
| **1. MIR contract parity** | Dual Python and Rust MIR verifiers, canonical printer round-trips ([diff_compiler.py](../tools/diff_compiler.py)), and pre-/post-pass `mir_verify` | Malformed CFGs, type mismatches, missing drops, schema drift between Python and Rust, and broken MIR transforms |
| **2. Safe compiler and Miri runtime** | `#![forbid(unsafe_code)]` in all compiler crates; `unsafe` isolated to `sapphire-runtime` and tested with `cargo miri test` | Compiler memory corruption, raw-pointer aliasing UB, unaligned reads, and leaks inside CoW arrays, maps, strings, arenas, protos, and smart refs |
| **3. Four-way execution oracle** | Shared E2E expectations ([native_e2e_test.py](../testing/e2e/native_e2e_test.py)), all 353 `@test` cases (`sapphire test -t native -j 0`), all 30 portable samples ([diff_compiler.py](../tools/diff_compiler.py) `--phase 7 --asan`), and fail-fast [panic_parity_test.py](../testing/e2e/panic_parity_test.py) across Python, Lua, Native `-O0`, and Native `-O2` | Semantic drift, wrong evaluation order, drop-order bugs, and fail-fast panic mismatches (`div/0`, `NaN as int`, OOB indexing, `range` step 0) |
| **4. Sanitizer matrix** | Compiling and executing E2E binaries at both `-O0` and `-O2` under AddressSanitizer and UndefinedBehaviorSanitizer (`ASan` + `UBSan`) | Use-after-free, buffer overflows, stack-use-after-scope, signed-overflow UB, and IR bugs exposed by `mem2reg`, SROA, or `@llvm.lifetime.*` |
| **5. Grammar-guided differential fuzzing** | Deterministic generator ([fuzz_diff.py](../testing/e2e/fuzz_diff.py)) combining nested `match`, RAII `__del__`, CoW collections, closures, closed-world traits, and coroutines | Cross-feature interaction bugs that hand-written unit fixtures rarely combine, verified for exact parity between Python and Native (plus optional ASan/UBSan) |

### Parity testing works in both directions

Treating the existing Python and Lua backends as a reference oracle did not
only catch native bugs—it also uncovered subtle **host-runtime leaks** in the
legacy transpilers that had been hidden when only dynamic backends existed:

* **Container-element RAII teardown:** Native execution runs element `__del__`
  destructors when an owned `[GuardedRes]` array leaves scope, exposing cases
  where the legacy Python/Lua transpilers skipped per-element teardown on
  collection exit.
* **Structural value equality on plain structs:** Native lowering compares
  value structs structurally (`Pair { x = 3, y = 4 } == Pair { x = 3, y = 4 }`),
  highlighting where legacy Python/Lua fell back to host object identity.

Both divergences were subsequently fixed across Python and Lua so all three
backends agree—preventing host-VM quirks from quietly becoming accidental parts
of the Sapphire specification.

## Measured performance snapshot

Across the 17-benchmark suite in
[bench_transpilers.py](../testing/perf/bench_transpilers.py) (`--release` /
`-O2` with `clang` 18.1.3 vs. CPython 3.12 and LuaJIT 2.1, verifying identical
checksums across all three targets):

* **Unboxed structs, RAII, arenas, and CoW prototypes:** Native `-O2` runs
  **11x–244x faster than LuaJIT** and **128x–999x faster than CPython** on
  non-folded workloads such as `raii_multi_return` (244x vs. LuaJIT),
  `composite_struct_copy` (150x), `arena_register` (20.6x),
  `optionals_struct_chain` (19.1x), and `proto_clone_read` (11.5x). Two pure
  integer constructor loops (`struct_ctor_init` and `named_arg_reordered_init`)
  constant-fold at compile time via LLVM scalar evolution (`~0.000 ms`).
* **Collection and numeric loops:** Native `-O2` runs **2x–7x faster than
  LuaJIT** on `array_index_loop` (7.1x), `array_sort_lambda` (4.1x),
  `std_utf8_ops` (3.8x), `optionals_casts_div` (2.5x), and
  `struct_physics_step` (2.1x).
* **Current runtime-boundary gaps:** LuaJIT currently beats Stage 1 Native `-O2`
  on `string_ops` (1.69 ms vs. 3.70 ms) and `map_iter_stateless` (0.79 ms vs.
  1.15 ms) because `SpString` and `SpMap` calls cross a non-inlined C-ABI
  boundary into `libsapphire_runtime.a` without cross-language LTO or string
  interning yet.

See the full 17-row table, environment details, and harness commands in
[Measured backend performance](compiler.md#measured-backend-performance).

## Trade-offs, current limitations, and next frontiers

Every compiler architecture makes explicit trade-offs. Being candid about the
current Stage 1 limits keeps future work focused on real risks:

* **Dual MIR maintenance during Stage 1:** While the Python frontend remains
  active, MIR node definitions, serializers, canonical printers, and verifiers
  live in both `sapphire/mir/` and `compiler/sapphire-mir/`. Automated
  round-trip checks keep them synchronized, but every IR addition pays a
  two-language tax until Stage 2.
* **Textual `.ll` and `clang` vs. in-process LLVM:** Emitting LLVM 18 textual
  IR (`.ll`) behind an `IrEmitter` trait and shelling out to `clang` avoids
  C++ binding version churn and keeps `sapphire-llvm` 100% safe Rust. The cost
  is extra compile-time latency (JSON serialization, `.ll` formatting/parsing,
  and external `clang` spawns) and deferred integration for features like
  in-process JIT execution, cross-language link-time optimization (LTO) across
  `libsapphire_runtime.a` (which leaves `string_ops` and `map_iter_stateless`
  paying non-inlined C-ABI call overhead today), and full **DWARF** debug info
  (the standard native debug-information format used by debuggers such as
  `lldb` and `gdb` to map compiled machine code back to `.sp` source lines and
  local variables).
* **Hardcoded LP64 layout assumptions and ABI matrix:** Struct sizes and field
  alignments in [layout.rs](../compiler/sapphire-llvm/layout.rs) and manual
  `declare` prototypes for `sapphire-runtime` currently assume an **LP64**
  data model—the 64-bit Unix convention (used by Linux x86\_64 and macOS ARM64)
  where `long` integers and pointers are 64 bits wide. Supporting Windows x64,
  32-bit platforms, or stricter cross-platform C-ABI struct-by-value calling
  conventions requires querying target data layouts directly and expanding CI
  to test multiple architectures and operating systems.
* **Latent LLVM-level UB beyond ASan and UBSan:** Running `-O0` and `-O2`
  under ASan/UBSan catches memory errors and C-level undefined behavior, but
  neither tool reliably detects subtle LLVM-level `poison`, `undef`, or
  over-eager `noalias`/`inbounds` violations that LLVM 18 happens not to
  exploit yet (and that a newer LLVM release could miscompile). Adding
  MemorySanitizer (`MSan`, for uninitialized reads), explicit
  `opt -passes=verify` checks, and targeted formal verification (such as
  Alive2 on tricky lowering patterns) is the next step for IR hardening.
* **Codegen performance regressions:** Functional parity tests prove *correct*
  outputs, not that LLVM optimizes every abstraction as intended. Adding
  `FileCheck`-style assertions over `-O2` `.ll` output (verifying that `Range`
  loops scalarize, entry-block `alloca`s promote via `mem2reg`, and
  closed-world trait `switch` dispatch inlines) will guard against silent
  performance regressions.

## Related documentation

* [Compiler architecture](compiler.md) — Python frontend, semantic passes,
  Python/Lua transpilers, source maps, and LSP.
* [MIR design specification](mir_design.md) — Normative MIR data model, pass
  pipeline, native runtime ABI, and ADRs 1–5.
* [Native workspace README](../compiler/README.md) — Crate map, LLVM 18 IR
  primer, and worked Sapphire-to-`.ll` walkthrough.
* [Core design ideas](design.md) — Sapphire's language pillars, prior-art
  lineage, and genuinely distinctive features.
* [Roadmap and native backend](roadmap.md) — Current Stage 1 status, Stage 2
  pure-Rust frontend plans, and post-0.1 exploration.
