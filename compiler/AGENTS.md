# Rust Compiler Workspace Guidelines (`compiler/`)

These rules supplement the root `AGENTS.md` when working on the Rust MIR,
LLVM backend, native runtime, and future frontend crates in `compiler/`.

For detailed phase checklists and parity workflows, load the
`sapphire-rust-compiler` skill
(`.agents/skills/sapphire-rust-compiler/SKILL.md`) and consult
[`docs/mir_design.md`](../docs/mir_design.md). For pre-merge adversarial
auditing (UB, soundness holes, ABI drift, and Stage 2 frontend parity probes),
load the `sapphire-red-team` skill
(`.agents/skills/sapphire-red-team/SKILL.md`) in a fresh session or subagent;
for multi-pass Rule-of-Five design/PR convergence loops, load
`sapphire-review-loop` (`.agents/skills/sapphire-review-loop/SKILL.md`).

## 1. Crate Boundaries & Safety Rules

* **Workspace layout**: Flat crate directories directly under
  `compiler/sapphire-*` (no intermediate `crates/` or `src/` directories);
  each crate's `Cargo.toml` sets `[lib] path = "lib.rs"` (or `[[bin]]` with
  `path = "main.rs"`). Avoid Cargo-reserved root names (`tests/`, `benches/`,
  `examples/`, `build.rs`) for library submodules.
* **`#![forbid(unsafe_code)]`**: Mandatory at crate root (`lib.rs` /
  `main.rs`) for all non-runtime crates (`sapphire-mir`,
  `sapphire-mir-passes`, `sapphire-llvm`, `sapphire-native`, `sapphire-parser`,
  `sapphire-semantics`, `sapphire-frontend-mir`).
* **Isolate `unsafe` to `sapphire-runtime`**: Only `sapphire-runtime` (C-ABI
  FFI, bump `SpArena`, `SpProto`, CoW buffers, smart-ref control blocks) may
  use `unsafe`. Every `unsafe` block must carry a concise `// SAFETY:` comment
  explaining the upheld invariants (enforced by `tools/code_quality_test.py`),
  and pure-Rust runtime data structures must pass
  `MIRIFLAGS="-Zmiri-disable-isolation" cargo +nightly miri test -p
  sapphire-runtime`. Never invoke Rust `panic!()` or `assert!()` inside
  `sapphire-runtime` outside `panic.rs`: always route defensive failures
  through `panic_with_str(...)` (which unwinds under `#[cfg(test)]` for
  `#[should_panic]` unit tests and prints `"Sapphire panic: ..."` +
  `exit(1)` in production so failures never unwind across `extern "C"`).
  Guard container operations against checked-arithmetic overflow, callback
  re-entrancy (including staging popped/removed elements before dropping), and
  spurious element copies/drops on uniquely owned in-place mutations (e.g.,
  `sp_array_sort_by`). At FFI boundaries, stage dynamically typed FFI elements
  in `AlignedStagingBuf::new(size, desc.align())` (never `Vec<u8>`, whose
  1-byte alignment causes Miri UB in typed `copy_fn`/`retain_fn`/`release_fn`
  thunks), validate both incoming raw pointers and struct-held descriptor
  pointers (`hdr.{key,val}_desc`, `hdr.desc`, `fdesc.type_desc`) via
  `ptr.as_ref()` / `ptr.as_mut()` / `require_type_desc` (never
  `assert!(!ptr.is_null())` + raw `*ptr`, which CodeQL
  `rust/access-invalid-pointer` flags), and unwrap nullable or element-pointer
  FFI returns (`sp_array_get_ptr_mut`, `sp_map_{get,elem,entry_val}_ptr_mut`,
  `sp_closure_env_data`, `sp_shared_retain`, `sp_weak_upgrade`) via
  `NonNull::new` before reading or writing in runtime code and tests.
* **MIR contract**: Keep Rust `sapphire-mir` IR definitions, SemVer checks
  (`MIR_SCHEMA_VERSION`), JSON serialization, canonical Sapphire-aligned
  printer, intrinsic registry (`KNOWN_INTRINSICS` / `INTRINSIC_ARITIES` in
  `types.rs` mirrored by `INTRINSIC_ARITY_RANGES` in `sapphire/mir/schema.py`),
  and verifier strictly synchronized with Python's `sapphire/mir/`. When
  checking return local `_0` or local call destinations on an `Lvalue`, always
  guard `lvalue.global_id.is_none()` (or `Lvalue::as_local()`) so `@global` ID
  0 never aliases `_0`.

## 2. Rust Code Quality & Style Standards

