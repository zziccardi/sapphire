"""Abstract base class for all Sapphire transpiler backends.

Defines the visitor interface contract that every code-generation backend must
satisfy. Concrete subclasses that omit any `@abstractmethod` raise `TypeError`
at class definition time via `BaseTranspiler.__init_subclass__`, making backend
divergence impossible to miss.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from sapphire.code_gen.emitter_state import (
  BranchFrame,
  EmitterState,
  FunctionFrame,
  OutputBuffer,
)
from sapphire.parser.ast import (
  ArgumentNode,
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
    for t in func_node.return_types:
      if isinstance(t, BasicTypeNode) and t.name == "Coroutine":
        return True
  elif isinstance(func_node, LambdaNode):
    if (
      isinstance(func_node.return_type, BasicTypeNode)
      and func_node.return_type.name == "Coroutine"
    ):
      return True
  return False


def extract_type_name(t_node: ASTNode | None) -> str | None:
  """Extracts the base type name from a TypeNode."""
  if t_node is None:
    return None
  if isinstance(t_node, OptionalTypeNode):
    return extract_type_name(t_node.base_type)
  if isinstance(t_node, BasicTypeNode):
    return t_node.name
  return None


def get_return_type_names(func_node: ASTNode) -> list[str]:
  """Extracts all return type names from a FuncDeclNode."""
  res: list[str] = []
  if isinstance(func_node, (FuncDeclNode, TraitMemberNode, FunctionTypeNode)):
    for t in func_node.return_types:
      name = extract_type_name(t)
      if name:
        res.append(name)
  elif isinstance(func_node, LambdaNode) and func_node.return_type:
    name = extract_type_name(func_node.return_type)
    if name:
      res.append(name)
  return res


class BaseTranspiler(ABC):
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
  def structs_with_destructor(self) -> set[str]:
    return self.state.structs_with_destructor

  @structs_with_destructor.setter
  def structs_with_destructor(self, value: set[str]) -> None:
    self.state.structs_with_destructor = value

  @property
  def proto_structs(self) -> set[str]:
    return self.state.proto_structs

  @proto_structs.setter
  def proto_structs(self, value: set[str]) -> None:
    self.state.proto_structs = value

  @property
  def struct_destructible_fields(self) -> dict[str, list[str]]:
    return self.state.struct_destructible_fields

  @struct_destructible_fields.setter
  def struct_destructible_fields(self, value: dict[str, list[str]]) -> None:
    self.state.struct_destructible_fields = value

  @property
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
    try:
      yield
    finally:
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

  def _call_has_var_param_slots(self, node: CallNode) -> bool:
    """Returns True if *node* passes at least one boxed `var` parameter."""
    call_res = self.get_call_resolution(node)
    return bool(call_res and call_res.var_param_slots)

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
      if getattr(p, "is_mutable", False):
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

  def _type_needs_destructor(
    self, type_obj: Any, _seen: set[str] | None = None
  ) -> str | None:
    """Returns the destructible type name if *type_obj* requires deterministic
    teardown.
    """
    if type_obj is None:
      return None
    from sapphire.semantics.types import (
      ArenaType,
      OptionalType,
      RefType,
      SharedRefType,
      StructType,
    )

    if isinstance(type_obj, OptionalType):
      return self._type_needs_destructor(type_obj.base_type, _seen)
    if isinstance(type_obj, ArenaType):
      return "Arena"
    if isinstance(type_obj, RefType):
      return "Ref"
    if isinstance(type_obj, SharedRefType):
      return "SharedRef"
    if isinstance(type_obj, StructType):
      if type_obj.is_prototype:
        return None
      if type_obj.name in self.structs_with_destructor:
        return type_obj.name
      if type_obj.has_any_destructor():
        return type_obj.name
      seen = set() if _seen is None else set(_seen)
      if type_obj.name in seen:
        return None
      seen.add(type_obj.name)
      for field in type_obj.fields.values():
        if self._type_needs_destructor(field.field_type, seen):
          return type_obj.name
    return None

  def _expr_destructible_struct(
    self, expr: Any, return_index: int = 0
  ) -> str | None:
    """Determines if *expr* evaluates to a destructible type (RAII struct,
    Arena,
    Ref, SharedRef).
    """
    if expr is None:
      return None
    inferred = self.get_inferred_type(expr)
    if inferred is not None:
      from sapphire.semantics.types import MultiReturnType

      if isinstance(inferred, MultiReturnType):
        if return_index < len(inferred.types):
          inferred = inferred.types[return_index]
        else:
          return None
      return self._type_needs_destructor(inferred)

    if isinstance(expr, StructInitializerNode):
      if expr.struct_name in self.structs_with_destructor:
        return expr.struct_name
    elif isinstance(expr, CallNode):
      if isinstance(expr.callee, IdentifierNode):
        if expr.callee.name in self.structs_with_destructor:
          return expr.callee.name
        if expr.callee.name in self.func_return_types:
          rets = self.func_return_types[expr.callee.name]
          if (
            return_index < len(rets)
            and rets[return_index] in self.structs_with_destructor
          ):
            return rets[return_index]
      elif isinstance(expr.callee, MemberAccessNode):
        m_res = self.get_member_resolution(expr.callee)
        if m_res is not None and (
          m_res.is_shared_ref_share or m_res.is_weak_ref_upgrade
        ):
          return "SharedRef"
        m_name = expr.callee.member
        recv_struct = None
        if isinstance(expr.callee.receiver, IdentifierNode):
          rm = self._mangle_name(expr.callee.receiver.name)
          recv_struct = self.variable_types.get(rm) or self.variable_types.get(
            expr.callee.receiver.name
          )
        rets = (
          self.method_return_types.get((recv_struct, m_name))
          if recv_struct
          else None
        )
        if (
          rets
          and return_index < len(rets)
          and rets[return_index] in self.structs_with_destructor
        ):
          return rets[return_index]
    elif isinstance(expr, CopyNode):
      return self._expr_destructible_struct(
        expr.expr, return_index=return_index
      )
    elif isinstance(expr, (IdentifierNode, MoveNode)):
      m_name = self._mangle_name(expr.name)
      if m_name in self.variable_types:
        st = self.variable_types[m_name]
        if st in self.structs_with_destructor:
          return st
      if expr.name in self.variable_types:
        st = self.variable_types[expr.name]
        if st in self.structs_with_destructor:
          return st
    elif isinstance(expr, TernaryExprNode):
      return self._expr_destructible_struct(
        expr.true_expr, return_index=return_index
      ) or self._expr_destructible_struct(
        expr.false_expr, return_index=return_index
      )
    elif isinstance(expr, MatchExprNode):
      for case in expr.cases:
        if isinstance(case.body, BlockNode):
          for stmt in case.body.statements:
            if isinstance(stmt, YieldNode):
              y_exprs = stmt.expressions
              if return_index < len(y_exprs):
                st = self._expr_destructible_struct(y_exprs[return_index])
                if st:
                  return st
        else:
          st = self._expr_destructible_struct(
            case.body, return_index=return_index
          )
          if st:
            return st
    return None

  def _is_owned_unwrap_expr(self, expr: Any) -> bool:
    """Returns True if an optional unwrap expression owns the unwrapped value.
    """
    if isinstance(expr, MoveNode):
      return True
    if isinstance(expr, (IdentifierNode, MemberAccessNode, IndexExprNode)):
      return False
    # Array.get(...) and Map.get(...) return borrowed views into the container,
    # never owned values to be destroyed at the end of an `if let`/`if var`
    # block.
    if (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and expr.callee.member == "get"
    ):
      m_res = self.get_member_resolution(expr.callee)
      if m_res is not None and (m_res.is_array_method or m_res.is_map_method):
        return False
    return True

  def _register_binding_destructibles(
    self,
    binding_expr: Any,
    let_names: list[str],
    then_block: Any,
    is_unwrap: bool,
  ) -> list[str]:
    """Registers destructible struct bindings on *then_block* if owned."""
    st_name = self._expr_destructible_struct(binding_expr)
    if not st_name:
      return []
    if is_unwrap and not self._is_owned_unwrap_expr(binding_expr):
      return []
    block_list = self._block_destructibles.setdefault(then_block, [])
    for name in let_names:
      self.variable_types[name] = st_name
      block_list.append(name)
    return list(let_names)

  def _is_active_destructible_var(self, m_name: str) -> bool:
    """Returns True if *m_name* is tracked in an active destructor stack frame.
    """
    return any(m_name in frame for frame in self.destructor_stack)

  def _is_destructible_var_param(self, target: IdentifierNode) -> bool:
    """Returns True if *target* is a boxed `var` param holding an RAII type."""
    if target.name not in self._var_param_boxes:
      return False
    from sapphire.semantics.types import (
      ArenaType,
      OptionalType,
      RefType,
      SharedRefType,
      StructType,
    )

    t = self.get_inferred_type(target)
    while isinstance(t, OptionalType):
      t = t.base_type
    if isinstance(t, (ArenaType, RefType, SharedRefType)):
      return True
    if isinstance(t, StructType):
      return t.name in self.structs_with_destructor
    return False

  def _record_move(self, m_name: str) -> None:
    """Tracks unconditional vs conditional move of *m_name* for RAII drop flags.
    """
    branch_depth = self._branch_depth
    decl_depth = self._var_branch_depth.get(m_name, branch_depth)
    if decl_depth < branch_depth:
      if m_name not in self._pending_null_vars:
        self._pending_null_vars.append(m_name)
    else:
      self.moved_vars.add(m_name)
      # Also emit nulling on unconditional moves of tracked destructible vars
      # so a subsequent conditional reassignment cannot leave an aliased live
      # handle.
      if (
        self._is_active_destructible_var(m_name)
        and m_name not in self._pending_unconditional_null_vars
      ):
        self._pending_unconditional_null_vars.append(m_name)

  def _is_struct_constructor_call(self, node: CallNode) -> bool:
    """Returns True if *node* invokes a struct constructor (which takes
    ownership
    of args).
    """
    c_res = self.get_call_resolution(node)
    if c_res is not None and c_res.is_struct_constructor:
      return True
    if isinstance(node.callee, IdentifierNode):
      name = node.callee.name
      if name in self.known_structs or name in self.struct_parent_names:
        return True
    return False

  def _record_consumed_call_moves(self, args: list[Any]) -> None:
    """Schedules deterministic teardown for destructible vars moved into
    borrowed
    calls.
    """
    pending_del = self._pending_destroy_moved_vars
    for arg in args:
      expr = arg.expr if isinstance(arg, ArgumentNode) else arg
      if isinstance(expr, MoveNode):
        m_name = self._resolve_var_name(expr.name)
        if (
          self._is_active_destructible_var(m_name) and m_name not in pending_del
        ):
          pending_del.append(m_name)

  def _drain_pending_destroy_moved_vars(
    self, exclude: set[str] | None = None
  ) -> None:
    """Emits destructors for destructible vars moved into borrowed calls."""
    if not self._pending_destroy_moved_vars:
      return
    for var_name in list(self._pending_destroy_moved_vars):
      if not exclude or var_name not in exclude:
        self.newline()
        self._emit_destructor_call(var_name)
    self._pending_destroy_moved_vars.clear()

  def _drain_pending_null_vars(
    self,
    null_literal: str,
    exclude: set[str] | None = None,
  ) -> None:
    """Emits post-statement teardown & drop-flag clearing (`v = None` / `v =
    nil`)
    for moved vars.
    """
    self._drain_pending_destroy_moved_vars(exclude=exclude)
    for pending in (
      self._pending_null_vars,
      self._pending_unconditional_null_vars,
    ):
      if not pending:
        continue
      for var_name in list(pending):
        if not exclude or var_name not in exclude:
          self.newline()
          self.emit(f"{var_name} = {null_literal}")
      pending.clear()

  def _visit_in_branch(self, node: ASTNode | None) -> None:
    """Visits *node* inside a conditional branch depth for move drop-flag
    tracking.
    """
    if node is None:
      return
    self._branch_depth += 1
    try:
      self.visit(node)
    finally:
      self._branch_depth -= 1

  def _emit_destructor_call(self, var_name: str) -> None:
    """Emits the teardown statement for a single destructible variable."""
    self.emit(f"_sapphire_del({var_name})")

  def _emit_loop_destructors(self) -> None:
    """Emits destructors for variables in the active loop scopes."""
    if self.loop_destructor_depth:
      loop_depth = self.loop_destructor_depth[-1]
      for frame in reversed(self.destructor_stack[loop_depth:]):
        for var_name in reversed(frame):
          if var_name not in self.moved_vars:
            self.newline()
            self._emit_destructor_call(var_name)

  def _collect_struct_metadata(
    self, program: ProgramNode, track_known_structs: bool = False
  ) -> None:
    """Collects struct methods, traits, return types, and destructors from
    program
    declarations.
    """
    if self.semantic_context is None and program.semantic_context is not None:
      self.semantic_context = program.semantic_context
    self.struct_default_trait_methods: dict[str, list[Any]] = {}
    for decl in program.declarations:
      if (
        isinstance(
          decl, (StructDeclNode, FuncDeclNode, ImplBlockNode, TraitDeclNode)
        )
        and decl.type_params
      ):
        continue
      if track_known_structs and isinstance(decl, StructDeclNode):
        self.known_structs.add(decl.name)
      elif isinstance(decl, ImplBlockNode):
        if decl.struct_name not in self.struct_methods:
          self.struct_methods[decl.struct_name] = []
        self.struct_methods[decl.struct_name].extend(decl.members)
        if decl.trait_name:
          if decl.struct_name not in self.struct_traits:
            self.struct_traits[decl.struct_name] = set()
          self.struct_traits[decl.struct_name].add(decl.trait_name)
        for m in decl.members:
          ret_names = get_return_type_names(m.func_decl)
          if ret_names:
            self.method_return_types[(decl.struct_name, m.func_decl.name)] = (
              ret_names
            )
        default_bindings = self.get_default_trait_members(decl)
        if default_bindings:
          self.struct_default_trait_methods.setdefault(
            decl.struct_name, []
          ).extend(default_bindings)
          for _trait_ref, m_name, _modifier, trait_member in default_bindings:
            ret_names = get_return_type_names(trait_member)
            if ret_names:
              self.method_return_types[(decl.struct_name, m_name)] = ret_names
      elif isinstance(decl, FuncDeclNode):
        ret_names = get_return_type_names(decl)
        if ret_names:
          self.func_return_types[decl.name] = ret_names

    self.proto_structs = set()
    self.struct_destructible_fields = {}
    self.struct_parent_names = {}
    self.structs_with_destructor = {"Arena", "Ref", "SharedRef"}
    self._struct_decl_map: dict[str, StructDeclNode] = {}
    self._local_parent_names: set[str] = set()
    self._multi_parent_bases: set[str] = set()
    self._exported_symbols: set[str] = set()
    self._has_export_stmt: bool = False
    self._known_enums: set[str] = set()
    self._flat_value_structs: set[str] = set()
    self._diamond_destructible_structs: set[str] = set()

    export_block = program.export_block
    if export_block is not None:
      self._has_export_stmt = True
      for spec in export_block.specifiers:
        self._exported_symbols.add(spec.symbol)

    for decl in program.declarations:
      if isinstance(decl, ExportStmtNode):
        self._has_export_stmt = True
        for spec in decl.specifiers:
          self._exported_symbols.add(spec.symbol)
      elif isinstance(decl, EnumDeclNode):
        self._known_enums.add(decl.name)
      elif isinstance(decl, StructDeclNode) and not decl.type_params:
        if decl.is_prototype:
          self.proto_structs.add(decl.name)
        p_names = list(decl.parent_names or [])
        self.struct_parent_names[decl.name] = p_names
        self._struct_decl_map[decl.name] = decl
        for p in p_names:
          self._local_parent_names.add(p)

    def _mark_multi_ancestors(name: str) -> None:
      if name in self._multi_parent_bases:
        return
      self._multi_parent_bases.add(name)
      for gp in self.struct_parent_names.get(name, []):
        _mark_multi_ancestors(gp)

    for decl in program.declarations:
      if isinstance(decl, StructDeclNode) and not decl.type_params:
        p_names = decl.parent_names or []
        if len(p_names) > 1:
          for p in p_names:
            _mark_multi_ancestors(p)

    self.structs_with_custom_copy = set()
    for s_name, members in self.struct_methods.items():
      if s_name in self.proto_structs:
        continue
      for m in members:
        f_decl = m.func_decl
        if f_decl.name == "__del__":
          self.structs_with_destructor.add(s_name)
        elif f_decl.name == "__copy__":
          self.structs_with_custom_copy.add(s_name)

    # Also seed structs_with_destructor with imported destructible structs
    # referenced by local struct fields or parent classes via SemanticContext.
    if self.semantic_context is not None:
      from sapphire.semantics.types import StructType

      for decl in program.declarations:
        if isinstance(decl, StructDeclNode) and not decl.is_prototype:
          st = self.semantic_context.node_types.get(decl)
          if isinstance(st, StructType):
            for p_st in st.parent_types:
              if isinstance(p_st, StructType) and self._type_needs_destructor(
                p_st
              ):
                self.structs_with_destructor.add(p_st.name)
                for p_name in decl.parent_names or []:
                  if p_name == p_st.name or p_name.endswith(f".{p_st.name}"):
                    self.structs_with_destructor.add(p_name)
            for f_node in decl.fields:
              if f_node.is_static:
                continue
              f_obj = st.fields.get(f_node.name)
              if f_obj is not None and self._type_needs_destructor(
                f_obj.field_type
              ):
                t_name = extract_type_name(f_node.field_type)
                if t_name:
                  self.structs_with_destructor.add(t_name)

    changed = True
    while changed:
      changed = False
      for decl in program.declarations:
        if isinstance(decl, StructDeclNode) and not decl.is_prototype:
          destructible_fields = [
            f.name
            for f in decl.fields
            if not f.is_static
            and extract_type_name(f.field_type) in self.structs_with_destructor
          ]
          self.struct_destructible_fields[decl.name] = destructible_fields
          if decl.name not in self.structs_with_destructor and (
            destructible_fields
            or any(
              p in self.structs_with_destructor
              for p in (decl.parent_names or [])
            )
          ):
            self.structs_with_destructor.add(decl.name)
            changed = True

    def _mark_diamond_ancestors(name: str) -> None:
      if name in self._diamond_destructible_structs:
        return
      if name in self.structs_with_destructor:
        self._diamond_destructible_structs.add(name)
      for gp in self.struct_parent_names.get(name, []):
        _mark_diamond_ancestors(gp)

    for decl in program.declarations:
      if isinstance(decl, StructDeclNode) and not decl.type_params:
        if decl.name not in self.structs_with_destructor:
          continue
        p_names = decl.parent_names or []
        has_ext_parent = any(p not in self._struct_decl_map for p in p_names)
        if (
          len(p_names) > 1
          or decl.name in self._multi_parent_bases
          or has_ext_parent
          or decl.name in self._exported_symbols
        ):
          _mark_diamond_ancestors(decl.name)

    imm_type_names = (
      {"int", "float", "bool", "String", "Arena", "Ref", "SharedRef", "WeakRef"}
      | self._known_enums
      | self.proto_structs
      | self.structs_with_destructor
    )

    def _is_flat_field_type_node(t_node: Any) -> bool:
      if isinstance(t_node, OptionalTypeNode):
        return _is_flat_field_type_node(t_node.base_type)
      if isinstance(t_node, BasicTypeNode):
        return t_node.name in imm_type_names
      return False

    for decl in program.declarations:
      if (
        isinstance(decl, StructDeclNode)
        and not decl.type_params
        and not decl.is_prototype
        and decl.name not in self.structs_with_destructor
        and decl.name not in self.structs_with_custom_copy
      ):
        flat_fields, all_local = self._get_flattened_struct_fields(decl)
        if all_local and all(
          _is_flat_field_type_node(f.field_type) for f in flat_fields
        ):
          self._flat_value_structs.add(decl.name)

  def _is_immutable_value_type(self, typ: Any) -> bool:
    """Returns True if values of semantic type *typ* need no deep copy."""
    from sapphire.semantics.types import (
      ArenaType,
      CoroutineType,
      EnumType,
      FunctionType,
      NoneType,
      OptionalType,
      PrimitiveType,
      RangeType,
      RefType,
      SharedRefType,
      StructType,
      WeakRefType,
    )

    if typ is None:
      return False
    if isinstance(typ, OptionalType):
      typ = typ.base_type
    if isinstance(
      typ,
      (
        PrimitiveType,
        NoneType,
        EnumType,
        FunctionType,
        ArenaType,
        RefType,
        SharedRefType,
        WeakRefType,
        CoroutineType,
        RangeType,
      ),
    ):
      return True
    if isinstance(typ, StructType):
      if typ.is_prototype:
        return True
      if self._type_needs_destructor(typ):
        return True
    return False

  def _classify_value_copy(self, expr: Any) -> tuple[str, Any]:
    """Classifies the value-copy strategy for *expr*.

    Returns `(kind, unwrapped_type)` where `kind` is one of:
    `"NONE"`, `"SHALLOW_ARRAY"`, `"SHALLOW_MAP"`, `"FLAT_STRUCT"`, `"DEEP"`.
    """
    from sapphire.semantics.types import (
      ArrayType,
      MapType,
      OptionalType,
      StructType,
    )

    if expr is None or self.is_implicit_move(expr):
      return "NONE", None
    if isinstance(
      expr,
      (
        LiteralNode,
        InterpolatedStringNode,
        ArrayLiteralNode,
        MapLiteralNode,
        StructInitializerNode,
        MoveNode,
        CopyNode,
        CloneNode,
        LambdaNode,
        BinaryOpNode,
        UnaryOpNode,
        CastExprNode,
      ),
    ):
      return "NONE", None
    if isinstance(expr, CallNode):
      m_res = self.get_member_resolution(expr.callee)
      if not (
        isinstance(expr.callee, MemberAccessNode)
        and expr.callee.member == "get"
        and m_res is not None
        and (m_res.is_array_method or m_res.is_map_method)
      ):
        return "NONE", None
    inferred = self.get_inferred_type(expr)
    if inferred is None:
      return "NONE", None
    is_opt = isinstance(inferred, OptionalType)
    t = inferred
    while isinstance(t, OptionalType):
      t = t.base_type
    if isinstance(t, ArrayType):
      if self._is_immutable_value_type(t.element_type):
        return ("DEEP" if is_opt else "SHALLOW_ARRAY"), t
      return "DEEP", t
    if isinstance(t, MapType):
      if self._is_immutable_value_type(t.value_type):
        return ("DEEP" if is_opt else "SHALLOW_MAP"), t
      return "DEEP", t
    if isinstance(t, StructType):
      if isinstance(expr, IdentifierNode) and (
        expr.name in self._struct_decl_map or expr.name in self.known_structs
      ):
        return "NONE", t
      if t.is_prototype:
        return "NONE", t
      if self._type_needs_destructor(t):
        return "NONE", t
      if not is_opt and t.name in self._flat_value_structs:
        return "FLAT_STRUCT", t
      return "DEEP", t
    return "NONE", None

  def _get_flattened_struct_fields(
    self, node: StructDeclNode
  ) -> tuple[list[StructFieldNode], bool]:
    """Returns `(fields, all_parents_local)` in StructLayoutPass order.

    Parent fields are collected recursively in declaration order before own
    non-static fields. `all_parents_local` is False if any ancestor struct is
    imported from an external module (absent from `_struct_decl_map`).
    """
    result: list[StructFieldNode] = []
    seen: set[str] = set()
    all_local = True
    visited_structs: set[str] = set()

    def _collect(s_node: StructDeclNode) -> None:
      nonlocal all_local
      if s_node.name in visited_structs:
        return
      visited_structs.add(s_node.name)
      for p_name in s_node.parent_names or []:
        p_decl = self._struct_decl_map.get(p_name)
        if p_decl is None:
          all_local = False
        else:
          _collect(p_decl)
      for f in s_node.fields:
        if f.is_static:
          continue
        if f.name not in seen:
          seen.add(f.name)
          result.append(f)

    _collect(node)
    return result, all_local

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
