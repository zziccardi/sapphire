"""Shared expression and match-arm dataflow walker for semantic analyses.

Provides `ExprDataflowWalker[V]`, a table-driven, lexically-scoped abstract
interpreter over Sapphire expressions and `match`-arm statement blocks.
Consolidates the expression/control-flow traversal previously copy-pasted
across `arena_deps.py`, `arena_escape.py`, `borrow_stack.py`, and
`borrow_checker.py`, ensuring uniform handling of `IfNode.bindings`,
`GuardStmtNode.clauses`, `ForNode` loop bindings (`loop_var`, `key_var`,
`val_var`), nested `BlockNode`/`WhileNode`/`MatchExprNode`, and container
method mutations in a single source of truth.
"""

from __future__ import annotations

from typing import Any

from sapphire.parser.ast import (
  ArrayLiteralNode,
  AssignmentNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  ExprStmtNode,
  ForNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LambdaNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)


def get_lvalue_root_identifier(expr: ASTNode | None) -> IdentifierNode | None:
  """Returns the root `IdentifierNode` of a member/index lvalue chain."""
  cur = expr
  while cur is not None:
    if isinstance(cur, IdentifierNode):
      return cur
    if isinstance(cur, MemberAccessNode):
      cur = cur.receiver
    elif isinstance(cur, IndexExprNode):
      cur = cur.array
    else:
      return None
  return None


def _binding_names(binding: HeaderBindingNode) -> list[str]:
  """Returns all identifier names introduced by a `HeaderBindingNode`."""
  if binding.let_names:
    return list(binding.let_names)
  return [binding.let_name] if binding.let_name else []


def _rhs_for_slot(exprs: list[ASTNode], idx: int) -> ASTNode | None:
  """Returns the RHS expression for target/binding slot *idx*."""
  if len(exprs) == 1:
    return exprs[0]
  return exprs[idx] if idx < len(exprs) else None


