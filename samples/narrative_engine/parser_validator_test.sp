/*
 * Unit tests for .story parsing, soft wrapping, hard breaks, static
 * validation, and WeakRef<StoryGraph> cache semantics.
 */

import std.testing;

import samples.narrative_engine.ast;
import samples.narrative_engine.parser;
import samples.narrative_engine.validator;

// Covers parser directives, condition precedence, and static graph validation.
struct ParserValidatorTest {}

impl testing.TestCase for ParserValidatorTest {
  @test
  func test_parse_and_validate_tavern_story() {
    let path = "samples/narrative_engine/stories/tavern.story";
    let graph_opt, parse_diags = parser.parse_file(path);
    self.assert_eq(parse_diags.size(), 0);
    let graph = self.assert_not_none(graph_opt);

    self.expect_eq(graph.entry_scene, "tavern_entry");
    self.expect_eq(graph.scene_count(), 7);
    self.expect_true(graph.has_init_var("gold"));
    self.expect_true(graph.has_init_var("traveler_name"));

    let shared = SharedRef(move graph);
    let val_diags = validator.validate(shared);
    self.expect_eq(val_diags.size(), 0);
    self.expect_false(validator.has_errors(val_diags));
  }

  @test
  func test_soft_wrap_hard_break_and_literal_colon() {
    let src =
        "=== intro ===\n" +
        "Narrator: Line one wraps\n" +
        "onto line two and\n" +
        "  keeps time: 12:00 intact.\n" +
        "\n" +
        "Guide: First stanza\\\n" +
        "Second stanza.\n" +
        "-> END\n";
    let graph_opt, diags = parser.parse_source(src);
    self.assert_eq(diags.size(), 0);
    let graph = self.assert_not_none(graph_opt);
    guard let scene ?= graph.scenes.get("intro") else {
      self.fail("Expected intro scene");
      return;
    }
    self.assert_eq(scene.steps.size(), 3);
    self.expect_eq(
      scene.steps[0].text,
      "Line one wraps onto line two and keeps time: 12:00 intact."
    );
    self.expect_eq(scene.steps[1].text, "First stanza\nSecond stanza.");
  }

  @test
  func test_malformed_script_diagnostics() {
    let bad =
        "Narrator: Orphan dialogue\n" +
        "=== start ===\n" +
        "=== start ===\n" +
        "@init bad_int = ???\n";
    let graph_opt, diags = parser.parse_source(bad);
    self.expect_none(graph_opt);
    self.assert_eq(diags.size(), 3);
    self.expect_eq(diags[0].line, 1);
    self.expect_eq(diags[1].line, 3);
    self.expect_eq(diags[2].line, 4);
  }

  @test
  func test_dangling_jump_unreachable_and_undeclared_var() {
    let src =
        "@init gold = 5\n" +
        "=== start ===\n" +
        "? [mystery >= 1] -> Narrator: Hidden.\n" +
        "* \"Go nowhere\" -> missing_scene\n" +
        "=== orphan ===\n" +
        "Narrator: Nobody visits here.\n" +
        "-> END\n";
    let graph_opt, parse_diags = parser.parse_source(src);
    self.assert_eq(parse_diags.size(), 0);
    let graph = self.assert_not_none(graph_opt);

    let shared = SharedRef(move graph);
    let val_diags = validator.validate(shared);
    self.assert_eq(val_diags.size(), 3);
    self.expect_true(validator.has_errors(val_diags));
    self.expect_true(val_diags[0].message.contains("mystery"));
    self.expect_true(val_diags[1].message.contains("missing_scene"));
    self.expect_eq(val_diags[2].severity, ast.DiagnosticSeverity.Warning);
    self.expect_true(val_diags[2].message.contains("orphan"));
  }

  @test
  func test_weakref_validation_cache_lifecycle() {
    var cache = validator.ValidationCache();
    self.expect_false(cache.is_graph_alive());

    {
      let src = "=== only ===\nNarrator: Hello.\n-> END\n";
      let graph_opt, _ = parser.parse_source(src);
      let graph = self.assert_not_none(graph_opt);
      let shared = SharedRef(move graph);

      let first = cache.validate_cached(shared);
      self.expect_eq(first.size(), 0);
      self.expect_eq(cache.runs, 1);
      self.expect_true(cache.is_graph_alive());

      // Second call hits cache while SharedRef is alive.
      let second = cache.validate_cached(shared);
      self.expect_eq(second.size(), 0);
      self.expect_eq(cache.runs, 1);
    }

    // After SharedRef leaves scope, WeakRef upgrade returns none.
    self.expect_false(cache.is_graph_alive());

    // Validating a new graph invalidates the cache and increments runs.
    let next_src =
        "=== start ===\n" +
        "Narrator: Next.\n" +
        "-> finish\n" +
        "=== finish ===\n" +
        "Narrator: Done.\n" +
        "-> END\n";
    let next_opt, next_diags = parser.parse_source_shared(next_src);
    self.assert_eq(next_diags.size(), 0);
    let next_shared = self.assert_not_none(next_opt);
    let third = cache.validate_cached(next_shared);
    self.expect_eq(third.size(), 0);
    self.expect_eq(cache.runs, 2);
  }

