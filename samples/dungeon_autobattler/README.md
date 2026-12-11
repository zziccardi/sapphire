# Dungeon Squad

**Dungeon Squad** is a multi-module flagship Sapphire sample combining a seeded
procedural dungeon crawler (branching floor DAGs, shrines, treasure chests, and
prototypal item modifiers) with a deterministic 6x4 tactical auto-battler
(multi-phase skill coroutines, recursive AI behavior trees, and byte-for-byte
replayable runs across Python and Lua 5.1).

## Architecture

The application is organized around three explicit lifetime tiers mapped onto
Sapphire's memory model:

1. **Catalog tier (`SharedRef<T>` / `WeakRef<T>`)**: Immutable ability and
   affix definitions (`AbilityDef`, `AffixSpec`) shared via `SharedRef` and
   observed without ownership by `TooltipCache` via `WeakRef`.
2. **Floor tier (`Arena` + `proto` / `clone`)**: Each floor owns a
   `FloorContext` whose `var floor_arena: Arena` is declared before its
   dependent `ItemTemplate` and `EnemyTemplate` prototypes for LIFO teardown.
   Shrines mutate base prototypes in place, propagating live updates to
   unoverridden clones while preserving Copy-on-Write affix overrides.
3. **Encounter tier (stack structs, `Ref<T>`, `Coroutine<T>`, `__del__()`)**:
   Tactical combat runs on stack-resident `Hero` (`struct Hero: CombatUnit,
   EquipmentSlots`) and `CombatUnit` structs on a generic `SpatialGrid<T>`,
   driven by `Ref<BehaviorNode>` AI trees and stackless
   `Coroutine<CombatEvent>` skill sequences, with a move-only `ReplayWriter`
   flushing deterministic logs via `func __del__()`.

## Module layout

| Module | Purpose |
| :--- | :--- |
| [rng.sp](rng.sp) | 31-bit Park-Miller MINSTD PRNG (`Rng`) for exact Python/Lua 5.1 parity |
| [types.sp](types.sp) | Domain enums, `Coord`, `Stats` (`static let` bounds, `[int; 4]` resistances), `DamagePacket` |
| [catalog.sp](catalog.sp) | `SharedRef<AbilityDef>` / `SharedRef<AffixSpec>` catalog and `WeakRef` `TooltipCache` |
| [items.sp](items.sp) | `@arena_safe trait Inspectable`, `proto ItemTemplate` / `EnemyTemplate`, CoW affixes, shrines |
| [dungeon.sp](dungeon.sp) | Constructed `FloorMap` generating seeded 6-8 room branching DAGs ending in a Boss |
| [units.sp](units.sp) | Multi-parent `Hero: CombatUnit, EquipmentSlots`, ancestor dispatch, `trait Combatant` |
| [grid.sp](grid.sp) | Generic `SpatialGrid<T>`, `UnitRef`, and concrete `BattleBoard` 6x4 wrapper |
| [combat.sp](combat.sp) | `BattleEngine`, `Ref<BehaviorNode>` AI tree, and `Coroutine<CombatEvent>` skills |
| [replay.sp](replay.sp) | Move-only `ReplayWriter` (`__del__` `std.fs` flush), `DecisionLog`, 31-bit checksum |
| [expedition.sp](expedition.sp) | Multi-floor `Expedition` orchestrator and per-floor `FloorContext` `Arena` lifecycle |
| [main.sp](main.sp) | Cross-backend CLI entry point (`std.os`, `std.time`, `std.utf8`) |
| [visualizer.sp](visualizer.sp) | Headless `RenderSurface` trait, `VisualizerState`, UTF-8 typewriter feed, balance patcher |
| [love_main.sp](love_main.sp) | Thin Love2D host shell (`@export("love.*")`) and `@on_reload` live balance hook |

Native unit and integration tests live in `tests/`:
`core_test.sp`, `dungeon_items_test.sp`, `units_grid_test.sp`, `combat_test.sp`,
`expedition_test.sp`, and `love_render_test.sp`.

## Running the sample

### Run the CLI (default seed and floors)

```bash
pipenv run sapphire samples/dungeon_autobattler/main.sp
pipenv run sapphire samples/dungeon_autobattler/main.sp -t lua
```

### Verify cross-backend replay parity (Python vs. Lua 5.1)

Build both targets and run with `--seed`, `--floors`, `--out`, and
`--verify-replay`:

```bash
pipenv run sapphire build samples/dungeon_autobattler/main.sp \
  -o /tmp/dungeon_py.py
pipenv run sapphire build samples/dungeon_autobattler/main.sp -t lua \
  -o /tmp/dungeon_lua.lua

PYTHONPATH=/tmp:sapphire/lib:. python3 /tmp/dungeon_py.py \
  --seed 42 --floors 2 --out /tmp/replay_py.txt --verify-replay
LUA_PATH="/tmp/?.lua;sapphire/lib/?.lua;./?.lua;;" lua5.1 /tmp/dungeon_lua.lua \
  --seed 42 --floors 2 --out /tmp/replay_lua.txt --verify-replay

diff -u /tmp/replay_py.txt /tmp/replay_lua.txt
```

### Run the test suite and type-checker

```bash
# Type-check both targets
pipenv run sapphire check samples/dungeon_autobattler/main.sp --json
pipenv run sapphire check samples/dungeon_autobattler/main.sp -t lua --json
pipenv run sapphire check samples/dungeon_autobattler/love_main.sp -t lua --json

# Run all 19 native tests on Python and Lua 5.1
pipenv run sapphire test samples/dungeon_autobattler/tests/
pipenv run sapphire test samples/dungeon_autobattler/tests/ -t lua
```

### Run the Love2D visualizer with live hot-reload

```bash
pipenv run sapphire run samples/dungeon_autobattler/love_main.sp \
  -t love2d -o /tmp/dungeon_love/main.lua --dev
```

Controls: `Space` advances one combat tick, `P` toggles pause, and `R` resets
the floor. Editing `RELOAD_WEAPON_BONUS` or `RELOAD_ENEMY_ATK_DELTA` in
[visualizer.sp](visualizer.sp) triggers `@on_reload` to patch live floor
prototypes mid-run without resetting the current floor or battle state.
