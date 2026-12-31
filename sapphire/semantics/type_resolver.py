"""Type resolution and pre-pass global/lambda analysis for TypeChecker."""

from __future__ import annotations

from typing import Any

from sapphire.parser.ast import (
  ArrayTypeNode,
  ASTNode,
  BasicTypeNode,
  FuncDeclNode,
  FunctionTypeNode,
  IdentifierNode,
  ImplBlockNode,
  LambdaNode,
  MapTypeNode,
  OptionalTypeNode,
  StructFieldNode,
  TraitMemberNode,
  TypeNode,
  VarDeclNode,
)
from sapphire.semantics.impl_registrar import ImplRegistrarMixin
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  EnumSymbol,
  EnumType,
  ErrorType,
  FunctionType,
  GenericTypeParameter,
  MapType,
  ModuleSymbol,
  MultiReturnType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StringType,
  StructSymbol,
  StructType,
  Symbol,
  TraitSymbol,
  TraitType,
  Type,
  VariableSymbol,
  WeakRefType,
  is_void_or_none_return,
  is_void_type,
)


class TypeResolverMixin(ImplRegistrarMixin):
  """Provides type-node resolution and global/lambda static analysis helpers."""

  def _reject_non_value_type(
    self, t: Type, context_desc: str, node: ASTNode | None = None
  ) -> Type:
    """Reports an error if *t* is ``void`` or ``none`` in a value position."""
    if is_void_type(t) or isinstance(t, NoneType):
      self.error(f"Cannot use '{t}' as {context_desc}.", node=node)
      return ErrorType()
    return t

  def _validate_map_key_type(
    self, k_t: Type, node: ASTNode | None = None
  ) -> Type:
    """Enforces SPEC.md's ``String | int | enum`` map key restriction."""
    if isinstance(k_t, (ErrorType, GenericTypeParameter, StringType, EnumType)):
      return k_t
    if isinstance(k_t, PrimitiveType) and k_t.name == "int":
      return k_t
    self.error("Map key must be a string, int, or enum.", node=node)
    return ErrorType()

  def _resolve_map_type(
    self, key_node: TypeNode, val_node: TypeNode, node: ASTNode
  ) -> MapType:
    """Resolves a map type and enforces SPEC.md value and key constraints."""
    k_t = self._validate_map_key_type(
      self._reject_non_value_type(
        self._resolve_type_node(key_node), "a map key type", node=node
      ),
      node=node,
    )
    v_t = self._reject_non_value_type(
      self._resolve_type_node(val_node), "a map value type", node=node
    )
    return MapType(k_t, v_t)

  def _resolve_field_type(self, f: StructFieldNode, struct_name: str) -> Type:
    """Resolves struct field type from explicit annotation or infers it from
    default expression.
    """
    if f.field_type:
      ftype = self._reject_non_value_type(
        self._resolve_type_node(f.field_type),
        f"the type of struct field '{f.name}'",
        node=f,
      )
      if f.default_expr:
        old_expected = self.expected_type
        self.expected_type = ftype
        try:
          expr_type = self.visit(f.default_expr)
        finally:
          self.expected_type = old_expected
        if not expr_type.is_compatible(ftype):
          self.error(
            f"Default expression of type '{expr_type}' is not compatible with "
            f"field '{f.name}' of type '{ftype}'.",
            node=f,
          )
      return ftype
    elif f.default_expr:
      ftype = self.visit(f.default_expr)
      if isinstance(ftype, NoneType) or is_void_type(ftype):
        self.error(
          f"Cannot infer type of struct field '{f.name}' from '{ftype}' alone. "
          "Specify an explicit type annotation.",
          node=f,
        )
        return PrimitiveType("none")
      return ftype
    else:
      self.error(
        f"Struct field '{f.name}' in struct '{struct_name}' requires an "
        "explicit type annotation or a default value.",
        node=f,
      )
      return PrimitiveType("none")

  def _has_implicit_default_value(self, ftype: Type) -> bool:
    if isinstance(ftype, (OptionalType, StringType)):
      return True
    return bool(
      isinstance(ftype, PrimitiveType)
      and ftype.name in ("int", "float", "bool")
    )

  def _get_impl_type_params(self, decl: ImplBlockNode) -> list[str]:
    type_params = list(decl.type_params) if decl.type_params else []
    struct_type = self.symbol_table.lookup_type(decl.struct_name)
    trait_type = (
      self.symbol_table.lookup_type(decl.trait_name)
      if decl.trait_name
      else None
    )
    struct_is_generic = isinstance(struct_type, StructType) and bool(
      struct_type.type_params
    )
    trait_tparams = (
      set(trait_type.type_params)
      if isinstance(trait_type, TraitType) and trait_type.type_params
      else set()
    )
    builtin_type_names = {
      "int",
      "float",
      "String",
      "bool",
      "none",
      "void",
      "Array",
      "Map",
      "Coroutine",
      "Ref",
      "SharedRef",
      "WeakRef",
      "Arena",
      "Range",
    }
    struct_tparams = (
      set(struct_type.type_params)
      if isinstance(struct_type, StructType) and struct_type.type_params
      else set()
    )
    if struct_is_generic:
      for arg in decl.struct_type_args + decl.trait_type_args:
        if (
          (
            isinstance(arg, BasicTypeNode)
            and arg.name not in builtin_type_names
          )
          and (
            arg.name in struct_tparams
            or (
              "." not in arg.name
              and self.symbol_table.lookup_type(arg.name) is None
            )
          )
          and arg.name not in type_params
        ):
          type_params.append(arg.name)
    elif trait_tparams:
      # For concrete structs implementing a generic trait (`impl Trait<T> for
      # S`),
      # only treat unresolved type args that match the trait's declared type
      # parameter names as generic; typos like `impl Trait<Typo> for S` remain
      # undefined-type errors.
      for arg in decl.trait_type_args:
        if (
          isinstance(arg, BasicTypeNode)
          and arg.name in trait_tparams
          and self.symbol_table.lookup_type(arg.name) is None
        ) and arg.name not in type_params:
          type_params.append(arg.name)
    decl.type_params = type_params
    return type_params

  @staticmethod
  def _contains_generic_type_param(t: Type) -> bool:
    """Returns True if *t* recursively contains any GenericTypeParameter."""
    if isinstance(t, GenericTypeParameter):
      return True
    if isinstance(t, OptionalType):
      return TypeResolverMixin._contains_generic_type_param(t.base_type)
    if isinstance(t, ArrayType):
      return TypeResolverMixin._contains_generic_type_param(t.element_type)
    if isinstance(t, MapType):
      return TypeResolverMixin._contains_generic_type_param(
        t.key_type
      ) or TypeResolverMixin._contains_generic_type_param(t.value_type)
    if isinstance(t, (RefType, SharedRefType, WeakRefType)):
      return TypeResolverMixin._contains_generic_type_param(t.inner_type)
    if isinstance(t, CoroutineType):
      return TypeResolverMixin._contains_generic_type_param(t.yield_type)
    if isinstance(t, MultiReturnType):
      return any(
        TypeResolverMixin._contains_generic_type_param(sub) for sub in t.types
      )
    if isinstance(t, FunctionType):
      return any(
        TypeResolverMixin._contains_generic_type_param(p) for p in t.param_types
      ) or TypeResolverMixin._contains_generic_type_param(t.return_type)
    if isinstance(t, StructType) and t.type_args:
      return any(
        TypeResolverMixin._contains_generic_type_param(a) for a in t.type_args
      )
    if isinstance(t, TraitType) and t.type_args:
      return any(
        TypeResolverMixin._contains_generic_type_param(a) for a in t.type_args
      )
    return False

  @staticmethod
  def _make_parameterized_struct(
    base_struct: StructType, resolved_type_args: list[Type]
  ) -> StructType:
    """Creates an unmonomorphized parameterized StructType placeholder."""
    param_st = StructType(
      base_struct.name,
      parent_names=base_struct.parent_names,
      is_prototype=base_struct.is_prototype,
      comments=base_struct.comments,
      type_params=list(base_struct.type_params),
      ast_decl=base_struct.ast_decl,
      defining_module=base_struct.defining_module,
      is_imported=base_struct.is_imported,
    )
    param_st.generic_base = base_struct
    param_st.type_args = list(resolved_type_args)
    return param_st

  @staticmethod
  def _trait_arg_cache_key(t: Type) -> Any:
    """Builds a hashable structural key for trait instantiation memoization."""
    if isinstance(t, OptionalType):
      return ("opt", TypeResolverMixin._trait_arg_cache_key(t.base_type))
    if isinstance(t, ArrayType):
      return (
        "arr",
        t.is_fixed_size,
        t.size if t.is_fixed_size else None,
        TypeResolverMixin._trait_arg_cache_key(t.element_type),
      )
    if isinstance(t, MapType):
      return (
        "map",
        TypeResolverMixin._trait_arg_cache_key(t.key_type),
        TypeResolverMixin._trait_arg_cache_key(t.value_type),
      )
    if isinstance(t, (RefType, SharedRefType, WeakRefType)):
      return (
        type(t).__name__,
        TypeResolverMixin._trait_arg_cache_key(t.inner_type),
      )
    if isinstance(t, CoroutineType):
      return ("coro", TypeResolverMixin._trait_arg_cache_key(t.yield_type))
    if isinstance(t, FunctionType):
      return (
        "fn",
        tuple(TypeResolverMixin._trait_arg_cache_key(p) for p in t.param_types),
        tuple(t.param_mutabilities),
        tuple(t.param_moves),
        TypeResolverMixin._trait_arg_cache_key(t.return_type),
      )
    if isinstance(t, StructType):
      return (
        "struct",
        t.defining_module,
        t.name,
        tuple(TypeResolverMixin._trait_arg_cache_key(a) for a in t.type_args)
        if (t.generic_base is not None and t.type_params)
        else (),
      )
    if isinstance(t, TraitType):
      return (
        "trait",
        t.defining_module,
        t.name,
        tuple(TypeResolverMixin._trait_arg_cache_key(a) for a in t.type_args),
      )
    return (type(t).__name__, repr(t), getattr(t, "defining_module", None))

  def _instantiate_trait_type(
    self,
    base_trait: TraitType,
    type_arg_nodes: list[TypeNode],
    resolved_type_args: list[Type] | None = None,
    node: ASTNode | None = None,
  ) -> TraitType:
    """Instantiates a generic TraitType with concrete/substituted type args."""
    template = base_trait.generic_base or base_trait
    if resolved_type_args is None:
      if len(type_arg_nodes) != len(template.type_params):
        self.error(
          f"Generic trait '{template.name}' expects "
          f"{len(template.type_params)} type argument(s), got "
          f"{len(type_arg_nodes)}.",
          node=node,
        )
        return template
      resolved_args = [self._resolve_type_node(t) for t in type_arg_nodes]
    else:
      if len(resolved_type_args) != len(template.type_params):
        self.error(
          f"Generic trait '{template.name}' expects "
          f"{len(template.type_params)} type argument(s), got "
          f"{len(resolved_type_args)}.",
          node=node,
        )
        return template
      resolved_args = list(resolved_type_args)

    cache: dict[tuple[int, tuple[Any, ...]], TraitType] = (
      getattr(self, "_trait_instantiations", None) or {}
    )
    self._trait_instantiations = cache
    cache_key = (
      id(template),
      tuple(self._trait_arg_cache_key(a) for a in resolved_args),
    )
    if (cached := cache.get(cache_key)) is not None:
      return cached

    inst = TraitType(
      template.name,
      comments=template.comments,
      type_params=[],
      ast_decl=template.ast_decl,
      defining_module=template.defining_module,
      is_arena_safe=template.is_arena_safe,
      is_extern_handle=template.is_extern_handle,
      type_args=resolved_args,
      generic_base=template,
    )
    inst.is_imported = template.is_imported
    inst.implementors = template.implementors
    inst.default_methods = template.default_methods
    # Register in cache before substituting method signatures so
    # self-referential generic traits terminate cleanly.
    cache[cache_key] = inst

    type_map = dict(zip(template.type_params, resolved_args, strict=False))
    for m_name, m_sig in template.methods.items():
      sub_sig = self._substitute_type_params(m_sig, type_map)
      if isinstance(sub_sig, FunctionType):
        if (
          sub_sig.has_self
          and sub_sig.param_types
          and sub_sig.param_types[0] is template
        ):
          sub_sig = FunctionType(
            [inst, *sub_sig.param_types[1:]],
            sub_sig.return_type,
            param_mutabilities=sub_sig.param_mutabilities,
            param_names=(
              sub_sig.param_names if sub_sig.has_named_params else None
            ),
            has_self=sub_sig.has_self,
            extern_name=sub_sig.extern_name,
            num_defaults=sub_sig.num_defaults,
            param_defaults=sub_sig.param_defaults,
            ast_decl=sub_sig.ast_decl,
            param_moves=sub_sig.param_moves,
          )
        inst.methods[m_name] = sub_sig
    return inst

  def _substitute_type_params(self, t: Type, type_map: dict[str, Type]) -> Type:
    if isinstance(t, GenericTypeParameter) and t.name in type_map:
      return type_map[t.name]
    if isinstance(t, OptionalType):
      return OptionalType(self._substitute_type_params(t.base_type, type_map))
    if isinstance(t, ArrayType):
      return ArrayType(
        self._substitute_type_params(t.element_type, type_map),
        size=t.size,
        is_fixed_size=t.is_fixed_size,
      )
    if isinstance(t, MapType):
      new_k = self._validate_map_key_type(
        self._substitute_type_params(t.key_type, type_map)
      )
      return MapType(
        new_k,
        self._substitute_type_params(t.value_type, type_map),
      )
    if isinstance(t, RefType):
      return RefType(self._substitute_type_params(t.inner_type, type_map))
    if isinstance(t, SharedRefType):
      return SharedRefType(self._substitute_type_params(t.inner_type, type_map))
    if isinstance(t, WeakRefType):
      return WeakRefType(self._substitute_type_params(t.inner_type, type_map))
    if isinstance(t, CoroutineType):
      return CoroutineType(self._substitute_type_params(t.yield_type, type_map))
    if isinstance(t, MultiReturnType):
      return MultiReturnType(
        [self._substitute_type_params(sub, type_map) for sub in t.types]
      )
    if isinstance(t, StructType):
      if t.generic_base is not None and t.type_args:
        new_args = [
          self._substitute_type_params(a, type_map) for a in t.type_args
        ]
        if not any(self._contains_generic_type_param(a) for a in new_args):
          arg_nodes = [self._type_to_type_node(a) for a in new_args]
          return self._monomorphize_struct(t.generic_base, arg_nodes, new_args)
        return self._make_parameterized_struct(t.generic_base, new_args)
      if t.type_params and all(tp in type_map for tp in t.type_params):
        new_args = [type_map[tp] for tp in t.type_params]
        if not any(self._contains_generic_type_param(a) for a in new_args):
          arg_nodes = [self._type_to_type_node(a) for a in new_args]
          return self._monomorphize_struct(t, arg_nodes, new_args)
        return self._make_parameterized_struct(t, new_args)
      return t
    if isinstance(t, TraitType):
      if t.type_args:
        base = t.generic_base or t
        new_args = [
          self._substitute_type_params(a, type_map) for a in t.type_args
        ]
        if new_args != t.type_args:
          return self._instantiate_trait_type(
            base, [], resolved_type_args=new_args
          )
        return t
      if t.type_params and all(tp in type_map for tp in t.type_params):
        new_args = [type_map[tp] for tp in t.type_params]
        return self._instantiate_trait_type(t, [], resolved_type_args=new_args)
      return t
    if isinstance(t, FunctionType):
      return FunctionType(
        [self._substitute_type_params(p, type_map) for p in t.param_types],
        self._substitute_type_params(t.return_type, type_map),
        param_mutabilities=t.param_mutabilities,
        param_names=(t.param_names if t.has_named_params else None),
        has_self=t.has_self,
        extern_name=t.extern_name,
        num_defaults=t.num_defaults,
        param_defaults=t.param_defaults,
        ast_decl=t.ast_decl,
        param_moves=t.param_moves,
      )
    return t

  @staticmethod
  def _is_void_return_list(ret_type: Any) -> bool:
    """Returns True if a resolved return-type list represents void/none."""
    return len(ret_type) == 0 or (
      len(ret_type) == 1 and is_void_or_none_return(ret_type[0])
    )

  def _resolve_return_types(self, node: Any) -> list[Type]:
    if isinstance(node, FunctionTypeNode):
      return [self._resolve_type_node(t) for t in node.return_types]
    if isinstance(node, (FuncDeclNode, TraitMemberNode)):
      if node.return_types:
        return [self._resolve_type_node(t) for t in node.return_types]
      return [PrimitiveType("none")]
    if isinstance(node, LambdaNode) and node.return_type:
      return [self._resolve_type_node(node.return_type)]
    return [PrimitiveType("none")]

  def _resolve_array_const_size(self, node: ArrayTypeNode) -> int | None:
    """Evaluates a compile-time constant identifier for `[T; N]`."""
    from sapphire.semantics.const_eval import eval_const_int

    size_path = node.size_expr or ""
    sym_table = self.symbol_table
    if "." in size_path:
      parts = size_path.split(".")
      mod_sym = self.symbol_table.lookup(parts[0])
      if not isinstance(mod_sym, ModuleSymbol):
        self.error(
          f"Undefined constant '{size_path}' in fixed-size array length.",
          node=node,
        )
        return None
      sym = mod_sym.lookup_export(parts[1])
      if sym is None:
        self.error(
          f"Module '{parts[0]}' does not export constant '{parts[1]}'.",
          node=node,
        )
        return None
      sessions = getattr(self, "_imported_module_sessions", None)
      if sessions:
        mod_key = getattr(mod_sym, "file_path", None) or mod_sym.module_path
        if mod_key in sessions:
          sym_table = sessions[mod_key][2].symbol_table
      ident_name = parts[1]
    else:
      sym = self.symbol_table.lookup(size_path)
      ident_name = size_path
      if sym is None:
        self.error(
          f"Undefined constant '{size_path}' in fixed-size array length.",
          node=node,
        )
        return None

    if not isinstance(sym, VariableSymbol) or sym.is_mutable:
      self.error(
        f"Fixed-size array length '{size_path}' must be an immutable "
        "compile-time constant integer.",
        node=node,
      )
      return None

    init_expr: ASTNode | None = IdentifierNode(ident_name)
    if isinstance(sym.ast_decl, VarDeclNode):
      decl = sym.ast_decl
      if decl.names and decl.exprs and len(decl.names) == len(decl.exprs):
        for b_name, b_expr in zip(decl.names, decl.exprs, strict=False):
          if b_name == ident_name:
            init_expr = b_expr
            break
      elif decl.expr is not None:
        init_expr = decl.expr
    val = eval_const_int(init_expr, sym_table)
    if val is None:
      self.error(
        f"Fixed-size array length '{size_path}' must evaluate to a "
        "compile-time constant integer.",
        node=node,
      )
      return None
    if val < 0:
      self.error(
        f"Fixed-size array length '{size_path}' cannot be negative "
        f"(got {val}).",
        node=node,
      )
      return None
    return val

  def _resolve_type_node(self, node: TypeNode | None) -> Type:
    """Helper to map an AST TypeNode into a semantic Type object."""
    res = self._do_resolve_type_node(node)
    if node and res:
      self.context.record_type(node, res)
    return res

  def _resolve_generic_nominal_type(
    self, resolved: Type, node: BasicTypeNode
  ) -> Type:
    """Applies generic type arguments on a resolved StructType or TraitType."""
    if not node.type_args:
      if isinstance(resolved, StructType) and resolved.type_params:
        self.error(
          f"Generic struct '{resolved.name}' requires "
          f"{len(resolved.type_params)} type argument(s).",
          node=node,
        )
      elif isinstance(resolved, TraitType) and resolved.type_params:
        self.error(
          f"Generic trait '{resolved.name}' requires "
          f"{len(resolved.type_params)} type argument(s).",
          node=node,
        )
      return resolved
    if isinstance(resolved, StructType) and resolved.type_params:
      resolved_type_args = [self._resolve_type_node(t) for t in node.type_args]
      if not any(
        self._contains_generic_type_param(t) for t in resolved_type_args
      ):
        return self._monomorphize_struct(
          resolved, node.type_args, resolved_type_args
        )
      if len(resolved_type_args) != len(resolved.type_params):
        self.error(
          f"Generic struct '{resolved.name}' expects "
          f"{len(resolved.type_params)} type argument(s), got "
          f"{len(resolved_type_args)}.",
          node=node,
        )
        return resolved
      return self._make_parameterized_struct(resolved, resolved_type_args)
    if isinstance(resolved, TraitType) and resolved.type_params:
      return self._instantiate_trait_type(resolved, node.type_args, node=node)
    self.error(
      f"Type '{node.name}' does not accept type arguments.",
      node=node,
    )
    return resolved

  def _resolve_qualified_type_node(self, node: BasicTypeNode) -> Type | None:
    """Resolves a module-qualified type (`mod.Type`), returning `None` if the
    prefix is not a `ModuleSymbol`.
    """
    parts = node.name.split(".")
    mod_sym = self.symbol_table.lookup(parts[0])
    if not isinstance(mod_sym, ModuleSymbol):
      return None
    exp_sym = mod_sym.lookup_export(parts[1])
    if exp_sym:
      is_type_alias = (
        isinstance(exp_sym, VariableSymbol) and exp_sym.is_type_alias
      )
      if (
        isinstance(exp_sym, (Type, StructSymbol, TraitSymbol, EnumSymbol))
        or is_type_alias
      ):
        resolved = (
          exp_sym.symbol_type if isinstance(exp_sym, Symbol) else exp_sym
        )
        return self._resolve_generic_nominal_type(resolved, node)
      self.error(
        f"Module '{parts[0]}' export '{parts[1]}' is not a type.", node=node
      )
      return PrimitiveType("none")
    if mod_sym.has_parse_error:
      # Suppress cascading missing-type diagnostics for a module whose parse
      # already failed with E_SYNTAX.
      return ErrorType()
    self.error(
      f"Module '{parts[0]}' does not export type '{parts[1]}'.", node=node
    )
    return PrimitiveType("none")

  def _resolve_basic_type_node(self, node: BasicTypeNode) -> Type:
    """Resolves builtin generic containers, refs, qualified, and nominal types.
    """
    if node.name == "Array":
      if len(node.type_args) != 1:
        self.error(
          f"'Array' expects 1 type argument, got {len(node.type_args)}.",
          node=node,
        )
        if not node.type_args:
          return ArrayType(ErrorType())
      elem = self._reject_non_value_type(
        self._resolve_type_node(node.type_args[0]),
        "an array element type",
        node=node,
      )
      return ArrayType(elem)
    if node.name == "Map":
      if len(node.type_args) != 2:
        self.error(
          f"'Map' expects 2 type arguments, got {len(node.type_args)}.",
          node=node,
        )
        if len(node.type_args) < 2:
          return MapType(ErrorType(), ErrorType())
      return self._resolve_map_type(node.type_args[0], node.type_args[1], node)
    if node.name == "Coroutine":
      if len(node.type_args) > 1:
        self.error(
          "'Coroutine' expects at most 1 type argument, "
          f"got {len(node.type_args)}.",
          node=node,
        )
      if node.type_args:
        return CoroutineType(self._resolve_type_node(node.type_args[0]))
      return CoroutineType(NoneType())
    if node.name in ("Ref", "SharedRef", "WeakRef"):
      ref_cls_map: dict[str, type[RefType | SharedRefType | WeakRefType]] = {
        "Ref": RefType,
        "SharedRef": SharedRefType,
        "WeakRef": WeakRefType,
      }
      ref_cls = ref_cls_map[node.name]
      if len(node.type_args) != 1:
        self.error(
          f"'{node.name}' expects 1 type argument, got {len(node.type_args)}.",
          node=node,
        )
        if not node.type_args:
          return ref_cls(NoneType())
      inner = self._reject_non_value_type(
        self._resolve_type_node(node.type_args[0]),
        f"a {node.name} inner type",
        node=node,
      )
      return ref_cls(inner)
    if "." in node.name:
      qual = self._resolve_qualified_type_node(node)
      if qual is not None:
        return qual
    # Type parameters are higher-kinded-free in Sapphire: reject `T<U>` before
    # falling through to generic struct/trait instantiation.
    resolved = self.symbol_table.lookup_type(node.name)
    if isinstance(resolved, GenericTypeParameter):
      if node.type_args:
        self.error(
          f"Type parameter '{node.name}' does not accept type arguments.",
          node=node,
        )
      return resolved
    if not resolved:
      self.error(f"Undefined type '{node.name}'.", node=node)
      return PrimitiveType("none")
    return self._resolve_generic_nominal_type(resolved, node)

  def _do_resolve_type_node(self, node: TypeNode | None) -> Type:
    if not node:
      return PrimitiveType("none")
    if isinstance(node, BasicTypeNode):
      return self._resolve_basic_type_node(node)
    if isinstance(node, OptionalTypeNode):
      base_t = self._reject_non_value_type(
        self._resolve_type_node(node.base_type),
        "an optional base type",
        node=node,
      )
      return OptionalType(base_t)
    if isinstance(node, ArrayTypeNode):
      elem_type = self._reject_non_value_type(
        self._resolve_type_node(node.element_type),
        "an array element type",
        node=node,
      )
      if node.size is not None:
        return ArrayType(elem_type, size=node.size, is_fixed_size=True)
      if node.size_expr is not None:
        resolved_size = self._resolve_array_const_size(node)
        return (
          ArrayType(elem_type, size=resolved_size, is_fixed_size=True)
          if resolved_size is not None
          else ArrayType(elem_type)
        )
      return ArrayType(elem_type)
    if isinstance(node, MapTypeNode):
      return self._resolve_map_type(node.key_type, node.val_type, node)
    if isinstance(node, FunctionTypeNode):
      return self._resolve_function_type_node(node)
    return PrimitiveType("none")

  def _resolve_function_type_node(self, node: FunctionTypeNode) -> FunctionType:
    """Resolves a `(move? T, ...) -> R` function type annotation."""
    p_types = [
      self._reject_non_value_type(
        self._resolve_type_node(t), "a function parameter type", node=t
      )
      for t in node.param_types
    ]
    return FunctionType(
      p_types,
      self._resolve_return_types(node),
      param_moves=list(node.param_moves),
    )

  # ==========================================
  # Visitor Dispatcher
  # ==========================================
