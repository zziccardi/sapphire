"""Move-semantics, ownership transfer, and branch arena-state merging.

Extracted from `sapphire/semantics/type_checker.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.common.diagnostics import MoveCopyFix
from sapphire.common.error_codes import ErrorCode
from sapphire.parser.ast import (
  ASTNode,
  BinaryOpNode,
  CallNode,
  IdentifierNode,
  IndexExprNode,
  MemberAccessNode,
  MoveNode,
  ParameterNode,
  TernaryExprNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.symbol_table import (
  CoroutineType,
  EnumType,
  ModuleSymbol,
  StructType,
  TraitType,
  Type,
  VariableSymbol,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


class OwnershipCheckerMixin(_TypeCheckerBase):
  """Tracks move/RVO transfers and branch arena-state snapshots."""

  def _restore_moved_symbols(self, target_moved: set[VariableSymbol]) -> None:
    """Restores `moved_symbols` to *target_moved* and keeps `sym.is_moved`
    synced.
    """
    for sym in self.moved_symbols - target_moved:
      sym.is_moved = False
    for sym in target_moved - self.moved_symbols:
      sym.is_moved = True
    self.moved_symbols = set(target_moved)

  def _snapshot_arena_state(
    self,
  ) -> dict[VariableSymbol, tuple[Any, ...]]:
    """Captures arena deps, own-arena deps, param-ref flag, generation, and
    per-field arena deps for all live variable symbols visible from the current
    scope.
    """
    from sapphire.semantics.symbol_table import Scope

    snap: dict[VariableSymbol, tuple[Any, ...]] = {}
    scope = self.symbol_table.current_scope
    while isinstance(scope, Scope):
      for sym in scope.symbols.values():
        if isinstance(sym, VariableSymbol) and sym not in snap:
          fdeps = (
            {k: list(v) for k, v in sym.field_arena_deps.items()}
            if sym.field_arena_deps is not None
            else None
          )
          snap[sym] = (
            list(ArenaChecker.get_symbol_dep_entries(sym)),
            list(sym.own_arena_entries),
            sym.has_param_arena_ref,
            sym.arena_generation,
            fdeps,
          )
      scope = scope.parent
    return snap

  def _restore_arena_state(
    self,
    snap: dict[VariableSymbol, tuple[Any, ...]],
  ) -> None:
    """Restores arena tracking state for all symbols in *snap*."""
    for sym, (dep_entries, own_entries, has_param, gen, fdeps) in snap.items():
      ArenaChecker._merge_symbol_deps(
        sym, list(dep_entries), replace=True, own_entries=list(own_entries)
      )
      sym.has_param_arena_ref = has_param
      sym.arena_generation = gen
      sym.field_arena_deps = (
        {k: list(v) for k, v in fdeps.items()} if fdeps is not None else None
      )

  def _merge_arena_states(
    self,
    branch_snaps: list[dict[VariableSymbol, tuple[Any, ...]]],
  ) -> None:
    """Merges arena state across non-terminating control-flow branches.

    Computes `merged_gen[a] = max(branch[a].gen)` for every live arena symbol.
    A dependency `(a_name, dep_gen, a_sym)` that was live at the end of a
    branch (`dep_gen == branch[a_sym].gen`) is lifted to `merged_gen[a_sym]` so
    valid rebind patterns (such as frame-arena reset loops) remain valid after
    the join, while any dependency that was already stale keeps its stale
    `dep_gen` so use-after-reset remains rejected.
    """
    from sapphire.semantics.arena_checker import (
      ArenaDepLike,
      _dedup_dep_entries,
    )

    if not branch_snaps:
      return
    if len(branch_snaps) == 1:
      self._restore_arena_state(branch_snaps[0])
      return

    common_syms = set(branch_snaps[0].keys())
    for snap in branch_snaps[1:]:
      common_syms &= set(snap.keys())

    merged_gen: dict[VariableSymbol, int] = {
      sym: max(snap[sym][3] for snap in branch_snaps) for sym in common_syms
    }

    def _lift_entries(
      entries: list[ArenaDepLike],
      snap: dict[VariableSymbol, tuple[Any, ...]],
    ) -> list[ArenaDepLike]:
      out: list[ArenaDepLike] = []
      for a_name, dep_gen, a_sym in entries:
        if isinstance(a_sym, VariableSymbol) and a_sym in merged_gen:
          branch_gen = snap[a_sym][3]
          if dep_gen == branch_gen:
            out.append((a_name, merged_gen[a_sym], a_sym))
          else:
            out.append((a_name, dep_gen, a_sym))
        else:
          out.append((a_name, dep_gen, a_sym))
      return out

    for sym in common_syms:
      merged_deps: list[ArenaDepLike] = []
      merged_own: list[ArenaDepLike] = []
      merged_param = False
      all_have_fdeps = True
      merged_fdeps: dict[str, list[ArenaDepLike]] = {}
      for snap in branch_snaps:
        dep_entries, own_entries, has_param, _gen, fdeps = snap[sym]
        merged_deps.extend(_lift_entries(dep_entries, snap))
        merged_own.extend(_lift_entries(own_entries, snap))
        if has_param:
          merged_param = True
        if fdeps is None:
          all_have_fdeps = False
        elif all_have_fdeps:
          for fname, f_entries in fdeps.items():
            merged_fdeps.setdefault(fname, []).extend(
              _lift_entries(f_entries, snap)
            )
      ArenaChecker._merge_symbol_deps(
        sym,
        _dedup_dep_entries(merged_deps),
        replace=True,
        own_entries=_dedup_dep_entries(merged_own),
      )
      sym.has_param_arena_ref = merged_param
      sym.arena_generation = merged_gen[sym]
      if all_have_fdeps:
        sym.field_arena_deps = {
          k: _dedup_dep_entries(v) for k, v in merged_fdeps.items()
        }
      else:
        sym.field_arena_deps = None

  def _check_loop_arena_back_edge(
    self,
    pre_loop_arena: dict[VariableSymbol, Any],
    loop_outer_scope: Any,
    loop_nodes: list[ASTNode | None],
    diag_node: ASTNode,
  ) -> None:
    """Rejects resetting an outer arena inside a loop when an outer variable
    still holds a stale reference to it and is referenced in the loop.
    """
    for sym in pre_loop_arena:
      if sym.scope_defined is not None and not ArenaChecker.is_descendant_scope(
        loop_outer_scope, sym.scope_defined
      ):
        continue
      for a_name, dep_gen, a_sym_opt in ArenaChecker.get_symbol_dep_entries(
        sym
      ):
        a_sym = ArenaChecker.resolve_dep_symbol(
          self.symbol_table, a_name, a_sym_opt
        )
        if not isinstance(a_sym, VariableSymbol) or a_sym not in pre_loop_arena:
          continue
        pre_gen = pre_loop_arena[a_sym][3]
        if (
          a_sym.arena_generation > pre_gen and dep_gen != a_sym.arena_generation
        ):
          used_in_loop = any(
            n is not None and self._ast_references_ident(n, sym.name)
            for n in loop_nodes
          )
          if used_in_loop:
            self.error(
              f"Cannot reset Arena '{a_name}' inside a loop while outer "
              f"variable '{sym.name}' still references it without re-assigning "
              f"'{sym.name}' before the next iteration.",
              node=diag_node,
            )
            break

  def _check_value_ownership_transfer(
    self,
    expr_node: ASTNode | None,
    expr_type: Type,
    node: ASTNode | None = None,
  ) -> None:
    """Enforces explicit 'move' on move-only lvalues and '.share()'/'move' on
    SharedRef lvalues.
    """
    if expr_node is None:
      return
    diag_node = node or expr_node

    # Type / module constructor references (e.g., `let C = mod.MyStruct;` or
    # `let Local = C;`) are compile-time type aliases, not runtime value copies.
    if self._is_struct_type_receiver(expr_node):
      return
    if isinstance(expr_node, IdentifierNode) and not isinstance(
      expr_node, MoveNode
    ):
      sym = self.symbol_table.lookup(expr_node.name)
      if sym is not None and (
        not isinstance(sym, VariableSymbol) or sym.is_type_alias
      ):
        return
    elif isinstance(expr_node, MemberAccessNode) and isinstance(
      expr_node.receiver, IdentifierNode
    ):
      recv_sym = self.symbol_table.lookup(expr_node.receiver.name)
      if isinstance(recv_sym, ModuleSymbol):
        exp = recv_sym.lookup_export(expr_node.member)
        if isinstance(exp, (StructType, TraitType, EnumType)):
          return

    if (
      self.is_in_del
      and isinstance(expr_node, IdentifierNode)
      and expr_node.name == "self"
    ):
      self.error(
        "Cannot allow 'self' to escape from destructor '__del__'.",
        node=diag_node,
      )
      return

    if isinstance(expr_node, TernaryExprNode):
      pre_moved = set(self.moved_symbols)
      self._check_value_ownership_transfer(
        expr_node.true_expr, expr_type, node=diag_node
      )
      true_moved = set(self.moved_symbols)
      self._restore_moved_symbols(pre_moved)
      self._check_value_ownership_transfer(
        expr_node.false_expr, expr_type, node=diag_node
      )
      false_moved = set(self.moved_symbols)
      self._restore_moved_symbols(true_moved | false_moved)
      return

    if isinstance(expr_node, BinaryOpNode) and expr_node.op == "??":
      self._check_value_ownership_transfer(
        expr_node.left, expr_type, node=diag_node
      )
      self._check_value_ownership_transfer(
        expr_node.right, expr_type, node=diag_node
      )
      return

    self._check_value_ownership_transfer_body(expr_node, expr_type, diag_node)

  def _check_move_only_transfer(
    self, expr_node: ASTNode, expr_type: Type, diag_node: ASTNode
  ) -> None:
    """Validates explicit move/copy rules for move-only types."""
    if isinstance(expr_node, IdentifierNode) and not isinstance(
      expr_node, MoveNode
    ):
      ok_copy, _ = expr_type.is_explicitly_copyable_type(self.symbol_table)
      if ok_copy:
        self.error(
          f"Cannot implicitly copy move-only type '{expr_type}'; use "
          f"explicit 'move {expr_node.name}' to transfer ownership or "
          f"'copy {expr_node.name}' to duplicate.",
          node=diag_node,
          code=ErrorCode.E_OWNERSHIP_TRANSFER,
          data=MoveCopyFix(expr_node.name, allow_move=True, allow_copy=True),
        )
      else:
        self.error(
          f"Cannot copy move-only type '{expr_type}'; use explicit 'move "
          f"{expr_node.name}' to transfer ownership.",
          node=diag_node,
          code=ErrorCode.E_OWNERSHIP_TRANSFER,
          data=MoveCopyFix(expr_node.name, allow_move=True),
        )
      return
    if isinstance(expr_node, (MemberAccessNode, IndexExprNode)):
      ok_copy, _ = expr_type.is_explicitly_copyable_type(self.symbol_table)
      msg = (
        f"Cannot implicitly copy or partially move type '{expr_type}' out "
        "of a field or collection index; use 'copy <expr>' explicitly."
        if ok_copy
        else f"Cannot copy or partially move move-only type '{expr_type}' out "
        "of a field or collection index."
      )
      self.error(msg, node=diag_node, code=ErrorCode.E_OWNERSHIP_TRANSFER)
      return
    from sapphire.semantics.collection_checker import CollectionChecker

    mo_get_type = CollectionChecker.is_move_only_borrowed_get(self, expr_node)
    if mo_get_type is not None:
      self._report_move_only_borrowed_get(mo_get_type, expr_node, diag_node)

  def _check_non_trivial_transfer(
    self, expr_node: ASTNode, expr_type: Type, diag_node: ASTNode
  ) -> None:
    """Validates explicit move/copy rules for non-trivial value types."""
    if isinstance(expr_node, IdentifierNode) and not isinstance(
      expr_node, MoveNode
    ):
      if self._try_implicit_move_local(expr_node, diag_node):
        return
      non_move_reason = self._why_cannot_move_local(expr_node)
      if non_move_reason is not None:
        err_code = (
          ErrorCode.E_FROZEN_LVALUE
          if non_move_reason.startswith("frozen")
          else ErrorCode.E_OWNERSHIP_TRANSFER
        )
        self.error(
          f"Cannot move {non_move_reason} '{expr_node.name}' of non-trivial "
          f"type '{expr_type}' into an owning context; use "
          f"'copy {expr_node.name}' explicitly.",
          node=diag_node,
          code=err_code,
          data=MoveCopyFix(expr_node.name, allow_copy=True),
        )
      else:
        self.error(
          f"Cannot implicitly copy non-trivial type '{expr_type}'; use "
          f"explicit 'move {expr_node.name}' to transfer ownership or "
          f"'copy {expr_node.name}' to duplicate.",
          node=diag_node,
          code=ErrorCode.E_OWNERSHIP_TRANSFER,
          data=MoveCopyFix(expr_node.name, allow_move=True, allow_copy=True),
        )
    elif self._is_borrowed_slot_or_view(expr_node, require_lvalue_root=True):
      origin = (
        "field or collection index"
        if isinstance(expr_node, (MemberAccessNode, IndexExprNode))
        else "borrowed collection view"
      )
      self.error(
        f"Cannot implicitly copy non-trivial type '{expr_type}' from a "
        f"{origin}; use 'copy <expr>' explicitly.",
        node=diag_node,
        code=ErrorCode.E_OWNERSHIP_TRANSFER,
      )

  def _check_value_ownership_transfer_body(
    self, expr_node: ASTNode, expr_type: Type, diag_node: ASTNode
  ) -> None:
    if expr_type.is_move_only_type(self.symbol_table):
      self._check_move_only_transfer(expr_node, expr_type, diag_node)
    elif expr_type.is_shared_ref_lvalue_type():
      if isinstance(expr_node, IdentifierNode) and not isinstance(
        expr_node, MoveNode
      ):
        self.error(
          f"Cannot implicitly copy 'SharedRef' variable '{expr_node.name}'; "
          f"call '{expr_node.name}.share()' or use 'move {expr_node.name}'.",
          node=diag_node,
          code=ErrorCode.E_OWNERSHIP_TRANSFER,
          data=MoveCopyFix(expr_node.name, allow_move=True, allow_share=True),
        )
      elif self._is_borrowed_slot_or_view(expr_node):
        origin = (
          "field or collection index"
          if isinstance(expr_node, (MemberAccessNode, IndexExprNode))
          else "borrowed collection view"
        )
        self.error(
          f"Cannot implicitly copy 'SharedRef' from a {origin}; "
          "call '.share()' explicitly.",
          node=diag_node,
          code=ErrorCode.E_OWNERSHIP_TRANSFER,
        )
    elif not expr_type.is_implicitly_copyable_type(self.symbol_table):
      self._check_non_trivial_transfer(expr_node, expr_type, diag_node)

  def _is_borrowed_slot_or_view(
    self, expr_node: ASTNode, *, require_lvalue_root: bool = False
  ) -> bool:
    """Returns True for field/index lvalues or borrowed collection views."""
    if isinstance(expr_node, (MemberAccessNode, IndexExprNode)):
      return True
    from sapphire.semantics.collection_checker import CollectionChecker

    if not CollectionChecker.is_borrowed_collection_view(self, expr_node):
      return False
    if not require_lvalue_root:
      return True
    # Peel chained views and field/index projections so `m.get(a)?.get(b)`
    # is rejected while temporary receivers like `make_map().get(k)` stay
    # uniquely owned once the temporary container drops.
    cur: ASTNode = expr_node
    while True:
      if CollectionChecker.is_borrowed_collection_view(self, cur):
        assert isinstance(cur, CallNode) and isinstance(
          cur.callee, MemberAccessNode
        )
        cur = cur.callee.receiver
      elif isinstance(cur, MemberAccessNode):
        cur = cur.receiver
      elif isinstance(cur, IndexExprNode):
        cur = cur.array
      else:
        break
    return self.get_lvalue_path(cur) is not None

  def _report_move_only_borrowed_get(
    self, mo_get_type: Type, expr_node: ASTNode, diag_node: ASTNode
  ) -> None:
    """Reports invalid ownership transfer out of borrowed collection views."""
    from sapphire.semantics.collection_checker import CollectionChecker

    if CollectionChecker.is_map_get_or_insert(self, expr_node):
      self.error(
        f"Cannot copy or take ownership of move-only element of type "
        f"'{mo_get_type}' from '.get_or_insert()'; bind to a local "
        "'let'/'var' borrow or use '.remove()' to transfer ownership.",
        node=diag_node,
        code=ErrorCode.E_OWNERSHIP_TRANSFER,
      )
    else:
      method_label = ".get()"
      if (
        isinstance(expr_node, CallNode)
        and isinstance(expr_node.callee, MemberAccessNode)
        and expr_node.callee.member in ("first", "last")
      ):
        method_label = f".{expr_node.callee.member}()"
      self.error(
        f"Cannot copy or take ownership of move-only element of type "
        f"'{mo_get_type}' from '{method_label}'; use 'if let' / 'if var' to "
        "borrow or '.pop()' / '.remove()' to transfer ownership.",
        node=diag_node,
        code=ErrorCode.E_OWNERSHIP_TRANSFER,
      )

  def _why_cannot_move_local(self, expr_node: IdentifierNode) -> str | None:
    """Returns a human-readable reason if *expr_node* cannot be moved."""
    if expr_node.name == "self":
      return "receiver"
    sym = self.symbol_table.lookup(expr_node.name)
    if not isinstance(sym, VariableSymbol):
      return None
    if sym.is_parameter:
      return "borrowed parameter"
    if sym.is_borrowed_local:
      return "borrowed local variable"
    if sym.is_borrowed_unwrap:
      return "borrowed unwrap binding"
    if sym.scope_defined is None or sym.scope_defined.parent is None:
      return "module-level global"
    freeze_reason = self.get_frozen_lvalue_reason(
      expr_node.name, [], for_move=True
    )
    if freeze_reason is not None:
      return f"frozen variable ({freeze_reason})"
    if self.is_in_lambda and not ArenaChecker.is_descendant_scope(
      sym.scope_defined, self.current_function_scope
    ):
      return "captured outer variable"
    if sym.loop_depth != self.loop_depth:
      return "outer-loop variable"
    return None

  def _try_implicit_move_local(
    self, expr_node: IdentifierNode, diag_node: ASTNode
  ) -> bool:
    """Implicitly moves an owned non-RAII local variable at an owning sink."""
    if self.current_function is None or expr_node.name == "self":
      return False
    sym = self.symbol_table.lookup(expr_node.name)
    if not isinstance(sym, VariableSymbol):
      return False
    if sym.is_parameter or sym.is_borrowed_unwrap or sym.is_borrowed_local:
      return False
    if sym.scope_defined is None or sym.scope_defined.parent is None:
      return False
    if (
      self.get_frozen_lvalue_reason(expr_node.name, [], for_move=True)
      is not None
    ):
      return False
    if self.is_in_lambda and not ArenaChecker.is_descendant_scope(
      sym.scope_defined, self.current_function_scope
    ):
      return False
    if sym.loop_depth != self.loop_depth:
      return False
    if sym in self.moved_symbols or sym in self.uninitialized_symbols:
      return False
    sym.is_moved = True
    sym.implicit_move_line = diag_node.start_line
    sym.move_line = diag_node.start_line
    sym.move_node = diag_node
    self.moved_symbols.add(sym)
    self.context.implicit_moves.add(expr_node)
    return True

  def _check_return_ownership_transfer(
    self,
    ret_expr: ASTNode | None,
    ret_type: Type,
    node: ASTNode | None = None,
  ) -> None:
    """Validates ownership transfer on return expressions (allowing local RVO).
    """
    if ret_expr is None:
      return
    diag_node = node or ret_expr
    if isinstance(ret_expr, TernaryExprNode):
      self._check_return_ownership_transfer(
        ret_expr.true_expr, ret_type, node=diag_node
      )
      self._check_return_ownership_transfer(
        ret_expr.false_expr, ret_type, node=diag_node
      )
      return
    if isinstance(ret_expr, BinaryOpNode) and ret_expr.op == "??":
      self._check_return_ownership_transfer(
        ret_expr.left, ret_type, node=diag_node
      )
      self._check_return_ownership_transfer(
        ret_expr.right, ret_type, node=diag_node
      )
      return
    if isinstance(ret_expr, IdentifierNode) and not isinstance(
      ret_expr, MoveNode
    ):
      sym = self.symbol_table.lookup(ret_expr.name)
      is_captured_outer = (
        isinstance(sym, VariableSymbol)
        and sym.scope_defined is not None
        and self.current_function_scope is not None
        and not ArenaChecker.is_descendant_scope(
          sym.scope_defined, self.current_function_scope
        )
      )
      non_owned_label: str | None = None
      if ret_expr.name == "self":
        non_owned_label = "receiver"
      elif is_captured_outer:
        non_owned_label = "captured outer variable"
      elif isinstance(sym, VariableSymbol):
        if sym.is_parameter:
          non_owned_label = "borrowed parameter"
        elif sym.is_borrowed_unwrap:
          non_owned_label = "borrowed unwrap binding"
        elif (
          sym.scope_defined is not None and sym.scope_defined.parent is None
        ):
          non_owned_label = "module-level global"
      if non_owned_label is None:
        return
      if ret_type.is_move_only_type(self.symbol_table):
        self.error(
          f"Cannot return {non_owned_label} '{ret_expr.name}' of move-only "
          f"type '{ret_type}'.",
          node=diag_node, code=ErrorCode.E_OWNERSHIP_TRANSFER,
        )
      elif ret_type.is_shared_ref_lvalue_type():
        self.error(
          f"Cannot implicitly copy 'SharedRef' variable '{ret_expr.name}' on "
          f"return; call '{ret_expr.name}.share()'.",
          node=diag_node, code=ErrorCode.E_OWNERSHIP_TRANSFER,
          data=MoveCopyFix(ret_expr.name, allow_share=True),
        )
      elif not ret_type.is_implicitly_copyable_type(self.symbol_table):
        self.error(
          f"Cannot implicitly copy {non_owned_label} '{ret_expr.name}' of "
          f"type '{ret_type}' on return; use 'copy {ret_expr.name}' "
          "explicitly.",
          node=diag_node, code=ErrorCode.E_OWNERSHIP_TRANSFER,
          data=MoveCopyFix(ret_expr.name, allow_copy=True),
        )
      return
    self._check_value_ownership_transfer(ret_expr, ret_type, node=diag_node)

  def _check_coroutine_var_params(
    self,
    parameters: list[ParameterNode],
    ret_types: list[Type],
    param_types: list[Type] | None = None,
  ) -> None:
    """Rejects mutable 'var' and move-only RAII parameters on coroutines."""
    if not (len(ret_types) == 1 and isinstance(ret_types[0], CoroutineType)):
      return
    for idx, p in enumerate(parameters):
      if p.name == "self":
        continue
      if getattr(p, "is_mutable", False) and not getattr(p, "is_move", False):
        self.error(
          f"Coroutine parameter '{p.name}' cannot be declared 'var' because "
          "mutations inside a suspended coroutine cannot write back to the "
          "caller's stack variable.",
          node=p,
          code="E_INVALID_COROUTINE",
          hint=(
            "Use a 'var func' method on a struct to mutate 'self' across "
            "yields, or yield updated values back to the caller."
          ),
        )
        continue
      if param_types is not None and idx < len(param_types):
        ptype = param_types[idx]
        # Coroutines suspend at entry and capture parameters into a heap frame,
        # so move-only RAII parameters (`Ref<T>`, `Arena`, `__del__()` structs)
        # cannot be safely borrowed or copied across coroutine suspension.
        if ptype.is_move_only_type(self.symbol_table):
          self.error(
            f"Coroutine parameter '{p.name}' of move-only RAII type "
            f"'{ptype}' cannot be captured by a coroutine.",
            node=p,
            code="E_INVALID_COROUTINE",
            hint=(
              f"Parameter '{p.name}' is borrowed for the whole coroutine and "
              "cannot be held across suspension. Extract the needed data "
              "before starting the coroutine, or pass a non-RAII value or "
              "'SharedRef<T>'."
            ),
          )

  def _check_move_params(
    self,
    parameters: list[ParameterNode],
    resolved_types: list[Type],
  ) -> None:
    """Rejects `move` modifier on Tier 1 trivially copyable parameters."""
    from sapphire.semantics.symbol_table import (
      ErrorType,
      GenericTypeParameter,
      StringType,
    )

    for p, ptype in zip(parameters, resolved_types, strict=False):
      if not p.is_move or p.name == "self":
        continue
      if isinstance(ptype, (GenericTypeParameter, ErrorType)):
        continue
      if ptype.is_implicitly_copyable_type(self.symbol_table):
        if isinstance(ptype, StringType):
          self.error(
            f"Parameter '{p.name}' of type 'String' cannot be declared "
            "'move'; Sapphire strings are immutable O(1) handles and copy "
            "trivially without 'move'.",
            node=p,
            code="E_OWNERSHIP_TRANSFER",
          )
        else:
          self.error(
            f"Parameter '{p.name}' of trivially copyable type '{ptype}' "
            "cannot be declared 'move'; Tier 1 values copy bitwise.",
            node=p,
            code="E_OWNERSHIP_TRANSFER",
          )

  def _check_parameter_defaults(
    self,
    parameters: list[ParameterNode],
    resolved_types: list[Type],
  ) -> None:
    """Type-checks parameter default expressions against declared parameter
    types.
    """
    for p, ptype in zip(parameters, resolved_types, strict=False):
      if p.name == "self" or p.default_expr is None:
        continue
      old_expected = self.expected_type
      self.expected_type = ptype
      try:
        expr_type = self.visit(p.default_expr)
      finally:
        self.expected_type = old_expected
      if not expr_type.is_compatible(ptype):
        self.error(
          f"Default expression of type '{expr_type}' is not compatible "
          f"with parameter '{p.name}' of type '{ptype}'.",
          node=p,
        )
      elif p.is_move and isinstance(
        p.default_expr, (IdentifierNode, MemberAccessNode, IndexExprNode)
      ):
        self.error(
          f"Default value for consuming 'move' parameter '{p.name}' must be "
          "a fresh owned expression (such as 'none', a literal, or a "
          "constructor).",
          node=p.default_expr,
          code="E_OWNERSHIP_TRANSFER",
        )
