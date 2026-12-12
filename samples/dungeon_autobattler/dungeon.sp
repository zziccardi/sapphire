/*
 * Seeded procedural branching dungeon floor DAG (FloorMap).
 */

import samples.dungeon_autobattler.rng as rng_lib;
import samples.dungeon_autobattler.types;

export {
  FloorMap,
  RoomNode,
}

// Single encounter node inside a procedural dungeon floor graph.
struct RoomNode {
  var id: int;
  var depth: int;
  var kind: types.RoomKind;
  var cleared: bool = false;
  var danger: int = 1;
}

// Four-layer directed acyclic graph of 6 to 8 rooms progressing from an entry
// combat room (depth 0) through two branching layers into a Boss (depth 3).
struct FloorMap {
  var floor_number: int;
  var start_id: int;
  var boss_id: int;
  var rooms: [RoomNode];
  var adj: [int: [int]];
}

impl FloorMap {
  // Generates a seeded branching DAG of 6 to 8 rooms ending in a Boss room.
  func __init__(floor_number: int, var rng: rng_lib.Rng) {
    // Layer 1 (2-3 rooms) and Layer 2 (2-3 rooms) yield 6 to 8 total rooms.
    let layer1_count = rng.range_int(2, 3);
    let layer2_count = rng.range_int(2, 3);

    self.floor_number = floor_number;
    self.start_id = 0;
    self.boss_id = 1 + layer1_count + layer2_count;
    self.rooms = [];
    self.adj = {};

    // Layer 0: Entry combat room.
    self._push_room(0, 0, types.RoomKind.Combat, floor_number);

    var next_id = 1;
    let layer1_ids = self._build_middle_layer(
      depth = 1,
      count = layer1_count,
      danger = floor_number,
      start_id = next_id,
      rng = rng
    );
    next_id += layer1_count;
    for room_id in layer1_ids {
      self._add_edge(0, room_id);
    }

    let layer2_ids = self._build_middle_layer(
      depth = 2,
      count = layer2_count,
      danger = floor_number + 1,
      start_id = next_id,
      rng = rng
    );
    next_id += layer2_count;

    self._connect_middle_layers(layer1_ids, layer2_ids, rng);

    // Layer 3: Final Boss room reachable from every Layer 2 node.
    self._push_room(self.boss_id, 3, types.RoomKind.Boss, floor_number + 2);
    for room_id in layer2_ids {
      self._add_edge(room_id, self.boss_id);
    }
  }

  // Chooses a room encounter type for a middle layer, guaranteeing a Shrine on
  // the first Layer 1 branch so every floor exercises live proto blessings.
  static func pick_room_kind(depth: int, idx: int,
                             var rng: rng_lib.Rng): types.RoomKind {
    if depth == 1 && idx == 0 {
      return types.RoomKind.Shrine;
    }
    let roll = rng.range_int(0, 99);
    if roll < 45 {
      return types.RoomKind.Combat;
    }
    if roll < 75 {
      return types.RoomKind.Treasure;
    }
    return types.RoomKind.Shrine;
  }

  // Appends a room node and initializes its empty adjacency list.
  var func _push_room(room_id: int, depth: int, kind: types.RoomKind,
                      danger: int) {
    self.rooms.push(RoomNode {
      id = room_id,
      depth = depth,
      kind = kind,
      cleared = false,
      danger = danger,
    });
    self.adj[room_id] = [];
  }

  // Creates `count` rooms at a given depth and returns their assigned room IDs.
  var func _build_middle_layer(depth: int, count: int, danger: int,
                               start_id: int, var rng: rng_lib.Rng): [int] {
    var ids: [int] = [];
    for idx in range(count) {
      let room_id = start_id + idx;
      let kind = FloorMap.pick_room_kind(depth, idx, rng);
      self._push_room(room_id, depth, kind, danger);
      ids.push(room_id);
    }
    return ids;
  }

  // Connects every Layer 1 room to at least one Layer 2 room (plus optional
  // cross-branch edges) and repairs any orphaned Layer 2 room so no dead ends
  // or unreachable nodes can appear in the generated DAG.
  var func _connect_middle_layers(layer1_ids: [int], layer2_ids: [int],
                                  var rng: rng_lib.Rng) {
    for idx in range(layer1_ids.size()) {
      let src_id = layer1_ids[idx];
      let primary_dst = layer2_ids[idx % layer2_ids.size()];
      self._add_edge(src_id, primary_dst);
      if layer2_ids.size() > 1 && rng.chance(50) {
        let alt_dst = layer2_ids[(idx + 1) % layer2_ids.size()];
        self._add_edge(src_id, alt_dst);
      }
    }
    for idx in range(layer2_ids.size()) {
      let dst_id = layer2_ids[idx];
      if !self._has_incoming(dst_id) {
        let src_id = layer1_ids[idx % layer1_ids.size()];
        self._add_edge(src_id, dst_id);
      }
    }
  }

  // Adds a directed edge from `from_id` to `to_id` without duplicate entries.
  var func _add_edge(from_id: int, to_id: int) {
    if var edges ?= self.adj.get(from_id) {
      if !edges.contains(to_id) {
        edges.push(to_id);
      }
    } else {
      self.adj[from_id] = [to_id];
    }
  }

  // Reports whether any room currently has a directed edge into `target_id`.
  func _has_incoming(target_id: int): bool {
    for room in self.rooms {
      if let edges ?= self.adj.get(room.id) {
        if edges.contains(target_id) {
          return true;
        }
      }
    }
    return false;
  }

  // Returns the total number of rooms on this floor.
  func room_count(): int {
    return self.rooms.size();
  }

  // Returns a copy of the room at `room_id`, or none if out of bounds.
  func get_room(room_id: int): RoomNode? {
    if room_id < 0 || room_id >= self.rooms.size() {
      return none;
    }
    return copy self.rooms[room_id];
  }

  // Returns the outgoing neighbor room IDs reachable from `room_id`.
  func next_rooms(room_id: int): [int] {
    guard let edges ?= self.adj.get(room_id) else {
      return [];
    }
    return copy edges;
  }

  // Reports whether a direct transition exists from `from_id` to `to_id`.
  func can_move(from_id: int, to_id: int): bool {
    guard let edges ?= self.adj.get(from_id) else {
      return false;
    }
    return edges.contains(to_id);
  }

  // Marks a room as cleared and returns false when `room_id` is out of bounds.
  var func mark_cleared(room_id: int): bool {
    if room_id < 0 || room_id >= self.rooms.size() {
      return false;
    }
    self.rooms[room_id].cleared = true;
    return true;
  }

  // Runs a breadth-first search from `start_id` to verify Boss reachability.
  func is_boss_reachable(): bool {
    var visited: [int: bool] = {};
    var queue: [int] = [self.start_id];
    visited[self.start_id] = true;

    var head = 0;
    while head < queue.size() {
      let current = queue[head];
      head += 1;
      if current == self.boss_id {
        return true;
      }
      guard let edges ?= self.adj.get(current) else {
        continue;
      }
      for next_id in edges {
        if !visited.contains(next_id) {
          visited[next_id] = true;
          queue.push(next_id);
        }
      }
    }
    return false;
  }
}
