"""Shared post-typecheck lowering planner for backend-independent decisions.

Populates `SemanticContext.return_lowering_plans` and
`SemanticContext.guard_lowering_plans` so Python and Lua transpilers consume a
single source of truth for pre-RAII return capture and multi-clause guard
folding eligibility.
"""

from __future__ import annotations

from typing import Any

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  CloneNode,
  CopyNode,
  GuardStmtNode,
  LiteralNode,
  MatchExprNode,
  MoveNode,
  ProgramNode,
  ReturnNode,
  StructInitializerNode,
)
from sapphire.semantics.semantic_context import (
  GuardLoweringPlan,
  ReturnLoweringPlan,
  SemanticContext,
)
from sapphire.semantics.types import OptionalType, StructType


def _has_destructor_type(typ: Any) -> bool:
  """Returns True if *typ* (or its unwrapped optional base) is RAII-owned."""
  while isinstance(typ, OptionalType):
    typ = typ.base_type
  if isinstance(typ, StructType):
    return bool(typ.has_destructor or typ.name in {"Arena", "Ref", "SharedRef"})
  return False


def _is_owned_unwrap_expr(expr: ASTNode) -> bool:
  """Matches transpiler ownership classification for `guard let x ?= expr`."""
  return isinstance(
    expr,
    (
      CallNode,
      StructInitializerNode,
      MoveNode,
      CopyNode,
      CloneNode,
      MatchExprNode,
    ),
  )


def _iter_child_nodes(node: ASTNode) -> list[ASTNode]:
  """Collects direct ASTNode children via `node.iter_fields()`."""
  children: list[ASTNode] = []
  for _, val in node.iter_fields():
    if isinstance(val, ASTNode):
      children.append(val)
    elif isinstance(val, (list, tuple)):
      for item in val:
        if isinstance(item, ASTNode):
          children.append(item)
  return children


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
        and _has_destructor_type(context.get_type(clause.binding.expr))
        and (
          not clause.binding.is_unwrap
          or _is_owned_unwrap_expr(clause.binding.expr)
        )
        for clause in node.clauses
      )
      context.guard_lowering_plans[node] = GuardLoweringPlan(
        can_fold_else=(len(node.clauses) > 1 and not has_destructible_clause)
      )

    stack.extend(_iter_child_nodes(node))
