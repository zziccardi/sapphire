---
name: sapphire-rust-compiler
description: Guidelines and workflow for building and modifying the Rust MIR, LLVM backend, native runtime (`sapphire-runtime`), and Rust frontend crates under `compiler/`, including Google Rust Style Guide, `#![forbid(unsafe_code)]` boundaries, Python-vs-Rust MIR parity, and Miri/ASan verification.
---
# Sapphire Rust Compiler & MIR Workflow

Use this skill whenever adding or modifying code under `sapphire/mir/`,
`compiler/`, `tools/diff_compiler.py`, or native E2E/panic parity tests.
Consult [`docs/mir_design.md`](../../../docs/mir_design.md) as the normative
MIR specification.

## 1. Style, Modularity & Safety Invariants

* **Flat workspace layout**: Place crates directly under
  `compiler/sapphire-*` with no `crates/` or `src/` wrappers; configure
  `[lib] path = "lib.rs"` (or `[[bin]]` with `path = "main.rs"`) in each
  crate's `Cargo.toml`.
* **Google Rust Style Guide**: Follow
  `https://google.github.io/styleguide/rustguide.html` alongside `cargo fmt`
  and `cargo clippy --all-targets -- -D warnings` (configured by
  `compiler/clippy.toml`: `<= 80` lines/fn including tests, cognitive
  complexity `<= 20`, no production `unwrap()`/`expect()`, `#[must_use]`, and
  `missing_const_for_fn`; use `.is_multiple_of(...)` over `% k == 0`).
* **File size discipline**: Aim for a soft target of `<= 600` LOC per non-test
  `.rs` file (`tools/code_quality_test.py` enforces a hard `<= 1,000` LOC
  ceiling). Split passes, verifiers, printers, and codegen emitters by
  responsibility.
* **Typed errors & RAII cleanup**: Use structured error enums implementing
  `Display + std::error::Error` (e.g., `LlvmCodegenError`, `CliError`) instead
  of `Result<_, String>`, and wrap temporary build artifacts in RAII `Drop`
  guards (e.g., `PrivateTempLlGuard`). Access intrinsic operands in
  `sapphire-llvm/codegen/` via `FunctionCodegen::require_arg` (never unchecked
  `args[i]`), thread `TargetDataLayout` from `TextLlvmEmitter.target_triple`,
  and introduce context/callback structs instead of
  `#[allow(clippy::too_many_arguments | type_complexity)]` (both enforced by
  `tools/code_quality_test.py`).
* **Clear naming & "why" comments**: Avoid needlessly short abbreviations
  across fields, parameters, and locals (`codegen` over `cg`, `type_id` over
  `tid`, `return_type` over `ret_ty`; `i` is fine for obvious indices). Use
  Sapphire MIR names (`Void`, `Lvalue`, `Projection`, `MultiReturn`,
  `TraitUnion`, `StartLocal`/`EndLocal`, `NoOp`, `Switch`, `borrow var`,
  `test func`), prefer `Init` over `New` for runtime/intrinsic constructors,
  and add concise inline `//` "why" comments on non-obvious ABI, dataflow, or
  safety invariants—spelling out opaque compiler/LLVM acronyms (e.g.,
  `getelementptr` instead of bare `GEP`).
