/*
 * Multi-floor expedition orchestrator tying together Catalog (SharedRef),
 * per-floor Arena lifecycle (FloorContext with LIFO field ordering),
 * FloorMap DAG traversal, and BattleEngine encounters.
 */

import samples.dungeon_autobattler.catalog;
import samples.dungeon_autobattler.combat;
import samples.dungeon_autobattler.dungeon;
import samples.dungeon_autobattler.items;
import samples.dungeon_autobattler.replay;
import samples.dungeon_autobattler.rng as rng_lib;
import samples.dungeon_autobattler.types;
import samples.dungeon_autobattler.units;

export {
  Expedition,
  ExpeditionSummary,
  FloorContext,
}

// Per-floor arena owner: `floor_arena` is declared BEFORE dependent `proto`
// fields so LIFO teardown drops prototypes before reclaiming the Arena.
struct FloorContext {
  var floor_arena: Arena;
  var floor_number: int;
  var base_weapon: items.ItemTemplate?;
  var base_armor: items.ItemTemplate?;
  var base_enemy: items.EnemyTemplate?;
  var boss_enemy: items.EnemyTemplate?;
}

impl FloorContext {
  // Allocates a fresh FloorContext with its Arena and floor-scaled prototypes.
  static func create(floor_number: int): FloorContext {
    var floor_ctx = FloorContext {
      floor_arena = Arena(),
      floor_number = floor_number,
    };
    floor_ctx.init_templates();
    return move floor_ctx;
  }

  // Populates the floor's base weapon, armor, raider, and boss prototypes.
  var func init_templates() {
    let level = self.floor_number;
    self.base_weapon = items.ItemTemplate.create_weapon(
      f"Runed Blade T{level}", 4 + level * 2, self.floor_arena
    );
    self.base_armor = items.ItemTemplate.create_armor(
      f"Warden Mail T{level}", 2 + level, 10 + level * 5, self.floor_arena
    );
    self.base_enemy = items.EnemyTemplate.create_archetype(
      level, false, self.floor_arena
    );
    self.boss_enemy = items.EnemyTemplate.create_archetype(
      level, true, self.floor_arena
    );
  }
}

// Immutable-style report summarizing the outcome, metrics, checksum, and
// captured decisions of a completed expedition.
struct ExpeditionSummary {
  var seed: int;
  var floors_requested: int;
  var floors_cleared: int;
  var victory: bool;
  var rooms_cleared: int;
  var total_ticks: int;
  var total_damage: int;
  var surviving_heroes: int;
  var checksum: int;
  var log_lines: [String];
  var decisions: replay.DecisionLog;
}

// Internal mutable accumulator threaded across floors and room encounters
// during a single expedition run.
struct RunProgress {
  var room_cursor: int = 0;
  var equip_cursor: int = 0;
  var floors_cleared: int = 0;
  var rooms_cleared: int = 0;
  var total_ticks: int = 0;
  var total_damage: int = 0;
  var is_defeated: bool = false;
  var log_lines: [String] = [];
  var decisions: replay.DecisionLog;
}

// Top-level campaign coordinator owning the SharedRef catalog and WeakRef
// tooltip observer cache across multi-floor dungeon runs.
struct Expedition {
  var cat: catalog.Catalog;
  var tooltips: catalog.TooltipCache;
}

impl Expedition {
  // Initializes an Expedition with the default ability/affix catalog and
  // tracks key abilities in its WeakRef-backed TooltipCache.
  static func create(): Expedition {
    let default_cat = catalog.Catalog.create_default();
    var tips = catalog.TooltipCache {};
    if let bash ?= default_cat.get_ability("shield_bash") {
      tips.track("shield_bash", bash);
    }
    if let volley ?= default_cat.get_ability("flame_volley") {
      tips.track("flame_volley", volley);
    }
    return Expedition {
      cat = default_cat,
      tooltips = tips,
    };
  }

