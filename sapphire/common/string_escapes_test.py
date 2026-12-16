"""Unit tests for sapphire/common/string_escapes.py."""

import unittest

from sapphire.common.string_escapes import (
  decode_sapphire_escape_at,
  decode_sapphire_string,
  encode_lua_string,
  encode_python_string,
)


class TestStringEscapes(unittest.TestCase):
  """Verifies canonical string escape decoding and backend string encoding."""

  def test_decode_simple_escapes_and_plain_strings(self):
    self.assertEqual(decode_sapphire_string("hello world"), "hello world")
    self.assertEqual(
      decode_sapphire_string(r"\n\r\t\\\"\'\0"),
      "\n\r\t\\\"'\x00",
    )
    # Trailing lone backslash is preserved verbatim.
    self.assertEqual(decode_sapphire_string("abc\\"), "abc\\")

  def test_decode_hex_unicode_and_unknown_escapes(self):
    self.assertEqual(decode_sapphire_string(r"\x41\x61"), "Aa")
    self.assertEqual(decode_sapphire_string(r"\u00e9\u2603"), "é☃")
    # Invalid hex digits (including sign, space, underscore) are preserved.
    self.assertEqual(decode_sapphire_string(r"\x+1"), r"\x+1")
    self.assertEqual(decode_sapphire_string(r"\x 1"), r"\x 1")
    self.assertEqual(decode_sapphire_string(r"\u+001"), r"\u+001")
    self.assertEqual(decode_sapphire_string(r"\u1_00"), r"\u1_00")
    self.assertEqual(decode_sapphire_string(r"\x4"), r"\x4")
    self.assertEqual(decode_sapphire_string(r"\u123"), r"\u123")
    # Unknown escape sequences are preserved verbatim.
    self.assertEqual(decode_sapphire_string(r"\q\z"), r"\q\z")

  def test_decode_preserves_lone_utf16_surrogates(self):
    # Lone UTF-16 surrogates are invalid Unicode scalar values and must stay
    # preserved verbatim rather than producing unencodable surrogate chars.
    self.assertEqual(decode_sapphire_string(r"\uD800"), r"\uD800")
    self.assertEqual(decode_sapphire_string(r"\uDFFF"), r"\uDFFF")
    self.assertEqual(decode_sapphire_string(r"\uD7FF"), "\ud7ff")
    self.assertEqual(decode_sapphire_string(r"\uE000"), "\ue000")

  def test_decode_escape_at_allow_braces(self):
    self.assertEqual(
      decode_sapphire_escape_at(r"\{", 0, allow_braces=True), ("{", 2)
    )
    self.assertEqual(
      decode_sapphire_escape_at(r"\}", 0, allow_braces=True), ("}", 2)
    )
    self.assertEqual(
      decode_sapphire_escape_at(r"\{", 0, allow_braces=False), (r"\{", 2)
    )
    self.assertEqual(
      decode_sapphire_escape_at(r"\'", 0, allow_braces=True), ("'", 2)
    )

  def test_encode_python_string(self):
    self.assertEqual(
      encode_python_string("a\\b\"c\nd\re\tf\x00\x7f"),
      r'"a\\b\"c\nd\re\tf\x00\x7f"',
    )
    # Lone surrogate directly passed to encoder stays valid UTF-8 Python source.
    encoded = encode_python_string("\ud800")
    self.assertEqual(encoded, r'"\ud800"')
    encoded.encode("utf-8")

  def test_encode_lua_string(self):
    self.assertEqual(
      encode_lua_string("a\\b\"c\nd\re\tf\x0010\x7f"),
      r'"a\\b\"c\nd\re\tf\00010\127"',
    )
    # Lone surrogate directly passed to Lua encoder becomes UTF-8 U+FFFD bytes.
    encoded = encode_lua_string("\ud800")
    self.assertEqual(encoded, r'"\239\191\189"')
    encoded.encode("utf-8")


if __name__ == "__main__":
  unittest.main()
