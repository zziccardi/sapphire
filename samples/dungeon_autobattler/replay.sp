/*
 * Move-only RAII ReplayWriter (__del__ flush via std.fs) and deterministic
 * DecisionLog + 31-bit safe summary checksum.
 */

import std.fs as fs;

export {
  DecisionLog,
  ReplayWriter,
  compute_checksum,
}

struct DecisionLog {
  var seed: int;
  var floors: int;
  var room_choices: [int] = [];
  var equip_choices: [int] = [];
}

impl DecisionLog {
  static func create(seed: int, floors: int): DecisionLog {
    return DecisionLog {
      seed = seed,
      floors = floors,
      room_choices = [],
      equip_choices = [],
    };
  }

  var func record_room_choice(choice_idx: int) {
    self.room_choices.push(choice_idx);
  }

  var func record_equip_choice(hero_idx: int) {
    self.equip_choices.push(hero_idx);
  }

  func format_header(): String {
    return f"SEED={self.seed} FLOORS={self.floors} " +
           f"ROOMS={self.room_choices.size()} " +
           f"EQUIPS={self.equip_choices.size()}";
  }
}

// Computes a deterministic 31-bit safe rolling checksum over log lines so
// Python arbitrary-precision ints and Lua 5.1 doubles match identically.
func compute_checksum(lines: [String], total_damage: int,
                      total_ticks: int, floors_cleared: int): int {
  let mod_val = 2147483647;
  var acc = ((total_damage * 31) + (total_ticks * 17) +
             (floors_cleared * 131)) % mod_val;
  if acc < 0 {
    acc += mod_val;
  }
  for i in range(0, lines.size()) {
    let line_len = lines[i].size();
    acc = (acc * 33 + line_len + i + 7) % mod_val;
  }
  return acc;
}

// Move-only RAII writer that deterministically flushes buffered replay lines
// to disk via std.fs.write_file when exiting scope.
struct ReplayWriter {
  var output_path: String;
  var lines: [String];
  var flushed: bool;
}

impl ReplayWriter {
  func __init__(output_path: String) {
    self.output_path = output_path;
    self.lines = [];
    self.flushed = false;
  }

  var func write_line(line: String) {
    self.lines.push(line);
  }

  var func write_lines(batch: [String]) {
    for i in range(0, batch.size()) {
      self.lines.push(batch[i]);
    }
  }

  func formatted_content(): String {
    if self.lines.empty() {
      return "";
    }
    return self.lines.join("\n") + "\n";
  }

  var func __del__() {
    if !self.flushed && self.output_path != "" {
      let content = self.formatted_content();
      fs.write_file(self.output_path, content);
      self.flushed = true;
    }
  }
}
