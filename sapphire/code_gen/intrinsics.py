"""Intrinsic method and standard library dispatch table for code generators.

Provides table-driven code emission for Sapphire built-in primitives and
standard data structures (String, Array, Map, Range, and Enum) across Python
and Lua backends.
"""

from collections.abc import Callable
from typing import Any, ClassVar

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  IdentifierNode,
  LambdaNode,
  LiteralNode,
  MemberAccessNode,
)

BUILTIN_MODULES = (
  "std.testing",
  "std.math",
  "std.os",
  "std.fs",
  "std.time",
  "std.utf8",
)

# Canonical parameter order for multi-argument intrinsics that accept named
# arguments. Used by `IntrinsicRegistry.needs_eval_order_lift` so Lua only
# hoists `local` temporaries when arguments are actually reordered relative to
# emitted argument order.
_INTRINSIC_PARAM_ORDER: dict[tuple[str, str], tuple[str, ...]] = {
  ("global", "range"): ("start", "stop", "step"),
  ("global", "assert"): ("cond", "msg"),
  ("String", "slice"): ("start", "end"),
  ("String", "find"): ("sub", "start", "reverse"),
  ("Array", "map"): ("fn", "in_place"),
  ("Array", "filter"): ("fn", "in_place"),
  ("Array", "reduce"): ("initial", "fn", "reverse"),
  ("Array", "slice"): ("start", "end"),
  ("Array", "sort"): ("by", "reverse", "in_place"),
  ("Array", "insert"): ("index", "element"),
  ("Array", "swap"): ("i", "j"),
  ("Map", "insert"): ("key", "value"),
  ("Map", "get_or_insert"): ("key", "default"),
}


def is_builtin_module(import_path: str) -> bool:
  """Returns True if the given import path belongs to Sapphire's built-in
  modules.
  """
  return any(
    import_path == mod or import_path.startswith(mod + ".")
    for mod in BUILTIN_MODULES
  )


def _is_trivial_expr(
  expr: Any, lifted_exprs: dict[int, str] | None = None
) -> bool:
  """Returns True if *expr* has no observable evaluation-order side effects."""
  if isinstance(expr, (LiteralNode, IdentifierNode, LambdaNode)):
    return True
  return lifted_exprs is not None and id(expr) in lifted_exprs


def _member_receiver(node: CallNode) -> ASTNode:
  """Returns the receiver expression of a member-call intrinsic."""
  assert isinstance(node.callee, MemberAccessNode)
  return node.callee.receiver


def emit_in_call_order(
  target: str,
  transpiler: Any,
  node: CallNode,
  canonical_exprs: list[Any],
  emit_fn: Callable[[list[Any]], None],
) -> None:
  """Emits an intrinsic call while preserving left-to-right source evaluation
  order.

  On Lua, `LuaMatchLiftingMixin._lift_reordered_named_call_args` hoists the
  receiver and arguments into straight-line `local` temporaries ahead of time
  so hot loops never allocate an inline closure (`FNEW` NYI in LuaJIT 2.1).
  On Python, when named arguments reorder non-trivial expressions relative to
  canonical parameter order, binds the receiver and arguments in source order
  via a lambda without mutating the AST or `SemanticContext`.
  """
  source_exprs = [arg.expr for arg in node.arguments]
  source_pos = {id(expr): idx for idx, expr in enumerate(source_exprs)}
  emitted_positions = [
    source_pos[id(e)]
    for e in canonical_exprs
    if e is not None and id(e) in source_pos
  ]
  is_reordered = any(
    emitted_positions[i] > emitted_positions[i + 1]
    for i in range(len(emitted_positions) - 1)
  )
  lifted_exprs = getattr(transpiler, "_lifted_short_circuits", None)
  if not is_reordered or not any(
    not _is_trivial_expr(e, lifted_exprs) for e in source_exprs
  ):
    emit_fn(canonical_exprs)
    return

  if target != "python":
    emit_fn(canonical_exprs)
    return

  params: list[str] = []
  source_vals: list[Any] = []
  overrides: dict[int, str] = {}
  callee = node.callee if isinstance(node.callee, MemberAccessNode) else None

  if callee is not None:
    recv_tmp = transpiler._next_temp_name("_ir")
    overrides[id(callee.receiver)] = recv_tmp
    params.append(recv_tmp)
    source_vals.append(callee.receiver)

  for expr in source_exprs:
    if isinstance(expr, LiteralNode):
      continue
    arg_tmp = transpiler._next_temp_name("_ia")
    overrides[id(expr)] = arg_tmp
    params.append(arg_tmp)
    source_vals.append(expr)

  transpiler.emit(f"((lambda {', '.join(params)}: ")
  with transpiler.scoped_lifted_exprs(overrides):
    emit_fn(canonical_exprs)
  transpiler.emit(")(")
  for idx, val in enumerate(source_vals):
    if idx > 0:
      transpiler.emit(", ")
    transpiler.visit(val)
  transpiler.emit("))")


