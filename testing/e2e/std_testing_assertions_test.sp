/*
 * E2E Parity Matrix: std_testing_assertions_test.sp
 * Verifies Python and Lua 5.1 parity for `std.testing` native assertions:
 *  - `assert_none`, `expect_none`, `assert_almost_eq`, `expect_almost_eq`
 *  - `TestCase` `set_up` / `tear_down` lifecycle
 */

import std.testing;

struct AssertionsSuite {
  var base_flt: float;
}

impl testing.TestCase for AssertionsSuite {
  var func set_up() {
    self.base_flt = 0.1 + 0.2;
  }

  var func tear_down() {
    self.base_flt = 0.0;
  }

  @test
  func test_suite_none_and_almost_eq() {
    let missing: int? = none;
    self.assert_none(missing, "expected missing to be none");
    self.expect_none(missing);
    self.assert_almost_eq(self.base_flt, 0.3, 0.000000001, "0.1 + 0.2 ~= 0.3");
    self.expect_almost_eq(self.base_flt, 0.3, 0.000000001);
    self.assert_almost_eq(
      self.base_flt, 0.3, epsilon = 0.000000001, msg = "named eps"
    );
    self.expect_almost_eq(self.base_flt, 0.3, msg = "default eps via named msg");
  }
}

func _record_eval(var order: [int], val: int): int {
  order.push(val);
  return val;
}

@test
func test_standalone_none_and_almost_eq(): int {
  let empty_opt: String? = none;
  let present_opt: int? = 42;
  testing.assert_none(empty_opt);
  testing.expect_none(opt = empty_opt, msg = "standalone none");
  let unwrapped = testing.assert_not_none(msg = "unwrap", opt = present_opt);
  testing.assert_eq(expected = 42, actual = unwrapped);
  testing.assert_almost_eq(1.0 / 3.0, 0.333333, epsilon = 0.00001);
  testing.expect_almost_eq(1.0 / 3.0, 0.333333, 0.00001, "third approx");
  testing.assert_almost_eq(2.5, 2.5, epsilon = 0.0);
  testing.assert_almost_eq(1.0, 1.000001, msg = "skipped epsilon");
  testing.assert_true(msg = "reordered bool", cond = true);

  // Reordered impure named arguments must still evaluate left-to-right.
  var order: [int] = [];
  testing.assert_ne(
    expected = _record_eval(order, 1), actual = _record_eval(order, 2)
  );
  testing.assert_eq(order.size(), 2);
  testing.assert_eq(order[0], 1);
  testing.assert_eq(order[1], 2);
  return 1;
}
