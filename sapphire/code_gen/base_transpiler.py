"""Abstract base class for all Sapphire transpiler backends.

Defines the visitor interface contract that every code-generation backend must
satisfy. Concrete subclasses that omit any `@abstractmethod` raise `TypeError`
at class definition time via `BaseTranspiler.__init_subclass__`, making backend
divergence impossible to miss.
"""
from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, override

from sapphire.code_gen.base_transpiler_lowering import (
  BaseTranspilerLoweringMixin,
)
from sapphire.code_gen.base_transpiler_lowering import (
  FieldCopyStrategy as FieldCopyStrategy,
)
from sapphire.code_gen.base_transpiler_raii import (
  BaseTranspilerRaiiMixin,
)
from sapphire.code_gen.base_transpiler_raii import (
  extract_type_name as extract_type_name,
)
from sapphire.code_gen.base_transpiler_raii import (
  get_return_type_names as get_return_type_names,
)
from sapphire.code_gen.emitter_state import (
  BranchFrame,
  EmitterState,
  FunctionFrame,
  OutputBuffer,
)
from sapphire.parser.ast import (
  ArrayLiteralNode,
  AssignmentNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  BlockNode,
  BreakNode,
  CallNode,
  CastExprNode,
  CloneNode,
  ContinueNode,
  CopyNode,
  EllipsisPatternNode,
  EnumDeclNode,
  ExportStmtNode,
  ExprStmtNode,
  ForNode,
  FuncDeclNode,
  FunctionTypeNode,
  GuardClauseNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  ImplBlockNode,
  ImplMemberNode,
  ImportStmtNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  ProgramNode,
  ReturnNode,
  StructDeclNode,
  StructFieldNode,
  StructInitializerNode,
  TernaryExprNode,
  TraitDeclNode,
  TraitMemberNode,
  TypeNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)


def get_default_value_for_type_node(
  type_node: TypeNode | None,
) -> ASTNode | None:
  """Returns a reasonable default literal ASTNode for uninitialized variables
  and
  struct fields.
  """
  if type_node is None:
    return None
  if isinstance(type_node, OptionalTypeNode):
    return LiteralNode(value="none", lit_type="none")
  if isinstance(type_node, BasicTypeNode):
    if type_node.name == "int":
      return LiteralNode(value=0, lit_type="int")
    elif type_node.name == "float":
      return LiteralNode(value=0.0, lit_type="float")
    elif type_node.name == "bool":
      return LiteralNode(value=False, lit_type="bool")
    elif type_node.name == "String":
      return LiteralNode(value="", lit_type="string")
  return None


def optional_depth(t: Any) -> int:
  """Returns optional nesting depth (`T` -> 0, `T?` -> 1, `T??` -> 2)."""
  from sapphire.semantics.types import OptionalType

  depth = 0
  while isinstance(t, (OptionalType, OptionalTypeNode)):
    depth += 1
    t = t.base_type
  return depth


def is_coroutine_func(node: ASTNode | None) -> bool:
  """Returns True if a FuncDeclNode, ImplMemberNode, or TraitMemberNode returns
  Coroutine.
  """
  if node is None:
    return False
  func_node = node.func_decl if isinstance(node, ImplMemberNode) else node
  if isinstance(func_node, (FuncDeclNode, TraitMemberNode, FunctionTypeNode)):
    if len(func_node.return_types) == 1:
      t = func_node.return_types[0]
      if isinstance(t, BasicTypeNode) and t.name == "Coroutine":
        return True
  elif isinstance(func_node, LambdaNode) and (
    isinstance(func_node.return_type, BasicTypeNode)
    and func_node.return_type.name == "Coroutine"
  ):
    return True
  return False


