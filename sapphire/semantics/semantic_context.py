"""Semantic analysis context and typing annotations for Sapphire.

Provides a unified SemanticContext container for AST node types, symbol tables,
call resolutions, closure captures, and compiler diagnostics across semantic
analysis passes, code generators, and LSP tooling.
"""

from dataclasses import dataclass, field
from typing import Any, Protocol

from sapphire.common.diagnostics import Diagnostic
from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  CallNode,
  CloneNode,
  FuncDeclNode,
  GuardStmtNode,
  HeaderBindingNode,
  LambdaNode,
  MatchExprNode,
  MemberAccessNode,
  ReturnNode,
  StructDeclNode,
  StructFieldNode,
  StructInitializerNode,
  VarDeclNode,
)
from sapphire.semantics.symbol_table import SymbolTable, Type


@dataclass(slots=True)
class CallResolution:
  """Resolved semantic dispatch and evaluation-order metadata for a CallNode."""

  kind: str = ""
  method_name: str | None = None
  receiver_type: Type | None = None
  is_auto_deref: bool = False
  resolved_arguments: list[Any] | None = None
  omitted_arg_slots: set[int] = field(default_factory=set)
  requires_eval_order_temps: bool = False
  eval_order_slots: list[int] = field(default_factory=list)
  auto_borrow_arg_indices: set[int] = field(default_factory=set)
  var_param_slots: set[int] = field(default_factory=set)
  move_param_slots: set[int] = field(default_factory=set)
  is_struct_constructor: bool = False
  is_ref_constructor: bool = False
  is_shared_ref_constructor: bool = False


@dataclass(slots=True)
class MemberResolution:
  """Resolved dispatch metadata for a MemberAccessNode."""

  is_call: bool = False
  is_instance_method: bool = False
  is_static_method: bool = False
  is_auto_deref: bool = False
  is_array_method: bool = False
  array_method: str | None = None
  array_receiver_type: Type | None = None
  is_map_method: bool = False
  map_method: str | None = None
  map_receiver_type: Type | None = None
  is_coroutine_method: bool = False
  coroutine_method: str | None = None
  coroutine_receiver_type: Type | None = None
  is_string_from: bool = False
  is_string_method: bool = False
  is_enum_from: bool = False
  enum_type: Type | None = None
  is_shared_ref_share: bool = False
  is_shared_ref_downgrade: bool = False
  is_weak_ref_upgrade: bool = False
  is_optional_extract: bool = False
  is_qualified_ancestor_call: bool = False
  qualified_ancestor_type: Type | None = None
  qualified_ancestor_method: Any | None = None
  has_diagnosed_module_import: bool = False
  diagnosed_module_type: Type | None = None
  target_name: str | None = None


@dataclass(slots=True)
class StructInitializerPlan:
  """Resolved field ordering and evaluation plan for a StructInitializerNode."""

  resolved_field_names: list[str] = field(default_factory=list)
  resolved_field_exprs: list[ASTNode | None] = field(default_factory=list)
  omitted_field_slots: set[int] = field(default_factory=set)
  optional_explicit_default_slots: set[int] = field(default_factory=set)
  requires_eval_order_temps: bool = False
  eval_order_slots: list[int] = field(default_factory=list)


@dataclass(slots=True)
class ClosureCaptures:
  """Resolved variable captures for a LambdaNode.

  - ``read``: outer reference-type variables read (used by BorrowChecker and
    ArenaChecker for borrow/escape analysis).
  - ``mutated``: outer variables mutated by the lambda.
  - ``value_reads``: non-global outer value-type variables read (e.g., ``int``,
    ``float``, ``bool``, ``String``, ``enum``, or local closures), kept
    separate from ``read`` so Copy-type captures do not trigger reference
    borrow freezes while still accurately signaling lexical closure capture
    to codegen passes such as module-scope lambda hoisting.
  """

  read: set[str] = field(default_factory=set)
  mutated: set[str] = field(default_factory=set)
  read_paths: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)
  mutated_paths: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)
  value_reads: set[str] = field(default_factory=set)
  captured_types: dict[str, Type] = field(default_factory=dict)
  shared_ref_captures: set[str] = field(default_factory=set)
  explicit_moves: list[str] = field(default_factory=list)
  explicit_copies: list[str] = field(default_factory=list)

  @property
  def has_local_captures(self) -> bool:
    """Returns True if the lambda captures any non-global outer variable."""
    return bool(
      self.read
      or self.mutated
      or self.value_reads
      or self.shared_ref_captures
      or self.explicit_moves
      or self.explicit_copies
    )


