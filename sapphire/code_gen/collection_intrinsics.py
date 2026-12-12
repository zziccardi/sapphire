"""Intrinsic code generation handlers for Sapphire Array and Map methods."""

from typing import Any

from sapphire.code_gen.intrinsics import (
  IntrinsicRegistry,
  _member_receiver,
  emit_in_call_order,
)
from sapphire.parser.ast import CallNode, IdentifierNode, LiteralNode


def _array_element_type(transpiler: Any, node: CallNode) -> Any:
  """Returns the element type of an Array receiver, or None."""
  from sapphire.semantics.types import (
    ArrayType,
    OptionalType,
    RefType,
    SharedRefType,
  )

  recv_t = transpiler.get_inferred_type(_member_receiver(node))
  while isinstance(recv_t, (OptionalType, RefType, SharedRefType)):
    recv_t = (
      recv_t.base_type
      if isinstance(recv_t, OptionalType)
      else recv_t.inner_type
    )
  return recv_t.element_type if isinstance(recv_t, ArrayType) else None


def _map_value_type(transpiler: Any, node: CallNode) -> Any:
  """Returns the value type of a Map receiver, or None."""
  from sapphire.semantics.types import (
    MapType,
    OptionalType,
    RefType,
    SharedRefType,
  )

  recv_t = transpiler.get_inferred_type(_member_receiver(node))
  while isinstance(recv_t, (OptionalType, RefType, SharedRefType)):
    recv_t = (
      recv_t.base_type
      if isinstance(recv_t, OptionalType)
      else recv_t.inner_type
    )
  return recv_t.value_type if isinstance(recv_t, MapType) else None


# ==============================================================================
# Array Methods (Python & Lua)
# ==============================================================================


@IntrinsicRegistry.register("Array", "size", "python")
def _emit_arr_size_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sp_builtins.len(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "size", "lua")
def _emit_arr_size_lua(transpiler: Any, node: CallNode) -> None:
  if transpiler._is_plain_local_var(_member_receiver(node)):
    transpiler.emit("#")
    transpiler.visit(_member_receiver(node))
    return
  transpiler.emit("_SP_RT._sapphire_array_size(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "empty", "python")
def _emit_arr_empty_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("(_sp_builtins.len(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(") == 0)")


