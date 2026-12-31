"""Symbol table and scope representations for Sapphire's semantic analyzer.

This module defines Symbol subclasses, Scope, and SymbolTable, and
re-exports type definitions from sapphire.semantics.types for compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NamedTuple, override

from sapphire.semantics.types import (
  ARRAY_METHODS,
  COROUTINE_METHODS,
  MAP_METHODS,
  NONE_TYPE,
  STRING_METHODS,
  VOID_TYPE,
  ArenaType,
  ArrayType,
  CoroutineType,
  EnumType,
  ErrorType,
  FunctionType,
  GenericTypeParameter,
  InferredType,
  MapType,
  MultiReturnType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RangeType,
  RefType,
  SharedRefType,
  StringType,
  StructField,
  StructMethod,
  StructType,
  TraitType,
  Type,
  VoidType,
  WeakRefType,
  describe_invariance_mismatch,
  is_invariant_compatible,
  is_void_or_none_return,
  is_void_type,
)

__all__ = [
  "ARRAY_METHODS",
  "COROUTINE_METHODS",
  "MAP_METHODS",
  "NONE_TYPE",
  "STRING_METHODS",
  "VOID_TYPE",
  "ArenaType",
  "ArrayType",
  "CoroutineType",
  "EnumType",
  "ErrorType",
  "FrozenLvalue",
  "FunctionSymbol",
  "FunctionType",
  "GenericTypeParameter",
  "InferredType",
  "MapType",
  "MultiReturnType",
  "NoneType",
  "OptionalType",
  "PrimitiveType",
  "RangeType",
  "RefType",
  "Scope",
  "SharedRefType",
  "StringType",
  "StructField",
  "StructMethod",
  "StructType",
  "Symbol",
  "SymbolTable",
  "TraitType",
  "Type",
  "VariableSymbol",
  "VoidType",
  "WeakRefType",
  "describe_invariance_mismatch",
  "is_invariant_compatible",
  "is_void_or_none_return",
  "is_void_type",
]


@dataclass(eq=False, slots=True)
class FrozenLvalue:
  """Tracks a frozen lvalue path and provenance for diagnostics and hints."""

  root: str
  path: list[str]
  reason: str
  kind: str = "other"
  holder_name: str | None = None
  bind_line: int | None = None
  last_use_line: int | None = None
  bind_node: Any | None = None
  last_use_node: Any | None = None
  is_mutable: bool = False
  holder_symbol: Any | None = None


class ArenaDepEntry(NamedTuple):
  """Single arena lifetime dependency carried by an expression or symbol.

  Provides named `.name`, `.generation`, and `.symbol` fields to prevent
  index-order bugs while preserving typed 3-tuple unpacking (`name, gen, sym`).
  """

  name: str
  generation: int
  symbol: VariableSymbol | None = None


type ArenaDepLike = ArenaDepEntry | tuple[str, int, Any]


# ==========================================
# Symbol Representations
# ==========================================


class Symbol:
  """Base class for all symbols in the symbol table."""

  __slots__ = (
    "ast_decl",
    "comments",
    "decl_order",
    "name",
    "scope_defined",
    "symbol_type",
  )

  def __init__(self, name: str, symbol_type: Type):
    self.name = name
    self.symbol_type = symbol_type
    self.scope_defined: Scope | None = None
    self.decl_order: int = 0
    self.ast_decl: Any | None = None
    self.comments: list[str] = []


class VariableSymbol(Symbol):
  """Represents variables and parameters."""

  __slots__ = (
    "arena_dep_entries",
    "arena_generation",
    "arena_owner_symbol",
    "borrow_source_path",
    "borrow_source_symbol",
    "closure_captured_types",
    "closure_mutated_captures",
    "closure_mutated_paths",
    "closure_read_captures",
    "closure_read_paths",
    "const_index_token",
    "field_arena_deps",
    "from_declare_globals",
    "has_param_arena_ref",
    "implicit_move_line",
    "is_borrowed_local",
    "is_borrowed_unwrap",
    "is_closure_capture",
    "is_constant_expr",
    "is_consuming_param",
    "is_extern",
    "is_moved",
    "is_mutable",
    "is_parameter",
    "is_type_alias",
    "loop_depth",
    "move_line",
    "move_node",
    "own_arena_entries",
    "proto_ancestors",
    "stack_borrow_symbols",
  )

  def __init__(
    self,
    name: str,
    symbol_type: Type,
    is_mutable: bool,
    is_parameter: bool = False,
    is_consuming_param: bool = False,
    is_closure_capture: bool = False,
    ast_decl: Any | None = None,
  ):
    super().__init__(name, symbol_type)
    self.ast_decl = ast_decl
    self.is_mutable = is_mutable
    self.is_parameter = is_parameter
    self.is_consuming_param = is_consuming_param
    self.is_closure_capture = is_closure_capture
    self.arena_generation: int = 0
    self.arena_dep_entries: list[ArenaDepEntry] = []
    self.own_arena_entries: list[ArenaDepEntry] = []
    self.arena_owner_symbol: VariableSymbol | None = None
    self.field_arena_deps: dict[str, list[ArenaDepEntry]] | None = None
    self.has_param_arena_ref: bool = False
    self.is_moved: bool = False
    self.proto_ancestors: set[str] = set()
    self.stack_borrow_symbols: set[str] = set()
    self.closure_mutated_captures: set[str] = set()
    self.closure_read_captures: set[str] = set()
    self.closure_mutated_paths: set[tuple[str, tuple[str, ...]]] = set()
    self.closure_read_paths: set[tuple[str, tuple[str, ...]]] = set()
    self.closure_captured_types: dict[str, Type] | None = None
    self.const_index_token: str | None = None
    self.is_borrowed_local: bool = False
    self.is_borrowed_unwrap: bool = False
    self.is_constant_expr: bool = False
    self.is_type_alias: bool = False
    self.is_extern: bool = False
    self.from_declare_globals: bool = False
    self.implicit_move_line: int | None = None
    self.move_line: int | None = None
    self.move_node: Any | None = None
    self.loop_depth: int = 0
    self.borrow_source_symbol: VariableSymbol | None = None
    self.borrow_source_path: list[str] = []

  @property
  def arena_dep_records(self) -> list[tuple[str, int]]:
    """Unique `(arena_name, gen)` pairs derived from `arena_dep_entries`."""
    seen: set[tuple[str, int]] = set()
    out: list[tuple[str, int]] = []
    for entry in self.arena_dep_entries:
      pair = (entry[0], entry[1])
      if pair not in seen:
        seen.add(pair)
        out.append(pair)
    return out

  @arena_dep_records.setter
  def arena_dep_records(self, records: list[tuple[str, int]]) -> None:
    self.arena_dep_entries = [ArenaDepEntry(n, g, None) for n, g in records]

  @property
  def arena_dependency(self) -> str | None:
    """Primary arena name derived from `arena_dep_entries`, or None."""
    return self.arena_dep_entries[0][0] if self.arena_dep_entries else None

  @arena_dependency.setter
  def arena_dependency(self, arena_name: str | None) -> None:
    if not arena_name:
      self.arena_dep_entries = []
    elif (
      not self.arena_dep_entries or self.arena_dep_entries[0][0] != arena_name
    ):
      self.arena_dep_entries = [ArenaDepEntry(arena_name, 0, None)]


class FunctionSymbol(Symbol):
  """Represents functions and methods."""

  __slots__ = ("return_types", "type_params")

  def __init__(
    self,
    name: str,
    signature: FunctionType | None,
    type_params: list[str] | None = None,
    ast_decl: Any | None = None,
  ):
    super().__init__(name, signature)  # type: ignore[arg-type]
    self.type_params = type_params or []
    self.ast_decl = ast_decl
    self.return_types: list[Type] = []


class StructSymbol(Symbol):
  """Represents a struct definition symbol."""

  __slots__ = ()

  def __init__(
    self,
    name: str,
    struct_type: StructType,
    ast_decl: Any | None = None,
  ):
    super().__init__(name, struct_type)
    self.ast_decl = ast_decl if ast_decl is not None else struct_type.ast_decl


class TraitSymbol(Symbol):
  """Represents a trait definition symbol."""

  __slots__ = ()

  def __init__(
    self,
    name: str,
    trait_type: TraitType,
    ast_decl: Any | None = None,
  ):
    super().__init__(name, trait_type)
    self.ast_decl = ast_decl if ast_decl is not None else trait_type.ast_decl


class EnumSymbol(Symbol):
  """Represents an enum definition symbol."""

  __slots__ = ()

  def __init__(
    self,
    name: str,
    enum_type: EnumType,
    ast_decl: Any | None = None,
  ):
    super().__init__(name, enum_type)
    self.ast_decl = ast_decl if ast_decl is not None else enum_type.ast_decl


class ModuleType(Type):
  """Represents a module type for imported modules."""

  __slots__ = ("path",)

  def __init__(self, path: str):
    super().__init__()
    self.path = path

  @override
  def __repr__(self) -> str:
    return f"module({self.path})"


class ModuleSymbol(Symbol):
  """Represents an imported module symbol (e.g. 'graphics' or 'enums')."""

  __slots__ = ("exports", "file_path", "has_parse_error", "module_path")

  def __init__(
    self,
    name: str,
    module_path: str,
    exports: dict[str, Any] | None = None,
    file_path: str | None = None,
    has_parse_error: bool = False,
    ast_decl: Any | None = None,
  ):
    super().__init__(name, ModuleType(module_path))
    self.ast_decl = ast_decl
    self.module_path = module_path
    self.exports: dict[str, Any] = exports or {}
    self.file_path: str | None = file_path
    self.has_parse_error: bool = has_parse_error

  def lookup_export(self, symbol_name: str) -> Any | None:
    return self.exports.get(symbol_name)


# ==========================================
# Scope & Symbol Table
# ==========================================


class Scope:
  """Represents a single lexical scope in the program."""

  def __init__(self, parent: Scope | None = None):
    self.symbols: dict[str, Symbol] = {}
    self.types: dict[str, Type] = {}
    self.parent = parent
    self._next_decl_order: int = 1
    self.frozen_lvalues: list[FrozenLvalue] = []

  def define(self, name: str, symbol: Symbol) -> None:
    """Defines a symbol in the current scope."""
    existing = self.symbols.get(name)
    if existing is not None and existing.decl_order > 0:
      symbol.decl_order = existing.decl_order
    else:
      symbol.decl_order = self._next_decl_order
      self._next_decl_order += 1
    symbol.scope_defined = self
    self.symbols[name] = symbol

  def define_type(self, name: str, type_obj: Type) -> None:
    """Registers a type name in the current scope."""
    self.types[name] = type_obj

  def lookup(self, name: str) -> Symbol | None:
    """Looks up a symbol recursively up the scope chain."""
    if name in self.symbols:
      return self.symbols[name]
    if self.parent:
      return self.parent.lookup(name)
    return None

  def lookup_type(self, name: str) -> Type | None:
    """Looks up a type name recursively up the scope chain."""
    if "." in name:
      parts = name.split(".")
      mod_sym = self.lookup(parts[0])
      if isinstance(mod_sym, ModuleSymbol):
        exp = mod_sym.lookup_export(parts[1])
        if isinstance(exp, Type):
          return exp
        elif isinstance(exp, (StructSymbol, TraitSymbol, EnumSymbol)) or (
          isinstance(exp, VariableSymbol) and exp.is_type_alias
        ):
          return exp.symbol_type
    if name in self.types:
      return self.types[name]
    if name in self.symbols:
      sym = self.symbols[name]
      if isinstance(sym, (StructSymbol, TraitSymbol, EnumSymbol)):
        return sym.symbol_type
    if self.parent:
      return self.parent.lookup_type(name)
    return None

  def lookup_current(self, name: str) -> Symbol | None:
    """Looks up a symbol only in the current scope level."""
    return self.symbols.get(name)


class SymbolTable:
  """Manages scope stack; provides symbol/type declarations & resolution."""

  def __init__(self):
    self.current_scope = Scope()
    # Initialize global types
    self.current_scope.define_type("int", PrimitiveType("int"))
    self.current_scope.define_type("float", PrimitiveType("float"))
    self.current_scope.define_type("bool", PrimitiveType("bool"))
    self.current_scope.define_type("String", StringType())
    self.current_scope.define_type("none", NONE_TYPE)
    self.current_scope.define_type("void", VOID_TYPE)
    self.current_scope.define_type("Coroutine", CoroutineType(NoneType()))
    self.current_scope.define_type("Ref", RefType(NoneType()))
    self.current_scope.define_type("SharedRef", SharedRefType(NoneType()))
    self.current_scope.define_type("WeakRef", WeakRefType(NoneType()))
    self.current_scope.define(
      "Ref",
      FunctionSymbol("Ref", FunctionType([NoneType()], RefType(NoneType()))),
    )
    self.current_scope.define(
      "SharedRef",
      FunctionSymbol(
        "SharedRef",
        FunctionType([NoneType()], SharedRefType(NoneType())),
      ),
    )
    arena_t = ArenaType()
    self.current_scope.define_type("Arena", arena_t)
    self.current_scope.define(
      "Arena", FunctionSymbol("Arena", FunctionType([], arena_t))
    )
    self.current_scope.define(
      "print", FunctionSymbol("print", FunctionType([StringType()], VOID_TYPE))
    )
    self.current_scope.define(
      "assert",
      FunctionSymbol(
        "assert",
        FunctionType(
          param_types=[PrimitiveType("bool"), StringType()],
          return_type=VOID_TYPE,
          param_names=["cond", "msg"],
          num_defaults=1,
        ),
      ),
    )
    range_t = RangeType()
    self.current_scope.define_type("Range", range_t)
    self.current_scope.define(
      "range",
      FunctionSymbol(
        "range",
        FunctionType(
          param_types=[
            PrimitiveType("int"),
            PrimitiveType("int"),
            PrimitiveType("int"),
          ],
          return_type=range_t,
          param_names=["start", "stop", "step"],
          num_defaults=2,
        ),
      ),
    )
    # Register TestCase trait for std.testing framework
    from sapphire.semantics.testing_assertions import (
      TESTING_ASSERTION_SPECS,
      make_testing_assertion_type,
    )

    testcase_trait = TraitType("TestCase")
    # Register canonical assertion and expectation method signatures
    for name in TESTING_ASSERTION_SPECS:
      testcase_trait.methods[name] = make_testing_assertion_type(name)
    self.testcase_trait = testcase_trait

  def enter_scope(self) -> None:
    """Enters a new nested scope."""
    self.current_scope = Scope(parent=self.current_scope)

  def exit_scope(self) -> None:
    """Exits the current scope and returns to its parent scope."""
    if not self.current_scope.parent:
      raise RuntimeError("Cannot exit the root global scope.")
    self.current_scope = self.current_scope.parent

  def define(self, name: str, symbol: Symbol) -> None:
    """Defines a symbol in the current active scope."""
    self.current_scope.define(name, symbol)

  def define_type(self, name: str, type_obj: Type) -> None:
    """Registers a type in the current active scope."""
    self.current_scope.define_type(name, type_obj)

  def lookup(self, name: str) -> Symbol | None:
    """Resolves an identifier to a Symbol across all active scopes."""
    return self.current_scope.lookup(name)

  def lookup_type(self, name: str) -> Type | None:
    """Resolves a type name to a Type object across all active scopes."""
    return self.current_scope.lookup_type(name)

  def lookup_current_scope(self, name: str) -> Symbol | None:
    """Looks up an identifier only in the current scope level."""
    return self.current_scope.lookup_current(name)