class IntrinsicRegistry:
  """Registry for target-specific code generation emitters for intrinsic
  operations.
  """

  _handlers: ClassVar[
    dict[tuple[str, str, str], Callable[[Any, CallNode], None]]
  ] = {}

  @classmethod
  def register(cls, category: str, method: str, target: str):
    """Decorator to register a code generation handler for (category, method,
    target).
    """

    def decorator(fn: Callable[[Any, CallNode], None]):
      cls._handlers[(category, method, target)] = fn
      return fn

    return decorator

  @classmethod
  def _classify_call(
    cls, transpiler: Any, node: CallNode
  ) -> tuple[str, str] | None:
    """Returns `(category, method)` for an intrinsic *node*, or None."""
    category = None
    method = None

    if isinstance(node.callee, IdentifierNode) and node.callee.name in (
      "range",
      "assert",
    ):
      category = "global"
      method = node.callee.name
    elif isinstance(node.callee, MemberAccessNode):
      m_res = transpiler.get_member_resolution(node.callee)
      if m_res is not None:
        if m_res.is_string_from:
          category = "String"
          method = "from"
        elif m_res.is_enum_from:
          category = "Enum"
          method = "from"
        elif m_res.is_string_method:
          category = "String"
          method = node.callee.member
        elif m_res.is_array_method:
          category = "Array"
          method = m_res.array_method
        elif m_res.is_map_method:
          category = "Map"
          method = m_res.map_method

    if category and method:
      return (category, method)
    return None

  @classmethod
  def _resolve_handler(
    cls, target: str, transpiler: Any, node: CallNode
  ) -> Callable[[Any, CallNode], None] | None:
    """Resolves the registered intrinsic emitter for *node*, or None."""
    key = cls._classify_call(transpiler, node)
    if key is None:
      return None
    return cls._handlers.get((key[0], key[1], target))

  @classmethod
  def has_handler(cls, target: str, transpiler: Any, node: CallNode) -> bool:
    """Returns True if *node* has a registered intrinsic emitter for *target*.
    """
    return cls._resolve_handler(target, transpiler, node) is not None

  @classmethod
  def needs_eval_order_lift(
    cls, target: str, transpiler: Any, node: CallNode
  ) -> bool:
    """Returns True if *node* is a registered intrinsic whose named arguments
    reorder non-trivial expressions relative to canonical emission order.
    """
    if len(node.arguments) < 2 or not any(
      arg.name is not None for arg in node.arguments
    ):
      return False
    key = cls._classify_call(transpiler, node)
    if key is None or (key[0], key[1], target) not in cls._handlers:
      return False
    param_names = _INTRINSIC_PARAM_ORDER.get(key)
    if param_names is None:
      return False
    source_exprs = [arg.expr for arg in node.arguments]
    if not any(not _is_trivial_expr(e) for e in source_exprs):
      return False
    if key == ("global", "range"):
      canonical = _resolve_range_args(node)
      source_pos = {id(expr): idx for idx, expr in enumerate(source_exprs)}
      emitted = [
        source_pos[id(e)]
        for e in canonical
        if e is not None and id(e) in source_pos
      ]
      return any(emitted[i] > emitted[i + 1] for i in range(len(emitted) - 1))
    slots = [
      param_names.index(arg.name)
      if arg.name and arg.name in param_names
      else idx
      for idx, arg in enumerate(node.arguments)
    ]
    return any(slots[i] > slots[i + 1] for i in range(len(slots) - 1))

  @classmethod
  def try_emit(cls, target: str, transpiler: Any, node: CallNode) -> bool:
    """Attempts to match an intrinsic call and invoke its registered emitter.

    Returns True if an intrinsic was handled and emitted, False otherwise.
    """
    handler = cls._resolve_handler(target, transpiler, node)
    if handler is None:
      return False

    if isinstance(node.callee, MemberAccessNode) and (
      transpiler._is_optional_member(node.callee)
    ):
      orig_recv = node.callee.receiver
      if target == "python":
        if isinstance(orig_recv, IdentifierNode):
          recv_code = transpiler._resolve_var_name(orig_recv.name)
          transpiler.emit("(")
          handler(transpiler, node)
          transpiler.emit(f" if {recv_code} is not None else None)")
        else:
          tmp_name = transpiler._next_temp_name("_opt")
          transpiler.emit("(")
          with transpiler.scoped_lifted_exprs({id(orig_recv): tmp_name}):
            handler(transpiler, node)
          transpiler.emit(f" if ({tmp_name} := ")
          transpiler.visit(orig_recv)
          transpiler.emit(") is not None else None)")
        return True

    handler(transpiler, node)
    return True


