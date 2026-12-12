/*
 * E2E Parity Matrix: codegen_parity_test.sp
 * Verifies Python and Lua 5.1 runtime parity for Phase 4 codegen fixes:
 *  - PYG-1: var params in struct __init__ & : Base(...) chaining
 *  - PYG-2/LUA-3: optional-chaining method calls with var args
 *  - PYG-4/LUA-4: proto CoW SharedRef sharing, custom __copy__, indexed var arg
 *  - PYG-6: RAII teardown on destructible struct field reassignment
 *  - PYG-7/LUA-6: nested optionals (T??) across collections & unwraps
 *  - PYG-8: fixed-array ([T; N]) value-copy semantics
 *  - PYG-9: String/Map.contains() left-to-right evaluation order
 *  - PYG-11/LUA-1: user identifiers shadowing Python builtins / Lua globals
 *  - LUA-2/PYG-12: yieldless coroutine lambdas
 *  - LUA-8/LUA-14: multi-byte UTF-8 String.strip & structural match equality
 */

// --- PYG-1: struct __init__ var params & : Base(v) chaining ---

struct BaseAcc {
  var value: int;
}
impl BaseAcc {
  func __init__(var acc: int) {
    acc += 10;
    self.value = acc;
  }
}

struct ChildAcc : BaseAcc {
  var extra: int;
}
impl ChildAcc {
  func __init__(var acc: int) : BaseAcc(acc) {
    acc += 5;
    self.extra = acc;
  }
}

@test
func test_struct_init_var_param_and_base_chain(): int {
  var total = 1;
  let child = ChildAcc(total);
  // BaseAcc adds 10 (total=11, value=11), ChildAcc adds 5 (total=16, extra=16).
  return child.value * 10000 + child.extra * 100 + total;
}

// --- PYG-2 / LUA-3: optional chaining method with var arg ---

struct Adder {
  var delta: int;
}
impl Adder {
  func apply(var target: int): int {
    target += self.delta;
    return target;
  }
}

@test
func test_optional_chaining_method_with_var_arg(): int {
  var total = 10;
  let some_adder: Adder? = Adder { delta = 7 };
  let none_adder: Adder? = none;
  let r1 = some_adder?.apply(total) ?? -1;
  let r2 = none_adder?.apply(total) ?? 0;
  return r1 * 100 + r2 * 10 + total;
}

// --- PYG-4 / LUA-4: proto CoW SharedRef, custom __copy__, indexed var arg ---

var COW_DELS: int = 0;

struct TrackedRef {
  var tag: int;
}
impl TrackedRef {
  func __del__() {
    COW_DELS += 1;
  }
}

struct CustomCopyBox {
  var num: int;
  var copied: int;
}
impl CustomCopyBox {
  func __copy__(): CustomCopyBox {
    return CustomCopyBox { num = self.num, copied = self.copied + 100 };
  }
}

proto CowHolder {
  var shared: SharedRef<TrackedRef>;
  var box: CustomCopyBox;
  var nums: [int];
}

func bump_elem(var elem: int) {
  elem += 1;
}

@test
func test_proto_cow_shared_ref_and_custom_copy(): int {
  COW_DELS = 0;
  var orig_box = 0;
  var clone_box = 0;
  var clone_copied = 0;
  var orig_num = 0;
  var clone_num = 0;
  {
    var arena = Arena();
    let shared_ref = SharedRef(TrackedRef { tag = 1 });
    let base = CowHolder {
      shared = shared_ref.share(),
      box = CustomCopyBox { num = 2, copied = 0 },
      nums = [5, 6]
    } in arena;
    var cloned = clone base;
    cloned.box.num += 1;
    bump_elem(cloned.nums[0]);
    orig_box = base.box.num;
    clone_box = cloned.box.num;
    clone_copied = cloned.box.copied;
    orig_num = base.nums[0];
    clone_num = cloned.nums[0];
  }
  // TrackedRef destroyed once; __copy__ sets copied=100 while num becomes 3.
  return COW_DELS * 100000 + orig_box * 10000 + (clone_copied + clone_box) * 10
    + orig_num + clone_num;
}

// --- PYG-6: RAII field reassignment destroys old value ---

var FIELD_DEL_LOG: int = 0;

