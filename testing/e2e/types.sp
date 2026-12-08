/*
 * Helper module named `types.sp` (collides with Python stdlib `types`)
 * used by `stdlib_collision_test.sp`.
 */

export { Status, status_code }

enum Status {
  OK = 10,
  ERROR = 20,
}

func status_code(s: Status): int {
  return s as int;
}
