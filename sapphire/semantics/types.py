"""Type representations and built-in method tables for Sapphire.

This module defines the Type class hierarchy and built-in method
signatures used by the semantic analyzer and LSP.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, override


def _modules_match(m1: str | None, m2: str | None) -> bool:
  """Returns True if two optional defining_module paths refer to the same
  module.
  """
  if m1 is None or m2 is None:
    return True
  if m1 == m2:
    return True
  if m1 == "__main__" or m2 == "__main__":
    return False
  return Path(m1).resolve() == Path(m2).resolve()


# ==========================================
# Type Representations
# ==========================================


class Type:
  """Base class for all types in the Sapphire type system."""

  __slots__ = ("ast_decl", "comments", "defining_module", "is_imported")

  def __init__(self) -> None:
    self.ast_decl: Any | None = None
    self.comments: Any = ""
    self.defining_module: str | None = None
    self.is_imported: bool = False

  def is_compatible(self, other: Type) -> bool:
    """Returns True if self is compatible with other (e.g. for assignment)."""
    if isinstance(other, ErrorType):
      return True
    if is_void_type(self) or is_void_type(other):
      return is_void_type(self) and is_void_type(other)
    if isinstance(self, NoneType) and isinstance(other, OptionalType):
      return True
    if isinstance(self, OptionalType) and isinstance(other, OptionalType):
      return self.base_type.is_compatible(other.base_type)
    if isinstance(other, OptionalType) and not isinstance(self, OptionalType):
      # Safe assignment of T to T?
      return self.is_compatible(other.base_type)
    if (
      isinstance(self, PrimitiveType)
      and self.name == "int"
      and isinstance(other, PrimitiveType)
      and other.name == "float"
    ):
      return True
    if isinstance(other, TraitType) and isinstance(self, StructType):
      return self.implements_trait(other)
    return self == other

  def is_invariant_compatible(self, other: Type) -> bool:
    """Returns True if self is mutably (invariantly) compatible with other."""
    return is_invariant_compatible(self, other)

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, Type):
      return False
    return type(self) is type(other)

  def is_move_only_type(
    self,
    symbol_table: Any | None = None,
    _seen: set[str] | None = None,
  ) -> bool:
    """Returns True if values of this type have Move-Only ownership."""
    if isinstance(self, (RefType, ArenaType, CoroutineType)):
      return True
    if isinstance(self, TraitType):
      return not self.is_extern_handle
    if isinstance(self, OptionalType):
      return self.base_type.is_move_only_type(symbol_table, _seen)
    if isinstance(self, ArrayType):
      return self.element_type.is_move_only_type(symbol_table, _seen)
    if isinstance(self, MapType):
      return self.key_type.is_move_only_type(
        symbol_table, _seen
      ) or self.value_type.is_move_only_type(symbol_table, _seen)
    if isinstance(self, StructType):
      if self.is_prototype:
        return False
      seen = set() if _seen is None else set(_seen)
      if self.name in seen:
        return False
      seen.add(self.name)
      if self.has_any_destructor(symbol_table):
        return True
      for field in self.fields.values():
        if field.field_type.is_move_only_type(symbol_table, seen):
          return True
    return False

  def is_shared_ref_lvalue_type(self) -> bool:
    """Returns True if this type is SharedRef<T> or Optional<SharedRef<T>>."""
    if isinstance(self, SharedRefType):
      return True
    if isinstance(self, OptionalType):
      return self.base_type.is_shared_ref_lvalue_type()
    return False

  def is_implicitly_copyable_type(
    self,
    symbol_table: Any | None = None,
    _seen: set[str] | None = None,
  ) -> bool:
    """Returns True if values of this type may be implicitly copied on
    assignment (trivial/flat value types).
    """
    if isinstance(
      self,
      (RefType, SharedRefType, ArenaType, CoroutineType, MapType),
    ):
      return False
    if isinstance(self, TraitType):
      # Opaque `@extern trait` handles alias host userdata in O(1) without
      # allocating, so they behave as Tier 1 copyable handles.
      return self.is_extern_handle
    if isinstance(self, OptionalType):
      return self.base_type.is_implicitly_copyable_type(symbol_table, _seen)
    if isinstance(self, ArrayType):
      if not self.is_fixed_size:
        return False
      return self.element_type.is_implicitly_copyable_type(symbol_table, _seen)
    if isinstance(self, StructType):
      return bool(self.is_prototype)
    return True

  def is_explicitly_copyable_type(
    self,
    symbol_table: Any | None = None,
    _seen: set[str] | None = None,
    _is_top_level: bool = True,
  ) -> tuple[bool, str | None]:
    """Returns `(ok, error_message)` for explicit `copy expr` expressions."""
    if isinstance(self, SharedRefType):
      return (
        False,
        f"Cannot use 'copy' on '{self}'; call '.share()' to share ownership.",
      )
    if isinstance(self, (ArenaType, CoroutineType)):
      return False, f"Type '{self}' is not copyable."
    if isinstance(self, TraitType) and not self.is_extern_handle:
      return (
        False,
        f"Trait value '{self}' is move-only and cannot be copied; copy the "
        "concrete struct before coercing to the trait or define an explicit "
        "cloning method.",
      )
    if isinstance(self, RefType):
      ok, err = self.inner_type.is_explicitly_copyable_type(
        symbol_table, _seen, _is_top_level=False
      )
      if not ok:
        return (
          False,
          f"Cannot copy '{self}' because inner type '{self.inner_type}' is not "
          f"copyable: {err}",
        )
      return True, None
    if isinstance(self, OptionalType):
      return self.base_type.is_explicitly_copyable_type(
        symbol_table, _seen, _is_top_level=_is_top_level
      )
    if isinstance(self, ArrayType):
      ok, err = self.element_type.is_explicitly_copyable_type(
        symbol_table, _seen, _is_top_level=False
      )
      if not ok:
        return (
          False,
          f"Cannot copy array '{self}' because element type "
          f"'{self.element_type}' is not copyable: {err}",
        )
      return True, None
    if isinstance(self, MapType):
      ok_k, err_k = self.key_type.is_explicitly_copyable_type(
        symbol_table, _seen, _is_top_level=False
      )
      if not ok_k:
        return (
          False,
          f"Cannot copy map '{self}' because key type '{self.key_type}' is not "
          f"copyable: {err_k}",
        )
      ok_v, err_v = self.value_type.is_explicitly_copyable_type(
        symbol_table, _seen, _is_top_level=False
      )
      if not ok_v:
        return (
          False,
          f"Cannot copy map '{self}' because value type '{self.value_type}' is "
          f"not copyable: {err_v}",
        )
      return True, None
    if isinstance(self, StructType):
      return self.check_explicitly_copyable(symbol_table, _seen, _is_top_level)
    return True, None


class ErrorType(Type):
  """Poison sentinel type returned after a semantic error to curb cascades."""

  @override
  def is_compatible(self, other: Type) -> bool:
    return True

  @override
  def is_implicitly_copyable_type(
    self,
    symbol_table: Any | None = None,
    _seen: set[str] | None = None,
  ) -> bool:
    return True

  @override
  def is_explicitly_copyable_type(
    self,
    symbol_table: Any | None = None,
    _seen: set[str] | None = None,
    _is_top_level: bool = True,
  ) -> tuple[bool, str | None]:
    return True, None

  @override
  def __repr__(self) -> str:
    return "<error>"


class StringType(Type):
  """Represents the built-in String reference type."""

  __slots__ = ("name",)

  def __init__(self):
    super().__init__()
    self.name = "String"

  @override
  def __eq__(self, other: object) -> bool:
    return isinstance(other, StringType)

  @override
  def __repr__(self) -> str:
    return "String"


class PrimitiveType(Type):
  """Represents primitive scalar value types like 'int', 'float', 'bool'."""

  __slots__ = ("name",)

  def __init__(self, name: str):
    super().__init__()
    self.name = name

  @override
  def __eq__(self, other: object) -> bool:
    if self.name == "void":
      return is_void_type(other)
    if isinstance(other, NoneType) and self.name == "none":
      return True
    if not isinstance(other, PrimitiveType):
      return False
    return self.name.lower() == other.name.lower()

  @override
  def __repr__(self) -> str:
    return self.name


class VoidType(PrimitiveType):
  """Represents the non-value 'void' return/unit marker type.

  Distinct from ``NoneType`` (the type of the ``none`` literal and empty
  collection wildcard) so ``void`` cannot coerce to/from ``none`` or ``T?``.
  Subclasses ``PrimitiveType`` with ``name == 'void'`` for seamless
  compatibility with value-category checks across semantic passes and codegen.
  """

  __slots__ = ()

  def __init__(self) -> None:
    super().__init__("void")

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    return is_void_type(other)

  @override
  def __eq__(self, other: object) -> bool:
    return is_void_type(other)

  @override
  def __repr__(self) -> str:
    return "void"


class OptionalType(Type):
  """Represents an optional wrapper type (e.g., 'T?')."""

  __slots__ = ("base_type",)

  def __init__(self, base_type: Type):
    super().__init__()
    self.base_type = base_type

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, OptionalType):
      return False
    return self.base_type == other.base_type

  @override
  def __repr__(self) -> str:
    return f"{self.base_type}?"


class MultiReturnType(Type):
  """Represents a multi-return type tuple (e.g. (float, float))."""

  __slots__ = ("types",)

  def __init__(self, types: list[Type]):
    super().__init__()
    self.types = types

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, MultiReturnType):
      return False
    return self.types == other.types

  @override
  def __repr__(self) -> str:
    return f"({', '.join(str(t) for t in self.types)})"


class FunctionType(Type):
  """Represents a function type signature.

  Examples:
  * (int, int) -> float
  * (int, int) -> (float, float)
  """

  __slots__ = (
    "extern_name",
    "has_named_params",
    "has_self",
    "is_testing_assertion",
    "num_defaults",
    "param_defaults",
    "param_moves",
    "param_mutabilities",
    "param_names",
    "param_types",
    "return_type",
  )

  def __init__(
    self,
    param_types: list[Type],
    return_type: Any,
    param_mutabilities: list[bool] | None = None,
    param_names: list[str] | None = None,
    has_self: bool = False,
    extern_name: str | None = None,
    num_defaults: int = 0,
    param_defaults: list[Any] | None = None,
    ast_decl: Any | None = None,
    param_moves: list[bool] | None = None,
  ):
    super().__init__()
    self.param_types = param_types
    if isinstance(return_type, list):
      if len(return_type) == 0:
        self.return_type = PrimitiveType("none")
      elif len(return_type) == 1:
        self.return_type = return_type[0]
      else:
        self.return_type = MultiReturnType(return_type)
    else:
      self.return_type = return_type
    self.param_moves = (
      list(param_moves)
      if param_moves is not None
      else [False] * len(param_types)
    )
    self.param_mutabilities = param_mutabilities or [False] * len(param_types)
    self.has_named_params: bool = param_names is not None
    self.param_names = param_names or [f"p{i}" for i in range(len(param_types))]
    self.has_self = has_self or (
      bool(self.param_names) and self.param_names[0] == "self"
    )
    self.extern_name = extern_name
    self.num_defaults = num_defaults
    self.param_defaults = param_defaults or [None] * len(param_types)
    self.ast_decl = ast_decl
    self.comments: Any = None
    self.is_testing_assertion: bool = False

  @property
  def return_types(self) -> list[Type]:
    if isinstance(self.return_type, MultiReturnType):
      return self.return_type.types
    elif is_void_or_none_return(self.return_type):
      return []
    else:
      return [self.return_type]

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    if isinstance(other, OptionalType):
      return self.is_compatible(other.base_type)
    if not isinstance(other, FunctionType):
      return False
    if len(self.param_types) != len(other.param_types):
      return False
    if (
      self.param_mutabilities != other.param_mutabilities
      or self.param_moves != other.param_moves
    ):
      return False
    for p1, p2, is_mut in zip(
      self.param_types,
      other.param_types,
      self.param_mutabilities,
      strict=False,
    ):
      if is_mut:
        # Mutable `var` parameters are both read and written, so they must be
        # invariant (neither covariant nor contravariant).
        if not is_invariant_compatible(p1, p2):
          return False
      elif not p2.is_compatible(p1):
        return False
    ret1 = self.return_type
    ret2 = other.return_type
    is_void1 = isinstance(ret1, InferredType) or is_void_or_none_return(ret1)
    is_void2 = isinstance(ret2, InferredType) or is_void_or_none_return(ret2)
    if is_void1 and is_void2:
      return True
    return ret1.is_compatible(ret2)

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, FunctionType):
      return False
    ret1 = self.return_type
    ret2 = other.return_type
    is_void1 = isinstance(ret1, InferredType) or is_void_or_none_return(ret1)
    is_void2 = isinstance(ret2, InferredType) or is_void_or_none_return(ret2)
    ret_eq = (is_void1 and is_void2) or (ret1 == ret2)
    return (
      self.param_types == other.param_types
      and ret_eq
      and self.param_mutabilities == other.param_mutabilities
      and self.param_moves == other.param_moves
    )

  @override
  def __repr__(self) -> str:
    params_reprs = []
    for idx, t in enumerate(self.param_types):
      if idx < len(self.param_moves) and self.param_moves[idx]:
        params_reprs.append(f"move {t!r}")
      elif idx < len(self.param_mutabilities) and self.param_mutabilities[idx]:
        params_reprs.append(f"var {t!r}")
      else:
        params_reprs.append(repr(t))
    params_str = ", ".join(params_reprs)
    if is_void_or_none_return(self.return_type):
      ret_str = "()"
    else:
      ret_str = str(self.return_type)
    return f"({params_str}) -> {ret_str}"


class GenericTypeParameter(Type):
  """Represents a generic type parameter (e.g., 'T', 'K', 'V')."""

  __slots__ = ("name",)

  def __init__(self, name: str):
    super().__init__()
    self.name = name

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    if isinstance(other, OptionalType):
      return self.is_compatible(other.base_type)
    return self == other

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, GenericTypeParameter):
      return False
    return self.name == other.name

  @override
  def __repr__(self) -> str:
    return self.name


class ArenaType(Type):
  """Represents the built-in Arena type."""

  __slots__ = ()

  @property
  def has_destructor(self) -> bool:
    return True

  @override
  def __repr__(self) -> str:
    return "Arena"


class RangeType(Type):
  """Represents the built-in Range type returned by range()."""

  __slots__ = ()

  @override
  def __eq__(self, other: object) -> bool:
    return isinstance(other, RangeType)

  @override
  def __repr__(self) -> str:
    return "Range"


class NoneType(Type):
  """Represents the special type of the 'none' literal."""

  __slots__ = ()

  @override
  def __eq__(self, other: object) -> bool:
    if isinstance(other, NoneType):
      return True
    return bool(isinstance(other, PrimitiveType) and other.name == "none")

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    if isinstance(other, NoneType):
      return True
    if isinstance(other, PrimitiveType) and other.name == "none":
      return True
    return super().is_compatible(other)

  @override
  def __repr__(self) -> str:
    return "none"


class InferredType(Type):
  """Placeholder type for a lambda parameter whose type is being inferred.

  Used during the speculative body scan in ``visit_LambdaNode`` when neither
  an explicit annotation nor an enclosing ``expected_type`` is available.
  ``is_compatible`` returns ``True`` for all types so that no false arithmetic
  or comparison errors are emitted while the real type is being discovered.
  Once inference completes the placeholder is replaced with the resolved
  ``PrimitiveType`` before the symbol table entry is finalised.
  """

  __slots__ = ()

  @override
  def is_compatible(self, other: Type) -> bool:
    return True

  @override
  def __repr__(self) -> str:
    return "<inferred>"


class ArrayType(Type):
  """Represents an array type (e.g. '[int]' or '[int; 3]')."""

  __slots__ = ("element_type", "is_fixed_size", "size")

  def __init__(
    self,
    element_type: Type,
    size: int | None = None,
    is_fixed_size: bool | None = None,
  ):
    super().__init__()
    self.element_type = element_type
    self.size = size
    self.is_fixed_size = (
      (size is not None) if is_fixed_size is None else is_fixed_size
    )

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    if isinstance(other, ArrayType):
      if other.is_fixed_size and (
        not self.is_fixed_size or self.size != other.size
      ):
        return False
      # Only an untyped empty array literal (`self`) may wildcard into a
      # non-void target array type; never allow `[int] -> [none]/[void]`.
      if isinstance(self.element_type, NoneType):
        return not is_void_type(other.element_type)
      if isinstance(other.element_type, NoneType):
        return False
      return self.element_type.is_compatible(other.element_type)
    if isinstance(other, OptionalType):
      return self.is_compatible(other.base_type)
    return super().is_compatible(other)

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, ArrayType):
      return False
    return (
      self.element_type == other.element_type
      and self.size == other.size
      and self.is_fixed_size == other.is_fixed_size
    )

  @override
  def __repr__(self) -> str:
    if self.is_fixed_size and self.size is not None:
      return f"[{self.element_type}; {self.size}]"
    return f"[{self.element_type}]"


def strip_dynamic_array_sizes(type_obj: Type) -> Type:
  """Recursively clears literal-inferred `.size` on dynamic `ArrayType`s.

  Preserves static bounds on fixed-size `[T; N]` arrays (`is_fixed_size=True`)
  while widening all nested dynamic `[T]` dimensions (including inside
  `OptionalType`, `MapType`, `RefType`, and `SharedRefType`) so subsequent
  mutations cannot trigger false-positive static out-of-bounds errors.
  """
  if isinstance(type_obj, ArrayType):
    elem = strip_dynamic_array_sizes(type_obj.element_type)
    if type_obj.is_fixed_size:
      if elem is type_obj.element_type:
        return type_obj
      return ArrayType(elem, size=type_obj.size, is_fixed_size=True)
    if type_obj.size is None and elem is type_obj.element_type:
      return type_obj
    return ArrayType(elem, size=None, is_fixed_size=False)
  if isinstance(type_obj, OptionalType):
    base = strip_dynamic_array_sizes(type_obj.base_type)
    return type_obj if base is type_obj.base_type else OptionalType(base)
  if isinstance(type_obj, MapType):
    val = strip_dynamic_array_sizes(type_obj.value_type)
    if val is type_obj.value_type:
      return type_obj
    return MapType(type_obj.key_type, val)
  if isinstance(type_obj, RefType):
    inner = strip_dynamic_array_sizes(type_obj.inner_type)
    return type_obj if inner is type_obj.inner_type else RefType(inner)
  if isinstance(type_obj, SharedRefType):
    inner = strip_dynamic_array_sizes(type_obj.inner_type)
    return type_obj if inner is type_obj.inner_type else SharedRefType(inner)
  return type_obj


class MapType(Type):
  """Represents a map type (e.g. '[key_type: value_type]')."""

  __slots__ = ("key_type", "value_type")

  def __init__(self, key_type: Type, value_type: Type):
    super().__init__()
    self.key_type = key_type
    self.value_type = value_type

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    if isinstance(other, MapType):
      # Only an untyped empty map literal (`self`) may wildcard into a
      # non-void target map type; never allow `[K: V] -> [none: none]/[void]`.
      if isinstance(self.key_type, NoneType) and isinstance(
        self.value_type, NoneType
      ):
        return not is_void_type(other.key_type) and not is_void_type(
          other.value_type
        )
      if isinstance(other.key_type, NoneType) or isinstance(
        other.value_type, NoneType
      ):
        return False
      return self.key_type.is_compatible(
        other.key_type
      ) and self.value_type.is_compatible(other.value_type)
    if isinstance(other, OptionalType):
      return self.is_compatible(other.base_type)
    return super().is_compatible(other)

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, MapType):
      return False
    return (
      self.key_type == other.key_type and self.value_type == other.value_type
    )

  @override
  def __repr__(self) -> str:
    return f"[{self.key_type}: {self.value_type}]"


class CoroutineType(Type):
  """Represents a Coroutine type (e.g. 'Coroutine<T>' or 'Coroutine<void>')."""

  __slots__ = ("yield_type",)

  def __init__(self, yield_type: Type | None = None):
    super().__init__()
    if yield_type is None or is_void_type(yield_type):
      self.yield_type: Type = NoneType()
    else:
      self.yield_type = yield_type

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    if isinstance(other, CoroutineType):
      if isinstance(self.yield_type, NoneType) and isinstance(
        other.yield_type, NoneType
      ):
        return True
      if isinstance(self.yield_type, NoneType) or isinstance(
        other.yield_type, NoneType
      ):
        return False
      return self.yield_type.is_compatible(other.yield_type)
    if isinstance(other, OptionalType):
      return self.is_compatible(other.base_type)
    return super().is_compatible(other)

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, CoroutineType):
      return False
    return self.yield_type == other.yield_type

  @override
  def __repr__(self) -> str:
    if isinstance(self.yield_type, NoneType):
      return "Coroutine<void>"
    return f"Coroutine<{self.yield_type}>"


class RefType(Type):
  """Represents unique heap ownership 'Ref<T>'."""

  __slots__ = ("inner_type", "is_move_only")

  def __init__(self, inner_type: Type):
    super().__init__()
    self.inner_type = inner_type
    self.is_move_only = True

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    if isinstance(other, RefType):
      return self.inner_type.is_compatible(other.inner_type)
    if isinstance(other, OptionalType):
      return self.is_compatible(other.base_type)
    return super().is_compatible(other)

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, RefType):
      return False
    return self.inner_type == other.inner_type

  @override
  def __repr__(self) -> str:
    return f"Ref<{self.inner_type}>"


class SharedRefType(Type):
  """Represents reference-counted heap ownership 'SharedRef<T>'."""

  __slots__ = ("inner_type",)

  def __init__(self, inner_type: Type):
    super().__init__()
    self.inner_type = inner_type

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    if isinstance(other, SharedRefType):
      return self.inner_type.is_compatible(other.inner_type)
    if isinstance(other, OptionalType):
      return self.is_compatible(other.base_type)
    return super().is_compatible(other)

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, SharedRefType):
      return False
    return self.inner_type == other.inner_type

  @override
  def __repr__(self) -> str:
    return f"SharedRef<{self.inner_type}>"


class WeakRefType(Type):
  """Represents non-owning weak reference 'WeakRef<T>'."""

  __slots__ = ("inner_type",)

  def __init__(self, inner_type: Type):
    super().__init__()
    self.inner_type = inner_type

  @override
  def is_compatible(self, other: Type) -> bool:
    if isinstance(other, ErrorType):
      return True
    if isinstance(other, WeakRefType):
      return self.inner_type.is_compatible(other.inner_type)
    if isinstance(other, OptionalType):
      return self.is_compatible(other.base_type)
    return super().is_compatible(other)

  @override
  def __eq__(self, other: object) -> bool:
    if not isinstance(other, WeakRefType):
      return False
    return self.inner_type == other.inner_type

  @override
  def __repr__(self) -> str:
    return f"WeakRef<{self.inner_type}>"


VOID_TYPE = VoidType()
NONE_TYPE = NoneType()


def is_void_type(t: Any) -> bool:
  """Returns True if *t* represents the non-value ``void`` type."""
  return isinstance(t, VoidType) or (
    isinstance(t, PrimitiveType) and t.name == "void"
  )


def is_void_or_none_return(t: Any) -> bool:
  """Returns True if *t* represents an empty/void function return type."""
  return isinstance(t, (VoidType, NoneType)) or (
    isinstance(t, PrimitiveType) and t.name in ("none", "void")
  )


def is_invariant_compatible(src: Type, dst: Type) -> bool:  # noqa: C901
  """Returns True if *src* is mutably (invariantly) compatible with *dst*.

  Used for ``var`` parameters, mutable local ``var`` borrows, and ``var``
  parameter slots in ``FunctionType`` to prevent covariant aliasing
  (``[Dog] -> var [Animal]``, ``[int] -> var [int?]``, ``int -> var int?``,
  ``Rect -> var Shape``) and fixed-to-dynamic array widening
  (``[T; N] -> var [T]``).
  """
  if isinstance(src, (ErrorType, InferredType)) or isinstance(
    dst, (ErrorType, InferredType)
  ):
    return True
  if is_void_type(src) or is_void_type(dst):
    return is_void_type(src) and is_void_type(dst)
  if isinstance(src, OptionalType) or isinstance(dst, OptionalType):
    if not (isinstance(src, OptionalType) and isinstance(dst, OptionalType)):
      return False
    return is_invariant_compatible(src.base_type, dst.base_type)
  if isinstance(src, ArrayType) or isinstance(dst, ArrayType):
    if not (isinstance(src, ArrayType) and isinstance(dst, ArrayType)):
      return False
    # Empty array literals (`[]`) carry a placeholder NoneType element and can
    # bind to any dynamic or zero-length fixed array, but never vice versa.
    if isinstance(src.element_type, NoneType):
      return not is_void_type(dst.element_type) and (
        not dst.is_fixed_size or dst.size == 0
      )
    if isinstance(dst.element_type, NoneType):
      return False
    if src.is_fixed_size != dst.is_fixed_size:
      return False
    if src.is_fixed_size and src.size != dst.size:
      return False
    return is_invariant_compatible(src.element_type, dst.element_type)
  if isinstance(src, MapType) or isinstance(dst, MapType):
    if not (isinstance(src, MapType) and isinstance(dst, MapType)):
      return False
    if isinstance(src.key_type, NoneType) and isinstance(
      src.value_type, NoneType
    ):
      return not is_void_type(dst.key_type) and not is_void_type(dst.value_type)
    if isinstance(dst.key_type, NoneType) or isinstance(
      dst.value_type, NoneType
    ):
      return False
    return is_invariant_compatible(
      src.key_type, dst.key_type
    ) and is_invariant_compatible(src.value_type, dst.value_type)
  if isinstance(src, (RefType, SharedRefType, WeakRefType)) or isinstance(
    dst, (RefType, SharedRefType, WeakRefType)
  ):
    if type(src) is not type(dst):
      return False
    assert isinstance(src, (RefType, SharedRefType, WeakRefType))
    assert isinstance(dst, (RefType, SharedRefType, WeakRefType))
    return is_invariant_compatible(src.inner_type, dst.inner_type)
  if isinstance(src, CoroutineType) or isinstance(dst, CoroutineType):
    if not (isinstance(src, CoroutineType) and isinstance(dst, CoroutineType)):
      return False
    src_void = isinstance(src.yield_type, NoneType)
    dst_void = isinstance(dst.yield_type, NoneType)
    if src_void != dst_void:
      return False
    if src_void:
      return True
    return is_invariant_compatible(src.yield_type, dst.yield_type)
  return src.is_compatible(dst) and dst.is_compatible(src)


def describe_invariance_mismatch(src: Type, dst: Type) -> str | None:
  """Returns a concise reason when *src* violates invariance for *dst*.

  Returns ``None`` if *src* and *dst* are invariantly compatible.
  """
  if is_invariant_compatible(src, dst):
    return None
  if isinstance(src, ArrayType) and isinstance(dst, ArrayType):
    if src.is_fixed_size != dst.is_fixed_size:
      return (
        "cannot mutably bind fixed-size array to dynamic 'var' array or "
        "vice versa"
      )
    return "mutable 'var' arrays must have the exact same element type"
  if isinstance(src, MapType) and isinstance(dst, MapType):
    return "mutable 'var' maps must have the exact same key and value types"
  if isinstance(dst, OptionalType) and not isinstance(src, OptionalType):
    return "mutable 'var' optional bindings must match the exact optional type"
  if isinstance(dst, TraitType) and isinstance(src, StructType):
    return (
      "mutable 'var' trait bindings require an exact trait type (cannot bind "
      f"concrete struct '{src}' to 'var {dst}')"
    )
  if isinstance(src, PrimitiveType) and isinstance(dst, PrimitiveType):
    return "mutable 'var' primitive bindings must match the exact type"
  return "mutable 'var' bindings must match the exact type"


def type_contains_coroutine(
  type_obj: Type | None, _seen: set[int] | None = None
) -> bool:
  """Returns True if *type_obj* is or transitively contains a `CoroutineType`.
  """
  if type_obj is None:
    return False
  if isinstance(type_obj, CoroutineType):
    return True
  if isinstance(type_obj, OptionalType):
    return type_contains_coroutine(type_obj.base_type, _seen)
  if isinstance(type_obj, ArrayType):
    return type_contains_coroutine(type_obj.element_type, _seen)
  if isinstance(type_obj, MapType):
    return type_contains_coroutine(
      type_obj.key_type, _seen
    ) or type_contains_coroutine(type_obj.value_type, _seen)
  if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
    return type_contains_coroutine(type_obj.inner_type, _seen)
  if isinstance(type_obj, StructType):
    seen = set() if _seen is None else _seen
    if id(type_obj) in seen:
      return False
    seen.add(id(type_obj))
    try:
      if any(
        type_contains_coroutine(f.field_type, seen)
        for f in type_obj.fields.values()
      ):
        return True
      return any(
        type_contains_coroutine(p, seen) for p in type_obj.parent_types
      )
    finally:
      seen.remove(id(type_obj))
  return False


# Re-exported after core types are defined to preserve the public `types` API
# without circular import issues.
from sapphire.semantics.builtin_methods import (  # noqa: E402
  ARRAY_METHODS as ARRAY_METHODS,
)
from sapphire.semantics.builtin_methods import (  # noqa: E402
  COROUTINE_METHODS as COROUTINE_METHODS,
)
from sapphire.semantics.builtin_methods import (  # noqa: E402
  MAP_METHODS as MAP_METHODS,
)
from sapphire.semantics.builtin_methods import (  # noqa: E402
  STRING_METHODS as STRING_METHODS,
)
from sapphire.semantics.composite_types import (  # noqa: E402
  EnumType as EnumType,
)
from sapphire.semantics.composite_types import (  # noqa: E402
  StructField as StructField,
)
from sapphire.semantics.composite_types import (  # noqa: E402
  StructMethod as StructMethod,
)
from sapphire.semantics.composite_types import (  # noqa: E402
  StructType as StructType,
)
from sapphire.semantics.composite_types import (  # noqa: E402
  TraitType as TraitType,
)
