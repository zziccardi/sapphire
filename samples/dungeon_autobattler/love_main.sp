/*
 * Thin Love2D host shell and @on_reload live balance hook for Dungeon Squad.
 *
 * Run with:
 *   pipenv run sapphire run samples/dungeon_autobattler/love_main.sp \
 *     -t love2d -o /tmp/dungeon_love/main.lua --dev
 */

import lib.love2d.enums;
import lib.love2d.love2d;

import samples.dungeon_autobattler.visualizer;

@extern
var love: love2d.LoveEngine;

var app_state: visualizer.VisualizerState?;

// Love2D RenderSurface adapter forwarding draw calls to love.graphics.
struct LoveSurface {}

impl visualizer.RenderSurface for LoveSurface {
  var func clear_bg(red: float, green: float, blue: float) {
    love.graphics.clear(r = red, g = green, b = blue);
  }

  var func set_color(red: float, green: float, blue: float) {
    love.graphics.setColor(red, green, blue);
  }

  var func fill_rect(pos_x: float, pos_y: float, width: float, height: float) {
    love.graphics.rectangle(
      enums.DrawMode.Fill, x = pos_x, y = pos_y, width = width, height = height
    );
  }

  var func line_rect(pos_x: float, pos_y: float, width: float, height: float) {
    love.graphics.rectangle(
      enums.DrawMode.Line, x = pos_x, y = pos_y, width = width, height = height
    );
  }

  var func fill_circle(pos_x: float, pos_y: float, radius: float) {
    love.graphics.circle(enums.DrawMode.Fill, pos_x, pos_y, radius = radius);
  }

  var func draw_text(text: String, pos_x: float, pos_y: float) {
    love.graphics.print(text, x = pos_x, y = pos_y);
  }
}

// Love2D startup hook initializing the window background and floor state.
@export("love.load")
func load() {
  love.graphics.setBackgroundColor(r = 0.08, g = 0.1, b = 0.14);
  app_state = visualizer.VisualizerState.create(seed = 42, floor_num = 1);
}

// Hot-reload hook patching live floor prototypes without resetting progress.
@on_reload
func on_hot_reload() {
  if var state ?= app_state {
    visualizer.apply_balance_patch(
      visualizer.RELOAD_WEAPON_BONUS, visualizer.RELOAD_ENEMY_ATK_DELTA, state
    );
  }
}

// Love2D frame update advancing typewriter text and timed combat ticks.
@export("love.update")
func update(delta_sec: float) {
  if var state ?= app_state {
    state.feed_chars += delta_sec * visualizer.TYPEWRITER_CPS;
    if !state.paused {
      state.tick_accum += delta_sec;
      if state.tick_accum >= visualizer.TICK_INTERVAL_SEC {
        state.tick_accum -= visualizer.TICK_INTERVAL_SEC;
        state.step_once();
      }
    }
  }
}

// Love2D render callback delegating scene drawing to the headless renderer.
@export("love.draw")
func draw() {
  var surface = LoveSurface {};
  if let state ?= app_state {
    visualizer.render_scene(state, surface);
  }
}

// Love2D keyboard handler: Space steps one tick, P pauses, R resets the floor.
@export("love.keypressed")
func keypressed(key: String) {
  if key == "r" {
    app_state = visualizer.VisualizerState.create(seed = 42, floor_num = 1);
    return;
  }
  if var state ?= app_state {
    if key == "space" {
      state.step_once();
    } else if key == "p" {
      state.paused = !state.paused;
    }
  }
}
