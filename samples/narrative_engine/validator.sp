/*
 * Static graph validator and WeakRef-backed validation cache for StoryGraph.
 */

import samples.narrative_engine.ast;

export {
  ValidationCache,
  has_errors,
  validate,
}

// WeakRef-backed validation cache demonstrating non-owning graph observation
// so cached results never keep an obsolete StoryGraph alive.
struct ValidationCache {
  var graph_ref: WeakRef<ast.StoryGraph>?;
  var cached_diags: [ast.Diagnostic];
  var cached_entry: String;
  var cached_count: int;
  var runs: int;
}

impl ValidationCache {
  // Initializes an empty validation cache with zero completed runs.
  func __init__() {
    self.graph_ref = none;
    self.cached_diags = [];
    self.cached_entry = "";
    self.cached_count = 0;
    self.runs = 0;
  }

  // Reports whether the previously validated StoryGraph is still live.
  func is_graph_alive(): bool {
    guard let weak_ref ?= self.graph_ref else {
      return false;
    }
    if let _ ?= weak_ref.upgrade() {
      return true;
    }
    return false;
  }

  // Returns cached diagnostics when the observed SharedRef is still alive and
  // matches the cached graph metadata; otherwise validates and refreshes cache.
  var func validate_cached(
      graph: SharedRef<ast.StoryGraph>): [ast.Diagnostic] {
    if let weak_ref ?= self.graph_ref; let live ?= weak_ref.upgrade() {
      if live.entry_scene == graph.entry_scene &&
          live.scene_count() == graph.scene_count() &&
          self.cached_entry == graph.entry_scene &&
          self.cached_count == graph.scene_count() {
        return copy self.cached_diags;
      }
    }
    let fresh = validate(graph);
    self.graph_ref = graph.downgrade();
    self.cached_diags = copy fresh;
    self.cached_entry = graph.entry_scene;
    self.cached_count = graph.scene_count();
    self.runs += 1;
    return fresh;
  }
}

// Runs static integrity checks on a compiled StoryGraph: entry presence,
// dangling jump/choice targets, undeclared variables, and reachability BFS.
func validate(graph: SharedRef<ast.StoryGraph>): [ast.Diagnostic] {
  var diags: [ast.Diagnostic] = [];

  if graph.entry_scene.empty() || !graph.has_scene(graph.entry_scene) {
    diags.push(_make_diag(
      ast.DiagnosticSeverity.Error,
      0,
      "Story has no valid entry scene"
    ));
    return diags;
  }

  for scene_id in graph.scene_order {
    if let scene ?= graph.scenes.get(scene_id) {
      _validate_scene(graph, scene, diags);
    }
  }

  let reachable = _find_reachable_scenes(graph);
  _report_unreachable_scenes(graph, reachable, diags);
  return diags;
}

// Returns true when any diagnostic in `diags` is an Error (ignoring Warnings).
func has_errors(diags: [ast.Diagnostic]): bool {
  for diag in diags {
    if diag.severity == ast.DiagnosticSeverity.Error {
      return true;
    }
  }
  return false;
}

// Constructs a Diagnostic record with the specified severity and source line.
func _make_diag(severity: ast.DiagnosticSeverity, line: int,
                msg: String): ast.Diagnostic {
  return ast.Diagnostic { severity = severity, line = line, message = msg };
}

// Extracts `{var_name}` interpolation references from dialogue text.
func _extract_interpolations(text: String, var out: [String]) {
  var pos = 0;
  while pos < text.size() {
    guard let open_brace ?= text.find("{", pos) else {
      break;
    }
    guard let close_brace ?= text.find("}", open_brace + 1) else {
      break;
    }
    let name = text.slice(open_brace + 1, close_brace).strip();
    if !name.empty() {
      out.push(name);
    }
    pos = close_brace + 1;
  }
}

// Reports an error for every variable in `names` missing from both `@init`
// world declarations and preceding `@local` declarations in the current scene.
func _check_declared_vars(graph: SharedRef<ast.StoryGraph>,
                          local_vars: [String: bool], names: [String],
                          line: int, context: String,
                          var diags: [ast.Diagnostic]) {
  for var_name in names {
    if !graph.has_init_var(var_name) && !local_vars.contains(var_name) {
      diags.push(_make_diag(
        ast.DiagnosticSeverity.Error,
        line,
        f"Undeclared variable '{var_name}' in {context}"
      ));
    }
  }
}

// Validates all steps and outgoing choices inside a single SceneNode.
func _validate_scene(graph: SharedRef<ast.StoryGraph>, scene: ast.SceneNode,
                     var diags: [ast.Diagnostic]) {
  var local_vars: [String: bool] = {};

  for step in scene.steps {
    if step.kind == ast.StepKind.LocalSet {
      local_vars[step.var_name] = true;
    } else if step.kind == ast.StepKind.WorldSet {
      if !graph.has_init_var(step.var_name) {
        diags.push(_make_diag(
          ast.DiagnosticSeverity.Error,
          step.line,
          f"Undeclared world variable '{step.var_name}' in @set"
        ));
      }
    } else if step.kind == ast.StepKind.Jump {
      if step.target != "END" && !graph.has_scene(step.target) {
        diags.push(_make_diag(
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
        _check_declared_vars(
          graph, local_vars, refs, step.line, "condition", diags
        );
      }
      var interp_vars: [String] = [];
      _extract_interpolations(step.text, interp_vars);
      _check_declared_vars(
        graph, local_vars, interp_vars, step.line,
        "dialogue interpolation", diags
      );
    }
  }

  for choice in scene.choices {
    if choice.target != "END" && !graph.has_scene(choice.target) {
      diags.push(_make_diag(
        ast.DiagnosticSeverity.Error,
        choice.line,
        f"Dangling choice target '{choice.target}'"
      ));
    }
    if let cond ?= choice.condition {
      var refs: [String] = [];
      cond.collect_vars(refs);
      _check_declared_vars(
        graph, local_vars, refs, choice.line, "choice condition", diags
      );
    }
  }
}

// Computes the set of scene IDs reachable via jumps or choices from entry.
func _find_reachable_scenes(
    graph: SharedRef<ast.StoryGraph>): [String: bool] {
  var visited: [String: bool] = {};
  var queue: [String] = [graph.entry_scene];
  visited[graph.entry_scene] = true;
  var head = 0;

  while head < queue.size() {
    let current_id = queue[head];
    head += 1;
    guard let scene ?= graph.scenes.get(current_id) else {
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

  return visited;
}

// Emits a Warning diagnostic for every declared scene not visited by the BFS.
func _report_unreachable_scenes(graph: SharedRef<ast.StoryGraph>,
                                reachable: [String: bool],
                                var diags: [ast.Diagnostic]) {
  for scene_id in graph.scene_order {
    if !reachable.contains(scene_id) {
      var line_num = 0;
      if let scene ?= graph.scenes.get(scene_id) {
        line_num = scene.line;
      }
      diags.push(_make_diag(
        ast.DiagnosticSeverity.Warning,
        line_num,
        f"Unreachable scene '{scene_id}'"
      ));
    }
  }
}
