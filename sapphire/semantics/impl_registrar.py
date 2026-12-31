"""Impl-block method registration, trait propagation, and default methods.

Extracted from `sapphire/semantics/type_resolver.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ImplBlockNode,
  ProgramNode,
  StructDeclNode,
  TraitMemberNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.symbol_table import (
  FunctionType,
  StructMethod,
  StructType,
  TraitType,
  Type,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


from sapphire.semantics.effect_scanner import EffectScannerMixin


class ImplRegistrarMixin(EffectScannerMixin):
  """Registers struct/trait impl methods and validates trait safety."""

  def _resolve_impl_trait(
    self, decl: ImplBlockNode, struct_type: StructType
  ) -> TraitType | None:
    """Resolves and validates the target trait of an `impl Trait for Struct`."""
    trait_type = self.symbol_table.lookup_type(decl.trait_name or "")
    if not trait_type or not isinstance(trait_type, TraitType):
      self.error(f"Cannot implement undefined trait '{decl.trait_name}'.")
      return None
    if trait_type.is_extern_handle:
      self.error(
        f"Cannot implement '@extern' host trait '{trait_type.name}' for "
        f"'{struct_type.name}'; '@extern' traits represent opaque host "
        "handles.",
        node=decl,
        code="E_INVALID_TRAIT_IMPL",
      )
      return None
    inst_trait = trait_type
    if trait_type.type_params and decl.trait_type_args:
      inst_trait = self._instantiate_trait_type(
        trait_type, decl.trait_type_args, node=decl
      )
    struct_type.add_implemented_trait(inst_trait)
    trait_type.add_implementor(struct_type)
    return trait_type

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
          f"Cannot implement members for undefined struct '{decl.struct_name}'."
        )
        continue

      trait_type = None
      if decl.trait_name:
        trait_type = self._resolve_impl_trait(decl, struct_type)
        if trait_type is None:
          continue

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
        param_moves = []
        for p in func_decl.parameters:
          if p.name == "self" and p.param_type is None:
            ptype: Type = trait_type or struct_type
          else:
            ptype = self._reject_non_value_type(
              self._resolve_type_node(p.param_type),
              f"the type of parameter '{p.name}'",
              node=p,
            )
          param_types.append(ptype)
          param_mutabilities.append(p.is_mutable and not p.is_move)
          param_moves.append(p.is_move)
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
          param_moves=param_moves,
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
        parent_traits = p_type.implemented_trait_instances or list(
          p_type.implemented_trait_types.values()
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

  @staticmethod
  def _trait_instance_coroutine_method(trait_type: TraitType) -> str | None:
    """Returns the first instance coroutine method name on *trait_type*."""
    from sapphire.semantics.symbol_table import CoroutineType

    for m_name, m_sig in trait_type.methods.items():
      if (
        len(m_sig.return_types) == 1
        and isinstance(m_sig.return_types[0], CoroutineType)
        and getattr(m_sig.ast_decl, "modifier", None) != "static"
      ):
        return m_name
    return None

  def _check_trait_impl_contracts(
    self, struct_type: StructType, trait_type: TraitType, node: Any
  ) -> None:
    """Validates `@arena_safe` and coroutine-self safety for a trait impl."""
    if not trait_type.is_arena_safe and ArenaChecker.type_can_hold_arena_ref(
      struct_type, is_box_check=True
    ):
      from sapphire.common.diagnostics import ArenaSafeTraitFix
      from sapphire.common.error_codes import ErrorCode

      self.error(
        f"Arena-backed type '{struct_type.name}' cannot implement "
        f"heap-safe trait '{trait_type.name}'; annotate the trait with "
        "'@arena_safe' to allow proto/arena implementors.",
        node=node,
        code=ErrorCode.E_ARENA_ESCAPE,
        data=ArenaSafeTraitFix(trait_name=trait_type.name),
      )
    coro_method = self._trait_instance_coroutine_method(trait_type)
    if coro_method is not None and struct_type.is_move_only_type(
      self.symbol_table
    ):
      self.error(
        f"Move-only type '{struct_type.name}' cannot implement trait "
        f"'{trait_type.name}' because instance coroutine method "
        f"'{coro_method}' would borrow 'self' across 'yield'.",
        node=node,
        code="E_INVALID_COROUTINE",
      )

  def _validate_trait_arena_safety(self, program: ProgramNode) -> None:
    """Pass 3.25: enforces `@arena_safe` and coroutine-self trait contracts.

    Runs after struct field layouts are resolved so structs transitively
    holding `proto`, `Arena`, or move-only fields are checked accurately.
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
        self._check_trait_impl_contracts(struct_type, trait_type, decl)
    for decl in program.declarations:
      if isinstance(decl, StructDeclNode) and not decl.type_params:
        struct_type = self.symbol_table.lookup_type(decl.name)
        if not isinstance(struct_type, StructType):
          continue
        trait_list = struct_type.implemented_trait_instances or list(
          struct_type.implemented_trait_types.values()
        )
        for t_obj in trait_list:
          base_t = t_obj.generic_base or t_obj
          key = (id(struct_type), id(base_t))
          if key in checked:
            continue
          checked.add(key)
          self._check_trait_impl_contracts(struct_type, t_obj, decl)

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
