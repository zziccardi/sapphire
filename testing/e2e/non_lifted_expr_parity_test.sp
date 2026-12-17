/*
 * E2E Parity Test: non_lifted_expr_parity_test.sp
 * Exercises non-lifted expression contexts (single-expression lambdas),
 * liftable default parameters, reordered base initializers, impl coroutines,
 * nested optional equality/casts, and indexed/multi-target RAII reassignment
 * across both Python and Lua 5.1 backends.
 */

var EVAL_LOG: [int] = [];
var DEL_COUNT: int = 0;

func record(tag: int, val: int): int {
  EVAL_LOG.push(tag);
  return val;
}

struct Calc {
  var base: int;
}

impl Calc {
  func combine(a: int, b: int, bonus: int? = 5): int {
    let extra = bonus ?? 0;
    return self.base + a * 10 + b + extra;
  }

  static func combine_static(a: int, b: int, bonus: int? = 3): int {
    let extra = bonus ?? 0;
    return a * 10 + b + extra;
  }

  func count_up(limit: int): Coroutine<int> {
    var i = 0;
    while i < limit {
      yield self.base + i;
      i += 1;
    }
  }

  static func static_seq(): Coroutine<int> {
    yield 7;
    yield 9;
  }
}

struct Pair {
  var first: int;
  var second: int;
  var bonus: int?;
}

impl Pair {
  func __init__(a: int, b: int, bonus: int? = 4) {
    self.first = a;
    self.second = b;
    self.bonus = bonus;
  }
}

struct Rec {
  var first: int;
  var second: int;
  var tag: int? = 9;
}

proto NodeProto {
  var val: int;
  var label: int;
}

struct ReorderBase {
  var sum: int;
  var opt_val: int?;
}

impl ReorderBase {
  func __init__(var a: int, b: int, bonus: int? = 6) {
    a += 2;
    self.sum = a * 10 + b;
    self.opt_val = bonus;
  }
}

struct ReorderChild : ReorderBase {
  var extra: int;
}

impl ReorderChild {
  func __init__(var x: int) : ReorderBase(b = record(1, 3), a = x) {
    self.extra = x + (self.opt_val ?? 0);
  }
}

struct GuardedRes {
  var id: int;
}

impl GuardedRes {
  func __del__() {
    DEL_COUNT += 1;
  }
}

func liftable_defaults(
  cond: bool,
  a: int = (true ? 10 : 20),
  var b: int = (match 2 { 1 -> 3, 2 -> 7, ... -> 0 })
): int {
  b += 1;
  return (cond ? a : 0) + b;
}

@test
func test_lambda_ternary_and_coalesce(): int {
  let abs_fn = (x: int) -> x > 0 ? x : -x;
  let coal_fn = (x: int?) -> x ?? 42;
  let nested_fn = (x: int??) -> x ?? 9;
  let a = abs_fn(-7) + abs_fn(3);
  let b = coal_fn(none) + coal_fn(5);
  let some_none: int?? = none;
  let inner_none: int? = none;
  let wrapped_none: int?? = inner_none;
  let c1 = nested_fn(some_none) ?? 1;
  let c2 = nested_fn(wrapped_none) ?? 2;
  let some_val: int? = 8;
  let wrapped_val: int?? = some_val;
  let c3 = nested_fn(wrapped_val) ?? 0;
  return a * 1000 + b * 10 + c1 + c2 + c3;
}

@test
func test_lambda_optional_member_and_calls(): int {
  EVAL_LOG = [];
  let get_base = (c: Calc?) -> c?.base;
  let call_plain = (c: Calc?) -> c?.combine(1, 2);
  let call_reordered = (c: Calc?) -> c?.combine(
    b = record(1, 4),
    a = record(2, 3)
  );
  let some_c: Calc? = Calc { base = 100 };
  let none_c: Calc? = none;
  let r1 = get_base(some_c) ?? 0;
  let r2 = get_base(none_c) ?? 1;
  let r3 = call_plain(some_c) ?? 0;
  let r4 = call_reordered(some_c) ?? 0;
  let r5 = call_reordered(none_c) ?? 2;
  let order_ok = EVAL_LOG.size() == 2 && EVAL_LOG[0] == 1 && EVAL_LOG[1] == 2;
  return r1 + r2 + r3 + r4 + r5 + (order_ok ? 1000 : 0);
}

