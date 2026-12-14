"""Expression, literal, and initializer code generation mixin for LuaTranspiler.
"""

from typing import TYPE_CHECKING, Any

from sapphire.code_gen.intrinsics import IntrinsicRegistry
from sapphire.parser.ast import (
  ArrayLiteralNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  IdentifierNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
)
from sapphire.semantics.symbol_table import ArrayType, MapType


def _unwrap_ref_opt_type(t: Any) -> Any:
  """Unwraps OptionalType / RefType / SharedRefType wrappers to their inner
  type.
  """
  from sapphire.semantics.types import OptionalType, RefType, SharedRefType

  while isinstance(t, (OptionalType, RefType, SharedRefType)):
    t = t.base_type if isinstance(t, OptionalType) else t.inner_type
  return t


if TYPE_CHECKING:
  from sapphire.code_gen.lua_transpiler import (
    LuaTranspiler as _LuaTranspilerBase,
  )
else:
  _LuaTranspilerBase = object


class LuaExprMixin(_LuaTranspilerBase):
  """Provides expression, call, and literal AST emission for Lua 5.1."""

  def _is_fixed_array_type(self, t: Any) -> bool:
    """Returns True if *t* (unwrapping optionals) is a fixed-size `[T; N]`."""
    from sapphire.semantics.types import OptionalType

    while isinstance(t, OptionalType):
      t = t.base_type
    return isinstance(t, ArrayType) and bool(t.is_fixed_size)

  def _emit_fixed_array_value(self, expr: ASTNode) -> None:
    """Emits *expr*, value-copying if it is a fixed-size array (`[T; N]`)."""
    if self._is_fixed_array_type(self.get_inferred_type(expr)):
      self._emit_value_expr(expr)
    else:
      self.visit(expr)

  def _emit_nested_opt_wrapped_lua(
    self,
    expr: ASTNode,
    target_type: Any,
    type_node: Any = None,
    *,
    value_copy: bool = False,
    copy_fixed_array: bool = False,
  ) -> None:
    """Emits *expr* wrapped in `_SP_RT._some(...)` layers when targeting `T??`.
    """
    wraps = self._nested_opt_wraps(expr, target_type, type_node)
    if wraps > 0:
      self.emit("_SP_RT._some(" * wraps)
    if value_copy:
      self._emit_value_expr(expr)
    elif copy_fixed_array:
      self._emit_fixed_array_value(expr)
    else:
      self.visit(expr)
    if wraps > 0:
      self.emit(")" * wraps)

  def _emit_opt_wrapped(
    self,
    expr: ASTNode,
    is_optional_slot: bool = False,
    *,
    copy_fixed_array: bool = False,
  ) -> None:
    """Emits *expr*, preserving explicit/runtime `none` via `_SP_NONE` when
    needed.
    """
    from sapphire.semantics.types import OptionalType

    if isinstance(expr, LiteralNode) and expr.lit_type == "none":
      self.emit("_SP_RT._SP_NONE")
      return
    inferred = self.get_inferred_type(expr)
    if is_optional_slot or isinstance(inferred, OptionalType):
      self.emit("_SP_RT._wrap_opt(")
      if copy_fixed_array:
        self._emit_fixed_array_value(expr)
      else:
        self.visit(expr)
      self.emit(")")
      return
    if copy_fixed_array:
      self._emit_fixed_array_value(expr)
    else:
      self.visit(expr)

  def _is_runtime_method_call(self, member_node: MemberAccessNode) -> bool:
    """Returns True if *member_node* invokes a Lua runtime method needing `:`.
    """
    m_res = self.get_member_resolution(member_node)
    if m_res is not None and (
      m_res.is_shared_ref_share
      or m_res.is_shared_ref_downgrade
      or m_res.is_weak_ref_upgrade
      or m_res.is_coroutine_method
    ):
      return True
    from sapphire.semantics.types import (
      ArenaType,
      CoroutineType,
      OptionalType,
      RefType,
      SharedRefType,
      WeakRefType,
    )

    recv_t = self.get_inferred_type(member_node.receiver)
    if isinstance(recv_t, OptionalType):
      recv_t = recv_t.base_type
    if isinstance(recv_t, CoroutineType) and member_node.member in (
      "step",
      "is_done",
      "reset",
    ):
      return True
    if isinstance(recv_t, ArenaType) and member_node.member in (
      "destroy",
      "register",
    ):
      return True
    if isinstance(recv_t, SharedRefType) and member_node.member in (
      "share",
      "downgrade",
    ):
      return True
    if isinstance(recv_t, WeakRefType) and member_node.member == "upgrade":
      return True
    if isinstance(recv_t, RefType) and member_node.member in ("get",):
      return True
    return False

  def visit_LiteralNode(self, node: LiteralNode) -> None:
    if node.lit_type == "bool":
      self.emit("true" if node.value else "false")
    elif node.lit_type == "none":
      self.emit("nil")
    elif node.lit_type == "string":
      from sapphire.common.string_escapes import (
        decode_sapphire_string,
        encode_lua_string,
      )

      self.emit(encode_lua_string(decode_sapphire_string(str(node.value))))
    else:
      self.emit(str(node.value))

  def _is_non_opt_string_expr(self, expr: ASTNode) -> bool:
    """Returns True if *expr* is statically a non-optional String."""
    from sapphire.semantics.types import PrimitiveType

    if isinstance(expr, InterpolatedStringNode):
      return True
    if isinstance(expr, LiteralNode) and expr.lit_type == "string":
      return True
    t = self.get_inferred_type(expr)
    return isinstance(t, PrimitiveType) and t.name == "String"

  def _collection_format_spec(self, t: Any) -> str | None:
    """Returns a compact recursive format spec ('a'/'m') for collections."""
    unwrapped = _unwrap_ref_opt_type(t)
    if isinstance(unwrapped, ArrayType):
      inner = self._collection_format_spec(unwrapped.element_type)
      return "a" + (inner or "")
    if isinstance(unwrapped, MapType):
      inner = self._collection_format_spec(unwrapped.value_type)
      return "m" + (inner or "")
    return None

  def _emit_fstring_part(self, part: ASTNode) -> None:
    if isinstance(part, LiteralNode) and part.lit_type == "string":
      escaped_val = (
        part.value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
      )
      self.emit(f'"{escaped_val}"')
    elif self._is_non_opt_string_expr(part):
      self.visit(part)
    else:
      spec = self._collection_format_spec(self.get_inferred_type(part))
      if spec is not None:
        self.emit("_SP_RT._sapphire_format_collection(")
        self.visit(part)
        self.emit(f', "{spec}")')
      else:
        self.emit("_SP_RT._tostring(")
        self.visit(part)
        self.emit(")")

  def visit_InterpolatedStringNode(self, node: InterpolatedStringNode) -> None:
    if not node.parts:
      self.emit('""')
      return

    if len(node.parts) == 1:
      self._emit_fstring_part(node.parts[0])
      return

    self.emit("(")
    for idx, part in enumerate(node.parts):
      if idx > 0:
        self.emit(" .. ")
      self._emit_fstring_part(part)
    self.emit(")")

  def visit_IdentifierNode(self, node: IdentifierNode) -> None:
    if node.name == "Arena":
      self.emit("Arena.init")
    else:
      name = self._identifier_map.get(node.name, self._mangle_name(node.name))
      self.emit(name)

  def visit_BinaryOpNode(self, node: BinaryOpNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return

    if node.op == "??":
      from sapphire.code_gen.base_transpiler import optional_depth

      unbox = (
        ".v" if optional_depth(self.get_inferred_type(node.left)) >= 2 else ""
      )
      v_tmp = self._next_temp_name("_v")
      self.emit(f"((function() local {v_tmp} = ")
      self._emit_fixed_array_value(node.left)
      self.emit(
        f"; if {v_tmp} ~= nil then return {v_tmp}{unbox} else return "
      )
      self._emit_nested_opt_wrapped_lua(
        node.right, self.get_inferred_type(node), copy_fixed_array=True
      )
      self.emit(" end end)())")
      return

    if node.op in ("/", "%"):
      from sapphire.semantics.types import PrimitiveType

      lt = self.get_inferred_type(node.left)
      rt = self.get_inferred_type(node.right)
      it = self.get_inferred_type(node)
      is_int_op = (
        isinstance(lt, PrimitiveType)
        and lt.name == "int"
        and isinstance(rt, PrimitiveType)
        and rt.name == "int"
      ) or (isinstance(it, PrimitiveType) and it.name == "int")
      is_float_op = (
        (isinstance(lt, PrimitiveType) and lt.name == "float")
        or (isinstance(rt, PrimitiveType) and rt.name == "float")
        or (isinstance(it, PrimitiveType) and it.name == "float")
      )
      helper = None
      if node.op == "/":
        if is_int_op:
          helper = "_SP_RT._sapphire_div"
      elif is_int_op:
        helper = "_SP_RT._sapphire_mod"
      elif is_float_op:
        helper = "_SP_RT._sapphire_fmod"
      if helper is not None:
        self.emit(f"{helper}(")
        self.visit(node.left)
        self.emit(", ")
        self.visit(node.right)
        self.emit(")")
        return

    if node.op in ("==", "!="):
      from sapphire.code_gen.base_transpiler import optional_depth
      from sapphire.semantics.types import StructType

      raw_lt = self.get_inferred_type(node.left)
      raw_rt = self.get_inferred_type(node.right)
      lt = _unwrap_ref_opt_type(raw_lt)
      rt = _unwrap_ref_opt_type(raw_rt)
      is_nested_opt_eq = (
        optional_depth(raw_lt) >= 2 or optional_depth(raw_rt) >= 2
      )
      is_struct_eq = (
        (isinstance(lt, StructType) or isinstance(rt, StructType))
        and not (
          isinstance(node.left, LiteralNode) and node.left.lit_type == "none"
        )
        and not (
          isinstance(node.right, LiteralNode) and node.right.lit_type == "none"
        )
      )
      if (
        is_nested_opt_eq
        or is_struct_eq
        or isinstance(lt, (ArrayType, MapType))
        or isinstance(rt, (ArrayType, MapType))
      ):
        eq_fn = (
          "_SP_RT._sapphire_array_eq"
          if not is_nested_opt_eq
          and isinstance(lt, ArrayType)
          and isinstance(rt, ArrayType)
          else "_SP_RT._sapphire_eq"
        )
        l_wraps = self._nested_opt_wraps(node.left, raw_rt)
        r_wraps = self._nested_opt_wraps(node.right, raw_lt)
        if node.op == "!=":
          self.emit(f"(not {eq_fn}(")
          if l_wraps > 0:
            self.emit("_SP_RT._some(" * l_wraps)
          self.visit(node.left)
          if l_wraps > 0:
            self.emit(")" * l_wraps)
          self.emit(", ")
          if r_wraps > 0:
            self.emit("_SP_RT._some(" * r_wraps)
          self.visit(node.right)
          if r_wraps > 0:
            self.emit(")" * r_wraps)
          self.emit("))")
        else:
          self.emit(f"{eq_fn}(")
          if l_wraps > 0:
            self.emit("_SP_RT._some(" * l_wraps)
          self.visit(node.left)
          if l_wraps > 0:
            self.emit(")" * l_wraps)
          self.emit(", ")
          if r_wraps > 0:
            self.emit("_SP_RT._some(" * r_wraps)
          self.visit(node.right)
          if r_wraps > 0:
            self.emit(")" * r_wraps)
          self.emit(")")
        return

    op_map = {"&&": "and", "||": "or", "!=": "~="}
    op = op_map.get(node.op, node.op)

    if op == "+":
      if self._is_string_concat_binop(node):
        parts: list[ASTNode] = []
        self._collect_string_concat_parts(node, parts)
        self.emit("(")
        for idx, part in enumerate(parts):
          if idx > 0:
            self.emit(" .. ")
          self._visit_concat_operand(part, is_string_concat=True)
        self.emit(")")
        return

    self.emit("(")
    self._visit_concat_operand(node.left, is_string_concat=(op == ".."))
    self.emit(f" {op} ")
    self._visit_concat_operand(node.right, is_string_concat=(op == ".."))
    self.emit(")")

  def _is_string_concat_binop(self, node: BinaryOpNode) -> bool:
    """Returns True if *node* is a string concatenation `+` BinaryOpNode."""
    return node.op == "+" and (
      self.is_string_concat(node)
      or (isinstance(node.left, LiteralNode) and node.left.lit_type == "string")
      or (
        isinstance(node.right, LiteralNode) and node.right.lit_type == "string"
      )
    )

  def _collect_string_concat_parts(
    self, expr: ASTNode, out: list[ASTNode]
  ) -> None:
    """Flattens associative string `+` chains into a single operand list."""
    if isinstance(expr, BinaryOpNode) and self._is_string_concat_binop(expr):
      self._collect_string_concat_parts(expr.left, out)
      self._collect_string_concat_parts(expr.right, out)
    else:
      out.append(expr)

  def _visit_concat_operand(
    self, expr: ASTNode, is_string_concat: bool
  ) -> None:
    if not is_string_concat:
      self.visit(expr)
      return
    if self._is_non_opt_string_expr(expr):
      self.visit(expr)
    elif isinstance(expr, LiteralNode) and expr.lit_type in (
      "string",
      "int",
      "float",
    ):
      self.visit(expr)
    elif (
      isinstance(expr, UnaryOpNode)
      and expr.op in ("-", "+")
      and isinstance(expr.expr, LiteralNode)
      and expr.expr.lit_type in ("int", "float")
    ):
      self.visit(expr)
    else:
      self.emit("_SP_RT._tostring(")
      self.visit(expr)
      self.emit(")")

  def visit_TernaryExprNode(self, node: TernaryExprNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    res_t = self.get_inferred_type(node)
    self.emit("((function() if ")
    self.visit(node.condition)
    self.emit(" then return ")
    self._emit_nested_opt_wrapped_lua(
      node.true_expr, res_t, copy_fixed_array=True
    )
    self.emit(" else return ")
    self._emit_nested_opt_wrapped_lua(
      node.false_expr, res_t, copy_fixed_array=True
    )
    self.emit(" end end)())")

  def visit_UnaryOpNode(self, node: UnaryOpNode) -> None:
    if node.op == "+":
      self.emit("(")
      self.visit(node.expr)
      self.emit(")")
      return
    op_map = {"!": "not "}
    op = op_map.get(node.op, node.op)
    self.emit(f"({op}")
    self.visit(node.expr)
    self.emit(")")

  def visit_CastExprNode(self, node: CastExprNode) -> None:
    from sapphire.semantics.types import OptionalType, PrimitiveType

    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    dst_t = self.get_inferred_type(node)
    wraps = self._nested_opt_wraps(node.expr, dst_t, node.target_type)
    is_opt_target = isinstance(node.target_type, OptionalTypeNode)
    inner_type: Any = node.target_type
    while isinstance(inner_type, OptionalTypeNode):
      inner_type = inner_type.base_type
    target = (
      inner_type.name
      if isinstance(inner_type, BasicTypeNode)
      else str(inner_type)
    )
    src_t = self.get_inferred_type(node.expr)
    src_base = src_t
    while isinstance(src_base, OptionalType):
      src_base = src_base.base_type

    if wraps > 0:
      self.emit("_SP_RT._some(" * wraps)

    if not is_opt_target and isinstance(src_t, PrimitiveType):
      if src_t.name == target or (src_t.name == "int" and target == "float"):
        self.visit(node.expr)
        if wraps > 0:
          self.emit(")" * wraps)
        return
      if src_t.name == "float" and target == "int":
        self.emit("_SP_RT._sapphire_trunc(")
        self.visit(node.expr)
        self.emit(")")
        if wraps > 0:
          self.emit(")" * wraps)
        return
    if (
      is_opt_target
      and isinstance(src_base, PrimitiveType)
      and (
        src_base.name == target
        or (src_base.name == "int" and target == "float")
      )
    ):
      self.visit(node.expr)
      if wraps > 0:
        self.emit(")" * wraps)
      return
    if (
      not is_opt_target
      and target == "bool"
      and isinstance(node.expr, (IdentifierNode, LiteralNode))
    ):
      expr_code = self.capture_expr(node.expr)
      self.emit(
        f"({expr_code} ~= false and {expr_code} ~= nil and {expr_code} ~= 0)"
      )
      if wraps > 0:
        self.emit(")" * wraps)
      return

    cast_fn_map = {
      "float": "_SP_RT._sapphire_cast_float",
      "int": "_SP_RT._sapphire_cast_int",
      "bool": "_SP_RT._sapphire_cast_bool",
      "String": "_SP_RT._tostring",
    }
    cast_fn = cast_fn_map.get(target)
    if not cast_fn:
      self.visit(node.expr)
      if wraps > 0:
        self.emit(")" * wraps)
      return
    if is_opt_target:
      if (
        target == "int"
        and isinstance(src_base, PrimitiveType)
        and src_base.name == "float"
      ):
        cast_fn = "_SP_RT._sapphire_trunc"
      c_tmp = self._next_temp_name("_c")
      self.emit(
        f"((function({c_tmp}) if {c_tmp} ~= nil then "
        f"return {cast_fn}({c_tmp}) else return nil end end)("
      )
      self.visit(node.expr)
      self.emit("))")
      if wraps > 0:
        self.emit(")" * wraps)
      return
    self.emit(f"{cast_fn}(")
    self.visit(node.expr)
    self.emit(")")
    if wraps > 0:
      self.emit(")" * wraps)

  def _get_callee_param_types(self, node: CallNode | None) -> list[Any]:
    """Returns parameter semantic types (excluding `self`) for *node*'s callee.
    """
    from sapphire.semantics.types import FunctionType, StructType

    if node is None:
      return []
    callee_t = self.get_inferred_type(node.callee)
    if isinstance(callee_t, FunctionType):
      if (
        callee_t.has_self
        and isinstance(node.callee, MemberAccessNode)
        and not self._is_struct_constructor_call(node)
      ):
        return list(callee_t.param_types[1:])
      return list(callee_t.param_types)
    if isinstance(callee_t, StructType):
      init_m = callee_t.methods.get("__init__")
      if init_m is not None:
        sig = init_m.method_type
        if sig.has_self and sig.param_names and sig.param_names[0] == "self":
          return list(sig.param_types[1:])
        return list(sig.param_types)
    return []

  def _get_callee_opt_default_slots(self, node: CallNode | None) -> set[int]:
    """Returns parameter indices that are optional with a non-`none` default."""
    from sapphire.semantics.types import FunctionType, OptionalType, StructType

    if node is None:
      return set()
    callee_t = self.get_inferred_type(node.callee)
    p_types: list[Any] = []
    p_defaults: list[Any] = []
    if isinstance(callee_t, FunctionType):
      if callee_t.extern_name:
        return set()
      p_types = callee_t.param_types
      p_defaults = callee_t.param_defaults or []
    elif isinstance(callee_t, StructType):
      init_m = callee_t.methods.get("__init__")
      if init_m is not None:
        sig = init_m.method_type
        if sig.extern_name:
          return set()
        if sig.has_self and sig.param_names and sig.param_names[0] == "self":
          p_types = sig.param_types[1:]
          p_defaults = (sig.param_defaults or [])[1:]
        else:
          p_types = sig.param_types
          p_defaults = sig.param_defaults or []
    slots: set[int] = set()
    for idx, p_t in enumerate(p_types):
      if not isinstance(p_t, OptionalType):
        continue
      d_expr = p_defaults[idx] if idx < len(p_defaults) else None
      if d_expr is None:
        continue
      if isinstance(d_expr, LiteralNode) and d_expr.lit_type == "none":
        continue
      slots.add(idx)
    return slots

  def _is_optional_param_slot(self, node: CallNode, slot_idx: int) -> bool:
    """Returns True if *slot_idx* on *node*'s callee is an optional non-none
    default parameter.
    """
    return slot_idx in self._get_callee_opt_default_slots(node)

  def _emit_lua_call_args_list(
    self, exprs: list[ASTNode], node: CallNode | None = None
  ) -> None:
    """Emits comma-separated Lua argument expressions, preserving omitted
    optional non-none default slots (including trailing omitted slots).
    """
    c_res = self.get_call_resolution(node)
    omitted_slots = c_res.omitted_arg_slots if c_res is not None else set()
    opt_def_slots = self._get_callee_opt_default_slots(node)
    param_types = self._get_callee_param_types(node)
    active_var = getattr(self, "_active_var_call_boxes", None)
    var_boxes: dict[int, str] = (
      active_var[1] if active_var and active_var[0] == id(node) else {}
    )
    total_slots = len(exprs)
    if opt_def_slots:
      max_opt = max(opt_def_slots)
      if max_opt + 1 > total_slots:
        total_slots = max_opt + 1
    for idx in range(total_slots):
      if idx > 0:
        self.emit(", ")
      if idx in var_boxes:
        self.emit(var_boxes[idx])
      elif idx < len(exprs):
        if idx in omitted_slots and idx in opt_def_slots:
          self.emit("_SP_RT._SP_UNSET")
        else:
          p_t = param_types[idx] if idx < len(param_types) else None
          self._emit_nested_opt_wrapped_lua(exprs[idx], p_t)
      elif idx in opt_def_slots:
        self.emit("_SP_RT._SP_UNSET")
      else:
        self.emit("nil")

  def _format_reordered_slot_temps(
    self, node: CallNode, total_slots: int
  ) -> list[str]:
    """Binds side-effecting call args in source order and returns slot list."""
    c_res = self.get_call_resolution(node)
    eval_slots = c_res.eval_order_slots if c_res is not None else []
    param_types = self._get_callee_param_types(node)
    active_var = getattr(self, "_active_var_call_boxes", None)
    var_boxes: dict[int, str] = (
      active_var[1] if active_var and active_var[0] == id(node) else {}
    )
    for arg_idx, arg in enumerate(node.arguments):
      slot = eval_slots[arg_idx] if arg_idx < len(eval_slots) else arg_idx
      self.emit(f"local _a{arg_idx} = ")
      if slot in var_boxes:
        self.emit(var_boxes[slot])
      else:
        p_t = param_types[slot] if slot < len(param_types) else None
        self._emit_nested_opt_wrapped_lua(arg.expr, p_t)
      self.emit("; ")
    slot_to_temp = {
      slot: f"_a{arg_idx}" for arg_idx, slot in enumerate(eval_slots)
    }
    opt_def_slots = self._get_callee_opt_default_slots(node)
    if opt_def_slots:
      max_opt = max(opt_def_slots)
      if max_opt + 1 > total_slots:
        total_slots = max_opt + 1
    res: list[str] = []
    for i in range(total_slots):
      if i in slot_to_temp:
        res.append(slot_to_temp[i])
      elif i in opt_def_slots:
        res.append("_SP_RT._SP_UNSET")
      else:
        res.append("nil")
    return res

  def visit_CallNode(self, node: CallNode) -> None:
    if id(node) in self._lifted_multi_calls:
      tbl_var, count = self._lifted_multi_calls[id(node)]
      self.emit(f"_SP_RT._unpack({tbl_var}, 1, {count})")
      return
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return

    if IntrinsicRegistry.try_emit("lua", self, node):
      return

    # Check if this call is calling a struct constructor, e.g. Weapon(...)
    is_local_struct = (
      isinstance(node.callee, IdentifierNode)
      and node.callee.name in self.known_structs
    )
    c_res = self.get_call_resolution(node)
    if (c_res is not None and c_res.is_struct_constructor) or is_local_struct:
      resolved_exprs = c_res.resolved_arguments if c_res is not None else None
      if resolved_exprs is not None:
        needs_temps = bool(
          c_res is not None and c_res.requires_eval_order_temps
        )
        if needs_temps:
          self.emit("(function() ")
          temp_args = self._format_reordered_slot_temps(
            node, len(resolved_exprs)
          )
          self.emit("return ")
          self.visit(node.callee)
          self.emit(f"._new({', '.join(temp_args)}) end)()")
        else:
          self.visit(node.callee)
          self.emit("._new(")
          self._emit_lua_call_args_list(resolved_exprs, node)
          self.emit(")")
      else:
        param_types = self._get_callee_param_types(node)
        self.visit(node.callee)
        self.emit(".init({")
        for idx, arg in enumerate(node.arguments):
          if idx > 0:
            self.emit(", ")
          if arg.name:
            self.emit(f"{self._mangle_name(arg.name)} = ")
          else:
            self.emit(f"[{idx + 1}] = ")
          p_t = param_types[idx] if idx < len(param_types) else None
          wraps = self._nested_opt_wraps(arg.expr, p_t)
          if wraps > 0:
            self.emit("_SP_RT._some(" * wraps)
            self.visit(arg.expr)
            self.emit(")" * wraps)
          else:
            self._emit_opt_wrapped(arg.expr)
        self.emit("})")
      return

    self._record_consumed_call_moves(node.arguments)

    resolved_exprs = c_res.resolved_arguments if c_res is not None else None
    if resolved_exprs is None:
      resolved_exprs = [arg.expr for arg in node.arguments]
    needs_temps = bool(c_res is not None and c_res.requires_eval_order_temps)

    if isinstance(node.callee, MemberAccessNode) and node.callee.is_optional:
      m_res = self.get_member_resolution(node.callee)
      member_name = (
        m_res.target_name
        if m_res is not None and m_res.target_name
        else self._mangle_name(node.callee.member)
      )
      use_colon = (
        m_res is not None and m_res.is_instance_method
      ) or self._is_runtime_method_call(node.callee)
      sep = ":" if use_colon else "."
      self.emit("((function(_r) if _r ~= nil then ")
      if needs_temps:
        temp_args = self._format_reordered_slot_temps(node, len(resolved_exprs))
        self.emit(f"return _r{sep}{member_name}({', '.join(temp_args)})")
      else:
        self.emit(f"return _r{sep}{member_name}(")
        self._emit_lua_call_args_list(resolved_exprs, node)
        self.emit(")")
      self.emit(" else return nil end end)(")
      self.visit(node.callee.receiver)
      self.emit("))")
      return

    if isinstance(node.callee, MemberAccessNode):
      from sapphire.semantics.types import (
        FunctionType,
        OptionalType,
        RefType,
        SharedRefType,
      )

      m_res = self.get_member_resolution(node.callee)
      member_name = (
        m_res.target_name
        if m_res is not None and m_res.target_name
        else self._mangle_name(node.callee.member)
      )
      receiver_name = (
        node.callee.receiver.name
        if isinstance(node.callee.receiver, IdentifierNode)
        else None
      )
      mangled_recv = self._mangle_name(receiver_name) if receiver_name else None
      is_rt_method = self._is_runtime_method_call(node.callee)
      if (m_res is not None and m_res.is_instance_method) or is_rt_method:
        use_colon = True
      elif m_res is not None and m_res.is_static_method:
        use_colon = False
      elif isinstance(self.get_inferred_type(node.callee), FunctionType):
        use_colon = False
      else:
        use_colon = not (
          (
            receiver_name
            and (
              receiver_name in self.known_structs
              or receiver_name in self.imported_modules
              or mangled_recv in self.imported_modules
            )
          )
          or isinstance(node.callee.receiver, MemberAccessNode)
        )
      recv_t = self.get_inferred_type(node.callee.receiver)
      if isinstance(recv_t, OptionalType):
        recv_t = recv_t.base_type
      unwrap_smart_ref = (
        use_colon
        and not is_rt_method
        and isinstance(recv_t, (RefType, SharedRefType))
      )
      if needs_temps:
        self.emit("(function() ")
        if use_colon:
          self.emit("local _r = ")
          if unwrap_smart_ref:
            self.emit("_SP_RT._unwrap_read(")
            self.visit(node.callee.receiver)
            self.emit(")")
          else:
            self.visit(node.callee.receiver)
          self.emit("; ")
          temp_args = self._format_reordered_slot_temps(
            node, len(resolved_exprs)
          )
          self.emit(f"return _r:{member_name}({', '.join(temp_args)}) end)()")
        else:
          self.emit("local _f = ")
          self.visit(node.callee.receiver)
          self.emit(f".{member_name}; ")
          temp_args = self._format_reordered_slot_temps(
            node, len(resolved_exprs)
          )
          self.emit(f"return _f({', '.join(temp_args)}) end)()")
        return
      sep = ":" if use_colon else "."
      if unwrap_smart_ref:
        self.emit("_SP_RT._unwrap_read(")
        self.visit(node.callee.receiver)
        self.emit(")")
      else:
        self.visit(node.callee.receiver)
      self.emit(f"{sep}{member_name}(")
    elif needs_temps:
      self.emit("(function() local _f = ")
      self.visit(node.callee)
      self.emit("; ")
      temp_args = self._format_reordered_slot_temps(node, len(resolved_exprs))
      self.emit(f"return _f({', '.join(temp_args)}) end)()")
      return
    else:
      self.visit(node.callee)
      self.emit("(")

    self._emit_lua_call_args_list(resolved_exprs, node)
    self.emit(")")

  def visit_MemberAccessNode(self, node: MemberAccessNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    m_res = self.get_member_resolution(node)
    member_name = (
      m_res.target_name
      if m_res is not None and m_res.target_name
      else self._mangle_name(node.member)
    )
    if node.is_optional:
      self.emit("((function(_r) if _r ~= nil then return _r.")
      self.emit(member_name)
      self.emit(" else return nil end end)(")
      self.visit(node.receiver)
      self.emit("))")
    else:
      self.visit(node.receiver)
      self.emit(f".{member_name}")

  def visit_CloneNode(self, node: CloneNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    self.emit("_SP_RT._clone_helper(")
    self.visit(node.expr)

    if node.initializer_block:
      self.emit(", function(self)")
      self.indent()
      with self.scoped_function_state():
        self.visit(BlockNode(node.initializer_block))
      self.dedent()
      self.newline()
      self.emit("end")
    else:
      if node.arena_expr:
        self.emit(", nil")

    if node.arena_expr:
      self.emit(", ")
      self.visit(node.arena_expr)

    self.emit(")")

  def visit_MoveNode(self, node: MoveNode) -> None:
    m_name = self._identifier_map.get(node.name, self._mangle_name(node.name))
    self._record_move(m_name)
    self.emit(m_name)

  def visit_CopyNode(self, node: CopyNode) -> None:
    from sapphire.semantics.types import OptionalType, RefType, StructType

    inferred = self.get_inferred_type(node.expr)
    is_opt = isinstance(inferred, OptionalType)
    unwrapped = inferred.base_type if is_opt else inferred
    if not is_opt and isinstance(unwrapped, StructType):
      if unwrapped.has_custom_copy or (
        unwrapped.name in self.structs_with_custom_copy
      ):
        self.emit("_SP_RT._unwrap_read(")
        self.visit(node.expr)
        self.emit("):__copy__()")
        return
    if not is_opt and isinstance(unwrapped, RefType):
      self.emit("_SP_RT._sapphire_copy(")
      self.visit(node.expr)
      self.emit(", nil, true)")
      return
    kind, kind_t = self._classify_value_copy(node.expr)
    if kind == "SHALLOW_ARRAY":
      self.emit("_SP_RT._sapphire_copy_array_flat(")
      self.visit(node.expr)
      self.emit(")")
    elif kind == "SHALLOW_MAP":
      self.emit("_SP_RT._sapphire_copy_map_flat(")
      self.visit(node.expr)
      self.emit(")")
    elif kind == "FLAT_STRUCT" and kind_t is not None:
      cls_name = self._mangle_dotted(kind_t.name)
      self.emit(f"{cls_name}._copy(")
      self.visit(node.expr)
      self.emit(")")
    elif (
      isinstance(inferred, StructType)
      and not inferred.is_prototype
      and not self._type_needs_destructor(inferred)
      and inferred.name in self._lua_copyable_structs
      and self._is_local_struct_type(inferred)
    ):
      # Use specialized field-wise `Struct._copy(v)` for acyclic composite
      # structs instead of generic `_SP_RT._sapphire_copy` (`seen = {}` +
      # `pairs()`).
      cls_name = self._mangle_dotted(inferred.name)
      self.emit(f"{cls_name}._copy(")
      self.visit(node.expr)
      self.emit(")")
    elif inferred is not None and self._is_immutable_value_type(inferred):
      self.visit(node.expr)
    else:
      self.emit("_SP_RT._sapphire_copy(")
      self.visit(node.expr)
      self.emit(", nil, true)")

  def _lambda_has_free_local_capture(self, node: LambdaNode) -> bool:
    """Returns True if *node* references any identifier not bound inside the
    lambda or at module top-level (e.g., `self`, outer parameters, or locals).
    Used to guarantee module-scope lambda hoisting never breaks lexical capture.
    """
    from sapphire.parser.ast import (
      ASTNode,
      ForNode,
      HeaderBindingNode,
      VarDeclNode,
    )

    top_names = self._module_top_level_names

    def _walk(cur: Any, bound: frozenset[str]) -> bool:
      if cur is None:
        return False
      if isinstance(cur, IdentifierNode):
        return cur.name not in bound and cur.name not in top_names
      if isinstance(cur, MemberAccessNode):
        return _walk(cur.receiver, bound)
      if isinstance(cur, LambdaNode):
        inner_bound = bound | frozenset(p.name for p in cur.parameters)
        return _walk(cur.body, inner_bound)
      if isinstance(cur, ForNode):
        if _walk(cur.iterable, bound):
          return True
        loop_names = [
          n for n in (cur.loop_var, cur.key_var, cur.val_var) if n
        ]
        inner_bound = bound | frozenset(loop_names)
        return _walk(cur.block, inner_bound)
      if isinstance(cur, BlockNode):
        cur_bound = bound
        for stmt in cur.statements:
          if isinstance(stmt, VarDeclNode):
            if _walk(stmt.exprs, cur_bound):
              return True
            cur_bound = cur_bound | frozenset(stmt.names)
          else:
            if _walk(stmt, cur_bound):
              return True
        return False
      if isinstance(cur, HeaderBindingNode):
        return _walk(cur.expr, bound)
      if isinstance(cur, list):
        return any(_walk(item, bound) for item in cur)
      if isinstance(cur, ASTNode):
        # Track header bindings (if let / guard let / while let) in condition
        # scopes conservatively by adding their bound names to sibling branches.
        extra: set[str] = set()
        for k, v in cur.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, HeaderBindingNode):
            if _walk(v.expr, bound):
              return True
            for n in v.let_names or ([v.let_name] if v.let_name else []):
              extra.add(n)
            continue
          if isinstance(v, list) and any(
            isinstance(x, HeaderBindingNode) for x in v
          ):
            for x in v:
              if isinstance(x, HeaderBindingNode):
                if _walk(x.expr, bound | frozenset(extra)):
                  return True
                for n in x.let_names or ([x.let_name] if x.let_name else []):
                  extra.add(n)
              elif _walk(x, bound | frozenset(extra)):
                return True
            continue
          if isinstance(v, (ASTNode, list)):
            if _walk(v, bound | frozenset(extra)):
              return True
      return False

    init_bound = frozenset(p.name for p in node.parameters)
    return _walk(node.body, init_bound)

  def visit_LambdaNode(self, node: LambdaNode) -> None:
    from sapphire.code_gen.base_transpiler import is_coroutine_func
    from sapphire.semantics.types import (
      CoroutineType,
      FunctionType,
      MultiReturnType,
    )

    params = [self._mangle_name(p.name) for p in node.parameters]
    lam_t = self.get_inferred_type(node)
    is_coro = is_coroutine_func(node) or (
      isinstance(lam_t, FunctionType)
      and isinstance(lam_t.return_type, CoroutineType)
    )
    lam_ret_types: list[Any] = []
    if node.return_type is not None:
      lam_ret_types = [node.return_type]
    elif isinstance(lam_t, FunctionType):
      if isinstance(lam_t.return_type, MultiReturnType):
        lam_ret_types = list(lam_t.return_type.types)
      elif lam_t.return_type is not None:
        lam_ret_types = [lam_t.return_type]

    # Hoist non-capturing, non-coroutine lambdas inside function/method bodies
    # to module scope so LuaJIT executes a constant upvalue load (`UGET`)
    # instead of allocating a fresh closure (`NYI: bytecode FNEW`) on every
    # call/frame (e.g., `entries.sort(by = ...)` inside 60 FPS draw loops).
    caps = (
      self.semantic_context.closure_captures.get(node)
      if self.semantic_context is not None
      else None
    )
    can_hoist = (
      not is_coro
      and not self.dev_mode
      and self._in_function_depth > 0
      and self.semantic_context is not None
      and caps is not None
      and not caps.read
      and not caps.mutated
      and not self.semantic_context.stack_borrow_symbols.get(node)
      and not self._lambda_has_free_local_capture(node)
    )
    if can_hoist:
      hoist_idx = len(self._hoisted_lambdas) + 1
      hoist_sym = (
        f"_MOD._sp_fn_{hoist_idx}"
        if self._module_ns_names
        else f"_sp_fn_{hoist_idx}"
      )
      with self.scoped_buffer() as buf:
        self.emit(f"function({', '.join(params)})")
        self.indent()
        with (
          self.scoped_function_state(),
          self.bind_var_param_boxes(
            node.parameters, "[1]", inherit_outer=False
          ),
        ):
          self._current_return_types = lam_ret_types
          if isinstance(node.body, BlockNode):
            self.visit(node.body)
          else:
            if self._contains_liftable_expr(node.body, include_moves=True):
              self._lift_match_expressions(node.body)
            self.newline()
            self.emit("return ")
            ret_t = lam_ret_types[0] if lam_ret_types else None
            self._emit_nested_opt_wrapped_lua(
              node.body, ret_t, copy_fixed_array=True
            )
        self.dedent()
        self.newline()
        self.emit("end")
      self._hoisted_lambdas.append((hoist_sym, buf.get_output()))
      self.emit(hoist_sym)
      return

    self.emit(f"(function({', '.join(params)})")
    self.indent()
    with (
      self.scoped_function_state(),
      self.bind_var_param_boxes(node.parameters, "[1]", inherit_outer=True),
    ):
      self._current_return_types = lam_ret_types
      if is_coro:
        self.newline()
        if params:
          self.emit(
            f"return _SP_RT._Coroutine.create(function({', '.join(params)})"
          )
        else:
          self.emit("return _SP_RT._Coroutine.create(function()")
        self.indent()
        if isinstance(node.body, BlockNode):
          self.visit(node.body)
        else:
          if self._contains_liftable_expr(node.body, include_moves=True):
            self._lift_match_expressions(node.body)
          self.newline()
          self.emit("return ")
          self.visit(node.body)
        self.dedent()
        self.newline()
        if params:
          self.emit(f"end, {', '.join(params)})")
        else:
          self.emit("end)")
      elif isinstance(node.body, BlockNode):
        self.visit(node.body)
      else:
        if self._contains_liftable_expr(node.body, include_moves=True):
          self._lift_match_expressions(node.body)
        self.newline()
        self.emit("return ")
        ret_t = lam_ret_types[0] if lam_ret_types else None
        self._emit_nested_opt_wrapped_lua(
          node.body, ret_t, copy_fixed_array=True
        )
    self.dedent()
    self.newline()
    self.emit("end)")

  def visit_ArrayLiteralNode(self, node: ArrayLiteralNode) -> None:
    from sapphire.semantics.types import OptionalType

    arr_t = self.get_inferred_type(node)
    elem_t = arr_t.element_type if isinstance(arr_t, ArrayType) else None
    is_opt_arr = isinstance(elem_t, OptionalType)
    self.emit("{")
    for idx, elem in enumerate(node.elements):
      if idx > 0:
        self.emit(", ")
      wraps = self._nested_opt_wraps(elem, elem_t)
      if wraps > 0:
        self.emit("_SP_RT._some(" * wraps)
        self._emit_fixed_array_value(elem)
        self.emit(")" * wraps)
      else:
        self._emit_opt_wrapped(
          elem, is_optional_slot=is_opt_arr, copy_fixed_array=True
        )
    self.emit("}")

  def visit_MapLiteralNode(self, node: MapLiteralNode) -> None:
    from sapphire.semantics.types import OptionalType

    map_t = self.get_inferred_type(node)
    val_t = map_t.value_type if isinstance(map_t, MapType) else None
    is_opt_map = isinstance(val_t, OptionalType)
    self.emit("{")
    for idx, entry in enumerate(node.entries):
      if idx > 0:
        self.emit(", ")
      self.emit("[")
      self.visit(entry.key)
      self.emit("] = ")
      wraps = self._nested_opt_wraps(entry.value, val_t)
      if wraps > 0:
        self.emit("_SP_RT._some(" * wraps)
        self._emit_fixed_array_value(entry.value)
        self.emit(")" * wraps)
      else:
        self._emit_opt_wrapped(
          entry.value, is_optional_slot=is_opt_map, copy_fixed_array=True
        )
    self.emit("}")

  def visit_IndexExprNode(self, node: IndexExprNode) -> None:
    from sapphire.semantics.types import OptionalType

    recv_t = _unwrap_ref_opt_type(self.get_inferred_type(node.array))
    if isinstance(recv_t, MapType):
      self.emit("_SP_RT._sapphire_map_at(")
      self.visit(node.array)
      self.emit(", ")
      self.visit(node.index)
      self.emit(")")
      return

    at_fn = (
      "_SP_RT._sapphire_array_at_val"
      if isinstance(recv_t, ArrayType)
      and not isinstance(recv_t.element_type, OptionalType)
      else "_SP_RT._sapphire_array_at"
    )
    self.emit(f"{at_fn}(")
    self.visit(node.array)
    self.emit(", ")
    self.visit(node.index)
    self.emit(")")

  def visit_StructInitializerNode(self, node: StructInitializerNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return

    from sapphire.semantics.types import StructType

    st_t = self.get_inferred_type(node)
    st_fields = st_t.fields if isinstance(st_t, StructType) else {}
    field_names_by_idx = list(st_fields.keys())
    if node.arena_expr:
      self.visit(node.arena_expr)
      self.emit(":register(")

    mangled_struct = self._mangle_dotted(node.struct_name)
    plan = self.get_struct_init_plan(node)
    resolved_exprs = plan.resolved_field_exprs if plan is not None else None
    if resolved_exprs is not None and plan is not None:
      opt_explicit_defaults = plan.optional_explicit_default_slots
      last_needed = -1
      for idx, expr in enumerate(resolved_exprs):
        if expr is not None or idx in opt_explicit_defaults:
          last_needed = idx

      if plan.requires_eval_order_temps:
        self.emit("(function() ")
        for f_idx, f_arg in enumerate(node.fields):
          slot = (
            plan.eval_order_slots[f_idx]
            if f_idx < len(plan.eval_order_slots)
            else f_idx
          )
          f_t = (
            st_fields[field_names_by_idx[slot]].field_type
            if slot < len(field_names_by_idx)
            else None
          )
          self.emit(f"local _a{f_idx} = ")
          self._emit_nested_opt_wrapped_lua(
            f_arg.expr, f_t, copy_fixed_array=True
          )
          self.emit("; ")
        slot_to_temp = {
          slot: f"_a{f_idx}"
          for f_idx, slot in enumerate(plan.eval_order_slots)
        }
        args_out: list[str] = []
        for idx in range(last_needed + 1):
          if idx in slot_to_temp:
            args_out.append(slot_to_temp[idx])
          elif idx in opt_explicit_defaults:
            args_out.append("_SP_RT._SP_UNSET")
          else:
            args_out.append("nil")
        self.emit(f"return {mangled_struct}._new({', '.join(args_out)}) end)()")
      else:
        self.emit(f"{mangled_struct}._new(")
        for idx in range(last_needed + 1):
          if idx > 0:
            self.emit(", ")
          expr = resolved_exprs[idx]
          if expr is not None:
            f_t = (
              st_fields[field_names_by_idx[idx]].field_type
              if idx < len(field_names_by_idx)
              else None
            )
            self._emit_nested_opt_wrapped_lua(expr, f_t, copy_fixed_array=True)
          elif idx in opt_explicit_defaults:
            self.emit("_SP_RT._SP_UNSET")
          else:
            self.emit("nil")
        self.emit(")")
    else:
      self.emit(f"{mangled_struct}.init({{")
      for idx, arg in enumerate(node.fields):
        if idx > 0:
          self.emit(", ")
        if arg.name:
          self.emit(f"{self._mangle_name(arg.name)} = ")
          f_obj = st_fields.get(arg.name)
          f_t = f_obj.field_type if f_obj is not None else None
        else:
          self.emit(f"[{idx + 1}] = ")
          f_t = (
            st_fields[field_names_by_idx[idx]].field_type
            if idx < len(field_names_by_idx)
            else None
          )
        wraps = self._nested_opt_wraps(arg.expr, f_t)
        if wraps > 0:
          self.emit("_SP_RT._some(" * wraps)
          self._emit_fixed_array_value(arg.expr)
          self.emit(")" * wraps)
        else:
          self._emit_opt_wrapped(arg.expr, copy_fixed_array=True)
      self.emit("})")

    if node.arena_expr:
      self.emit(")")
