"""Unit tests for `sapphire/lsp/lexer_utils.py` and `sapphire/lsp/positions.py`."""

from __future__ import annotations

import unittest

from lsprotocol.types import Position, Range

from sapphire.lsp.lexer_utils import (
  is_in_comment_or_string,
  mask_comments_and_strings,
  mask_document_lines,
)
from sapphire.lsp.positions import (
  codepoint_span_to_utf16,
  codepoint_to_utf16,
  cp_range,
  to_utf16_col,
  utf16_to_codepoint,
)


class PositionsTest(unittest.TestCase):
  """Tests UTF-16 / code-point conversion, surrogate pairs, and EOL padding."""

  def test_ascii_and_surrogate_pair_roundtrip(self) -> None:
    line = 'let msg = "😀hi";'
    # '😀' is at codepoint 11 (1 codepoint = 2 UTF-16 units).
    self.assertEqual(codepoint_to_utf16(line, 11), 11)
    self.assertEqual(codepoint_to_utf16(line, 12), 13)
    self.assertEqual(utf16_to_codepoint(line, 13), 12)
    self.assertEqual(codepoint_span_to_utf16(line, 11, 1), (11, 2))
    self.assertEqual(
      cp_range(2, line, 11, 1),
      Range(start=Position(line=2, character=11), end=Position(line=2, character=13)),
    )

  def test_past_eol_padding_and_negative_clamping(self) -> None:
    line = "abc😀"
    # len == 4, UTF-16 len == 5; cp_col == 6 => 5 + (6 - 4) == 7.
    self.assertEqual(codepoint_to_utf16(line, 6), 7)
    self.assertEqual(utf16_to_codepoint(line, 7), 6)
    self.assertEqual(codepoint_to_utf16(line, -3), 0)
    self.assertEqual(utf16_to_codepoint(line, -3), 0)
    self.assertEqual(to_utf16_col([line], 0, 4), 5)
    self.assertEqual(to_utf16_col([line], 9, 4), 4)
    self.assertEqual(to_utf16_col(None, 0, 4), 4)


class LexerUtilsTest(unittest.TestCase):
  """Tests unified comment, string, and f-string scanning and masking."""

  def test_masks_line_and_multiline_block_comments_preserving_indices(
    self,
  ) -> None:
    lines = [
      'let x = 1; // let x = "fake"',
      "/* start block comment",
      "   let x = 2; */ let y = 3;",
    ]
    masked = mask_document_lines(lines)
    self.assertEqual([len(m) for m in masked], [len(line) for line in lines])
    self.assertEqual(masked[0][:10], "let x = 1;")
    self.assertEqual(masked[0][10:].strip(), "")
    self.assertEqual(masked[1].strip(), "")
    self.assertEqual(masked[2].strip(), "let y = 3;")
    self.assertEqual(masked[2].index("let y"), lines[2].index("let y"))

  def test_fstring_nested_braces_and_escaped_braces(self) -> None:
    src = 'let s = f"{{lit}} {Point { x = val }.x} tail";\n'
    # Inside escaped `{{lit}}` -> inside f-string text (True)
    self.assertTrue(is_in_comment_or_string(src, 1, src.index("lit")))
    # Inside `{Point { x = val }.x}` interpolation -> code (False)
    self.assertFalse(is_in_comment_or_string(src, 1, src.index("val")))
    self.assertFalse(is_in_comment_or_string(src, 1, src.index(".x")))
    # After closing `}` in `tail` -> back in f-string text (True)
    self.assertTrue(is_in_comment_or_string(src, 1, src.index("tail")))

    masked = mask_comments_and_strings(src.rstrip("\n"))
    self.assertEqual(len(masked), len(src.rstrip("\n")))
    self.assertNotIn("lit", masked)
    self.assertNotIn("tail", masked)
    self.assertIn("Point { x = val }.x", masked)

  def test_identifier_ending_in_f_before_string_not_fstring(self) -> None:
    src = 'let x = foo("hi {not_code}");\n'
    self.assertTrue(is_in_comment_or_string(src, 1, src.index("not_code")))
    masked = mask_comments_and_strings(src.rstrip("\n"))
    self.assertNotIn("not_code", masked)

  def test_multiline_block_comment_cursor_classification(self) -> None:
    src = "/* line1\n   line2 */\nlet ok = 1;\n"
    self.assertTrue(is_in_comment_or_string(src, 1, 4))
    self.assertTrue(is_in_comment_or_string(src, 2, 5))
    self.assertFalse(is_in_comment_or_string(src, 3, 4))

  def test_escaped_quote_inside_string_and_fstring(self) -> None:
    src = 'let a = "he\\"llo"; let b = f"a\\" {x}";\n'
    self.assertTrue(is_in_comment_or_string(src, 1, src.index("llo")))
    self.assertFalse(is_in_comment_or_string(src, 1, src.index("let b")))
    self.assertFalse(is_in_comment_or_string(src, 1, src.index("x}")))


if __name__ == "__main__":
  unittest.main()
