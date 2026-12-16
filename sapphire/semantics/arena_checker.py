"""Arena lifetime and reference-aliasing validation helper for Sapphire.

Decouples arena escape checks, mutability/reassignment generation tracking,
transitivity, LIFO scope checking, and call-site mutable reference aliasing
checks from TypeChecker.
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
  Scope,
  SharedRefType,
  StringType,
  StructType,
  SymbolTable,
  TraitType,
  Type,
  VariableSymbol,
  WeakRefType,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker

_SELF_OWNED_SENTINEL = "__SELF_OWNED__"

type LocalArenaDeps = dict[str, list[ArenaDepEntry]]
type LocalArenaMap = dict[str, VariableSymbol]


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
  entries: Sequence[ArenaDepLike],
) -> list[ArenaDepEntry]:
  """Deduplicates `(arena_name, generation, arena_sym)` entries preserving
  symbol identity so shadowed arenas with the same name stay distinct.
  """
  seen: set[tuple[str, int, int]] = set()
  out: list[ArenaDepEntry] = []
  for entry in entries:
    if isinstance(entry, ArenaDepEntry):
      name, gen, sym = entry.name, entry.generation, entry.symbol
      normalized = entry
    else:
      name, gen, sym = entry
      normalized = ArenaDepEntry(name, gen, sym)
    key = (name, gen, id(sym) if sym is not None else 0)
    if key not in seen:
      seen.add(key)
      out.append(normalized)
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
      if is_box_check:
        return ArenaChecker.type_can_hold_arena_ref(
          type_obj.yield_type,
          seen,
          is_box_check=True,
          symbol_table=symbol_table,
          checker=checker,
        )
      return True
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return ArenaChecker.type_can_hold_arena_ref(
        type_obj.inner_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      )
    if isinstance(type_obj, StructType):
      if type_obj.is_prototype:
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
  ) -> list[ArenaDepEntry]:
    """Returns `(arena_name, gen, arena_sym)` entries for *sym*."""
    if sym.arena_dep_entries:
      return list(sym.arena_dep_entries)
    if sym.arena_dep_records:
      return [ArenaDepEntry(n, g, None) for n, g in sym.arena_dep_records]
    if sym.arena_dependency:
      return [ArenaDepEntry(sym.arena_dependency, 0, None)]
    return []

  @staticmethod
  def _reachable_arena_type_keys(
    type_obj: Type | None,
    *,
    fields_only: bool = False,
    symbol_table: SymbolTable | None = None,
    seen: set[str] | None = None,
  ) -> set[str] | None:
    """Returns nominal type keys of arena-capable values reachable from
    *type_obj*, or `None` as a conservative wildcard when any arena-capable
    type may be produced or stored (e.g. `Arena`, generics, `@arena_safe`
    traits, or `InferredType`).
    """
    if type_obj is None or isinstance(
      type_obj, (InferredType, GenericTypeParameter, ArenaType)
    ):
      return None
    if isinstance(
      type_obj, (PrimitiveType, StringType, EnumType, RangeType, NoneType)
    ):
      return set()
    if isinstance(type_obj, FunctionType):
      keys: set[str] = {"__FUNC__"}
      for rt in type_obj.return_types:
        r_keys = ArenaChecker._reachable_arena_type_keys(
          rt, symbol_table=symbol_table, seen=seen
        )
        if r_keys is None:
          return None
        keys.update(r_keys)
      return keys
    if isinstance(type_obj, CoroutineType):
      keys = {"__CORO__"}
      y_keys = ArenaChecker._reachable_arena_type_keys(
        type_obj.yield_type, symbol_table=symbol_table, seen=seen
      )
      if y_keys is None:
        return None
      keys.update(y_keys)
      return keys
    if isinstance(type_obj, OptionalType):
      return ArenaChecker._reachable_arena_type_keys(
        type_obj.base_type,
        fields_only=fields_only,
        symbol_table=symbol_table,
        seen=seen,
      )
    if isinstance(type_obj, ArrayType):
      return ArenaChecker._reachable_arena_type_keys(
        type_obj.element_type, symbol_table=symbol_table, seen=seen
      )
    if isinstance(type_obj, MapType):
      k_keys = ArenaChecker._reachable_arena_type_keys(
        type_obj.key_type, symbol_table=symbol_table, seen=seen
      )
      if k_keys is None:
        return None
      v_keys = ArenaChecker._reachable_arena_type_keys(
        type_obj.value_type, symbol_table=symbol_table, seen=seen
      )
      if v_keys is None:
        return None
      return k_keys | v_keys
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return ArenaChecker._reachable_arena_type_keys(
        type_obj.inner_type,
        fields_only=fields_only,
        symbol_table=symbol_table,
        seen=seen,
      )
    if isinstance(type_obj, TraitType):
      if type_obj.is_arena_safe:
        return None
      seen_set = set() if seen is None else seen
      t_key = f"trait:{type_obj.name}"
      if t_key in seen_set:
        return {t_key}
      seen_set.add(t_key)
      try:
        keys = {t_key}
        for impl_st in type_obj.implementors:
          i_keys = ArenaChecker._reachable_arena_type_keys(
            impl_st, symbol_table=symbol_table, seen=seen_set
          )
          if i_keys is None:
            return None
          keys.update(i_keys)
        return keys
      finally:
        seen_set.remove(t_key)
    if isinstance(type_obj, StructType):
      seen_set = set() if seen is None else seen
      s_key = f"struct:{type_obj.defining_module or ''}:{type_obj.name}"
      if s_key in seen_set:
        return set() if (fields_only or not type_obj.is_prototype) else {s_key}
      seen_set.add(s_key)
      try:
        keys = set()
        if not fields_only and type_obj.is_prototype:
          keys.add(s_key)
          for tr_name in type_obj.implemented_traits:
            keys.add(f"trait:{tr_name}")
        for f in type_obj.fields.values():
          f_keys = ArenaChecker._reachable_arena_type_keys(
            f.field_type, symbol_table=symbol_table, seen=seen_set
          )
          if f_keys is None:
            return None
          keys.update(f_keys)
        for p_type in type_obj.parent_types:
          p_keys = ArenaChecker._reachable_arena_type_keys(
            p_type,
            fields_only=fields_only,
            symbol_table=symbol_table,
            seen=seen_set,
          )
          if p_keys is None:
            return None
          keys.update(p_keys)
        if symbol_table is not None and not type_obj.parent_types:
          for p_name in type_obj.parent_names:
            p_type = symbol_table.lookup_type(p_name)
            if isinstance(p_type, StructType):
              p_keys = ArenaChecker._reachable_arena_type_keys(
                p_type,
                fields_only=fields_only,
                symbol_table=symbol_table,
                seen=seen_set,
              )
              if p_keys is None:
                return None
              keys.update(p_keys)
        return keys
      finally:
        seen_set.remove(s_key)
    return set()

  @staticmethod
  def types_can_transfer_arena_ref(
    src_type: Type | None,
    dst_type: Type | None,
    *,
    receiver_cannot_rebind: bool = False,
    symbol_table: SymbolTable | None = None,
    checker: Any | None = None,
  ) -> bool:
    """Returns True if an arena-backed value reachable from *src_type* can be
    stored into or returned as *dst_type*.

    When *receiver_cannot_rebind* is True (e.g. a `var func` receiver `self` or
    a stack struct constructor), only field/element types of *dst_type* can
    receive arena references rather than rebinding *dst_type* itself.
    """
    dst_keys = ArenaChecker._reachable_arena_type_keys(
      dst_type,
      fields_only=receiver_cannot_rebind,
      symbol_table=symbol_table,
    )
    if dst_keys is not None and not dst_keys:
      return False
    src_keys = ArenaChecker._reachable_arena_type_keys(
      src_type, symbol_table=symbol_table
    )
    if src_keys is not None and not src_keys:
      return False
    if (
      src_keys is None
      or dst_keys is None
      or "__CORO__" in dst_keys
      or "__FUNC__" in dst_keys
    ):
      return True
    return bool(src_keys & dst_keys)

  @staticmethod
  def _follow_arena_owner(sym: VariableSymbol) -> VariableSymbol:
    """Follows `arena_owner_symbol` links (cycle-guarded) to the underlying
    variable owning an Arena across borrowed unwraps, `for-in`, and local
    borrows.
    """
    owner = sym
    seen: set[int] = set()
    while owner.arena_owner_symbol is not None and id(owner) not in seen:
      seen.add(id(owner))
      owner = owner.arena_owner_symbol
    return owner

  @staticmethod
  def _resolve_arena_target(
    symbol_table: SymbolTable, arena_expr: ASTNode
  ) -> tuple[str, VariableSymbol | None, int] | None:
    """Resolves `(owner_name, symbol, generation)` for an `in <arena>` expr."""
    if isinstance(arena_expr, IdentifierNode):
      sym = symbol_table.lookup(arena_expr.name)
      if isinstance(sym, VariableSymbol):
        owner = ArenaChecker._follow_arena_owner(sym)
        return (owner.name, owner, owner.arena_generation)
      return (arena_expr.name, None, 0)
    if isinstance(arena_expr, (MemberAccessNode, IndexExprNode)):
      root = ArenaChecker.get_root_identifier(arena_expr)
      if root is not None:
        sym = symbol_table.lookup(root.name)
        if isinstance(sym, VariableSymbol):
          owner = ArenaChecker._follow_arena_owner(sym)
          return (owner.name, owner, owner.arena_generation)
        return (root.name, None, 0)
    return None

  @staticmethod
  def collect_arena_arg_entries(
    symbol_table: SymbolTable, expr: Any, checker: Any = None
  ) -> list[ArenaDepEntry]:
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
      return [ArenaDepEntry(resolved[0], resolved[2], resolved[1])]
    return []

  @staticmethod
  def _check_arena_frozen(
    symbol_table: SymbolTable,
    arena_expr: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any,
  ) -> bool:
    """Rejects allocating into an Arena whose root/path is currently frozen."""
    if checker is None or not hasattr(checker, "get_frozen_lvalue"):
      return False
    lval_path = ArenaChecker.get_lvalue_path(symbol_table, arena_expr)
    if lval_path is None:
      return False
    f_root, f_path = lval_path
    frozen = checker.get_frozen_lvalue(f_root, f_path)
    if frozen is None:
      return False
    msg = (
      f"Cannot allocate into Arena '{f_root}' while it is frozen "
      f"({frozen.reason})."
    )
    if hasattr(checker, "error"):
      checker.error(
        msg,
        node=arena_expr,
        code="E_FROZEN_LVALUE",
        hint=checker.format_frozen_lvalue_hint(frozen),
        related=checker.build_frozen_lvalue_related(frozen),
      )
    else:
      error_callback(msg)
    return True

  @staticmethod
  def validate_arena_mutability(
    symbol_table: SymbolTable,
    arena_expr: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
  ) -> None:
    """Enforces that `in <arena>` targets a mutable, non-moved, unfrozen Arena.
    """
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
          return
        if not sym.is_mutable:
          error_callback(
            f"Cannot allocate into immutable Arena '{sym.name}'; "
            f"declare it with 'var'."
          )
          return
      ArenaChecker._check_arena_frozen(
        symbol_table, arena_expr, error_callback, checker
      )
      return
    if isinstance(arena_expr, (MemberAccessNode, IndexExprNode)):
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
            if isinstance(curr.receiver, IdentifierNode):
              from sapphire.semantics.symbol_table import ModuleSymbol

              mod_sym = symbol_table.lookup(curr.receiver.name)
              if isinstance(mod_sym, ModuleSymbol):
                exp_sym = mod_sym.lookup_export(curr.member)
                if (
                  isinstance(exp_sym, VariableSymbol)
                  and not exp_sym.is_mutable
                ):
                  error_callback(
                    f"Cannot allocate into immutable Arena '{curr.member}' "
                    f"from module '{mod_sym.name}'; declare it with 'var'."
                  )
                  return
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
              s_field = recv_type.get_static_field(curr.member, symbol_table)
              if s_field and not s_field.is_mutable:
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
      ArenaChecker._check_arena_frozen(
        symbol_table, arena_expr, error_callback, checker
      )
      return
    error_callback(
      "Arena allocation target must be a mutable 'var' Arena variable, "
      "not a temporary expression."
    )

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
      root = ArenaChecker.get_root_identifier(arena_expr)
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
      resolved = ArenaChecker._resolve_arena_target(symbol_table, arena_expr)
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
            deps.extend(ArenaChecker.get_symbol_dep_entries(sym))
            if ArenaChecker.type_owns_arena(sym.symbol_type, symbol_table):
              owner = ArenaChecker._follow_arena_owner(sym)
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
    entries = ArenaChecker.get_symbol_dep_entries(sym)
    if not is_moved_self:
      return entries
    out: list[ArenaDepLike] = []
    for a_name, dep_gen, a_sym_opt in entries:
      a_sym = ArenaChecker.resolve_dep_symbol(symbol_table, a_name, a_sym_opt)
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
    checker: Any, yield_node: YieldNode
  ) -> None:
    """Records arena deps for a `match` arm `YieldNode` while in its active
    scope so downstream checks retain arm-local binding dependencies (SEM-9).
    """
    deps: list[ArenaDepLike] = []
    for yexpr in yield_node.expressions or []:
      deps.extend(
        ArenaChecker.collect_arena_dep_entries(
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
    checker: TypeChecker | None,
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
        if expr_t is not None and ArenaChecker.type_owns_arena(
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
        return ArenaChecker.collect_arena_dep_entries(
          symbol_table, expr, checker
        )
      if isinstance(expr, StructInitializerNode):
        res: list[ArenaDepEntry] = []
        if expr.arena_expr is not None:
          root = ArenaChecker.get_root_identifier(expr.arena_expr)
          if root is not None and root.name in local_arenas:
            a_sym = local_arenas[root.name]
            res.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
          else:
            # `_resolve_arena_target` returns `(name, sym, gen)`; construct an
            # `ArenaDepEntry` explicitly so field order cannot be swapped.
            resolved = ArenaChecker._resolve_arena_target(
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
          root = ArenaChecker.get_root_identifier(expr.arena_expr)
          if root is not None and root.name in local_arenas:
            a_sym = local_arenas[root.name]
            res.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
          else:
            resolved = ArenaChecker._resolve_arena_target(
              symbol_table, expr.arena_expr
            )
            if resolved is not None:
              res.append(ArenaDepEntry(resolved[0], resolved[2], resolved[1]))
        if expr.initializer_block:
          res.extend(
            ArenaChecker._collect_clone_init_dep_entries(
              symbol_table, expr.initializer_block, checker
            )
          )
        return _dedup_dep_entries(res)
      if isinstance(expr, LambdaNode):
        return ArenaChecker._collect_lambda_capture_dep_entries(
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
        return ArenaChecker._collect_match_arena_dep_entries(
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
        res = ArenaChecker.collect_arena_dep_entries(
          symbol_table, expr, checker
        )
        if isinstance(expr.callee, MemberAccessNode):
          res.extend(
            _resolve_expr_deps(expr.callee.receiver, local_deps, local_arenas)
          )
          recv_root = ArenaChecker.get_root_identifier(expr.callee.receiver)
          if recv_root is not None and recv_root.name in local_arenas:
            a_sym = local_arenas[recv_root.name]
            res.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
        else:
          res.extend(_resolve_expr_deps(expr.callee, local_deps, local_arenas))
        for arg in expr.arguments:
          res.extend(_resolve_expr_deps(arg.expr, local_deps, local_arenas))
          arg_root = ArenaChecker.get_root_identifier(arg.expr)
          if (
            arg_root is not None
            and not isinstance(arg.expr, MoveNode)
            and arg_root.name in local_arenas
          ):
            a_sym = local_arenas[arg_root.name]
            res.append(ArenaDepEntry(a_sym.name, a_sym.arena_generation, a_sym))
        return _dedup_dep_entries(res)
      return ArenaChecker.collect_arena_dep_entries(symbol_table, expr, checker)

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
            t_root = ArenaChecker.get_root_identifier(target)
            if t_root is not None and t_root.name in local_deps:
              local_deps[t_root.name] = _dedup_dep_entries(
                local_deps[t_root.name] + rhs_deps
              )
        return
      if isinstance(stmt, ExprStmtNode):
        if isinstance(stmt.expr, CallNode) and isinstance(
          stmt.expr.callee, MemberAccessNode
        ):
          r_root = ArenaChecker.get_root_identifier(stmt.expr.callee.receiver)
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
          ArenaChecker._collect_match_arena_dep_entries(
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
    symbol_table: SymbolTable, stmts: Sequence[ASTNode], checker: Any
  ) -> list[ArenaDepEntry]:
    """Collects arena dep entries stored into `self` inside a `clone` block."""
    deps: list[ArenaDepLike] = []

    def _targets_self(expr: ASTNode) -> bool:
      root = ArenaChecker.get_root_identifier(expr)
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
                ArenaChecker.collect_arena_dep_entries(symbol_table, e, checker)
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
                ArenaChecker.collect_arena_dep_entries(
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
    checker: Any,
  ) -> bool:
    """Returns True if any captured variable type in a closure can transfer
    an arena ref to *dst_type*.
    """
    return any(
      ArenaChecker.types_can_transfer_arena_ref(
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
    symbol_table: SymbolTable, node: Any, checker: Any = None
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
      if expr_type is not None and not ArenaChecker.type_can_hold_arena_ref(
        expr_type
      ):
        return []

    deps: list[ArenaDepLike] = []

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

      ret_type = checker.node_types.get(node) if checker is not None else None
      call_res = (
        checker.context.get_call(node) if checker is not None else None
      )
      is_stack_ctor = bool(
        call_res is not None and call_res.is_struct_constructor
      )

      def _can_transfer(src_expr: ASTNode) -> bool:
        if checker is None or ret_type is None:
          return True
        if isinstance(src_expr, LambdaNode):
          caps = checker.context.get_closure_captures(src_expr)
          if caps is not None:
            return ArenaChecker._closure_can_transfer_to_type(
              caps.captured_types,
              ret_type,
              receiver_cannot_rebind=is_stack_ctor,
              symbol_table=symbol_table,
              checker=checker,
            )
        src_t = checker.node_types.get(src_expr)
        return ArenaChecker.types_can_transfer_arena_ref(
          src_t,
          ret_type,
          receiver_cannot_rebind=is_stack_ctor,
          symbol_table=symbol_table,
          checker=checker,
        )

      if isinstance(node.callee, MemberAccessNode):
        if _can_transfer(node.callee.receiver):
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
        collect_callee = True
        if checker is not None and ret_type is not None:
          if isinstance(node.callee, LambdaNode):
            caps = checker.context.get_closure_captures(node.callee)
            if caps is not None:
              collect_callee = ArenaChecker._closure_can_transfer_to_type(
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
              collect_callee = ArenaChecker._closure_can_transfer_to_type(
                c_sym.closure_captured_types,
                ret_type,
                receiver_cannot_rebind=is_stack_ctor,
                symbol_table=symbol_table,
                checker=checker,
              )
        if collect_callee:
          deps.extend(
            ArenaChecker.collect_arena_dep_entries(
              symbol_table, node.callee, checker
            )
          )
      for arg in node.arguments:
        if _can_transfer(arg.expr):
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
      if checker is not None and node in checker.context.clone_self_arena_deps:
        return _dedup_dep_entries(
          list(checker.context.clone_self_arena_deps[node])
        )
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

    if isinstance(node, MoveNode):
      return ArenaChecker._collect_symbol_arena_dep_entries(
        symbol_table, node.name, is_moved_self=True
      )

    if isinstance(node, IdentifierNode):
      is_imp_move = bool(
        checker is not None and node in checker.context.implicit_moves
      )
      return ArenaChecker._collect_symbol_arena_dep_entries(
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
  ) -> list[ArenaDepEntry]:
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
          return [ArenaDepEntry(resolved[0], resolved[2], resolved[1])]
      return []

    if isinstance(node, CloneNode):
      if node.arena_expr:
        resolved = ArenaChecker._resolve_arena_target(
          symbol_table, node.arena_expr
        )
        if resolved:
          return [ArenaDepEntry(resolved[0], resolved[2], resolved[1])]
      return ArenaChecker.collect_own_arena_entries(
        symbol_table, node.expr, checker
      )

    if isinstance(node, CallNode):
      if (
        isinstance(node.callee, IdentifierNode) and node.callee.name == "Arena"
      ):
        return []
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
      # Explicit `copy` allocates an independent stack value, never hosted
      # inside the source object's arena.
      return []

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
    return ArenaChecker.is_descendant_scope(
      arena_sym.scope_defined, target_sym.scope_defined
    )

  @staticmethod
  def _merge_symbol_deps(
    target_sym: VariableSymbol,
    entries: Sequence[ArenaDepLike],
    replace: bool,
    own_entries: Sequence[ArenaDepLike] | None = None,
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
  def _sym_carries_param_arena_ref(
    symbol_table: SymbolTable, sym: Any
  ) -> bool:
    """Returns True if *sym* is or holds a caller-stack arena/closure param."""
    if not isinstance(sym, VariableSymbol):
      return False
    if sym.has_param_arena_ref:
      return True
    if sym.is_parameter or sym.name == "self":
      if ArenaChecker.type_can_hold_arena_ref(
        sym.symbol_type, is_box_check=True
      ):
        return True
      if ArenaChecker.type_owns_arena(sym.symbol_type, symbol_table):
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
          if ArenaChecker._sym_carries_param_arena_ref(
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
          return ArenaChecker._sym_carries_param_arena_ref(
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
      if expr_type is not None and not ArenaChecker.type_can_hold_arena_ref(
        expr_type
      ):
        return False

    if isinstance(node, LambdaNode):
      return ArenaChecker._lambda_may_carry_param_arena_ref(
        symbol_table, node, checker, local_tainted=_local_tainted
      )

    if isinstance(node, (IdentifierNode, MoveNode)):
      if _local_tainted is not None and node.name in _local_tainted:
        return True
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
        if ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table,
          node.callee.receiver,
          checker,
          _local_tainted=_local_tainted,
        ):
          return True
      elif ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.callee, checker, _local_tainted=_local_tainted
      ):
        return True
      return any(
        ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, arg.expr, checker, _local_tainted=_local_tainted
        )
        for arg in node.arguments
      )

    if isinstance(node, (CloneNode, CopyNode)):
      return ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.expr, checker, _local_tainted=_local_tainted
      )

    if isinstance(node, MemberAccessNode):
      return ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.receiver, checker, _local_tainted=_local_tainted
      )

    if isinstance(node, IndexExprNode):
      return ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.array, checker, _local_tainted=_local_tainted
      )

    if isinstance(node, ArrayLiteralNode):
      return any(
        ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, elem, checker, _local_tainted=_local_tainted
        )
        for elem in node.elements
      )

    if isinstance(node, MapLiteralNode):
      return any(
        ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, entry.key, checker, _local_tainted=_local_tainted
        )
        or ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, entry.value, checker, _local_tainted=_local_tainted
        )
        for entry in node.entries
      )

    if isinstance(node, TernaryExprNode):
      return ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.true_expr, checker, _local_tainted=_local_tainted
      ) or ArenaChecker._expr_may_carry_param_arena_ref(
        symbol_table, node.false_expr, checker, _local_tainted=_local_tainted
      )

    if isinstance(node, BinaryOpNode):
      if node.op == "??":
        return ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, node.left, checker, _local_tainted=_local_tainted
        ) or ArenaChecker._expr_may_carry_param_arena_ref(
          symbol_table, node.right, checker, _local_tainted=_local_tainted
        )
      return False

    if isinstance(node, (UnaryOpNode, CastExprNode)):
      return ArenaChecker._expr_may_carry_param_arena_ref(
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
              ArenaChecker._expr_may_carry_param_arena_ref(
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
            rhs_t = ArenaChecker._expr_may_carry_param_arena_ref(
              symbol_table, rhs, checker, _local_tainted=tainted
            )
            t_root = ArenaChecker.get_root_identifier(target)
            if t_root is not None:
              if rhs_t:
                tainted.add(t_root.name)
              elif isinstance(target, IdentifierNode):
                tainted.discard(t_root.name)
          return False
        if isinstance(stmt, IfNode):
          then_t = set(tainted)
          for b in stmt.bindings:
            b_t = ArenaChecker._expr_may_carry_param_arena_ref(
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
              b_t = ArenaChecker._expr_may_carry_param_arena_ref(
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
          iter_t = ArenaChecker._expr_may_carry_param_arena_ref(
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
          return ArenaChecker._expr_may_carry_param_arena_ref(
            symbol_table, stmt, checker, _local_tainted=tainted
          )
        if isinstance(stmt, YieldNode):
          return any(
            ArenaChecker._expr_may_carry_param_arena_ref(
              symbol_table, ye, checker, _local_tainted=tainted
            )
            for ye in stmt.expressions
          )
        if isinstance(stmt, ReturnNode):
          return any(
            ArenaChecker._expr_may_carry_param_arena_ref(
              symbol_table, re, checker, _local_tainted=tainted
            )
            for re in stmt.expressions
          )
        if isinstance(stmt, ExprStmtNode):
          return ArenaChecker._expr_may_carry_param_arena_ref(
            symbol_table, stmt.expr, checker, _local_tainted=tainted
          )
        return False

      for case in node.cases:
        if isinstance(case.body, BlockNode):
          if walk_match(case.body, set(base_tainted)):
            return True
        elif ArenaChecker._expr_may_carry_param_arena_ref(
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
        ArenaChecker._expr_may_contain_proto_value(symbol_table, elem, checker)
        for elem in node.elements
      )
    if isinstance(node, MapLiteralNode):
      return any(
        ArenaChecker._expr_may_contain_proto_value(
          symbol_table, entry.key, checker
        )
        or ArenaChecker._expr_may_contain_proto_value(
          symbol_table, entry.value, checker
        )
        for entry in node.entries
      )
    if isinstance(node, StructInitializerNode):
      if node.arena_expr is not None:
        return True
      if checker is not None:
        s_t = checker.node_types.get(node)
        if ArenaChecker._is_proto_type(s_t):
          return True
      return any(
        ArenaChecker._expr_may_contain_proto_value(
          symbol_table, f.expr, checker
        )
        for f in node.fields
      )
    if isinstance(node, TernaryExprNode):
      return ArenaChecker._expr_may_contain_proto_value(
        symbol_table, node.true_expr, checker
      ) or ArenaChecker._expr_may_contain_proto_value(
        symbol_table, node.false_expr, checker
      )
    if isinstance(node, BinaryOpNode) and node.op == "??":
      return ArenaChecker._expr_may_contain_proto_value(
        symbol_table, node.left, checker
      ) or ArenaChecker._expr_may_contain_proto_value(
        symbol_table, node.right, checker
      )
    if isinstance(node, CastExprNode):
      return ArenaChecker._expr_may_contain_proto_value(
        symbol_table, node.expr, checker
      )
    if checker is not None:
      expr_type = checker.node_types.get(node)
      if expr_type is not None:
        return ArenaChecker.type_contains_proto(expr_type)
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
        a_sym = ArenaChecker.resolve_dep_symbol(symbol_table, a_name, sym_opt)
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
    """Checks for arena escape when binding/assigning expr_node into target_sym.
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

    if not ArenaChecker.type_can_hold_arena_ref(target_sym.symbol_type):
      if not is_partial_mutation:
        ArenaChecker._merge_symbol_deps(
          target_sym, [], replace=True, own_entries=[]
        )
        target_sym.has_param_arena_ref = False
        target_sym.field_arena_deps = None
      return

    has_param_ref = ArenaChecker._expr_may_carry_param_arena_ref(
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
      may_have_proto = ArenaChecker._expr_may_contain_proto_value(
        symbol_table, expr_node, checker
      )
      is_self_arena_owner = expr_type is not None and (
        ArenaChecker.type_owns_arena(expr_type, symbol_table)
      )
      if has_param_ref or (may_have_proto and not is_self_arena_owner):
        error_callback(
          f"Cannot store arena-referencing value of type '{expr_type}' "
          f"into module-level global '{target_sym.name}'."
        )
        return

    dep_entries = ArenaChecker.collect_arena_dep_entries(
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

    own_arg: list[ArenaDepEntry] | None = None
    if not is_partial_mutation:
      own_raw = ArenaChecker.collect_own_arena_entries(
        symbol_table, expr_node, checker
      )
      propagated_own: list[ArenaDepLike] = []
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
          f_entries = ArenaChecker.collect_arena_dep_entries(
            symbol_table, f_arg.expr, checker
          )
          fmap[f_arg.name] = ArenaChecker._map_self_owned_entries(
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
              a_sym = ArenaChecker.resolve_dep_symbol(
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
      if expr_type is not None and not ArenaChecker.type_can_hold_arena_ref(
        expr_type
      ):
        return

    # Validate ternary and nil-coalescing branches independently so an RVO
    # move of `h1` on one branch does not mask `h2` depending on `h1`'s arena
    # on the other branch (SEM-11).
    if isinstance(expr_node, TernaryExprNode):
      ArenaChecker.validate_return_escape(
        symbol_table,
        func_scope,
        expr_node.true_expr,
        error_callback,
        is_local_scope_fn=is_local_scope_fn,
        checker=checker,
      )
      ArenaChecker.validate_return_escape(
        symbol_table,
        func_scope,
        expr_node.false_expr,
        error_callback,
        is_local_scope_fn=is_local_scope_fn,
        checker=checker,
      )
      return
    if isinstance(expr_node, BinaryOpNode) and expr_node.op == "??":
      ArenaChecker.validate_return_escape(
        symbol_table,
        func_scope,
        expr_node.left,
        error_callback,
        is_local_scope_fn=is_local_scope_fn,
        checker=checker,
      )
      ArenaChecker.validate_return_escape(
        symbol_table,
        func_scope,
        expr_node.right,
        error_callback,
        is_local_scope_fn=is_local_scope_fn,
        checker=checker,
      )
      return

    dep_entries = ArenaChecker.collect_arena_dep_entries(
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
      arena_sym = ArenaChecker.resolve_dep_symbol(
        symbol_table, arena_name, sym_opt
      )
      if isinstance(arena_sym, VariableSymbol):
        if (
          arena_sym in moved_self_syms
          and arena_sym.arena_generation == dep_gen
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
    mutated_field: str | None = None,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.validate_container_mutation(
      checker,
      receiver_expr,
      value_exprs,
      error_node,
      mutated_field=mutated_field,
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
