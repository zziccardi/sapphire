# Compiler pipeline

This document describes the architecture of the **Sapphire compiler**, which
parses and statically checks Sapphire source code (`.sp`) and lowers it to
Python, Lua 5.1, textual LLVM 18 IR (`.ll`), or native AOT executables via
verified Mid-level Intermediate Representation (`.smir.json`) consumed by the
Rust/LLVM 18 backend in `compiler/`.

## Architecture overview

The compiler is organized as a classic multi-stage pipeline with strict
boundaries between stages:

```mermaid
flowchart TD
    source["Sapphire Source (.sp)"] --> stage1["Stage 1: Parsing and AST"]
    stage1 --> stage2["Stage 2: Semantic Analysis and Type Checking"]
    stage2 --> checked["Typed AST + Semantic Context"]
    stage1 -. "Source spans and syntax errors" .-> diag["Diagnostics and LSP"]
    stage2 -. "Types, symbols, and warnings" .-> diag
    checked --> stage3["Stage 3: Code Generation and MIR Lowering"]
    stage3 --> py["Python (.py)"]
    stage3 --> lua["Lua 5.1 (.lua)"]
    stage3 --> mir["Verified MIR (.smir.json)"]
    mir --> native["Rust MIR Passes + LLVM 18 Backend (Native / .ll)"]
    lua --> stage4["Stage 4: Source Maps (.lua.map) and Demangler"]
```

Three design choices keep the pipeline maintainable as the language grows:

- **Decoupled front-end**: The parser translates ANTLR's concrete parse tree
  into a clean, immutable Abstract Syntax Tree (AST) before any analysis runs.
- **Side-table semantics**: Semantic analysis never mutates or monkey-patches
  AST nodes; all inferred types, resolved calls, and lifetime facts live in a
  separate `SemanticContext` side-table.
- **Pluggable backends**: Code generators register themselves in a target
  registry and share a table-driven intrinsics layer, keeping target-specific
  lowering isolated from the compiler driver.

## Stage 1: Parsing and AST construction

ANTLR's concrete parse tree mirrors every punctuation token, parenthesis, and
grammar rule alternative in `grammar/Sapphire.g4`. Stage 1 strips away that
syntactic noise and builds a strongly typed AST.

```mermaid
flowchart LR
    src["Source (.sp)"] --> lexer["ANTLR Lexer"]
    lexer --> tokens["Token Stream"]
    tokens --> parser["ANTLR Parser"]
    parser --> cst["Concrete Parse Tree"]
    parser -. "Syntax errors" .-> err["Diagnostic Formatter"]
    cst --> builder["AST Builder Visitor"]
    builder --> ast["Clean AST (Declarations, Statements, Expressions, Types)"]
```

### AST design

The AST organizes language constructs into four node families:

- **Declarations**: Modules, `import` and `export` manifests, annotations,
  `struct` and `proto` definitions, `impl` blocks, functions, traits, and enums.
- **Statements**: Variable bindings (`let`/`var`), assignments, control flow
  (`if`, `guard`, `while`, `for`, `break`, `continue`), `return`, `yield`, and
  expression statements.
- **Expressions**: Literals, interpolated strings, operators, casts, calls,
  member and optional-chaining access (`?.`), ownership operations (`clone`,
  `move`, `copy`), lambdas, collection and struct literals, indexing, and
  `match` expressions.
- **Types**: Primitive/named types, optionals (`T?`), arrays (`[T]` and
  `[T; N]`), maps, and function types.

Every AST node is a lightweight slotted dataclass with identity hashing—so
semantic side-tables can key directly on nodes without extra memory overhead—and
carries exact source spans used by diagnostics, source maps, and the Language
Server.

### AST builder

An ANTLR visitor walks the concrete parse tree, maps each grammar alternative to
its corresponding AST node, attaches source spans, and discards parser-only
punctuation. Parsing uses ANTLR4's two-stage prediction strategy
(`sapphire/parser/parse_utils.py`): inputs are lexed once into a buffered token
stream and parsed first in fast `SLL` mode with `BailErrorStrategy`, falling
back to full `LL` mode with `DefaultErrorStrategy` only on SLL ambiguities or
syntax errors. This avoids expensive full-context Python ATN simulation on valid
code while keeping syntax diagnostics and error recovery identical. Any syntax
errors encountered during lexing or parsing are routed through a centralized
error listener that formats source-code snippets.

## Stage 2: Semantic analysis and type checking

Stage 2 resolves modules and scopes, infers types, enforces Sapphire's memory
and ownership guarantees, and records everything Stage 3 needs in a
`SemanticContext` side-table.

Because Sapphire supports forward references, recursive types, and separate
`impl` blocks, semantic analysis runs in eight ordered passes:

