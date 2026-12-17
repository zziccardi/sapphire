"""Built-in method signature and mutability tables for Sapphire types.

Centralizes the built-in method registries for `String`, `Array`, `Map`, and
`Coroutine` so `sapphire/semantics/types.py` stays focused on type definitions
and compatibility rules. Re-exported from `sapphire.semantics.types`.
"""

from __future__ import annotations

from sapphire.semantics.types import (
  ArrayType,
  FunctionType,
  OptionalType,
  PrimitiveType,
  StringType,
)

COROUTINE_METHODS: set[str] = {
  "step",
  "is_done",
  "reset",
}


STRING_METHODS: dict[str, FunctionType] = {
  "size": FunctionType(
    [StringType()],
    PrimitiveType("int"),
    param_names=["self"],
    has_self=True,
  ),
  "empty": FunctionType(
    [StringType()],
    PrimitiveType("bool"),
    param_names=["self"],
    has_self=True,
  ),
  "lower": FunctionType(
    [StringType()],
    StringType(),
    param_names=["self"],
    has_self=True,
  ),
  "upper": FunctionType(
    [StringType()],
    StringType(),
    param_names=["self"],
    has_self=True,
  ),
  "strip": FunctionType(
    [StringType(), OptionalType(StringType())],
    StringType(),
    param_names=["self", "chars"],
    has_self=True,
    num_defaults=1,
  ),
  "split": FunctionType(
    [StringType(), OptionalType(StringType())],
    ArrayType(StringType()),
    param_names=["self", "sep"],
    has_self=True,
    num_defaults=1,
  ),
  "contains": FunctionType(
    [StringType(), StringType()],
    PrimitiveType("bool"),
    param_names=["self", "sub"],
    has_self=True,
  ),
  "starts_with": FunctionType(
    [StringType(), StringType()],
    PrimitiveType("bool"),
    param_names=["self", "prefix"],
    has_self=True,
  ),
  "ends_with": FunctionType(
    [StringType(), StringType()],
    PrimitiveType("bool"),
    param_names=["self", "suffix"],
    has_self=True,
  ),
  "find": FunctionType(
    [
      StringType(),
      StringType(),
      PrimitiveType("int"),
      PrimitiveType("bool"),
    ],
    OptionalType(PrimitiveType("int")),
    param_names=["self", "sub", "start", "reverse"],
    has_self=True,
    num_defaults=2,
  ),
  "to_int": FunctionType(
    [StringType(), PrimitiveType("int")],
    OptionalType(PrimitiveType("int")),
    param_names=["self", "radix"],
    has_self=True,
    num_defaults=1,
  ),
  "to_float": FunctionType(
    [StringType()],
    OptionalType(PrimitiveType("float")),
    param_names=["self"],
    has_self=True,
  ),
  "to_bool": FunctionType(
    [StringType()],
    OptionalType(PrimitiveType("bool")),
    param_names=["self"],
    has_self=True,
  ),
  "slice": FunctionType(
    [StringType(), PrimitiveType("int"), OptionalType(PrimitiveType("int"))],
    StringType(),
    param_names=["self", "start", "end"],
    has_self=True,
    num_defaults=1,
  ),
}


ARRAY_METHODS: dict[str, bool] = {
  "size": True,
  "empty": True,
  "contains": True,
  "get": True,
  "first": True,
  "last": True,
  "map": True,
  "filter": True,
  "reduce": True,
  "reverse": True,
  "slice": True,
  "sort": True,
  "join": True,
  "push": True,
  "pop": True,
  "insert": True,
  "remove": True,
  "clear": True,
  "swap": True,
}


MAP_METHODS: dict[str, bool] = {
  "size": True,
  "empty": True,
  "contains": True,
  "get": True,
  "keys": True,
  "values": True,
  "insert": True,
  "get_or_insert": True,
  "remove": True,
  "clear": True,
}
