/*
 * Cross-backend CLI entry point for Dungeon Squad.
 *
 * Flags:
 *   --seed <N>        Deterministic PRNG seed (default: 42)
 *   --floors <N>      Number of dungeon floors (default: 2)
 *   --out <path>      Write deterministic replay log via RAII ReplayWriter
 *   --verify-replay   Re-run with captured DecisionLog and verify checksum
 */

import std.os;
import std.time;
import std.utf8;

import samples.dungeon_autobattler.expedition;
import samples.dungeon_autobattler.replay;

export {
  CliConfig,
  parse_cli_args,
  truncate_utf8,
}

// Parsed command-line configuration for a headless Dungeon Squad run.
struct CliConfig {
  var seed: int = 42;
  var floors: int = 2;
  var out_path: String = "";
  var verify_replay: bool = false;
}

// Truncates a UTF-8 string safely on codepoint boundaries with "..." when it
// exceeds `max_chars` characters.
func truncate_utf8(text: String, max_chars: int): String {
  if let count ?= utf8.size(text) {
    if count <= max_chars {
      return text;
    }
    return utf8.sub(text, 0, max_chars - 3) + "...";
  }
  return text;
}

// Parses CLI flags into a CliConfig, ignoring unknown arguments and invalid
// numeric flag values in favor of defaults.
func parse_cli_args(argv: [String]): CliConfig {
  var config = CliConfig {};
  var arg_idx = 0;
  while arg_idx < argv.size() {
    let arg = argv[arg_idx];
    if arg == "--seed" && arg_idx + 1 < argv.size() {
      if let parsed ?= argv[arg_idx + 1].to_int() {
        config.seed = parsed;
      }
      arg_idx += 2;
    } else if arg == "--floors" && arg_idx + 1 < argv.size() {
      if let parsed ?= argv[arg_idx + 1].to_int(); parsed > 0 {
        config.floors = parsed;
      }
      arg_idx += 2;
    } else if arg == "--out" && arg_idx + 1 < argv.size() {
      config.out_path = argv[arg_idx + 1];
      arg_idx += 2;
    } else if arg == "--verify-replay" {
      config.verify_replay = true;
      arg_idx += 1;
    } else {
      arg_idx += 1;
    }
  }
  return config;
}

// Re-runs the expedition using captured decisions and exits non-zero if the
// replayed checksum or log length diverges.
func _verify_replay(runner: expedition.Expedition, config: CliConfig,
                    summary: expedition.ExpeditionSummary) {
  let replayed = runner.run_expedition(
    config.seed, config.floors, summary.decisions
  );
  if replayed.checksum == summary.checksum &&
     replayed.log_lines.size() == summary.log_lines.size() {
    print(f"Replay verified OK (checksum={replayed.checksum})");
  } else {
    print("Replay verification MISMATCH!");
    os.exit(1);
  }
}

// Entry point for headless Dungeon Squad runs on Python and Lua 5.1.
func main() {
  let config = parse_cli_args(os.args());

  let start_time = time.now();
  let runner = expedition.Expedition.create();
  let summary = runner.run_expedition(config.seed, config.floors);
  let elapsed = time.now() - start_time;

  // Flush deterministic replay log via RAII ReplayWriter when --out is set.
  if config.out_path != "" {
    var writer = replay.ReplayWriter(config.out_path);
    writer.write_line(summary.decisions.format_header());
    writer.write_lines(summary.log_lines);
  }

  let banner = truncate_utf8(
    f"Dungeon Squad — Seed {config.seed} | Floors {summary.floors_cleared}/" +
    f"{summary.floors_requested} | Checksum {summary.checksum}",
    76
  );
  print(banner);
  print(
    f"Rooms: {summary.rooms_cleared}, Ticks: {summary.total_ticks}, " +
    f"Damage: {summary.total_damage}, Survivors: {summary.surviving_heroes}"
  );
  print(f"Elapsed: {elapsed}s");

  if config.verify_replay {
    _verify_replay(runner, config, summary);
  }
}
