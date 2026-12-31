/*
 * E2E Suite: structural_equality_and_eval_order_test.sp
 * Verifies cross-backend (Python, Lua, Native -O0/-O2/ASan) structural
 * equality (structs, Optionals, fixed arrays, traits, lazy CoW protos, NaN),
 * argument/index evaluation order, dynamic collection flags, and const folding.
 */

import std.testing;

let BIG_TEN_25: float = 10000000000000000000000000.0;
let BIG_FLT: float = BIG_TEN_25 * BIG_TEN_25 * BIG_TEN_25 * BIG_TEN_25;
let GLOBAL_INF: float = BIG_FLT * BIG_FLT * BIG_FLT * BIG_FLT;
let LARGE_DIV: int = 9007199254740991 / 2;
let NEG_TRUNC_DIV: int = -7 / 2;
let NEG_TRUNC_MOD: int = -7 % 2;

struct Pair {
  let label: String;
  let score: int?;
  let vals: [int; 3];
}

func _make_str(prefix: String, suffix: String): String {
  return prefix + "_" + suffix;
}

@test
func test_match_owned_string_and_struct(): int {
  let matched_str = match _make_str("alpha", "beta") {
    "alpha_gamma" -> 10,
    "alpha_beta" -> 42,
    ... -> 0,
  };
  let target = Pair { label = "ok", score = 7, vals = [1, 2, 3] };
  let matched_struct = match Pair {
    label = _make_str("o", "k"),
    score = 7,
    vals = [1, 2, 3],
  } {
    Pair { label = "o_k", score = 7, vals = [1, 2, 3] } -> 100,
    ... -> 1,
  };
  let same_target = target == Pair { label = "ok", score = 7, vals = [1, 2, 3] };
  return matched_str + matched_struct + (same_target ? 1 : 0);
}

@test
func test_struct_optional_and_fixed_array_equality(): int {
  let p1 = Pair { label = "a", score = 5, vals = [1, 2, 3] };
  let p2 = Pair { label = "a", score = 5, vals = [1, 2, 3] };
  let p3 = Pair { label = "a", score = none, vals = [1, 2, 3] };
  let p4 = Pair { label = "a", score = 5, vals = [1, 9, 3] };
  let fa1: [String; 2] = ["x", "y"];
  let fa2: [String; 2] = ["x", "y"];
  let fa3: [String; 2] = ["x", "z"];

  var score = 0;
  if p1 == p2 { score += 1; }
  if p1 != p3 { score += 2; }
  if p1 != p4 { score += 4; }
  if fa1 == fa2 { score += 8; }
  if fa1 != fa3 { score += 16; }
  testing.expect_eq(p1, p2);
  testing.expect_ne(p1, p3);
  testing.expect_eq(fa1, fa2);
  return score;
}

func _grow_and_return(var arr: [int], delta: int): int {
  var k = 0;
  while k < 32 {
    arr.push(k);
    k += 1;
  }
  return delta;
}

@test
func test_index_compound_assign_with_reallocation(): int {
  var arr = [10, 20];
  arr[0] += _grow_and_return(arr, 5);
  return arr[0] * 100 + arr.size();
}

func _mk_init(var log: [int]): int {
  log.push(1);
  return 10;
}

func _mk_fn(var log: [int]): (int, int) -> int {
  log.push(2);
  return (acc: int, x: int) -> acc + x;
}

@test
func test_reduce_eval_order_and_dynamic_in_place(): int {
  var log: [int] = [];
  let nums = [1, 2, 3];
  let total = nums.reduce(_mk_init(log), _mk_fn(log));
  assert(log.size() == 2 && log[0] == 1 && log[1] == 2);

  var dyn_true = total > 0;
  var dyn_false = total < 0;

  var a1 = [3, 1, 2];
  let _ = a1.sort(in_place = dyn_true);
  let _ = a1.reverse(in_place = dyn_true);
  let a2 = a1.map((x: int) -> x * 2, in_place = dyn_false);
  let _ = a1.map((x: int) -> x + 1, in_place = dyn_true);
  let a3 = a1.filter((x: int) -> x >= 3, in_place = dyn_false);
  let _ = a1.filter((x: int) -> x >= 3, in_place = dyn_true);

  return total + a1[0] + a2[0] + a3.size();
}

@test
func test_assert_dynamic_msg_and_named_args(): int {
  let msg = _make_str("ok", "msg");
  assert(msg = msg, cond = true);
  assert(true, msg);
  return msg.size();
}

@test
func test_nonfinite_global_and_exact_i64_const(): int {
  assert(GLOBAL_INF > BIG_FLT);
  assert(LARGE_DIV == 4503599627370495);
  assert(NEG_TRUNC_DIV == -3);
  assert(NEG_TRUNC_MOD == -1);
  return 1;
}

trait EqShape {
  func area(): int;
}

struct EqSquare {
  let side: int;
}

impl EqShape for EqSquare {
  func area(): int {
    return self.side * self.side;
  }
}

struct EqCircle {
  let radius: int;
}

impl EqShape for EqCircle {
  func area(): int {
    return self.radius * self.radius * 3;
  }
}

proto OptProto {
  var nested: int?? = 42;
}

@test
func test_trait_and_lazy_cow_optional_equality(): int {
  let s1: EqShape = EqSquare { side = 4 };
  let s2: EqShape = EqSquare { side = 4 };
  let s3: EqShape = EqSquare { side = 5 };
  let c1: EqShape = EqCircle { radius = 4 };
  var score = 0;
  if s1 == s2 { score += 1; }
  if s1 != s3 { score += 2; }
  if s1 != c1 { score += 4; }

  var arena = Arena();
  let base = OptProto {} in arena;
  let cl = clone base;
  let expected: int?? = 42;
  let other: int?? = 99;
  if cl.nested == expected { score += 8; }
  if expected == cl.nested { score += 16; }
  if cl.nested != other { score += 32; }
  return score;
}

struct FloatBox {
  let x: float;
  let xs: [float];
}

@test
func test_nan_container_and_struct_equality(): int {
  let nan = 0.0 / 0.0;
  let a = [nan];
  let b = copy a;
  let nested = [[nan]];
  let m: [String: float] = {"k": nan};
  let m2 = copy m;
  let fb = FloatBox { x = nan, xs = [nan] };
  let fb2 = copy fb;

  var score = 0;
  if !(a == a) { score += 1; }
  if a != a { score += 2; }
  if !(a == b) { score += 4; }
  if !(nested == nested) { score += 8; }
  if !(m == m) { score += 16; }
  if !(m == m2) { score += 32; }
  if !(fb == fb) { score += 64; }
  if !(fb == fb2) { score += 128; }
  return score;
}
