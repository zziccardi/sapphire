/*
 * Helper module for testing cross-module generic struct/impl monomorphization
 * and `static let` constants on generic struct templates.
 */

export {
  Cell,
  PlainBox,
}

struct Cell<T> {
  static let DEFAULT_SCALE: int = 10;

  var value: T;
  var scale: int;
}

impl Cell<T> {
  func __init__(value: T, scale: int = Cell.DEFAULT_SCALE) {
    self.value = copy value;
    self.scale = scale;
  }

  func get_value(): T {
    return copy self.value;
  }

  var func set_value(next_val: T) {
    self.value = copy next_val;
  }

  func get_scale(): int {
    return self.scale;
  }
}

struct PlainBox<T> {
  var item: T;
}
