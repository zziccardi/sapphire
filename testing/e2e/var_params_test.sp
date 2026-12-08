/*
 * E2E Test: var_params_test.sp
 * Verifies true `inout` semantics for `var` parameters across both Python and
 * Lua backends: primitive mutation, whole-variable rebinding, forwarding,
 * struct field & array index lvalues, expression-position calls, early &
 * multiple returns, closures/first-class functions, and RAII cleanup.
 */

var destroyed_sum = 0;

struct Tracked {
  var id: int;
}

impl Tracked {
  func __del__() {
    destroyed_sum += self.id;
  }
}

struct Counter {
  var value: int;
}

func increment(var counter: int) {
  counter += 1;
}

func swap_int(var a: int, var b: int) {
  let t = a;
  a = b;
  b = t;
}

func forward_increment(var x: int) {
  increment(counter = x);
  increment(counter = x);
}

func filter_positives(var items: [int]) {
  var kept: [int] = [];
  for x in items {
    if x > 0 {
      kept.push(x);
    }
  }
  items = kept;
}

func bump_and_check(var n: int, limit: int): bool {
  n += 1;
  if n >= limit {
    return true;
  }
  return false;
}

func divmod_and_bump(var acc: int, a: int, b: int): int, int {
  acc += a + b;
  return a / b, a % b;
}

trait Mutator {
  func apply(var x: int);
}

struct Tripler {}

impl Mutator for Tripler {
  func apply(var x: int) {
    x = x * 3;
  }
}

func run_mutator(m: Mutator, var x: int) {
  m.apply(x = x);
}

func add_via_closure(var x: int, delta: int) {
  let bump = () -> {
    x += delta;
  };
  bump();
}

func replace_tracked(var item: Tracked, next_id: int) {
  item = Tracked { id = next_id };
}

@test
func test_var_primitive_and_forwarding(): int {
  var n = 10;
  increment(counter = n);
  forward_increment(x = n);
  var a = 3;
  var b = 9;
  swap_int(a = a, b = b);
  // n == 13, a == 9, b == 3 -> 1300 + 90 + 3 = 1393
  return n * 100 + a * 10 + b;
}

@test
func test_var_whole_collection_rebind(): int {
  var nums = [-1, 2, -3, 4, 5];
  filter_positives(items = nums);
  var total = 0;
  for v in nums {
    total += v;
  }
  // nums == [2, 4, 5], size == 3, sum == 11 -> 311
  return nums.size() * 100 + total;
}

@test
func test_var_field_and_index_lvalues(): int {
  var c = Counter { value = 5 };
  increment(counter = c.value);
  var arr = [10, 20, 30];
  increment(counter = arr[1]);
  // c.value == 6, arr[1] == 21 -> 621
  return c.value * 100 + arr[1];
}

@test
func test_var_in_expr_and_multi_return(): int {
  var steps = 0;
  while !bump_and_check(n = steps, limit = 4) {
    // loop until steps == 4
  }
  var acc = 1;
  let q, r = divmod_and_bump(acc = acc, a = 17, b = 5);
  // steps == 4, acc == 23, q == 3, r == 2 -> 4000 + 230 + 30 + 2 = 4262
  return steps * 1000 + acc * 10 + q * 10 + r;
}

@test
func test_var_closure_and_first_class(): int {
  var v = 3;
  let t = Tripler {};
  run_mutator(m = t, x = v);
  add_via_closure(x = v, delta = 3);
  // 3 * 3 + 3 == 12
  return v;
}

@test
func test_var_raii_overwrite_destroys_old(): int {
  destroyed_sum = 0;
  {
    var r = Tracked { id = 7 };
    replace_tracked(item = r, next_id = 11);
  }
  // Old id=7 destroyed on overwrite, new id=11 destroyed on scope exit -> 18
  return destroyed_sum;
}
