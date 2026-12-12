/*
 * Headless unit tests for mock RenderSurface draw calls, UTF-8 typewriter
 * slicing, and @on_reload live prototype balance patching.
 */

import std.testing;

import samples.dungeon_autobattler.types;
import samples.dungeon_autobattler.visualizer;

// Headless RenderSurface spy counting draw calls and captured text lines.
struct MockSurface {
  var clear_calls: int = 0;
  var color_calls: int = 0;
  var fill_rect_calls: int = 0;
  var line_rect_calls: int = 0;
  var circle_calls: int = 0;
  var texts: [String] = [];
}

impl visualizer.RenderSurface for MockSurface {
  var func clear_bg(red: float, green: float, blue: float) {
    self.clear_calls += 1;
  }

  var func set_color(red: float, green: float, blue: float) {
    self.color_calls += 1;
  }

  var func fill_rect(pos_x: float, pos_y: float, width: float, height: float) {
    self.fill_rect_calls += 1;
  }

  var func line_rect(pos_x: float, pos_y: float, width: float, height: float) {
    self.line_rect_calls += 1;
  }

  var func fill_circle(pos_x: float, pos_y: float, radius: float) {
    self.circle_calls += 1;
  }

  var func draw_text(text: String, pos_x: float, pos_y: float) {
    self.texts.push(text);
  }
}

// Covers UTF-8 typewriter slicing, scene rendering, and live balance patching.
struct LoveRenderTest {}

impl testing.TestCase for LoveRenderTest {
  @test
  func test_utf8_typewriter_slicing() {
    let msg = "Hero — Strike ★!";
    self.expect_eq(visualizer.typewriter_slice(msg, -3), "");
    self.expect_eq(visualizer.typewriter_slice(msg, 0), "");
    self.expect_eq(visualizer.typewriter_slice(msg, 6), "Hero —");
    self.expect_eq(visualizer.typewriter_slice(msg, 15), "Hero — Strike ★");
    self.expect_eq(visualizer.typewriter_slice(msg, 99), msg);
  }

  @test
  func test_render_scene_initial_banner_and_post_battle_unit_filtering() {
    var state = visualizer.VisualizerState.create(seed = 42, floor_num = 1);
    state.feed_chars = 200.0;

    var initial_mock = MockSurface {};
    visualizer.render_scene(state, initial_mock);
    self.assert_eq(initial_mock.texts.size(), 2);
    self.expect_true(initial_mock.texts[1].contains("Press SPACE"));

    // After finishing combat, defeated enemies are omitted from circle draws.
    let initial_circles = initial_mock.circle_calls;
    state.engine.run_to_completion(state.cat, state.rng);
    var end_mock = MockSurface {};
    visualizer.render_scene(state, end_mock);
    self.expect_true(end_mock.circle_calls < initial_circles);
  }

  @test
  func test_headless_render_scene_draw_calls() {
    var state = visualizer.VisualizerState.create(seed = 42, floor_num = 1);
    state.step_once();
    state.feed_chars = 120.0;

    var mock = MockSurface {};
    visualizer.render_scene(state, mock);

    // 1 clear + 24 grid cells (line + fill) + HP/energy bars + circles.
    self.expect_eq(mock.clear_calls, 1);
    self.expect_eq(mock.line_rect_calls, 24);
    self.expect_true(mock.fill_rect_calls >= 24);
    self.expect_true(mock.circle_calls >= state.floor_map.room_count() + 1);
    self.assert_eq(mock.texts.size(), 2);
    self.expect_true(mock.texts[0].contains("Floor 1"));
    self.expect_true(mock.texts[1].contains("[T1 "));
  }

  @test
  func test_on_reload_balance_patch_preserves_state() {
    var state = visualizer.VisualizerState.create(seed = 42, floor_num = 1);
    state.step_once();
    let tick_before = state.engine.tick;
    let floor_before = state.floor_map.floor_number;

    var atk_before = 0;
    if let base_weapon ?= state.floor_ctx.base_weapon {
      atk_before = base_weapon.atk_bonus;
    }
    var enemy_atk_before = 0;
    if let base_enemy ?= state.floor_ctx.base_enemy {
      enemy_atk_before = base_enemy.atk;
    }

    // Apply live @on_reload patch mid-run.
    visualizer.apply_balance_patch(
      visualizer.RELOAD_WEAPON_BONUS, visualizer.RELOAD_ENEMY_ATK_DELTA, state
    );

    self.expect_eq(state.reload_count, 1);
    self.expect_eq(state.engine.tick, tick_before);
    self.expect_eq(state.floor_map.floor_number, floor_before);

    let weapon_after = self.assert_not_none(state.floor_ctx.base_weapon);
    self.expect_eq(
      weapon_after.atk_bonus, atk_before + visualizer.RELOAD_WEAPON_BONUS
    );
    self.expect_eq(weapon_after.element, types.Element.Fire);

    let enemy_after = self.assert_not_none(state.floor_ctx.base_enemy);
    self.expect_eq(
      enemy_after.atk, enemy_atk_before + visualizer.RELOAD_ENEMY_ATK_DELTA
    );
  }
}
