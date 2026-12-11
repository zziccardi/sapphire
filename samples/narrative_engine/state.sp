// Persistent WorldState and Arena-scoped proto StateLayer with CoW isolation.

import samples.narrative_engine.ast;

// @arena_safe allows both stack structs (WorldState) and Arena-backed proto
// instances (StateLayer) to implement StateReader polymorphically.
@arena_safe
trait StateReader {
  func get_value(name: String): ast.StoryValue?;

  func has_var(name: String): bool {
    if let _ ?= self.get_value(name) {
      return true;
    }
    return false;
  }

  func get_int_or(name: String, fallback: int): int {
    if let v ?= self.get_value(name) {
      if v.kind == ast.ValueKind.Int {
        return v.int_val;
      }
    }
    return fallback;
  }

  func get_bool_or(name: String, fallback: bool): bool {
    if let v ?= self.get_value(name) {
      if v.kind == ast.ValueKind.Bool {
        return v.bool_val;
      }
    }
    return fallback;
  }

  func get_string_or(name: String, fallback: String): String {
    if let v ?= self.get_value(name) {
      if v.kind == ast.ValueKind.Str {
        return v.str_val;
      }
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
  func __init__() {
    self.vars = {};
    self.var_order = [];
    self.visit_counts = {};
  }

  static func from_graph(graph: SharedRef<ast.StoryGraph>): WorldState {
    var world = WorldState();
    for name in graph.init_var_order {
      if let v ?= graph.init_vars.get(name) {
        world.define_var(name, v);
      }
    }
    return world;
  }

  var func define_var(name: String, val: ast.StoryValue) {
    if !self.vars.contains(name) {
      self.var_order.push(name);
    }
    self.vars[name] = copy val;
  }

  // Updates an existing variable in place via `if var ?= map.get(k)`,
  // enforcing type compatibility and returning an error string on mismatch.
  var func apply_set(name: String, val: ast.StoryValue): String? {
    if var existing ?= self.vars.get(name) {
      if existing.kind != val.kind {
        return f"Type mismatch assigning to '{name}'";
      }
      existing.int_val = val.int_val;
      existing.bool_val = val.bool_val;
      existing.str_val = val.str_val;
      return none;
    }
    return f"Unknown world variable '{name}'";
  }

  var func record_visit(scene_id: String): int {
    if var count ?= self.visit_counts.get(scene_id) {
      count = count + 1;
      return count;
    }
    self.visit_counts[scene_id] = 1;
    return 1;
  }

  func get_visit_count(scene_id: String): int {
    return self.visit_counts.get(scene_id) ?? 0;
  }

  func var_names(): [String] {
    return copy self.var_order;
  }
}

impl StateReader for WorldState {
  func get_value(name: String): ast.StoryValue? {
    if let v ?= self.vars.get(name) {
      return copy v;
    }
    return none;
  }
}

// Arena-allocated prototypal state layer for World -> Region -> Scene
// Copy-on-Write shadowing. Cloned layers inherit parent maps until mutated.
proto StateLayer {
  var scope_name: String = "world";
  var mood: String = "neutral";
  var vars: [String: ast.StoryValue] = {};
}

impl StateLayer {
  static func from_world(world: WorldState, var arena: Arena): StateLayer {
    var layer = StateLayer {
      scope_name = "world",
      mood = "neutral",
      vars = {},
    } in arena;
    for name in world.var_order {
      if let v ?= world.vars.get(name) {
        layer.set_local(name, v);
      }
    }
    return layer;
  }

  var func set_local(name: String, val: ast.StoryValue) {
    self.vars[name] = copy val;
    if name == "mood" && val.kind == ast.ValueKind.Str {
      self.mood = val.str_val;
    }
  }
}

impl StateReader for StateLayer {
  func get_value(name: String): ast.StoryValue? {
    if let v ?= self.vars.get(name) {
      return copy v;
    }
    return none;
  }
}

export {
  StateReader,
  WorldState,
  StateLayer,
}
