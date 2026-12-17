"""Unit tests for sapphire/semantics/testing_assertions.py."""

from __future__ import annotations

import contextlib
import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.common.errors import SemanticError
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.testing_assertions import ASSERTION_HANDLERS
from sapphire.semantics.type_checker import TypeChecker


def _check_source(source: str) -> TypeChecker:
  stream = InputStream(source)
  lexer = SapphireLexer(stream)
  tokens = CommonTokenStream(lexer)
  parser = SapphireParser(tokens)
  ast = ASTBuilder().visit(parser.program())
  checker = TypeChecker()
  with contextlib.suppress(SemanticError):
    checker.check(ast)
  return checker


class TestingAssertionsTest(unittest.TestCase):
  def test_all_expected_assertion_handlers_registered(self) -> None:
    expected = {
      "assert_not_none",
      "assert_none",
      "expect_not_none",
      "expect_none",
      "assert_true",
      "assert_false",
      "expect_true",
      "expect_false",
      "assert_eq",
      "assert_ne",
      "expect_eq",
      "expect_ne",
      "assert_almost_eq",
      "expect_almost_eq",
      "fail",
    }
    self.assertEqual(set(ASSERTION_HANDLERS.keys()), expected)

  def test_assert_not_none_narrows_optional(self) -> None:
    src = """
import std.testing as t;

func check(x: int?): int {
  let narrowed: int = t.assert_not_none(x);
  return narrowed;
}
"""
    checker = _check_source(src)
    self.assertEqual(checker.errors, [])

  def test_assert_eq_rejects_incompatible_types_and_unknown_named_arg(
    self,
  ) -> None:
    src = """
import std.testing as t;

func bad() {
  t.assert_eq(1, "two");
  t.assert_eq(1, 2, bogus = "no");
}
"""
    checker = _check_source(src)
    joined = "\n".join(checker.errors)
    self.assertIn("cannot compare incompatible types", joined)
    self.assertIn("Unknown named argument 'bogus'", joined)

  def test_assert_true_warns_on_unidiomatic_equality(self) -> None:
    src = """
import std.testing as t;

func warn_me(a: int, b: int) {
  t.assert_true(a == b);
}
"""
    checker = _check_source(src)
    self.assertEqual(checker.errors, [])
    self.assertTrue(
      any("Unidiomatic assertion 'assert_true'" in w for w in checker.warnings)
    )

  def test_assert_almost_eq_checks_numeric_tolerance_and_message(self) -> None:
    src = """
import std.testing as t;

func check_float() {
  t.assert_almost_eq(actual = 1.0, expected = 1.01, epsilon = 0.05, msg = "ok");
  t.assert_almost_eq("bad", 1.0, tol = "nope", msg = 42);
}
"""
    checker = _check_source(src)
    joined = "\n".join(checker.errors)
    self.assertIn("actual argument expects 'float'", joined)
    self.assertIn("tolerance argument expects 'float'", joined)
    self.assertIn("message argument expects 'String?'", joined)


if __name__ == "__main__":
  unittest.main()
