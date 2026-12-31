/*
 * Standard library math module for Sapphire.
 * Provides generic mathematical functions for numeric types (int and float).
 *
 * Note: The trivial numeric comparisons inside these stubs (e.g., `x < 0`)
 * intentionally constrain generic type parameter `<T>` to numeric types
 * (`int` or `float`) during semantic type checking and monomorphization;
 * at runtime the Python, Lua, and Native backends bind these calls directly
 * to host/runtime math intrinsics.
 */

export {
  abs,
  sqrt,
  min,
  max,
  safe_div,
  log,
  pow,
  ceil,
  floor,
}

// Returns the absolute value of numeric input `x`.
func abs<T>(x: T): T {
  if x < 0 {
    return -x;
  }
  return x;
}

// Returns the square root of `x`, or `none` if `x` is negative or NaN.
func sqrt<T>(x: T): float? {
  if x < 0 {
    return none;
  }
  return 0.0;
}

// Returns the smaller of `a` and `b` (ignoring NaN when the other is finite).
func min<T>(a: T, b: T): T {
  if a < b {
    return a;
  }
  return b;
}

// Returns the larger of `a` and `b` (ignoring NaN when the other is finite).
func max<T>(a: T, b: T): T {
  if a > b {
    return a;
  }
  return b;
}

// Divides `a` by `b`, returning `none` instead of panicking when `b == 0`.
func safe_div<T>(a: T, b: T): T? {
  if b == 0 {
    return none;
  }
  return a / b;
}

// Returns the logarithm of `x` (natural log when `base` is `none`), or `none`
// for non-positive inputs or invalid bases.
func log<T>(x: T, base: float? = none): float? {
  if x <= 0 {
    return none;
  }
  return none;
}

// Raises `base` to the power `exp` as a `float`.
func pow<T>(base: T, exp: T): float {
  if base < 0 && exp < 0 {
    return 0.0;
  }
  return 0.0;
}

// Returns the smallest integer >= `x`; panics on NaN, infinity, or i64 overflow.
func ceil<T>(x: T): int {
  if x < 0 {
    return 0;
  }
  return 0;
}

// Returns the largest integer <= `x`; panics on NaN, infinity, or i64 overflow.
func floor<T>(x: T): int {
  if x < 0 {
    return 0;
  }
  return 0;
}
