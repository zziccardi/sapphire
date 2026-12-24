# Roadmap and native backend

Sapphire follows a deliberate two-stage compiler strategy:

1. **Stage 1 (shipped transpilers + Rust/LLVM native backend):** Validate the
   language specification, static safety analyses, host interoperability, and
   developer tooling through production Python and Lua transpilers (dogfooded
   against a work-in-progress game codebase), then lower the same verified
   frontend into `.smir.json` for the Rust/LLVM 18 native backend under
   `compiler/`.
2. **Stage 2 (pure-Rust frontend and native platform maturity):** Port the
   parser, semantic analyzer, and AST-to-MIR lowerer to Rust for zero-JSON
   in-memory compilation, and expand multi-platform ABI, debugging, and
   isolate-concurrency support.

This page separates what is **implemented today** (in the `0.1.x` transpiler
toolchain and the Stage 1 native workspace) from **Stage 2 native work** and
**post-0.1 language exploration**.

## Available today

Everything below is implemented and tested in the repository:

| Area | Current status |
| :--- | :--- |
| **Static analyzer** | Full type checker, scope-bound exclusivity checker, interprocedural `self`-field projection, collection iteration freeze, lexical `Arena` and LIFO escape checker, move/RAII drop-flag analysis, finite stack layout checks, monomorphized generics, and static lints. |
| **Python backend** | Production transpiler with slotted structs, deterministic `_sapphire_del` RAII, lazy CoW prototypes, PEP 701 f-strings, and `@extern`/`@export` interop. |
| **Lua 5.1 / LuaJIT backend** | Production transpiler tuned to avoid LuaJIT trace aborts, with V3 source maps (`.lua.map`), runtime stack-trace demangling, Love2D crash-screen integration, and `--dev` live hot-reloading. |
| **Stage 1 native backend (`compiler/`)** | Rust MIR verifier and passes (`drop_elaboration`, `trait_lowering`, `coroutine_transform`, `mir_simplify`), textual LLVM 18 IR emitter (`sapphire-llvm`), `sapphire-native` CLI, and Miri-tested `sapphire-runtime` staticlib covering scalars, structs, optionals, RAII, CoW arrays/maps, closures, smart refs, arenas/protos, closed-world traits, stackless coroutines, and `std.*`. Integrated directly into the unified CLI (`-t native`, `-t llvm`, `--release`, `sapphire test -t native`) and validated across all 353 `@test` cases and 30 portable samples at `-O0` and `-O2` under ASan/UBSan and differential fuzzing (see [native_compiler.md](native_compiler.md)). |
| **Standard library and bindings** | Cross-backend `std.math`, `std.fs`, `std.os`, `std.time`, `std.utf8`, `std.testing`, plus built-in Love2D host bindings (`lib.love2d.*`). |
| **Tooling and IDE** | Unified `sapphire` CLI (`run`, `build`, `check`, `test`, `explain`, `lsp`, `parse`, `dump-ast`, `dump-mir`) across Python, Lua, and native LLVM targets, `--json` diagnostics, LSP server (including quick-fix code actions), VS Code extension, and browser playground. |

## Native AOT backend status and Stage 2 roadmap

Most core native lowering mechanisms specified in [docs/SPEC.md](SPEC.md) and
unified CLI integration (`-t native`, `-t llvm`, `--release`,
`sapphire test -t native`) are now implemented in Stage 1 (`compiler/`), with
Stage 2 focusing on the pure-Rust frontend, native debugging, concurrency, and
broader platform support:

### Unboxed stack layout and guaranteed RVO

**Status:** Stage 1 implemented.

* Standard `struct` values lower directly to inline stack allocations and flat
  aggregate fields rather than heap-allocated runtime objects or tables.
* Entry-block `alloca`s and LLVM's `mem2reg`/SROA passes promote non-escaping
  scalars and aggregates into registers, with return-slot lowering for
  aggregates.

### Zero-vtable heterogeneous traits and plugin boundaries

**Status:** Stage 1 implemented (closed-world traits).

* In the transpilers, traits are statically verified and erased at runtime.
* In the native backend, direct trait calls monomorphize per concrete
  implementor, while heterogeneous trait values (`[Trait]`) lower in MIR
  (`trait_lowering`) to **closed-world tagged unions** with direct `switch`
  dispatch and no vtables.
