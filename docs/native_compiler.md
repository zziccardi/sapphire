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
  several non-standard static guarantees—a lifetime-annotation-free local
  borrow checker, interprocedural `self`-field projection, lexical `Arena`
  outlives checks, and lazy Copy-on-Write (CoW) `proto` delegation.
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
| **1. MIR and LLVM IR verification** | Dual Python and Rust MIR verifiers, canonical printer round-trips ([diff_compiler.py](../tools/diff_compiler.py)), pre-/post-pass `mir_verify`, and direct LLVM IR verification via `sapphire-native verify-ir` / `SAPPHIRE_VERIFY_LLVM_IR=1` (`opt -passes=verify` or `clang -Xclang -llvm-verify-each`) across all `sapphire-llvm` test suites and CI | Malformed CFGs, SSA dominance bugs skipped by release `clang`, type mismatches, missing drops, schema drift between Python and Rust, and broken MIR transforms |
| **2. Safe compiler, C-ABI locks, coverage, and Miri runtime** | `#![forbid(unsafe_code)]` in all compiler crates; `unsafe` isolated to `sapphire-runtime` and gated in CI/release by `cargo +nightly miri test`; cross-crate `offset_of!`/`size_of` C-ABI layout locks ([abi_layout_test.rs](../compiler/sapphire-llvm/abi_layout_test.rs)) verified on both `x86_64` and `arm64`; `cargo-llvm-cov` workspace & PR diff coverage | Compiler memory corruption, raw-pointer aliasing UB, `#[repr(C)]` vs. LLVM struct layout drift, untested codegen branches, unaligned reads, and leaks inside CoW arrays, maps, strings, arenas, protos, and smart refs |
| **3. Cross-arch execution oracle** | Shared E2E expectations ([native_e2e_test.py](../testing/e2e/native_e2e_test.py)), all `@test` suites (`sapphire test -t native -j 0`), all 31 portable samples ([diff_compiler.py](../tools/diff_compiler.py) `--phase 7 --asan`), and fail-fast [panic_parity_test.py](../testing/e2e/panic_parity_test.py) across Python, Lua, Native `-O0`/`-O2`/`-O3`, and both Linux `x86_64` and `arm64` (`ubuntu-24.04-arm`) | Semantic drift, wrong evaluation order, drop-order bugs, AArch64 calling-convention mismatches, and fail-fast panic mismatches (`div/0`, `NaN as int`, OOB indexing, `range` step 0) |
| **4. Sanitizer matrix and `-O2` IR checks** | E2E binaries at `-O0` and `-O2` under `ASan` + `UBSan` in CI and release workflows, scoped `MSan` ([native_msan_test.py](../testing/e2e/native_msan_test.py)) on runtime-free aggregates/unions/coroutines, and `FileCheck`-style `-O2` IR regression tests ([native_opt_ir_test.py](../testing/e2e/native_opt_ir_test.py)) | Use-after-free, buffer overflows, uninitialized stack/padding reads, signed-overflow UB, and silent regressions in `mem2reg`, struct scalarization, or closed-world trait devirtualization |
| **5. Grammar-guided differential fuzzing** | Deterministic 3-way generator ([fuzz_diff.py](../testing/e2e/fuzz_diff.py), [_fuzz_generators.py](../testing/e2e/_fuzz_generators.py)) combining 19 feature families (nested `match`, RAII `__del__`, CoW self-aliasing, eval order, zero-sized structs, closures, closed-world traits, coroutines; 30 PR cases + 200 scheduled nightly cases in [nightly-fuzz.yml](../.github/workflows/nightly-fuzz.yml) at `-O0`/`-O2`/`-O3` + `ASan`/`UBSan`) | Cross-feature interaction bugs that hand-written unit fixtures rarely combine, verified for exact parity across Python, Lua, and Native |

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
* **Cross-OS ABI matrix beyond Linux LP64:** [layout.rs](../compiler/sapphire-llvm/layout.rs)
  exposes `TargetDataLayout` (defaulting to LP64, with 32-bit `wasm32`
  support), `sapphire-runtime` locks C-ABI header layouts with `offset_of!`
  unit tests, CI validates both Linux `x86_64` and Linux `arm64`
  (`ubuntu-24.04-arm`), and the release workflow builds and smoke-tests prebuilt
  `macos-arm64` toolchains. Supporting Windows x64 (LLP64) and broader per-PR
  macOS CI coverage still requires OS-specific linker/ABI testing in CI.
