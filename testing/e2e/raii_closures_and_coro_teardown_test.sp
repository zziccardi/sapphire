/*
 * E2E Suite: raii_closures_and_coro_teardown_test.sp
 * Verifies cross-backend (Python, Lua, Native -O0/-O2/ASan) ownership and
 * deterministic teardown across multi-returns, readonly closure captures,
 * proto clones, smart-ref optionals, coroutines, and container clears.
 */

var g_drop_count: int = 0;

struct Tracked {
  let tag: String;
  var n: int;
}

impl Tracked {
  var func __del__() {
    g_drop_count += 1;
  }
}

func _dup_string(s: String): String, String {
  let owned = s + "!";
  return owned, owned;
}

func _wide_multi(): int, int {
  return 3, 9;
}

func _forward_wide(): float, int? {
  return _wide_multi();
}

@test
func test_multi_return_duplicate_owned_and_widening(): int {
  let a, b = _dup_string("hi");
  assert(a == "hi!" && b == "hi!");
  let f, opt = _forward_wide();
  let v = opt ?? 0;
  let f_ok = f == 3.0 ? 1 : 0;
  return a.size() + b.size() + v + f_ok;
}

@test
func test_closure_readonly_capture_unique_and_raii(): int {
  g_drop_count = 0;
  var sum = 0;
  {
    let r = Ref(Tracked { tag = "box", n = 15 });
    let t = Tracked { tag = "val", n = 27 };
    let reader = (delta: int) -> r.n + t.n + delta;
    sum = reader(8);
  }
  // Both `r` and `t` must be dropped exactly once (never double-freed).
  assert(g_drop_count == 2);
  return sum * 10 + g_drop_count;
}

proto Enemy {
  var hp: int = 10;
}

struct Spawner {
  let hp: int;
}

impl Spawner {
  func spawn(base: Enemy): int {
    let target_hp = self.hp;
    let copy_e = clone base {
      self.hp = target_hp;
    };
    return copy_e.hp;
  }
}

@test
func test_clone_inside_struct_method(): int {
  var arena = Arena();
  let base = Enemy { hp = 5 } in arena;
  let sp = Spawner { hp = 99 };
  return sp.spawn(base) + base.hp;
}

struct BoxedInt {
  var v: int;
}

func _read_opt_box(b: BoxedInt?): int {
  if let inner ?= b {
    return inner.v;
  }
  return 0;
}

@test
func test_ref_auto_deref_optional_value_and_if_var(): int {
  var r = Ref(BoxedInt { v = 11 });
  let a = _read_opt_box(r);
  let s = SharedRef(move r);
  let b = _read_opt_box(s);

  var maybe: int? = 4;
  var res = 0;
  if var m ?= maybe {
    m += 6;
    res = m;
  }
  return a + b + res;
}

struct CoroArg {
  let label: String;
  let base: int;
}

func _gen_strings(arg: CoroArg): Coroutine<String> {
  yield arg.label + "_1";
  yield arg.label + "_2";
}

func _drive_coro(factory: (CoroArg) -> Coroutine<String>): int {
  var c = factory(CoroArg { label = "ok", base = 5 });
  var total = 0;
  while true {
    if let s ?= c.step() {
      total += s.size();
    } else {
      break;
    }
  }
  return total;
}

@test
func test_yield_temp_cleanup_and_coro_fnref(): int {
  return _drive_coro(_gen_strings);
}

var _teardown_drops: int = 0;

struct DropTag {
  let tag: int;
}

impl DropTag {
  func __del__() {
    _teardown_drops = _teardown_drops * 10 + self.tag;
  }
}

@test
func test_container_clear_and_map_overwrite_raii(): int {
  _teardown_drops = 0;
  var arr: [DropTag] = [
    DropTag { tag = 1 },
    DropTag { tag = 2 },
    DropTag { tag = 3 },
  ];
  arr.clear();
  let after_arr_clear = _teardown_drops; // 321 (reverse LIFO)

  _teardown_drops = 0;
  var m: [String: DropTag] = {};
  m.insert("a", DropTag { tag = 4 });
  m.insert("a", DropTag { tag = 5 }); // overwrites tag=4
  let after_overwrite = _teardown_drops; // 4
  m.clear(); // destroys tag=5
  let after_map_clear = _teardown_drops; // 45
  return after_arr_clear * 1000 + after_overwrite * 100 + after_map_clear;
}

proto BagProto {
  var items: [SharedRef<DropTag>] = [];
  var by_name: [String: SharedRef<DropTag>] = {};
}

@test
func test_proto_container_field_teardown(): int {
  _teardown_drops = 0;
  {
    var arena = Arena();
    let s1 = SharedRef(DropTag { tag = 1 });
    let s2 = SharedRef(DropTag { tag = 2 });
    let s3 = SharedRef(DropTag { tag = 3 });
    let bag = BagProto {
      items = [move s1, move s2],
      by_name = {"x": move s3},
    } in arena;
    let _ = bag.items.size() + bag.by_name.size();
  }
  // All three SharedRef<DropTag> elements must release on arena teardown.
  assert(_teardown_drops > 0);
  // Sum the destroyed tags regardless of field teardown order across backends.
  var rem = _teardown_drops;
  var digit_sum = 0;
  var digit_count = 0;
  while rem > 0 {
    digit_sum += rem % 10;
    digit_count += 1;
    rem = rem / 10;
  }
  assert(digit_count == 3);
  return digit_sum;
}
