/*
 * Generic 6x4 tactical SpatialGrid<T> with monomorphized impl methods,
 * in-place row mutation via `if var`, and NLL-checked repositioning.
 */

import samples.dungeon_autobattler.types as types;

export {
  DEFAULT_WIDTH,
  DEFAULT_HEIGHT,
  UnitRef,
  SpatialGrid,
  BattleBoard,
  create_int_grid,
  create_unit_grid,
}

let DEFAULT_WIDTH: int = 6;
let DEFAULT_HEIGHT: int = 4;

struct UnitRef {
  var unit_id: int;
  var team: int;
}

struct SpatialGrid<T> {
  var width: int;
  var height: int;
  var rows: [int: [int: T]];
}

impl SpatialGrid<T> {
  func __init__(width: int = DEFAULT_WIDTH,
                height: int = DEFAULT_HEIGHT) {
    self.width = width;
    self.height = height;
    self.rows = {};
  }

  func in_bounds(x: int, y: int): bool {
    return x >= 0 && x < self.width && y >= 0 && y < self.height;
  }

  func is_occupied(x: int, y: int): bool {
    if !self.in_bounds(x, y) {
      return false;
    }
    if let row ?= self.rows.get(y) {
      return row.contains(x);
    }
    return false;
  }

  func get_at(x: int, y: int): T? {
    if !self.in_bounds(x, y) {
      return none;
    }
    if let row ?= self.rows.get(y) {
      if let val ?= row.get(x) {
        return copy val;
      }
    }
    return none;
  }

  var func set_at(x: int, y: int, val: T): bool {
    if !self.in_bounds(x, y) {
      return false;
    }
    if var row ?= self.rows.get(y) {
      row[x] = copy val;
    } else {
      self.rows[y] = { x: copy val };
    }
    return true;
  }

  var func clear_at(x: int, y: int): bool {
    if !self.in_bounds(x, y) {
      return false;
    }
    var removed = false;
    var row_empty = false;
    if var row ?= self.rows.get(y) {
      if row.contains(x) {
        row.remove(x);
        removed = true;
        row_empty = row.empty();
      }
    }
    if row_empty {
      self.rows.remove(y);
    }
    return removed;
  }

  // Moves an occupant from (from_x, from_y) to an unoccupied (to_x, to_y).
  // Rejects out-of-bounds, empty source, or occupied destination cells.
  var func move_entry(from_x: int, from_y: int,
                      to_x: int, to_y: int): bool {
    if !self.in_bounds(from_x, from_y) || !self.in_bounds(to_x, to_y) {
      return false;
    }
    if from_x == to_x && from_y == to_y {
      return self.is_occupied(from_x, from_y);
    }
    if self.is_occupied(to_x, to_y) {
      return false;
    }
    guard let entry ?= self.get_at(from_x, from_y) else {
      return false;
    }
    self.clear_at(from_x, from_y);
    return self.set_at(to_x, to_y, entry);
  }

  func count_occupied(): int {
    var total = 0;
    for y in range(0, self.height) {
      if let row ?= self.rows.get(y) {
        total += row.size();
      }
    }
    return total;
  }

  func occupied_coords(): [types.Coord] {
    var out: [types.Coord] = [];
    for y in range(0, self.height) {
      if let row ?= self.rows.get(y) {
        for x in range(0, self.width) {
          if row.contains(x) {
            out.push(types.Coord { x = x, y = y });
          }
        }
      }
    }
    return out;
  }

  func nearest_occupied(origin: types.Coord, exclude_x: int = -1,
                        exclude_y: int = -1): types.Coord? {
    var best_dist = 999999;
    var best_coord: types.Coord? = none;
    for y in range(0, self.height) {
      if let row ?= self.rows.get(y) {
        for x in range(0, self.width) {
          if !row.contains(x) {
            continue;
          }
          if x == exclude_x && y == exclude_y {
            continue;
          }
          let candidate = types.Coord { x = x, y = y };
          let d = origin.manhattan_distance(candidate);
          if d < best_dist {
            best_dist = d;
            best_coord = candidate;
          }
        }
      }
    }
    return best_coord;
  }
}

func create_int_grid(width: int = DEFAULT_WIDTH,
                     height: int = DEFAULT_HEIGHT):
    SpatialGrid<int> {
  return SpatialGrid<int>(width, height);
}

func create_unit_grid(width: int = DEFAULT_WIDTH,
                      height: int = DEFAULT_HEIGHT):
    SpatialGrid<UnitRef> {
  return SpatialGrid<UnitRef>(width, height);
}

// Concrete non-generic wrapper around SpatialGrid<UnitRef> for cross-module
// struct fields (works around cross-module generic impl monomorphization).
struct BattleBoard {
  var grid: SpatialGrid<UnitRef>;
}

impl BattleBoard {
  func __init__(width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT) {
    self.grid = SpatialGrid<UnitRef>(width, height);
  }

  func width(): int {
    return self.grid.width;
  }

  func height(): int {
    return self.grid.height;
  }

  func in_bounds(x: int, y: int): bool {
    return self.grid.in_bounds(x, y);
  }

  func is_occupied(x: int, y: int): bool {
    return self.grid.is_occupied(x, y);
  }

  func get_at(x: int, y: int): UnitRef? {
    return self.grid.get_at(x, y);
  }

  var func set_at(x: int, y: int, val: UnitRef): bool {
    return self.grid.set_at(x, y, val);
  }

  var func clear_at(x: int, y: int): bool {
    return self.grid.clear_at(x, y);
  }

  var func move_entry(from_x: int, from_y: int,
                      to_x: int, to_y: int): bool {
    return self.grid.move_entry(from_x, from_y, to_x, to_y);
  }

  func count_occupied(): int {
    return self.grid.count_occupied();
  }
}
