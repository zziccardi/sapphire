/*
 * Thin Love2D host shell and @on_reload live balance hook for Dungeon Squad.
 *
 * Run with:
 *   pipenv run sapphire run samples/dungeon_autobattler/love_main.sp \
 *     -t love2d -o /tmp/dungeon_love/main.lua --dev
 */

import lib.love2d.enums as enums;
import lib.love2d.graphics as graphics;
import lib.love2d.love2d as love2d;
import samples.dungeon_autobattler.visualizer as vis;

@extern
var love: love2d.LoveEngine;

struct LoveSurface {}

impl vis.RenderSurface for LoveSurface {
  var func clear_bg(r: float, g: float, b: float) {
    love.graphics.clear(r = r, g = g, b = b);
  }

  var func set_color(r: float, g: float, b: float) {
    love.graphics.setColor(r, g, b);
  }

  var func fill_rect(x: float, y: float, w: float, h: float) {
    love.graphics.rectangle(
      enums.DrawMode.Fill, x = x, y = y, width = w, height = h
    );
  }

  var func line_rect(x: float, y: float, w: float, h: float) {
    love.graphics.rectangle(
      enums.DrawMode.Line, x = x, y = y, width = w, height = h
    );
  }

  var func fill_circle(x: float, y: float, radius: float) {
    love.graphics.circle(enums.DrawMode.Fill, x, y, radius = radius);
  }

  var func draw_text(text: String, x: float, y: float) {
    love.graphics.print(text, x = x, y = y);
  }
}

var app_state: vis.VisualizerState? = none;

@export("love.load")
func load() {
  love.graphics.setBackgroundColor(r = 0.08, g = 0.1, b = 0.14);
  app_state = vis.VisualizerState.create(seed = 42, floor_num = 1);
}

@on_reload
func on_hot_reload() {
  if var st ?= app_state {
    vis.apply_balance_patch(
      st, vis.RELOAD_WEAPON_BONUS, vis.RELOAD_ENEMY_ATK_DELTA
    );
  }
}

@export("love.update")
func update(dt: float) {
  if var st ?= app_state {
    st.feed_chars += dt * vis.TYPEWRITER_CPS;
    if !st.paused {
      st.tick_accum += dt;
      if st.tick_accum >= vis.TICK_INTERVAL_SEC {
        st.tick_accum -= vis.TICK_INTERVAL_SEC;
        st.step_once();
      }
    }
  }
}

@export("love.draw")
func draw() {
  var surface = LoveSurface {};
  if let st ?= app_state {
    vis.render_scene(st, surface);
  }
}

@export("love.keypressed")
func keypressed(key: String) {
  if key == "r" {
    app_state = vis.VisualizerState.create(seed = 42, floor_num = 1);
    return;
  }
  if var st ?= app_state {
    if key == "space" {
      st.step_once();
    } else if key == "p" {
      st.paused = !st.paused;
    }
  }
}
