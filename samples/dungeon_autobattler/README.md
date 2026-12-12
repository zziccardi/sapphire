# Dungeon Squad

**Dungeon Squad** is a multi-module flagship Sapphire sample combining a seeded
procedural dungeon crawler with a deterministic 6x4 tactical auto-battler. It
runs headlessly across both Python and Lua 5.1 with bit-for-bit identical replay
checksums, and includes an interactive Love2D visualizer with live `@on_reload`
balance patching.

## Game concept & core loop

In **Dungeon Squad**, you guide a three-hero expedition party—**Gavin** (melee
Vanguard), **Lyra** (ranged Archer), and **Devon** (frost Arcanist)—through a
sequence of procedurally generated dungeon floors to defeat each floor's
**Warden** boss. Every run is fully determined by a 31-bit PRNG seed and the
recorded sequence of route and loot assignments.

### Multi-floor expedition loop

1. **Generate the floor map**: Each floor builds a seeded 4-layer directed
   acyclic graph (DAG) of 6–8 rooms, always beginning at an entry **Combat**
   room (depth 0), branching across two middle layers (depths 1–2), and
   converging on a **Boss** room (depth 3).
2. **Resolve the current room**:
   * **Combat**: Pits the squad against floor-scaled Crypt Raiders on the 6x4
     tactical grid. Surviving heroes keep their remaining HP, recover 12 HP
     after winning, and reset skill energy before moving on.
   * **Shrine**: Blesses the floor's base weapon prototype (+2 ATK and Fire
     affinity)—propagating live to unoverridden weapon clones—and heals every
     living hero by 18 HP.
   * **Treasure**: Rolls a random affix (`Fiery`, `Vampiric`, `Swift`, or
     `Cursed`) onto a Copy-on-Write clone of the floor's base weapon and equips
     it onto a hero, carrying the snapshotted attack, element, and gear speed
     bonuses across future rooms and floors.
   * **Boss**: Challenges the party against the floor's Shadow-attuned Warden
     and its Warden Guard. Defeating the Boss clears the floor and descends to
     the next tier with stronger enemies and higher-tier gear prototypes.
3. **Choose the next branch**: After clearing a non-Boss room, the expedition
   picks one of the outgoing DAG edges (or replays a recorded branch from
   `DecisionLog`) until reaching the Boss or losing all heroes.
4. **Victory, defeat & replay verification**: Clearing every requested floor
   with at least one surviving hero ends in `VICTORY`; losing the entire squad
   ends in `DEFEAT`. At run completion, the engine computes a 31-bit rolling
   checksum over the event log and metrics so runs can be replayed and verified
   identically on Python and Lua 5.1.

### Tactical auto-battle mechanics

Combat plays out automatically in discrete ticks on a 6x4 grid (`col` 0–5 by
`row` 0–3):

* **Turn initiative**: Each tick, in-flight skill coroutines advance first; then
  all living units act in descending speed order (including hero `gear_speed`),
  breaking ties by ascending `unit_id`.
* **AI behavior tree**: Every unit evaluates a recursive `Ref<BehaviorNode>`
  tree against its nearest living opponent's Manhattan distance and current
  energy:
  1. Out of attack range -> **Advance** one tile along the larger axis delta
     (+15 energy).
  2. In range with enough energy -> **CastSkill**, spawning a multi-tick
     `Coroutine<CombatEvent>` sequence (`SkillWindup` -> `SkillStrike` ->
     optional `Knockback`) for abilities such as *Shield Bash*, *Flame Volley*,
     *Frost Nova*, and *Shadow Bolt*.
  3. Otherwise -> **BasicAttack** using the unit's effective attack, crit roll
     (15% for heroes, 10% for enemies), and weapon element (+25 energy).
* **Damage & elemental resistances**: Incoming hits subtract equipped armor
  defense (for heroes) and base unit defense (minimum 1 mitigated damage), then
  scale against the defender's `[int; 4]` elemental resistance table
  (`Physical`, `Fire`, `Frost`, `Shadow`, clamped to `[-50%, +75%]`).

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

# Run all 29 native tests on Python and Lua 5.1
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
