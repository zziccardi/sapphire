/*
 * Coroutine dialogue playback engine, UTF-8 Typewriter, and DialogueSink.
 */

import std.math;
import std.utf8;

import samples.narrative_engine.ast;
import samples.narrative_engine.eval;
import samples.narrative_engine.state;

export {
  ChoiceOption,
  DialogueEvent,
  DialogueSink,
  EventKind,
  NarrativeRunner,
  Typewriter,
  stream_scene_beats,
}

// Maximum consecutive unconditional scene jumps allowed before diagnosing a
// runtime cycle so malformed loops terminate cleanly instead of hanging.
let MAX_CONSECUTIVE_JUMPS: int = 64;

// Categorizes discrete events emitted during scene execution and playback.
enum EventKind {
  SceneEntered,
  Line,
  ChoicePrompt,
  Ended,
  Error,
}

// Interpolated player choice presented when a scene reaches a branch prompt.
struct ChoiceOption {
  var label: String;
  var target: String;
}

// Value-only playback event yielded by `stream_scene_beats` so no Arena or
// RAII handles remain live across coroutine `yield` points.
struct DialogueEvent {
  var kind: EventKind;
  var scene_id: String = "";
  var speaker: String = "";
  var text: String = "";
  var mood: String = "";
  var choices: [ChoiceOption] = [];
}

// Codepoint-safe UTF-8 typewriter reveal built on std.utf8.
struct Typewriter {
  var full_text: String;
  var total_chars: int;
  var revealed: int;
}

impl Typewriter {
  // Initializes a hidden typewriter over `text`, counting UTF-8 codepoints.
  func __init__(text: String) {
    self.full_text = text;
    self.total_chars = utf8.size(text) ?? 0;
    self.revealed = 0;
  }

  // Reveals up to `chars` additional codepoints and returns the visible prefix.
  var func advance(chars: int = 1): String {
    if chars > 0 {
      self.revealed = math.min(self.revealed + chars, self.total_chars);
    }
    return self.visible_text();
  }

  // Immediately reveals the entire text and returns it.
  var func reveal_all(): String {
    self.revealed = self.total_chars;
    return self.full_text;
  }

  // Returns the currently revealed UTF-8 prefix.
  func visible_text(): String {
    return utf8.sub(self.full_text, 0, self.revealed);
  }

  // Reports whether every codepoint in `full_text` has been revealed.
  func is_complete(): bool {
    return self.revealed >= self.total_chars;
  }
}

// Sink trait for receiving playback events without escaping closures.
trait DialogueSink {
  var func on_line(speaker: String, text: String);
  var func on_choices(choices: [ChoiceOption]);
  var func on_ended();
  var func on_error(message: String);

  // Default no-op hook; implementors may override to track scene transitions.
  var func on_scene_entered(scene_id: String, mood: String) {}
}

// Coordinates SharedRef<StoryGraph>, persistent WorldState, and lexical scene
// Arenas with proto/clone CoW shadowing.
struct NarrativeRunner {
  var graph: SharedRef<ast.StoryGraph>;
  var world: state.WorldState;
  var current_scene: String;
  var current_mood: String;
  var active_choices: [ChoiceOption];
  var finished: bool;
  var last_error: String?;
}

impl NarrativeRunner {
  // Initializes playback at `graph.entry_scene` with seeded persistent state.
  func __init__(graph: SharedRef<ast.StoryGraph>) {
    self.graph = graph.share();
    self.world = state.WorldState.from_graph(graph);
    self.current_scene = graph.entry_scene;
    self.current_mood = "neutral";
    self.active_choices = [];
    self.finished = graph.entry_scene.empty();
    self.last_error = none;
  }

  // Reports whether playback has reached an ending or aborted with an error.
  func is_finished(): bool {
    return self.finished;
  }

  // Reports whether the runner is currently waiting on a player choice.
  func has_choices(): bool {
    return !self.active_choices.empty();
  }

  // Returns a copy of the currently offered player choices.
  func get_choices(): [ChoiceOption] {
    return copy self.active_choices;
  }

