/*
 * E2E Parity Matrix: numerics_operators_and_casts_test.sp
 * Verifies Python and Lua 5.1 parity for:
 *  - Negative int / and % (truncation toward zero), float arithmetic & fmod
 *  - Compound *=, /=, %=, unary +
 *  - Casts: as float, as bool, as T?, as T??, negative float as int, bool as int/float
 *  - Structural == / != on arrays, maps, structs
 *  - Short-circuit && / ||, nested & falsy-true-branch ternary
 *  - Multi-var decl/assign, uninitialized var zero-defaults, Range var/negative step
 *  - Match on none/String/bool/unqualified enums & lifted match in while/??/ternary/lambda
 *  - Primitive if var / guard var write-back, guard break/continue, multi-clause guard shadow
 *  - Explicit none overriding non-none defaults, ?. on intrinsics, lazy assert, bool?? & [int?]
 */

enum Mode {
  Idle = 1,
  Run = 2,
}

struct Pair {
  var left: int;
  var right: int;
}

var SIDE_HITS: int = 0;

func hit(val: int): int {
  SIDE_HITS += 1;
  return val;
}

func hit_bool(flag: bool): bool {
  SIDE_HITS += 1;
  return flag;
}

func opt_default(val: int? = 42): int {
  return val ?? -1;
}

func guard_shadow(val: int, opt: int?): int {
  guard let val ?= opt; val > 10 else {
    return val;
  }
  return val * 2;
}

@test
func test_negative_div_mod_float_compound_and_casts(): int {
  let d1 = -7 / 3;
  let m1 = -7 % 3;
  let d2 = 7 / -3;
  let m2 = 7 % -3;
  let fm = -5.5 % 2.0;

  var num = 6;
  num *= -3;
  num /= 4;
  // -18 / 4 == -4
  var rem = -11;
  rem %= 4;
  // -11 % 4 == -3
  let pos = +num;

  let neg_trunc = -3.9 as int;
  let to_flt = 5 as float;
  let b_true = 3 as bool;
  let b_false = 0 as bool;
  let b_to_i = true as int;
  let b_to_f = false as float;
  let opt_cast: int? = 8 as int?;

  let ok = d1 == -2 && m1 == -1 && d2 == -2 && m2 == 1 && fm == -1.5
    && pos == -4 && rem == -3 && neg_trunc == -3 && to_flt == 5.0
    && b_true && !b_false && b_to_i == 1 && b_to_f == 0.0
    && (opt_cast ?? 0) == 8;
  if ok {
    return 1;
  }
  return 0;
}

@test
func test_structural_eq_short_circuit_ternary_and_multivar(): int {
  let arr_eq = [1, 2, 3] == [1, 2, 3] && [1, 2] != [1, 3];
  let map_eq = {"a": 1, "b": 2} == {"b": 2, "a": 1};
  let p1 = Pair { left = 3, right = 4 };
  let p2 = p1;
  let pair_eq = (
    p1 == p2
    && p1 == Pair { left = 3, right = 4 }
    && p1 != Pair { left = 3, right = 5 }
  );

  SIDE_HITS = 0;
  let sc1 = false && hit_bool(true);
  let sc2 = true || hit_bool(false);
  let f_branch = true ? false : true;
  let nested_t = false ? 1 : (true ? 2 : 3);
  assert(true, f"{hit(99)}");
  let no_side = SIDE_HITS == 0;

  var first, second = 10, 20;
  first, second = second, first + 5;
  // first == 20, second == 15

  var def_int: int;
  var def_flt: float;
  var def_str: String;
  var def_bool: bool;
  var def_opt: int?;

  let rev_range: Range = range(start = 6, stop = 0, step = -2);
  var r_sum = 0;
  for idx in rev_range {
    r_sum += idx;
  }

  let ok = arr_eq && map_eq && pair_eq && !sc1 && sc2 && !f_branch
    && nested_t == 2 && no_side && first == 20 && second == 15
    && def_int == 0 && def_flt == 0.0 && def_str == "" && !def_bool
    && def_opt == none && r_sum == 12;
  if ok {
    return 1;
  }
  return 0;
}

@test
func test_match_lifting_guards_writebacks_and_nested_optionals(): int {
  let opt_val: int? = none;
  let m_none = match opt_val { none -> 7, ... -> 0 };
  let m_str = match "hi" { "hi" -> 3, ... -> 0 };
  let m_bool = match false { false -> 5, true -> 0 };
  let m_enum = match Mode.Run { Idle -> 1, Run -> 9 };

  var counter = 3;
  var while_sum = 0;
  while match counter { 0 -> false, ... -> true } {
    while_sum += counter;
    counter -= 1;
  }
  let lam = (flag: bool) -> match flag { true -> 11, false -> 22 };

  // Primitive if var / guard var write-backs
  var opt_n: int? = 4;
  if var unwrapped ?= opt_n {
    unwrapped += 6;
  }
  var opt_arr: [int?] = [10, none];
  if var slot ?= opt_arr[0] {
    slot += 5;
  }

  // Guard break & continue in loop + multi-clause guard outer shadow
  var loop_acc = 0;
  for idx in range(6) {
    guard idx != 2 else { continue; }
    guard idx < 5 else { break; }
    loop_acc += idx;
  }
  // 0 + 1 + 3 + 4 = 8
  let g_s1 = guard_shadow(99, 5);
  let g_s2 = guard_shadow(99, 15);

  // Explicit none overriding non-none default & optional chaining on intrinsic
  let def_kept = opt_default();
  let def_none = opt_default(none);
  let opt_s: String? = "abcd";
  let opt_len = opt_s?.size() ?? -1;

  // bool?? distinguishing none, Some(none), Some(false)
  let bf: bool?? = false;
  var bf_ok = false;
  if let inner ?= bf {
    if let val ?= inner {
      bf_ok = !val;
    }
  }

  let ok = m_none == 7 && m_str == 3 && m_bool == 5 && m_enum == 9
    && while_sum == 6 && lam(true) == 11 && lam(false) == 22
    && (opt_n ?? 0) == 10 && (opt_arr[0] ?? 0) == 15
    && loop_acc == 8 && g_s1 == 99 && g_s2 == 30
    && def_kept == 42 && def_none == -1 && opt_len == 4 && bf_ok;
  if ok {
    return 1;
  }
  return 0;
}