```mermaid
flowchart TD
    ast["Clean AST"] --> p0["Pass 0: Module and import resolution"]
    p0 --> p1["Pass 1: Global declarations (structs, protos, traits, enums, functions)"]
    p1 --> p2["Pass 2: impl blocks and method signatures"]
    p2 --> p3["Pass 3: Struct and proto layouts (composition, inheritance, cycle checks)"]
    p3 --> p325["Pass 3.25: Trait arena-safety validation"]
    p325 --> p35["Pass 3.5: Global and self-field access analysis"]
    p35 --> p4["Pass 4: Function and method body checking"]
    p4 --> p5["Pass 5: Backend-independent lowering plans"]

    subgraph checks["Body verification (Pass 4)"]
        direction LR
        c1["Type inference and lambdas"]
        c2["Generics and monomorphization"]
        c3["Local borrow checking and arenas"]
        c4["Ownership, RAII, and moves"]
        c5["Collections, const-eval, and lints"]
    end

    p4 --> checks
    p5 --> ctx["Typed AST + SemanticContext side-table"]
```

### Scopes, types, and the semantic side-table

- **Lexical scoping, unified namespace, and no-shadowing**: Scopes form a
  parent-linked chain pushed and popped as blocks are entered and exited.
  Structs, functions, traits, enums, imports, built-ins, and variables share a
  unified namespace, and `shadowing_checker.py` rejects both same-scope
  redeclaration and enclosing-scope shadowing (including `if let`/`guard let`,
  `for` vars, parameters, lambda parameters, and generic type parameters) with
  `E_DUPLICATE_SYMBOL` and a `RelatedSpan` pointing at the outer declaration.
  Disjoint sibling scopes, `_`, and implicit `clone { self... }` receiver
  blocks remain allowed; Python codegen still retains per-block alpha-renaming
  for sibling scopes because Python functions are function-scoped rather than
  block-scoped.
- **Type compatibility**: Assignability rules allow safe widening (such as
  `int` to `float`, `none` to `T?`, and `T` to `T?`) while rejecting unsafe
  narrowing such as assigning an optional directly to a non-optional target.
- **Side-table output**: Rather than attaching ad-hoc attributes to AST nodes,
  Stage 2 populates `SemanticContext` with inferred expression types, resolved
  call and member targets, struct initialization plans, closure captures,
  implicit moves, scoped borrows, coroutine yield points, and block-level RAII
  destructors.

### Safety, ownership, and inference

Pass 4 delegates specialized verification to focused checkers:

- **Lifetime-annotation-free borrow checking (local borrow checker)**: Enforces
  memory safety without first-class reference types or `'a` annotations through
  NLL-checked local borrows and unwraps, stack-borrow escape analysis,
  container mutation freezes while borrowed, call-site mutable exclusivity,
  `Arena` outlives checks against `var` sinks, and module-global reentrancy
  analysis (informed by Pass 3.5).
- **Arena and prototype lifetimes**: Validates that `proto` allocations stay
  bound to live arenas, tracks host versus element arena dependencies across
  lexical scopes and control-flow branches, and rejects escaping references.
- **Ownership, RAII, and zero-copy local borrows**:
  - Distinguishes move-only RAII resources (checked across coroutine `yield`
    points) from implicitly copyable primitives and explicitly copyable structs
    (`copy expr` and `__copy__`).
  - Treats local `let`/`var` bindings from non-copyable, non-move-only lvalues
    as zero-copy scoped local borrows.
  - Implicitly moves owned non-RAII locals into owning sinks at the same loop
    depth.
- **Immutability and method contracts**: Enforces `let` immutability, rejects
  mutating (`var func`) calls on immutable receivers, restricts `__init__`
  constructors to `struct` types (requiring every non-optional field to be
  initialized), and validates that mutable (`var`) parameters receive mutable
  lvalues.
- **Inference, generics, and lints**: Performs bidirectional parameter inference
  for unannotated lambdas (e.g., `x -> x * 2`), validates conditional optional
  unwrapping (`let x ?= opt`), monomorphizes generic functions and types,
  enforces compile-time constant module initializers, and emits non-fatal
  semantic warnings.

## Stage 3: Code generation and MIR lowering

Stage 3 consumes the typed AST and `SemanticContext` to emit target source code
(Python or Lua 5.1) or canonical MIR (`.smir.json`) for the Rust/LLVM 18 native
backend while preserving identical semantics across runtimes.

```mermaid
flowchart TD
    in["Typed AST + SemanticContext"] --> reg["Target Registry and MIR Lowerer"]
    reg --> py["Python Backend"]
    reg --> lua["Lua 5.1 Backend"]
    reg --> mir["MIR Lowerer (.smir.json)"]

    shared["Shared Base Transpiler + Intrinsics Table"] -.-> py
    shared -.-> lua

    py --> py_out["Generated .py (+ optional shared runtime)"]
    lua --> lua_out["Generated .lua (+ optional shared runtime + .lua.map)"]
    mir --> native_out["Rust compiler/ -> LLVM 18 IR (.ll) -> Native Binary"]
```

