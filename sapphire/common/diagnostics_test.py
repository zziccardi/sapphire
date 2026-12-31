"""Unit tests for sapphire/common/diagnostics.py."""

import os
import tempfile
import unittest

from sapphire.common.diagnostics import (
  Diagnostic,
  RelatedSpan,
  _read_file_lines_cached,
  format_diagnostic,
)


class TestCommonDiagnostics(unittest.TestCase):
  """Verifies diagnostic formatting, tab alignment, and file caching."""

  def test_tab_expansion_caret_alignment(self):
    source = "\tlet x = 1;\n"
    formatted = format_diagnostic(
      error_type="Semantic Error",
      message="bad value",
      file_path="tab.sp",
      line=1,
      column=5,
      length=1,
      source_content=source,
    )
    lines = formatted.splitlines()
    code_line = next(line for line in lines if "let x = 1;" in line)
    caret_line = next(line for line in lines if "^" in line)
    self.assertEqual(caret_line.index("^"), code_line.index("x"))

  def test_read_source_from_disk_and_cache_invalidation(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      path = os.path.join(tmpdir, "sample.sp")
      with open(path, "w", encoding="utf-8") as f:
        f.write("let a = 1;\n")
      st1 = os.stat(path)
      lines1 = _read_file_lines_cached(path, st1.st_mtime_ns, st1.st_size)
      self.assertEqual(lines1, ("let a = 1;\n",))

      formatted = format_diagnostic(
        error_type="Semantic Error",
        message="err",
        file_path=path,
        line=1,
        column=4,
        length=1,
      )
      self.assertIn("let a = 1;", formatted)

      with open(path, "w", encoding="utf-8") as f:
        f.write("let longer_name = 2;\n")
      st2 = os.stat(path)
      lines2 = _read_file_lines_cached(path, st2.st_mtime_ns, st2.st_size)
      self.assertEqual(lines2, ("let longer_name = 2;\n",))

  def test_non_positive_line_and_length(self):
    formatted = format_diagnostic(
      error_type="Error",
      message="general failure",
      file_path="f.sp",
      line=0,
      column=0,
      length=0,
      source_content="let x = 1;",
    )
    self.assertIn("general failure", formatted)
    self.assertNotIn("^", formatted)

  def test_related_spans_format_and_json_dict(self):
    src = "var a = 1;\nlet b = a;\na = 2;\nprint(b);\n"
    rel = RelatedSpan(
      message="borrow created here",
      file_path="demo.sp",
      line=2,
      column=4,
      length=1,
    )
    formatted = format_diagnostic(
      error_type="Semantic Error",
      message="cannot mutate 'a'",
      file_path="demo.sp",
      line=3,
      column=0,
      length=1,
      source_content=src,
      code="E_FROZEN_LVALUE",
      hint="use copy a",
      related=[rel],
    )
    self.assertIn(
      "Semantic Error [E_FROZEN_LVALUE]: demo.sp:3:0 - cannot mutate 'a'",
      formatted,
    )
    self.assertIn("Note: borrow created here (demo.sp:2:4)", formatted)
    self.assertIn("let b = a;", formatted)
    self.assertIn("Hint: use copy a", formatted)

    diag = Diagnostic(
      severity="error",
      code="E_FROZEN_LVALUE",
      message="cannot mutate 'a'",
      file_path="demo.sp",
      line=3,
      column=0,
      length=1,
      hint="use copy a",
      related=[rel],
    )
    as_dict = diag.to_dict()
    self.assertIn("related", as_dict)
    self.assertEqual(
      as_dict["related"],
      [
        {
          "message": "borrow created here",
          "file": "demo.sp",
          "line": 2,
          "column": 4,
          "length": 1,
        }
      ],
    )

    plain = Diagnostic(
      severity="error",
      code="E_TYPE_MISMATCH",
      message="bad",
      file_path="demo.sp",
      line=1,
      column=0,
      length=1,
    )
    self.assertNotIn("related", plain.to_dict())

  def test_non_utf8_file_and_unicode_line_separators(self):
    """DIAG-1: Handles non-UTF-8 files and preserves line numbers with \\x0c/\\u2028/\\u2029."""
    from sapphire.common.diagnostics import get_source_line

    with tempfile.TemporaryDirectory() as tmpdir:
      bad_path = os.path.join(tmpdir, "bad_utf8.sp")
      with open(bad_path, "wb") as f:
        f.write(b"let x = \xff\xfe;\nlet y = 2;\n")
      line1 = get_source_line(1, file_path=bad_path)
      self.assertIsNotNone(line1)
      self.assertIn("let x =", line1 or "")
      self.assertEqual(get_source_line(2, file_path=bad_path), "let y = 2;\n")

    src = 'let a = "hello\x0cworld\u2028foo\u2029bar";\nlet b = 2;\n'
    self.assertEqual(get_source_line(2, source_text=src), "let b = 2;")

  def test_phase4_full_line_caret_and_related_span_without_col_or_line(self):
    """Covers column=None full-line caret rendering and RelatedSpan missing col/line."""
    from sapphire.common.diagnostics import RelatedSpan, format_diagnostic

    src = "  let value = 123;\n"
    rendered = format_diagnostic(
      "error",
      "bad line",
      file_path="demo.sp",
      line=1,
      column=None,
      source_content=src,
    )
    self.assertIn("let value = 123;", rendered)
    self.assertIn("^", rendered)

    rel_no_col = RelatedSpan(
      message="related without col",
      file_path="other.sp",
      line=4,
      column=None,
    )
    rel_no_line = RelatedSpan(
      message="related without line",
      file_path="other.sp",
      line=None,
      column=None,
    )
    rendered_rel = format_diagnostic(
      "error",
      "main error",
      file_path="demo.sp",
      line=1,
      column=2,
      source_content=src,
      related=[rel_no_col, rel_no_line],
    )
    self.assertIn("other.sp:4", rendered_rel)
    self.assertIn("related without col", rendered_rel)
    self.assertIn("related without line", rendered_rel)

  def test_suggest_close_match_and_did_you_mean_hint(self):
    """Covers close-match suggestions, empty inputs, and dunder filtering."""
    from sapphire.common.diagnostics import (
      format_did_you_mean_hint,
      suggest_close_match,
    )

    self.assertIsNone(suggest_close_match("", ["size", "empty"]))
    self.assertIsNone(suggest_close_match("foo", []))
    self.assertIsNone(suggest_close_match("xyzzy", ["size", "empty"]))
    self.assertEqual(suggest_close_match("pus", ["push", "pop"]), "push")
    self.assertEqual(
      format_did_you_mean_hint("siez", ["size", "empty"]),
      "Did you mean 'size'?",
    )
    self.assertIsNone(format_did_you_mean_hint("zzz", ["size", "empty"]))
    # Dunder names are hidden unless the user started typing `__`.
    self.assertIsNone(suggest_close_match("init", ["__init__"]))
    self.assertEqual(suggest_close_match("__ini__", ["__init__"]), "__init__")

  def test_diagnostic_data_roundtrip_and_serialization(self):
    from sapphire.common.diagnostics import (
      ArenaSafeTraitFix,
      ImmutableFieldFix,
      ImmutableMethodFix,
      ImmutableVarFix,
      MoveCopyFix,
      NoneTypoFix,
      ScopedBorrowFix,
      diagnostic_data_from_dict,
    )
    from sapphire.common.error_codes import ERROR_EXPLANATIONS
    from sapphire.common.error_explanations import (
      ERROR_EXPLANATIONS as SPLIT_EXPLANATIONS,
    )

    self.assertIs(ERROR_EXPLANATIONS, SPLIT_EXPLANATIONS)
    payloads = [
      ImmutableVarFix(var_name="x"),
      ImmutableFieldFix(struct_name="Point", field_name="x"),
      ImmutableMethodFix(),
      MoveCopyFix(var_name="res", allow_move=True, allow_copy=True, allow_share=False),
      ArenaSafeTraitFix(trait_name="Drawable"),
      NoneTypoFix(),
      ScopedBorrowFix(root_name="items"),
    ]
    for payload in payloads:
      diag = Diagnostic(severity="error", message="msg", code="E_TEST", data=payload)
      as_dict = diag.to_dict()
      self.assertIn("data", as_dict)
      self.assertEqual(diagnostic_data_from_dict(as_dict["data"]), payload)
      self.assertIs(diagnostic_data_from_dict(payload), payload)
    self.assertIsNone(diagnostic_data_from_dict(None))
    self.assertIsNone(diagnostic_data_from_dict({"kind": "unknown"}))


if __name__ == "__main__":
  unittest.main()
