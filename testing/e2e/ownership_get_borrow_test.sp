// Cross-backend E2E tests for `.get()` scoped local borrows, `??` value-copy
// isolation parity, NLL read-before-remove, and optional-array in-place calls.

struct Fighter {
  var hp: int;
}

impl Fighter {
  var func boost(amount: int) {
    self.hp += amount;
  }
}

@test
func test_get_scoped_borrow_mutates_in_place(): int {
  var roster: [String: Fighter] = {"hero": Fighter { hp = 20 }};
  var hero_opt = roster.get("hero");
  if var hero ?= hero_opt {
    hero.boost(12);
  }
  return roster["hero"].hp;
}

@test
func test_coalesce_map_get_preserves_value_isolation(): int {
  var grid: [int: [int: int]] = {1: {2: 40}};
  var row = (copy grid.get(1)) ?? {};
  row[2] = 99;
  let original = grid.get(1)?.get(2) ?? 0;
  return original * 100 + row[2];
}

var copy_counter: int = 0;

struct TrackedBox {
  var val: int;
}

impl TrackedBox {
  func __copy__(): TrackedBox {
    copy_counter += 1;
    return TrackedBox { val = self.val };
  }
}

func fetch_fighter(roster: [String: Fighter], name: String): Fighter? {
  return copy roster.get(name);
}

func fetch_cell_row(grid: [int: [int: Fighter]], y: int, x: int): Fighter? {
  return copy grid.get(y)?.get(x);
}

func fetch_tracked(boxes: [String: TrackedBox], key: String): TrackedBox? {
  return copy boxes.get(key);
}

@test
func test_return_copied_map_get_preserves_isolation_and_custom_copy(): int {
  var roster: [String: Fighter] = {"hero": Fighter { hp = 25 }};
  var cloned_opt = fetch_fighter(roster, "hero");
  if var cloned ?= cloned_opt {
    cloned.boost(50);
  }
  let roster_hp = roster["hero"].hp;

  var grid: [int: [int: Fighter]] = {1: {2: Fighter { hp = 14 }}};
  var nested_opt = fetch_cell_row(grid, 1, 2);
  if var nested ?= nested_opt {
    nested.boost(40);
  }
  let grid_hp = grid.get(1)?.get(2)?.hp ?? 0;

  copy_counter = 0;
  var boxes: [String: TrackedBox] = {"k": TrackedBox { val = 7 }};
  let got = fetch_tracked(boxes, "k");
  let got_val = got?.val ?? 0;
  // roster_hp=25, grid_hp=14, got_val=7, copy_counter=1 -> 251471
  return roster_hp * 10000 + grid_hp * 100 + got_val * 10 + copy_counter;
}

@test
func test_if_let_read_before_remove_and_optional_array_mut(): int {
  var npcs: [String: Fighter] = {"elder": Fighter { hp = 15 }};
  var saved_hp = 0;
  if let elder ?= npcs.get("elder") {
    saved_hp = elder.hp;
    npcs.remove("elder");
  }
  var slots: [Fighter?] = [Fighter { hp = 30 }, none];
  slots[0]?.boost(5);
  slots[1]?.boost(5);
  let slot_hp = slots[0]?.hp ?? 0;
  return saved_hp * 100 + slot_hp + npcs.size();
}