### Pluggable target registry and shared infrastructure

- **Open/closed target registry**: Backends register their CLI aliases and file
  extensions declaratively, decoupling dispatch from the compiler driver.
- **Base transpiler and output buffers**: Backends inherit shared helpers for
  querying `SemanticContext`, scheduling deterministic RAII teardown, and
  managing stackable output buffers (avoiding sub-transpiler instances).
- **Table-driven intrinsics**: Built-in operations on `String`, `Array`, `Map`,
  `range()`, and `Enum` dispatch through a centralized table mapping
  `(category, method, target)` to backend emitters instead of duplicating large
  `if/elif` chains across backends. When optional chaining (`?.`) lifts a
  non-identifier receiver into a synthetic temporary, the unwrapped receiver
  type is recorded in `SemanticContext` for the duration of intrinsic emission
  so nested-optional and fixed-array wrapping remain accurate.
- **Unboxed `var` parameter lowering**: Mutable container `var` parameters that
  are never reassigned, moved, captured, or forwarded to a boxed slot bypass
  1-element reference boxing. Forwarded call edges resolve named arguments by
  parameter name (not positional index) so reordered calls agree on ABI boxing.
- **`SharedRef` retention and enum match shorthands**: Escaping closures
  capturing immutable local `SharedRef<T>`/`SharedRef<T>?` bindings and
  coroutines accepting `SharedRef` parameters emit `.share()` retention at
  creation time (releasing on teardown) to avoid dangling handles after scope
  exit. Unqualified enum member patterns inside `match` arms resolve against the
  subject `EnumType` to canonical values on both Python and Lua backends.
- **Canonical `std.testing` assertion lowering**: `std.testing` assertions
  share a single canonical parameter registry (`TESTING_ASSERTION_SPECS`) and
  populate `CallResolution` via `_finalize_call_eval_order`, ensuring Python
  keyword arguments match `std/testing.py` 1:1 while Lua emits canonical
  positional slots with `nil`-padded omitted optionals and lifts reordered
  impure arguments to straight-line `local` temporaries (avoiding LuaJIT `FNEW`
  IIFEs).
- **Lazy statement-level `map.get_or_insert`**: Desugars `map.get_or_insert(k,
  default)` directly to statement-level `if`/`else` blocks in Python and Lua
  (avoiding closure thunks and LuaJIT `FNEW` aborts while preserving `_SP_NONE`
  sentinels for `T?`/`T??` values and conditional RAII drop flags for `move r`
  in `default`). In MIR, lowers to a CFG probing `Map.get_ptr_mut` (single
  lookup on cache hit), evaluating `default` + `Map.insert` only on miss, and
  binding `let`/`var` local borrows directly as `BorrowType` pointers.

### Python target

- **Runtime model**: Provides slotted runtime helpers for `Arena`, coroutines,
  references, and prototype delegation. Prototype objects store own fields
  directly on the instance and delegate missing lookups to their prototype with
  lazy Copy-on-Write on nested mutations.
- **Structs and deterministic RAII**: Eligible structs emit `__slots__`,
  fixed-signature constructors (inlined when neither subclassed nor exported),
  type-directed copy fast paths, and synthesized structural `__eq__` methods on
  plain value structs (unwrapping `_LazyCoWProxy` and falling back to
  `_sapphire_struct_eq` for cross-module inheritance, while keeping identity on
  `proto` and reference types). User destructors lower to deterministic
  teardown methods invoked at scope exit rather than Python's `__del__`, keeping
  structs off CPython's GC finalizer queue; diamond-destruction guards are
  emitted only for diamond-eligible hierarchies. Containers transitively owning
  RAII elements (`[T]`, `[T; N]`, `[K: V]`, and structs holding them) register
  on the same scope-exit stack and clear/drop elements in reverse LIFO order
  inside `_sapphire_del` across both Python and Lua for native parity.
- **Expressions and control flow**: Lowers string interpolation to native
  f-strings, optional chaining and coalescing to walrus (`:=`) expressions
  without IIFE lambdas, coroutines to hoisted generators, and multi-literal
  `match` arms to tuple membership checks. Retains lexical scope stacks solely
  for nested-lambda `nonlocal` analysis (since shadowing is forbidden) and
  isolates repeated `_` bindings to `_discard` temps while an active RAII `_`
  handle is live. Deduplicates byte-identical monomorphized functions.
- **Host and stdlib interop**: Supports `@extern("module.name")` bindings,
  `@export("method")` trait aliases, and `@export("target.path")` callbacks.

### Lua 5.1 target

- **Runtime model**: Caches Lua standard library globals at module scope,
  shares reusable metatables across modules, and provides ASCII fast paths and
  zero-allocation UTF-8 sizing.