@IntrinsicRegistry.register("Array", "empty", "lua")
def _emit_arr_empty_lua(transpiler: Any, node: CallNode) -> None:
  if transpiler._is_plain_local_var(_member_receiver(node)):
    transpiler.emit("(#")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(" == 0)")
    return
  transpiler.emit("_SP_RT._sapphire_array_empty(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "get", "python")
def _emit_arr_get_py(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  get_fn = (
    "_sapphire_array_get_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_sapphire_array_get"
  )
  transpiler.emit(f"{get_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "get", "lua")
def _emit_arr_get_lua(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  if optional_depth(transpiler.get_inferred_type(node)) >= 2:
    get_fn = "_SP_RT._sapphire_array_get_opt"
  elif transpiler._is_non_opt_array_expr(_member_receiver(node)):
    get_fn = "_SP_RT._sapphire_array_get_val"
  else:
    get_fn = "_SP_RT._sapphire_array_get"
  transpiler.emit(f"{get_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "first", "python")
def _emit_arr_first_py(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  fn = (
    "_sapphire_array_first_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_sapphire_array_first"
  )
  transpiler.emit(f"{fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "first", "lua")
def _emit_arr_first_lua(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  if optional_depth(transpiler.get_inferred_type(node)) >= 2:
    fn = "_SP_RT._sapphire_array_first_opt"
  elif transpiler._is_non_opt_array_expr(_member_receiver(node)):
    fn = "_SP_RT._sapphire_array_first_val"
  else:
    fn = "_SP_RT._sapphire_array_first"
  transpiler.emit(f"{fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "last", "python")
def _emit_arr_last_py(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  fn = (
    "_sapphire_array_last_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_sapphire_array_last"
  )
  transpiler.emit(f"{fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "last", "lua")
def _emit_arr_last_lua(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  if optional_depth(transpiler.get_inferred_type(node)) >= 2:
    fn = "_SP_RT._sapphire_array_last_opt"
  elif transpiler._is_non_opt_array_expr(_member_receiver(node)):
    fn = "_SP_RT._sapphire_array_last_val"
  else:
    fn = "_SP_RT._sapphire_array_last"
  transpiler.emit(f"{fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "map", "python")
def _emit_arr_map_py(transpiler: Any, node: CallNode) -> None:
  fn_expr = None
  in_place_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "fn" or (idx == 0 and not arg.name):
      fn_expr = arg.expr
    elif arg.name == "in_place" or (idx == 1 and not arg.name):
      in_place_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_array_map(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    if exprs[1] is not None:
      transpiler.emit(", in_place=")
      transpiler.visit(exprs[1])
    transpiler.emit(")")

  emit_in_call_order(
    "python", transpiler, node, [fn_expr, in_place_expr], _emit
  )


@IntrinsicRegistry.register("Array", "map", "lua")
def _emit_arr_map_lua(transpiler: Any, node: CallNode) -> None:
  fn_expr = None
  in_place_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "fn" or (idx == 0 and not arg.name):
      fn_expr = arg.expr
    elif arg.name == "in_place" or (idx == 1 and not arg.name):
      in_place_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_array_map(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    if exprs[1] is not None:
      transpiler.emit(", ")
      transpiler.visit(exprs[1])
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, [fn_expr, in_place_expr], _emit)


@IntrinsicRegistry.register("Array", "filter", "python")
def _emit_arr_filter_py(transpiler: Any, node: CallNode) -> None:
  fn_expr = None
  in_place_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "fn" or (idx == 0 and not arg.name):
      fn_expr = arg.expr
    elif arg.name == "in_place" or (idx == 1 and not arg.name):
      in_place_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_array_filter(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    if exprs[1] is not None:
      transpiler.emit(", in_place=")
      transpiler.visit(exprs[1])
    transpiler.emit(")")

  emit_in_call_order(
    "python", transpiler, node, [fn_expr, in_place_expr], _emit
  )


@IntrinsicRegistry.register("Array", "filter", "lua")
def _emit_arr_filter_lua(transpiler: Any, node: CallNode) -> None:
  fn_expr = None
  in_place_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "fn" or (idx == 0 and not arg.name):
      fn_expr = arg.expr
    elif arg.name == "in_place" or (idx == 1 and not arg.name):
      in_place_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_array_filter(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    if exprs[1] is not None:
      transpiler.emit(", ")
      transpiler.visit(exprs[1])
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, [fn_expr, in_place_expr], _emit)


@IntrinsicRegistry.register("Array", "reduce", "python")
def _emit_arr_reduce_py(transpiler: Any, node: CallNode) -> None:
  initial_expr = None
  fn_expr = None
  reverse_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "initial" or (idx == 0 and not arg.name):
      initial_expr = arg.expr
    elif arg.name == "fn" or (idx == 1 and not arg.name):
      fn_expr = arg.expr
    elif arg.name == "reverse" or (idx == 2 and not arg.name):
      reverse_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_array_reduce(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler.visit(exprs[1])
    if exprs[2] is not None:
      transpiler.emit(", reverse=")
      transpiler.visit(exprs[2])
    transpiler.emit(")")

  emit_in_call_order(
    "python", transpiler, node, [initial_expr, fn_expr, reverse_expr], _emit
  )


@IntrinsicRegistry.register("Array", "reduce", "lua")
def _emit_arr_reduce_lua(transpiler: Any, node: CallNode) -> None:
  initial_expr = None
  fn_expr = None
  reverse_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "initial" or (idx == 0 and not arg.name):
      initial_expr = arg.expr
    elif arg.name == "fn" or (idx == 1 and not arg.name):
      fn_expr = arg.expr
    elif arg.name == "reverse" or (idx == 2 and not arg.name):
      reverse_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_array_reduce(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler.visit(exprs[1])
    if exprs[2] is not None:
      transpiler.emit(", ")
      transpiler.visit(exprs[2])
    transpiler.emit(")")

  emit_in_call_order(
    "lua", transpiler, node, [initial_expr, fn_expr, reverse_expr], _emit
  )


@IntrinsicRegistry.register("Array", "contains", "python")
def _emit_arr_contains_py(transpiler: Any, node: CallNode) -> None:
  elem_t = _array_element_type(transpiler, node)
  transpiler.emit("_sapphire_array_contains(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler._emit_nested_opt_wrapped_py(node.arguments[0].expr, elem_t)
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "contains", "lua")
def _emit_arr_contains_lua(transpiler: Any, node: CallNode) -> None:
  elem_t = _array_element_type(transpiler, node)
  transpiler.emit("_SP_RT._sapphire_array_contains(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler._emit_nested_opt_wrapped_lua(node.arguments[0].expr, elem_t)
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "reverse", "python")
def _emit_arr_reverse_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_array_reverse(")
  transpiler.visit(_member_receiver(node))
  if node.arguments:
    transpiler.emit(", in_place=")
    transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "reverse", "lua")
def _emit_arr_reverse_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_array_reverse(")
  transpiler.visit(_member_receiver(node))
  if node.arguments:
    transpiler.emit(", ")
    transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


def _resolve_array_slice_args(node: CallNode) -> tuple[Any, Any]:
  start_expr = None
  end_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "start" or (idx == 0 and not arg.name):
      start_expr = arg.expr
    elif arg.name == "end" or (idx == 1 and not arg.name):
      end_expr = arg.expr
  return start_expr, end_expr


@IntrinsicRegistry.register("Array", "slice", "python")
def _emit_arr_slice_py(transpiler: Any, node: CallNode) -> None:
  start_expr, end_expr = _resolve_array_slice_args(node)

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_array_slice(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    if exprs[1] is not None:
      transpiler.emit(", ")
      transpiler.visit(exprs[1])
    transpiler.emit(")")

  emit_in_call_order("python", transpiler, node, [start_expr, end_expr], _emit)


@IntrinsicRegistry.register("Array", "slice", "lua")
def _emit_arr_slice_lua(transpiler: Any, node: CallNode) -> None:
  start_expr, end_expr = _resolve_array_slice_args(node)

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_array_slice(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    if exprs[1] is not None:
      transpiler.emit(", ")
      transpiler.visit(exprs[1])
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, [start_expr, end_expr], _emit)


@IntrinsicRegistry.register("Array", "sort", "python")
def _emit_arr_sort_py(transpiler: Any, node: CallNode) -> None:
  by_expr = None
  reverse_expr = None
  in_place_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "by" or (idx == 0 and not arg.name):
      by_expr = arg.expr
    elif arg.name == "reverse" or (idx == 1 and not arg.name):
      reverse_expr = arg.expr
    elif arg.name == "in_place" or (idx == 2 and not arg.name):
      in_place_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_array_sort(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    if exprs[0] is not None:
      transpiler.visit(exprs[0])
    else:
      transpiler.emit("None")
    if exprs[1] is not None:
      transpiler.emit(", reverse=")
      transpiler.visit(exprs[1])
    else:
      transpiler.emit(", reverse=False")
    if exprs[2] is not None:
      transpiler.emit(", in_place=")
      transpiler.visit(exprs[2])
    transpiler.emit(")")

  emit_in_call_order(
    "python", transpiler, node, [by_expr, reverse_expr, in_place_expr], _emit
  )


@IntrinsicRegistry.register("Array", "sort", "lua")
def _emit_arr_sort_lua(transpiler: Any, node: CallNode) -> None:
  by_expr = None
  reverse_expr = None
  in_place_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "by" or (idx == 0 and not arg.name):
      by_expr = arg.expr
    elif arg.name == "reverse" or (idx == 1 and not arg.name):
      reverse_expr = arg.expr
    elif arg.name == "in_place" or (idx == 2 and not arg.name):
      in_place_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_array_sort(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    if exprs[0] is not None:
      transpiler.visit(exprs[0])
    else:
      transpiler.emit("nil")
    if exprs[1] is not None:
      transpiler.emit(", ")
      transpiler.visit(exprs[1])
    else:
      transpiler.emit(", false")
    if exprs[2] is not None:
      transpiler.emit(", ")
      transpiler.visit(exprs[2])
    transpiler.emit(")")

  emit_in_call_order(
    "lua", transpiler, node, [by_expr, reverse_expr, in_place_expr], _emit
  )


@IntrinsicRegistry.register("Array", "join", "python")
def _emit_arr_join_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_array_join(")
  transpiler.visit(_member_receiver(node))
  if node.arguments:
    transpiler.emit(", ")
    transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "join", "lua")
def _emit_arr_join_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_array_join(")
  transpiler.visit(_member_receiver(node))
  if node.arguments:
    transpiler.emit(", ")
    transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "push", "python")
def _emit_arr_push_py(transpiler: Any, node: CallNode) -> None:
  elem_t = _array_element_type(transpiler, node)
  transpiler.emit("_sapphire_array_push(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler._emit_nested_opt_wrapped_py(
    node.arguments[0].expr, elem_t, copy_fixed_array=True
  )
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "push", "lua")
def _emit_arr_push_lua(transpiler: Any, node: CallNode) -> None:
  elem_t = _array_element_type(transpiler, node)
  push_fn = (
    "_SP_RT._sapphire_array_push_val"
    if transpiler._is_non_opt_array_expr(_member_receiver(node))
    else "_SP_RT._sapphire_array_push"
  )
  transpiler.emit(f"{push_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler._emit_nested_opt_wrapped_lua(
    node.arguments[0].expr, elem_t, copy_fixed_array=True
  )
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "pop", "python")
def _emit_arr_pop_py(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  pop_fn = (
    "_sapphire_array_pop_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_sapphire_array_pop"
  )
  transpiler.emit(f"{pop_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "pop", "lua")
def _emit_arr_pop_lua(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  pop_fn = (
    "_SP_RT._sapphire_array_pop_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_SP_RT._sapphire_array_pop"
  )
  transpiler.emit(f"{pop_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "insert", "python")
def _emit_arr_insert_py(transpiler: Any, node: CallNode) -> None:
  elem_t = _array_element_type(transpiler, node)
  index_expr = None
  element_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "index" or (idx == 0 and not arg.name):
      index_expr = arg.expr
    elif arg.name == "element" or (idx == 1 and not arg.name):
      element_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_array_insert(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler._emit_nested_opt_wrapped_py(
      exprs[1], elem_t, copy_fixed_array=True
    )
    transpiler.emit(")")

  emit_in_call_order(
    "python", transpiler, node, [index_expr, element_expr], _emit
  )


@IntrinsicRegistry.register("Array", "insert", "lua")
def _emit_arr_insert_lua(transpiler: Any, node: CallNode) -> None:
  elem_t = _array_element_type(transpiler, node)
  index_expr = None
  element_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "index" or (idx == 0 and not arg.name):
      index_expr = arg.expr
    elif arg.name == "element" or (idx == 1 and not arg.name):
      element_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_array_insert(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler._emit_nested_opt_wrapped_lua(
      exprs[1], elem_t, copy_fixed_array=True
    )
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, [index_expr, element_expr], _emit)


@IntrinsicRegistry.register("Array", "remove", "python")
def _emit_arr_remove_py(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  rem_fn = (
    "_sapphire_array_remove_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_sapphire_array_remove"
  )
  transpiler.emit(f"{rem_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "remove", "lua")
def _emit_arr_remove_lua(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  rem_fn = (
    "_SP_RT._sapphire_array_remove_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_SP_RT._sapphire_array_remove"
  )
  transpiler.emit(f"{rem_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "clear", "python")
def _emit_arr_clear_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_array_clear(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "clear", "lua")
def _emit_arr_clear_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_array_clear(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Array", "swap", "python")
def _emit_arr_swap_py(transpiler: Any, node: CallNode) -> None:
  i_expr = None
  j_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "i" or (idx == 0 and not arg.name):
      i_expr = arg.expr
    elif arg.name == "j" or (idx == 1 and not arg.name):
      j_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_array_swap(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler.visit(exprs[1])
    transpiler.emit(")")

  emit_in_call_order("python", transpiler, node, [i_expr, j_expr], _emit)


@IntrinsicRegistry.register("Array", "swap", "lua")
def _emit_arr_swap_lua(transpiler: Any, node: CallNode) -> None:
  i_expr = None
  j_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "i" or (idx == 0 and not arg.name):
      i_expr = arg.expr
    elif arg.name == "j" or (idx == 1 and not arg.name):
      j_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_array_swap(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler.visit(exprs[1])
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, [i_expr, j_expr], _emit)


# ==============================================================================
# Map Methods (Python & Lua)
# ==============================================================================


@IntrinsicRegistry.register("Map", "size", "python")
def _emit_map_size_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sp_builtins.len(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "size", "lua")
def _emit_map_size_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_map_size(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "empty", "python")
def _emit_map_empty_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("(_sp_builtins.len(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(") == 0)")


@IntrinsicRegistry.register("Map", "empty", "lua")
def _emit_map_empty_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_map_empty(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "contains", "python")
def _emit_map_contains_py(transpiler: Any, node: CallNode) -> None:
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
  transpiler.emit("_sapphire_map_contains(")
  transpiler.visit(recv)
  transpiler.emit(", ")
  transpiler.visit(arg_expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "contains", "lua")
def _emit_map_contains_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_map_contains(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "get", "python")
def _emit_map_get_py(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  get_fn = (
    "_sapphire_map_get_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_sapphire_map_get"
  )
  transpiler.emit(f"{get_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "get", "lua")
def _emit_map_get_lua(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  get_fn = (
    "_SP_RT._sapphire_map_get_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_SP_RT._sapphire_map_get"
  )
  transpiler.emit(f"{get_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "keys", "python")
def _emit_map_keys_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_map_keys(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "keys", "lua")
def _emit_map_keys_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_map_keys(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "values", "python")
def _emit_map_values_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_map_values(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "values", "lua")
def _emit_map_values_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_map_values(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "insert", "python")
def _emit_map_insert_py(transpiler: Any, node: CallNode) -> None:
  val_t = _map_value_type(transpiler, node)
  key_expr = None
  val_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "key" or (idx == 0 and not arg.name):
      key_expr = arg.expr
    elif arg.name == "value" or (idx == 1 and not arg.name):
      val_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_map_insert(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler._emit_nested_opt_wrapped_py(
      exprs[1], val_t, copy_fixed_array=True
    )
    transpiler.emit(")")

  emit_in_call_order("python", transpiler, node, [key_expr, val_expr], _emit)


@IntrinsicRegistry.register("Map", "insert", "lua")
def _emit_map_insert_lua(transpiler: Any, node: CallNode) -> None:
  val_t = _map_value_type(transpiler, node)
  key_expr = None
  val_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "key" or (idx == 0 and not arg.name):
      key_expr = arg.expr
    elif arg.name == "value" or (idx == 1 and not arg.name):
      val_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_map_insert(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler._emit_nested_opt_wrapped_lua(
      exprs[1], val_t, copy_fixed_array=True
    )
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, [key_expr, val_expr], _emit)


@IntrinsicRegistry.register("Map", "get_or_insert", "python")
def _emit_map_get_or_insert_py(transpiler: Any, node: CallNode) -> None:
  val_t = _map_value_type(transpiler, node)
  key_expr = None
  default_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "key" or (idx == 0 and not arg.name):
      key_expr = arg.expr
    elif arg.name == "default" or (idx == 1 and not arg.name):
      default_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_sapphire_map_get_or_insert(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler._emit_nested_opt_wrapped_py(
      exprs[1], val_t, copy_fixed_array=True
    )
    transpiler.emit(")")

  emit_in_call_order(
    "python", transpiler, node, [key_expr, default_expr], _emit
  )


@IntrinsicRegistry.register("Map", "get_or_insert", "lua")
def _emit_map_get_or_insert_lua(transpiler: Any, node: CallNode) -> None:
  val_t = _map_value_type(transpiler, node)
  key_expr = None
  default_expr = None
  for idx, arg in enumerate(node.arguments):
    if arg.name == "key" or (idx == 0 and not arg.name):
      key_expr = arg.expr
    elif arg.name == "default" or (idx == 1 and not arg.name):
      default_expr = arg.expr

  def _emit(exprs: list[Any]) -> None:
    transpiler.emit("_SP_RT._sapphire_map_get_or_insert(")
    transpiler.visit(_member_receiver(node))
    transpiler.emit(", ")
    transpiler.visit(exprs[0])
    transpiler.emit(", ")
    transpiler._emit_nested_opt_wrapped_lua(
      exprs[1], val_t, copy_fixed_array=True
    )
    transpiler.emit(")")

  emit_in_call_order("lua", transpiler, node, [key_expr, default_expr], _emit)


@IntrinsicRegistry.register("Map", "remove", "python")
def _emit_map_remove_py(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  rem_fn = (
    "_sapphire_map_remove_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_sapphire_map_remove"
  )
  transpiler.emit(f"{rem_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "remove", "lua")
def _emit_map_remove_lua(transpiler: Any, node: CallNode) -> None:
  from sapphire.code_gen.base_transpiler import optional_depth

  rem_fn = (
    "_SP_RT._sapphire_map_remove_opt"
    if optional_depth(transpiler.get_inferred_type(node)) >= 2
    else "_SP_RT._sapphire_map_remove"
  )
  transpiler.emit(f"{rem_fn}(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(", ")
  transpiler.visit(node.arguments[0].expr)
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "clear", "python")
def _emit_map_clear_py(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_sapphire_map_clear(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")


@IntrinsicRegistry.register("Map", "clear", "lua")
def _emit_map_clear_lua(transpiler: Any, node: CallNode) -> None:
  transpiler.emit("_SP_RT._sapphire_map_clear(")
  transpiler.visit(_member_receiver(node))
  transpiler.emit(")")
