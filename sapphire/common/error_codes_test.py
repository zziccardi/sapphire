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
    # Unknown code returns None; explanation without example/doc_ref omits them.
    self.assertIsNone(format_error_explanation("E_DOES_NOT_EXIST"))
    syntax_rendered = format_error_explanation("E_SYNTAX")
    assert syntax_rendered is not None
    self.assertNotIn("Example:", syntax_rendered)
    self.assertNotIn("See also:", syntax_rendered)

  def test_all_semantic_error_codes_verified_end_to_end(self):
    """Every semantic ErrorCode is produced end-to-end by TypeChecker."""
    from sapphire.semantics.type_checker import SemanticError, TypeChecker

    cases: list[tuple[str, ErrorCode]] = [
      (
        "func f() { let x = 1; x = 2; }",
        ErrorCode.E_IMMUTABLE_ASSIGN,
      ),
      (
        "struct R { var v: int = 1; }\n"
        "impl R { func __del__() {} }\n"
        "func f() { let a = R {}; let b = move a; let c = a.v; }",
        ErrorCode.E_USE_AFTER_MOVE,
      ),
      (
        "struct R { var v: int = 1; }\n"
        "impl R { func __del__() {} }\n"
        "func f(r: R) { let b = move r; }",
        ErrorCode.E_OWNERSHIP_TRANSFER,
      ),
      (
        "struct Box { var v: int = 1; }\n"
        "func f() {\n"
        "  var xs = [Box {}];\n"
        "  for item in xs { xs.push(Box {}); let _ = item.v; }\n"
        "}",
        ErrorCode.E_FROZEN_LVALUE,
      ),
      (
        "struct Box { var v: int = 1; }\n"
        "func swap_it(var a: Box, var b: Box) {}\n"
        "func f() { var b = Box {}; swap_it(b, b); }",
        ErrorCode.E_BORROW_ALIAS,
      ),
      (
        "struct Box { var v: int = 1; }\n"
        "func f(): () -> int { var b = Box {}; return () -> b.v; }",
        ErrorCode.E_BORROW_ESCAPE,
      ),
      (
        "proto Enemy { var hp: int = 10; }\n"
        "func f(): Enemy { var a = Arena(); return Enemy {} in a; }",
        ErrorCode.E_ARENA_ESCAPE,
      ),
      (
        "struct Parent { var x: int = 0; }\n"
        "struct Child : Parent {}\n"
        "func f() { let c = Child {}; let p = c as Parent; }",
        ErrorCode.E_NO_STRUCT_UPCAST,
      ),
      (
        'func f() { let x: int = "hi"; }',
        ErrorCode.E_TYPE_MISMATCH,
      ),
      (
        "func f() { let x = missing_ident; }",
        ErrorCode.E_UNDEFINED_SYMBOL,
      ),
      (
        "func f() { let x = 1; let x = 2; }",
        ErrorCode.E_DUPLICATE_SYMBOL,
      ),
      (
        "func f() { let x = 1; { let x = 2; } }",
        ErrorCode.E_DUPLICATE_SYMBOL,
      ),
      (
        "func g(a: int, b: int) {}\nfunc f() { g(1); }",
        ErrorCode.E_ARITY_MISMATCH,
      ),
      (
        "enum E { A, B }\n"
        "func f(e: E): int { return match e { E.A -> 1 }; }",
        ErrorCode.E_EXHAUSTIVENESS,
      ),
      (
        'func f(): int { return "nope"; }',
        ErrorCode.E_INVALID_RETURN,
      ),
      (
        "func f() { break; }",
        ErrorCode.E_INVALID_CONTROL_FLOW,
      ),
      (
        'func f() { let x = 1 + "a"; }',
        ErrorCode.E_INVALID_OPERATION,
      ),
      (
        "struct S { var x: int = 0; }\n"
        "func f() { let s = S {}; let n = s as int; }",
        ErrorCode.E_INVALID_CAST,
      ),
      (
        "func f() { let x = 1 ?? 2; }",
        ErrorCode.E_INVALID_OPTIONAL,
      ),
      (
        "struct S { var x: int = 0; }\n"
        "func f() { let s = S {}; let y = s.nope; }",
        ErrorCode.E_INVALID_MEMBER,
      ),
      (
        "func f() { let x = 1; x(); }",
        ErrorCode.E_INVALID_CALL,
      ),
      (
        "struct Box<T> { var v: T; }\nfunc f(b: Box) {}",
        ErrorCode.E_INVALID_GENERIC,
      ),
      (
        "trait T { func run(): int; }\n"
        "struct S {}\n"
        "impl T for S {}",
        ErrorCode.E_INVALID_TRAIT_IMPL,
      ),
      (
        "struct S : S {}",
        ErrorCode.E_INVALID_STRUCT,
      ),
      (
        "struct Plain { var x: int = 0; }\n"
        "func f() { let p = Plain {}; let c = clone p; }",
        ErrorCode.E_INVALID_PROTO,
      ),
      (
        "import nonexistent_module_xyz;",
        ErrorCode.E_INVALID_MODULE,
      ),
      (
        "func f() { yield 1; }",
        ErrorCode.E_INVALID_COROUTINE,
      ),
      (
        "func f(): int { return 1; }\nlet BAD = f();",
        ErrorCode.E_INVALID_CONST,
      ),
      (
        'func f() { let a = [1, 2]; let x = a["k"]; }',
        ErrorCode.E_INVALID_COLLECTION,
      ),
    ]
    covered = set()
    for source, expected_code in cases:
      with self.subTest(expected_code=expected_code):
        ast = parse_source(source)
        checker = TypeChecker(source_content=source)
        with self.assertRaises(SemanticError):
          checker.check(ast)
        codes = [d.code for d in checker.diagnostics]
        self.assertIn(expected_code, codes, f"Got {codes} for:\n{source}")
        covered.add(expected_code)

    # Cross-module encapsulated struct field mutation -> E_ENCAPSULATED_FIELD_MUTATION
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
      mod_path = os.path.join(tmp, "secret.sp")
      with open(mod_path, "w", encoding="utf-8") as fh:
        fh.write(
          "export { Secret }\n"
          "struct Secret { var n: int = 0; }\n"
          "impl Secret { func __init__() { self.n = 0; } }\n"
        )
      main_src = (
        "import secret;\n"
        "func f() { var s = secret.Secret(); s.n = 5; }\n"
      )
      ast = parse_source(main_src)
      checker = TypeChecker(
        source_file_path=os.path.join(tmp, "main.sp"),
        source_content=main_src,
      )
      with self.assertRaises(SemanticError):
        checker.check(ast)
      codes = [d.code for d in checker.diagnostics]
      self.assertIn(ErrorCode.E_ENCAPSULATED_FIELD_MUTATION, codes)
      covered.add(ErrorCode.E_ENCAPSULATED_FIELD_MUTATION)

    # All ErrorCodes except E_SYNTAX (parser) and E_SEMANTIC (fallback).
    expected_all = set(ErrorCode) - {ErrorCode.E_SYNTAX, ErrorCode.E_SEMANTIC}
    self.assertEqual(covered, expected_all)

  def test_fixed_error_code_misclassifications(self):
    """Regresses the previously misclassified semantic error codes."""
    from sapphire.semantics.type_checker import SemanticError, TypeChecker

    cases: list[tuple[str, ErrorCode]] = [
      # 1. Explicit move of frozen variable -> E_FROZEN_LVALUE (not USE_AFTER_MOVE)
      (
        "struct R { var v: int = 1; }\n"
        "impl R { func __del__() {} }\n"
        "func f() {\n"
        "  var r: R? = R {};\n"
        "  if let inner ?= r { let _ = move r; let _ = inner.v; }\n"
        "}",
        ErrorCode.E_FROZEN_LVALUE,
      ),
      # 2. Escaping closure assigned to outer var -> E_BORROW_ESCAPE (not ARENA_ESCAPE)
      (
        "struct Box { var v: int = 1; }\n"
        "func f() {\n"
        "  var outer: (() -> int)? = none;\n"
        "  if true { var b = Box {}; outer = () -> b.v; }\n"
        "}",
        ErrorCode.E_BORROW_ESCAPE,
      ),
      # 3. Returning closure capturing local -> E_BORROW_ESCAPE (not INVALID_RETURN)
      (
        "struct Box { var v: int = 1; }\n"
        "func f(): () -> int { var b = Box {}; return () -> b.v; }",
        ErrorCode.E_BORROW_ESCAPE,
      ),
      # 4. Passing constant variable to var param -> E_IMMUTABLE_ASSIGN (not INVALID_CONST)
      (
        "func inc(var x: int) { x += 1; }\n"
        "func f() { let c = 5; inc(c); }",
        ErrorCode.E_IMMUTABLE_ASSIGN,
      ),
      # 5. Implicit move of frozen non-trivial var -> E_FROZEN_LVALUE (not E_SEMANTIC)
      (
        "struct Box { var v: int = 1; }\n"
        "struct Holder { var xs: [Box]; }\n"
        "func f() {\n"
        "  var xs = [Box {}];\n"
        "  for item in xs { let h = Holder { xs = xs }; let _ = item.v; }\n"
        "}",
        ErrorCode.E_FROZEN_LVALUE,
      ),
      # 6. copy self inside __del__ -> E_OWNERSHIP_TRANSFER (not E_SEMANTIC)
      (
        "struct R { var v: int = 1; }\n"
        "impl R { func __del__() { let _ = copy self; } }",
        ErrorCode.E_OWNERSHIP_TRANSFER,
      ),
    ]
    for source, expected_code in cases:
      with self.subTest(expected_code=expected_code, source=source):
        ast = parse_source(source)
        checker = TypeChecker(source_content=source)
        with self.assertRaises(SemanticError):
          checker.check(ast)
        codes = [d.code for d in checker.diagnostics]
        self.assertIn(expected_code, codes, f"Got {codes} for:\n{source}")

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

  def test_audited_error_codes_and_accurate_hints(self):
    """Verifies audited error codes, hint accuracy, and typo suggestions."""
    from sapphire.semantics.type_checker import SemanticError, TypeChecker

    def _check_diags(source: str):
      checker = TypeChecker(source_content=source)
      with self.assertRaises(SemanticError):
        checker.check(parse_source(source))
      return checker.diagnostics

    # 1. Immutable mutations classify as E_IMMUTABLE_ASSIGN (not E_INVALID_CONST / E_SEMANTIC).
    for src in (
      "struct Box { var x: int = 0; }\n"
      "func f(r: Ref<Box>) { r.x = 1; }",
      "func f() { let xs = [1, 2]; xs.push(3); }",
      "func f() { let xs = [1, 2]; xs[0] = 3; }",
      "struct S { var x: int = 0; }\n"
      "impl S { func bad() { self.x = 1; } }",
      "struct S { var x: int = 0; }\n"
      "func f() { let sr = SharedRef(S {}); sr.x = 1; }",
    ):
      diags = _check_diags(src)
      self.assertEqual(diags[0].code, ErrorCode.E_IMMUTABLE_ASSIGN, msg=src)

    # 2. Coroutine var param and RAII across yield -> E_INVALID_COROUTINE with accurate hints.
    coro_var_diags = _check_diags(
      "func steps(var n: int): Coroutine<int> { yield n; }"
    )
    self.assertEqual(coro_var_diags[0].code, ErrorCode.E_INVALID_COROUTINE)
    self.assertNotIn("Ref<T>", coro_var_diags[0].hint or "")
    self.assertIn("var func", coro_var_diags[0].hint or "")

    coro_param_raii_diags = _check_diags(
      "struct Box { var x: int = 0; }\n"
      "func steps(r: Ref<Box>): Coroutine<int> { yield r.x; }"
    )
    self.assertEqual(coro_param_raii_diags[0].code, ErrorCode.E_INVALID_COROUTINE)
    self.assertIn("Parameter 'r'", coro_param_raii_diags[0].hint or "")
    self.assertNotIn("Wrap 'r'", coro_param_raii_diags[0].hint or "")

    coro_local_raii_diags = _check_diags(
      "struct Guard { var x: int = 0; }\n"
      "impl Guard { func __del__() {} }\n"
      "func steps(): Coroutine<int> { let g = Guard {}; yield g.x; }"
    )
    self.assertEqual(coro_local_raii_diags[0].code, ErrorCode.E_INVALID_COROUTINE)
    self.assertIn("Wrap 'g'", coro_local_raii_diags[0].hint or "")

    # 3. Map & fixed-size array for-in freeze hints never suggest .filter(in_place=true).
    map_frozen = _check_diags(
      'func main() { var m = {"a": 1}; for k, v in m { m.remove(k); } }'
    )
    self.assertEqual(map_frozen[0].code, ErrorCode.E_FROZEN_LVALUE)
    self.assertNotIn(".filter(", map_frozen[0].hint or "")
    self.assertIn("Maps are frozen", map_frozen[0].hint or "")

    fixed_frozen = _check_diags(
      "func main() { var a: [int; 2] = [1, 2]; for x in a { a[0] = 9; } }"
    )
    self.assertEqual(fixed_frozen[0].code, ErrorCode.E_FROZEN_LVALUE)
    self.assertNotIn(".filter(", fixed_frozen[0].hint or "")
    self.assertIn("Fixed-size arrays are frozen", fixed_frozen[0].hint or "")

    # 4. Field-borrow freeze and method/free-fn aliasing suggest copying the field path.
    field_alias = _check_diags(
      "struct Inner { var v: int = 1; }\n"
      "struct Outer { var inner: Inner; }\n"
      "impl Outer { var func bump(i: Inner) { self.inner.v += i.v; } }\n"
      "func main() { var o = Outer { inner = Inner {} }; o.bump(o.inner); }"
    )
    self.assertEqual(field_alias[0].code, ErrorCode.E_BORROW_ALIAS)
    self.assertIn("copy o.inner", field_alias[0].hint or "")

    free_alias = _check_diags(
      "struct Inner { var v: int = 1; }\n"
      "struct Outer { var inner: Inner; }\n"
      "func bump(var o: Outer, i: Inner) { o.inner.v += i.v; }\n"
      "func main() { var o = Outer { inner = Inner {} }; bump(o, o.inner); }"
    )
    self.assertEqual(free_alias[0].code, ErrorCode.E_BORROW_ALIAS)
    self.assertIn("Mutably borrowing 'o'", free_alias[0].hint or "")
    self.assertIn("copy o.inner", free_alias[0].hint or "")

    # 5. Type-aware use-after-move and loop-move hints (SharedRef, copyable, move-only).
    sr_uam = _check_diags(
      "struct Box { var v: int = 1; }\n"
      "func main() { let s = SharedRef(Box {}); let t = move s; let _ = s.v; }"
    )
    self.assertIn("s.share()", sr_uam[0].hint or "")

    raii_uam = _check_diags(
      "struct R { var v: int = 1; }\n"
      "impl R { func __del__() {} }\n"
      "func main() { let r = R {}; let t = move r; let _ = r.v; }"
    )
    self.assertNotIn("copy r", raii_uam[0].hint or "")

    sr_loop = _check_diags(
      "struct Box { var v: int = 1; }\n"
      "func main() { let s = SharedRef(Box {}); while true { let _ = move s; } }"
    )
    self.assertIn("s.share()", sr_loop[0].hint or "")

    raii_loop = _check_diags(
      "struct R { var v: int = 1; }\n"
      "impl R { func __del__() {} }\n"
      "func main() { let r = R {}; while true { let _ = move r; } }"
    )
    self.assertNotIn("copy r", raii_loop[0].hint or "")

    # 6. Moved-var member/index access -> E_USE_AFTER_MOVE; destructor self escape -> E_OWNERSHIP_TRANSFER.
    moved_idx = _check_diags(
      "func main() { let xs = [1, 2]; let ys = move xs; let _ = xs[0]; }"
    )
    self.assertTrue(any(d.code == ErrorCode.E_USE_AFTER_MOVE for d in moved_idx))

    dtor_escape = _check_diags(
      "struct R { var v: int = 1; }\n"
      "func peek(r: R) {}\n"
      "impl R { func __del__() { peek(self); } }"
    )
    self.assertEqual(dtor_escape[0].code, ErrorCode.E_OWNERSHIP_TRANSFER)

    borrowed_view_escape = _check_diags(
      "struct Item { var v: int = 1; }\n"
      "func leak(m: [String: Item]): Item? { return m.get(\"a\"); }"
    )
    self.assertEqual(
      borrowed_view_escape[0].code, ErrorCode.E_OWNERSHIP_TRANSFER
    )

    # 7. const_eval hides AST node names; clone 42 gives single E_INVALID_PROTO error.
    const_match = _check_diags(
      "let X = match 1 { 1 -> 2, ... -> 3 };\nfunc main() {}"
    )
    self.assertNotIn("MatchExprNode", const_match[0].message)
    self.assertIn("Match expressions", const_match[0].message)

    clone_int = _check_diags("func main() { let x = clone 42; }")
    self.assertEqual(len(clone_int), 1)
    self.assertEqual(clone_int[0].code, ErrorCode.E_INVALID_PROTO)
    self.assertIn("'proto' instance", clone_int[0].message)

    # 8. Deterministic exhaustiveness listing and struct-without-__init__ hint.
    ex_enum = _check_diags(
      "enum Color { Red, Green, Blue }\n"
      "func f(c: Color): int { return match c { Color.Red -> 1 }; }"
    )
    self.assertIn("Missing cases: 'Green', 'Blue'", ex_enum[0].message)
    self.assertIsNotNone(ex_enum[0].hint)

    ex_opt_bool = _check_diags(
      "func f(b: bool?): int { return match b { true -> 1 }; }"
    )
    self.assertIn("Missing cases: 'none', 'false'", ex_opt_bool[0].message)

    no_init = _check_diags(
      "struct Pt { var x: int = 0; }\nfunc main() { let p = Pt(); }"
    )
    self.assertEqual(no_init[0].code, ErrorCode.E_INVALID_STRUCT)
    self.assertIn("Pt { field = value", no_init[0].hint or "")

    # 9. Close-match typo hints on String, Array, Map, Enum, Trait, and Struct.
    for src, expected_hint in (
      ('func f() { let _ = "hi".siez(); }', "Did you mean 'size'?"),
      ("func f() { var a = [1]; a.pus(2); }", "Did you mean 'push'?"),
      ('func f() { var m = {"a": 1}; let _ = m.contians("a"); }', "Did you mean 'contains'?"),
      ("enum Dir { North, South }\nfunc f() { let _ = Dir.Norht; }", "Did you mean 'North'?"),
      (
        "struct Pt { var alpha: int = 0; }\nfunc f() { let p = Pt { alhpa = 1 }; }",
        "Did you mean 'alpha'?",
      ),
      (
        "struct Pt { var alpha: int = 0; }\nfunc f() { var p = Pt {}; p.alhpa = 1; }",
        "Did you mean 'alpha'?",
      ),
      (
        "struct Pt { var alpha: int = 0; }\nfunc f() { let p = Pt {}; let _ = p.alhpa; }",
        "Did you mean 'alpha'?",
      ),
    ):
      diags = _check_diags(src)
      self.assertEqual(diags[0].hint, expected_hint, msg=src)

  def test_warning_codes_end_to_end(self):
    from sapphire.common.error_codes import (
      WARNING_EXPLANATIONS,
      WarningCode,
      format_error_explanation,
      get_error_explanation,
    )
    from sapphire.semantics.type_checker import TypeChecker

    # Every WarningCode must have a complete explanation entry.
    for code in WarningCode:
      self.assertIn(code, WARNING_EXPLANATIONS)
      exp = WARNING_EXPLANATIONS[code]
      self.assertEqual(exp.code, code.value)
      self.assertTrue(exp.title and exp.why and exp.how_to_fix)
      self.assertIsNotNone(get_error_explanation(code.value))
      self.assertIsNotNone(get_error_explanation(code.value.lower()))
      self.assertIsNotNone(get_error_explanation(code.value.removeprefix("W_")))
      rendered = format_error_explanation(code.value)
      self.assertIn(code.value, rendered or "")
    self.assertIsNone(get_error_explanation("W_DOES_NOT_EXIST"))

    source = (
      "import std.math;\n"
      "func main() {\n"
      "  let unused_val = 1;\n"
      "}\n"
    )
    ast = parse_source(source)
    checker = TypeChecker(source_content=source)
    checker.check(ast)
    codes = [d.code for d in checker.diagnostics]
    self.assertEqual(
      codes,
      [WarningCode.W_UNUSED_IMPORT, WarningCode.W_UNUSED_VARIABLE],
    )

    move_source = (
      "struct Box { var n: int = 0; }\n"
      "func make(): Box {\n"
      "  let b = Box { n = 1 };\n"
      "  return move b;\n"
      "}\n"
    )
    move_checker = TypeChecker(source_content=move_source)
    move_checker.check(parse_source(move_source))
    self.assertEqual(
      [d.code for d in move_checker.diagnostics],
      [WarningCode.W_REDUNDANT_MOVE],
    )

  def test_cross_language_member_and_ident_recovery_hints(self):
    import contextlib

    from sapphire.semantics.type_checker import TypeChecker

    def _first_hint(src: str) -> str | None:
      ast = parse_source(src)
      checker = TypeChecker(source_content=src)
      with contextlib.suppress(Exception):
        checker.check(ast)
      return next((d.hint for d in checker.diagnostics if d.hint), None)

    for src, expected in (
      ("func f() { var a = [1]; let _ = a.len(); }", ".size()"),
      ("func f() { var a = [1]; a.append(2); }", ".push(value)"),
      ('func f() { var m = {"a": 1}; let _ = m.get_mut("a"); }', "if var v ?="),
      ('func f() { var m = {"a": 1}; let _ = m.contains_key("a"); }', ".contains(key)"),
      ('func f() { var m = {"a": 1}; m.delete("a"); }', ".remove(key)"),
      ('func f() { let _ = "hi".substr(0, 1); }', ".slice(start, end)"),
      ('func f() { let _ = "hi".trim(); }', ".strip()"),
      ("func f() { let _ = len([1]); }", "global 'len()'"),
      ("func f() { let _ = str(1); }", "global 'str()'"),
      ("func f() { let _ = True; }", "'true' and 'false'"),
    ):
      hint = _first_hint(src)
      self.assertIn(expected, hint or "", msg=f"{src} -> {hint}")


if __name__ == "__main__":
  unittest.main()