  @test
  func test_condition_operators_precedence_and_errors() {
    let expr_opt, err = parser.parse_condition(
      "(gold != 0 && level < 5) || !is_locked"
    );
    self.expect_none(err);
    let expr = self.assert_not_none(expr_opt);
    self.expect_eq(expr.kind, ast.CondKind.Or);
    var collected: [String] = [];
    expr.collect_vars(collected);
    self.expect_eq(collected.size(), 3);

    // Quoted string containing operators does not split prematurely.
    let str_opt, str_err = parser.parse_condition("mood == \"a && b\"");
    self.expect_none(str_err);
    let str_expr = self.assert_not_none(str_opt);
    self.expect_eq(str_expr.kind, ast.CondKind.Leaf);
    self.expect_eq(str_expr.rhs.str_val, "a && b");

    // Malformed conditions report descriptive errors.
    let empty_opt, empty_err = parser.parse_condition("   ");
    self.expect_none(empty_opt);
    self.expect_not_none(empty_err);

    let bad_var_opt, bad_var_err = parser.parse_condition("1+2 == 3");
    self.expect_none(bad_var_opt);
    self.expect_not_none(bad_var_err);

    let bad_lit_opt, bad_lit_err = parser.parse_condition("gold == ???");
    self.expect_none(bad_lit_opt);
    self.expect_not_none(bad_lit_err);
  }

  @test
  func test_directive_errors_crlf_and_missing_file() {
    // CRLF line endings and comments breaking dialogue beats parse cleanly.
    let crlf_src =
        "=== intro ===\r\n" +
        "Narrator: Line one\r\n" +
        "# comment breaks beat\r\n" +
        "Guide: Line two\r\n" +
        "-> END\r\n";
    let ok_opt, ok_diags = parser.parse_source(crlf_src);
    self.assert_eq(ok_diags.size(), 0);
    let ok_graph = self.assert_not_none(ok_opt);
    guard let intro ?= ok_graph.scenes.get("intro") else {
      self.fail("Expected intro scene");
      return;
    }
    self.expect_eq(intro.steps.size(), 3);

    // Exercise parser error paths for each directive outside/inside scenes.
    let bad_src =
        "@local count = 1\n" +
        "@set score = 2\n" +
        "-> nowhere\n" +
        "? [flag] -> Narrator: Oops\n" +
        "* \"Bad\" -> nowhere\n" +
        "=== broken\n" +
        "=== bad!id ===\n" +
        "=== valid ===\n" +
        "@local bad_assign\n" +
        "@set bad_assign\n" +
        "-> bad!target\n" +
        "? missing_bracket -> Narrator: Hi\n" +
        "* unquoted -> valid\n" +
        "* \"unterminated\n" +
        "* \"bad cond\" [flag -> valid\n" +
        "* \"no arrow\" valid\n" +
        "unrecognized stray text\n";
    let bad_opt, bad_diags = parser.parse_source(bad_src);
    self.expect_none(bad_opt);
    self.expect_true(bad_diags.size() >= 14);

    let missing_opt, missing_diags = parser.parse_file(
      "/tmp/nonexistent_story_file_xyz.story"
    );
    self.expect_none(missing_opt);
    self.assert_eq(missing_diags.size(), 1);
    self.expect_true(missing_diags[0].format().contains("[ERROR]"));
  }

  @test
  func test_validator_empty_story_set_interpolation_and_locals() {
    // Empty story has no entry scene.
    let empty_graph = SharedRef(ast.StoryGraph());
    let empty_diags = validator.validate(empty_graph);
    self.assert_eq(empty_diags.size(), 1);
    self.expect_true(validator.has_errors(empty_diags));

    // Undeclared @set, dangling jump, undeclared interpolation, choice cond,
    // while @local declared in the same scene is accepted without error.
    let src =
        "@init gold = 10\n" +
        "=== start ===\n" +
        "@local local_tag = \"ok\"\n" +
        "Narrator: Local {local_tag} and missing {ghost}.\n" +
        "@set phantom = 1\n" +
        "* \"Choice\" [missing_flag] -> start\n" +
        "-> dead_target\n";
    let shared_opt, parse_diags = parser.parse_source_shared(src);
    self.assert_eq(parse_diags.size(), 0);
    let shared = self.assert_not_none(shared_opt);
    let val_diags = validator.validate(shared);
    self.assert_eq(val_diags.size(), 4);
    self.expect_true(val_diags[0].message.contains("ghost"));
    self.expect_true(val_diags[1].message.contains("phantom"));
    self.expect_true(val_diags[2].message.contains("dead_target"));
    self.expect_true(val_diags[3].message.contains("missing_flag"));
  }
}
