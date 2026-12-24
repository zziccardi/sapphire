# Native compiler workspace

This workspace implements Sapphire's native Rust/LLVM compiler backend and C-ABI
runtime (`compiler/`). It consumes verified Mid-level Intermediate
Representation (`.smir.json`) produced by the Python frontend (`sapphire/mir/`)
and lowers it to LLVM 18 textual IR (`.ll`), which `clang` compiles and links
with `libsapphire_runtime.a` into a standalone native executable.

For the normative MIR specification and architectural decisions, see
[`docs/mir_design.md`](../docs/mir_design.md). For Rust style, Clippy, and
safety rules inside this workspace, see [`compiler/AGENTS.md`](AGENTS.md).

## Pipeline and crate map

```text
  Sapphire source (.sp)
         │
         ▼  Python frontend (sapphire/mir/)
  MIR JSON (.smir.json)
         │
         ▼  sapphire-mir          (deserialize, verify, canonical print)
         ▼  sapphire-mir-passes   (verify -> drop_elaboration -> trait_lowering -> coroutine_transform -> mir_simplify -> verify)
         ▼  sapphire-llvm         (lower MIR -> LLVM 18 textual IR .ll)
         │
         ▼  sapphire-native CLI   (invoked via `sapphire -t native` / `-t llvm`; calls clang + links libsapphire_runtime.a)
  Native executable
```

| Crate | Role | `unsafe` allowed? |
| :--- | :--- | :--- |
| [`sapphire-mir`](sapphire-mir/lib.rs) | MIR data structures, `.smir.json` serde, canonical printer, and structural/dataflow verifier | No (`#![forbid(unsafe_code)]`) |
| [`sapphire-mir-passes`](sapphire-mir-passes/lib.rs) | Pre-codegen MIR passes (`DropElaborationPass`, `TraitLoweringPass`, `CoroutineTransformPass`, `MirSimplifyPass`, `VerifyPass`) | No (`#![forbid(unsafe_code)]`) |
| [`sapphire-llvm`](sapphire-llvm/lib.rs) | Textual LLVM 18 IR backend behind the `IrEmitter` trait | No (`#![forbid(unsafe_code)]`) |
| [`sapphire-native`](sapphire-native/main.rs) | CLI driver (`verify`, `print`, `roundtrip`, `emit-ll`, `build [--release]`) | No (`#![forbid(unsafe_code)]`) |
| [`sapphire-runtime`](sapphire-runtime/lib.rs) | Static C-ABI runtime (`libsapphire_runtime.a`): strings, CoW arrays/maps, closures, smart refs, arenas/protos, panics, and `std.*` | Yes (isolated here, Miri-checked) |

## Inside `sapphire-llvm`

If you are reading or modifying LLVM code generation, here is where each piece
lives under [`compiler/sapphire-llvm/`](sapphire-llvm/):

* [`emitter.rs`](sapphire-llvm/emitter.rs) — Module assembly (`TextLlvmEmitter`),
  runtime `declare` prototypes, `StringPool`, and MIR-to-LLVM type mapping
  (`llvm_ssa_type` vs. `llvm_mem_type`).
* [`layout.rs`](sapphire-llvm/layout.rs) — Deterministic C-ABI size, alignment,
  and named `%sp.s_*` struct type definitions.
* [`type_desc.rs`](sapphire-llvm/type_desc.rs) — On-demand `@sp.td.*` runtime
  type descriptors (`SpTypeDesc`) and synthesized thunks for generic CoW
  collections, `Array.sort_by`, and deep `copy` operations.
* [`test_harness.rs`](sapphire-llvm/test_harness.rs) — Emits C `@main` wrappers
  for normal programs and the JSON `@test` runner.
* [`codegen/mod.rs`](sapphire-llvm/codegen/mod.rs) — Function scaffolding,
  entry-block `alloca` slots, lvalue projections, operand loading, and aggregate
  construction.
* [`codegen/terminator.rs`](sapphire-llvm/codegen/terminator.rs) — Control-flow
  terminators (`br`, `switch`, direct/intrinsic calls, `ret`, `unreachable`).
* [`codegen/ops.rs`](sapphire-llvm/codegen/ops.rs) — Unary/binary ops, checked
  integer division/modulo, and scalar casts.
