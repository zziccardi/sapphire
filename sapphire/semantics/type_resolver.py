"""Type resolution and pre-pass global/lambda analysis for TypeChecker."""

from dataclasses import fields as dataclass_fields
from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ArrayTypeNode,
  AssignmentNode,
  ASTNode,
  BasicTypeNode,
  BlockNode,
  CallNode,
  CloneNode,
  CopyNode,
  ForNode,
  FuncDeclNode,
  FunctionTypeNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  ImplBlockNode,
  LambdaNode,
  MapTypeNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  ProgramNode,
  StructDeclNode,
  StructFieldNode,
  StructInitializerNode,
  TraitDeclNode,
  TraitMemberNode,
  TypeNode,
  VarDeclNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  EnumSymbol,
  ErrorType,
  FunctionSymbol,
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
  StructMethod,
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

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


class TypeResolverMixin(_TypeCheckerBase):
  """Provides type-node resolution and global/lambda static analysis helpers."""

  def _reject_non_value_type(
    self, t: Type, context_desc: str, node: ASTNode | None = None
  ) -> Type:
    """Reports an error if *t* is ``void`` or ``none`` in a value position."""
    if is_void_type(t) or isinstance(t, NoneType):
      self.error(f"Cannot use '{t}' as {context_desc}.", node=node)
      return ErrorType()
    return t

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
    if isinstance(ftype, PrimitiveType) and ftype.name in (
      "int",
      "float",
      "bool",
    ):
      return True
    return False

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
          isinstance(arg, BasicTypeNode) and arg.name not in builtin_type_names
        ):
          if arg.name in struct_tparams or (
            "." not in arg.name
            and self.symbol_table.lookup_type(arg.name) is None
          ):
            if arg.name not in type_params:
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
        ):
          if arg.name not in type_params:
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
        tuple(
          TypeResolverMixin._trait_arg_cache_key(p) for p in t.param_types
        ),
        tuple(t.param_mutabilities),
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

    cache: dict[tuple[int, tuple[Any, ...]], TraitType] | None = getattr(
      self, "_trait_instantiations", None
    )
    if cache is None:
      cache = {}
      self._trait_instantiations = cache
    cache_key = (
      id(template),
      tuple(self._trait_arg_cache_key(a) for a in resolved_args),
    )
    cached = cache.get(cache_key)
    if cached is not None:
      return cached

    inst = TraitType(
      template.name,
      comments=template.comments,
      type_params=[],
      ast_decl=template.ast_decl,
      defining_module=template.defining_module,
      is_arena_safe=template.is_arena_safe,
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
      return MapType(
        self._substitute_type_params(t.key_type, type_map),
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
      )
    return t

  @staticmethod
  def _is_void_return_list(ret_type: Any) -> bool:
    """Returns True if a resolved return-type list represents void/none."""
    return len(ret_type) == 0 or (
      len(ret_type) == 1 and is_void_or_none_return(ret_type[0])
    )

  def _register_impl_methods(self, program: ProgramNode) -> None:
    """Sub-pass 2a: registers impl block methods onto target structs."""
    for decl in list(program.declarations):
      if not isinstance(decl, ImplBlockNode) or decl.is_monomorphized:
        continue
      for member in decl.members:
        self._validate_parameter_defaults(member.func_decl.parameters)
      if self._get_impl_type_params(decl):
        generic_st = self.symbol_table.lookup_type(decl.struct_name)
        if isinstance(generic_st, StructType) and generic_st.is_prototype:
          for member in decl.members:
            if member.func_decl.name == "__init__":
              self.error(
                f"Constructor '__init__' cannot be defined on 'proto' "
                f"'{decl.struct_name}'; use literal syntax "
                f"'{decl.struct_name} {{ ... }} in <arena>' or a "
                "'static func' factory.",
                node=member.func_decl,
                code="E_INVALID_PROTO",
              )
            elif member.func_decl.name == "__del__":
              self.error(
                f"Destructor '__del__' cannot be defined on 'proto' "
                f"'{decl.struct_name}'; arenas perform bulk teardown without "
                "per-proto destructors (use a stack 'struct' for RAII).",
                node=member.func_decl,
                code="E_INVALID_PROTO",
              )
        continue
      struct_type = self.symbol_table.lookup_type(decl.struct_name)
      if not struct_type or not isinstance(struct_type, StructType):
        self.error(
          "Cannot implement members for undefined struct "
          f"'{decl.struct_name}'."
        )
        continue

      trait_type = None
      if decl.trait_name:
        trait_type = self.symbol_table.lookup_type(decl.trait_name)
        if not trait_type or not isinstance(trait_type, TraitType):
          self.error(f"Cannot implement undefined trait '{decl.trait_name}'.")
          continue
        inst_trait = trait_type
        if trait_type.type_params and decl.trait_type_args:
          inst_trait = self._instantiate_trait_type(
            trait_type, decl.trait_type_args, node=decl
          )
        struct_type.add_implemented_trait(inst_trait)
        trait_type.add_implementor(struct_type)

      for member in decl.members:
        if trait_type and member.func_decl.name in trait_type.methods:
          trait_method = trait_type.methods[member.func_decl.name]
          if (
            member.modifier is None
            and isinstance(trait_method.ast_decl, TraitMemberNode)
            and trait_method.ast_decl.modifier == "static"
          ):
            member.modifier = "static"
        func_decl = member.func_decl
        param_types = []
        param_mutabilities = []
        for p in func_decl.parameters:
          if p.name == "self" and p.param_type is None:
            ptype: Type = trait_type if trait_type else struct_type
          else:
            ptype = self._reject_non_value_type(
              self._resolve_type_node(p.param_type),
              f"the type of parameter '{p.name}'",
              node=p,
            )
          param_types.append(ptype)
          param_mutabilities.append(p.is_mutable)
        ret_type = self._resolve_return_types(func_decl)
        num_defaults = sum(
          1 for p in func_decl.parameters if p.default_expr is not None
        )
        param_defaults = [p.default_expr for p in func_decl.parameters]
        signature = FunctionType(
          param_types,
          ret_type,
          param_mutabilities,
          param_names=[p.name for p in func_decl.parameters],
          num_defaults=num_defaults,
          param_defaults=param_defaults,
          ast_decl=func_decl,
        )

        method = StructMethod(
          func_decl.name,
          signature,
          member.modifier,
          impl_trait_name=trait_type.name if trait_type else None,
          ast_decl=func_decl,
        )

        # Validate __del__ destructor and __init__ constructor
        if func_decl.name == "__del__":
          if struct_type.is_prototype:
            self.error(
              f"Destructor '__del__' cannot be defined on 'proto' "
              f"'{decl.struct_name}'; arenas perform bulk teardown without "
              "per-proto destructors (use a stack 'struct' for RAII).",
              node=func_decl,
              code="E_INVALID_PROTO",
            )
          if member.modifier == "static":
            self.error("Destructor '__del__' cannot be static.")
          if len(func_decl.parameters) > 0:
            self.error(
              "Destructor '__del__' must take 0 parameters; 'self' is "
              "implicitly available."
            )
          if not self._is_void_return_list(ret_type):
            self.error("Destructor '__del__' must return void.")
        elif func_decl.name == "__init__":
          if struct_type.is_prototype:
            self.error(
              f"Constructor '__init__' cannot be defined on 'proto' "
              f"'{decl.struct_name}'; use literal syntax "
              f"'{decl.struct_name} {{ ... }} in <arena>' or a 'static func' "
              "factory.",
              node=func_decl,
              code="E_INVALID_PROTO",
            )
          if member.modifier == "static":
            self.error(
              "Constructor '__init__' cannot be static.", node=func_decl
            )
          if not self._is_void_return_list(ret_type):
            self.error(
              "Constructor '__init__' must return void.", node=func_decl
            )
        elif func_decl.name == "__copy__":
          if struct_type.is_prototype:
            self.error(
              "Copy hook '__copy__' cannot be defined on a 'proto' struct; "
              "use 'clone' for prototypal delegation.",
              node=func_decl,
            )
          if member.modifier == "static":
            self.error("Copy hook '__copy__' cannot be static.", node=func_decl)
          if member.modifier == "var":
            self.error(
              "Copy hook '__copy__' cannot be declared 'var func'; 'self' must "
              "be immutable.",
              node=func_decl,
            )
          if len(func_decl.parameters) > 0:
            self.error(
              "Copy hook '__copy__' must take 0 parameters; 'self' is "
              "implicitly available.",
              node=func_decl,
            )
          if len(ret_type) != 1 or ret_type[0] != struct_type:
            self.error(
              f"Copy hook '__copy__' must return '{decl.struct_name}'.",
              node=func_decl,
            )

        if func_decl.name in struct_type.methods:
          self.error(
            f"Method '{func_decl.name}' redefined in struct "
            f"'{decl.struct_name}'."
          )
        struct_type.methods[func_decl.name] = method

  def _propagate_inherited_traits(self, program: ProgramNode) -> None:
    """Sub-pass 2b: propagates nominal trait impls to child structs."""
    for decl in program.declarations:
      if not isinstance(decl, StructDeclNode) or not decl.parent_names:
        continue
      child_type = self.symbol_table.lookup_type(decl.name)
      if not isinstance(child_type, StructType):
        continue
      visited_ids: set[int] = set()
      stack: list[StructType] = list(child_type.parent_types)
      if not stack:
        for p_name in decl.parent_names:
          p_type = self.symbol_table.lookup_type(p_name)
          if isinstance(p_type, StructType):
            stack.append(p_type)
      while stack:
        p_type = stack.pop()
        if id(p_type) in visited_ids:
          continue
        visited_ids.add(id(p_type))
        child_type.implemented_traits.update(p_type.implemented_traits)
        parent_traits = (
          p_type.implemented_trait_instances
          if p_type.implemented_trait_instances
          else list(p_type.implemented_trait_types.values())
        )
        for t_obj in parent_traits:
          child_type.add_implemented_trait(t_obj)
          t_obj.add_implementor(child_type)
        if p_type.parent_types:
          stack.extend(p_type.parent_types)
        else:
          for gp_name in p_type.parent_names:
            gp_type = self.symbol_table.lookup_type(gp_name)
            if isinstance(gp_type, StructType):
              stack.append(gp_type)

  def _validate_trait_arena_safety(self, program: ProgramNode) -> None:
    """Pass 3.25: enforces local `@arena_safe` contract on trait impls.

    Runs after struct field layouts are resolved so structs transitively
    holding `proto` or `Arena` fields are checked accurately. Checks explicit
    `impl Trait for Struct` blocks first so diagnostics point at the `impl`.
    """
    checked: set[tuple[int, int]] = set()
    for decl in program.declarations:
      if isinstance(decl, ImplBlockNode) and decl.trait_name:
        if self._get_impl_type_params(decl):
          continue
        struct_type = self.symbol_table.lookup_type(decl.struct_name)
        trait_type = self.symbol_table.lookup_type(decl.trait_name)
        if not isinstance(struct_type, StructType) or not isinstance(
          trait_type, TraitType
        ):
          continue
        key = (id(struct_type), id(trait_type))
        if key in checked:
          continue
        checked.add(key)
        if (
          not trait_type.is_arena_safe
          and ArenaChecker.type_can_hold_arena_ref(
            struct_type, is_box_check=True
          )
        ):
          self.error(
            f"Arena-backed type '{struct_type.name}' cannot implement "
            f"heap-safe trait '{trait_type.name}'; annotate the trait with "
            "'@arena_safe' to allow proto/arena implementors.",
            node=decl,
          )
        if struct_type.is_move_only_type(self.symbol_table):
          self.error(
            f"Move-only type '{struct_type.name}' cannot implement trait "
            f"'{trait_type.name}'; traits require copyable implementors "
            "(use generic '<T>' functions for move-only types).",
            node=decl,
          )
    for decl in program.declarations:
      if isinstance(decl, StructDeclNode) and not decl.type_params:
        struct_type = self.symbol_table.lookup_type(decl.name)
        if not isinstance(struct_type, StructType):
          continue
        is_arena_backed = ArenaChecker.type_can_hold_arena_ref(
          struct_type, is_box_check=True
        )
        is_move_only = struct_type.is_move_only_type(self.symbol_table)
        if not is_arena_backed and not is_move_only:
          continue
        trait_list = (
          struct_type.implemented_trait_instances
          if struct_type.implemented_trait_instances
          else list(struct_type.implemented_trait_types.values())
        )
        for t_obj in trait_list:
          base_t = t_obj.generic_base or t_obj
          key = (id(struct_type), id(base_t))
          if key in checked:
            continue
          checked.add(key)
          if is_arena_backed and not t_obj.is_arena_safe:
            self.error(
              f"Arena-backed type '{struct_type.name}' cannot implement "
              f"heap-safe trait '{t_obj.name}'; annotate the trait with "
              "'@arena_safe' to allow proto/arena implementors.",
              node=decl,
            )
          if is_move_only:
            self.error(
              f"Move-only type '{struct_type.name}' cannot implement trait "
              f"'{t_obj.name}'; traits require copyable implementors "
              "(use generic '<T>' functions for move-only types).",
              node=decl,
            )

  def _attach_default_trait_methods(self, program: ProgramNode) -> None:
    """Sub-pass 2c: attaches non-overridden trait default methods to structs.

    Precedence: Child impl Trait > Parent impl Trait > Trait default.
    """
    for decl in list(program.declarations):
      if (
        not isinstance(decl, ImplBlockNode)
        or not decl.trait_name
        or decl.is_monomorphized
      ):
        continue
      if self._get_impl_type_params(decl):
        continue
      struct_type = self.symbol_table.lookup_type(decl.struct_name)
      trait_type = self.symbol_table.lookup_type(decl.trait_name)
      if not isinstance(struct_type, StructType) or not isinstance(
        trait_type, TraitType
      ):
        continue
      if not trait_type.default_methods:
        continue
      default_members: list[Any] = []
      self.context.default_trait_members[decl] = default_members
      trait_type_map: dict[str, Type] = {}
      if trait_type.type_params and decl.trait_type_args:
        resolved_args = [
          self._resolve_type_node(t) for t in decl.trait_type_args
        ]
        trait_type_map = dict(
          zip(trait_type.type_params, resolved_args, strict=False)
        )
      for m_name, trait_member in trait_type.default_methods.items():
        own_method = struct_type.methods.get(m_name)
        if own_method is not None:
          if own_method.impl_trait_name is None:
            self.error(
              f"Method '{m_name}' in struct '{decl.struct_name}' conflicts "
              "with "
              f"default method of trait '{decl.trait_name}'; override it "
              "inside "
              f"'impl {decl.trait_name} for {decl.struct_name}'.",
              node=decl,
            )
          continue
        if struct_type.get_method(m_name, self.symbol_table) is not None:
          continue
        trait_sig = trait_type.methods[m_name]
        expected_sig = (
          self._substitute_type_params(trait_sig, trait_type_map)
          if trait_type_map
          else trait_sig
        )
        assert isinstance(expected_sig, FunctionType)
        struct_type.methods[m_name] = StructMethod(
          m_name,
          expected_sig,
          trait_member.modifier,
          is_trait_default=True,
          impl_trait_name=trait_type.name,
          ast_decl=trait_member,
        )
        default_members.append(
          (decl.trait_name, m_name, trait_member.modifier, trait_member)
        )

  def _register_impl_signatures(self, program: ProgramNode) -> None:
    """Pre-pass to register methods defined inside impl blocks onto struct
    types.
    """
    self._register_impl_methods(program)
    self._propagate_inherited_traits(program)
    self._attach_default_trait_methods(program)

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
      resolved_type_args = [
        self._resolve_type_node(t) for t in node.type_args
      ]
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

  def _do_resolve_type_node(self, node: TypeNode | None) -> Type:
    if not node:
      return PrimitiveType("none")
    if isinstance(node, BasicTypeNode):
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
        k_t = self._reject_non_value_type(
          self._resolve_type_node(node.type_args[0]),
          "a map key type",
          node=node,
        )
        v_t = self._reject_non_value_type(
          self._resolve_type_node(node.type_args[1]),
          "a map value type",
          node=node,
        )
        return MapType(k_t, v_t)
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
            f"'{node.name}' expects 1 type argument, "
            f"got {len(node.type_args)}.",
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
        parts = node.name.split(".")
        mod_sym = self.symbol_table.lookup(parts[0])
        if isinstance(mod_sym, ModuleSymbol):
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
              f"Module '{parts[0]}' export '{parts[1]}' is not a type.",
              node=node,
            )
            return PrimitiveType("none")
          if mod_sym.has_parse_error:
            # Suppress cascading missing-type diagnostics for a module whose
            # parse already failed with E_SYNTAX.
            return ErrorType()
          self.error(
            f"Module '{parts[0]}' does not export type '{parts[1]}'.", node=node
          )
          return PrimitiveType("none")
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
        if resolved_size is not None:
          return ArrayType(elem_type, size=resolved_size, is_fixed_size=True)
        return ArrayType(elem_type)
      return ArrayType(elem_type)
    if isinstance(node, MapTypeNode):
      k_t = self._reject_non_value_type(
        self._resolve_type_node(node.key_type),
        "a map key type",
        node=node,
      )
      v_t = self._reject_non_value_type(
        self._resolve_type_node(node.val_type),
        "a map value type",
        node=node,
      )
      return MapType(k_t, v_t)
    if isinstance(node, FunctionTypeNode):
      param_types = [
        self._reject_non_value_type(
          self._resolve_type_node(t),
          "a function parameter type",
          node=t,
        )
        for t in node.param_types
      ]
      ret_types = self._resolve_return_types(node)
      return FunctionType(param_types, ret_types)
    return PrimitiveType("none")

  # ==========================================
  # Visitor Dispatcher
  # ==========================================

  def _analyze_global_accesses(self, program: ProgramNode) -> None:
    """Pre-analyzes module-level mutable var globals and call graph accesses."""
    self.module_var_globals: set[str] = set()
    self.exported_symbols: set[str] = set()
    for decl in program.declarations:
      if (
        isinstance(decl, VarDeclNode)
        and decl.is_mutable
        and not any(a.name == "extern" for a in decl.annotations)
      ):
        for name in decl.names:
          self.module_var_globals.add(name)
    if program.export_block:
      for spec in program.export_block.specifiers:
        self.exported_symbols.add(spec.symbol)
    self.exported_var_globals = self.module_var_globals & self.exported_symbols

    self.func_direct_globals: dict[str, set[str]] = {}
    self.func_direct_global_writes: dict[str, set[str]] = {}
    self.func_global_access_nodes: dict[tuple[str, str], ASTNode] = {}
    self.func_global_write_nodes: dict[tuple[str, str], ASTNode] = {}
    self.func_direct_calls: dict[str, set[str]] = {}
    self.func_has_dynamic: set[str] = set()
    self._mutating_method_names: set[str] = {
      "push",
      "pop",
      "insert",
      "remove",
      "clear",
      "set",
      "sort",
      "swap",
      "reverse",
      "get_or_insert",
      "extend",
    }
    for decl in program.declarations:
      if isinstance(decl, ImplBlockNode):
        for member in decl.members:
          if member.modifier == "var" and isinstance(
            member.func_decl, FuncDeclNode
          ):
            self._mutating_method_names.add(member.func_decl.name)
      elif isinstance(decl, TraitDeclNode):
        for t_member in decl.members:
          if t_member.modifier == "var":
            self._mutating_method_names.add(t_member.name)

    self._module_var_struct_types: dict[str, str] = {}
    for decl in program.declarations:
      if isinstance(decl, VarDeclNode) and not any(
        a.name == "extern" for a in decl.annotations
      ):
        for idx, name in enumerate(decl.names):
          tnode = decl.val_types[idx] if idx < len(decl.val_types) else None
          expr = decl.exprs[idx] if idx < len(decl.exprs) else None
          s_name = self._extract_struct_name_from_type_node(tnode)
          if s_name is None:
            s_name = self._infer_expr_struct_name(
              expr, self._module_var_struct_types
            )
          if s_name is not None:
            self._module_var_struct_types[name] = s_name

    for decl in program.declarations:
      if isinstance(decl, FuncDeclNode):
        self._scan_func_global_accesses(decl.name, decl)
      elif isinstance(decl, TraitDeclNode):
        for t_member in decl.members:
          if t_member.body is not None:
            func_id = f"{decl.name}.{t_member.name}"
            self._scan_func_global_accesses(
              func_id, t_member, struct_name=decl.name
            )
      elif isinstance(decl, ImplBlockNode):
        for member in decl.members:
          fdecl = member.func_decl
          if isinstance(fdecl, FuncDeclNode):
            func_id = f"{decl.struct_name}.{fdecl.name}"
            self._scan_func_global_accesses(
              func_id, fdecl, struct_name=decl.struct_name
            )
        for _trait_ref, m_name, _modifier, t_member in (
          self.context.default_trait_members.get(decl, [])
        ):
          if t_member.body is not None:
            func_id = f"{decl.struct_name}.{m_name}"
            self._scan_func_global_accesses(
              func_id, t_member, struct_name=decl.struct_name
            )

    self._propagate_transitive_global_accesses()

  def _propagate_transitive_global_accesses(self) -> None:
    """Computes transitive global reads/writes and dynamic calls."""
    self.func_transitive_globals = {
      k: set(v) for k, v in self.func_direct_globals.items()
    }
    self.func_transitive_global_writes = {
      k: set(v) for k, v in self.func_direct_global_writes.items()
    }
    self.func_transitive_dynamic = set(self.func_has_dynamic)
    changed = True
    while changed:
      changed = False
      for f_id, called_set in self.func_direct_calls.items():
        for callee in called_set:
          if callee.startswith("*."):
            suffix = callee[1:]
            matching = [
              k for k in self.func_direct_globals if k.endswith(suffix)
            ]
          else:
            matching = [callee] if callee in self.func_direct_globals else []
          for m in matching:
            before_len = len(self.func_transitive_globals[f_id])
            self.func_transitive_globals[f_id].update(
              self.func_transitive_globals[m]
            )
            if len(self.func_transitive_globals[f_id]) > before_len:
              changed = True
            before_w = len(self.func_transitive_global_writes[f_id])
            self.func_transitive_global_writes[f_id].update(
              self.func_transitive_global_writes[m]
            )
            if len(self.func_transitive_global_writes[f_id]) > before_w:
              changed = True
            if (
              m in self.func_transitive_dynamic
              and f_id not in self.func_transitive_dynamic
            ):
              self.func_transitive_dynamic.add(f_id)
              changed = True

  def _register_monomorphized_global_accesses(
    self,
    func_id: str,
    decl: Any,
    struct_name: str | None = None,
  ) -> None:
    """Scans a monomorphized function/method and updates global summaries."""
    if not hasattr(self, "func_direct_globals"):
      return
    self._scan_func_global_accesses(func_id, decl, struct_name=struct_name)
    self._propagate_transitive_global_accesses()

  def _analyze_method_self_fields(self, program: ProgramNode) -> None:
    """Computes bounded self.<field> access sets for struct methods."""
    self._method_self_field_accesses: dict[
      tuple[str | None, str, str], set[str] | None
    ] = {}
    direct_calls: dict[tuple[str | None, str, str], set[str]] = {}
    default_mod = self.source_file_path or "__main__"

    def _scan_method(
      def_mod: str | None, struct_name: str, fdecl: FuncDeclNode
    ) -> None:
      key = (def_mod, struct_name, fdecl.name)
      if fdecl.body is None:
        self._method_self_field_accesses[key] = None
        return

      fields: set[str] = set()
      calls: set[str] = set()
      unknown = False

      def _walk(node: Any, parent: Any = None) -> None:
        nonlocal unknown
        if unknown or node is None:
          return
        if isinstance(node, MemberAccessNode):
          if (
            isinstance(node.receiver, IdentifierNode)
            and node.receiver.name == "self"
          ):
            if isinstance(parent, CallNode) and parent.callee is node:
              calls.add(node.member)
            else:
              fields.add(node.member)
            return
        elif isinstance(node, IdentifierNode) and node.name == "self":
          unknown = True
          return

        if isinstance(node, list):
          for item in node:
            _walk(item, parent)
        elif isinstance(node, ASTNode):
          for _, attr_val in node.iter_fields():
            if isinstance(attr_val, (ASTNode, list)):
              _walk(attr_val, node)

      _walk(fdecl.body)
      if unknown:
        self._method_self_field_accesses[key] = None
      else:
        self._method_self_field_accesses[key] = fields
        direct_calls[key] = calls

    for decl in program.declarations:
      if isinstance(decl, ImplBlockNode):
        st = self.symbol_table.lookup_type(decl.struct_name)
        def_mod = (
          st.defining_module if isinstance(st, StructType) else default_mod
        )
        for member in decl.members:
          fdecl = member.func_decl
          if isinstance(fdecl, FuncDeclNode):
            _scan_method(def_mod, decl.struct_name, fdecl)

    changed = True
    while changed:
      changed = False
      for key, called_names in direct_calls.items():
        cur = self._method_self_field_accesses.get(key)
        if cur is None:
          continue
        def_mod, struct_name, _ = key
        for callee_name in called_names:
          callee_key = (def_mod, struct_name, callee_name)
          if callee_key not in self._method_self_field_accesses:
            self._method_self_field_accesses[key] = None
            changed = True
            break
          callee_fields = self._method_self_field_accesses[callee_key]
          if callee_fields is None:
            self._method_self_field_accesses[key] = None
            changed = True
            break
          before = len(cur)
          cur.update(callee_fields)
          if len(cur) > before:
            changed = True

  def _extract_struct_name_from_type(self, type_obj: Any) -> str | None:
    """Unwraps optional/ref wrappers and returns struct name if StructType."""
    cur = type_obj
    while isinstance(cur, (OptionalType, RefType, SharedRefType, WeakRefType)):
      cur = cur.base_type if isinstance(cur, OptionalType) else cur.inner_type
    if isinstance(cur, StructType):
      return cur.name
    return None

  def _extract_struct_name_from_type_node(self, type_node: Any) -> str | None:
    """Resolves a TypeNode to a StructType name when statically known."""
    if type_node is None:
      return None
    if isinstance(type_node, OptionalTypeNode):
      return self._extract_struct_name_from_type_node(type_node.base_type)
    if isinstance(type_node, BasicTypeNode):
      if (
        type_node.name in ("Ref", "SharedRef", "WeakRef")
        and type_node.type_args
      ):
        return self._extract_struct_name_from_type_node(type_node.type_args[0])
      resolved = self.symbol_table.lookup_type(type_node.name)
      if isinstance(resolved, StructType):
        return resolved.name
    return None

  def _resolve_struct_method_callees(
    self, struct_name: str, method_name: str
  ) -> list[str]:
    """Resolves defining 'Struct.method' key(s), walking parent structs."""
    st = self.symbol_table.lookup_type(struct_name)
    if not isinstance(st, StructType):
      return [f"{struct_name}.{method_name}"]

    seen: set[int] = set()

    def _find(cur: StructType) -> list[str]:
      if id(cur) in seen:
        return []
      seen.add(id(cur))
      if method_name in cur.methods:
        return [f"{cur.name}.{method_name}"]
      parents: list[StructType] = list(cur.parent_types)
      if not parents and cur.parent_names:
        for p_name in cur.parent_names:
          p_t = self.symbol_table.lookup_type(p_name)
          if isinstance(p_t, StructType):
            parents.append(p_t)
      found: list[str] = []
      for parent in parents:
        found.extend(_find(parent))
      return found

    resolved = _find(st)
    return resolved if resolved else [f"{struct_name}.{method_name}"]

  def _infer_expr_struct_name(
    self,
    expr: Any,
    var_types: dict[str, str],
    struct_name: str | None = None,
  ) -> str | None:
    """Infers the nominal struct name of an expression during Pass 3.5."""
    if expr is None:
      return None
    if isinstance(expr, IdentifierNode):
      if expr.name == "self":
        return struct_name
      if expr.name in var_types:
        return var_types[expr.name]
      if expr.name in self._module_var_struct_types:
        return self._module_var_struct_types[expr.name]
      sym = self.symbol_table.lookup(expr.name)
      if isinstance(sym, VariableSymbol):
        return self._extract_struct_name_from_type(sym.symbol_type)
      return None
    if isinstance(expr, StructInitializerNode):
      st = self.symbol_table.lookup_type(expr.struct_name)
      return st.name if isinstance(st, StructType) else None
    if isinstance(expr, CloneNode):
      return self._infer_expr_struct_name(
        expr.expr, var_types, struct_name=struct_name
      )
    if isinstance(expr, CopyNode):
      return self._infer_expr_struct_name(
        expr.expr, var_types, struct_name=struct_name
      )
    if isinstance(expr, MoveNode):
      if expr.name in var_types:
        return var_types[expr.name]
      if expr.name in self._module_var_struct_types:
        return self._module_var_struct_types[expr.name]
      return None
    if isinstance(expr, CallNode):
      if isinstance(expr.callee, IdentifierNode):
        t = self.symbol_table.lookup_type(expr.callee.name)
        if isinstance(t, StructType):
          return t.name
        sym = self.symbol_table.lookup(expr.callee.name)
        if isinstance(sym, FunctionSymbol) and isinstance(
          sym.symbol_type, FunctionType
        ):
          return self._extract_struct_name_from_type(
            sym.symbol_type.return_type
          )
      elif isinstance(expr.callee, MemberAccessNode):
        recv_sn: str | None = None
        if isinstance(expr.callee.receiver, IdentifierNode):
          t = self.symbol_table.lookup_type(expr.callee.receiver.name)
          if isinstance(t, StructType):
            recv_sn = t.name
        if recv_sn is None:
          recv_sn = self._infer_expr_struct_name(
            expr.callee.receiver, var_types, struct_name=struct_name
          )
        if recv_sn is not None:
          st = self.symbol_table.lookup_type(recv_sn)
          if isinstance(st, StructType):
            m_info = st.get_method(expr.callee.member, self.symbol_table)
            if m_info is not None:
              return self._extract_struct_name_from_type(
                m_info.method_type.return_type
              )
      return None
    if isinstance(expr, MemberAccessNode):
      recv_sn = self._infer_expr_struct_name(
        expr.receiver, var_types, struct_name=struct_name
      )
      if recv_sn is not None:
        st = self.symbol_table.lookup_type(recv_sn)
        if isinstance(st, StructType):
          fld = st.fields.get(expr.member)
          if fld is not None:
            return self._extract_struct_name_from_type(fld.field_type)
    return None

  def _scan_func_global_accesses(
    self,
    func_id: str,
    decl: FuncDeclNode | TraitMemberNode,
    struct_name: str | None = None,
  ) -> None:
    direct_globals: set[str] = set()
    direct_global_writes: set[str] = set()
    direct_calls: set[str] = set()
    local_names: set[str] = {p.name for p in decl.parameters}
    local_var_types: dict[str, str] = {}
    for p in decl.parameters:
      p_sn = self._extract_struct_name_from_type_node(p.param_type)
      if p_sn is not None:
        local_var_types[p.name] = p_sn
    if struct_name:
      local_names.add("self")
      local_var_types["self"] = struct_name

    def mark_read(name: str, node: ASTNode) -> None:
      if name in self.module_var_globals and name not in local_names:
        direct_globals.add(name)
        self.func_global_access_nodes.setdefault((func_id, name), node)

    def mark_write(expr: Any, site_node: ASTNode) -> None:
      if not isinstance(expr, ASTNode):
        return
      root = ArenaChecker.get_root_identifier(expr)
      if (
        root is not None
        and root.name in self.module_var_globals
        and root.name not in local_names
      ):
        direct_globals.add(root.name)
        direct_global_writes.add(root.name)
        self.func_global_access_nodes.setdefault(
          (func_id, root.name), site_node
        )
        self.func_global_write_nodes.setdefault(
          (func_id, root.name), site_node
        )

    def _callee_param_is_mutable(
      callee_node: Any,
      arg_idx: int,
      arg_name: str | None,
      recv_struct: str | None = None,
    ) -> bool:
      if isinstance(callee_node, IdentifierNode):
        sym = self.symbol_table.lookup(callee_node.name)
        if isinstance(sym, FunctionSymbol) and isinstance(
          sym.symbol_type, FunctionType
        ):
          sig = sym.symbol_type
          muts = sig.param_mutabilities or []
          pnames = sig.param_names or []
          p_idx = (
            pnames.index(arg_name)
            if arg_name and pnames and arg_name in pnames
            else arg_idx
          )
          if p_idx < len(muts):
            return bool(muts[p_idx])
          return False
      elif isinstance(callee_node, MemberAccessNode) and recv_struct:
        st = self.symbol_table.lookup_type(recv_struct)
        if isinstance(st, StructType):
          m_info = st.get_method(callee_node.member, self.symbol_table)
          if m_info is not None:
            sig = m_info.method_type
            muts = list(sig.param_mutabilities or [])
            pnames = list(sig.param_names or [])
            if sig.has_self and pnames and pnames[0] == "self":
              muts = muts[1:]
              pnames = pnames[1:]
            p_idx = (
              pnames.index(arg_name)
              if arg_name and pnames and arg_name in pnames
              else arg_idx
            )
            if p_idx < len(muts):
              return bool(muts[p_idx])
            return False
      # Unknown / dynamic / method callee: conservatively assume mutable if
      # parameter signature is not directly resolved here.
      return True

    def _bind_local(name: str, s_name: str | None) -> None:
      local_names.add(name)
      if s_name is not None:
        local_var_types[name] = s_name
      else:
        local_var_types.pop(name, None)

    def walk(node: Any) -> None:
      if node is None:
        return
      if isinstance(node, list):
        for item in node:
          walk(item)
        return
      if isinstance(node, BlockNode):
        saved = set(local_names)
        saved_types = dict(local_var_types)
        walk(node.statements)
        local_names.clear()
        local_names.update(saved)
        local_var_types.clear()
        local_var_types.update(saved_types)
        return
      if isinstance(node, IfNode):
        saved = set(local_names)
        saved_types = dict(local_var_types)
        for b in node.bindings:
          if b.is_mutable:
            mark_write(b.expr, node)
          walk(b.expr)
          b_sn = self._infer_expr_struct_name(
            b.expr, local_var_types, struct_name=struct_name
          )
          names = b.let_names or [b.let_name]
          for n in names:
            _bind_local(n, b_sn if len(names) == 1 else None)
        walk(node.condition)
        walk(node.then_block)
        local_names.clear()
        local_names.update(saved)
        local_var_types.clear()
        local_var_types.update(saved_types)
        walk(node.else_block)
        return
      if isinstance(node, GuardStmtNode):
        saved_for_else = set(local_names)
        saved_types_for_else = dict(local_var_types)
        for clause in node.clauses:
          if clause.binding is not None:
            if clause.binding.is_mutable:
              mark_write(clause.binding.expr, node)
            walk(clause.binding.expr)
            b_sn = self._infer_expr_struct_name(
              clause.binding.expr, local_var_types, struct_name=struct_name
            )
            names = clause.binding.let_names or [clause.binding.let_name]
            for n in names:
              _bind_local(n, b_sn if len(names) == 1 else None)
          elif clause.condition is not None:
            walk(clause.condition)
        post_guard = set(local_names)
        post_guard_types = dict(local_var_types)
        local_names.clear()
        local_names.update(saved_for_else)
        local_var_types.clear()
        local_var_types.update(saved_types_for_else)
        walk(node.else_block)
        local_names.clear()
        local_names.update(post_guard)
        local_var_types.clear()
        local_var_types.update(post_guard_types)
        return
      if isinstance(node, ForNode):
        if node.is_mutable:
          mark_write(node.iterable, node)
        walk(node.iterable)
        saved = set(local_names)
        saved_types = dict(local_var_types)
        if node.key_var:
          _bind_local(node.key_var, None)
        if node.val_var:
          _bind_local(node.val_var, None)
        walk(node.block)
        local_names.clear()
        local_names.update(saved)
        local_var_types.clear()
        local_var_types.update(saved_types)
        return
      if isinstance(node, VarDeclNode):
        for e in node.exprs:
          if node.is_mutable:
            mark_write(e, node)
          walk(e)
        for idx, n in enumerate(node.names):
          tnode = (
            node.val_types[idx] if idx < len(node.val_types) else None
          )
          expr = node.exprs[idx] if idx < len(node.exprs) else None
          s_name = self._extract_struct_name_from_type_node(tnode)
          if s_name is None:
            s_name = self._infer_expr_struct_name(
              expr, local_var_types, struct_name=struct_name
            )
          _bind_local(n, s_name)
        return
      if isinstance(node, AssignmentNode):
        for tgt in node.targets:
          mark_write(tgt, node)
          walk(tgt)
        for e in node.exprs:
          walk(e)
        return
      if isinstance(node, (StructInitializerNode, CloneNode)):
        if node.arena_expr is not None:
          mark_write(node.arena_expr, node)
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)):
            walk(v)
        return
      if isinstance(node, LambdaNode):
        saved = set(local_names)
        saved_types = dict(local_var_types)
        for p in node.parameters or []:
          p_sn = self._extract_struct_name_from_type_node(p.param_type)
          _bind_local(p.name, p_sn)
        walk(node.body)
        local_names.clear()
        local_names.update(saved)
        local_var_types.clear()
        local_var_types.update(saved_types)
        return
      if isinstance(node, IdentifierNode):
        mark_read(node.name, node)
        return
      if isinstance(node, CallNode):
        recv_struct: str | None = None
        if isinstance(node.callee, IdentifierNode):
          callee_name = node.callee.name
          if callee_name in local_names:
            self.func_has_dynamic.add(func_id)
          elif callee_name in self.module_var_globals:
            mark_read(callee_name, node)
            self.func_has_dynamic.add(func_id)
          elif isinstance(
            self.symbol_table.lookup_type(callee_name), StructType
          ):
            direct_calls.update(
              self._resolve_struct_method_callees(callee_name, "__init__")
            )
          else:
            direct_calls.add(callee_name)
        elif isinstance(node.callee, MemberAccessNode):
          walk(node.callee.receiver)
          m_name = node.callee.member
          recv = node.callee.receiver
          is_static_struct = (
            isinstance(recv, IdentifierNode)
            and recv.name not in local_names
            and isinstance(
              self.symbol_table.lookup_type(recv.name), StructType
            )
          )
          is_module_call = (
            isinstance(recv, IdentifierNode)
            and recv.name not in local_names
            and isinstance(self.symbol_table.lookup(recv.name), ModuleSymbol)
          )
          if is_static_struct and isinstance(recv, IdentifierNode):
            recv_struct = recv.name
            direct_calls.update(
              self._resolve_struct_method_callees(recv.name, m_name)
            )
          elif is_module_call:
            pass
          else:
            recv_struct = self._infer_expr_struct_name(
              recv, local_var_types, struct_name=struct_name
            )
            if recv_struct is not None:
              direct_calls.update(
                self._resolve_struct_method_callees(recv_struct, m_name)
              )
            else:
              direct_calls.add(f"*.{m_name}")
          is_mut_method: bool | None = None
          if recv_struct is not None:
            st = self.symbol_table.lookup_type(recv_struct)
            if isinstance(st, StructType):
              m_info = st.get_method(m_name, self.symbol_table)
              if m_info is not None:
                is_mut_method = m_info.modifier == "var"
          if is_mut_method is None:
            is_mut_method = m_name in self._mutating_method_names or (
              m_name in ("filter", "map")
              and any(a.name == "in_place" for a in node.arguments)
            )
          if is_mut_method:
            mark_write(recv, node)
        else:
          walk(node.callee)
          self.func_has_dynamic.add(func_id)
        for idx, arg in enumerate(node.arguments):
          if _callee_param_is_mutable(
            node.callee, idx, arg.name, recv_struct=recv_struct
          ):
            mark_write(arg.expr, node)
          walk(arg.expr)
        return
      if isinstance(node, ASTNode):
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)):
            walk(v)

    walk(decl.body)
    self.func_direct_globals[func_id] = direct_globals
    self.func_direct_global_writes[func_id] = direct_global_writes
    self.func_direct_calls[func_id] = direct_calls

  def _scan_lambda_stack_borrows(self, lambda_node: LambdaNode) -> set[str]:
    """Finds enclosing local stack non-copyable or var bindings in lambda."""
    local_names: set[str] = {p.name for p in lambda_node.parameters}
    borrows: set[str] = set()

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
        for clause in node.clauses:
          if clause.binding is not None:
            walk(clause.binding.expr)
            for n in clause.binding.let_names or [clause.binding.let_name]:
              local_names.add(n)
          if clause.condition is not None:
            walk(clause.condition)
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
        for n in node.names:
          local_names.add(n)
        return
      if isinstance(node, LambdaNode):
        saved = set(local_names)
        for p in node.parameters:
          local_names.add(p.name)
        walk(node.body)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, (IdentifierNode, MoveNode)):
        if node.name not in local_names:
          sym = self.symbol_table.lookup(node.name)
          if isinstance(sym, VariableSymbol):
            if (
              sym.scope_defined is not None
              and sym.scope_defined.parent is not None
            ):
              is_copyable = sym.symbol_type.is_implicitly_copyable_type(
                self.symbol_table
              )
              is_plain_stack = (
                not is_copyable
                and not sym.arena_dep_records
                and not sym.symbol_type.is_shared_ref_lvalue_type()
              )
              if sym.is_mutable or is_plain_stack or sym.stack_borrow_symbols:
                borrows.add(sym.name)
                borrows.update(sym.stack_borrow_symbols)
        return
      if isinstance(node, ASTNode):
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)):
            walk(v)

    walk(lambda_node.body)
    return borrows

  def _scan_lambda_capture_modes(
    self, lambda_node: LambdaNode
  ) -> tuple[set[str], set[str], set[str]]:
    """Returns `(mutated_captures, read_captures, value_read_captures)` for
    outer variables in *lambda_node*.

    `read_captures` tracks reference-type outer variables (for borrow/arena
    checks). `value_read_captures` tracks non-global value-type outer variables
    (primitives, enums, local closures) so codegen hoisting passes know whether
    the lambda depends on any enclosing local lexical scope.
    """
    local_names: set[str] = {p.name for p in lambda_node.parameters}
    mutated: set[str] = set()
    read: set[str] = set()
    value_reads: set[str] = set()
    root_scope = self.symbol_table.current_scope
    while root_scope.parent is not None:
      root_scope = root_scope.parent
    collection_mutators = {
      "push",
      "pop",
      "insert",
      "get_or_insert",
      "remove",
      "clear",
      "swap",
      "reverse",
      "sort",
    }

    def record_mutated(expr: ASTNode) -> None:
      root = ArenaChecker.get_root_identifier(expr)
      if root and root.name not in local_names:
        sym = self.symbol_table.lookup(root.name)
        if isinstance(sym, VariableSymbol):
          mutated.add(sym.name)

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
          if b.is_mutable:
            record_mutated(b.expr)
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
        for clause in node.clauses:
          if clause.binding is not None:
            walk(clause.binding.expr)
            if clause.binding.is_mutable:
              record_mutated(clause.binding.expr)
            for n in clause.binding.let_names or [clause.binding.let_name]:
              local_names.add(n)
          if clause.condition is not None:
            walk(clause.condition)
        after_guard = set(local_names)
        local_names.clear()
        local_names.update(saved_for_else)
        walk(node.else_block)
        local_names.clear()
        local_names.update(after_guard)
        return
      if isinstance(node, ForNode):
        walk(node.iterable)
        if node.is_mutable:
          record_mutated(node.iterable)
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
          if node.is_mutable:
            record_mutated(e)
          walk(e)
        for n in node.names:
          local_names.add(n)
        return
      if isinstance(node, AssignmentNode):
        for target in node.targets:
          record_mutated(target)
          walk(target)
        for e in node.exprs:
          walk(e)
        return
      if isinstance(node, CallNode):
        if isinstance(node.callee, MemberAccessNode):
          recv = node.callee.receiver
          recv_type = self.node_types.get(recv)
          if isinstance(recv_type, OptionalType):
            recv_type = recv_type.base_type
          if isinstance(recv_type, RefType):
            recv_type = recv_type.inner_type
          is_mut_method = False
          if isinstance(recv_type, StructType):
            m = recv_type.get_method(node.callee.member, self.symbol_table)
            is_mut_method = bool(m and m.modifier == "var")
          elif isinstance(recv_type, TraitType):
            fn = recv_type.methods.get(node.callee.member)
            is_mut_method = bool(
              fn
              and isinstance(fn.ast_decl, TraitMemberNode)
              and fn.ast_decl.modifier == "var"
            )
          elif isinstance(recv_type, (ArrayType, MapType)):
            if node.callee.member in collection_mutators:
              is_mut_method = True
            elif node.callee.member in ("map", "filter"):
              from sapphire.parser.ast import LiteralNode

              has_in_place = False
              for a_idx, a in enumerate(node.arguments):
                if a.name == "in_place" or (a.name is None and a_idx == 1):
                  # Treat any non-`false` literal (e.g. `true` or dynamic bool)
                  # as potentially mutating in place.
                  if not (
                    isinstance(a.expr, LiteralNode)
                    and a.expr.lit_type == "bool"
                    and a.expr.value is False
                  ):
                    has_in_place = True
                    break
              if has_in_place:
                is_mut_method = True
          elif isinstance(recv_type, CoroutineType):
            if node.callee.member in ("step", "reset"):
              is_mut_method = True
          if is_mut_method:
            record_mutated(recv)
          walk(recv)
        else:
          walk(node.callee)
        callee_type = self.node_types.get(node.callee)
        if isinstance(callee_type, FunctionType):
          param_muts = callee_type.param_mutabilities or []
          param_names = callee_type.param_names or []
          if callee_type.has_self and isinstance(
            node.callee, MemberAccessNode
          ):
            param_muts = param_muts[1:]
            param_names = param_names[1:] if param_names else []
          for idx, arg in enumerate(node.arguments):
            p_idx = idx
            if arg.name and param_names and arg.name in param_names:
              p_idx = param_names.index(arg.name)
            if p_idx < len(param_muts) and param_muts[p_idx]:
              record_mutated(arg.expr)
        for arg in node.arguments:
          walk(arg.expr)
        return
      if isinstance(node, LambdaNode):
        saved = set(local_names)
        for p in node.parameters:
          local_names.add(p.name)
        walk(node.body)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, (IdentifierNode, MoveNode)):
        if node.name not in local_names:
          sym = self.symbol_table.lookup(node.name)
          if isinstance(sym, VariableSymbol):
            if ArenaChecker.is_reference_type(sym.symbol_type):
              read.add(sym.name)
            elif root_scope.symbols.get(sym.name) is not sym:
              value_reads.add(sym.name)
            mutated.update(sym.closure_mutated_captures)
            read.update(sym.closure_read_captures)
        return
      if isinstance(node, ASTNode):
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)):
            walk(v)

    walk(lambda_node.body)
    read -= mutated
    value_reads -= mutated | read
    return (mutated, read, value_reads)
