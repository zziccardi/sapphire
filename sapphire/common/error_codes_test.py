"""Unit tests for src/common/error_codes.py."""

import unittest

from sapphire.common.error_codes import ErrorCode, classify_error_code
from testing.test_utils import parse_source


class TestErrorCodes(unittest.TestCase):
  """Verifies ErrorCode classification and TypeChecker diagnostic codes."""

  def test_classify_error_code_matches_major_categories(self):
    cases = [
      ("Use of moved variable 'x'", ErrorCode.E_USE_AFTER_MOVE),
      ("Cannot assign to immutable variable 'x'", ErrorCode.E_IMMUTABLE_ASSIGN),
      ("Mutable borrow aliasing violation", ErrorCode.E_BORROW_ALIAS),
      ("Closure captures local variable 'x'", ErrorCode.E_BORROW_ESCAPE),
      ("Proto value cannot escape arena scope", ErrorCode.E_ARENA_ESCAPE),
      ("Non-exhaustive match expression", ErrorCode.E_EXHAUSTIVENESS),
      ("Undefined variable 'foo'", ErrorCode.E_UNDEFINED_SYMBOL),
      ("Duplicate field 'x'", ErrorCode.E_DUPLICATE_SYMBOL),
      ("Function 'f' expects 2 arguments, got 1", ErrorCode.E_ARITY_MISMATCH),
      ("Cannot cast Child as Parent", ErrorCode.E_INVALID_CAST),
      ("Function must return 'int'", ErrorCode.E_INVALID_RETURN),
      ("'break' outside of loop", ErrorCode.E_INVALID_CONTROL_FLOW),
      ("Cannot yield outside coroutine", ErrorCode.E_INVALID_COROUTINE),
      ("Trait method not implemented", ErrorCode.E_INVALID_TRAIT_IMPL),
      ("Cannot clone non-proto struct", ErrorCode.E_INVALID_PROTO),
      ("Cannot import module 'missing'", ErrorCode.E_INVALID_MODULE),
      ("Generic struct 'Box' requires type argument", ErrorCode.E_INVALID_GENERIC),
      ("Cannot coalesce non-optional value", ErrorCode.E_INVALID_OPTIONAL),
      ("Struct 'S' has no member 'foo'", ErrorCode.E_INVALID_MEMBER),
      ("Expression is not callable", ErrorCode.E_INVALID_CALL),
      ("Expected constant expression", ErrorCode.E_INVALID_CONST),
      ("Array index must be integer", ErrorCode.E_INVALID_COLLECTION),
      ("Invalid struct declaration", ErrorCode.E_INVALID_STRUCT),
      ("Cannot assign 'String' to 'int'", ErrorCode.E_TYPE_MISMATCH),
      ("Invalid binary operator '+'", ErrorCode.E_INVALID_OPERATION),
      ("Something completely unexpected", ErrorCode.E_SEMANTIC),
    ]
    for msg, expected in cases:
      with self.subTest(msg=msg):
        self.assertEqual(classify_error_code(msg), expected)

  def test_type_checker_populates_diagnostic_codes(self):
    from sapphire.semantics.type_checker import SemanticError, TypeChecker

    cases = [
      (
        "func f() { let x = 1; x = 2; }",
        ErrorCode.E_IMMUTABLE_ASSIGN,
      ),
      (
        "func f() { let y = unknown_var; }",
        ErrorCode.E_UNDEFINED_SYMBOL,
      ),
      (
        "func f() { let x: int = \"hi\"; }",
        ErrorCode.E_TYPE_MISMATCH,
      ),
      (
        "func add(a: int, b: int): int { return a + b; }\n"
        "func f() { let r = add(1); }",
        ErrorCode.E_ARITY_MISMATCH,
      ),
      (
        "func g(x: int) {}\nfunc f() { g(\"hi\"); }",
        ErrorCode.E_TYPE_MISMATCH,
      ),
      (
        "func f(): int { return \"hi\"; }",
        ErrorCode.E_INVALID_RETURN,
      ),
      (
        "func f() { let a: [int] = [\"hi\"]; }",
        ErrorCode.E_TYPE_MISMATCH,
      ),
      (
        "struct Box<T> { let v: T; }\n"
        "func f() { let b = Box { v = 1 }; }",
        ErrorCode.E_INVALID_GENERIC,
      ),
    ]
    for source, expected_code in cases:
      with self.subTest(expected_code=expected_code, source=source):
        ast = parse_source(source)
        checker = TypeChecker(source_content=source)
        with self.assertRaises(SemanticError):
          checker.check(ast)
        self.assertTrue(len(checker.diagnostics) >= 1)
        self.assertEqual(checker.diagnostics[0].code, expected_code)

  def test_error_explanations_complete_and_formatted(self):
    from sapphire.common.error_codes import (
      ERROR_EXPLANATIONS,
      format_error_explanation,
      get_error_explanation,
    )

    for code in ErrorCode:
      self.assertIn(code, ERROR_EXPLANATIONS)
      exp = ERROR_EXPLANATIONS[code]
      self.assertEqual(exp.code, code.value)
      self.assertTrue(exp.title.strip())
      self.assertTrue(exp.why.strip())
      self.assertTrue(exp.how_to_fix.strip())

    # Case-insensitive and optional E_ prefix.
    self.assertIsNotNone(get_error_explanation("e_frozen_lvalue"))
    self.assertIsNotNone(get_error_explanation("FROZEN_LVALUE"))
    self.assertIsNone(get_error_explanation(""))
    self.assertIsNone(get_error_explanation("E_DOES_NOT_EXIST"))

    rendered = format_error_explanation("E_FROZEN_LVALUE")
    assert rendered is not None
    self.assertIn("E_FROZEN_LVALUE", rendered)
    self.assertIn("Why:", rendered)
    self.assertIn("How to fix:", rendered)
    self.assertIn("Example:", rendered)
    self.assertIn("docs/ownership.md#", rendered)

  def test_pg9_ignores_quoted_identifiers_and_uses_word_boundaries(self):
    """PG-9: User identifiers and hints do not trigger wrong error codes."""
    from sapphire.semantics.type_checker import SemanticError, TypeChecker

    cases = [
      ("func main() { let x = battle_arena; }", ErrorCode.E_UNDEFINED_SYMBOL),
      (
        "func main() { let arena_id = 1; let arena_id = 2; }",
        ErrorCode.E_DUPLICATE_SYMBOL,
      ),
      ("func main() { let x = escape_key; }", ErrorCode.E_UNDEFINED_SYMBOL),
      (
        "struct Protocol {}\nfunc main() { let p: Protocol = 123; }",
        ErrorCode.E_TYPE_MISMATCH,
      ),
      (
        "struct VanillaCake {}\n"
        "func main() { let c = VanillaCake {}; let x = c.flavor; }",
        ErrorCode.E_INVALID_MEMBER,
      ),
      (
        "func main() { let m: int = match true { true -> {}, false -> 1 }; }",
        ErrorCode.E_INVALID_CONTROL_FLOW,
      ),
      (
        "struct Node<T> { var next: Node<T>?; }\n"
        "func main() { let n: Node<int>? = none; }",
        ErrorCode.E_INVALID_STRUCT,
      ),
    ]
    for source, expected_code in cases:
      with self.subTest(expected_code=expected_code, source=source):
        ast = parse_source(source)
        checker = TypeChecker(source_content=source)
        with self.assertRaises(SemanticError):
          checker.check(ast)
        self.assertEqual(checker.diagnostics[0].code, expected_code)


if __name__ == "__main__":
  unittest.main()
