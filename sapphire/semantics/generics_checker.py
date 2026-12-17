"""Generics substitution and monomorphization helper module for Sapphire.

Decouples generic AST type parameter substitution and monomorphization from
the monolithic TypeChecker.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sapphire.common.diagnostics import RelatedSpan
from sapphire.parser.ast import (
  BasicTypeNode,
  ImplBlockNode,
  StructDeclNode,
  TraitMemberNode,
  TypeNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.generics_mangle import (
  canonical_type_key,
  mangle_generic_name,
  mangle_type_name,
  module_hash,
  prepare_cross_module_type_args,
  substitute_ast,
)
from sapphire.semantics.symbol_table import (
  FunctionSymbol,
  FunctionType,
  OptionalType,
  StructField,
  StructMethod,
  StructSymbol,
  StructType,
  TraitType,
  Type,
  is_void_or_none_return,
)

MAX_MONO_DEPTH = 32


def _root_scope(checker: Any) -> Any:
  scope = checker.symbol_table.current_scope
  while scope.parent:
    scope = scope.parent
  return scope


def _merge_cross_module_diagnostics(
  caller_checker: Any,
  def_checker: Any,
  prev_err_count: int,
  prev_diag_count: int,
) -> None:
  for err in def_checker.errors[prev_err_count:]:
    if err not in caller_checker.errors:
      caller_checker.errors.append(err)
  for diag in def_checker.diagnostics[prev_diag_count:]:
    if diag not in caller_checker.diagnostics:
      caller_checker.diagnostics.append(diag)


def _export_mono_symbol_from_ast(sub_ast: Any, mangled_name: str) -> None:
  if sub_ast.export_block is None:
    return
  from sapphire.parser.ast import ExportSpecifierNode

  already_exported = any(
    s.symbol == mangled_name for s in sub_ast.export_block.specifiers
  )
  if not already_exported:
    sub_ast.export_block.specifiers.append(
      ExportSpecifierNode(symbol=mangled_name)
    )


@contextmanager
def _instantiation_frame(
  checker: Any,
  base_name: str,
  type_params: list[str],
  resolved_type_args: list[Type],
) -> Iterator[RelatedSpan]:
  """Pushes a monomorphization recursion frame and instantiation diagnostic."""
  bindings = ", ".join(
    f"{p} = {t}"
    for p, t in zip(type_params, resolved_type_args, strict=False)
  )
  inst_label = f"{base_name}<{', '.join(str(t) for t in resolved_type_args)}>"
  call_site = getattr(checker, "_current_node", None)
  inst_span = RelatedSpan(
    message=f"while instantiating '{inst_label}' ({bindings})",
    file_path=getattr(checker, "source_file_path", None),
    line=getattr(call_site, "start_line", None),
    column=getattr(call_site, "start_column", None),
    length=getattr(call_site, "length", None),
  )
  old_mono = checker._in_monomorphization
  old_depth = checker._mono_depth
  checker._in_monomorphization = True
  checker._mono_depth = old_depth + 1
  checker._instantiation_stack.append(inst_span)
  try:
    yield inst_span
  finally:
    checker._instantiation_stack.pop()
    checker._mono_depth = old_depth
    checker._in_monomorphization = old_mono


@contextmanager
def _clean_root_checker_frame(checker: Any, root_scope: Any) -> Iterator[None]:
  """Temporarily isolates checker state at *root_scope* for function mono."""
  saved_scope = checker.symbol_table.current_scope
  saved_frozen = list(checker._temporary_frozen_lvalues)
  saved_loop_depth = checker.loop_depth
  saved_branch_depth = checker._branch_depth
  saved_func = checker.current_function
  saved_func_scope = checker.current_function_scope
  saved_struct = checker.current_struct
  saved_expected = checker.expected_type
  saved_in_init = checker.is_in_init
  saved_in_del = checker.is_in_del
  saved_moved = set(checker.moved_symbols)
  saved_uninit = set(checker.uninitialized_symbols)

  checker.symbol_table.current_scope = root_scope
  checker._temporary_frozen_lvalues = []
  checker.loop_depth = 0
  checker._branch_depth = 0
  checker.current_function = None
  checker.current_function_scope = None
  checker.current_struct = None
  checker.expected_type = None
  checker.is_in_init = False
  checker.is_in_del = False
  checker._restore_moved_symbols(set())
  checker.uninitialized_symbols = set()
  try:
    yield
  finally:
    checker.symbol_table.current_scope = saved_scope
    checker._temporary_frozen_lvalues = saved_frozen
    checker.loop_depth = saved_loop_depth
    checker._branch_depth = saved_branch_depth
    checker.current_function = saved_func
    checker.current_function_scope = saved_func_scope
    checker.current_struct = saved_struct
    checker.expected_type = saved_expected
    checker.is_in_init = saved_in_init
    checker.is_in_del = saved_in_del
    checker._restore_moved_symbols(saved_moved)
    checker.uninitialized_symbols = saved_uninit


class GenericsChecker:
  """Helper class for generic AST substitutions and type mangling."""

  substitute_ast = staticmethod(substitute_ast)
  _module_hash = staticmethod(module_hash)
  _canonical_type_key = staticmethod(canonical_type_key)
  mangle_type_name = staticmethod(mangle_type_name)
  _mangle_generic_name = staticmethod(mangle_generic_name)
  _prepare_cross_module_type_args = staticmethod(prepare_cross_module_type_args)

  @staticmethod
  def _find_defining_func_session(
    checker: Any, func_sym: FunctionSymbol
  ) -> tuple[Any, str, Any] | None:
    """Finds the imported module session that originally defined *func_sym*."""
    sessions = getattr(checker, "_imported_module_sessions", None)
    if not sessions:
      return None

    def_mod = getattr(func_sym, "defining_module", None)
    if def_mod and def_mod in sessions and sessions[def_mod][2] is not checker:
      return sessions[def_mod]

    ast_decl = func_sym.ast_decl
    if ast_decl is None:
      return None

    for session in sessions.values():
      sub_ast, _, def_checker = session
      if def_checker is checker:
        continue
      def_root = _root_scope(def_checker)
      cand = def_root.lookup(func_sym.name)
      if isinstance(cand, FunctionSymbol) and cand.ast_decl is ast_decl:
        return session
      if any(d is ast_decl for d in sub_ast.declarations):
        return session
    return None

  @staticmethod
  def _build_impl_param_map(
    impl_decl: ImplBlockNode,
    generic_struct_type: StructType,
    type_arg_nodes: list[TypeNode],
  ) -> dict[str, TypeNode]:
    """Maps generic param names in an `impl` block to concrete type arg nodes.
    """
    if impl_decl.struct_type_args and len(impl_decl.struct_type_args) == len(
      type_arg_nodes
    ):
      mapped: dict[str, TypeNode] = {}
      for impl_arg, concrete_arg in zip(
        impl_decl.struct_type_args, type_arg_nodes, strict=False
      ):
        if (
          isinstance(impl_arg, BasicTypeNode)
          and impl_arg.name in impl_decl.type_params
        ):
          mapped[impl_arg.name] = concrete_arg
      if mapped:
        return mapped
    return dict(
      zip(generic_struct_type.type_params, type_arg_nodes, strict=False)
    )

  @staticmethod
  def _is_void_return(ret_t: list[Type]) -> bool:
    return len(ret_t) == 0 or (
      len(ret_t) == 1 and is_void_or_none_return(ret_t[0])
    )

  @staticmethod
  def _monomorphize_cross_module_struct(
    checker: Any,
    generic_struct_type: StructType,
    resolved_type_args: list[Type],
    mangled_name: str,
    def_session: tuple[Any, str, Any],
  ) -> StructType:
    """Delegates struct monomorphization to the defining module's checker so
    its impl blocks, imports, and constants are in scope without collisions.
    """
    sub_ast, _, def_checker = def_session
    def_existing = def_checker.symbol_table.lookup_type(mangled_name)
    if def_existing and isinstance(def_existing, StructType):
      caller_root = _root_scope(checker)
      if mangled_name not in caller_root.types:
        caller_root.define_type(mangled_name, def_existing)
        caller_root.define(
          mangled_name, StructSymbol(mangled_name, def_existing)
        )
      return def_existing

    def_root = _root_scope(def_checker)
    unqualified_type_args, injected_types = prepare_cross_module_type_args(
      def_root, resolved_type_args
    )

    prev_decl_count = len(def_checker.program.declarations)
    prev_err_count = len(def_checker.errors)
    prev_diag_count = len(def_checker.diagnostics)
    saved_def_depth = def_checker._mono_depth
    def_checker._mono_depth = max(saved_def_depth, checker._mono_depth)
    try:
      mono_type = GenericsChecker.monomorphize_struct(
        def_checker,
        generic_struct_type,
        unqualified_type_args,
        resolved_type_args,
      )
      for new_d in list(def_checker.program.declarations[prev_decl_count:]):
        def_checker.visit(new_d)
      _export_mono_symbol_from_ast(sub_ast, mangled_name)
      from sapphire.semantics.lowering_planner import populate_lowering_plans

      populate_lowering_plans(sub_ast, def_checker.context)
    finally:
      def_checker._mono_depth = saved_def_depth
      for t_name in injected_types:
        def_root.types.pop(t_name, None)

    _merge_cross_module_diagnostics(
      checker, def_checker, prev_err_count, prev_diag_count
    )
    caller_root = _root_scope(checker)
    if mangled_name not in caller_root.types:
      caller_root.define_type(mangled_name, mono_type)
      caller_root.define(mangled_name, StructSymbol(mangled_name, mono_type))
    return mono_type

  @staticmethod
  def _inherit_mono_parents(
    checker: Any,
    cloned_decl: StructDeclNode,
    mono_struct_type: StructType,
    mangled_name: str,
  ) -> None:
    if not cloned_decl.parent_names:
      return
    for parent_name in cloned_decl.parent_names:
      p_type = checker.symbol_table.lookup_type(parent_name)
      if not isinstance(p_type, StructType):
        checker.error(
          f"Parent struct '{parent_name}' not found for "
          f"'{mono_struct_type.name}'."
        )
        continue
      if mono_struct_type.is_prototype != p_type.is_prototype:
        if mono_struct_type.is_prototype:
          checker.error(
            f"Proto '{mangled_name}' cannot inherit from non-proto "
            f"struct '{parent_name}'; 'proto' types may only inherit "
            "from other 'proto' types (compose plain structs as fields "
            "instead).",
            node=cloned_decl,
            code="E_INVALID_PROTO",
          )
        else:
          checker.error(
            f"Struct '{mangled_name}' cannot inherit from proto "
            f"'{parent_name}'; 'struct' types may only inherit from "
            "other 'struct' types.",
            node=cloned_decl,
            code="E_INVALID_PROTO",
          )
        continue
      mono_struct_type.parent_types.append(p_type)
      for p_fname, p_fobj in p_type.fields.items():
        mono_struct_type.fields[p_fname] = p_fobj

  @staticmethod
  def _resolve_mono_fields(
    checker: Any,
    cloned_decl: StructDeclNode,
    mono_struct_type: StructType,
  ) -> None:
    for f in cloned_decl.fields:
      if f.is_static:
        if f.is_mutable:
          checker.error(
            f"Static field '{f.name}' in struct '{mono_struct_type.name}' "
            "cannot be mutable; use 'static let' instead.",
            node=f,
          )
          continue
        if f.default_expr is None:
          checker.error(
            f"Static field '{f.name}' in struct '{mono_struct_type.name}' "
            "must have an initializer.",
            node=f,
          )
          continue
        ftype = checker._resolve_field_type(f, mono_struct_type.name)
        mono_struct_type.static_fields[f.name] = StructField(
          f.name,
          ftype,
          False,
          has_default=True,
          has_explicit_default=True,
          is_static=True,
        )
        continue
      ftype = checker._resolve_field_type(f, mono_struct_type.name)
      has_default = (
        f.default_expr is not None
        or checker._has_implicit_default_value(ftype)
      )
      mono_struct_type.fields[f.name] = StructField(
        f.name,
        ftype,
        f.is_mutable,
        has_default=has_default,
        has_explicit_default=f.default_expr is not None,
      )
    checker.context.canonical_struct_fields[cloned_decl] = [
      (
        f_name,
        isinstance(f_obj.field_type, OptionalType)
        and f_obj.has_explicit_default,
      )
      for f_name, f_obj in mono_struct_type.fields.items()
    ]

  @staticmethod
  def _validate_special_mono_method(
    checker: Any,
    mono_struct_type: StructType,
    member: Any,
    func_decl: Any,
    ret_t: list[Type],
  ) -> None:
    match func_decl.name:
      case "__del__":
        if mono_struct_type.is_prototype:
          checker.error(
            f"Destructor '__del__' cannot be defined on 'proto' "
            f"'{mono_struct_type.name}'; arenas perform bulk teardown "
            "without per-proto destructors (use a stack 'struct' for RAII).",
            node=func_decl,
            code="E_INVALID_PROTO",
          )
        if member.modifier == "static":
          checker.error("Destructor '__del__' cannot be static.")
        if len(func_decl.parameters) > 0:
          checker.error(
            "Destructor '__del__' must take 0 parameters; 'self' is "
            "implicitly available."
          )
        if not GenericsChecker._is_void_return(ret_t):
          checker.error("Destructor '__del__' must return void.")
      case "__init__":
        if mono_struct_type.is_prototype:
          checker.error(
            f"Constructor '__init__' cannot be defined on 'proto' "
            f"'{mono_struct_type.name}'; use literal syntax "
            f"'{mono_struct_type.name} {{ ... }} in <arena>' or a "
            "'static func' factory.",
            node=func_decl,
            code="E_INVALID_PROTO",
          )
        if member.modifier == "static":
          checker.error("Constructor '__init__' cannot be static.")
        if not GenericsChecker._is_void_return(ret_t):
          checker.error("Constructor '__init__' must return void.")
      case "__copy__":
        if mono_struct_type.is_prototype:
          checker.error(
            "Copy hook '__copy__' cannot be defined on a 'proto' "
            "struct; use 'clone' for prototypal delegation."
          )
        if member.modifier == "static":
          checker.error("Copy hook '__copy__' cannot be static.")
        if member.modifier == "var":
          checker.error(
            "Copy hook '__copy__' cannot be declared 'var func'; "
            "'self' must be immutable."
          )
        if len(func_decl.parameters) > 0:
          checker.error(
            "Copy hook '__copy__' must take 0 parameters; 'self' is "
            "implicitly available."
          )
        if len(ret_t) != 1 or ret_t[0] != mono_struct_type:
          checker.error(
            f"Copy hook '__copy__' must return '{mono_struct_type.name}'."
          )

  @staticmethod
  def _register_mono_impl_block(
    checker: Any,
    decl: ImplBlockNode,
    generic_struct_type: StructType,
    mono_struct_type: StructType,
    mangled_name: str,
    type_arg_nodes: list[TypeNode],
    layouts_resolved: bool,
  ) -> tuple[ImplBlockNode, TraitType | None]:
    impl_param_map = GenericsChecker._build_impl_param_map(
      decl, generic_struct_type, type_arg_nodes
    )
    cloned_impl = substitute_ast(decl, impl_param_map)
    cloned_impl.struct_name = mangled_name
    cloned_impl.type_params = []
    cloned_impl.struct_type_args = []
    cloned_impl.is_monomorphized = True

    raw_trait_type: TraitType | None = None
    if cloned_impl.trait_name:
      looked_up = checker.symbol_table.lookup_type(cloned_impl.trait_name)
      if isinstance(looked_up, TraitType):
        raw_trait_type = looked_up
        inst_trait = raw_trait_type
        if raw_trait_type.type_params and cloned_impl.trait_type_args:
          inst_trait = checker._instantiate_trait_type(
            raw_trait_type, cloned_impl.trait_type_args, node=cloned_impl
          )
        mono_struct_type.add_implemented_trait(inst_trait)
        raw_trait_type.add_implementor(mono_struct_type)
        if (
          layouts_resolved
          and not raw_trait_type.is_arena_safe
          and ArenaChecker.type_can_hold_arena_ref(
            mono_struct_type, is_box_check=True
          )
        ):
          checker.error(
            f"Arena-backed type '{mono_struct_type.name}' cannot "
            f"implement heap-safe trait '{raw_trait_type.name}'; "
            "annotate the trait with '@arena_safe' to allow "
            "proto/arena implementors.",
            node=cloned_impl,
          )
        if layouts_resolved and mono_struct_type.is_move_only_type(
          checker.symbol_table
        ):
          checker.error(
            f"Move-only type '{mono_struct_type.name}' cannot "
            f"implement trait '{raw_trait_type.name}'; traits require "
            "copyable implementors (use generic '<T>' functions for "
            "move-only types).",
            node=cloned_impl,
          )
      else:
        checker.error(
          f"Cannot implement undefined trait '{cloned_impl.trait_name}'."
        )

    for member in cloned_impl.members:
      if raw_trait_type and member.func_decl.name in raw_trait_type.methods:
        trait_method = raw_trait_type.methods[member.func_decl.name]
        if (
          member.modifier is None
          and isinstance(trait_method.ast_decl, TraitMemberNode)
          and trait_method.ast_decl.modifier == "static"
        ):
          member.modifier = "static"
      func_decl = member.func_decl
      p_types = [
        checker._reject_non_value_type(
          checker._resolve_type_node(p.param_type),
          f"the type of parameter '{p.name}'",
          node=p,
        )
        for p in func_decl.parameters
      ]
      ret_t = checker._resolve_return_types(func_decl)
      sig = FunctionType(
        p_types,
        ret_t,
        [p.is_mutable for p in func_decl.parameters],
        [p.name for p in func_decl.parameters],
        num_defaults=sum(
          1 for p in func_decl.parameters if p.default_expr is not None
        ),
        param_defaults=[p.default_expr for p in func_decl.parameters],
        ast_decl=func_decl,
      )
      GenericsChecker._validate_special_mono_method(
        checker, mono_struct_type, member, func_decl, ret_t
      )
      if func_decl.name in mono_struct_type.methods:
        checker.error(
          f"Method '{func_decl.name}' redefined in struct "
          f"'{generic_struct_type.name}'."
        )
      mono_struct_type.methods[func_decl.name] = StructMethod(
        func_decl.name,
        sig,
        member.modifier,
        impl_trait_name=(
          raw_trait_type.name if raw_trait_type is not None else None
        ),
        ast_decl=func_decl,
      )
      if hasattr(checker, "_register_monomorphized_global_accesses"):
        checker._register_monomorphized_global_accesses(
          f"{mangled_name}.{func_decl.name}",
          func_decl,
          struct_name=mangled_name,
        )
    return cloned_impl, raw_trait_type

  @staticmethod
  def _register_mono_trait_defaults(
    checker: Any,
    cloned_impl: ImplBlockNode,
    raw_trait_type: TraitType,
    mono_struct_type: StructType,
    mangled_name: str,
  ) -> None:
    default_members: list[Any] = []
    checker.context.default_trait_members[cloned_impl] = default_members
    trait_type_map: dict[str, Type] = {}
    if raw_trait_type.type_params and cloned_impl.trait_type_args:
      resolved_t_args = [
        checker._resolve_type_node(t) for t in cloned_impl.trait_type_args
      ]
      trait_type_map = dict(
        zip(raw_trait_type.type_params, resolved_t_args, strict=False)
      )
    for def_name, def_member in raw_trait_type.default_methods.items():
      own_method = mono_struct_type.methods.get(def_name)
      if own_method is not None:
        if own_method.impl_trait_name is None:
          checker.error(
            f"Method '{def_name}' in struct '{mangled_name}' conflicts "
            f"with default method of trait '{cloned_impl.trait_name}'; "
            f"override it inside 'impl {cloned_impl.trait_name} for "
            f"{mangled_name}'.",
            node=cloned_impl,
          )
        continue
      if (
        mono_struct_type.get_method(def_name, checker.symbol_table) is not None
      ):
        continue
      def_sig = raw_trait_type.methods.get(def_name)
      if def_sig is None:
        continue
      expected_sig = (
        checker._substitute_type_params(def_sig, trait_type_map)
        if trait_type_map
        else def_sig
      )
      assert isinstance(expected_sig, FunctionType)
      mono_struct_type.methods[def_name] = StructMethod(
        def_name,
        expected_sig,
        def_member.modifier,
        is_trait_default=True,
        impl_trait_name=raw_trait_type.name,
        ast_decl=def_member,
      )
      default_members.append(
        (cloned_impl.trait_name, def_name, def_member.modifier, def_member)
      )
      if def_member.body is not None and hasattr(
        checker, "_register_monomorphized_global_accesses"
      ):
        checker._register_monomorphized_global_accesses(
          f"{mangled_name}.{def_name}", def_member, struct_name=mangled_name
        )

  @staticmethod
  def monomorphize_struct(
    checker: Any,
    generic_struct_type: StructType,
    type_arg_nodes: list[TypeNode],
    resolved_type_args: list[Type],
  ) -> StructType:
    """Monomorphizes a generic struct template for concrete type arguments."""
    if len(resolved_type_args) != len(generic_struct_type.type_params):
      checker.error(
        f"Generic struct '{generic_struct_type.name}' expects "
        f"{len(generic_struct_type.type_params)} type argument(s), got "
        f"{len(resolved_type_args)}."
      )
      return generic_struct_type

    mangled_name = mangle_generic_name(
      generic_struct_type.name, resolved_type_args
    )
    def_mod = generic_struct_type.defining_module
    sessions = getattr(checker, "_imported_module_sessions", None)
    if (
      def_mod
      and sessions is not None
      and def_mod in sessions
      and sessions[def_mod][2] is not checker
    ):
      return GenericsChecker._monomorphize_cross_module_struct(
        checker,
        generic_struct_type,
        resolved_type_args,
        mangled_name,
        sessions[def_mod],
      )

    existing = checker.symbol_table.lookup_type(mangled_name)
    if (
      existing
      and isinstance(existing, StructType)
      and existing
      == StructType(
        mangled_name, defining_module=generic_struct_type.defining_module
      )
    ):
      return existing

    if checker._mono_depth >= MAX_MONO_DEPTH:
      checker.error(
        f"Maximum generic monomorphization recursion depth ({MAX_MONO_DEPTH}) "
        f"exceeded while instantiating '{mangled_name}'."
      )
      return generic_struct_type

    if not generic_struct_type.ast_decl:  # pragma: no cover
      return generic_struct_type

    param_map = dict(
      zip(generic_struct_type.type_params, type_arg_nodes, strict=False)
    )
    cloned_decl = substitute_ast(generic_struct_type.ast_decl, param_map)
    cloned_decl.name = mangled_name
    cloned_decl.type_params = []
    cloned_decl.is_monomorphized = True

    mono_struct_type = StructType(
      mangled_name,
      parent_names=cloned_decl.parent_names,
      is_prototype=cloned_decl.is_prototype,
      defining_module=generic_struct_type.defining_module,
    )
    mono_struct_type.generic_base = generic_struct_type
    mono_struct_type.type_args = list(resolved_type_args)
    root_scope = _root_scope(checker)
    root_scope.define_type(mangled_name, mono_struct_type)
    root_scope.define(
      mangled_name, StructSymbol(mangled_name, mono_struct_type)
    )

    with _instantiation_frame(
      checker,
      generic_struct_type.name,
      generic_struct_type.type_params,
      resolved_type_args,
    ) as inst_span:
      checker._mono_instantiation_notes[id(cloned_decl)] = inst_span
      GenericsChecker._inherit_mono_parents(
        checker, cloned_decl, mono_struct_type, mangled_name
      )
      GenericsChecker._resolve_mono_fields(
        checker, cloned_decl, mono_struct_type
      )

      layouts_resolved = getattr(checker, "_layouts_resolved", True)
      if layouts_resolved:
        from sapphire.semantics.struct_layout_pass import StructLayoutPass

        StructLayoutPass.check_unboxed_recursion(checker, [mono_struct_type])
        StructLayoutPass.check_arena_field_ordering(checker, [mono_struct_type])
        StructLayoutPass.check_proto_fields(checker, [mono_struct_type])

      if checker.program:
        # Instantiate explicit impl methods before trait defaults to preserve
        # concrete registration precedence and record default_trait_members.
        cloned_impl_entries = [
          GenericsChecker._register_mono_impl_block(
            checker,
            decl,
            generic_struct_type,
            mono_struct_type,
            mangled_name,
            type_arg_nodes,
            layouts_resolved,
          )
          for decl in list(checker.program.declarations)
          if isinstance(decl, ImplBlockNode)
          and decl.struct_name == generic_struct_type.name
        ]
        for cloned_impl, raw_trait_type in cloned_impl_entries:
          if (
            isinstance(raw_trait_type, TraitType)
            and raw_trait_type.default_methods
          ):
            GenericsChecker._register_mono_trait_defaults(
              checker, cloned_impl, raw_trait_type, mono_struct_type,
              mangled_name,
            )
          checker._mono_instantiation_notes[id(cloned_impl)] = inst_span
          checker.program.declarations.append(cloned_impl)
        checker.program.declarations.append(cloned_decl)

    return mono_struct_type

  @staticmethod
  def _monomorphize_cross_module_function(
    checker: Any,
    func_sym: FunctionSymbol,
    resolved_type_args: list[Type],
    mangled_name: str,
    def_session: tuple[Any, str, Any],
  ) -> str:
    """Delegates function monomorphization to the defining module's checker."""
    sub_ast, _, def_checker = def_session
    def_root = _root_scope(def_checker)
    caller_root = _root_scope(checker)

    def_existing = def_root.lookup(mangled_name)
    if def_existing and isinstance(def_existing, FunctionSymbol):
      caller_root.define(mangled_name, def_existing)
      return mangled_name

    unqualified_type_args, injected_types = prepare_cross_module_type_args(
      def_root, resolved_type_args
    )
    prev_err_count = len(def_checker.errors)
    prev_diag_count = len(def_checker.diagnostics)
    saved_def_depth = def_checker._mono_depth
    def_checker._mono_depth = max(saved_def_depth, checker._mono_depth)
    try:
      res_name = GenericsChecker.monomorphize_function(
        def_checker, func_sym, unqualified_type_args, resolved_type_args
      )
      _export_mono_symbol_from_ast(sub_ast, res_name)
      from sapphire.semantics.lowering_planner import populate_lowering_plans

      populate_lowering_plans(sub_ast, def_checker.context)
    finally:
      def_checker._mono_depth = saved_def_depth
      for t_name in injected_types:
        def_root.types.pop(t_name, None)

    _merge_cross_module_diagnostics(
      checker, def_checker, prev_err_count, prev_diag_count
    )
    def_mono_sym = def_root.lookup(res_name)
    if isinstance(def_mono_sym, FunctionSymbol):
      caller_root.define(res_name, def_mono_sym)
    return res_name

  @staticmethod
  def monomorphize_function(
    checker: Any,
    func_sym: FunctionSymbol,
    type_arg_nodes: list[TypeNode],
    resolved_type_args: list[Type],
  ) -> str:
    """Monomorphizes a generic function template for concrete type arguments."""
    if len(resolved_type_args) != len(func_sym.type_params):
      checker.error(
        f"Generic function '{func_sym.name}' expects "
        f"{len(func_sym.type_params)} type argument(s), got "
        f"{len(resolved_type_args)}."
      )
      return func_sym.name

    mangled_name = mangle_generic_name(func_sym.name, resolved_type_args)
    def_session = GenericsChecker._find_defining_func_session(checker, func_sym)
    if def_session is not None:
      return GenericsChecker._monomorphize_cross_module_function(
        checker, func_sym, resolved_type_args, mangled_name, def_session
      )

    root_scope = _root_scope(checker)
    existing = root_scope.lookup_current(mangled_name)
    if (
      existing
      and isinstance(existing, FunctionSymbol)
      and existing.scope_defined is root_scope
    ):
      return mangled_name

    if checker._mono_depth >= MAX_MONO_DEPTH:
      checker.error(
        f"Maximum generic monomorphization recursion depth ({MAX_MONO_DEPTH}) "
        f"exceeded while instantiating '{mangled_name}'."
      )
      return func_sym.name

    if not func_sym.ast_decl:  # pragma: no cover
      return func_sym.name

    param_map = dict(zip(func_sym.type_params, type_arg_nodes, strict=False))
    cloned_func = substitute_ast(func_sym.ast_decl, param_map)
    cloned_func.name = mangled_name
    cloned_func.type_params = []
    cloned_func.is_monomorphized = True

    with (
      _instantiation_frame(
        checker, func_sym.name, func_sym.type_params, resolved_type_args
      ),
      _clean_root_checker_frame(checker, root_scope),
    ):
      p_types = [
        checker._reject_non_value_type(
          checker._resolve_type_node(p.param_type),
          f"the type of parameter '{p.name}'",
          node=p,
        )
        for p in cloned_func.parameters
      ]
      ret_t = checker._resolve_return_types(cloned_func)
      mono_func_type = FunctionType(
        p_types,
        ret_t,
        [p.is_mutable for p in cloned_func.parameters],
        [p.name for p in cloned_func.parameters],
        num_defaults=sum(
          1 for p in cloned_func.parameters if p.default_expr is not None
        ),
        param_defaults=[p.default_expr for p in cloned_func.parameters],
        ast_decl=cloned_func,
      )
      root_scope.define(
        mangled_name,
        FunctionSymbol(mangled_name, mono_func_type, ast_decl=cloned_func),
      )
      checker.context.already_type_checked_funcs.add(cloned_func)
      if checker.program:
        checker.program.declarations.append(cloned_func)

      if hasattr(checker, "_register_monomorphized_global_accesses"):
        checker._register_monomorphized_global_accesses(
          mangled_name, cloned_func
        )
      checker.visit_FuncDeclNode(cloned_func)
      # Re-scan after body checking so nested generic calls rewritten to
      # mangled callee names are included in the transitive global graph.
      if hasattr(checker, "_register_monomorphized_global_accesses"):
        checker._register_monomorphized_global_accesses(
          mangled_name, cloned_func
        )
    return mangled_name