# ==============================================================================
# Global Intrinsics: range()
# ==============================================================================


def _resolve_range_args(node: CallNode) -> list[ASTNode]:
  """Resolves range() arguments into canonical (stop) / (start, stop[, step]).
  """
  pos_args = [arg for arg in node.arguments if not arg.name]
  named_args = {arg.name: arg.expr for arg in node.arguments if arg.name}

  if len(pos_args) <= 3 and not named_args:
    return [arg.expr for arg in pos_args]

  start_expr: Any = None
  stop_expr: Any = None
  step_expr: Any = None
  if len(pos_args) >= 1:
    if "stop" in named_args:
      start_expr = pos_args[0].expr
    elif len(pos_args) == 1:
      stop_expr = pos_args[0].expr
    else:
      start_expr = pos_args[0].expr
      stop_expr = pos_args[1].expr
  if "start" in named_args:
    start_expr = named_args["start"]
  if "stop" in named_args:
    stop_expr = named_args["stop"]
  if "step" in named_args:
    step_expr = named_args["step"]
  elif len(pos_args) == 3:
    step_expr = pos_args[2].expr

  if step_expr is not None:
    if start_expr is None:
      start_expr = LiteralNode(0, "int")
    return [start_expr, stop_expr, step_expr]
  if start_expr is not None:
    return [start_expr, stop_expr]
  return [stop_expr]