* **Safety boundaries**:
  * Put `#![forbid(unsafe_code)]` at crate root of `sapphire-mir`,
    `sapphire-mir-passes`, `sapphire-llvm`, `sapphire-native`,
    `sapphire-parser`, `sapphire-semantics`, and `sapphire-frontend-mir`.
  * Keep all `unsafe` code strictly inside `sapphire-runtime` with explicit
    `// SAFETY:` comments justifying every pointer, alignment, and aliasing
    invariant (enforced by `tools/code_quality_test.py`). Route all runtime
    failures through `panic_with_str(...)` rather than `panic!()`/`assert!()`
    so production binaries never unwind across `extern "C"` (`panic_with_str`
    unwinds under `#[cfg(test)]` for `#[should_panic]` unit tests on Rust-ABI
    helpers). Stage dynamically typed FFI elements in
    `AlignedStagingBuf::new(size, desc.align())` rather than `Vec<u8>` (1-byte
    alignment triggers Miri alignment UB in typed FFI callbacks), including
    when discarding popped/removed elements before invoking `release_elem`. At
    FFI boundaries and when reading struct-held raw descriptor pointers
    (`hdr.key_desc`, `hdr.val_desc`, `hdr.desc`, `fdesc.type_desc`), validate
    via `ptr.as_ref()` / `ptr.as_mut()` / `require_type_desc` (avoiding
    `assert!(!ptr.is_null())` + raw `*ptr` flagged by CodeQL
    `rust/access-invalid-pointer`), pair `SharedRef` payload reads/formatting
    with `blk.strong == 0` expiry checks, and unwrap nullable or
    element-pointer FFI returns (`sp_array_get_ptr_mut`,
    `sp_map_{get,elem,entry_val}_ptr_mut`, `sp_closure_env_data`,
    `sp_shared_retain`, `sp_weak_upgrade`) via `NonNull::new` before
    reading/writing in runtime code and tests.

## 2. Synchronizing Python & Rust MIR Contracts (Stage 1)

Whenever changing MIR schema types, JSON encoding, canonical printing,
intrinsics, or verifier rules:

1. Update `docs/mir_design.md` (and bump `MIR_SCHEMA_VERSION` per SemVer rules
   when altering the wire format).
2. Update `sapphire/mir/{schema,serializer,printer,verifier}.py` and their
   colocated `*_test.py` files, registering every new intrinsic with its
   inclusive `(min_args, max_args)` arity range in `INTRINSIC_ARITY_RANGES`.
3. Update `compiler/sapphire-mir/{ir.rs,types.rs,printer/,verifier/}` and their
   colocated `*_test.rs` files, keeping `KNOWN_INTRINSICS` and
   `INTRINSIC_ARITIES` in 1:1 parity with `sapphire/mir/schema.py`.
4. Run `pipenv run python tools/diff_compiler.py` to confirm byte-identical
   canonical MIR dumps between Python and Rust.

## 3. Testing & Parity Checklist

* **Colocated unit tests**: Every source file `foo.rs` pairs with a colocated
  `foo_test.rs` via `#[cfg(test)] #[path = "foo_test.rs"] mod tests;` (or
  `#[path = "../foo_test.rs"]` from a submodule `mod.rs`), and every Python
  module `foo.py` pairs with `foo_test.py`. Keep test functions `<= 80` LOC
  using compact builders (`LocalDecl::temp`/`named`, helper factories) instead
  of `#[allow(clippy::too_many_lines)]`.
* **Verifier-first testing**: Assert that every lowered or transformed
  `MirProgram` passes `mir_verify` both before and after MIR passes.
* **Runtime soundness**: Run
  `MIRIFLAGS="-Zmiri-disable-isolation" cargo +nightly miri test -p sapphire-runtime`
  (isolation disabled for `SpMap` randomized HashDoS seeding) on pure-Rust unit
  tests for `SpString`, `SpArray`, `SpMap`, `SpArena`, `SpProto`, and smart
  references. Run native E2E suites under AddressSanitizer +
  UndefinedBehaviorSanitizer via
  `SAPPHIRE_NATIVE_SANITIZERS=address,undefined` (on Ubuntu/Debian with
  Clang 18, ensure `libclang-rt-18-dev` is installed). When ASan/LSan reports
  unsymbolized or frame-omitted stacks, rerun with
  `ASAN_OPTIONS=fast_unwind_on_malloc=0` and resolve `+0x<offset>` addresses
  via `addr2line -e <binary> -f`. Keep both native test binaries
  (`sapphire/cli/native_target.py`) and native sample runs
  (`tools/diff_samples.py`) executing in the caller's CWD / `repo_root` (never
  `cwd=tmp_dir`) so repo-relative fixture paths match Python and Lua.
