"""Semantic analysis context and typing annotations for Sapphire.

Provides a unified SemanticContext container for AST node types, symbol tables,
call resolutions, closure captures, and compiler diagnostics across semantic
analysis passes, code generators, and LSP tooling.
"""

from dataclasses import dataclass, field
from enum import StrEnum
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
from sapphire.semantics.symbol_table import (
  FrozenLvalue,
  FunctionType,
  StructType,
  SymbolTable,
  Type,
  VariableSymbol,
)


class MemberKind(StrEnum):
  """Discriminated dispatch kind for a resolved `MemberAccessNode`."""

  NONE = ""
  INSTANCE_METHOD = "instance_method"
  STATIC_METHOD = "static_method"
  ARRAY_METHOD = "array_method"
  MAP_METHOD = "map_method"
  COROUTINE_METHOD = "coroutine_method"
  STRING_FROM = "string_from"
  STRING_METHOD = "string_method"
  ENUM_FROM = "enum_from"
  SHARED_REF_SHARE = "shared_ref_share"
  SHARED_REF_DOWNGRADE = "shared_ref_downgrade"
  WEAK_REF_UPGRADE = "weak_ref_upgrade"
  OPTIONAL_EXTRACT = "optional_extract"
  QUALIFIED_ANCESTOR_CALL = "qualified_ancestor_call"


