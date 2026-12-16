"""Unit tests for testing/test_utils.py."""

import sys
import unittest

from testing.test_utils import suppress_output


class TestUtilsTest(unittest.TestCase):

  def test_suppress_output_context_manager(self):
    """Verifies that suppress_output redirects stdout/stderr during context and restores them afterwards."""
    old_stdout = sys.stdout
    old_stderr = sys.stderr

    with suppress_output() as (out_io, err_io):
      self.assertIsNot(sys.stdout, old_stdout)
      self.assertIsNot(sys.stderr, old_stderr)
      print("hello stdout")
      print("hello stderr", file=sys.stderr)

    self.assertIs(sys.stdout, old_stdout)
    self.assertIs(sys.stderr, old_stderr)
    self.assertIn("hello stdout", out_io.getvalue())
    self.assertIn("hello stderr", err_io.getvalue())

  def test_fake_document_and_workspace(self):
    from testing.test_utils import FakeDocument, FakeWorkspace

    doc = FakeDocument("file:///a.sp", "let x = 1;\nlet y = 2;\n", version=2)
    self.assertEqual(doc.lines, ["let x = 1;\n", "let y = 2;\n"])
    self.assertEqual(doc.version, 2)

    ws = FakeWorkspace(
      {"file:///a.sp": doc, "file:///b.sp": "func main() {}"},
      root_path="/repo",
      root_uri="file:///repo",
    )
    self.assertIs(ws.get_text_document("file:///a.sp"), doc)
    self.assertEqual(
      ws.get_text_document("file:///b.sp").source, "func main() {}"
    )
    missing = ws.get_text_document("file:///missing.sp")
    self.assertEqual(missing.source, "")

    added = ws.put_document("file:///c.sp", "let z = 3;")
    self.assertIs(ws.get_text_document("file:///c.sp"), added)

  def test_parse_source_and_check_helpers(self):
    from sapphire.common.errors import SapphireSyntaxError
    from testing.test_utils import (
      TypeCheckerTestBase,
      check_source,
      parse_and_check,
      parse_source,
    )

    ast = parse_source("func main() { let x = 1; }")
    self.assertEqual(len(ast.declarations), 1)

    with self.assertRaises(SapphireSyntaxError):
      parse_source("func broken( {")

    ast2, checker = parse_and_check("func main() { let x: int = 1; }")
    self.assertEqual(len(ast2.declarations), 1)
    self.assertEqual(checker.errors, [])

    from sapphire.common.errors import SapphireTypeError

    checker_ok = check_source("func main() { let x: int = 1; }")
    self.assertEqual(checker_ok.errors, [])
    with self.assertRaises(SapphireTypeError):
      check_source('func main() { let x: int = "nope"; }')

    helper = TypeCheckerTestBase()
    ok_checker = helper._check("func main() {}")
    self.assertEqual(ok_checker.errors, [])
    with self.assertRaises(SyntaxError):
      helper._check("func broken( {")


if __name__ == "__main__":
  unittest.main()
