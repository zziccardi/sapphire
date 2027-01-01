"""Call expression and argument-list codegen for LuaTranspiler.

Extracted from `sapphire/code_gen/lua_expr_emitter.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.code_gen.intrinsics import IntrinsicRegistry
from sapphire.code_gen.lua_lowering_helpers import (
  classify_smart_ref_unwrap,
  get_local_proto_static_class,
  smart_ref_unwrap_prefix,
)
from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  IdentifierNode,
  LiteralNode,
  MemberAccessNode,
)

if TYPE_CHECKING:
  from sapphire.code_gen.lua_transpiler import (
    LuaTranspiler as _LuaTranspilerBase,
  )
else:
  _LuaTranspilerBase = object


class LuaCallMixin(_LuaTranspilerBase):
  """Emits Lua call expressions, optional-default args, and temp slots."""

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

  def _emit_smart_ref_receiver(
    self, receiver: ASTNode, smart_ref_kind: Any
  ) -> None:
    """Emits *receiver*, wrapped in a loop-free smart-ref unwrapper if any."""
    if smart_ref_kind is not None:
      self.emit(smart_ref_unwrap_prefix(smart_ref_kind))
      self.visit(receiver)
      self.emit(")")
    else:
      self.visit(receiver)

  def _emit_member_call_with_temps(
    self,
    node: CallNode,
    member_name: str,
    resolved_exprs: list[ASTNode],
    *,
    use_colon: bool,
    smart_ref_kind: Any,
    proto_cls: str | None,
  ) -> None:
    """Emits an inline temp-evaluated member call (unlifted fallback path)."""
    assert isinstance(node.callee, MemberAccessNode)
    self.emit("(function() ")
    if use_colon:
      self.emit("local _r = ")
      self._emit_smart_ref_receiver(node.callee.receiver, smart_ref_kind)
      self.emit("; ")
      temp_args = self._format_reordered_slot_temps(node, len(resolved_exprs))
      if proto_cls is not None:
        call_args = ", ".join(["_r", *temp_args])
        self.emit(f"return {proto_cls}.{member_name}({call_args}) end)()")
      else:
        self.emit(f"return _r:{member_name}({', '.join(temp_args)}) end)()")
    else:
      self.emit("local _f = ")
      self._emit_smart_ref_receiver(node.callee.receiver, smart_ref_kind)
      self.emit(f".{member_name}; ")
      temp_args = self._format_reordered_slot_temps(node, len(resolved_exprs))
      self.emit(f"return _f({', '.join(temp_args)}) end)()")

  def _emit_optional_member_call_fallback(
    self,
    node: CallNode,
    resolved_exprs: list[ASTNode],
    *,
    needs_temps: bool,
  ) -> None:
    """Emits unlifted optional-chain call fallback (`recv?.method(...)`)."""
    assert isinstance(node.callee, MemberAccessNode)
    m_res = self.get_member_resolution(node.callee)
    member_name = (
      m_res.target_name
      if m_res is not None and m_res.target_name
      else self._mangle_name(node.callee.member)
    )
    is_rt_method = self._is_runtime_method_call(node.callee)
    use_colon = (m_res is not None and m_res.is_instance_method) or is_rt_method
    sep = ":" if use_colon else "."
    opt_unwrap_kind = (
      None
      if is_rt_method
      else classify_smart_ref_unwrap(
        self.get_inferred_type(node.callee.receiver)
      )
    )
    recv_expr = (
      f"{smart_ref_unwrap_prefix(opt_unwrap_kind)}_r)"
      if opt_unwrap_kind is not None
      else "_r"
    )
    self.emit("((function(_r) if _r ~= nil then ")
    if needs_temps:
      temp_args = self._format_reordered_slot_temps(node, len(resolved_exprs))
      self.emit(f"return {recv_expr}{sep}{member_name}({', '.join(temp_args)})")
    else:
      self.emit(f"return {recv_expr}{sep}{member_name}(")
      self._emit_lua_call_args_list(resolved_exprs, node)
      self.emit(")")
    self.emit(" else return nil end end)(")
    self.visit(node.callee.receiver)
    self.emit("))")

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

    self._record_borrowed_call_moves(node)

    resolved_exprs = c_res.resolved_arguments if c_res is not None else None
    if resolved_exprs is None:
      resolved_exprs = [arg.expr for arg in node.arguments]
    needs_temps = bool(c_res is not None and c_res.requires_eval_order_temps)

    if isinstance(node.callee, MemberAccessNode) and self._is_optional_member(
      node.callee
    ):
      self._emit_optional_member_call_fallback(
        node, resolved_exprs, needs_temps=needs_temps
      )
      return

    if isinstance(node.callee, MemberAccessNode):
      from sapphire.semantics.types import FunctionType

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
      elif (m_res is not None and m_res.is_static_method) or isinstance(
        self.get_inferred_type(node.callee), FunctionType
      ):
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
          or (
            isinstance(node.callee.receiver, MemberAccessNode)
            and id(node.callee.receiver) not in self._lifted_short_circuits
          )
        )
      recv_t = self.get_inferred_type(node.callee.receiver)
      smart_ref_kind = (
        None
        if is_rt_method or (m_res is not None and m_res.is_static_method)
        else classify_smart_ref_unwrap(recv_t)
      )
      proto_cls = (
        get_local_proto_static_class(self, node.callee.receiver)
        if use_colon and not is_rt_method and smart_ref_kind is None
        else None
      )
      if needs_temps:
        self._emit_member_call_with_temps(
          node,
          member_name,
          resolved_exprs,
          use_colon=use_colon,
          smart_ref_kind=smart_ref_kind,
          proto_cls=proto_cls,
        )
        return
      if proto_cls is not None:
        self.emit(f"{proto_cls}.{member_name}(")
        self.visit(node.callee.receiver)
        if resolved_exprs or self._get_callee_opt_default_slots(node):
          self.emit(", ")
          self._emit_lua_call_args_list(resolved_exprs, node)
        self.emit(")")
        return
      sep = ":" if use_colon else "."
      self._emit_smart_ref_receiver(node.callee.receiver, smart_ref_kind)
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
