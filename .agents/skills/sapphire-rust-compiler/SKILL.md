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
  * Put `#![forbid(unsafe_code)]` at crate root of `sapphire-mir`,
    `sapphire-mir-passes`, `sapphire-llvm`, `sapphire-native`,
    `sapphire-parser`, `sapphire-semantics`, and `sapphire-frontend-mir`.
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
  pipenv run python tools/diff_compiler.py --phase 0
  pipenv run python tools/diff_compiler.py --phase 1
  ```

## 4. Stage 1 Lowering & LLVM 18 Codegen Cheatsheet

* **Python AST → MIR lowering (`sapphire/mir/lowerer.py`)**:
  * Always invoke `TypeChecker(source_file_path=..., source_content=...).check(ast)`
    — never `checker.visit(ast)`, which skips `DeclarationPass`,
    `StructLayoutPass`, and `LoweringPlanner`.
  * Pass `quiet=True` to `CustomErrorListener` and read `listener.error_messages`
    (`listener.errors` is an `int` error count).
  * Read resolved types from `Symbol.symbol_type` (not `.val_type`); construct
    `EnumVariantConst(def_id=..., variant=<name_str>)` and
    `BinaryOpRvalue(op=..., lhs=..., rhs=...)`.
* **LLVM 18 textual IR (`compiler/crates/sapphire-llvm/`)**:
  * Emit LLVM 18 opaque pointers (`ptr`), store `bool` (`i1`) as `i8` in
    `alloca`/globals/aggregates, and format `double` constants as exact IEEE-754
    hex (`0x{:016X}`).
  * Emit portable stderr panics via `dprintf(i32 2, ...)` + `exit(i32 1)`
    (`noreturn`) to avoid OS-specific `stderr`/`__stderrp` symbols.
  * Guard `sdiv`/`srem` against `rhs == 0` and `INT64_MIN / -1`, and guard
    `fptosi` against `NaN`, `>= 2^63`, and `< -2^63` before executing the
    instruction.
* **Differential harness (`tools/diff_compiler.py`)**:
  * Run both `--phase 0` (MIR verify/print/roundtrip parity) and `--phase 1`
    (Native `-O2` execution vs. `testing/e2e/_expectations.py`).
  * Gate Phase 0 schema fixtures containing unimplemented future-phase IR nodes
    with `expect_llvm_emit=False` so `emit-ll` stays strict on unsupported types.
