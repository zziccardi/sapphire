// Cross-backend CLI runner for the Sapphire Narrative & Dialogue Engine.
// Supports default playback, --story, --choices, --verify, --transcript,
// and --timing identically on Python and Lua 5.1.

import std.os;
import std.time;
import samples.narrative_engine.ast;
import samples.narrative_engine.parser;
import samples.narrative_engine.validator;
import samples.narrative_engine.engine;
import samples.narrative_engine.transcript;

struct CliOptions {
  var story_path: String = "samples/narrative_engine/stories/tavern.story";
  var choices: [int] = [1, 0];
  var verify_mode: bool = false;
  var transcript_path: String = "";
  var show_timing: bool = false;
}

struct ConsoleSink {
  var line_count: int = 0;
}

impl engine.DialogueSink for ConsoleSink {
  var func on_scene_entered(scene_id: String, mood: String) {
    print(f"\n=== {scene_id} [mood: {mood}] ===");
  }

  var func on_line(speaker: String, text: String) {
    self.line_count = self.line_count + 1;
    print(f"{speaker}: {text}");
  }

  var func on_choices(choices: [engine.ChoiceOption]) {
    for i in range(choices.size()) {
      print(f"  [{i}] {choices[i].label}");
    }
  }

  var func on_ended() {
    print("\n--- END ---");
  }

  var func on_error(message: String) {
    print(f"[ERROR] {message}");
  }
}

func parse_choices_csv(csv: String): [int]?, String? {
  var out: [int] = [];
  if csv.strip().empty() {
    return out, none;
  }
  let parts = csv.split(",");
  for part in parts {
    let trimmed = part.strip();
    guard let idx ?= trimmed.to_int() else {
      return none, f"Invalid choice index '{trimmed}'";
    }
    out.push(idx);
  }
  return out, none;
}

func parse_cli_args(args: [String]): CliOptions?, String? {
  var opts = CliOptions {};
  var i = 1;
  while i < args.size() {
    let flag = args[i];
    if flag == "--verify" {
      opts.verify_mode = true;
      i = i + 1;
    } else if flag == "--timing" {
      opts.show_timing = true;
      i = i + 1;
    } else if flag == "--story" {
      if i + 1 >= args.size() {
        return none, "Missing path after --story";
      }
      opts.story_path = args[i + 1];
      i = i + 2;
    } else if flag == "--choices" {
      if i + 1 >= args.size() {
        return none, "Missing comma-separated list after --choices";
      }
      let parsed, err = parse_choices_csv(args[i + 1]);
      if let e ?= err {
        return none, e;
      }
      if let list ?= parsed {
        opts.choices = copy list;
      }
      i = i + 2;
    } else if flag == "--transcript" {
      if i + 1 >= args.size() {
        return none, "Missing output path after --transcript";
      }
      opts.transcript_path = args[i + 1];
      i = i + 2;
    } else {
      return none, f"Unknown argument '{flag}'";
    }
  }
  return opts, none;
}

// Explores all choice paths up to `max_depth` to verify every ending is
// reachable without runtime errors.
func explore_paths(graph: SharedRef<ast.StoryGraph>,
                   prefix: [int],
                   max_depth: int,
                   var endings: [String: bool],
                   var errors: [String],
                   var explored: [int]) {
  var runner = engine.NarrativeRunner(graph);
  var cursor = 0;
  var steps = 0;
  while !runner.is_finished() && steps <= max_depth {
    steps = steps + 1;
    let events = runner.execute_current_scene();
    for ev in events {
      if ev.kind == engine.EventKind.Error {
        errors.push(ev.text);
        return;
      }
    }
    if runner.is_finished() {
      endings[runner.current_scene] = true;
      explored[0] = explored[0] + 1;
      return;
    }
    if runner.has_choices() {
      let choices = runner.get_choices();
      if cursor < prefix.size() {
        let pick = prefix[cursor];
        cursor = cursor + 1;
        if let err ?= runner.select_choice(pick) {
          errors.push(err);
          return;
        }
      } else {
        if prefix.size() >= max_depth {
          return;
        }
        for idx in range(choices.size()) {
          var next_prefix = copy prefix;
          next_prefix.push(idx);
          explore_paths(
            graph, next_prefix, max_depth, endings, errors, explored
          );
        }
        return;
      }
    }
  }
}

func run_verify(graph: SharedRef<ast.StoryGraph>): bool {
  var endings_map: [String: bool] = {};
  var runtime_errors: [String] = [];
  var explored: [int] = [0];
  explore_paths(graph, [], 4, endings_map, runtime_errors, explored);

  var ending_names: [String] = [];
  for scene_id in graph.scene_order {
    if endings_map.contains(scene_id) {
      ending_names.push(scene_id);
    }
  }
  ending_names.sort(in_place = true);

  print(f"Verified {graph.scene_count()} scenes across " +
        f"{explored[0]} complete playthrough paths.");
  print("Reachable endings: " + ending_names.join(", "));
  if !runtime_errors.empty() {
    for err in runtime_errors {
      print(f"[ERROR] {err}");
    }
    return false;
  }
  return !ending_names.empty();
}

func main() {
  let opts_opt, arg_err = parse_cli_args(os.args());
  if let err ?= arg_err {
    print(f"[ERROR] {err}");
    os.exit(1);
    return;
  }
  guard let opts ?= opts_opt else {
    os.exit(1);
    return;
  }

  let t0 = time.now();
  let shared_opt, parse_diags = parser.parse_file_shared(opts.story_path);
  let t1 = time.now();
  for d in parse_diags {
    print(d.format());
  }
  guard let shared ?= shared_opt else {
    os.exit(1);
    return;
  }

  var cache = validator.ValidationCache();
  let val_diags = cache.validate_cached(shared);
  let t2 = time.now();
  for d in val_diags {
    print(d.format());
  }
  if validator.has_errors(val_diags) {
    os.exit(1);
    return;
  }

  var ok = true;
  if opts.verify_mode {
    ok = run_verify(shared);
  } else if !opts.transcript_path.empty() {
    {
      var runner = engine.NarrativeRunner(shared);
      var writer = transcript.TranscriptWriter(
        opts.transcript_path,
        echo_stdout = true
      );
      if let err ?= runner.play_scripted(opts.choices, writer) {
        print(f"Playback aborted: {err}");
        ok = false;
      }
    }
    if ok {
      print(f"Transcript written to {opts.transcript_path}");
    }
  } else {
    var runner = engine.NarrativeRunner(shared);
    var console = ConsoleSink {};
    if let err ?= runner.play_scripted(opts.choices, console) {
      print(f"Playback aborted: {err}");
      ok = false;
    }
  }
  let t3 = time.now();

  if opts.show_timing {
    let parse_ms = (t1 - t0) * 1000.0;
    let val_ms = (t2 - t1) * 1000.0;
    let run_ms = (t3 - t2) * 1000.0;
    print(f"[timing] parse={parse_ms}ms validate={val_ms}ms run={run_ms}ms");
  }

  if !ok {
    os.exit(1);
  }
}

export {
  CliOptions,
  parse_cli_args,
  run_verify,
}
