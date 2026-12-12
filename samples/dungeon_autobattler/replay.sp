/*
 * Move-only RAII ReplayWriter (__del__ flush via std.fs) and deterministic
 * DecisionLog + 31-bit safe summary checksum.
 */

import std.fs;

export {
  DecisionLog,
  ReplayWriter,
  compute_checksum,
}

// Captures the non-RNG player/expedition choices (room branches and hero loot
// assignments) so a full run can be replayed deterministically to verify it.
struct DecisionLog {
  var seed: int;
  var floors: int;
  var room_choices: [int] = [];
  var equip_choices: [int] = [];
}

impl DecisionLog {
  // Creates an empty DecisionLog tagged with the run's seed and floor target.
  static func create(seed: int, floors: int): DecisionLog {
    return DecisionLog {
      seed = seed,
      floors = floors,
      room_choices = [],
      equip_choices = [],
    };
  }

  // Records which outgoing branch index was chosen when leaving a room.
  var func record_room_choice(choice_idx: int) {
    self.room_choices.push(choice_idx);
  }

  // Records which hero index equipped a treasure room's rolled weapon.
  var func record_equip_choice(hero_idx: int) {
    self.equip_choices.push(hero_idx);
  }

  // Formats the metadata header line written at the top of replay artifacts.
  func format_header(): String {
    return f"SEED={self.seed} FLOORS={self.floors} " +
           f"ROOMS={self.room_choices.size()} " +
           f"EQUIPS={self.equip_choices.size()}";
  }
}

// Move-only RAII writer that deterministically flushes buffered replay lines
// to disk via std.fs.write_file when exiting scope.
struct ReplayWriter {
  var output_path: String;
  var lines: [String];
  var flushed: bool;
}

impl ReplayWriter {
  // Initializes an unflushed buffer for `output_path` (empty disables I/O).
  func __init__(output_path: String) {
    self.output_path = output_path;
    self.lines = [];
    self.flushed = false;
  }

  // Flushes buffered lines once on scope exit so writes are never forgotten.
  var func __del__() {
    if !self.flushed && self.output_path != "" {
      let content = self.formatted_content();
      fs.write_file(self.output_path, content);
      self.flushed = true;
    }
  }

  // Appends a single line to the pending replay output buffer.
  var func write_line(line: String) {
    self.lines.push(line);
  }

  // Appends a batch of log lines to the pending replay output buffer.
  var func write_lines(batch: [String]) {
    for line in batch {
      self.lines.push(line);
    }
  }

  // Joins all buffered lines with trailing newline, or returns "" when empty.
  func formatted_content(): String {
    if self.lines.empty() {
      return "";
    }
    return self.lines.join("\n") + "\n";
  }
}

// Computes a deterministic 31-bit safe rolling checksum over log lines so
// Python arbitrary-precision ints and Lua 5.1 IEEE-754 doubles match exactly.
func compute_checksum(lines: [String], total_damage: int,
                      total_ticks: int, floors_cleared: int): int {
  let mod_val = 2147483647;
  var acc = ((total_damage * 31) + (total_ticks * 17) +
             (floors_cleared * 131)) % mod_val;
  if acc < 0 {
    acc += mod_val;
  }
  for idx in range(lines.size()) {
    let line_len = lines[idx].size();
    acc = (acc * 33 + line_len + idx + 7) % mod_val;
  }
  return acc;
}