_INSTANCE_DISPATCH_KINDS = frozenset(
  {
    MemberKind.INSTANCE_METHOD,
    MemberKind.SHARED_REF_SHARE,
    MemberKind.SHARED_REF_DOWNGRADE,
    MemberKind.WEAK_REF_UPGRADE,
    MemberKind.OPTIONAL_EXTRACT,
  }
)
_STATIC_DISPATCH_KINDS = frozenset(
  {
    MemberKind.STATIC_METHOD,
    MemberKind.QUALIFIED_ANCESTOR_CALL,
  }
)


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
  """Resolved dispatch metadata for a MemberAccessNode.

  Uses a single `MemberKind` discriminant instead of 13 flat mutually-exclusive
  booleans, while preserving boolean property accessors for callers.
  """

  kind: MemberKind = MemberKind.NONE
  is_call: bool = False
  is_auto_deref: bool = False
  array_method: str | None = None
  array_receiver_type: Type | None = None
  map_method: str | None = None
  map_receiver_type: Type | None = None
  coroutine_method: str | None = None
  coroutine_receiver_type: Type | None = None
  enum_type: Type | None = None
  qualified_ancestor_type: Type | None = None
  qualified_ancestor_method: Any | None = None
  has_diagnosed_module_import: bool = False
  diagnosed_module_type: Type | None = None
  target_name: str | None = None

  @property
  def is_instance_method(self) -> bool:
    return self.kind in _INSTANCE_DISPATCH_KINDS

  @is_instance_method.setter
  def is_instance_method(self, value: bool) -> None:
    if value:
      if self.kind not in _INSTANCE_DISPATCH_KINDS:
        self.kind = MemberKind.INSTANCE_METHOD
    elif self.kind == MemberKind.INSTANCE_METHOD:
      self.kind = MemberKind.NONE

  @property
  def is_static_method(self) -> bool:
    return self.kind in _STATIC_DISPATCH_KINDS

  @is_static_method.setter
  def is_static_method(self, value: bool) -> None:
    if value:
      if self.kind not in _STATIC_DISPATCH_KINDS:
        self.kind = MemberKind.STATIC_METHOD
    elif self.kind == MemberKind.STATIC_METHOD:
      self.kind = MemberKind.NONE

  @property
  def is_array_method(self) -> bool:
    return self.kind == MemberKind.ARRAY_METHOD

  @is_array_method.setter
  def is_array_method(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.ARRAY_METHOD
    elif self.kind == MemberKind.ARRAY_METHOD:
      self.kind = MemberKind.NONE

  @property
  def is_map_method(self) -> bool:
    return self.kind == MemberKind.MAP_METHOD

  @is_map_method.setter
  def is_map_method(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.MAP_METHOD
    elif self.kind == MemberKind.MAP_METHOD:
      self.kind = MemberKind.NONE

  @property
  def is_coroutine_method(self) -> bool:
    return self.kind == MemberKind.COROUTINE_METHOD

  @is_coroutine_method.setter
  def is_coroutine_method(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.COROUTINE_METHOD
    elif self.kind == MemberKind.COROUTINE_METHOD:
      self.kind = MemberKind.NONE

  @property
  def is_string_from(self) -> bool:
    return self.kind == MemberKind.STRING_FROM

  @is_string_from.setter
  def is_string_from(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.STRING_FROM
    elif self.kind == MemberKind.STRING_FROM:
      self.kind = MemberKind.NONE

  @property
  def is_string_method(self) -> bool:
    return self.kind == MemberKind.STRING_METHOD

  @is_string_method.setter
  def is_string_method(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.STRING_METHOD
    elif self.kind == MemberKind.STRING_METHOD:
      self.kind = MemberKind.NONE

  @property
  def is_enum_from(self) -> bool:
    return self.kind == MemberKind.ENUM_FROM

  @is_enum_from.setter
  def is_enum_from(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.ENUM_FROM
    elif self.kind == MemberKind.ENUM_FROM:
      self.kind = MemberKind.NONE

  @property
  def is_shared_ref_share(self) -> bool:
    return self.kind == MemberKind.SHARED_REF_SHARE

  @is_shared_ref_share.setter
  def is_shared_ref_share(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.SHARED_REF_SHARE
    elif self.kind == MemberKind.SHARED_REF_SHARE:
      self.kind = MemberKind.NONE

  @property
  def is_shared_ref_downgrade(self) -> bool:
    return self.kind == MemberKind.SHARED_REF_DOWNGRADE

  @is_shared_ref_downgrade.setter
  def is_shared_ref_downgrade(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.SHARED_REF_DOWNGRADE
    elif self.kind == MemberKind.SHARED_REF_DOWNGRADE:
      self.kind = MemberKind.NONE

  @property
  def is_weak_ref_upgrade(self) -> bool:
    return self.kind == MemberKind.WEAK_REF_UPGRADE

  @is_weak_ref_upgrade.setter
  def is_weak_ref_upgrade(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.WEAK_REF_UPGRADE
    elif self.kind == MemberKind.WEAK_REF_UPGRADE:
      self.kind = MemberKind.NONE

  @property
  def is_optional_extract(self) -> bool:
    return self.kind == MemberKind.OPTIONAL_EXTRACT

  @is_optional_extract.setter
  def is_optional_extract(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.OPTIONAL_EXTRACT
    elif self.kind == MemberKind.OPTIONAL_EXTRACT:
      self.kind = MemberKind.NONE

  @property
  def is_qualified_ancestor_call(self) -> bool:
    return self.kind == MemberKind.QUALIFIED_ANCESTOR_CALL

  @is_qualified_ancestor_call.setter
  def is_qualified_ancestor_call(self, value: bool) -> None:
    if value:
      self.kind = MemberKind.QUALIFIED_ANCESTOR_CALL
    elif self.kind == MemberKind.QUALIFIED_ANCESTOR_CALL:
      self.kind = MemberKind.NONE


@dataclass(slots=True)
class CheckerFrame:
  """Snapshot of transient per-function/method/lambda/monomorphization state.

  Captured and restored atomically by `TypeChecker.scoped_checker_frame` so
  nested function checking, lambda checking, and generic monomorphization can
  never silently leak loop stacks, NLL freezes, or constructor flags.
  """

  scope: Any
  current_function: FunctionType | None
  current_struct: StructType | None
  is_in_init: bool
  is_in_del: bool
  is_in_clone_init: bool
  is_in_lambda: bool
  initialized_fields: set[str]
  allow_uninit_self_receiver: bool
  expected_type: Type | None
  current_function_scope: Any
  match_stack: list[list[Type]]
  loop_depth: int
  moved_symbols: set[VariableSymbol]
  uninitialized_symbols: set[VariableSymbol]
  branch_depth: int
  init_assigned_arena_fields: set[str]
  init_used_arena_fields: set[str]
  temporary_frozen_lvalues: list[FrozenLvalue]
  rhs_last_use_assign_node: ASTNode | None
  loop_context_stack: list[tuple[set[VariableSymbol], Any]]
  loop_break_moved_stack: list[set[VariableSymbol]]
  loop_arena_context_stack: list[
    tuple[dict[VariableSymbol, Any], Any, list[ASTNode | None]]
  ]
  loop_break_arena_snaps_stack: list[list[dict[VariableSymbol, Any]]]
  pending_guard_unwrap_freezes: list[Any] | None
  active_unwrap_freezes: list[Any]
  current_nll_stmt: ASTNode | None

  @classmethod
  def capture(cls, checker: Any) -> "CheckerFrame":
    """Captures the current transient checker frame from *checker*."""
    return cls(
      scope=checker.symbol_table.current_scope,
      current_function=checker.current_function,
      current_struct=checker.current_struct,
      is_in_init=checker.is_in_init,
      is_in_del=checker.is_in_del,
      is_in_clone_init=checker.is_in_clone_init,
      is_in_lambda=checker.is_in_lambda,
      initialized_fields=checker.initialized_fields,
      allow_uninit_self_receiver=checker._allow_uninit_self_receiver,
      expected_type=checker.expected_type,
      current_function_scope=checker.current_function_scope,
      match_stack=checker._match_stack,
      loop_depth=checker.loop_depth,
      moved_symbols=set(checker.moved_symbols),
      uninitialized_symbols=set(checker.uninitialized_symbols),
      branch_depth=checker._branch_depth,
      init_assigned_arena_fields=checker._init_assigned_arena_fields,
      init_used_arena_fields=checker._init_used_arena_fields,
      temporary_frozen_lvalues=list(checker._temporary_frozen_lvalues),
      rhs_last_use_assign_node=checker._rhs_last_use_assign_node,
      loop_context_stack=checker._loop_context_stack,
      loop_break_moved_stack=checker._loop_break_moved_stack,
      loop_arena_context_stack=checker._loop_arena_context_stack,
      loop_break_arena_snaps_stack=checker._loop_break_arena_snaps_stack,
      pending_guard_unwrap_freezes=checker._pending_guard_unwrap_freezes,
      active_unwrap_freezes=checker._active_unwrap_freezes,
      current_nll_stmt=checker._current_nll_stmt,
    )

  def restore(
    self,
    checker: Any,
    *,
    restore_scope: bool = False,
    restore_moved: bool = True,
  ) -> None:
    """Restores all captured transient frame fields onto *checker*."""
    if restore_scope:
      checker.symbol_table.current_scope = self.scope
    checker.current_function = self.current_function
    checker.current_struct = self.current_struct
    checker.is_in_init = self.is_in_init
    checker.is_in_del = self.is_in_del
    checker.is_in_clone_init = self.is_in_clone_init
    checker.is_in_lambda = self.is_in_lambda
    checker.initialized_fields = self.initialized_fields
    checker._allow_uninit_self_receiver = self.allow_uninit_self_receiver
    checker.expected_type = self.expected_type
    checker.current_function_scope = self.current_function_scope
    checker._match_stack = self.match_stack
    checker.loop_depth = self.loop_depth
    if restore_moved:
      checker._restore_moved_symbols(self.moved_symbols)
      checker.uninitialized_symbols = self.uninitialized_symbols
    checker._branch_depth = self.branch_depth
    checker._init_assigned_arena_fields = self.init_assigned_arena_fields
    checker._init_used_arena_fields = self.init_used_arena_fields
    checker._temporary_frozen_lvalues = self.temporary_frozen_lvalues
    checker._rhs_last_use_assign_node = self.rhs_last_use_assign_node
    checker._loop_context_stack = self.loop_context_stack
    checker._loop_break_moved_stack = self.loop_break_moved_stack
    checker._loop_arena_context_stack = self.loop_arena_context_stack
    checker._loop_break_arena_snaps_stack = self.loop_break_arena_snaps_stack
    checker._pending_guard_unwrap_freezes = self.pending_guard_unwrap_freezes
    checker._active_unwrap_freezes = self.active_unwrap_freezes
    checker._current_nll_stmt = self.current_nll_stmt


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
  current_function: FunctionType | None
  current_function_scope: Any
  current_struct: StructType | None
  source_file_path: str | None
  source_content: Any | None
  source_overrides: dict[str, str] | None
  errors: list[str]
  warnings: list[str]
  diagnostics: list[Diagnostic]
  lsp_errors: list[dict[str, Any]] | None
  temporary_frozen_lvalues: list[FrozenLvalue]

  def error(
    self, message: str, node: ASTNode | None = None, **kwargs: Any
  ) -> None: ...
  def warning(
    self, message: str, node: ASTNode | None = None, **kwargs: Any
  ) -> None: ...
  def visit(self, node: ASTNode | None) -> Any: ...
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
  def build_frozen_lvalue_data(self, frozen: Any) -> Any: ...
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
