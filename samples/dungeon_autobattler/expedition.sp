/*
 * Multi-floor expedition orchestrator tying together Catalog (SharedRef),
 * per-floor Arena lifecycle (FloorContext with LIFO field ordering),
 * FloorMap DAG traversal, and BattleEngine encounters.
 */

import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.rng as rng_mod;
import samples.dungeon_autobattler.catalog as catalog;
import samples.dungeon_autobattler.items as items;
import samples.dungeon_autobattler.dungeon as dungeon;
import samples.dungeon_autobattler.units as units;
import samples.dungeon_autobattler.combat as combat;
import samples.dungeon_autobattler.replay as replay;

export {
  FloorContext,
  ExpeditionSummary,
  Expedition,
}

// Per-floor arena owner: `floor_arena` is declared BEFORE dependent `proto`
// fields so LIFO teardown drops prototypes before reclaiming the Arena.
struct FloorContext {
  var floor_arena: Arena;
  var floor_number: int;
  var base_weapon: items.ItemTemplate? = none;
  var base_armor: items.ItemTemplate? = none;
  var base_enemy: items.EnemyTemplate? = none;
  var boss_enemy: items.EnemyTemplate? = none;
}

impl FloorContext {
  var func init_templates() {
    let n = self.floor_number;
    self.base_weapon = items.ItemTemplate.create_weapon(
      f"Runed Blade T{n}", 4 + n * 2, self.floor_arena
    );
    self.base_armor = items.ItemTemplate.create_armor(
      f"Warden Mail T{n}", 2 + n, 10 + n * 5, self.floor_arena
    );
    self.base_enemy = items.EnemyTemplate.create_archetype(
      n, false, self.floor_arena
    );
    self.boss_enemy = items.EnemyTemplate.create_archetype(
      n, true, self.floor_arena
    );
  }

  static func create(floor_number: int): FloorContext {
    var fctx = FloorContext {
      floor_arena = Arena(),
      floor_number = floor_number,
    };
    fctx.init_templates();
    return move fctx;
  }
}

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

struct Expedition {
  var cat: catalog.Catalog;
  var tooltips: catalog.TooltipCache;
}

impl Expedition {
  static func create(): Expedition {
    let cat = catalog.Catalog.create_default();
    var tips = catalog.TooltipCache {};
    if let bash ?= cat.get_ability("shield_bash") {
      tips.track("shield_bash", bash);
    }
    if let volley ?= cat.get_ability("flame_volley") {
      tips.track("flame_volley", volley);
    }
    return Expedition {
      cat = cat,
      tooltips = tips,
    };
  }