* [`codegen/drops.rs`](sapphire-llvm/codegen/drops.rs) — RAII destructors, drop
  flags, `@llvm.lifetime.*` markers, and borrow parameter attributes.
* [`codegen/optionals.rs`](sapphire-llvm/codegen/optionals.rs),
  [`codegen/strings.rs`](sapphire-llvm/codegen/strings.rs),
  [`codegen/collections.rs`](sapphire-llvm/codegen/collections.rs),
  [`codegen/closures.rs`](sapphire-llvm/codegen/closures.rs),
  [`codegen/refs.rs`](sapphire-llvm/codegen/refs.rs),
  [`codegen/arenas.rs`](sapphire-llvm/codegen/arenas.rs),
  [`codegen/stdlib.rs`](sapphire-llvm/codegen/stdlib.rs) — Feature-specific
  lowering modules.

## LLVM 18 IR primer for non-experts

LLVM IR (`.ll`) is a typed, platform-independent assembly language with an
infinite set of virtual registers. You do not need prior LLVM experience to
read the output of `sapphire-native emit-ll`; the concepts below cover almost
everything `sapphire-llvm` emits.

### Sigils: `@global` vs. `%local`

* **`@name`** identifies module-level symbols: functions (`@sp_f_0_max_int`),
  runtime helpers (`@sp_panic`, `@sp_array_push`), module globals
  (`@sp_g_0_count`), interned string literals (`@.str.0`, `@.spstr.0`), and type
  descriptors (`@sp.td.3`).
* **`%name`** identifies function-local values and named types: virtual
  registers (`%ld_0`, `%ibin_2`), stack slots (`%loc_1`), function parameters
  (`%arg_0`), basic-block branch targets (`%bb0`), and named struct types
  (`%sp.s_0_Point`).

### Basic blocks and terminators

Every function body is split into **basic blocks**—straight-line sequences of
instructions starting with a label (like `entry:` or `bb0:`) and ending with
**exactly one terminator instruction** (`br`, `switch`, `ret`, or
`unreachable`). Control flow can only enter a block at its label and can only
leave through its terminator; there is no implicit "fall-through" from one
block to the next.

When Sapphire emits a panic (`call void @sp_panic(ptr @.str.0)`), the runtime
helper never returns (`noreturn`). Because LLVM still requires a terminator at
the end of every block, `sapphire-llvm` emits `unreachable` right after the
call to tell the optimizer that execution can never continue past that point.

### SSA (Static Single Assignment) and `phi` nodes

LLVM virtual registers are in **SSA form**: every `%name` register is assigned
**at most once** in the function text and is never mutated afterward. You
cannot write `%x = add i64 %x, 1`; instead, you produce a fresh register like
`%x_next = add i64 %x, 1`.

That raises a classic question: if a variable gets different values on two
branches of an `if`/`else`, how do you merge them after the branches rejoin
without mutating a register? In pure SSA, LLVM uses a **`phi` node** (named
after the Greek letter Φ in compiler literature) placed at the very top of
the merge block. A `phi` selects a value based on *which predecessor block
jumped here*.

Here is the one explicit `phi` emitted by `sapphire-llvm` (in
[`test_harness.rs`](sapphire-llvm/test_harness.rs), picking an optional CLI
test filter from `argv[1]`):

```llvm
  br i1 %has_filter, label %load_filter, label %no_filter
load_filter:
  %arg1_ptr = getelementptr inbounds ptr, ptr %argv, i64 1
  %filter_val = load ptr, ptr %arg1_ptr
  br label %start_json
no_filter:
  br label %start_json
start_json:
  %filter = phi ptr [ %filter_val, %load_filter ], [ null, %no_filter ]
```

If control arrived at `start_json` from `%load_filter`, `%filter` evaluates to
`%filter_val`; if it arrived from `%no_filter`, `%filter` evaluates to `null`.

### Entry-block `alloca` and `mem2reg` instead of manual `phi` nodes

Computing minimal `phi` nodes by hand across arbitrary loops, early returns,
and mutable `var` locals is tedious and error-prone. Instead, `sapphire-llvm`
uses the standard LLVM frontend idiom (the same approach `clang` uses):

1. In the function's `entry:` block, emit one stack slot per non-void MIR local
   using `alloca` (`%loc_1 = alloca i64`). Memory *is* mutable, so reading a
   local is just `load` and updating it is just `store`—no manual `phi` nodes
   required.
