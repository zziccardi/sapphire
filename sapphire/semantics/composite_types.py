"""Composite nominal type definitions (structs, traits, and enums).

Extracted from `sapphire/semantics/types.py` to keep the core type hierarchy
compact. All public classes are re-exported from `sapphire.semantics.types`.
"""

from __future__ import annotations

from typing import Any, override

from sapphire.semantics.types import FunctionType, Type, _modules_match


class StructField:
  """Represents a field in a struct."""

  __slots__ = (
    "comments",
    "field_type",
    "has_default",
    "has_explicit_default",
    "is_mutable",
    "is_static",
    "name",
  )

  def __init__(
    self,
    name: str,
    field_type: Type,
    is_mutable: bool,
    has_default: bool = False,
    has_explicit_default: bool = False,
    comments: str = "",
    is_static: bool = False,
  ):
    self.name = name
    self.field_type = field_type
    self.is_mutable = is_mutable
    self.has_default = has_default
    self.has_explicit_default = has_explicit_default
    self.comments = comments
    self.is_static = is_static


class StructMethod:
  """Represents a method in a struct impl block."""

  __slots__ = (
    "ast_decl",
    "impl_trait_name",
    "is_trait_default",
    "method_type",
    "modifier",
    "name",
  )

  def __init__(
    self,
    name: str,
    method_type: FunctionType,
    modifier: str | None,
    is_trait_default: bool = False,
    impl_trait_name: str | None = None,
    ast_decl: Any | None = None,
  ):
    self.name = name
    self.method_type = method_type
    self.modifier = modifier  # 'static', 'var', or None
    self.is_trait_default = is_trait_default
    self.impl_trait_name = impl_trait_name
    self.ast_decl: Any | None = ast_decl


