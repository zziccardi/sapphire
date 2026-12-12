/*
 * Unit and integration tests for Coroutine<DialogueEvent> stepping, multi-
 * ending playthroughs, UTF-8 Typewriter, RAII TranscriptWriter, and CLI flags.
 */

import std.fs;
import std.testing;

import samples.narrative_engine.cli;
import samples.narrative_engine.engine;
import samples.narrative_engine.parser;
import samples.narrative_engine.transcript;

// In-memory DialogueSink spy capturing visits, lines, endings, and errors.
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
    self.ended_count += 1;
  }

  var func on_error(message: String) {
    self.errors.push(message);
  }
}

// Covers NarrativeRunner playback, error handling, Typewriter, and CLI helpers.
struct EngineTest {}

impl testing.TestCase for EngineTest {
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
      if let event ?= stream.step() {
        seen_kinds.push(event.kind);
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
    var cellar_runner = engine.NarrativeRunner(shared);
    var cellar_sink = RecordingSink {};
    let cellar_err = cellar_runner.play_scripted([1, 0], cellar_sink);
    self.expect_none(cellar_err);
    self.expect_eq(cellar_sink.ended_count, 1);
    self.expect_eq(cellar_runner.current_scene, "cellar_ending");
    self.expect_eq(cellar_runner.world.get_int_or("gold", -1), 5);
    self.expect_true(cellar_runner.world.get_bool_or("has_key", false));

    // Path 2: Buy lantern (2) -> ask tower (0) -> lantern_ending (0).
    var lantern_runner = engine.NarrativeRunner(shared);
    var lantern_sink = RecordingSink {};
    let lantern_err = lantern_runner.play_scripted([2, 0, 0], lantern_sink);
    self.expect_none(lantern_err);
    self.expect_eq(lantern_sink.ended_count, 1);
    self.expect_eq(lantern_runner.current_scene, "lantern_ending");
    self.expect_eq(lantern_runner.world.get_int_or("gold", -1), 6);
    self.expect_true(lantern_runner.world.get_bool_or("has_lantern", false));

    // Path 3: Leave quietly (choice 3) -> exit_tavern.
    var exit_runner = engine.NarrativeRunner(shared);
    var exit_sink = RecordingSink {};
    let exit_err = exit_runner.play_scripted([3], exit_sink);
    self.expect_none(exit_err);
    self.expect_eq(exit_sink.ended_count, 1);
    self.expect_eq(exit_runner.current_scene, "exit_tavern");
  }

