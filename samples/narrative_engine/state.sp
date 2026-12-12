/*
 * Persistent WorldState and Arena-scoped proto StateLayer with CoW isolation.
 */

import samples.narrative_engine.ast;

export {
  StateLayer,
  StateReader,
  WorldState,
}

// @arena_safe allows both stack structs (WorldState) and Arena-backed proto
// instances (StateLayer) to implement StateReader polymorphically.
@arena_safe
trait StateReader {
  func get_value(name: String): ast.StoryValue?;

  // Reports whether a variable with `name` exists in this state scope.
  func has_var(name: String): bool {
    if let _ ?= self.get_value(name) {
      return true;
    }
    return false;
  }

  // Reads an integer variable or returns `fallback` if missing or wrong type.
  func get_int_or(name: String, fallback: int): int {
    if let val ?= self.get_value(name); val.kind == ast.ValueKind.Int {
      return val.int_val;
    }
    return fallback;
  }

  // Reads a boolean variable or returns `fallback` if missing or wrong type.
  func get_bool_or(name: String, fallback: bool): bool {
    if let val ?= self.get_value(name); val.kind == ast.ValueKind.Bool {
      return val.bool_val;
    }
    return fallback;
  }

  // Reads a string variable or returns `fallback` if missing or wrong type.
  func get_string_or(name: String, fallback: String): String {
    if let val ?= self.get_value(name); val.kind == ast.ValueKind.Str {
      return val.str_val;
    }
    return fallback;
  }
}

// Persistent world state across scenes (construction-contract encapsulated).
struct WorldState {
  var vars: [String: ast.StoryValue];
  var var_order: [String];
  var visit_counts: [String: int];
}

impl WorldState {
  // Initializes an empty persistent WorldState.
  func __init__() {
    self.vars = {};
    self.var_order = [];
    self.visit_counts = {};
  }

  // Seeds a WorldState from a StoryGraph's `@init` variable declarations.
  static func from_graph(graph: SharedRef<ast.StoryGraph>): WorldState {
    var world = WorldState();
    for name in graph.init_var_order {
      if let val ?= graph.init_vars.get(name) {
        world.define_var(name, val);
      }
    }
    return world;
  }

  // Defines or overwrites a world variable while tracking declaration order.
  var func define_var(name: String, value: ast.StoryValue) {
    if !self.vars.contains(name) {
      self.var_order.push(name);
    }
    self.vars[name] = copy value;
  }

  // Updates an existing variable in place via `if var ?= map.get(k)`,
  // enforcing type compatibility and returning an error string on mismatch.
  var func apply_set(name: String, value: ast.StoryValue): String? {
    if var existing ?= self.vars.get(name) {
      if existing.kind != value.kind {
        return f"Type mismatch assigning to '{name}'";
      }
      existing.int_val = value.int_val;
      existing.bool_val = value.bool_val;
      existing.str_val = value.str_val;
      return none;
    }
    return f"Unknown world variable '{name}'";
  }

  // Increments and returns how many times `scene_id` has been entered.
  var func record_visit(scene_id: String): int {
    if var count ?= self.visit_counts.get(scene_id) {
      count += 1;
      return count;
    }
    self.visit_counts[scene_id] = 1;
    return 1;
  }

  // Returns how many times `scene_id` has been entered (0 if never visited).
  func get_visit_count(scene_id: String): int {
    return self.visit_counts.get(scene_id) ?? 0;
  }

  // Returns a copy of declared world variable names in declaration order.
  func var_names(): [String] {
    return copy self.var_order;
  }
}

impl StateReader for WorldState {
  func get_value(name: String): ast.StoryValue? {
    if let val ?= self.vars.get(name) {
      return copy val;
    }
    return none;
  }
}

// Arena-allocated prototypal state layer for World -> Scene Copy-on-Write
// shadowing. Cloned layers inherit parent maps until mutated via `set_local`.
proto StateLayer {
  var scope_name: String = "world";
  var mood: String = "neutral";
  var vars: [String: ast.StoryValue] = {};
}

impl StateLayer {
  // Allocates a base StateLayer in `arena` populated from persistent `world`.
  static func from_world(world: WorldState, var arena: Arena): StateLayer {
    var layer = StateLayer {
      scope_name = "world",
      mood = "neutral",
      vars = {},
    } in arena;
    for name in world.var_order {
      if let val ?= world.vars.get(name) {
        layer.set_local(name, val);
      }
    }
    return layer;
  }

  // Writes a scene-local variable into this layer (triggering Copy-on-Write
  // on cloned layers without mutating the parent layer) and mirrors `mood`.
  var func set_local(name: String, value: ast.StoryValue) {
    self.vars[name] = copy value;
    if name == "mood" && value.kind == ast.ValueKind.Str {
      self.mood = value.str_val;
    }
  }
}

impl StateReader for StateLayer {
  func get_value(name: String): ast.StoryValue? {
    if let val ?= self.vars.get(name) {
      return copy val;
    }
    return none;
  }
}
