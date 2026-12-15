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
  var row = grid.get(1) ?? {};
  row[2] = 99;
  let original = grid.get(1)?.get(2) ?? 0;
  return original * 100 + row[2];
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
