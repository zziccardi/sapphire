/*
 * Headless visualizer state, RenderSurface trait, UTF-8 typewriter slicing,
 * and live balance patch logic shared between love_main.sp and headless tests.
 */

import std.math;
import std.utf8;

import samples.dungeon_autobattler.catalog;
import samples.dungeon_autobattler.combat;
import samples.dungeon_autobattler.dungeon;
import samples.dungeon_autobattler.expedition;
import samples.dungeon_autobattler.items;
import samples.dungeon_autobattler.rng as rng_lib;
import samples.dungeon_autobattler.types;
import samples.dungeon_autobattler.units;

export {
  RELOAD_ENEMY_ATK_DELTA,
  RELOAD_WEAPON_BONUS,
  RenderSurface,
  TICK_INTERVAL_SEC,
  TYPEWRITER_CPS,
  VisualizerState,
  apply_balance_patch,
  render_scene,
  typewriter_slice,
}

// Tunable balance constants re-applied live via @on_reload in --dev mode.
let RELOAD_WEAPON_BONUS: int = 2;
let RELOAD_ENEMY_ATK_DELTA: int = 1;
let TICK_INTERVAL_SEC: float = 0.65;
let TYPEWRITER_CPS: float = 48.0;

// Layout constants shared across the tactical grid and unit renderer.
let GRID_ORIGIN_X: float = 240.0;
let GRID_ORIGIN_Y: float = 60.0;
let GRID_CELL_SIZE: float = 76.0;

// Abstract 2D drawing surface decoupling rendering from Love2D so tests can
// verify draw calls headlessly on both Python and Lua 5.1.
trait RenderSurface {
  var func clear_bg(red: float, green: float, blue: float);
  var func set_color(red: float, green: float, blue: float);
  var func fill_rect(pos_x: float, pos_y: float, width: float, height: float);
  var func line_rect(pos_x: float, pos_y: float, width: float, height: float);
  var func fill_circle(pos_x: float, pos_y: float, radius: float);
  var func draw_text(text: String, pos_x: float, pos_y: float);
}

// Persistent state for an interactive single-floor Dungeon Squad encounter.
struct VisualizerState {
  var floor_ctx: expedition.FloorContext;
  var floor_map: dungeon.FloorMap;
  var cat: catalog.Catalog;
  var rng: rng_lib.Rng;
  var engine: combat.BattleEngine;
  var tick_accum: float;
  var feed_chars: float;
  var reload_count: int;
  var paused: bool;
}

impl VisualizerState {
  // Initializes a playable floor arena, map, squad, and opening battle.
  static func create(seed: int = 42, floor_num: int = 1): VisualizerState {
    var rng = rng_lib.Rng(seed);
    let default_cat = catalog.Catalog.create_default();
    var floor_ctx = expedition.FloorContext.create(floor_num);
    let floor_map = dungeon.FloorMap(floor_num, rng);
    let squad = units.create_default_squad();

    var enemies: [units.CombatUnit] = [];
    if let base_tpl ?= floor_ctx.base_enemy {
      let vanguard_tpl = items.EnemyTemplate.spawn_variant(
        base_tpl, "Raider Vanguard", 0, floor_ctx.floor_arena
      );
      let skirmisher_tpl = items.EnemyTemplate.spawn_variant(
        base_tpl, "Raider Skirmisher", -6, floor_ctx.floor_arena
      );
      enemies.push(units.create_enemy_unit(
        101, vanguard_tpl, types.Coord { col = 4, row = 1 }
      ));
      enemies.push(units.create_enemy_unit(
        102, skirmisher_tpl, types.Coord { col = 5, row = 2 }
      ));
    }

    var engine = combat.BattleEngine.create(squad, enemies);
    return VisualizerState {
      floor_ctx = move floor_ctx,
      floor_map = floor_map,
      cat = default_cat,
      rng = rng,
      engine = move engine,
      tick_accum = 0.0,
      feed_chars = 0.0,
      reload_count = 0,
      paused = false,
    };
  }

  // Advances the simulation by one combat tick and resets the typewriter feed.
  var func step_once(): bool {
    let ongoing = self.engine.step_tick(self.cat, self.rng);
    self.feed_chars = 0.0;
    return ongoing;
  }
}

// Slices `text` to `visible_chars` UTF-8 codepoints for typewriter reveal
// without splitting multi-byte glyphs.
func typewriter_slice(text: String, visible_chars: int): String {
  if visible_chars <= 0 {
    return "";
  }
  if let total ?= utf8.size(text) {
    if visible_chars >= total {
      return text;
    }
    return utf8.sub(text, 0, visible_chars);
  }
  return text;
}

// Patches live floor prototypes during @on_reload without resetting battle
// progress or recreating the active FloorContext Arena.
func apply_balance_patch(weapon_bonus: int, enemy_atk_delta: int,
                         var state: VisualizerState) {
  if var base_weapon ?= state.floor_ctx.base_weapon {
    items.apply_shrine_blessing(weapon_bonus, types.Element.Fire, base_weapon);
  }
  if var base_enemy ?= state.floor_ctx.base_enemy {
    items.apply_shrine_curse(enemy_atk_delta, 0, base_enemy);
  }
  state.reload_count += 1;
}