- **Structs and constructors**: Emits fixed-arity presized table constructors
  for compiled Sapphire calls (while keeping vararg `init` entry points for
  external Lua callers), flat multi-parent method inheritance, conditional
  diamond destructor guards, and `__sp_value_struct = true` on plain value
  struct metatables so `_sapphire_eq` compares fields structurally (matching
  Python and Native AOT while preserving identity on `proto` and ref handles).
- **Collections and indexing**: Translates Sapphire's 0-based indexing to Lua's
  1-based tables with non-optional fast paths, direct `#arr` length checks on
  plain locals, single-lookup compound index assignments, and numeric `for`
  loops.
- **Statement lifting and 200-local hygiene**: Lifts `??`, `?:`, optional `?.`
  chains, optional casts, out-of-order named calls (registering consumed `move`
  arguments for deterministic RAII drop tracking), and `clone` blocks into
  straight-line `local` and `if` statements (avoiding LuaJIT closure aborts).
  Multi-clause `guard` statements emit direct local bindings (isolating
  repeated `_` discards to `_discard` temps only when an active RAII `_` handle
  is live) since inner and same-scope shadowing are forbidden. Flattens string
  `+` chains into `..`, unboxes multi-return and multi-yield expressions into
  multiple locals, and spills modules exceeding 120 top-level declarations into
  a module table to stay well below Lua 5.1's 200-local limit.
- **Host engine interop**: Bare `@extern var` declarations bind directly to
  ambient host globals (such as `love`), `@extern("module.path") var`
  declarations load host Lua modules via `_SP_RT._sapphire_require_extern`
  (falling back to `_G[name]` only on module-not-found while propagating
  syntax/runtime errors inside the module), `@export("path")` functions emit
  global Lua definitions (such as `function love.update(dt)`), and calls on
  host trait fields use dot (`.`) rather than colon (`:`) syntax.

### Native AOT (`native`) and LLVM 18 IR (`llvm`) targets

Production native compilation lowers the checked AST and `SemanticContext` into
SemVer-versioned MIR (`.smir.json`) via `sapphire/mir/`. The Rust workspace
under [compiler/](../compiler/README.md) (`sapphire-mir`,
`sapphire-mir-passes`, `sapphire-llvm`, `sapphire-runtime`, and
`sapphire-native`) verifies the MIR, runs drop elaboration, closed-world trait
lowering, and stackless coroutine state-machine lowering, emits LLVM 18 textual
IR (`.ll`), and links against `libsapphire_runtime.a`:

- **`-t native`**: Emits LLVM 18 IR and links an executable against
  `libsapphire_runtime.a` via `clang` (`-O0` by default, `-O2` with
  `--release`). Supports `sapphire build`, `sapphire run`, `sapphire check`,
  and `sapphire test -t native`.
- **`-t llvm`**: Emits standalone textual LLVM 18 IR (`.ll`) without linking.
- **MIR inspection**: `sapphire dump-mir <file.sp> [--json]` prints canonical
  textual MIR or `.smir.json` directly from Stage 2.
- **Non-owning optional borrow views**: When an immutable `borrow T?` parameter
  receives a non-optional lvalue `T` (including `Ref<T>` or RAII structs),
  `sapphire/mir/lowerer_refs.py` takes an intermediate `borrow T` local and
  constructs a stack `Optional<T>` view (`needs_drop=False`,
  `is_borrowed_local=True`) via `MoveOperand(*ptr)` so payload bits copy with
  zero RC retains, zero drops, and without marking the caller's binding moved.

See [native_compiler.md](native_compiler.md) for the staged architecture and
verification pyramid, and [mir_design.md](mir_design.md) for the full IR and
ABI specification.

## Compiler driver, diagnostics, and LSP

The compiler driver orchestrates parsing, semantic analysis, and code generation
for both the `sapphire` CLI and the built-in test runner:

- **Shared runtime module**: Multi-file builds with local `.sp` imports
  automatically emit a shared runtime module (`_sapphire_runtime.py` or
  `_sapphire_runtime.lua`), while single-file builds stay self-contained
  (override explicitly with `sapphire build --runtime-module` or emit only the
  runtime via `--emit-runtime-only`).
- **Stdlib stub protection**: Hand-written `std.*` runtime files under
  `sapphire/lib/std/` are never overwritten when transpiling signature stubs.
- **Isolated `-o` builds**: When an output path lies outside the input source
  tree, transitive project dependencies are emitted relative to the output
  directory while prebuilt library bindings are reused in place.
- **Structured diagnostics**: Syntax, type, and transpilation errors share a
  single diagnostic model with stable error codes, source snippets, and both
  human-readable and `--json` CLI output.
- **Language Server (`sapphire lsp`)**: Reuses Stages 1 and 2 (parser, type
  checker, `SemanticContext`, and AST source spans) to power live diagnostics,
  completions, hover, go-to-definition, signature help, document symbols,
  semantic tokens, and quick-fix code actions.