  func run_expedition(seed: int, floors: int,
                      preset_decisions: replay.DecisionLog? = none):
      ExpeditionSummary {
    var rng = rng_mod.Rng(seed);
    var squad = units.create_default_squad();
    var decisions = replay.DecisionLog.create(seed, floors);
    var log_lines: [String] = [];

    var room_cursor = 0;
    var equip_cursor = 0;
    var floors_cleared = 0;
    var rooms_cleared = 0;
    var total_ticks = 0;
    var total_damage = 0;
    var defeated = false;

    log_lines.push(f"EXPEDITION START seed={seed} floors={floors}");

    var floor_num = 1;
    while floor_num <= floors && !defeated {
      // Fresh FloorContext owns a per-floor Arena that drops at loop end.
      var fctx = FloorContext.create(floor_num);
      var fmap = dungeon.FloorMap(floor_num, rng);
      log_lines.push(
        f"FLOOR {floor_num} rooms={fmap.room_count()} boss={fmap.boss_id}"
      );

      var current_room = fmap.start_id;
      var in_floor = true;
      while in_floor && !defeated {
        guard let room ?= fmap.get_room(current_room) else {
          break;
        }
        let kind_label = types.room_kind_name(room.kind);
        log_lines.push(
          f"  ROOM {room.id} [{kind_label}] depth={room.depth}"
        );

        if room.kind == types.RoomKind.Shrine {
          // Mutate base weapon prototype; unoverridden clones inherit live.
          if var bw ?= fctx.base_weapon {
            items.apply_shrine_blessing(bw, 2, types.Element.Fire);
            let blessed = items.inspect_summary(bw);
            log_lines.push(f"    SHRINE blessed {blessed}");
          }
          for i in range(0, squad.size()) {
            squad[i].heal(18);
          }
        } else if room.kind == types.RoomKind.Treasure {
          if let bw ?= fctx.base_weapon {
            let loot = items.roll_affix_item(
              bw, self.cat, rng, fctx.floor_arena
            );
            var hero_idx = rng.range_int(0, squad.size() - 1);
            if let preset ?= preset_decisions {
              if equip_cursor < preset.equip_choices.size() {
                hero_idx = preset.equip_choices[equip_cursor];
              }
            }
            equip_cursor += 1;
            decisions.record_equip_choice(hero_idx);
            squad[hero_idx].equip_from_template(loot);
            let loot_desc = items.inspect_summary(loot);
            log_lines.push(
              f"    TREASURE {squad[hero_idx].name} equips {loot_desc}"
            );
          }
        } else {
          // Combat or Boss encounter.
          var enemies: [units.CombatUnit] = [];
          if room.kind == types.RoomKind.Boss {
            if let boss_tpl ?= fctx.boss_enemy {
              let boss_clone = items.EnemyTemplate.spawn_variant(
                boss_tpl, boss_tpl.name, 0, fctx.floor_arena
              );
              enemies.push(units.create_enemy_unit(
                200 + floor_num * 10, boss_clone, types.Coord { x = 5, y = 1 }
              ));
            }
            if let base_tpl ?= fctx.base_enemy {
              let guard_clone = items.EnemyTemplate.spawn_variant(
                base_tpl, "Warden Guard", -6, fctx.floor_arena
              );
              enemies.push(units.create_enemy_unit(
                201 + floor_num * 10, guard_clone, types.Coord { x = 4, y = 2 }
              ));
            }
          } else {
            if let base_tpl ?= fctx.base_enemy {
              let e1 = items.EnemyTemplate.spawn_variant(
                base_tpl, "Raider Vanguard", 0, fctx.floor_arena
              );
              let e2 = items.EnemyTemplate.spawn_variant(
                base_tpl, "Raider Skirmisher", -8, fctx.floor_arena
              );
              enemies.push(units.create_enemy_unit(
                100 + room.id * 10, e1, types.Coord { x = 4, y = 1 }
              ));
              enemies.push(units.create_enemy_unit(
                101 + room.id * 10, e2, types.Coord { x = 5, y = 2 }
              ));
            }
          }

          var engine = combat.BattleEngine.create(squad, enemies);
          let outcome = engine.run_to_completion(self.cat, rng);
          total_ticks += outcome.ticks;
          total_damage += outcome.total_damage;

          // Sync hero HP back to the expedition squad and reset energy.
          for i in range(0, squad.size()) {
            squad[i].sync_hp(engine.heroes[i].get_hp());
            squad[i].reset_energy();
            if squad[i].is_alive() {
              squad[i].heal(12);
            }
          }

          let result_str = "WIN";
          if !outcome.heroes_won {
            defeated = true;
            log_lines.push(
              f"    BATTLE LOSS ticks={outcome.ticks} " +
              f"dmg={outcome.total_damage}"
            );
          } else {
            log_lines.push(
              f"    BATTLE {result_str} ticks={outcome.ticks} " +
              f"dmg={outcome.total_damage} " +
              f"survivors={outcome.surviving_heroes}"
            );
          }
        }

        fmap.mark_cleared(room.id);
        rooms_cleared += 1;

        if room.id == fmap.boss_id || defeated {
          in_floor = false;
        } else {
          let options = fmap.next_rooms(room.id);
          if options.empty() {
            in_floor = false;
          } else {
            var pick = rng.range_int(0, options.size() - 1);
            if let preset ?= preset_decisions {
              if room_cursor < preset.room_choices.size() {
                pick = preset.room_choices[room_cursor];
              }
            }
            if pick >= options.size() {
              pick = 0;
            }
            room_cursor += 1;
            decisions.record_room_choice(pick);
            current_room = options[pick];
          }
        }
      }

      if !defeated {
        floors_cleared += 1;
        log_lines.push(f"FLOOR {floor_num} CLEARED");
      }
      floor_num += 1;
    }

    var survivors = 0;
    for i in range(0, squad.size()) {
      if squad[i].is_alive() {
        survivors += 1;
      }
    }

    let victory = !defeated && floors_cleared == floors;
    let status = "VICTORY";
    if !victory {
      log_lines.push(
        f"EXPEDITION END DEFEAT floors={floors_cleared}/{floors} " +
        f"rooms={rooms_cleared} ticks={total_ticks} dmg={total_damage}"
      );
    } else {
      log_lines.push(
        f"EXPEDITION END {status} floors={floors_cleared}/{floors} " +
        f"rooms={rooms_cleared} ticks={total_ticks} dmg={total_damage}"
      );
    }

    let checksum = replay.compute_checksum(
      log_lines, total_damage, total_ticks, floors_cleared
    );
    log_lines.push(f"CHECKSUM={checksum}");

    return ExpeditionSummary {
      seed = seed,
      floors_requested = floors,
      floors_cleared = floors_cleared,
      victory = victory,
      rooms_cleared = rooms_cleared,
      total_ticks = total_ticks,
      total_damage = total_damage,
      surviving_heroes = survivors,
      checksum = checksum,
      log_lines = log_lines,
      decisions = decisions,
    };
  }
}
