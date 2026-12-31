"""Shared post-typecheck lowering planner for backend-independent decisions.

Populates `SemanticContext.return_lowering_plans` and
`SemanticContext.guard_lowering_plans` so Python and Lua transpilers consume a
single source of truth for pre-RAII return capture and multi-clause guard
folding eligibility.
"""

from __future__ import annotations

from typing import Any

from sapphire.parser.ast import (
  ArrayLiteralNode,
  ASTNode,
  BinaryOpNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  GuardStmtNode,
  LiteralNode,
  MapLiteralNode,
  MatchExprNode,
  MoveNode,
  ProgramNode,
  ReturnNode,
  StructInitializerNode,
  TernaryExprNode,
)
from sapphire.parser.ast_walker import iter_child_nodes
from sapphire.semantics.arena_helpers import type_has_destructor
from sapphire.semantics.semantic_context import (
  GuardLoweringPlan,
  ReturnLoweringPlan,
  SemanticContext,
)


def _has_destructor_type(
  typ: Any,
  symbol_table: Any = None,
  _visited: set[tuple[str | None, str]] | None = None,
) -> bool:
  """Returns True if *typ* (or any transitive element/field/parent) is RAII."""
  return type_has_destructor(
    typ,
    symbol_table,
    include_smart_refs=True,
    treat_unknown_as_true=False,
    seen=_visited,
  )


def _is_owned_unwrap_expr(expr: ASTNode) -> bool:
  """Matches transpiler ownership classification for `guard let x ?= expr`."""
  if isinstance(expr, TernaryExprNode):
    return _is_owned_unwrap_expr(expr.true_expr) or _is_owned_unwrap_expr(
      expr.false_expr
    )
  if isinstance(expr, BinaryOpNode) and expr.op == "??":
    return _is_owned_unwrap_expr(expr.left) or _is_owned_unwrap_expr(expr.right)
  if isinstance(expr, CastExprNode):
    return _is_owned_unwrap_expr(expr.expr)
  return isinstance(
    expr,
    (
      CallNode,
      StructInitializerNode,
      MoveNode,
      CopyNode,
      CloneNode,
      MatchExprNode,
      ArrayLiteralNode,
      MapLiteralNode,
    ),
  )


def populate_lowering_plans(
  program: ProgramNode, context: SemanticContext
) -> None:
  """Populates pre-codegen lowering plans in *context* for *program*."""
  visited: set[int] = set()
  stack: list[ASTNode] = [program]

  while stack:
    node = stack.pop()
    node_id = id(node)
    if node_id in visited:
      continue
    visited.add(node_id)

    if isinstance(node, ReturnNode):
      # Only pure literal returns can skip pre-evaluation before RAII teardown;
      # IdentifierNode returns must still capture into a temp first because a
      # local `__del__()` can mutate globals or shared state.
      needs_temp = bool(node.expressions) and not all(
        isinstance(e, LiteralNode) for e in node.expressions
      )
      context.return_lowering_plans[node] = ReturnLoweringPlan(
        needs_pre_raii_temp=needs_temp
      )
    elif isinstance(node, GuardStmtNode):
      has_destructible_clause = any(
        clause.binding is not None
        and (
          _has_destructor_type(
            context.get_type(clause.binding.expr),
            symbol_table=context.symbol_table,
          )
          or _has_destructor_type(
            context.get_type(clause.binding),
            symbol_table=context.symbol_table,
          )
        )
        and (
          not clause.binding.is_unwrap
          or _is_owned_unwrap_expr(clause.binding.expr)
        )
        for clause in node.clauses
      )
      context.guard_lowering_plans[node] = GuardLoweringPlan(
        can_fold_else=(len(node.clauses) > 1 and not has_destructible_clause)
      )

    stack.extend(iter_child_nodes(node))
