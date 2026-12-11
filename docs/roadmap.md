# Roadmap and native backend

Sapphire follows a deliberate two-phase compiler strategy:

1. **Phase 1 (current `0.1.x` toolchain)**: Validate the language
   specification, static safety analyses, host interoperability, and developer
   tooling through production transpilers targeting Python and Lua 5.1/LuaJIT.
2. **Phase 2 (planned native compiler)**: Once core language semantics
   stabilize from real-world use, introduce a dedicated Ahead-of-Time (AOT)
   native compiler—planned in Rust targeting LLVM—to realize bare-metal memory
   layout, zero-GC execution, and native concurrency.

This page separates what is **shipped and usable today** from what belongs to
the **native backend roadmap** and **post-0.1 language exploration**.

## Available today in v0.1.0

Everything below is implemented, tested across backends, and ready to use in
the current toolchain:

| Area | Current `0.1.0` status |
| :--- | :--- |
| **Static analyzer** | Full type checker, call-site borrow/exclusivity checker, collection iteration freeze, lexical `Arena` and LIFO escape checker, move/RAII drop-flag analysis, finite stack layout checks, monomorphized generics, and static lints. |
| **Python backend** | Production transpiler with slotted structs, deterministic `_sapphire_del` RAII, lazy CoW prototypes, PEP 701 f-strings, and `@extern`/`@export` interop. |
| **Lua 5.1 / LuaJIT backend** | Production transpiler tuned to avoid LuaJIT trace aborts, with V3 source maps (`.lua.map`), runtime stack-trace demangling, Love2D crash-screen integration, and `--dev` live hot-reloading. |
| **LLVM IR placeholder** | Experimental proof-of-concept (`sapphire-lang[llvm]` via `llvmlite`) lowering primitives (`int`, `float`, `bool`, `void`), functions, stack locals, arithmetic, and basic structs. Intentionally frozen; full LLVM IR codegen will live in the planned native Rust compiler. |
| **Standard library & bindings** | Cross-backend `std.math`, `std.fs`, `std.os`, `std.time`, `std.utf8`, `std.testing`, plus built-in Love2D host bindings (`lib.love2d.*`). |
| **Tooling & IDE** | Unified `sapphire` CLI (`run`, `build`, `check`, `test`, `lsp`, `parse`, `dump-ast`), `--json` diagnostics, LSP server, VS Code extension, and browser playground. |

## Native AOT backend roadmap

Because Python and Lua are garbage-collected dynamic runtimes, several systems
optimizations specified in [docs/SPEC.md](SPEC.md) are enforced statically by
the semantic analyzer today but can only materialize physically in a native
compiler:

### Unboxed stack layout and guaranteed RVO

* Standard `struct` values lower directly to inline stack allocations and flat
  aggregate fields rather than heap-allocated runtime objects or tables.
* Returning structs by value uses Return-Value Optimization (RVO) copy elision
  directly into the caller's stack frame.
* Compiler-controlled field ordering can minimize alignment padding without
  breaking source-level syntactic delegation.

### Zero-vtable heterogeneous traits and `Dynamic<Trait>`

* In the current transpilers, traits are statically verified and erased at
  runtime.
* In the native backend, direct trait parameters monomorphize per concrete
  implementor, while heterogeneous trait collections (`[Trait]`) lower to
  compiler-synthesized **closed-world tagged unions** over contiguous memory
  with direct jump tables.
* Explicit dynamic trait objects (`Dynamic<Trait>`) will introduce 2-word fat
  pointers with immutable static vtables strictly at open dynamic library
  (`.so`/`.dylib`) or plugin boundaries.

### Native lexical arenas and CoW buffers

* Lexical `Arena`s lower to contiguous bump-allocated memory blocks paired with
  a compact LIFO destructor list—releasing entire entity graphs in O(1) after
  running `__del__()` hooks, with zero tracing GC pauses.
* Plain collection copies (`[T]`, `[K: V]`) use native reference-counted
  copy-on-write buffers, and `proto` instances use compact shadow bitmasks/maps
  backed directly by their owning arena.

### Stackless coroutine state machines

* `Coroutine<T>` functions compile into flat, self-contained state-machine
  structs whose size is known at compile time—requiring no auxiliary OS stack
  or hidden heap allocation per coroutine frame.

### Share-nothing isolate concurrency

* `Arena`s, `SharedRef<T>`/`WeakRef<T>` reference counts, CoW buffers,
  coroutines, and module-level `var` globals remain strictly thread-local with
  zero atomic synchronization overhead.
* Multi-core parallelism uses explicit worker isolates communicating via typed
  message-passing channels—deep-copying plain values or transferring unique
  ownership of self-contained `Ref<T>` payloads across isolate boundaries.

### C ABI interoperability and standalone targets

* Direct C ABI bindings for calling native libraries without glue layers.
* Standalone native executables across x86\_64 and ARM64, plus WebAssembly
  compilation via LLVM.

## Language and ecosystem exploration (post-0.1)

Before locking down a `1.0` specification, several open language and ecosystem
questions are on the horizon:

* **Typed tagged unions (uncommitted proposal)**: Evaluating general typed
  tagged unions (which could also express `Result<T, E>` patterns alongside
  `T?` and multiple return values) rather than committing to a special-cased
  `Result<T, E>` type. See
  [Language proposals and design decisions](proposals.md).
* **Generic trait bounds (approved, needs RFC)**: Adding definition-site
  checked trait bounds (`func sort<T: Comparable>`) with zero-vtable
  monomorphization and optional LLVM function-equivalence coalescing in Phase
  2. See [Generic trait bounds](proposals.md#generic-trait-bounds).
* **Standard library growth**: Expanding cross-backend stdlib modules (such as
  JSON/serialization, structured formatting, path utilities, and richer
  collections) alongside community host bindings.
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
* Borrow exclusivity, collection iteration freezes, and global reentrancy
  checks prevent aliasing hazards statically.
* Lexical `Arena` escape analysis, LIFO declaration-order checks, `Ref<T>`
  self-containment checks, and non-escaping closure/coroutine restrictions
  guarantee memory safety without lifetime annotations.
* Coroutine suspension checks prohibit holding RAII resources live across
  `yield` points.

Code that passes `sapphire check` today is already structured for deterministic
native compilation tomorrow.

## Related documentation

* [Core design ideas](design.md) — Sapphire's distinctive language features and
  deliberate trade-offs.
* [Compiler architecture](compiler.md) — Current compiler pipeline, LuaJIT
  performance profile, and experimental LLVM IR backend.
* [Language specification](SPEC.md) — Full syntax and semantic rules.
