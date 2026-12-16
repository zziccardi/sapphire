/*
 * E2E Parity Matrix: prototypes_inheritance_and_cow_test.sp
 * Verifies Python and Lua 5.1 parity for:
 *  - `proto Child: Parent` inheritance + clone shadowing + live mutation
 *  - Runtime `__proto__` access (root `none` vs clone non-`none`)
 *  - Cross-arena `clone outer_proto in inner_arena` & inner-arena teardown
 *  - Deep multi-hop collection CoW (`push`, `insert`, `remove`, `for var`, `==`)
 *  - `Ref`/`SharedRef` wrapping primitives/collections & colliding field names
 */

struct Pos {
  var x: int;
  var y: int;
}

struct Inv {
  var tags: [String: [int]];
}

proto BaseUnit {
  var hp: int = 100;
  var pos: Pos = Pos { x = 1, y = 2 };
}

proto BossUnit : BaseUnit {
  var phase: int = 1;
  var items: [int] = [10, 20];
  var scores: [String: int] = {"a": 5, "b": 9};
  var inv: Inv = Inv { tags = {"hp": [3, 4]} };
}

struct ReservedFields {
  var val: int;
  var value: int;
  var ref_count: int;
}

@test
func test_proto_inheritance_dunder_proto_and_cross_arena(): int {
  var outer_arena = Arena();
  var root = BossUnit { hp = 50, phase = 2 } in outer_arena;
  let root_has_proto = root.__proto__ != none;

  var inner_ok = false;
  {
    var inner_arena = Arena();
    var child = clone root in inner_arena;
    let deleg_hp = child.hp;
    let deleg_phase = child.phase;
    var parent_hp = -1;
    if let parent ?= child.__proto__ {
      parent_hp = parent.hp;
    }
    root.hp = 80;
    let live_hp = child.hp;
    child.phase = 3;
    inner_ok = deleg_hp == 50 && deleg_phase == 2 && parent_hp == 50
      && live_hp == 80 && child.phase == 3 && root.phase == 2;
  }

  // Outer prototype remains intact after inner_arena bulk teardown.
  if !root_has_proto && inner_ok && root.hp == 80 && root.phase == 2 {
    return 1;
  }
  return 0;
}

@test
func test_proto_deep_collection_cow_and_for_var(): int {
  var pool = Arena();
  let base = BossUnit {} in pool;
  var cloned = clone base in pool;

  let pos_eq_before = cloned.pos == base.pos;
  cloned.items.push(30);
  cloned.scores.insert("c", 15);
  let _ = cloned.scores.remove("a");
  cloned.inv.tags["hp"][1] = 99;
  for var entry in cloned.items {
    entry += 1;
  }
  cloned.pos.x = 77;
  let pos_eq_after = cloned.pos != base.pos;

  let ok = pos_eq_before && pos_eq_after
    && base.items.size() == 2 && base.items[0] == 10
    && cloned.items.size() == 3 && cloned.items[0] == 11 && cloned.items[2] == 31
    && base.scores.contains("a") && !base.scores.contains("c")
    && !cloned.scores.contains("a") && cloned.scores["c"] == 15
    && base.inv.tags["hp"][1] == 4 && cloned.inv.tags["hp"][1] == 99;
  if ok {
    return 1;
  }
  return 0;
}

@test
func test_smart_refs_on_primitives_collections_and_colliding_fields(): int {
  var ref_arr = Ref([10, 20]);
  ref_arr.push(30);
  var ref_map = Ref({"k": 5});
  ref_map.insert("m", 8);
  let shared_false = SharedRef(Ref(false));
  let shared_fields = SharedRef(
    ReservedFields { val = 3, value = 4, ref_count = 5 }
  );
  let s_copy = shared_fields.share();

  let ok = ref_arr.size() == 3 && ref_arr[2] == 30
    && ref_map["k"] == 5 && ref_map["m"] == 8
    && f"{shared_false}" == "False" || f"{shared_false}" == "false";
  let field_sum = s_copy.val + s_copy.value + s_copy.ref_count;
  if ok && field_sum == 12 {
    return 1;
  }
  return 0;
}