2. At `-O2`, LLVM's **`mem2reg`** ("Promote Memory to Register") pass inspects
   all entry-block `alloca`s whose addresses do not escape, deletes the stack
   slots, and automatically constructs optimal SSA registers and `phi` nodes.
3. Similarly, LLVM's **SROA** ("Scalar Replacement of Aggregates") pass splits
   small stack-allocated structs and optionals into independent scalar
   registers whenever possible.

Notice that temporary `alloca`s emitted mid-function are hoisted into
`entry_allocas` in [`codegen/mod.rs`](sapphire-llvm/codegen/mod.rs). Keeping
every `alloca` in `entry:` ensures that `mem2reg` can promote them and prevents
loops from growing the stack frame on every iteration at `-O0`.

### Opaque pointers (`ptr`)

Older LLVM tutorials (and `llvmlite` in `sapphire/code_gen/llvm_transpiler.py`)
show typed pointers like `i64*` or `%Point*`. Starting in LLVM 15+ (and
mandatory in LLVM 18), all pointers have the single **opaque** type `ptr`.
Instead of encoding the pointee type in the pointer itself, each memory
instruction (`load`, `store`, `getelementptr`) states the type it operates on:

```llvm
%val = load i64, ptr %loc_1
store i64 %val, ptr %loc_0
```

### Type mapping: SSA values vs. memory storage (`i1` vs. `i8`)

| Sapphire / MIR type | LLVM SSA type (`llvm_ssa_type`) | LLVM memory type (`llvm_mem_type`) | Notes |
| :--- | :--- | :--- | :--- |
| `int` / int-backed `enum` | `i64` | `i64` | Signed 64-bit integer |
| `float` | `double` | `double` | IEEE-754 64-bit float (`0x...` hex constants for bit-exactness) |
| `bool` | `i1` | `i8` | `i1` in registers/branches; byte-aligned `i8` in memory |
| `void` | `void` | *(omitted)* | No stack slot or store emitted |
| `struct S` | `%sp.s_<id>_S` | `%sp.s_<id>_S` | Named struct with C-ABI layout |
| `Optional<T>` (`T?`) | `{ i8, <T> }` | `{ i8, <T> }` | Field 0: presence tag (`0` = `none`, `1` = present); field 1: payload |
| `[T; N]` (`FixedArray`) | `[N x <T>]` | `[N x <T>]` | Inline fixed-length array |
| Multi-return `(A, B)` | `{ <A>, <B> }` | `{ <A>, <B> }` | Anonymous aggregate struct |
| Closure / `FunctionType` | `{ ptr, ptr }` | `{ ptr, ptr }` | `(fn_ptr, env_ptr)`; `env_ptr` is `null` if captureless |
| `String`, `Array`, `Map`, `Arena`, `Proto`, `Ref`, `SharedRef`, `WeakRef`, `Borrow` | `ptr` | `ptr` | Opaque pointer to runtime object or borrowed stack slot |

Why does `bool` use two LLVM types? LLVM comparisons (`icmp`/`fcmp`) return a
1-bit `i1` and conditional branches (`br i1`) require `i1`, whereas stack
slots, struct fields, and C-ABI runtime helpers expect byte-aligned 1-byte
booleans (`i8`). `store_ssa_to_ptr` widens `i1` -> `i8` with `zext` (zero
extend), and `load_ssa_from_ptr` narrows `i8` -> `i1` with `trunc` (truncate).

### Address arithmetic (`getelementptr inbounds`)

`getelementptr` (often abbreviated GEP in LLVM docs) **only computes an
address**—it never reads or writes memory. Think of it as C's `&ptr[i].field`.

A common stumbling block for newcomers is why struct and array projections pass
**two** indices, with a leading `0`:

```llvm
%sp.s_0_Point = type { i64, i64 } ; size=16 align=8
%field_ptr = getelementptr inbounds %sp.s_0_Point, ptr %p, i32 0, i32 1
```

Read the indices left-to-right starting from `%p`:

1. **`i32 0`** steps through the pointer `%p` itself (as if `%p` pointed to an
   array of `%sp.s_0_Point` structs, selecting element `0`—i.e., `*p`).
2. **`i32 1`** selects field `1` (`y`) inside that `%sp.s_0_Point`, letting LLVM
   insert the exact target-ABI byte offset and alignment padding.

