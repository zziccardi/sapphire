# Sapphire vs. C++

This document compares Sapphire's architecture and language design with
**C++**, focusing on memory safety, resource management, object models, and
compilation ergonomics.

## 1. Overview & Motivation

C++ demonstrates that deterministic resource management (RAII) and zero-cost
abstractions can achieve high performance without garbage collection. However,
backward compatibility with C and legacy constructs introduce common sources
of complexity:

1. **Memory safety risks**: Null pointer dereferences, use-after-free,
   dangling references, buffer overruns, and unrestricted pointer aliasing.
2. **Object-oriented complexity**: Object slicing on value assignments, virtual
   method table (vtable) cache overhead, and multiple-inheritance ambiguities.
3. **Control flow and compilation friction**: Stack-unwinding exceptions
   (`try`/`catch`/`throw`), textual `#include` cascades, and preprocessor
   macro collisions.

Sapphire retains deterministic systems execution while addressing these
vulnerabilities at compile time:
* **Null safety and bounds checking**: Optionals (`T?`), safe pattern
  matching, and bounds-checked collections prevent null-dereference crashes
  and undefined behavior.
* **Syntactic delegation & zero-vtable polymorphism**: Struct inheritance is
  treated as compile-time composition and forwarding, while heterogeneous
  trait collections use compiler-synthesized tagged unions.
* **Deterministic, exception-free resource management**: RAII destructors
  (`__del__()`) and lexical block scopes guarantee deterministic LIFO teardown
  without stack unwinding.

## 2. Detailed Pain Point Analysis

### 2.1 Null Pointers, Manual Memory Management & Undefined Behavior

* **The C++ Pain Point**:
  Raw pointers in C++ (`T*`) can be null, uninitialized, or pointed to invalid
  memory. Dereferencing `nullptr`, arithmetic overstepping bounds, or using
  memory after freeing (`free` / `delete`) results in undefined behavior or
  memory corruption. Modern C++ introduces smart pointers (`std::unique_ptr`,
  `std::shared_ptr`), but raw pointers, unchecked array indexing (`arr[i]`),
  and iterator invalidation remain pervasive.
