"""Arena scope-outlives, return-escape, and cross-arena clone validation.

Extracted from `sapphire/semantics/arena_checker.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields as dataclass_fields
from typing import TYPE_CHECKING, Any, override

from sapphire.parser.ast import (
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CloneNode,
  ExprStmtNode,
  ForNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  LambdaNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  StructInitializerNode,
  TernaryExprNode,
  VarDeclNode,
)
from sapphire.semantics.symbol_table import (
  ArenaDepEntry,
  ArenaDepLike,
  StructType,
  SymbolTable,
  VariableSymbol,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import TypeCheckerProtocol

from sapphire.semantics.arena_helpers import ArenaHelpersMixin
from sapphire.semantics.arena_types import (
  _SELF_OWNED_SENTINEL,
  _dedup_dep_entries,
)
from sapphire.semantics.expr_dataflow_walker import (
  ExprDataflowWalker,
  get_lvalue_root_identifier,
)


class _ParamArenaRefWalker(ExprDataflowWalker[bool]):
  """Dataflow walker determining if an expr carries a parameter arena ref."""

  def __init__(
    self,
    symbol_table: SymbolTable,
    checker: TypeCheckerProtocol | None,
  ) -> None:
    self._symbol_table = symbol_table
    self._checker = checker

  @override
  def empty(self) -> bool:
    return False

  @override
  def merge(self, acc: bool, other: bool) -> bool:
    return acc or other

  @override
  def pre_eval(
    self, node: ASTNode, env: dict[str, bool], extra: Any
  ) -> tuple[bool, bool] | None:
    # Short-circuit on inferred type except for struct/clone/lambda literals,
    # whose outer type can be a plain value or closure while still embedding a
    # parameter-tainted arena reference inside fields or captures.
    if self._checker is not None and not isinstance(
      node, (StructInitializerNode, CloneNode, LambdaNode)
    ):
      expr_type = self._checker.node_types.get(node)
      if expr_type is not None and not ArenaEscapeMixin.type_can_hold_arena_ref(
        expr_type
      ):
        return (True, False)
    return None

  @override
  def eval_ident(
    self,
    name: str,
    *,
    is_move: bool,
    node: ASTNode,
    env: dict[str, bool],
    extra: Any,
  ) -> bool:
    sym = self._symbol_table.lookup(name)
    if isinstance(sym, VariableSymbol):
      if sym.has_param_arena_ref:
        return True
      if sym.is_parameter and ArenaEscapeMixin.type_can_hold_arena_ref(
        sym.symbol_type, is_box_check=True
      ):
        return True
    return False

  @override
  def eval_lambda(
    self, node: LambdaNode, env: dict[str, bool], extra: Any
  ) -> bool:
    tainted = {k for k, v in env.items() if v}
    return ArenaEscapeMixin._lambda_may_carry_param_arena_ref(
      self._symbol_table,
      node,
      self._checker,
      local_tainted=tainted or None,
    )

  @override
  def eval_call(
    self, node: CallNode, env: dict[str, bool], extra: Any
  ) -> bool:
    if isinstance(node.callee, IdentifierNode) and node.callee.name == "Arena":
      return False
    if isinstance(node.callee, MemberAccessNode):
      if self.eval_expr(node.callee.receiver, env, extra):
        return True
    elif self.eval_expr(node.callee, env, extra):
      return True
    return any(self.eval_expr(arg.expr, env, extra) for arg in node.arguments)

  @override
  def on_assign(
    self, target: ASTNode, rhs_val: bool, env: dict[str, bool], extra: Any
  ) -> None:
    root = get_lvalue_root_identifier(target)
    if root is not None:
      if rhs_val:
        env[root.name] = True
      elif isinstance(target, IdentifierNode):
        env[root.name] = False

  @override
  def on_return(
    self, stmt: ReturnNode, env: dict[str, bool], extra: Any, acc: bool
  ) -> bool:
    return acc or any(self.eval_expr(e, env, extra) for e in stmt.expressions)

  @override
  def on_expr_stmt(
    self, stmt: ExprStmtNode, env: dict[str, bool], extra: Any, acc: bool
  ) -> bool:
    return acc or self.eval_expr(stmt.expr, env, extra)


class ArenaEscapeMixin(ArenaHelpersMixin):
  """Validates arena lifetime containment on assignments, returns, and
  clones.
  """

  @staticmethod
  def _sym_carries_param_arena_ref(symbol_table: SymbolTable, sym: Any) -> bool:
    """Returns True if *sym* is or holds a caller-stack arena/closure param."""
    if not isinstance(sym, VariableSymbol):
      return False
    if sym.has_param_arena_ref:
      return True
    if sym.is_parameter or sym.is_consuming_param or sym.name == "self":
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
    checker: TypeCheckerProtocol | None = None,
    *,
    _local_tainted: set[str] | None = None,
  ) -> bool:
    """Returns True if *node* may carry a caller-stack arena ref from a param.
    """
    if node is None:
      return False
    walker = _ParamArenaRefWalker(symbol_table, checker)
    init_env = dict.fromkeys(_local_tainted, True) if _local_tainted else {}
    return walker.eval_expr(node, init_env)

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
      if mo_get_type is not None and not (
        CollectionChecker.is_borrowed_move_only_binding(
          checker, target_sym, expr_node
        )
      ):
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
