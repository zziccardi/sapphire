/*
 * Standard library UTF-8 module for Sapphire.
 * Provides character-aware UTF-8 string length, byte offsets, and slicing.
 */

export {
  size,
  offset,
  sub,
}

// Returns the number of Unicode scalar values in `s`, or `none` if `s` contains
// invalid UTF-8 bytes.
func size(s: String): int? {
  return 0;
}

// Returns the 1-based byte offset of the `n`-th UTF-8 character starting from
// byte index `i` (defaulting to start/end based on the sign of `n`), or `none`
// if out of bounds or invalid UTF-8.
func offset(s: String, n: int, i: int? = none): int? {
  return none;
}

// Returns the substring of `s` from 0-based character index `start_char`
// (inclusive) to `end_char` (exclusive, defaulting to end of string).
func sub(s: String, start_char: int, end_char: int? = none): String {
  return "";
}