  // Executes the current scene (following consecutive `->` jumps) inside a
  // lexical Arena per scene, collecting DialogueEvents so each Arena drops
  // deterministically before coroutine playback begins.
  var func execute_current_scene(): [DialogueEvent] {
    var events: [DialogueEvent] = [];
    if self.finished {
      return events;
    }

    var jumped = true;
    var hop_guard = 0;
    while jumped && !self.finished {
      jumped = false;
      hop_guard += 1;
      if hop_guard > MAX_CONSECUTIVE_JUMPS {
        self._fail_with(
          "Exceeded maximum consecutive scene jumps (possible cycle)",
          events
        );
        return events;
      }

      let scene_id = self.current_scene;
      guard let scene ?= self.graph.scenes.get(scene_id) else {
        self._fail_with(f"Missing scene '{scene_id}'", events);
        return events;
      }

      self.world.record_visit(scene_id);
      self.active_choices = [];

      // Scene-scoped Arena: base world layer + CoW cloned scene layer.
      var next_jump: String?;
      var had_error = false;
      {
        var scene_arena = Arena();
        let base_layer = state.StateLayer.from_world(self.world, scene_arena);
        var scene_layer = clone base_layer {
          self.scope_name = scene_id;
        };

        let jump_opt, step_err = self._execute_scene_steps(
          scene_id, scene, scene_layer, events
        );
        if let err_msg ?= step_err {
          self._fail_with(err_msg, events);
          had_error = true;
        } else {
          next_jump = jump_opt;
          self.current_mood = scene_layer.mood;
          if next_jump == none {
            if let choice_err ?= self._emit_scene_choices_or_end(
                scene_id, scene, scene_layer, events) {
              self._fail_with(choice_err, events);
              had_error = true;
            }
          }
        }
      }

      if had_error {
        return events;
      }

      if let target ?= next_jump {
        if target == "END" {
          self.finished = true;
          events.push(DialogueEvent {
            kind = EventKind.Ended,
            scene_id = scene_id,
          });
        } else {
          self.current_scene = target;
          jumped = true;
        }
      }
    }

    return events;
  }

  // Applies the player's chosen option index and advances `current_scene`.
  var func select_choice(index: int): String? {
    if self.finished {
      return "Story has already ended";
    }
    if index < 0 || index >= self.active_choices.size() {
      return f"Choice index {index} out of range";
    }
    let chosen = copy self.active_choices[index];
    self.active_choices = [];
    if chosen.target == "END" {
      self.finished = true;
    } else {
      self.current_scene = chosen.target;
    }
    return none;
  }

  // Drives a full scripted playthrough via Coroutine<DialogueEvent> and
  // dispatches each yielded beat to a DialogueSink.
  var func play_scripted(choice_script: [int],
                         var sink: DialogueSink): String? {
    var choice_cursor = 0;
    while !self.finished {
      let batch = self.execute_current_scene();
      let needs_choice, dispatch_err = _dispatch_scene_events(batch, sink);
      if let err_msg ?= dispatch_err {
        return err_msg;
      }

      if needs_choice {
        if choice_cursor >= choice_script.size() {
          let msg = "Ran out of scripted choices before story ended";
          sink.on_error(msg);
          return msg;
        }
        let pick_idx = choice_script[choice_cursor];
        choice_cursor += 1;
        if let err_msg ?= self.select_choice(pick_idx) {
          sink.on_error(err_msg);
          return err_msg;
        }
      }
    }
    return none;
  }

  // Marks playback failed and appends a terminal Error event.
  var func _fail_with(msg: String, var events: [DialogueEvent]) {
    self.last_error = msg;
    self.finished = true;
    events.push(DialogueEvent { kind = EventKind.Error, text = msg });
  }

