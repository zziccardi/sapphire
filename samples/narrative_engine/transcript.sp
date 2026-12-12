/*
 * Move-only RAII transcript recorder flushing deterministically via __del__().
 */

import std.fs;

import samples.narrative_engine.engine;

export {
  TranscriptSink,
  TranscriptWriter,
}

// Copyable DialogueSink buffer storing formatted transcript lines.
struct TranscriptSink {
  var echo_stdout: bool = false;
  var lines: [String] = [];
}

impl engine.DialogueSink for TranscriptSink {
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

// Buffers dialogue events in `sink` and writes them to `output_path` on scope
// exit. Defining `__del__()` makes TranscriptWriter move-only across backends.
struct TranscriptWriter {
  var output_path: String;
  var sink: TranscriptSink;
}

impl TranscriptWriter {
  // Creates a buffered transcript writer targeting `output_path` (empty
  // disables file writes) and optionally mirroring formatted output to stdout.
  static func create(output_path: String,
                     echo_stdout: bool = false): TranscriptWriter {
    return TranscriptWriter {
      output_path = output_path,
      sink = TranscriptSink { echo_stdout = echo_stdout, lines = [] },
    };
  }

  // Deterministically flushes recorded transcript lines to disk on scope exit.
  func __del__() {
    if !self.output_path.empty() {
      let payload = self.sink.lines.join("\n") + "\n";
      fs.write_file(self.output_path, payload);
    }
  }

  // Appends an explicit player selection marker into the transcript log.
  var func record_choice(index: int, label: String) {
    self.sink.lines.push(f"> [{index}] {label}");
  }

  // Returns the formatted transcript text, or "" if no lines were recorded.
  func format(): String {
    if self.sink.lines.empty() {
      return "";
    }
    return self.sink.lines.join("\n") + "\n";
  }

  // Returns the number of buffered transcript lines.
  func line_count(): int {
    return self.sink.lines.size();
  }
}