## Stage 4: Source maps and Love2D debugging

When targeting Lua, Sapphire emits debugging metadata along two complementary
paths:

```mermaid
flowchart LR
    codegen["Lua Code Generator"] --> map["Sidecar .lua.map (Source Map V3)"]
    codegen --> inline["Inline Line-Mapping Table"]
    map --> ide["IDE Breakpoints and Offline Debugging"]
    inline --> hook["Love2D love.errorhandler Hook"]
    hook --> crash["Demangled .sp File, Line, and Source Snippet"]
```

- **V3 Source Maps (`.lua.map`)**: Standard Base64 VLQ Source Map V3 files let
  IDEs (such as VS Code) set breakpoints and map Lua execution back to `.sp`
  sources with zero runtime overhead.
- **Runtime stack-trace demangler**: Generated Lua embeds a compact line-mapping
  table registered in `_G._SP_LINE_MAPS` (with leading `@` chunk markers
  stripped so Love2D hot-reloads update the active map in place) and installs a
  one-time hook wrapping `love.errorhandler or love.errhand` (covering both
  Love2D 11.x and 12.x). When a runtime error occurs in Love2D, both terminal
  logs and the graphical crash screen show demangled `.sp` filenames, line
  numbers, and source snippets without mis-attributing runtime or engine
  frames.
- **Release builds**: Enabled by default for Lua targets and disabled via
  `--no-sourcemap` for production releases.

## Codebase map

For contributors navigating the compiler implementation, each stage maps to a
dedicated package under `sapphire/`:

| Subsystem | Location | Role |
| :--- | :--- | :--- |
| Grammar | [Sapphire.g4](../grammar/Sapphire.g4) | ANTLR4 lexer and parser grammar |
| Stage 1 (AST) | [sapphire/parser/](../sapphire/parser/) | AST nodes, ANTLR visitor, syntax error listener |
| Stage 2 (Semantics) | [sapphire/semantics/](../sapphire/semantics/) | Ordered passes, type checker, exclusivity/arena/RAII checkers, lowering planner, `SemanticContext` |
| Stage 3 (Codegen) | [sapphire/code_gen/](../sapphire/code_gen/) | Target registry, base transpiler, shared lowering mixin, intrinsics table, Python/Lua emitters |
| Stage 3 (MIR) | [sapphire/mir/](../sapphire/mir/) | AST-to-MIR lowerer, `.smir.json` serializer, verifier, and canonical printer |
| Native backend | [compiler/](../compiler/README.md) | Rust MIR passes, textual LLVM 18 IR emitter (`sapphire-llvm`), `sapphire-native` CLI, and `sapphire-runtime` staticlib |
| Stage 4 (Source maps) | [source_map.py](../sapphire/code_gen/source_map.py) | Source Map V3 VLQ encoder and line mappings |
| Diagnostics and errors | [sapphire/common/](../sapphire/common/) | Structured diagnostics, stable error codes, exception hierarchy |
| CLI and test runner | [sapphire/cli/](../sapphire/cli/) | Command-line interface, JSON diagnostic output, native test runner |
| Language Server | [sapphire/lsp/](../sapphire/lsp/) | LSP server reusing Stages 1 and 2 (see [LSP README](../sapphire/lsp/README.md)) |

## Backend performance characteristics and benchmarking

Although the Python, Lua 5.1, and native LLVM backends implement identical
Sapphire semantics, their runtime performance profiles differ sharply across
CPython, LuaJIT, and ahead-of-time native machine code.

### Why LuaJIT outperforms CPython on compute and allocation loops

- **Register-based vs. stack-based bytecode**: Lua 5.1 / LuaJIT is a
  register-based VM backed by LuaJIT's hand-tuned assembly interpreter, whereas
  CPython is a stack-based VM. Even on interpreter fallback paths (such as
  `coroutine.resume`), LuaJIT typically holds a 2x–5x advantage.
- **Tracing JIT and allocation sinking**: LuaJIT records hot loops into SSA IR,
  inlines fixed-arity constructors, and applies escape analysis with allocation
  sinking and load/store forwarding. Short-lived struct tables in hot loops can
  be eliminated completely into native register arithmetic. CPython does not
  sink heap allocations across Python calls, so each iteration still allocates,
  populates `__slots__`, and reference-counts the object.
- **Unboxed NaN-tagged values vs. heap objects**: LuaJIT stores every value in a
  64-bit NaN-boxed word with unboxed IEEE-754 doubles (narrowed to 32-bit
  machine integers in hot traces) and zero per-value reference counting. CPython
  boxes every scalar (`int`, `float`, `bool`) on the heap with reference-count
  traffic.
