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

  def test_sem16_guard_lowering_inherited_nested_container_and_ternary_raii(
    self,
  ):
    """Verifies SEM-16: multi-clause guards disable folding for inherited,
    nested-field, Arena/Ref/SharedRef, container, and ternary/?? RAII unwraps,
    and Python executes the destructor cleanly.
    """
    from sapphire.semantics.lowering_planner import _has_destructor_type
    from sapphire.semantics.types import (
      ArenaType,
      ArrayType,
      MapType,
      MultiReturnType,
      OptionalType,
      PrimitiveType,
      RefType,
      SharedRefType,
      StructField,
      StructType,
    )

    src = """
    var dropped: int = 0;

    struct BaseRes { let id: int; }
    impl BaseRes {
      var func __del__() { dropped += 1; }
    }
    struct ChildRes: BaseRes { let extra: int; }
    struct WrapRes { var res: BaseRes; }

    func make_child(): ChildRes? { return ChildRes { id = 1, extra = 2 }; }
    func make_wrap(): WrapRes? { return WrapRes { res = BaseRes { id = 3 } }; }
    func make_ref(): Ref<int>? { return Ref(7); }
    func make_shared(): SharedRef<int>? { return SharedRef(8); }
    func make_arena(): Arena? { return Arena(); }
    func make_arr(): [BaseRes]? { return [BaseRes { id = 4 }]; }

    func test_inherited(): int {
      guard let c ?= make_child(); false else { return dropped; }
      return c.id;
    }

    func test_nested_field(): int {
      guard let w ?= make_wrap(); false else { return dropped; }
      return w.res.id;
    }

    func test_ref(): int {
      guard let r ?= make_ref(); false else { return 0; }
      return 1;
    }

    func test_shared(): int {
      guard let s ?= make_shared(); false else { return 0; }
      return 1;
    }

    func test_arena(): int {
      guard let a ?= make_arena(); false else { return 0; }
      return 1;
    }

    func test_arr(): int {
      guard let xs ?= make_arr(); false else { return 0; }
      return xs.size();
    }

    func test_ternary(flag: bool): int {
      guard let c ?= flag ? make_child() : none; false else { return dropped; }
      return c.id;
    }

    func test_coalesce(opt: ChildRes?): int {
      guard let c ?= opt ?? make_child(); false else { return dropped; }
      return c.id;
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

    for fn_name in (
      "test_inherited",
      "test_nested_field",
      "test_ref",
      "test_shared",
      "test_arena",
      "test_arr",
      "test_ternary",
      "test_coalesce",
    ):
      self.assertFalse(plans_by_func[fn_name], f"expected unfold for {fn_name}")

    # Verify runtime execution drops ChildRes deterministically in Python.
    py_code = PythonTranspiler(semantic_context=ctx).transpile(ast)
    ns: dict[str, object] = {}
    exec(py_code, ns)
    fn_inh = ns["test_inherited"]
    fn_tern = ns["test_ternary"]
    assert callable(fn_inh) and callable(fn_tern)
    fn_inh()
    self.assertEqual(ns["dropped"], 1)
    fn_tern(True)
    self.assertEqual(ns["dropped"], 2)

    # Verify direct _has_destructor_type coverage + cycle guard.
    self.assertTrue(_has_destructor_type(ArenaType()))
    self.assertTrue(_has_destructor_type(OptionalType(RefType(PrimitiveType("int")))))
    self.assertTrue(_has_destructor_type(SharedRefType(PrimitiveType("int"))))
    self.assertTrue(
      _has_destructor_type(
        ArrayType(RefType(PrimitiveType("int")), size=2, is_fixed_size=True)
      )
    )
    self.assertTrue(
      _has_destructor_type(
        MapType(PrimitiveType("int"), ArenaType())
      )
    )
    self.assertTrue(
      _has_destructor_type(
        MultiReturnType([PrimitiveType("int"), ArenaType()])
      )
    )
    cyclic = StructType("Cyclic")
    cyclic.fields["next"] = StructField(
      "next", OptionalType(cyclic), is_mutable=True
    )
    self.assertFalse(_has_destructor_type(cyclic))

    from sapphire.parser.ast import BasicTypeNode, CallNode, CastExprNode
    from sapphire.semantics.lowering_planner import _is_owned_unwrap_expr
    from sapphire.semantics.symbol_table import SymbolTable
    from sapphire.semantics.types import GenericTypeParameter, TraitType

    self.assertTrue(_has_destructor_type(TraitType("AnyTrait")))
    self.assertTrue(_has_destructor_type(GenericTypeParameter("T")))

    parent_raii = StructType("ParentRaii")
    parent_raii.fields["a"] = StructField("a", ArenaType(), is_mutable=False)
    child_by_type = StructType("ChildByType")
    child_by_type.parent_types.append(parent_raii)
    self.assertTrue(_has_destructor_type(child_by_type))

    st = SymbolTable()
    st.define_type("ParentRaii", parent_raii)
    child_by_name = StructType("ChildByName")
    child_by_name.parent_names.append("ParentRaii")
    self.assertTrue(_has_destructor_type(child_by_name, symbol_table=st))

    cast_call = CastExprNode(
      CallNode(IdentifierNode("mk"), []), BasicTypeNode("int")
    )
    self.assertTrue(_is_owned_unwrap_expr(cast_call))


if __name__ == "__main__":
  unittest.main()
