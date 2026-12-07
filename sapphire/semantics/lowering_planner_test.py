"""Unit tests for sapphire.semantics.lowering_planner."""

import unittest

from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.python_transpiler import PythonTranspiler
from sapphire.parser.ast import (
  GuardStmtNode,
  IdentifierNode,
  LiteralNode,
  ReturnNode,
)
from testing.test_utils import parse_and_check


class LoweringPlannerTest(unittest.TestCase):
  def test_return_lowering_plan_literal_vs_identifier_and_call(self):
    src = """
    func helper(): int { return 7; }

    func returns_literal(): int {
      return 42;
    }

    func returns_ident(x: int): int {
      return x;
    }

    func returns_call(): int {
      return helper();
    }
    """
    ast, checker = parse_and_check(src)
    ctx = checker.context
    plans_by_func: dict[str, bool] = {}
    for decl in ast.declarations:
      if hasattr(decl, "name") and hasattr(decl, "body") and decl.body:
        for stmt in decl.body.statements:
          if isinstance(stmt, ReturnNode):
            plan = ctx.get_return_lowering_plan(stmt)
            self.assertIsNotNone(plan)
            assert plan is not None
            plans_by_func[decl.name] = plan.needs_pre_raii_temp

    self.assertFalse(plans_by_func["returns_literal"])
    self.assertTrue(plans_by_func["returns_ident"])
    self.assertTrue(plans_by_func["returns_call"])
    self.assertIsNone(ctx.get_return_lowering_plan(None))

  def test_guard_lowering_plan_folding_eligibility(self):
    src = """
    struct Res {
      let id: int;
    }
    impl Res {
      var func __del__() {}
    }

    func make_res(): Res? {
      return Res { id = 1 };
    }

    func single_clause(a: int?): int {
      guard let x ?= a else { return 0; }
      return x;
    }

    func multi_plain(a: int?, b: int?): int {
      guard let x ?= a; let y ?= b else { return 0; }
      return x + y;
    }

    func multi_raii(b: int?): int {
      guard let r ?= make_res(); let y ?= b else { return 0; }
      return r.id + y;
    }
    """
    ast, checker = parse_and_check(src)
    ctx = checker.context
    plans_by_func: dict[str, bool] = {}
    for decl in ast.declarations:
      if hasattr(decl, "name") and hasattr(decl, "body") and decl.body:
        for stmt in decl.body.statements:
          if isinstance(stmt, GuardStmtNode):
            plan = ctx.get_guard_lowering_plan(stmt)
            self.assertIsNotNone(plan)
            assert plan is not None
            plans_by_func[decl.name] = plan.can_fold_else

    self.assertFalse(plans_by_func["single_clause"])
    self.assertTrue(plans_by_func["multi_plain"])
    self.assertFalse(plans_by_func["multi_raii"])
    self.assertIsNone(ctx.get_guard_lowering_plan(None))

  def test_python_return_identifier_captures_before_raii_destructor(self):
    """Verifies Python matches Lua: returning a global identifier captures its
    value before a local `__del__()` mutates that global.
    """
    src = """
    var g: int = 10;

    struct Mutator {
      let tag: int;
    }
    impl Mutator {
      var func __del__() {
        g = 99;
      }
    }

    func read_before_del(): int {
      let m = Mutator { tag = 1 };
      return g;
    }
    """
    ast, checker = parse_and_check(src)
    py_code = PythonTranspiler(semantic_context=checker.context).transpile(ast)
    ns: dict[str, object] = {}
    exec(py_code, ns)
    fn = ns["read_before_del"]
    assert callable(fn)
    self.assertEqual(fn(), 10)
    self.assertEqual(ns["g"], 99)

  def test_base_transpiler_fallbacks_without_semantic_context(self):
    lt = LuaTranspiler()
    self.assertFalse(
      lt._return_needs_pre_raii_temp(ReturnNode([LiteralNode(1, "int")]))
    )
    self.assertTrue(
      lt._return_needs_pre_raii_temp(ReturnNode([IdentifierNode("x")]))
    )
    self.assertFalse(
      lt._guard_can_fold_else(
        GuardStmtNode(clauses=[], else_block=None),
        has_destructible_clause=False,
      )
    )


if __name__ == "__main__":
  unittest.main()
