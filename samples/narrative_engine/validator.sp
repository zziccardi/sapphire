// Static graph validator and WeakRef-backed validation cache for StoryGraph.

import samples.narrative_engine.ast;

func make_diag(sev: ast.DiagnosticSeverity, line: int,
               msg: String): ast.Diagnostic {
  return ast.Diagnostic { severity = sev, line = line, message = msg };
}

// Extracts `{var_name}` interpolation references from dialogue text.
func extract_interpolations(text: String, var out: [String]) {
  var pos = 0;
  while pos < text.size() {
    guard let open_b ?= text.find("{", pos) else {
      break;
    }
    guard let close_b ?= text.find("}", open_b + 1) else {
      break;
    }
    let name = text.slice(open_b + 1, close_b).strip();
    if !name.empty() {
      out.push(name);
    }
    pos = close_b + 1;
  }
}

func validate(graph: SharedRef<ast.StoryGraph>): [ast.Diagnostic] {
  var diags: [ast.Diagnostic] = [];

  // 1. Entry scene presence.
  if graph.entry_scene.empty() || !graph.has_scene(graph.entry_scene) {
    diags.push(make_diag(
      ast.DiagnosticSeverity.Error,
      0,
      "Story has no valid entry scene"
    ));
    return diags;
  }

  // 2. Per-scene checks: dangling jumps & undeclared variable references.
  for scene_id in graph.scene_order {
    guard let scene ?= graph.scenes.get(scene_id) else {
      continue;
    }
    var local_vars: [String: bool] = {};

    for step in scene.steps {
      if step.kind == ast.StepKind.LocalSet {
        local_vars[step.var_name] = true;
      } else if step.kind == ast.StepKind.WorldSet {
        if !graph.has_init_var(step.var_name) {
          diags.push(make_diag(
            ast.DiagnosticSeverity.Error,
            step.line,
            f"Undeclared world variable '{step.var_name}' in @set"
          ));
        }
      } else if step.kind == ast.StepKind.Jump {
        if step.target != "END" && !graph.has_scene(step.target) {
          diags.push(make_diag(
            ast.DiagnosticSeverity.Error,
            step.line,
            f"Dangling jump target '{step.target}'"
          ));
        }
      } else if step.kind == ast.StepKind.Say ||
          step.kind == ast.StepKind.CondSay {
        if let cond ?= step.condition {
          var refs: [String] = [];
          cond.collect_vars(refs);
          for vname in refs {
            if !graph.has_init_var(vname) && !local_vars.contains(vname) {
              diags.push(make_diag(
                ast.DiagnosticSeverity.Error,
                step.line,
                f"Undeclared variable '{vname}' in condition"
              ));
            }
          }
        }
        var interp_vars: [String] = [];
        extract_interpolations(step.text, interp_vars);
        for vname in interp_vars {
          if !graph.has_init_var(vname) && !local_vars.contains(vname) {
            diags.push(make_diag(
              ast.DiagnosticSeverity.Error,
              step.line,
              f"Undeclared variable '{vname}' in dialogue interpolation"
            ));
          }
        }
      }
    }

    for choice in scene.choices {
      if choice.target != "END" && !graph.has_scene(choice.target) {
        diags.push(make_diag(
          ast.DiagnosticSeverity.Error,
          choice.line,
          f"Dangling choice target '{choice.target}'"
        ));
      }
      if let cond ?= choice.condition {
        var refs: [String] = [];
        cond.collect_vars(refs);
        for vname in refs {
          if !graph.has_init_var(vname) && !local_vars.contains(vname) {
            diags.push(make_diag(
              ast.DiagnosticSeverity.Error,
              choice.line,
              f"Undeclared variable '{vname}' in choice condition"
            ));
          }
        }
      }
    }
  }

  // 3. Reachability BFS from entry_scene.
  var visited: [String: bool] = {};
  var queue: [String] = [graph.entry_scene];
  visited[graph.entry_scene] = true;
  var head = 0;

  while head < queue.size() {
    let cur_id = queue[head];
    head = head + 1;
    guard let scene ?= graph.scenes.get(cur_id) else {
      continue;
    }
    for step in scene.steps {
      if step.kind == ast.StepKind.Jump && step.target != "END" {
        if graph.has_scene(step.target) && !visited.contains(step.target) {
          visited[step.target] = true;
          queue.push(step.target);
        }
      }
    }
    for choice in scene.choices {
      if choice.target != "END" {
        if graph.has_scene(choice.target) && !visited.contains(choice.target) {
          visited[choice.target] = true;
          queue.push(choice.target);
        }
      }
    }
  }

  for scene_id in graph.scene_order {
    if !visited.contains(scene_id) {
      var line_num = 0;
      if let scene ?= graph.scenes.get(scene_id) {
        line_num = scene.line;
      }
      diags.push(make_diag(
        ast.DiagnosticSeverity.Warning,
        line_num,
        f"Unreachable scene '{scene_id}'"
      ));
    }
  }

  return diags;
}

func has_errors(diags: [ast.Diagnostic]): bool {
  for d in diags {
    if d.severity == ast.DiagnosticSeverity.Error {
      return true;
    }
  }
  return false;
}

// WeakRef-backed validation cache demonstrating non-owning graph observation.
struct ValidationCache {
  var graph_ref: WeakRef<ast.StoryGraph>?;
  var cached_diags: [ast.Diagnostic];
  var cached_entry: String;
  var cached_count: int;
  var runs: int;
}

impl ValidationCache {
  func __init__() {
    self.graph_ref = none;
    self.cached_diags = [];
    self.cached_entry = "";
    self.cached_count = 0;
    self.runs = 0;
  }

  func is_graph_alive(): bool {
    guard let weak_ref ?= self.graph_ref else {
      return false;
    }
    if let _ ?= weak_ref.upgrade() {
      return true;
    }
    return false;
  }

  var func validate_cached(
      graph: SharedRef<ast.StoryGraph>): [ast.Diagnostic] {
    if let weak_ref ?= self.graph_ref {
      if let live ?= weak_ref.upgrade() {
        if live.entry_scene == graph.entry_scene &&
            live.scene_count() == graph.scene_count() &&
            self.cached_entry == graph.entry_scene &&
            self.cached_count == graph.scene_count() {
          return copy self.cached_diags;
        }
      }
    }
    let fresh = validate(graph);
    self.graph_ref = graph.downgrade();
    self.cached_diags = copy fresh;
    self.cached_entry = graph.entry_scene;
    self.cached_count = graph.scene_count();
    self.runs = self.runs + 1;
    return fresh;
  }
}

export {
  validate,
  has_errors,
  ValidationCache,
}
