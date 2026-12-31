"""Shared mutable code-generation state and scoped output buffers.

Provides `EmitterState` (a typed container for all state shared between
`PythonTranspiler` and `LuaTranspiler`) and `OutputBuffer` (a stackable text
buffer used to capture sub-expression output without instantiating cloned
transpilers).
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class OutputBuffer:
  """Accumulates emitted source code chunks and tracks indentation level."""

  chunks: list[str] = field(default_factory=list)
  indent_level: int = 0

  def emit(self, text: str) -> None:
    """Appends *text* to this output buffer."""
    self.chunks.append(text)

  def indent(self) -> None:
    """Increases the indentation level by one."""
    self.indent_level += 1

  def dedent(self) -> None:
    """Decreases the indentation level by one (clamped at 0)."""
    if self.indent_level > 0:
      self.indent_level -= 1

  def get_output(self) -> str:
    """Returns the concatenated contents of this buffer."""
    return "".join(self.chunks)


@dataclass(slots=True)
class EmitterState:
  """Shared mutable state for Sapphire transpiler backends."""

  test_mode: bool = False
  use_runtime_module: bool = False

  # Struct, method, and RAII metadata collected from the AST
  struct_methods: dict[str, list[Any]] = field(default_factory=dict)
  structs_with_destructor: set[str] = field(
    default_factory=lambda: {"Arena", "Ref", "SharedRef"}
  )
  proto_structs: set[str] = field(default_factory=set)
  struct_destructible_fields: dict[str, list[str]] = field(default_factory=dict)
  struct_parent_names: dict[str, list[str]] = field(default_factory=dict)

  # Destructor, move, and branch tracking
  destructor_stack: list[list[str]] = field(default_factory=list)
  loop_destructor_depth: list[int] = field(default_factory=list)
  moved_vars: set[str] = field(default_factory=set)
  branch_depth: int = 0
  var_branch_depth: dict[str, int] = field(default_factory=dict)
  pending_null_vars: list[str] = field(default_factory=list)
  pending_unconditional_null_vars: list[str] = field(default_factory=list)
  pending_destroy_moved_vars: list[str] = field(default_factory=list)

  # Type & identifier resolution tables
  func_return_types: dict[str, Any] = field(default_factory=dict)
  method_return_types: dict[Any, Any] = field(default_factory=dict)
  variable_types: dict[str, str] = field(default_factory=dict)
  identifier_map: dict[str, str] = field(default_factory=dict)

  # Expression lifting & temporary naming
  lifted_matches: dict[int, str] = field(default_factory=dict)
  lifted_short_circuits: dict[int, str] = field(default_factory=dict)
  lifted_multi_calls: dict[int, tuple[str, int]] = field(default_factory=dict)
  forced_non_optional_members: set[int] = field(default_factory=set)
  temp_name_counters: dict[str, int] = field(default_factory=dict)

  # Boxed `var` parameters (`param_name -> mangled_box_var`).
  # Rationale: Lowering `var` parameters via 1-element mutable boxes (`[val]`
  # in Python, `{val}` in Lua) instead of rewriting return tuples preserves
  # exact return shapes (void, single, and multiple returns), requires zero
  # rewriting of early `return` statements, works uniformly across first-class
  # functions/closures/trait methods because `FunctionType.param_mutabilities`
  # is invariant, and lets forwarded `var` arguments pass the box directly.
  var_param_boxes: dict[str, str] = field(default_factory=dict)

  # Active match & unwrap writeback context
  current_match_target: str | None = None
  current_match_node: Any = None
  current_match_done_flag: str | None = None
  match_loop_depth: int = 0
  unwrap_writebacks: dict[str, Any] = field(default_factory=dict)
  in_del_repeat: bool = False


@dataclass(slots=True)
class BranchFrame:
  """Snapshot of per-branch emitter state restored on branch exit."""

  lifted_short_circuits: dict[int, str]
  lifted_matches: dict[int, str]
  lifted_multi_calls: dict[int, tuple[str, int]]
  identifier_map: dict[str, str]
  var_param_boxes: dict[str, str]

  @classmethod
  def capture(cls, state: EmitterState) -> "BranchFrame":
    return cls(
      lifted_short_circuits=dict(state.lifted_short_circuits),
      lifted_matches=dict(state.lifted_matches),
      lifted_multi_calls=dict(state.lifted_multi_calls),
      identifier_map=dict(state.identifier_map),
      var_param_boxes=dict(state.var_param_boxes),
    )

  def restore(self, state: EmitterState) -> None:
    state.lifted_short_circuits = self.lifted_short_circuits
    state.lifted_matches = self.lifted_matches
    state.lifted_multi_calls = self.lifted_multi_calls
    state.identifier_map = self.identifier_map
    state.var_param_boxes = self.var_param_boxes


@dataclass(slots=True)
class FunctionFrame:
  """Snapshot of per-function emitter state restored after nested functions."""

  destructor_stack: list[list[str]]
  loop_destructor_depth: list[int]
  moved_vars: set[str]
  var_branch_depth: dict[str, int]
  pending_null_vars: list[str]
  pending_unconditional_null_vars: list[str]
  pending_destroy_moved_vars: list[str]
  branch_depth: int
  current_match_target: str | None
  current_match_node: Any
  current_match_done_flag: str | None
  match_loop_depth: int
  unwrap_writebacks: dict[str, Any]
  lifted_short_circuits: dict[int, str]
  lifted_matches: dict[int, str]
  lifted_multi_calls: dict[int, tuple[str, int]]
  identifier_map: dict[str, str]
  var_param_boxes: dict[str, str]
  in_del_repeat: bool

  @classmethod
  def capture(cls, state: EmitterState) -> "FunctionFrame":
    return cls(
      destructor_stack=state.destructor_stack,
      loop_destructor_depth=state.loop_destructor_depth,
      moved_vars=state.moved_vars,
      var_branch_depth=state.var_branch_depth,
      pending_null_vars=state.pending_null_vars,
      pending_unconditional_null_vars=state.pending_unconditional_null_vars,
      pending_destroy_moved_vars=state.pending_destroy_moved_vars,
      branch_depth=state.branch_depth,
      current_match_target=state.current_match_target,
      current_match_node=state.current_match_node,
      current_match_done_flag=state.current_match_done_flag,
      match_loop_depth=state.match_loop_depth,
      unwrap_writebacks=state.unwrap_writebacks,
      lifted_short_circuits=dict(state.lifted_short_circuits),
      lifted_matches=dict(state.lifted_matches),
      lifted_multi_calls=dict(state.lifted_multi_calls),
      identifier_map=dict(state.identifier_map),
      var_param_boxes=dict(state.var_param_boxes),
      in_del_repeat=state.in_del_repeat,
    )

  def reset_for_nested(self, state: EmitterState) -> None:
    state.destructor_stack = []
    state.loop_destructor_depth = []
    state.moved_vars = set()
    state.var_branch_depth = {}
    state.pending_null_vars = []
    state.pending_unconditional_null_vars = []
    state.pending_destroy_moved_vars = []
    state.branch_depth = 0
    state.current_match_target = None
    state.current_match_node = None
    state.current_match_done_flag = None
    state.match_loop_depth = 0
    state.unwrap_writebacks = {}
    state.in_del_repeat = False

  def restore(self, state: EmitterState) -> None:
    state.destructor_stack = self.destructor_stack
    state.loop_destructor_depth = self.loop_destructor_depth
    state.moved_vars = self.moved_vars
    state.var_branch_depth = self.var_branch_depth
    state.pending_null_vars = self.pending_null_vars
    state.pending_unconditional_null_vars = (
      self.pending_unconditional_null_vars
    )
    state.pending_destroy_moved_vars = self.pending_destroy_moved_vars
    state.branch_depth = self.branch_depth
    state.current_match_target = self.current_match_target
    state.current_match_node = self.current_match_node
    state.current_match_done_flag = self.current_match_done_flag
    state.match_loop_depth = self.match_loop_depth
    state.unwrap_writebacks = self.unwrap_writebacks
    state.lifted_short_circuits = self.lifted_short_circuits
    state.lifted_matches = self.lifted_matches
    state.lifted_multi_calls = self.lifted_multi_calls
    state.identifier_map = self.identifier_map
    state.var_param_boxes = self.var_param_boxes
    state.in_del_repeat = self.in_del_repeat
