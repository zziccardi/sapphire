/*
 * Phase 6 headless unit tests: mock RenderSurface draw call verification,
 * UTF-8 typewriter slicing, and @on_reload live proto balance patching.
 */

import std.testing as testing;
import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.visualizer as vis;

struct MockSurface {
  var clear_calls: int = 0;
  var color_calls: int = 0;
  var fill_rect_calls: int = 0;
  var line_rect_calls: int = 0;
  var circle_calls: int = 0;
  var texts: [String] = [];
}

impl vis.RenderSurface for MockSurface {
  var func clear_bg(r: float, g: float, b: float) {
    self.clear_calls += 1;
  }

  var func set_color(r: float, g: float, b: float) {
    self.color_calls += 1;
  }

  var func fill_rect(x: float, y: float, w: float, h: float) {
    self.fill_rect_calls += 1;
  }

  var func line_rect(x: float, y: float, w: float, h: float) {
    self.line_rect_calls += 1;
  }

  var func fill_circle(x: float, y: float, radius: float) {
    self.circle_calls += 1;
  }

  var func draw_text(text: String, x: float, y: float) {
    self.texts.push(text);
  }
}

struct LoveRenderTestSuite {}

impl testing.TestCase for LoveRenderTestSuite {
  @test
  func test_utf8_typewriter_slicing() {
    let msg = "Hero — Strike ★!";
    self.expect_eq(vis.typewriter_slice(msg, 0), "");
    self.expect_eq(vis.typewriter_slice(msg, 6), "Hero —");
    self.expect_eq(vis.typewriter_slice(msg, 15), "Hero — Strike ★");
    self.expect_eq(vis.typewriter_slice(msg, 99), msg);
  }

  @test
  func test_headless_render_scene_draw_calls() {
    var st = vis.VisualizerState.create(seed = 42, floor_num = 1);
    st.step_once();
    st.feed_chars = 120.0;

    var mock = MockSurface {};
    vis.render_scene(st, mock);

    // 1 clear + 24 grid cells (line + fill) + HP/energy bars + circles.
    self.expect_eq(mock.clear_calls, 1);
    self.expect_eq(mock.line_rect_calls, 24);
    self.expect_true(mock.fill_rect_calls >= 24);
    self.expect_true(mock.circle_calls >= st.floor_map.room_count() + 1);
    self.assert_eq(mock.texts.size(), 2);
    self.expect_true(mock.texts[0].contains("Floor 1"));
    self.expect_true(mock.texts[1].contains("[T1 "));
  }

  @test
  func test_on_reload_balance_patch_preserves_state() {
    var st = vis.VisualizerState.create(seed = 42, floor_num = 1);
    st.step_once();
    let tick_before = st.engine.tick;
    let floor_before = st.floor_map.floor_number;

    var atk_before = 0;
    if let bw ?= st.floor_ctx.base_weapon {
      atk_before = bw.atk_bonus;
    }
    var enemy_atk_before = 0;
    if let be ?= st.floor_ctx.base_enemy {
      enemy_atk_before = be.atk;
    }

    // Apply live @on_reload patch mid-run.
    vis.apply_balance_patch(
      st, vis.RELOAD_WEAPON_BONUS, vis.RELOAD_ENEMY_ATK_DELTA
    );

    self.expect_eq(st.reload_count, 1);
    self.expect_eq(st.engine.tick, tick_before);
    self.expect_eq(st.floor_map.floor_number, floor_before);

    let bw_after = self.assert_not_none(st.floor_ctx.base_weapon);
    self.expect_eq(bw_after.atk_bonus, atk_before + vis.RELOAD_WEAPON_BONUS);
    self.expect_eq(bw_after.element, types.Element.Fire);

    let be_after = self.assert_not_none(st.floor_ctx.base_enemy);
    self.expect_eq(be_after.atk, enemy_atk_before + vis.RELOAD_ENEMY_ATK_DELTA);
  }
}
