"""Non-lexical unwrap freeze/NLL tracking and guard statement visitor.

Extracted from `sapphire/semantics/control_flow_visitor.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BlockNode,
  BreakNode,
  CallNode,
  ContinueNode,
  ExprStmtNode,
  ForNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  LambdaNode,
  LiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  VarDeclNode,
  WhileNode,
)
from sapphire.parser.ast_walker import iter_child_nodes
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.lints import (
  check_block_copy_writeback_antipatterns,
  check_block_test_size_before_index,
  check_guard_contains_access,
)
from sapphire.semantics.symbol_table import (
  ArrayType,
  FrozenLvalue,
  MapType,
  PrimitiveType,
  RefType,
  SharedRefType,
  Type,
  VariableSymbol,
)
from sapphire.semantics.types import type_contains_coroutine

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


@dataclass(slots=True)
class _ActiveNllFreeze:
  """Tracks a live unwrap, local-borrow, or closure/coroutine NLL freeze."""

  scope: Any
  alias_names: set[str]
  freeze_entry: FrozenLvalue
  freeze_loop_depth: int
  live_after_current_stmt: bool = True


@dataclass(slots=True)
class _TrackedNllFreeze:
  """Block-local NLL tracking record for a freeze active in a statement list."""

  var_name: str
  freeze_entry: FrozenLvalue
  last_idx: int
  alias_names: set[str]
  active_entry: _ActiveNllFreeze


@dataclass(slots=True)
class _OuterNllLiveness:
  """Tracks remaining liveness of an outer NLL freeze within a nested block."""

  active_entry: _ActiveNllFreeze
  last_idx: int
  alias_names: set[str]


class NllUnwrapMixin(_TypeCheckerBase):
  """Tracks unwrap binding freezes, termination, and `guard` clauses."""

  def _is_diverging_assert(self, stmt: ASTNode) -> bool:
    """Returns True for `assert(false, ...)` calls that always panic."""
    if not isinstance(stmt, ExprStmtNode):
      return False
    expr = stmt.expr
    if not isinstance(expr, CallNode):
      return False
    if not (
      isinstance(expr.callee, IdentifierNode) and expr.callee.name == "assert"
    ):
      return False
    if not expr.arguments:
      return False
    first_arg = expr.arguments[0].expr
    return isinstance(first_arg, LiteralNode) and first_arg.value is False

  def _stmt_exits_control_flow(
    self, stmt: ASTNode, *, include_loop_exits: bool
  ) -> bool:
    """Returns True if *stmt* unconditionally exits via return/assert (and
    break/continue when *include_loop_exits* is True).
    """
    if isinstance(stmt, ReturnNode) or self._is_diverging_assert(stmt):
      return True
    if include_loop_exits and isinstance(stmt, (BreakNode, ContinueNode)):
      return True
    if isinstance(stmt, IfNode) and stmt.then_block and stmt.else_block:
      then_exits = self._block_exits_control_flow(
        stmt.then_block, include_loop_exits=include_loop_exits
      )
      else_exits = (
        self._stmt_exits_control_flow(
          stmt.else_block, include_loop_exits=include_loop_exits
        )
        if isinstance(stmt.else_block, ASTNode)
        else self._block_exits_control_flow(
          stmt.else_block, include_loop_exits=include_loop_exits
        )
      )
      return then_exits and else_exits
    if isinstance(stmt, BlockNode):
      return self._block_exits_control_flow(
        stmt, include_loop_exits=include_loop_exits
      )
    if isinstance(stmt, ExprStmtNode) and isinstance(stmt.expr, MatchExprNode):
      stmt = stmt.expr
    if isinstance(stmt, MatchExprNode) and self.context.is_exhaustive_match(
      stmt
    ):
      return bool(stmt.cases) and all(
        self._stmt_exits_control_flow(
          c.body, include_loop_exits=include_loop_exits
        )
        for c in stmt.cases
      )
    return False

  def _block_exits_control_flow(
    self, block: BlockNode, *, include_loop_exits: bool
  ) -> bool:
    return any(
      self._stmt_exits_control_flow(stmt, include_loop_exits=include_loop_exits)
      for stmt in block.statements
    )

  def _statement_terminates(self, stmt: ASTNode) -> bool:
    return self._stmt_exits_control_flow(stmt, include_loop_exits=True)

  def _stmt_always_returns(self, stmt: ASTNode) -> bool:
    """Returns True if *stmt* unconditionally exits the enclosing function via
    `return` or a diverging `assert(false, ...)`.
    """
    return self._stmt_exits_control_flow(stmt, include_loop_exits=False)

  def _block_always_returns(self, block: BlockNode) -> bool:
    return self._block_exits_control_flow(block, include_loop_exits=False)

  def _find_last_use_for_names(
    self, stmts: Sequence[ASTNode], names: set[str], start_idx: int
  ) -> int:
    """Returns last index in *stmts* referencing any name in *names*, `len` if
    captured by a lambda, or `-1` if unused.
    """
    last_idx = -1
    for idx in range(start_idx, len(stmts)):
      stmt = stmts[idx]
      for name in names:
        if self._ast_captures_ident_in_lambda(stmt, name):
          return len(stmts)
        if self._ast_references_ident(stmt, name):
          last_idx = idx
    return last_idx

  def _ast_references_any_outside(
    self, root: ASTNode, excluded: ASTNode, names: set[str]
  ) -> bool:
    """Returns True if *root* references any name in *names* outside the
    *excluded* subtree (by object identity).
    """
    if root is excluded:
      return False
    if isinstance(root, (IdentifierNode, MoveNode)):
      return root.name in names
    return any(
      self._ast_references_any_outside(child, excluded, names)
      for child in iter_child_nodes(root)
    )

  def _collect_branch_dying_freezes(
    self, arm: ASTNode, *, branch_owner: ASTNode | None = None
  ) -> list[_ActiveNllFreeze]:
    """Returns active NLL freezes that cannot remain live after *arm*."""
    active: list[_ActiveNllFreeze] = self._active_unwrap_freezes
    if not active:
      return []
    arm_terminates = (
      self._block_terminates(arm)
      if isinstance(arm, BlockNode)
      else self._statement_terminates(arm)
    )
    always_returns = (
      self._block_always_returns(arm)
      if isinstance(arm, BlockNode)
      else self._stmt_always_returns(arm)
    )
    dying: list[_ActiveNllFreeze] = []
    cur_stmt = self._current_nll_stmt
    for entry in active:
      if entry.freeze_entry not in entry.scope.frozen_lvalues:
        continue
      same_loop = self.loop_depth == entry.freeze_loop_depth
      if arm_terminates and (always_returns or same_loop):
        dying.append(entry)
        continue
      if not entry.live_after_current_stmt and same_loop:
        # An embedded expression (e.g. `(match m { ... }) + b.x`) must not
        # unfreeze if a sibling subexpression in the same statement uses `b`.
        if (
          branch_owner is not None
          and cur_stmt is not None
          and cur_stmt is not branch_owner
          and self._ast_references_any_outside(
            cur_stmt, branch_owner, entry.alias_names
          )
        ):
          continue
        dying.append(entry)
    return dying

  @staticmethod
  def _restore_temp_unfrozen(
    temporarily_unfrozen: list[tuple[Any, FrozenLvalue]],
  ) -> None:
    """Restores freezes temporarily released inside a branch arm."""
    for unwrap_scope, freeze_entry in temporarily_unfrozen:
      if freeze_entry not in unwrap_scope.frozen_lvalues:
        unwrap_scope.frozen_lvalues.append(freeze_entry)

  def _visit_branch_block_with_nll(
    self,
    arm: BlockNode,
    dying: list[_ActiveNllFreeze],
    initial_freezes: list[tuple[str, FrozenLvalue]] | None,
    freeze_scope: Any,
  ) -> None:
    """Visits a `BlockNode` branch arm with branch-aware NLL unfreezing."""
    temporarily_unfrozen: list[tuple[Any, FrozenLvalue]] = []
    branch_local: list[_OuterNllLiveness] = []
    for entry in dying:
      last_in_arm = self._find_last_use_for_names(
        arm.statements, entry.alias_names, 0
      )
      if last_in_arm == -1:
        entry.scope.frozen_lvalues.remove(entry.freeze_entry)
        temporarily_unfrozen.append((entry.scope, entry.freeze_entry))
      elif last_in_arm < len(arm.statements):
        branch_local.append(
          _OuterNllLiveness(
            active_entry=entry,
            last_idx=last_in_arm,
            alias_names=set(entry.alias_names),
          )
        )
    try:
      self.symbol_table.enter_scope()
      try:
        self._visit_stmts_with_unwrap_nll(
          arm.statements,
          initial_freezes=initial_freezes,
          freeze_scope=freeze_scope,
          inherited_dying=branch_local,
          temporarily_unfrozen_out=temporarily_unfrozen,
        )
      finally:
        cur_scope = self.symbol_table.current_scope
        self._restore_moved_symbols(
          {s for s in self.moved_symbols if s.scope_defined != cur_scope}
        )
        self.uninitialized_symbols = {
          s for s in self.uninitialized_symbols if s.scope_defined != cur_scope
        }
        self.symbol_table.exit_scope()
    finally:
      self._restore_temp_unfrozen(temporarily_unfrozen)

  def _visit_branch_with_nll_unfreeze(
    self,
    arm: ASTNode,
    *,
    branch_owner: ASTNode | None = None,
    initial_freezes: list[tuple[str, FrozenLvalue]] | None = None,
    freeze_scope: Any = None,
  ) -> Any:
    """Visits an `if`/`else`/`guard`/`match` arm with branch-aware NLL.

    A freeze may unfreeze inside *arm* either when *arm* exits the freeze's
    scope (terminating branch) or when the freeze is not live after the
    enclosing branch statement at the same loop depth. Unfrozen entries are
    restored on exit so sibling arms independently observe the active freeze.
    """
    if isinstance(arm, IfNode):
      # Keep active freezes live while checking `else if` condition/bindings,
      # and rebind `_current_nll_stmt` to the nested `IfNode` so its arms do
      # not treat uses in earlier mutually exclusive arms as sibling uses.
      prev_stmt = self._current_nll_stmt
      self._current_nll_stmt = arm
      try:
        return self.visit(arm)
      finally:
        self._current_nll_stmt = prev_stmt

    dying = self._collect_branch_dying_freezes(arm, branch_owner=branch_owner)
    if isinstance(arm, BlockNode):
      self._visit_branch_block_with_nll(
        arm, dying, initial_freezes, freeze_scope
      )
      return None

    temporarily_unfrozen: list[tuple[Any, FrozenLvalue]] = []
    for entry in dying:
      if not any(
        self._ast_references_ident(arm, name)
        or self._ast_captures_ident_in_lambda(arm, name)
        for name in entry.alias_names
      ):
        entry.scope.frozen_lvalues.remove(entry.freeze_entry)
        temporarily_unfrozen.append((entry.scope, entry.freeze_entry))
    try:
      return self.visit(arm)
    finally:
      self._restore_temp_unfrozen(temporarily_unfrozen)

  def _block_terminates(self, block: BlockNode) -> bool:
    return any(self._statement_terminates(stmt) for stmt in block.statements)

  def _ast_captures_ident_in_lambda(
    self, ast_node: ASTNode | None, name: str
  ) -> bool:
    """Returns True if any LambdaNode within *ast_node* captures *name*."""
    if ast_node is None:
      return False
    if isinstance(ast_node, LambdaNode):
      param_names = {p.name for p in ast_node.parameters}
      return bool(
        name not in param_names
        and self._ast_references_ident(ast_node.body, name)
      )
    return any(
      self._ast_captures_ident_in_lambda(child, name)
      for child in iter_child_nodes(ast_node)
    )

  def _resolve_container_get_unwrap(
    self, expr: ASTNode
  ) -> tuple[tuple[str, list[str]], ASTNode, ASTNode, bool] | None:
    """Resolves `container.get(key)` on a Map or Array lvalue."""
    if not (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and expr.callee.member == "get"
      and not expr.callee.is_optional
      and len(expr.arguments) == 1
    ):
      return None
    recv = expr.callee.receiver
    recv_t = self.node_types.get(recv)
    while isinstance(recv_t, (RefType, SharedRefType)):
      recv_t = recv_t.inner_type
    if not isinstance(recv_t, (MapType, ArrayType)):
      return None
    recv_res = BorrowChecker.get_lvalue_path(self.symbol_table, recv)
    if not recv_res:
      return None
    arg = expr.arguments[0]
    key_expr = arg.expr
    return (recv_res, recv, key_expr, isinstance(recv_t, ArrayType))

  def _resolve_readonly_container_view_unwrap(
    self, expr: ASTNode
  ) -> tuple[str, list[str]] | None:
    """Resolves `arr.first()` / `arr.last()` on an Array lvalue for read-only
    unwrap freezing (`if let` / `guard let`).
    """
    if not (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and expr.callee.member in ("first", "last")
      and not expr.callee.is_optional
      and not expr.arguments
    ):
      return None
    recv = expr.callee.receiver
    recv_t = self.node_types.get(recv)
    while isinstance(recv_t, (RefType, SharedRefType)):
      recv_t = recv_t.inner_type
    if not isinstance(recv_t, ArrayType):
      return None
    return BorrowChecker.get_lvalue_path(self.symbol_table, recv)

  def _error_temp_unwrap(self, node: ASTNode) -> None:
    """Reports a mutable optional unwrap targeting a temporary expression."""
    self.error(
      "Mutable optional unwrap ('if var' / 'guard var') requires a mutable "
      "variable, field, or collection element, not a temporary value.",
      node=node,
      hint=(
        "Use 'if let' / 'guard let' for temporary values, or bind to a "
        "'var' variable first."
      ),
    )

  def _is_consuming_unwrap_expr(self, expr: ASTNode) -> bool:
    """Returns True for `move opt` or `opt.extract()` consuming unwraps."""
    if isinstance(expr, MoveNode):
      return True
    if isinstance(expr, CallNode) and isinstance(expr.callee, MemberAccessNode):
      ext_res = self.context.get_member(expr.callee)
      return ext_res is not None and ext_res.is_optional_extract
    return False

  def _report_immutable_unwrap_chain(
    self, target_lvalue_node: ASTNode, err_node: ASTNode
  ) -> bool:
    """Reports an error if *target_lvalue_node* traverses an immutable field or
    `__proto__`; returns True if an error was reported.
    """
    immut = BorrowChecker.find_immutable_target_in_chain(
      self, target_lvalue_node
    )
    if immut is None:
      return False
    field_name, owner_label = immut
    detail = (
      "read-only '__proto__'"
      if field_name == "__proto__"
      else f"constant field '{field_name}' of '{owner_label}'"
    )
    self.error(
      f"Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
      f"through {detail}.",
      node=err_node,
    )
    return True

  def _push_unwrap_freeze(
    self,
    binding: HeaderBindingNode,
    canon_root: str,
    canon_path: list[str],
    freeze_label: str,
    kind: str,
    holder_name: str,
    *,
    is_mutable: bool,
  ) -> FrozenLvalue:
    """Constructs and records an unwrap `FrozenLvalue` in the current scope."""
    holder_sym = self.symbol_table.lookup(holder_name)
    freeze_entry = FrozenLvalue(
      root=canon_root,
      path=canon_path,
      reason=freeze_label,
      kind=kind,
      holder_name=holder_name,
      bind_line=binding.start_line,
      bind_node=binding,
      is_mutable=is_mutable,
      holder_symbol=(
        holder_sym if isinstance(holder_sym, VariableSymbol) else None
      ),
    )
    self.symbol_table.current_scope.frozen_lvalues.append(freeze_entry)
    return freeze_entry

  def _register_immutable_unwrap_freeze(
    self,
    binding: HeaderBindingNode,
    freeze_label: str,
    names_and_types: list[tuple[str, Type]] | None,
  ) -> list[tuple[str, FrozenLvalue]]:
    """Registers read freezes for non-copyable `if let` / `guard let` unwraps.

    Copyable values are copied out at the unwrap site so the source stays
    unfrozen; non-copyable types borrow the source lvalue or container view and
    must block conflicting mutations until their last NLL use.
    """
    bound_pairs = (
      names_and_types
      if names_and_types is not None
      else [
        (
          binding.let_name,
          self.node_types.get(binding, PrimitiveType("none")),
        )
      ]
    )
    non_copy_names = [
      name
      for name, b_type in bound_pairs
      if not b_type.is_implicitly_copyable_type(self.symbol_table)
    ]
    if not non_copy_names:
      return []
    b_res = BorrowChecker.get_lvalue_path(self.symbol_table, binding.expr)
    if not b_res:
      c_info = self._resolve_container_get_unwrap(binding.expr)
      if c_info is not None:
        b_res = c_info[0]
    if not b_res:
      b_res = self._resolve_readonly_container_view_unwrap(binding.expr)
    if not b_res:
      return []
    kind = "guard_let" if "guard" in freeze_label else "if_let"
    canon_root, canon_path = self.canonicalize_lvalue_path(b_res[0], b_res[1])
    return [
      (
        name,
        self._push_unwrap_freeze(
          binding,
          canon_root,
          canon_path,
          freeze_label,
          kind,
          name,
          is_mutable=False,
        ),
      )
      for name in non_copy_names
    ]

  def _register_mutable_unwrap_freeze(
    self, binding: HeaderBindingNode, freeze_label: str
  ) -> list[tuple[str, FrozenLvalue]]:
    """Validates and registers a mutable freeze for `if var` / `guard var`."""
    # Consuming unwraps (`move opt` / `opt.extract()`) transfer ownership out
    # of the source, so no borrow freeze is needed.
    if self._is_consuming_unwrap_expr(binding.expr):
      return []
    b_res = BorrowChecker.get_lvalue_path(self.symbol_table, binding.expr)
    container_info = None
    target_lvalue_node = binding.expr
    if not b_res:
      container_info = self._resolve_container_get_unwrap(binding.expr)
      if container_info:
        b_res = container_info[0]
        target_lvalue_node = container_info[1]
    if not b_res:
      if not self._report_immutable_unwrap_chain(
        target_lvalue_node, binding.expr
      ):
        self._error_temp_unwrap(binding.expr)
      return []
    if self.has_shared_ref_base(target_lvalue_node):
      self.error(
        "Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
        "through deeply immutable 'SharedRef'.",
        node=binding.expr,
      )
      return []
    root_sym = BorrowChecker.lookup_lvalue_root_symbol(
      self.symbol_table, b_res[0]
    )
    if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
      self.error(
        f"Mutable optional unwrap ('if var' / 'guard var') requires a mutable "
        f"source variable, but '{b_res[0]}' is immutable.",
        node=binding.expr,
      )
      return []
    if self._report_immutable_unwrap_chain(target_lvalue_node, binding.expr):
      return []
    freeze_reason = self.get_frozen_lvalue_reason(b_res[0], b_res[1])
    if freeze_reason is not None:
      self.error(
        f"Cannot mutably unwrap '{b_res[0]}' while it is frozen by "
        f"{freeze_reason} (mutable aliasing violation).",
        node=binding.expr,
      )
      return []
    if container_info:
      _, recv, key_expr, is_array = container_info
      self.context.writeback_containers[binding] = (recv, key_expr, is_array)
    kind = "guard_var" if "guard" in freeze_label else "if_var"
    canon_root, canon_path = self.canonicalize_lvalue_path(b_res[0], b_res[1])
    freeze_entry = self._push_unwrap_freeze(
      binding,
      canon_root,
      canon_path,
      freeze_label,
      kind,
      binding.let_name,
      is_mutable=True,
    )
    return [(binding.let_name, freeze_entry)]

  def _register_unwrap_binding_freeze(
    self,
    binding: HeaderBindingNode,
    freeze_label: str,
    names_and_types: list[tuple[str, Type]] | None = None,
  ) -> list[tuple[str, FrozenLvalue]]:
    """Validates and registers optional-unwrap freezes on source lvalues."""
    if not binding.is_unwrap:
      return []
    if not binding.is_mutable:
      return self._register_immutable_unwrap_freeze(
        binding, freeze_label, names_and_types
      )
    return self._register_mutable_unwrap_freeze(binding, freeze_label)

  def _add_holder_by_name(
    self, name: str, holders: list[VariableSymbol], seen_ids: set[int]
  ) -> None:
    """Appends the root variable symbol for *name* if not already seen."""
    sym = BorrowChecker.lookup_lvalue_root_symbol(self.symbol_table, name)
    if isinstance(sym, VariableSymbol) and id(sym) not in seen_ids:
      seen_ids.add(id(sym))
      holders.append(sym)

  def _add_holder_lvalue(
    self,
    expr: ASTNode | None,
    holders: list[VariableSymbol],
    seen_ids: set[int],
  ) -> None:
    """Appends the root variable symbol for lvalue *expr*, if any."""
    if expr is None:
      return
    path = BorrowChecker.get_lvalue_path(self.symbol_table, expr)
    if path is not None:
      self._add_holder_by_name(path[0], holders, seen_ids)

  def _add_guard_holder_bindings(
    self,
    stmt: GuardStmtNode,
    holders: list[VariableSymbol],
    seen_ids: set[int],
  ) -> None:
    """Adds top-level `guard` clause binding symbols to *holders*."""
    for clause in stmt.clauses:
      if clause.binding is not None:
        for name in clause.binding.let_names or [clause.binding.let_name]:
          self._add_holder_by_name(name, holders, seen_ids)

  def _walk_stmt_holders(
    self,
    cur: ASTNode | None,
    is_top: bool,
    holders: list[VariableSymbol],
    seen_ids: set[int],
  ) -> None:
    """Recursively gathers variable symbols defined or mutated by *cur*."""
    if cur is None:
      return
    match cur:
      case VarDeclNode() if is_top:
        for name in cur.names:
          self._add_holder_by_name(name, holders, seen_ids)
      case GuardStmtNode():
        self._walk_stmt_holders(cur.else_block, False, holders, seen_ids)
        if is_top:
          self._add_guard_holder_bindings(cur, holders, seen_ids)
      case AssignmentNode():
        for target in cur.targets:
          self._add_holder_lvalue(target, holders, seen_ids)
      case ExprStmtNode(expr=CallNode() as call):
        if isinstance(call.callee, MemberAccessNode):
          self._add_holder_lvalue(call.callee.receiver, holders, seen_ids)
        for arg in call.arguments:
          self._add_holder_lvalue(arg.expr, holders, seen_ids)
      case BlockNode():
        for inner in cur.statements:
          self._walk_stmt_holders(inner, False, holders, seen_ids)
      case IfNode():
        self._walk_stmt_holders(cur.then_block, False, holders, seen_ids)
        self._walk_stmt_holders(cur.else_block, False, holders, seen_ids)
      case WhileNode() | ForNode():
        self._walk_stmt_holders(cur.block, False, holders, seen_ids)
      case MatchExprNode():
        for case in cur.cases:
          if isinstance(case.body, BlockNode):
            self._walk_stmt_holders(case.body, False, holders, seen_ids)
      case _:
        pass

  def _collect_stmt_holder_symbols(self, stmt: ASTNode) -> list[VariableSymbol]:
    """Returns variable symbols defined or mutated by *stmt* (including outer
    holders updated inside nested control-flow blocks) that may carry stack
    borrows (closures or coroutines).

    Inner-scope variable shadowing is forbidden by `shadowing_checker.py`, so
    nested declarations cannot alias outer symbols in `self.symbol_table`.
    """
    holders: list[VariableSymbol] = []
    self._walk_stmt_holders(stmt, True, holders, set())
    return holders

  def _register_holder_capture_freezes(
    self,
    holder_sym: VariableSymbol,
    borrowed_names: set[str],
    all_caps: set[str],
    holder_last_idx: int,
    stmt: ASTNode,
    stmts: Sequence[ASTNode],
    active_scope: Any,
    tracked: list[_TrackedNllFreeze],
  ) -> int:
    """Registers or extends capture freezes for *holder_sym*."""
    pushed = 0
    is_coro = type_contains_coroutine(holder_sym.symbol_type)
    last_node = (
      stmts[holder_last_idx] if 0 <= holder_last_idx < len(stmts) else None
    )
    last_line = last_node.start_line if last_node is not None else None
    for b_name in sorted(all_caps):
      b_sym = self.symbol_table.lookup(b_name)
      if (
        not isinstance(b_sym, VariableSymbol)
        or b_sym.scope_defined is None
        or b_sym.scope_defined.parent is None
      ):
        continue
      # Skip immutable copyable captures unless explicitly stack-borrowed.
      if (
        b_sym.symbol_type.is_implicitly_copyable_type(self.symbol_table)
        and not b_sym.is_mutable
        and b_name not in borrowed_names
      ):
        continue
      canon_root, canon_path = self.canonicalize_lvalue_path(b_name, [])
      if is_coro and b_name in borrowed_names:
        kind, reason = "coroutine_borrow", f"live coroutine '{holder_sym.name}'"
      else:
        kind = "stack_borrow_move_only"
        reason = f"live closure '{holder_sym.name}'"
      existing = next(
        (
          rec
          for rec in tracked
          if rec.freeze_entry.holder_symbol is holder_sym
          and rec.freeze_entry.root == canon_root
          and rec.freeze_entry.path == canon_path
          and rec.freeze_entry.kind == kind
        ),
        None,
      )
      if existing is not None:
        if holder_last_idx > existing.last_idx:
          existing.last_idx = holder_last_idx
          existing.freeze_entry.last_use_line = last_line
          existing.freeze_entry.last_use_node = last_node
        continue
      fe = FrozenLvalue(
        root=canon_root,
        path=canon_path,
        reason=reason,
        kind=kind,
        holder_name=holder_sym.name,
        bind_line=stmt.start_line,
        bind_node=stmt,
        last_use_line=last_line,
        last_use_node=last_node,
        is_mutable=False,
        holder_symbol=holder_sym,
      )
      active_scope.frozen_lvalues.append(fe)
      aliases: set[str] = {holder_sym.name}
      ae = _ActiveNllFreeze(active_scope, aliases, fe, self.loop_depth)
      self._active_unwrap_freezes.append(ae)
      pushed += 1
      tracked.append(
        _TrackedNllFreeze(holder_sym.name, fe, holder_last_idx, aliases, ae)
      )
    return pushed

  def _propagate_stmt_holder_nll(
    self,
    stmt: ASTNode,
    s_idx: int,
    stmts: Sequence[ASTNode],
    active_scope: Any,
    tracked: list[_TrackedNllFreeze],
    outer_recs: tuple[_OuterNllLiveness, ...],
  ) -> int:
    """Propagates NLL freezes from closures/coroutines created or updated by
    *stmt*. Returns the number of newly pushed active freeze entries.
    """
    pushed = 0
    for holder_sym in self._collect_stmt_holder_symbols(stmt):
      borrowed_names = set(holder_sym.stack_borrow_symbols)
      closure_caps = set(holder_sym.closure_read_captures) | set(
        holder_sym.closure_mutated_captures
      )
      all_caps = (borrowed_names | closure_caps) - {holder_sym.name}
      if not all_caps:
        continue

      holder_last_idx = self._find_last_use_for_names(
        stmts, {holder_sym.name}, s_idx + 1
      )
      body_scope = self.symbol_table.current_scope
      # Holders defined in an outer scope can outlive this block, so keep
      # their captured freezes active until block exit.
      if (
        holder_sym.scope_defined is not None
        and holder_sym.scope_defined is not body_scope
        and holder_sym.scope_defined is not active_scope
      ):
        holder_last_idx = len(stmts)

      last_node = (
        stmts[holder_last_idx] if 0 <= holder_last_idx < len(stmts) else None
      )
      last_line = last_node.start_line if last_node is not None else None
      for rec in tracked:
        if all_caps & rec.alias_names:
          rec.alias_names.add(holder_sym.name)
          if holder_last_idx > rec.last_idx:
            rec.last_idx = holder_last_idx
            rec.freeze_entry.last_use_line = last_line
            rec.freeze_entry.last_use_node = last_node

      for o_rec in outer_recs:
        if all_caps & o_rec.alias_names:
          o_rec.alias_names.add(holder_sym.name)
          if holder_last_idx > o_rec.last_idx:
            o_rec.last_idx = holder_last_idx

      if holder_last_idx > s_idx:
        pushed += self._register_holder_capture_freezes(
          holder_sym,
          borrowed_names,
          all_caps,
          holder_last_idx,
          stmt,
          stmts,
          active_scope,
          tracked,
        )
    return pushed

  def _collect_nested_outer_liveness(
    self,
    stmts: Sequence[ASTNode],
    dying_items: list[_OuterNllLiveness],
  ) -> list[_OuterNllLiveness]:
    """Recomputes block-local liveness for outer freezes dying after the
    enclosing statement so an earlier branch in a nested block cannot unfreeze
    a borrow still used by a later statement in the same block.
    """
    dying_entry_ids = {id(d_rec.active_entry) for d_rec in dying_items}
    outer_liveness: list[_OuterNllLiveness] = []
    for outer_entry in self._active_unwrap_freezes:
      if (
        not outer_entry.live_after_current_stmt
        and id(outer_entry) not in dying_entry_ids
      ):
        last_in_blk = self._find_last_use_for_names(
          stmts, outer_entry.alias_names, 0
        )
        if last_in_blk > -1:
          outer_liveness.append(
            _OuterNllLiveness(
              outer_entry, last_in_blk, set(outer_entry.alias_names)
            )
          )
    return outer_liveness

  def _register_nll_freezes(
    self,
    freezes: list[tuple[str, FrozenLvalue]],
    start_idx: int,
    stmts: Sequence[ASTNode],
    active_scope: Any,
    tracked: list[_TrackedNllFreeze],
  ) -> int:
    """Tracks *freezes* whose holders are used in *stmts[start_idx:]* and
    immediately releases any freeze with no remaining uses.
    """
    pushed = 0
    for var_name, freeze_entry in freezes:
      last_idx = self._find_last_use_for_names(stmts, {var_name}, start_idx)
      if last_idx == -1:
        if freeze_entry in active_scope.frozen_lvalues:
          active_scope.frozen_lvalues.remove(freeze_entry)
        continue
      if 0 <= last_idx < len(stmts):
        freeze_entry.last_use_line = stmts[last_idx].start_line
        freeze_entry.last_use_node = stmts[last_idx]
      alias_names: set[str] = {var_name}
      active_entry = _ActiveNllFreeze(
        active_scope, alias_names, freeze_entry, self.loop_depth
      )
      self._active_unwrap_freezes.append(active_entry)
      pushed += 1
      tracked.append(
        _TrackedNllFreeze(
          var_name, freeze_entry, last_idx, alias_names, active_entry
        )
      )
    return pushed

  @staticmethod
  def _expire_stmt_nll_freezes(
    s_idx: int,
    active_scope: Any,
    tracked: list[_TrackedNllFreeze],
    dying_items: list[_OuterNllLiveness],
    temporarily_unfrozen_out: list[tuple[Any, FrozenLvalue]] | None,
  ) -> None:
    """Unfreezes borrows whose last use occurred at statement *s_idx*."""
    for rec in tracked:
      fe = rec.freeze_entry
      if rec.last_idx == s_idx and fe in active_scope.frozen_lvalues:
        active_scope.frozen_lvalues.remove(fe)
    for d_rec in dying_items:
      d_entry = d_rec.active_entry
      if (
        d_rec.last_idx == s_idx
        and d_entry.freeze_entry in d_entry.scope.frozen_lvalues
      ):
        d_entry.scope.frozen_lvalues.remove(d_entry.freeze_entry)
        if temporarily_unfrozen_out is not None:
          temporarily_unfrozen_out.append((d_entry.scope, d_entry.freeze_entry))

  def _visit_stmts_with_unwrap_nll(
    self,
    stmts: Sequence[ASTNode],
    initial_freezes: list[tuple[str, FrozenLvalue]] | None = None,
    freeze_scope: Any = None,
    inherited_dying: list[_OuterNllLiveness] | None = None,
    temporarily_unfrozen_out: list[tuple[Any, FrozenLvalue]] | None = None,
  ) -> None:
    """Visits statements with non-lexical lifetime unfreezing for unwraps,
    local borrows, and live closures/coroutines.
    """
    active_scope = freeze_scope or self.symbol_table.current_scope
    pushed_count = 0
    tracked: list[_TrackedNllFreeze] = []
    dying_items: list[_OuterNllLiveness] = inherited_dying or []
    outer_liveness = self._collect_nested_outer_liveness(stmts, dying_items)

    if initial_freezes:
      pushed_count += self._register_nll_freezes(
        initial_freezes, 0, stmts, active_scope, tracked
      )

    outer_recs = (*dying_items, *outer_liveness)
    try:
      for s_idx, stmt in enumerate(stmts):
        # Update per-statement liveness flags before visiting nested branches,
        # restoring outer liveness afterwards so enclosing blocks stay exact.
        for rec in tracked:
          rec.active_entry.live_after_current_stmt = rec.last_idx > s_idx
        saved_outer_live = [
          (o_rec.active_entry, o_rec.active_entry.live_after_current_stmt)
          for o_rec in outer_recs
        ]
        for o_rec in outer_recs:
          o_rec.active_entry.live_after_current_stmt = o_rec.last_idx > s_idx

        prev_pending = self._pending_guard_unwrap_freezes
        prev_nll_stmt = self._current_nll_stmt
        self._pending_guard_unwrap_freezes = []
        self._current_nll_stmt = stmt
        try:
          self.visit(stmt)
          new_guard_freezes = self._pending_guard_unwrap_freezes
        finally:
          self._pending_guard_unwrap_freezes = prev_pending
          self._current_nll_stmt = prev_nll_stmt
          for o_entry, prev_live in saved_outer_live:
            o_entry.live_after_current_stmt = prev_live

        if new_guard_freezes:
          pushed_count += self._register_nll_freezes(
            new_guard_freezes, s_idx + 1, stmts, active_scope, tracked
          )

        pushed_count += self._propagate_stmt_holder_nll(
          stmt, s_idx, stmts, active_scope, tracked, outer_recs
        )
        self._expire_stmt_nll_freezes(
          s_idx, active_scope, tracked, dying_items, temporarily_unfrozen_out
        )
      for s_idx, stmt in enumerate(stmts):
        if isinstance(stmt, GuardStmtNode):
          check_guard_contains_access(self, stmt, stmts[s_idx + 1 :])
      check_block_copy_writeback_antipatterns(self, stmts)
      check_block_test_size_before_index(self, stmts)
    finally:
      if pushed_count > 0:
        del self._active_unwrap_freezes[
          len(self._active_unwrap_freezes) - pushed_count :
        ]

  def visit_GuardStmtNode(self, node: GuardStmtNode) -> Type:
    """Type-checks `guard` statements and promotes unwrapped bindings to outer
    scope.
    """
    outer_scope = self.symbol_table.current_scope
    pre_clause_symbols = dict(outer_scope.symbols)
    guard_freezes: list[tuple[str, FrozenLvalue]] = []
    for clause in node.clauses:
      if clause.binding:
        freeze_label = (
          "active 'guard var' unwrap"
          if clause.binding.is_mutable
          else "active 'guard let' unwrap"
        )
        unwrap_entries = self._bind_header_binding(
          clause.binding,
          node,
          freeze_label,
          "Cannot unwrap non-optional type '{expr_t}' in guard clause.",
        )
        if unwrap_entries:
          guard_freezes.extend(unwrap_entries)
      elif clause.condition:
        cond_t = self.visit(clause.condition)
        if cond_t != PrimitiveType("bool"):
          self.error(f"Guard condition must be of type 'bool', got '{cond_t}'.")

    post_clause_symbols = dict(outer_scope.symbols)

    # Temporarily release freezes and hide newly bound guard vars while checking
    # `else`.
    if guard_freezes:
      for _, freeze_entry in guard_freezes:
        if freeze_entry in outer_scope.frozen_lvalues:
          outer_scope.frozen_lvalues.remove(freeze_entry)

    pre_else_moved = set(self.moved_symbols)
    pre_else_uninit = set(self.uninitialized_symbols)
    pre_else_init_fields = set(self.initialized_fields)
    pre_else_assigned_arenas = set(self._init_assigned_arena_fields)
    pre_else_used_arenas = set(self._init_used_arena_fields)
    outer_scope.symbols = pre_clause_symbols
    pre_else_arena = self._snapshot_arena_state()
    try:
      self.symbol_table.enter_scope()
      try:
        if node.else_block is not None:
          self._visit_branch_with_nll_unfreeze(
            node.else_block, branch_owner=node
          )
      finally:
        self.symbol_table.exit_scope()
    finally:
      outer_scope.symbols = post_clause_symbols

    if node.else_block is not None and self._block_terminates(node.else_block):
      self._restore_moved_symbols(pre_else_moved)
      self.uninitialized_symbols = pre_else_uninit
      self.initialized_fields = pre_else_init_fields
      self._init_assigned_arena_fields = pre_else_assigned_arenas
      self._init_used_arena_fields = pre_else_used_arenas
      self._restore_arena_state(pre_else_arena)
    else:
      self.error(
        "Guard else block must terminate control flow (via return, break, or "
        "continue)."
      )

    if guard_freezes:
      for _, freeze_entry in guard_freezes:
        outer_scope.frozen_lvalues.append(freeze_entry)
      if self._pending_guard_unwrap_freezes is not None:
        self._pending_guard_unwrap_freezes.extend(guard_freezes)

    return PrimitiveType("none")
