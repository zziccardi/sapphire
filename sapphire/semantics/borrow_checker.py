"""Stack-borrow, heap-box, container-mutation, and aliasing checks.

Decouples stack-borrow escape analysis, use-after-move/reassignment
checks, container mutation freezes, and call-site mutable reference
aliasing checks from ArenaChecker.
"""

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
  LiteralNode,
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
  ModuleSymbol,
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


class BorrowChecker:
  """Validates stack borrows, container mutations, and aliasing."""

  @staticmethod
  def type_can_hold_stack_borrow(
    type_obj: Type | None,
    seen: set[str] | None = None,
    symbol_table: SymbolTable | None = None,
    checker: Any | None = None,
  ) -> bool:
    """Returns True if *type_obj* can directly or transitively store a
    closure or coroutine carrying a stack borrow.
    """
    if type_obj is None or isinstance(
      type_obj, (InferredType, GenericTypeParameter, TraitType)
    ):
      return True
    if isinstance(type_obj, (FunctionType, CoroutineType)):
      return True
    if isinstance(
      type_obj,
      (PrimitiveType, StringType, NoneType, EnumType, RangeType, ArenaType),
    ):
      return False
    if isinstance(type_obj, OptionalType):
      return BorrowChecker.type_can_hold_stack_borrow(
        type_obj.base_type, seen, symbol_table=symbol_table, checker=checker
      )
    if isinstance(type_obj, ArrayType):
      return BorrowChecker.type_can_hold_stack_borrow(
        type_obj.element_type, seen, symbol_table=symbol_table, checker=checker
      )
    if isinstance(type_obj, MapType):
      return BorrowChecker.type_can_hold_stack_borrow(
        type_obj.key_type, seen, symbol_table=symbol_table, checker=checker
      ) or BorrowChecker.type_can_hold_stack_borrow(
        type_obj.value_type, seen, symbol_table=symbol_table, checker=checker
      )
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return BorrowChecker.type_can_hold_stack_borrow(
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
          BorrowChecker.type_can_hold_stack_borrow(
            f.field_type, seen_set, symbol_table=symbol_table, checker=checker
          )
          for f in type_obj.fields.values()
        ):
          return True
        for p_type in type_obj.parent_types:
          if BorrowChecker.type_can_hold_stack_borrow(
            p_type, seen_set, symbol_table=symbol_table, checker=checker
          ):
            return True
        if symbol_table is not None and not type_obj.parent_types:
          for p_name in type_obj.parent_names:
            p_type = symbol_table.lookup_type(p_name)
            if isinstance(
              p_type, StructType
            ) and BorrowChecker.type_can_hold_stack_borrow(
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
    return BorrowChecker.type_can_hold_stack_borrow(type_obj)

  @staticmethod
  def record_match_yield_borrows(checker: Any, yield_node: YieldNode) -> None:
    """Records stack-borrow symbols for a `match` arm `YieldNode` while still
    in its active scope so downstream checks retain arm-local borrows (SEM-9).
    """
    borrows: set[str] = set()
    for yexpr in yield_node.expressions or []:
      borrows.update(
        BorrowChecker.collect_stack_borrow_symbols(
          checker.symbol_table, yexpr, checker
        )
      )
    if borrows:
      checker.context.stack_borrow_symbols[yield_node] = borrows

  @staticmethod
  def collect_stack_borrow_symbols(
    symbol_table: SymbolTable,
    node: Any,
    checker: Any = None,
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
      return BorrowChecker.collect_stack_borrow_symbols(
        symbol_table, node.receiver, checker, _local_borrows=_local_borrows
      )
    if isinstance(node, IndexExprNode):
      return BorrowChecker.collect_stack_borrow_symbols(
        symbol_table, node.array, checker, _local_borrows=_local_borrows
      )
    if isinstance(node, (UnaryOpNode, CastExprNode, CopyNode, CloneNode)):
      return BorrowChecker.collect_stack_borrow_symbols(
        symbol_table, node.expr, checker, _local_borrows=_local_borrows
      )
    # Without lifetime annotations, any call returning a type capable of holding
    # a closure/coroutine conservatively inherits borrows from all arguments.
    if isinstance(node, CallNode):
      ret_t = checker.node_types.get(node) if checker is not None else None
      if BorrowChecker.type_can_hold_stack_borrow(
        ret_t, symbol_table=symbol_table, checker=checker
      ):
        out: set[str] = set()
        for arg in node.arguments:
          out.update(
            BorrowChecker.collect_stack_borrow_symbols(
              symbol_table, arg.expr, checker, _local_borrows=_local_borrows
            )
          )
        if isinstance(node.callee, MemberAccessNode):
          out.update(
            BorrowChecker.collect_stack_borrow_symbols(
              symbol_table,
              node.callee.receiver,
              checker,
              _local_borrows=_local_borrows,
            )
          )
        else:
          out.update(
            BorrowChecker.collect_stack_borrow_symbols(
              symbol_table, node.callee, checker, _local_borrows=_local_borrows
            )
          )
        return out
      return set()
    if isinstance(node, BinaryOpNode):
      out = set()
      out.update(
        BorrowChecker.collect_stack_borrow_symbols(
          symbol_table, node.left, checker, _local_borrows=_local_borrows
        )
      )
      out.update(
        BorrowChecker.collect_stack_borrow_symbols(
          symbol_table, node.right, checker, _local_borrows=_local_borrows
        )
      )
      return out
    if isinstance(node, TernaryExprNode):
      out = set()
      out.update(
        BorrowChecker.collect_stack_borrow_symbols(
          symbol_table, node.true_expr, checker, _local_borrows=_local_borrows
        )
      )
      out.update(
        BorrowChecker.collect_stack_borrow_symbols(
          symbol_table, node.false_expr, checker, _local_borrows=_local_borrows
        )
      )
      return out
    if isinstance(node, StructInitializerNode):
      out = set()
      for f in node.fields:
        out.update(
          BorrowChecker.collect_stack_borrow_symbols(
            symbol_table, f.expr, checker, _local_borrows=_local_borrows
          )
        )
      return out
    if isinstance(node, ArrayLiteralNode):
      out = set()
      for elem in node.elements:
        out.update(
          BorrowChecker.collect_stack_borrow_symbols(
            symbol_table, elem, checker, _local_borrows=_local_borrows
          )
        )
      return out
    if isinstance(node, MapLiteralNode):
      out = set()
      for entry in node.entries:
        out.update(
          BorrowChecker.collect_stack_borrow_symbols(
            symbol_table, entry.key, checker, _local_borrows=_local_borrows
          )
        )
        out.update(
          BorrowChecker.collect_stack_borrow_symbols(
            symbol_table, entry.value, checker, _local_borrows=_local_borrows
          )
        )
      return out
    if isinstance(node, MatchExprNode):
      out = set()
      base_locals: dict[str, set[str]] = (
        {k: set(v) for k, v in _local_borrows.items()}
        if _local_borrows
        else {}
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
              BorrowChecker.collect_stack_borrow_symbols(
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
            rhs_b = BorrowChecker.collect_stack_borrow_symbols(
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
                  BorrowChecker.collect_stack_borrow_symbols(
                    symbol_table, arg.expr, checker, _local_borrows=loc
                  )
                )
          return
        if isinstance(stmt, IfNode):
          then_loc = {k: set(v) for k, v in loc.items()}
          for b in stmt.bindings:
            b_b = BorrowChecker.collect_stack_borrow_symbols(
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
              b_b = BorrowChecker.collect_stack_borrow_symbols(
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
          iter_b = BorrowChecker.collect_stack_borrow_symbols(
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
            BorrowChecker.collect_stack_borrow_symbols(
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
              BorrowChecker.collect_stack_borrow_symbols(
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
            BorrowChecker.collect_stack_borrow_symbols(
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
    checker: Any = None,
  ) -> None:
    """Rejects assigning a closure/coroutine stack borrow to target."""
    if not BorrowChecker.type_can_hold_stack_borrow(
      target_sym.symbol_type, symbol_table=symbol_table, checker=checker
    ):
      return
    stack_borrows = BorrowChecker.collect_stack_borrow_symbols(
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
      mut_caps, read_caps, cap_types = (
        BorrowChecker.collect_expr_closure_captures(checker, expr_node)
      )
      if mut_caps:
        target_sym.closure_mutated_captures.update(mut_caps)
      if read_caps:
        target_sym.closure_read_captures.update(read_caps)
      if cap_types:
        if target_sym.closure_captured_types is None:
          target_sym.closure_captured_types = dict(cap_types)
        else:
          target_sym.closure_captured_types.update(cap_types)

  @staticmethod
  def validate_stack_borrow_return_escape(
    symbol_table: SymbolTable,
    func_scope: Any,
    expr_node: ASTNode,
    error_callback: Callable[[str, ASTNode], None],
    checker: Any = None,
  ) -> None:
    """Rejects returning a closure/coroutine capturing local stack variables."""
    stack_borrows = BorrowChecker.collect_stack_borrow_symbols(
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
    symbol_table: SymbolTable, expr: ASTNode, checker: Any
  ) -> bool:
    """Returns True if *expr* is a stateless top-level function reference or a
    non-capturing lambda carrying no stack-borrow/arena/parameter captures.
    """
    if isinstance(expr, IdentifierNode):
      sym = symbol_table.lookup(expr.name)
      return isinstance(sym, FunctionSymbol)
    if isinstance(expr, LambdaNode):
      if BorrowChecker.collect_stack_borrow_symbols(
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
    checker: Any = None,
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
    stack_borrows = BorrowChecker.collect_stack_borrow_symbols(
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
        BorrowChecker._is_stateless_function_expr(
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
    checker: Any,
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
    checker: Any,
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

    host_arena_entries = BorrowChecker._collect_receiver_host_arenas(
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
      BorrowChecker.validate_stack_borrow_escape(
        checker.symbol_table,
        recv_sym,
        val_expr,
        lambda msg, target=error_node or val_expr: checker.error(
          msg, node=target
        ),
        checker=checker,
      )
      val_ancestors = BorrowChecker.collect_expr_proto_ancestors(
        checker.symbol_table, val_expr
      )
      if val_ancestors:
        recv_sym.proto_ancestors.update(val_ancestors)
      mut_caps, read_caps, cap_types = (
        BorrowChecker.collect_expr_closure_captures(checker, val_expr)
      )
      if mut_caps:
        recv_sym.closure_mutated_captures.update(mut_caps)
      if read_caps:
        recv_sym.closure_read_captures.update(read_caps)
      if cap_types:
        if recv_sym.closure_captured_types is None:
          recv_sym.closure_captured_types = dict(cap_types)
        else:
          recv_sym.closure_captured_types.update(cap_types)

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
    checker: Any,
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
        BorrowChecker.validate_container_mutation(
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
        BorrowChecker.validate_container_mutation(
          checker,
          sink_expr,
          source_exprs,
          error_node=node,
          include_arena_args=True,
        )

  @staticmethod
  def _const_index_segment(
    symbol_table: SymbolTable, index_node: ASTNode
  ) -> str:
    """Returns a constant index token for provably constant indices, or '[]'."""
    from sapphire.parser.ast import LiteralNode

    cur = index_node
    if isinstance(cur, UnaryOpNode) and cur.op == "+":
      cur = cur.expr
    if isinstance(cur, LiteralNode):
      if (
        cur.lit_type == "int"
        and isinstance(cur.value, int)
        and not isinstance(cur.value, bool)
        and cur.value >= 0
      ):
        return f"[#int:{cur.value}]"
      if cur.lit_type == "string" and isinstance(cur.value, str):
        from sapphire.common.string_escapes import decode_sapphire_string

        decoded = decode_sapphire_string(cur.value)
        return f"[#str:{decoded!r}]"
      return "[]"
    if isinstance(cur, MemberAccessNode) and isinstance(
      cur.receiver, IdentifierNode
    ):
      t_obj = symbol_table.lookup_type(cur.receiver.name)
      if isinstance(t_obj, EnumType) and cur.member in t_obj.variants:
        return f"[#enum:{t_obj.name}.{cur.member}]"
      return "[]"
    if isinstance(cur, IdentifierNode):
      sym = symbol_table.lookup(cur.name)
      if (
        isinstance(sym, VariableSymbol)
        and sym.is_constant_expr
        and not sym.is_mutable
        and sym.ast_decl is not None
      ):
        decl = sym.ast_decl
        exprs = getattr(decl, "exprs", None)
        names = getattr(decl, "names", None)
        if (
          isinstance(exprs, list)
          and isinstance(names, list)
          and cur.name in names
        ):
          idx = names.index(cur.name)
          init_expr = (
            exprs[0]
            if len(exprs) == 1
            else (exprs[idx] if idx < len(exprs) else None)
          )
          if init_expr is not None and init_expr is not index_node:
            return BorrowChecker._const_index_segment(symbol_table, init_expr)
    return "[]"

  @staticmethod
  def paths_overlap(p1: list[str], p2: list[str]) -> bool:
    """Returns True if two lvalue paths may refer to overlapping memory."""
    for s1, s2 in zip(p1, p2, strict=False):
      if s1 == s2:
        continue
      if (s1 == "[]" and s2.startswith("[")) or (
        s2 == "[]" and s1.startswith("[")
      ):
        continue
      return False
    return True

  @staticmethod
  def lookup_lvalue_root_symbol(
    symbol_table: SymbolTable, root: str
  ) -> VariableSymbol | None:
    """Resolves an lvalue root name (local or `module.export`) to its symbol."""
    if "." in root:
      mod_name, exp_name = root.split(".", 1)
      mod_sym = symbol_table.lookup(mod_name)
      if isinstance(mod_sym, ModuleSymbol):
        exp_sym = mod_sym.lookup_export(exp_name)
        if isinstance(exp_sym, VariableSymbol):
          return exp_sym
      return None
    sym = symbol_table.lookup(root)
    return sym if isinstance(sym, VariableSymbol) else None

  @staticmethod
  def find_immutable_target_in_chain(
    checker: Any,
    expr: ASTNode,
    skip_outermost: bool = False,
  ) -> tuple[str, str] | None:
    """Walks an lvalue chain and returns `(member_name, owner_label)` if any
    segment accesses an immutable field, `static let` field, non-mutable
    imported module export, or read-only `__proto__`.
    """
    curr: Any = expr
    first = True
    while curr is not None:
      if isinstance(curr, MemberAccessNode):
        if not (first and skip_outermost):
          if isinstance(curr.receiver, IdentifierNode):
            recv_sym = checker.symbol_table.lookup(curr.receiver.name)
            if isinstance(recv_sym, ModuleSymbol):
              exp_sym = recv_sym.lookup_export(curr.member)
              if isinstance(exp_sym, VariableSymbol) and not exp_sym.is_mutable:
                return (curr.member, f"module '{recv_sym.name}'")
          if curr.member == "__proto__":
            return ("__proto__", "prototype")
          recv_type = checker.node_types.get(curr.receiver)
          if isinstance(recv_type, OptionalType):
            recv_type = recv_type.base_type
          if isinstance(recv_type, RefType):
            recv_type = recv_type.inner_type
          if isinstance(recv_type, StructType):
            field = recv_type.fields.get(curr.member)
            if field and not field.is_mutable:
              return (curr.member, recv_type.name)
            s_field = recv_type.get_static_field(
              curr.member, checker.symbol_table
            )
            if s_field and not s_field.is_mutable:
              return (curr.member, recv_type.name)
        curr = curr.receiver
      elif isinstance(curr, IndexExprNode):
        curr = curr.array
      else:
        break
      first = False
    return None

  @staticmethod
  def get_lvalue_path(
    symbol_table: SymbolTable, node: ASTNode
  ) -> tuple[str, list[str]] | None:
    """Resolves an AST node to its root variable name and field path if it is an
    lvalue (including module-qualified exported variables).
    """
    if isinstance(node, IdentifierNode):
      sym = symbol_table.lookup(node.name)
      if isinstance(sym, VariableSymbol):
        return (node.name, [])
    elif isinstance(node, MemberAccessNode):
      if isinstance(node.receiver, IdentifierNode):
        recv_sym = symbol_table.lookup(node.receiver.name)
        if isinstance(recv_sym, ModuleSymbol):
          exp_sym = recv_sym.lookup_export(node.member)
          if isinstance(exp_sym, VariableSymbol):
            return (f"{node.receiver.name}.{node.member}", [])
      res = BorrowChecker.get_lvalue_path(symbol_table, node.receiver)
      if res is not None:
        root, path = res
        return (root, [*path, node.member])
    elif isinstance(node, IndexExprNode):
      res = BorrowChecker.get_lvalue_path(symbol_table, node.array)
      if res is not None:
        root, path = res
        seg = BorrowChecker._const_index_segment(symbol_table, node.index)
        return (root, [*path, seg])
    return None

  @staticmethod
  def is_reference_type(type_obj: Type) -> bool:
    """Returns True if the type is passed by reference (non-primitive)."""
    if isinstance(type_obj, OptionalType):
      return BorrowChecker.is_reference_type(type_obj.base_type)
    if isinstance(type_obj, PrimitiveType):
      return False
    return not isinstance(type_obj, NoneType)

  @staticmethod
  def _collect_receiver_borrow(
    checker: Any,
    node: CallNode,
    is_constructor: bool,
    borrows: list[tuple[str, list[str], bool]],
  ) -> None:
    """Records and validates the implicit `self` borrow for non-static method
    calls (including `Coroutine.step()` and `Coroutine.reset()`).
    """
    callee_res = (
      checker.context.get_member(node.callee)
      if isinstance(node.callee, MemberAccessNode)
      else None
    )
    if (
      is_constructor
      or not isinstance(node.callee, MemberAccessNode)
      or (callee_res is not None and callee_res.is_qualified_ancestor_call)
    ):
      return

    receiver_node = node.callee.receiver
    receiver_type = checker.node_types.get(receiver_node)
    if receiver_type is None:
      receiver_type = checker.visit(receiver_node)
    if isinstance(receiver_type, OptionalType):
      receiver_type = receiver_type.base_type
    is_shared_ref = False
    if isinstance(receiver_type, SharedRefType):
      is_shared_ref = True
      receiver_type = receiver_type.inner_type
    elif isinstance(receiver_type, RefType):
      receiver_type = receiver_type.inner_type
    if checker.has_shared_ref_base(receiver_node):
      is_shared_ref = True

    modifier: str | None = None
    has_method = False
    if isinstance(receiver_type, StructType):
      method = receiver_type.get_method(
        node.callee.member, checker.symbol_table
      )
      if method:
        has_method = True
        modifier = method.modifier
    elif isinstance(receiver_type, TraitType):
      trait_fn = receiver_type.methods.get(node.callee.member)
      if trait_fn:
        has_method = True
        modifier = (
          trait_fn.ast_decl.modifier
          if isinstance(trait_fn.ast_decl, TraitMemberNode)
          else None
        )
    elif isinstance(receiver_type, CoroutineType):
      if node.callee.member in ("step", "reset", "is_done"):
        has_method = True
        modifier = "var" if node.callee.member in ("step", "reset") else None
    else:
      return

    if not (has_method and modifier != "static"):
      return

    is_mutable = modifier == "var"
    if is_mutable and is_shared_ref:
      checker.error(
        f"Cannot invoke mutating method '{node.callee.member}' "
        "through deeply immutable 'SharedRef'.",
        node=node,
      )
    res = checker._get_lvalue_path(receiver_node)
    if not res:
      if is_mutable:
        immut = BorrowChecker.find_immutable_target_in_chain(
          checker, receiver_node
        )
        if immut is not None:
          field_name, owner_name = immut
          checker.error(
            f"Cannot invoke mutating method '{node.callee.member}' "
            f"through constant field '{field_name}' of '{owner_name}'.",
            node=node,
          )
        elif not is_shared_ref:
          checker.error(
            f"Cannot invoke mutating method '{node.callee.member}' "
            "on non-lvalue temporary expression.",
            node=node,
          )
      return

    root, path = res
    canon_root, canon_path = checker.canonicalize_lvalue_path(root, path)
    method_fields = (
      checker._method_self_field_accesses.get(
        (receiver_type.defining_module, receiver_type.name, node.callee.member)
      )
      if isinstance(receiver_type, StructType)
      else None
    )
    if method_fields is not None and len(method_fields) > 0:
      borrows.extend(
        (canon_root, [*canon_path, field_name], is_mutable)
        for field_name in sorted(method_fields)
      )
    else:
      borrows.append((canon_root, canon_path, is_mutable))
    if not is_mutable:
      return

    # If the method only touches a known subset of `self` fields, check those
    # specific projections against active `if var` / `guard var` freezes.
    frozen = None
    if method_fields is not None and len(method_fields) > 0:
      for field_name in sorted(method_fields):
        frozen = checker.get_frozen_lvalue(root, [*path, field_name])
        if frozen is not None:
          break
    else:
      frozen = checker.get_frozen_lvalue(root, path)
    if frozen is not None:
      checker.error(
        f"Cannot invoke mutating method '{node.callee.member}' "
        f"on '{root}' while it is frozen ({frozen.reason}).",
        node=node,
        code="E_FROZEN_LVALUE",
        hint=checker.format_frozen_lvalue_hint(frozen),
        related=checker.build_frozen_lvalue_related(frozen),
      )
    root_sym = BorrowChecker.lookup_lvalue_root_symbol(
      checker.symbol_table, root
    )
    if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
      checker.error(
        f"Cannot invoke mutating method '{node.callee.member}' "
        f"on constant variable '{root}'.",
        node=node,
      )
    else:
      immut = BorrowChecker.find_immutable_target_in_chain(
        checker, receiver_node
      )
      if immut is not None:
        field_name, struct_name = immut
        checker.error(
          f"Cannot invoke mutating method '{node.callee.member}' "
          f"through constant field '{field_name}' of '{struct_name}'.",
          node=node,
        )

  @staticmethod
  def _collect_argument_borrows(
    checker: Any,
    node: CallNode,
    signature: FunctionType,
    is_constructor: bool,
    borrows: list[tuple[str, list[str], bool]],
  ) -> None:
    """Records and validates borrows for call arguments (references and `var`
    params).
    """
    expected_param_types = signature.param_types
    expected_param_names = signature.param_names or []
    expected_mutabilities = signature.param_mutabilities
    if (
      not is_constructor
      and signature.has_self
      and isinstance(node.callee, MemberAccessNode)
    ):
      expected_param_types = signature.param_types[1:]
      expected_param_names = (
        signature.param_names[1:] if signature.param_names else []
      )
      muts = signature.param_mutabilities
      expected_mutabilities = muts[1:] if muts else []

    for idx, arg in enumerate(node.arguments):
      param_idx = idx
      if arg.name and expected_param_names and arg.name in expected_param_names:
        param_idx = expected_param_names.index(arg.name)
      if param_idx >= len(expected_param_types):
        continue

      param_type = expected_param_types[param_idx]
      is_mutable = (
        expected_mutabilities[param_idx]
        if param_idx < len(expected_mutabilities)
        else False
      )
      if not is_mutable and not checker._is_reference_type(param_type):
        continue

      has_shared = is_mutable and checker.has_shared_ref_base(arg.expr)
      if has_shared:
        checker.error(
          "Cannot pass field of deeply immutable 'SharedRef' "
          "to mutable 'var' parameter.",
          node=node,
        )
      res = checker._get_lvalue_path(arg.expr)
      if not res:
        if is_mutable:
          immut = BorrowChecker.find_immutable_target_in_chain(
            checker, arg.expr
          )
          if immut is not None:
            field_name, owner_name = immut
            checker.error(
              f"Cannot pass constant field '{field_name}' of '{owner_name}' "
              "to mutable 'var' parameter.",
              node=node,
            )
          elif not has_shared and not isinstance(
            arg.expr,
            (
              LiteralNode,
              StructInitializerNode,
              ArrayLiteralNode,
              MapLiteralNode,
              CopyNode,
              CloneNode,
            ),
          ):
            checker.error(
              "Cannot pass non-lvalue temporary expression to mutable 'var' "
              "parameter.",
              node=node,
            )
        continue

      root, path = res
      canon_root, canon_path = checker.canonicalize_lvalue_path(root, path)
      borrows.append((canon_root, canon_path, is_mutable))
      if is_mutable:
        frozen = checker.get_frozen_lvalue(root, path)
        if frozen is not None:
          checker.error(
            f"Cannot pass '{root}' to 'var' parameter while it is "
            f"frozen ({frozen.reason}).",
            node=node,
            code="E_FROZEN_LVALUE",
            hint=checker.format_frozen_lvalue_hint(frozen),
            related=checker.build_frozen_lvalue_related(frozen),
          )
        root_sym = BorrowChecker.lookup_lvalue_root_symbol(
          checker.symbol_table, root
        )
        if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
          checker.error(
            f"Cannot pass constant variable '{root}' to mutable 'var' "
            "parameter.",
            node=node,
          )
        else:
          immut = BorrowChecker.find_immutable_target_in_chain(
            checker, arg.expr
          )
          if immut is not None:
            field_name, struct_name = immut
            checker.error(
              f"Cannot pass constant field '{field_name}' of '{struct_name}' "
              "to mutable 'var' parameter.",
              node=node,
            )

  @staticmethod
  def collect_expr_closure_captures(
    checker: Any, expr: ASTNode | None
  ) -> tuple[set[str], set[str], dict[str, Type]]:
    """Recursively collects `(mutated, read, captured_types)` for closures
    referenced directly or stored inside structs, arrays, maps, or conditionals.
    """
    mut_caps: set[str] = set()
    read_caps: set[str] = set()
    cap_types: dict[str, Type] = {}
    if expr is None:
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, LambdaNode):
      caps = checker.context.get_closure_captures(expr)
      if caps is not None:
        mut_caps.update(caps.mutated)
        read_caps.update(caps.read)
        cap_types.update(caps.captured_types)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, (IdentifierNode, MoveNode)):
      sym = checker.symbol_table.lookup(expr.name)
      if isinstance(sym, VariableSymbol):
        mut_caps.update(sym.closure_mutated_captures)
        read_caps.update(sym.closure_read_captures)
        if sym.closure_captured_types is not None:
          cap_types.update(sym.closure_captured_types)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, MemberAccessNode):
      return BorrowChecker.collect_expr_closure_captures(checker, expr.receiver)
    if isinstance(expr, IndexExprNode):
      return BorrowChecker.collect_expr_closure_captures(checker, expr.array)
    if isinstance(expr, (UnaryOpNode, CastExprNode, CopyNode, CloneNode)):
      return BorrowChecker.collect_expr_closure_captures(checker, expr.expr)
    if isinstance(expr, StructInitializerNode):
      for f in expr.fields:
        m, r, t = BorrowChecker.collect_expr_closure_captures(checker, f.expr)
        mut_caps.update(m)
        read_caps.update(r)
        cap_types.update(t)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, ArrayLiteralNode):
      for elem in expr.elements:
        m, r, t = BorrowChecker.collect_expr_closure_captures(checker, elem)
        mut_caps.update(m)
        read_caps.update(r)
        cap_types.update(t)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, MapLiteralNode):
      for entry in expr.entries:
        m1, r1, t1 = BorrowChecker.collect_expr_closure_captures(
          checker, entry.key
        )
        m2, r2, t2 = BorrowChecker.collect_expr_closure_captures(
          checker, entry.value
        )
        mut_caps.update(m1 | m2)
        read_caps.update(r1 | r2)
        cap_types.update(t1)
        cap_types.update(t2)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, TernaryExprNode):
      m1, r1, t1 = BorrowChecker.collect_expr_closure_captures(
        checker, expr.true_expr
      )
      m2, r2, t2 = BorrowChecker.collect_expr_closure_captures(
        checker, expr.false_expr
      )
      mut_caps.update(m1 | m2)
      read_caps.update(r1 | r2)
      cap_types.update(t1)
      cap_types.update(t2)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, BinaryOpNode) and expr.op == "??":
      m1, r1, t1 = BorrowChecker.collect_expr_closure_captures(
        checker, expr.left
      )
      m2, r2, t2 = BorrowChecker.collect_expr_closure_captures(
        checker, expr.right
      )
      mut_caps.update(m1 | m2)
      read_caps.update(r1 | r2)
      cap_types.update(t1)
      cap_types.update(t2)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, MatchExprNode):
      def _walk_match_closures(
        stmt: Any,
        loc_caps: dict[str, tuple[set[str], set[str], dict[str, Type]]],
      ) -> None:
        if stmt is None:
          return
        if isinstance(stmt, BlockNode):
          blk_loc = {
            k: (set(v[0]), set(v[1]), dict(v[2])) for k, v in loc_caps.items()
          }
          for s in stmt.statements:
            _walk_match_closures(s, blk_loc)
          return
        if isinstance(stmt, VarDeclNode):
          for i, name in enumerate(stmt.names):
            init_e = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            loc_caps[name] = (
              _eval_with_locals(init_e, loc_caps)
              if init_e is not None
              else (set(), set(), {})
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
            rm, rr, rt = _eval_with_locals(rhs, loc_caps)
            if isinstance(target, IdentifierNode) and target.name in loc_caps:
              loc_caps[target.name] = (rm, rr, rt)
          return
        if isinstance(stmt, IfNode):
          _walk_match_closures(stmt.then_block, loc_caps)
          _walk_match_closures(stmt.else_block, loc_caps)
          return
        if isinstance(stmt, GuardStmtNode):
          _walk_match_closures(stmt.else_block, loc_caps)
          return
        if isinstance(stmt, (WhileNode, ForNode)):
          _walk_match_closures(stmt.block, loc_caps)
          return
        if isinstance(stmt, MatchExprNode):
          m, r, t = BorrowChecker.collect_expr_closure_captures(checker, stmt)
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
          return
        if isinstance(stmt, YieldNode):
          for yexpr in stmt.expressions:
            m, r, t = _eval_with_locals(yexpr, loc_caps)
            mut_caps.update(m)
            read_caps.update(r)
            cap_types.update(t)

      def _eval_with_locals(
        sub: ASTNode | None,
        loc_caps: dict[str, tuple[set[str], set[str], dict[str, Type]]],
      ) -> tuple[set[str], set[str], dict[str, Type]]:
        if isinstance(sub, (IdentifierNode, MoveNode)) and sub.name in loc_caps:
          m0, r0, t0 = loc_caps[sub.name]
          return (set(m0), set(r0), dict(t0))
        return BorrowChecker.collect_expr_closure_captures(checker, sub)

      for case in expr.cases:
        if isinstance(case.body, BlockNode):
          _walk_match_closures(case.body, {})
        else:
          m, r, t = BorrowChecker.collect_expr_closure_captures(
            checker, case.body
          )
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, CallNode):
      ret_t = checker.node_types.get(expr)
      if BorrowChecker.type_can_hold_stack_borrow(
        ret_t, symbol_table=checker.symbol_table, checker=checker
      ):
        if isinstance(expr.callee, MemberAccessNode):
          m, r, t = BorrowChecker.collect_expr_closure_captures(
            checker, expr.callee.receiver
          )
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
        else:
          m, r, t = BorrowChecker.collect_expr_closure_captures(
            checker, expr.callee
          )
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
        for arg in expr.arguments:
          m, r, t = BorrowChecker.collect_expr_closure_captures(
            checker, arg.expr
          )
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
      return (mut_caps, read_caps, cap_types)
    return (mut_caps, read_caps, cap_types)

  @staticmethod
  def collect_expr_proto_ancestors(
    symbol_table: SymbolTable, expr: ASTNode | None
  ) -> set[str]:
    """Recursively collects prototype ancestor names carried by *expr* (incl.
    structs, arrays, maps, member/index projections, match, and conditionals).
    """
    if expr is None:
      return set()
    if isinstance(expr, CloneNode):
      out = BorrowChecker.collect_expr_proto_ancestors(symbol_table, expr.expr)
      src_id = ArenaChecker.get_root_identifier(expr.expr)
      if src_id is not None:
        src_sym = symbol_table.lookup(src_id.name)
        if isinstance(src_sym, VariableSymbol):
          out.add(src_sym.name)
          out.update(src_sym.proto_ancestors)
      return out
    if isinstance(expr, (IdentifierNode, MoveNode)):
      src_sym = symbol_table.lookup(expr.name)
      if isinstance(src_sym, VariableSymbol):
        return set(src_sym.proto_ancestors)
      return set()
    if isinstance(expr, MemberAccessNode):
      return BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.receiver
      )
    if isinstance(expr, IndexExprNode):
      return BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.array
      )
    if isinstance(expr, (UnaryOpNode, CastExprNode, CopyNode)):
      return BorrowChecker.collect_expr_proto_ancestors(symbol_table, expr.expr)
    if isinstance(expr, StructInitializerNode):
      out = set()
      for f in expr.fields:
        out.update(
          BorrowChecker.collect_expr_proto_ancestors(symbol_table, f.expr)
        )
      return out
    if isinstance(expr, ArrayLiteralNode):
      out = set()
      for elem in expr.elements:
        out.update(
          BorrowChecker.collect_expr_proto_ancestors(symbol_table, elem)
        )
      return out
    if isinstance(expr, MapLiteralNode):
      out = set()
      for entry in expr.entries:
        out.update(
          BorrowChecker.collect_expr_proto_ancestors(symbol_table, entry.key)
        )
        out.update(
          BorrowChecker.collect_expr_proto_ancestors(symbol_table, entry.value)
        )
      return out
    if isinstance(expr, TernaryExprNode):
      return BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.true_expr
      ) | BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.false_expr
      )
    if isinstance(expr, BinaryOpNode) and expr.op == "??":
      return BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.left
      ) | BorrowChecker.collect_expr_proto_ancestors(symbol_table, expr.right)
    if isinstance(expr, MatchExprNode):
      out: set[str] = set()

      def _eval_proto(
        sub: ASTNode | None, loc: dict[str, set[str]]
      ) -> set[str]:
        if isinstance(sub, (IdentifierNode, MoveNode)) and sub.name in loc:
          return set(loc[sub.name])
        return BorrowChecker.collect_expr_proto_ancestors(symbol_table, sub)

      def _walk_match_proto(stmt: Any, loc: dict[str, set[str]]) -> None:
        if stmt is None:
          return
        if isinstance(stmt, BlockNode):
          blk_loc = {k: set(v) for k, v in loc.items()}
          for s in stmt.statements:
            _walk_match_proto(s, blk_loc)
          return
        if isinstance(stmt, VarDeclNode):
          for i, name in enumerate(stmt.names):
            init_e = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            loc[name] = (
              _eval_proto(init_e, loc) if init_e is not None else set()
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
            if isinstance(target, IdentifierNode) and target.name in loc:
              loc[target.name] = _eval_proto(rhs, loc)
          return
        if isinstance(stmt, IfNode):
          _walk_match_proto(stmt.then_block, loc)
          _walk_match_proto(stmt.else_block, loc)
          return
        if isinstance(stmt, GuardStmtNode):
          _walk_match_proto(stmt.else_block, loc)
          return
        if isinstance(stmt, (WhileNode, ForNode)):
          _walk_match_proto(stmt.block, loc)
          return
        if isinstance(stmt, MatchExprNode):
          out.update(
            BorrowChecker.collect_expr_proto_ancestors(symbol_table, stmt)
          )
          return
        if isinstance(stmt, YieldNode):
          for yexpr in stmt.expressions:
            out.update(_eval_proto(yexpr, loc))

      for case in expr.cases:
        if isinstance(case.body, BlockNode):
          _walk_match_proto(case.body, {})
        else:
          out.update(
            BorrowChecker.collect_expr_proto_ancestors(symbol_table, case.body)
          )
      return out
    return set()

  @staticmethod
  def _collect_closure_capture_borrows(
    checker: Any,
    expr: ASTNode,
    borrows: list[tuple[str, list[str], bool]],
  ) -> None:
    """Appends borrows for outer variables captured by a closure callee or
    argument (including closures stored in struct fields or collections).
    """
    mut_caps, read_caps, _ = BorrowChecker.collect_expr_closure_captures(
      checker, expr
    )
    for name in sorted(mut_caps):
      c_root, c_path = checker.canonicalize_lvalue_path(name, [])
      borrows.append((c_root, c_path, True))
    for name in sorted(read_caps - mut_caps):
      c_root, c_path = checker.canonicalize_lvalue_path(name, [])
      borrows.append((c_root, c_path, False))

  @staticmethod
  def _check_borrow_conflicts(
    checker: Any,
    node: CallNode,
    borrows: list[tuple[str, list[str], bool]],
    receiver_count: int = 0,
  ) -> None:
    """Checks pairwise exclusivity and prototype-ancestor conflicts among
    borrows.
    """
    reported_recv_targets: set[int] = set()
    for i in range(len(borrows)):
      for j in range(i + 1, len(borrows)):
        if i < receiver_count and j < receiver_count:
          continue
        if i < receiver_count and j in reported_recv_targets:
          continue
        r1, p1, m1 = borrows[i]
        r2, p2, m2 = borrows[j]
        if r1 == r2:
          # Prefix/index overlap means one borrow may alias the other.
          overlap = BorrowChecker.paths_overlap(p1, p2)
          if overlap and (m1 or m2):
            if i < receiver_count:
              reported_recv_targets.add(j)
            has_idx1 = any(s.startswith("[") for s in p1)
            has_idx2 = any(s.startswith("[") for s in p2)
            if has_idx1 and has_idx2:
              msg = (
                f"Aliasing conflict: cannot mutably borrow an element of "
                f"'{r1}' while borrowing another element of '{r1}' in the same "
                "call (the compiler cannot prove the indices are distinct)."
              )
              hint = (
                f"To swap two elements in a collection, use "
                f"'{r1}.swap(i, j)'. For distinct constant positions, use "
                "literal indices; otherwise bind a local snapshot with 'copy' "
                "or pass the collection and indices."
              )
            elif (
              (not p1 and p2)
              or (not p2 and p1)
              or (i < receiver_count and bool(p2) and not has_idx2)
            ):
              sub_parts = p2 or p1
              if any(s.startswith("[") for s in sub_parts):
                msg = (
                  f"Aliasing conflict: variable '{r1}' (or a sub-field) "
                  "is mutably borrowed and cannot be borrowed again in the "
                  "same call."
                )
                hint = (
                  f"Mutating '{r1}' (such as pushing or resizing) conflicts "
                  f"with borrowing one of its elements in the same call. "
                  f"Pass disjoint fields of '{r1}', pass '(idx, var {r1})', "
                  "or bind a local 'copy' only if a read-only snapshot "
                  "suffices."
                )
              else:
                field_path = ".".join(sub_parts)
                msg = (
                  f"Aliasing conflict: variable '{r1}' (or a sub-field) "
                  "is mutably borrowed and cannot be borrowed again in the "
                  "same call."
                )
                hint = (
                  f"Invoking a mutating method on '{r1}' conflicts with "
                  f"borrowing its field '{r1}.{field_path}'. Bind the field "
                  "to a local variable before the call, or pass individual "
                  "fields directly."
                )
            else:
              msg = (
                f"Aliasing conflict: variable '{r1}' (or a sub-field) "
                "is mutably borrowed and cannot be borrowed again in the same "
                "call."
              )
              hint = (
                f"Pass distinct variables, pass a local 'copy' snapshot for "
                f"the read-only argument, or combine the update into a single "
                f"method on '{r1}'."
              )
            checker.error(msg, node=node, code="E_BORROW_ALIAS", hint=hint)
        else:
          # Mutably borrowing a prototype while borrowing its clone can corrupt
          # live delegated state.
          sym1 = BorrowChecker.lookup_lvalue_root_symbol(
            checker.symbol_table, r1
          )
          sym2 = BorrowChecker.lookup_lvalue_root_symbol(
            checker.symbol_table, r2
          )
          if isinstance(sym1, VariableSymbol) and isinstance(
            sym2, VariableSymbol
          ):
            if m1 and (r1 in sym2.proto_ancestors):
              if i < receiver_count:
                reported_recv_targets.add(j)
              checker.error(
                f"Aliasing conflict: prototype '{r1}' is mutably borrowed "
                f"while its cloned descendant '{r2}' is borrowed in the same "
                "call.",
                node=node,
                code="E_BORROW_ALIAS",
                hint=(
                  f"Because '{r2}' delegates unshadowed fields live to "
                  f"'{r1}', mutating '{r1}' mid-call can change '{r2}' while "
                  f"it is borrowed. Separate reading '{r2}' from mutating "
                  f"'{r1}'."
                ),
              )
            elif m2 and (r2 in sym1.proto_ancestors):
              if i < receiver_count:
                reported_recv_targets.add(j)
              checker.error(
                f"Aliasing conflict: prototype '{r2}' is mutably borrowed "
                f"while its cloned descendant '{r1}' is borrowed in the same "
                "call.",
                node=node,
                code="E_BORROW_ALIAS",
                hint=(
                  f"Because '{r1}' delegates unshadowed fields live to "
                  f"'{r2}', mutating '{r2}' mid-call can change '{r1}' while "
                  f"it is borrowed. Separate reading '{r1}' from mutating "
                  f"'{r2}'."
                ),
              )

  @staticmethod
  def _check_inline_rvalue_proto_conflicts(
    checker: Any,
    node: CallNode,
    borrows: list[tuple[str, list[str], bool]],
  ) -> None:
    """Rejects passing an inline container/struct/clone carrying a cloned
    prototype alongside a mutable borrow of its prototype ancestor (SEM-13).
    """
    mut_roots = {r for r, _p, is_mut in borrows if is_mut}
    if not mut_roots:
      return
    exprs: list[ASTNode] = [a.expr for a in node.arguments]
    if isinstance(node.callee, MemberAccessNode):
      exprs.append(node.callee.receiver)
    for expr in exprs:
      if checker._get_lvalue_path(expr) is not None:
        continue
      ancestors = BorrowChecker.collect_expr_proto_ancestors(
        checker.symbol_table, expr
      )
      for anc in sorted(ancestors & mut_roots):
        checker.error(
          f"Aliasing conflict: prototype '{anc}' is mutably borrowed while "
          "its cloned descendant is borrowed in the same call.",
          node=node,
          code="E_BORROW_ALIAS",
          hint=(
            f"Because the cloned prototype delegates unshadowed fields live "
            f"to '{anc}', mutating '{anc}' mid-call can corrupt it while it "
            "is borrowed."
          ),
        )

  @staticmethod
  def check_aliasing(
    checker: Any,
    node: CallNode,
    signature: FunctionType,
    is_constructor: bool = False,
  ) -> None:
    """Verifies that call receiver, arguments, and closure captures do not alias
    mutably.
    """
    borrows: list[tuple[str, list[str], bool]] = []
    BorrowChecker._collect_receiver_borrow(
      checker, node, is_constructor, borrows
    )
    receiver_count = len(borrows)
    BorrowChecker._collect_argument_borrows(
      checker, node, signature, is_constructor, borrows
    )
    BorrowChecker._collect_closure_capture_borrows(
      checker, node.callee, borrows
    )
    for arg in node.arguments:
      BorrowChecker._collect_closure_capture_borrows(checker, arg.expr, borrows)
    BorrowChecker._check_borrow_conflicts(
      checker, node, borrows, receiver_count=receiver_count
    )
    BorrowChecker._check_inline_rvalue_proto_conflicts(checker, node, borrows)
