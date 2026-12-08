/*
 * E2E Test: stdlib_collision_test.sp
 * Verifies user modules named after Python/Lua stdlib modules (`types`,
 * `string`) load cleanly alongside Sapphire `std.*` modules on both backends.
 */

import std.math;
import types;
import string;

@test
func test_stdlib_named_user_modules(): int {
  let a = types.status_code(types.Status.OK);
  let b = string.kind_weight(string.Kind.Beta);
  let c = math.abs(-5);
  return a + b + c;
}
