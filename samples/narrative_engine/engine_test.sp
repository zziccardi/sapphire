// Phase 3 tests: Coroutine<DialogueEvent> stepping, multi-ending playthroughs,
// multi-byte UTF-8 Typewriter slicing, and RAII TranscriptWriter flush.

import std.fs;
import std.testing;
import samples.narrative_engine.parser;
import samples.narrative_engine.engine;
import samples.narrative_engine.transcript;

struct RecordingSink {
  var scenes: [String] = [];
  var speakers: [String] = [];
  var lines: [String] = [];
  var ended_count: int = 0;
  var errors: [String] = [];
}

impl engine.DialogueSink for RecordingSink {
  var func on_scene_entered(scene_id: String, mood: String) {
    self.scenes.push(scene_id);
  }

  var func on_line(speaker: String, text: String) {
    self.speakers.push(speaker);
    self.lines.push(text);
  }

  var func on_choices(choices: [engine.ChoiceOption]) {}

  var func on_ended() {
    self.ended_count = self.ended_count + 1;
  }

  var func on_error(message: String) {
    self.errors.push(message);
  }
}

struct EngineTestSuite {}

impl testing.TestCase for EngineTestSuite {
  @test
  func test_coroutine_stepping_and_gated_choices() {
    let path = "samples/narrative_engine/stories/tavern.story";
    let graph_opt, diags = parser.parse_file(path);
    self.assert_eq(diags.size(), 0);
    let graph = self.assert_not_none(graph_opt);
    let shared = SharedRef(move graph);

    var runner = engine.NarrativeRunner(shared);
    let events = runner.execute_current_scene();
    var stream = engine.stream_scene_beats(events);

    var seen_kinds: [engine.EventKind] = [];
    while !stream.is_done() {
      if let ev ?= stream.step() {
        seen_kinds.push(ev.kind);
      }
    }

    // SceneEntered + 2 Say lines + ChoicePrompt (reputation < 2 skips CondSay).
    self.assert_eq(seen_kinds.size(), 4);
    self.expect_eq(seen_kinds[0], engine.EventKind.SceneEntered);
    self.expect_eq(seen_kinds[1], engine.EventKind.Line);
    self.expect_eq(seen_kinds[2], engine.EventKind.Line);
    self.expect_eq(seen_kinds[3], engine.EventKind.ChoicePrompt);
    self.expect_eq(runner.get_choices().size(), 4);
    self.expect_eq(runner.current_mood, "guarded");
  }

  @test
  func test_multi_ending_playthroughs() {
    let path = "samples/narrative_engine/stories/tavern.story";
    let graph_opt, _ = parser.parse_file(path);
    let graph = self.assert_not_none(graph_opt);
    let shared = SharedRef(move graph);

    // Path 1: Bribe innkeeper (choice 1) -> cellar_ending (choice 0).
    var r1 = engine.NarrativeRunner(shared);
    var s1 = RecordingSink {};
    let err1 = r1.play_scripted([1, 0], s1);
    self.expect_none(err1);
    self.expect_eq(s1.ended_count, 1);
    self.expect_eq(r1.current_scene, "cellar_ending");
    self.expect_eq(r1.world.get_int_or("gold", -1), 5);
    self.expect_true(r1.world.get_bool_or("has_key", false));

    // Path 2: Buy lantern (2) -> ask tower (0) -> lantern_ending (0).
    var r2 = engine.NarrativeRunner(shared);
    var s2 = RecordingSink {};
    let err2 = r2.play_scripted([2, 0, 0], s2);
    self.expect_none(err2);
    self.expect_eq(s2.ended_count, 1);
    self.expect_eq(r2.current_scene, "lantern_ending");
    self.expect_eq(r2.world.get_int_or("gold", -1), 6);
    self.expect_true(r2.world.get_bool_or("has_lantern", false));

    // Path 3: Leave quietly (choice 3) -> exit_tavern.
    var r3 = engine.NarrativeRunner(shared);
    var s3 = RecordingSink {};
    let err3 = r3.play_scripted([3], s3);
    self.expect_none(err3);
    self.expect_eq(s3.ended_count, 1);
    self.expect_eq(r3.current_scene, "exit_tavern");
  }

  @test
  func test_utf8_typewriter_multibyte_slicing() {
    var tw = engine.Typewriter("Café—日本語");
    self.expect_eq(tw.total_chars, 8);
    self.expect_false(tw.is_complete());

    self.expect_eq(tw.advance(4), "Café");
    self.expect_eq(tw.advance(1), "Café—");
    self.expect_eq(tw.advance(2), "Café—日本");
    self.expect_false(tw.is_complete());

    self.expect_eq(tw.advance(5), "Café—日本語");
    self.expect_true(tw.is_complete());
  }

  @test
  func test_raii_transcript_writer_flushes_on_scope_exit() {
    let out_path = "/tmp/sapphire_narrative_raii_test.txt";
    fs.remove_file(out_path);

    {
      let path = "samples/narrative_engine/stories/tavern.story";
      let graph_opt, _ = parser.parse_file(path);
      let graph = self.assert_not_none(graph_opt);
      let shared = SharedRef(move graph);

      var runner = engine.NarrativeRunner(shared);
      var writer = transcript.TranscriptWriter(out_path);
      let err = runner.play_scripted([3], writer);
      self.expect_none(err);
      self.expect_true(writer.line_count() > 0);
      // Exiting this block triggers __del__() -> fs.write_file.
    }

    self.assert_true(fs.exists(out_path));
    let content = self.assert_not_none(fs.read_file(out_path));
    self.expect_true(content.contains("=== tavern_entry (mood: guarded) ==="));
    self.expect_true(content.contains("=== exit_tavern (mood: quiet) ==="));
    self.expect_true(content.contains("--- END ---"));
    fs.remove_file(out_path);
  }
}