class StructType(Type):
  """Represents a user-defined struct type."""

  __slots__ = (
    "fields",
    "generic_base",
    "implemented_trait_instances",
    "implemented_trait_types",
    "implemented_traits",
    "is_cloned",
    "is_prototype",
    "methods",
    "name",
    "parent_names",
    "parent_types",
    "static_fields",
    "type_args",
    "type_params",
  )

  def __init__(
    self,
    name: str,
    parent_names: str | list[str] | None = None,
    is_prototype: bool = False,
    comments: str | None = None,
    type_params: list[str] | None = None,
    ast_decl: Any | None = None,
    parent_name: str | None = None,
    defining_module: str | None = None,
    is_imported: bool = False,
  ):
    super().__init__()
    self.name = name
    if parent_names is None:
      self.parent_names = [parent_name] if parent_name else []
    elif isinstance(parent_names, str):
      self.parent_names = [parent_names]
    else:
      self.parent_names = list(parent_names)
    self.parent_types: list[StructType] = []
    self.fields: dict[str, StructField] = {}
    self.static_fields: dict[str, StructField] = {}
    self.methods: dict[str, StructMethod] = {}
    self.implemented_traits: set[str] = set()
    self.implemented_trait_types: dict[str, TraitType] = {}
    self.implemented_trait_instances: list[TraitType] = []
    self.is_cloned = False  # Set during clone-tracking analysis
    self.is_prototype = is_prototype
    self.comments = comments or ""
    self.type_params = type_params or []
    self.type_args: list[Type] = []
    self.generic_base: StructType | None = None
    self.ast_decl = ast_decl
    self.defining_module = defining_module
    self.is_imported = is_imported

  def check_explicitly_copyable(
    self,
    symbol_table: Any | None = None,
    _seen: set[str] | None = None,
    _is_top_level: bool = True,
  ) -> tuple[bool, str | None]:
    """Validates whether this struct can be copied via explicit `copy expr`."""
    if self.is_prototype:
      if _is_top_level:
        return (
          False,
          f"Cannot use 'copy' on proto type '{self.name}'; use 'clone' for "
          "prototypal delegation.",
        )
      return True, None
    if self.has_custom_copy:
      return True, None
    seen = set() if _seen is None else set(_seen)
    if self.name in seen:
      return True, None
    seen.add(self.name)
    if self.has_any_destructor(symbol_table):
      return (
        False,
        f"Struct '{self.name}' cannot be auto-copied because it (or a "
        f"parent) defines '__del__'; define 'func __copy__(): {self.name}' "
        "explicitly.",
      )
    if self.ancestor_has_custom_copy(symbol_table):
      return (
        False,
        f"Struct '{self.name}' cannot be auto-copied because a parent struct "
        f"defines custom '__copy__'; define 'func __copy__(): {self.name}' "
        "explicitly.",
      )
    for f_name, field in self.fields.items():
      ok, err = field.field_type.is_explicitly_copyable_type(
        symbol_table, seen, _is_top_level=False
      )
      if not ok:
        return (
          False,
          f"Struct '{self.name}' cannot be auto-copied because field "
          f"'{f_name}' of type '{field.field_type}' is not copyable: {err}",
        )
    return True, None

  def add_implemented_trait(self, trait: TraitType) -> None:
    """Records a trait implementation (preserving generic type arguments)."""
    self.implemented_traits.add(trait.name)
    self.implemented_trait_types[trait.name] = trait
    for existing in self.implemented_trait_instances:
      if existing == trait:
        return
    self.implemented_trait_instances.append(trait)

  def get_static_field(
    self,
    name: str,
    symbol_table: Any | None = None,
    _seen: set[tuple[str | None, str]] | None = None,
  ) -> StructField | None:
    """Looks up a `static let` field on this struct or its ancestor chain."""
    if name in self.static_fields:
      return self.static_fields[name]
    seen = set() if _seen is None else set(_seen)
    key = (self.defining_module, self.name)
    if key in seen:
      return None
    seen.add(key)
    for parent in self.parent_types:
      if isinstance(parent, StructType):
        found = parent.get_static_field(name, symbol_table, seen)
        if found is not None:
          return found
    if self.parent_names and symbol_table:
      for p_name in self.parent_names:
        parent = symbol_table.lookup_type(p_name)
        if isinstance(parent, StructType):
          found = parent.get_static_field(name, symbol_table, seen)
          if found is not None:
            return found
    return None

  @property
  def parent_name(self) -> str | None:
    return self.parent_names[0] if self.parent_names else None

  @property
  def has_destructor(self) -> bool:
    return "__del__" in self.methods

  def has_any_destructor(
    self,
    symbol_table: Any | None = None,
    _seen: set[str] | None = None,
  ) -> bool:
    """Returns True if this struct or any ancestor struct defines '__del__'."""
    if "__del__" in self.methods:
      return True
    seen = set() if _seen is None else set(_seen)
    if self.name in seen:
      return False
    seen.add(self.name)
    for parent in self.parent_types:
      if isinstance(parent, StructType) and parent.has_any_destructor(
        symbol_table, seen
      ):
        return True
    if self.parent_names and symbol_table:
      for p_name in self.parent_names:
        parent = symbol_table.lookup_type(p_name)
        if isinstance(parent, StructType) and parent.has_any_destructor(
          symbol_table, seen
        ):
          return True
    return False

  @property
  def has_custom_copy(self) -> bool:
    return "__copy__" in self.methods

  def ancestor_has_custom_copy(
    self,
    symbol_table: Any | None = None,
    _seen: set[str] | None = None,
  ) -> bool:
    """Returns True if any ancestor struct defines '__copy__'."""
    seen = set() if _seen is None else set(_seen)
    if self.name in seen:
      return False
    seen.add(self.name)
    for parent in self.parent_types:
      if isinstance(parent, StructType) and (
        parent.has_custom_copy
        or parent.ancestor_has_custom_copy(symbol_table, seen)
      ):
        return True
    if self.parent_names and symbol_table:
      for p_name in self.parent_names:
        parent = symbol_table.lookup_type(p_name)
        if isinstance(parent, StructType) and (
          parent.has_custom_copy
          or parent.ancestor_has_custom_copy(symbol_table, seen)
        ):
          return True
    return False

  @parent_name.setter
  def parent_name(self, value: str | None) -> None:
    if value is None:
      self.parent_names = []
    else:
      self.parent_names = [value]

  def has_ancestor(
    self,
    target: StructType,
    symbol_table: Any | None = None,
    _seen: set[tuple[str | None, str]] | None = None,
  ) -> bool:
    """Returns True if *target* is a strict transitive parent of this struct."""
    seen = set() if _seen is None else set(_seen)
    key = (self.defining_module, self.name)
    if key in seen:
      return False
    seen.add(key)

    parents: list[StructType] = list(self.parent_types)
    if not parents and self.parent_names and symbol_table:
      for p_name in self.parent_names:
        parent = symbol_table.lookup_type(p_name)
        if isinstance(parent, StructType):
          parents.append(parent)

    for parent in parents:
      if parent is target or (
        parent.defining_module == target.defining_module
        and parent.name == target.name
      ):
        return True
      if parent.has_ancestor(target, symbol_table, seen):
        return True
    return False

  def get_method(
    self,
    name: str,
    symbol_table: Any | None = None,
    _visited: set[int] | None = None,
  ) -> StructMethod | None:
    """Look up a method on this struct, falling back to parent structs if
    symbol_table is provided.
    """
    seen = _visited if _visited is not None else set()
    if id(self) in seen:
      return None
    seen.add(id(self))
    if name in self.methods:
      return self.methods[name]
    if self.parent_types:
      for parent in self.parent_types:
        res = parent.get_method(name, symbol_table, seen)
        if res:
          return res
    if self.parent_names and symbol_table:
      for p_name in self.parent_names:
        parent = symbol_table.lookup_type(p_name)
        if isinstance(parent, StructType):
          res = parent.get_method(name, symbol_table, seen)
          if res:
            return res
    return None

  def implements_trait(
    self,
    trait: TraitType,
    symbol_table: Any | None = None,
    _visited: set[int] | None = None,
  ) -> bool:
    """Returns True if this struct nominally implements the given trait
    (directly or via parent structs).
    """
    seen = _visited if _visited is not None else set()
    if id(self) in seen:
      return False
    seen.add(id(self))
    if self.implemented_trait_instances:
      for impl_trait in self.implemented_trait_instances:
        if impl_trait == trait:
          return True
    elif trait.name in self.implemented_traits:
      impl_trait = self.implemented_trait_types.get(trait.name)
      if impl_trait is None or impl_trait == trait:
        return True
    if self.parent_types:
      for parent in self.parent_types:
        if isinstance(parent, StructType) and parent.implements_trait(
          trait, symbol_table, seen
        ):
          return True
    if self.parent_names and symbol_table:
      for p_name in self.parent_names:
        parent = symbol_table.lookup_type(p_name)
        if isinstance(parent, StructType) and parent.implements_trait(
          trait, symbol_table, seen
        ):
          return True
    return False

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, StructType):
      return False
    # Struct types are compared by name and defining module (nominal typing).
    if self.name != other.name or not _modules_match(
      self.defining_module, other.defining_module
    ):
      return False
    if (self.generic_base is not None and self.type_params) or (
      other.generic_base is not None and other.type_params
    ):
      return self.type_args == other.type_args
    return True

  @override
  def __repr__(self) -> str:
    if self.type_params and self.type_args:
      return f"{self.name}<{', '.join(str(a) for a in self.type_args)}>"
    if self.type_params:
      return f"{self.name}<{', '.join(self.type_params)}>"
    return self.name