@dataclass(slots=True)
class ReturnLoweringPlan:
  """Pre-codegen lowering metadata for a ReturnNode."""

  needs_pre_raii_temp: bool = False


@dataclass(slots=True)
class GuardLoweringPlan:
  """Pre-codegen lowering metadata for a GuardStmtNode."""

  can_fold_else: bool = False


class TypeCheckerProtocol(Protocol):
  """Public structural interface implemented by TypeChecker for helpers."""

  symbol_table: SymbolTable
  context: "SemanticContext"
  node_types: dict[ASTNode, Type]
  expected_type: Type | None
  source_file_path: str | None
  errors: list[str]
  warnings: list[str]
  temporary_frozen_lvalues: list[Any]

  def error(
    self, message: str, node: ASTNode | None = None, **kwargs: Any
  ) -> None: ...
  def visit(self, node: ASTNode) -> Any: ...
  def has_shared_ref_base(self, node: ASTNode) -> bool: ...
  def canonicalize_lvalue_path(
    self, root: str, path: list[str]
  ) -> tuple[str, list[str]]: ...
  def get_frozen_lvalue(
    self,
    root: str,
    path: list[str],
    require_write: bool = True,
    accessing_symbol: str | None = None,
  ) -> Any: ...
  def get_frozen_lvalue_reason(
    self,
    root: str,
    path: list[str],
    require_write: bool = True,
    accessing_symbol: str | None = None,
  ) -> str | None: ...
  def format_frozen_lvalue_hint(self, frozen: Any) -> str: ...
  def format_use_after_move_hint(
    self, sym: Any, *, is_move_expr: bool = False
  ) -> str | None: ...
  def format_loop_move_hint(
    self, sym: Any, *, before_continue: bool = False
  ) -> str: ...
  def build_frozen_lvalue_related(self, frozen: Any) -> list[Any]: ...
  def find_immutable_field_in_chain(self, expr: ASTNode) -> Any: ...
  def check_value_ownership_transfer(
    self, expr_node: ASTNode, expr_type: Type, node: ASTNode | None = None
  ) -> None: ...
  def resolve_type_node(self, type_node: Any) -> Type: ...
  def resolve_return_types(self, decl: Any) -> Type: ...
  def get_lvalue_path(self, node: ASTNode) -> tuple[str, list[str]] | None: ...
  def is_reference_type(self, type_obj: Type) -> bool: ...


