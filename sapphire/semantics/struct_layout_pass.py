"""Struct layout and inheritance resolution pass for Sapphire semantic analyzer.

Handles Pass 2: resolves static struct inheritance, copies parent fields,
detects circular inheritance, and validates shadowing or duplicate field
layouts.
"""

from collections.abc import Iterator
from typing import Any

from sapphire.parser.ast import (
  ArrayTypeNode,
  BasicTypeNode,
  FunctionTypeNode,
  MapTypeNode,
  OptionalTypeNode,
  ProgramNode,
  StructDeclNode,
  TypeNode,
  VarDeclNode,
)
from sapphire.semantics.const_eval import is_constant_expression
from sapphire.semantics.symbol_table import (
  ArenaType,
  ArrayType,
  MapType,
  OptionalType,
  StructField,
  StructType,
  Type,
)


class StructLayoutPass:
  """Resolves static composition and field layouts for inherited structs."""

  @staticmethod
  def _find_type_param_in_type_node(
    type_node: TypeNode | None, type_param_set: set[str]
  ) -> str | None:
    """Returns the first type parameter name referenced within *type_node*."""
    if type_node is None or not type_param_set:
      return None
    if isinstance(type_node, BasicTypeNode):
      if type_node.name in type_param_set:
        return type_node.name
      for arg in type_node.type_args:
        found = StructLayoutPass._find_type_param_in_type_node(
          arg, type_param_set
        )
        if found is not None:
          return found
      return None
    if isinstance(type_node, OptionalTypeNode):
      return StructLayoutPass._find_type_param_in_type_node(
        type_node.base_type, type_param_set
      )
    if isinstance(type_node, ArrayTypeNode):
      return StructLayoutPass._find_type_param_in_type_node(
        type_node.element_type, type_param_set
      )
    if isinstance(type_node, MapTypeNode):
      found = StructLayoutPass._find_type_param_in_type_node(
        type_node.key_type, type_param_set
      )
      if found is not None:
        return found
      return StructLayoutPass._find_type_param_in_type_node(
        type_node.val_type, type_param_set
      )
    if isinstance(type_node, FunctionTypeNode):
      for p_type in type_node.param_types:
        found = StructLayoutPass._find_type_param_in_type_node(
          p_type, type_param_set
        )
        if found is not None:
          return found
      for r_type in type_node.return_types:
        found = StructLayoutPass._find_type_param_in_type_node(
          r_type, type_param_set
        )
        if found is not None:
          return found
      return None
    return None

  @staticmethod
  def _iter_inline_structs(ftype: Type) -> Iterator[StructType]:
    """Yields non-proto StructTypes stored inline within *ftype*."""
    if isinstance(ftype, OptionalType):
      yield from StructLayoutPass._iter_inline_structs(ftype.base_type)
    elif isinstance(ftype, ArrayType) and ftype.is_fixed_size:
      yield from StructLayoutPass._iter_inline_structs(ftype.element_type)
    elif isinstance(ftype, StructType) and not ftype.is_prototype:
      yield ftype

  @staticmethod
  def check_unboxed_recursion(checker: Any, struct_types: list[Any]) -> None:
    """Rejects direct or mutual unboxed recursion across non-proto structs."""
    reported_cycles: set[frozenset[str]] = (
      checker._reported_recursive_struct_cycles
    )

    fully_checked: set[str] = set()

    def dfs(st: StructType, path: list[str]) -> None:
      for field_name, field_obj in st.fields.items():
        for target_st in StructLayoutPass._iter_inline_structs(
          field_obj.field_type
        ):
          if target_st.name in path:
            idx = path.index(target_st.name)
            cycle_key = frozenset(path[idx:])
            if cycle_key not in reported_cycles:
              reported_cycles.add(cycle_key)
              checker.error(
                f"Recursive struct '{target_st.name}' has infinite inline "
                f"size via field '{field_name}'; "
                f"use 'Ref<{target_st.name}>', 'SharedRef<{target_st.name}>', "
                f"dynamic '[{target_st.name}]', "
                f"or 'proto' in an Arena.",
                node=st.ast_decl,
              )
          elif target_st.name not in fully_checked:
            dfs(target_st, path + [target_st.name])

    for st in struct_types:
      if (
        isinstance(st, StructType)
        and not st.is_prototype
        and st.name not in fully_checked
      ):
        dfs(st, [st.name])
        fully_checked.add(st.name)

  @staticmethod
  def resolve_struct_layouts(checker: Any, program: ProgramNode) -> None:
    """Resolves struct layouts and module-level let constants in source order.
    """
    initial_decls = list(program.declarations)
    decl_index_map: dict[int, int] = {
      id(d): idx for idx, d in enumerate(initial_decls)
    }
    structs_to_process = [
      d
      for d in initial_decls
      if isinstance(d, StructDeclNode)
      and not d.type_params
      and not d.is_monomorphized
    ]
    struct_decl_map: dict[str, StructDeclNode] = {}
    for d in initial_decls:
      if (
        isinstance(d, StructDeclNode)
        and not d.is_monomorphized
        and d.name not in struct_decl_map
      ):
        struct_decl_map[d.name] = d

    processed: set[str] = set()
    visiting: set[str] = set()
    prechecked_restores: list[tuple[str, Any]] = []
    visited_let_decls: set[int] = set()

    def _precheck_let_decl(let_decl: VarDeclNode) -> None:
      if id(let_decl) in visited_let_decls:
        cached_syms = checker.context.prechecked_symbols.get(let_decl)
        if cached_syms:
          for b_name, b_sym in cached_syms.items():
            if b_sym is not None:
              checker.symbol_table.current_scope.symbols[b_name] = b_sym
        return
      visited_let_decls.add(id(let_decl))
      for m_decl in list(program.declarations):
        if isinstance(m_decl, StructDeclNode) and m_decl.is_monomorphized:
          backfill_mono(m_decl)
      prior_map = {
        name: checker.symbol_table.lookup_current_scope(name)
        for name in let_decl.names
      }
      checker.visit(let_decl)
      checker.context.prechecked_module_consts.add(let_decl)
      checker.context.prechecked_symbols[let_decl] = {
        name: checker.symbol_table.lookup_current_scope(name)
        for name in let_decl.names
      }
      for name, prior_sym in prior_map.items():
        prechecked_restores.append((name, prior_sym))

    def _ensure_lets_before(limit_idx: int) -> dict[str, Any]:
      """Exposes module `let` constants declared before *limit_idx*."""
      saved_syms = dict(checker.symbol_table.current_scope.symbols)
      for idx, d in enumerate(initial_decls):
        if idx >= limit_idx:
          break
        if (
          isinstance(d, VarDeclNode)
          and not d.is_mutable
          and not any(a.name == "extern" for a in d.annotations)
        ):
          _precheck_let_decl(d)
      return saved_syms

    def process_struct(node: StructDeclNode) -> None:
      if node.name in processed:
        return
      if node.name in visiting:
        checker.error(
          f"Circular inheritance detected involving struct '{node.name}'.",
          node=node,
        )
        return
      visiting.add(node.name)

      struct_type = checker.symbol_table.lookup_type(node.name)
      if not isinstance(struct_type, StructType):
        visiting.remove(node.name)
        return

      is_generic = bool(node.type_params)
      inherited_fields: set[str] = set()

      if node.parent_names:
        struct_type.parent_types = []
        for parent_name in node.parent_names:
          parent_type = checker.symbol_table.lookup_type(parent_name)
          if not parent_type:
            checker.error(
              f"Parent struct '{parent_name}' not found for '{node.name}'.",
              node=node,
            )
          elif not isinstance(parent_type, StructType):
            checker.error(
              f"Parent '{parent_name}' of '{node.name}' is not a struct type.",
              node=node,
            )
          elif parent_name in visiting:
            checker.error(
              f"Circular inheritance detected involving struct "
              f"'{parent_name}'.",
              node=node,
            )
          elif parent_type.type_params:
            kind_label = "Proto" if struct_type.is_prototype else "Struct"
            parent_kind = "proto" if parent_type.is_prototype else "struct"
            checker.error(
              f"{kind_label} '{node.name}' cannot inherit from uninstantiated "
              f"generic {parent_kind} '{parent_name}'; generic parent types "
              "require concrete type arguments.",
              node=node,
              code="E_INVALID_GENERIC",
            )
            # Still traverse the generic parent so cycles involving generic
            # structs are detected regardless of declaration order.
            parent_node = struct_decl_map.get(parent_name)
            if parent_node is not None and parent_name not in processed:
              process_struct(parent_node)
          elif struct_type.is_prototype != parent_type.is_prototype:
            if struct_type.is_prototype:
              checker.error(
                f"Proto '{node.name}' cannot inherit from non-proto struct "
                f"'{parent_name}'; 'proto' types may only inherit from other "
                "'proto' types (compose plain structs as fields instead).",
                node=node,
                code="E_INVALID_PROTO",
              )
            else:
              checker.error(
                f"Struct '{node.name}' cannot inherit from proto "
                f"'{parent_name}'; 'struct' types may only inherit from "
                "other 'struct' types.",
                node=node,
                code="E_INVALID_PROTO",
              )
          else:
            parent_node = struct_decl_map.get(parent_name)
            if parent_node is not None:
              process_struct(parent_node)
            if parent_type not in struct_type.parent_types:
              struct_type.parent_types.append(parent_type)
            for field_name, field_obj in parent_type.fields.items():
              if field_name in inherited_fields:
                checker.error(
                  f"Duplicate field '{field_name}' in struct '{node.name}' "
                  "inherited from multiple parents.",
                  node=node,
                )
              else:
                inherited_fields.add(field_name)
                if not is_generic:
                  struct_type.fields[field_name] = field_obj

      # Ensure module-level `let` constants declared before this struct are
      # visible when resolving field types/defaults (e.g. when this struct is
      # visited early via forward inheritance), without leaking them to earlier
      # structs (PG-19).
      node_idx = decl_index_map.get(id(node))
      saved_scope_syms = (
        _ensure_lets_before(node_idx) if node_idx is not None else None
      )
      own_instance_fields: set[str] = set()
      type_param_set = set(node.type_params)

      try:
        for f in node.fields:
          if f.is_static:
            if f.is_mutable:
              checker.error(
                f"Static field '{f.name}' in struct '{node.name}' must be "
                "immutable ('static let'); 'static var' is not permitted.",
                node=f,
              )
              continue
            if f.default_expr is None:
              checker.error(
                f"Static field '{f.name}' in struct '{node.name}' requires a "
                "compile-time constant initializer.",
                node=f,
              )
              continue
            is_const, const_err = is_constant_expression(
              f.default_expr, checker.symbol_table
            )
            if not is_const:
              checker.error(
                const_err
                or f"Static field '{f.name}' in struct '{node.name}' must be "
                "initialized with a compile-time constant expression.",
                node=f,
              )
            if is_generic:
              bad_tp = StructLayoutPass._find_type_param_in_type_node(
                f.field_type, type_param_set
              )
              if bad_tp is not None:
                checker.error(
                  f"Static field '{f.name}' in generic struct '{node.name}' "
                  f"cannot depend on type parameter '{bad_tp}'.",
                  node=f,
                )
                continue
            ftype = checker._resolve_field_type(f, node.name)
            if (
              f.name in struct_type.static_fields
              or f.name in own_instance_fields
              or f.name in inherited_fields
            ):
              checker.error(
                f"Duplicate field '{f.name}' in struct '{node.name}'.",
                node=f,
              )
            struct_type.static_fields[f.name] = StructField(
              f.name,
              ftype,
              False,
              has_default=True,
              has_explicit_default=True,
              is_static=True,
            )
            continue

          if f.name in inherited_fields:
            checker.error(
              f"Field '{f.name}' in struct '{node.name}' shadows inherited "
              "parent field.",
              node=f,
            )
          elif (
            f.name in own_instance_fields
            or f.name in struct_type.static_fields
          ):
            checker.error(
              f"Duplicate field '{f.name}' in struct '{node.name}'.",
              node=f,
            )
          own_instance_fields.add(f.name)

          if not is_generic:
            ftype = checker._resolve_field_type(f, node.name)
            has_default = (
              f.default_expr is not None
              or checker._has_implicit_default_value(ftype)
            )
            struct_type.fields[f.name] = StructField(
              f.name,
              ftype,
              f.is_mutable,
              has_default=has_default,
              has_explicit_default=f.default_expr is not None,
            )
      finally:
        if saved_scope_syms is not None:
          checker.symbol_table.current_scope.symbols = saved_scope_syms

      if not is_generic:
        canonical_fields = [
          (
            f_name,
            isinstance(f_obj.field_type, OptionalType)
            and f_obj.has_explicit_default,
          )
          for f_name, f_obj in struct_type.fields.items()
        ]
        checker.context.canonical_struct_fields[node] = canonical_fields
      visiting.remove(node.name)
      processed.add(node.name)

    backfilled: set[str] = set()

    def backfill_mono(decl: StructDeclNode) -> StructType | None:
      mono_st = checker.symbol_table.lookup_type(decl.name)
      if not isinstance(mono_st, StructType):
        return None
      if decl.name in backfilled:
        return mono_st
      if decl.parent_names:
        for p_type in mono_st.parent_types:
          if p_type.type_params:
            continue
          if p_type.name in struct_decl_map and p_type.name not in processed:
            return None
        merged_fields: dict[str, StructField] = {}
        own_field_nodes = {f.name: f for f in decl.fields if not f.is_static}
        for p_type in mono_st.parent_types:
          if p_type.type_params:
            continue
          for p_fname, p_fobj in p_type.fields.items():
            if p_fname in merged_fields:
              checker.error(
                f"Duplicate field '{p_fname}' in struct '{decl.name}' "
                "inherited from multiple parents.",
                node=decl,
              )
            else:
              merged_fields[p_fname] = p_fobj
        for s_fname in mono_st.static_fields:
          if s_fname in merged_fields:
            static_node = next(
              (f for f in decl.fields if f.is_static and f.name == s_fname),
              decl,
            )
            checker.error(
              f"Duplicate field '{s_fname}' in struct '{decl.name}'.",
              node=static_node,
            )
        for own_fname, own_fobj in mono_st.fields.items():
          if own_fname in merged_fields:
            if own_fname in own_field_nodes:
              checker.error(
                f"Field '{own_fname}' in struct '{decl.name}' shadows "
                "inherited parent field.",
                node=own_field_nodes[own_fname],
              )
          else:
            merged_fields[own_fname] = own_fobj
        mono_st.fields = merged_fields
        checker.context.canonical_struct_fields[decl] = [
          (
            f_name,
            isinstance(f_obj.field_type, OptionalType)
            and f_obj.has_explicit_default,
          )
          for f_name, f_obj in mono_st.fields.items()
        ]
      backfilled.add(decl.name)
      return mono_st

    for decl in initial_decls:
      if isinstance(decl, StructDeclNode) and not decl.is_monomorphized:
        process_struct(decl)
      elif (
        isinstance(decl, VarDeclNode)
        and not decl.is_mutable
        and not any(a.name == "extern" for a in decl.annotations)
      ):
        _precheck_let_decl(decl)

    # Restore top-level scope bindings so Pass 4 enforces lexical source order
    # while re-exposing each pre-checked let constant at its declaration point.
    for name, prior_sym in reversed(prechecked_restores):
      if prior_sym is None:
        checker.symbol_table.current_scope.symbols.pop(name, None)
      else:
        checker.symbol_table.current_scope.symbols[name] = prior_sym

    # Backfill inherited parent fields and validate any generic structs that
    # were monomorphized during Pass 1/2/3 before concrete layouts finished.
    mono_types: list[StructType] = []
    for decl in program.declarations:
      if not (isinstance(decl, StructDeclNode) and decl.is_monomorphized):
        continue
      mono_st = backfill_mono(decl)
      if mono_st is not None:
        mono_types.append(mono_st)

    resolved_types = [
      checker.symbol_table.lookup_type(s.name) for s in structs_to_process
    ] + mono_types
    StructLayoutPass.check_unboxed_recursion(checker, resolved_types)
    StructLayoutPass.check_arena_field_ordering(checker, resolved_types)
    StructLayoutPass.check_proto_fields(checker, resolved_types)

  @staticmethod
  def _type_contains_proto(t: Type, seen: set[str] | None = None) -> bool:
    """Returns True if `t` is a proto type or contains one inline."""
    if isinstance(t, OptionalType):
      return StructLayoutPass._type_contains_proto(t.base_type, seen)
    if isinstance(t, ArrayType):
      return StructLayoutPass._type_contains_proto(t.element_type, seen)
    if isinstance(t, MapType):
      return StructLayoutPass._type_contains_proto(
        t.key_type, seen
      ) or StructLayoutPass._type_contains_proto(t.value_type, seen)
    if isinstance(t, StructType):
      if t.is_prototype:
        return True
      seen_set = set() if seen is None else seen
      if t.name in seen_set:
        return False
      seen_set.add(t.name)
      try:
        return any(
          StructLayoutPass._type_contains_proto(f.field_type, seen_set)
          for f in t.fields.values()
        )
      finally:
        seen_set.remove(t.name)
    return False

  @staticmethod
  def _type_contains_arena(t: Type, seen: set[str] | None = None) -> bool:
    """Returns True if `t` is an Arena or inline struct owning an Arena."""
    if isinstance(t, ArenaType):
      return True
    if isinstance(t, OptionalType):
      return StructLayoutPass._type_contains_arena(t.base_type, seen)
    if isinstance(t, ArrayType):
      return StructLayoutPass._type_contains_arena(t.element_type, seen)
    if isinstance(t, MapType):
      return StructLayoutPass._type_contains_arena(
        t.key_type, seen
      ) or StructLayoutPass._type_contains_arena(t.value_type, seen)
    if isinstance(t, StructType) and not t.is_prototype:
      seen_set = set() if seen is None else seen
      if t.name in seen_set:
        return False
      seen_set.add(t.name)
      try:
        return any(
          StructLayoutPass._type_contains_arena(f.field_type, seen_set)
          for f in t.fields.values()
        )
      finally:
        seen_set.remove(t.name)
    return False

  @staticmethod
  def check_arena_field_ordering(checker: Any, struct_types: list[Any]) -> None:
    """Enforces that Arena fields precede proto-referencing fields."""
    from sapphire.semantics.arena_checker import ArenaChecker

    for st in struct_types:
      if not isinstance(st, StructType):
        continue
      first_proto_field: str | None = None
      has_destructible_proto_field = False
      for field_name, field in st.fields.items():
        if StructLayoutPass._type_contains_arena(field.field_type):
          if first_proto_field is not None and (
            field.is_mutable or has_destructible_proto_field
          ):
            field_node = (
              next(
                (f for f in st.ast_decl.fields if f.name == field_name),
                st.ast_decl,
              )
              if isinstance(st.ast_decl, StructDeclNode)
              else None
            )
            checker.error(
              f"In struct '{st.name}', Arena field '{field_name}' must be "
              f"declared before prototype-referencing field "
              f"'{first_proto_field}' to ensure safe LIFO teardown.",
              node=field_node,
            )
        if StructLayoutPass._type_contains_proto(field.field_type):
          if first_proto_field is None:
            first_proto_field = field_name
          if ArenaChecker.type_has_destructor(
            field.field_type, checker.symbol_table
          ):
            has_destructible_proto_field = True

  @staticmethod
  def check_proto_fields(checker: Any, struct_types: list[Any]) -> None:
    """Rejects move-only / RAII fields inside `proto` declarations."""
    for st in struct_types:
      if not isinstance(st, StructType) or not st.is_prototype:
        continue
      for field_name, field in st.fields.items():
        if field.field_type.is_move_only_type(checker.symbol_table):
          checker.error(
            f"Proto '{st.name}' cannot contain move-only field '{field_name}' "
            f"of type '{field.field_type}'; arena bulk teardown does not run "
            "per-element destructors or release unique heap ownership.",
            node=st.ast_decl,
            code="E_INVALID_PROTO",
          )