For a dynamic array or `argv` pointer where you just want element `k` of a
contiguous buffer (not a field inside element `0`), a single index suffices:
`getelementptr inbounds ptr, ptr %argv, i64 1` computes `&argv[1]`.

The `inbounds` keyword promises LLVM that both the base pointer and the
computed address stay within the same allocated object (or one byte past its
end), enabling stronger alias and bounds optimizations.

### Building and reading aggregates (`undef`, `insertvalue`, `extractvalue`)

For small aggregate values held directly in SSA registers (such as multi-return
results or `{ i8, ptr }` optionals in `codegen/stdlib.rs`), LLVM builds the
struct functionally starting from an uninitialized placeholder `undef`:

```llvm
%opt_a = insertvalue { i8, ptr } undef, i8 %tag, 0
%opt_b = insertvalue { i8, ptr } %opt_a, ptr %raw_ptr, 1
```

Each `insertvalue` returns a *new* SSA aggregate with one field filled in (and
`extractvalue` reads one field out). For general structs, `FixedArray`s, and
`Optional` construction in `codegen/mod.rs` and `codegen/optionals.rs`,
`sapphire-llvm` instead writes each field directly into the destination stack
slot via `getelementptr` + `store` so large structs avoid unnecessary copies
before SROA runs.

### Comparisons, casts, and `bitcast`

* **Integer comparisons (`icmp`)**: Signed ordering predicates start with `s`
  (`slt`, `sle`, `sgt`, `sge`); equality (`eq`, `ne`) is sign-agnostic.
* **Float comparisons (`fcmp`)**: Predicates starting with `o` (**ordered**:
  `oeq`, `olt`, `ole`, `ogt`, `oge`) return `false` if either operand is `NaN`,
  matching IEEE-754. Inequality uses `une` (**unordered** not-equal) so
  `NaN != x` evaluates to `true`.
* **Conversions**: `zext` (zero-extend to wider integer), `trunc` (truncate to
  narrower integer), `sitofp` (signed integer to float), and `fptosi` (float to
  signed integer).
* **`bitcast`**: Reinterprets the raw bit pattern as another type of the same
  bit width without converting numeric values (for example, `StdMath.abs` on
  `float` uses `bitcast double` -> `i64`, clears the sign bit with `and`, and
  `bitcast`s back to `double`).

### Optimizer attributes and lifetime intrinsics

Because Sapphire enforces scope-bound exclusivity at compile time,
[`codegen/drops.rs`](sapphire-llvm/codegen/drops.rs) attaches rich parameter
attributes to borrowed pointers so LLVM can optimize aggressively:

```llvm
define internal i64 @sp_f_0_sum_point(
  ptr noalias readonly noundef nonnull align 8 dereferenceable(16) %arg_0
)
```

* **`noalias`**: No other pointer accessed during this call aliases the memory
  reached through this parameter (holds for exclusive `borrow var` and for
  immutable `borrow` of types without interior mutability).
* **`readonly`**: The callee will not write through this pointer (omitted for
  types containing interior-mutable or aliased heap handles like `Ref`/`Arena`,
  because violating `readonly` is undefined behavior).
* **`noundef`**: The argument is guaranteed initialized (not `undef`/`poison`).
* **`nonnull`**, **`align N`**, **`dereferenceable(N)`**: The pointer is
  non-null, aligned to `N` bytes, and safe to read for `N` bytes (omitted for
  zero-sized types such as captureless closure environments, which may pass
  `null`).
* **`@llvm.lifetime.start.p0` / `@llvm.lifetime.end.p0`**: Bracket the live
  range of a local's `alloca` slot so LLVM can overlap stack space for
  non-overlapping locals.

### Anatomy of an emitted `.ll` module

[`TextLlvmEmitter::emit_module`](sapphire-llvm/emitter.rs) emits sections in a
predictable order:

1. **Module header**: `; ModuleID = ...`, `; sapphire_mir_version = ...`, and
   optional `target triple = ...`.
2. **String pool**: Deduplicated `private unnamed_addr constant` C strings
   (`@.str.*`) and immortal `SpString` literals (`@.spstr.*`, with
   `refcount = 0` so retain/release are no-ops in `.rodata`).
3. **Runtime declarations**: `declare` prototypes for C/Rust runtime functions
   (`@sp_string_concat`, `@sp_array_push`, `@llvm.lifetime.start.p0`, etc.)
   plus the internal `@sp_panic` helper.
