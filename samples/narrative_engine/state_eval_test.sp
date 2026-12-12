/*
 * Unit tests for proto/clone CoW isolation in Arena, @arena_safe StateReader
 * trait dispatch, recursive boolean conditions, interpolation, and mutations.
 */

import std.testing;

import samples.narrative_engine.ast;
import samples.narrative_engine.eval;
import samples.narrative_engine.parser;
import samples.narrative_engine.state;

// Covers WorldState, StateLayer CoW shadowing, condition eval, and mutations.
struct StateEvalTest {}

impl testing.TestCase for StateEvalTest {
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

    let mood_err = eval.eval_local_mutation("mood", "\"guarded\"", scene_layer);
    self.expect_none(mood_err);
    let gold_err = eval.eval_local_mutation("gold", "gold - 3", scene_layer);
    self.expect_none(gold_err);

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
    let world_res, world_err = eval.eval_condition(cond, world);
    self.expect_none(world_err);
    self.expect_true(self.assert_not_none(world_res));

    // Evaluate against Arena-allocated proto StateLayer (via StateReader).
    var arena = Arena();
    var layer = state.StateLayer.from_world(world, arena);
    layer.set_local("has_key", ast.StoryValue.from_bool(true));
    let layer_res, layer_err = eval.eval_condition(cond, layer);
    self.expect_none(layer_err);
    self.expect_false(self.assert_not_none(layer_res));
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

  @test
  func test_eval_condition_operators_short_circuit_and_errors() {
    var world = state.WorldState();
    world.define_var("score", ast.StoryValue.from_int(10));
    world.define_var("flag", ast.StoryValue.from_bool(true));
    world.define_var("title", ast.StoryValue.from_str("warden"));

    let cases: [String] = [
      "score == 10",
      "score != 5",
      "score < 12",
      "score <= 10",
      "score > 5",
      "score >= 10",
      "flag == true",
      "flag != false",
      "title == \"warden\"",
      "title != \"guest\"",
    ];
    for cond_str in cases {
      let expr_opt, parse_err = parser.parse_condition(cond_str);
      self.expect_none(parse_err);
      let expr = self.assert_not_none(expr_opt);
      let result, eval_err = eval.eval_condition(expr, world);
      self.expect_none(eval_err);
      self.expect_true(self.assert_not_none(result));
    }

    // Short-circuit && skips undefined RHS when LHS is false;
    // short-circuit || skips undefined RHS when LHS is true.
    let and_opt, _ = parser.parse_condition("score < 0 && missing_var == 1");
    let and_res, and_err = eval.eval_condition(
      self.assert_not_none(and_opt), world
    );
    self.expect_none(and_err);
    self.expect_false(self.assert_not_none(and_res));

    let or_opt, _ = parser.parse_condition("score > 0 || missing_var == 1");
    let or_res, or_err = eval.eval_condition(
      self.assert_not_none(or_opt), world
    );
    self.expect_none(or_err);
    self.expect_true(self.assert_not_none(or_res));

    // Ordering comparisons on bool/String and type mismatches return errors.
    let bad_bool_opt, _ = parser.parse_condition("flag < true");
    let _, bad_bool_err = eval.eval_condition(
      self.assert_not_none(bad_bool_opt), world
    );
    self.expect_not_none(bad_bool_err);

    let bad_str_opt, _ = parser.parse_condition("title > \"a\"");
    let _, bad_str_err = eval.eval_condition(
      self.assert_not_none(bad_str_opt), world
    );
    self.expect_not_none(bad_str_err);

    let mismatch_opt, _ = parser.parse_condition("score == true");
    let _, mismatch_err = eval.eval_condition(
      self.assert_not_none(mismatch_opt), world
    );
    self.expect_not_none(mismatch_err);
  }

  @test
  func test_eval_arithmetic_world_visits_and_fallbacks() {
    var world = state.WorldState();
    world.define_var("count", ast.StoryValue.from_int(8));
    world.define_var("label", ast.StoryValue.from_str("hello"));

    self.expect_none(eval.eval_mutation("count", "count + 4", world));
    self.expect_eq(world.get_int_or("count", -1), 12);
    self.expect_none(eval.eval_mutation("count", "count * 2", world));
    self.expect_eq(world.get_int_or("count", -1), 24);
    self.expect_none(eval.eval_mutation("count", "count / 6", world));
    self.expect_eq(world.get_int_or("count", -1), 4);

    // Non-int arithmetic and unknown targets return error strings.
    self.expect_not_none(eval.eval_mutation("count", "label + 1", world));
    self.expect_not_none(eval.eval_mutation("unknown_var", "5", world));

    // Visit tracking, var_names order, and typed fallbacks.
    self.expect_eq(world.get_visit_count("intro"), 0);
    self.expect_eq(world.record_visit("intro"), 1);
    self.expect_eq(world.record_visit("intro"), 2);
    self.expect_eq(world.get_visit_count("intro"), 2);
    self.expect_eq(world.var_names().size(), 2);
    self.expect_true(world.has_var("count"));
    self.expect_false(world.has_var("missing"));
    self.expect_eq(world.get_int_or("label", 99), 99);
    self.expect_eq(world.get_bool_or("count", true), true);
    self.expect_eq(world.get_string_or("count", "fallback"), "fallback");

    // Unclosed brace leaves tail untouched during interpolation.
    self.expect_eq(eval.interpolate("Open {unclosed", world), "Open {unclosed");
  }
}