@IntrinsicRegistry.register("global", "range", "python")
def _emit_range_py(transpiler: Any, node: CallNode) -> None:
  args = _resolve_range_args(node)

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sp_builtins.range(")
    for idx, expr in enumerate(exprs):
      if idx > 0:
        transpiler.emit(", ")
      transpiler.visit(expr)
    transpiler.emit(")")

  emit_in_call_order("python", transpiler, node, args, _emit)


@IntrinsicRegistry.register("global", "range", "lua")
def _emit_range_lua(transpiler: Any, node: CallNode) -> None:
  args = _resolve_range_args(node)

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_range(")
    for idx, expr in enumerate(exprs):
      if idx > 0:
        transpiler.emit(", ")
      transpiler.visit(expr)
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, args, _emit)


def _resolve_assert_args(node: CallNode) -> tuple[Any, Any]:
  """Resolves assert(cond, msg?) arguments."""
  pos_args = [arg.expr for arg in node.arguments if not arg.name]
  named_args = {arg.name: arg.expr for arg in node.arguments if arg.name}
  cond_expr = named_args.get("cond") if "cond" in named_args else pos_args[0]
  if "msg" in named_args:
    msg_expr = named_args["msg"]
  elif len(pos_args) > 1:
    msg_expr = pos_args[1]
  else:
    msg_expr = None
  return cond_expr, msg_expr


@IntrinsicRegistry.register("global", "assert", "python")
def _emit_assert_py(transpiler: Any, node: CallNode) -> None:
  cond_expr, msg_expr = _resolve_assert_args(node)

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_assert(")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    if exprs[1] is not None:
      transpiler.visit(exprs[1])
    else:
      transpiler.emit('"assertion failed"')
    transpiler.emit(")")

  emit_in_call_order("python", transpiler, node, [cond_expr, msg_expr], _emit)


@IntrinsicRegistry.register("global", "assert", "lua")
def _emit_assert_lua(transpiler: Any, node: CallNode) -> None:
  cond_expr, msg_expr = _resolve_assert_args(node)

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._assert(")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    if exprs[1] is not None:
      transpiler.visit(exprs[1])
    else:
      transpiler.emit('"assertion failed"')
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, [cond_expr, msg_expr], _emit)


# ==============================================================================
# String & Enum .from()
# ==============================================================================


@IntrinsicRegistry.register("String", "from", "python")
def _emit_string_from_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_string_from(")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "from", "lua")
def _emit_string_from_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._tostring(")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Enum", "from", "python")
def _emit_enum_from_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_enum_from(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Enum", "from", "lua")
def _emit_enum_from_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_enum_from(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


# ==============================================================================
# String Methods (Python & Lua)
# ==============================================================================


@IntrinsicRegistry.register("String", "size", "python")
def _emit_str_size_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sp_builtins.len(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "size", "lua")
def _emit_str_size_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_string_size(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "empty", "python")
def _emit_str_empty_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("(_sp_builtins.len(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(") == 0)")


@IntrinsicRegistry.register("String", "empty", "lua")
def _emit_str_empty_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("(#")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(" == 0)")


@IntrinsicRegistry.register("String", "lower", "python")
def _emit_str_lower_py(transpiler: Any, node: CallNode) -> None:
  transpiler.visit(_member_receiver(node))
  transpiler.emit(".lower()")


@IntrinsicRegistry.register("String", "lower", "lua")
def _emit_str_lower_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._str_lower(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "upper", "python")
def _emit_str_upper_py(transpiler: Any, node: CallNode) -> None:
  transpiler.visit(_member_receiver(node))
  transpiler.emit(".upper()")


@IntrinsicRegistry.register("String", "upper", "lua")
def _emit_str_upper_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._str_upper(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "strip", "python")
def _emit_str_strip_py(transpiler: Any, node: CallNode) -> None:
  transpiler.visit(_member_receiver(node))
  transpiler.emit(".strip(")
  if node.arguments:
    transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "strip", "lua")
def _emit_str_strip_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_string_strip(")
  transpiler.visit(_member_receiver(node))
  if node.arguments:
    transpiler.emit(", ")
    transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


def _resolve_slice_args(node: CallNode) -> tuple[Any, Any]:
  """Resolves String.slice(start, end?) arguments."""
  pos_args = [arg.expr for arg in node.arguments if not arg.name]
  named_args = {arg.name: arg.expr for arg in node.arguments if arg.name}
  start_expr = named_args.get("start") if "start" in named_args else pos_args[0]
  end_expr = None
  if "end" in named_args:
    end_expr = named_args["end"]
  elif len(pos_args) > 1:
    end_expr = pos_args[1]
  return start_expr, end_expr


@IntrinsicRegistry.register("String", "slice", "python")
def _emit_str_slice_py(transpiler: Any, node: CallNode) -> None:
  start_expr, end_expr = _resolve_slice_args(node)

  def _emit(exprs: list[Any]) -> None:
    transpiler.visit(_member_receiver(node))
    transpiler.emit("[")
    transpiler.visit(exprs[0])
    transpiler.emit(":")
    if exprs[1] is not None:
      transpiler.visit(exprs[1])
    transpiler.emit("]")

  emit_in_call_order("python", transpiler, node, [start_expr, end_expr], _emit)


@IntrinsicRegistry.register("String", "slice", "lua")
def _emit_str_slice_lua(transpiler: Any, node: CallNode) -> None:
  start_expr, end_expr = _resolve_slice_args(node)

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_string_slice(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    if exprs[1] is not None:
      transpiler.emit(", ")
      transpiler.visit(exprs[1])
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, [start_expr, end_expr], _emit)


@IntrinsicRegistry.register("String", "split", "python")
def _emit_str_split_py(transpiler: Any, node: CallNode) -> None:
  if (
    node.arguments
    and isinstance(node.arguments[0].expr, LiteralNode)
    and node.arguments[0].expr.lit_type == "string"
    and node.arguments[0].expr.value != ""
  ):
    transpiler.visit(_member_receiver(node))
    transpiler.emit(".split(")
    transpiler.visit(node.arguments[0].expr)
    transpiler.emit(")")
    return
  transpiler.emit("_sapphire_string_split(")
  transpiler.visit(_member_receiver(node))
  if node.arguments:
    transpiler.emit(", ")
    transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "split", "lua")
def _emit_str_split_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_string_split(")
  transpiler.visit(_member_receiver(node))
  if node.arguments:
    transpiler.emit(", ")
    transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "contains", "python")
def _emit_str_contains_py(transpiler: Any, node: CallNode) -> None:
  recv = _member_receiver(node)
  arg_expr = node.arguments[0].expr
  if (
    isinstance(recv, LiteralNode)
    or isinstance(arg_expr, LiteralNode)
    or (
      isinstance(recv, IdentifierNode) and isinstance(arg_expr, IdentifierNode)
    )
  ):
    transpiler.emit("(")
    transpiler.visit(arg_expr)
    transpiler.emit(" in ")
    transpiler.visit(recv)
    transpiler.emit(")")
    return
  transpiler.emit("_sapphire_string_contains(")
  transpiler.visit(recv)
  transpiler.emit(", ")
  transpiler.visit(arg_expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "contains", "lua")
def _emit_str_contains_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("(_SP_RT._str_find(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(", 1, true) ~= nil)")


@IntrinsicRegistry.register("String", "starts_with", "python")
def _emit_str_starts_with_py(transpiler: Any, node: CallNode) -> None:
  transpiler.visit(_member_receiver(node))
  transpiler.emit(".startswith(")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "starts_with", "lua")
def _emit_str_starts_with_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_string_starts_with(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "ends_with", "python")
def _emit_str_ends_with_py(transpiler: Any, node: CallNode) -> None:
  transpiler.visit(_member_receiver(node))
  transpiler.emit(".endswith(")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "ends_with", "lua")
