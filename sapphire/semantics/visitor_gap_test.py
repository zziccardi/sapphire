"""Gap-filling semantic tests for the expression, call, member-access,
statement, and collection visitors.

Each case type-checks a small Sapphire program and asserts the diagnostic
produced by a previously unexercised error path.
"""

import unittest

from sapphire.semantics.type_checker import SemanticError
from testing.test_utils import TypeCheckerTestBase

# Declarations shared by every snippet; `S` doubles as a "type expression"
# when used where a runtime value is expected, `Mo` is move-only.
PRELUDE = """
struct S { var a: int; }
struct Mo { var a: int; }
impl Mo { func __del__() {} }
enum E { A, B }
trait Tr { func go(); }
func v() {}
func gen(): Coroutine<int> { yield 1; }
func gen_opt<T>(x: T?, d: T): T { return d; }
func gen_arr<T>(x: [T], d: T): T { return d; }
func gen_map<T>(x: Map<String, T>, d: T): T { return d; }
func gen_co<T>(x: Coroutine<T>, d: T): T { return d; }
"""


class TestVisitorGaps(TypeCheckerTestBase, unittest.TestCase):
  """Diagnostics and inference paths missed by the focused visitor tests."""

  def _expect(self, body: str, message: str, top: str = "") -> None:
    """Checks that `body` (inside `func f`) fails with `message`."""
    code = f"{PRELUDE}\n{top}\nfunc f() {{ {body} }}"
    with self.assertRaises(SemanticError) as ctx:
      self._check(code)
    self.assertIn(message, str(ctx.exception))

  def test_type_used_as_runtime_value(self):
    """Struct names cannot stand in for values in operators and casts."""
    cases = {
      "let a = S + 1;": "Cannot use type 'S' as a runtime value in '+'.",
      "let a = 1 + S;": "Cannot use type 'S' as a runtime value in '+'.",
      "let a = true ? S : 1;": "as a runtime value in ternary branch.",
      "let a = true ? 1 : S;": "as a runtime value in ternary branch.",
      "let a = -S;": "Cannot apply unary operator '-' to type 'S'.",
      "let a = S as int;": "Cannot cast type 'S' as a runtime value.",
      "let a = copy S;": "Cannot copy type 'S'; 'copy' requires a runtime",
      "let a = S[0];": "Cannot index into type 'S'.",
      "let a = [1]; let b = a[S];": "as an index expression.",
      "var a = 1; a = S;": "Cannot use type 'S' as a runtime value.",
      "let a = String.from(S);": "runtime value to String.from().",
      "let a = E.from(S);": "runtime value to E.from().",
      "let a = SharedRef(S);": "Cannot box type 'S'",
    }
    for body, message in cases.items():
      with self.subTest(body=body):
        self._expect(body, message)

  def test_void_expression_misuse(self):
    """`void` call results are rejected in operator-like positions."""
    cases = {
      "let a: int? = 1; let b = a ?? v();": "cannot have type 'void'",
      "let a = true ? v() : v();": "branches cannot have type 'void'",
      "let a = -v();": "to 'void' expression.",
      "let a = v() as int;": "Cannot cast type 'void' to 'int'.",
      "let a = copy v();": "Cannot copy 'void' expression.",
      "let a = v();": "Cannot assign void result of function call",
      "var a = 1; a = v();": "Cannot assign void result of function call",
      "let a = SharedRef(v());": "Cannot box 'void' expression",
    }
    for body, message in cases.items():
      with self.subTest(body=body):
        self._expect(body, message)

  def test_coalesce_and_ternary_type_errors(self):
    """`??` and `?:` reject non-optional or incompatible operands."""
    self._expect(
      "let a: int = 1; let b = a ?? 2;",
      "Left operand of '??' must be an optional type",
    )
    self._expect(
      "let a: int? = 1; let c: String? = none; let b = a ?? c;",
      "Fallback type 'String?' is not compatible",
    )
    self._expect(
      'let a = true ? 1 : "s";',
      "Incompatible types in ternary branches",
    )

  def test_return_and_yield_of_type(self):
    """Returning or yielding a type name is a diagnostic."""
    self._expect("", "Cannot return type 'S'", "func g(): S { return S; }")
    self._expect(
      "", "Cannot yield type 'S'", "func g(): Coroutine<int> { yield S; }"
    )

  def test_module_variable_requires_constant(self):
    """Module-level variables need compile-time constant initializers."""
    self._expect(
      "",
      "must be initialized with a compile-time constant",
      "func c(): int { return 1; }\nlet gv: int = c();",
    )

  def test_unknown_members(self):
    """Unknown members on arrays, maps, coroutines, traits, structs."""
    cases = {
      "let a = [1]; a.zzz();": "Array has no method 'zzz'.",
      'let m = {"a": 1}; m.zzz();': "Map has no method 'zzz'.",
      "var c = gen(); c.zzz();": "Coroutine has no method 'zzz'.",
      "let s = S { a = 1 }; s.zzz();": "Struct 'S' has no member 'zzz'.",
    }
    for body, message in cases.items():
      with self.subTest(body=body):
        self._expect(body, message)
    self._expect(
      "", "Trait 'Tr' has no member 'zzz'.", "func g(t: Tr) { t.zzz(); }"
    )

  def test_array_method_argument_errors(self):
    """Array helper methods validate their arguments."""
    cases = {
      "let a = [1]; let b = a.slice();": "requires mandatory 'start'",
      'let a = [1]; let b = a.slice("x");': "Argument 'start' in .slice()",
      'let a = [1]; let b = a.slice(0, "x");': "Argument 'end' in .slice()",
      "let a = [1]; let b = a.slice(foo = 1);": "Unknown named argument",
      "let a = [1]; let b = a.slice(0, start = 1);": "Duplicate argument",
      "let a = [1]; let b = a.slice(0, 1, 2);": "takes at most 2 arguments",
      '["x"].join("a", "b");': "takes at most 1 argument",
      '["x"].join(1);': "Delimiter 'sep' in .join()",
      'var a = [1]; a.swap(0, "x");': "Argument 'j' in .swap()",
      (
        "var a = [1]; a.sort(by = (x: String, y: String) -> true);"
      ): "Comparator parameter 1 mismatch",
      (
        "let a = [1]; let b = a.filter((x: int, y: int) -> true);"
      ): "predicate must take 1 parameter",
      "let a = [1]; let b = a.first(1);": ".first() takes no arguments.",
      "let a = [1]; a.push(2);": "constant variable 'a'",
    }
    for body, message in cases.items():
      with self.subTest(body=body):
        self._expect(body, message)

  def test_move_only_collection_restrictions(self):
    """Non-in-place helpers reject move-only element/value types."""
    cases = {
      "var a = [Mo { a = 1 }]; let b = a.first();": "move-only type 'Mo'",
      (
        "var a = [Mo { a = 1 }]; let b = a.filter(x -> true);"
      ): "non-in-place '.filter()'",
      "var a = [Mo { a = 1 }]; let b = a.sort();": "non-in-place '.sort()'",
      (
        'var m = {"a": Mo { a = 1 }}; let k = m.values();'
      ): "move-only value type 'Mo'",
      'let m = {"a": 1}; let k = m.keys(1);': ".keys() takes no arguments.",
      'let m = {"a": 1}; let k = m.values(1);': ".values() takes no arguments.",
    }
    for body, message in cases.items():
      with self.subTest(body=body):
        self._expect(body, message)

  def test_generic_inference_through_containers(self):
    """Generic arguments unify through optionals, arrays, maps, coroutines."""
    self._check(
      f"""{PRELUDE}
      func f() {{
        let o: int? = 1;
        let a = [1];
        let m = {{"a": 1}};
        let c = gen();
        let r1 = gen_opt(o, 1);
        let r2 = gen_arr(a, 1);
        let r3 = gen_map(m, 1);
        let r4 = gen_co(c, 1);
      }}
      """
    )


if __name__ == "__main__":
  unittest.main()
