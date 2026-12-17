"""Reusable AST child iteration and lexically-scoped walker utilities.

Provides `iter_child_nodes()` and `ScopedASTWalker[ScopeState]` built directly
on `ASTNode.iter_fields()` so semantic analyzers, lowering passes, and LSP
providers can traverse Sapphire ASTs without duplicating 20-branch recursive
`isinstance` walkers.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  ForNode,
  GuardStmtNode,
  HeaderBindingNode,
  IfNode,
  LambdaNode,
  MatchExprNode,
  VarDeclNode,
  WhileNode,
)


def iter_child_nodes(node: ASTNode) -> Iterator[ASTNode]:
  """Yields direct child `ASTNode` instances from all public dataclass fields.

  Traverses single `ASTNode` fields as well as `list`, `tuple`, and `dict`
  containers without mutating the AST or touching `__dict__`.
  """
  for field_name, value in node.iter_fields():
    if field_name.startswith("_") or value is None:
      continue
    if isinstance(value, ASTNode):
      yield value
    elif isinstance(value, list | tuple):
      for item in value:
        if isinstance(item, ASTNode):
          yield item
    elif isinstance(value, dict):
      for item in value.values():
        if isinstance(item, ASTNode):
          yield item


class ScopedASTWalker[ScopeState]:
  """Base AST walker with built-in lexical scope snapshot/restore handling.

  Subclasses override `snapshot_scope`, `restore_scope`, `bind_name`, and
  `visit_node` (or `on_header_binding`) to implement scoped analyses—such as
  capture-mode scanning, closure-box detection, and arena/borrow propagation—
  while sharing exact Sapphire lexical-scoping semantics for `BlockNode`,
  `VarDeclNode`, `IfNode`, `GuardStmtNode`, `WhileNode`, `ForNode`,
  `MatchExprNode`, and `LambdaNode`.
  """

  def snapshot_scope(self, state: ScopeState) -> Any:
    """Returns a snapshot of *state* before entering a nested lexical scope."""
    return state

  def restore_scope(self, state: ScopeState, saved: Any) -> None:
    """Restores *state* from *saved* when exiting a nested lexical scope."""

  def bind_name(
    self, state: ScopeState, name: str, *, node: ASTNode | None = None
  ) -> None:
    """Records a newly bound local identifier *name* in the current scope."""

  def on_header_binding(
    self, state: ScopeState, binding: HeaderBindingNode, owner: ASTNode
  ) -> None:
    """Walks a header binding's RHS and binds its introduced names."""
    self.walk(binding.expr, state)
    names = binding.let_names or (
      [binding.let_name] if binding.let_name else []
    )
    for name in names:
      self.bind_name(state, name, node=binding)

  def walk_children(self, node: ASTNode, state: ScopeState) -> None:
    """Recursively walks all direct child `ASTNode` instances of *node*."""
    for child in iter_child_nodes(node):
      self.walk(child, state)

  def visit_node(self, node: ASTNode, state: ScopeState) -> None:
    """Handles non-scoping AST nodes; defaults to walking all children."""
    self.walk_children(node, state)

  def walk(  # noqa: C901
    self, node: ASTNode | list[Any] | tuple[Any, ...] | None, state: ScopeState
  ) -> None:
    """Walks *node* while maintaining Sapphire lexical scoping invariants."""
    match node:
      case None:
        return
      case list() | tuple():
        for item in node:
          self.walk(item, state)
      case BlockNode(statements=stmts):
        saved = self.snapshot_scope(state)
        try:
          self.walk(stmts, state)
        finally:
          self.restore_scope(state, saved)
      case VarDeclNode(exprs=exprs, names=names):
        # Evaluate RHS expressions before binding LHS names so `let x = x;`
        # resolves the outer `x` rather than self-shadowing.
        self.walk(exprs, state)
        for name in names:
          self.bind_name(state, name, node=node)
      case IfNode(
        bindings=bindings,
        condition=cond,
        then_block=then_block,
        else_block=else_block,
      ):
        saved = self.snapshot_scope(state)
        try:
          for binding in bindings:
            self.on_header_binding(state, binding, node)
          self.walk(cond, state)
          self.walk(then_block, state)
        finally:
          self.restore_scope(state, saved)
        # `else` does not see header bindings introduced by `if let`/`if var`.
        self.walk(else_block, state)
      case GuardStmtNode(clauses=clauses, else_block=else_block):
        # Evaluate `guard` clauses in order: earlier clause bindings are visible
        # to subsequent clauses and statements after the guard, but NOT to the
        # `else` block (which runs when a clause fails).
        pre_guard = self.snapshot_scope(state)
        for clause in clauses:
          if clause.binding is not None:
            self.on_header_binding(state, clause.binding, node)
          elif clause.condition is not None:
            self.walk(clause.condition, state)
        post_guard = self.snapshot_scope(state)
        try:
          self.restore_scope(state, pre_guard)
          self.walk(else_block, state)
        finally:
          self.restore_scope(state, post_guard)
      case WhileNode(condition=cond, block=block):
        self.walk(cond, state)
        self.walk(block, state)
      case ForNode(
        iterable=iterable,
        loop_var=loop_var,
        key_var=key_var,
        val_var=val_var,
        block=block,
      ):
        self.walk(iterable, state)
        saved = self.snapshot_scope(state)
        try:
          for name in (loop_var, key_var, val_var):
            if name:
              self.bind_name(state, name, node=node)
          self.walk(block, state)
        finally:
          self.restore_scope(state, saved)
      case MatchExprNode(subject=subject, cases=cases):
        self.walk(subject, state)
        for case_node in cases:
          self.walk(case_node.patterns, state)
          saved = self.snapshot_scope(state)
          try:
            self.walk(case_node.body, state)
          finally:
            self.restore_scope(state, saved)
      case LambdaNode(parameters=params, body=body):
        saved = self.snapshot_scope(state)
        try:
          for param in params:
            self.bind_name(state, param.name, node=param)
          self.walk(body, state)
        finally:
          self.restore_scope(state, saved)
      case ASTNode():
        self.visit_node(node, state)
