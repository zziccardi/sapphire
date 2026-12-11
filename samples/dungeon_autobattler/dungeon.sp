/*
 * Seeded procedural branching dungeon floor DAG (FloorMap).
 */

import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.rng as rng_mod;

export {
  RoomNode,
  FloorMap,
}

struct RoomNode {
  var id: int;
  var depth: int;
  var kind: types.RoomKind;
  var cleared: bool = false;
  var danger: int = 1;
}

struct FloorMap {
  var floor_number: int;
  var start_id: int;
  var boss_id: int;
  var rooms: [RoomNode];
  var adj: [int: [int]];
}

impl FloorMap {
  // Generates a seeded branching DAG of 6 to 8 rooms ending in a Boss room.
  func __init__(floor_number: int, var rng: rng_mod.Rng) {
    self.floor_number = floor_number;
    self.start_id = 0;
    self.rooms = [];
    self.adj = {};

    // Layer 0: Entry combat room.
    self.rooms.push(RoomNode {
      id = 0,
      depth = 0,
      kind = types.RoomKind.Combat,
      cleared = false,
      danger = floor_number,
    });
    self.adj[0] = [];

    // Layer 1 (2-3 rooms) and Layer 2 (2-3 rooms) => 6 to 8 total rooms.
    let layer1_count = rng.range_int(2, 3);
    let layer2_count = rng.range_int(2, 3);

    var next_id = 1;
    var layer1_ids: [int] = [];
    for i in range(0, layer1_count) {
      let kind = FloorMap.pick_room_kind(1, i, rng);
      self.rooms.push(RoomNode {
        id = next_id,
        depth = 1,
        kind = kind,
        cleared = false,
        danger = floor_number,
      });
      self.adj[next_id] = [];
      layer1_ids.push(next_id);
      self._add_edge(0, next_id);
      next_id += 1;
    }

    var layer2_ids: [int] = [];
    for i in range(0, layer2_count) {
      let kind = FloorMap.pick_room_kind(2, i, rng);
      self.rooms.push(RoomNode {
        id = next_id,
        depth = 2,
        kind = kind,
        cleared = false,
        danger = floor_number + 1,
      });
      self.adj[next_id] = [];
      layer2_ids.push(next_id);
      next_id += 1;
    }

    // Ensure every layer 1 room has an outgoing edge and every layer 2 room
    // has an incoming edge, plus deterministic cross-branch links.
    for i in range(0, layer1_ids.size()) {
      let src = layer1_ids[i];
      let primary = layer2_ids[i % layer2_ids.size()];
      self._add_edge(src, primary);
      if layer2_ids.size() > 1 && rng.chance(50) {
        let alt = layer2_ids[(i + 1) % layer2_ids.size()];
        self._add_edge(src, alt);
      }
    }
    for j in range(0, layer2_ids.size()) {
      let dst = layer2_ids[j];
      if !self._has_incoming(dst) {
        let src = layer1_ids[j % layer1_ids.size()];
        self._add_edge(src, dst);
      }
    }

    // Layer 3: Boss room.
    self.boss_id = next_id;
    self.rooms.push(RoomNode {
      id = self.boss_id,
      depth = 3,
      kind = types.RoomKind.Boss,
      cleared = false,
      danger = floor_number + 2,
    });
    self.adj[self.boss_id] = [];

    for i in range(0, layer2_ids.size()) {
      self._add_edge(layer2_ids[i], self.boss_id);
    }
  }

  static func pick_room_kind(depth: int, idx: int,
                             var rng: rng_mod.Rng): types.RoomKind {
    // Guarantee variety on middle layers: at least one shrine/treasure chance.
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

  var func _add_edge(from_id: int, to_id: int) {
    if var edges ?= self.adj.get(from_id) {
      if !edges.contains(to_id) {
        edges.push(to_id);
      }
    } else {
      self.adj[from_id] = [to_id];
    }
  }

  func _has_incoming(target_id: int): bool {
    for i in range(0, self.rooms.size()) {
      let rid = self.rooms[i].id;
      if let edges ?= self.adj.get(rid) {
        if edges.contains(target_id) {
          return true;
        }
      }
    }
    return false;
  }

  func room_count(): int {
    return self.rooms.size();
  }

  func get_room(room_id: int): RoomNode? {
    if room_id < 0 || room_id >= self.rooms.size() {
      return none;
    }
    return copy self.rooms[room_id];
  }

  func next_rooms(room_id: int): [int] {
    guard let edges ?= self.adj.get(room_id) else {
      return [];
    }
    return copy edges;
  }

  func can_move(from_id: int, to_id: int): bool {
    guard let edges ?= self.adj.get(from_id) else {
      return false;
    }
    return edges.contains(to_id);
  }

  var func mark_cleared(room_id: int): bool {
    if room_id < 0 || room_id >= self.rooms.size() {
      return false;
    }
    self.rooms[room_id].cleared = true;
    return true;
  }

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
      for i in range(0, edges.size()) {
        let nxt = edges[i];
        if !visited.contains(nxt) {
          visited[nxt] = true;
          queue.push(nxt);
        }
      }
    }
    return false;
  }
}
