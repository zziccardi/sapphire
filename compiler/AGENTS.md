# Rust Compiler Workspace Guidelines (`compiler/`)

These rules supplement the root `AGENTS.md` when working on the Rust MIR,
LLVM backend, native runtime, and future frontend crates in `compiler/`.

For detailed phase checklists and parity workflows, load the
`sapphire-rust-compiler` skill
(`.agents/skills/sapphire-rust-compiler/SKILL.md`) and consult
[`docs/mir_design.md`](../docs/mir_design.md).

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
  explaining the upheld invariants, and pure-Rust runtime data structures must
  pass `MIRIFLAGS="-Zmiri-disable-isolation" cargo +nightly miri test -p
  sapphire-runtime`. Guard container operations against checked-arithmetic
  overflow, callback re-entrancy, and spurious element copies/drops on uniquely
  owned in-place mutations (e.g., `sp_array_sort_by`). At FFI boundaries,
  convert raw pointers via `ptr.as_ref()` / `ptr.as_mut()` or
  `ptr::NonNull::new(...)`
  (rather than `assert!(!ptr.is_null())` + raw `*ptr` dereferences, which
  CodeQL `rust/access-invalid-pointer` flags, or `if ptr.is_null() { panic! }`,
  which `clippy::manual_assert` rejects) and explicitly unwrap nullable FFI
  return values with `NonNull::new` before reading them in runtime code and
  tests.
* **MIR contract**: Keep Rust `sapphire-mir` IR definitions, SemVer checks
  (`MIR_SCHEMA_VERSION`), JSON serialization, canonical Sapphire-aligned
  printer, and verifier strictly synchronized with Python's `sapphire/mir/`.
  When checking return local `_0` or local call destinations on an `Lvalue`,
  always guard `lvalue.global_id.is_none()` so `@global` ID 0 never aliases `_0`.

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
  around technical identifiers (`SemVer`, `CoW`) in rustdoc.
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
  `#[allow(clippy::too_many_lines)]`.
* **Verification commands**:
  ```bash
  cargo fmt --manifest-path compiler/Cargo.toml --check
  cargo clippy --manifest-path compiler/Cargo.toml --all-targets -- -D warnings
  # Build staticlib (`libsapphire_runtime.a`) before `cargo test`, which only
  # compiles `rlib`/test targets and otherwise fails cold-cache `sapphire-native`
  # link tests.
  cargo build --manifest-path compiler/Cargo.toml -p sapphire-runtime
  cargo test --manifest-path compiler/Cargo.toml --workspace
  MIRIFLAGS="-Zmiri-disable-isolation" cargo +nightly miri test --manifest-path compiler/Cargo.toml -p sapphire-runtime
  SAPPHIRE_NATIVE_SANITIZERS=address,undefined pipenv run python -m unittest testing.e2e.native_e2e_test -v
  ```
