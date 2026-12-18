# Changelog

All notable changes to Sapphire will be documented in this file.

The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.1] - 2026-12-17

See [docs/releases/v0.1.1.md](docs/releases/v0.1.1.md) for full release notes.

### Fixed

* **Love2D 11.x crash-screen demangler**: Hook `love.errorhandler or
  love.errhand` (since Love2D 11.x leaves `love.errorhandler` `nil` by
  default), normalize `@`-prefixed chunk names in `_G._SP_LINE_MAPS` so
  hot-reloads refresh line maps in place, avoid mis-attributing
  `_sapphire_runtime.lua` or engine frames, and render a concise Sapphire error
  summary without duplicating Love2D's raw Lua traceback.
* **`--dev` live hot-reloading**:
  * Resolve symlinked output paths (such as macOS `/tmp` -> `/private/tmp`)
    when writing `.sapphire_reload`.
  * Re-evaluate top-level `let` constants on reload while preserving both
    initialized and uninitialized top-level `var` state.
  * Persist `_SP_DEV_WATCHER` state on `_G`, deduplicate single-tick reloads,
    and reload modified dependency modules before `main.lua` while patching
    cached `_sp_mod_` export tables in place.
  * Gate `@on_reload` hooks so they run only on subsequent reloads rather than
    on initial module load.
* **macOS test portability**: Normalize temporary directory assertions across
  CLI, LSP, and semantics tests using `realpath` / `Path.resolve()`.

## [0.1.0] - 2026-12-16

See [docs/releases/v0.1.0.md](docs/releases/v0.1.0.md) for the full initial
release announcement.

### Added

#### Language core and type safety
* Static type system with scalar primitives (`int`, `float`, `bool`, `none`,
  `void`), UTF-8 `String` with f-string interpolation, `Range`, homogeneous
  arrays (`[T]`, `[T; N]`), and typed maps (`[K: V]`).
* Explicit optionals (`T?`), optional chaining (`?.`), nil-coalescing (`??`),
  conditional unwrapping (`if let ?=`, `if var ?=`), multi-binding `if`
  headers, and Swift-style `guard ... else` statements with scope promotion.
* Exhaustive value-producing and statement-mode `match` expressions with
  multi-pattern arms and explicit `yield` blocks.
* Integer- and string-backed nominal `enum` types with static `as` casts and
  fallible `.from(...)` parsing.
* Named arguments, default parameter values, multiple return destructuring,
  ternary expressions, first-class functions, and lambdas with bidirectional
  parameter type inference.

#### Code reuse, modules, and generics
* Multi-parent static structural delegation (`struct Child: Parent1, Parent2`)
  with constructor chaining, qualified ancestor dispatch, and prohibited
  up-casting (`Child as Parent`).
* Zero-vtable `trait` contracts with default method bodies, transitive
  inheritance across delegated structs, partial child overrides, and
  multi-parent conflict checks.
* Opt-in, arena-managed, data-only prototypal state delegation (`proto` /
  `clone`) with live delegation, local shadowing, and lazy Copy-on-Write (CoW)
  isolation on nested reference writes.
* Compile-time monomorphized generics (`<T, U>`) for structs, traits, `impl`
  blocks, and functions with call-site type inference.
* Private-by-default modules with explicit `export { ... }` manifests,
  compile-time constant evaluation (`let`, `static let`), and
  construction-contract field encapsulation via `__init__`.

#### Memory safety, ownership, and coroutines
* Scope-bound exclusivity without lifetime annotations: const-ref by default,
  explicit `var` parameters and `var func` methods, zero-copy NLL-checked
  scoped local borrows (`let`/`var b = a;`) for structs and dynamic
  collections, and call-site reference exclusivity (including subscript
  projections, prototype lineages, `for-in` collection freezes, and global
  reentrancy checks).
* Uniform primitive-copy, implicit owning-sink moves, explicit `copy`, and
  deterministic LIFO RAII: regular `struct`s are never implicitly copied on
  assignment; owned non-RAII locals implicitly move into owning sinks;
  independent duplicates use explicit `copy <expr>` (with optional `func
  __copy__()` hook); and RAII destructors (`__del__`) enforce move-only
  ownership (`move x`), compile-time use-after-move checks, and
  conditional-move drop flags.
* Lexical `Arena()` scopes (`in <arena>`) with LIFO teardown, scope/LIFO escape
  analysis, cross-arena clone checks, and generation invalidation.
* Smart heap references (`Ref<T>`, deeply immutable `SharedRef<T>`, and
  `WeakRef<T>`) with static heap self-containment checks.
* First-class stackless `Coroutine<T>` generators and sequencers (`.step()`,
  `.is_done()`, `.reset()`) with borrow-escape and suspension-point RAII checks.

#### Backends, host interop, and tooling
* Multi-target compiler pipeline (ANTLR4 grammar, AST builder, semantic
  analyzer, borrow/arena/escape checkers, static lints, and target registry).
* Production Python and Lua 5.1/LuaJIT transpilers with cross-backend parity
  tests, `@extern`/`@export` host interop, Source Map v3 (`.lua.map`), runtime
  stack-trace demangling (including Love2D crash overlay), and `--dev` live
  hot-reloading with `@on_reload` hooks.
* Experimental LLVM IR prototype (`sapphire-lang[llvm]`, opt-in Python API
  import, not exposed via CLI `-t`) for primitives, functions, stack locals,
  arithmetic, and basic structs.
* Cross-backend standard library (`sapphire/lib/std/`) and Love2D host bindings
  (`sapphire/lib/love2d/`).
* Unified `sapphire` CLI (`run`, `build`, `check`, `test`, `explain`, `lsp`,
  `parse`, `dump-ast`, `--version`) with `--json` diagnostics and built-in
  `@test` runner (`std.testing`, including unwrapping `assert_not_none`, `fail`,
  and equality-assertion lint warnings).
* Language Server Protocol (LSP) server (`sapphire/lsp/`, including quick-fix
  code actions) and VS Code extension (`tools/vscode-extension/`).
* Documentation site (`docs/`, `web/`), core design guide, native backend
  roadmap, language comparisons, and interactive browser playground.