* **Google Rust Style Guide & Clippy guardrails**: Follow the
  [Google Rust Style Guide](https://google.github.io/styleguide/rustguide.html)
  across all crates (formatting via `rustfmt`, idiomatic naming, clear `///`
  rustdoc on public types/functions, structured error enums implementing
  `Display + std::error::Error` instead of `Result<_, String>`). Satisfy
  workspace `clippy::pedantic` (`-D warnings`) and `compiler/clippy.toml`
  thresholds (`<= 80` lines per function, cognitive complexity `<= 20`, no
  production `unwrap()`/`expect()`, `#[must_use]` and `const fn` where
  applicable, and `clippy::similar_names`): prefer `write!`/`writeln!` over
  `push_str(&format!(...))`, `assert_eq!` over `assert!(x.is_empty())`, struct
  update syntax `..Default::default()`, `Option::map_or_default`, and backticks
  around technical identifiers (`SemVer`, `CoW`) in rustdoc. Prefer small
  context or callback structs over `#[allow(clippy::too_many_arguments)]` or
  `#[allow(clippy::type_complexity)]` (both are banned in non-test `compiler/`
  code by `tools/code_quality_test.py`). In `sapphire-llvm/codegen/`, always
  access intrinsic operands via `FunctionCodegen::require_arg` (never unchecked
  `args[i]`) and thread `TargetDataLayout` from `TextLlvmEmitter.target_triple`
  into layout/descriptor queries rather than hardcoding `lp64()`.
* **No accidental Rust carryovers in Sapphire MIR**: Use Sapphire's own
  terminology (`Void`, `Lvalue`, `Projection`, `MultiReturn`, `TraitUnion`,
  `StartLocal`/`EndLocal`, `NoOp`, `Switch`, `borrow var`, `test func`,
  `optional(...)`) as defined in `docs/mir_design.md`.
* **Modularity & naming clarity**: Aim for a soft target of `<= 600` lines per
  non-test source file (`tools/code_quality_test.py` enforces a hard ceiling of
  `<= 1,000` LOC matching Python's soft limit) and keep helpers short and
  focused (`<= 80` LOC, flat control flow). Avoid needlessly short identifier
  names across struct fields, parameters, and locals (e.g., prefer `codegen`
  over `cg`, `type_id` over `tid`, `return_type` over `ret_ty`; short names
  like `i` are fine when obviously an index). Include concise inline `//`
  "why" comments on non-obvious ABI, dataflow, or safety invariants, and spell
  out opaque compiler/LLVM acronyms (e.g., `getelementptr` rather than bare
  `GEP`) so comments stay self-explanatory.

## 3. Testing & Verification Standards

* **Colocated unit tests**: Place unit tests alongside each module using
  `#[cfg(test)] #[path = "<module>_test.rs"] mod tests;` (mirroring Sapphire's
  Python `*_test.py` convention). Test negative/rejection paths (invalid MIR,
  verifier errors, OOB/panic guards) as thoroughly as happy paths, and extract
  compact fixture helpers (e.g., `LocalDecl::temp`/`named`) so test functions
  stay `<= 80` LOC under `--all-targets` without
  `#[allow(clippy::too_many_lines)]`. Isolate drop/lifecycle counters in
  runtime unit tests (per-test local/thread-local counters or serialized
  guards, never shared process-wide `static` counters) so parallel `cargo test`
  runs never race.
* **Verification commands**:
  ```bash
  cargo fmt --manifest-path compiler/Cargo.toml --check
  cargo clippy --manifest-path compiler/Cargo.toml --all-targets -- -D warnings
  # Build staticlib (`libsapphire_runtime.a`) before `cargo test`, which only
  # compiles `rlib`/test targets and otherwise fails cold-cache `sapphire-native`
  # link tests; rebuild `--release` `sapphire-native` before release runs.
  cargo build --manifest-path compiler/Cargo.toml -p sapphire-runtime
  cargo test --manifest-path compiler/Cargo.toml --workspace
  # Full E2E-merged coverage (>=83% workspace & >=90% pure-Rust runtime floors)
  # plus >=90% PR diff coverage; pass `--mode unit` for fast local iteration:
  pipenv run coverage-rust
  pipenv run python -m tools.rust_coverage --mode unit
  pipenv run coverage-rust-diff
  MIRIFLAGS="-Zmiri-disable-isolation" cargo +nightly miri test --manifest-path compiler/Cargo.toml -p sapphire-runtime
  SAPPHIRE_NATIVE_SANITIZERS=address,undefined pipenv run python -m unittest testing.e2e.native_e2e_test -v
  ```
