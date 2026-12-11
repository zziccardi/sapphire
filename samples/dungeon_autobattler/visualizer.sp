/*
 * Headless visualizer state, RenderSurface trait, UTF-8 typewriter slicing,
 * and live balance patch logic shared between love_main.sp and headless tests.
 */

import std.math as math;
import std.utf8 as utf8;
import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.rng as rng_mod;
import samples.dungeon_autobattler.catalog as catalog;
import samples.dungeon_autobattler.items as items;
import samples.dungeon_autobattler.dungeon as dungeon;
import samples.dungeon_autobattler.units as units;
import samples.dungeon_autobattler.combat as combat;
import samples.dungeon_autobattler.expedition as expedition;

export {
  RenderSurface,
  VisualizerState,
  typewriter_slice,
  render_scene,
  apply_balance_patch,
  RELOAD_WEAPON_BONUS,
  RELOAD_ENEMY_ATK_DELTA,
  TICK_INTERVAL_SEC,
  TYPEWRITER_CPS,
}

// Tunable balance constants re-applied live via @on_reload in --dev mode.
let RELOAD_WEAPON_BONUS: int = 2;
let RELOAD_ENEMY_ATK_DELTA: int = 1;
let TICK_INTERVAL_SEC: float = 0.65;
let TYPEWRITER_CPS: float = 48.0;

trait RenderSurface {
  var func clear_bg(r: float, g: float, b: float);
  var func set_color(r: float, g: float, b: float);
  var func fill_rect(x: float, y: float, w: float, h: float);
  var func line_rect(x: float, y: float, w: float, h: float);
  var func fill_circle(x: float, y: float, radius: float);
  var func draw_text(text: String, x: float, y: float);
}

struct VisualizerState {
  var floor_ctx: expedition.FloorContext;
  var floor_map: dungeon.FloorMap;
  var cat: catalog.Catalog;
  var rng: rng_mod.Rng;
  var engine: combat.BattleEngine;
  var tick_accum: float;
  var feed_chars: float;
  var reload_count: int;
  var paused: bool;
}

impl VisualizerState {
  static func create(seed: int = 42, floor_num: int = 1): VisualizerState {
    var rng = rng_mod.Rng(seed);
    let cat = catalog.Catalog.create_default();
    var fctx = expedition.FloorContext.create(floor_num);
    let fmap = dungeon.FloorMap(floor_num, rng);
    let squad = units.create_default_squad();

    var enemies: [units.CombatUnit] = [];
    if let base_tpl ?= fctx.base_enemy {
      let e1 = items.EnemyTemplate.spawn_variant(
        base_tpl, "Raider Vanguard", 0, fctx.floor_arena
      );
      let e2 = items.EnemyTemplate.spawn_variant(
        base_tpl, "Raider Skirmisher", -6, fctx.floor_arena
      );
      enemies.push(units.create_enemy_unit(
        101, e1, types.Coord { x = 4, y = 1 }
      ));
      enemies.push(units.create_enemy_unit(
        102, e2, types.Coord { x = 5, y = 2 }
      ));
    }

    var engine = combat.BattleEngine.create(squad, enemies);
    return VisualizerState {
      floor_ctx = move fctx,
      floor_map = fmap,
      cat = cat,
      rng = rng,
      engine = move engine,
      tick_accum = 0.0,
      feed_chars = 0.0,
      reload_count = 0,
      paused = false,
    };
  }

  var func step_once(): bool {
    let ongoing = self.engine.step_tick(self.cat, self.rng);
    self.feed_chars = 0.0;
    return ongoing;
  }
}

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

func apply_balance_patch(var state: VisualizerState,
                         weapon_bonus: int, enemy_atk_delta: int) {
  if var bw ?= state.floor_ctx.base_weapon {
    items.apply_shrine_blessing(bw, weapon_bonus, types.Element.Fire);
  }
  if var be ?= state.floor_ctx.base_enemy {
    items.apply_shrine_curse(be, enemy_atk_delta, 0);
  }
  state.reload_count += 1;
}