class BaseTranspiler(
  BaseTranspilerLoweringMixin,  # pyright: ignore[reportGeneralTypeIssues]
  BaseTranspilerRaiiMixin,  # pyright: ignore[reportGeneralTypeIssues]
  ABC,
):
  """Abstract base for all Sapphire code-generation backends.

  Every concrete backend (e.g. `PythonTranspiler`, `LuaTranspiler`) must
  implement all visitor methods declared here. While Python's `ABCMeta` only
  raises `TypeError` at instantiation time, `__init_subclass__` enforces
  `@abstractmethod` completeness at *class definition time* for concrete
  subclasses (pass `allow_abstract=True` or inherit directly from `ABC` for
  intermediate abstract bases), catching backend divergence at import time.
  """

  def __init_subclass__(
    cls, *, allow_abstract: bool = False, **kwargs: Any
  ) -> None:
    """Enforces @abstractmethod completeness at class definition time."""
    super().__init_subclass__(**kwargs)
    if allow_abstract or ABC in cls.__bases__:
      return
    abstracts: set[str] = set()
    for base in cls.__mro__[1:]:
      for name in getattr(base, "__abstractmethods__", ()):
        value = getattr(cls, name, None)
        if getattr(value, "__isabstractmethod__", False):
          abstracts.add(name)
    for name, value in cls.__dict__.items():
      if getattr(value, "__isabstractmethod__", False):
        abstracts.add(name)
    if abstracts:
      missing = ", ".join(sorted(abstracts))
      raise TypeError(
        f"Can't define concrete transpiler class {cls.__name__} "
        f"without implementing abstract methods: {missing}"
      )

  def __init__(
    self,
    *,
    test_mode: bool = False,
    use_runtime_module: bool = False,
    semantic_context: Any = None,
  ) -> None:
    """Initializes shared transpiler state and the root output buffer."""
    self.state = EmitterState(
      test_mode=test_mode,
      use_runtime_module=use_runtime_module,
    )
    self.semantic_context: Any = semantic_context
    self._buffers: list[OutputBuffer] = [OutputBuffer()]
    self._struct_decl_map: dict[str, StructDeclNode] = {}
    self._local_parent_names: set[str] = set()
    self._multi_parent_bases: set[str] = set()
    self._exported_symbols: set[str] = set()
    self._has_export_stmt: bool = False
    self._known_enums: set[str] = set()
    self._flat_value_structs: set[str] = set()
    self.structs_with_custom_copy: set[str] = set()
    self._diamond_destructible_structs: set[str] = set()
    self._plain_local_containers: set[str] = set()
    self.extern_vars: dict[str, str] = {}
    self.known_structs: set[str] = set()
    self.struct_traits: dict[str, set[str]] = {}
    self._block_destructibles: dict[BlockNode, list[str]] = {}
    self._temp_counter: int = 0
    self._init_lowering_state()

  @override
  def _mangle_name(self, name: str) -> str:
    return name

  def _resolve_var_name(self, name: str) -> str:
    return self._identifier_map.get(name, self._mangle_name(name))

  def get_member_resolution(self, node: ASTNode | None) -> Any:
    if self.semantic_context is None or not isinstance(node, MemberAccessNode):
      return None
    return self.semantic_context.get_member(node)

  def _return_needs_pre_raii_temp(self, node: ReturnNode) -> bool:
    """Returns True when *node* must evaluate before active RAII teardown."""
    if self.semantic_context is not None:
      plan = self.semantic_context.get_return_lowering_plan(node)
      if plan is not None:
        return plan.needs_pre_raii_temp
    return bool(node.expressions) and not all(
      isinstance(e, LiteralNode) for e in node.expressions
    )

  def _guard_can_fold_else(
    self,
    node: GuardStmtNode,
    *,
    has_destructible_clause: bool | None = None,
  ) -> bool:
    """Returns True when a multi-clause `guard` can fold its `else` block."""
    if self.semantic_context is not None:
      plan = self.semantic_context.get_guard_lowering_plan(node)
      if plan is not None:
        return plan.can_fold_else
    return len(node.clauses) > 1 and not bool(has_destructible_clause)

  def get_call_resolution(self, node: ASTNode | None) -> Any:
    if self.semantic_context is None or not isinstance(node, CallNode):
      return None
    return self.semantic_context.get_call(node)

  def get_struct_init_plan(self, node: ASTNode | None) -> Any:
    if self.semantic_context is None or not isinstance(
      node, StructInitializerNode
    ):
      return None
    return self.semantic_context.get_struct_init_plan(node)

  def is_string_concat(self, node: ASTNode) -> bool:
    return (
      self.semantic_context is not None
      and node in self.semantic_context.string_concats
    )

  def is_implicit_move(self, node: ASTNode) -> bool:
    return (
      self.semantic_context is not None
      and node in self.semantic_context.implicit_moves
    )

  def is_borrowed_decl(self, node: VarDeclNode) -> bool:
    return (
      self.semantic_context is not None
      and node in self.semantic_context.borrowed_decls
    )

  def _nested_opt_wraps(
    self,
    expr: ASTNode,
    dst_type: Any,
    type_node: TypeNode | None = None,
  ) -> int:
    """Returns number of `_some(...)` wrapper layers needed for *expr*."""
    if isinstance(expr, LiteralNode) and expr.lit_type == "none":
      return 0
    d_dst = optional_depth(dst_type)
    if d_dst == 0 and type_node is not None:
      cur: TypeNode | None = type_node
      while isinstance(cur, OptionalTypeNode):
        d_dst += 1
        cur = cur.base_type
    if d_dst < 2:
      return 0
    d_src = optional_depth(self.get_inferred_type(expr))
    return max(0, d_dst - max(d_src, 1))

  def is_coroutine_yield(self, node: YieldNode) -> bool:
    return (
      self.semantic_context is not None
      and node in self.semantic_context.coroutine_yields
    )

  def get_canonical_fields(self, node: StructDeclNode) -> list[Any] | None:
    if self.semantic_context is None:
      return None
    return self.semantic_context.canonical_struct_fields.get(node)

  def get_default_trait_members(self, node: ImplBlockNode) -> list[Any]:
    if self.semantic_context is None:
      return []
    return self.semantic_context.default_trait_members.get(node, [])

  def get_writeback_container(self, node: HeaderBindingNode) -> Any:
    if self.semantic_context is None:
      return None
    return self.semantic_context.writeback_containers.get(node)

  def _is_plain_local_var(self, expr: Any) -> bool:
    """Returns True if *expr* is a local container guaranteed not to be a proxy
    or smart-ref wrapper.
    """
    if not isinstance(expr, IdentifierNode):
      return False
    if expr.name not in self._plain_local_containers:
      return False
    if expr.name in self.extern_vars:
      return False
    m_name = self._identifier_map.get(expr.name, expr.name)
    return (
      m_name not in self._unwrap_writebacks
      and expr.name not in self._unwrap_writebacks
    )

  def _is_fresh_plain_container_expr(self, expr: Any) -> bool:
    """Returns True if *expr* evaluates to a fresh plain list/dict/flat struct
    (guaranteed never to be a CoW proxy or smart-ref wrapper).
    """
    from sapphire.semantics.types import StructType

    if expr is None:
      return False
    if isinstance(expr, (ArrayLiteralNode, MapLiteralNode)):
      return True
    if isinstance(expr, StructInitializerNode):
      t = self.get_inferred_type(expr)
      return isinstance(t, StructType) and t.name in self._flat_value_structs
    kind, _ = self._classify_value_copy(expr)
    return kind != "NONE"

  def get_inferred_type(self, node: Any) -> Any:
    """Returns the resolved semantic Type for *node* from SemanticContext."""
    if node is None or self.semantic_context is None:
      return None
    return self.semantic_context.get_type(node)

  # ------------------------------------------------------------------
  # Scoped output buffer management
  # ------------------------------------------------------------------

  @property
  def is_root_buffer(self) -> bool:
    """Returns True when emitting into the primary (non-captured) buffer."""
    return len(self._buffers) == 1

  def push_buffer(self) -> OutputBuffer:
    """Pushes a fresh isolated OutputBuffer onto the buffer stack."""
    buf = OutputBuffer()
    self._buffers.append(buf)
    return buf

  def pop_buffer(self) -> str:
    """Pops the top OutputBuffer and returns its accumulated text."""
    if len(self._buffers) <= 1:
      raise RuntimeError("Cannot pop the root output buffer.")
    return self._buffers.pop().get_output()

  @contextmanager
  def scoped_buffer(self) -> Iterator[OutputBuffer]:
    """Context manager that isolates emitted output into a temporary buffer."""
    buf = self.push_buffer()
    try:
      yield buf
    finally:
      self._buffers.pop()

  def capture_expr(self, node: ASTNode) -> str:
    """Visits *node* in a fresh scoped buffer and returns its emitted text."""
    with self.scoped_buffer() as buf:
      self.visit(node)
      return buf.get_output()

  @property
  def code(self) -> list[str]:
    """Active output buffer chunk list."""
    return self._buffers[-1].chunks

  @code.setter
  def code(self, value: list[str]) -> None:
    self._buffers[-1].chunks = value

  @property
  def indent_level(self) -> int:
    """Indentation level of the active output buffer."""
    return self._buffers[-1].indent_level

  @indent_level.setter
  def indent_level(self, value: int) -> None:
    self._buffers[-1].indent_level = value

  # ------------------------------------------------------------------
  # Shared EmitterState property delegates
  # ------------------------------------------------------------------

  @property
  def test_mode(self) -> bool:
    return self.state.test_mode

  @test_mode.setter
  def test_mode(self, value: bool) -> None:
    self.state.test_mode = value

  @property
  def use_runtime_module(self) -> bool:
    return self.state.use_runtime_module

  @use_runtime_module.setter
  def use_runtime_module(self, value: bool) -> None:
    self.state.use_runtime_module = value

  @property
  def struct_methods(self) -> dict[str, list[Any]]:
    return self.state.struct_methods

  @struct_methods.setter
  def struct_methods(self, value: dict[str, list[Any]]) -> None:
    self.state.struct_methods = value

  @property
  @override
  def structs_with_destructor(self) -> set[str]:
    return self.state.structs_with_destructor

  @structs_with_destructor.setter
  def structs_with_destructor(self, value: set[str]) -> None:
    self.state.structs_with_destructor = value

  @property
  @override
  def proto_structs(self) -> set[str]:
    return self.state.proto_structs

  @proto_structs.setter
  def proto_structs(self, value: set[str]) -> None:
    self.state.proto_structs = value

  @property
  @override
  def struct_destructible_fields(self) -> dict[str, list[str]]:
    return self.state.struct_destructible_fields

  @struct_destructible_fields.setter
  def struct_destructible_fields(self, value: dict[str, list[str]]) -> None:
    self.state.struct_destructible_fields = value

  @property
  @override
  def struct_parent_names(self) -> dict[str, list[str]]:
    return self.state.struct_parent_names

  @struct_parent_names.setter
  def struct_parent_names(self, value: dict[str, list[str]]) -> None:
    self.state.struct_parent_names = value

  @property
  def destructor_stack(self) -> list[list[str]]:
    return self.state.destructor_stack

  @destructor_stack.setter
  def destructor_stack(self, value: list[list[str]]) -> None:
    self.state.destructor_stack = value

  @property
  def loop_destructor_depth(self) -> list[int]:
    return self.state.loop_destructor_depth

  @loop_destructor_depth.setter
  def loop_destructor_depth(self, value: list[int]) -> None:
    self.state.loop_destructor_depth = value

  @property
  def moved_vars(self) -> set[str]:
    return self.state.moved_vars

  @moved_vars.setter
  def moved_vars(self, value: set[str]) -> None:
    self.state.moved_vars = value

  @property
  @override
  def _branch_depth(self) -> int:
    return self.state.branch_depth

  @_branch_depth.setter
  def _branch_depth(self, value: int) -> None:
    self.state.branch_depth = value

  @property
  def _var_branch_depth(self) -> dict[str, int]:
    return self.state.var_branch_depth

  @_var_branch_depth.setter
  def _var_branch_depth(self, value: dict[str, int]) -> None:
    self.state.var_branch_depth = value

  @property
  def _pending_null_vars(self) -> list[str]:
    return self.state.pending_null_vars

  @_pending_null_vars.setter
  def _pending_null_vars(self, value: list[str]) -> None:
    self.state.pending_null_vars = value

  @property
  def _pending_unconditional_null_vars(self) -> list[str]:
    return self.state.pending_unconditional_null_vars

  @_pending_unconditional_null_vars.setter
  def _pending_unconditional_null_vars(self, value: list[str]) -> None:
    self.state.pending_unconditional_null_vars = value

  @property
  def _pending_destroy_moved_vars(self) -> list[str]:
    return self.state.pending_destroy_moved_vars

  @_pending_destroy_moved_vars.setter
  def _pending_destroy_moved_vars(self, value: list[str]) -> None:
    self.state.pending_destroy_moved_vars = value

  @property
  def func_return_types(self) -> dict[str, Any]:
    return self.state.func_return_types

  @func_return_types.setter
  def func_return_types(self, value: dict[str, Any]) -> None:
    self.state.func_return_types = value

  @property
  def method_return_types(self) -> dict[Any, Any]:
    return self.state.method_return_types

  @method_return_types.setter
  def method_return_types(self, value: dict[Any, Any]) -> None:
    self.state.method_return_types = value

  @property
  def variable_types(self) -> dict[str, str]:
    return self.state.variable_types

  @variable_types.setter
  def variable_types(self, value: dict[str, str]) -> None:
    self.state.variable_types = value

  @property
  def _identifier_map(self) -> dict[str, str]:
    return self.state.identifier_map

  @_identifier_map.setter
  def _identifier_map(self, value: dict[str, str]) -> None:
    self.state.identifier_map = value

  @property
  def _lifted_matches(self) -> dict[int, str]:
    return self.state.lifted_matches

  @_lifted_matches.setter
  def _lifted_matches(self, value: dict[int, str]) -> None:
    self.state.lifted_matches = value

  @property
  def _lifted_short_circuits(self) -> dict[int, str]:
    return self.state.lifted_short_circuits

  @_lifted_short_circuits.setter
  def _lifted_short_circuits(self, value: dict[int, str]) -> None:
    self.state.lifted_short_circuits = value

  @property
  def _temp_name_counters(self) -> dict[str, int]:
    return self.state.temp_name_counters

  @_temp_name_counters.setter
  def _temp_name_counters(self, value: dict[str, int]) -> None:
    self.state.temp_name_counters = value

  @property
  def _current_match_target(self) -> str | None:
    return self.state.current_match_target

  @_current_match_target.setter
  def _current_match_target(self, value: str | None) -> None:
    self.state.current_match_target = value

  @property
  def _current_match_node(self) -> Any:
    return self.state.current_match_node

  @_current_match_node.setter
  def _current_match_node(self, value: Any) -> None:
    self.state.current_match_node = value

  @property
  def _current_match_done_flag(self) -> str | None:
    return self.state.current_match_done_flag

  @_current_match_done_flag.setter
  def _current_match_done_flag(self, value: str | None) -> None:
    self.state.current_match_done_flag = value

  @property
  def _match_loop_depth(self) -> int:
    return self.state.match_loop_depth

  @_match_loop_depth.setter
  def _match_loop_depth(self, value: int) -> None:
    self.state.match_loop_depth = value

  @property
  def _unwrap_writebacks(self) -> dict[str, Any]:
    return self.state.unwrap_writebacks

  @_unwrap_writebacks.setter
  def _unwrap_writebacks(self, value: dict[str, Any]) -> None:
    self.state.unwrap_writebacks = value

  @property
  def _in_del_repeat(self) -> bool:
    return self.state.in_del_repeat

  @_in_del_repeat.setter
  def _in_del_repeat(self, value: bool) -> None:
    self.state.in_del_repeat = value

  @contextmanager
  def scoped_branch_state(self) -> Iterator[None]:
    """Snapshots and restores per-branch lift caches and identifier mappings."""
    frame = BranchFrame.capture(self.state)
    try:
      yield
    finally:
      frame.restore(self.state)

  @contextmanager
  def scoped_function_state(self) -> Iterator[None]:
    """Snapshots, resets, and restores per-function RAII/match/lift state."""
    frame = FunctionFrame.capture(self.state)
    frame.reset_for_nested(self.state)
    self._in_function_depth = getattr(self, "_in_function_depth", 0) + 1
    try:
      yield
    finally:
      self._in_function_depth -= 1
      frame.restore(self.state)

  @property
  def _var_param_boxes(self) -> dict[str, str]:
    return self.state.var_param_boxes

  @_var_param_boxes.setter
  def _var_param_boxes(self, value: dict[str, str]) -> None:
    self.state.var_param_boxes = value

  @property
  def _lifted_multi_calls(self) -> dict[int, tuple[str, int]]:
    return self.state.lifted_multi_calls

  @_lifted_multi_calls.setter
  def _lifted_multi_calls(self, value: dict[int, tuple[str, int]]) -> None:
    self.state.lifted_multi_calls = value

  @property
  def _forced_non_optional_members(self) -> set[int]:
    return self.state.forced_non_optional_members

  def _is_optional_member(self, member: MemberAccessNode) -> bool:
    """Returns True if *member* should emit an optional nil/None guard."""
    return bool(
      member.is_optional and id(member) not in self._forced_non_optional_members
    )

  @contextmanager
  def scoped_lifted_exprs(self, overrides: dict[int, str]) -> Iterator[None]:
    """Temporarily binds AST node IDs to pre-evaluated temp names without
    mutating the AST or `SemanticContext`.
    """
    sentinel = object()
    saved: dict[int, Any] = {}
    for node_id, tmp_name in overrides.items():
      saved[node_id] = self._lifted_short_circuits.get(node_id, sentinel)
      self._lifted_short_circuits[node_id] = tmp_name
    try:
      yield
    finally:
      for node_id, prev in saved.items():
        if prev is sentinel:
          self._lifted_short_circuits.pop(node_id, None)
        else:
          self._lifted_short_circuits[node_id] = prev

  @contextmanager
  def scoped_non_optional_member(
    self, member: MemberAccessNode, recv_tmp: str
  ) -> Iterator[None]:
    """Temporarily treats an already-nil-checked optional `MemberAccessNode` as
    non-optional with *recv_tmp* as its receiver without mutating the AST.
    """
    member_id = id(member)
    added = member_id not in self._forced_non_optional_members
    if added:
      self._forced_non_optional_members.add(member_id)
    try:
      with self.scoped_lifted_exprs({id(member.receiver): recv_tmp}):
        yield
    finally:
      if added:
        self._forced_non_optional_members.discard(member_id)

  def _stmt_contains_match_yield(self, node: Any) -> bool:
    """Returns True if *node* contains a `YieldNode` targeting the current
    match arm (stopping at nested match, lambda, or function boundaries).
    """
    from sapphire.parser.ast import (
      FuncDeclNode,
      LambdaNode,
      MatchExprNode,
      YieldNode,
    )

    if node is None:
      return False
    if isinstance(node, YieldNode):
      return True
    if isinstance(node, (MatchExprNode, LambdaNode, FuncDeclNode)):
      return False
    if isinstance(node, list):
      return any(self._stmt_contains_match_yield(item) for item in node)
    if isinstance(node, ASTNode):
      for k, v in node.iter_fields():
        if k.startswith("_"):
          continue
        if isinstance(v, (ASTNode, list)) and self._stmt_contains_match_yield(
          v
        ):
          return True
    return False

  def _arm_needs_done_flag(self, body: Any) -> bool:
    """Returns True if a match block arm can yield before the end of the block.
    """
    from sapphire.parser.ast import BlockNode, YieldNode

    if not isinstance(body, BlockNode) or not body.statements:
      return False
    for idx, stmt in enumerate(body.statements):
      if idx < len(body.statements) - 1 and self._stmt_contains_match_yield(
        stmt
      ):
        return True
      if not isinstance(stmt, YieldNode) and self._stmt_contains_match_yield(
        stmt
      ):
        return True
    return False

  def _is_export_callee(self, node: CallNode) -> bool:
    """Returns True if *node* calls an `@export` function or method.

    `@export` functions use the unboxed host ABI for allowed mutable container
    `var` parameters (no 1-element reference box).
    """
    from sapphire.semantics.types import FunctionType

    callee_t = self.get_inferred_type(node.callee)
    if not isinstance(callee_t, FunctionType):
      return False
    ast_decl = callee_t.ast_decl
    if ast_decl is None:
      return False
    return any(
      a.name == "export" for a in getattr(ast_decl, "annotations", ())
    )

  def _call_has_var_param_slots(self, node: CallNode) -> bool:
    """Returns True if *node* passes at least one boxed `var` parameter."""
    return bool(self._get_boxed_var_param_slots(node))

  def _is_optional_extract_call(self, node: Any) -> bool:
    """Returns True if *node* is an `opt.extract()` builtin method call."""
    if not (
      isinstance(node, CallNode) and isinstance(node.callee, MemberAccessNode)
    ):
      return False
    m_res = self.get_member_resolution(node.callee)
    return bool(m_res is not None and m_res.is_optional_extract)

  def _is_map_get_or_insert_call(
    self, node: Any, *, allow_optional: bool = False
  ) -> bool:
    """Returns True if *node* is a `Map.get_or_insert(...)` call."""
    if not (
      isinstance(node, CallNode)
      and isinstance(node.callee, MemberAccessNode)
      and (allow_optional or not self._is_optional_member(node.callee))
    ):
      return False
    m_res = self.get_member_resolution(node.callee)
    return bool(
      m_res is not None
      and m_res.is_map_method
      and m_res.map_method == "get_or_insert"
    )

  def _resolve_map_get_or_insert_parts(
    self, node: CallNode
  ) -> tuple[ASTNode, ASTNode, ASTNode, Any] | None:
    """Extracts `(recv, key, default, val_type)` for `Map.get_or_insert`."""
    from sapphire.semantics.types import MapType

    if not isinstance(node.callee, MemberAccessNode):
      return None
    key_expr: ASTNode | None = None
    default_expr: ASTNode | None = None
    for idx, arg in enumerate(node.arguments):
      if arg.name == "key" or (idx == 0 and not arg.name):
        key_expr = arg.expr
      elif arg.name == "default" or (idx == 1 and not arg.name):
        default_expr = arg.expr
    if key_expr is None or default_expr is None:
      return None
    m_res = self.get_member_resolution(node.callee)
    recv_t = m_res.map_receiver_type if m_res is not None else None
    val_t = recv_t.value_type if isinstance(recv_t, MapType) else None
    return node.callee.receiver, key_expr, default_expr, val_t

  def _get_call_mutated_ident_args(self, node: CallNode) -> list[Any]:
    """Returns arguments/receivers of *node* that may be rebound in place."""
    targets = list(self._get_call_var_slot_args(node))
    if self._is_optional_extract_call(node) and isinstance(
      node.callee, MemberAccessNode
    ):
      targets.append(node.callee.receiver)
    return targets

  @contextmanager
  def bind_var_param_boxes(
    self,
    parameters: Iterable[Any],
    index_suffix: str,
    *,
    inherit_outer: bool = False,
  ) -> Iterator[None]:
    """Maps `var` parameters (excluding `self`) to 1-element mutable boxes.

    Uses 1-element boxes (`[val]` in Python, `{val}` in Lua) rather than
    return-tuple rewriting so return shapes, early returns, and first-class
    callable signatures remain unchanged.
    """
    prev_boxes = dict(self.state.var_param_boxes)
    prev_id_map = dict(self.state.identifier_map)
    if not inherit_outer:
      self.state.var_param_boxes = {}
    for p in parameters:
      if p.name == "self":
        continue
      if self._is_var_param(p):
        mangled = self._mangle_name(p.name)
        self.state.var_param_boxes[p.name] = mangled
        self.state.identifier_map[p.name] = f"{mangled}{index_suffix}"
      else:
        self.state.var_param_boxes.pop(p.name, None)
        self.state.identifier_map.pop(p.name, None)
    try:
      yield
    finally:
      self.state.var_param_boxes = prev_boxes
      self.state.identifier_map = prev_id_map

  @contextmanager
  def shadow_local_names(self, names: Iterable[str]) -> Iterator[None]:
    """Temporarily removes *names* from `_identifier_map` and
    `_var_param_boxes` for a scope.
    """
    prev_map = dict(self.state.identifier_map)
    prev_boxes = dict(self.state.var_param_boxes)
    for name in names:
      self.state.identifier_map.pop(name, None)
      self.state.var_param_boxes.pop(name, None)
    try:
      yield
    finally:
      self.state.identifier_map = prev_map
      self.state.var_param_boxes = prev_boxes

  # ------------------------------------------------------------------
  # Core interface & shared helpers
  # ------------------------------------------------------------------

  @abstractmethod
  def transpile(self, program: ProgramNode) -> str:
    """Transpile a fully-typed `ProgramNode` into target source code."""

  def visit(self, node: ASTNode | None) -> Any:
    """Dispatch *node* to the appropriate `visit_*` method."""
    if node is None:
      return None
    method_name = f"visit_{node.__class__.__name__}"
    visitor = getattr(self, method_name, self.generic_visit)
    return visitor(node)

  @abstractmethod
  def generic_visit(self, node: ASTNode) -> None:
    """Called when no specific visitor exists; should raise
    `NotImplementedError`.
    """

  def emit(self, text: str) -> None:
    """Append *text* to the active output buffer."""
    self._buffers[-1].emit(text)

  @abstractmethod
  def newline(self) -> None:
    """Emit a newline followed by the current indentation."""

  def indent(self) -> None:
    """Increase the indentation level of the active buffer by one."""
    self._buffers[-1].indent()

  def dedent(self) -> None:
    """Decrease the indentation level of the active buffer by one."""
    self._buffers[-1].dedent()

  def get_output(self) -> str:
    """Return the accumulated output of the active buffer as a single string."""
    return self._buffers[-1].get_output()

  def _next_temp_name(self, prefix: str = "_sp_tmp") -> str:
    """Generates a unique temporary identifier name for this transpiler
    instance.
    """
    counts = self.state.temp_name_counters
    n = counts.get(prefix, 0) + 1
    counts[prefix] = n
    return f"{prefix}_{n}"


  # ------------------------------------------------------------------
  # Declaration visitors
  # ------------------------------------------------------------------

  @abstractmethod
  def visit_EnumDeclNode(self, node: EnumDeclNode) -> None: ...

  @abstractmethod
  def visit_ImportStmtNode(self, node: ImportStmtNode) -> None: ...

  @abstractmethod
  def visit_ExportStmtNode(self, node: ExportStmtNode) -> None: ...

  @abstractmethod
  def visit_StructDeclNode(self, node: StructDeclNode) -> None: ...

  @abstractmethod
  def visit_StructFieldNode(self, node: StructFieldNode) -> None: ...

  @abstractmethod
  def visit_ImplMemberNode(self, node: ImplMemberNode) -> None: ...

  @abstractmethod
  def visit_TraitDeclNode(self, node: TraitDeclNode) -> None: ...

  @abstractmethod
  def visit_FuncDeclNode(self, node: FuncDeclNode) -> None: ...

  # ------------------------------------------------------------------
  # Statement visitors
  # ------------------------------------------------------------------

  @abstractmethod
  def visit_BlockNode(self, node: BlockNode) -> None: ...

  @abstractmethod
  def visit_VarDeclNode(self, node: VarDeclNode) -> None: ...

  @abstractmethod
  def visit_AssignmentNode(self, node: AssignmentNode) -> None: ...

  @abstractmethod
  def visit_ExprStmtNode(self, node: ExprStmtNode) -> None: ...

  @abstractmethod
  def visit_ReturnNode(self, node: ReturnNode) -> None: ...

  @abstractmethod
  def visit_YieldNode(self, node: YieldNode) -> None: ...

  @abstractmethod
  def visit_MatchExprNode(self, node: MatchExprNode) -> None: ...

  @abstractmethod
  def visit_EllipsisPatternNode(self, node: EllipsisPatternNode) -> None: ...

  @abstractmethod
  def visit_IfNode(self, node: IfNode) -> None: ...

  @abstractmethod
  def visit_WhileNode(self, node: WhileNode) -> None: ...

  @abstractmethod
  def visit_ForNode(self, node: ForNode) -> None: ...

  @abstractmethod
  def visit_BreakNode(self, node: BreakNode) -> None: ...

  @abstractmethod
  def visit_ContinueNode(self, node: ContinueNode) -> None: ...

  # ------------------------------------------------------------------
  # Expression visitors
  # ------------------------------------------------------------------

  @abstractmethod
  def visit_LiteralNode(self, node: LiteralNode) -> None: ...

  @abstractmethod
  def visit_InterpolatedStringNode(
    self, node: InterpolatedStringNode
  ) -> None: ...

  @abstractmethod
  def visit_IdentifierNode(self, node: IdentifierNode) -> None: ...

  @abstractmethod
  def visit_BinaryOpNode(self, node: BinaryOpNode) -> None: ...

  @abstractmethod
  def visit_TernaryExprNode(self, node: TernaryExprNode) -> None: ...

  @abstractmethod
  def visit_UnaryOpNode(self, node: UnaryOpNode) -> None: ...

  @abstractmethod
  def visit_CastExprNode(self, node: CastExprNode) -> None: ...

  @abstractmethod
  def visit_CallNode(self, node: CallNode) -> None: ...

  @abstractmethod
  def visit_MemberAccessNode(self, node: MemberAccessNode) -> None: ...

  @abstractmethod
  def visit_CloneNode(self, node: CloneNode) -> None: ...

  @abstractmethod
  def visit_MoveNode(self, node: MoveNode) -> None: ...

  @abstractmethod
  def visit_CopyNode(self, node: CopyNode) -> None: ...

  @abstractmethod
  def visit_LambdaNode(self, node: LambdaNode) -> None: ...

  @abstractmethod
  def visit_ArrayLiteralNode(self, node: ArrayLiteralNode) -> None: ...

  @abstractmethod
  def visit_MapLiteralNode(self, node: MapLiteralNode) -> None: ...

  @abstractmethod
  def visit_IndexExprNode(self, node: IndexExprNode) -> None: ...

  @abstractmethod
  def visit_StructInitializerNode(
    self, node: StructInitializerNode
  ) -> None: ...

  @abstractmethod
  def visit_GuardClauseNode(self, node: GuardClauseNode) -> None: ...

  @abstractmethod
  def visit_GuardStmtNode(self, node: GuardStmtNode) -> None: ...
