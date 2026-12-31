"""Arena dependency entry collection for expressions, lambdas, and match.

Extracted from `sapphire/semantics/arena_checker.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import fields as dataclass_fields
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
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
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
    deps: list[ArenaDepEntry] = []
    # Reuse yield-site arena deps recorded during Pass 4 so nested control flow
    # inside match arms does not lose arena provenance after scope exit.
    recorded_yields: dict[ASTNode, list[ArenaDepEntry]] = (
      checker.context.yield_arena_deps if checker is not None else {}
    )

    def _is_arena_expr(expr: Any) -> bool:
      if (
        isinstance(expr, CallNode)
        and isinstance(expr.callee, IdentifierNode)
        and expr.callee.name == "Arena"
      ):
        return True
      if checker is not None:
        expr_t = checker.node_types.get(expr)
        if expr_t is not None and ArenaDepsMixin.type_owns_arena(
          expr_t, symbol_table
        ):
          return True
      return False

    def _resolve_expr_deps(
      expr: Any,
      local_deps: LocalArenaDeps,
      local_arenas: LocalArenaMap,
    ) -> list[ArenaDepEntry]:
      if expr is None:
        return []
      if isinstance(expr, (IdentifierNode, MoveNode)):
        if expr.name in local_deps:
          entries = list(local_deps[expr.name])
          # Moving a local arena-owning struct converts dependencies on its own
          # current-generation arena into `_SELF_OWNED_SENTINEL` because the
          # arena moves together with the struct rather than dangling.
          if isinstance(expr, MoveNode) and expr.name in local_arenas:
            a_sym = local_arenas[expr.name]
            out: list[ArenaDepEntry] = []
            for n, g, s in entries:
              if s is a_sym and g == a_sym.arena_generation:
                out.append(ArenaDepEntry(_SELF_OWNED_SENTINEL, 0, None))
              else:
                out.append(ArenaDepEntry(n, g, s))
            return _dedup_dep_entries(out)
          return entries
        if expr.name in local_arenas:
          return []
        return ArenaDepsMixin.collect_arena_dep_entries(
          symbol_table, expr, checker
        )
      if isinstance(expr, StructInitializerNode):
        res: list[ArenaDepEntry] = []
        if expr.arena_expr is not None:
          root = ArenaDepsMixin.get_root_identifier(expr.arena_expr)
          if root is not None and root.name in local_arenas:
            a_sym = local_arenas[root.name]
            res.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
          else:
            # `_resolve_arena_target` returns `(name, sym, gen)`; construct an
            # `ArenaDepEntry` explicitly so field order cannot be swapped.
            resolved = ArenaDepsMixin._resolve_arena_target(
              symbol_table, expr.arena_expr
            )
            if resolved is not None:
              res.append(ArenaDepEntry(resolved[0], resolved[2], resolved[1]))
        for arg in expr.fields:
          res.extend(_resolve_expr_deps(arg.expr, local_deps, local_arenas))
        return _dedup_dep_entries(res)
      if isinstance(expr, CloneNode):
        res = _resolve_expr_deps(expr.expr, local_deps, local_arenas)
        if expr.arena_expr is not None:
          root = ArenaDepsMixin.get_root_identifier(expr.arena_expr)
          if root is not None and root.name in local_arenas:
            a_sym = local_arenas[root.name]
            res.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
          else:
            resolved = ArenaDepsMixin._resolve_arena_target(
              symbol_table, expr.arena_expr
            )
            if resolved is not None:
              res.append(ArenaDepEntry(resolved[0], resolved[2], resolved[1]))
        if expr.initializer_block:
          res.extend(
            ArenaDepsMixin._collect_clone_init_dep_entries(
              symbol_table, expr.initializer_block, checker
            )
          )
        return _dedup_dep_entries(res)
      if isinstance(expr, LambdaNode):
        return ArenaDepsMixin._collect_lambda_capture_dep_entries(
          symbol_table,
          expr,
          local_deps=local_deps,
          local_arena_syms=local_arenas,
        )
      if isinstance(expr, MemberAccessNode):
        return _resolve_expr_deps(expr.receiver, local_deps, local_arenas)
      if isinstance(expr, IndexExprNode):
        return _resolve_expr_deps(expr.array, local_deps, local_arenas)
      if isinstance(expr, ArrayLiteralNode):
        res = []
        for elem in expr.elements:
          res.extend(_resolve_expr_deps(elem, local_deps, local_arenas))
        return _dedup_dep_entries(res)
      if isinstance(expr, MapLiteralNode):
        res = []
        for entry in expr.entries:
          res.extend(_resolve_expr_deps(entry.key, local_deps, local_arenas))
          res.extend(_resolve_expr_deps(entry.value, local_deps, local_arenas))
        return _dedup_dep_entries(res)
      if isinstance(expr, TernaryExprNode):
        return _dedup_dep_entries(
          _resolve_expr_deps(expr.true_expr, local_deps, local_arenas)
          + _resolve_expr_deps(expr.false_expr, local_deps, local_arenas)
        )
      if isinstance(expr, BinaryOpNode):
        if expr.op == "??":
          return _dedup_dep_entries(
            _resolve_expr_deps(expr.left, local_deps, local_arenas)
            + _resolve_expr_deps(expr.right, local_deps, local_arenas)
          )
        return []
      if isinstance(expr, (CopyNode, UnaryOpNode, CastExprNode)):
        return _resolve_expr_deps(expr.expr, local_deps, local_arenas)
      if isinstance(expr, MatchExprNode):
        return ArenaDepsMixin._collect_match_arena_dep_entries(
          symbol_table,
          expr,
          checker,
          outer_local_deps=local_deps,
          outer_local_arenas=local_arenas,
        )
      if isinstance(expr, CallNode):
        if (
          isinstance(expr.callee, IdentifierNode)
          and expr.callee.name == "Arena"
        ):
          return []
        res = ArenaDepsMixin.collect_arena_dep_entries(
          symbol_table, expr, checker
        )
        if isinstance(expr.callee, MemberAccessNode):
          res.extend(
            _resolve_expr_deps(expr.callee.receiver, local_deps, local_arenas)
          )
          recv_root = ArenaDepsMixin.get_root_identifier(expr.callee.receiver)
          if recv_root is not None and recv_root.name in local_arenas:
            a_sym = local_arenas[recv_root.name]
            res.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
        else:
          res.extend(_resolve_expr_deps(expr.callee, local_deps, local_arenas))
        for arg in expr.arguments:
          res.extend(_resolve_expr_deps(arg.expr, local_deps, local_arenas))
          arg_root = ArenaDepsMixin.get_root_identifier(arg.expr)
          if (
            arg_root is not None
            and not isinstance(arg.expr, MoveNode)
            and arg_root.name in local_arenas
          ):
            a_sym = local_arenas[arg_root.name]
            res.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
        return _dedup_dep_entries(res)
      return ArenaDepsMixin.collect_arena_dep_entries(
        symbol_table, expr, checker
      )

    def walk_stmt(
      stmt: Any,
      local_deps: dict[str, list[ArenaDepEntry]],
      local_arenas: dict[str, VariableSymbol],
      arm_scope: Scope,
    ) -> None:
      if stmt is None:
        return
      if isinstance(stmt, BlockNode):
        block_deps = {k: list(v) for k, v in local_deps.items()}
        block_arenas = dict(local_arenas)
        child_scope = Scope(parent=arm_scope)
        for s in stmt.statements:
          walk_stmt(s, block_deps, block_arenas, child_scope)
        return
      if isinstance(stmt, VarDeclNode):
        for i, name in enumerate(stmt.names):
          init_expr = (
            stmt.exprs[0]
            if len(stmt.exprs) == 1
            else (stmt.exprs[i] if i < len(stmt.exprs) else None)
          )
          if init_expr is not None:
            local_deps[name] = _resolve_expr_deps(
              init_expr, local_deps, local_arenas
            )
            if _is_arena_expr(init_expr):
              synth = VariableSymbol(name, ArenaType(), is_mutable=True)
              synth.scope_defined = arm_scope
              local_arenas[name] = synth
          else:
            local_deps[name] = []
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
          rhs_deps = _resolve_expr_deps(rhs, local_deps, local_arenas)
          if isinstance(target, IdentifierNode):
            if target.name in local_deps:
              local_deps[target.name] = rhs_deps
          else:
            t_root = ArenaDepsMixin.get_root_identifier(target)
            if t_root is not None and t_root.name in local_deps:
              local_deps[t_root.name] = _dedup_dep_entries(
                local_deps[t_root.name] + rhs_deps
              )
        return
      if isinstance(stmt, ExprStmtNode):
        if isinstance(stmt.expr, CallNode) and isinstance(
          stmt.expr.callee, MemberAccessNode
        ):
          r_root = ArenaDepsMixin.get_root_identifier(stmt.expr.callee.receiver)
          if r_root is not None and r_root.name in local_deps:
            added: list[ArenaDepLike] = []
            for arg in stmt.expr.arguments:
              added.extend(
                _resolve_expr_deps(arg.expr, local_deps, local_arenas)
              )
            if added:
              local_deps[r_root.name] = _dedup_dep_entries(
                local_deps[r_root.name] + added
              )
        return
      if isinstance(stmt, IfNode):
        then_deps = {k: list(v) for k, v in local_deps.items()}
        then_arenas = dict(local_arenas)
        then_scope = Scope(parent=arm_scope)
        for b in stmt.bindings:
          b_deps = _resolve_expr_deps(b.expr, then_deps, then_arenas)
          for n in b.let_names or [b.let_name]:
            then_deps[n] = list(b_deps)
            if _is_arena_expr(b.expr):
              synth = VariableSymbol(n, ArenaType(), is_mutable=b.is_mutable)
              synth.scope_defined = then_scope
              then_arenas[n] = synth
        walk_stmt(stmt.then_block, then_deps, then_arenas, then_scope)
        walk_stmt(stmt.else_block, local_deps, local_arenas, arm_scope)
        return
      if isinstance(stmt, GuardStmtNode):
        else_deps = {k: list(v) for k, v in local_deps.items()}
        else_arenas = dict(local_arenas)
        for c in stmt.clauses:
          if c.binding is not None:
            b = c.binding
            b_deps = _resolve_expr_deps(b.expr, local_deps, local_arenas)
            for n in b.let_names or [b.let_name]:
              local_deps[n] = list(b_deps)
              if _is_arena_expr(b.expr):
                synth = VariableSymbol(n, ArenaType(), is_mutable=b.is_mutable)
                synth.scope_defined = arm_scope
                local_arenas[n] = synth
        walk_stmt(
          stmt.else_block, else_deps, else_arenas, Scope(parent=arm_scope)
        )
        return
      if isinstance(stmt, WhileNode):
        walk_stmt(stmt.block, local_deps, local_arenas, Scope(parent=arm_scope))
        return
      if isinstance(stmt, ForNode):
        loop_deps = {k: list(v) for k, v in local_deps.items()}
        loop_arenas = dict(local_arenas)
        iter_deps = _resolve_expr_deps(stmt.iterable, local_deps, local_arenas)
        if stmt.key_var:
          loop_deps[stmt.key_var] = list(iter_deps)
        if stmt.val_var:
          loop_deps[stmt.val_var] = list(iter_deps)
        walk_stmt(stmt.block, loop_deps, loop_arenas, Scope(parent=arm_scope))
        return
      if isinstance(stmt, MatchExprNode):
        deps.extend(
          ArenaDepsMixin._collect_match_arena_dep_entries(
            symbol_table,
            stmt,
            checker,
            outer_local_deps=local_deps,
            outer_local_arenas=local_arenas,
          )
        )
        return
      if isinstance(stmt, YieldNode):
        if stmt in recorded_yields:
          deps.extend(recorded_yields[stmt])
        for yexpr in stmt.expressions:
          deps.extend(_resolve_expr_deps(yexpr, local_deps, local_arenas))

    base_deps = (
      {k: list(v) for k, v in outer_local_deps.items()}
      if outer_local_deps
      else {}
    )
    base_arenas = dict(outer_local_arenas) if outer_local_arenas else {}
    for case in node.cases:
      if isinstance(case.body, BlockNode):
        walk_stmt(
          case.body,
          {k: list(v) for k, v in base_deps.items()},
          dict(base_arenas),
          Scope(parent=symbol_table.current_scope),
        )
      else:
        deps.extend(_resolve_expr_deps(case.body, base_deps, base_arenas))
    return _dedup_dep_entries(deps)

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

    # Value types that cannot transitively hold arena-allocated `proto` refs
    # can never carry an arena dependency out of scope.
    if checker is not None and not isinstance(
      node, (StructInitializerNode, CloneNode, LambdaNode)
    ):
      expr_type = checker.node_types.get(node)
      if expr_type is not None and not ArenaDepsMixin.type_can_hold_arena_ref(
        expr_type
      ):
        return []

    deps: list[ArenaDepLike] = []

    if isinstance(node, StructInitializerNode):
      if node.arena_expr:
        resolved = ArenaDepsMixin._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          deps.append((resolved[0], resolved[2], resolved[1]))
      for arg in node.fields:
        deps.extend(
          ArenaDepsMixin.collect_arena_dep_entries(
            symbol_table, arg.expr, checker
          )
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, CallNode):
      # Constructing a new Arena() does not depend on an enclosing arena.
      if (
        isinstance(node.callee, IdentifierNode) and node.callee.name == "Arena"
      ):
        return []

      ret_type = checker.node_types.get(node) if checker is not None else None
      call_res = checker.context.get_call(node) if checker is not None else None
      is_stack_ctor = bool(
        call_res is not None and call_res.is_struct_constructor
      )

      def _can_transfer(src_expr: ASTNode) -> bool:
        if checker is None or ret_type is None:
          return True
        if isinstance(src_expr, LambdaNode):
          caps = checker.context.get_closure_captures(src_expr)
          if caps is not None:
            return ArenaDepsMixin._closure_can_transfer_to_type(
              caps.captured_types,
              ret_type,
              receiver_cannot_rebind=is_stack_ctor,
              symbol_table=symbol_table,
              checker=checker,
            )
        src_t = checker.node_types.get(src_expr)
        return ArenaDepsMixin.types_can_transfer_arena_ref(
          src_t,
          ret_type,
          receiver_cannot_rebind=is_stack_ctor,
          symbol_table=symbol_table,
          checker=checker,
        )

      if isinstance(node.callee, MemberAccessNode):
        if _can_transfer(node.callee.receiver):
          deps.extend(
            ArenaDepsMixin.collect_arena_dep_entries(
              symbol_table, node.callee.receiver, checker
            )
          )
          deps.extend(
            ArenaDepsMixin.collect_arena_arg_entries(
              symbol_table, node.callee.receiver, checker
            )
          )
      else:
        collect_callee = True
        if checker is not None and ret_type is not None:
          if isinstance(node.callee, LambdaNode):
            caps = checker.context.get_closure_captures(node.callee)
            if caps is not None:
              collect_callee = ArenaDepsMixin._closure_can_transfer_to_type(
                caps.captured_types,
                ret_type,
                receiver_cannot_rebind=is_stack_ctor,
                symbol_table=symbol_table,
                checker=checker,
              )
          elif isinstance(node.callee, IdentifierNode):
            c_sym = symbol_table.lookup(node.callee.name)
            if (
              isinstance(c_sym, VariableSymbol)
              and c_sym.closure_captured_types is not None
            ):
              collect_callee = ArenaDepsMixin._closure_can_transfer_to_type(
                c_sym.closure_captured_types,
                ret_type,
                receiver_cannot_rebind=is_stack_ctor,
                symbol_table=symbol_table,
                checker=checker,
              )
        if collect_callee:
          deps.extend(
            ArenaDepsMixin.collect_arena_dep_entries(
              symbol_table, node.callee, checker
            )
          )
      for arg in node.arguments:
        if _can_transfer(arg.expr):
          deps.extend(
            ArenaDepsMixin.collect_arena_dep_entries(
              symbol_table, arg.expr, checker
            )
          )
          deps.extend(
            ArenaDepsMixin.collect_arena_arg_entries(
              symbol_table, arg.expr, checker
            )
          )
      return _dedup_dep_entries(deps)

    if isinstance(node, CloneNode):
      if checker is not None and node in checker.context.clone_self_arena_deps:
        return _dedup_dep_entries(
          list(checker.context.clone_self_arena_deps[node])
        )
      deps.extend(
        ArenaDepsMixin.collect_arena_dep_entries(
          symbol_table, node.expr, checker
        )
      )
      if node.arena_expr:
        resolved = ArenaDepsMixin._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          deps.append((resolved[0], resolved[2], resolved[1]))
      if node.initializer_block:
        deps.extend(
          ArenaDepsMixin._collect_clone_init_dep_entries(
            symbol_table, node.initializer_block, checker
          )
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, CopyNode):
      return ArenaDepsMixin.collect_arena_dep_entries(
        symbol_table, node.expr, checker
      )

    if isinstance(node, MoveNode):
      return ArenaDepsMixin._collect_symbol_arena_dep_entries(
        symbol_table, node.name, is_moved_self=True
      )

    if isinstance(node, IdentifierNode):
      is_imp_move = bool(
        checker is not None and node in checker.context.implicit_moves
      )
      return ArenaDepsMixin._collect_symbol_arena_dep_entries(
        symbol_table, node.name, is_moved_self=is_imp_move
      )

    if isinstance(node, MemberAccessNode):
      if isinstance(node.receiver, IdentifierNode):
        recv_sym = symbol_table.lookup(node.receiver.name)
        if (
          isinstance(recv_sym, VariableSymbol)
          and recv_sym.field_arena_deps is not None
          and node.member in recv_sym.field_arena_deps
        ):
          return _dedup_dep_entries(
            list(recv_sym.own_arena_entries)
            + list(recv_sym.field_arena_deps[node.member])
          )
      return ArenaDepsMixin.collect_arena_dep_entries(
        symbol_table, node.receiver, checker
      )

    if isinstance(node, IndexExprNode):
      return ArenaDepsMixin.collect_arena_dep_entries(
        symbol_table, node.array, checker
      )

    if isinstance(node, ArrayLiteralNode):
      for elem in node.elements:
        deps.extend(
          ArenaDepsMixin.collect_arena_dep_entries(symbol_table, elem, checker)
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, MapLiteralNode):
      for entry in node.entries:
        deps.extend(
          ArenaDepsMixin.collect_arena_dep_entries(
            symbol_table, entry.key, checker
          )
        )
        deps.extend(
          ArenaDepsMixin.collect_arena_dep_entries(
            symbol_table, entry.value, checker
          )
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, TernaryExprNode):
      deps.extend(
        ArenaDepsMixin.collect_arena_dep_entries(
          symbol_table, node.true_expr, checker
        )
      )
      deps.extend(
        ArenaDepsMixin.collect_arena_dep_entries(
          symbol_table, node.false_expr, checker
        )
      )
      return _dedup_dep_entries(deps)

    if isinstance(node, BinaryOpNode):
      if node.op == "??":
        deps.extend(
          ArenaDepsMixin.collect_arena_dep_entries(
            symbol_table, node.left, checker
          )
        )
        deps.extend(
          ArenaDepsMixin.collect_arena_dep_entries(
            symbol_table, node.right, checker
          )
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, (UnaryOpNode, CastExprNode)):
      return ArenaDepsMixin.collect_arena_dep_entries(
        symbol_table, node.expr, checker
      )

    if isinstance(node, MatchExprNode):
      return ArenaDepsMixin._collect_match_arena_dep_entries(
        symbol_table, node, checker
      )

    if isinstance(node, LambdaNode):
      return ArenaDepsMixin._collect_lambda_capture_dep_entries(
        symbol_table, node
      )

    return []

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

    if isinstance(node, StructInitializerNode):
      if node.arena_expr:
        resolved = ArenaDepsMixin._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          return [ArenaDepEntry(resolved[0], resolved[2], resolved[1])]
      return []

    if isinstance(node, CloneNode):
      if node.arena_expr:
        resolved = ArenaDepsMixin._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          return [ArenaDepEntry(resolved[0], resolved[2], resolved[1])]
      return ArenaDepsMixin.collect_own_arena_entries(
        symbol_table, node.expr, checker
      )

    if isinstance(node, CallNode):
      if (
        isinstance(node.callee, IdentifierNode) and node.callee.name == "Arena"
      ):
        return []
      if checker is not None:
        expr_type = checker.node_types.get(node)
        if ArenaDepsMixin._is_proto_type(expr_type):
          return ArenaDepsMixin.collect_arena_dep_entries(
            symbol_table, node, checker
          )
      return []

    if isinstance(node, (IdentifierNode, MoveNode)):
      sym = symbol_table.lookup(node.name)
      if isinstance(sym, VariableSymbol):
        if sym.own_arena_entries:
          return list(sym.own_arena_entries)
        if ArenaDepsMixin._is_proto_type(sym.symbol_type):
          return ArenaDepsMixin.get_symbol_dep_entries(sym)
      return []

    if isinstance(node, (MemberAccessNode, IndexExprNode)):
      if checker is not None:
        expr_type = checker.node_types.get(node)
        if ArenaDepsMixin._is_proto_type(expr_type):
          return ArenaDepsMixin.collect_arena_dep_entries(
            symbol_table, node, checker
          )
      return []

    if isinstance(node, CopyNode):
      # Explicit `copy` allocates an independent stack value, never hosted
      # inside the source object's arena.
      return []

    if isinstance(node, TernaryExprNode):
      return _dedup_dep_entries(
        ArenaDepsMixin.collect_own_arena_entries(
          symbol_table, node.true_expr, checker
        )
        + ArenaDepsMixin.collect_own_arena_entries(
          symbol_table, node.false_expr, checker
        )
      )

    if isinstance(node, BinaryOpNode) and node.op == "??":
      return _dedup_dep_entries(
        ArenaDepsMixin.collect_own_arena_entries(
          symbol_table, node.left, checker
        )
        + ArenaDepsMixin.collect_own_arena_entries(
          symbol_table, node.right, checker
        )
      )

    if isinstance(node, (UnaryOpNode, CastExprNode)):
      return ArenaDepsMixin.collect_own_arena_entries(
        symbol_table, node.expr, checker
      )

    return []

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
