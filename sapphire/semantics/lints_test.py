"""Unit and integration tests for semantic lints in src/semantics/lints.py."""

import unittest
from types import SimpleNamespace

from antlr4 import CommonTokenStream, InputStream

from sapphire.parser.ast import (
    ArgumentNode,
    BinaryOpNode,
    BlockNode,
    CallNode,
    GuardStmtNode,
    IdentifierNode,
    IndexExprNode,
    LiteralNode,
    MemberAccessNode,
    TraitMemberNode,
    UnaryOpNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.lints import (
    _collect_contains_in_and_chain,
    _exprs_equal,
    _is_matching_map_get,
    _is_mutable_lvalue,
    _is_rooted_at_matching_index,
    _scan_subtrees_for_map_access,
    check_guard_contains_access,
)
from sapphire.semantics.symbol_table import (
    FunctionSymbol,
    FunctionType,
    MapType,
    OptionalType,
    PrimitiveType,
    RefType,
    SymbolTable,
    TraitType,
)
from sapphire.semantics.type_checker import TypeChecker


def _check_code(code: str) -> TypeChecker:
  lexer = SapphireLexer(InputStream(code))
  parser = SapphireParser(CommonTokenStream(lexer))
  ast = ASTBuilder().visitProgram(parser.program())
  checker = TypeChecker()
  checker.check(ast)
  return checker


class TestLintsHelpers(unittest.TestCase):
  """Unit tests for helper functions in src/semantics/lints.py."""

  def test_exprs_equal_variants(self):
    self.assertFalse(_exprs_equal(None, IdentifierNode("a")))
    self.assertFalse(_exprs_equal(IdentifierNode("a"), LiteralNode(1, "int")))

    m1 = MemberAccessNode(IdentifierNode("s"), "m", False)
    m2 = MemberAccessNode(IdentifierNode("s"), "m", False)
    m3 = MemberAccessNode(IdentifierNode("s"), "m", True)
    self.assertTrue(_exprs_equal(m1, m2))
    self.assertFalse(_exprs_equal(m1, m3))

    i1 = IndexExprNode(IdentifierNode("arr"), LiteralNode(0, "int"))
    i2 = IndexExprNode(IdentifierNode("arr"), LiteralNode(0, "int"))
    i3 = IndexExprNode(IdentifierNode("arr"), LiteralNode(1, "int"))
    self.assertTrue(_exprs_equal(i1, i2))
    self.assertFalse(_exprs_equal(i1, i3))

    u1 = UnaryOpNode("-", IdentifierNode("x"))
    u2 = UnaryOpNode("-", IdentifierNode("x"))
    self.assertTrue(_exprs_equal(u1, u2))

    b1 = BinaryOpNode(IdentifierNode("x"), "+", LiteralNode(1, "int"))
    b2 = BinaryOpNode(IdentifierNode("x"), "+", LiteralNode(1, "int"))
    b3 = BinaryOpNode(IdentifierNode("x"), "-", LiteralNode(1, "int"))
    self.assertTrue(_exprs_equal(b1, b2))
    self.assertFalse(_exprs_equal(b1, b3))

    # Unsupported node type returns False even when types match
    c1 = CallNode(IdentifierNode("f"), [])
    c2 = CallNode(IdentifierNode("f"), [])
    self.assertFalse(_exprs_equal(c1, c2))

  def test_collect_contains_none_condition(self):
    self.assertEqual(_collect_contains_in_and_chain(None, {}), [])

  def test_is_matching_map_get_and_rooted_index(self):
    recv = IdentifierNode("m")
    key = IdentifierNode("k")

    get_call = CallNode(
        MemberAccessNode(IdentifierNode("m"), "get", False),
        [ArgumentNode(None, IdentifierNode("k"))],
    )
    self.assertTrue(_is_matching_map_get(get_call, recv, key))

    nested_idx = IndexExprNode(
        IndexExprNode(IdentifierNode("m"), IdentifierNode("k")),
        LiteralNode(0, "int"),
    )
    self.assertTrue(_is_rooted_at_matching_index(nested_idx, recv, key))

    nested_member = MemberAccessNode(
        IndexExprNode(IdentifierNode("m"), IdentifierNode("k")),
        "val",
        False,
    )
    self.assertTrue(_is_rooted_at_matching_index(nested_member, recv, key))

    self.assertFalse(_is_rooted_at_matching_index(LiteralNode(1, "int"), recv, key))
    self.assertFalse(_is_rooted_at_matching_index(None, recv, key))

  def test_is_mutable_lvalue_edge_cases(self):
    sym_table = SymbolTable()
    sym_table.define(
        "fn",
        FunctionSymbol("fn", FunctionType([], PrimitiveType("void"))),
    )
    checker = SimpleNamespace(symbol_table=sym_table)

    # Non-lvalue expression (e.g. call) returns False
    self.assertFalse(
        _is_mutable_lvalue(checker, CallNode(IdentifierNode("fn"), []))
    )
    # Symbol that is not a VariableSymbol returns False
    self.assertFalse(_is_mutable_lvalue(checker, IdentifierNode("fn")))

  def test_scan_optional_ref_and_trait_mutating_method(self):
    trait_t = TraitType("Mutatable")
    mut_fn = FunctionType([], PrimitiveType("void"))
    mut_fn.ast_decl = TraitMemberNode("bump", [], modifier="var")
    trait_t.methods["bump"] = mut_fn

    recv = IdentifierNode("m")
    key = IdentifierNode("k")
    idx_expr = IndexExprNode(IdentifierNode("m"), IdentifierNode("k"))
    call = CallNode(MemberAccessNode(idx_expr, "bump", False), [])

    # Test OptionalType + RefType unwrapping on receiver type with TraitType var method
    checker = SimpleNamespace(
        node_types={idx_expr: OptionalType(RefType(trait_t))},
        symbol_table=SymbolTable(),
    )
    has_access, has_mut, has_overwrite, has_recv_mut = (
        _scan_subtrees_for_map_access(checker, [call], recv, key)
    )
    self.assertTrue(has_access)
    self.assertTrue(has_mut)
    self.assertFalse(has_overwrite)
    self.assertFalse(has_recv_mut)

  def test_check_guard_contains_legacy_condition_attribute(self):
    warnings = []
    recv = IdentifierNode("m")
    key = IdentifierNode("k")
    contains_call = CallNode(
        MemberAccessNode(recv, "contains", False),
        [ArgumentNode(None, key)],
    )
    checker = SimpleNamespace(
        node_types={recv: MapType(PrimitiveType("String"), PrimitiveType("int"))},
        symbol_table=SymbolTable(),
        warning=lambda msg, node=None, code=None, hint=None: warnings.append(
            (msg, code, hint)
        ),
    )
    guard_node = GuardStmtNode(
        clauses=[],
        else_block=BlockNode([]),
    )
    guard_node.condition = contains_call
    remaining = [IndexExprNode(IdentifierNode("m"), IdentifierNode("k"))]
    check_guard_contains_access(checker, guard_node, remaining)
    self.assertEqual(len(warnings), 1)
    self.assertEqual(warnings[0][1], "W_DOUBLE_MAP_LOOKUP")
    self.assertIn("guard let v ?=", warnings[0][2])

  def test_maybe_warn_skips_in_place_mutation_on_immutable_lvalue(self):
    from sapphire.semantics.lints import _maybe_warn_contains_access
    from sapphire.semantics.symbol_table import VariableSymbol

    warnings = []
    sym_table = SymbolTable()
    sym_table.define(
        "m",
        VariableSymbol(
            "m",
            MapType(PrimitiveType("String"), PrimitiveType("int")),
            is_mutable=False,
        ),
    )
    recv = IdentifierNode("m")
    key = IdentifierNode("k")
    contains_call = CallNode(
        MemberAccessNode(recv, "contains", False),
        [ArgumentNode(None, key)],
    )
    # In-place mutation `m[k].push(1)` on immutable `m` must not suggest `if var`
    mut_call = CallNode(
        MemberAccessNode(IndexExprNode(IdentifierNode("m"), IdentifierNode("k")), "push", False),
        [ArgumentNode(None, LiteralNode(1, "int"))],
    )
    checker = SimpleNamespace(
        node_types={},
        symbol_table=sym_table,
        warning=lambda msg, node=None, code=None, hint=None: warnings.append(msg),
    )
    _maybe_warn_contains_access(checker, contains_call, recv, key, [mut_call], "if")
    self.assertEqual(warnings, [])


class TestLintsIntegration(unittest.TestCase):
  """Integration tests triggering map contains lint rules via TypeChecker."""

  def test_if_contains_followed_by_get_warns(self):
    code = """
    func f(m: Map<String, int>, k: String): int {
      if m.contains(k) {
        let v = m.get(k);
        return v ?? 0;
      }
      return 0;
    }
    """
    checker = _check_code(code)
    self.assertEqual(len(checker.errors), 0)
    self.assertTrue(
        any("if let v ?=" in w for w in checker.warnings),
        f"Expected warning, got: {checker.warnings}",
    )

  def test_if_contains_compound_assign_and_field_mutation_warns_var(self):
    code = """
    struct Box {
      var val: int;
    }
    func inc(var m: Map<String, int>, k: String) {
      if m.contains(k) {
        m[k] += 1;
      }
    }
    func set_field(var m: Map<String, Box>, k: String) {
      if m.contains(k) {
        m[k].val = 10;
      }
    }
    """
    checker = _check_code(code)
    self.assertEqual(len(checker.errors), 0)
    var_warnings = [w for w in checker.warnings if "if var v ?=" in w]
    self.assertEqual(len(var_warnings), 2)

  def test_if_contains_other_key_mutation_suppresses_warning(self):
    code = """
    func f(var m: Map<String, int>, k: String) {
      if m.contains(k) {
        let x = m[k];
        m["other"] = x + 1;
      }
    }
    """
    checker = _check_code(code)
    self.assertEqual(len(checker.errors), 0)
    self.assertEqual(checker.warnings, [])

  def test_if_contains_nested_lambda_not_counted_as_access(self):
    code = """
    func f(m: Map<String, int>, k: String): int {
      if m.contains(k) {
        let cb = () -> int {
          return m[k];
        };
        return cb();
      }
      return 0;
    }
    """
    checker = _check_code(code)
    self.assertEqual(len(checker.errors), 0)
    self.assertEqual(checker.warnings, [])

  def test_if_contains_immutable_map_with_in_place_mutation_skips_warning(self):
    code = """
    struct Counter {
      var n: int;
    }
    impl Counter {
      var func inc() {
        self.n += 1;
      }
    }
    func make_map(): Map<String, Counter> {
      return {"a": Counter { n = 1 }};
    }
    func f(k: String) {
      let m = make_map();
      if m.contains(k) {
        let c = m[k];
      }
    }
    """
    checker = _check_code(code)
    self.assertEqual(len(checker.errors), 0)
    self.assertTrue(any("if let v ?=" in w for w in checker.warnings))

  def test_discarded_optional_warns_and_wildcard_suppresses(self):
    code = """
    func find_id(flag: bool): int? {
      return flag ? 42 : none;
    }
    func test(arr: [int], m: [String: int?]) {
      find_id(true);
      arr.first();
      m.get("a");
    }
    """
    checker = _check_code(code)
    self.assertEqual(len(checker.errors), 0)
    self.assertEqual(len(checker.warnings), 3)
    self.assertTrue(
        all("Discarded optional result" in w for w in checker.warnings)
    )

    suppressed = """
    func find_id(flag: bool): int? {
      return flag ? 42 : none;
    }
    func test(arr: [int]) {
      let _ = find_id(true);
      let _ = arr.first();
    }
    """
    checker2 = _check_code(suppressed)
    self.assertEqual(len(checker2.errors), 0)
    self.assertEqual(checker2.warnings, [])

  def test_discarded_optional_skips_void_chain_and_mutating_removals(self):
    code = """
    struct Box { var n: int; }
    impl Box {
      var func reset() { self.n = 0; }
    }
    func gen(): Coroutine<int> {
      yield 1;
    }
    func test(var b: Box?, var arr: [int], var m: [String: int]) {
      b?.reset();
      arr.pop();
      arr.remove(0);
      m.remove("k");
      var co = gen();
      co.step();
    }
    """
    checker = _check_code(code)
    self.assertEqual(len(checker.errors), 0)
    self.assertEqual(checker.warnings, [])

  def test_sem39_mutated_key_var_param_and_ref_coroutine_step(self):
    """SEM-39: mutated k suppresses lint, var-param suggests if var, Ref<Coroutine>.step() silent."""
    code = """
    func bump(var x: int) { x += 1; }
    func gen(): Coroutine<int> { yield 1; }
    func demo(var m: [String: int], var k: String) {
      if m.contains(k) {
        k = "other";
        let v = m[k];
        print(f"{v}");
      }
      if m.contains(k) {
        bump(m[k]);
      }
      var cr = Ref(gen());
      cr.step();
    }
    """
    checker = _check_code(code)
    self.assertEqual(checker.errors, [])
    self.assertEqual(len(checker.warnings), 1)
    self.assertIn("if var", checker.warnings[0])

  def test_coalesce_copy_and_writeback_warns(self):
    code = """
    func set_cell(y: int, x: int, v: int, var coords: [int: [int: int]]) {
      var row = (copy coords.get(y)) ?? {};
      row[x] = v;
      coords[y] = row;
    }
    """
    checker = _check_code(code)
    self.assertEqual(checker.errors, [])
    self.assertEqual(len(checker.warnings), 1)
    self.assertIn("if var row ?=", checker.warnings[0])

    # Idiomatic `if var` does not warn.
    idiomatic = """
    func set_cell(y: int, x: int, v: int, var coords: [int: [int: int]]) {
      if var row ?= coords.get(y) {
        row[x] = v;
      } else {
        coords[y] = {x: v};
      }
    }
    """
    checker_ok = _check_code(idiomatic)
    self.assertEqual(checker_ok.errors, [])
    self.assertEqual(checker_ok.warnings, [])

  def test_copy_out_writeback_warns_non_opt_and_opt_and_skips_aliased(self):
    code = """
    struct Unit { var hp: int; }
    impl Unit {
      var func heal(n: int) { self.hp += n; }
    }
    func demo(var units: [Unit], var opt_units: [Unit?]) {
      var u = copy units[0];
      u.heal(5);
      units[0] = u;

      var ou = copy opt_units[0];
      ou?.heal(5);
      opt_units[0] = ou;
    }
    """
    checker = _check_code(code)
    self.assertEqual(checker.errors, [])
    self.assertEqual(len(checker.warnings), 2)
    self.assertIn("scoped mutable borrow", checker.warnings[0])
    self.assertIn("<slot>?.<method>(...)", checker.warnings[1])

    # Intervening parent container access suppresses warning (copy needed to avoid alias).
    aliased = """
    struct Unit { var hp: int; }
    func use_all(var u: Unit, all_units: [Unit]) {
      u.hp += all_units.size();
    }
    func demo(var units: [Unit]) {
      var u = copy units[0];
      use_all(u, units);
      units[0] = u;
    }
    """
    checker_aliased = _check_code(aliased)
    self.assertEqual(checker_aliased.errors, [])
    self.assertEqual(checker_aliased.warnings, [])

  def test_for_keys_values_allocation_warns_and_skips_mutated_maps(self):
    code = """
    func demo(m: [String: int]): int {
      var total = 0;
      for k in m.keys() {
        total += m[k];
      }
      for v in m.values() {
        total += v;
      }
      return total;
    }
    """
    checker = _check_code(code)
    self.assertEqual(checker.errors, [])
    self.assertEqual(len(checker.warnings), 2)
    self.assertIn("for k, _ in <map>", checker.warnings[0])
    self.assertIn("for _, v in <map>", checker.warnings[1])

    # Structural mutation inside loop requires snapshot `.keys()` -> no warning.
    mutating = """
    func prune(var m: [String: int]) {
      for k in m.keys() {
        m.remove(k);
      }
    }
    """
    checker_mut = _check_code(mutating)
    self.assertEqual(checker_mut.errors, [])
    self.assertEqual(checker_mut.warnings, [])

  def test_non_fatal_expect_size_before_index_warns(self):
    code = """
    import std.testing;

    struct SampleTest {}

    impl testing.TestCase for SampleTest {
      @test
      func test_expect_eq_size_before_index() {
        let items = [10, 20];
        self.expect_eq(items.size(), 2);
        self.expect_eq(items[0], 10);
      }

      @test
      func test_reversed_and_comparison_and_empty() {
        let values = [1, 2];
        testing.expect_eq(2, values.size());
        let first = values[0];
        self.expect_true(values.size() >= 1);
        let second = values[1];
        self.expect_true(0 < values.size());
        self.expect_eq(values[0], first + second - 2);
        self.expect_false(values.empty());
        let third = values[0];
        self.expect_true(!values.empty());
        self.expect_eq(values[1], third + 1);
      }
    }
    """
    checker = _check_code(code)
    self.assertEqual(checker.errors, [])
    self.assertEqual(len(checker.warnings), 6)
    self.assertIn("self.assert_eq", checker.warnings[0])
    self.assertIn("testing.assert_eq", checker.warnings[1])
    self.assertIn("self.assert_true", checker.warnings[2])
    self.assertIn("self.assert_true", checker.warnings[3])
    self.assertIn("self.assert_false", checker.warnings[4])
    self.assertIn("self.assert_true", checker.warnings[5])

  def test_non_fatal_expect_size_before_index_no_false_positives(self):
    code = """
    import std.testing;

    struct SafeTest {}

    impl testing.TestCase for SafeTest {
      @test
      func test_safe_patterns() {
        var items = [10, 20];
        self.assert_eq(items.size(), 2);
        self.expect_eq(items[0], 10);

        // No subsequent indexing -> no warning.
        let unindexed = [1, 2, 3];
        self.expect_eq(unindexed.size(), 3);

        // Intervening fatal assert_eq -> no warning.
        let guarded = [5, 6];
        self.expect_eq(guarded.size(), 2);
        self.assert_eq(guarded.size(), 2);
        self.expect_eq(guarded[0], 5);

        // Guarded if branch -> no warning.
        let checked = [7];
        self.expect_eq(checked.size(), 1);
        if checked.size() >= 1 {
          self.expect_eq(checked[0], 7);
        }

        // Reassigned before indexing -> no warning.
        self.expect_eq(items.size(), 2);
        items = [99];
        self.assert_eq(items.size(), 1);
        self.expect_eq(items[0], 99);

        // Map `.size()` before map indexing -> no warning.
        let scores = {"a": 1};
        self.expect_eq(scores.size(), 1);
        self.expect_eq(scores["a"], 1);
      }
    }
    """
    checker = _check_code(code)
    self.assertEqual(checker.errors, [])
    self.assertEqual(checker.warnings, [])


if __name__ == "__main__":
  unittest.main()
