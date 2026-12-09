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


if __name__ == "__main__":
  unittest.main()
