// Move-only RAII transcript recorder flushing deterministically via __del__().

import std.fs;
import samples.narrative_engine.engine;

// Buffers dialogue events and writes them to `output_path` on scope exit.
// Defining `__del__()` makes TranscriptWriter move-only across both backends.
struct TranscriptWriter {
  var output_path: String;
  var lines: [String];
}

impl TranscriptWriter {
  func __init__(output_path: String) {
    self.output_path = output_path;
    self.lines = [];
  }

  func __del__() {
    if !self.output_path.empty() {
      let payload = self.lines.join("\n") + "\n";
      fs.write_file(self.output_path, payload);
    }
  }

  var func record_choice(index: int, label: String) {
    self.lines.push(f"> [{index}] {label}");
  }

  func format(): String {
    if self.lines.empty() {
      return "";
    }
    return self.lines.join("\n") + "\n";
  }

  func line_count(): int {
    return self.lines.size();
  }
}

impl engine.DialogueSink for TranscriptWriter {
  var func on_scene_entered(scene_id: String, mood: String) {
    self.lines.push(f"=== {scene_id} (mood: {mood}) ===");
  }

  var func on_line(speaker: String, text: String) {
    self.lines.push(f"{speaker}: {text}");
  }

  var func on_choices(choices: [engine.ChoiceOption]) {
    for i in range(choices.size()) {
      self.lines.push(f"  [{i}] {choices[i].label}");
    }
  }

  var func on_ended() {
    self.lines.push("--- END ---");
  }

  var func on_error(message: String) {
    self.lines.push(f"[ERROR] {message}");
  }
}

export {
  TranscriptWriter,
}