  // Executes a scene's ordered steps inside its CoW `scene_layer`, returning
  // `(jump_target?, runtime_error?)`.
  var func _execute_scene_steps(scene_id: String, scene: ast.SceneNode,
                                var scene_layer: state.StateLayer,
                                var events: [DialogueEvent]):
      String?, String? {
    var entered_emitted = false;
    var next_jump: String?;

    for step in scene.steps {
      if step.kind == ast.StepKind.LocalSet {
        if let err ?= eval.eval_local_mutation(
          step.var_name, step.expr_text, scene_layer
        ) {
          return none, err;
        }
        self.current_mood = scene_layer.mood;
      } else if step.kind == ast.StepKind.WorldSet {
        if let err ?= eval.eval_mutation(
          step.var_name, step.expr_text, self.world
        ) {
          return none, err;
        }
        // Mirror the persisted world mutation into the active scene layer so
        // subsequent interpolations in this scene observe the new value.
        if let updated ?= self.world.get_value(step.var_name) {
          scene_layer.set_local(step.var_name, updated);
        }
      } else if step.kind == ast.StepKind.Say {
        entered_emitted = _emit_dialogue_line(
          scene_id, step.speaker, step.text, entered_emitted,
          scene_layer, events
        );
      } else if step.kind == ast.StepKind.CondSay {
        if let cond ?= step.condition {
          let ok_opt, err = eval.eval_condition(cond, scene_layer);
          if let err_msg ?= err {
            return none, err_msg;
          }
          if let is_met ?= ok_opt; is_met {
            entered_emitted = _emit_dialogue_line(
              scene_id, step.speaker, step.text, entered_emitted,
              scene_layer, events
            );
          }
        }
      } else if step.kind == ast.StepKind.Jump {
        next_jump = step.target;
        break;
      }
    }

    // Ensure SceneEntered is emitted even for scenes with only directives.
    if !entered_emitted {
      events.push(DialogueEvent {
        kind = EventKind.SceneEntered,
        scene_id = scene_id,
        mood = scene_layer.mood,
      });
    }
    return next_jump, none;
  }

  // Filters gated choices against `scene_layer` and emits either ChoicePrompt
  // or an implicit Ended event when no choices remain visible.
  var func _emit_scene_choices_or_end(scene_id: String, scene: ast.SceneNode,
                                      scene_layer: state.StateLayer,
                                      var events: [DialogueEvent]): String? {
    var visible_choices: [ChoiceOption] = [];
    for choice in scene.choices {
      var is_allowed = true;
      if let cond ?= choice.condition {
        let ok_opt, err = eval.eval_condition(cond, scene_layer);
        if let err_msg ?= err {
          return err_msg;
        }
        is_allowed = ok_opt ?? false;
      }
      if is_allowed {
        visible_choices.push(ChoiceOption {
          label = eval.interpolate(choice.label, scene_layer),
          target = choice.target,
        });
      }
    }

    if !visible_choices.empty() {
      self.active_choices = copy visible_choices;
      events.push(DialogueEvent {
        kind = EventKind.ChoicePrompt,
        scene_id = scene_id,
        mood = scene_layer.mood,
        choices = move visible_choices,
      });
    } else {
      self.finished = true;
      events.push(DialogueEvent {
        kind = EventKind.Ended,
        scene_id = scene_id,
      });
    }
    return none;
  }
}

// Stackless coroutine yielding dialogue beats cleanly without holding Arena
// or RAII resources across `yield` suspension points.
func stream_scene_beats(events: [DialogueEvent]): Coroutine<DialogueEvent> {
  for event in events {
    yield copy event;
  }
}

// Emits SceneEntered (if not yet emitted) followed by an interpolated Line
// event, returning true to mark SceneEntered as emitted.
func _emit_dialogue_line(scene_id: String, speaker: String, raw_text: String,
                         entered_emitted: bool, scene_layer: state.StateLayer,
                         var events: [DialogueEvent]): bool {
  if !entered_emitted {
    events.push(DialogueEvent {
      kind = EventKind.SceneEntered,
      scene_id = scene_id,
      mood = scene_layer.mood,
    });
  }
  let rendered = eval.interpolate(raw_text, scene_layer);
  events.push(DialogueEvent {
    kind = EventKind.Line,
    scene_id = scene_id,
    speaker = speaker,
    text = rendered,
    mood = scene_layer.mood,
  });
  return true;
}

// Steps a scene's DialogueEvent coroutine into `sink`, returning
// `(needs_choice, runtime_error?)`.
func _dispatch_scene_events(batch: [DialogueEvent],
                            var sink: DialogueSink): bool, String? {
  var stream = stream_scene_beats(batch);
  var needs_choice = false;
  while !stream.is_done() {
    if let event ?= stream.step() {
      if event.kind == EventKind.SceneEntered {
        sink.on_scene_entered(event.scene_id, event.mood);
      } else if event.kind == EventKind.Line {
        sink.on_line(event.speaker, event.text);
      } else if event.kind == EventKind.ChoicePrompt {
        sink.on_choices(event.choices);
        needs_choice = true;
      } else if event.kind == EventKind.Ended {
        sink.on_ended();
      } else if event.kind == EventKind.Error {
        sink.on_error(event.text);
        return false, event.text;
      }
    }
  }
  return needs_choice, none;
}
