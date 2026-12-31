"""Non-lexical unwrap freeze/NLL tracking and guard statement visitor.

Extracted from `sapphire/semantics/control_flow_visitor.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import fields as dataclass_fields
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
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.lints import (
  check_block_copy_writeback_antipatterns,
  check_block_test_size_before_index,
  check_guard_contains_access,
)
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  FrozenLvalue,
  MapType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StructType,
  Type,
  VariableSymbol,
  WeakRefType,
)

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

  def _statement_terminates(self, stmt: ASTNode) -> bool:
    if isinstance(stmt, (ReturnNode, BreakNode, ContinueNode)):
      return True
    if self._is_diverging_assert(stmt):
      return True
    if isinstance(stmt, IfNode) and stmt.then_block and stmt.else_block:
      then_term = self._block_terminates(stmt.then_block)
      else_term = (
        self._statement_terminates(stmt.else_block)
        if isinstance(stmt.else_block, ASTNode)
        else self._block_terminates(stmt.else_block)
      )
      return then_term and else_term
    if isinstance(stmt, BlockNode):
      return self._block_terminates(stmt)
    if isinstance(stmt, ExprStmtNode) and isinstance(stmt.expr, MatchExprNode):
      stmt = stmt.expr
    if isinstance(stmt, MatchExprNode) and self.context.is_exhaustive_match(
      stmt
    ):
      return bool(stmt.cases) and all(
        self._statement_terminates(c.body) for c in stmt.cases
      )
    return False

  def _stmt_always_returns(self, stmt: ASTNode) -> bool:
    """Returns True if *stmt* unconditionally exits the enclosing function via
    `return` or a diverging `assert(false, ...)`.
    """
    if isinstance(stmt, ReturnNode) or self._is_diverging_assert(stmt):
      return True
    if isinstance(stmt, IfNode) and stmt.then_block and stmt.else_block:
      then_ret = self._block_always_returns(stmt.then_block)
      else_ret = (
        self._stmt_always_returns(stmt.else_block)
        if isinstance(stmt.else_block, ASTNode)
        else self._block_always_returns(stmt.else_block)
      )
      return then_ret and else_ret
    if isinstance(stmt, BlockNode):
      return self._block_always_returns(stmt)
    if isinstance(stmt, ExprStmtNode) and isinstance(stmt.expr, MatchExprNode):
      stmt = stmt.expr
    if isinstance(stmt, MatchExprNode) and self.context.is_exhaustive_match(
      stmt
    ):
      return bool(stmt.cases) and all(
        self._stmt_always_returns(c.body) for c in stmt.cases
      )
    return False

  def _block_always_returns(self, block: BlockNode) -> bool:
    return any(self._stmt_always_returns(stmt) for stmt in block.statements)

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
    self, root: Any, excluded: ASTNode, names: set[str]
  ) -> bool:
    """Returns True if *root* references any name in *names* outside the
    *excluded* subtree (by object identity).
    """
    if root is None or root is excluded:
      return False
    if isinstance(root, list):
      return any(
        self._ast_references_any_outside(item, excluded, names) for item in root
      )
    if isinstance(root, (IdentifierNode, MoveNode)):
      return root.name in names
    if isinstance(root, ASTNode):
      for f in dataclass_fields(root):
        val = getattr(root, f.name)
        if isinstance(val, (ASTNode, list)) and (
          self._ast_references_any_outside(val, excluded, names)
        ):
          return True
    return False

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

  def _ast_captures_ident_in_lambda(self, ast_node: Any, name: str) -> bool:
    """Returns True if any LambdaNode within *ast_node* captures *name*."""
    if ast_node is None:
      return False
    if isinstance(ast_node, list):
      return any(
        self._ast_captures_ident_in_lambda(item, name) for item in ast_node
      )
    if isinstance(ast_node, LambdaNode):
      param_names = {p.name for p in ast_node.parameters}
      return bool(
        name not in param_names
        and self._ast_references_ident(ast_node.body, name)
      )
    if isinstance(ast_node, ASTNode):
      for f in dataclass_fields(ast_node):
        val = getattr(ast_node, f.name)
        if isinstance(
          val, (ASTNode, list)
        ) and self._ast_captures_ident_in_lambda(val, name):
          return True
    return False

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

  def _register_unwrap_binding_freeze(
    self,
    binding: HeaderBindingNode,
    freeze_label: str,
    names_and_types: list[tuple[str, Type]] | None = None,
  ) -> list[tuple[str, FrozenLvalue]]:
    """Validates and registers optional-unwrap freezes on source lvalues.

    - For mutable unwraps (`if var` / `guard var`), enforces mutable lvalue,
      `SharedRef`, constant-field/`__proto__`, and aliasing checks, then
      registers a mutable freeze (`is_mutable=True`).
    - For immutable unwraps (`if let` / `guard let`) of non-copyable types
      borrowing an lvalue or container view (SEM-4), registers a read freeze
      (`is_mutable=False`) so mutating/dropping the source while the unwrapped
      reference is live is rejected.
    """
    if not binding.is_unwrap:
      return []

    if not binding.is_mutable:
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
      result: list[tuple[str, FrozenLvalue]] = []
      for name in non_copy_names:
        holder_sym = self.symbol_table.lookup(name)
        freeze_entry = FrozenLvalue(
          root=canon_root,
          path=canon_path,
          reason=freeze_label,
          kind=kind,
          holder_name=name,
          bind_line=binding.start_line,
          bind_node=binding,
          is_mutable=False,
          holder_symbol=(
            holder_sym if isinstance(holder_sym, VariableSymbol) else None
          ),
        )
        self.symbol_table.current_scope.frozen_lvalues.append(freeze_entry)
        result.append((name, freeze_entry))
      return result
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
      immut = BorrowChecker.find_immutable_target_in_chain(
        self, target_lvalue_node
      )
      if immut is not None:
        field_name, owner_label = immut
        detail = (
          "read-only '__proto__'"
          if field_name == "__proto__"
          else f"constant field '{field_name}' of '{owner_label}'"
        )
        self.error(
          f"Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
          f"through {detail}.",
          node=binding.expr,
        )
        return []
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
    immut = BorrowChecker.find_immutable_target_in_chain(
      self, target_lvalue_node
    )
    if immut is not None:
      field_name, owner_label = immut
      if field_name == "__proto__":
        self.error(
          "Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
          "through read-only '__proto__'.",
          node=binding.expr,
        )
      else:
        self.error(
          f"Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
          f"through constant field '{field_name}' of '{owner_label}'.",
          node=binding.expr,
        )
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
    holder_sym = self.symbol_table.lookup(binding.let_name)
    freeze_entry = FrozenLvalue(
      root=canon_root,
      path=canon_path,
      reason=freeze_label,
      kind=kind,
      holder_name=binding.let_name,
      bind_line=binding.start_line,
      bind_node=binding,
      is_mutable=True,
      holder_symbol=(
        holder_sym if isinstance(holder_sym, VariableSymbol) else None
      ),
    )
    self.symbol_table.current_scope.frozen_lvalues.append(freeze_entry)
    return [(binding.let_name, freeze_entry)]

  def _type_contains_coroutine(
    self, type_obj: Type | None, _seen: set[int] | None = None
  ) -> bool:
    """Returns True if *type_obj* is or transitively contains a CoroutineType.
    """
    if type_obj is None:
      return False
    if isinstance(type_obj, CoroutineType):
      return True
    if isinstance(type_obj, OptionalType):
      return self._type_contains_coroutine(type_obj.base_type, _seen)
    if isinstance(type_obj, ArrayType):
      return self._type_contains_coroutine(type_obj.element_type, _seen)
    if isinstance(type_obj, MapType):
      return self._type_contains_coroutine(
        type_obj.key_type, _seen
      ) or self._type_contains_coroutine(type_obj.value_type, _seen)
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return self._type_contains_coroutine(type_obj.inner_type, _seen)
    if isinstance(type_obj, StructType):
      seen = set() if _seen is None else _seen
      if id(type_obj) in seen:
        return False
      seen.add(id(type_obj))
      try:
        if any(
          self._type_contains_coroutine(f.field_type, seen)
          for f in type_obj.fields.values()
        ):
          return True
        return any(
          self._type_contains_coroutine(p, seen) for p in type_obj.parent_types
        )
      finally:
        seen.remove(id(type_obj))
    return False

  def _collect_stmt_holder_symbols(self, stmt: ASTNode) -> list[VariableSymbol]:
    """Returns variable symbols defined or mutated by *stmt* (including outer
    holders updated inside nested control-flow blocks) that may carry stack
    borrows (closures or coroutines).

    Inner-scope variable shadowing is forbidden by `shadowing_checker.py`, so
    nested declarations cannot alias outer symbols in `self.symbol_table`.
    """
    holders: list[VariableSymbol] = []
    seen_ids: set[int] = set()

    def _add_by_name(name: str) -> None:
      sym = BorrowChecker.lookup_lvalue_root_symbol(self.symbol_table, name)
      if isinstance(sym, VariableSymbol) and id(sym) not in seen_ids:
        seen_ids.add(id(sym))
        holders.append(sym)

    def _add_lvalue(expr: ASTNode | None) -> None:
      if expr is None:
        return
      path = BorrowChecker.get_lvalue_path(self.symbol_table, expr)
      if path is not None:
        _add_by_name(path[0])

    def _walk(cur: ASTNode | None, is_top: bool) -> None:
      if cur is None:
        return
      if isinstance(cur, VarDeclNode):
        if is_top:
          for name in cur.names:
            _add_by_name(name)
        return
      if isinstance(cur, GuardStmtNode):
        _walk(cur.else_block, False)
        if is_top:
          for clause in cur.clauses:
            if clause.binding is not None:
              for name in clause.binding.let_names or [clause.binding.let_name]:
                _add_by_name(name)
        return
      if isinstance(cur, AssignmentNode):
        for target in cur.targets:
          _add_lvalue(target)
        return
      if isinstance(cur, ExprStmtNode) and isinstance(cur.expr, CallNode):
        call = cur.expr
        if isinstance(call.callee, MemberAccessNode):
          _add_lvalue(call.callee.receiver)
        for arg in call.arguments:
          _add_lvalue(arg.expr)
        return
      if isinstance(cur, BlockNode):
        for inner in cur.statements:
          _walk(inner, False)
        return
      if isinstance(cur, IfNode):
        _walk(cur.then_block, False)
        _walk(cur.else_block, False)
        return
      if isinstance(cur, WhileNode):
        _walk(cur.block, False)
        return
      if isinstance(cur, ForNode):
        _walk(cur.block, False)
        return
      if isinstance(cur, MatchExprNode):
        for case in cur.cases:
          if isinstance(case.body, BlockNode):
            _walk(case.body, False)

    _walk(stmt, True)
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
    is_coro = self._type_contains_coroutine(holder_sym.symbol_type)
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
    dying_entry_ids = {id(d_rec.active_entry) for d_rec in dying_items}
    # For any outer freeze already marked not live after the enclosing
    # statement, recompute its liveness across this nested block so an earlier
    # branch inside a plain `{ ... }` block cannot unfreeze it before a later
    # statement in the same block uses it.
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
          aliases_copy = set(outer_entry.alias_names)
          outer_liveness.append(
            _OuterNllLiveness(outer_entry, last_in_blk, aliases_copy)
          )

    def register_freezes(
      freezes: list[tuple[str, FrozenLvalue]], start_idx: int
    ) -> None:
      nonlocal pushed_count
      for var_name, freeze_entry in freezes:
        last_idx = self._find_last_use_for_names(stmts, {var_name}, start_idx)
        if last_idx == -1:
          if freeze_entry in active_scope.frozen_lvalues:
            active_scope.frozen_lvalues.remove(freeze_entry)
        else:
          if 0 <= last_idx < len(stmts):
            freeze_entry.last_use_line = stmts[last_idx].start_line
            freeze_entry.last_use_node = stmts[last_idx]
          alias_names: set[str] = {var_name}
          active_entry = _ActiveNllFreeze(
            active_scope, alias_names, freeze_entry, self.loop_depth
          )
          self._active_unwrap_freezes.append(active_entry)
          pushed_count += 1
          tracked.append(
            _TrackedNllFreeze(
              var_name, freeze_entry, last_idx, alias_names, active_entry
            )
          )

    if initial_freezes:
      register_freezes(initial_freezes, 0)

    outer_recs = (*dying_items, *outer_liveness)
    try:
      for s_idx, stmt in enumerate(stmts):
        for rec in tracked:
          rec.active_entry.live_after_current_stmt = rec.last_idx > s_idx
        saved_outer_live: list[tuple[_ActiveNllFreeze, bool]] = []
        for o_rec in outer_recs:
          o_entry = o_rec.active_entry
          saved_outer_live.append((o_entry, o_entry.live_after_current_stmt))
          o_entry.live_after_current_stmt = o_rec.last_idx > s_idx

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
          register_freezes(new_guard_freezes, s_idx + 1)

        pushed_count += self._propagate_stmt_holder_nll(
          stmt, s_idx, stmts, active_scope, tracked, outer_recs
        )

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
              temporarily_unfrozen_out.append(
                (d_entry.scope, d_entry.freeze_entry)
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
