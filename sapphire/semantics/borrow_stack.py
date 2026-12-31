"""Stack-borrow, heap-box, and container-mutation escape validation.

Extracted from `sapphire/semantics/borrow_checker.py`.
"""

from __future__ import annotations

from collections.abc import Callable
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
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LambdaNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  StructInitializerNode,
  TernaryExprNode,
  TraitMemberNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)
from sapphire.semantics.arena_checker import (
  ArenaChecker,
  ArenaDepEntry,
  ArenaDepLike,
  _dedup_dep_entries,
)
from sapphire.semantics.semantic_context import TypeCheckerProtocol
from sapphire.semantics.symbol_table import (
  ArenaType,
  ArrayType,
  CoroutineType,
  EnumType,
  FunctionSymbol,
  FunctionType,
  GenericTypeParameter,
  InferredType,
  MapType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RangeType,
  RefType,
  SharedRefType,
  StringType,
  StructType,
  SymbolTable,
  TraitType,
  Type,
  VariableSymbol,
  WeakRefType,
)


class BorrowStackMixin:
  """Validates stack borrows, heap-box escapes, and container mutations."""

  @staticmethod
  def type_can_hold_stack_borrow(
    type_obj: Type | None,
    seen: set[str] | None = None,
    symbol_table: SymbolTable | None = None,
    checker: TypeCheckerProtocol | None = None,
  ) -> bool:
    """Returns True if *type_obj* can directly or transitively store a
    closure or coroutine carrying a stack borrow.
    """
    if type_obj is None or isinstance(
      type_obj, (InferredType, GenericTypeParameter)
    ):
      return True
    if isinstance(type_obj, TraitType):
      return not type_obj.is_extern_handle
    if isinstance(type_obj, (FunctionType, CoroutineType)):
      return True
    if isinstance(
      type_obj,
      (PrimitiveType, StringType, NoneType, EnumType, RangeType, ArenaType),
    ):
      return False
    if isinstance(type_obj, OptionalType):
      return BorrowStackMixin.type_can_hold_stack_borrow(
        type_obj.base_type, seen, symbol_table=symbol_table, checker=checker
      )
    if isinstance(type_obj, ArrayType):
      return BorrowStackMixin.type_can_hold_stack_borrow(
        type_obj.element_type, seen, symbol_table=symbol_table, checker=checker
      )
    if isinstance(type_obj, MapType):
      return BorrowStackMixin.type_can_hold_stack_borrow(
        type_obj.key_type, seen, symbol_table=symbol_table, checker=checker
      ) or BorrowStackMixin.type_can_hold_stack_borrow(
        type_obj.value_type, seen, symbol_table=symbol_table, checker=checker
      )
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return BorrowStackMixin.type_can_hold_stack_borrow(
        type_obj.inner_type, seen, symbol_table=symbol_table, checker=checker
      )
    if isinstance(type_obj, StructType):
      seen_set = set() if seen is None else seen
      key = f"sborrow:{type_obj.defining_module or ''}:{type_obj.name}"
      if key in seen_set:
        return False
      seen_set.add(key)
      try:
        if any(
          BorrowStackMixin.type_can_hold_stack_borrow(
            f.field_type, seen_set, symbol_table=symbol_table, checker=checker
          )
          for f in type_obj.fields.values()
        ):
          return True
        for p_type in type_obj.parent_types:
          if BorrowStackMixin.type_can_hold_stack_borrow(
            p_type, seen_set, symbol_table=symbol_table, checker=checker
          ):
            return True
        if symbol_table is not None and not type_obj.parent_types:
          for p_name in type_obj.parent_names:
            p_type = symbol_table.lookup_type(p_name)
            if isinstance(
              p_type, StructType
            ) and BorrowStackMixin.type_can_hold_stack_borrow(
              p_type, seen_set, symbol_table=symbol_table, checker=checker
            ):
              return True
        return False
      finally:
        seen_set.remove(key)
    return False

  @staticmethod
  def _type_can_hold_closure(type_obj: Type | None) -> bool:
    """Backward-compatible alias for `type_can_hold_stack_borrow`."""
    return BorrowStackMixin.type_can_hold_stack_borrow(type_obj)

  @staticmethod
  def record_match_yield_borrows(
    checker: TypeCheckerProtocol, yield_node: YieldNode
  ) -> None:
    """Records stack-borrow symbols for a `match` arm `YieldNode` while still
    in its active scope so downstream checks retain arm-local borrows (SEM-9).
    """
    borrows: set[str] = set()
    for yexpr in yield_node.expressions or []:
      borrows.update(
        BorrowStackMixin.collect_stack_borrow_symbols(
          checker.symbol_table, yexpr, checker
        )
      )
    if borrows:
      checker.context.stack_borrow_symbols[yield_node] = borrows

  @staticmethod
  def collect_stack_borrow_symbols(
    symbol_table: SymbolTable,
    node: Any,
    checker: TypeCheckerProtocol | None = None,
    *,
    _local_borrows: dict[str, set[str]] | None = None,
  ) -> set[str]:
    """Collects variable names of local stack borrows attached to *node*."""
    if node is None:
      return set()
    # Consult side-table borrows first (e.g. recorded on `yield` or coroutine
    # calls) and transitively expand any arm-local shadow bindings.
    if checker is not None and isinstance(node, ASTNode):
      borrows = checker.context.stack_borrow_symbols.get(node)
      if borrows:
        if _local_borrows:
          expanded: set[str] = set()
          for name in borrows:
            if name in _local_borrows:
              expanded.update(_local_borrows[name])
            else:
              expanded.add(name)
          return expanded
        return set(borrows)
    if isinstance(node, (IdentifierNode, MoveNode)):
      if _local_borrows is not None and node.name in _local_borrows:
        return set(_local_borrows[node.name])
      sym = symbol_table.lookup(node.name)
      if isinstance(sym, VariableSymbol) and sym.stack_borrow_symbols:
        return set(sym.stack_borrow_symbols)
      return set()
    if isinstance(node, MemberAccessNode):
      return BorrowStackMixin.collect_stack_borrow_symbols(
        symbol_table, node.receiver, checker, _local_borrows=_local_borrows
      )
    if isinstance(node, IndexExprNode):
      return BorrowStackMixin.collect_stack_borrow_symbols(
        symbol_table, node.array, checker, _local_borrows=_local_borrows
      )
    if isinstance(node, (UnaryOpNode, CastExprNode, CopyNode, CloneNode)):
      return BorrowStackMixin.collect_stack_borrow_symbols(
        symbol_table, node.expr, checker, _local_borrows=_local_borrows
      )
    # Without lifetime annotations, any call returning a type capable of holding
    # a closure/coroutine conservatively inherits borrows from all arguments.
    if isinstance(node, CallNode):
      ret_t = checker.node_types.get(node) if checker is not None else None
      if BorrowStackMixin.type_can_hold_stack_borrow(
        ret_t, symbol_table=symbol_table, checker=checker
      ):
        out: set[str] = set()
        for arg in node.arguments:
          out.update(
            BorrowStackMixin.collect_stack_borrow_symbols(
              symbol_table, arg.expr, checker, _local_borrows=_local_borrows
            )
          )
        if isinstance(node.callee, MemberAccessNode):
          out.update(
            BorrowStackMixin.collect_stack_borrow_symbols(
              symbol_table,
              node.callee.receiver,
              checker,
              _local_borrows=_local_borrows,
            )
          )
        else:
          out.update(
            BorrowStackMixin.collect_stack_borrow_symbols(
              symbol_table, node.callee, checker, _local_borrows=_local_borrows
            )
          )
        return out
      return set()
    if isinstance(node, BinaryOpNode):
      out = set()
      out.update(
        BorrowStackMixin.collect_stack_borrow_symbols(
          symbol_table, node.left, checker, _local_borrows=_local_borrows
        )
      )
      out.update(
        BorrowStackMixin.collect_stack_borrow_symbols(
          symbol_table, node.right, checker, _local_borrows=_local_borrows
        )
      )
      return out
    if isinstance(node, TernaryExprNode):
      out = set()
      out.update(
        BorrowStackMixin.collect_stack_borrow_symbols(
          symbol_table, node.true_expr, checker, _local_borrows=_local_borrows
        )
      )
      out.update(
        BorrowStackMixin.collect_stack_borrow_symbols(
          symbol_table, node.false_expr, checker, _local_borrows=_local_borrows
        )
      )
      return out
    if isinstance(node, StructInitializerNode):
      out = set()
      for f in node.fields:
        out.update(
          BorrowStackMixin.collect_stack_borrow_symbols(
            symbol_table, f.expr, checker, _local_borrows=_local_borrows
          )
        )
      return out
    if isinstance(node, ArrayLiteralNode):
      out = set()
      for elem in node.elements:
        out.update(
          BorrowStackMixin.collect_stack_borrow_symbols(
            symbol_table, elem, checker, _local_borrows=_local_borrows
          )
        )
      return out
    if isinstance(node, MapLiteralNode):
      out = set()
      for entry in node.entries:
        out.update(
          BorrowStackMixin.collect_stack_borrow_symbols(
            symbol_table, entry.key, checker, _local_borrows=_local_borrows
          )
        )
        out.update(
          BorrowStackMixin.collect_stack_borrow_symbols(
            symbol_table, entry.value, checker, _local_borrows=_local_borrows
          )
        )
      return out
    if isinstance(node, MatchExprNode):
      out = set()
      base_locals: dict[str, set[str]] = (
        {k: set(v) for k, v in _local_borrows.items()} if _local_borrows else {}
      )

      def walk_match_stmt(stmt: Any, loc: dict[str, set[str]]) -> None:
        if stmt is None:
          return
        if isinstance(stmt, BlockNode):
          blk_loc = {k: set(v) for k, v in loc.items()}
          for s in stmt.statements:
            walk_match_stmt(s, blk_loc)
          return
        if isinstance(stmt, VarDeclNode):
          for i, name in enumerate(stmt.names):
            init_e = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            loc[name] = (
              BorrowStackMixin.collect_stack_borrow_symbols(
                symbol_table, init_e, checker, _local_borrows=loc
              )
              if init_e is not None
              else set()
            )
          return
        if isinstance(stmt, AssignmentNode):
          for i, target in enumerate(stmt.targets):
            rhs = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            if rhs is None:
              continue
            rhs_b = BorrowStackMixin.collect_stack_borrow_symbols(
              symbol_table, rhs, checker, _local_borrows=loc
            )
            if isinstance(target, IdentifierNode):
              if target.name in loc:
                loc[target.name] = rhs_b
            else:
              t_root = ArenaChecker.get_root_identifier(target)
              if t_root is not None and t_root.name in loc:
                loc[t_root.name].update(rhs_b)
          return
        if isinstance(stmt, ExprStmtNode):
          if isinstance(stmt.expr, CallNode) and isinstance(
            stmt.expr.callee, MemberAccessNode
          ):
            r_root = ArenaChecker.get_root_identifier(stmt.expr.callee.receiver)
            if r_root is not None and r_root.name in loc:
              for arg in stmt.expr.arguments:
                loc[r_root.name].update(
                  BorrowStackMixin.collect_stack_borrow_symbols(
                    symbol_table, arg.expr, checker, _local_borrows=loc
                  )
                )
          return
        if isinstance(stmt, IfNode):
          then_loc = {k: set(v) for k, v in loc.items()}
          for b in stmt.bindings:
            b_b = BorrowStackMixin.collect_stack_borrow_symbols(
              symbol_table, b.expr, checker, _local_borrows=then_loc
            )
            for n in b.let_names or [b.let_name]:
              then_loc[n] = set(b_b)
          walk_match_stmt(stmt.then_block, then_loc)
          walk_match_stmt(stmt.else_block, loc)
          return
        if isinstance(stmt, GuardStmtNode):
          else_loc = {k: set(v) for k, v in loc.items()}
          for c in stmt.clauses:
            if c.binding is not None:
              b_b = BorrowStackMixin.collect_stack_borrow_symbols(
                symbol_table, c.binding.expr, checker, _local_borrows=loc
              )
              for n in c.binding.let_names or [c.binding.let_name]:
                loc[n] = set(b_b)
          walk_match_stmt(stmt.else_block, else_loc)
          return
        if isinstance(stmt, WhileNode):
          walk_match_stmt(stmt.block, loc)
          return
        if isinstance(stmt, ForNode):
          loop_loc = {k: set(v) for k, v in loc.items()}
          iter_b = BorrowStackMixin.collect_stack_borrow_symbols(
            symbol_table, stmt.iterable, checker, _local_borrows=loc
          )
          if stmt.key_var:
            loop_loc[stmt.key_var] = set(iter_b)
          if stmt.val_var:
            loop_loc[stmt.val_var] = set(iter_b)
          walk_match_stmt(stmt.block, loop_loc)
          return
        if isinstance(stmt, MatchExprNode):
          out.update(
            BorrowStackMixin.collect_stack_borrow_symbols(
              symbol_table, stmt, checker, _local_borrows=loc
            )
          )
          return
        if isinstance(stmt, YieldNode):
          if checker is not None:
            pre = checker.context.stack_borrow_symbols.get(stmt)
            if pre:
              out.update(pre)
          for yexpr in stmt.expressions:
            out.update(
              BorrowStackMixin.collect_stack_borrow_symbols(
                symbol_table, yexpr, checker, _local_borrows=loc
              )
            )

      for case in node.cases:
        if isinstance(case.body, BlockNode):
          walk_match_stmt(
            case.body, {k: set(v) for k, v in base_locals.items()}
          )
        else:
          out.update(
            BorrowStackMixin.collect_stack_borrow_symbols(
              symbol_table, case.body, checker, _local_borrows=base_locals
            )
          )
      return out
    return set()

  @staticmethod
  def validate_stack_borrow_escape(
    symbol_table: SymbolTable,
    target_sym: VariableSymbol,
    expr_node: ASTNode,
    error_callback: Callable[[str], None],
    checker: TypeCheckerProtocol | None = None,
  ) -> None:
    """Rejects assigning a closure/coroutine stack borrow to target."""
    if not BorrowStackMixin.type_can_hold_stack_borrow(
      target_sym.symbol_type, symbol_table=symbol_table, checker=checker
    ):
      return
    stack_borrows = BorrowStackMixin.collect_stack_borrow_symbols(
      symbol_table, expr_node, checker
    )
    is_closure = isinstance(expr_node, LambdaNode)
    if checker is not None:
      expr_type = checker.node_types.get(expr_node)
      if isinstance(expr_type, FunctionType):
        is_closure = True
    for name in sorted(stack_borrows):
      b_sym = symbol_table.lookup(name)
      if (
        isinstance(b_sym, VariableSymbol)
        and target_sym is not b_sym
        and ArenaChecker.symbol_outlives(
          target_sym, b_sym, var_sink_outlives_param=True
        )
      ):
        kind = "Closure" if is_closure else "Coroutine"
        action = "capturing" if is_closure else "borrowing"
        if target_sym.scope_defined == b_sym.scope_defined:
          if (target_sym.is_parameter or target_sym.name == "self") and (
            b_sym.is_parameter or b_sym.name == "self"
          ):
            error_callback(
              f"{kind} {action} parameter '{name}' cannot escape into "
              f"mutable parameter '{target_sym.name}'."
            )
          else:
            error_callback(
              f"{kind} {action} local variable '{name}' cannot escape to "
              f"earlier-declared variable '{target_sym.name}' (declare "
              f"'{name}' before '{target_sym.name}' so '{name}' outlives "
              f"'{target_sym.name}' in LIFO drop order)."
            )
        else:
          error_callback(
            f"{kind} {action} local variable '{name}' cannot escape to "
            f"outer-scope variable '{target_sym.name}'."
          )
        return
    target_sym.stack_borrow_symbols.update(stack_borrows)
    if checker is not None:
      from sapphire.semantics.borrow_checker import BorrowChecker

      caps = BorrowChecker.collect_expr_closure_captures(checker, expr_node)
      if caps.mutated:
        target_sym.closure_mutated_captures.update(caps.mutated)
      if caps.read:
        target_sym.closure_read_captures.update(caps.read)
      if caps.mutated_paths:
        target_sym.closure_mutated_paths.update(caps.mutated_paths)
      if caps.read_paths:
        target_sym.closure_read_paths.update(caps.read_paths)
      if caps.captured_types:
        if target_sym.closure_captured_types is None:
          target_sym.closure_captured_types = dict(caps.captured_types)
        else:
          target_sym.closure_captured_types.update(caps.captured_types)

  @staticmethod
  def validate_stack_borrow_return_escape(
    symbol_table: SymbolTable,
    func_scope: Any,
    expr_node: ASTNode,
    error_callback: Callable[[str, ASTNode], None],
    checker: TypeCheckerProtocol | None = None,
  ) -> None:
    """Rejects returning a closure/coroutine capturing local stack variables."""
    stack_borrows = BorrowStackMixin.collect_stack_borrow_symbols(
      symbol_table, expr_node, checker
    )
    is_closure = isinstance(expr_node, LambdaNode)
    if checker is not None:
      expr_type = checker.node_types.get(expr_node)
      if isinstance(expr_type, FunctionType):
        is_closure = True
    for name in sorted(stack_borrows):
      b_sym = symbol_table.lookup(name)
      if isinstance(b_sym, VariableSymbol):
        is_local = (
          b_sym.scope_defined is not None
          and ArenaChecker.is_descendant_scope(b_sym.scope_defined, func_scope)
        )
        if is_local:
          kind = "closure" if is_closure else "coroutine"
          action = "capturing" if is_closure else "borrowing"
          error_callback(
            f"Cannot return {kind} {action} local variable '{name}'.",
            expr_node,
          )
          return

  @staticmethod
  def _is_stateless_function_expr(
    symbol_table: SymbolTable, expr: ASTNode, checker: TypeCheckerProtocol
  ) -> bool:
    """Returns True if *expr* is a stateless top-level function reference or a
    non-capturing lambda carrying no stack-borrow/arena/parameter captures.
    """
    if isinstance(expr, IdentifierNode):
      sym = symbol_table.lookup(expr.name)
      return isinstance(sym, FunctionSymbol)
    if isinstance(expr, LambdaNode):
      if BorrowStackMixin.collect_stack_borrow_symbols(
        symbol_table, expr, checker
      ):
        return False
      if ArenaChecker.collect_arena_deps(symbol_table, expr, checker):
        return False
      return not ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, expr, checker
      )
    return False

  @staticmethod
  def validate_heap_box_escape(
    symbol_table: SymbolTable,
    box_name: str,
    arg_expr: ASTNode,
    error_callback: Callable[[str], None],
    checker: TypeCheckerProtocol | None = None,
  ) -> None:
    """Rejects boxing arena-tied values into `Ref(...)` or `SharedRef(...)`."""
    if checker is not None:
      from sapphire.semantics.collection_checker import CollectionChecker

      mo_get_type = CollectionChecker.is_move_only_borrowed_get(
        checker, arg_expr
      )
      if mo_get_type is not None:
        error_callback(
          f"Cannot box move-only element of type '{mo_get_type}' from "
          f"'.get()' inside '{box_name}'; use '.pop()' / '.remove()' to "
          "transfer ownership."
        )
        return
    stack_borrows = BorrowStackMixin.collect_stack_borrow_symbols(
      symbol_table, arg_expr, checker
    )
    if stack_borrows:
      name = min(stack_borrows)
      error_callback(
        f"Cannot store closure or coroutine capturing local stack borrow "
        f"'{name}' inside '{box_name}'."
      )
      return
    deps = ArenaChecker.collect_arena_deps(symbol_table, arg_expr, checker)
    if deps:
      error_callback(
        f"Cannot box arena-dependent value from '{deps[0][0]}' "
        f"inside '{box_name}'."
      )
      return
    if checker is not None:
      arg_type = checker.node_types.get(arg_expr)
      if isinstance(arg_type, FunctionType) and (
        BorrowStackMixin._is_stateless_function_expr(
          symbol_table, arg_expr, checker
        )
      ):
        return
      if arg_type is not None and ArenaChecker.type_can_hold_arena_ref(
        arg_type,
        is_box_check=True,
        symbol_table=symbol_table,
        checker=checker,
      ):
        error_callback(
          f"Cannot store arena-referencing type '{arg_type}' "
          f"inside '{box_name}'."
        )
        return
    if ArenaChecker._expr_may_carry_param_arena_ref(
      symbol_table, arg_expr, checker
    ):
      error_callback(
        f"Cannot store arena-referencing value from a borrowed parameter "
        f"inside '{box_name}'."
      )

  @staticmethod
  def check_use_validity(
    symbol_table: SymbolTable,
    sym: VariableSymbol,
    error_callback: Callable[[str], None],
  ) -> bool:
    """Verifies no arena backing *sym* has been moved or reassigned."""
    for arena_name, dep_gen, sym_opt in ArenaChecker.get_symbol_dep_entries(
      sym
    ):
      arena_sym = ArenaChecker.resolve_dep_symbol(
        symbol_table, arena_name, sym_opt
      )
      if isinstance(arena_sym, VariableSymbol):
        if arena_sym.is_moved:
          error_callback(
            f"Cannot use '{sym.name}' because its Arena '{arena_name}' "
            f"has been moved."
          )
          return False
        if arena_sym.arena_generation != dep_gen:
          error_callback(
            f"Cannot use '{sym.name}' because its Arena '{arena_name}' "
            f"was reassigned or reset."
          )
          return False
    return True

  @staticmethod
  def _collect_receiver_host_arenas(
    checker: TypeCheckerProtocol,
    receiver_expr: ASTNode,
    recv_sym: VariableSymbol,
  ) -> list[ArenaDepEntry]:
    """Collects backing host arenas of *receiver_expr* (excluding element-only
    arena deps stored inside stack arrays/maps/structs).
    """
    host_entries: list[ArenaDepLike] = list(recv_sym.own_arena_entries)
    cur: Any = receiver_expr
    while cur is not None:
      cur_type = checker.node_types.get(cur)
      if cur_type is None and isinstance(cur, IdentifierNode):
        cur_sym = checker.symbol_table.lookup(cur.name)
        if isinstance(cur_sym, VariableSymbol):
          cur_type = cur_sym.symbol_type
      if ArenaChecker._is_proto_type(cur_type):
        host_entries.extend(
          ArenaChecker.collect_arena_dep_entries(
            checker.symbol_table, cur, checker
          )
        )
      if isinstance(cur, MemberAccessNode):
        cur = cur.receiver
      elif isinstance(cur, IndexExprNode):
        cur = cur.array
      else:
        break
    return _dedup_dep_entries(host_entries)

  @staticmethod
  def validate_container_mutation(
    checker: TypeCheckerProtocol,
    receiver_expr: ASTNode,
    value_exprs: list[ASTNode],
    error_node: ASTNode | None = None,
    include_arena_args: bool = False,
    receiver_cannot_rebind: bool = False,
    mutated_field: str | None = None,
  ) -> None:
    """Propagates arena deps from *value_exprs* into *receiver_expr*'s root."""
    root = ArenaChecker.get_root_identifier(receiver_expr)
    if root is None:
      return
    recv_sym = checker.symbol_table.lookup(root.name)
    if not isinstance(recv_sym, VariableSymbol):
      return
    seen_syms: set[int] = set()
    while (
      recv_sym.borrow_source_symbol is not None
      and id(recv_sym) not in seen_syms
    ):
      seen_syms.add(id(recv_sym))
      recv_sym = recv_sym.borrow_source_symbol

    host_arena_entries = BorrowStackMixin._collect_receiver_host_arenas(
      checker, receiver_expr, recv_sym
    )
    recv_can_hold = ArenaChecker.type_can_hold_arena_ref(recv_sym.symbol_type)
    recv_owns_arena = ArenaChecker.type_owns_arena(
      recv_sym.symbol_type, checker.symbol_table
    )
    is_module_global = (
      recv_sym.scope_defined is not None
      and recv_sym.scope_defined.parent is None
    )

    for val_expr in value_exprs:
      from sapphire.semantics.collection_checker import CollectionChecker

      mo_get_type = CollectionChecker.is_move_only_borrowed_get(
        checker, val_expr
      )
      if mo_get_type is not None:
        checker.error(
          f"Cannot store move-only element of type '{mo_get_type}' from "
          "'.get()'; use '.pop()' / '.remove()' to transfer ownership.",
          node=error_node or val_expr,
        )
      BorrowStackMixin.validate_stack_borrow_escape(
        checker.symbol_table,
        recv_sym,
        val_expr,
        lambda msg, target=error_node or val_expr: checker.error(
          msg, node=target
        ),
        checker=checker,
      )
      from sapphire.semantics.borrow_checker import BorrowChecker

      val_ancestors = BorrowChecker.collect_expr_proto_ancestors(
        checker.symbol_table, val_expr
      )
      if val_ancestors:
        recv_sym.proto_ancestors.update(val_ancestors)
      BorrowStackMixin._propagate_val_closure_captures(
        checker, recv_sym, val_expr
      )

      can_transfer_arena = True
      if include_arena_args and recv_can_hold:
        if isinstance(val_expr, LambdaNode):
          caps = checker.context.get_closure_captures(val_expr)
          if caps is not None:
            can_transfer_arena = ArenaChecker._closure_can_transfer_to_type(
              caps.captured_types,
              recv_sym.symbol_type,
              receiver_cannot_rebind=receiver_cannot_rebind,
              symbol_table=checker.symbol_table,
              checker=checker,
            )
        else:
          val_t = checker.node_types.get(val_expr)
          if val_t is not None:
            can_transfer_arena = ArenaChecker.types_can_transfer_arena_ref(
              val_t,
              recv_sym.symbol_type,
              receiver_cannot_rebind=receiver_cannot_rebind,
              symbol_table=checker.symbol_table,
              checker=checker,
            )

      if not can_transfer_arena and not (recv_owns_arena and not recv_can_hold):
        continue

      if can_transfer_arena:
        ArenaChecker.validate_arena_escape(
          checker.symbol_table,
          recv_sym,
          val_expr,
          lambda msg, target=error_node or val_expr: checker.error(
            msg, node=target
          ),
          checker=checker,
          is_partial_mutation=True,
        )
      val_deps = ArenaChecker.collect_arena_dep_entries(
        checker.symbol_table, val_expr, checker
      )
      arena_arg_entries: list[ArenaDepEntry] = []
      if include_arena_args:
        arena_arg_entries = ArenaChecker.collect_arena_arg_entries(
          checker.symbol_table, val_expr, checker
        )

      if (
        include_arena_args
        and can_transfer_arena
        and arena_arg_entries
        and recv_can_hold
      ):
        propagated_arg_deps: list[ArenaDepLike] = []
        for arena_name, dep_gen, sym_opt in arena_arg_entries:
          arena_sym = ArenaChecker.resolve_dep_symbol(
            checker.symbol_table, arena_name, sym_opt
          )
          if isinstance(arena_sym, VariableSymbol):
            if (
              is_module_global
              and checker.current_function is not None
              and arena_sym.scope_defined is not None
              and arena_sym.scope_defined.parent is not None
            ):
              checker.error(
                f"Cannot store arena-referencing value from local Arena "
                f"'{arena_name}' into module-level global '{recv_sym.name}'.",
                node=error_node or val_expr,
              )
            elif arena_sym.is_moved or arena_sym.arena_generation != dep_gen:
              checker.error(
                f"Cannot assign reference from moved or reassigned Arena "
                f"'{arena_name}' to '{recv_sym.name}'.",
                node=error_node or val_expr,
              )
            elif recv_sym is not arena_sym and ArenaChecker.symbol_outlives(
              recv_sym, arena_sym
            ):
              if arena_sym.scope_defined == recv_sym.scope_defined:
                if ArenaChecker.type_has_destructor(
                  recv_sym.symbol_type, checker.symbol_table
                ):
                  checker.error(
                    f"Variable '{recv_sym.name}' cannot hold a reference to "
                    f"an object allocated in later-declared arena "
                    f"'{arena_name}'.",
                    node=error_node or val_expr,
                  )
              else:
                checker.error(
                  f"Variable '{recv_sym.name}' in outer scope cannot hold a "
                  f"reference to an object allocated in nested arena "
                  f"'{arena_name}'.",
                  node=error_node or val_expr,
                )
          propagated_arg_deps.append((arena_name, dep_gen, arena_sym))
        ArenaChecker._merge_symbol_deps(
          recv_sym,
          _dedup_dep_entries(propagated_arg_deps),
          replace=False,
        )

      all_val_deps = _dedup_dep_entries(val_deps + arena_arg_entries)

      if recv_sym.field_arena_deps is not None:
        if mutated_field is not None and len(value_exprs) == 1:
          recv_sym.field_arena_deps[mutated_field] = (
            ArenaChecker._map_self_owned_entries(
              checker.symbol_table, all_val_deps, recv_sym
            )
          )
        elif mutated_field is None and can_transfer_arena:
          recv_sym.field_arena_deps = None

      # If the mutable sink itself is/owns an Arena (e.g. `var dst: Arena`
      # in `clone_between(outer_a, inner_a)` or `clone_into(outer_a, g)`),
      # reject shorter-lived source arenas or prototypes.
      if include_arena_args and recv_owns_arena and not recv_can_hold:
        for b_name, b_gen, b_sym_opt in all_val_deps:
          b_sym = ArenaChecker.resolve_dep_symbol(
            checker.symbol_table, b_name, b_sym_opt
          )
          if not isinstance(b_sym, VariableSymbol) or recv_sym is b_sym:
            continue
          if b_sym.is_moved or b_sym.arena_generation != b_gen:
            checker.error(
              f"Cannot store reference from moved or reassigned Arena "
              f"'{b_name}' inside Arena '{recv_sym.name}'.",
              node=error_node or val_expr,
            )
          elif ArenaChecker.symbol_outlives(recv_sym, b_sym):
            # Two Arenas declared in the same scope drop back-to-back with no
            # user `__del__` code running between them, so passing two
            # same-scope `var Arena` arguments (e.g. `run_scope(a1, a2)`) is
            # valid; cross-scope nesting (outer vs inner arena) is rejected.
            if (
              recv_sym.scope_defined == b_sym.scope_defined
              and isinstance(recv_sym.symbol_type, ArenaType)
              and isinstance(b_sym.symbol_type, ArenaType)
              and (b_name, b_gen, b_sym_opt) in arena_arg_entries
              and (b_name, b_gen, b_sym_opt) not in val_deps
            ):
              continue
            checker.error(
              f"Cannot store reference from shorter-lived Arena '{b_name}' "
              f"inside object tied to Arena '{recv_sym.name}'.",
              node=error_node or val_expr,
            )

      for a_name, _a_gen, a_sym_opt in host_arena_entries:
        a_sym = ArenaChecker.resolve_dep_symbol(
          checker.symbol_table, a_name, a_sym_opt
        )
        if not isinstance(a_sym, VariableSymbol):
          continue
        for b_name, _b_gen, b_sym_opt in all_val_deps:
          b_sym = ArenaChecker.resolve_dep_symbol(
            checker.symbol_table, b_name, b_sym_opt
          )
          if not isinstance(b_sym, VariableSymbol) or a_sym is b_sym:
            continue
          if ArenaChecker.symbol_outlives(a_sym, b_sym):
            checker.error(
              f"Cannot store reference from shorter-lived Arena '{b_name}' "
              f"inside object tied to Arena '{a_name}'.",
              node=error_node or val_expr,
            )

  @staticmethod
  def check_call_var_sink_escape(
    checker: TypeCheckerProtocol,
    node: CallNode,
    signature: FunctionType,
    is_constructor: bool = False,
  ) -> None:
    """Validates arena transfers into `var` parameters or mutating receivers."""
    arg_exprs = [a.expr for a in node.arguments]
    callee_res = (
      checker.context.get_member(node.callee)
      if isinstance(node.callee, MemberAccessNode)
      else None
    )
    if isinstance(node.callee, MemberAccessNode) and not (
      callee_res is not None and callee_res.is_qualified_ancestor_call
    ):
      recv_expr = node.callee.receiver
      # If mutating method on variable receiver (or receiver symbol is
      # Arena-aware),
      # check whether any arg escapes into receiver's outer scope/lifetime.
      recv_type = checker.node_types.get(recv_expr)
      if isinstance(recv_type, OptionalType):
        recv_type = recv_type.base_type
      if isinstance(recv_type, (RefType, SharedRefType)):
        recv_type = recv_type.inner_type
      method_is_mutating = False
      if isinstance(recv_type, StructType):
        method = recv_type.get_method(node.callee.member, checker.symbol_table)
        if method and method.modifier == "var":
          method_is_mutating = True
      elif isinstance(recv_type, TraitType):
        trait_fn = recv_type.methods.get(node.callee.member)
        if (
          trait_fn
          and isinstance(trait_fn.ast_decl, TraitMemberNode)
          and trait_fn.ast_decl.modifier == "var"
        ):
          method_is_mutating = True
      if method_is_mutating and arg_exprs:
        BorrowStackMixin.validate_container_mutation(
          checker,
          recv_expr,
          arg_exprs,
          error_node=node,
          include_arena_args=True,
          receiver_cannot_rebind=True,
        )

    param_muts = signature.param_mutabilities or []
    param_names = signature.param_names or []
    if (
      signature.has_self
      and isinstance(node.callee, MemberAccessNode)
      and not is_constructor
    ):
      param_muts = param_muts[1:]
      param_names = param_names[1:] if param_names else []

    var_indices: list[int] = []
    for idx, arg in enumerate(node.arguments):
      param_idx = idx
      if arg.name and param_names and arg.name in param_names:
        param_idx = param_names.index(arg.name)
      if param_idx < len(param_muts) and param_muts[param_idx]:
        var_indices.append(idx)

    if not var_indices:
      return

    other_exprs: list[ASTNode] = list(arg_exprs)
    if isinstance(node.callee, MemberAccessNode):
      other_exprs.append(node.callee.receiver)

    for v_idx in var_indices:
      sink_expr = node.arguments[v_idx].expr
      source_exprs = [expr for j, expr in enumerate(other_exprs) if j != v_idx]
      if source_exprs:
        BorrowStackMixin.validate_container_mutation(
          checker,
          sink_expr,
          source_exprs,
          error_node=node,
          include_arena_args=True,
        )

  @staticmethod
  def _propagate_val_closure_captures(
    checker: TypeCheckerProtocol, recv_sym: VariableSymbol, val_expr: ASTNode
  ) -> None:
    """Propagates closure captures into *recv_sym* when it can hold closures."""
    if not BorrowStackMixin.type_can_hold_stack_borrow(
      recv_sym.symbol_type,
      symbol_table=checker.symbol_table,
      checker=checker,
    ):
      return
    from sapphire.semantics.borrow_checker import BorrowChecker

    caps = BorrowChecker.collect_expr_closure_captures(checker, val_expr)
    if caps.mutated:
      recv_sym.closure_mutated_captures.update(caps.mutated)
    if caps.read:
      recv_sym.closure_read_captures.update(caps.read)
    if caps.mutated_paths:
      recv_sym.closure_mutated_paths.update(caps.mutated_paths)
    if caps.read_paths:
      recv_sym.closure_read_paths.update(caps.read_paths)
    if caps.captured_types:
      if recv_sym.closure_captured_types is None:
        recv_sym.closure_captured_types = dict(caps.captured_types)
      else:
        recv_sym.closure_captured_types.update(caps.captured_types)
