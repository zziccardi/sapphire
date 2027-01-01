"""Semantic analyzer and type checker implementation for Sapphire.

This module walks the Sapphire AST, constructs symbol tables, performs type
checking and type inference, and validates all semantic constraints of the
Sapphire language.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sapphire.common.diagnostics import (
  Diagnostic,
  DiagnosticData,
  RelatedSpan,
  format_diagnostic,
)
from sapphire.common.errors import SemanticError
from sapphire.parser.ast import (
  ASTNode,
  IdentifierNode,
  IndexExprNode,
  MemberAccessNode,
  MoveNode,
  ParameterNode,
  ProgramNode,
  TypeNode,
)
from sapphire.parser.ast_walker import iter_child_nodes
from sapphire.semantics.call_visitor import CallVisitorMixin
from sapphire.semantics.decl_visitor import DeclVisitorMixin
from sapphire.semantics.declaration_pass import DeclarationPass
from sapphire.semantics.expr_visitor import ExprVisitorMixin
from sapphire.semantics.generics_checker import GenericsChecker
from sapphire.semantics.import_loader import _CheckedImportResult
from sapphire.semantics.ownership_checker import OwnershipCheckerMixin
from sapphire.semantics.semantic_context import CheckerFrame, SemanticContext
from sapphire.semantics.stmt_visitor import StmtVisitorMixin
from sapphire.semantics.struct_layout_pass import StructLayoutPass
from sapphire.semantics.symbol_table import (
  ArrayType,
  FrozenLvalue,
  FunctionSymbol,
  FunctionType,
  InferredType,
  MapType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StructType,
  SymbolTable,
  TraitType,
  Type,
  VariableSymbol,
)
from sapphire.semantics.type_resolver import TypeResolverMixin

_UNSET_SCOPE: Any = object()


class TypeChecker(
  DeclVisitorMixin,  # pyright: ignore[reportGeneralTypeIssues]
  StmtVisitorMixin,  # pyright: ignore[reportGeneralTypeIssues]
  CallVisitorMixin,  # pyright: ignore[reportGeneralTypeIssues]
  ExprVisitorMixin,  # pyright: ignore[reportGeneralTypeIssues]
  TypeResolverMixin,  # pyright: ignore[reportGeneralTypeIssues]
  OwnershipCheckerMixin,  # pyright: ignore[reportGeneralTypeIssues]
):
  """Walks the AST to perform type-checking and semantic validation."""

  def __init__(
    self,
    source_file_path: str | None = None,
    source_content: Any | None = None,
    source_overrides: dict[str, str] | None = None,
  ):
    self.symbol_table = SymbolTable()
    self.context = SemanticContext(symbol_table=self.symbol_table)
    self.node_types: dict[ASTNode, Type] = self.context.node_types
    self.errors: list[str] = []
    self.warnings: list[str] = []
    self.diagnostics: list[Diagnostic] = self.context.diagnostics
    self.source_file_path: str | None = source_file_path
    self.source_content: Any | None = source_content
    self.source_overrides: dict[str, str] | None = source_overrides
    self.current_function: FunctionType | None = None
    self.current_struct: StructType | None = None
    self._current_impl_trait: TraitType | None = None
    self.is_in_init: bool = False
    self.is_in_del: bool = False
    self.is_in_clone_init: bool = False
    self.is_in_lambda: bool = False
    self.initialized_fields: set[str] = set()
    self._allow_uninit_self_receiver: bool = False
    self.expected_type: Type | None = None
    self.current_function_scope: Any = None
    self._match_stack: list[list[Type]] = []
    self.loop_depth: int = 0
    self.moved_symbols: set[VariableSymbol] = set()
    self.uninitialized_symbols: set[VariableSymbol] = set()
    self._mono_depth: int = 0
    self._instantiation_stack: list[RelatedSpan] = []
    self._mono_instantiation_notes: dict[int, RelatedSpan] = {}
    self._branch_depth: int = 0
    self._init_assigned_arena_fields: set[str] = set()
    self._init_used_arena_fields: set[str] = set()
    self._temporary_frozen_lvalues: list[FrozenLvalue] = []
    self._rhs_last_use_assign_node: ASTNode | None = None
    self._loop_context_stack: list[tuple[set[VariableSymbol], Any]] = []
    self._loop_break_moved_stack: list[set[VariableSymbol]] = []
    self._loop_arena_context_stack: list[
      tuple[dict[VariableSymbol, Any], Any, list[ASTNode | None]]
    ] = []
    self._loop_break_arena_snaps_stack: list[
      list[dict[VariableSymbol, Any]]
    ] = []
    self._checked_import_results: dict[str, _CheckedImportResult] = {}
    self._active_import_stack: set[str] = set()
    self._reported_import_errors: set[str] = set()
    self._resolved_dep_stats: dict[str, tuple[int, int]] = {}
    self._current_node: ASTNode | None = None
    self._hit_import_cycle: bool = False
    self._depends_on_generic_module: bool = False
    self._in_monomorphization: bool = False
    self._layouts_resolved: bool = False
    self._reported_lsp_import_sites: set[tuple[str, int, int]] = set()
    self._reported_recursive_struct_cycles: set[frozenset[str]] = set()
    self.program: ProgramNode | None = None
    self.func_direct_globals: dict[str, set[str]] = {}
    self.func_direct_global_writes: dict[str, set[str]] = {}
    self.func_direct_calls: dict[str, set[str]] = {}
    self.func_has_dynamic: set[str] = set()
    self.func_transitive_globals: dict[str, set[str]] = {}
    self.func_transitive_global_writes: dict[str, set[str]] = {}
    self.func_global_access_nodes: dict[tuple[str, str], ASTNode] = {}
    self.func_global_write_nodes: dict[tuple[str, str], ASTNode] = {}
    self._mutating_method_names: set[str] = set()
    self.func_transitive_dynamic: set[str] = set()
    self.module_var_globals: set[str] = set()
    self.exported_symbols: set[str] = set()
    self.exported_var_globals: set[str] = set()
    self._module_var_struct_types: dict[str, str] = {}
    self._trait_instantiations: dict[tuple[Any, ...], TraitType] = {}
    self._method_self_field_accesses: dict[Any, Any] = {}
    self._pending_guard_unwrap_freezes: list[Any] | None = None
    self._active_unwrap_freezes: list[Any] = []
    self._current_nll_stmt: ASTNode | None = None
    self._imported_module_sessions: dict[str, tuple[Any, str, Any]] = {}
    self.lsp_errors: list[dict[str, Any]] | None = None

  @contextmanager
  def scoped_checker_frame(
    self,
    *,
    root_scope: Any = _UNSET_SCOPE,
    preserve_struct: bool = False,
    preserve_moved: bool = False,
    preserve_frozen: bool = False,
    preserve_is_in_del: bool = False,
    is_in_lambda: bool = False,
  ) -> Iterator[None]:
    """Atomically isolates and restores transient function/method/lambda state.

    Every transient attribute snapshotted by `CheckerFrame` is reset for the
    duration of the nested body (unless explicitly preserved by a flag) and
    unconditionally restored in `finally`, preventing loop stacks, NLL unwrap
    freezes, or constructor flags from leaking across nested bodies or
    on-demand generic monomorphization.
    """
    saved = CheckerFrame.capture(self)
    restore_scope = root_scope is not _UNSET_SCOPE
    if restore_scope:
      self.symbol_table.current_scope = root_scope
    self.current_function = None
    if not preserve_struct:
      self.current_struct = None
    self.is_in_init = False
    if not preserve_is_in_del:
      self.is_in_del = False
    self.is_in_clone_init = False
    self.is_in_lambda = is_in_lambda
    self.initialized_fields = set()
    self._allow_uninit_self_receiver = False
    self.expected_type = None
    self.current_function_scope = (
      None if restore_scope else self.symbol_table.current_scope
    )
    self._match_stack = []
    self.loop_depth = 0
    if not preserve_moved:
      self._restore_moved_symbols(set())
      self.uninitialized_symbols = set()
    self._branch_depth = 0
    self._init_assigned_arena_fields = set()
    self._init_used_arena_fields = set()
    if not preserve_frozen:
      self._temporary_frozen_lvalues = []
    self._rhs_last_use_assign_node = None
    self._loop_context_stack = []
    self._loop_break_moved_stack = []
    self._loop_arena_context_stack = []
    self._loop_break_arena_snaps_stack = []
    self._pending_guard_unwrap_freezes = None
    self._active_unwrap_freezes = []
    self._current_nll_stmt = None
    try:
      yield
    finally:
      saved.restore(
        self,
        restore_scope=restore_scope,
        restore_moved=not preserve_moved,
      )

  @property
  def temporary_frozen_lvalues(self) -> list[FrozenLvalue]:
    """Public accessor for temporary frozen lvalues used by helper passes."""
    return self._temporary_frozen_lvalues

  def find_immutable_field_in_chain(self, expr: ASTNode) -> Any:
    """Public wrapper for `_find_immutable_field_in_chain`."""
    return self._find_immutable_field_in_chain(expr)

  def check_value_ownership_transfer(
    self,
    expr_node: ASTNode,
    expr_type: Type,
    node: ASTNode | None = None,
  ) -> None:
    """Public wrapper for `_check_value_ownership_transfer`."""
    self._check_value_ownership_transfer(expr_node, expr_type, node=node)

  def resolve_type_node(self, type_node: Any) -> Type:
    """Public wrapper for `_resolve_type_node`."""
    return self._resolve_type_node(type_node)

  def resolve_return_types(self, decl: Any) -> Type:
    """Public wrapper for `_resolve_return_types`."""
    return self._resolve_return_types(decl)

  def get_lvalue_path(self, node: ASTNode) -> tuple[str, list[str]] | None:
    """Public wrapper for `_get_lvalue_path`."""
    return self._get_lvalue_path(node)

  def is_reference_type(self, type_obj: Type) -> bool:
    """Public wrapper for `_is_reference_type`."""
    return self._is_reference_type(type_obj)

  def _widen_dynamic_array_sizes_for_lvalue(self, expr: ASTNode | None) -> None:
    """Recursively clears inferred dynamic array sizes on an lvalue's root."""
    from sapphire.semantics.types import strip_dynamic_array_sizes

    cur = expr
    while isinstance(cur, (MemberAccessNode, IndexExprNode)):
      cur = cur.receiver if isinstance(cur, MemberAccessNode) else cur.array
    if not isinstance(cur, IdentifierNode):
      return
    sym = self.symbol_table.lookup(cur.name)
    seen: set[int] = set()
    while isinstance(sym, VariableSymbol) and id(sym) not in seen:
      seen.add(id(sym))
      sym.symbol_type = strip_dynamic_array_sizes(sym.symbol_type)
      sym = sym.borrow_source_symbol

  def _widen_types(self, t1: Type, t2: Type) -> Type | None:  # noqa: C901
    """Returns the common widened type for *t1* and *t2*, or None if
    incompatible.
    """
    if isinstance(t1, InferredType):
      return t2
    if isinstance(t2, InferredType):
      return t1
    if t1 == t2:
      return t1
    is_t1_none = isinstance(t1, NoneType) or (
      isinstance(t1, PrimitiveType) and t1.name == "none"
    )
    is_t2_none = isinstance(t2, NoneType) or (
      isinstance(t2, PrimitiveType) and t2.name == "none"
    )
    if is_t1_none and is_t2_none:
      return NoneType()
    if is_t1_none:
      return t2 if isinstance(t2, OptionalType) else OptionalType(t2)
    if is_t2_none:
      return t1 if isinstance(t1, OptionalType) else OptionalType(t1)
    if isinstance(t1, OptionalType) and isinstance(t2, OptionalType):
      inner = self._widen_types(t1.base_type, t2.base_type)
      return OptionalType(inner) if inner is not None else None
    if isinstance(t1, OptionalType):
      inner = self._widen_types(t1.base_type, t2)
      return OptionalType(inner) if inner is not None else None
    if isinstance(t2, OptionalType):
      inner = self._widen_types(t1, t2.base_type)
      return OptionalType(inner) if inner is not None else None
    if (
      isinstance(t1, PrimitiveType)
      and isinstance(t2, PrimitiveType)
      and {t1.name, t2.name} == {"int", "float"}
    ):
      return PrimitiveType("float")
    if isinstance(t1, ArrayType) and isinstance(t2, ArrayType):
      if isinstance(t1.element_type, NoneType):
        return ArrayType(t2.element_type, is_fixed_size=False)
      if isinstance(t2.element_type, NoneType):
        return ArrayType(t1.element_type, is_fixed_size=False)
      elem = self._widen_types(t1.element_type, t2.element_type)
      if elem is not None:
        return ArrayType(elem, is_fixed_size=False)
    if isinstance(t1, MapType) and isinstance(t2, MapType):
      if isinstance(t1.key_type, NoneType) and isinstance(
        t1.value_type, NoneType
      ):
        return t2
      if isinstance(t2.key_type, NoneType) and isinstance(
        t2.value_type, NoneType
      ):
        return t1
      k = self._widen_types(t1.key_type, t2.key_type)
      v = self._widen_types(t1.value_type, t2.value_type)
      if k is not None and v is not None:
        return MapType(k, v)
    if t1.is_compatible(t2) and not t2.is_compatible(t1):
      return t2
    if t2.is_compatible(t1):
      return t1
    if t1.is_compatible(t2):
      return t2
    return None

  def _find_immutable_field_in_chain(
    self,
    node: ASTNode,
    skip_outermost: bool = False,
  ) -> tuple[str, str] | None:
    """Walks an lvalue chain and returns `(field_name, owner_label)` for any
    immutable field, `static let` field, non-mutable imported module export, or
    read-only `__proto__`.
    """
    from sapphire.semantics.borrow_checker import BorrowChecker

    return BorrowChecker.find_immutable_target_in_chain(
      self, node, skip_outermost=skip_outermost
    )

  def canonicalize_lvalue_path(
    self, root: str, path: list[str]
  ) -> tuple[str, list[str]]:
    """Resolves a borrowed binding `(root, path)` to its underlying source."""
    sym = self.symbol_table.lookup(root)
    cur_root = root
    prefix_segments: list[list[str]] = []
    seen: set[int] = set()
    while (
      isinstance(sym, VariableSymbol)
      and sym.borrow_source_symbol is not None
      and id(sym) not in seen
    ):
      seen.add(id(sym))
      if sym.borrow_source_path:
        prefix_segments.append(list(sym.borrow_source_path))
      sym = sym.borrow_source_symbol
      cur_root = sym.name
    if not prefix_segments:
      return (cur_root, list(path))
    full_path: list[str] = []
    for seg in reversed(prefix_segments):
      full_path.extend(seg)
    full_path.extend(path)
    return (cur_root, full_path)

  def _is_accessed_via_freeze_holder(
    self, accessing_symbol: str | None, entry: FrozenLvalue
  ) -> bool:
    """Returns True if `accessing_symbol` is `entry`'s holder or a reborrow
    rooted at it.
    """
    if accessing_symbol is None:
      return False
    if entry.holder_symbol is None and entry.holder_name is None:
      return False
    sym = self.symbol_table.lookup(accessing_symbol)
    seen: set[int] = set()
    while isinstance(sym, VariableSymbol) and id(sym) not in seen:
      seen.add(id(sym))
      if entry.holder_symbol is not None:
        if sym is entry.holder_symbol:
          return True
      elif entry.holder_name is not None and sym.name == entry.holder_name:
        return True
      sym = sym.borrow_source_symbol
    return False

  def get_frozen_lvalue(
    self,
    root: str,
    path: list[str],
    require_write: bool = True,
    accessing_symbol: str | None = None,
    for_move: bool = False,
  ) -> FrozenLvalue | None:
    """Returns the FrozenLvalue entry overlapping `(root, path)`, if any."""
    from sapphire.semantics.borrow_checker import BorrowChecker

    is_move_check = for_move or isinstance(self._current_node, MoveNode)
    accessor = root if accessing_symbol is None else accessing_symbol
    canon_root, canon_path = self.canonicalize_lvalue_path(root, path)
    scope = self.symbol_table.current_scope
    all_frozen = list(self._temporary_frozen_lvalues)
    while scope is not None:
      all_frozen.extend(scope.frozen_lvalues)
      scope = scope.parent
    for entry in all_frozen:
      if entry.kind == "stack_borrow_move_only" and not is_move_check:
        continue
      if not require_write and not entry.is_mutable:
        continue
      if self._is_accessed_via_freeze_holder(accessor, entry):
        continue
      if (
        not entry.is_mutable
        and self._rhs_last_use_assign_node is not None
        and entry.last_use_node is self._rhs_last_use_assign_node
      ):
        continue
      if entry.root == canon_root and BorrowChecker.paths_overlap(
        entry.path, canon_path
      ):
        return entry
    return None

  def get_frozen_lvalue_reason(
    self,
    root: str,
    path: list[str],
    require_write: bool = True,
    accessing_symbol: str | None = None,
    for_move: bool = False,
  ) -> str | None:
    """Returns freeze reason if lvalue path overlaps with a frozen lvalue."""
    entry = self.get_frozen_lvalue(
      root,
      path,
      require_write=require_write,
      accessing_symbol=accessing_symbol,
      for_move=for_move,
    )
    return entry.reason if entry is not None else None

  def _get_uninitialized_init_fields(self) -> list[str]:
    """Returns required non-optional fields not yet initialized in `__init__`.
    """
    if not self.is_in_init or self.current_struct is None:
      return []
    return [
      f_name
      for f_name, f_obj in self.current_struct.fields.items()
      if f_name not in self.initialized_fields
      and not isinstance(f_obj.field_type, OptionalType)
      and not f_obj.has_explicit_default
    ]

  def _lookup_unwrapped_type(self, name: str) -> Type | None:
    """Resolves a variable's underlying type past Optional/Ref wrappers."""
    sym = self.symbol_table.lookup(name)
    if not isinstance(sym, VariableSymbol):
      return None
    sym_t = sym.symbol_type
    while isinstance(sym_t, (OptionalType, RefType, SharedRefType)):
      sym_t = (
        sym_t.base_type if isinstance(sym_t, OptionalType) else sym_t.inner_type
      )
    return sym_t

  def _format_frozen_borrow_expr(self, frozen: FrozenLvalue) -> str:
    """Formats the borrowed expression path (e.g. `o.inner`) when clean."""
    if not frozen.path:
      return frozen.root
    if any(seg.startswith("[") for seg in frozen.path):
      return frozen.root
    return f"{frozen.root}.{'.'.join(frozen.path)}"

  def format_frozen_lvalue_hint(self, frozen: FrozenLvalue) -> str:
    """Returns a context-specific fix-it hint for a frozen-lvalue error."""
    if frozen.kind == "local_borrow":
      holder = f"'{frozen.holder_name}'" if frozen.holder_name else "a binding"
      at_bind = (
        f" (line {frozen.bind_line})" if frozen.bind_line is not None else ""
      )
      borrow_expr = self._format_frozen_borrow_expr(frozen)
      if frozen.last_use_line is not None:
        return (
          f"Variable {holder}{at_bind} holds a scoped borrow of "
          f"'{borrow_expr}' until its last use at line "
          f"{frozen.last_use_line}. Mutate '{frozen.root}' after line "
          f"{frozen.last_use_line}, or bind 'copy {borrow_expr}' for an "
          "independent duplicate."
        )
      return (
        f"Variable {holder}{at_bind} holds a scoped borrow of "
        f"'{borrow_expr}'. Mutate '{frozen.root}' after {holder}'s last use, "
        f"or bind 'copy {borrow_expr}' for an independent duplicate."
      )
    if frozen.kind in ("for_in", "callback"):
      # Tailor iteration advice to the container kind so maps and fixed-size
      # arrays never receive invalid dynamic-array `.filter(..., in_place=true)`
      # suggestions.
      coll_t = self._lookup_unwrapped_type(frozen.root)
      if isinstance(coll_t, MapType):
        return (
          "Maps are frozen during iteration to prevent iterator invalidation. "
          "Collect keys to remove or entries to insert in a separate array or "
          "map, then apply those changes after the loop."
        )
      if isinstance(coll_t, ArrayType) and coll_t.is_fixed_size:
        return (
          "Fixed-size arrays are frozen during iteration to prevent aliasing "
          "hazards. Use 'for var elem in "
          f"{frozen.root}' or an index loop 'for i in range("
          f"{frozen.root}.size())' to update elements in place."
        )
      return (
        "Collections are frozen during iteration to prevent iterator "
        "invalidation. To remove elements matching a predicate, use "
        f"'{frozen.root}.filter(fn, in_place = true)'. To add or insert "
        "elements, stage them in a separate array and append them after the "
        "loop."
      )
    if frozen.kind == "coroutine_borrow":
      holder = (
        f"'{frozen.holder_name}'" if frozen.holder_name else "a coroutine"
      )
      return (
        f"Coroutine {holder} holds a live borrow of '{frozen.root}'. "
        f"Finish stepping {holder} before mutating or moving '{frozen.root}'."
      )
    holder_desc = (
      f"'{frozen.holder_name}'"
      if frozen.holder_name
      else "the unwrapped binding"
    )
    if frozen.last_use_line is not None:
      return (
        f"Capture any needed state from {holder_desc} before mutating "
        f"'{frozen.root}' (last use at line {frozen.last_use_line}), or "
        f"mutate '{frozen.root}' after the unwrap block ends."
      )
    return (
      f"Capture any needed state before the last use of {holder_desc}, "
      f"or mutate '{frozen.root}' after the unwrap block ends."
    )

  def format_use_after_move_hint(
    self, sym: VariableSymbol, *, is_move_expr: bool = False
  ) -> str | None:
    """Returns a type-aware hint explaining how to fix a use-after-move."""
    imp_line = sym.implicit_move_line
    exp_line = sym.move_line
    sym_t = sym.symbol_type
    if imp_line is not None:
      return (
        f"Value '{sym.name}' was implicitly moved at line {imp_line}. "
        f"Use it before the move, borrow it from its new owner, or use "
        f"'copy {sym.name}' at line {imp_line} if you need an independent "
        "duplicate."
      )
    if exp_line is None:
      return None
    if is_move_expr:
      return (
        f"Value '{sym.name}' was already moved at line {exp_line}. "
        f"Reassign '{sym.name}' before moving it again."
      )
    if isinstance(sym_t, SharedRefType) or (
      isinstance(sym_t, OptionalType)
      and isinstance(sym_t.base_type, SharedRefType)
    ):
      return (
        f"Value '{sym.name}' was moved at line {exp_line}. Use "
        f"'{sym.name}.share()' at line {exp_line} to keep sharing ownership."
      )
    ok_copy, _ = sym_t.is_explicitly_copyable_type(self.symbol_table)
    if ok_copy:
      return (
        f"Value '{sym.name}' was moved at line {exp_line}. Use it before the "
        f"move, or use 'copy {sym.name}' at line {exp_line} for an independent "
        "duplicate."
      )
    return (
      f"Value '{sym.name}' was moved at line {exp_line}. Use it before the "
      "move, or borrow it from its new owner instead."
    )

  def format_loop_move_hint(
    self, sym: VariableSymbol, *, before_continue: bool = False
  ) -> str:
    """Returns a type-aware hint for moving an outer variable inside a loop."""
    when = (
      "before 'continue'" if before_continue else "before the next iteration"
    )
    sym_t = sym.symbol_type
    if isinstance(sym_t, SharedRefType) or (
      isinstance(sym_t, OptionalType)
      and isinstance(sym_t.base_type, SharedRefType)
    ):
      return (
        f"Reassign '{sym.name}' {when}, or pass '{sym.name}.share()' to share "
        "ownership across iterations."
      )
    ok_copy, _ = sym_t.is_explicitly_copyable_type(self.symbol_table)
    if ok_copy:
      return (
        f"Reassign '{sym.name}' {when}, or use 'copy {sym.name}' if you need "
        "to reuse it across iterations."
      )
    return (
      f"Reassign '{sym.name}' {when}, borrow it instead of moving, or create "
      "it inside the loop body."
    )

  def make_related_span(
    self, message: str, node: ASTNode | None
  ) -> RelatedSpan | None:
    """Builds a RelatedSpan from an AST node if it carries line metadata."""
    if node is None or not getattr(node, "start_line", None):
      return None
    return RelatedSpan(
      message=message,
      file_path=self.source_file_path,
      line=node.start_line,
      column=node.start_column,
      length=node.length,
    )

  def build_frozen_lvalue_related(
    self, frozen: FrozenLvalue
  ) -> list[RelatedSpan]:
    """Builds secondary spans showing where a freeze started and ends."""
    spans: list[RelatedSpan] = []
    if frozen.kind == "local_borrow":
      holder = f"'{frozen.holder_name}'" if frozen.holder_name else "borrow"
      bind_span = self.make_related_span(
        f"scoped borrow {holder} created here", frozen.bind_node
      )
      if bind_span is not None:
        spans.append(bind_span)
      last_span = self.make_related_span(
        f"scoped borrow {holder} last used here", frozen.last_use_node
      )
      if last_span is not None:
        spans.append(last_span)
    elif frozen.kind in ("if_var", "guard_var", "if_let", "guard_let"):
      holder = f"'{frozen.holder_name}'" if frozen.holder_name else "unwrap"
      label = (
        "mutable unwrap" if frozen.kind in ("if_var", "guard_var") else "unwrap"
      )
      bind_span = self.make_related_span(
        f"{label} {holder} created here", frozen.bind_node
      )
      if bind_span is not None:
        spans.append(bind_span)
      last_span = self.make_related_span(
        f"{label} {holder} last used here", frozen.last_use_node
      )
      if last_span is not None:
        spans.append(last_span)
    elif frozen.kind == "coroutine_borrow":
      holder = f"'{frozen.holder_name}'" if frozen.holder_name else "coroutine"
      bind_span = self.make_related_span(
        f"coroutine {holder} borrowed '{frozen.root}' here", frozen.bind_node
      )
      if bind_span is not None:
        spans.append(bind_span)
      last_span = self.make_related_span(
        f"coroutine {holder} last used here", frozen.last_use_node
      )
      if last_span is not None:
        spans.append(last_span)
    elif frozen.kind == "for_in":
      loop_span = self.make_related_span(
        f"'{frozen.root}' frozen by for-in loop here", frozen.bind_node
      )
      if loop_span is not None:
        spans.append(loop_span)
    return spans

  @staticmethod
  def build_frozen_lvalue_data(frozen: FrozenLvalue) -> DiagnosticData | None:
    """Returns structured quick-fix data for a frozen-lvalue diagnostic."""
    if frozen.kind == "local_borrow":
      from sapphire.common.diagnostics import ScopedBorrowFix

      return ScopedBorrowFix(root_name=frozen.root)
    return None

  def has_shared_ref_base(self, node: ASTNode) -> bool:
    """Returns True if *node* or any base in its chain is a SharedRef."""
    curr = node
    while curr is not None:
      node_t = self.node_types.get(curr)
      if node_t is None and isinstance(curr, IdentifierNode):
        sym = self.symbol_table.lookup(curr.name)
        if isinstance(sym, VariableSymbol):
          node_t = sym.symbol_type
      if isinstance(node_t, SharedRefType):
        return True
      if isinstance(node_t, OptionalType) and isinstance(
        node_t.base_type, SharedRefType
      ):
        return True
      if isinstance(curr, MemberAccessNode):
        curr = curr.receiver
      elif isinstance(curr, IndexExprNode):
        curr = curr.array
      else:
        break
    return False

  def _get_target_symbol(self, target: ASTNode) -> VariableSymbol | None:
    if isinstance(target, IdentifierNode):
      sym = self.symbol_table.lookup(target.name)
      if isinstance(sym, VariableSymbol):
        return sym
    elif isinstance(target, MemberAccessNode):
      return self._get_target_symbol(target.receiver)
    return None

  def _ast_references_ident(self, ast_node: Any, name: str) -> bool:
    """Returns True if *ast_node* contains an IdentifierNode with *name*."""
    if ast_node is None:
      return False
    if isinstance(ast_node, IdentifierNode) and ast_node.name == name:
      return True
    if isinstance(ast_node, list):
      return any(self._ast_references_ident(item, name) for item in ast_node)
    if isinstance(ast_node, ASTNode):
      return any(
        self._ast_references_ident(child, name)
        for child in iter_child_nodes(ast_node)
      )
    return False

  def _ast_references_self(self, ast_node: Any) -> bool:
    """Returns True if *ast_node* contains an IdentifierNode('self')."""
    return self._ast_references_ident(ast_node, "self")

  def _infer_diagnostic_metadata(
    self, message: str
  ) -> tuple[str | None, str | None]:
    """Infers default error code and fix-it hint for known error patterns."""
    if (
      "cannot escape to" in message
      or "cannot escape into" in message
      or "Cannot return closure" in message
      or "Cannot return coroutine" in message
      or "capturing local stack borrow" in message
    ):
      return (
        "E_BORROW_ESCAPE",
        "Escaping closures and stored coroutines cannot borrow local 'var' "
        "bindings or non-primitive stack values (structs, arrays, maps). "
        "Capture immutable value types, wrap shared state in 'SharedRef<T>', "
        "or pass data via parameters or a 'struct' implementing a 'trait'.",
      )
    if "allocated in later-declared arena" in message:
      return (
        "E_ARENA_ESCAPE",
        "Declare the Arena before any RAII variable that references it so "
        "destructors run in LIFO order before the Arena is torn down.",
      )
    if "allocated in nested arena" in message:
      return (
        "E_ARENA_ESCAPE",
        "Declare the Arena in an enclosing scope that outlives the target "
        "variable, or store plain owned data instead of an arena-backed value.",
      )
    if "allocated in local arena" in message:
      return (
        "E_ARENA_ESCAPE",
        "Pass 'var arena: Arena' into this function as a parameter and "
        "allocate into it, or return a plain struct or heap 'Ref<T>' instead.",
      )
    return None, None

  def _make_diagnostic(
    self,
    severity: str,
    message: str,
    node: ASTNode | None = None,
    hint: str | None = None,
    code: str | None = None,
    related: list[RelatedSpan] | None = None,
    tags: list[str] | None = None,
    data: DiagnosticData | None = None,
  ) -> Diagnostic:
    """Constructs a structured Diagnostic for an error or warning."""
    diag_node = node if node is not None else self._current_node
    line = diag_node.start_line if diag_node else None
    column = diag_node.start_column if diag_node else None
    length = diag_node.length if diag_node else None
    if severity == "error" and (hint is None or code is None):
      inferred_code, inferred_hint = self._infer_diagnostic_metadata(message)
      if code is None:
        code = inferred_code
      if hint is None:
        hint = inferred_hint
    if code is None and severity == "error":
      from sapphire.common.error_codes import classify_error_code

      code = str(classify_error_code(message))
    elif code is not None:
      code = str(code)
    merged_related: list[RelatedSpan] = list(related) if related else []
    if severity == "error" and self._instantiation_stack:
      merged_related.extend(reversed(self._instantiation_stack))
    return Diagnostic(
      severity=severity,
      message=message,
      file_path=self.source_file_path,
      line=line,
      column=column,
      length=length,
      hint=hint,
      code=code,
      related=merged_related,
      tags=list(tags) if tags else [],
      data=data,
    )

  def _format_diagnostic_entry(
    self,
    error_type: str,
    message: str,
    node: ASTNode | None = None,
    hint: str | None = None,
    code: str | None = None,
    related: list[RelatedSpan] | None = None,
  ) -> str:
    """Formats a diagnostic string for an error or warning."""
    diag_node = node if node is not None else self._current_node
    line = diag_node.start_line if diag_node else None
    column = diag_node.start_column if diag_node else None
    length = diag_node.length if diag_node else None

    if line or self.source_file_path or self.source_content:
      return format_diagnostic(
        error_type=error_type,
        message=message,
        file_path=self.source_file_path,
        line=line,
        column=column,
        length=length,
        source_content=self.source_content,
        hint=hint,
        code=code,
        related=related,
      )
    prefix = f"[{code}] " if code else ""
    parts = [f"{prefix}{message}"]
    if related:
      parts.extend(f"  Note: {rel.message}" for rel in related)
    if hint:
      parts.append(f"  Hint: {hint}")
    return "\n".join(parts)

  def error(
    self,
    message: str,
    node: ASTNode | None = None,
    hint: str | None = None,
    code: str | None = None,
    related: list[RelatedSpan] | None = None,
    data: DiagnosticData | None = None,
  ) -> None:
    """Logs a semantic error."""
    diag = self._make_diagnostic(
      "error",
      message,
      node=node,
      hint=hint,
      code=code,
      related=related,
      data=data,
    )
    self.diagnostics.append(diag)
    self.errors.append(
      self._format_diagnostic_entry(
        "Semantic Error",
        message,
        node,
        hint=diag.hint,
        code=diag.code,
        related=diag.related,
      )
    )

  def warning(
    self,
    message: str,
    node: ASTNode | None = None,
    hint: str | None = None,
    code: str | None = None,
    related: list[RelatedSpan] | None = None,
    tags: list[str] | None = None,
  ) -> None:
    """Logs a non-fatal semantic warning."""
    diag = self._make_diagnostic(
      "warning",
      message,
      node=node,
      hint=hint,
      code=code,
      related=related,
      tags=tags,
    )
    self.diagnostics.append(diag)
    self.warnings.append(
      self._format_diagnostic_entry(
        "Warning",
        message,
        node,
        hint=diag.hint,
        code=diag.code,
        related=diag.related,
      )
    )

  def check(self, program: ProgramNode) -> None:
    """Executes semantic analysis on the program."""
    self.program = program
    program.semantic_context = self.context
    # Pass 0: Declare imported modules
    self._declare_imports(program)

    # Pass 1: Declare global symbols (Structs, Traits, Functions)
    self._declare_globals(program)

    # Pass 2: Register impl block method signatures
    self._register_impl_signatures(program)

    # Pass 3: Resolve struct layouts and module-level let constants in source
    # order
    self._resolve_struct_layouts(program)
    self._layouts_resolved = True

    # Pass 3.25: Enforce local @arena_safe contract on trait implementations
    self._validate_trait_arena_safety(program)

    # Pass 3.5: Pre-analyze module-level var globals and call graph accesses
    self._analyze_global_accesses(program)
    self._analyze_method_self_fields(program)

    # Pass 4: Type-check top-level statements, functions, and structs
    self.visit_ProgramNode(program)

    if self.errors:
      raise SemanticError("\n".join(self.errors))

    # Pass 5: Compute backend-independent lowering plans in SemanticContext
    from sapphire.semantics.lowering_planner import populate_lowering_plans

    populate_lowering_plans(program, self.context)

  def _substitute_ast(self, node: Any, param_map: dict[str, TypeNode]) -> Any:
    return GenericsChecker.substitute_ast(node, param_map)

  def _mangle_type_name(self, type_obj: Type) -> str:
    return GenericsChecker.mangle_type_name(type_obj)

  def _monomorphize_struct(
    self,
    generic_struct_type: StructType,
    type_arg_nodes: list[TypeNode],
    resolved_type_args: list[Type],
  ) -> StructType:
    """Monomorphizes a generic struct template for a specific set of concrete
    type
    arguments.
    """
    return GenericsChecker.monomorphize_struct(
      self, generic_struct_type, type_arg_nodes, resolved_type_args
    )

  def _monomorphize_function(
    self,
    func_sym: FunctionSymbol,
    type_arg_nodes: list[TypeNode],
    resolved_type_args: list[Type],
  ) -> str:
    """Monomorphizes a generic function template for a specific set of concrete
    type arguments.
    """
    return GenericsChecker.monomorphize_function(
      self, func_sym, type_arg_nodes, resolved_type_args
    )

  def _declare_imports(self, program: ProgramNode) -> None:
    """Pre-pass to register imported module symbols."""
    DeclarationPass.declare_imports(self, program)

  def _validate_parameter_defaults(
    self, parameters: list[ParameterNode]
  ) -> None:
    """Validates that parameters without default values do not follow parameters
    with default values.
    """
    DeclarationPass.validate_parameter_defaults(self, parameters)

  def _declare_globals(self, program: ProgramNode) -> None:
    """Pass 1: Collect struct, enum, and function declarations into global
    scope.
    """
    DeclarationPass.declare_globals(self, program)

  def _resolve_struct_layouts(self, program: ProgramNode) -> None:
    """Pre-pass to resolve static inheritance field copying and layout sizing.
    """
    StructLayoutPass.resolve_struct_layouts(self, program)

  def visit(self, node: ASTNode | None) -> Any:
    """Visit a node by dynamically calling its corresponding visit method."""
    method_name = f"visit_{node.__class__.__name__}"
    visitor = getattr(self, method_name, self.generic_visit)
    prev_node = self._current_node
    self._current_node = node
    try:
      res = visitor(node)
    finally:
      self._current_node = prev_node
    if res is not None and isinstance(res, Type):
      self.context.record_type(node, res)
    return res

  def generic_visit(self, node: ASTNode | None) -> Any:
    """Default fallback when no specific visitor method is defined."""
    raise NotImplementedError(
      f"No visit_{node.__class__.__name__} method defined."
    )