* **Scoped MSan and formal LLVM UB checks:** Scoped MemorySanitizer tests
  ([native_msan_test.py](../testing/e2e/native_msan_test.py)) cover
  runtime-free optionals, padded structs, tagged trait unions, coroutines, and
  drop flags. Extending MSan across `libsapphire_runtime.a` requires building
  the Rust runtime with nightly `-Zsanitizer=memory -Zbuild-std`, and catching
  subtle LLVM-level `poison`/`undef` that LLVM 18 does not exploit yet requires
  targeted formal verification (such as Alive2) when modifying sensitive
  lowering idioms.

### LLVM UB and Alive2 spot-check checklist

When modifying `compiler/sapphire-llvm/` lowering for UB-sensitive constructs,
audit the emitted `.ll` (`sapphire-native emit-ll` + `clang -O2 -S -emit-llvm`)
and spot-check equivalence with Alive2 (`alive-tv`) where applicable:

* **Checked integer division and modulo (`codegen/ops.rs`):** Confirm `rhs == 0`
  and `INT64_MIN / -1` both branch to `@sp_panic` before `sdiv`/`srem`, and
  avoid adding `nsw`/`nuw` flags unless overflow is statically impossible.
* **Checked `float as int` casts (`codegen/ops.rs`):** Confirm `fcmp uno`,
  `>= +2^63` (`0x43E0000000000000`), and `< -2^63` (`0xC3E0000000000000`)
  guard every `fptosi` instruction against LLVM poison.
* **Borrow parameter attributes (`codegen/drops.rs`):** Never emit `noalias` or
  `readonly` on RC-shared closure environments or types where
  `has_interior_mutability` is true, and omit `nonnull`/`dereferenceable` for
  zero-sized types (`layout.size == 0`).
* **Aggregates, `Optional<T>`, and `TraitUnion` (`codegen/mod.rs`):** Zero-init
  tagged storage (`store ... zeroinitializer`) before writing the discriminant
  so copying `none` or smaller union variants never propagates uninitialized
  payload bytes.
* **Entry-block `alloca`s:** Allocate every stack temporary via
  `emit_entry_alloca` so loops cannot grow dynamic stack frames under `-O0`
  or ASan.

## Related documentation

* [Compiler architecture](compiler.md) — Python frontend, semantic passes,
  Python/Lua transpilers, source maps, and LSP.
* [Distinctive language and compiler internals](distinctive_internals.md) —
  Deep dives into prototype lineage exclusivity, native `SpProto` bitmasks,
  `self`-field projection, and `Coroutine` union lowering.
* [LuaJIT internals and lowering](luajit.md) — LuaJIT 2.1 primer, Sapphire Lua
  lowering and optimization strategies, and worked IR walkthroughs.
* [MIR design specification](mir_design.md) — Normative MIR data model, pass
  pipeline, native runtime ABI, and ADRs 1–5.
* [Rust frontend and emitter design](rust_frontend_design.md) — Stage 2 Rust
  frontend, optional Stage 3 Lua/Python emitters, and ADRs 6–10.
* [Native workspace README](../compiler/README.md) — Crate map, LLVM 18 IR
  primer, and worked Sapphire-to-`.ll` walkthrough.
* [Core design ideas](design.md) — Sapphire's language pillars, prior-art
  lineage, and genuinely distinctive features.
* [Roadmap and native backend](roadmap.md) — Current Stage 1 status, Stage 2
  pure-Rust frontend plans, and post-0.1 exploration.
