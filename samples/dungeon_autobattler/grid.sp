/*
 * Generic 6x4 tactical SpatialGrid<T> with monomorphized impl methods,
 * in-place row mutation via `if var`, and NLL-checked repositioning.
 */

import samples.dungeon_autobattler.types;

export {
  SpatialGrid,
  UnitRef,
}

// Lightweight occupant token stored in SpatialGrid<UnitRef> cells to identify
// units on the tactical combat board.
struct UnitRef {
  var unit_id: int;
  var team: int;
}

// Sparse 2D grid parameterized over occupant type T, storing only non-empty
// rows to minimize allocation and keep lookups deterministic.
struct SpatialGrid<T> {
  static let DEFAULT_WIDTH: int = 6;
  static let DEFAULT_HEIGHT: int = 4;

  var width: int;
  var height: int;
  var rows: [int: [int: T]];
}

impl SpatialGrid<T> {
  // Creates an empty spatial grid with the given dimensions.
  func __init__(width: int = SpatialGrid.DEFAULT_WIDTH,
                height: int = SpatialGrid.DEFAULT_HEIGHT) {
    self.width = width;
    self.height = height;
    self.rows = {};
  }

  // Reports whether (col, row) lies within [0, width) x [0, height).
  func in_bounds(col: int, row: int): bool {
    return col >= 0 && col < self.width && row >= 0 && row < self.height;
  }

  // Reports whether an occupant is currently stored at (col, row).
  func is_occupied(col: int, row: int): bool {
    if !self.in_bounds(col, row) {
      return false;
    }
    if let grid_row ?= self.rows.get(row) {
      return grid_row.contains(col);
    }
    return false;
  }

  // Returns a copy of the occupant at (col, row), or none if empty/invalid.
  func get_at(col: int, row: int): T? {
    if !self.in_bounds(col, row) {
      return none;
    }
    if let grid_row ?= self.rows.get(row); let value ?= grid_row.get(col) {
      return copy value;
    }
    return none;
  }

  // Places an occupant at (col, row), mutating existing row maps in place via
  // `if var` to avoid cloning the entire row on every write.
  var func set_at(col: int, row: int, value: T): bool {
    if !self.in_bounds(col, row) {
      return false;
    }
    if var grid_row ?= self.rows.get(row) {
      grid_row[col] = copy value;
    } else {
      self.rows[row] = { col: copy value };
    }
    return true;
  }

  // Removes the occupant at (col, row) and prunes the row map if it becomes
  // empty. Captures `is_row_empty` before leaving `if var` because the outer
  // `self.rows` map stays frozen while `grid_row` is borrowed.
  var func clear_at(col: int, row: int): bool {
    if !self.in_bounds(col, row) {
      return false;
    }
    var removed = false;
    var is_row_empty = false;
    if var grid_row ?= self.rows.get(row) {
      if grid_row.contains(col) {
        grid_row.remove(col);
        removed = true;
        is_row_empty = grid_row.empty();
      }
    }
    if is_row_empty {
      self.rows.remove(row);
    }
    return removed;
  }

  // Moves an occupant from (from_col, from_row) to an unoccupied destination.
  // Rejects out-of-bounds coordinates, empty sources, or occupied destinations.
  var func move_entry(from_col: int, from_row: int,
                      to_col: int, to_row: int): bool {
    if !self.in_bounds(from_col, from_row) || !self.in_bounds(to_col, to_row) {
      return false;
    }
    if from_col == to_col && from_row == to_row {
      return self.is_occupied(from_col, from_row);
    }
    if self.is_occupied(to_col, to_row) {
      return false;
    }
    guard let entry ?= self.get_at(from_col, from_row) else {
      return false;
    }
    self.clear_at(from_col, from_row);
    return self.set_at(to_col, to_row, entry);
  }

  // Counts total occupied tiles across all rows.
  func count_occupied(): int {
    var total = 0;
    for row_idx in range(self.height) {
      if let grid_row ?= self.rows.get(row_idx) {
        total += grid_row.size();
      }
    }
    return total;
  }

  // Returns all occupied coordinates in deterministic row-major order.
  func occupied_coords(): [types.Coord] {
    var coords: [types.Coord] = [];
    for row_idx in range(self.height) {
      if let grid_row ?= self.rows.get(row_idx) {
        for col_idx in range(self.width) {
          if grid_row.contains(col_idx) {
            coords.push(types.Coord { col = col_idx, row = row_idx });
          }
        }
      }
    }
    return coords;
  }

  // Finds the nearest occupied tile to `origin` by Manhattan distance,
  // optionally ignoring a single excluded coordinate (e.g. the caller's tile).
  func nearest_occupied(origin: types.Coord, exclude_col: int = -1,
                        exclude_row: int = -1): types.Coord? {
    var best_dist = 999999;
    var best_coord: types.Coord?;
    for row_idx in range(self.height) {
      if let grid_row ?= self.rows.get(row_idx) {
        for col_idx in range(self.width) {
          if !grid_row.contains(col_idx) {
            continue;
          }
          if col_idx == exclude_col && row_idx == exclude_row {
            continue;
          }
          let candidate = types.Coord { col = col_idx, row = row_idx };
          let dist = origin.manhattan_distance(candidate);
          if dist < best_dist {
            best_dist = dist;
            best_coord = candidate;
          }
        }
      }
    }
    return best_coord;
  }
}