  // Runs a full seeded multi-floor dungeon expedition, optionally replaying
  // previously recorded room/equipment choices for parity verification.
  func run_expedition(seed: int, floors: int,
                      preset_decisions: replay.DecisionLog? = none):
      ExpeditionSummary {
    var rng = rng_lib.Rng(seed);
    var squad = units.create_default_squad();
    var progress = RunProgress {
      decisions = replay.DecisionLog.create(seed, floors),
    };
    progress.log_lines.push(f"EXPEDITION START seed={seed} floors={floors}");

    var floor_num = 1;
    while floor_num <= floors && !progress.is_defeated {
      self._run_floor(floor_num, preset_decisions, squad, rng, progress);
      floor_num += 1;
    }

    let survivors = _count_surviving_heroes(squad);
    let victory = !progress.is_defeated && progress.floors_cleared == floors;
    let status = victory ? "VICTORY" : "DEFEAT";
    progress.log_lines.push(
      f"EXPEDITION END {status} floors={progress.floors_cleared}/{floors} " +
      f"rooms={progress.rooms_cleared} ticks={progress.total_ticks} " +
      f"dmg={progress.total_damage}"
    );

    let checksum = replay.compute_checksum(
      progress.log_lines,
      progress.total_damage,
      progress.total_ticks,
      progress.floors_cleared
    );
    progress.log_lines.push(f"CHECKSUM={checksum}");

    return ExpeditionSummary {
      seed = seed,
      floors_requested = floors,
      floors_cleared = progress.floors_cleared,
      victory = victory,
      rooms_cleared = progress.rooms_cleared,
      total_ticks = progress.total_ticks,
      total_damage = progress.total_damage,
      surviving_heroes = survivors,
      checksum = checksum,
      log_lines = copy progress.log_lines,
      decisions = copy progress.decisions,
    };
  }

  // Generates and traverses a single dungeon floor inside its own FloorContext
  // so all floor-scoped prototypes are reclaimed deterministically on exit.
  func _run_floor(floor_num: int, preset_decisions: replay.DecisionLog?,
                  var squad: [units.Hero], var rng: rng_lib.Rng,
                  var progress: RunProgress) {
    var floor_ctx = FloorContext.create(floor_num);
    var floor_map = dungeon.FloorMap(floor_num, rng);
    progress.log_lines.push(
      f"FLOOR {floor_num} rooms={floor_map.room_count()} " +
      f"boss={floor_map.boss_id}"
    );

    var current_room = floor_map.start_id;
    var in_floor = true;
    while in_floor && !progress.is_defeated {
      guard let room ?= floor_map.get_room(current_room) else {
        break;
      }
      let kind_label = types.room_kind_name(room.kind);
      progress.log_lines.push(
        f"  ROOM {room.id} [{kind_label}] depth={room.depth}"
      );

      if room.kind == types.RoomKind.Shrine {
        _resolve_shrine_room(floor_ctx, squad, progress);
      } else if room.kind == types.RoomKind.Treasure {
        self._resolve_treasure_room(
          preset_decisions, floor_ctx, squad, rng, progress
        );
      } else {
        self._resolve_combat_room(
          floor_num, room, floor_ctx, squad, rng, progress
        );
      }

      floor_map.mark_cleared(room.id);
      progress.rooms_cleared += 1;

      if room.id == floor_map.boss_id || progress.is_defeated {
        in_floor = false;
      } else if let next_id ?= _pick_next_room(
          floor_map, room.id, preset_decisions, rng, progress) {
        current_room = next_id;
      } else {
        in_floor = false;
      }
    }

    if !progress.is_defeated {
      progress.floors_cleared += 1;
      progress.log_lines.push(f"FLOOR {floor_num} CLEARED");
    }
  }

  // Rolls an affixed weapon clone from the floor's base weapon prototype and
  // equips it onto the chosen hero (or replayed hero choice).
  func _resolve_treasure_room(preset_decisions: replay.DecisionLog?,
                              var floor_ctx: FloorContext,
                              var squad: [units.Hero], var rng: rng_lib.Rng,
                              var progress: RunProgress) {
    guard let base_weapon ?= floor_ctx.base_weapon else {
      return;
    }
    let loot = items.roll_affix_item(
      base_weapon, self.cat, rng, floor_ctx.floor_arena
    );
    var hero_idx = rng.range_int(0, squad.size() - 1);
    if let preset ?= preset_decisions {
      if progress.equip_cursor < preset.equip_choices.size() {
        hero_idx = preset.equip_choices[progress.equip_cursor];
      }
    }
    progress.equip_cursor += 1;
    progress.decisions.record_equip_choice(hero_idx);
    squad[hero_idx].equip_from_template(loot);
    let loot_desc = items.inspect_summary(loot);
    progress.log_lines.push(
      f"    TREASURE {squad[hero_idx].name} equips {loot_desc}"
    );
  }