class TraitType(Type):
  """Represents a user-defined trait type."""

  __slots__ = (
    "default_methods",
    "generic_base",
    "implementors",
    "is_arena_safe",
    "methods",
    "name",
    "type_args",
    "type_params",
  )

  def __init__(
    self,
    name: str,
    comments: str | None = None,
    type_params: list[str] | None = None,
    ast_decl: Any | None = None,
    defining_module: str | None = None,
    is_arena_safe: bool = False,
    type_args: list[Type] | None = None,
    generic_base: TraitType | None = None,
  ):
    super().__init__()
    self.name = name
    self.methods: dict[str, FunctionType] = {}
    self.default_methods: dict[str, Any] = {}
    self.comments = comments or ""
    self.type_params = type_params or []
    self.type_args: list[Type] = list(type_args) if type_args else []
    self.generic_base: TraitType | None = generic_base
    self.ast_decl = ast_decl
    self.defining_module = defining_module
    self.is_imported: bool = False
    self.implementors: list[StructType] = []
    self.is_arena_safe: bool = is_arena_safe

  def add_implementor(self, struct_type: StructType) -> None:
    """Records a struct or proto that implements this trait."""
    for existing in self.implementors:
      if existing is struct_type or existing == struct_type:
        return
    self.implementors.append(struct_type)

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, TraitType):
      return False
    if self.name != other.name or not _modules_match(
      self.defining_module, other.defining_module
    ):
      return False
    return self.type_args == other.type_args

  @override
  def __repr__(self) -> str:
    if self.type_args:
      return f"trait {self.name}<{', '.join(str(a) for a in self.type_args)}>"
    if self.type_params:
      return f"trait {self.name}<{', '.join(self.type_params)}>"
    return f"trait {self.name}"


class EnumType(Type):
  """Represents a custom enum type definition."""

  __slots__ = ("name", "variants")

  def __init__(
    self,
    name: str,
    variants: dict[str, int | str] | None = None,
    comments: str | None = None,
    defining_module: str | None = None,
    ast_decl: Any | None = None,
  ):
    super().__init__()
    self.name = name
    self.variants: dict[str, int | str] = variants or {}
    self.comments = comments or ""
    self.defining_module = defining_module
    self.ast_decl = ast_decl
    self.is_imported: bool = False

  @property
  def value_type(self) -> str:
    """Returns 'String' if any variant is a string, otherwise 'int'."""
    if any(isinstance(v, str) for v in self.variants.values()):
      return "String"
    return "int"

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, EnumType):
      return False
    return self.name == other.name and _modules_match(
      self.defining_module, other.defining_module
    )

  @override
  def __repr__(self) -> str:
    return self.name