- **Minimal object model vs. descriptor dispatch**: Lua's uniform table and
  metatable model lets LuaJIT specialize lookups against shared metatables.
  Python layers descriptors, `__getattr__`, MRO searches, bound methods, and
  cyclic GC tracking on top of attribute access.
- **Trace-abort sensitivity**: LuaJIT's advantage depends on avoiding NYI
  bytecodes (`FNEW` closures, `UCLO` upvalue closes, `VARG` varargs, and inner
  loops in root traces). Eliminating statement-level IIFEs, per-instance
  metatables, and varargs in the Lua backend is what unlocks full trace
  compilation and allocation sinking.

### Lua 5.1 and LuaJIT lowering rationale

Several targeted lowering decisions in the Lua backend exist specifically to
preserve LuaJIT 2.1 trace compilation and minimize Love2D GC pressure (for a
full LuaJIT primer, worked IR walkthroughs, and profiling commands, see
[luajit.md](luajit.md)):

- **VM-wide runtime singleton and structural metatable flags**: Both inline and
  shared-module runtime loaders cache the runtime table in a single VM-wide
  global. LuaJIT specializes traces on function prototype identity; reloading
  the runtime per module would allocate duplicate closures, block cross-module
  trace sharing, and exhaust the trace limit. Metatable checks use structural
  flags rather than module-local table identity so cross-module values always
  interoperate safely. Both Python and Lua runtime preambles live as standalone
  `.py` and `.lua` assets under `sapphire/code_gen/runtime/` (loaded by thin
  wrappers in `python_runtime.py` and `lua_runtime*.py`). Similarly,
  `python_runtime.py` caches standalone embedded runtime classes and sentinels
  on `sys.modules["_sapphire_runtime_singleton_"]` so standalone Python modules
  share identical type objects across `isinstance` and `is` checks.
- **Zero closure allocations in expressions and sorts**: Out-of-order
  named-argument calls, reordered named-argument intrinsic calls, and struct
  initializers lift into straight-line `local` temporaries instead of inline
  IIFE closures. Non-capturing lambdas inside function or method bodies
  (identified via semantic closure-capture analysis covering reference reads,
  mutations, and local value reads) hoist to module-level constants in both Lua
  and Python, and array sorting dispatches directly without allocating a
  per-call comparator wrapper closure. Module-level `_SP_RT` caching uses a
  Lua-lexical scanner (`_scan_lua_rt_refs`) rather than regex substitution so
  string literals and comments are never modified.
- **Shared lowering analysis and lifting plans**: Both the Lua and Python
  backends inherit `BaseTranspilerLoweringMixin`
  (`base_transpiler_lowering.py`) so unboxed `var` container parameters,
  field-wise struct copy strategies, capture-free lambda hoisting, and
  statement-lifting descriptors (`OptionalExtractPlan` for `opt.extract()` and
  `MapGetOrInsertPlan` for `map.get_or_insert(k, default)`) stay aligned across
  backends while preserving straight-line zero-`FNEW` Lua emission. In the
  Python backend, all capture-bearing lambdas (explicit `[move]`/`[copy]`,
  loop-variable snapshots, and retained `SharedRef` captures) route through
  `_emit_lifted_lambda` with `scoped_function_state()` rather than a duplicate
  inline double-IIFE path, keeping inline `lambda` and module-scope hoisting
  strictly for capture-free expression lambdas.
- **Unboxed container `var` parameters**: For statically resolved non-trait
  functions and methods, non-optional container `var` parameters (structs,
  arrays, maps) that are never directly reassigned, moved, or captured pass
  directly by reference without allocating a 1-element heap box (`{val}` in Lua,
  `[val]` in Python). Primitives, optionals, trait methods, and first-class
  function values retain the uniform boxed ABI.
- **Specialized composite struct copies**: Acyclic composite value structs emit
  a field-wise copy helper (`Struct._copy` in Lua, `Struct._sp_copy` in Python)
  using type-directed field copies, avoiding generic deep-copy cycle-tracking
  tables and reflective traversal.
- **Module-local helper caching and `init` elision**: Hot runtime helpers used
  three or more times in a module are cached as module-level locals, replacing
  repeated table lookups with upvalue loads while letting LuaJIT inline them.
  Non-exported internal structs in modules with an `export` manifest elide
  vararg `init` wrappers since compiled Sapphire code calls fixed-arity
  constructors directly.
- **Loop-free `SharedRef<T>` / `Ref<T>` fast paths and optional eval-order
  lifting**: Single-layer `SharedRef<T>` and `Ref<T>` field reads, method calls,
  and lifted `?.` accesses emit loop-free 1-step unwrappers
  (`_SP_RT._unwrap_shared_ref` / `_SP_RT._unwrap_ref`, cached via
  `HOT_RT_ALIASES`) rather than entering `_unwrap_read_slow`'s `while` loop or
  `_SHARED_REF_MT.__index`'s per-call closure wrapper (`FNEW`). Reordered
  named-argument optional calls (`opt?.method(b = 1, a = 2)`) lift into
  straight-line locals inside `_lift_optional_call_expr`.