* **Sapphire's Solution**:
  1. **Complete Elimination of Null Pointers**: Sapphire has no `nullptr` or
     raw pointer types. Empty states are represented exclusively through
     first-class optionals (`T?`) and the `none` keyword
     ([docs/SPEC.md (Optionals & Null Safety)](SPEC.md#optionals-and-null-safety)).
  2. **Compile-Time Safe Unwrapping**: Optionals must be unwrapped safely
     using conditional unwrapping (`if let x ?= opt`), Swift-style guard
     statements (`guard let x ?= opt else { ... }`), or nil-coalescing
     fallbacks (`opt ?? default_val`).
  3. **Safe & Checked Access**: Dynamic array indexing performs runtime bounds
     checking, and collections provide safe optional lookups
     (`array.get(idx)`, `map.get(key)`) that return `none` on out-of-bounds
     access rather than triggering undefined behavior
     ([docs/SPEC.md (Collection Access & Indexing)](SPEC.md#collection-access-and-indexing)).
  4. **Const-Reference by Default**: Non-primitive types are passed by
     constant reference by default without raw pointer syntax or manual
     address-of operators (`&`)
     ([docs/SPEC.md (Variable Bindings)](SPEC.md#variable-bindings-let-and-var)).

### 2.2 Object Slicing and Inheritance Hierarchies

* **The C++ Pain Point**:
  In C++, assigning a derived class instance to a base class variable by value
  silently slices off the derived instance's data members. Furthermore, class
  hierarchies suffer from multiple-inheritance ambiguities (the "diamond
  problem"), virtual base classes, and confusion between static non-virtual
  shadowing and dynamic overriding.
* **Sapphire's Solution**:
  1. **Strict Prohibition of Struct Up-Casting**: Sapphire strictly forbids
     casting or passing child structs as parent struct types (e.g., `cat as
     Animal` produces a compile-time error)
     ([docs/SPEC.md (Prohibited Conversions)](SPEC.md#prohibited-conversions-with-the-as-operator) & [Disallowed Up-Casting](SPEC.md#disallowed-up-casting)). Object slicing is eliminated
     by construction.
  2. **Syntactic Delegation (Composition + Forwarding)**: Inheritance syntax
     (`struct Child: Parent1, Parent2`) is treated strictly as **compile-time
     syntactic delegation**
     ([docs/SPEC.md (Syntactic Delegation)](SPEC.md#syntactic-delegation-transparent-forwarding)).
     The compiler inlines parent layouts into nested composition and
     auto-generates forwarding methods, eliminating virtual inheritance
     complexities while maintaining ergonomic syntax.
  3. **Strict Separation of Data and Behavior**: Data layouts (`struct`) and
     method implementations (`impl`) are strictly segregated
     ([docs/SPEC.md (Structs & Implementation Blocks)](SPEC.md#structs-and-implementation-blocks)),
     preventing accidental field hiding or layout corruption.

### 2.3 Virtual Method Tables (vtables) & Dynamic Dispatch Penalties

* **The C++ Pain Point**:
  Polymorphism in C++ relies on virtual functions and compiler-generated
  vtables. Every virtual method call incurs an indirect pointer dereference
  (`this -> vptr -> vtable -> func`), causing CPU instruction-cache misses and
  preventing the compiler from performing function inlining and interprocedural
  optimizations.
* **Sapphire's Solution**:
  1. **Zero-Vtable Default Architecture**: Sapphire eliminates virtual
     method tables from standard application code, struct inheritance, and
     `[Trait]` collections ([docs/SPEC.md (Minimizing Vtables)](SPEC.md#isolating-and-minimizing-virtual-method-tables-vtables)).
  2. **Compile-Time Monomorphization**: Parametric polymorphism (generics) and
     trait implementations are monomorphized into specialized static functions
     with direct jump instructions and full inlining opportunities
     ([docs/SPEC.md (Generics & Parametric Polymorphism)](SPEC.md#generics-and-parametric-polymorphism)).
  3. **Tagged-Union Heterogeneous Collections**: Heterogeneous collections
     typed by traits (e.g. `[Renderable]`) do not use fat pointers or vtables.
     The native compiler synthesizes internal closed tagged unions with
     contiguous memory layouts and inlinable branch/jump tables
     ([docs/SPEC.md (Traits)](SPEC.md#traits-compile-time-contracts-and-implicit-subtyping)).
  4. **Data-Only Prototypal Inheritance**: Dynamic prototypal delegation
     (`proto` / `clone`) delegates and shadows state only; methods remain
     statically dispatched based on concrete types
     ([docs/SPEC.md (Prototypal State Delegation)](SPEC.md#prototypal-state-delegation-proto-and-clone)).
  5. **Explicit Open-Boundary Dynamic Trait Objects (`Dynamic<Trait>`, native
     AOT roadmap)**: Virtual method tables are never generated implicitly. On
     the planned native backend, crossing open dynamic library boundaries
     (`.so` / `.dylib`) will use the explicit `Dynamic<Trait>` fat pointer
     wrapper, isolating dynamic dispatch strictly to where an open ABI contract
     is required ([docs/builtins.md](builtins.md#dynamic)).

### 2.4 Exception Safety and Stack Unwinding Overhead

* **The C++ Pain Point**:
  C++ exceptions (`throw`, `try`, `catch`) introduce non-local control flow,
  complicating code reasoning and requiring intricate guarantees (basic,
  strong, or no-throw). Exception handling requires runtime stack-unwinding
  tables, increases binary size, and triggers process termination
  (`std::terminate`) if an exception escapes during stack unwinding inside a
  destructor.
* **Sapphire's Solution**:
  1. **No Throwable Exceptions**: Sapphire completely omits
     `throw`/`try`/`catch` language machinery
     ([docs/SPEC.md (Avoiding Throwable Exceptions)](SPEC.md#avoiding-throwable-exceptions)).
  2. **Explicit, Typed Fallibility**: Functions express failure explicitly in
     their signatures using optional return types (`T?`), multiple return
     values (`T, bool`), or exhaustive `match` expressions (with algebraic
     payload enums planned on the post-0.1 roadmap)
     ([docs/SPEC.md (Match Expressions)](SPEC.md#match-expressions) & [Functions](SPEC.md#functions-closures-and-coroutines)). Callers must acknowledge error
     paths explicitly.
  3. **Deterministic Scope Teardown**: Struct destructors (`func __del__()`)
     guarantee deterministic LIFO teardown on scope exit, early `return`, or
     loop control jumps (`break`/`continue`) without exception machinery
     ([docs/SPEC.md (Deterministic Destructors)](SPEC.md#deterministic-destructors-__del__)).

### 2.5 Header Files, Compilation Cascades & Preprocessor Macros

* **The C++ Pain Point**:
  C++ relies on textual `#include` directives inherited from C. Header files
  repeatedly parse redundant declarations across translation units,
  necessitating header guards (`#ifndef` / `#pragma once`), forward
  declarations, and private implementation idioms (`PImpl`). Additionally, the
  unhygienic C preprocessor (`#define`) pollutes global scopes and causes
  subtle macro collisions.
* **Sapphire's Solution**:
  1. **First-Class Module System**: Modules are declared directly via file
     hierarchy and imported using clean dot-syntax (`import lib.std.math;`)
     ([docs/SPEC.md (Module Imports)](SPEC.md#module-imports-import)). Textual inclusion
     is eliminated.
  2. **Private by Default with Explicit Export Manifests**: All top-level
     declarations are module-private by default. Public interfaces are declared
     in a single, unambiguous `export { ... }` block per file
     ([docs/SPEC.md (Export Manifest)](SPEC.md#explicit-export-manifest-export)).
  3. **No Preprocessor**: Constants use `let` or `SCREAMING_SNAKE_CASE`
     bindings; code generation is handled by compile-time generics and AST
     monomorphization rather than macro token substitution.

### 2.6 Pointer Aliasing and Call-Site Exclusivity

* **The C++ Pain Point**:
  Because C++ allows arbitrary pointers and mutable references to bind to the
  same memory location, mutations through one reference can silently
  invalidate or corrupt data read through another reference in the same
  function call. Compilers must assume pointers might alias, restricting
  optimization.
* **Sapphire's Solution**:
  1. **Scope-Bound Aliasing Rules**: Sapphire enforces compile-time call-site
     reference exclusivity: within a single function or method invocation, a
     reference path cannot be passed mutably (`var`) if it is already
     referenced elsewhere (mutably or immutably) within that call
     ([docs/SPEC.md (Scope-Bound Aliasing Rules)](SPEC.md#scope-bound-aliasing-rules-call-site-reference-exclusivity)).
  2. **Const by Default**: Variable bindings are immutable constants (`let`)
     by default. Mutation requires explicit `var` declarations, and
     non-static methods cannot mutate `self` unless explicitly declared with
     `var func` ([docs/SPEC.md (Variable Bindings)](SPEC.md#variable-bindings-let-and-var)
     & [Structs & Implementation Blocks](SPEC.md#structs-and-implementation-blocks)).
  3. **Copy-on-Write (CoW) Mutation Safety**: In prototypal delegation,
     mutating a nested reference field inside a cloned object automatically
     triggers a shallow Copy-on-Write intercept, isolating the clone's state
     from the prototype
     ([docs/SPEC.md (Prototypal State Delegation)](SPEC.md#prototypal-state-delegation-proto-and-clone)).

### 2.7 Dangling References, Escapes & Lifetime Bugs

* **The C++ Pain Point**:
  Returning a reference or pointer to a stack-allocated variable from a
  function is a classic C++ bug causing immediate use-after-free. Storing raw
  pointers to short-lived objects in long-lived data structures causes memory
  corruption.
* **Sapphire's Solution**:
  1. **By-Value Returns with Guaranteed RVO**: Returning local stack structs is
     always performed by value with compiler-enforced Return-Value Optimization
     (RVO) and copy elision, constructing the instance directly in the
     caller's stack frame ([docs/SPEC.md (Variable Bindings)](SPEC.md#variable-bindings-let-and-var)
     & [Memory Architecture](SPEC.md#memory-architecture-arenas-and-smart-references)).
  2. **Prohibited Local Reference Returns**: Returning borrowed references to
     local stack frames is statically rejected at compile time
     ([docs/SPEC.md (Variable Bindings)](SPEC.md#variable-bindings-let-and-var)).
  3. **Lexical Arenas with Escape Analysis**: Dynamic prototypes and managed
     objects reside in explicit `Arena`s. The compiler statically enforces
     escape-checking rules, prohibiting inner-arena references from being
     assigned to outer-scope variables or returned from functions
     ([docs/SPEC.md (Memory Architecture)](SPEC.md#memory-architecture-arenas-and-smart-references)).

## 3. Explicit Trade-offs: What Sapphire Gives Up vs. C++

To eliminate C++'s pitfalls and complexity without introducing a garbage collector or lifetime syntax, Sapphire makes deliberate engineering concessions:

| Dimension | C++ | Sapphire | Rationale / Concession in Sapphire |
| :--- | :--- | :--- | :--- |
| **Heap Memory Deallocation Granularity** | Fine-grained, per-object heap deallocation (`delete`, `free`, `std::unique_ptr`). | Stack-first allocation + bulk lexical teardown in `Arena`s. | **Trade-off:** Individual objects inside an arena cannot be freed independently prior to whole-arena teardown. In exchange, manual memory management and use-after-free bugs are eliminated. |
| **Open vs. Closed Polymorphism** | Open dynamic polymorphism via vtables (dynamic shared libraries can introduce new subclasses without recompiling existing code). | Closed tagged unions for `[Trait]` and compile-time monomorphization by default; planned explicit `Dynamic<Trait>` across open boundaries (native AOT roadmap). | **Trade-off:** Internal trait collections synthesize closed tagged unions to eliminate vtable overhead. `Dynamic<Trait>` will explicitly opt into vtables when crossing open library boundaries. |
| **Move Semantics & Ownership Transfers** | Explicit rvalue references (`&&`), move constructors, and `std::move`. | Implicit owning-sink moves for owned non-RAII locals, explicit `move x` for move-only RAII resources, zero-copy NLL scoped local borrows, and explicit `copy x` for independent duplicates. | **Trade-off:** Eliminates C++ value-category complexity (prvalues, xvalues, lvalues) and custom move constructors while still transferring large structs and RAII resources with zero copying and compile-time use-after-move checks. |
| **Encapsulation Granularity** | Fine-grained member access specifiers (`public`, `protected`, `private`, `friend`). | Unified module-level visibility via `export` manifests and underscore conventions. | **Trade-off:** All fields of an exported struct are technically accessible within that struct's module scope. In exchange, syntax remains uncluttered and header/implementation decoupling is simplified. |
| **Low-Level Unrestricted Manipulation** | Arbitrary pointer arithmetic, reinterpret casts, union punning, inline assembly. | Infallible static casting (`as`), safe optionals, and strong type safety. | **Trade-off:** Low-level bit twiddling and raw memory overlays are constrained. In exchange, undefined behavior and raw pointer corruption are eliminated by the type system. |
| **Toolchain & Native Target** | Decades of compiler maturity (GCC, Clang, MSVC) with native optimization passes. | Transpiles to Python / Lua 5.1; native Rust/LLVM compiler planned. | **Trade-off:** Sapphire prioritizes rapid prototyping, live hot-reloading (`--dev`), and language stabilization before finalizing its native compiler layer. |

## 4. Feature-by-Feature Comparison Matrix

| Feature | C++ | Sapphire | Sapphire Advantage / Difference |
| :--- | :--- | :--- | :--- |
| **Null Safety** | Nullable pointers (`nullptr`), unchecked dereferences | Explicit optionals (`T?`), `none`, safe unwrapping (`?=`, `??`, `guard`) | Compile-time null safety; zero null-dereference crashes |
| **Memory Model** | Manual heap/stack, smart pointers, raw pointer arithmetic | Stack-first by default; explicit lexical `Arena`s for dynamic objects | Deterministic memory without manual pointer tracking or leaks |
| **Passing Semantics** | By value by default; explicit `&`, `const&`, `&&` | Passed by constant reference by default; explicit `var` for mutation | Clean signatures without pointer/reference punctuation |
| **Structural Reuse** | Physical class inheritance (multiple, virtual) | Syntactic delegation (`struct Child: Parent`) with auto-forwarding | Zero-vtable code reuse; eliminates forwarding boilerplate |
| **Up-casting** | Permitted; risk of object slicing or dispatch bugs | Strictly prohibited (`Child as Parent` rejected) | Prevents object slicing and method-dispatch ambiguities |
| **Dynamic Dispatch** | Dynamic dispatch via vtables and `vptr` headers | Monomorphized traits or closed tagged unions; planned opt-in `Dynamic<Trait>` (native roadmap) | Eliminates vtables in application code while preserving open-boundary ABI flexibility |
| **Dynamic State Modification** | Hardcoded struct layouts; requires runtime maps/variants | Opt-in prototypal delegation (`proto`, `clone`, CoW) | Rapid dynamic state prototyping without losing static dispatch |
| **Aliasing Rules** | Unrestricted pointer aliasing; potential UB with `reinterpret_cast` | Scope-bound call-site reference exclusivity | Eliminates overlapping mutable parameter bugs at call sites |
| **Error Handling** | Unwinding exceptions (`throw`/`try`/`catch`) | Optionals (`T?`), multiple return values, pattern matching (`match`) | No hidden control flow jumps or stack-unwinding runtime cost |
| **Resource Management** | RAII via destructors; manual exception guards | RAII via `__del__()` (with RVO elision) and lexical block scopes | Deterministic LIFO teardown without exception overhead |
| **Compilation Unit** | Textual `#include` headers, preprocessor macros | Modular `import` paths with explicit `export` manifests | Fast compilation; zero namespace pollution or header guards |
| **Development Loops** | Slow recompilation and link cycles; external hot-reload hooks | Live hot-reloading (`--dev`) with in-place metatable patching | Instant iteration without losing runtime application state |
| **API Ergonomics** | Positional arguments, complex overload resolution | Named parameters (`arg = val`), default parameter values, f-strings | Self-documenting call sites and expressive string formatting |
| **Coroutines** | Complex C++20 coroutine machinery (`co_await`, `promise_type`) | First-class `Coroutine<T>` with simple `yield` and `.step()` API | Ergonomic frame sequencing and streaming generators |
