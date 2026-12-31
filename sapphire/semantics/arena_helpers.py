"""Arena scope, destructor, proto-containment, and cross-arena clone helpers.

Extracted from `sapphire/semantics/arena_escape.py` so `ArenaEscapeMixin` stays
focused on assignment/return escape analysis.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from sapphire.parser.ast import (
  ArrayLiteralNode,
  BinaryOpNode,
  CastExprNode,
  CloneNode,
  LiteralNode,
  MapLiteralNode,
  StructInitializerNode,
  TernaryExprNode,
)
from sapphire.semantics.arena_deps import ArenaDepsMixin
from sapphire.semantics.arena_types import (
  _SELF_OWNED_SENTINEL,
  _dedup_dep_entries,
  _dedup_deps,
)
from sapphire.semantics.symbol_table import (
  ArenaDepEntry,
  ArenaDepLike,
  ArenaType,
  ArrayType,
  GenericTypeParameter,
  InferredType,
  MapType,
  MultiReturnType,
  OptionalType,
  RefType,
  SharedRefType,
  StructType,
  SymbolTable,
  TraitType,
  Type,
  VariableSymbol,
)


def _struct_has_destructor(
  struct_type: StructType,
  symbol_table: SymbolTable | None,
  seen: set[tuple[str | None, str]] | None,
  *,
  include_smart_refs: bool,
  include_arena: bool,
  include_containers: bool,
  include_traits_and_generics: bool,
  treat_unknown_as_true: bool,
) -> bool:
  """Recursively checks whether *struct_type*, its fields, or parents run RAII.
  """
  if struct_type.is_prototype:
    return False
  seen_set = set() if seen is None else seen
  key = (struct_type.defining_module, struct_type.name)
  if key in seen_set:
    return False
  seen_set.add(key)

  def _recurse(child_type: Type | None) -> bool:
    return type_has_destructor(
      child_type,
      symbol_table,
      include_smart_refs=include_smart_refs,
      include_arena=include_arena,
      include_containers=include_containers,
      include_traits_and_generics=include_traits_and_generics,
      treat_unknown_as_true=treat_unknown_as_true,
      seen=seen_set,
    )

  try:
    if struct_type.has_any_destructor(symbol_table):
      return True
    if any(_recurse(f.field_type) for f in struct_type.fields.values()):
      return True
    if any(_recurse(parent) for parent in struct_type.parent_types):
      return True
    if (
      not struct_type.parent_types
      and struct_type.parent_names
      and symbol_table is not None
    ):
      for p_name in struct_type.parent_names:
        p_type = symbol_table.lookup_type(p_name)
        if p_type is not None and _recurse(p_type):
          return True
    return False
  finally:
    seen_set.remove(key)


def type_has_destructor(
  type_obj: Type | None,
  symbol_table: SymbolTable | None = None,
  *,
  include_smart_refs: bool = False,
  include_arena: bool = True,
  include_containers: bool = True,
  include_traits_and_generics: bool = True,
  treat_unknown_as_true: bool = True,
  seen: set[tuple[str | None, str]] | None = None,
) -> bool:
  """Returns True if dropping a binding of *type_obj* runs RAII teardown.

  This is the single canonical destructor-presence check shared by arena
  ordering (`ArenaHelpersMixin`), lowering planning (`lowering_planner`), and
  unused-variable lints (`unused_lints`):

  - ``include_smart_refs=True`` treats ``Ref<T>`` / ``SharedRef<T>`` themselves
    as RAII (dropping frees/decrefs even when ``T`` is primitive). When False,
    recurses into ``inner_type`` to detect whether user ``__del__`` may run.
  - ``include_arena=True`` treats ``Arena`` as RAII.
  - ``include_containers=True`` recurses into ``ArrayType``, ``MapType``, and
    ``MultiReturnType``.
  - ``include_traits_and_generics=True`` conservatively treats non-extern
    ``TraitType`` and ``GenericTypeParameter`` as potentially destructible.
  - ``treat_unknown_as_true=True`` treats ``None`` and ``InferredType`` as
    conservatively destructible (used by arena safety ordering).
  """
  if type_obj is None or isinstance(type_obj, InferredType):
    return treat_unknown_as_true
  # Unwrap arbitrary Optional<T> nesting; destroying `none` is a no-op, while
  # destroying a present payload delegates to the inner type.
  while isinstance(type_obj, OptionalType):
    type_obj = type_obj.base_type
  if isinstance(type_obj, GenericTypeParameter):
    return include_traits_and_generics
  if isinstance(type_obj, TraitType):
    return include_traits_and_generics and not type_obj.is_extern_handle
  if isinstance(type_obj, ArenaType):
    return include_arena

  def _recurse(child_type: Type | None) -> bool:
    return type_has_destructor(
      child_type,
      symbol_table,
      include_smart_refs=include_smart_refs,
      include_arena=include_arena,
      include_containers=include_containers,
      include_traits_and_generics=include_traits_and_generics,
      treat_unknown_as_true=treat_unknown_as_true,
      seen=seen,
    )

  # Smart refs always run allocator/refcount teardown when `include_smart_refs`
  # is set; otherwise only user `__del__` on the inner type matters.
  if isinstance(type_obj, (RefType, SharedRefType)):
    return True if include_smart_refs else _recurse(type_obj.inner_type)
  if isinstance(type_obj, ArrayType):
    return include_containers and _recurse(type_obj.element_type)
  if isinstance(type_obj, MapType):
    return include_containers and (
      _recurse(type_obj.key_type) or _recurse(type_obj.value_type)
    )
  if isinstance(type_obj, MultiReturnType):
    return include_containers and any(_recurse(e) for e in type_obj.types)
  if isinstance(type_obj, StructType):
    return _struct_has_destructor(
      type_obj,
      symbol_table,
      seen,
      include_smart_refs=include_smart_refs,
      include_arena=include_arena,
      include_containers=include_containers,
      include_traits_and_generics=include_traits_and_generics,
      treat_unknown_as_true=treat_unknown_as_true,
    )
  return False


class ArenaHelpersMixin(ArenaDepsMixin):
  """Scope-containment, destructor-presence, and cross-arena clone helpers."""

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
      target_is_input = (
        target_sym.is_parameter
        or target_sym.is_consuming_param
        or target_sym.name == "self"
      )
      arena_is_input = (
        arena_sym.is_parameter
        or arena_sym.is_consuming_param
        or arena_sym.name == "self"
      )
      if target_is_input and arena_is_input:
        if target_sym.is_mutable and not arena_sym.is_mutable:
          return True
        return bool(var_sink_outlives_param and target_sym.is_mutable)
      return 0 < target_sym.decl_order < arena_sym.decl_order
    return ArenaHelpersMixin.is_descendant_scope(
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
      existing = ArenaHelpersMixin.get_symbol_dep_entries(target_sym)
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
  def type_has_destructor(
    type_obj: Type | None,
    symbol_table: SymbolTable | None = None,
    seen: set[tuple[str | None, str]] | None = None,
  ) -> bool:
    """Returns True if dropping a binding of *type_obj* can run user `__del__`.

    Delegates to the canonical `type_has_destructor` helper with arena-safety
    defaults (unknown/generic/trait types conservatively return True; `proto`
    handles return False because their `Arena` owns teardown).
    """
    return type_has_destructor(type_obj, symbol_table, seen=seen)

  @staticmethod
  def _expr_may_contain_proto_value(
    symbol_table: SymbolTable, node: Any, checker: Any = None
  ) -> bool:
    """Returns True if *node* may actually produce a non-none `proto` value.

    Allows empty literals (`[]`, `{}`), `none`, and stack struct initializers
    whose proto-typed fields are all `none` (e.g. `Slot { g = none }`) to be
    assigned to module-level globals (FP-18).
    """
    if node is None or isinstance(node, LiteralNode):
      return False
    # Recurse into container/initializer literals so empty collections or
    # structs whose proto fields are all `none` do not falsely trigger escape.
    if isinstance(node, ArrayLiteralNode):
      return any(
        ArenaHelpersMixin._expr_may_contain_proto_value(
          symbol_table, elem, checker
        )
        for elem in node.elements
      )
    if isinstance(node, MapLiteralNode):
      return any(
        ArenaHelpersMixin._expr_may_contain_proto_value(
          symbol_table, entry.key, checker
        )
        or ArenaHelpersMixin._expr_may_contain_proto_value(
          symbol_table, entry.value, checker
        )
        for entry in node.entries
      )
    if isinstance(node, StructInitializerNode):
      if node.arena_expr is not None:
        return True
      if checker is not None:
        s_t = checker.node_types.get(node)
        if ArenaHelpersMixin._is_proto_type(s_t):
          return True
      return any(
        ArenaHelpersMixin._expr_may_contain_proto_value(
          symbol_table, f.expr, checker
        )
        for f in node.fields
      )
    if isinstance(node, TernaryExprNode):
      return ArenaHelpersMixin._expr_may_contain_proto_value(
        symbol_table, node.true_expr, checker
      ) or ArenaHelpersMixin._expr_may_contain_proto_value(
        symbol_table, node.false_expr, checker
      )
    if isinstance(node, BinaryOpNode) and node.op == "??":
      return ArenaHelpersMixin._expr_may_contain_proto_value(
        symbol_table, node.left, checker
      ) or ArenaHelpersMixin._expr_may_contain_proto_value(
        symbol_table, node.right, checker
      )
    if isinstance(node, CastExprNode):
      return ArenaHelpersMixin._expr_may_contain_proto_value(
        symbol_table, node.expr, checker
      )
    if checker is not None:
      expr_type = checker.node_types.get(node)
      if expr_type is not None:
        return ArenaHelpersMixin.type_contains_proto(expr_type)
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
        a_sym = ArenaHelpersMixin.resolve_dep_symbol(
          symbol_table, a_name, sym_opt
        )
        out.append((a_name, dep_gen, a_sym))
    return _dedup_dep_entries(out)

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
    ArenaHelpersMixin.validate_arena_mutability(
      symbol_table, clone_node.arena_expr, error_callback, checker=checker
    )
    dst = ArenaHelpersMixin._resolve_arena_target(
      symbol_table, clone_node.arena_expr
    )
    if not dst:
      return
    dst_name, dst_sym, dst_gen = dst
    src_deps = ArenaHelpersMixin.collect_arena_dep_entries(
      symbol_table, clone_node.expr, checker
    )
    for src_name, src_gen, src_sym_opt in src_deps:
      src_sym = ArenaHelpersMixin.resolve_dep_symbol(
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
        and ArenaHelpersMixin.symbol_outlives(dst_sym, src_sym)
      ):
        error_callback(
          f"Cannot clone prototype from shorter-lived Arena '{src_name}' "
          f"into longer-lived Arena '{dst_name}'."
        )
        return
