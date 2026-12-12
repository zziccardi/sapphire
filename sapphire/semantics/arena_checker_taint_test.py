"""Tests for ArenaChecker param-arena-ref taint walkers.

Exercises the checker-less lambda capture walk and the match-expression
statement walk in ``arena_checker.py`` directly on hand-built AST nodes.
"""

import unittest

from sapphire.parser.ast import (
  ArgumentNode,
  ArrayLiteralNode,
  AssignmentNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CloneNode,
  CopyNode,
  ExprStmtNode,
  ForNode,
  GuardClauseNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LambdaNode,
  LambdaParamNode,
  LiteralNode,
  MapEntryNode,
  MapLiteralNode,
  MatchCaseNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.symbol_table import (
  PrimitiveType,
  SymbolTable,
  VariableSymbol,
)

_INT = PrimitiveType("int")


def _ident(name: str) -> IdentifierNode:
  return IdentifierNode(name)


def _lit() -> LiteralNode:
  return LiteralNode(1, "int")


def _binding(name: str, expr) -> HeaderBindingNode:
  return HeaderBindingNode(False, name, None, expr, True)


def _lambda(body, params: list[str] | None = None) -> LambdaNode:
  return LambdaNode([LambdaParamNode(p) for p in params or []], None, body)


def _match(*stmts) -> MatchExprNode:
  return MatchExprNode(
    _lit(), [MatchCaseNode([_lit()], BlockNode(list(stmts)))]
  )


class TestArenaTaintWalkers(unittest.TestCase):
  """Covers taint propagation helpers without a full type checker."""

  def setUp(self):
    self.st = SymbolTable()
    tainted = VariableSymbol("pg", _INT, is_mutable=False, is_parameter=True)
    tainted.has_param_arena_ref = True
    self.st.define("pg", tainted)
    self.st.define("clean", VariableSymbol("clean", _INT, is_mutable=False))

  def _lambda_taint(self, node, local_tainted=None) -> bool:
    return ArenaChecker._lambda_may_carry_param_arena_ref(
      self.st, node, None, local_tainted=local_tainted
    )

  def _expr_taint(self, node) -> bool:
    return ArenaChecker._expr_may_carry_param_arena_ref(self.st, node)

  def test_sym_carries_param_arena_ref_rejects_non_variables(self):
    self.assertFalse(ArenaChecker._sym_carries_param_arena_ref(self.st, None))

  def test_lambda_walk_identifiers_and_params(self):
    self.assertTrue(self._lambda_taint(_lambda(_ident("pg"))))
    self.assertTrue(self._lambda_taint(_lambda(MoveNode("pg"))))
    self.assertFalse(self._lambda_taint(_lambda(_ident("clean"))))
    # A lambda parameter shadows the tainted outer symbol.
    self.assertFalse(self._lambda_taint(_lambda(_ident("pg"), ["pg"])))
    self.assertTrue(
      self._lambda_taint(_lambda(_ident("late")), local_tainted={"late"})
    )
    self.assertFalse(self._lambda_taint(_lambda(None)))

  def test_lambda_walk_blocks_and_declarations(self):
    shadowed = BlockNode(
      [
        VarDeclNode(False, ["pg"], None, [_lit()]),
        ExprStmtNode(_ident("pg")),
      ]
    )
    self.assertFalse(self._lambda_taint(_lambda(shadowed)))
    init_taint = BlockNode([VarDeclNode(False, ["x"], None, [_ident("pg")])])
    self.assertTrue(self._lambda_taint(_lambda(init_taint)))
    # Block-local names must not leak past the block.
    leak = BlockNode(
      [
        BlockNode([VarDeclNode(False, ["pg"], None, [_lit()])]),
        ExprStmtNode(_ident("pg")),
      ]
    )
    self.assertTrue(self._lambda_taint(_lambda(leak)))

  def test_lambda_walk_if_statements(self):
    body = BlockNode(
      [
        IfNode(
          bindings=[_binding("v", _ident("clean"))],
          condition=None,
          then_block=BlockNode([ExprStmtNode(_ident("clean"))]),
          else_block=BlockNode([ExprStmtNode(_ident("pg"))]),
        )
      ]
    )
    self.assertTrue(self._lambda_taint(_lambda(body)))
    tainted_binding = BlockNode(
      [
        IfNode(
          bindings=[_binding("v", _ident("pg"))],
          condition=None,
          then_block=BlockNode([]),
        )
      ]
    )
    self.assertTrue(self._lambda_taint(_lambda(tainted_binding)))
    tainted_then = BlockNode(
      [
        IfNode(
          bindings=[_binding("v", _ident("clean"))],
          condition=None,
          then_block=BlockNode([ExprStmtNode(_ident("pg"))]),
        )
      ]
    )
    self.assertTrue(self._lambda_taint(_lambda(tainted_then)))
    bound_shadow = BlockNode(
      [
        IfNode(
          bindings=[_binding("pg", _ident("clean"))],
          condition=None,
          then_block=BlockNode([ExprStmtNode(_ident("pg"))]),
        )
      ]
    )
    self.assertFalse(self._lambda_taint(_lambda(bound_shadow)))

  def test_lambda_walk_guard_statements(self):
    def guard(clauses, else_stmts):
      return _lambda(BlockNode([GuardStmtNode(clauses, BlockNode(else_stmts))]))

    self.assertTrue(
      self._lambda_taint(
        guard([GuardClauseNode(binding=_binding("v", _ident("pg")))], [])
      )
    )
    self.assertTrue(
      self._lambda_taint(guard([GuardClauseNode(condition=_ident("pg"))], []))
    )
    self.assertTrue(
      self._lambda_taint(
        guard(
          [GuardClauseNode(binding=_binding("v", _ident("clean")))],
          [ExprStmtNode(_ident("pg"))],
        )
      )
    )
    self.assertFalse(
      self._lambda_taint(
        guard(
          [GuardClauseNode(condition=_ident("clean"))],
          [ExprStmtNode(_ident("clean"))],
        )
      )
    )

  def test_lambda_walk_for_loops_and_nested_lambdas(self):
    loop = ForNode(
      False,
      "item",
      _ident("clean"),
      BlockNode([ExprStmtNode(_ident("pg"))]),
      key_var="k",
      val_var="v",
    )
    self.assertTrue(self._lambda_taint(_lambda(BlockNode([loop]))))
    tainted_iter = ForNode(
      False, "item", _ident("pg"), BlockNode([]), key_var="k"
    )
    self.assertTrue(self._lambda_taint(_lambda(BlockNode([tainted_iter]))))
    clean_loop = ForNode(
      False,
      "item",
      _ident("clean"),
      BlockNode([ExprStmtNode(_ident("k"))]),
      key_var="k",
    )
    self.assertFalse(self._lambda_taint(_lambda(BlockNode([clean_loop]))))
    nested = _lambda(_lambda(_ident("pg"), ["inner"]))
    self.assertTrue(self._lambda_taint(nested))
    nested_shadow = _lambda(_lambda(_ident("pg"), ["pg"]))
    self.assertFalse(self._lambda_taint(nested_shadow))

  def test_lambda_walk_generic_node_fields(self):
    call = CallNode(_ident("clean"), [ArgumentNode(None, _ident("pg"))])
    self.assertTrue(self._lambda_taint(_lambda(call)))
    self.assertFalse(self._lambda_taint(_lambda(_lit())))

  def test_match_walk_declarations_and_assignments(self):
    decl_then_use = _match(
      VarDeclNode(False, ["x"], None, [_ident("pg")]),
      ExprStmtNode(_ident("x")),
    )
    self.assertTrue(self._expr_taint(decl_then_use))
    cleared = _match(
      VarDeclNode(False, ["x"], None, [_ident("pg")]),
      VarDeclNode(False, ["x"], None, [_lit()]),
      ExprStmtNode(_ident("x")),
    )
    self.assertFalse(self._expr_taint(cleared))
    assign = _match(
      VarDeclNode(False, ["x"], None, [_lit()]),
      AssignmentNode([_ident("x")], "=", [_ident("pg")]),
      ExprStmtNode(_ident("x")),
    )
    self.assertTrue(self._expr_taint(assign))
    reassigned_clean = _match(
      VarDeclNode(False, ["x"], None, [_ident("pg")]),
      AssignmentNode([_ident("x")], "=", [_lit()]),
      ExprStmtNode(_ident("x")),
    )
    self.assertFalse(self._expr_taint(reassigned_clean))
    multi = _match(
      AssignmentNode([_ident("x"), _ident("y")], "=", [_lit(), _ident("pg")]),
      ExprStmtNode(_ident("y")),
    )
    self.assertTrue(self._expr_taint(multi))

  def test_match_walk_control_flow(self):
    if_stmt = _match(
      IfNode(
        bindings=[_binding("v", _ident("pg"))],
        condition=None,
        then_block=BlockNode([ExprStmtNode(_ident("v"))]),
      )
    )
    self.assertTrue(self._expr_taint(if_stmt))
    if_clean = _match(
      IfNode(
        bindings=[_binding("v", _lit())],
        condition=None,
        then_block=BlockNode([ExprStmtNode(_ident("v"))]),
        else_block=BlockNode([]),
      )
    )
    self.assertFalse(self._expr_taint(if_clean))
    guard = _match(
      GuardStmtNode(
        [
          GuardClauseNode(binding=_binding("v", _ident("pg"))),
          GuardClauseNode(binding=_binding("w", _lit())),
        ],
        BlockNode([ExprStmtNode(_ident("pg"))]),
      )
    )
    self.assertTrue(self._expr_taint(guard))
    loop = _match(WhileNode(_lit(), BlockNode([ExprStmtNode(_ident("pg"))])))
    self.assertTrue(self._expr_taint(loop))
    for_tainted = _match(
      ForNode(
        False,
        "i",
        _ident("pg"),
        BlockNode([ExprStmtNode(_ident("k"))]),
        key_var="k",
      )
    )
    self.assertTrue(self._expr_taint(for_tainted))
    for_clean = _match(
      ForNode(
        False,
        "i",
        _lit(),
        BlockNode([ExprStmtNode(_ident("k"))]),
        key_var="k",
        val_var="v",
      )
    )
    self.assertFalse(self._expr_taint(for_clean))
    nested = _match(ExprStmtNode(_match(ExprStmtNode(_ident("pg")))))
    self.assertTrue(self._expr_taint(nested))
    self.assertFalse(self._expr_taint(_match(ExprStmtNode(_lit()))))


def _arena_decl(name: str) -> VarDeclNode:
  return VarDeclNode(False, [name], None, [CallNode(_ident("Arena"), [])])


def _in_arena(arena: str) -> StructInitializerNode:
  return StructInitializerNode("Goblin", [], arena_expr=_ident(arena))


class TestMatchArenaDepEntries(unittest.TestCase):
  """Covers arm-local arena dependency tracking in match expressions."""

  def setUp(self):
    self.st = SymbolTable()

  def _names(self, *stmts) -> set[str]:
    node = _match(*stmts)
    entries = ArenaChecker._collect_match_arena_dep_entries(self.st, node, None)
    return {name for name, _gen, _sym in entries}

  def _yield_names(self, expr, *prelude) -> set[str]:
    return self._names(_arena_decl("a"), *prelude, YieldNode([expr]))

  def test_yield_expression_forms_reach_local_arena(self):
    local = [VarDeclNode(False, ["g"], None, [_in_arena("a")])]
    forms = [
      _in_arena("a"),
      CloneNode(_ident("g"), None, _ident("a")),
      CopyNode(_ident("g")),
      MemberAccessNode(_ident("g"), "x", False),
      IndexExprNode(_ident("g"), _lit()),
      ArrayLiteralNode([_ident("g")]),
      MapLiteralNode([MapEntryNode(_lit(), _ident("g"))]),
      TernaryExprNode(_lit(), _ident("g"), _lit()),
      BinaryOpNode(_ident("g"), "??", _lit()),
      UnaryOpNode("-", _ident("g")),
      StructInitializerNode("Squad", [ArgumentNode("lead", _ident("g"))]),
      MoveNode("g"),
    ]
    for form in forms:
      with self.subTest(form=type(form).__name__):
        self.assertIn("a", self._yield_names(form, *local))
    self.assertEqual(
      set(),
      self._yield_names(BinaryOpNode(_lit(), "+", _lit()), *local),
    )
    self.assertEqual(set(), self._yield_names(_ident("a")))

  def test_yield_calls_collect_receiver_and_argument_deps(self):
    local = [VarDeclNode(False, ["g"], None, [_in_arena("a")])]
    method = CallNode(
      MemberAccessNode(_ident("g"), "m", False),
      [ArgumentNode(None, _ident("g"))],
    )
    self.assertIn("a", self._yield_names(method, *local))
    on_arena = CallNode(MemberAccessNode(_ident("a"), "make", False), [])
    self.assertIn("a", self._yield_names(on_arena))
    arena_arg = CallNode(_ident("f"), [ArgumentNode(None, _ident("a"))])
    self.assertIn("a", self._yield_names(arena_arg))
    self.assertEqual(set(), self._yield_names(CallNode(_ident("Arena"), [])))

  def test_nested_match_and_lambda_yields(self):
    local = [VarDeclNode(False, ["g"], None, [_in_arena("a")])]
    inner = _match(YieldNode([_ident("g")]))
    self.assertIn("a", self._yield_names(inner, *local))
    lam = _lambda(_ident("g"))
    self._yield_names(lam, *local)

  def test_statement_forms_update_local_deps(self):
    g_decl = VarDeclNode(False, ["g"], None, [_in_arena("a")])
    reassigned = [
      VarDeclNode(False, ["h"], None, [_lit()]),
      AssignmentNode([_ident("h")], "=", [_ident("g")]),
    ]
    self.assertIn("a", self._yield_names(_ident("h"), g_decl, *reassigned))
    field_assign = [
      VarDeclNode(False, ["h"], None, [_lit()]),
      AssignmentNode(
        [MemberAccessNode(_ident("h"), "f", False)], "=", [_ident("g")]
      ),
    ]
    self.assertIn("a", self._yield_names(_ident("h"), g_decl, *field_assign))
    pushed = [
      VarDeclNode(False, ["h"], None, [ArrayLiteralNode([])]),
      ExprStmtNode(
        CallNode(
          MemberAccessNode(_ident("h"), "push", False),
          [ArgumentNode(None, _ident("g"))],
        )
      ),
    ]
    self.assertIn("a", self._yield_names(_ident("h"), g_decl, *pushed))

  def test_control_flow_blocks_scope_local_deps(self):
    g_decl = VarDeclNode(False, ["g"], None, [_in_arena("a")])
    in_if = IfNode(
      bindings=[_binding("v", _ident("g"))],
      condition=None,
      then_block=BlockNode([YieldNode([_ident("v")])]),
      else_block=BlockNode([YieldNode([_ident("g")])]),
    )
    self.assertIn("a", self._names(_arena_decl("a"), g_decl, in_if))
    arena_binding = IfNode(
      bindings=[_binding("b", CallNode(_ident("Arena"), []))],
      condition=None,
      then_block=BlockNode([YieldNode([_in_arena("b")])]),
    )
    self.assertIn("b", self._names(arena_binding))
    guard = GuardStmtNode(
      [
        GuardClauseNode(binding=_binding("v", _ident("g"))),
        GuardClauseNode(binding=_binding("b", CallNode(_ident("Arena"), []))),
      ],
      BlockNode([YieldNode([_ident("g")])]),
    )
    self.assertIn("a", self._names(_arena_decl("a"), g_decl, guard))
    loop = WhileNode(_lit(), BlockNode([YieldNode([_ident("g")])]))
    self.assertIn("a", self._names(_arena_decl("a"), g_decl, loop))
    for_loop = ForNode(
      False,
      "i",
      _ident("g"),
      BlockNode([YieldNode([_ident("k")])]),
      key_var="k",
      val_var="v",
    )
    self.assertIn("a", self._names(_arena_decl("a"), g_decl, for_loop))
    nested = _match(YieldNode([_ident("g")]))
    self.assertIn(
      "a",
      self._names(_arena_decl("a"), g_decl, nested),
    )
    block = BlockNode([YieldNode([_ident("g")])])
    self.assertIn("a", self._names(_arena_decl("a"), g_decl, block))

  def test_arena_move_yields_self_owned_sentinel(self):
    names = self._names(
      _arena_decl("a"),
      VarDeclNode(False, ["g"], None, [_in_arena("a")]),
      YieldNode([MoveNode("a")]),
    )
    self.assertNotIn("a", names)


if __name__ == "__main__":
  unittest.main()
