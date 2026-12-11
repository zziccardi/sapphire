/*
 * Phase 5 end-to-end tests: multi-floor Expedition determinism, DecisionLog
 * replay verification, and RAII ReplayWriter.__del__() file flushing.
 */

import std.fs as fs;
import std.testing as testing;
import samples.dungeon_autobattler.expedition as expedition;
import samples.dungeon_autobattler.replay as replay;

struct ExpeditionTestSuite {}

impl testing.TestCase for ExpeditionTestSuite {
  @test
  func test_expedition_replay_determinism() {
    let exp = expedition.Expedition.create();
    let run1 = exp.run_expedition(seed = 42, floors = 2);
    let run2 = exp.run_expedition(
      seed = 42, floors = 2, preset_decisions = run1.decisions
    );

    self.expect_eq(run1.floors_cleared, run2.floors_cleared);
    self.expect_eq(run1.rooms_cleared, run2.rooms_cleared);
    self.expect_eq(run1.total_ticks, run2.total_ticks);
    self.expect_eq(run1.total_damage, run2.total_damage);
    self.expect_eq(run1.surviving_heroes, run2.surviving_heroes);
    self.expect_eq(run1.checksum, run2.checksum);
    self.expect_eq(run1.log_lines.size(), run2.log_lines.size());
    self.expect_true(run1.rooms_cleared >= 4);

    for i in range(0, run1.log_lines.size()) {
      self.expect_eq(run1.log_lines[i], run2.log_lines[i]);
    }
  }

  @test
  func test_raii_replay_writer_flushes_on_scope_exit() {
    let tmp_path = "/tmp/sapphire_dungeon_replay_test.txt";
    if fs.exists(tmp_path) {
      fs.remove_file(tmp_path);
    }

    let exp = expedition.Expedition.create();
    let summary = exp.run_expedition(seed = 77, floors = 1);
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
}
