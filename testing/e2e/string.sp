/*
 * Helper module named `string.sp` (collides with Lua stdlib `string`)
 * used by `stdlib_collision_test.sp`.
 */

export { Kind, kind_weight }

enum Kind {
  Alpha = 3,
  Beta = 7,
}

func kind_weight(k: Kind): int {
  return k as int;
}