* **Gate commands**:
  ```bash
  # Fast inner-loop gate: Rust fmt/clippy/build/test, Python lint/typecheck/
  # code_quality_test, parallel MIR unit tests, and ASan differential parity
  # (add `--coverage-diff --base origin/main` for isolated >=95% diff coverage):
  pipenv run check-mir --phase 7 --asan
  pipenv run check-mir --phase 7 --asan --coverage-diff --base origin/main

  # Single-fixture debug iteration with LLVM IR dump on failure:
  pipenv run python tools/diff_compiler.py --fixture <file.sp> --func <fn> \
    --opt both --asan --dump-ll

  # Grammar-guided Python vs. Native differential fuzzer under ASan/UBSan:
  pipenv run python testing/e2e/fuzz_diff.py --cases 30 --opt both --asan

  # Full pre-PR verification across all phases and backends:
  pipenv run lint && pipenv run typecheck && pipenv run test-fast
  cargo fmt --manifest-path compiler/Cargo.toml --check
  cargo clippy --manifest-path compiler/Cargo.toml --all-targets -- -D warnings
  cargo build --manifest-path compiler/Cargo.toml -p sapphire-runtime
  cargo test --manifest-path compiler/Cargo.toml --workspace
  pipenv run python tools/diff_compiler.py --phase 0
  pipenv run python tools/diff_compiler.py --phase e2e
  pipenv run python tools/diff_compiler.py --phase 7
  pipenv run sapphire test -t native -j 0
  SAPPHIRE_NATIVE_SANITIZERS=address,undefined pipenv run python -m unittest testing.e2e.native_e2e_test -v
  ```
  (`pipenv run check-all` runs Python + Rust `fmt`/`clippy`/`test` together;
  pass `--full` to also run Python, Lua, and Native Sapphire test suites, or
  `--skip-rust` when working without a Rust toolchain. In CI/release jobs
  that run `sapphire-native` tests, ensure `clang`,
  `rustup component add rustfmt clippy`, and `cargo build -p sapphire-runtime`
  run before `cargo test --workspace`—`cargo test` does not emit
  `libsapphire_runtime.a`, and Cargo places unit-test binaries under
  `target/<profile>/build/<crate>/<hash>/out/`, so runtime lookup must walk
  ancestor directories.)
* **Rust LLVM coverage & `#[no_mangle]` isolation**: Run
  `pipenv run coverage-rust` (or `pipenv run python -m tools.rust_coverage
  --mode unit` locally) and `pipenv run coverage-rust-diff`. Never measure
  `sapphire-runtime` and `sapphire-llvm` in the same `CARGO_TARGET_DIR` under
  `cargo-llvm-cov`: `sapphire-llvm` dev-depends on `sapphire-runtime`, causing
  duplicate unmangled `#[no_mangle]` `sp_*` symbols across object files
  (`warning: N functions have mismatched data`) that silently zero out runtime
  coverage. `tools/rust_coverage.py` isolates `sapphire-runtime` in
  `compiler/target/llvm-cov-runtime` and merges LCOV outputs cleanly.
* **Native E2E harness & shared runner hygiene**:
  `testing/e2e/native_e2e_test.py` and `tools/diff_compiler.py --phase e2e`
  derive fixtures dynamically from `EXPECTATIONS` (enforced by
  `tools/code_quality_test.py`), so every new `testing/e2e/*_test.sp` fixture
  automatically gets `-O0`/`-O2` and ASan+UBSan coverage. Import shared
  native build/run helpers from `tools/native_runner.py` and shared MIR
  fixtures from `sapphire/mir/test_fixtures.py`—never import `*_test.py`
  modules from production files under `sapphire/` or `tools/`. When adding a
  Python harness or fuzzer under `testing/e2e/`, whitelist both the module and
  its `*_test.py` in `testing/e2e/.gitignore`, register the test module in
  `tools/check_mir.py:discover_mir_test_modules(include_e2e=True)` so
  `check-mir --coverage-diff` measures it, and pass `test_mode=True` to
  `transpile_file(...)` whenever executing `@test` functions on the Python
  backend. Unit tests asserting default env-gated behavior (e.g.,
  `SAPPHIRE_NATIVE_E2E_OPT`) must explicitly clear that env var via
  `patch.dict(os.environ, ..., clear=False)` so coverage runs stay hermetic.