func render_scene(state: VisualizerState, var surface: RenderSurface) {
  surface.clear_bg(0.08, 0.1, 0.14);

  // 1. Branching floor map panel (left).
  surface.set_color(0.9, 0.9, 0.95);
  surface.draw_text(
    f"Floor {state.floor_map.floor_number} (Reloads: {state.reload_count})",
    20.0, 18.0
  );
  for i in range(0, state.floor_map.room_count()) {
    if let room ?= state.floor_map.get_room(i) {
      let rx = 40.0 + (room.depth as float) * 38.0;
      let ry = 70.0 + ((room.id % 3) as float) * 44.0;
      if room.kind == types.RoomKind.Boss {
        surface.set_color(0.9, 0.25, 0.25);
      } else if room.kind == types.RoomKind.Shrine {
        surface.set_color(0.3, 0.85, 0.65);
      } else if room.kind == types.RoomKind.Treasure {
        surface.set_color(0.95, 0.8, 0.25);
      } else {
        surface.set_color(0.45, 0.65, 0.9);
      }
      surface.fill_circle(rx, ry, 10.0);
    }
  }

  // 2. 6x4 tactical combat grid (center).
  let grid_x = 240.0;
  let grid_y = 60.0;
  let cell = 76.0;
  for gy in range(0, state.engine.board.height()) {
    for gx in range(0, state.engine.board.width()) {
      let px = grid_x + (gx as float) * cell;
      let py = grid_y + (gy as float) * cell;
      surface.set_color(0.16, 0.2, 0.28);
      surface.fill_rect(px, py, cell - 4.0, cell - 4.0);
      surface.set_color(0.3, 0.36, 0.48);
      surface.line_rect(px, py, cell - 4.0, cell - 4.0);
    }
  }

  // 3. Heroes and enemies with HP + energy bars.
  for i in range(0, state.engine.heroes.size()) {
    if !state.engine.heroes[i].is_alive() {
      continue;
    }
    let hx = grid_x + (state.engine.heroes[i].pos.x as float) * cell + 36.0;
    let hy = grid_y + (state.engine.heroes[i].pos.y as float) * cell + 34.0;
    surface.set_color(0.25, 0.72, 0.95);
    surface.fill_circle(hx, hy, 18.0);

    let hp_ratio = (state.engine.heroes[i].get_hp() as float) /
                   (math.max(state.engine.heroes[i].stats.max_hp, 1) as float);
    let en_ratio = (state.engine.heroes[i].energy as float) /
                   (math.max(state.engine.heroes[i].stats.max_energy, 1)
                    as float);
    surface.set_color(0.2, 0.85, 0.35);
    surface.fill_rect(hx - 24.0, hy + 22.0, 48.0 * hp_ratio, 5.0);
    surface.set_color(0.95, 0.78, 0.2);
    surface.fill_rect(hx - 24.0, hy + 29.0, 48.0 * en_ratio, 4.0);
  }

  for i in range(0, state.engine.enemies.size()) {
    if !state.engine.enemies[i].is_alive() {
      continue;
    }
    let ex = grid_x + (state.engine.enemies[i].pos.x as float) * cell + 36.0;
    let ey = grid_y + (state.engine.enemies[i].pos.y as float) * cell + 34.0;
    surface.set_color(0.92, 0.32, 0.32);
    surface.fill_circle(ex, ey, 18.0);

    let hp_ratio = (state.engine.enemies[i].get_hp() as float) /
                   (math.max(state.engine.enemies[i].stats.max_hp, 1) as float);
    surface.set_color(0.95, 0.35, 0.25);
    surface.fill_rect(ex - 24.0, ey + 22.0, 48.0 * hp_ratio, 5.0);
  }

  // 4. UTF-8 typewriter combat feed (bottom).
  surface.set_color(0.95, 0.95, 0.98);
  var feed_line = "Dungeon Squad — Press SPACE to step, P to pause";
  if !state.engine.events.empty() {
    let last_idx = state.engine.events.size() - 1;
    let ev = state.engine.events[last_idx];
    let tag = combat.event_kind_name(ev.kind);
    feed_line = f"[T{ev.tick} {tag}] {ev.summary}";
  }
  let shown = typewriter_slice(feed_line, math.floor(state.feed_chars) as int);
  surface.draw_text(shown, 20.0, 390.0);
}