* Open dynamic library (`.so`/`.dylib`) and plugin boundaries remain tracked as
  a post-0.1 proposal in
  [Language proposals and design decisions](proposals.md#open-boundary-dynamic-trait-objects).

### Native lexical arenas and CoW buffers

**Status:** Stage 1 implemented.

* Lexical `Arena`s lower to `SpArena` contiguous bump-allocated chunks paired
  with a compact LIFO destructor list—reclaiming `proto` graphs in `O(1)` bulk
  teardown with zero tracing GC pauses.
* Plain collection copies (`[T]`, `[K: V]`) use single-threaded
  reference-counted CoW buffers (`SpArray`, `SpMap`), and `proto` instances use
  arena-backed `SpProto` headers with shadow bitmasks and path-copying CoW.

### Stackless coroutine state machines

**Status:** Stage 1 implemented.

* `Coroutine<T>` functions lower in MIR (`coroutine_transform`) into flat,
  self-contained state-machine structs with `.step()`, `.is_done()`, and
  `.reset()`—requiring no auxiliary OS stack or hidden heap frame.

### Pure-Rust frontend and native debugging

**Status:** Stage 2 planned (unified CLI `-t native` / `-t llvm` /
`sapphire test -t native` implemented in Stage 1).

* Port `sapphire-parser`, `sapphire-semantics`, and `sapphire-frontend-mir` to
  Rust so Stage 2 compiles `.sp` directly to `MirProgram` in memory with zero
  JSON serialization, differential-tested against the Python frontend.
* Add optional in-process LLVM emission (`inkwell` behind a Cargo feature) and
  DWARF native debug info (the standard format used by `lldb` and `gdb` to map
  native instructions back to `.sp` source lines).

### Share-nothing isolate concurrency

**Status:** Stage 2 planned.

* `Arena`s, `SharedRef<T>`/`WeakRef<T>` reference counts, CoW buffers,
  coroutines, and module-level `var` globals remain strictly thread-local with
  zero atomic synchronization overhead.
* Multi-core parallelism will use explicit worker isolates communicating via
  typed message-passing channels—deep-copying plain values or transferring
  unique ownership of self-contained `Ref<T>` payloads across isolate
  boundaries.

### C ABI interoperability and standalone targets

**Status:** Stage 2 planned.

* Direct C ABI bindings for calling native libraries without glue layers.
* Expand beyond current 64-bit Unix (LP64, where pointers and `long` integers
  are 64 bits on Linux x86\_64 and macOS ARM64) to full Windows x64, cross-OS
  x86\_64/ARM64 ABI verification, and WebAssembly via LLVM.

## Language and ecosystem exploration (post-0.1)

Before locking down a `1.0` specification, post-`0.1` work focuses on four
high-level themes:

* **Language evolution**: Evaluating and specifying post-`0.1` language
  additions (such as tagged sum types, generic trait bounds, ownership
  ergonomics, and first-class collections). See
  [Language proposals and design decisions](proposals.md) for the authoritative
  status and proposed designs of all unimplemented features.
* **Standard library growth**: Expanding cross-backend stdlib modules (such as
  seedable randomness, JSON/serialization, structured formatting, path
  utilities, and richer collections) alongside community host bindings.
* **Project manifest and packages**: Introducing a declarative project manifest
  (e.g. `sapphire.toml`) for multi-package workspaces, build targets, and
  dependency management.
* **Formatter and debugging polish**: Adding a canonical `sapphire fmt` command
  enforcing the [style guide](style_guide.md), richer LSP refactoring actions,
  and step-through debugger integration backed by generated V3 source maps.

## Why code written today stays portable

Writing Sapphire against the `0.1.0` transpilers is not throwaway work. The
semantic analyzer already enforces the static invariants a native compiler
needs:

* Finite inline `struct` layout checks disallow unboxed recursive types.
* Scope-bound exclusivity, collection iteration freezes, and global reentrancy
  checks prevent aliasing hazards statically.
* Lexical `Arena` escape analysis, LIFO declaration-order checks, `Ref<T>`
  self-containment checks, and non-escaping closure/coroutine restrictions
  guarantee memory safety without lifetime annotations.
* Coroutine suspension checks prohibit holding RAII resources live across
  `yield` points.

Code that passes `sapphire check` today is already structured for deterministic
native compilation tomorrow.

## Related documentation

* [Core design ideas](design.md) — Sapphire's distinctive language features,
  design lineage, and deliberate trade-offs.
* [Native compiler and verification](native_compiler.md) — Why Sapphire started
  with Python/Lua, its five-layer LLVM verification strategy, and honest limits.
* [Compiler architecture](compiler.md) — Python frontend pipeline, LuaJIT
  performance profile, and source maps.
* [Sapphire MIR design](mir_design.md) — Sapphire-specific MIR specification,
  pass pipeline, native runtime ABI, and staged Rust/LLVM ADRs.
* [Language specification](SPEC.md) — Full syntax and semantic rules.