## 4. Stage 1 Lowering & LLVM 18 Codegen Cheatsheet

* **Python AST → MIR lowering (`sapphire/mir/lowerer.py`)**:
  * All `sapphire/mir/lowerer_*.py` mixins must inherit `_MirLowererHost` from
    `sapphire/mir/_lowerer_host.py` instead of writing class-body
    `if TYPE_CHECKING:` method stubs (enforced at ≤ 40 LOC by
    `tools/code_quality_test.py`). Never put internal roadmap phase labels
    (e.g., `"Phase 4A"`) in `MirLoweringError` messages.
  * Always invoke `TypeChecker(source_file_path=..., source_content=...).check(ast)`
    — never `checker.visit(ast)`, which skips `DeclarationPass`,
    `StructLayoutPass`, and `LoweringPlanner`.
  * Pass `quiet=True` to `CustomErrorListener` and read `listener.error_messages`
    (`listener.errors` is an `int` error count).
  * Read resolved types from `Symbol.symbol_type` (not `.val_type`); construct
    `EnumVariantConst(def_id=..., variant=<name_str>)` and
    `BinaryOpRvalue(op=..., lhs=..., rhs=...)`.
  * Import `StructType`/`StructMethod` from `sapphire.semantics.types` (never
    directly from `composite_types`, which triggers a circular import).
  * `canonical_struct_fields[decl]` stores `(field_name,
    has_explicit_opt_default)` tuples; `OptionalType` uses `.base_type` (not
    `.inner_type`); `StructType.methods` holds only direct methods (walk
    `parent_types` recursively for inherited methods); explicit `VarDeclNode`
    annotations (`let x: int? = none;`) live on `decl.val_types[idx]`.
  * Repeated `lower_file()` calls hit `ImportLoaderMixin`'s export cache and
    skip `_imported_module_sessions`; backfill missing non-stdlib
    `ModuleSymbol.file_path` sessions from `symbol_table.current_scope.symbols`.
  * Materialize rvalue or coerced `var` arguments (e.g., `OptBox {}` or `none`
    passed to `var box: OptBox?`) into a temporary local before `BorrowVar`.
  * `MoveNode` stores `.name: str` (not `.expr`). Bind move-into-borrow and
    expression RAII temporaries with `start_temp_local` inside `temp_scope()`,
    but bind rvalue optionals unwrapped by `if let`/`guard` with
    `start_owned_local` so borrowed unwraps cannot outlive them.
  * Preserve Sapphire's exact destructor order: (1) own `__del__` (early
    `return` inside `__del__` still runs steps 2–3), (2) statically deduplicated
    reverse-parent DFS `parent_destructors`, (3) owned fields in reverse order.
  * Any lowered temporary holding an RC/RAII type (`String`, `[T]`, `[K: V]`,
    or structs containing them—including temporaries created inside `??`, `?.`,
    and rvalue member access) must set `needs_drop=True`, call
    `fb.start_temp_local(loc)`, and move via `MoveOperand`, or LSan will flag
    memory leaks.
  * Runtime OOB indexing panic parity tests must index with a non-constant
    variable (`var idx = 5; xs[idx]`) because `TypeChecker` rejects constant
    literal out-of-bounds indices statically.
  * **Mutable base lvalue propagation**: Any mutating operation (index
    assignment, mutable indexing, `for var`, `if var ?= c.get(k)`, mutating
    method receivers) must resolve its receiver chain via
    `_try_resolve_mut_lvalue` + `_unwrap_smart_ref_lvalue`—never read-only
    `_try_resolve_lvalue`—so `ProtoFieldPtrMut` and `CoW` `ensure_unique`
    trigger at every nested hop.
  * **Unlocking new MIR constructs**: When a previously unsupported construct
    (e.g., `proto`, closures, traits, coroutines) becomes supported, update
    legacy negative tests that assert `MirLoweringError` on it
    (`sapphire/mir/lowerer_{scalars,structs}_test.py` and
    `testing/perf/bench_transpilers_test.py`).
  * Route MIR string literal, pattern, and constant unescaping through
    `sapphire.common.string_escapes.decode_sapphire_string`, and look up static
    constants on generic struct templates (`mod.Cell.DEFAULT_SCALE`) in
    `sess.program.declarations`.
  * **Read-only element borrows vs. L-to-R receiver snapshotting**: Lower
    read-only field access on indexed array elements (`arr[0].id` on
    `[GuardedRes]`) via zero-copy `@intrinsic(Array.elem_ptr)`
    (`sp_array_elem_ptr_const`) to avoid copying/double-dropping move-only
    elements; conversely, snapshot read-only `String`/`Array`/`Map` method
    receivers into a temporary local before evaluating arguments so mutating
    arguments cannot observe a modified receiver.
  * **Unique-ownership loops, non-owning views, RVO & optional coercions**:
    * Immutable `for` loops over types with unique `Ref<T>`/RAII ownership
      (`_type_has_unique_ownership`) must borrow in place (`Array.elem_ptr` /
      `Map.entry_val_ptr`) instead of copying+dropping elements.
    * Borrowed `CopyOperand` optionals passed to `std.testing.assert_not_none`
      must inspect the caller's lvalue directly and deep-copy via
      `ExplicitCopyRvalue` (`@sp_ref_deep_copy` for recursive `Ref<T>` /
      `Optional<T>` payloads) rather than copying into a `needs_drop=True` temp.
    * Non-owning stack `Optional<T>` views synthesized for dereferenced smart
      refs passed to immutable `borrow T?` must use `MoveOperand(cur_lv)`
      (requiring a `DerefProj` so `drop_elaboration` leaves the smart ref live)
      with `is_borrowed_local=True, needs_drop=False`, avoiding RC retains that
      the non-owning view would never release.
    * Convert returned plain owned locals in `_lower_return` to `MoveOperand`
      for RVO drop elision, and guard `T? -> U?` coercion
      (`_coerce_optional_to_optional`) with `actual_tid != expected_t.inner`
      so `T? -> T??` wrapping (`Some(none)`) is preserved.
    * Borrow `Ref<T>` rvalues directly via `_borrow_rvalue` (`*tmp`) instead of
      coercing through shallow `CopyOperand` (which double-frees unique nested
      `Ref` fields), and use `ExplicitCopyRvalue` when coercing smart-ref
      operands to owned RAII values.
    * Native `std.testing` `expect_*` assertions record failures into a
      per-test runtime accumulator rather than aborting immediately (matching
      Python/Lua); only `assert_*` aborts the test early.
    * In `sapphire-runtime`, in-place mutations on uniquely owned unmodified
      containers (e.g., `sp_array_sort_by(..., in_place=true)`) must permute in
      place without copying elements or invoking element `__del__` destructors.
