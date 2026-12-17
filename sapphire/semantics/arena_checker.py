"""Arena lifetime and reference-aliasing validation helper for Sapphire.

Composes `ArenaTypesMixin`, `ArenaDepsMixin`, and `ArenaEscapeMixin` into
the public `ArenaChecker` facade and delegates borrow-checking entry points.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sapphire.parser.ast import ASTNode, CallNode
from sapphire.semantics.arena_escape import ArenaEscapeMixin
from sapphire.semantics.arena_types import (
  _SELF_OWNED_SENTINEL as _SELF_OWNED_SENTINEL,
)
from sapphire.semantics.arena_types import (
  LocalArenaDeps as LocalArenaDeps,
)
from sapphire.semantics.arena_types import (
  LocalArenaMap as LocalArenaMap,
)
from sapphire.semantics.arena_types import (
  _dedup_dep_entries as _dedup_dep_entries,
)
from sapphire.semantics.arena_types import (
  _dedup_deps as _dedup_deps,
)
from sapphire.semantics.symbol_table import (
  ArenaDepEntry as ArenaDepEntry,
)
from sapphire.semantics.symbol_table import (
  ArenaDepLike as ArenaDepLike,
)
from sapphire.semantics.symbol_table import (
  FunctionType,
  SymbolTable,
  Type,
  VariableSymbol,
)


class ArenaChecker(ArenaEscapeMixin):
  """Public facade for arena safety, escape, and aliasing checks."""

  @staticmethod
  def collect_stack_borrow_symbols(
    symbol_table: SymbolTable, node: Any, checker: Any = None
  ) -> set[str]:
    from sapphire.semantics.borrow_checker import BorrowChecker

    return BorrowChecker.collect_stack_borrow_symbols(
      symbol_table, node, checker
    )

  @staticmethod
  def validate_stack_borrow_escape(
    symbol_table: SymbolTable,
    target_sym: VariableSymbol,
    expr_node: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.validate_stack_borrow_escape(
      symbol_table, target_sym, expr_node, error_callback, checker
    )

  @staticmethod
  def validate_stack_borrow_return_escape(
    symbol_table: SymbolTable,
    func_scope: Any,
    expr_node: ASTNode,
    error_callback: Callable[[str, ASTNode], None],
    checker: Any = None,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.validate_stack_borrow_return_escape(
      symbol_table, func_scope, expr_node, error_callback, checker
    )

  @staticmethod
  def validate_heap_box_escape(
    symbol_table: SymbolTable,
    box_name: str,
    arg_expr: ASTNode,
    error_callback: Callable[[str], None],
    checker: Any = None,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.validate_heap_box_escape(
      symbol_table, box_name, arg_expr, error_callback, checker
    )

  @staticmethod
  def check_use_validity(
    symbol_table: SymbolTable,
    sym: VariableSymbol,
    error_callback: Callable[[str], None],
  ) -> bool:
    from sapphire.semantics.borrow_checker import BorrowChecker

    return BorrowChecker.check_use_validity(symbol_table, sym, error_callback)

  @staticmethod
  def validate_container_mutation(
    checker: Any,
    receiver_expr: ASTNode,
    value_exprs: list[ASTNode],
    error_node: ASTNode | None = None,
    mutated_field: str | None = None,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.validate_container_mutation(
      checker,
      receiver_expr,
      value_exprs,
      error_node,
      mutated_field=mutated_field,
    )

  @staticmethod
  def check_call_var_sink_escape(
    checker: Any,
    node: CallNode,
    signature: FunctionType,
    is_constructor: bool = False,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.check_call_var_sink_escape(
      checker, node, signature, is_constructor
    )

  @staticmethod
  def get_lvalue_path(
    symbol_table: SymbolTable, node: ASTNode
  ) -> tuple[str, list[str]] | None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    return BorrowChecker.get_lvalue_path(symbol_table, node)

  @staticmethod
  def is_reference_type(type_obj: Type) -> bool:
    from sapphire.semantics.borrow_checker import BorrowChecker

    return BorrowChecker.is_reference_type(type_obj)

  @staticmethod
  def check_aliasing(
    checker: Any,
    node: CallNode,
    signature: FunctionType,
    is_constructor: bool = False,
  ) -> None:
    from sapphire.semantics.borrow_checker import BorrowChecker

    BorrowChecker.check_aliasing(checker, node, signature, is_constructor)
