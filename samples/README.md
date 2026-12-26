# Sapphire sample programs

Runnable `.sp` examples demonstrating core Sapphire language features, memory
management, host interoperability, and idioms.

Run any sample with the Python backend (default) or Lua 5.1 backend:

```bash
sapphire samples/overview.sp
sapphire samples/overview.sp -t lua
```

## Start here

| Sample | What it demonstrates |
| :--- | :--- |
| [overview.sp](overview.sp) | Core tour: structs, traits, optionals, `guard`, lambdas, and collections |
| [script_demo.sp](script_demo.sp) | Module entry (`func main()`) and compile-time module constants |
| [sample_test.sp](sample_test.sp) | Native unit testing with `std.testing` (`sapphire test samples/sample_test.sp`) |

## Comprehensive multi-module applications

For larger, end-to-end examples of full multi-module Sapphire programs with
native `std.testing` suites and cross-backend parity, explore these flagship
projects:

| Application | What it demonstrates |
| :--- | :--- |
| [dungeon_autobattler/](dungeon_autobattler/README.md) | **Dungeon Squad** — 13-module procedural dungeon crawler and 6x4 tactical auto-battler (CLI + Love2D visualizer with `@on_reload` hot-reload, `SharedRef`/`WeakRef`, per-floor `Arena`/`proto` CoW, multi-parent delegation, `Ref` AI trees, `Coroutine` skills, RAII `__del__` replays, and 29 unit/E2E tests) |
| [narrative_engine/](narrative_engine/README.md) | **Narrative & Dialogue Engine** — 8-module `.story` DSL parser, static graph validator, and stateful dialogue runner (`Ref` condition ASTs, `SharedRef`/`WeakRef` validation cache, scene-scoped `Arena`/`proto` CoW shadowing, `Coroutine` beat streaming, UTF-8 typewriter, RAII `__del__` transcripts, and 20 unit/E2E tests) |
| [ray_tracer/](ray_tracer/README.md) | **Software Ray Tracer** — 5-module 3D recursive ray tracer exporting ASCII PPM (`P3`) images with byte-for-byte parity across Python, Lua 5.1, LuaJIT, and Native LLVM `-O2` (unboxed stack `Vec3`/`Ray` math, closed-world `[Hittable]`/`[Material]` tagged-union traits, Fresnel glass, soft shadows, RAII `__del__` render guard, and 5 unit tests) |

## Types, collections & control flow

| Sample | What it demonstrates |
| :--- | :--- |
| [array_demo.sp](array_demo.sp) | Array methods (`map`, `filter`, `reduce`, `sort`, `push`, `pop`, etc.) |
| [map_demo.sp](map_demo.sp) | Map creation, lookup, iteration, and mutation |
| [string_demo.sp](string_demo.sp) | Built-in `String` methods and interpolation |
| [enum_demo.sp](enum_demo.sp) | Integer- and string-backed enums |
| [match_demo.sp](match_demo.sp) | `match` expressions, multi-patterns, and `yield` blocks |
| [loop_control_demo.sp](loop_control_demo.sp) | `while`, `for-in`, `range()`, `break`, and `continue` |
| [casting_demo.sp](casting_demo.sp) | Infallible static casting (`as`) and string conversions |

## Traits, delegation & generics

| Sample | What it demonstrates |
| :--- | :--- |
| [trait_subtyping_demo.sp](trait_subtyping_demo.sp) | Nominal traits, implicit subtyping, and heterogeneous `[Trait]` arrays |
| [multi_parent_delegation_demo.sp](multi_parent_delegation_demo.sp) | Static multi-parent struct composition and method forwarding |
| [generics_demo.sp](generics_demo.sp) | Compile-time monomorphized generic structs and functions |

## Memory, arenas, RAII & coroutines

| Sample | What it demonstrates |
| :--- | :--- |
| [arena_demo.sp](arena_demo.sp) | Lexical `Arena` allocation, `proto`, `clone`, and copy-on-write |
| [destructors.sp](destructors.sp) | Deterministic LIFO destructors (`__del__`) |
| [raii_resource_demo.sp](raii_resource_demo.sp) | Scope-bound RAII resource cleanup and explicit `move` |
| [coroutine_demo.sp](coroutine_demo.sp) | Stackless `Coroutine<T>` generators and `yield` |
| [producer_consumer.sp](producer_consumer.sp) | Cooperative producer/consumer with generic `RingBuffer<T>` and backpressure |

## Game dev, apps & host interop

| Sample | What it demonstrates |
| :--- | :--- |
| [love2d_demo.sp](love2d_demo.sp) | Love2D host bindings (`@extern` / `@export`) targeting Lua 5.1 |
| [love2d_showcase.sp](love2d_showcase.sp) | Love2D hot-reload showcase with `proto`/`clone` drones in an `Arena` and `@on_reload` toast |
| [game_loop.sp](game_loop.sp) | Love2D-style `load` / `update` / `draw` game loop architecture |
| [simulation.sp](simulation.sp) | Multi-entity simulation combining traits, arenas, and state updates |
| [python_interop.sp](python_interop.sp) | Calling into Python host runtime APIs via `@extern` |
| [gui.sp](gui.sp) | Typed UI component tree using enums and traits |
| [web_api_client.sp](web_api_client.sp) | Typed HTTP client SDK modeling status enums and optionals |

## Algorithms & data structures

| Sample | What it demonstrates |
| :--- | :--- |
| [algorithms/binary_search.sp](algorithms/binary_search.sp) | Iterative binary search with `std.testing` suite (`binary_search_test.sp`) |
| [algorithms/bubble_sort.sp](algorithms/bubble_sort.sp) | In-place bubble sort with `var` array parameter (`bubble_sort_test.sp`) |
| [algorithms/merge_sort.sp](algorithms/merge_sort.sp) | Recursive divide-and-conquer merge sort (`merge_sort_test.sp`) |
| [algorithms/quick_sort.sp](algorithms/quick_sort.sp) | In-place Lomuto quicksort (`quick_sort_test.sp`) |
| [data_structures/binary_search_tree.sp](data_structures/binary_search_tree.sp) | `Ref<Node>` binary search tree with traversal (`binary_search_tree_test.sp`) |
| [data_structures/linked_list.sp](data_structures/linked_list.sp) | `Ref<Node>` singly linked list (`linked_list_test.sp`) |

## Language comparisons

| Sample | What it demonstrates |
| :--- | :--- |
| [rust_comparison_ergonomics.sp](rust_comparison_ergonomics.sp) | Companion code for [docs/rust_comparison.md](../docs/rust_comparison.md) |
| [rust_comparison_graphs.sp](rust_comparison_graphs.sp) | Arena-backed graph structures compared against Rust |