* **LLVM 18 textual IR (`compiler/sapphire-llvm/`)**:
  * Emit LLVM 18 opaque pointers (`ptr`), store `bool` (`i1`) as `i8` in
    `alloca`/globals/aggregates, and format `double` constants as exact IEEE-754
    hex (`0x{:016X}`). Map `FixedArray` with `Void` element type to `[0 x i8]`
    (LLVM rejects `[0 x void]`).
  * Emit `internal global` (writable), never `internal constant`, whenever
    `global.initializer.is_none()`—even for `let` globals populated at startup
    by `__sapphire_init_globals`.
  * Emit portable stderr panics via `dprintf(i32 2, ...)` + `exit(i32 1)`
    (`noreturn`) to avoid OS-specific `stderr`/`__stderrp` symbols.
  * Guard `sdiv`/`srem` against `rhs == 0` and `INT64_MIN / -1`, and guard
    `fptosi` against `NaN`, `>= 2^63`, and `< -2^63` before executing the
    instruction.
  * Emit `noundef` on `borrow`/`borrow var` params, adding `nonnull align <A>
    dereferenceable(<S>)` **only** when `layout.size > 0` (zero-sized borrows
    such as captureless closure environments may pass `null`). Emit `noalias`
    (and `readonly` for immutable `borrow` params) **only** when
    `!is_closure_env && !has_interior_mutability(program, inner)`—RC-shared
    closure environments and types reaching heap/aliased state (`Ref`,
    `SharedRef`, `Arena`, `Proto`, `TraitUnion`, `DynamicTrait`, `Coroutine`,
    and `Borrow { mutable: true, .. }`, but not immutable `Borrow { mutable:
    false, .. }`) can alias across parameters. Static global-vs-`var`
    exclusivity in `BorrowChecker` upholds non-aliasing with module globals.
  * Allocate temporary spill buffers (`ProtoAlloc`, `ProtoSetField`, etc.) in
    the function entry block via `FunctionCodegen::emit_entry_alloca`, never
    inline inside basic blocks, so loops cannot accumulate dynamic stack
    frames at `-O0` under ASan.
  * Handle-typed runtime drop thunks (such as `sp_proto_drop_thunk`) calling a
    compiled Sapphire `__del__(self: borrow var Handle)` must pass a pointer
    to a local `*mut Handle` slot (`&mut handle_slot`), not the raw header
    pointer directly.
  * Recursive `explicit_copy` (`emit_explicit_copy_ptr`) must dispatch custom
    `__copy__()` hooks and `@sp_ref_copy` / `@sp_ref_deep_copy` through nested
    structs, arrays (`@sp_array_deep_copy`), fixed arrays, and optionals while
    preserving `Proto` handle pointer identity. Likewise, `@sp.td_retain_<id>` in
    `type_desc.rs` must invoke custom `copy_hook` (`__copy__`) for `proto` CoW
    shadowing and collection clones, and runtime helpers copying entries into a
    new output buffer (`sp_map_keys`/`sp_map_values`) must retain the copied
    destination slot rather than mutating the source container's entry.
  * Keep `sapphire-native` `verify`/`print`/`roundtrip` on `VerifyPass` only so
    raw Python-vs-Rust MIR dumps stay byte-identical; run
    `PassManager::standard_pipeline()` (`Verify -> DropElaboration ->
    TraitLowering -> CoroutineTransform -> MirSimplify -> Verify`, with
    post-pass `VerifyOptions`) exclusively in `emit-ll` and `build`. In
    `CoroutineTransformPass`, ignore bare `Drop` on `LocalStorage::Param` so
    saved frame parameters stay alive for `.reset()` and drop once when
    `__CoroState` drops, and skip `_0` return-assigned checks on raw
    `FuncKind::Coroutine`.
  * Emit runtime `TypeDescPool` (`SpTypeDesc` globals) *after* `%sp.s_*` struct
    typedefs in `emitter.rs` so LLVM `getelementptr` field-offset computations
    operate on sized types. When borrowing collection operands in codegen,
    handle `Operand::Borrow`/`BorrowVar` explicitly because `emit_operand`
    already unwraps the outer `Borrow` type.
