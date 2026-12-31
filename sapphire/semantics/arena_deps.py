"""Arena dependency entry collection for expressions, lambdas, and match.

Extracted from `sapphire/semantics/arena_checker.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import fields as dataclass_fields
from typing import Any, override

from sapphire.parser.ast import (
  ArrayLiteralNode,
  AssignmentNode,
  ASTNode,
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
  UnaryOpNode,
  VarDeclNode,
  YieldNode,
)
from sapphire.semantics.arena_types import (
  _SELF_OWNED_SENTINEL,
  ArenaTypesMixin,
  LocalArenaDeps,
  LocalArenaMap,
  _dedup_dep_entries,
  _dedup_deps,
)
from sapphire.semantics.expr_dataflow_walker import (
  ExprDataflowWalker,
  get_lvalue_root_identifier,
)
from sapphire.semantics.semantic_context import (
  TypeCheckerProtocol as _Checker,
)
from sapphire.semantics.symbol_table import (
  ArenaDepEntry,
  ArenaDepLike,
  ArenaType,
  OptionalType,
  RefType,
  Scope,
  SharedRefType,
  StructType,
  SymbolTable,
  Type,
  VariableSymbol,
)


@dataclass(slots=True)
class _ArenaWalkScope:
  """Per-block local arena bindings and synthetic scope for match arms."""

  local_arenas: dict[str, VariableSymbol]
  arm_scope: Scope


class _ArenaDepWalker(ExprDataflowWalker[list[ArenaDepEntry]]):
  """Unified expression and match-arm walker for arena dependency entries."""

  track_container_mutations = True

  def __init__(
    self, symbol_table: SymbolTable, checker: _Checker | None
  ) -> None:
    self._symbol_table = symbol_table
    self._checker = checker

  @override
  def empty(self) -> list[ArenaDepEntry]:
    return []

  @override
  def merge(
    self, acc: list[ArenaDepEntry], other: list[ArenaDepEntry]
  ) -> list[ArenaDepEntry]:
    if not other:
      return acc
    return _dedup_dep_entries(acc + other)

  @override
  def copy_value(self, val: list[ArenaDepEntry]) -> list[ArenaDepEntry]:
    return list(val)

  @override
  def snapshot_state(
    self, env: dict[str, list[ArenaDepEntry]], extra: Any
  ) -> tuple[dict[str, list[ArenaDepEntry]], _ArenaWalkScope]:
    scope: _ArenaWalkScope = extra
    return (
      {k: list(v) for k, v in env.items()},
      _ArenaWalkScope(dict(scope.local_arenas), Scope(parent=scope.arm_scope)),
    )

  def _is_arena_expr(self, expr: ASTNode) -> bool:
    if (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, IdentifierNode)
      and expr.callee.name == "Arena"
    ):
      return True
    if self._checker is not None:
      expr_t = self._checker.node_types.get(expr)
      if expr_t is not None and ArenaDepsMixin.type_owns_arena(
        expr_t, self._symbol_table
      ):
        return True
    return False

  def _resolve_arena_expr(
    self, arena_expr: ASTNode, scope: _ArenaWalkScope
  ) -> ArenaDepEntry | None:
    root = get_lvalue_root_identifier(arena_expr)
    if root is not None and root.name in scope.local_arenas:
      a_sym = scope.local_arenas[root.name]
      return ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym)
    resolved = ArenaDepsMixin._resolve_arena_target(
      self._symbol_table, arena_expr
    )
    if resolved is not None:
      return ArenaDepEntry(resolved[0], resolved[2], resolved[1])
    return None

  @override
  def pre_eval(
    self, node: ASTNode, env: dict[str, list[ArenaDepEntry]], extra: Any
  ) -> tuple[bool, list[ArenaDepEntry]] | None:
    # Value types that cannot transitively hold arena-allocated `proto` refs
    # can never carry an arena dependency out of scope.
    if self._checker is not None and not isinstance(
      node, (StructInitializerNode, CloneNode, LambdaNode)
    ):
      expr_type = self._checker.node_types.get(node)
      if expr_type is not None and not ArenaDepsMixin.type_can_hold_arena_ref(
        expr_type
      ):
        return (True, [])
    return None

  @override
  def eval_local_ident(
    self,
    name: str,
    *,
    is_move: bool,
    node: ASTNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> list[ArenaDepEntry]:
    entries = list(env[name])
    scope: _ArenaWalkScope = extra
    # Moving a local arena-owning struct converts dependencies on its own
    # current-generation arena into `_SELF_OWNED_SENTINEL` because the arena
    # moves together with the struct rather than dangling.
    if is_move and name in scope.local_arenas:
      a_sym = scope.local_arenas[name]
      out: list[ArenaDepEntry] = []
      for n, g, s in entries:
        if s is a_sym and g == a_sym.arena_generation:
          out.append(ArenaDepEntry(_SELF_OWNED_SENTINEL, 0, None))
        else:
          out.append(ArenaDepEntry(n, g, s))
      return _dedup_dep_entries(out)
    return entries

  @override
  def eval_ident(
    self,
    name: str,
    *,
    is_move: bool,
    node: ASTNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> list[ArenaDepEntry]:
    scope: _ArenaWalkScope = extra
    if name in scope.local_arenas:
      return []
    is_imp_move = is_move or bool(
      self._checker is not None and node in self._checker.context.implicit_moves
    )
    return ArenaDepsMixin._collect_symbol_arena_dep_entries(
      self._symbol_table, name, is_moved_self=is_imp_move
    )

  @override
  def eval_member(
    self,
    node: MemberAccessNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> list[ArenaDepEntry]:
    scope: _ArenaWalkScope = extra
    if (
      isinstance(node.receiver, IdentifierNode)
      and node.receiver.name not in env
      and node.receiver.name not in scope.local_arenas
    ):
      recv_sym = self._symbol_table.lookup(node.receiver.name)
      if (
        isinstance(recv_sym, VariableSymbol)
        and recv_sym.field_arena_deps is not None
        and node.member in recv_sym.field_arena_deps
      ):
        return _dedup_dep_entries(
          list(recv_sym.own_arena_entries)
          + list(recv_sym.field_arena_deps[node.member])
        )
    return self.eval_expr(node.receiver, env, extra)

  @override
  def eval_struct_init(
    self,
    node: StructInitializerNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> list[ArenaDepEntry]:
    deps: list[ArenaDepEntry] = []
    if node.arena_expr is not None:
      entry = self._resolve_arena_expr(node.arena_expr, extra)
      if entry is not None:
        deps.append(entry)
    for field_arg in node.fields:
      deps.extend(self.eval_expr(field_arg.expr, env, extra))
    return _dedup_dep_entries(deps)

  @override
  def eval_clone(
    self, node: CloneNode, env: dict[str, list[ArenaDepEntry]], extra: Any
  ) -> list[ArenaDepEntry]:
    scope: _ArenaWalkScope = extra
    if (
      not env
      and not scope.local_arenas
      and self._checker is not None
      and node in self._checker.context.clone_self_arena_deps
    ):
      return _dedup_dep_entries(
        list(self._checker.context.clone_self_arena_deps[node])
      )
    deps = self.eval_expr(node.expr, env, extra)
    if node.arena_expr is not None:
      entry = self._resolve_arena_expr(node.arena_expr, scope)
      if entry is not None:
        deps.append(entry)
    if node.initializer_block:
      deps.extend(
        ArenaDepsMixin._collect_clone_init_dep_entries(
          self._symbol_table, node.initializer_block, self._checker
        )
      )
    return _dedup_dep_entries(deps)

  @override
  def eval_lambda(
    self, node: LambdaNode, env: dict[str, list[ArenaDepEntry]], extra: Any
  ) -> list[ArenaDepEntry]:
    scope: _ArenaWalkScope = extra
    return ArenaDepsMixin._collect_lambda_capture_dep_entries(
      self._symbol_table,
      node,
      local_deps=env or None,
      local_arena_syms=scope.local_arenas or None,
    )

  def _can_transfer_call_arg(
    self, src_expr: ASTNode, ret_type: Type | None, is_stack_ctor: bool
  ) -> bool:
    if self._checker is None or ret_type is None:
      return True
    if isinstance(src_expr, LambdaNode):
      caps = self._checker.context.get_closure_captures(src_expr)
      if caps is not None:
        return ArenaDepsMixin._closure_can_transfer_to_type(
          caps.captured_types,
          ret_type,
          receiver_cannot_rebind=is_stack_ctor,
          symbol_table=self._symbol_table,
          checker=self._checker,
        )
    src_t = self._checker.node_types.get(src_expr)
    return ArenaDepsMixin.types_can_transfer_arena_ref(
      src_t,
      ret_type,
      receiver_cannot_rebind=is_stack_ctor,
      symbol_table=self._symbol_table,
      checker=self._checker,
    )

  def _can_transfer_callee(
    self, callee: ASTNode, ret_type: Type | None, is_stack_ctor: bool
  ) -> bool:
    if self._checker is None or ret_type is None:
      return True
    if isinstance(callee, LambdaNode):
      caps = self._checker.context.get_closure_captures(callee)
      if caps is not None:
        return ArenaDepsMixin._closure_can_transfer_to_type(
          caps.captured_types,
          ret_type,
          receiver_cannot_rebind=is_stack_ctor,
          symbol_table=self._symbol_table,
          checker=self._checker,
        )
    elif isinstance(callee, IdentifierNode):
      c_sym = self._symbol_table.lookup(callee.name)
      if (
        isinstance(c_sym, VariableSymbol)
        and c_sym.closure_captured_types is not None
      ):
        return ArenaDepsMixin._closure_can_transfer_to_type(
          c_sym.closure_captured_types,
          ret_type,
          receiver_cannot_rebind=is_stack_ctor,
          symbol_table=self._symbol_table,
          checker=self._checker,
        )
    return True

  @override
  def eval_call(
    self, node: CallNode, env: dict[str, list[ArenaDepEntry]], extra: Any
  ) -> list[ArenaDepEntry]:
    # Constructing a new Arena() does not depend on an enclosing arena.
    if isinstance(node.callee, IdentifierNode) and node.callee.name == "Arena":
      return []
    scope: _ArenaWalkScope = extra
    ret_type = (
      self._checker.node_types.get(node) if self._checker is not None else None
    )
    call_res = (
      self._checker.context.get_call(node)
      if self._checker is not None
      else None
    )
    is_stack_ctor = bool(
      call_res is not None and call_res.is_struct_constructor
    )
    deps: list[ArenaDepLike] = []
    if isinstance(node.callee, MemberAccessNode):
      recv = node.callee.receiver
      if self._can_transfer_call_arg(recv, ret_type, is_stack_ctor):
        deps.extend(self.eval_expr(recv, env, extra))
        deps.extend(
          ArenaDepsMixin.collect_arena_arg_entries(
            self._symbol_table, recv, self._checker
          )
        )
      recv_root = get_lvalue_root_identifier(recv)
      if recv_root is not None and recv_root.name in scope.local_arenas:
        a_sym = scope.local_arenas[recv_root.name]
        deps.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
    elif self._can_transfer_callee(node.callee, ret_type, is_stack_ctor):
      deps.extend(self.eval_expr(node.callee, env, extra))
    for arg in node.arguments:
      if self._can_transfer_call_arg(arg.expr, ret_type, is_stack_ctor):
        deps.extend(self.eval_expr(arg.expr, env, extra))
        deps.extend(
          ArenaDepsMixin.collect_arena_arg_entries(
            self._symbol_table, arg.expr, self._checker
          )
        )
      arg_root = get_lvalue_root_identifier(arg.expr)
      if (
        arg_root is not None
        and not isinstance(arg.expr, MoveNode)
        and arg_root.name in scope.local_arenas
      ):
        a_sym = scope.local_arenas[arg_root.name]
        deps.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
    return _dedup_dep_entries(deps)

  @override
  def on_bind_local(
    self,
    name: str,
    val: list[ArenaDepEntry],
    init_expr: ASTNode | None,
    *,
    is_mutable: bool,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> None:
    env[name] = list(val)
    if init_expr is not None and self._is_arena_expr(init_expr):
      scope: _ArenaWalkScope = extra
      synth = VariableSymbol(name, ArenaType(), is_mutable=is_mutable)
      synth.scope_defined = scope.arm_scope
      scope.local_arenas[name] = synth

  @override
  def on_yield(
    self,
    stmt: YieldNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
    acc: list[ArenaDepEntry],
  ) -> list[ArenaDepEntry]:
    if self._checker is not None:
      recorded = self._checker.context.yield_arena_deps.get(stmt)
      if recorded:
        acc = self.merge(acc, recorded)
    return super().on_yield(stmt, env, extra, acc)


class _OwnArenaWalker(ExprDataflowWalker[list[ArenaDepEntry]]):
  """Collects backing host arena entries for an object itself (not elements)."""

  def __init__(
    self, symbol_table: SymbolTable, checker: _Checker | None
  ) -> None:
    self._symbol_table = symbol_table
    self._checker = checker

  @override
  def empty(self) -> list[ArenaDepEntry]:
    return []

  @override
  def merge(
    self, acc: list[ArenaDepEntry], other: list[ArenaDepEntry]
  ) -> list[ArenaDepEntry]:
    if not other:
      return acc
    return _dedup_dep_entries(acc + other)

  @override
  def eval_struct_init(
    self,
    node: StructInitializerNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> list[ArenaDepEntry]:
    if node.arena_expr:
      resolved = ArenaDepsMixin._resolve_arena_target(
        self._symbol_table, node.arena_expr
      )
      if resolved:
        return [ArenaDepEntry(resolved[0], resolved[2], resolved[1])]
    return []

  @override
  def eval_clone(
    self, node: CloneNode, env: dict[str, list[ArenaDepEntry]], extra: Any
  ) -> list[ArenaDepEntry]:
    if node.arena_expr:
      resolved = ArenaDepsMixin._resolve_arena_target(
        self._symbol_table, node.arena_expr
      )
      if resolved:
        return [ArenaDepEntry(resolved[0], resolved[2], resolved[1])]
    return self.eval_expr(node.expr, env, extra)

  @override
  def eval_call(
    self, node: CallNode, env: dict[str, list[ArenaDepEntry]], extra: Any
  ) -> list[ArenaDepEntry]:
    if isinstance(node.callee, IdentifierNode) and node.callee.name == "Arena":
      return []
    if self._checker is not None:
      expr_type = self._checker.node_types.get(node)
      if ArenaDepsMixin._is_proto_type(expr_type):
        return ArenaDepsMixin.collect_arena_dep_entries(
          self._symbol_table, node, self._checker
        )
    return []

  @override
  def eval_ident(
    self,
    name: str,
    *,
    is_move: bool,
    node: ASTNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> list[ArenaDepEntry]:
    sym = self._symbol_table.lookup(name)
    if isinstance(sym, VariableSymbol):
      if sym.own_arena_entries:
        return list(sym.own_arena_entries)
      if ArenaDepsMixin._is_proto_type(sym.symbol_type):
        return ArenaDepsMixin.get_symbol_dep_entries(sym)
    return []

  @override
  def eval_member(
    self,
    node: MemberAccessNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> list[ArenaDepEntry]:
    if self._checker is not None and ArenaDepsMixin._is_proto_type(
      self._checker.node_types.get(node)
    ):
      return ArenaDepsMixin.collect_arena_dep_entries(
        self._symbol_table, node, self._checker
      )
    return []

  @override
  def eval_index(
    self, node: IndexExprNode, env: dict[str, list[ArenaDepEntry]], extra: Any
  ) -> list[ArenaDepEntry]:
    if self._checker is not None and ArenaDepsMixin._is_proto_type(
      self._checker.node_types.get(node)
    ):
      return ArenaDepsMixin.collect_arena_dep_entries(
        self._symbol_table, node, self._checker
      )
    return []

  @override
  def eval_unary(
    self,
    node: UnaryOpNode | CastExprNode | CopyNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> list[ArenaDepEntry]:
    # Explicit `copy` allocates an independent stack value, never hosted inside
    # the source object's arena.
    if isinstance(node, CopyNode):
      return []
    return self.eval_expr(node.expr, env, extra)

  @override
  def eval_array_lit(
    self,
    node: ArrayLiteralNode,
    env: dict[str, list[ArenaDepEntry]],
    extra: Any,
  ) -> list[ArenaDepEntry]:
    return []

  @override
  def eval_map_lit(
    self, node: MapLiteralNode, env: dict[str, list[ArenaDepEntry]], extra: Any
  ) -> list[ArenaDepEntry]:
    return []


class ArenaDepsMixin(ArenaTypesMixin):
  """Collects arena dependency entries across expressions and bindings."""

  @staticmethod
  def _collect_lambda_capture_dep_entries(
    symbol_table: SymbolTable,
    lambda_node: LambdaNode,
    *,
    local_deps: dict[str, list[ArenaDepEntry]] | None = None,
    local_arena_syms: dict[str, VariableSymbol] | None = None,
  ) -> list[ArenaDepEntry]:
    """Collects arena dep entries for outer variables captured in a lambda."""
    local_names: set[str] = {p.name for p in lambda_node.parameters}
    deps: list[ArenaDepLike] = []

    def _record_arena_expr(arena_expr: ASTNode | None) -> None:
      if arena_expr is None:
        return
      root = ArenaDepsMixin.get_root_identifier(arena_expr)
      if root is not None and root.name in local_names:
        return
      if (
        root is not None
        and local_arena_syms is not None
        and root.name in local_arena_syms
      ):
        a_sym = local_arena_syms[root.name]
        deps.append((a_sym.name, a_sym.arena_generation, a_sym))
        return
      resolved = ArenaDepsMixin._resolve_arena_target(symbol_table, arena_expr)
      if resolved is not None:
        deps.append((resolved[0], resolved[2], resolved[1]))

    def walk(node: Any) -> None:
      if node is None:
        return
      if isinstance(node, list):
        for item in node:
          walk(item)
        return
      if isinstance(node, BlockNode):
        saved = set(local_names)
        walk(node.statements)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, IfNode):
        saved = set(local_names)
        for b in node.bindings:
          walk(b.expr)
          for n in b.let_names or [b.let_name]:
            local_names.add(n)
        walk(node.condition)
        walk(node.then_block)
        local_names.clear()
        local_names.update(saved)
        walk(node.else_block)
        return
      if isinstance(node, GuardStmtNode):
        saved_for_else = set(local_names)
        for c in node.clauses:
          if c.binding:
            walk(c.binding.expr)
            for n in c.binding.let_names or [c.binding.let_name]:
              local_names.add(n)
          elif c.condition:
            walk(c.condition)
        after_guard = set(local_names)
        local_names.clear()
        local_names.update(saved_for_else)
        walk(node.else_block)
        local_names.clear()
        local_names.update(after_guard)
        return
      if isinstance(node, ForNode):
        walk(node.iterable)
        saved = set(local_names)
        if node.key_var:
          local_names.add(node.key_var)
        if node.val_var:
          local_names.add(node.val_var)
        walk(node.block)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, VarDeclNode):
        for e in node.exprs:
          walk(e)
        for name in node.names:
          local_names.add(name)
        return
      if isinstance(node, StructInitializerNode):
        _record_arena_expr(node.arena_expr)
        for arg in node.fields:
          walk(arg.expr)
        return
      if isinstance(node, CloneNode):
        _record_arena_expr(node.arena_expr)
        walk(node.expr)
        walk(node.initializer_block)
        return
      if isinstance(node, (IdentifierNode, MoveNode)):
        if node.name not in local_names:
          if local_deps is not None and node.name in local_deps:
            deps.extend(local_deps[node.name])
            return
          if local_arena_syms is not None and node.name in local_arena_syms:
            a_sym = local_arena_syms[node.name]
            deps.append((a_sym.name, a_sym.arena_generation, a_sym))
            return
          sym = symbol_table.lookup(node.name)
          if isinstance(sym, VariableSymbol):
            deps.extend(ArenaDepsMixin.get_symbol_dep_entries(sym))
            if ArenaDepsMixin.type_owns_arena(sym.symbol_type, symbol_table):
              owner = ArenaDepsMixin._follow_arena_owner(sym)
              deps.append((owner.name, owner.arena_generation, owner))
        return
      if isinstance(node, LambdaNode):
        # Nested lambda: check its captures avoiding its own params
        saved = set(local_names)
        for p in node.parameters:
          local_names.add(p.name)
        walk(node.body)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, ASTNode):
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)):
            walk(v)

    walk(lambda_node.body)
    return _dedup_dep_entries(deps)

  @staticmethod
  def _collect_symbol_arena_dep_entries(
    symbol_table: SymbolTable,
    name: str,
    *,
    is_moved_self: bool = False,
  ) -> list[ArenaDepEntry]:
    """Returns `(arena_name, gen, arena_sym)` dep entries for *name*.

    When *is_moved_self* is True (`move h` or implicit RVO move of `h`),
    self-owned arena entries `(h, h.arena_generation, h)` are rewritten to
    `_SELF_OWNED_SENTINEL` so nested constructors, array literals, returns,
    and global assignments transfer the arena together with its objects.
    """
    sym = symbol_table.lookup(name)
    if not isinstance(sym, VariableSymbol):
      return []
    entries = ArenaDepsMixin.get_symbol_dep_entries(sym)
    if not is_moved_self:
      return entries
    out: list[ArenaDepLike] = []
    for a_name, dep_gen, a_sym_opt in entries:
      a_sym = ArenaDepsMixin.resolve_dep_symbol(symbol_table, a_name, a_sym_opt)
      if (
        isinstance(a_sym, VariableSymbol)
        and a_sym is sym
        and dep_gen == sym.arena_generation
      ):
        out.append((_SELF_OWNED_SENTINEL, 0, None))
      else:
        out.append((a_name, dep_gen, a_sym_opt))
    return _dedup_dep_entries(out)

  @staticmethod
  def record_match_yield_arena_deps(
    checker: _Checker, yield_node: YieldNode
  ) -> None:
    """Records arena deps for a `match` arm `YieldNode` while in its active
    scope so downstream checks retain arm-local binding dependencies (SEM-9).
    """
    deps: list[ArenaDepLike] = []
    for yexpr in yield_node.expressions or []:
      deps.extend(
        ArenaDepsMixin.collect_arena_dep_entries(
          checker.symbol_table, yexpr, checker
        )
      )
    store = getattr(checker.context, "yield_arena_deps", None)
    if store is None:
      store = {}
      checker.context.yield_arena_deps = store
    store[yield_node] = _dedup_dep_entries(deps)

  @staticmethod
  def _collect_match_arena_dep_entries(
    symbol_table: SymbolTable,
    node: MatchExprNode,
    checker: _Checker | None,
    *,
    outer_local_deps: LocalArenaDeps | None = None,
    outer_local_arenas: LocalArenaMap | None = None,
  ) -> list[ArenaDepEntry]:
    """Collects arena dep entries across value-producing branches of `match`,
    preserving arm-local bindings, arm-local arenas, and `while`/`for`/`guard`
    yields.
    """
    walker = _ArenaDepWalker(symbol_table, checker)
    init_env = (
      {k: list(v) for k, v in outer_local_deps.items()}
      if outer_local_deps
      else {}
    )
    init_scope = _ArenaWalkScope(
      local_arenas=dict(outer_local_arenas) if outer_local_arenas else {},
      arm_scope=Scope(parent=symbol_table.current_scope),
    )
    return _dedup_dep_entries(walker.eval_expr(node, init_env, init_scope))

  @staticmethod
  def _collect_clone_init_dep_entries(
    symbol_table: SymbolTable,
    stmts: Sequence[ASTNode],
    checker: _Checker | None,
  ) -> list[ArenaDepEntry]:
    """Collects arena dep entries stored into `self` inside a `clone` block."""
    deps: list[ArenaDepLike] = []

    def _targets_self(expr: ASTNode) -> bool:
      root = ArenaDepsMixin.get_root_identifier(expr)
      return root is not None and root.name == "self"

    def walk(stmt: Any) -> None:
      if stmt is None:
        return
      if isinstance(stmt, list):
        for item in stmt:
          walk(item)
        return
      if isinstance(stmt, BlockNode):
        walk(stmt.statements)
      elif isinstance(stmt, IfNode):
        walk(stmt.then_block)
        walk(stmt.else_block)
      elif isinstance(stmt, ForNode):
        walk(stmt.block)
      elif isinstance(stmt, AssignmentNode):
        if any(_targets_self(t) for t in stmt.targets):
          for e in stmt.exprs:
            if not (isinstance(e, IdentifierNode) and e.name == "self"):
              deps.extend(
                ArenaDepsMixin.collect_arena_dep_entries(
                  symbol_table, e, checker
                )
              )
      elif isinstance(stmt, ExprStmtNode) and isinstance(stmt.expr, CallNode):
        call = stmt.expr
        recv_is_self = isinstance(
          call.callee, MemberAccessNode
        ) and _targets_self(call.callee.receiver)
        arg_has_self = any(_targets_self(a.expr) for a in call.arguments)
        if recv_is_self or arg_has_self:
          for arg in call.arguments:
            if not (
              isinstance(arg.expr, IdentifierNode) and arg.expr.name == "self"
            ):
              deps.extend(
                ArenaDepsMixin.collect_arena_dep_entries(
                  symbol_table, arg.expr, checker
                )
              )

    walk(stmts)
    return _dedup_dep_entries(deps)

  @staticmethod
  def _closure_can_transfer_to_type(
    captured_types: dict[str, Type],
    dst_type: Type,
    *,
    receiver_cannot_rebind: bool,
    symbol_table: SymbolTable,
    checker: _Checker,
  ) -> bool:
    """Returns True if any captured variable type in a closure can transfer
    an arena ref to *dst_type*.
    """
    return any(
      ArenaDepsMixin.types_can_transfer_arena_ref(
        cap_t,
        dst_type,
        receiver_cannot_rebind=receiver_cannot_rebind,
        symbol_table=symbol_table,
        checker=checker,
      )
      for cap_t in captured_types.values()
    )

  @staticmethod
  def collect_arena_dep_entries(
    symbol_table: SymbolTable, node: Any, checker: _Checker | None = None
  ) -> list[ArenaDepEntry]:
    """Collects `(arena_name, gen, arena_sym)` dependencies of *node*."""
    if node is None:
      return []
    scope = _ArenaWalkScope(
      local_arenas={}, arm_scope=Scope(parent=symbol_table.current_scope)
    )
    return _dedup_dep_entries(
      _ArenaDepWalker(symbol_table, checker).eval_expr(node, {}, scope)
    )

  @staticmethod
  def _is_proto_type(type_obj: Type | None) -> bool:
    """Returns True if *type_obj* (unwrapping optionals/refs) is a `proto`."""
    cur = type_obj
    while isinstance(cur, (OptionalType, RefType, SharedRefType)):
      cur = cur.base_type if isinstance(cur, OptionalType) else cur.inner_type
    return isinstance(cur, StructType) and cur.is_prototype

  @staticmethod
  def collect_own_arena_entries(
    symbol_table: SymbolTable, node: Any, checker: _Checker | None = None
  ) -> list[ArenaDepEntry]:
    """Collects backing host arena entries for the object *node* itself
    (excluding element/field-only arena refs inside stack containers).
    """
    if node is None:
      return []
    return _dedup_dep_entries(
      _OwnArenaWalker(symbol_table, checker).eval_expr(node)
    )

  @staticmethod
  def collect_arena_deps(
    symbol_table: SymbolTable,
    node: Any,
    checker: _Checker | None = None,
  ) -> list[tuple[str, int]]:
    """Collects all `(arena_name, generation)` dependencies of *node*."""
    entries = ArenaDepsMixin.collect_arena_dep_entries(
      symbol_table, node, checker
    )
    return _dedup_deps([(n, g) for n, g, _ in entries])

  @staticmethod
  def get_arena_dependency(
    symbol_table: SymbolTable, node: ASTNode
  ) -> str | None:
    """Recursively finds the primary arena variable name an expression depends
    on.
    """
    deps = ArenaDepsMixin.collect_arena_deps(symbol_table, node)
    return deps[0][0] if deps else None
