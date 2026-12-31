/*
 * Standard library testing module for Sapphire.
 * Declares the `TestCase` lifecycle trait; built-in assertion intrinsics
 * (`assert_eq`, `expect_true`, etc.) are injected by the compiler and runtime.
 */

export {
  TestCase,
}

// Lifecycle hooks implemented by test structs run by `sapphire test`.
trait TestCase {
  var func set_up();
  var func tear_down();
}
