# Sapphire documentation

A guided map of the documentation in this directory. You can also browse the
rendered docs and try code in the browser at
[sapphire-lang.org](https://sapphire-lang.org/).

## Learning Sapphire

1. [quickstart.md](quickstart.md) — Install the CLI and write your first
   Sapphire program.
2. [design.md](design.md) — Core design ideas, distinctive language features,
   and deliberate trade-offs.
3. [ownership.md](ownership.md) — Step-by-step guide to mutability, ownership,
   scope-bound exclusivity, deterministic cleanup, and arenas.
4. [SPEC.md](SPEC.md) — Complete language specification (types, traits, arenas,
   ownership, coroutines, and memory model).
5. [style_guide.md](style_guide.md) — Formatting, naming, and idiomatic style.
6. [testing.md](testing.md) — Writing and running native `@test` suites with
   `std.testing`.
7. [ai_agents.md](ai_agents.md) — Human readability, compiler-verified agent
   workflows, and trade-offs when writing Sapphire with AI coding agents.

## Standard library and interop

* [builtins.md](builtins.md) — Built-in types (`Array`, `Map`, `String`,
  `Arena`, `Ref`, `SharedRef`, `WeakRef`, `Coroutine`) and global functions.
* [stdlib.md](stdlib.md) — Standard library modules (`std.math`, `std.fs`,
  `std.os`, `std.time`, `std.utf8`, `std.testing`).
* [host_interop.md](host_interop.md) — Host engine bindings (`@extern`,
  `@export`), Love2D integration, source maps, and live hot-reloading.

## Language comparisons

* [cpp_comparison.md](cpp_comparison.md) — Sapphire vs. C++ (RAII, move
  semantics, and zero-vtable polymorphism).
* [csharp_comparison.md](csharp_comparison.md) — Sapphire vs. C# (null safety,
  scope-bound exclusivity, RAII, and zero-vtable traits).
* [go_comparison.md](go_comparison.md) — Sapphire vs. Go (optionals,
  scope-bound exclusivity, RAII, and coroutines).
* [lua_comparison.md](lua_comparison.md) — Sapphire vs. Lua (static types,
  opt-in prototypes, explicit mutability, and coroutines).
* [python_comparison.md](python_comparison.md) — Sapphire vs. Python (static
  typing, explicit mutability, and deterministic cleanup).
* [rust_comparison.md](rust_comparison.md) — Sapphire vs. Rust (borrowing,
  arenas, and traits without lifetime annotations).
* [swift_comparison.md](swift_comparison.md) — Sapphire vs. Swift (optionals,
  `guard`, value semantics, and protocols/traits).
* [typescript_comparison.md](typescript_comparison.md) — Sapphire vs.
  TypeScript (sound optionals, explicit mutability, RAII, and coroutines).

## Compiler internals and contributing

* [compiler.md](compiler.md) — Compiler pipeline architecture (ANTLR4, AST,
  semantic passes, transpilers, and LSP).
* [native_compiler.md](native_compiler.md) — Staged Python-to-Rust native
  compiler strategy, five-layer LLVM verification pyramid, and trade-offs.
* [mir_design.md](mir_design.md) — Sapphire Mid-level Intermediate
  Representation (MIR) specification, pass pipeline, and staged Rust/LLVM
  architecture.
* [roadmap.md](roadmap.md) — What is available in `0.1.0` today, the native
  AOT backend roadmap, and post-0.1 language exploration.
* [proposals.md](proposals.md) — Evaluated post-0.1 language and standard
  library proposals, verdicts, and design rationale.
* [development.md](development.md) — Local development setup, test commands,
  and tooling workflow.
* [releases/v0.1.1.md](releases/v0.1.1.md) — `v0.1.1` patch release notes
  (Love2D crash-screen demangling and `--dev` hot-reload fixes).
* [releases/v0.1.0.md](releases/v0.1.0.md) — `v0.1.0` release notes and
  feature overview.