- **Static proxy/optional elision and `proto` fast paths**: Local non-proxied
  containers in `for`/`for var` loops and `map.get_or_insert` skip redundant
  `_unwrap_read`/`_unwrap_write`/`_unwrap_cow` and `type(...) == "table"`
  checks, and non-optional `[K: V]` `get_or_insert` skips `_wrap_opt` /
  `_unwrap_opt`. Concrete local `proto` method calls dispatch statically via
  `ProtoType.method(recv, ...)` (bypassing `_PROTO_MT.__index`), and immediate
  read-only scalar/enum field chains rooted at a `proto` use a loop-free 2-hop
  `_SP_RT._proto_get_ro` helper (with `_proto_get_ro_slow` fallback) instead of
  allocating CoW proxy tables.
- **Coroutine hoisting, `__init__` default elision, and constant literal
  hoisting**: Top-level and struct-method coroutine bodies hoist to
  `_sp_coro_<N>` and `_Coroutine:reset()` creates the coroutine directly from
  `self._fn` (forwarding `self._args` on the first resume), eliminating both
  per-creation and per-reset `FNEW` closures. `Struct._new` omits pure default
  initializers (such as `{}`/`[]`) for own fields unconditionally overwritten in
  `func __init__` before any read of `self`, and non-escaping immutable
  compile-time constant container literals inside functions hoist to module-level
  `_sp_const_<N>` bindings.

### Where CPython matches or beats LuaJIT

- **C-backed bulk operations**: When a Sapphire operation lowers directly to a
  CPython C primitive (such as `list.copy()` using `memcpy` on the backing
  pointer array, or C-implemented `str` operations), CPython can match or beat
  LuaJIT's element-by-element Lua loops because Lua 5.1 has no built-in C
  table-copy primitive.

### Measured backend performance

Median steady-state execution times (excluding process startup) measured with
`--targets python,lua,native --runs 5 --native-profile release --markdown`
after 1 warmup iteration, verifying identical checksum outputs across all three
backends on every benchmark:

* **Commit**: `11a2d9b` (measured `2026-12-24 UTC`)
* **Environment**: Linux 6.18.65 x86\_64, 2 vCPU Intel Xeon @ 2.30 GHz
* **Runtimes**: CPython 3.12.16, LuaJIT 2.1.1795877850, Native LLVM 18
  (`-O2` / `--release` via `clang` 18.1.3)

| Benchmark | CPython (ms) | LuaJIT (ms) | Native -O2 (ms) | Native vs. Py | Native vs. LuaJIT |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `struct_literal_init` | 19.79 | 0.06 | 0.059 | 333.8x | 1.0x |
| `struct_ctor_init`\* | 25.33 | 0.05 | 0.000 | 844394.5x | 1507.5x |
| `proto_clone_read` | 158.76 | 9.51 | 0.826 | 192.3x | 11.5x |
| `arena_register` | 7.33 | 1.17 | 0.057 | 128.6x | 20.6x |
| `array_index_loop` | 23.68 | 5.81 | 0.820 | 28.9x | 7.1x |
| `array_value_copy` | 0.13 | 0.01 | 0.012 | 11.2x | 0.9x |
| `string_ops` | 10.19 | 1.69 | 3.698 | 2.8x | 0.5x |
| `std_utf8_ops` | 9.19 | 1.13 | 0.294 | 31.3x | 3.8x |
| `optionals_casts_div` | 40.30 | 1.69 | 0.673 | 59.9x | 2.5x |
| `raii_multi_return` | 25.61 | 6.26 | 0.026 | 999.5x | 244.1x |
| `composite_struct_copy` | 24.06 | 16.72 | 0.111 | 216.2x | 150.2x |
| `var_param_struct_mutate` | 41.89 | 0.10 | 0.059 | 706.1x | 1.6x |
| `array_sort_lambda` | 22.70 | 2.09 | 0.512 | 44.3x | 4.1x |
| `named_arg_reordered_init`\* | 33.45 | 0.05 | 0.000 | 1013544.5x | 1367.8x |
| `map_iter_stateless` | 5.31 | 0.79 | 1.152 | 4.6x | 0.7x |
| `optionals_struct_chain` | 283.69 | 14.69 | 0.768 | 369.2x | 19.1x |
| `struct_physics_step` | 60.63 | 1.35 | 0.642 | 94.4x | 2.1x |

\* On `struct_ctor_init` and `named_arg_reordered_init`, LLVM `-O2` scalar
evolution (SCEV) and loop-deletion passes prove the pure integer loops
closed-form and fold them at compile time (`~0.000 ms`). Treat the non-folded
workloads above as the representative steady-state comparison.

