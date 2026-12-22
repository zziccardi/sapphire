---
name: sapphire-rust-compiler
description: Guidelines and workflow for building and modifying the Rust MIR, LLVM backend, native runtime (`sapphire-runtime`), and Rust frontend crates under `compiler/`, including Google Rust Style Guide, `#![forbid(unsafe_code)]` boundaries, Python-vs-Rust MIR parity, and Miri/ASan verification.
---
# Sapphire Rust Compiler & MIR Workflow

Use this skill whenever adding or modifying code under `sapphire/mir/`,
`compiler/crates/`, `tools/diff_compiler.py`, or native E2E/panic parity tests.
Consult [`docs/mir_design.md`](../../../docs/mir_design.md) as the normative
MIR specification.

## 1. Style, Modularity & Safety Invariants

* **Google Rust Style Guide**: Follow
  `https://google.github.io/styleguide/rustguide.html` alongside `cargo fmt`
  and `cargo clippy --all-targets -- -D warnings`.
* **File size discipline**: Keep non-test `.rs` modules concise (`<= 400` LOC
  target). Split passes and codegen emitters by responsibility.
* **Clear naming**: Spell out `type` (`return_type`, `yield_type`,
  `target_type`, `type_id`), use Sapphire MIR names (`Void`, `Lvalue`,
  `Projection`, `MultiReturn`, `TraitUnion`, `StartLocal`/`EndLocal`, `NoOp`,
  `Switch`, `borrow var`, `test func`), and prefer `Init` over `New` for
  runtime/intrinsic constructors.
* **Safety boundaries**:
  * Put `#![forbid(unsafe_code)]` in `src/lib.rs` of `sapphire-mir`,
    `sapphire-mir-passes`, `sapphire-parser`, `sapphire-semantics`, and
    `sapphire-frontend-mir`.
  * Keep all `unsafe` code strictly inside `sapphire-runtime` with explicit
    `// SAFETY:` comments justifying every pointer, alignment, and aliasing
    invariant.

## 2. Synchronizing Python & Rust MIR Contracts (Stage 1)

Whenever changing MIR schema types, JSON encoding, canonical printing, or
verifier rules:

1. Update `docs/mir_design.md` (and bump `MIR_SCHEMA_VERSION` per SemVer rules
   when altering the wire format).
2. Update `sapphire/mir/{schema,serializer,printer,verifier}.py` and their
   colocated `*_test.py` files.
3. Update `compiler/crates/sapphire-mir/src/{ir,types,printer,verifier}.rs`
   and their colocated `*_test.rs` files.
4. Run `pipenv run python tools/diff_compiler.py` to confirm byte-identical
   canonical MIR dumps between Python and Rust.

## 3. Testing & Parity Checklist

* **Colocated unit tests**: Every source file `foo.rs` pairs with a colocated
  `foo_test.rs` via `#[cfg(test)] #[path = "foo_test.rs"] mod tests;`, and
  every Python module `foo.py` pairs with `foo_test.py`.
* **Verifier-first testing**: Assert that every lowered or transformed
  `MirProgram` passes `mir_verify` both before and after MIR passes.
* **Runtime soundness**: Run `cargo miri test -p sapphire-runtime` on pure-Rust
  unit tests for `SpString`, `SpArray`, `SpMap`, `SpArena`, `SpProto`, and
  smart references, and run native E2E suites with AddressSanitizer +
  UndefinedBehaviorSanitizer (`-fsanitize=address,undefined`).
* **Gate commands**:
  ```bash
  pipenv run lint && pipenv run typecheck && pipenv run test-fast
  cargo fmt --manifest-path compiler/Cargo.toml --check
  cargo clippy --manifest-path compiler/Cargo.toml --all-targets -- -D warnings
  cargo test --manifest-path compiler/Cargo.toml --workspace
  pipenv run python tools/diff_compiler.py
  ```
