// Coroutine dialogue playback engine, UTF-8 Typewriter, and DialogueSink.

import std.math;
import std.utf8;
import samples.narrative_engine.ast;
import samples.narrative_engine.state;
import samples.narrative_engine.eval;

enum EventKind {
  SceneEntered,
  Line,
  ChoicePrompt,
  Ended,
  Error,
}

struct ChoiceOption {
  var label: String;
  var target: String;
}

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
  func __init__(text: String) {
    self.full_text = text;
    self.total_chars = utf8.size(text) ?? 0;
    self.revealed = 0;
  }

  var func advance(chars: int = 1): String {
    if chars > 0 {
      self.revealed = math.min(self.revealed + chars, self.total_chars);
    }
    return self.visible_text();
  }

  var func reveal_all(): String {
    self.revealed = self.total_chars;
    return self.full_text;
  }

  func visible_text(): String {
    return utf8.sub(self.full_text, 0, self.revealed);
  }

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

// Stackless coroutine yielding dialogue beats cleanly without holding Arena
// or RAII resources across `yield` suspension points.
func stream_scene_beats(events: [DialogueEvent]): Coroutine<DialogueEvent> {
  for ev in events {
    yield copy ev;
  }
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
  func __init__(graph: SharedRef<ast.StoryGraph>) {
    self.graph = graph.share();
    self.world = state.WorldState.from_graph(graph);
    self.current_scene = graph.entry_scene;
    self.current_mood = "neutral";
    self.active_choices = [];
    self.finished = graph.entry_scene.empty();
    self.last_error = none;
  }

  func is_finished(): bool {
    return self.finished;
  }

  func has_choices(): bool {
    return !self.active_choices.empty();
  }

  func get_choices(): [ChoiceOption] {
    return copy self.active_choices;
  }

  // Executes the current scene inside a lexical Arena, collecting yielded
  // DialogueEvents so the Arena drops cleanly before coroutine playback.
  var func execute_current_scene(): [DialogueEvent] {
    var events: [DialogueEvent] = [];
    if self.finished {
      return events;
    }

    var jumped = true;
    var hop_guard = 0;
    while jumped && !self.finished {
      jumped = false;
      hop_guard = hop_guard + 1;
      if hop_guard > 64 {
        let msg = "Exceeded maximum consecutive scene jumps (possible cycle)";
        self.last_error = msg;
        self.finished = true;
        events.push(DialogueEvent { kind = EventKind.Error, text = msg });
        return events;
      }

      let scene_id = self.current_scene;
      guard let scene ?= self.graph.scenes.get(scene_id) else {
        let msg = f"Missing scene '{scene_id}'";
        self.last_error = msg;
        self.finished = true;
        events.push(DialogueEvent { kind = EventKind.Error, text = msg });
        return events;
      }

      self.world.record_visit(scene_id);
      self.active_choices = [];

      // Scene-scoped Arena: base world layer + CoW cloned scene layer.
      var next_jump: String? = none;
      {
        var scene_arena = Arena();
        let base_layer = state.StateLayer.from_world(self.world, scene_arena);
        var scene_layer = clone base_layer {
          self.scope_name = scene_id;
        };

        var entered_emitted = false;
        for step in scene.steps {
          if step.kind == ast.StepKind.LocalSet {
            if let err ?= eval.eval_local_mutation(
              step.var_name, step.expr_text, scene_layer
            ) {
              self.last_error = err;
              self.finished = true;
              events.push(DialogueEvent { kind = EventKind.Error, text = err });
              return events;
            }
            self.current_mood = scene_layer.mood;
          } else if step.kind == ast.StepKind.WorldSet {
            if let err ?= eval.eval_mutation(
              step.var_name, step.expr_text, self.world
            ) {
              self.last_error = err;
              self.finished = true;
              events.push(DialogueEvent { kind = EventKind.Error, text = err });
              return events;
            }
            if let updated ?= self.world.get_value(step.var_name) {
              scene_layer.set_local(step.var_name, updated);
            }
          } else if step.kind == ast.StepKind.Say {
            if !entered_emitted {
              events.push(DialogueEvent {
                kind = EventKind.SceneEntered,
                scene_id = scene_id,
                mood = scene_layer.mood,
              });
              entered_emitted = true;
            }
            let rendered = eval.interpolate(step.text, scene_layer);
            events.push(DialogueEvent {
              kind = EventKind.Line,
              scene_id = scene_id,
              speaker = step.speaker,
              text = rendered,
              mood = scene_layer.mood,
            });
          } else if step.kind == ast.StepKind.CondSay {
            if let cond ?= step.condition {
              let ok_opt, err = eval.eval_condition(cond, scene_layer);
              if let e ?= err {
                self.last_error = e;
                self.finished = true;
                events.push(DialogueEvent { kind = EventKind.Error, text = e });
                return events;
              }
              if let ok ?= ok_opt {
                if ok {
                  if !entered_emitted {
                    events.push(DialogueEvent {
                      kind = EventKind.SceneEntered,
                      scene_id = scene_id,
                      mood = scene_layer.mood,
                    });
                    entered_emitted = true;
                  }
                  let rendered = eval.interpolate(step.text, scene_layer);
                  events.push(DialogueEvent {
                    kind = EventKind.Line,
                    scene_id = scene_id,
                    speaker = step.speaker,
                    text = rendered,
                    mood = scene_layer.mood,
                  });
                }
              }
            }
          } else if step.kind == ast.StepKind.Jump {
            next_jump = step.target;
            break;
          }
        }

        if !entered_emitted {
          events.push(DialogueEvent {
            kind = EventKind.SceneEntered,
            scene_id = scene_id,
            mood = scene_layer.mood,
          });
        }
        self.current_mood = scene_layer.mood;

        if next_jump == none {
          var visible_choices: [ChoiceOption] = [];
          for choice in scene.choices {
            var allowed = true;
            if let cond ?= choice.condition {
              let ok_opt, err = eval.eval_condition(cond, scene_layer);
              if let e ?= err {
                self.last_error = e;
                self.finished = true;
                events.push(DialogueEvent { kind = EventKind.Error, text = e });
                return events;
              }
              allowed = ok_opt ?? false;
            }
            if allowed {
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
        }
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
      var stream = stream_scene_beats(batch);
      var needs_choice = false;
      while !stream.is_done() {
        if let ev ?= stream.step() {
          if ev.kind == EventKind.SceneEntered {
            sink.on_scene_entered(ev.scene_id, ev.mood);
          } else if ev.kind == EventKind.Line {
            sink.on_line(ev.speaker, ev.text);
          } else if ev.kind == EventKind.ChoicePrompt {
            sink.on_choices(ev.choices);
            needs_choice = true;
          } else if ev.kind == EventKind.Ended {
            sink.on_ended();
          } else if ev.kind == EventKind.Error {
            sink.on_error(ev.text);
            return ev.text;
          }
        }
      }

      if needs_choice {
        if choice_cursor >= choice_script.size() {
          let msg = "Ran out of scripted choices before story ended";
          sink.on_error(msg);
          return msg;
        }
        let idx = choice_script[choice_cursor];
        choice_cursor = choice_cursor + 1;
        if let err ?= self.select_choice(idx) {
          sink.on_error(err);
          return err;
        }
      }
    }
    return none;
  }
}

export {
  EventKind,
  ChoiceOption,
  DialogueEvent,
  Typewriter,
  DialogueSink,
  stream_scene_beats,
  NarrativeRunner,
}