struct FieldRes {
  var id: int;
}
impl FieldRes {
  func __del__() {
    FIELD_DEL_LOG = FIELD_DEL_LOG * 10 + self.id;
  }
}

struct FieldOwner {
  var res: FieldRes;
}

@test
func test_raii_field_reassignment_destroys_old(): int {
  FIELD_DEL_LOG = 0;
  {
    var owner = FieldOwner { res = FieldRes { id = 1 } };
    owner.res = FieldRes { id = 2 };
  }
  // Old FieldRes(1) destroyed on reassignment, then FieldRes(2) on scope exit.
  return FIELD_DEL_LOG;
}

// --- PYG-7 / LUA-6: nested optionals (T??) across collections & unwraps ---

@test
func test_nested_optional_collections_and_unwrap(): int {
  var inner_none: int? = none;
  var inner_val: int? = 7;
  var arr: [int??] = [];
  arr.push(inner_none);
  arr.insert(0, inner_val);
  arr.push(none);

  var score = 0;
  if let slot0 ?= arr[0] {
    score += (slot0 ?? 0) * 100;
  }
  if let slot1 ?= arr[1] {
    if slot1 == none {
      score += 20;
    }
  }
  if arr[2] == none {
    score += 3;
  }

  var lookup: [String: int??] = {};
  lookup.insert("sn", inner_none);
  let inserted = lookup.get_or_insert("gn", inner_none);
  if let inner ?= inserted {
    if inner == none {
      score += 4;
    }
  }
  return score;
}

// --- PYG-8: fixed-array value-copy semantics ---

struct FixedBox {
  var pair: [int; 2];
}

@test
func test_fixed_array_value_copy_semantics(): int {
  var src: [int; 2] = [1, 2];
  var list: [[int; 2]] = [];
  list.push(src);
  list.insert(0, src);
  var table_map: [String: [int; 2]] = {};
  table_map.insert("k", src);
  let opt_none: [int; 2]? = none;
  let coalesced: [int; 2] = opt_none ?? src;
  let holder = FixedBox { pair = src };
  src[0] = 99;
  var map_first = 0;
  if let found ?= table_map.get("k") {
    map_first = found[0];
  }
  return list[0][0] + list[1][0] + map_first + coalesced[0] + holder.pair[0];
}

// --- PYG-9: String/Map.contains() left-to-right eval order ---

var STR_STATE: String = "alpha";
var MAP_STATE: [String: int] = {"x": 1};

func mutate_str_state(): String {
  STR_STATE = "beta";
  return "alpha";
}

func mutate_map_state(): String {
  MAP_STATE = {"y": 2};
  return "x";
}

@test
func test_contains_left_to_right_eval_order(): int {
  STR_STATE = "alpha";
  MAP_STATE = {"x": 1};
  var ok = 0;
  if STR_STATE.contains(mutate_str_state()) {
    ok += 10;
  }
  if MAP_STATE.contains(mutate_map_state()) {
    ok += 1;
  }
  return ok;
}

// --- PYG-11 / LUA-1: builtin and Lua global shadowing ---

@test
func test_builtin_and_lua_global_shadowing(): int {
  let len = 4;
  let string = 5;
  let tostring = 6;
  let table = 7;
  let math = 8;
  let arr = [10, 20, 30];
  let text = "AbC";
  var sum = len + string + tostring + table + math;
  if arr.size() == 3 && !arr.empty() && text.lower() == "abc"
    && text.upper() == "ABC" && text.contains("b")
    && String.from(sum) == "30" {
    for idx in range(3) {
      sum += idx;
    }
    return sum;
  }
  return -1;
}

// --- LUA-2 / PYG-12: yieldless coroutine lambda ---

@test
func test_yieldless_coroutine_lambda(): int {
  var ran = 0;
  let empty_coro = () -> Coroutine<int> {
    ran = 42;
  };
  var coro = empty_coro();
  let first = coro.step();
  if first == none {
    return ran;
  }
  return -1;
}

// --- LUA-8 / LUA-14: multi-byte UTF-8 strip & structural match equality ---

@test
func test_utf8_strip_and_match_structural_eq(): int {
  let stripped = "éàhelloàé".strip("éà");
  let pair = [1, 2];
  let matched = match pair {
    [1, 2] -> 100,
    ... -> 0
  };
  if stripped == "hello" {
    return matched + 5;
  }
  return -1;
}