class ExprDataflowWalker[V]:
  """Table-driven expression and `match`-arm statement dataflow analyzer.

  Subclasses implement a lattice over values of type ``V`` (`empty`, `merge`,
  `copy_value`) plus leaf hooks (`eval_ident`, `eval_call`, `eval_lambda`, etc.)
  while inheriting exact lexical scoping for `BlockNode`, `VarDeclNode`,
  `AssignmentNode`, `IfNode.bindings`, `GuardStmtNode.clauses`, `WhileNode`,
  `ForNode` (`loop_var`/`key_var`/`val_var`), `MatchExprNode`, and `YieldNode`.
  """

  # Subclasses may enable propagating `recv.m(arg)` argument values into a
  # match-arm local container binding in `ExprStmtNode`.
  track_container_mutations: bool = False

  def empty(self) -> V:
    """Returns the bottom (empty) lattice value."""
    raise NotImplementedError

  def merge(self, acc: V, other: V) -> V:
    """Returns the join (union) of *acc* and *other*."""
    raise NotImplementedError

  def copy_value(self, val: V) -> V:
    """Returns an isolated copy of *val* for environment snapshotting."""
    return val

  def snapshot_state(
    self, env: dict[str, V], extra: Any
  ) -> tuple[dict[str, V], Any]:
    """Snapshots *env* and optional *extra* state before a nested scope."""
    return ({k: self.copy_value(v) for k, v in env.items()}, extra)

  def pre_eval(
    self, node: ASTNode, env: dict[str, V], extra: Any
  ) -> tuple[bool, V] | None:
    """Optional short-circuit hook run before dispatching *node*.

    Return ``(True, value)`` to short-circuit evaluation with ``value``, or
    ``None`` to proceed with normal AST dispatch.
    """
    return None

  def eval_local_ident(
    self,
    name: str,
    *,
    is_move: bool,
    node: ASTNode,
    env: dict[str, V],
    extra: Any,
  ) -> V:
    """Evaluates an identifier already bound in the local match-arm *env*."""
    return self.copy_value(env[name])

  def eval_ident(
    self,
    name: str,
    *,
    is_move: bool,
    node: ASTNode,
    env: dict[str, V],
    extra: Any,
  ) -> V:
    """Evaluates an outer (non-arm-local) identifier or `move` expression."""
    return self.empty()

  def eval_member(
    self, node: MemberAccessNode, env: dict[str, V], extra: Any
  ) -> V:
    return self.eval_expr(node.receiver, env, extra)

  def eval_index(
    self, node: IndexExprNode, env: dict[str, V], extra: Any
  ) -> V:
    return self.eval_expr(node.array, env, extra)

  def eval_unary(
    self,
    node: UnaryOpNode | CastExprNode | CopyNode,
    env: dict[str, V],
    extra: Any,
  ) -> V:
    return self.eval_expr(node.expr, env, extra)

  def eval_clone(self, node: CloneNode, env: dict[str, V], extra: Any) -> V:
    return self.eval_expr(node.expr, env, extra)

  def eval_struct_init(
    self, node: StructInitializerNode, env: dict[str, V], extra: Any
  ) -> V:
    acc = self.empty()
    for field_arg in node.fields:
      acc = self.merge(acc, self.eval_expr(field_arg.expr, env, extra))
    return acc

  def eval_array_lit(
    self, node: ArrayLiteralNode, env: dict[str, V], extra: Any
  ) -> V:
    acc = self.empty()
    for elem in node.elements:
      acc = self.merge(acc, self.eval_expr(elem, env, extra))
    return acc

  def eval_map_lit(
    self, node: MapLiteralNode, env: dict[str, V], extra: Any
  ) -> V:
    acc = self.empty()
    for entry in node.entries:
      acc = self.merge(acc, self.eval_expr(entry.key, env, extra))
      acc = self.merge(acc, self.eval_expr(entry.value, env, extra))
    return acc

  def eval_ternary(
    self, node: TernaryExprNode, env: dict[str, V], extra: Any
  ) -> V:
    return self.merge(
      self.eval_expr(node.true_expr, env, extra),
      self.eval_expr(node.false_expr, env, extra),
    )

  def eval_binary(
    self, node: BinaryOpNode, env: dict[str, V], extra: Any
  ) -> V:
    if node.op == "??":
      return self.merge(
        self.eval_expr(node.left, env, extra),
        self.eval_expr(node.right, env, extra),
      )
    return self.empty()

  def eval_call(self, node: CallNode, env: dict[str, V], extra: Any) -> V:
    return self.empty()

  def eval_lambda(self, node: LambdaNode, env: dict[str, V], extra: Any) -> V:
    return self.empty()

  def on_bind_local(
    self,
    name: str,
    val: V,
    init_expr: ASTNode | None,
    *,
    is_mutable: bool,
    env: dict[str, V],
    extra: Any,
  ) -> None:
    """Records a newly bound local variable inside a match arm."""
    env[name] = self.copy_value(val)

  def on_assign(
    self,
    target: ASTNode,
    rhs_val: V,
    env: dict[str, V],
    extra: Any,
  ) -> None:
    """Updates *env* for an assignment target inside a match arm."""
    if isinstance(target, IdentifierNode):
      if target.name in env:
        env[target.name] = self.copy_value(rhs_val)
      return
    root = get_lvalue_root_identifier(target)
    if root is not None and root.name in env:
      env[root.name] = self.merge(env[root.name], rhs_val)

  def on_expr_stmt(
    self, stmt: ExprStmtNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    """Handles an expression statement inside a match arm."""
    if (
      self.track_container_mutations
      and isinstance(stmt.expr, CallNode)
      and isinstance(stmt.expr.callee, MemberAccessNode)
    ):
      root = get_lvalue_root_identifier(stmt.expr.callee.receiver)
      if root is not None and root.name in env:
        for arg in stmt.expr.arguments:
          arg_val = self.eval_expr(arg.expr, env, extra)
          env[root.name] = self.merge(env[root.name], arg_val)
    return acc

  def on_yield(
    self, stmt: YieldNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    """Accumulates yielded expression values inside a match arm."""
    for yexpr in stmt.expressions:
      acc = self.merge(acc, self.eval_expr(yexpr, env, extra))
    return acc

  def on_return(
    self, stmt: ReturnNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    """Hook for `return` statements inside a match arm (no-op by default)."""
    return acc

  def enter_match_arm(
    self, env: dict[str, V], extra: Any
  ) -> tuple[dict[str, V], Any]:
    """Creates an isolated arm environment before walking a match case body."""
    return self.snapshot_state(env, extra)

  def _eval_ident_node(
    self, node: IdentifierNode, env: dict[str, V], extra: Any
  ) -> V:
    if node.name in env:
      return self.eval_local_ident(
        node.name, is_move=False, node=node, env=env, extra=extra
      )
    return self.eval_ident(
      node.name, is_move=False, node=node, env=env, extra=extra
    )

  def _eval_move_node(
    self, node: MoveNode, env: dict[str, V], extra: Any
  ) -> V:
    if node.name in env:
      return self.eval_local_ident(
        node.name, is_move=True, node=node, env=env, extra=extra
      )
    return self.eval_ident(
      node.name, is_move=True, node=node, env=env, extra=extra
    )

  def _eval_match(
    self, node: MatchExprNode, env: dict[str, V], extra: Any
  ) -> V:
    acc = self.empty()
    for case in node.cases:
      if isinstance(case.body, BlockNode):
        arm_env, arm_extra = self.enter_match_arm(env, extra)
        acc = self.walk_stmt(case.body, arm_env, arm_extra, acc)
      else:
        acc = self.merge(acc, self.eval_expr(case.body, env, extra))
    return acc

  def eval_expr(
    self,
    node: ASTNode | None,
    env: dict[str, V] | None = None,
    extra: Any = None,
  ) -> V:
    """Evaluates *node* under *env* using O(1) type-dispatch table."""
    if node is None:
      return self.empty()
    active_env: dict[str, V] = {} if env is None else env
    short = self.pre_eval(node, active_env, extra)
    if short is not None:
      return short[1]
    method_name = _EXPR_DISPATCH.get(type(node))
    if method_name is None:
      return self.empty()
    # Look up by name on `self` so subclass `@override` hooks run virtually.
    return getattr(self, method_name)(node, active_env, extra)

  def _merge_outer_env(
    self, env: dict[str, V], child_env: dict[str, V]
  ) -> None:
    """Propagates mutations of outer arm-locals from a nested block back."""
    for name in env:
      if name in child_env:
        env[name] = self.merge(env[name], child_env[name])

  def _step_block(
    self, stmt: BlockNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    blk_env, blk_extra = self.snapshot_state(env, extra)
    for sub in stmt.statements:
      acc = self.walk_stmt(sub, blk_env, blk_extra, acc)
    self._merge_outer_env(env, blk_env)
    return acc

  def _step_var_decl(
    self, stmt: VarDeclNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    for idx, name in enumerate(stmt.names):
      init_e = _rhs_for_slot(stmt.exprs, idx)
      val = (
        self.eval_expr(init_e, env, extra)
        if init_e is not None
        else self.empty()
      )
      self.on_bind_local(
        name, val, init_e, is_mutable=stmt.is_mutable, env=env, extra=extra
      )
    return acc

  def _step_assignment(
    self, stmt: AssignmentNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    for idx, target in enumerate(stmt.targets):
      rhs = _rhs_for_slot(stmt.exprs, idx)
      if rhs is None:
        continue
      rhs_val = self.eval_expr(rhs, env, extra)
      self.on_assign(target, rhs_val, env, extra)
    return acc

  def _step_if(self, stmt: IfNode, env: dict[str, V], extra: Any, acc: V) -> V:
    then_env, then_extra = self.snapshot_state(env, extra)
    for binding in stmt.bindings:
      b_val = self.eval_expr(binding.expr, then_env, then_extra)
      for name in _binding_names(binding):
        self.on_bind_local(
          name,
          b_val,
          binding.expr,
          is_mutable=binding.is_mutable,
          env=then_env,
          extra=then_extra,
        )
    acc = self.walk_stmt(stmt.then_block, then_env, then_extra, acc)
    else_env, else_extra = self.snapshot_state(env, extra)
    acc = self.walk_stmt(stmt.else_block, else_env, else_extra, acc)
    self._merge_outer_env(env, then_env)
    self._merge_outer_env(env, else_env)
    return acc

  def _step_guard(
    self, stmt: GuardStmtNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    # `else` runs when a clause fails and must NOT see bindings introduced by
    # the guard clauses, while subsequent statements in the enclosing block do.
    else_env, else_extra = self.snapshot_state(env, extra)
    for clause in stmt.clauses:
      if clause.binding is not None:
        b = clause.binding
        b_val = self.eval_expr(b.expr, env, extra)
        for name in _binding_names(b):
          self.on_bind_local(
            name, b_val, b.expr, is_mutable=b.is_mutable, env=env, extra=extra
          )
    return self.walk_stmt(stmt.else_block, else_env, else_extra, acc)

  def _step_while(
    self, stmt: WhileNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    loop_env, loop_extra = self.snapshot_state(env, extra)
    acc = self.walk_stmt(stmt.block, loop_env, loop_extra, acc)
    self._merge_outer_env(env, loop_env)
    return acc

  def _step_for(
    self, stmt: ForNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    loop_env, loop_extra = self.snapshot_state(env, extra)
    iter_val = self.eval_expr(stmt.iterable, env, extra)
    for name in (stmt.loop_var, stmt.key_var, stmt.val_var):
      if name:
        self.on_bind_local(
          name,
          iter_val,
          stmt.iterable,
          is_mutable=stmt.is_mutable,
          env=loop_env,
          extra=loop_extra,
        )
    acc = self.walk_stmt(stmt.block, loop_env, loop_extra, acc)
    self._merge_outer_env(env, loop_env)
    return acc

  def _step_nested_match(
    self, stmt: MatchExprNode, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    return self.merge(acc, self.eval_expr(stmt, env, extra))

  def walk_stmt(
    self, stmt: ASTNode | None, env: dict[str, V], extra: Any, acc: V
  ) -> V:
    """Walks a statement inside a match arm, accumulating into *acc*."""
    if stmt is None:
      return acc
    method_name = _STMT_DISPATCH.get(type(stmt))
    if method_name is None:
      return acc
    return getattr(self, method_name)(stmt, env, extra, acc)


_EXPR_DISPATCH: dict[type[ASTNode], str] = {
  IdentifierNode: "_eval_ident_node",
  MoveNode: "_eval_move_node",
  MemberAccessNode: "eval_member",
  IndexExprNode: "eval_index",
  UnaryOpNode: "eval_unary",
  CastExprNode: "eval_unary",
  CopyNode: "eval_unary",
  CloneNode: "eval_clone",
  StructInitializerNode: "eval_struct_init",
  ArrayLiteralNode: "eval_array_lit",
  MapLiteralNode: "eval_map_lit",
  TernaryExprNode: "eval_ternary",
  BinaryOpNode: "eval_binary",
  CallNode: "eval_call",
  LambdaNode: "eval_lambda",
  MatchExprNode: "_eval_match",
}

_STMT_DISPATCH: dict[type[ASTNode], str] = {
  BlockNode: "_step_block",
  VarDeclNode: "_step_var_decl",
  AssignmentNode: "_step_assignment",
  ExprStmtNode: "on_expr_stmt",
  IfNode: "_step_if",
  GuardStmtNode: "_step_guard",
  WhileNode: "_step_while",
  ForNode: "_step_for",
  MatchExprNode: "_step_nested_match",
  YieldNode: "on_yield",
  ReturnNode: "on_return",
}
