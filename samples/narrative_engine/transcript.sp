/*
 * Move-only RAII transcript recorder flushing deterministically via __del__().
 */

import std.fs;

import samples.narrative_engine.engine;

export {
  TranscriptWriter,
}

// Buffers dialogue events and writes them to `output_path` on scope exit.
// Defining `__del__()` makes TranscriptWriter move-only across both backends.
struct TranscriptWriter {
  var output_path: String;
  var echo_stdout: bool;
  var lines: [String];
}

impl TranscriptWriter {
  // Creates a buffered transcript sink targeting `output_path` (empty disables
  // file writes) and optionally mirroring formatted output to stdout.
  func __init__(output_path: String, echo_stdout: bool = false) {
    self.output_path = output_path;
    self.echo_stdout = echo_stdout;
    self.lines = [];
  }

  // Deterministically flushes recorded transcript lines to disk on scope exit.
  func __del__() {
    if !self.output_path.empty() {
      let payload = self.lines.join("\n") + "\n";
      fs.write_file(self.output_path, payload);
    }
  }

  // Appends an explicit player selection marker into the transcript log.
  var func record_choice(index: int, label: String) {
    self.lines.push(f"> [{index}] {label}");
  }

  // Returns the formatted transcript text, or "" if no lines were recorded.
  func format(): String {
    if self.lines.empty() {
      return "";
    }
    return self.lines.join("\n") + "\n";
  }

  // Returns the number of buffered transcript lines.
  func line_count(): int {
    return self.lines.size();
  }
}

impl engine.DialogueSink for TranscriptWriter {
  var func on_scene_entered(scene_id: String, mood: String) {
    self.lines.push(f"=== {scene_id} (mood: {mood}) ===");
    if self.echo_stdout {
      print(f"\n=== {scene_id} [mood: {mood}] ===");
    }
  }

  var func on_line(speaker: String, text: String) {
    let formatted = f"{speaker}: {text}";
    self.lines.push(formatted);
    if self.echo_stdout {
      print(formatted);
    }
  }

  var func on_choices(choices: [engine.ChoiceOption]) {
    for idx in range(choices.size()) {
      let formatted = f"  [{idx}] {choices[idx].label}";
      self.lines.push(formatted);
      if self.echo_stdout {
        print(formatted);
      }
    }
  }

  var func on_ended() {
    self.lines.push("--- END ---");
    if self.echo_stdout {
      print("\n--- END ---");
    }
  }

  var func on_error(message: String) {
    let formatted = f"[ERROR] {message}";
    self.lines.push(formatted);
    if self.echo_stdout {
      print(formatted);
    }
  }
}
