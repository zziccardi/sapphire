"""Unit tests for tools/diff_coverage.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from testing.test_utils import suppress_output
from tools import diff_coverage


class DiffCoverageTest(unittest.TestCase):
  """Tests git diff parsing, file filtering, reporting, and CLI enforcement."""

  def test_is_tracked_python_file_filters_match_coveragerc(self):
    self.assertTrue(diff_coverage.is_tracked_python_file("sapphire/foo.py"))
    self.assertTrue(diff_coverage.is_tracked_python_file("tools/bar.py"))
    self.assertTrue(diff_coverage.is_tracked_python_file("testing/baz.py"))
    self.assertFalse(diff_coverage.is_tracked_python_file("docs/readme.md"))
    self.assertFalse(diff_coverage.is_tracked_python_file("web/app.py"))
    self.assertFalse(
      diff_coverage.is_tracked_python_file("sapphire/parser/gen/Lexer.py")
    )
    self.assertFalse(
      diff_coverage.is_tracked_python_file(
        "sapphire/code_gen/runtime/python_runtime_body.py"
      )
    )
    self.assertFalse(
      diff_coverage.is_tracked_python_file("sapphire/__init__.py")
    )
    self.assertFalse(
      diff_coverage.is_tracked_python_file("sapphire/foo_test.py")
    )
    self.assertFalse(
      diff_coverage.is_tracked_python_file("sapphire/run_sample.py")
    )

  def test_parse_changed_lines_handles_adds_deletes_and_dev_null(self):
    diff_text = "\n".join(
      [
        "diff --git a/sapphire/a.py b/sapphire/a.py",
        "--- a/sapphire/a.py",
        "+++ b/sapphire/a.py",
        "@@ -10,0 +11,3 @@ def f():",
        "+x = 1",
        "+y = 2",
        "+z = 3",
        "@@ -20,2 +23,0 @@",
        "-old1",
        "-old2",
        "@@ -30 +31 @@",
        "-old",
        "+new",
        "diff --git a/sapphire/deleted.py b/sapphire/deleted.py",
        "--- a/sapphire/deleted.py",
        "+++ /dev/null",
        "@@ -1,2 +0,0 @@",
        "-a",
        "-b",
        "diff --git a/sapphire/no_prefix.py b/sapphire/no_prefix.py",
        "+++ sapphire/no_prefix.py",
        "@@ invalid header",
        "@@ -1 +1 @@",
        "+ok",
      ]
    )
    parsed = diff_coverage.parse_changed_lines(diff_text)
    self.assertEqual(parsed["sapphire/a.py"], {11, 12, 13, 31})
    self.assertEqual(parsed["sapphire/no_prefix.py"], {1})
    self.assertNotIn("sapphire/deleted.py", parsed)

  def test_format_line_ranges(self):
    self.assertEqual(diff_coverage._format_line_ranges([]), "")
    self.assertEqual(diff_coverage._format_line_ranges([5]), "5")
    self.assertEqual(
      diff_coverage._format_line_ranges([1, 2, 3, 7, 9, 10]),
      "1-3, 7, 9-10",
    )

  def test_run_diff_coverage_pass_fail_empty_and_missing_db(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      cov_file = root / ".coverage"
      with suppress_output():
        rc_missing = diff_coverage.run_diff_coverage(
          coverage_file=str(cov_file),
          diff_text="",
          repo_root=root,
        )
      self.assertEqual(rc_missing, 2)

      cov_file.write_text("", encoding="utf-8")
      src = root / "sapphire" / "mod.py"
      src.parent.mkdir(parents=True)
      src.write_text("x = 1\ny = 2\nz = 3\nw = 4\n", encoding="utf-8")

      fake_cov = MagicMock()
      fake_cov.analysis2.return_value = (
        str(src),
        [1, 2, 3, 4],
        [],
        [4],
        "4",
      )
      diff_all_four = (
        "+++ b/sapphire/mod.py\n"
        "@@ -1,0 +1,4 @@\n"
        "+++ b/sapphire/mod_test.py\n"
        "@@ -1,0 +1,2 @@\n"
        "+++ b/sapphire/missing.py\n"
        "@@ -1,0 +1,2 @@\n"
      )
      diff_non_exec = "+++ b/sapphire/mod.py\n@@ -1,0 +99,1 @@\n"

      with patch("coverage.Coverage", return_value=fake_cov):
        with suppress_output() as (out, err):
          rc_pass = diff_coverage.run_diff_coverage(
            fail_under=75.0,
            coverage_file=str(cov_file),
            diff_text=diff_all_four,
            repo_root=root,
          )
        self.assertEqual(rc_pass, 0)
        self.assertIn("75.00%", out.getvalue())
        self.assertEqual(err.getvalue(), "")

        with suppress_output() as (_, err):
          rc_fail = diff_coverage.run_diff_coverage(
            fail_under=95.0,
            coverage_file=str(cov_file),
            diff_text=diff_all_four,
            repo_root=root,
          )
        self.assertEqual(rc_fail, 1)
        self.assertIn("75.00% < required 95.0%", err.getvalue())

        with suppress_output() as (out, _):
          rc_empty = diff_coverage.run_diff_coverage(
            fail_under=95.0,
            coverage_file=str(cov_file),
            diff_text=diff_non_exec,
            repo_root=root,
          )
        self.assertEqual(rc_empty, 0)
        self.assertIn("no executable Python lines changed", out.getvalue())

  def test_get_git_diff_and_main_cli_error_handling(self):
    class OkProc:
      returncode = 0
      stdout = "+++ b/sapphire/a.py\n"
      stderr = ""

    class FailProc:
      returncode = 128
      stdout = ""
      stderr = "unknown revision"

    with patch.object(
      diff_coverage.subprocess, "run", return_value=OkProc()
    ):
      self.assertEqual(diff_coverage.get_git_diff("origin/main"), OkProc.stdout)

    with (
      patch.object(diff_coverage.subprocess, "run", return_value=FailProc()),
      self.assertRaises(RuntimeError),
    ):
      diff_coverage.get_git_diff("bad-ref")

    with (
      patch.object(
        diff_coverage,
        "run_diff_coverage",
        side_effect=RuntimeError("git boom"),
      ),
      suppress_output() as (_, err),
    ):
      rc = diff_coverage.main(["--base", "origin/main", "--fail-under", "95"])
    self.assertEqual(rc, 2)
    self.assertIn("git boom", err.getvalue())


if __name__ == "__main__":
  unittest.main()
