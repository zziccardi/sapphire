"""Arena scope-outlives, return-escape, and cross-arena clone validation.

Extracted from `sapphire/semantics/arena_checker.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import fields as dataclass_fields
from typing import TYPE_CHECKING, Any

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
  LiteralNode,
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
from sapphire.semantics.symbol_table import (
  ArenaDepEntry,
  ArenaDepLike,
  ArenaType,
  ArrayType,
  GenericTypeParameter,
  InferredType,
  MapType,
  OptionalType,
  RefType,
  SharedRefType,
  StructType,
  SymbolTable,
  TraitType,
  Type,
  VariableSymbol,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker

from sapphire.semantics.arena_deps import ArenaDepsMixin
from sapphire.semantics.arena_types import (
  _SELF_OWNED_SENTINEL,
  _dedup_dep_entries,
  _dedup_deps,
)


class ArenaEscapeMixin(ArenaDepsMixin):
  """Validates arena lifetime containment on assignments, returns, and
  clones.
  """

  @staticmethod
  def is_descendant_scope(child: Any, parent: Any) -> bool:
    """Returns True if child scope is nested strictly inside parent scope."""
    curr = child
    while curr:
      if curr == parent:
        return True
      curr = curr.parent
    return False

  @staticmethod
  def symbol_outlives(
    target_sym: VariableSymbol,
    arena_sym: VariableSymbol,
    *,
    var_sink_outlives_param: bool = False,
  ) -> bool:
    """Returns True if *target_sym* will be destroyed AFTER *arena_sym*."""
    if not target_sym.scope_defined or not arena_sym.scope_defined:
      return False
    if arena_sym.scope_defined == target_sym.scope_defined:
      target_is_input = target_sym.is_parameter or target_sym.name == "self"
      arena_is_input = arena_sym.is_parameter or arena_sym.name == "self"
      if target_is_input and arena_is_input:
        if target_sym.is_mutable and not arena_sym.is_mutable:
          return True
        return bool(var_sink_outlives_param and target_sym.is_mutable)
      return 0 < target_sym.decl_order < arena_sym.decl_order
    return ArenaEscapeMixin.is_descendant_scope(
      arena_sym.scope_defined, target_sym.scope_defined
    )

  @staticmethod
  def _merge_symbol_deps(
    target_sym: VariableSymbol,
    entries: Sequence[ArenaDepLike],
    replace: bool,
    own_entries: Sequence[ArenaDepLike] | None = None,
  ) -> None:
    """Updates `target_sym` arena dep entries, legacy records, and own
    entries.
    """
    if replace:
      target_sym.arena_dep_entries = _dedup_dep_entries(list(entries))
    else:
      existing = ArenaEscapeMixin.get_symbol_dep_entries(target_sym)
      target_sym.arena_dep_entries = _dedup_dep_entries(
        existing + list(entries)
      )
    target_sym.arena_dep_records = _dedup_deps(
      [(n, g) for n, g, _ in target_sym.arena_dep_entries]
    )
    target_sym.arena_dependency = (
      target_sym.arena_dep_records[0][0]
      if target_sym.arena_dep_records
      else None
    )
    if own_entries is not None:
      if replace:
        target_sym.own_arena_entries = _dedup_dep_entries(list(own_entries))
      else:
        target_sym.own_arena_entries = _dedup_dep_entries(
          list(target_sym.own_arena_entries) + list(own_entries)
        )

  @staticmethod
  def _sym_carries_param_arena_ref(symbol_table: SymbolTable, sym: Any) -> bool:
    """Returns True if *sym* is or holds a caller-stack arena/closure param."""
    if not isinstance(sym, VariableSymbol):
      return False
    if sym.has_param_arena_ref:
      return True
    if sym.is_parameter or sym.name == "self":
      if ArenaEscapeMixin.type_can_hold_arena_ref(
        sym.symbol_type, is_box_check=True
      ):
        return True
      if ArenaEscapeMixin.type_owns_arena(sym.symbol_type, symbol_table):
        return True
    return False

  @staticmethod
  def _lambda_may_carry_param_arena_ref(
    symbol_table: SymbolTable,
    lambda_node: LambdaNode,
    checker: Any = None,
    local_tainted: set[str] | None = None,
  ) -> bool:
    """Returns True if *lambda_node* captures any param-arena-tainted symbol."""
    if checker is not None:
      caps = checker.context.get_closure_captures(lambda_node)
      if caps is not None:
        for cap_name in caps.read | caps.mutated:
          if local_tainted is not None and cap_name in local_tainted:
            return True
          if ArenaEscapeMixin._sym_carries_param_arena_ref(
            symbol_table, symbol_table.lookup(cap_name)
          ):
            return True
        return False

    local_names: set[str] = {p.name for p in lambda_node.parameters}

    def walk(node: Any) -> bool:
      if node is None:
        return False
      if isinstance(node, list):
        return any(walk(item) for item in node)
      if isinstance(node, BlockNode):
        saved = set(local_names)
        try:
          return walk(node.statements)
        finally:
          local_names.clear()
          local_names.update(saved)
      if isinstance(node, IfNode):
        saved = set(local_names)
        try:
          for b in node.bindings:
            if walk(b.expr):
              return True
            for n in b.let_names or [b.let_name]:
              local_names.add(n)
          if walk(node.condition) or walk(node.then_block):
            return True
        finally:
          local_names.clear()
          local_names.update(saved)
        return walk(node.else_block)
      if isinstance(node, GuardStmtNode):
        saved_for_else = set(local_names)
        for c in node.clauses:
          if c.binding:
            if walk(c.binding.expr):
              return True
            for n in c.binding.let_names or [c.binding.let_name]:
              local_names.add(n)
          elif c.condition and walk(c.condition):
            return True
        after_guard = set(local_names)
        local_names.clear()
        local_names.update(saved_for_else)
        try:
          if walk(node.else_block):
            return True
        finally:
          local_names.clear()
          local_names.update(after_guard)
        return False
      if isinstance(node, ForNode):
        if walk(node.iterable):
          return True
        saved = set(local_names)
        if node.key_var:
          local_names.add(node.key_var)
        if node.val_var:
          local_names.add(node.val_var)
        try:
          return walk(node.block)
        finally:
          local_names.clear()
          local_names.update(saved)
      if isinstance(node, VarDeclNode):
        if any(walk(e) for e in node.exprs):
          return True
        for name in node.names:
          local_names.add(name)
        return False
      if isinstance(node, (IdentifierNode, MoveNode)):
        if node.name not in local_names:
          if local_tainted is not None and node.name in local_tainted:
            return True
          return ArenaEscapeMixin._sym_carries_param_arena_ref(
            symbol_table, symbol_table.lookup(node.name)
          )
        return False
      if isinstance(node, LambdaNode):
        saved = set(local_names)
        for p in node.parameters:
          local_names.add(p.name)
        try:
          return walk(node.body)
        finally:
          local_names.clear()
          local_names.update(saved)
      if isinstance(node, ASTNode):
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)) and walk(v):
            return True
      return False

    return walk(lambda_node.body)

  @staticmethod
  def _expr_may_carry_param_arena_ref(
    symbol_table: SymbolTable,
    node: Any,
    checker: TypeChecker | None = None,
    *,
    _local_tainted: set[str] | None = None,
  ) -> bool:
    """Returns True if *node* may carry a caller-stack arena ref from a param.
    """
    if node is None:
      return False

    # Short-circuit on inferred type except for struct/clone/lambda literals,
    # whose outer type can be a plain value or closure while still embedding a
    # parameter-tainted arena reference inside fields or captures.
    if checker is not None and not isinstance(
      node, (StructInitializerNode, CloneNode, LambdaNode)
    ):
      expr_type = checker.node_types.get(node)
      if expr_type is not None and not ArenaEscapeMixin.type_can_hold_arena_ref(
        expr_type
      ):
        return False

    if isinstance(node, LambdaNode):
      return ArenaEscapeMixin._lambda_may_carry_param_arena_ref(
        symbol_table, node, checker, local_tainted=_local_tainted
      )

    if isinstance(node, (IdentifierNode, MoveNode)):
      if _local_tainted is not None and node.name in _local_tainted:
        return True
      sym = symbol_table.lookup(node.name)
      if isinstance(sym, VariableSymbol):
        if sym.has_param_arena_ref:
          return True
        if sym.is_parameter and ArenaEscapeMixin.type_can_hold_arena_ref(
          sym.symbol_type, is_box_check=True
        ):
          return True
      return False

    if isinstance(node, StructInitializerNode):
      return any(
        ArenaEscapeMixin._expr_may_carry_param_arena_ref(
          symbol_table, arg.expr, checker, _local_tainted=_local_tainted
        )
        for arg in node.fields
      )

    if isinstance(node, CallNode):
      if (
        isinstance(node.callee, IdentifierNode) and node.callee.name == "Arena"
      ):
        return False
      if isinstance(node.callee, MemberAccessNode):
        if ArenaEscapeMixin._expr_may_carry_param_arena_ref(
          symbol_table,
          node.callee.receiver,
          checker,
          _local_tainted=_local_tainted,
        ):
          return True
      elif ArenaEscapeMixin._expr_may_carry_param_arena_ref(
        symbol_table, node.callee, checker, _local_tainted=_local_tainted
      ):
        return True
      return any(
        ArenaEscapeMixin._expr_may_carry_param_arena_ref(
          symbol_table, arg.expr, checker, _local_tainted=_local_tainted
        )
        for arg in node.arguments
      )

    if isinstance(node, (CloneNode, CopyNode)):
      return ArenaEscapeMixin._expr_may_carry_param_arena_ref(
        symbol_table, node.expr, checker, _local_tainted=_local_tainted
      )

    if isinstance(node, MemberAccessNode):
      return ArenaEscapeMixin._expr_may_carry_param_arena_ref(
        symbol_table, node.receiver, checker, _local_tainted=_local_tainted
      )

    if isinstance(node, IndexExprNode):
      return ArenaEscapeMixin._expr_may_carry_param_arena_ref(
        symbol_table, node.array, checker, _local_tainted=_local_tainted
      )

    if isinstance(node, ArrayLiteralNode):
      return any(
        ArenaEscapeMixin._expr_may_carry_param_arena_ref(
          symbol_table, elem, checker, _local_tainted=_local_tainted
        )
        for elem in node.elements
      )

    if isinstance(node, MapLiteralNode):
      return any(
        ArenaEscapeMixin._expr_may_carry_param_arena_ref(
          symbol_table, entry.key, checker, _local_tainted=_local_tainted
        )
        or ArenaEscapeMixin._expr_may_carry_param_arena_ref(
          symbol_table, entry.value, checker, _local_tainted=_local_tainted
        )
        for entry in node.entries
      )

    if isinstance(node, TernaryExprNode):
      return ArenaEscapeMixin._expr_may_carry_param_arena_ref(
        symbol_table, node.true_expr, checker, _local_tainted=_local_tainted
      ) or ArenaEscapeMixin._expr_may_carry_param_arena_ref(
        symbol_table, node.false_expr, checker, _local_tainted=_local_tainted
      )

    if isinstance(node, BinaryOpNode):
      if node.op == "??":
        return ArenaEscapeMixin._expr_may_carry_param_arena_ref(
          symbol_table, node.left, checker, _local_tainted=_local_tainted
        ) or ArenaEscapeMixin._expr_may_carry_param_arena_ref(
          symbol_table, node.right, checker, _local_tainted=_local_tainted
        )
      return False

    if isinstance(node, (UnaryOpNode, CastExprNode)):
      return ArenaEscapeMixin._expr_may_carry_param_arena_ref(
        symbol_table, node.expr, checker, _local_tainted=_local_tainted
      )

    if isinstance(node, MatchExprNode):
      base_tainted = set(_local_tainted) if _local_tainted else set()

      def walk_match(stmt: Any, tainted: set[str]) -> bool:
        if stmt is None:
          return False
        if isinstance(stmt, BlockNode):
          blk_tainted = set(tainted)
          return any(walk_match(s, blk_tainted) for s in stmt.statements)
        if isinstance(stmt, VarDeclNode):
          for i, name in enumerate(stmt.names):
            init_e = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            if init_e is not None and (
              ArenaEscapeMixin._expr_may_carry_param_arena_ref(
                symbol_table, init_e, checker, _local_tainted=tainted
              )
            ):
              tainted.add(name)
            else:
              tainted.discard(name)
          return False
        if isinstance(stmt, AssignmentNode):
          for i, target in enumerate(stmt.targets):
            rhs = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            if rhs is None:
              continue
            rhs_t = ArenaEscapeMixin._expr_may_carry_param_arena_ref(
              symbol_table, rhs, checker, _local_tainted=tainted
            )
            t_root = ArenaEscapeMixin.get_root_identifier(target)
            if t_root is not None:
              if rhs_t:
                tainted.add(t_root.name)
              elif isinstance(target, IdentifierNode):
                tainted.discard(t_root.name)
          return False
        if isinstance(stmt, IfNode):
          then_t = set(tainted)
          for b in stmt.bindings:
            b_t = ArenaEscapeMixin._expr_may_carry_param_arena_ref(
              symbol_table, b.expr, checker, _local_tainted=then_t
            )
            for n in b.let_names or [b.let_name]:
              if b_t:
                then_t.add(n)
              else:
                then_t.discard(n)
          return walk_match(stmt.then_block, then_t) or walk_match(
            stmt.else_block, set(tainted)
          )
        if isinstance(stmt, GuardStmtNode):
          else_t = set(tainted)
          for c in stmt.clauses:
            if c.binding is not None:
              b_t = ArenaEscapeMixin._expr_may_carry_param_arena_ref(
                symbol_table, c.binding.expr, checker, _local_tainted=tainted
              )
              for n in c.binding.let_names or [c.binding.let_name]:
                if b_t:
                  tainted.add(n)
                else:
                  tainted.discard(n)
          return walk_match(stmt.else_block, else_t)
        if isinstance(stmt, WhileNode):
          return walk_match(stmt.block, set(tainted))
        if isinstance(stmt, ForNode):
          loop_t = set(tainted)
          iter_t = ArenaEscapeMixin._expr_may_carry_param_arena_ref(
            symbol_table, stmt.iterable, checker, _local_tainted=tainted
          )
          for n in (stmt.key_var, stmt.val_var):
            if n:
              if iter_t:
                loop_t.add(n)
              else:
                loop_t.discard(n)
          return walk_match(stmt.block, loop_t)
        if isinstance(stmt, MatchExprNode):
          return ArenaEscapeMixin._expr_may_carry_param_arena_ref(
            symbol_table, stmt, checker, _local_tainted=tainted
          )
        if isinstance(stmt, YieldNode):
          return any(
            ArenaEscapeMixin._expr_may_carry_param_arena_ref(
              symbol_table, ye, checker, _local_tainted=tainted
            )
            for ye in stmt.expressions
          )
        if isinstance(stmt, ReturnNode):
          return any(
            ArenaEscapeMixin._expr_may_carry_param_arena_ref(
              symbol_table, re, checker, _local_tainted=tainted
            )
            for re in stmt.expressions
          )
        if isinstance(stmt, ExprStmtNode):
          return ArenaEscapeMixin._expr_may_carry_param_arena_ref(
            symbol_table, stmt.expr, checker, _local_tainted=tainted
          )
        return False

      for case in node.cases:
        if isinstance(case.body, BlockNode):
          if walk_match(case.body, set(base_tainted)):
            return True
        elif ArenaEscapeMixin._expr_may_carry_param_arena_ref(
          symbol_table, case.body, checker, _local_tainted=base_tainted
        ):
          return True
      return False

    return False

  @staticmethod
  def type_has_destructor(
    type_obj: Type | None,
    symbol_table: SymbolTable | None = None,
    seen: set[str] | None = None,
  ) -> bool:
    """Returns True if dropping a binding of *type_obj* can run user `__del__`.

    `proto` handles themselves do not run destructors on handle drop (their
    `Arena` owns prototype teardown), so a plain `Goblin?` or `[Goblin]`
    declared before an `Arena` in the same scope runs zero user code after the
    arena is freed. Non-proto structs defining `__del__()` (or traits/generic
    types that could wrap one) return True.
    """
    if type_obj is None or isinstance(
      type_obj, (InferredType, GenericTypeParameter, TraitType)
    ):
      return True
    if isinstance(type_obj, ArenaType):
      return True
    if isinstance(type_obj, OptionalType):
      return ArenaEscapeMixin.type_has_destructor(
        type_obj.base_type, symbol_table, seen
      )
    if isinstance(type_obj, ArrayType):
      return ArenaEscapeMixin.type_has_destructor(
        type_obj.element_type, symbol_table, seen
      )
    if isinstance(type_obj, MapType):
      return ArenaEscapeMixin.type_has_destructor(
        type_obj.key_type, symbol_table, seen
      ) or ArenaEscapeMixin.type_has_destructor(
        type_obj.value_type, symbol_table, seen
      )
    if isinstance(type_obj, (RefType, SharedRefType)):
      return ArenaEscapeMixin.type_has_destructor(
        type_obj.inner_type, symbol_table, seen
      )
    if isinstance(type_obj, StructType):
      if type_obj.is_prototype:
        return False
      seen_set = set() if seen is None else seen
      key = f"dtor:{type_obj.defining_module or ''}:{type_obj.name}"
      if key in seen_set:
        return False
      seen_set.add(key)
      try:
        if type_obj.has_any_destructor(symbol_table):
          return True
        return any(
          ArenaEscapeMixin.type_has_destructor(
            f.field_type, symbol_table, seen_set
          )
          for f in type_obj.fields.values()
        )
      finally:
        seen_set.remove(key)
    return False

  @staticmethod
  def _expr_may_contain_proto_value(
    symbol_table: SymbolTable, node: Any, checker: Any = None
  ) -> bool:
    """Returns True if *node* may actually produce a non-none `proto` value.

    Allows empty literals (`[]`, `{}`), `none`, and stack struct initializers
    whose proto-typed fields are all `none` (e.g. `Slot { g = none }`) to be
    assigned to module-level globals (FP-18).
    """
    if node is None:
      return False
    if isinstance(node, LiteralNode):
      return False
    if isinstance(node, ArrayLiteralNode):
      return any(
        ArenaEscapeMixin._expr_may_contain_proto_value(
          symbol_table, elem, checker
        )
        for elem in node.elements
      )
    if isinstance(node, MapLiteralNode):
      return any(
        ArenaEscapeMixin._expr_may_contain_proto_value(
          symbol_table, entry.key, checker
        )
        or ArenaEscapeMixin._expr_may_contain_proto_value(
          symbol_table, entry.value, checker
        )
        for entry in node.entries
      )
    if isinstance(node, StructInitializerNode):
      if node.arena_expr is not None:
        return True
      if checker is not None:
        s_t = checker.node_types.get(node)
        if ArenaEscapeMixin._is_proto_type(s_t):
          return True
      return any(
        ArenaEscapeMixin._expr_may_contain_proto_value(
          symbol_table, f.expr, checker
        )
        for f in node.fields
      )
    if isinstance(node, TernaryExprNode):
      return ArenaEscapeMixin._expr_may_contain_proto_value(
        symbol_table, node.true_expr, checker
      ) or ArenaEscapeMixin._expr_may_contain_proto_value(
        symbol_table, node.false_expr, checker
      )
    if isinstance(node, BinaryOpNode) and node.op == "??":
      return ArenaEscapeMixin._expr_may_contain_proto_value(
        symbol_table, node.left, checker
      ) or ArenaEscapeMixin._expr_may_contain_proto_value(
        symbol_table, node.right, checker
      )
    if isinstance(node, CastExprNode):
      return ArenaEscapeMixin._expr_may_contain_proto_value(
        symbol_table, node.expr, checker
      )
    if checker is not None:
      expr_type = checker.node_types.get(node)
      if expr_type is not None:
        return ArenaEscapeMixin.type_contains_proto(expr_type)
    return False

  @staticmethod
  def _map_self_owned_entries(
    symbol_table: SymbolTable,
    entries: Sequence[ArenaDepLike],
    target_sym: VariableSymbol,
  ) -> list[ArenaDepEntry]:
    """Maps `_SELF_OWNED_SENTINEL` entries to *target_sym*."""
    out: list[ArenaDepLike] = []
    for a_name, dep_gen, sym_opt in entries:
      if a_name == _SELF_OWNED_SENTINEL:
        out.append((target_sym.name, target_sym.arena_generation, target_sym))
      else:
        a_sym = ArenaEscapeMixin.resolve_dep_symbol(
          symbol_table, a_name, sym_opt
        )
        out.append((a_name, dep_gen, a_sym))
    return _dedup_dep_entries(out)

  @staticmethod
  def validate_arena_escape(
    symbol_table: SymbolTable,
    target_sym: VariableSymbol,
    expr_node: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
    is_partial_mutation: bool = False,
  ) -> None:
    """Checks for arena escape when binding/assigning expr_node into
    target_sym.
    """
    if checker is not None:
      from sapphire.semantics.collection_checker import CollectionChecker

      mo_get_type = CollectionChecker.is_move_only_borrowed_get(
        checker, expr_node
      )
      if mo_get_type is not None:
        is_unwrap_borrow = (
          isinstance(target_sym.ast_decl, HeaderBindingNode)
          and target_sym.ast_decl.is_unwrap
          and target_sym.ast_decl.expr is expr_node
        )
        if not is_unwrap_borrow:
          error_callback(
            f"Cannot bind or assign move-only element of type '{mo_get_type}' "
            "from '.get()'; use 'if let' / 'if var' to borrow or '.pop()' / "
            "'.remove()' to transfer ownership."
          )
          return

    if not ArenaEscapeMixin.type_can_hold_arena_ref(target_sym.symbol_type):
      if not is_partial_mutation:
        ArenaEscapeMixin._merge_symbol_deps(
          target_sym, [], replace=True, own_entries=[]
        )
        target_sym.has_param_arena_ref = False
        target_sym.field_arena_deps = None
      return

    has_param_ref = ArenaEscapeMixin._expr_may_carry_param_arena_ref(
      symbol_table, expr_node, checker
    )

    # Module-level globals outlive all local/caller stack arenas; reject storing
    # any proto value (unless moving a self-contained Arena-owning struct with
    # no external arena refs) or value carrying a borrowed parameter ref.
    is_module_global = (
      target_sym.scope_defined is not None
      and target_sym.scope_defined.parent is None
    )
    if (
      is_module_global
      and checker is not None
      and checker.current_function is not None
    ):
      expr_type = checker.node_types.get(expr_node)
      may_have_proto = ArenaEscapeMixin._expr_may_contain_proto_value(
        symbol_table, expr_node, checker
      )
      is_self_arena_owner = expr_type is not None and (
        ArenaEscapeMixin.type_owns_arena(expr_type, symbol_table)
      )
      if has_param_ref or (may_have_proto and not is_self_arena_owner):
        error_callback(
          f"Cannot store arena-referencing value of type '{expr_type}' "
          f"into module-level global '{target_sym.name}'."
        )
        return

    dep_entries = ArenaEscapeMixin.collect_arena_dep_entries(
      symbol_table, expr_node, checker
    )
    moved_self_sym: VariableSymbol | None = None
    if isinstance(expr_node, MoveNode) or (
      isinstance(expr_node, IdentifierNode)
      and checker is not None
      and expr_node in checker.context.implicit_moves
    ):
      looked = symbol_table.lookup(expr_node.name)
      if isinstance(looked, VariableSymbol):
        moved_self_sym = looked
    propagated_deps: list[ArenaDepLike] = []
    for arena_name, dep_gen, sym_opt in dep_entries:
      if arena_name == _SELF_OWNED_SENTINEL:
        propagated_deps.append(
          (target_sym.name, target_sym.arena_generation, target_sym)
        )
        continue
      arena_sym = ArenaEscapeMixin.resolve_dep_symbol(
        symbol_table, arena_name, sym_opt
      )
      if isinstance(arena_sym, VariableSymbol):
        if (
          moved_self_sym is not None
          and arena_sym is moved_self_sym
          and arena_sym.arena_generation == dep_gen
        ):
          # Moving a self-contained Arena-owning struct transfers its arena
          # together with its self-allocated fields to target_sym.
          propagated_deps.append(
            (target_sym.name, target_sym.arena_generation, target_sym)
          )
          continue
        if arena_sym.is_moved or arena_sym.arena_generation != dep_gen:
          error_callback(
            f"Cannot assign reference from moved or reassigned Arena "
            f"'{arena_name}' to '{target_sym.name}'."
          )
        elif target_sym is not arena_sym and ArenaEscapeMixin.symbol_outlives(
          target_sym, arena_sym
        ):
          if arena_sym.scope_defined == target_sym.scope_defined:
            if ArenaEscapeMixin.type_has_destructor(
              target_sym.symbol_type, symbol_table
            ):
              error_callback(
                f"Variable '{target_sym.name}' cannot hold a reference to an "
                f"object allocated in later-declared arena '{arena_name}'."
              )
          else:
            error_callback(
              f"Variable '{target_sym.name}' in outer scope cannot hold a "
              f"reference to an object allocated in nested arena "
              f"'{arena_name}'."
            )
      propagated_deps.append((arena_name, dep_gen, arena_sym))

    own_arg: list[ArenaDepEntry] | None = None
    if not is_partial_mutation:
      own_raw = ArenaEscapeMixin.collect_own_arena_entries(
        symbol_table, expr_node, checker
      )
      propagated_own: list[ArenaDepLike] = []
      for arena_name, dep_gen, sym_opt in own_raw:
        arena_sym = ArenaEscapeMixin.resolve_dep_symbol(
          symbol_table, arena_name, sym_opt
        )
        if (
          isinstance(arena_sym, VariableSymbol)
          and moved_self_sym is not None
          and arena_sym is moved_self_sym
          and arena_sym.arena_generation == dep_gen
        ):
          propagated_own.append(
            (target_sym.name, target_sym.arena_generation, target_sym)
          )
        else:
          propagated_own.append((arena_name, dep_gen, arena_sym))
      own_arg = _dedup_dep_entries(propagated_own)

      # Populate per-field arena deps for stack struct initializers/copies so
      # accessing a stack field (e.g. `e.pos`) does not inherit sibling proto
      # field dependencies (FP-13).
      target_t = target_sym.symbol_type
      if (
        isinstance(expr_node, StructInitializerNode)
        and not expr_node.arena_expr
        and isinstance(target_t, StructType)
        and not target_t.is_prototype
      ):
        fmap: dict[str, list[ArenaDepEntry]] | None = {
          fname: [] for fname in target_t.fields
        }
        for f_arg in expr_node.fields:
          if f_arg.name is None:
            fmap = None
            break
          f_entries = ArenaEscapeMixin.collect_arena_dep_entries(
            symbol_table, f_arg.expr, checker
          )
          fmap[f_arg.name] = ArenaEscapeMixin._map_self_owned_entries(
            symbol_table, f_entries, target_sym
          )
        target_sym.field_arena_deps = fmap
      elif isinstance(expr_node, (IdentifierNode, MoveNode)):
        src_sym = symbol_table.lookup(expr_node.name)
        if (
          isinstance(src_sym, VariableSymbol)
          and src_sym.field_arena_deps is not None
          and isinstance(target_t, StructType)
          and not target_t.is_prototype
        ):
          copied_fmap: dict[str, list[ArenaDepEntry]] = {}
          for fname, f_entries in src_sym.field_arena_deps.items():
            remapped: list[ArenaDepLike] = []
            for a_name, dep_gen, sym_opt in f_entries:
              a_sym = ArenaEscapeMixin.resolve_dep_symbol(
                symbol_table, a_name, sym_opt
              )
              if (
                isinstance(a_sym, VariableSymbol)
                and moved_self_sym is not None
                and a_sym is moved_self_sym
                and a_sym.arena_generation == dep_gen
              ):
                remapped.append(
                  (target_sym.name, target_sym.arena_generation, target_sym)
                )
              else:
                remapped.append((a_name, dep_gen, a_sym))
            copied_fmap[fname] = _dedup_dep_entries(remapped)
          target_sym.field_arena_deps = copied_fmap
        else:
          target_sym.field_arena_deps = None
      else:
        target_sym.field_arena_deps = None

    replace = not is_partial_mutation
    ArenaEscapeMixin._merge_symbol_deps(
      target_sym,
      _dedup_dep_entries(propagated_deps),
      replace=replace,
      own_entries=own_arg,
    )
    if replace:
      target_sym.has_param_arena_ref = has_param_ref
    elif has_param_ref:
      target_sym.has_param_arena_ref = True

    from sapphire.semantics.borrow_checker import BorrowChecker

    expr_ancestors = BorrowChecker.collect_expr_proto_ancestors(
      symbol_table, expr_node
    )
    if expr_ancestors:
      target_sym.proto_ancestors.update(expr_ancestors)

  @staticmethod
  def validate_return_escape(
    symbol_table: SymbolTable,
    func_scope: Any,
    expr_node: ASTNode,
    error_callback: Callable[[str, ASTNode], None],
    is_local_scope_fn: Callable[[Any], bool] | None = None,
    checker: Any = None,
  ) -> None:
    """Checks for arena escape when returning expr_node from a function."""
    if checker is not None:
      from sapphire.semantics.collection_checker import CollectionChecker

      mo_get_type = CollectionChecker.is_move_only_borrowed_get(
        checker, expr_node
      )
      if mo_get_type is not None:
        error_callback(
          f"Cannot return move-only element of type '{mo_get_type}' from "
          "'.get()'; use '.pop()' / '.remove()' to transfer ownership.",
          expr_node,
        )
        return
      expr_type = checker.node_types.get(expr_node)
      if expr_type is not None and not ArenaEscapeMixin.type_can_hold_arena_ref(
        expr_type
      ):
        return

    # Validate ternary and nil-coalescing branches independently so an RVO
    # move of `h1` on one branch does not mask `h2` depending on `h1`'s arena
    # on the other branch (SEM-11).
    if isinstance(expr_node, TernaryExprNode):
      ArenaEscapeMixin.validate_return_escape(
        symbol_table,
        func_scope,
        expr_node.true_expr,
        error_callback,
        is_local_scope_fn=is_local_scope_fn,
        checker=checker,
      )
      ArenaEscapeMixin.validate_return_escape(
        symbol_table,
        func_scope,
        expr_node.false_expr,
        error_callback,
        is_local_scope_fn=is_local_scope_fn,
        checker=checker,
      )
      return
    if isinstance(expr_node, BinaryOpNode) and expr_node.op == "??":
      ArenaEscapeMixin.validate_return_escape(
        symbol_table,
        func_scope,
        expr_node.left,
        error_callback,
        is_local_scope_fn=is_local_scope_fn,
        checker=checker,
      )
      ArenaEscapeMixin.validate_return_escape(
        symbol_table,
        func_scope,
        expr_node.right,
        error_callback,
        is_local_scope_fn=is_local_scope_fn,
        checker=checker,
      )
      return

    dep_entries = ArenaEscapeMixin.collect_arena_dep_entries(
      symbol_table, expr_node, checker
    )
    moved_self_syms: set[VariableSymbol] = set()

    def _collect_rvo_syms(n: ASTNode) -> None:
      if isinstance(n, MoveNode):
        looked = symbol_table.lookup(n.name)
        if isinstance(looked, VariableSymbol):
          moved_self_syms.add(looked)
      elif isinstance(n, IdentifierNode):
        looked = symbol_table.lookup(n.name)
        if (
          isinstance(looked, VariableSymbol)
          and not looked.is_parameter
          and not looked.is_borrowed_unwrap
          and looked.name != "self"
        ):
          moved_self_syms.add(looked)

    _collect_rvo_syms(expr_node)
    for arena_name, dep_gen, sym_opt in dep_entries:
      if arena_name == _SELF_OWNED_SENTINEL:
        continue
      arena_sym = ArenaEscapeMixin.resolve_dep_symbol(
        symbol_table, arena_name, sym_opt
      )
      if isinstance(arena_sym, VariableSymbol):
        if (
          arena_sym in moved_self_syms and arena_sym.arena_generation == dep_gen
        ):
          # Returning `move st` or RVO `return st` transfers st's own Arena
          # and self-allocated fields together to the caller.
          continue
        if arena_sym.is_moved or arena_sym.arena_generation != dep_gen:
          error_callback(
            f"Cannot return reference from moved or reassigned Arena "
            f"'{arena_name}'.",
            expr_node,
          )
          continue
        if is_local_scope_fn is not None:
          is_local = is_local_scope_fn(arena_sym.scope_defined)
        else:
          is_local = (
            arena_sym.scope_defined is not None
            and ArenaEscapeMixin.is_descendant_scope(
              arena_sym.scope_defined, func_scope
            )
          )
        is_borrowed_input = arena_sym.is_parameter or (
          arena_sym.name == "self" and arena_sym.scope_defined == func_scope
        )
        if not is_borrowed_input and is_local:
          error_callback(
            f"Cannot return a reference to an object allocated in local "
            f"arena '{arena_name}'.",
            expr_node,
          )

  @staticmethod
  def validate_cross_arena_clone(
    symbol_table: SymbolTable,
    clone_node: CloneNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
  ) -> None:
    """Validates `clone` arena placement against source prototype arena."""
    if not clone_node.arena_expr:
      return
    ArenaEscapeMixin.validate_arena_mutability(
      symbol_table, clone_node.arena_expr, error_callback, checker=checker
    )
    dst = ArenaEscapeMixin._resolve_arena_target(
      symbol_table, clone_node.arena_expr
    )
    if not dst:
      return
    dst_name, dst_sym, dst_gen = dst
    src_deps = ArenaEscapeMixin.collect_arena_dep_entries(
      symbol_table, clone_node.expr, checker
    )
    for src_name, src_gen, src_sym_opt in src_deps:
      src_sym = ArenaEscapeMixin.resolve_dep_symbol(
        symbol_table, src_name, src_sym_opt
      )
      if (
        src_sym is not None
        and dst_sym is not None
        and src_sym is dst_sym
        and src_gen == dst_gen
      ):
        continue
      if (
        src_sym is None
        and dst_sym is None
        and src_name == dst_name
        and src_gen == dst_gen
      ):
        continue
      if isinstance(src_sym, VariableSymbol) and (
        src_sym.is_moved or src_sym.arena_generation != src_gen
      ):
        error_callback(
          f"Cannot clone prototype from moved or reassigned Arena "
          f"'{src_name}' into Arena '{dst_name}'."
        )
        return
      if (
        isinstance(dst_sym, VariableSymbol)
        and isinstance(src_sym, VariableSymbol)
        and ArenaEscapeMixin.symbol_outlives(dst_sym, src_sym)
      ):
        error_callback(
          f"Cannot clone prototype from shorter-lived Arena '{src_name}' "
          f"into longer-lived Arena '{dst_name}'."
        )
        return
