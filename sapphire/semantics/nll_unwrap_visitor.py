"""Non-lexical unwrap freeze/NLL tracking and guard statement visitor.

Extracted from `sapphire/semantics/control_flow_visitor.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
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
  ReturnNode,
  VarDeclNode,
  WhileNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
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

  def _visit_block_with_terminating_unfreeze(self, block: BlockNode) -> None:
    """Temporarily unfreezes active unwrap/borrow bindings on branches that exit
    the unwrap scope.

    Under control-flow-aware non-lexical lifetime analysis, a terminating branch
    that leaves the enclosing `if var` / `guard var` / `if let` / `guard let`
    scope without referencing the unwrapped binding (or any live alias/coroutine
    borrowing it) cannot fall through to later uses of that binding.
    Inner-loop `break` / `continue` only exit the loop, not an outer unwrap, so
    unfreezing inside an inner loop requires an unconditional `return`.
    """
    active = self._active_unwrap_freezes
    temporarily_unfrozen = []
    if (
      active and isinstance(block, BlockNode) and self._block_terminates(block)
    ):
      always_returns = self._block_always_returns(block)
      for entry in active:
        unwrap_scope, alias_names, freeze_entry, freeze_loop_depth = entry
        exits_unwrap_scope = always_returns or (
          self.loop_depth == freeze_loop_depth
        )
        names_to_check = (
          alias_names if isinstance(alias_names, set) else {alias_names}
        )
        if (
          exits_unwrap_scope
          and freeze_entry in unwrap_scope.frozen_lvalues
          and not any(
            self._ast_references_ident(block, name) for name in names_to_check
          )
        ):
          unwrap_scope.frozen_lvalues.remove(freeze_entry)
          temporarily_unfrozen.append((unwrap_scope, freeze_entry))
    try:
      self.visit(block)
    finally:
      for unwrap_scope, freeze_entry in temporarily_unfrozen:
        if freeze_entry not in unwrap_scope.frozen_lvalues:
          unwrap_scope.frozen_lvalues.append(freeze_entry)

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
    recv_res = ArenaChecker.get_lvalue_path(self.symbol_table, recv)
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
    return ArenaChecker.get_lvalue_path(self.symbol_table, recv)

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
      b_res = ArenaChecker.get_lvalue_path(self.symbol_table, binding.expr)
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

    b_res = ArenaChecker.get_lvalue_path(self.symbol_table, binding.expr)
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
    """
    holders: list[VariableSymbol] = []
    seen_ids: set[int] = set()

    def _add_by_name(name: str, shadowed: frozenset[str]) -> None:
      if name in shadowed:
        return
      sym = BorrowChecker.lookup_lvalue_root_symbol(self.symbol_table, name)
      if isinstance(sym, VariableSymbol) and id(sym) not in seen_ids:
        seen_ids.add(id(sym))
        holders.append(sym)

    def _add_lvalue(expr: ASTNode | None, shadowed: frozenset[str]) -> None:
      if expr is None:
        return
      path = ArenaChecker.get_lvalue_path(self.symbol_table, expr)
      if path is not None:
        _add_by_name(path[0], shadowed)

    def _walk(
      cur: ASTNode | None, shadowed: frozenset[str], is_top: bool
    ) -> frozenset[str]:
      if cur is None:
        return shadowed
      if isinstance(cur, VarDeclNode):
        if is_top:
          for name in cur.names:
            _add_by_name(name, shadowed)
        else:
          return shadowed | frozenset(cur.names)
        return shadowed
      if isinstance(cur, GuardStmtNode):
        _walk(cur.else_block, shadowed, False)
        bound: list[str] = []
        for clause in cur.clauses:
          if clause.binding is not None:
            b_names = clause.binding.let_names or [clause.binding.let_name]
            bound.extend(b_names)
        if is_top:
          for name in bound:
            _add_by_name(name, shadowed)
        else:
          return shadowed | frozenset(bound)
        return shadowed
      if isinstance(cur, AssignmentNode):
        for target in cur.targets:
          _add_lvalue(target, shadowed)
        return shadowed
      if isinstance(cur, ExprStmtNode) and isinstance(cur.expr, CallNode):
        call = cur.expr
        if isinstance(call.callee, MemberAccessNode):
          _add_lvalue(call.callee.receiver, shadowed)
        for arg in call.arguments:
          _add_lvalue(arg.expr, shadowed)
        return shadowed
      if isinstance(cur, BlockNode):
        blk_shadow = shadowed
        for inner in cur.statements:
          blk_shadow = _walk(inner, blk_shadow, False)
        return shadowed
      if isinstance(cur, IfNode):
        then_shadow = shadowed
        for b in cur.bindings:
          then_shadow |= frozenset(b.let_names or [b.let_name])
        _walk(cur.then_block, then_shadow, False)
        _walk(cur.else_block, shadowed, False)
        return shadowed
      if isinstance(cur, WhileNode):
        _walk(cur.block, shadowed, False)
        return shadowed
      if isinstance(cur, ForNode):
        loop_shadow = shadowed
        if cur.key_var:
          loop_shadow |= frozenset([cur.key_var])
        if cur.val_var:
          loop_shadow |= frozenset([cur.val_var])
        _walk(cur.block, loop_shadow, False)
        return shadowed
      if isinstance(cur, MatchExprNode):
        for case in cur.cases:
          if isinstance(case.body, BlockNode):
            _walk(case.body, shadowed, False)
        return shadowed
      return shadowed

    _walk(stmt, frozenset(), True)
    return holders

  def _visit_stmts_with_unwrap_nll(
    self,
    stmts: Sequence[ASTNode],
    initial_freezes: list[tuple[str, FrozenLvalue]] | None = None,
    freeze_scope: Any = None,
  ) -> None:
    """Visits statements with non-lexical lifetime unfreezing for unwraps,
    local borrows, and live closures/coroutines.
    """
    active_scope = freeze_scope or self.symbol_table.current_scope
    pushed_count = 0
    # Each tracked item is [var_name, freeze_entry, last_idx, alias_names].
    tracked: list[list[Any]] = []

    def find_last_use(name: str, start_idx: int) -> tuple[int, bool]:
      last_idx = -1
      for idx in range(start_idx, len(stmts)):
        if self._ast_captures_ident_in_lambda(stmts[idx], name):
          return (len(stmts), True)
        if self._ast_references_ident(stmts[idx], name):
          last_idx = idx
      return (last_idx, False)

    def register_freezes(
      freezes: list[tuple[str, FrozenLvalue]], start_idx: int
    ) -> None:
      nonlocal pushed_count
      for var_name, freeze_entry in freezes:
        last_idx, _captured = find_last_use(var_name, start_idx)
        if last_idx == -1:
          if freeze_entry in active_scope.frozen_lvalues:
            active_scope.frozen_lvalues.remove(freeze_entry)
        else:
          if 0 <= last_idx < len(stmts):
            freeze_entry.last_use_line = stmts[last_idx].start_line
            freeze_entry.last_use_node = stmts[last_idx]
          alias_names: set[str] = {var_name}
          self._active_unwrap_freezes.append(
            (active_scope, alias_names, freeze_entry, self.loop_depth)
          )
          pushed_count += 1
          tracked.append([var_name, freeze_entry, last_idx, alias_names])

    if initial_freezes:
      register_freezes(initial_freezes, 0)

    try:
      for s_idx, stmt in enumerate(stmts):
        prev_pending = self._pending_guard_unwrap_freezes
        self._pending_guard_unwrap_freezes = []
        try:
          self.visit(stmt)
          new_guard_freezes = self._pending_guard_unwrap_freezes
        finally:
          self._pending_guard_unwrap_freezes = prev_pending

        if new_guard_freezes:
          register_freezes(new_guard_freezes, s_idx + 1)

        # Propagate borrows from newly created/updated closures & coroutines:
        # 1. Keep any active unwrap/borrow freeze alive while a live coroutine
        #    or closure borrows that unwrapped binding (SEM-12).
        # 2. Prevent moving variables captured by live closures/coroutines and
        #    mutating variables borrowed by live coroutines (SEM-12).
        for holder_sym in self._collect_stmt_holder_symbols(stmt):
          borrowed_names = set(holder_sym.stack_borrow_symbols)
          closure_caps = set(holder_sym.closure_read_captures) | set(
            holder_sym.closure_mutated_captures
          )
          all_caps = (borrowed_names | closure_caps) - {holder_sym.name}
          if not all_caps:
            continue

          holder_last_idx, _ = find_last_use(holder_sym.name, s_idx + 1)
          body_scope = self.symbol_table.current_scope
          if (
            holder_sym.scope_defined is not None
            and holder_sym.scope_defined is not body_scope
            and holder_sym.scope_defined is not active_scope
          ):
            holder_last_idx = len(stmts)

          for rec in tracked:
            alias_names = rec[3]
            if all_caps & alias_names:
              alias_names.add(holder_sym.name)
              if holder_last_idx > rec[2]:
                rec[2] = holder_last_idx
                if 0 <= holder_last_idx < len(stmts):
                  rec[1].last_use_line = stmts[holder_last_idx].start_line
                  rec[1].last_use_node = stmts[holder_last_idx]
                else:
                  rec[1].last_use_line = None
                  rec[1].last_use_node = None

          if holder_last_idx > s_idx:
            is_coro = self._type_contains_coroutine(holder_sym.symbol_type)
            for b_name in sorted(all_caps):
              b_sym = self.symbol_table.lookup(b_name)
              if not isinstance(b_sym, VariableSymbol):
                continue
              if (
                b_sym.scope_defined is None
                or b_sym.scope_defined.parent is None
              ):
                continue
              b_is_copyable = b_sym.symbol_type.is_implicitly_copyable_type(
                self.symbol_table
              )
              if (
                b_is_copyable
                and not b_sym.is_mutable
                and b_name not in borrowed_names
              ):
                continue
              canon_root, canon_path = self.canonicalize_lvalue_path(b_name, [])
              if is_coro and b_name in borrowed_names:
                kind = "coroutine_borrow"
                reason = f"live coroutine '{holder_sym.name}'"
              else:
                kind = "stack_borrow_move_only"
                reason = f"live closure '{holder_sym.name}'"
              existing = None
              for rec in tracked:
                fe = rec[1]
                if (
                  fe.holder_symbol is holder_sym
                  and fe.root == canon_root
                  and fe.path == canon_path
                  and fe.kind == kind
                ):
                  existing = rec
                  break
              if existing is not None:
                if holder_last_idx > existing[2]:
                  existing[2] = holder_last_idx
                  if 0 <= holder_last_idx < len(stmts):
                    existing[1].last_use_line = stmts[
                      holder_last_idx
                    ].start_line
                    existing[1].last_use_node = stmts[holder_last_idx]
                  else:
                    existing[1].last_use_line = None
                    existing[1].last_use_node = None
              else:
                freeze_entry = FrozenLvalue(
                  root=canon_root,
                  path=canon_path,
                  reason=reason,
                  kind=kind,
                  holder_name=holder_sym.name,
                  bind_line=stmt.start_line,
                  bind_node=stmt,
                  last_use_line=(
                    stmts[holder_last_idx].start_line
                    if 0 <= holder_last_idx < len(stmts)
                    else None
                  ),
                  last_use_node=(
                    stmts[holder_last_idx]
                    if 0 <= holder_last_idx < len(stmts)
                    else None
                  ),
                  is_mutable=False,
                  holder_symbol=holder_sym,
                )
                active_scope.frozen_lvalues.append(freeze_entry)
                alias_set: set[str] = {holder_sym.name}
                self._active_unwrap_freezes.append(
                  (active_scope, alias_set, freeze_entry, self.loop_depth)
                )
                pushed_count += 1
                tracked.append(
                  [holder_sym.name, freeze_entry, holder_last_idx, alias_set]
                )

        for rec in tracked:
          freeze_entry = rec[1]
          last_idx = rec[2]
          if last_idx == s_idx and freeze_entry in active_scope.frozen_lvalues:
            active_scope.frozen_lvalues.remove(freeze_entry)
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
        self.visit(node.else_block)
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
