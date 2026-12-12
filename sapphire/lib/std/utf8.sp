/*
 * Standard library UTF-8 module for Sapphire.
 * Provides character-aware UTF-8 string length, byte offsets, and slicing.
 */

export {
  size,
  offset,
  sub,
}

func size(s: String): int? {
  return 0;
}

func offset(s: String, n: int, i: int? = none): int? {
  return none;
}

func sub(s: String, start_char: int, end_char: int? = none): String {
  return "";
}
