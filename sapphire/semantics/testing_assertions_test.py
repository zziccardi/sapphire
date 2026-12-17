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

  def test_assert_almost_eq_checks_numeric_epsilon_and_message(self) -> None:
    src = """
import std.testing as t;

func check_float() {
  t.assert_almost_eq(actual = 1.0, expected = 1.01, epsilon = 0.05, msg = "ok");
  t.assert_almost_eq("bad", 1.0, epsilon = "nope", msg = 42);
}
"""
    checker = _check_source(src)
    joined = "\n".join(checker.errors)
    self.assertIn("actual argument expects 'float'", joined)
    self.assertIn("epsilon argument expects 'float'", joined)
    self.assertIn("message argument expects 'String?'", joined)

  def test_legacy_shortened_aliases_rejected(self) -> None:
    src = """
import std.testing as t;

func bad_aliases() {
  t.assert_almost_eq(1.0, 1.01, tol = 0.05);
  t.assert_almost_eq(1.0, 1.01, eps = 0.05);
  t.assert_almost_eq(a = 1.0, b = 1.01);
  t.assert_eq(a = 1, b = 1);
  t.expect_ne(a = 1, b = 2);
}
"""
    checker = _check_source(src)
    joined = "\n".join(checker.errors)
    for bad_name in ("tol", "eps", "a", "b"):
      self.assertIn(f"Unknown named argument '{bad_name}'", joined)

  def test_duplicate_and_missing_required_args_rejected(self) -> None:
    src = """
import std.testing as t;

func bad_bindings() {
  t.assert_eq(1, 2, actual = 3);
  t.assert_almost_eq(1.0, 2.0, 0.01, epsilon = 0.02);
  t.assert_eq(1, msg = "missing expected");
  t.assert_almost_eq(1.0, msg = "missing expected");
  t.assert_true(msg = "missing cond");
  t.assert_none(msg = "missing opt");
}
"""
    checker = _check_source(src)
    joined = "\n".join(checker.errors)
    self.assertIn("Multiple values provided for parameter 'actual'", joined)
    self.assertIn("Multiple values provided for parameter 'epsilon'", joined)
    self.assertIn(
      "Missing required argument 'expected' for 'assert_eq'", joined
    )
    self.assertIn(
      "Missing required argument 'expected' for 'assert_almost_eq'", joined
    )
    self.assertIn("Missing required argument 'cond' for 'assert_true'", joined)
    self.assertIn("Missing required argument 'opt' for 'assert_none'", joined)

  def test_call_resolution_populates_omitted_and_reordered_slots(self) -> None:
    src = """
import std.testing as t;

func next_val(): int { return 1; }

func check_resolutions() {
  t.assert_almost_eq(1.0, 1.000001, msg = "skipped eps");
  t.assert_eq(expected = next_val(), actual = next_val());
}
"""
    checker = _check_source(src)
    self.assertEqual(checker.errors, [])
    resolutions = list(checker.context.call_resolutions.values())
    by_member = {
      len(res.resolved_arguments or []): res
      for res in resolutions
      if res.resolved_arguments is not None
    }
    # assert_almost_eq(1.0, 1.000001, msg = "skipped eps") -> 4 slots, slot 2 omitted
    almost_res = by_member[4]
    self.assertEqual(almost_res.omitted_arg_slots, {2})
    self.assertEqual(almost_res.eval_order_slots, [0, 1, 3])
    self.assertFalse(almost_res.requires_eval_order_temps)
    # assert_eq(expected = next_val(), actual = next_val()) -> 2 slots, reordered impure
    eq_res = by_member[2]
    self.assertEqual(eq_res.omitted_arg_slots, set())
    self.assertEqual(eq_res.eval_order_slots, [1, 0])
    self.assertTrue(eq_res.requires_eval_order_temps)


if __name__ == "__main__":
  unittest.main()