Key takeaways across the non-folded workloads:

- **Inline structs, RAII, arenas, and CoW prototypes**: Native `-O2` eliminates
  VM table/object allocations completely, running **11x–244x faster than
  LuaJIT** and **128x–999x faster than CPython** on `raii_multi_return` (244x
  vs. LuaJIT), `composite_struct_copy` (150x), `arena_register` (20.6x),
  `optionals_struct_chain` (19.1x), and `proto_clone_read` (11.5x).
- **Tight numeric and collection loops**: Native `-O2` runs **2x–7x faster than
  LuaJIT** on `array_index_loop` (7.1x), `array_sort_lambda` (4.1x),
  `std_utf8_ops` (3.8x), `optionals_casts_div` (2.5x), and
  `struct_physics_step` (2.1x), and matches LuaJIT's allocation-sunk traces on
  `struct_literal_init` (1.0x) and `var_param_struct_mutate` (1.6x).
- **Current Stage 1 runtime boundary bottlenecks**: LuaJIT currently leads
  Native `-O2` on `string_ops` (1.69 ms vs. 3.70 ms) and `map_iter_stateless`
  (0.79 ms vs. 1.15 ms). In Stage 1, `SpString` and `SpMap` calls cross a
  non-inlined C-ABI boundary into `libsapphire_runtime.a` with per-string heap
  allocations and no cross-language LTO or string interning yet, whereas LuaJIT
  interns short strings and traces table iteration in-VM.

### Running the benchmark harness

Use [bench_transpilers.py](../testing/perf/bench_transpilers.py) to measure
Python, LuaJIT, and Native LLVM execution times, generated code size,
cross-backend checksum parity, and `luajit -jv` trace-abort counts before and
after codegen changes:

```bash
# Print a Markdown summary across Python, LuaJIT, and Native -O2 (--release)
pipenv run python testing/perf/bench_transpilers.py \
  --targets python,lua,native --runs 5 --native-profile release --markdown

# Save a baseline before making codegen changes
pipenv run python testing/perf/bench_transpilers.py \
  --targets python,lua,native --runs 5 --native-profile release \
  --save-baseline /tmp/perf_base.json

# Compare against the saved baseline after changes
pipenv run python testing/perf/bench_transpilers.py \
  --targets python,lua,native --runs 5 --native-profile release \
  --compare /tmp/perf_base.json
```

### Container `get` borrows and nil-coalescing value-copy parity

- **Scoped `.get()` local borrows**: `let`/`var x = container.get(k)` on a
  container lvalue lowers as an NLL-checked scoped local borrow (recorded in
  `SemanticContext.borrowed_decls`), suppressing `_sapphire_copy` in both Lua
  and Python while enforcing the five native LLVM AOT invariants (container
  structural freeze until last use, no whole-variable rebinding of `x` or
  chained `if var` unwraps, `var` exclusivity, no escape/move, and exclusion of
  temporary receivers).
- **Null-coalescing (`??`) value isolation**: Both `lua_stmt_emitter.py` and
  `python_stmt_emitter.py` apply type-directed value copies to non-moved
  `BinaryOpNode("??")` results over arrays, maps, and copyable structs so
  `var row = grid.get(1) ?? {}` never silently aliases `grid[1]` on Python
  while deep-copying on Lua.

### Shared AST traversal, arena models, and backend lowering invariants

- **Shared lexically scoped AST walking**: `sapphire/parser/ast_walker.py`
  provides `iter_child_nodes()` and the PEP 695 generic
  `ScopedASTWalker[ScopeState]` built on `ASTNode.iter_fields()`. Semantic
  analyses and lowering passes build on these primitives instead of duplicating
  ad-hoc 20-branch recursive `isinstance` walkers.
- **Typed arena dependency records**: `ArenaDepEntry(name, generation, symbol)`
  (a typed `NamedTuple` in `sapphire/semantics/symbol_table.py`, re-exported
  by `arena_checker.py`) replaces positional 3-tuples when tracking arena
  lifetimes across `match` arms, closures, and container writes, eliminating
  `(name, sym, gen)` vs. `(name, gen, sym)` field-order bugs.
- **Python closure-boxed loop variables**: Because Python closures capture loop
  variables by shared cell reference across iterations, `python_stmt_lifting.py`
  boxes loop-local `var` bindings mutated inside nested lambdas into
  per-iteration 1-element lists so each iteration owns an independent cell.
- **Lua 5.1 `var`-parameter boxing & `_SP_NONE` sentinels**: Because Lua passes
  locals by value, boxed `var` arguments (including `: Base(...)` initializer
  calls) wrap lvalues in 1-element tables (`{val}`) with post-call writebacks.
  Inside Lua tables, arrays, and prototype overrides, Sapphire `none` is stored
  as `_SP_RT._SP_NONE` so raw `nil` never creates table holes.