  // Runs a Combat or Boss encounter, synchronizes surviving hero HP back to
  // the expedition roster, and records battle metrics.
  func _resolve_combat_room(floor_num: int, room: dungeon.RoomNode,
                            var floor_ctx: FloorContext,
                            var squad: [units.Hero], var rng: rng_lib.Rng,
                            var progress: RunProgress) {
    let enemies = _spawn_room_enemies(floor_num, room, floor_ctx);
    var engine = combat.BattleEngine.create(squad, enemies);
    let outcome = engine.run_to_completion(self.cat, rng);
    progress.total_ticks += outcome.ticks;
    progress.total_damage += outcome.total_damage;

    // Sync battle HP back to persistent squad members and heal survivors.
    for idx in range(squad.size()) {
      squad[idx].sync_hp(engine.heroes[idx].get_hp());
      squad[idx].reset_energy();
      if squad[idx].is_alive() {
        squad[idx].heal(12);
      }
    }

    if !outcome.heroes_won {
      progress.is_defeated = true;
      progress.log_lines.push(
        f"    BATTLE LOSS ticks={outcome.ticks} dmg={outcome.total_damage}"
      );
    } else {
      progress.log_lines.push(
        f"    BATTLE WIN ticks={outcome.ticks} dmg={outcome.total_damage} " +
        f"survivors={outcome.surviving_heroes}"
      );
    }
  }
}

// Mutates the floor's base weapon prototype so future and unoverridden clones
// inherit the shrine blessing live, and heals the squad.
func _resolve_shrine_room(var floor_ctx: FloorContext, var squad: [units.Hero],
                          var progress: RunProgress) {
  if var base_weapon ?= floor_ctx.base_weapon {
    items.apply_shrine_blessing(2, types.Element.Fire, base_weapon);
    let blessed = items.inspect_summary(base_weapon);
    progress.log_lines.push(f"    SHRINE blessed {blessed}");
  }
  for idx in range(squad.size()) {
    squad[idx].heal(18);
  }
}

// Clones floor-scoped enemy prototypes into stack-owned CombatUnits for either
// a Boss room or standard Combat room.
func _spawn_room_enemies(floor_num: int, room: dungeon.RoomNode,
                         var floor_ctx: FloorContext): [units.CombatUnit] {
  var enemies: [units.CombatUnit] = [];
  if room.kind == types.RoomKind.Boss {
    if let boss_tpl ?= floor_ctx.boss_enemy {
      let boss_clone = items.EnemyTemplate.spawn_variant(
        boss_tpl, boss_tpl.name, 0, floor_ctx.floor_arena
      );
      enemies.push(units.create_enemy_unit(
        200 + floor_num * 10, boss_clone, types.Coord { col = 5, row = 1 }
      ));
    }
    if let base_tpl ?= floor_ctx.base_enemy {
      let guard_clone = items.EnemyTemplate.spawn_variant(
        base_tpl, "Warden Guard", -6, floor_ctx.floor_arena
      );
      enemies.push(units.create_enemy_unit(
        201 + floor_num * 10, guard_clone, types.Coord { col = 4, row = 2 }
      ));
    }
    return enemies;
  }

  if let base_tpl ?= floor_ctx.base_enemy {
    let vanguard_tpl = items.EnemyTemplate.spawn_variant(
      base_tpl, "Raider Vanguard", 0, floor_ctx.floor_arena
    );
    let skirmisher_tpl = items.EnemyTemplate.spawn_variant(
      base_tpl, "Raider Skirmisher", -8, floor_ctx.floor_arena
    );
    enemies.push(units.create_enemy_unit(
      100 + room.id * 10, vanguard_tpl, types.Coord { col = 4, row = 1 }
    ));
    enemies.push(units.create_enemy_unit(
      101 + room.id * 10, skirmisher_tpl, types.Coord { col = 5, row = 2 }
    ));
  }
  return enemies;
}

// Selects the next outgoing room ID along the floor DAG (replaying recorded
// choices when provided) and appends the branch index to DecisionLog.
func _pick_next_room(floor_map: dungeon.FloorMap, room_id: int,
                     preset_decisions: replay.DecisionLog?,
                     var rng: rng_lib.Rng, var progress: RunProgress): int? {
  let options = floor_map.next_rooms(room_id);
  if options.empty() {
    return none;
  }
  var pick = rng.range_int(0, options.size() - 1);
  if let preset ?= preset_decisions {
    if progress.room_cursor < preset.room_choices.size() {
      pick = preset.room_choices[progress.room_cursor];
    }
  }
  if pick >= options.size() {
    pick = 0;
  }
  progress.room_cursor += 1;
  progress.decisions.record_room_choice(pick);
  return options[pick];
}

// Counts how many heroes remain alive at the end of an expedition.
func _count_surviving_heroes(squad: [units.Hero]): int {
  var survivors = 0;
  for hero in squad {
    if hero.is_alive() {
      survivors += 1;
    }
  }
  return survivors;
}
