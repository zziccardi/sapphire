"""Declaration pass for Sapphire semantic analyzer.

Handles Pass 0 (imported module declarations) and Pass 1 (global declarations
for structs, enums, traits, externs, and functions).
"""

from __future__ import annotations

import re
from typing import Any

try:
  from pygls.uris import from_fs_path
except ImportError:
  from pathlib import Path

  def from_fs_path(path: str) -> str | None:
    return Path(path).resolve().as_uri()


from sapphire.parser.ast import (
  ASTNode,
  EnumDeclNode,
  FuncDeclNode,
  IdentifierNode,
  ImplBlockNode,
  MemberAccessNode,
  ParameterNode,
  ProgramNode,
  StructDeclNode,
  TraitDeclNode,
  VarDeclNode,
)
from sapphire.semantics.import_loader import ImportLoaderMixin
from sapphire.semantics.symbol_table import (
  EnumSymbol,
  EnumType,
  FunctionSymbol,
  FunctionType,
  GenericTypeParameter,
  ModuleSymbol,
  PrimitiveType,
  StructSymbol,
  StructType,
  Symbol,
  TraitSymbol,
  TraitType,
  Type,
  VariableSymbol,
)


class DeclarationPass(ImportLoaderMixin):
  """Executes preliminary module imports and top-level global symbol
  registration.
  """

  VALID_ANNOTATION_PATH_RE = re.compile(
    r"^[a-zA-Z_][a-zA-Z0-9_]*(\.[a-zA-Z_][a-zA-Z0-9_]*)*$"
  )

  @staticmethod
  def validate_annotations(
    checker: Any, annotations: list[Any], node: Any | None = None
  ) -> None:
    """Validates that @extern and @export string arguments are well-formed
    identifier paths.
    """
    for ann in annotations or []:
      if (
        ann.name in ("extern", "export")
        and ann.arg is not None
        and not DeclarationPass.VALID_ANNOTATION_PATH_RE.match(ann.arg)
      ):
        checker.error(
          f"Invalid identifier path in '@{ann.name}' annotation: '{ann.arg}'.",
          node=node,
        )

  @staticmethod
  def validate_parameter_defaults(
    checker: Any, parameters: list[ParameterNode]
  ) -> None:
    """Validates that parameters without default values do not follow parameters
    with default values.
    """
    seen_default = False
    for p in parameters:
      if p.default_expr is not None:
        seen_default = True
      elif seen_default:
        checker.error(
          f"Parameter without a default value '{p.name}' cannot follow a "
          "parameter with a default value.",
          node=p,
        )

  @staticmethod
  def validate_parameter_types(
    checker: Any, parameters: list[ParameterNode], func_name: str
  ) -> None:
    """Validates that all non-'self' parameters declare explicit types."""
    for p in parameters:
      if p.param_type is None and p.name != "self":
        checker.error(
          f"Parameter '{p.name}' of '{func_name}' requires an explicit "
          "type annotation.",
          node=p,
        )

  @staticmethod
  def _validate_decl_annotations(checker: Any, decl: ASTNode) -> None:
    """Validates annotations on a top-level declaration and its members."""
    if (
      isinstance(
        decl, (FuncDeclNode, StructDeclNode, TraitDeclNode, VarDeclNode)
      )
      and decl.annotations
    ):
      DeclarationPass.validate_annotations(checker, decl.annotations, node=decl)
    if isinstance(decl, TraitDeclNode):
      for member in decl.members:
        if member.annotations:
          DeclarationPass.validate_annotations(
            checker, member.annotations, node=member
          )
    elif isinstance(decl, ImplBlockNode):
      for member in decl.members:
        if member.func_decl.annotations:
          DeclarationPass.validate_annotations(
            checker, member.func_decl.annotations, node=member.func_decl
          )

  @staticmethod
  def _declare_enum_global(checker: Any, decl: EnumDeclNode) -> None:
    if checker.symbol_table.lookup_current_scope(
      decl.name
    ) or checker.symbol_table.lookup_type(decl.name):
      checker.error(f"Redefinition of identifier '{decl.name}'.", node=decl)
      return
    has_int_val = any(isinstance(m.value, int) for m in decl.members)
    has_str_val = any(isinstance(m.value, str) for m in decl.members)
    if has_int_val and has_str_val:
      checker.error(
        f"Enum '{decl.name}' cannot mix integer and string variant values.",
        node=decl,
      )
    current_val: int | str = "" if has_str_val else 0
    is_string_enum = has_str_val
    variants: dict[str, int | str] = {}
    seen_members: set[str] = set()
    for member in decl.members:
      if member.name in seen_members:
        checker.error(
          f"Duplicate member '{member.name}' in enum '{decl.name}'.",
          node=member,
        )
        continue
      seen_members.add(member.name)
      if member.value is not None:
        current_val = member.value
      elif is_string_enum:
        current_val = member.name
      variants[member.name] = current_val
      if isinstance(current_val, int):
        current_val += 1
    enum_type = EnumType(
      decl.name,
      variants,
      defining_module=checker.source_file_path or "__main__",
    )
    enum_type.ast_decl = decl
    checker.symbol_table.define_type(decl.name, enum_type)
    checker.symbol_table.define(decl.name, EnumSymbol(decl.name, enum_type))

  @staticmethod
  def _validate_unique_type_params(
    checker: Any, type_params: list[str], node: ASTNode
  ) -> None:
    """Rejects duplicate type parameter names in generic declarations."""
    seen: set[str] = set()
    for tp in type_params:
      if tp in seen:
        checker.error(
          f"Duplicate type parameter '{tp}'.",
          node=node,
          code="E_DUPLICATE_SYMBOL",
        )
      seen.add(tp)

  @staticmethod
  def _parse_trait_annotations(
    checker: Any, decl: TraitDeclNode
  ) -> tuple[bool, bool]:
    """Returns `(is_arena_safe, is_extern_handle)` for a trait declaration."""
    is_arena_safe = any(a.name == "arena_safe" for a in decl.annotations)
    extern_anns = [a for a in decl.annotations if a.name == "extern"]
    for ann in extern_anns:
      if ann.arg is not None:
        checker.error(
          f"'@extern' on trait '{decl.name}' does not take an argument; "
          "use bare '@extern'.",
          node=decl,
          code="E_INVALID_TRAIT_IMPL",
        )
    return is_arena_safe, bool(extern_anns)

  @staticmethod
  def _register_trait_shell(
    checker: Any, decl: TraitDeclNode
  ) -> TraitType | None:
    """Pass 1b.1: Registers the trait type name before resolving signatures."""
    if checker.symbol_table.lookup_current_scope(
      decl.name
    ) or checker.symbol_table.lookup_type(decl.name):
      checker.error(f"Redefinition of identifier '{decl.name}'.", node=decl)
      return None
    DeclarationPass._validate_unique_type_params(
      checker, decl.type_params, decl
    )
    is_arena_safe, is_extern_handle = DeclarationPass._parse_trait_annotations(
      checker, decl
    )
    trait_type = TraitType(
      decl.name,
      type_params=decl.type_params,
      ast_decl=decl,
      defining_module=checker.source_file_path or "__main__",
      is_arena_safe=is_arena_safe,
      is_extern_handle=is_extern_handle,
    )
    checker.symbol_table.define_type(decl.name, trait_type)
    checker.symbol_table.define(decl.name, TraitSymbol(decl.name, trait_type))
    return trait_type

  @staticmethod
  def _populate_trait_members(
    checker: Any, decl: TraitDeclNode, trait_type: TraitType
  ) -> None:
    """Pass 1b.2: Resolves trait member signatures after all traits register."""
    if decl.type_params:
      checker.symbol_table.enter_scope()
      for tp in decl.type_params:
        checker.symbol_table.define_type(tp, GenericTypeParameter(tp))
    for member in decl.members:
      if member.type_params:
        checker.error(
          f"Generic trait method '{member.name}' in trait '{decl.name}' is "
          "not yet supported; parameterize the trait itself instead.",
          node=member,
          code="E_INVALID_TRAIT_IMPL",
        )
        continue
      if member.name in trait_type.methods:
        checker.error(
          f"Duplicate method '{member.name}' in trait '{decl.name}'.",
          node=member,
        )
        continue
      DeclarationPass.validate_parameter_defaults(checker, member.parameters)
      DeclarationPass.validate_parameter_types(
        checker, member.parameters, member.name
      )
      p_types: list[Type] = [
        trait_type
        if p.name == "self" and p.param_type is None
        else checker._resolve_type_node(p.param_type)
        for p in member.parameters
      ]
      param_names = [p.name for p in member.parameters]
      extern_name = next(
        (a.arg for a in member.annotations if a.name == "export" and a.arg),
        None,
      )
      param_defaults = [p.default_expr for p in member.parameters]
      trait_type.methods[member.name] = FunctionType(
        p_types,
        checker._resolve_return_types(member),
        [p.is_mutable and not p.is_move for p in member.parameters],
        param_names=param_names,
        has_self=bool(param_names) and param_names[0] == "self",
        extern_name=extern_name,
        num_defaults=sum(1 for d in param_defaults if d is not None),
        param_defaults=param_defaults,
        ast_decl=member,
        param_moves=[p.is_move for p in member.parameters],
      )
      if member.body is not None:
        trait_type.default_methods[member.name] = member
    if decl.type_params:
      checker.symbol_table.exit_scope()

  @staticmethod
  def _declare_traits_global(checker: Any, valid_decls: list[ASTNode]) -> None:
    """Pass 1b: Registers all trait shells, then populates member signatures."""
    registered: list[tuple[TraitDeclNode, TraitType]] = []
    for decl in valid_decls:
      if isinstance(decl, TraitDeclNode):
        trait_type = DeclarationPass._register_trait_shell(checker, decl)
        if trait_type is not None:
          registered.append((decl, trait_type))
    for trait_decl, trait_type in registered:
      DeclarationPass._populate_trait_members(checker, trait_decl, trait_type)

  @staticmethod
  def _declare_var_global(checker: Any, decl: VarDeclNode) -> None:
    """Pre-registers @extern globals and type-alias module bindings."""
    for i, name in enumerate(decl.names):
      if checker.symbol_table.lookup_current_scope(
        name
      ) or checker.symbol_table.lookup_type(name):
        checker.error(
          f"Redefinition of identifier '{name}'.",
          node=decl,
          code="E_DUPLICATE_SYMBOL",
        )
        continue
      if any(a.name == "extern" for a in decl.annotations):
        if decl.exprs:
          checker.error(
            "An '@extern' variable declaration cannot have an initializer "
            "expression.",
            node=decl,
          )
        v_type = (
          checker._resolve_type_node(decl.val_types[i])
          if (decl.val_types and i < len(decl.val_types) and decl.val_types[i])
          else PrimitiveType("none")
        )
        if not decl.val_types or not decl.val_types[i]:
          checker.error(
            f"An '@extern' variable declaration for '{name}' requires an "
            "explicit type annotation.",
            node=decl,
          )
        sym = VariableSymbol(name, v_type, decl.is_mutable, ast_decl=decl)
        # Mark so Pass 2 (`visit_VarDeclNode`) knows this global was
        # pre-declared.
        sym.from_declare_globals = True
        sym.is_extern = True
        checker.symbol_table.define(name, sym)
      elif decl.exprs and i < len(decl.exprs):
        expr_node = decl.exprs[i]
        val_t = None
        is_type_alias = False
        if isinstance(expr_node, MemberAccessNode) and isinstance(
          expr_node.receiver, IdentifierNode
        ):
          mod_sym = checker.symbol_table.lookup(expr_node.receiver.name)
          if isinstance(mod_sym, ModuleSymbol):
            exp = mod_sym.lookup_export(expr_node.member)
            if isinstance(exp, Type):
              val_t = exp
              is_type_alias = True
            elif isinstance(exp, (StructSymbol, EnumSymbol, TraitSymbol)) or (
              isinstance(exp, VariableSymbol) and exp.is_type_alias
            ):
              val_t = exp.symbol_type
              is_type_alias = True
            elif isinstance(exp, Symbol) and isinstance(exp.symbol_type, Type):
              val_t = exp.symbol_type
        elif isinstance(expr_node, IdentifierNode):
          exp_sym = checker.symbol_table.lookup(expr_node.name)
          if isinstance(exp_sym, (StructSymbol, EnumSymbol, TraitSymbol)) or (
            isinstance(exp_sym, VariableSymbol) and exp_sym.is_type_alias
          ):
            val_t = exp_sym.symbol_type
            is_type_alias = True
          else:
            exp = checker.symbol_table.lookup_type(expr_node.name)
            if isinstance(exp, Type):
              val_t = exp
              is_type_alias = True
        if val_t:
          if is_type_alias and decl.is_mutable:
            checker.error(
              f"Type alias '{name}' cannot be declared mutable with 'var'; "
              "use 'let' instead.",
              node=decl,
            )
            continue
          sym = VariableSymbol(name, val_t, decl.is_mutable, ast_decl=decl)
          sym.from_declare_globals = True
          if is_type_alias:
            sym.is_type_alias = True
            checker.symbol_table.define_type(name, val_t)
          checker.symbol_table.define(name, sym)

  @staticmethod
  def _declare_func_global(checker: Any, decl: FuncDeclNode) -> None:
    if checker.symbol_table.lookup_current_scope(
      decl.name
    ) or checker.symbol_table.lookup_type(decl.name):
      checker.error(
        f"Redefinition of identifier '{decl.name}'.",
        node=decl,
        code="E_DUPLICATE_SYMBOL",
      )
      return
    DeclarationPass._validate_unique_type_params(
      checker, decl.type_params, decl
    )
    DeclarationPass.validate_parameter_defaults(checker, decl.parameters)
    DeclarationPass.validate_parameter_types(
      checker, decl.parameters, decl.name
    )
    if decl.type_params:
      checker.symbol_table.enter_scope()
      for tp in decl.type_params:
        checker.symbol_table.define_type(tp, GenericTypeParameter(tp))
    param_types = []
    param_mutabilities = []
    param_moves = []
    for p in decl.parameters:
      param_types.append(checker._resolve_type_node(p.param_type))
      param_mutabilities.append(p.is_mutable and not p.is_move)
      param_moves.append(p.is_move)
    ret_type = checker._resolve_return_types(decl)
    if decl.type_params:
      checker.symbol_table.exit_scope()
    num_defaults = sum(1 for p in decl.parameters if p.default_expr is not None)
    param_defaults = [p.default_expr for p in decl.parameters]
    signature = FunctionType(
      param_types,
      ret_type,
      param_mutabilities,
      param_names=[p.name for p in decl.parameters],
      num_defaults=num_defaults,
      param_defaults=param_defaults,
      ast_decl=decl,
      param_moves=param_moves,
    )
    checker.symbol_table.define(
      decl.name,
      FunctionSymbol(
        decl.name, signature, type_params=decl.type_params, ast_decl=decl
      ),
    )

  @staticmethod
  def _resolve_alias_rhs_type(checker: Any, expr_node: ASTNode) -> Type | None:
    """Resolves a module-level `let Alias = Type;` RHS if it denotes a type."""
    if isinstance(expr_node, MemberAccessNode) and isinstance(
      expr_node.receiver, IdentifierNode
    ):
      mod_sym = checker.symbol_table.lookup(expr_node.receiver.name)
      if isinstance(mod_sym, ModuleSymbol):
        exp = mod_sym.lookup_export(expr_node.member)
        if isinstance(exp, Type):
          return exp
        if isinstance(exp, (StructSymbol, EnumSymbol, TraitSymbol)) or (
          isinstance(exp, VariableSymbol) and exp.is_type_alias
        ):
          return exp.symbol_type
    elif isinstance(expr_node, IdentifierNode):
      exp_sym = checker.symbol_table.lookup(expr_node.name)
      if isinstance(exp_sym, (StructSymbol, EnumSymbol, TraitSymbol)) or (
        isinstance(exp_sym, VariableSymbol) and exp_sym.is_type_alias
      ):
        return exp_sym.symbol_type
      exp_t = checker.symbol_table.lookup_type(expr_node.name)
      if isinstance(exp_t, Type):
        return exp_t
    return None

  @staticmethod
  def _declare_type_aliases_global(
    checker: Any, valid_decls: list[ASTNode]
  ) -> set[tuple[int, int]]:
    """Pre-registers module-level type aliases in a fixed-point loop so traits,
    forward functions, and chained aliases (`let B = A; let A = Foo;`) resolve.
    """
    registered_var_slots: set[tuple[int, int]] = set()
    alias_progress = True
    while alias_progress:
      alias_progress = False
      for decl in valid_decls:
        if (
          not isinstance(decl, VarDeclNode)
          or any(a.name == "extern" for a in decl.annotations)
          or not decl.exprs
        ):
          continue
        for i, name in enumerate(decl.names):
          slot = (id(decl), i)
          if slot in registered_var_slots or i >= len(decl.exprs):
            continue
          val_t = DeclarationPass._resolve_alias_rhs_type(
            checker, decl.exprs[i]
          )
          if val_t is None:
            continue
          registered_var_slots.add(slot)
          if checker.symbol_table.lookup_current_scope(
            name
          ) or checker.symbol_table.lookup_type(name):
            checker.error(
              f"Redefinition of identifier '{name}'.",
              node=decl,
              code="E_DUPLICATE_SYMBOL",
            )
            continue
          if decl.is_mutable:
            checker.error(
              f"Type alias '{name}' cannot be declared mutable with 'var'; "
              "use 'let' instead.",
              node=decl,
            )
            continue
          sym = VariableSymbol(name, val_t, False, ast_decl=decl)
          sym.from_declare_globals = True
          sym.is_type_alias = True
          sym.is_constant_expr = True
          checker.symbol_table.define_type(name, val_t)
          checker.symbol_table.define(name, sym)
          alias_progress = True
    return registered_var_slots

  @staticmethod
  def declare_globals(checker: Any, program: ProgramNode) -> None:
    """Pass 1: Collect struct, enum, trait, var, and function declarations."""
    valid_decls: list[ASTNode] = []
    for decl in program.declarations:
      if not isinstance(
        decl,
        (
          StructDeclNode,
          EnumDeclNode,
          TraitDeclNode,
          VarDeclNode,
          FuncDeclNode,
          ImplBlockNode,
        ),
      ):
        checker.error(
          "Executable statements are not permitted at module scope. All "
          "executable logic must reside inside 'func main()' or a function.",
          node=decl,
        )
        continue
      DeclarationPass._validate_decl_annotations(checker, decl)
      valid_decls.append(decl)

    # Pass 1a: Register struct and enum type names first so traits and
    # functions declared earlier in the file can reference them.
    for decl in valid_decls:
      if isinstance(decl, StructDeclNode):
        if checker.symbol_table.lookup_current_scope(
          decl.name
        ) or checker.symbol_table.lookup_type(decl.name):
          checker.error(f"Redefinition of identifier '{decl.name}'.", node=decl)
          continue
        DeclarationPass._validate_unique_type_params(
          checker, decl.type_params, decl
        )
        struct_type = StructType(
          decl.name,
          parent_names=decl.parent_names,
          is_prototype=decl.is_prototype,
          type_params=decl.type_params,
          ast_decl=decl,
          defining_module=checker.source_file_path or "__main__",
          is_imported=False,
        )
        checker.symbol_table.define_type(decl.name, struct_type)
        checker.symbol_table.define(
          decl.name, StructSymbol(decl.name, struct_type)
        )
      elif isinstance(decl, EnumDeclNode):
        DeclarationPass._declare_enum_global(checker, decl)

    # Pass 1a.5: Pre-register module-level type aliases.
    registered_var_slots = DeclarationPass._declare_type_aliases_global(
      checker, valid_decls
    )

    # Pass 1b: Register traits (two-phase so mutually referencing traits work).
    DeclarationPass._declare_traits_global(checker, valid_decls)

    # Pass 1b.5: Register remaining module variables (including @extern globals
    # and aliases to traits declared in Pass 1b) before function signatures.
    for decl in valid_decls:
      if isinstance(decl, VarDeclNode):
        if all(
          (id(decl), idx) in registered_var_slots
          for idx in range(len(decl.names))
        ):
          continue
        DeclarationPass._declare_var_global(checker, decl)

    # Pass 1c: Register function signatures and validate impl method parameters.
    for decl in valid_decls:
      if isinstance(decl, FuncDeclNode):
        DeclarationPass._declare_func_global(checker, decl)
      elif isinstance(decl, ImplBlockNode):
        DeclarationPass._validate_unique_type_params(
          checker, decl.type_params, decl
        )
        for member in decl.members:
          DeclarationPass._validate_unique_type_params(
            checker, member.func_decl.type_params, member.func_decl
          )
          DeclarationPass.validate_parameter_types(
            checker, member.func_decl.parameters, member.func_decl.name
          )