4. **Named struct types & globals**: `%sp.s_<id>_<Name> = type { ... }` and
   module-level `@sp_g_*` globals.
5. **Function definitions**: `define internal ... @sp_f_<id>_<name>(...)`.
6. **Entry wrapper**: C `define i32 @main(i32 %argc, ptr %argv)` calling
   `@sp_os_set_args`, global initializers, and either the user entry point or
   the JSON `@test` harness.
7. **Type descriptors & thunks**: `@sp.td.*` constants and internal helper
   thunks emitted on demand by [`type_desc.rs`](sapphire-llvm/type_desc.rs).

## Worked example: Sapphire to MIR to LLVM 18 IR

Given this Sapphire function:

```sapphire
func max_int(lhs: int, rhs: int): int {
  if lhs > rhs {
    return lhs;
  }
  return rhs;
}
```

The Python frontend lowers it to canonical MIR (`_0` is the return slot, `_1`
and `_2` are parameters, and `_3` is the comparison temporary):

```text
mir_version 0.1.0;

func max_int(_1: int, _2: int): int {
  var _0: int;
  let _3: bool;

  bb0: {
    _3 = copy _1 > copy _2;
    switch copy _3 { true -> bb1, ... -> bb2 };
  }

  bb1: {
    _0 = copy _1;
    return;
  }

  bb2: {
    _0 = copy _2;
    return;
  }
}
```

`sapphire-llvm` lowers that MIR into the following unoptimized (`-O0`) LLVM 18
IR:

```llvm
define internal i64 @sp_f_0_max_int(i64 noundef %arg_0, i64 noundef %arg_1) {
entry:
  ; One entry-block stack slot per local (`_3` is `bool`, so stored as `i8`).
  %loc_0 = alloca i64
  %loc_1 = alloca i64
  %loc_2 = alloca i64
  %loc_3 = alloca i8
  store i64 %arg_0, ptr %loc_1
  store i64 %arg_1, ptr %loc_2
  br label %bb0
bb0:
  ; Load parameters, compare signed i64 -> i1, widen i1 -> i8 for `_3`.
  %ld_0 = load i64, ptr %loc_1
  %ld_1 = load i64, ptr %loc_2
  %ibin_2 = icmp sgt i64 %ld_0, %ld_1
  %bext_3 = zext i1 %ibin_2 to i8
  store i8 %bext_3, ptr %loc_3
  ; Reload `_3`, truncate i8 -> i1, and branch to bb1 or bb2.
  %braw_4 = load i8, ptr %loc_3
  %bval_5 = trunc i8 %braw_4 to i1
  br i1 %bval_5, label %bb1, label %bb2
bb1:
  %ld_6 = load i64, ptr %loc_1
  store i64 %ld_6, ptr %loc_0
  %ld_7 = load i64, ptr %loc_0
  ret i64 %ld_7
bb2:
  %ld_8 = load i64, ptr %loc_2
  store i64 %ld_8, ptr %loc_0
  %ld_9 = load i64, ptr %loc_0
  ret i64 %ld_9
}
```

When `clang -O2` compiles this IR, `mem2reg` and instruction combining collapse
all four `alloca`s, loads, stores, and `zext`/`trunc` pairs down to a single
branchless `icmp sgt` + `select` (a conditional move on x86_64/ARM64).

## Common commands

```bash
# Format and lint the Rust workspace
cargo fmt --manifest-path compiler/Cargo.toml --check
cargo clippy --manifest-path compiler/Cargo.toml --all-targets -- -D warnings

# Build the runtime staticlib before running workspace tests
cargo build --manifest-path compiler/Cargo.toml -p sapphire-runtime
cargo test --manifest-path compiler/Cargo.toml --workspace

# Inspect generated LLVM 18 IR for a MIR JSON file
cargo run --manifest-path compiler/Cargo.toml -p sapphire-native -- \
  emit-ll path/to/program.smir.json

# Run Miri on pure-Rust runtime data structures
cargo miri test --manifest-path compiler/Cargo.toml -p sapphire-runtime

# Run cross-backend native E2E parity tests under ASan + UBSan
SAPPHIRE_NATIVE_SANITIZERS=address,undefined \
  pipenv run python -m unittest testing.e2e.native_e2e_test -v
```
