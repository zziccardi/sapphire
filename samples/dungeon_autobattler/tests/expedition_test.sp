/*
 * End-to-end tests for multi-floor Expedition determinism, DecisionLog replay
 * verification, RAII ReplayWriter.__del__() flushing, and CLI parsing.
 */

import std.fs;
import std.testing;

import samples.dungeon_autobattler.expedition;
import samples.dungeon_autobattler.main;
import samples.dungeon_autobattler.replay;

// Covers Expedition orchestration, replay determinism, RAII I/O, and CLI flags.
struct ExpeditionTest {}

impl testing.TestCase for ExpeditionTest {
  @test
  func test_expedition_replay_determinism() {
    let runner = expedition.Expedition.create();
    let first_run = runner.run_expedition(seed = 42, floors = 2);
    let replayed_run = runner.run_expedition(
      seed = 42, floors = 2, preset_decisions = first_run.decisions
    );

    self.expect_eq(first_run.floors_cleared, replayed_run.floors_cleared);
    self.expect_eq(first_run.rooms_cleared, replayed_run.rooms_cleared);
    self.expect_eq(first_run.total_ticks, replayed_run.total_ticks);
    self.expect_eq(first_run.total_damage, replayed_run.total_damage);
    self.expect_eq(first_run.surviving_heroes, replayed_run.surviving_heroes);
    self.expect_eq(first_run.checksum, replayed_run.checksum);
    self.expect_eq(first_run.log_lines.size(), replayed_run.log_lines.size());
    self.expect_true(first_run.rooms_cleared >= 4);

    // Pin the known baseline metrics for seed 42 / 2 floors so refactors
    // preserve exact simulation parity across Python and Lua 5.1.
    self.expect_true(first_run.victory);
    self.expect_eq(first_run.floors_cleared, 2);
    self.expect_eq(first_run.rooms_cleared, 8);
    self.expect_eq(first_run.total_ticks, 56);
    self.expect_eq(first_run.total_damage, 999);
    self.expect_eq(first_run.surviving_heroes, 1);
    self.expect_eq(first_run.checksum, 139304824);

    for idx in range(first_run.log_lines.size()) {
      self.expect_eq(first_run.log_lines[idx], replayed_run.log_lines[idx]);
    }
  }

  @test
  func test_expedition_defeat_and_room_logging() {
    let runner = expedition.Expedition.create();
    // Deep expedition pushes scaling past the starter squad to cover defeat.
    let deep_run = runner.run_expedition(seed = 42, floors = 6);
    self.expect_false(deep_run.victory);
    self.expect_eq(deep_run.surviving_heroes, 0);

    var saw_defeat_line = false;
    var saw_boss_room = false;
    for line in deep_run.log_lines {
      if line.contains("EXPEDITION END DEFEAT") {
        saw_defeat_line = true;
      }
      if line.contains("[Boss]") {
        saw_boss_room = true;
      }
    }
    self.expect_true(saw_defeat_line);
    self.expect_true(saw_boss_room);
  }

  @test
  func test_decision_log_checksum_and_empty_replay_writer() {
    var log = replay.DecisionLog.create(seed = 99, floors = 3);
    log.record_room_choice(1);
    log.record_room_choice(0);
    log.record_equip_choice(2);
    self.expect_eq(
      log.format_header(), "SEED=99 FLOORS=3 ROOMS=2 EQUIPS=1"
    );

    let lines = ["line one", "line two"];
    let sum_first = replay.compute_checksum(lines, 100, 10, 1);
    let sum_second = replay.compute_checksum(lines, 101, 10, 1);
    let sum_neg = replay.compute_checksum([], -50, 0, 0);
    self.expect_ne(sum_first, sum_second);
    self.expect_true(sum_neg >= 0);

    // Empty output_path disables file writing on __del__().
    let writer = replay.ReplayWriter("");
    self.expect_eq(writer.formatted_content(), "");
  }

  @test
  func test_raii_replay_writer_flushes_on_scope_exit() {
    let tmp_path = "/tmp/sapphire_dungeon_replay_test.txt";
    if fs.exists(tmp_path) {
      fs.remove_file(tmp_path);
    }

    let runner = expedition.Expedition.create();
    let summary = runner.run_expedition(seed = 77, floors = 1);
    var expected_text = "";

    {
      var writer = replay.ReplayWriter(tmp_path);
      writer.write_line(summary.decisions.format_header());
      writer.write_lines(summary.log_lines);
      expected_text = writer.formatted_content();
      // File is not written yet until scope exit triggers __del__().
      self.expect_false(fs.exists(tmp_path));
    }

    // Scope exit invoked ReplayWriter.__del__(), flushing to disk.
    self.expect_true(fs.exists(tmp_path));
    let actual_text = self.assert_not_none(fs.read_file(tmp_path));
    self.expect_eq(actual_text, expected_text);
    self.expect_true(actual_text.contains(f"CHECKSUM={summary.checksum}"));

    fs.remove_file(tmp_path);
  }

  @test
  func test_cli_arg_parsing_and_utf8_truncation() {
    let parsed = main.parse_cli_args([
      "main.sp",
      "--seed", "123",
      "--floors", "4",
      "--out", "/tmp/run.txt",
      "--verify-replay",
    ]);
    self.expect_eq(parsed.seed, 123);
    self.expect_eq(parsed.floors, 4);
    self.expect_eq(parsed.out_path, "/tmp/run.txt");
    self.expect_true(parsed.verify_replay);

    // Non-positive floors value keeps the default floor count.
    let fallback = main.parse_cli_args(["--floors", "0", "--ignored"]);
    self.expect_eq(fallback.seed, 42);
    self.expect_eq(fallback.floors, 2);
    self.expect_false(fallback.verify_replay);

    self.expect_eq(main.truncate_utf8("Short", 10), "Short");
    self.expect_eq(main.truncate_utf8("Dungeon — Squad!", 10), "Dungeon...");
  }
}
