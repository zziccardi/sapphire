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
  }
}

@test
func test_standalone_none_and_almost_eq(): int {
  let empty_opt: String? = none;
  testing.assert_none(empty_opt);
  testing.expect_none(empty_opt, "standalone none");
  testing.assert_almost_eq(1.0 / 3.0, 0.333333, 0.00001);
  testing.expect_almost_eq(1.0 / 3.0, 0.333333, 0.00001, "third approx");
  return 1;
}