@test
func test_lambda_casts_and_nested_opt_eq(): int {
  let f_to_i = (x: float) -> x as int;
  let i_to_f = (x: int) -> x as float;
  let i_to_b = (x: int) -> x as bool;
  let b_to_i = (x: bool) -> x as int;
  let opt_i_to_f = (x: int?) -> x as float?;
  let opt_i = (x: int) -> x as int?;
  let opt_wrap = (x: int?) -> x as int??;
  let str_id = (s: String) -> s as String;
  let v1 = f_to_i(3.9);
  let v2 = (i_to_f(4) == 4.0) ? 1 : 0;
  let v3 = (i_to_b(1) && !i_to_b(0)) ? 1 : 0;
  let v4 = b_to_i(true) + (opt_i(5) ?? 0);
  let v5 = ((opt_i_to_f(5) ?? 0.0) == 5.0 && opt_i_to_f(none) == none) ? 1 : 0;
  let s_ok = (str_id("hi") == "hi") ? 1 : 0;
  let inner: int? = 5;
  let outer: int?? = opt_wrap(inner);
  let other: int? = 6;
  let eq1 = (outer == inner) ? 1 : 0;
  let eq2 = (inner == outer) ? 1 : 0;
  let neq1 = (outer != other) ? 1 : 0;
  let neq2 = (other != outer) ? 1 : 0;
  return v1 * 100 + v4 * 10 + v2 + v3 + v5 + s_ok + eq1 + eq2 + neq1 + neq2;
}

@test
func test_lambda_reordered_ctors_inits_and_refs(): int {
  EVAL_LOG = [];
  let mk_pair = (k: int) -> Pair(b = record(1, k + 1), a = record(2, k));
  let mk_rec = (k: int) -> Rec {
    second = record(3, k + 2),
    first = record(4, k),
  };
  let call_ref = (r: SharedRef<Calc>) -> r.combine(
    b = record(5, 2),
    a = record(6, 1)
  );
  let call_static = (k: int) -> Calc.combine_static(
    b = record(7, k),
    a = record(8, 2)
  );
  let p = mk_pair(3);
  let rec = mk_rec(2);
  let rc = SharedRef(Calc { base = 10 });
  let r_res = call_ref(rc.share());
  let s_res = call_static(4);
  let order_ok = (
    EVAL_LOG.size() == 8
    && EVAL_LOG[0] == 1
    && EVAL_LOG[1] == 2
    && EVAL_LOG[2] == 3
    && EVAL_LOG[3] == 4
    && EVAL_LOG[4] == 5
    && EVAL_LOG[5] == 6
    && EVAL_LOG[6] == 7
    && EVAL_LOG[7] == 8
  );
  let total = (
    p.first + p.second + (p.bonus ?? 0)
    + rec.first + rec.second + (rec.tag ?? 0)
    + r_res + s_res
  );
  return total + (order_ok ? 1000 : 0);
}

@test
func test_lambda_clone_with_initializer_and_arena(): int {
  var arena1 = Arena();
  var arena2 = Arena();
  let base = NodeProto { val = 10, label = 1 } in arena1;
  let cloner_same = (p: NodeProto) -> clone p {
    self.val = 20;
    self.label = 2;
  };
  let cloner_other = (p: NodeProto) -> clone p {
    self.val = 30;
  } in arena2;
  let c1 = cloner_same(base);
  let c2 = cloner_other(base);
  return base.val + c1.val + c1.label + c2.val + c2.label;
}

@test
func test_liftable_defaults_and_reordered_base_init(): int {
  EVAL_LOG = [];
  let d1 = liftable_defaults(true);
  var custom_b = 4;
  let d2 = liftable_defaults(false, 99, custom_b);
  var seed = 5;
  let child = ReorderChild(seed);
  // seed becomes 7 inside ReorderBase; sum = 73, opt_val = 6, extra = 13.
  let order_ok = EVAL_LOG.size() == 1 && EVAL_LOG[0] == 1;
  let total = d1 + d2 + custom_b + child.sum + child.extra + seed;
  return total + (order_ok ? 1000 : 0);
}

@test
func test_impl_instance_and_static_coroutines(): int {
  let calc = Calc { base = 10 };
  var co1 = calc.count_up(3);
  var total = 0;
  while true {
    guard let v ?= co1.step() else {
      break;
    }
    total += v;
  }
  var co2 = Calc.static_seq();
  while true {
    guard let v ?= co2.step() else {
      break;
    }
    total += v;
  }
  return total;
}

@test
func test_indexed_and_multi_raii_reassignment(): int {
  DEL_COUNT = 0;
  {
    var arr: [GuardedRes] = [GuardedRes { id = 1 }, GuardedRes { id = 2 }];
    arr[0] = GuardedRes { id = 3 };
    var a = GuardedRes { id = 4 };
    var b = GuardedRes { id = 5 };
    a, b = GuardedRes { id = 6 }, GuardedRes { id = 7 };
    let keep = arr[0].id + a.id + b.id;
    if keep != 16 {
      return -1;
    }
  }
  // 3 overwritten (id 1, 4, 5) + 4 scope-exit (id 3, 2, 6, 7) = 7 destructors.
  return DEL_COUNT;
}