  @test
  func test_utf8_typewriter_multibyte_slicing() {
    var typewriter = engine.Typewriter("Café—日本語");
    self.expect_eq(typewriter.total_chars, 8);
    self.expect_false(typewriter.is_complete());

    self.expect_eq(typewriter.advance(4), "Café");
    self.expect_eq(typewriter.advance(1), "Café—");
    self.expect_eq(typewriter.advance(2), "Café—日本");
    self.expect_false(typewriter.is_complete());

    self.expect_eq(typewriter.advance(5), "Café—日本語");
    self.expect_true(typewriter.is_complete());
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
      var writer = transcript.TranscriptWriter.create(out_path);
      let err = runner.play_scripted([3], writer.sink);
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

  @test
  func test_runtime_error_paths_cycles_and_choice_bounds() {
    // 1. Jump cycle exceeding 64 hops returns a clean runtime error.
    let cycle_src =
        "=== ping ===\n" +
        "-> pong\n" +
        "=== pong ===\n" +
        "-> ping\n";
    let cycle_opt, _ = parser.parse_source_shared(cycle_src);
    var cycle_runner = engine.NarrativeRunner(self.assert_not_none(cycle_opt));
    var cycle_sink = RecordingSink {};
    let cycle_err = cycle_runner.play_scripted([], cycle_sink);
    self.expect_not_none(cycle_err);
    self.expect_true(cycle_runner.is_finished());
    self.expect_eq(cycle_sink.errors.size(), 1);

    // 2. Out-of-range choice index and running out of scripted choices.
    let choice_src =
        "=== hub ===\n" +
        "Narrator: Pick.\n" +
        "* \"Finish\" -> END\n";
    let choice_opt, _ = parser.parse_source_shared(choice_src);
    let choice_shared = self.assert_not_none(choice_opt);

    var oob_runner = engine.NarrativeRunner(choice_shared);
    var oob_sink = RecordingSink {};
    let oob_err = oob_runner.play_scripted([5], oob_sink);
    self.expect_not_none(oob_err);

    var short_runner = engine.NarrativeRunner(choice_shared);
    var short_sink = RecordingSink {};
    let short_err = short_runner.play_scripted([], short_sink);
    self.expect_not_none(short_err);

    // 3. Direct choice targeting END finishes cleanly, and selecting after
    //    finish returns an error.
    var direct_runner = engine.NarrativeRunner(choice_shared);
    var direct_sink = RecordingSink {};
    self.expect_none(direct_runner.play_scripted([0], direct_sink));
    self.expect_true(direct_runner.is_finished());
    self.expect_not_none(direct_runner.select_choice(0));

    // 4. Scene with no jumps and no choices implicitly emits Ended.
    let implicit_src = "=== solo ===\nNarrator: Quiet.\n";
    let implicit_opt, _ = parser.parse_source_shared(implicit_src);
    var implicit_runner = engine.NarrativeRunner(
      self.assert_not_none(implicit_opt)
    );
    var implicit_sink = RecordingSink {};
    self.expect_none(implicit_runner.play_scripted([], implicit_sink));
    self.expect_eq(implicit_sink.ended_count, 1);
  }

  @test
  func test_typewriter_reveal_and_transcript_helpers() {
    var typewriter = engine.Typewriter("Hello");
    self.expect_eq(typewriter.advance(0), "");
    self.expect_eq(typewriter.advance(-2), "");
    self.expect_eq(typewriter.reveal_all(), "Hello");
    self.expect_true(typewriter.is_complete());

    // Empty path disables file write on __del__().
    var recorder = transcript.TranscriptWriter.create("");
    self.expect_eq(recorder.format(), "");
    recorder.record_choice(0, "Inspect");
    recorder.sink.on_error("boom");
    self.expect_eq(recorder.line_count(), 2);
    self.expect_true(recorder.format().contains("> [0] Inspect"));
    self.expect_true(recorder.format().contains("[ERROR] boom"));
  }

  @test
  func test_cli_arg_parsing_and_path_verification() {
    let parsed_opt, err = cli.parse_cli_args([
      "cli.sp",
      "--story", "custom.story",
      "--choices", "2, 0, 1",
      "--verify",
      "--timing",
      "--transcript", "/tmp/out.txt",
    ]);
    self.expect_none(err);
    let opts = self.assert_not_none(parsed_opt);
    self.expect_eq(opts.story_path, "custom.story");
    self.assert_eq(opts.choices.size(), 3);
    self.expect_eq(opts.choices[0], 2);
    self.expect_eq(opts.choices[2], 1);
    self.expect_true(opts.verify_mode);
    self.expect_true(opts.show_timing);
    self.expect_eq(opts.transcript_path, "/tmp/out.txt");

    // Error cases for CLI parser.
    let _, bad_flag_err = cli.parse_cli_args(["cli.sp", "--unknown"]);
    self.expect_not_none(bad_flag_err);
    let _, missing_story_err = cli.parse_cli_args(["cli.sp", "--story"]);
    self.expect_not_none(missing_story_err);
    let _, bad_csv_err = cli.parse_cli_args(["cli.sp", "--choices", "1,abc"]);
    self.expect_not_none(bad_csv_err);

    // Path verifier confirms all tavern endings are reachable without error.
    let path = "samples/narrative_engine/stories/tavern.story";
    let shared_opt, diags = parser.parse_file_shared(path);
    self.assert_eq(diags.size(), 0);
    self.expect_true(cli.run_verify(self.assert_not_none(shared_opt)));
  }
}
