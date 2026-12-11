// Phase 1 tests: .story parsing, soft wrapping, hard breaks, static
// validation, and WeakRef<StoryGraph> cache semantics.

import std.testing;
import samples.narrative_engine.ast;
import samples.narrative_engine.parser;
import samples.narrative_engine.validator;

struct ParserValidatorTestSuite {}

impl testing.TestCase for ParserValidatorTestSuite {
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
    let graph_opt, p_diags = parser.parse_source(src);
    self.assert_eq(p_diags.size(), 0);
    let graph = self.assert_not_none(graph_opt);

    let shared = SharedRef(move graph);
    let v_diags = validator.validate(shared);
    self.assert_eq(v_diags.size(), 3);
    self.expect_true(validator.has_errors(v_diags));
    self.expect_true(v_diags[0].message.contains("mystery"));
    self.expect_true(v_diags[1].message.contains("missing_scene"));
    self.expect_eq(v_diags[2].severity, ast.DiagnosticSeverity.Warning);
    self.expect_true(v_diags[2].message.contains("orphan"));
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
  }
}