// Draws the full Dungeon Squad frame: floor map, 6x4 board, living units with
// HP/energy bars, and the UTF-8 typewriter combat feed.
func render_scene(state: VisualizerState, var surface: RenderSurface) {
  surface.clear_bg(0.08, 0.1, 0.14);
  _render_floor_map(state, surface);
  _render_battle_grid(state, surface);
  _render_units(state, surface);
  _render_combat_feed(state, surface);
}

// Draws the left-hand floor header and color-coded DAG room nodes.
func _render_floor_map(state: VisualizerState, var surface: RenderSurface) {
  surface.set_color(0.9, 0.9, 0.95);
  surface.draw_text(
    f"Floor {state.floor_map.floor_number} (Reloads: {state.reload_count})",
    20.0, 18.0
  );
  for room_idx in range(state.floor_map.room_count()) {
    if let room ?= state.floor_map.get_room(room_idx) {
      let room_x = 40.0 + (room.depth as float) * 38.0;
      let room_y = 70.0 + ((room.id % 3) as float) * 44.0;
      if room.kind == types.RoomKind.Boss {
        surface.set_color(0.9, 0.25, 0.25);
      } else if room.kind == types.RoomKind.Shrine {
        surface.set_color(0.3, 0.85, 0.65);
      } else if room.kind == types.RoomKind.Treasure {
        surface.set_color(0.95, 0.8, 0.25);
      } else {
        surface.set_color(0.45, 0.65, 0.9);
      }
      surface.fill_circle(room_x, room_y, 10.0);
    }
  }
}

// Draws the central 6x4 tactical board tiles.
func _render_battle_grid(state: VisualizerState, var surface: RenderSurface) {
  for row_idx in range(state.engine.board.height()) {
    for col_idx in range(state.engine.board.width()) {
      let cell_x = GRID_ORIGIN_X + (col_idx as float) * GRID_CELL_SIZE;
      let cell_y = GRID_ORIGIN_Y + (row_idx as float) * GRID_CELL_SIZE;
      let inset_size = GRID_CELL_SIZE - 4.0;
      surface.set_color(0.16, 0.2, 0.28);
      surface.fill_rect(cell_x, cell_y, inset_size, inset_size);
      surface.set_color(0.3, 0.36, 0.48);
      surface.line_rect(cell_x, cell_y, inset_size, inset_size);
    }
  }
}

// Draws living heroes (HP + energy bars) and living enemies (HP bars).
func _render_units(state: VisualizerState, var surface: RenderSurface) {
  for hero in state.engine.heroes {
    if !hero.is_alive() {
      continue;
    }
    let hero_x = GRID_ORIGIN_X + (hero.pos.col as float) * GRID_CELL_SIZE +
                 36.0;
    let hero_y = GRID_ORIGIN_Y + (hero.pos.row as float) * GRID_CELL_SIZE +
                 34.0;
    surface.set_color(0.25, 0.72, 0.95);
    surface.fill_circle(hero_x, hero_y, 18.0);

    let hp_ratio = (hero.get_hp() as float) /
                   (math.max(hero.stats.max_hp, 1) as float);
    let energy_ratio = (hero.energy as float) /
                       (math.max(hero.stats.max_energy, 1) as float);
    surface.set_color(0.2, 0.85, 0.35);
    surface.fill_rect(hero_x - 24.0, hero_y + 22.0, 48.0 * hp_ratio, 5.0);
    surface.set_color(0.95, 0.78, 0.2);
    surface.fill_rect(hero_x - 24.0, hero_y + 29.0, 48.0 * energy_ratio, 4.0);
  }

  for enemy in state.engine.enemies {
    if !enemy.is_alive() {
      continue;
    }
    let enemy_x = GRID_ORIGIN_X + (enemy.pos.col as float) * GRID_CELL_SIZE +
                  36.0;
    let enemy_y = GRID_ORIGIN_Y + (enemy.pos.row as float) * GRID_CELL_SIZE +
                  34.0;
    surface.set_color(0.92, 0.32, 0.32);
    surface.fill_circle(enemy_x, enemy_y, 18.0);

    let hp_ratio = (enemy.get_hp() as float) /
                   (math.max(enemy.stats.max_hp, 1) as float);
    surface.set_color(0.95, 0.35, 0.25);
    surface.fill_rect(enemy_x - 24.0, enemy_y + 22.0, 48.0 * hp_ratio, 5.0);
  }
}

// Draws the bottom combat log line revealed progressively by the typewriter.
func _render_combat_feed(state: VisualizerState, var surface: RenderSurface) {
  surface.set_color(0.95, 0.95, 0.98);
  var feed_line = "Dungeon Squad — Press SPACE to step, P to pause";
  if !state.engine.events.empty() {
    let last_idx = state.engine.events.size() - 1;
    let event = state.engine.events[last_idx];
    let tag = combat.event_kind_name(event.kind);
    feed_line = f"[T{event.tick} {tag}] {event.summary}";
  }
  let shown = typewriter_slice(feed_line, math.floor(state.feed_chars) as int);
  surface.draw_text(shown, 20.0, 390.0);
}
