"""Generics substitution and monomorphization helper module for Sapphire.

Decouples generic AST type parameter substitution and mangling from the
monolithic TypeChecker.
"""

import copy
from dataclasses import fields as dataclass_fields
from typing import Any

from sapphire.parser.ast import (
  ASTNode,
  BasicTypeNode,
  ImplBlockNode,
  TraitMemberNode,
  TypeNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.symbol_table import (
  ArrayType,
  EnumType,
  FunctionSymbol,
  FunctionType,
  MapType,
  NoneType,
  OptionalType,
  PrimitiveType,
  StructField,
  StructMethod,
  StructSymbol,
  StructType,
  TraitType,
  Type,
)

MAX_MONO_DEPTH = 32


class GenericsChecker:
  """Helper class for generic AST substitutions and type mangling."""

  @staticmethod
  def substitute_ast(node: Any, param_map: dict[str, TypeNode]) -> Any:
    """Recursively replaces generic parameter identifiers with concrete
    TypeNodes
    in an AST snippet.
    """
    if node is None:
      return None
    if isinstance(node, BasicTypeNode):
      if node.name in param_map:
        return copy.deepcopy(param_map[node.name])
      if node.type_args:
        new_args = [
          GenericsChecker.substitute_ast(t, param_map) for t in node.type_args
        ]
        new_node = copy.deepcopy(node)
        new_node.type_args = new_args
        return new_node
      return copy.deepcopy(node)
    if isinstance(node, list):
      return [GenericsChecker.substitute_ast(item, param_map) for item in node]
    if isinstance(node, ASTNode):
      new_node = copy.copy(node)
      for f in dataclass_fields(node):
        v = getattr(node, f.name)
        if isinstance(v, (ASTNode, list)):
          setattr(
            new_node, f.name, GenericsChecker.substitute_ast(v, param_map)
          )
        else:
          setattr(new_node, f.name, v)
      return new_node
    return copy.deepcopy(node)

  @staticmethod
  def mangle_type_name(type_obj: Type) -> str:
    """Recursively converts a semantic Type into a clean, valid identifier
    string
    component.
    """
    if isinstance(type_obj, OptionalType):
      return f"Opt_{GenericsChecker.mangle_type_name(type_obj.base_type)}"
    elif isinstance(type_obj, ArrayType):
      if type_obj.is_fixed_size and type_obj.size is not None:
        elem_m = GenericsChecker.mangle_type_name(type_obj.element_type)
        return f"FixedArr_{type_obj.size}_{elem_m}"
      return f"Arr_{GenericsChecker.mangle_type_name(type_obj.element_type)}"
    elif isinstance(type_obj, MapType):
      key_m = GenericsChecker.mangle_type_name(type_obj.key_type)
      val_m = GenericsChecker.mangle_type_name(type_obj.value_type)
      return f"Map_{key_m}_{val_m}"
    elif isinstance(type_obj, FunctionType):
      muts = type_obj.param_mutabilities or [False] * len(type_obj.param_types)
      p_str = "_".join(
        (
          f"var_{GenericsChecker.mangle_type_name(t)}"
          if is_m
          else GenericsChecker.mangle_type_name(t)
        )
        for t, is_m in zip(type_obj.param_types, muts, strict=False)
      )
      r_str = (
        "_".join(
          GenericsChecker.mangle_type_name(t) for t in type_obj.return_types
        )
        or "void"
      )
      return f"Fn_{p_str}_to_{r_str}"
    else:
      raw = str(type_obj)
      clean = "".join(c if c.isalnum() else "_" for c in raw)
      clean = "_".join(filter(None, clean.split("_")))
      return clean or "type"

  @staticmethod
  def _build_impl_param_map(
    decl: ImplBlockNode,
    generic_struct_type: StructType,
    type_arg_nodes: list[TypeNode],
  ) -> dict[str, TypeNode]:
    """Builds a substitution map keyed by the impl block's own type parameters.
    """
    impl_map = dict(
      zip(generic_struct_type.type_params, type_arg_nodes, strict=False)
    )
    struct_args = decl.struct_type_args
    if len(struct_args) == len(type_arg_nodes):
      for s_arg, t_node in zip(struct_args, type_arg_nodes, strict=False):
        if isinstance(s_arg, BasicTypeNode) and not s_arg.type_args:
          impl_map[s_arg.name] = t_node
    elif decl.type_params and len(decl.type_params) == len(type_arg_nodes):
      for tp_name, t_node in zip(
        decl.type_params, type_arg_nodes, strict=False
      ):
        impl_map[tp_name] = t_node
    return impl_map

  @staticmethod
  def _is_void_return(ret_t: list[Type]) -> bool:
    return len(ret_t) == 0 or (
      len(ret_t) == 1
      and (
        isinstance(ret_t[0], NoneType)
        or (
          isinstance(ret_t[0], PrimitiveType)
          and ret_t[0].name in ("none", "void")
        )
      )
    )

  @staticmethod
  def monomorphize_struct(
    checker: Any,
    generic_struct_type: StructType,
    type_arg_nodes: list[TypeNode],
    resolved_type_args: list[Type],
  ) -> StructType:
    """Monomorphizes a generic struct template for a specific set of concrete
    type
    arguments.
    """
    if len(resolved_type_args) != len(generic_struct_type.type_params):
      checker.error(
        f"Generic struct '{generic_struct_type.name}' expects "
        f"{len(generic_struct_type.type_params)} type argument(s), got "
        f"{len(resolved_type_args)}."
      )
      return generic_struct_type

    arg_names = [
      GenericsChecker.mangle_type_name(t) for t in resolved_type_args
    ]
    mangled_name = f"{generic_struct_type.name}__{'_'.join(arg_names)}"
    existing = checker.symbol_table.lookup_type(mangled_name)
    if existing and isinstance(existing, StructType):
      return existing

    # Cross-module generic struct monomorphization: delegate to the defining
    # module's checker so its impl blocks, module imports, and constants are
    # all in scope, then register the resulting StructType locally as well.
    def_mod = generic_struct_type.defining_module
    sessions = getattr(checker, "_imported_module_sessions", None)
    if (
      def_mod
      and sessions is not None
      and def_mod in sessions
      and sessions[def_mod][2] is not checker
    ):
      sub_ast, _, def_checker = sessions[def_mod]
      def_existing = def_checker.symbol_table.lookup_type(mangled_name)
      if def_existing and isinstance(def_existing, StructType):
        root_scope = checker.symbol_table.current_scope
        while root_scope.parent:
          root_scope = root_scope.parent
        root_scope.define_type(mangled_name, def_existing)
        root_scope.define(
          mangled_name, StructSymbol(mangled_name, def_existing)
        )
        return def_existing

      # Ensure concrete type arguments from the importing module (e.g. local
      # structs) are temporarily visible in def_checker's type scope.
      def_root = def_checker.symbol_table.current_scope
      while def_root.parent:
        def_root = def_root.parent
      injected_types: list[str] = []
      unqualified_type_args: list[TypeNode] = []
      for t_node, t_val in zip(
        type_arg_nodes, resolved_type_args, strict=False
      ):
        if isinstance(t_val, (StructType, EnumType, TraitType)):
          if def_root.lookup_type(t_val.name) is None:
            def_root.define_type(t_val.name, t_val)
            injected_types.append(t_val.name)
          unqualified_type_args.append(BasicTypeNode(name=t_val.name))
        else:
          unqualified_type_args.append(t_node)

      prev_decl_count = len(def_checker.program.declarations)
      prev_err_count = len(def_checker.errors)
      try:
        mono_type = GenericsChecker.monomorphize_struct(
          def_checker,
          generic_struct_type,
          unqualified_type_args,
          resolved_type_args,
        )
        # Type-check the newly appended monomorphized struct & impl blocks
        # since def_checker has already finished its main pass.
        new_decls = list(def_checker.program.declarations[prev_decl_count:])
        for new_d in new_decls:
          def_checker.visit(new_d)
        # Export the monomorphized struct from the defining module if it uses
        # an explicit export block.
        if sub_ast.export_block is not None:
          from sapphire.parser.ast import ExportSpecifierNode

          already_exported = any(
            s.symbol == mangled_name for s in sub_ast.export_block.specifiers
          )
          if not already_exported:
            sub_ast.export_block.specifiers.append(
              ExportSpecifierNode(symbol=mangled_name)
            )
      finally:
        for t_name in injected_types:
          def_root.types.pop(t_name, None)

      for err in def_checker.errors[prev_err_count:]:
        if err not in checker.errors:
          checker.errors.append(err)

      root_scope = checker.symbol_table.current_scope
      while root_scope.parent:
        root_scope = root_scope.parent
      root_scope.define_type(mangled_name, mono_type)
      root_scope.define(mangled_name, StructSymbol(mangled_name, mono_type))
      return mono_type

    mono_depth = checker._mono_depth
    if mono_depth >= MAX_MONO_DEPTH:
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
    cloned_decl = GenericsChecker.substitute_ast(
      generic_struct_type.ast_decl, param_map
    )
    cloned_decl.name = mangled_name
    cloned_decl.type_params = []
    cloned_decl.is_monomorphized = True

    mono_struct_type = StructType(
      mangled_name,
      parent_names=cloned_decl.parent_names,
      is_prototype=cloned_decl.is_prototype,
      defining_module=generic_struct_type.defining_module,
    )
    root_scope = checker.symbol_table.current_scope
    while root_scope.parent:
      root_scope = root_scope.parent
    root_scope.define_type(mangled_name, mono_struct_type)
    root_scope.define(
      mangled_name, StructSymbol(mangled_name, mono_struct_type)
    )

    from sapphire.common.diagnostics import RelatedSpan

    bindings = ", ".join(
      f"{p} = {t}"
      for p, t in zip(
        generic_struct_type.type_params, resolved_type_args, strict=False
      )
    )
    inst_label = (
      f"{generic_struct_type.name}"
      f"<{', '.join(str(t) for t in resolved_type_args)}>"
    )
    call_site = getattr(checker, "_current_node", None)
    inst_span = RelatedSpan(
      message=f"while instantiating '{inst_label}' ({bindings})",
      file_path=getattr(checker, "source_file_path", None),
      line=getattr(call_site, "start_line", None),
      column=getattr(call_site, "start_column", None),
      length=getattr(call_site, "length", None),
    )

    old_mono = checker._in_monomorphization
    checker._in_monomorphization = True
    checker._mono_depth = mono_depth + 1
    checker._instantiation_stack.append(inst_span)
    checker._mono_instantiation_notes[id(cloned_decl)] = inst_span
    try:
      # Inherit fields and parent_types from parent structs
      if cloned_decl.parent_names:
        for parent_name in cloned_decl.parent_names:
          p_type = checker.symbol_table.lookup_type(parent_name)
          if isinstance(p_type, StructType):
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
          else:
            checker.error(
              f"Parent struct '{parent_name}' not found for "
              f"'{mono_struct_type.name}'."
            )

      # Resolve fields for monomorphized struct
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
      canonical_fields = [
        (
          f_name,
          isinstance(f_obj.field_type, OptionalType)
          and f_obj.has_explicit_default,
        )
        for f_name, f_obj in mono_struct_type.fields.items()
      ]
      checker.context.canonical_struct_fields[cloned_decl] = canonical_fields

      layouts_resolved = getattr(checker, "_layouts_resolved", True)
      if layouts_resolved:
        from sapphire.semantics.struct_layout_pass import StructLayoutPass

        StructLayoutPass.check_unboxed_recursion(checker, [mono_struct_type])
        StructLayoutPass.check_arena_field_ordering(checker, [mono_struct_type])
        StructLayoutPass.check_proto_fields(checker, [mono_struct_type])

      # Instantiate generic impl blocks matching generic_struct_type.name
      if checker.program:
        for decl in list(checker.program.declarations):
          if (
            isinstance(decl, ImplBlockNode)
            and decl.struct_name == generic_struct_type.name
          ):
            impl_param_map = GenericsChecker._build_impl_param_map(
              decl, generic_struct_type, type_arg_nodes
            )
            cloned_impl = GenericsChecker.substitute_ast(decl, impl_param_map)
            cloned_impl.struct_name = mangled_name
            cloned_impl.type_params = []
            cloned_impl.struct_type_args = []
            cloned_impl.is_monomorphized = True

            trait_type = None
            if cloned_impl.trait_name:
              trait_type = checker.symbol_table.lookup_type(
                cloned_impl.trait_name
              )
              if isinstance(trait_type, TraitType):
                mono_struct_type.implemented_traits.add(trait_type.name)
                mono_struct_type.implemented_trait_types[trait_type.name] = (
                  trait_type
                )
                trait_type.add_implementor(mono_struct_type)
                if (
                  layouts_resolved
                  and not trait_type.is_arena_safe
                  and ArenaChecker.type_can_hold_arena_ref(
                    mono_struct_type, is_box_check=True
                  )
                ):
                  checker.error(
                    f"Arena-backed type '{mono_struct_type.name}' cannot "
                    f"implement heap-safe trait '{trait_type.name}'; annotate "
                    "the trait with '@arena_safe' to allow proto/arena "
                    "implementors.",
                    node=cloned_impl,
                  )
                if layouts_resolved and mono_struct_type.is_move_only_type(
                  checker.symbol_table
                ):
                  checker.error(
                    f"Move-only type '{mono_struct_type.name}' cannot "
                    f"implement trait '{trait_type.name}'; traits require "
                    "copyable implementors (use generic '<T>' functions for "
                    "move-only types).",
                    node=cloned_impl,
                  )
              else:
                checker.error(
                  "Cannot implement undefined trait "
                  f"'{cloned_impl.trait_name}'."
                )

            for member in cloned_impl.members:
              if trait_type and member.func_decl.name in trait_type.methods:
                trait_method = trait_type.methods[member.func_decl.name]
                if (
                  member.modifier is None
                  and isinstance(trait_method.ast_decl, TraitMemberNode)
                  and trait_method.ast_decl.modifier == "static"
                ):
                  member.modifier = "static"
              func_decl = member.func_decl
              p_types = [
                checker._resolve_type_node(p.param_type)
                for p in func_decl.parameters
              ]
              ret_t = checker._resolve_return_types(func_decl)
              num_defaults = sum(
                1 for p in func_decl.parameters if p.default_expr is not None
              )
              param_defaults = [p.default_expr for p in func_decl.parameters]
              sig = FunctionType(
                p_types,
                ret_t,
                [p.is_mutable for p in func_decl.parameters],
                [p.name for p in func_decl.parameters],
                num_defaults=num_defaults,
                param_defaults=param_defaults,
                ast_decl=func_decl,
              )

              if func_decl.name == "__del__":
                if mono_struct_type.is_prototype:
                  checker.error(
                    f"Destructor '__del__' cannot be defined on 'proto' "
                    f"'{mono_struct_type.name}'; arenas perform bulk teardown "
                    "without per-proto destructors (use a stack 'struct' for "
                    "RAII).",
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
              elif func_decl.name == "__init__":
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
              elif func_decl.name == "__copy__":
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
                    f"Copy hook '__copy__' must return "
                    f"'{mono_struct_type.name}'."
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
                  trait_type.name if isinstance(trait_type, TraitType) else None
                ),
              )
            if isinstance(trait_type, TraitType):
              for def_name, def_member in trait_type.default_methods.items():
                if def_name not in mono_struct_type.methods:
                  def_sig = trait_type.methods.get(def_name)
                  if def_sig is not None:
                    mono_struct_type.methods[def_name] = StructMethod(
                      def_name,
                      def_sig,
                      def_member.modifier,
                      impl_trait_name=trait_type.name,
                    )
            checker._mono_instantiation_notes[id(cloned_impl)] = inst_span
            checker.program.declarations.append(cloned_impl)

        checker.program.declarations.append(cloned_decl)
    finally:
      checker._instantiation_stack.pop()
      checker._mono_depth = mono_depth
      checker._in_monomorphization = old_mono

    return mono_struct_type

  @staticmethod
  def monomorphize_function(
    checker: Any,
    func_sym: FunctionSymbol,
    type_arg_nodes: list[TypeNode],
    resolved_type_args: list[Type],
  ) -> str:
    """Monomorphizes a generic function template for a specific set of concrete
    type arguments.
    """
    if len(resolved_type_args) != len(func_sym.type_params):
      checker.error(
        f"Generic function '{func_sym.name}' expects "
        f"{len(func_sym.type_params)} type argument(s), got "
        f"{len(resolved_type_args)}."
      )
      return func_sym.name

    arg_names = [
      GenericsChecker.mangle_type_name(t) for t in resolved_type_args
    ]
    mangled_name = f"{func_sym.name}__{'_'.join(arg_names)}"
    existing = checker.symbol_table.lookup(mangled_name)
    if existing and isinstance(existing, FunctionSymbol):
      return mangled_name

    mono_depth = checker._mono_depth
    if mono_depth >= MAX_MONO_DEPTH:
      checker.error(
        f"Maximum generic monomorphization recursion depth ({MAX_MONO_DEPTH}) "
        f"exceeded while instantiating '{mangled_name}'."
      )
      return func_sym.name

    if not func_sym.ast_decl:  # pragma: no cover
      return func_sym.name

    from sapphire.common.diagnostics import RelatedSpan

    bindings = ", ".join(
      f"{p} = {t}"
      for p, t in zip(func_sym.type_params, resolved_type_args, strict=False)
    )
    inst_label = (
      f"{func_sym.name}<{', '.join(str(t) for t in resolved_type_args)}>"
    )
    call_site = getattr(checker, "_current_node", None)
    inst_span = RelatedSpan(
      message=f"while instantiating '{inst_label}' ({bindings})",
      file_path=getattr(checker, "source_file_path", None),
      line=getattr(call_site, "start_line", None),
      column=getattr(call_site, "start_column", None),
      length=getattr(call_site, "length", None),
    )

    param_map = dict(zip(func_sym.type_params, type_arg_nodes, strict=False))
    cloned_func = GenericsChecker.substitute_ast(func_sym.ast_decl, param_map)
    cloned_func.name = mangled_name
    cloned_func.type_params = []
    cloned_func.is_monomorphized = True

    root_scope = checker.symbol_table.current_scope
    while root_scope.parent:
      root_scope = root_scope.parent

    old_mono = checker._in_monomorphization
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

    checker._in_monomorphization = True
    checker._mono_depth = mono_depth + 1
    checker._instantiation_stack.append(inst_span)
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
      p_types = [
        checker._resolve_type_node(p.param_type) for p in cloned_func.parameters
      ]
      ret_t = checker._resolve_return_types(cloned_func)
      num_defaults = sum(
        1 for p in cloned_func.parameters if p.default_expr is not None
      )
      param_defaults = [p.default_expr for p in cloned_func.parameters]
      mono_func_type = FunctionType(
        p_types,
        ret_t,
        [p.is_mutable for p in cloned_func.parameters],
        [p.name for p in cloned_func.parameters],
        num_defaults=num_defaults,
        param_defaults=param_defaults,
        ast_decl=cloned_func,
      )
      mono_func_sym = FunctionSymbol(
        mangled_name, mono_func_type, ast_decl=cloned_func
      )
      root_scope.define(mangled_name, mono_func_sym)

      checker.context.already_type_checked_funcs.add(cloned_func)
      if checker.program:
        checker.program.declarations.append(cloned_func)

      # Type check the body of the monomorphized function in clean root scope
      checker.visit_FuncDeclNode(cloned_func)
    finally:
      checker._instantiation_stack.pop()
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
      checker._mono_depth = mono_depth
      checker._in_monomorphization = old_mono
    return mangled_name