class SemanticContext:
  """Container for type checking state, resolved side-tables, and symbols."""

  def __init__(self, symbol_table: SymbolTable | None = None) -> None:
    self.symbol_table: SymbolTable = symbol_table or SymbolTable()
    self.node_types: dict[ASTNode, Type] = {}
    self.call_resolutions: dict[CallNode, CallResolution] = {}
    self.member_resolutions: dict[MemberAccessNode, MemberResolution] = {}
    self.struct_init_plans: dict[
      StructInitializerNode, StructInitializerPlan
    ] = {}
    self.closure_captures: dict[LambdaNode, ClosureCaptures] = {}
    self.clone_self_arena_deps: dict[CloneNode, list[Any]] = {}
    self.yield_arena_deps: dict[ASTNode, list[Any]] = {}
    self.stack_borrow_symbols: dict[ASTNode, set[str]] = {}
    self.exhaustive_matches: set[MatchExprNode] = set()
    self.canonical_struct_fields: dict[
      StructDeclNode, list[StructFieldNode]
    ] = {}
    self.block_destructibles: dict[BlockNode, list[str]] = {}
    self.implicit_moves: set[ASTNode] = set()
    self.string_concats: set[ASTNode] = set()
    self.coroutine_yields: set[ASTNode] = set()
    self.borrowed_decls: set[VarDeclNode] = set()
    self.auto_borrow_args: set[ASTNode] = set()
    self.bound_names: dict[HeaderBindingNode, list[str]] = {}
    self.writeback_containers: dict[HeaderBindingNode, Any] = {}
    self.default_trait_members: dict[ASTNode, list[Any]] = {}
    self.prechecked_module_consts: set[ASTNode] = set()
    self.prechecked_symbols: dict[ASTNode, dict[str, Any]] = {}
    self.already_type_checked_funcs: set[FuncDeclNode] = set()
    self.return_lowering_plans: dict[ReturnNode, ReturnLoweringPlan] = {}
    self.guard_lowering_plans: dict[GuardStmtNode, GuardLoweringPlan] = {}
    self.type_alias_bindings: set[tuple[VarDeclNode, str]] = set()
    self.original_monomorphized_names: dict[ASTNode, str] = {}
    self.diagnostics: list[Diagnostic] = []

  def record_type(self, node: ASTNode | None, typ: Type | None) -> None:
    """Associates an AST node with its resolved semantic Type."""
    if node is not None and typ is not None:
      self.node_types[node] = typ

  def get_type(self, node: ASTNode | None) -> Type | None:
    """Retrieves the resolved Type for an AST node, or None if unrecorded."""
    if node is None:
      return None
    return self.node_types.get(node)

  def record_call(self, node: CallNode, resolution: CallResolution) -> None:
    """Associates a CallNode with its resolved dispatch metadata."""
    self.call_resolutions[node] = resolution

  def get_call(self, node: CallNode | None) -> CallResolution | None:
    """Retrieves resolved dispatch metadata for a CallNode, if recorded."""
    if node is None:
      return None
    return self.call_resolutions.get(node)

  def get_or_create_call(self, node: CallNode) -> CallResolution:
    """Returns the CallResolution for *node*, creating one if absent."""
    res = self.call_resolutions.get(node)
    if res is None:
      res = CallResolution()
      self.call_resolutions[node] = res
    return res

  def record_closure_captures(
    self, node: LambdaNode, captures: ClosureCaptures
  ) -> None:
    """Associates a LambdaNode with its captured variable sets."""
    self.closure_captures[node] = captures

  def get_closure_captures(
    self, node: LambdaNode | None
  ) -> ClosureCaptures | None:
    """Retrieves recorded capture sets for a LambdaNode, if any."""
    if node is None:
      return None
    return self.closure_captures.get(node)

  def mark_exhaustive_match(self, node: MatchExprNode) -> None:
    """Marks a MatchExprNode as exhaustively covering all cases."""
    self.exhaustive_matches.add(node)

  def is_exhaustive_match(self, node: MatchExprNode | None) -> bool:
    """Returns True if *node* was proven exhaustive during type checking."""
    return node is not None and node in self.exhaustive_matches

  def get_member(
    self, node: MemberAccessNode | None
  ) -> MemberResolution | None:
    """Retrieves resolved dispatch metadata for a MemberAccessNode."""
    if node is None:
      return None
    return self.member_resolutions.get(node)

  def get_or_create_member(self, node: MemberAccessNode) -> MemberResolution:
    """Returns the MemberResolution for *node*, creating one if absent."""
    res = self.member_resolutions.get(node)
    if res is None:
      res = MemberResolution()
      self.member_resolutions[node] = res
    return res

  def get_struct_init_plan(
    self, node: StructInitializerNode | None
  ) -> StructInitializerPlan | None:
    """Retrieves the resolved field/eval plan for a StructInitializerNode."""
    if node is None:
      return None
    return self.struct_init_plans.get(node)

  def get_return_lowering_plan(
    self, node: ReturnNode | None
  ) -> ReturnLoweringPlan | None:
    """Retrieves the pre-codegen lowering plan for a ReturnNode."""
    if node is None:
      return None
    return self.return_lowering_plans.get(node)

  def get_guard_lowering_plan(
    self, node: GuardStmtNode | None
  ) -> GuardLoweringPlan | None:
    """Retrieves the pre-codegen lowering plan for a GuardStmtNode."""
    if node is None:
      return None
    return self.guard_lowering_plans.get(node)
