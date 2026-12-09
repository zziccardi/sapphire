"""Arena lifetime and reference-aliasing validation helper for Sapphire.

Decouples arena escape checks, mutability/reassignment generation tracking,
transitivity, LIFO scope checking, and call-site mutable reference aliasing
checks from TypeChecker.
"""

from collections.abc import Callable, Sequence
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
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LambdaNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
  VarDeclNode,
  YieldNode,
)
from sapphire.semantics.symbol_table import (
  ArenaType,
  ArrayType,
  CoroutineType,
  EnumType,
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


def _dedup_deps(deps: list[tuple[str, int]]) -> list[tuple[str, int]]:
  """Deduplicates `(arena_name, generation)` pairs while preserving order."""
  seen: set[tuple[str, int]] = set()
  out: list[tuple[str, int]] = []
  for item in deps:
    if item not in seen:
      seen.add(item)
      out.append(item)
  return out


def _dedup_dep_entries(
  entries: list[tuple[str, int, Any]],
) -> list[tuple[str, int, Any]]:
  """Deduplicates `(arena_name, generation, arena_sym)` entries preserving
  symbol identity so shadowed arenas with the same name stay distinct.
  """
  seen: set[tuple[str, int, int]] = set()
  out: list[tuple[str, int, Any]] = []
  for name, gen, sym in entries:
    key = (name, gen, id(sym) if sym is not None else 0)
    if key not in seen:
      seen.add(key)
      out.append((name, gen, sym))
  return out


class ArenaChecker:
  """Helper class for arena safety and aliasing checks."""

  @staticmethod
  def get_root_identifier(node: ASTNode) -> IdentifierNode | None:
    """Extracts the base IdentifierNode from an lvalue or projection chain."""
    cur = node
    while True:
      if isinstance(cur, IdentifierNode):
        return cur
      if isinstance(cur, MemberAccessNode):
        cur = cur.receiver
      elif isinstance(cur, IndexExprNode):
        cur = cur.array
      else:
        return None

  @staticmethod
  def _is_scalar_non_arena_type(type_obj: Type | None) -> bool:
    """Returns True if values of *type_obj* are copied scalars with no arena
    ptrs.
    """
    while isinstance(type_obj, OptionalType):
      type_obj = type_obj.base_type
    return isinstance(
      type_obj,
      (PrimitiveType, StringType, EnumType, RangeType, NoneType, ArenaType),
    )

  @staticmethod
  def type_can_hold_arena_ref(
    type_obj: Type | None,
    seen: set[str] | None = None,
    is_box_check: bool = False,
    symbol_table: SymbolTable | None = None,
    checker: Any | None = None,
  ) -> bool:
    """Returns True if values of *type_obj* can contain an arena reference."""
    if type_obj is None or isinstance(type_obj, InferredType):
      return True
    if isinstance(type_obj, GenericTypeParameter):
      return True
    if isinstance(type_obj, TraitType):
      return type_obj.is_arena_safe
    if isinstance(type_obj, FunctionType):
      if is_box_check:
        return any(
          ArenaChecker.type_can_hold_arena_ref(
            rt,
            seen,
            is_box_check=True,
            symbol_table=symbol_table,
            checker=checker,
          )
          for rt in type_obj.return_types
        )
      return True
    if isinstance(type_obj, OptionalType):
      return ArenaChecker.type_can_hold_arena_ref(
        type_obj.base_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      )
    if isinstance(type_obj, ArrayType):
      return ArenaChecker.type_can_hold_arena_ref(
        type_obj.element_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      )
    if isinstance(type_obj, MapType):
      return ArenaChecker.type_can_hold_arena_ref(
        type_obj.key_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      ) or ArenaChecker.type_can_hold_arena_ref(
        type_obj.value_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      )
    if isinstance(type_obj, CoroutineType):
      return ArenaChecker.type_can_hold_arena_ref(
        type_obj.yield_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      )
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return ArenaChecker.type_can_hold_arena_ref(
        type_obj.inner_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      )
    if isinstance(type_obj, StructType):
      if type_obj.is_prototype or not is_box_check:
        return True
      seen_set = set() if seen is None else seen
      struct_key = f"struct:{type_obj.defining_module or ''}:{type_obj.name}"
      if struct_key in seen_set:
        return False
      seen_set.add(struct_key)
      try:
        if any(
          ArenaChecker.type_can_hold_arena_ref(
            f.field_type,
            seen_set,
            is_box_check=is_box_check,
            symbol_table=symbol_table,
            checker=checker,
          )
          for f in type_obj.fields.values()
        ):
          return True
        for p_type in type_obj.parent_types:
          if ArenaChecker.type_can_hold_arena_ref(
            p_type,
            seen_set,
            is_box_check=is_box_check,
            symbol_table=symbol_table,
            checker=checker,
          ):
            return True
        if symbol_table is not None and not type_obj.parent_types:
          for p_name in type_obj.parent_names:
            p_type = symbol_table.lookup_type(p_name)
            if isinstance(
              p_type, StructType
            ) and ArenaChecker.type_can_hold_arena_ref(
              p_type,
              seen_set,
              is_box_check=is_box_check,
              symbol_table=symbol_table,
              checker=checker,
            ):
              return True
        return False
      finally:
        seen_set.remove(struct_key)
    return False

  @staticmethod
  def type_contains_proto(
    type_obj: Type | None,
    seen: set[str] | None = None,
  ) -> bool:
    """Returns True if *type_obj* directly or transitively contains a proto."""
    if type_obj is None or isinstance(type_obj, InferredType):
      return False
    if isinstance(type_obj, FunctionType):
      return any(
        ArenaChecker.type_contains_proto(rt, seen)
        for rt in type_obj.return_types
      )
    if isinstance(type_obj, OptionalType):
      return ArenaChecker.type_contains_proto(type_obj.base_type, seen)
    if isinstance(type_obj, ArrayType):
      return ArenaChecker.type_contains_proto(type_obj.element_type, seen)
    if isinstance(type_obj, MapType):
      return ArenaChecker.type_contains_proto(
        type_obj.key_type, seen
      ) or ArenaChecker.type_contains_proto(type_obj.value_type, seen)
    if isinstance(type_obj, CoroutineType):
      return ArenaChecker.type_contains_proto(type_obj.yield_type, seen)
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return ArenaChecker.type_contains_proto(type_obj.inner_type, seen)
    if isinstance(type_obj, StructType):
      if type_obj.is_prototype:
        return True
      seen_set = set() if seen is None else seen
      if type_obj.name in seen_set:
        return False
      seen_set.add(type_obj.name)
      try:
        return any(
          ArenaChecker.type_contains_proto(f.field_type, seen_set)
          for f in type_obj.fields.values()
        )
      finally:
        seen_set.remove(type_obj.name)
    return False

  @staticmethod
  def type_owns_arena(
    type_obj: Type | None,
    symbol_table: SymbolTable | None = None,
    seen: set[str] | None = None,
  ) -> bool:
    """Returns True if *type_obj* is an Arena or transitively owns an Arena."""
    if type_obj is None:
      return False
    if isinstance(type_obj, ArenaType):
      return True
    if isinstance(type_obj, OptionalType):
      return ArenaChecker.type_owns_arena(
        type_obj.base_type, symbol_table, seen
      )
    if isinstance(type_obj, ArrayType):
      return ArenaChecker.type_owns_arena(
        type_obj.element_type, symbol_table, seen
      )
    if isinstance(type_obj, MapType):
      return ArenaChecker.type_owns_arena(
        type_obj.key_type, symbol_table, seen
      ) or ArenaChecker.type_owns_arena(
        type_obj.value_type, symbol_table, seen
      )
    if isinstance(type_obj, (RefType, SharedRefType)):
      return ArenaChecker.type_owns_arena(
        type_obj.inner_type, symbol_table, seen
      )
    if isinstance(type_obj, StructType):
      if type_obj.is_prototype:
        return False
      seen_set = set() if seen is None else seen
      key = f"owns_arena:{type_obj.defining_module or ''}:{type_obj.name}"
      if key in seen_set:
        return False
      seen_set.add(key)
      try:
        if any(
          ArenaChecker.type_owns_arena(f.field_type, symbol_table, seen_set)
          for f in type_obj.fields.values()
        ):
          return True
        for p_type in type_obj.parent_types:
          if ArenaChecker.type_owns_arena(p_type, symbol_table, seen_set):
            return True
        if symbol_table is not None and not type_obj.parent_types:
          for p_name in type_obj.parent_names:
            p_type = symbol_table.lookup_type(p_name)
            if isinstance(p_type, StructType) and ArenaChecker.type_owns_arena(
              p_type, symbol_table, seen_set
            ):
              return True
        return False
      finally:
        seen_set.remove(key)
    return False

  @staticmethod
  def resolve_dep_symbol(
    symbol_table: SymbolTable,
    arena_name: str,
    arena_sym: Any,
  ) -> VariableSymbol | None:
    """Resolves a dependency's VariableSymbol, preferring stored identity."""
    if isinstance(arena_sym, VariableSymbol):
      return arena_sym
    sym = symbol_table.lookup(arena_name)
    return sym if isinstance(sym, VariableSymbol) else None

  @staticmethod
  def get_symbol_dep_entries(
    sym: VariableSymbol,
  ) -> list[tuple[str, int, Any]]:
    """Returns `(arena_name, gen, arena_sym)` entries for *sym*."""
    if sym.arena_dep_entries:
      return list(sym.arena_dep_entries)
    if sym.arena_dep_records:
      return [(n, g, None) for n, g in sym.arena_dep_records]
    if sym.arena_dependency:
      return [(sym.arena_dependency, 0, None)]
    return []

  @staticmethod
  def _resolve_arena_target(
    symbol_table: SymbolTable, arena_expr: ASTNode
  ) -> tuple[str, VariableSymbol | None, int] | None:
    """Resolves `(owner_name, symbol, generation)` for an `in <arena>` expr."""
    if isinstance(arena_expr, IdentifierNode):
      sym = symbol_table.lookup(arena_expr.name)
      if isinstance(sym, VariableSymbol):
        return (sym.name, sym, sym.arena_generation)
      return (arena_expr.name, None, 0)
    if isinstance(arena_expr, MemberAccessNode):
      root = ArenaChecker.get_root_identifier(arena_expr)
      if root is not None:
        sym = symbol_table.lookup(root.name)
        if isinstance(sym, VariableSymbol):
          return (sym.name, sym, sym.arena_generation)
        return (root.name, None, 0)
    return None

  @staticmethod
  def collect_arena_arg_entries(
    symbol_table: SymbolTable, expr: Any, checker: Any = None
  ) -> list[tuple[str, int, Any]]:
    """Extracts arena owner entries when *expr* is or owns an `Arena`."""
    if expr is None or isinstance(expr, MoveNode):
      return []
    if isinstance(expr, TernaryExprNode):
      return _dedup_dep_entries(
        ArenaChecker.collect_arena_arg_entries(
          symbol_table, expr.true_expr, checker
        )
        + ArenaChecker.collect_arena_arg_entries(
          symbol_table, expr.false_expr, checker
        )
      )
    if isinstance(expr, BinaryOpNode) and expr.op == "??":
      return _dedup_dep_entries(
        ArenaChecker.collect_arena_arg_entries(symbol_table, expr.left, checker)
        + ArenaChecker.collect_arena_arg_entries(
          symbol_table, expr.right, checker
        )
      )
    expr_type: Type | None = None
    if checker is not None:
      expr_type = checker.node_types.get(expr)
    if expr_type is None and isinstance(expr, IdentifierNode):
      sym = symbol_table.lookup(expr.name)
      if isinstance(sym, VariableSymbol):
        expr_type = sym.symbol_type
    if expr_type is None or not ArenaChecker.type_owns_arena(
      expr_type, symbol_table
    ):
      return []
    resolved = ArenaChecker._resolve_arena_target(symbol_table, expr)
    if resolved is not None:
      return [(resolved[0], resolved[2], resolved[1])]
    return []

  @staticmethod
  def validate_arena_mutability(
    symbol_table: SymbolTable,
    arena_expr: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
  ) -> None:
    """Enforces that `in <arena>` targets a mutable, non-moved Arena."""
    if isinstance(arena_expr, MoveNode):
      error_callback(f"Cannot allocate into moved Arena '{arena_expr.name}'.")
      return
    if checker is not None and checker.has_shared_ref_base(arena_expr):
      error_callback(
        "Cannot allocate into Arena through deeply immutable 'SharedRef'."
      )
      return
    if isinstance(arena_expr, IdentifierNode):
      sym = symbol_table.lookup(arena_expr.name)
      if isinstance(sym, VariableSymbol):
        if sym.is_moved:
          error_callback(f"Cannot allocate into moved Arena '{sym.name}'.")
        elif not sym.is_mutable:
          error_callback(
            f"Cannot allocate into immutable Arena '{sym.name}'; "
            f"declare it with 'var'."
          )
      return
    if isinstance(arena_expr, MemberAccessNode):
      root = ArenaChecker.get_root_identifier(arena_expr)
      if root is None:
        error_callback(
          "Arena allocation target must be a mutable 'var' Arena variable, "
          "not a temporary expression."
        )
        return
      root_sym = symbol_table.lookup(root.name)
      if isinstance(root_sym, VariableSymbol):
        if root_sym.is_moved:
          error_callback(
            f"Cannot allocate into moved Arena owner '{root_sym.name}'."
          )
          return
        if not root_sym.is_mutable:
          error_callback(
            f"Cannot allocate into Arena through immutable binding "
            f"'{root_sym.name}'; declare it or its method with 'var'."
          )
          return
      if checker is not None:
        curr: Any = arena_expr
        while curr is not None:
          if isinstance(curr, MemberAccessNode):
            recv_type = checker.node_types.get(curr.receiver)
            if isinstance(recv_type, OptionalType):
              recv_type = recv_type.base_type
            if isinstance(recv_type, RefType):
              recv_type = recv_type.inner_type
            if isinstance(recv_type, StructType):
              field = recv_type.fields.get(curr.member)
              if field and not field.is_mutable:
                error_callback(
                  f"Cannot allocate into immutable Arena field "
                  f"'{curr.member}'; declare it with 'var'."
                )
                return
            curr = curr.receiver
          elif isinstance(curr, IndexExprNode):
            curr = curr.array
          else:
            break
      return
    error_callback(
      "Arena allocation target must be a mutable 'var' Arena variable, "
      "not a temporary expression."
    )

  @staticmethod
  def _collect_lambda_capture_dep_entries(
    symbol_table: SymbolTable, lambda_node: LambdaNode
  ) -> list[tuple[str, int, Any]]:
    """Collects arena dep entries for outer variables captured in a lambda."""
    local_names: set[str] = {p.name for p in lambda_node.parameters}
    deps: list[tuple[str, int, Any]] = []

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
      if isinstance(node, (IdentifierNode, MoveNode)):
        if node.name not in local_names:
          sym = symbol_table.lookup(node.name)
          if isinstance(sym, VariableSymbol):
            deps.extend(ArenaChecker.get_symbol_dep_entries(sym))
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
    symbol_table: SymbolTable, name: str
  ) -> list[tuple[str, int, Any]]:
    """Returns `(arena_name, gen, arena_sym)` dep entries for *name*."""
    sym = symbol_table.lookup(name)
    if isinstance(sym, VariableSymbol):
      return ArenaChecker.get_symbol_dep_entries(sym)
    return []

  @staticmethod
  def _collect_match_arena_dep_entries(
    symbol_table: SymbolTable, node: MatchExprNode, checker: Any
  ) -> list[tuple[str, int, Any]]:
    """Collects arena dep entries across all branches of a `match` expr."""
    deps: list[tuple[str, int, Any]] = []

    def walk_stmt(stmt: Any) -> None:
      if stmt is None:
        return
      if isinstance(stmt, BlockNode):
        for s in stmt.statements:
          walk_stmt(s)
      elif isinstance(stmt, IfNode):
        walk_stmt(stmt.then_block)
        walk_stmt(stmt.else_block)
      elif isinstance(stmt, YieldNode):
        for yexpr in stmt.expressions:
          deps.extend(
            ArenaChecker.collect_arena_dep_entries(symbol_table, yexpr, checker)
          )
      elif isinstance(stmt, ReturnNode):
        for rexpr in stmt.expressions:
          deps.extend(
            ArenaChecker.collect_arena_dep_entries(symbol_table, rexpr, checker)
          )
      elif isinstance(stmt, ExprStmtNode):
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
            symbol_table, stmt.expr, checker
          )
        )

    for case in node.cases:
      if isinstance(case.body, BlockNode):
        walk_stmt(case.body)
      else:
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
            symbol_table, case.body, checker
          )
        )
    return _dedup_dep_entries(deps)

  @staticmethod
  def _collect_clone_init_dep_entries(
    symbol_table: SymbolTable, stmts: Sequence[ASTNode], checker: Any
  ) -> list[tuple[str, int, Any]]:
    """Collects arena dep entries stored via statements in a `clone` block."""
    deps: list[tuple[str, int, Any]] = []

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
        for e in stmt.exprs:
          if not (isinstance(e, IdentifierNode) and e.name == "self"):
            deps.extend(
              ArenaChecker.collect_arena_dep_entries(symbol_table, e, checker)
            )
      elif isinstance(stmt, ExprStmtNode):
        if isinstance(stmt.expr, CallNode):
          for arg in stmt.expr.arguments:
            if not (
              isinstance(arg.expr, IdentifierNode) and arg.expr.name == "self"
            ):
              deps.extend(
                ArenaChecker.collect_arena_dep_entries(
                  symbol_table, arg.expr, checker
                )
              )

    walk(stmts)
    return _dedup_dep_entries(deps)

  @staticmethod
  def collect_arena_dep_entries(
    symbol_table: SymbolTable, node: Any, checker: Any = None
  ) -> list[tuple[str, int, Any]]:
    """Collects `(arena_name, gen, arena_sym)` dependencies of *node*."""
    if node is None:
      return []

    # Value types that cannot transitively hold arena-allocated `proto` refs
    # can never carry an arena dependency out of scope.
    if checker is not None and not isinstance(
      node, (StructInitializerNode, CloneNode, LambdaNode)
    ):
      expr_type = checker.node_types.get(node)
      if expr_type is not None and not ArenaChecker.type_can_hold_arena_ref(
        expr_type
      ):
        return []

    deps: list[tuple[str, int, Any]] = []

    if isinstance(node, StructInitializerNode):
      if node.arena_expr:
        resolved = ArenaChecker._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          deps.append((resolved[0], resolved[2], resolved[1]))
      for arg in node.fields:
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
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
      if node.arena_expr:
        resolved = ArenaChecker._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          deps.append((resolved[0], resolved[2], resolved[1]))
      if isinstance(node.callee, MemberAccessNode):
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
            symbol_table, node.callee.receiver, checker
          )
        )
        deps.extend(
          ArenaChecker.collect_arena_arg_entries(
            symbol_table, node.callee.receiver, checker
          )
        )
      else:
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
            symbol_table, node.callee, checker
          )
        )
      for arg in node.arguments:
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
            symbol_table, arg.expr, checker
          )
        )
        deps.extend(
          ArenaChecker.collect_arena_arg_entries(
            symbol_table, arg.expr, checker
          )
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, CloneNode):
      deps.extend(
        ArenaChecker.collect_arena_dep_entries(symbol_table, node.expr, checker)
      )
      if node.arena_expr:
        resolved = ArenaChecker._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          deps.append((resolved[0], resolved[2], resolved[1]))
      if node.initializer_block:
        deps.extend(
          ArenaChecker._collect_clone_init_dep_entries(
            symbol_table, node.initializer_block, checker
          )
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, CopyNode):
      return ArenaChecker.collect_arena_dep_entries(
        symbol_table, node.expr, checker
      )

    if isinstance(node, (IdentifierNode, MoveNode)):
      return ArenaChecker._collect_symbol_arena_dep_entries(
        symbol_table, node.name
      )

    if isinstance(node, MemberAccessNode):
      return ArenaChecker.collect_arena_dep_entries(
        symbol_table, node.receiver, checker
      )

    if isinstance(node, IndexExprNode):
      return ArenaChecker.collect_arena_dep_entries(
        symbol_table, node.array, checker
      )

    if isinstance(node, ArrayLiteralNode):
      for elem in node.elements:
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(symbol_table, elem, checker)
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, MapLiteralNode):
      for entry in node.entries:
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
            symbol_table, entry.key, checker
          )
        )
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
            symbol_table, entry.value, checker
          )
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, TernaryExprNode):
      deps.extend(
        ArenaChecker.collect_arena_dep_entries(
          symbol_table, node.true_expr, checker
        )
      )
      deps.extend(
        ArenaChecker.collect_arena_dep_entries(
          symbol_table, node.false_expr, checker
        )
      )
      return _dedup_dep_entries(deps)

    if isinstance(node, BinaryOpNode):
      if node.op == "??":
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
            symbol_table, node.left, checker
          )
        )
        deps.extend(
          ArenaChecker.collect_arena_dep_entries(
            symbol_table, node.right, checker
          )
        )
      return _dedup_dep_entries(deps)

    if isinstance(node, (UnaryOpNode, CastExprNode)):
      return ArenaChecker.collect_arena_dep_entries(
        symbol_table, node.expr, checker
      )

    if isinstance(node, MatchExprNode):
      return ArenaChecker._collect_match_arena_dep_entries(
        symbol_table, node, checker
      )

    if isinstance(node, LambdaNode):
      return ArenaChecker._collect_lambda_capture_dep_entries(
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
    symbol_table: SymbolTable, node: Any, checker: Any = None
  ) -> list[tuple[str, int, Any]]:
    """Collects backing host arena entries for the object *node* itself
    (excluding element/field-only arena refs inside stack containers).
    """
    if node is None:
      return []

    if isinstance(node, StructInitializerNode):
      if node.arena_expr:
        resolved = ArenaChecker._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          return [(resolved[0], resolved[2], resolved[1])]
      return []

    if isinstance(node, CloneNode):
      if node.arena_expr:
        resolved = ArenaChecker._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          return [(resolved[0], resolved[2], resolved[1])]
      return ArenaChecker.collect_own_arena_entries(
        symbol_table, node.expr, checker
      )

    if isinstance(node, CallNode):
      if (
        isinstance(node.callee, IdentifierNode) and node.callee.name == "Arena"
      ):
        return []
      if node.arena_expr:
        resolved = ArenaChecker._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          return [(resolved[0], resolved[2], resolved[1])]
      if checker is not None:
        expr_type = checker.node_types.get(node)
        if ArenaChecker._is_proto_type(expr_type):
          return ArenaChecker.collect_arena_dep_entries(
            symbol_table, node, checker
          )
      return []

    if isinstance(node, (IdentifierNode, MoveNode)):
      sym = symbol_table.lookup(node.name)
      if isinstance(sym, VariableSymbol):
        if sym.own_arena_entries:
          return list(sym.own_arena_entries)
        if ArenaChecker._is_proto_type(sym.symbol_type):
          return ArenaChecker.get_symbol_dep_entries(sym)
      return []

    if isinstance(node, (MemberAccessNode, IndexExprNode)):
      if checker is not None:
        expr_type = checker.node_types.get(node)
        if ArenaChecker._is_proto_type(expr_type):
          return ArenaChecker.collect_arena_dep_entries(
            symbol_table, node, checker
          )
      return []

    if isinstance(node, CopyNode):
      return ArenaChecker.collect_own_arena_entries(
        symbol_table, node.expr, checker
      )

    if isinstance(node, TernaryExprNode):
      return _dedup_dep_entries(
        ArenaChecker.collect_own_arena_entries(
          symbol_table, node.true_expr, checker
        )
        + ArenaChecker.collect_own_arena_entries(
          symbol_table, node.false_expr, checker
        )
      )

    if isinstance(node, BinaryOpNode) and node.op == "??":
      return _dedup_dep_entries(
        ArenaChecker.collect_own_arena_entries(symbol_table, node.left, checker)
        + ArenaChecker.collect_own_arena_entries(
          symbol_table, node.right, checker
        )
      )

    if isinstance(node, (UnaryOpNode, CastExprNode)):
      return ArenaChecker.collect_own_arena_entries(
        symbol_table, node.expr, checker
      )

    return []

  @staticmethod
  def collect_arena_deps(
    symbol_table: SymbolTable, node: Any, checker: Any = None
  ) -> list[tuple[str, int]]:
    """Collects all `(arena_name, generation)` dependencies of *node*."""
    entries = ArenaChecker.collect_arena_dep_entries(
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
    deps = ArenaChecker.collect_arena_deps(symbol_table, node)
    return deps[0][0] if deps else None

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
    target_sym: VariableSymbol, arena_sym: VariableSymbol
  ) -> bool:
    """Returns True if *target_sym* will be destroyed AFTER *arena_sym*."""
    if not target_sym.scope_defined or not arena_sym.scope_defined:
      return False
    if arena_sym.scope_defined == target_sym.scope_defined:
      target_is_input = target_sym.is_parameter or target_sym.name == "self"
      arena_is_input = arena_sym.is_parameter or arena_sym.name == "self"
      if target_is_input and arena_is_input:
        return False
      return 0 < target_sym.decl_order < arena_sym.decl_order
    return ArenaChecker.is_descendant_scope(
      arena_sym.scope_defined, target_sym.scope_defined
    )

  @staticmethod
  def _merge_symbol_deps(
    target_sym: VariableSymbol,
    entries: list[tuple[str, int, Any]],
    replace: bool,
    own_entries: list[tuple[str, int, Any]] | None = None,
  ) -> None:
    """Updates `target_sym` arena dep entries, legacy records, and own entries.
    """
    if replace:
      target_sym.arena_dep_entries = _dedup_dep_entries(list(entries))
    else:
      existing = ArenaChecker.get_symbol_dep_entries(target_sym)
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
  def _expr_may_carry_param_arena_ref(
    symbol_table: SymbolTable, node: Any, checker: Any = None
  ) -> bool:
    """Returns True if *node* may carry a caller-stack arena ref from a param.
    """
    if node is None:
      return False

    if checker is not None and not isinstance(
      node, (StructInitializerNode, CloneNode, LambdaNode)
    ):
      expr_type = checker.node_types.get(node)
      if expr_type is not None and not ArenaChecker.type_can_hold_arena_ref(
        expr_type, is_box_check=True
      ):
        return False

    if isinstance(node, (IdentifierNode, MoveNode)):
      sym = symbol_table.lookup(node.name)
      if isinstance(sym, VariableSymbol):
        if sym.has_param_arena_ref:
          return True
        if sym.is_parameter and ArenaChecker.type_can_hold_arena_ref(
          sym.symbol_type, is_box_check=True
        ):
          return True
      return False

    if isinstance(node, StructInitializerNode):
      return any(
        ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, arg.expr, checker
        )
        for arg in node.fields
      )

    if isinstance(node, CallNode):
      if (
        isinstance(node.callee, IdentifierNode) and node.callee.name == "Arena"
      ):
        return False
      if isinstance(node.callee, MemberAccessNode):
        if ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, node.callee.receiver, checker
        ):
          return True
      elif ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.callee, checker
      ):
        return True
      return any(
        ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, arg.expr, checker
        )
        for arg in node.arguments
      )

    if isinstance(node, (CloneNode, CopyNode)):
      return ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.expr, checker
      )

    if isinstance(node, MemberAccessNode):
      return ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.receiver, checker
      )

    if isinstance(node, IndexExprNode):
      return ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.array, checker
      )

    if isinstance(node, ArrayLiteralNode):
      return any(
        ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, elem, checker
        )
        for elem in node.elements
      )

    if isinstance(node, MapLiteralNode):
      return any(
        ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, entry.key, checker
        )
        or ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, entry.value, checker
        )
        for entry in node.entries
      )

    if isinstance(node, TernaryExprNode):
      return ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.true_expr, checker
      ) or ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.false_expr, checker
      )

    if isinstance(node, BinaryOpNode):
      if node.op == "??":
        return ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, node.left, checker
        ) or ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, node.right, checker
        )
      return False

    if isinstance(node, (UnaryOpNode, CastExprNode)):
      return ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.expr, checker
      )

    if isinstance(node, MatchExprNode):
      for case in node.cases:
        if isinstance(case.body, BlockNode):
          for stmt in case.body.statements:
            if isinstance(stmt, YieldNode):
              if any(
                ArenaChecker._expr_may_carry_param_arena_ref(
                  symbol_table, ye, checker
                )
                for ye in stmt.expressions
              ):
                return True
            elif isinstance(stmt, ReturnNode):
              if any(
                ArenaChecker._expr_may_carry_param_arena_ref(
                  symbol_table, re, checker
                )
                for re in stmt.expressions
              ):
                return True
            elif isinstance(stmt, ExprStmtNode):
              if ArenaChecker._expr_may_carry_param_arena_ref(
                symbol_table, stmt.expr, checker
              ):
                return True
        elif ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, case.body, checker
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
      return ArenaChecker.type_has_destructor(
        type_obj.base_type, symbol_table, seen
      )
    if isinstance(type_obj, ArrayType):
      return ArenaChecker.type_has_destructor(
        type_obj.element_type, symbol_table, seen
      )
    if isinstance(type_obj, MapType):
      return ArenaChecker.type_has_destructor(
        type_obj.key_type, symbol_table, seen
      ) or ArenaChecker.type_has_destructor(
        type_obj.value_type, symbol_table, seen
      )
    if isinstance(type_obj, (RefType, SharedRefType)):
      return ArenaChecker.type_has_destructor(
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
          ArenaChecker.type_has_destructor(
            f.field_type, symbol_table, seen_set
          )
          for f in type_obj.fields.values()
        )
      finally:
        seen_set.remove(key)
    return False

  @staticmethod
  def validate_arena_escape(
    symbol_table: SymbolTable,
    target_sym: VariableSymbol,
    expr_node: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
    is_partial_mutation: bool = False,
  ) -> None:
    """Checks for arena escape when binding/assigning expr_node into target_sym.
    """
    if not ArenaChecker.type_can_hold_arena_ref(target_sym.symbol_type):
      if not is_partial_mutation:
        ArenaChecker._merge_symbol_deps(
          target_sym, [], replace=True, own_entries=[]
        )
        target_sym.has_param_arena_ref = False
      return

    has_param_ref = ArenaChecker._expr_may_carry_param_arena_ref(
      symbol_table, expr_node, checker
    )

    # Module-level globals outlive all local/caller stack arenas; reject storing
    # any explicit proto value or value carrying a borrowed parameter that may
    # hold a caller-stack arena reference (including behind a trait).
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
      if has_param_ref or (
        expr_type is not None and ArenaChecker.type_contains_proto(expr_type)
      ):
        error_callback(
          f"Cannot store arena-referencing value of type '{expr_type}' "
          f"into module-level global '{target_sym.name}'."
        )
        return

    dep_entries = ArenaChecker.collect_arena_dep_entries(
      symbol_table, expr_node, checker
    )
    moved_self_sym: VariableSymbol | None = None
    if isinstance(expr_node, MoveNode):
      looked = symbol_table.lookup(expr_node.name)
      if isinstance(looked, VariableSymbol):
        moved_self_sym = looked
    propagated_deps: list[tuple[str, int, Any]] = []
    for arena_name, dep_gen, sym_opt in dep_entries:
      arena_sym = ArenaChecker.resolve_dep_symbol(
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
        elif target_sym is not arena_sym and ArenaChecker.symbol_outlives(
          target_sym, arena_sym
        ):
          if arena_sym.scope_defined == target_sym.scope_defined:
            if ArenaChecker.type_has_destructor(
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

    own_arg: list[tuple[str, int, Any]] | None = None
    if not is_partial_mutation:
      own_raw = ArenaChecker.collect_own_arena_entries(
        symbol_table, expr_node, checker
      )
      propagated_own: list[tuple[str, int, Any]] = []
      for arena_name, dep_gen, sym_opt in own_raw:
        arena_sym = ArenaChecker.resolve_dep_symbol(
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

    replace = not is_partial_mutation
    ArenaChecker._merge_symbol_deps(
      target_sym,
      _dedup_dep_entries(propagated_deps),
      replace=replace,
      own_entries=own_arg,
    )
    if replace:
      target_sym.has_param_arena_ref = has_param_ref
    elif has_param_ref:
      target_sym.has_param_arena_ref = True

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
      expr_type = checker.node_types.get(expr_node)
      if expr_type is not None and not ArenaChecker.type_can_hold_arena_ref(
        expr_type
      ):
        return

    dep_entries = ArenaChecker.collect_arena_dep_entries(
      symbol_table, expr_node, checker
    )
    moved_self_sym: VariableSymbol | None = None
    if isinstance(expr_node, MoveNode):
      looked = symbol_table.lookup(expr_node.name)
      if isinstance(looked, VariableSymbol):
        moved_self_sym = looked
    for arena_name, dep_gen, sym_opt in dep_entries:
      arena_sym = ArenaChecker.resolve_dep_symbol(
        symbol_table, arena_name, sym_opt
      )
      if isinstance(arena_sym, VariableSymbol):
        if (
          moved_self_sym is not None
          and arena_sym is moved_self_sym
          and arena_sym.arena_generation == dep_gen
        ):
          # Returning `move st` transfers st's own Arena and self-allocated
          # fields together to the caller.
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
            and ArenaChecker.is_descendant_scope(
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
    ArenaChecker.validate_arena_mutability(
      symbol_table, clone_node.arena_expr, error_callback, checker=checker
    )
    dst = ArenaChecker._resolve_arena_target(
      symbol_table, clone_node.arena_expr
    )
    if not dst:
      return
    dst_name, dst_sym, dst_gen = dst
    src_deps = ArenaChecker.collect_arena_dep_entries(
      symbol_table, clone_node.expr, checker
    )
    for src_name, src_gen, src_sym_opt in src_deps:
      src_sym = ArenaChecker.resolve_dep_symbol(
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
        and ArenaChecker.symbol_outlives(dst_sym, src_sym)
      ):
        error_callback(
          f"Cannot clone prototype from shorter-lived Arena '{src_name}' "
          f"into longer-lived Arena '{dst_name}'."
        )
        return

  @staticmethod
  def collect_stack_borrow_symbols(
    symbol_table: SymbolTable, node: Any, checker: Any = None
  ) -> set[str]:
    from sapphire.semantics.borrow_checker import BorrowChecker

    return BorrowChecker.collect_stack_borrow_symbols(
      symbol_table, node, checker
    )

  @staticmethod
  def validate_stack_borrow_escape(
    symbol_table: SymbolTable,
    target_sym: VariableSymbol,
    expr_node: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.validate_stack_borrow_escape(
      symbol_table, target_sym, expr_node, error_callback, checker
    )

  @staticmethod
  def validate_stack_borrow_return_escape(
    symbol_table: SymbolTable,
    func_scope: Any,
    expr_node: ASTNode,
    error_callback: Callable[[str, ASTNode], None],
    checker: Any = None,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.validate_stack_borrow_return_escape(
      symbol_table, func_scope, expr_node, error_callback, checker
    )

  @staticmethod
  def validate_heap_box_escape(
    symbol_table: SymbolTable,
    box_name: str,
    arg_expr: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.validate_heap_box_escape(
      symbol_table, box_name, arg_expr, error_callback, checker
    )

  @staticmethod
  def check_use_validity(
    symbol_table: SymbolTable,
    sym: VariableSymbol,
    error_callback: Callable[[str], None],
  ) -> bool:
    from sapphire.semantics.borrow_checker import BorrowChecker

    return BorrowChecker.check_use_validity(symbol_table, sym, error_callback)

  @staticmethod
  def validate_container_mutation(
    checker: Any,
    receiver_expr: ASTNode,
    value_exprs: list[ASTNode],
    error_node: ASTNode | None = None,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.validate_container_mutation(
      checker, receiver_expr, value_exprs, error_node
    )

  @staticmethod
  def check_call_var_sink_escape(
    checker: Any,
    node: CallNode,
    signature: FunctionType,
    is_constructor: bool = False,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.check_call_var_sink_escape(
      checker, node, signature, is_constructor
    )

  @staticmethod
  def get_lvalue_path(
    symbol_table: SymbolTable, node: ASTNode
  ) -> tuple[str, list[str]] | None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    return BorrowChecker.get_lvalue_path(symbol_table, node)

  @staticmethod
  def is_reference_type(type_obj: Type) -> bool:
    from sapphire.semantics.borrow_checker import BorrowChecker

    return BorrowChecker.is_reference_type(type_obj)

  @staticmethod
  def check_aliasing(
    checker: Any,
    node: CallNode,
    signature: FunctionType,
    is_constructor: bool = False,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.check_aliasing(checker, node, signature, is_constructor)