def _emit_str_ends_with_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_string_ends_with(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "find", "python")
def _emit_str_find_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_string_find(")
  transpiler.visit(_member_receiver(node))
  for arg in node.arguments:
    transpiler.emit(", ")
    if arg.name:
      transpiler.emit(f"{arg.name}=")
    transpiler.visit(arg.expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "find", "lua")
def _emit_str_find_lua(transpiler: Any, node: CallNode) -> None:
  args_by_param: list[Any] = [None, None, None]
  param_names = ["sub", "start", "reverse"]
  for idx, arg in enumerate(node.arguments):
    if arg.name and arg.name in param_names:
      p_idx = param_names.index(arg.name)
      args_by_param[p_idx] = arg.expr
    elif idx < 3:
      args_by_param[idx] = arg.expr
  while args_by_param and args_by_param[-1] is None:
    args_by_param.pop()

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_string_find(")
    transpiler.visit(_member_receiver(node))
    for p_expr in exprs:
      transpiler.emit(", ")
      if p_expr is None:
        transpiler.emit("nil")
      else:
        transpiler.visit(p_expr)
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, args_by_param, _emit)


@IntrinsicRegistry.register("String", "to_int", "python")
def _emit_str_to_int_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_string_to_int(")
  transpiler.visit(_member_receiver(node))
  if node.arguments:
    for arg in node.arguments:
      transpiler.emit(", ")
      if arg.name:
        transpiler.emit(f"{arg.name}=")
      transpiler.visit(arg.expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "to_int", "lua")
def _emit_str_to_int_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_string_to_int(")
  transpiler.visit(_member_receiver(node))
  if node.arguments:
    for arg in node.arguments:
      transpiler.emit(", ")
      transpiler.visit(arg.expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "to_float", "python")
def _emit_str_to_float_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_string_to_float(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "to_float", "lua")
def _emit_str_to_float_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_string_to_float(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "to_bool", "python")
def _emit_str_to_bool_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_string_to_bool(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("String", "to_bool", "lua")
def _emit_str_to_bool_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_string_to_bool(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


# Register Array and Map intrinsic handlers on import.
import sapphire.code_gen.collection_intrinsics as _collection_intrinsics  # noqa: E402, F401