* **Differential harness & native `-O2` benchmarks (`tools/diff_compiler.py`,
  `testing/perf/native_bench.py`)**:
  * Run `--phase 0` (MIR verify/print/roundtrip parity) and all implemented
    native E2E phases (`--phase 1`, `--phase 2`, `--phase 3`, `--phase 4`, ...),
    keeping CI and release workflows in sync.
  * Gate Phase 0 schema fixtures containing unimplemented future-phase IR nodes
    with `expect_llvm_emit=False` so `emit-ll` stays strict on unsupported types.
  * Wrap native steady-state benchmark entrypoints in a `noinline` C-callable
    `@sapphire_bench_entry` so `clang -O2` cannot hoist calls out of the timing
    loop, and use data-dependent recurrences rather than closed-form integer
    sums (which LLVM Scalar Evolution folds to a constant `ret i64`).
  * At the end of each major native phase (`3C`, `4C`, `5C`, `6B`), run a quick
    regression check (`pipenv run python testing/perf/bench_transpilers.py
    --targets python,lua,native --runs 5 --markdown`) and report the table in
    the PR summary; reserve deep profiling and new benchmark authoring for
    milestone phases. Note or select the `release` `libsapphire_runtime.a`
    profile when reporting runtime-heavy (`SpString`/`SpArray`/`SpMap`) numbers
    so unoptimized debug Rust runtime calls do not skew results.
