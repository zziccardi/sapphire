/*
 * Cross-backend CLI entry point for Dungeon Squad.
 *
 * Flags:
 *   --seed <N>        Deterministic PRNG seed (default: 42)
 *   --floors <N>      Number of dungeon floors (default: 2)
 *   --out <path>      Write deterministic replay log via RAII ReplayWriter
 *   --verify-replay   Re-run with captured DecisionLog and verify checksum
 */

import std.os as os;
import std.time as time;
import std.utf8 as utf8;
import samples.dungeon_autobattler.expedition as expedition;
import samples.dungeon_autobattler.replay as replay;

func truncate_utf8(text: String, max_chars: int): String {
  if let count ?= utf8.size(text) {
    if count <= max_chars {
      return text;
    }
    return utf8.sub(text, 0, max_chars - 3) + "...";
  }
  return text;
}

func main() {
  let argv = os.args();
  var seed = 42;
  var floors = 2;
  var out_path = "";
  var verify_replay = false;

  var i = 0;
  while i < argv.size() {
    let arg = argv[i];
    if arg == "--seed" && i + 1 < argv.size() {
      if let parsed ?= argv[i + 1].to_int() {
        seed = parsed;
      }
      i += 2;
    } else if arg == "--floors" && i + 1 < argv.size() {
      if let parsed ?= argv[i + 1].to_int() {
        if parsed > 0 {
          floors = parsed;
        }
      }
      i += 2;
    } else if arg == "--out" && i + 1 < argv.size() {
      out_path = argv[i + 1];
      i += 2;
    } else if arg == "--verify-replay" {
      verify_replay = true;
      i += 1;
    } else {
      i += 1;
    }
  }

  let start_t = time.now();
  let exp = expedition.Expedition.create();
  let summary = exp.run_expedition(seed, floors);
  let elapsed = time.now() - start_t;

  // Flush deterministic replay log via RAII ReplayWriter when --out is set.
  if out_path != "" {
    var writer = replay.ReplayWriter(out_path);
    writer.write_line(summary.decisions.format_header());
    writer.write_lines(summary.log_lines);
  }

  let banner = truncate_utf8(
    f"Dungeon Squad — Seed {seed} | Floors {summary.floors_cleared}/" +
    f"{summary.floors_requested} | Checksum {summary.checksum}",
    76
  );
  print(banner);
  print(
    f"Rooms: {summary.rooms_cleared}, Ticks: {summary.total_ticks}, " +
    f"Damage: {summary.total_damage}, Survivors: {summary.surviving_heroes}"
  );
  print(f"Elapsed: {elapsed}s");

  if verify_replay {
    let replayed = exp.run_expedition(seed, floors, summary.decisions);
    if replayed.checksum == summary.checksum &&
       replayed.log_lines.size() == summary.log_lines.size() {
      print(f"Replay verified OK (checksum={replayed.checksum})");
    } else {
      print("Replay verification MISMATCH!");
      os.exit(1);
    }
  }
}
