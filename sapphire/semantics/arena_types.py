"""Arena type-capability predicates and mutability validation.

Extracted from `sapphire/semantics/arena_checker.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from sapphire.common.diagnostics import (
  ImmutableFieldFix,
  ImmutableMethodFix,
  ImmutableVarFix,
)
from sapphire.common.error_codes import ErrorCode
from sapphire.parser.ast import (
  ASTNode,
  BinaryOpNode,
  IdentifierNode,
  IndexExprNode,
  MemberAccessNode,
  MoveNode,
  TernaryExprNode,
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
  pass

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


class ArenaTypesMixin:
  """Type-capability predicates and arena mutability checks."""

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
      return ArenaTypesMixin.type_can_hold_arena_ref(
        type_obj.base_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      )
    if isinstance(type_obj, ArrayType):
      return ArenaTypesMixin.type_can_hold_arena_ref(
        type_obj.element_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      )
    if isinstance(type_obj, MapType):
      return ArenaTypesMixin.type_can_hold_arena_ref(
        type_obj.key_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      ) or ArenaTypesMixin.type_can_hold_arena_ref(
        type_obj.value_type,
        seen,
        is_box_check=is_box_check,
        symbol_table=symbol_table,
        checker=checker,
      )
    if isinstance(type_obj, CoroutineType):
      if is_box_check:
        return ArenaTypesMixin.type_can_hold_arena_ref(
          type_obj.yield_type,
          seen,
          is_box_check=True,
          symbol_table=symbol_table,
          checker=checker,
        )
      return True
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return ArenaTypesMixin.type_can_hold_arena_ref(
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
          ArenaTypesMixin.type_can_hold_arena_ref(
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
          if ArenaTypesMixin.type_can_hold_arena_ref(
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
            ) and ArenaTypesMixin.type_can_hold_arena_ref(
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
        ArenaTypesMixin.type_contains_proto(rt, seen)
        for rt in type_obj.return_types
      )
    if isinstance(type_obj, OptionalType):
      return ArenaTypesMixin.type_contains_proto(type_obj.base_type, seen)
    if isinstance(type_obj, ArrayType):
      return ArenaTypesMixin.type_contains_proto(type_obj.element_type, seen)
    if isinstance(type_obj, MapType):
      return ArenaTypesMixin.type_contains_proto(
        type_obj.key_type, seen
      ) or ArenaTypesMixin.type_contains_proto(type_obj.value_type, seen)
    if isinstance(type_obj, CoroutineType):
      return ArenaTypesMixin.type_contains_proto(type_obj.yield_type, seen)
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return ArenaTypesMixin.type_contains_proto(type_obj.inner_type, seen)
    if isinstance(type_obj, StructType):
      if type_obj.is_prototype:
        return True
      seen_set = set() if seen is None else seen
      if type_obj.name in seen_set:
        return False
      seen_set.add(type_obj.name)
      try:
        return any(
          ArenaTypesMixin.type_contains_proto(f.field_type, seen_set)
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
      return ArenaTypesMixin.type_owns_arena(
        type_obj.base_type, symbol_table, seen
      )
    if isinstance(type_obj, ArrayType):
      return ArenaTypesMixin.type_owns_arena(
        type_obj.element_type, symbol_table, seen
      )
    if isinstance(type_obj, MapType):
      return ArenaTypesMixin.type_owns_arena(
        type_obj.key_type, symbol_table, seen
      ) or ArenaTypesMixin.type_owns_arena(
        type_obj.value_type, symbol_table, seen
      )
    if isinstance(type_obj, (RefType, SharedRefType)):
      return ArenaTypesMixin.type_owns_arena(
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
          ArenaTypesMixin.type_owns_arena(f.field_type, symbol_table, seen_set)
          for f in type_obj.fields.values()
        ):
          return True
        for p_type in type_obj.parent_types:
          if ArenaTypesMixin.type_owns_arena(p_type, symbol_table, seen_set):
            return True
        if symbol_table is not None and not type_obj.parent_types:
          for p_name in type_obj.parent_names:
            p_type = symbol_table.lookup_type(p_name)
            if isinstance(
              p_type, StructType
            ) and ArenaTypesMixin.type_owns_arena(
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
    return list(sym.arena_dep_entries)

  @staticmethod
  def _reachable_trait_arena_type_keys(
    type_obj: TraitType,
    *,
    symbol_table: SymbolTable | None,
    seen: set[str] | None,
  ) -> set[str] | None:
    """Collects reachable arena type keys across a trait and its implementors.
    """
    # `@arena_safe` traits can be implemented by open prototype hierarchies, so
    # return None as a conservative wildcard.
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
        i_keys = ArenaTypesMixin._reachable_arena_type_keys(
          impl_st, symbol_table=symbol_table, seen=seen_set
        )
        if i_keys is None:
          return None
        keys.update(i_keys)
      return keys
    finally:
      seen_set.remove(t_key)

  @staticmethod
  def _reachable_struct_arena_type_keys(
    type_obj: StructType,
    *,
    fields_only: bool,
    symbol_table: SymbolTable | None,
    seen: set[str] | None,
  ) -> set[str] | None:
    """Collects reachable arena type keys from a struct's fields and parents."""
    seen_set = set() if seen is None else seen
    s_key = f"struct:{type_obj.defining_module or ''}:{type_obj.name}"
    if s_key in seen_set:
      return set() if (fields_only or not type_obj.is_prototype) else {s_key}
    seen_set.add(s_key)
    try:
      keys: set[str] = set()
      if not fields_only and type_obj.is_prototype:
        keys.add(s_key)
        for tr_name in type_obj.implemented_traits:
          keys.add(f"trait:{tr_name}")
      for f in type_obj.fields.values():
        f_keys = ArenaTypesMixin._reachable_arena_type_keys(
          f.field_type, symbol_table=symbol_table, seen=seen_set
        )
        if f_keys is None:
          return None
        keys.update(f_keys)
      parents = list(type_obj.parent_types)
      if symbol_table is not None and not parents:
        parents = [
          p
          for p_name in type_obj.parent_names
          if isinstance((p := symbol_table.lookup_type(p_name)), StructType)
        ]
      for p_type in parents:
        p_keys = ArenaTypesMixin._reachable_arena_type_keys(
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
        r_keys = ArenaTypesMixin._reachable_arena_type_keys(
          rt, symbol_table=symbol_table, seen=seen
        )
        if r_keys is None:
          return None
        keys.update(r_keys)
      return keys
    if isinstance(type_obj, CoroutineType):
      y_keys = ArenaTypesMixin._reachable_arena_type_keys(
        type_obj.yield_type, symbol_table=symbol_table, seen=seen
      )
      return None if y_keys is None else {"__CORO__"} | y_keys
    if isinstance(type_obj, OptionalType):
      return ArenaTypesMixin._reachable_arena_type_keys(
        type_obj.base_type,
        fields_only=fields_only,
        symbol_table=symbol_table,
        seen=seen,
      )
    if isinstance(type_obj, ArrayType):
      return ArenaTypesMixin._reachable_arena_type_keys(
        type_obj.element_type, symbol_table=symbol_table, seen=seen
      )
    if isinstance(type_obj, MapType):
      k_keys = ArenaTypesMixin._reachable_arena_type_keys(
        type_obj.key_type, symbol_table=symbol_table, seen=seen
      )
      if k_keys is None:
        return None
      v_keys = ArenaTypesMixin._reachable_arena_type_keys(
        type_obj.value_type, symbol_table=symbol_table, seen=seen
      )
      return None if v_keys is None else k_keys | v_keys
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return ArenaTypesMixin._reachable_arena_type_keys(
        type_obj.inner_type,
        fields_only=fields_only,
        symbol_table=symbol_table,
        seen=seen,
      )
    if isinstance(type_obj, TraitType):
      return ArenaTypesMixin._reachable_trait_arena_type_keys(
        type_obj, symbol_table=symbol_table, seen=seen
      )
    if isinstance(type_obj, StructType):
      return ArenaTypesMixin._reachable_struct_arena_type_keys(
        type_obj,
        fields_only=fields_only,
        symbol_table=symbol_table,
        seen=seen,
      )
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
    dst_keys = ArenaTypesMixin._reachable_arena_type_keys(
      dst_type,
      fields_only=receiver_cannot_rebind,
      symbol_table=symbol_table,
    )
    if dst_keys is not None and not dst_keys:
      return False
    src_keys = ArenaTypesMixin._reachable_arena_type_keys(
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
        owner = ArenaTypesMixin._follow_arena_owner(sym)
        return (owner.name, owner, owner.arena_generation)
      return (arena_expr.name, None, 0)
    if isinstance(arena_expr, (MemberAccessNode, IndexExprNode)):
      root = ArenaTypesMixin.get_root_identifier(arena_expr)
      if root is not None:
        sym = symbol_table.lookup(root.name)
        if isinstance(sym, VariableSymbol):
          owner = ArenaTypesMixin._follow_arena_owner(sym)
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
        ArenaTypesMixin.collect_arena_arg_entries(
          symbol_table, expr.true_expr, checker
        )
        + ArenaTypesMixin.collect_arena_arg_entries(
          symbol_table, expr.false_expr, checker
        )
      )
    if isinstance(expr, BinaryOpNode) and expr.op == "??":
      return _dedup_dep_entries(
        ArenaTypesMixin.collect_arena_arg_entries(
          symbol_table, expr.left, checker
        )
        + ArenaTypesMixin.collect_arena_arg_entries(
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
    if expr_type is None or not ArenaTypesMixin.type_owns_arena(
      expr_type, symbol_table
    ):
      return []
    resolved = ArenaTypesMixin._resolve_arena_target(symbol_table, expr)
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
    from sapphire.semantics.borrow_checker import BorrowChecker

    lval_path = BorrowChecker.get_lvalue_path(symbol_table, arena_expr)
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
  def _validate_member_arena_mutability(
    symbol_table: SymbolTable,
    arena_expr: MemberAccessNode | IndexExprNode,
    emit: Callable[..., None],
    error_callback: Callable[[str], None],
    checker: Any,
  ) -> None:
    """Validates mutability along a member/index arena projection chain."""
    root = ArenaTypesMixin.get_root_identifier(arena_expr)
    if root is None:
      emit(
        "Arena allocation target must be a mutable 'var' Arena variable, "
        "not a temporary expression.",
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
      )
      return
    root_sym = symbol_table.lookup(root.name)
    if isinstance(root_sym, VariableSymbol):
      if root_sym.is_moved:
        emit(
          f"Cannot allocate into moved Arena owner '{root_sym.name}'.",
          code=ErrorCode.E_USE_AFTER_MOVE,
        )
        return
      if not root_sym.is_mutable:
        fix = (
          ImmutableMethodFix()
          if root_sym.name == "self"
          else ImmutableVarFix(root_sym.name)
        )
        emit(
          f"Cannot allocate into Arena through immutable binding "
          f"'{root_sym.name}'; declare it or its method with 'var'.",
          code=ErrorCode.E_IMMUTABLE_ASSIGN, data=fix,
        )
        return
    if checker is not None:
      # Check every projection: immutable module exports or `let` fields block
      # arena allocation even when the outer receiver binding is `var`.
      curr: Any = arena_expr
      while curr is not None:
        if isinstance(curr, MemberAccessNode):
          if isinstance(curr.receiver, IdentifierNode):
            from sapphire.semantics.symbol_table import ModuleSymbol

            mod_sym = symbol_table.lookup(curr.receiver.name)
            if isinstance(mod_sym, ModuleSymbol):
              exp_sym = mod_sym.lookup_export(curr.member)
              if isinstance(exp_sym, VariableSymbol) and not exp_sym.is_mutable:
                emit(
                  f"Cannot allocate into immutable Arena '{curr.member}' "
                  f"from module '{mod_sym.name}'; declare it with 'var'.",
                  code=ErrorCode.E_IMMUTABLE_ASSIGN,
                )
                return
          recv_type = checker.node_types.get(curr.receiver)
          if isinstance(recv_type, OptionalType):
            recv_type = recv_type.base_type
          if isinstance(recv_type, RefType):
            recv_type = recv_type.inner_type
          if isinstance(recv_type, StructType):
            field = recv_type.fields.get(curr.member) or (
              recv_type.get_static_field(curr.member, symbol_table)
            )
            if field and not field.is_mutable:
              emit(
                f"Cannot allocate into immutable Arena field '{curr.member}'; "
                "declare it with 'var'.",
                code=ErrorCode.E_IMMUTABLE_ASSIGN,
                data=ImmutableFieldFix(recv_type.name, curr.member),
              )
              return
          curr = curr.receiver
        elif isinstance(curr, IndexExprNode):
          curr = curr.array
        else:
          break
    ArenaTypesMixin._check_arena_frozen(
      symbol_table, arena_expr, error_callback, checker
    )

  @staticmethod
  def validate_arena_mutability(
    symbol_table: SymbolTable,
    arena_expr: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
    diag_node: ASTNode | None = None,
  ) -> None:
    """Enforces that `in <arena>` targets a mutable, non-moved, unfrozen
    Arena.
    """

    def _emit(
      msg: str, *, code: ErrorCode | None = None, data: Any = None
    ) -> None:
      if diag_node is not None and checker is not None:
        checker.error(msg, node=diag_node, code=code, data=data)
      else:
        error_callback(msg)

    if isinstance(arena_expr, MoveNode):
      _emit(
        f"Cannot allocate into moved Arena '{arena_expr.name}'.",
        code=ErrorCode.E_USE_AFTER_MOVE,
      )
      return
    if checker is not None and checker.has_shared_ref_base(arena_expr):
      _emit(
        "Cannot allocate into Arena through deeply immutable 'SharedRef'.",
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
      )
      return
    if isinstance(arena_expr, IdentifierNode):
      sym = symbol_table.lookup(arena_expr.name)
      if isinstance(sym, VariableSymbol):
        if sym.is_moved:
          _emit(
            f"Cannot allocate into moved Arena '{sym.name}'.",
            code=ErrorCode.E_USE_AFTER_MOVE,
          )
          return
        if not sym.is_mutable:
          _emit(
            f"Cannot allocate into immutable Arena '{sym.name}'; "
            "declare it with 'var'.",
            code=ErrorCode.E_IMMUTABLE_ASSIGN,
            data=ImmutableVarFix(sym.name),
          )
          return
      ArenaTypesMixin._check_arena_frozen(
        symbol_table, arena_expr, error_callback, checker
      )
      return
    if isinstance(arena_expr, (MemberAccessNode, IndexExprNode)):
      ArenaTypesMixin._validate_member_arena_mutability(
        symbol_table, arena_expr, _emit, error_callback, checker
      )
      return
    _emit(
      "Arena allocation target must be a mutable 'var' Arena variable, "
      "not a temporary expression.",
      code=ErrorCode.E_IMMUTABLE_ASSIGN,
    )
