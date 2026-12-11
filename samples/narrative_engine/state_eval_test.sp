// Phase 2 tests: proto/clone CoW isolation in Arena, @arena_safe StateReader
// trait dispatch, recursive boolean conditions, interpolation, and mutations.

import std.testing;
import samples.narrative_engine.ast;
import samples.narrative_engine.parser;
import samples.narrative_engine.state;
import samples.narrative_engine.eval;

struct StateEvalTestSuite {}

impl testing.TestCase for StateEvalTestSuite {
  @test
  func test_proto_clone_cow_isolation_in_arena() {
    var world = state.WorldState();
    world.define_var("gold", ast.StoryValue.from_int(10));
    world.define_var("mood", ast.StoryValue.from_str("calm"));

    var arena = Arena();
    let base_layer = state.StateLayer.from_world(world, arena);

    // Clone without touching `vars` in the clone block so `eval_local_mutation`
    // triggers genuine Copy-on-Write isolation on the cloned scene layer.
    var scene_layer = clone base_layer {
      self.scope_name = "tavern_entry";
    };

    let err = eval.eval_local_mutation("mood", "\"guarded\"", scene_layer);
    self.expect_none(err);
    let err2 = eval.eval_local_mutation("gold", "gold - 3", scene_layer);
    self.expect_none(err2);

    // Cloned scene layer reflects local overrides.
    self.expect_eq(scene_layer.scope_name, "tavern_entry");
    self.expect_eq(scene_layer.mood, "guarded");
    self.expect_eq(scene_layer.get_string_or("mood", ""), "guarded");
    self.expect_eq(scene_layer.get_int_or("gold", 0), 7);

    // Parent prototype layer remains completely untouched.
    self.expect_eq(base_layer.scope_name, "world");
    self.expect_eq(base_layer.mood, "calm");
    self.expect_eq(base_layer.get_string_or("mood", ""), "calm");
    self.expect_eq(base_layer.get_int_or("gold", 0), 10);
  }

  @test
  func test_arena_safe_trait_dispatch_and_conditions() {
    var world = state.WorldState();
    world.define_var("gold", ast.StoryValue.from_int(6));
    world.define_var("has_key", ast.StoryValue.from_bool(false));
    world.define_var("reputation", ast.StoryValue.from_int(3));

    let cond_opt, parse_err = parser.parse_condition(
      "(gold >= 5 && !has_key) || reputation >= 10"
    );
    self.expect_none(parse_err);
    let cond = self.assert_not_none(cond_opt);

    // Evaluate against stack-allocated WorldState (via StateReader).
    let res_world, err_w = eval.eval_condition(cond, world);
    self.expect_none(err_w);
    self.expect_true(self.assert_not_none(res_world));

    // Evaluate against Arena-allocated proto StateLayer (via StateReader).
    var arena = Arena();
    var layer = state.StateLayer.from_world(world, arena);
    layer.set_local("has_key", ast.StoryValue.from_bool(true));
    let res_layer, err_l = eval.eval_condition(cond, layer);
    self.expect_none(err_l);
    self.expect_false(self.assert_not_none(res_layer));
  }

  @test
  func test_interpolation_and_world_mutations() {
    var world = state.WorldState();
    world.define_var("name", ast.StoryValue.from_str("Rowan"));
    world.define_var("gold", ast.StoryValue.from_int(10));
    world.define_var("has_key", ast.StoryValue.from_bool(false));

    let msg = eval.interpolate(
      "Welcome, {name}! You carry {gold} gold ({unknown}).",
      world
    );
    self.expect_eq(msg, "Welcome, Rowan! You carry 10 gold ({unknown}).");

    self.expect_none(eval.eval_mutation("gold", "gold - 5", world));
    self.expect_eq(world.get_int_or("gold", -1), 5);
    self.expect_none(eval.eval_mutation("has_key", "true", world));
    self.expect_true(world.get_bool_or("has_key", false));

    // Type mismatch returns an error string rather than panicking.
    let mismatch = eval.eval_mutation("gold", "\"not_an_int\"", world);
    self.expect_not_none(mismatch);

    // Division by zero is caught safely via std.math.safe_div.
    let div_zero = eval.eval_mutation("gold", "gold / 0", world);
    self.expect_not_none(div_zero);
  }
}
