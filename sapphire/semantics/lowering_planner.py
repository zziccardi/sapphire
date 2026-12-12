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
from sapphire.semantics.semantic_context import (
  GuardLoweringPlan,
  ReturnLoweringPlan,
  SemanticContext,
)
from sapphire.semantics.types import (
  ArenaType,
  ArrayType,
  GenericTypeParameter,
  MapType,
  MultiReturnType,
  OptionalType,
  RefType,
  SharedRefType,
  StructType,
  TraitType,
)


def _has_destructor_type(
  typ: Any,
  symbol_table: Any = None,
  _visited: set[tuple[str | None, str]] | None = None,
) -> bool:
  """Returns True if *typ* (or any transitive element/field/parent) is RAII."""
  if typ is None:
    return False
  while isinstance(typ, OptionalType):
    typ = typ.base_type
  if isinstance(typ, (ArenaType, RefType, SharedRefType)):
    return True
  if isinstance(typ, ArrayType):
    return _has_destructor_type(typ.element_type, symbol_table, _visited)
  if isinstance(typ, MapType):
    return _has_destructor_type(
      typ.key_type, symbol_table, _visited
    ) or _has_destructor_type(typ.value_type, symbol_table, _visited)
  if isinstance(typ, MultiReturnType):
    return any(
      _has_destructor_type(t, symbol_table, _visited) for t in typ.types
    )
  if isinstance(typ, (TraitType, GenericTypeParameter)):
    return True
  if isinstance(typ, StructType):
    if typ.is_prototype:
      return False
    visited = set() if _visited is None else _visited
    key = (typ.defining_module, typ.name)
    if key in visited:
      return False
    visited.add(key)
    try:
      if typ.has_any_destructor(symbol_table):
        return True
      for field in typ.fields.values():
        if _has_destructor_type(field.field_type, symbol_table, visited):
          return True
      for parent in typ.parent_types:
        if _has_destructor_type(parent, symbol_table, visited):
          return True
      if not typ.parent_types and typ.parent_names and symbol_table is not None:
        for p_name in typ.parent_names:
          p_type = symbol_table.lookup_type(p_name)
          if p_type is not None and _has_destructor_type(
            p_type, symbol_table, visited
          ):
            return True
      return False
    finally:
      visited.remove(key)
  return False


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

    stack.extend(_iter_child_nodes(node))
