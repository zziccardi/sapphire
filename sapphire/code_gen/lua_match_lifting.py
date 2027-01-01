"""Match-expression lifting for Lua 5.1 / LuaJIT code generation.

Extracted from `sapphire/code_gen/lua_stmt_lifting.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  FuncDeclNode,
  IndexExprNode,
  LambdaNode,
  MatchExprNode,
  MemberAccessNode,
  OptionalTypeNode,
  StructInitializerNode,
  TernaryExprNode,
  VarDeclNode,
)

_OPTIONAL_CAST_FN_MAP = {
  "float": "_SP_RT._sapphire_cast_float",
  "int": "_SP_RT._sapphire_cast_int",
  "bool": "_SP_RT._sapphire_cast_bool",
  "String": "_SP_RT._tostring",
}


def _get_optional_cast_fn(node: CastExprNode) -> str | None:
  """Returns the Lua cast helper for an optional primitive cast, or None."""
  if not isinstance(node.target_type, OptionalTypeNode):
    return None
  inner: Any = node.target_type
  while isinstance(inner, OptionalTypeNode):
    inner = inner.base_type
  target = inner.name if isinstance(inner, BasicTypeNode) else str(inner)
  return _OPTIONAL_CAST_FN_MAP.get(target)


if TYPE_CHECKING:
  from sapphire.code_gen.lua_transpiler import (
    LuaTranspiler as _LuaTranspilerBase,
  )
else:
  _LuaTranspilerBase = object


class LuaMatchLiftingMixin(_LuaTranspilerBase):
  """Lifts Sapphire match expressions into flat Lua control flow."""

  def _lift_reordered_named_call_args(
    self, node: CallNode, *, hoist_receiver: bool
  ) -> bool:
    """Hoists receiver and arguments of reordered named-arg intrinsic calls in
    source order into straight-line `local` temps so `emit_in_call_order`
    never emits a `(function(...) ... end)(...)` closure (`FNEW` NYI).
    """
    from sapphire.code_gen.intrinsics import IntrinsicRegistry

    if not IntrinsicRegistry.needs_eval_order_lift("lua", self, node):
      return False
    if hoist_receiver:
      if isinstance(node.callee, MemberAccessNode):
        self._lift_match_expressions(node.callee.receiver)
        if self._can_hoist_member_receiver(node.callee):
          self._hoist_expr_temp(node.callee.receiver, hoist_moves=True)
      else:
        self._lift_match_expressions(node.callee)
        if self._can_hoist_call_callee(node):
          self._hoist_expr_temp(node.callee, hoist_moves=True)
    for arg in node.arguments:
      self._lift_match_expressions(arg.expr)
      self._hoist_expr_temp(arg.expr, hoist_moves=True)
    return True

  def _lift_call_node(self, node: CallNode) -> None:
    """Lifts optional-extract, var-param, and eval-order CallNodes in Lua."""
    from sapphire.code_gen.intrinsics import IntrinsicRegistry
    from sapphire.semantics.types import MultiReturnType

    if self._is_optional_extract_call(node):
      if id(node) not in self._lifted_short_circuits:
        self._emit_lifted_optional_extract(node)
      return
    if self._is_map_get_or_insert_call(node):
      if id(node) not in self._lifted_short_circuits:
        self._emit_lifted_map_get_or_insert(node)
      return
    if self._call_has_var_param_slots(node):
      if (
        id(node) not in self._lifted_short_circuits
        and id(node) not in self._lifted_multi_calls
      ):
        self._emit_lifted_var_call(node)
      return
    if IntrinsicRegistry.has_handler("lua", self, node):
      if self._lift_reordered_named_call_args(node, hoist_receiver=True):
        return
    else:
      c_res = self.get_call_resolution(node)
      ret_t = self.get_inferred_type(node)
      # Lift out-of-order named-argument calls into straight-line `local`
      # temps rather than emitting an inline `(function() ... end)()` IIFE
      # in expression position (FNEW aborts LuaJIT 2.1 trace compilation).
      if (
        c_res is not None
        and c_res.requires_eval_order_temps
        and c_res.resolved_arguments is not None
        and not isinstance(ret_t, MultiReturnType)
        and id(node) not in self._lifted_short_circuits
        and id(node) not in self._lifted_multi_calls
      ):
        self._emit_lifted_eval_order_call(node, c_res)
        return
    any_arg_liftable = any(
      self._contains_liftable_expr(arg.expr, include_moves=False)
      for arg in node.arguments
    )
    if isinstance(node.callee, MemberAccessNode):
      self._lift_match_expressions(node.callee.receiver)
      if any_arg_liftable and self._can_hoist_member_receiver(node.callee):
        self._hoist_expr_temp(node.callee.receiver)
    else:
      self._lift_match_expressions(node.callee)
      if any_arg_liftable and self._can_hoist_call_callee(node):
        self._hoist_expr_temp(node.callee)
    self._lift_sequence_ltr([arg.expr for arg in node.arguments])

  def _lift_ternary_expr(self, node: TernaryExprNode) -> None:
    """Lifts a ternary expression into straight-line `if`/`else` Lua locals."""
    self._lift_match_expressions(node.condition)
    res_t = self.get_inferred_type(node)
    res_var = self._next_temp_name("_sc")
    self.newline()
    self.emit(f"local {res_var}")
    self.newline()
    self.emit("if ")
    self.visit(node.condition)
    self.emit(" then")
    self.indent()
    self._branch_depth += 1
    try:
      self._lift_match_expressions(node.true_expr)
      self.newline()
      self.emit(f"{res_var} = ")
      self._emit_nested_opt_wrapped_lua(
        node.true_expr, res_t, copy_fixed_array=True
      )
      self._drain_pending_null_vars("nil")
    finally:
      self._branch_depth -= 1
    self.dedent()
    self.newline()
    self.emit("else")
    self.indent()
    self._branch_depth += 1
    try:
      self._lift_match_expressions(node.false_expr)
      self.newline()
      self.emit(f"{res_var} = ")
      self._emit_nested_opt_wrapped_lua(
        node.false_expr, res_t, copy_fixed_array=True
      )
      self._drain_pending_null_vars("nil")
    finally:
      self._branch_depth -= 1
    self.dedent()
    self.newline()
    self.emit("end")
    self._lifted_short_circuits[id(node)] = res_var

  def _lift_short_circuit_binop(self, node: BinaryOpNode) -> None:
    """Lifts `??`, `&&`, and `||` when lazy RHS lifting or unwrap is needed."""
    if not (
      node.op == "??"
      or self._contains_liftable_expr(node.right, include_moves=True)
    ):
      self._lift_match_expressions(node.left)
      self._lift_match_expressions(node.right)
      return

    self._lift_match_expressions(node.left)
    res_t = self.get_inferred_type(node)
    res_var = self._next_temp_name("_sc")
    self.newline()
    self.emit(f"local {res_var} = ")
    if node.op == "??":
      self._emit_fixed_array_value(node.left)
    else:
      self.visit(node.left)
    self.newline()
    if node.op == "??":
      from sapphire.code_gen.base_transpiler import optional_depth

      is_nested_opt = optional_depth(self.get_inferred_type(node.left)) >= 2
      self.emit(f"if {res_var} == nil then")
    elif node.op == "&&":
      is_nested_opt = False
      self.emit(f"if {res_var} then")
    else:
      is_nested_opt = False
      self.emit(f"if not {res_var} then")
    self.indent()
    self._branch_depth += 1
    try:
      self._lift_match_expressions(node.right)
      self.newline()
      self.emit(f"{res_var} = ")
      if node.op == "??":
        self._emit_nested_opt_wrapped_lua(
          node.right, res_t, copy_fixed_array=True
        )
      else:
        self.visit(node.right)
      self._drain_pending_null_vars("nil")
    finally:
      self._branch_depth -= 1
    self.dedent()
    if is_nested_opt:
      self.newline()
      self.emit("else")
      self.indent()
      self.newline()
      self.emit(f"{res_var} = {res_var}.v")
      self.dedent()
    self.newline()
    self.emit("end")
    self._lifted_short_circuits[id(node)] = res_var

  def _lift_optional_call_expr(self, node: CallNode) -> None:
    """Lifts optional-chained `recv?.method(...)` into nil-guarded Lua flow."""
    assert isinstance(node.callee, MemberAccessNode)
    self._lift_match_expressions(node.callee.receiver)
    recv_tmp = self._next_temp_name("_opt_r")
    res_var = self._next_temp_name("_opt_res")
    self.newline()
    self.emit(f"local {recv_tmp} = ")
    self.visit(node.callee.receiver)
    self.newline()
    self.emit(f"local {res_var} = nil")
    self.newline()
    self.emit(f"if {recv_tmp} ~= nil then")
    self.indent()
    self._branch_depth += 1
    try:
      with self.scoped_non_optional_member(node.callee, recv_tmp):
        if self._is_map_get_or_insert_call(node):
          self._emit_lifted_map_get_or_insert(node)
          goi_res = self._lifted_short_circuits.pop(id(node), None)
          if goi_res is not None:
            self.newline()
            self.emit(f"{res_var} = {goi_res}")
        elif self._call_has_var_param_slots(node):
          self._emit_lifted_var_call(node)
          var_res = self._lifted_short_circuits.pop(id(node), None)
          if var_res is not None:
            self.newline()
            self.emit(f"{res_var} = {var_res}")
        else:
          from sapphire.code_gen.intrinsics import IntrinsicRegistry

          # Lift reordered named-argument optional calls into straight-line
          # temporaries so `visit_CallNode` never emits a LuaJIT-hostile IIFE.
          c_res = self.get_call_resolution(node)
          if (
            not IntrinsicRegistry.has_handler("lua", self, node)
            and c_res is not None
            and c_res.requires_eval_order_temps
            and c_res.resolved_arguments is not None
          ):
            self._emit_lifted_eval_order_call(node, c_res)
            eo_res = self._lifted_short_circuits.pop(id(node), None)
            if eo_res is not None:
              self.newline()
              self.emit(f"{res_var} = {eo_res}")
          else:
            if not (
              IntrinsicRegistry.has_handler("lua", self, node)
              and self._lift_reordered_named_call_args(
                node, hoist_receiver=False
              )
            ):
              self._lift_sequence_ltr([arg.expr for arg in node.arguments])
            self.newline()
            self.emit(f"{res_var} = ")
            self.visit(node)
        self._drain_pending_null_vars("nil")
    finally:
      self._branch_depth -= 1
    self.dedent()
    self.newline()
    self.emit("end")
    self._lifted_short_circuits[id(node)] = res_var

  def _lift_optional_member_expr(self, node: MemberAccessNode) -> None:
    """Lifts optional-chained `recv?.field` into a nil-guarded Lua local."""
    from sapphire.code_gen.lua_lowering_helpers import (
      classify_smart_ref_unwrap,
      smart_ref_unwrap_prefix,
    )

    self._lift_match_expressions(node.receiver)
    recv_tmp = self._next_temp_name("_opt_r")
    res_var = self._next_temp_name("_opt_res")
    m_res = self.get_member_resolution(node)
    member_name = (
      m_res.target_name
      if m_res is not None and m_res.target_name
      else self._mangle_name(node.member)
    )
    smart_ref_kind = (
      None
      if self._is_runtime_method_call(node)
      else classify_smart_ref_unwrap(self.get_inferred_type(node.receiver))
    )
    recv_expr = (
      f"{smart_ref_unwrap_prefix(smart_ref_kind)}{recv_tmp})"
      if smart_ref_kind is not None
      else recv_tmp
    )
    self.newline()
    self.emit(f"local {recv_tmp} = ")
    self.visit(node.receiver)
    self.newline()
    self.emit(f"local {res_var} = nil")
    self.newline()
    self.emit(f"if {recv_tmp} ~= nil then")
    self.indent()
    self.newline()
    self.emit(f"{res_var} = {recv_expr}.{member_name}")
    self.dedent()
    self.newline()
    self.emit("end")
    self._lifted_short_circuits[id(node)] = res_var

  def _lift_optional_cast_expr(self, node: CastExprNode) -> bool:
    """Lifts optional primitive casts (`x as int?`) into nil-guarded locals."""
    cast_fn = _get_optional_cast_fn(node)
    if cast_fn is None:
      return False
    from sapphire.semantics.types import OptionalType, PrimitiveType

    src_t = self.get_inferred_type(node.expr)
    src_base = src_t
    while isinstance(src_base, OptionalType):
      src_base = src_base.base_type
    inner: Any = node.target_type
    while isinstance(inner, OptionalTypeNode):
      inner = inner.base_type
    target = inner.name if isinstance(inner, BasicTypeNode) else str(inner)
    if isinstance(src_base, PrimitiveType) and (
      src_base.name == target
      or (src_base.name == "int" and target == "float")
    ):
      self._lift_match_expressions(node.expr)
      return True
    if (
      target == "int"
      and isinstance(src_base, PrimitiveType)
      and src_base.name == "float"
    ):
      cast_fn = "_SP_RT._sapphire_trunc"
    wraps = self._nested_opt_wraps(
      node.expr, self.get_inferred_type(node), node.target_type
    )
    self._lift_match_expressions(node.expr)
    res_var = self._next_temp_name("_sc")
    self.newline()
    self.emit(f"local {res_var} = ")
    self.visit(node.expr)
    self.newline()
    self.emit(f"if {res_var} ~= nil then")
    self.indent()
    self.newline()
    self.emit(f"{res_var} = {cast_fn}({res_var})")
    self.dedent()
    self.newline()
    self.emit("end")
    if wraps > 0:
      self.newline()
      self.emit(
        f"{res_var} = {'_SP_RT._some(' * wraps}{res_var}{')' * wraps}"
      )
    self._lifted_short_circuits[id(node)] = res_var
    return True

  def _lift_clone_expr(self, node: CloneNode) -> None:
    """Lifts `clone x { ... }` initializer blocks without closure allocation."""
    items = [node.expr] + ([node.arena_expr] if node.arena_expr else [])
    self._lift_sequence_ltr(items)
    if not node.initializer_block:
      return
    clone_var = self._next_temp_name("_clone")
    self.newline()
    self.emit(f"local {clone_var} = _SP_RT._clone_helper(")
    self.visit(node.expr)
    if node.arena_expr:
      self.emit(", nil, ")
      self.visit(node.arena_expr)
    self.emit(")")
    prev_id_map = self._identifier_map.copy()
    self._identifier_map["self"] = clone_var
    has_var_decl = any(
      isinstance(s, VarDeclNode) for s in node.initializer_block
    )
    try:
      if has_var_decl:
        self.newline()
        self.emit("do")
        self.indent()
        self.visit(BlockNode(node.initializer_block))
        self.dedent()
        self.newline()
        self.emit("end")
      else:
        self.visit(BlockNode(node.initializer_block))
    finally:
      self._identifier_map = prev_id_map
    self._lifted_short_circuits[id(node)] = clone_var

  def _lift_container_or_generic_node(self, node: Any) -> None:
    """Lifts container literals, struct initializers, lists, or generic ASTs."""
    from sapphire.parser.ast import (
      ArrayLiteralNode,
      InterpolatedStringNode,
      MapLiteralNode,
    )

    if isinstance(node, StructInitializerNode):
      plan = self.get_struct_init_plan(node)
      # Lift out-of-order named-field struct literals into straight-line
      # `local` temps so LuaJIT never sees an inline `(function() ... end)()`
      # closure (FNEW NYI).
      if (
        plan is not None
        and plan.requires_eval_order_temps
        and plan.resolved_field_exprs is not None
      ):
        self._emit_lifted_eval_order_struct_init(node, plan)
        return
      items = [f.expr for f in node.fields]
      if node.arena_expr:
        items.append(node.arena_expr)
      self._lift_sequence_ltr(items)
      return
    if isinstance(node, IndexExprNode):
      self._lift_sequence_ltr([node.array, node.index])
      return
    if isinstance(node, ArrayLiteralNode):
      self._lift_sequence_ltr(node.elements)
      return
    if isinstance(node, MapLiteralNode):
      flat = [
        item for entry in node.entries for item in (entry.key, entry.value)
      ]
      self._lift_sequence_ltr(flat)
      return
    if isinstance(node, InterpolatedStringNode):
      self._lift_sequence_ltr(node.parts)
      return
    if isinstance(node, list):
      self._lift_sequence_ltr(node)
      return
    if isinstance(node, ASTNode):
      for k, v in node.iter_fields():
        if not k.startswith("_") and isinstance(v, (ASTNode, list)):
          self._lift_match_expressions(v)

  def _lift_match_expressions(self, node: Any) -> None:
    """Lifts MatchExprNode and IIFE-prone short-circuit/optional expressions."""
    if node is None or id(node) in self._lifted_short_circuits:
      return
    if isinstance(node, (LambdaNode, FuncDeclNode)):
      return
    if isinstance(node, TernaryExprNode):
      self._lift_ternary_expr(node)
      return
    if isinstance(node, BinaryOpNode):
      if node.op in ("??", "&&", "||"):
        self._lift_short_circuit_binop(node)
      else:
        self._lift_sequence_ltr([node.left, node.right])
      return
    if isinstance(node, CallNode):
      if isinstance(node.callee, MemberAccessNode) and self._is_optional_member(
        node.callee
      ):
        self._lift_optional_call_expr(node)
      else:
        self._lift_call_node(node)
      return
    if isinstance(node, MemberAccessNode) and node.is_optional:
      self._lift_optional_member_expr(node)
      return
    if isinstance(node, CastExprNode) and self._lift_optional_cast_expr(node):
      return
    if isinstance(node, CloneNode):
      self._lift_clone_expr(node)
      return
    if isinstance(node, MatchExprNode):
      if id(node) not in self._lifted_matches:
        self._lifted_matches[id(node)] = self._emit_match_statement(node)
      return
    self._lift_container_or_generic_node(node)
