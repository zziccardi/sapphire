"""Statement lifting, optional casts, and writeback mixin for Lua."""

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
  IdentifierNode,
  IndexExprNode,
  LambdaNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  StructInitializerNode,
  TernaryExprNode,
  VarDeclNode,
  YieldNode,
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

class LuaStmtLiftingMixin(_LuaTranspilerBase):
  """Statement lifting, optional casts, and writeback mixin for Lua."""

  def _expr_has_move(self, node: Any) -> bool:
    """Returns True if *node* contains an unlifted `MoveNode`."""
    if node is None:
      return False
    if (
      id(node) in self._lifted_short_circuits
      or id(node) in self._lifted_matches
    ):
      return False
    if isinstance(node, MoveNode):
      return True
    if isinstance(node, (LambdaNode, FuncDeclNode)):
      return False
    if isinstance(node, list):
      return any(self._expr_has_move(item) for item in node)
    if isinstance(node, ASTNode):
      for k, v in node.iter_fields():
        if k.startswith("_"):
          continue
        if isinstance(v, (ASTNode, list)) and self._expr_has_move(v):
          return True
    return False

  def _contains_liftable_expr(
    self, node: Any, include_moves: bool = False
  ) -> bool:
    """Returns True if *node* contains a liftable expression or (optionally)
    MoveNode.
    """
    if node is None:
      return False
    if isinstance(node, (MatchExprNode, TernaryExprNode)):
      return True
    if isinstance(node, BinaryOpNode) and node.op == "??":
      return True
    if isinstance(node, CallNode) and self._call_has_var_param_slots(node):
      return True
    if isinstance(node, CallNode):
      c_res = self.get_call_resolution(node)
      if c_res is not None and c_res.requires_eval_order_temps:
        return True
    if isinstance(node, StructInitializerNode):
      plan = self.get_struct_init_plan(node)
      if plan is not None and plan.requires_eval_order_temps:
        return True
    if (
      isinstance(node, CallNode)
      and isinstance(node.callee, MemberAccessNode)
      and node.callee.is_optional
    ):
      return True
    if isinstance(node, MemberAccessNode) and node.is_optional:
      return True
    if (
      isinstance(node, CastExprNode) and _get_optional_cast_fn(node) is not None
    ):
      return True
    if isinstance(node, MoveNode):
      return include_moves
    if isinstance(node, (LambdaNode, FuncDeclNode)):
      return False
    if isinstance(node, CloneNode):
      if node.initializer_block:
        return True
      return self._contains_liftable_expr(
        node.expr, include_moves=include_moves
      ) or (
        bool(node.arena_expr)
        and self._contains_liftable_expr(
          node.arena_expr, include_moves=include_moves
        )
      )
    if isinstance(node, list):
      return any(
        self._contains_liftable_expr(item, include_moves=include_moves)
        for item in node
      )
    if isinstance(node, ASTNode):
      for k, v in node.iter_fields():
        if k.startswith("_"):
          continue
        if isinstance(v, (ASTNode, list)):
          if self._contains_liftable_expr(v, include_moves=include_moves):
            return True
    return False

  def _stmt_contains_match_yield(self, node: Any) -> bool:
    """Returns True if *node* contains a YieldNode targeting the current match
    arm.
    """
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
        if isinstance(v, (ASTNode, list)):
          if self._stmt_contains_match_yield(v):
            return True
    return False

  def _arm_needs_done_flag(self, body: Any) -> bool:
    """Returns True if a match block arm can yield before the end of the block.
    """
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

  def _hoist_expr_temp(self, expr: Any) -> None:
    """Hoists *expr* into a temporary local to preserve left-to-right order."""
    from sapphire.parser.ast import LiteralNode
    from sapphire.semantics.types import MultiReturnType

    if expr is None or isinstance(expr, (LiteralNode, LambdaNode, MoveNode)):
      return
    if (
      id(expr) in self._lifted_short_circuits
      or id(expr) in self._lifted_matches
      or id(expr) in self._lifted_multi_calls
    ):
      return
    inferred = self.get_inferred_type(expr)
    if isinstance(inferred, MultiReturnType):
      return
    ev_tmp = self._next_temp_name("_ev")
    self.newline()
    self.emit(f"local {ev_tmp} = ")
    self.visit(expr)
    self._drain_pending_null_vars("nil")
    self._lifted_short_circuits[id(expr)] = ev_tmp

  def _lift_sequence_ltr(self, items: list[Any]) -> None:
    """Lifts *items* left-to-right, hoisting preceding operands before lifts."""
    last_liftable = -1
    for idx, item in enumerate(items):
      if self._contains_liftable_expr(item, include_moves=False):
        last_liftable = idx
    if last_liftable <= 0:
      for item in items:
        self._lift_match_expressions(item)
      return
    for idx, item in enumerate(items):
      self._lift_match_expressions(item)
      if idx < last_liftable:
        self._hoist_expr_temp(item)

  def _can_hoist_member_receiver(self, member_node: MemberAccessNode) -> bool:
    """Returns True if *member_node.receiver* is a runtime value safe to hoist.
    """
    from sapphire.parser.ast import LiteralNode
    from sapphire.semantics.symbol_table import ModuleType
    from sapphire.semantics.types import EnumType

    recv = member_node.receiver
    if isinstance(recv, LiteralNode):
      return False
    m_res = self.get_member_resolution(member_node)
    if m_res is not None and m_res.is_static_method:
      return False
    if isinstance(recv, IdentifierNode):
      mangled = self._mangle_name(recv.name)
      if (
        recv.name in self.known_structs
        or recv.name in self.imported_modules
        or mangled in self.imported_modules
        or recv.name in self._known_enums
        or recv.name in ("String", "Arena", "Ref", "SharedRef", "WeakRef")
      ):
        return False
    recv_t = self.get_inferred_type(recv)
    if isinstance(recv_t, (ModuleType, EnumType)):
      return False
    return True

  def _can_hoist_call_callee(self, node: CallNode) -> bool:
    """Returns True if a non-member call's callee can be hoisted into a temp."""
    from sapphire.parser.ast import LiteralNode

    callee = node.callee
    if isinstance(callee, (LiteralNode, MemberAccessNode)):
      return False
    if self._is_struct_constructor_call(node):
      return False
    if isinstance(callee, IdentifierNode) and callee.name in (
      "print",
      "range",
      "assert",
      "Arena",
      "Ref",
      "SharedRef",
      "WeakRef",
      "String",
    ):
      return False
    return True

  def _lift_target_subexprs(self, targets: list[Any]) -> None:
    """Lifts sub-expressions inside assignment targets without hoisting lvalues.
    """
    for t in targets:
      if isinstance(t, MemberAccessNode):
        self._lift_match_expressions(t.receiver)
      elif isinstance(t, IndexExprNode):
        self._lift_sequence_ltr([t.array, t.index])

  def _call_has_var_param_slots(self, node: CallNode) -> bool:
    """Returns True if *node* passes at least one boxed `var` param in Lua."""
    return bool(self._get_boxed_var_param_slots(node))

  def _emit_lifted_var_call(self, node: CallNode) -> None:
    """Lifts a `CallNode` with boxed `var` arguments into box-wrap + call +
    writeback statements.

    Rationale: Wrapping each boxed `var` argument in a 1-element `{val}` box
    avoids rewriting return tuples, preserves early/multiple returns, and keeps
    first-class function/closure/trait ABIs uniform. Non-reassigned table/struct
    `var` parameters on statically resolved non-trait functions/methods are
    excluded by `_get_boxed_var_param_slots` and passed directly by reference.
    """
    from sapphire.semantics.types import MultiReturnType

    call_res = self.get_call_resolution(node)
    boxed_slots = self._get_boxed_var_param_slots(node)
    if not call_res or not boxed_slots:
      return
    resolved_args = call_res.resolved_arguments or []
    eval_slots = call_res.eval_order_slots or []

    # Lift & hoist callee/receiver before evaluating args in source order.
    if isinstance(node.callee, MemberAccessNode):
      self._lift_match_expressions(node.callee.receiver)
      if self._can_hoist_member_receiver(node.callee):
        self._hoist_expr_temp(node.callee.receiver)
    else:
      self._lift_match_expressions(node.callee)
      if self._can_hoist_call_callee(node):
        self._hoist_expr_temp(node.callee)

    var_boxes: dict[int, str] = {}
    writebacks: list[tuple[Any, ...]] = []

    def _box_var_slot(slot_idx: int, expr: ASTNode) -> None:
      if isinstance(expr, MemberAccessNode):
        self._lift_match_expressions(expr.receiver)
      elif isinstance(expr, IndexExprNode):
        self._lift_sequence_ltr([expr.array, expr.index])
      elif not isinstance(expr, IdentifierNode):
        self._lift_match_expressions(expr)

      if (
        isinstance(expr, IdentifierNode) and expr.name in self._var_param_boxes
      ):
        var_boxes[slot_idx] = self._var_param_boxes[expr.name]
      elif isinstance(expr, IdentifierNode):
        box = self._next_temp_name("_vb")
        target_name = self._resolve_var_name(expr.name)
        self.newline()
        self.emit(f"local {box} = {{{target_name}}}")
        var_boxes[slot_idx] = box
        writebacks.append(("ident", expr, target_name, box))
      elif isinstance(expr, MemberAccessNode):
        obj_tmp = self._next_temp_name("_vobj")
        self.newline()
        self.emit(f"local {obj_tmp} = ")
        self.visit(expr.receiver)
        member = self._mangle_name(expr.member)
        init_tmp = self._next_temp_name("_vinit")
        self.newline()
        self.emit(f"local {init_tmp} = {obj_tmp}.{member}")
        box = self._next_temp_name("_vb")
        self.newline()
        self.emit(f"local {box} = {{{init_tmp}}}")
        var_boxes[slot_idx] = box
        writebacks.append(("member", obj_tmp, member, box, init_tmp))
      elif isinstance(expr, IndexExprNode):
        c_tmp = self._next_temp_name("_vc")
        i_tmp = self._next_temp_name("_vi")
        self.newline()
        self.emit(f"local {c_tmp} = ")
        self.visit(expr.array)
        self.newline()
        self.emit(f"local {i_tmp} = ")
        self.visit(expr.index)
        is_map = self._is_map_expr(expr.array)
        is_non_opt_arr = not is_map and self._is_non_opt_array_expr(expr.array)
        getter = (
          "_SP_RT._sapphire_map_at"
          if is_map
          else (
            "_SP_RT._sapphire_array_at_val"
            if is_non_opt_arr
            else "_SP_RT._sapphire_array_at"
          )
        )
        setter = (
          "_SP_RT._sapphire_map_set"
          if is_map
          else (
            "_SP_RT._sapphire_array_set_val"
            if is_non_opt_arr
            else "_SP_RT._sapphire_array_set"
          )
        )
        init_tmp = self._next_temp_name("_vinit")
        self.newline()
        self.emit(f"local {init_tmp} = {getter}({c_tmp}, {i_tmp})")
        box = self._next_temp_name("_vb")
        self.newline()
        self.emit(f"local {box} = {{{init_tmp}}}")
        var_boxes[slot_idx] = box
        writebacks.append(("index", setter, c_tmp, i_tmp, box, init_tmp))
      else:
        box = self._next_temp_name("_vb")
        self.newline()
        self.emit(f"local {box} = {{")
        self.visit(expr)
        self.emit("}")
        var_boxes[slot_idx] = box

    # Evaluate arguments strictly in source order so side effects before a
    # `var` arg run before the `var` box captures its initial value.
    last_active_idx = -1
    for arg_idx, arg in enumerate(node.arguments):
      slot_idx = eval_slots[arg_idx] if arg_idx < len(eval_slots) else arg_idx
      if slot_idx in boxed_slots or self._contains_liftable_expr(
        arg.expr, include_moves=True
      ):
        last_active_idx = arg_idx

    handled_slots: set[int] = set()
    for arg_idx, arg in enumerate(node.arguments):
      slot_idx = eval_slots[arg_idx] if arg_idx < len(eval_slots) else arg_idx
      handled_slots.add(slot_idx)
      if slot_idx in boxed_slots:
        _box_var_slot(slot_idx, arg.expr)
      else:
        self._lift_match_expressions(arg.expr)
        if arg_idx < last_active_idx:
          self._hoist_expr_temp(arg.expr)

    # Box any remaining var slots (e.g. omitted default var params).
    for slot_idx in sorted(boxed_slots):
      if slot_idx in handled_slots or slot_idx >= len(resolved_args):
        continue
      if slot_idx in call_res.omitted_arg_slots:
        continue
      _box_var_slot(slot_idx, resolved_args[slot_idx])

    call_t = self.get_inferred_type(node)
    is_multi = isinstance(call_t, MultiReturnType) and len(call_t.types) > 1
    res_var = self._next_temp_name("_vcall")
    prev_active = getattr(self, "_active_var_call_boxes", None)
    self._active_var_call_boxes = (id(node), var_boxes)
    try:
      self.newline()
      if is_multi:
        self.emit(f"local {res_var} = {{")
        self.visit_CallNode(node)
        self.emit("}")
      else:
        self.emit(f"local {res_var} = ")
        self.visit_CallNode(node)
    finally:
      self._active_var_call_boxes = prev_active

    for wb in writebacks:
      kind = wb[0]
      if kind == "ident":
        _, expr, target_name, box = wb
        self.newline()
        self.emit(f"{target_name} = {box}[1]")
        self._emit_writebacks([expr])
      elif kind == "member":
        _, obj_tmp, member, box, init_tmp = wb
        self.newline()
        self.emit(
          f"if {box}[1] ~= {init_tmp} then {obj_tmp}.{member} = {box}[1] end"
        )
      elif kind == "index":
        _, setter, c_tmp, i_tmp, box, init_tmp = wb
        self.newline()
        self.emit(
          f"if {box}[1] ~= {init_tmp} then "
          f"{setter}({c_tmp}, {i_tmp}, {box}[1]) end"
        )

    if is_multi:
      assert isinstance(call_t, MultiReturnType)
      self._lifted_multi_calls[id(node)] = (res_var, len(call_t.types))
    else:
      self._lifted_short_circuits[id(node)] = res_var

  def _lift_match_expressions(self, node: Any) -> None:
    """Lifts MatchExprNode and IIFE-prone short-circuit/optional expressions."""
    from sapphire.parser.ast import (
      ArrayLiteralNode,
      InterpolatedStringNode,
      MapLiteralNode,
      StructInitializerNode,
    )

    if node is None:
      return

    if isinstance(node, TernaryExprNode):
      if id(node) not in self._lifted_short_circuits:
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
      return

    if isinstance(node, BinaryOpNode) and node.op in ("??", "&&", "||"):
      if node.op == "??" or self._contains_liftable_expr(
        node.right, include_moves=True
      ):
        if id(node) not in self._lifted_short_circuits:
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

            is_nested_opt = (
              optional_depth(self.get_inferred_type(node.left)) >= 2
            )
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
        return
      self._lift_match_expressions(node.left)
      self._lift_match_expressions(node.right)
      return

    if isinstance(node, BinaryOpNode):
      self._lift_sequence_ltr([node.left, node.right])
      return

    if (
      isinstance(node, CallNode)
      and isinstance(node.callee, MemberAccessNode)
      and node.callee.is_optional
    ):
      if id(node) not in self._lifted_short_circuits:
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
        orig_recv = node.callee.receiver
        orig_opt = node.callee.is_optional
        try:
          recv_id = IdentifierNode(recv_tmp)
          orig_t = self.get_inferred_type(orig_recv)
          if orig_t is not None and self.semantic_context is not None:
            self.semantic_context.record_type(recv_id, orig_t)
          node.callee.receiver = recv_id
          node.callee.is_optional = False
          if self._call_has_var_param_slots(node):
            self._emit_lifted_var_call(node)
            var_res = self._lifted_short_circuits.pop(id(node), None)
            if var_res is not None:
              self.newline()
              self.emit(f"{res_var} = {var_res}")
          else:
            self._lift_sequence_ltr([arg.expr for arg in node.arguments])
            self.newline()
            self.emit(f"{res_var} = ")
            self.visit(node)
          self._drain_pending_null_vars("nil")
        finally:
          node.callee.receiver = orig_recv
          node.callee.is_optional = orig_opt
          self._branch_depth -= 1
        self.dedent()
        self.newline()
        self.emit("end")
        self._lifted_short_circuits[id(node)] = res_var
      return

    if isinstance(node, CallNode) and self._call_has_var_param_slots(node):
      if (
        id(node) not in self._lifted_short_circuits
        and id(node) not in self._lifted_multi_calls
      ):
        self._emit_lifted_var_call(node)
      return

    if isinstance(node, CallNode):
      from sapphire.semantics.types import MultiReturnType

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
      return

    if isinstance(node, StructInitializerNode):
      plan = self.get_struct_init_plan(node)
      # Lift out-of-order named-field struct literals into straight-line
      # `local` temps so LuaJIT never sees an inline `(function() ... end)()`
      # closure (FNEW NYI).
      if (
        plan is not None
        and plan.requires_eval_order_temps
        and plan.resolved_field_exprs is not None
        and id(node) not in self._lifted_short_circuits
      ):
        self._emit_lifted_eval_order_struct_init(node, plan)
        return

    if isinstance(node, MemberAccessNode) and node.is_optional:
      if id(node) not in self._lifted_short_circuits:
        self._lift_match_expressions(node.receiver)
        recv_tmp = self._next_temp_name("_opt_r")
        res_var = self._next_temp_name("_opt_res")
        m_res = self.get_member_resolution(node)
        member_name = (
          m_res.target_name
          if m_res is not None and m_res.target_name
          else self._mangle_name(node.member)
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
        self.emit(f"{res_var} = {recv_tmp}.{member_name}")
        self.dedent()
        self.newline()
        self.emit("end")
        self._lifted_short_circuits[id(node)] = res_var
      return

    if isinstance(node, CastExprNode):
      cast_fn = _get_optional_cast_fn(node)
      if cast_fn is not None:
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
          return
        if (
          target == "int"
          and isinstance(src_base, PrimitiveType)
          and src_base.name == "float"
        ):
          cast_fn = "_SP_RT._sapphire_trunc"
        wraps = self._nested_opt_wraps(
          node.expr, self.get_inferred_type(node), node.target_type
        )
        if id(node) not in self._lifted_short_circuits:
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
        return

    if isinstance(node, (LambdaNode, FuncDeclNode)):
      return

    if isinstance(node, CloneNode):
      items = [node.expr] + ([node.arena_expr] if node.arena_expr else [])
      self._lift_sequence_ltr(items)
      if (
        node.initializer_block
        and id(node) not in self._lifted_short_circuits
      ):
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
      return

    if isinstance(node, MatchExprNode):
      if id(node) not in self._lifted_matches:
        self._lifted_matches[id(node)] = self._emit_match_statement(node)
      return

    if isinstance(node, IndexExprNode):
      self._lift_sequence_ltr([node.array, node.index])
      return

    if isinstance(node, ArrayLiteralNode):
      self._lift_sequence_ltr(node.elements)
      return

    if isinstance(node, MapLiteralNode):
      flat: list[Any] = []
      for entry in node.entries:
        flat.append(entry.key)
        flat.append(entry.value)
      self._lift_sequence_ltr(flat)
      return

    if isinstance(node, InterpolatedStringNode):
      self._lift_sequence_ltr(node.parts)
      return

    if isinstance(node, StructInitializerNode):
      items = [f.expr for f in node.fields]
      if node.arena_expr:
        items.append(node.arena_expr)
      self._lift_sequence_ltr(items)
      return

    if isinstance(node, list):
      self._lift_sequence_ltr(node)
      return

    if isinstance(node, ASTNode):
      for k, v in node.iter_fields():
        if k.startswith("_"):
          continue
        if isinstance(v, (ASTNode, list)):
          self._lift_match_expressions(v)

  def _emit_writebacks(self, targets: list[Any]) -> None:
    """Emits writeback statements for any `if var`/`guard var`/`for var`
    bindings
    in *targets*.
    """
    wb_map = self._unwrap_writebacks
    if not wb_map:
      return
    for target in targets:
      if not isinstance(target, IdentifierNode):
        continue
      m_name = self._identifier_map.get(
        target.name, self._mangle_name(target.name)
      )
      entry = wb_map.get(m_name) or wb_map.get(target.name)
      if not entry:
        continue
      kind = entry[0]
      if kind == "direct_arr_index":
        _, wb_arr, wb_idx, is_opt_elem = entry
        self.newline()
        if is_opt_elem:
          self.emit(f"{wb_arr}[{wb_idx}] = _SP_RT._wrap_opt({m_name})")
        else:
          self.emit(f"{wb_arr}[{wb_idx}] = {m_name}")
      elif kind == "direct_map_index":
        _, wb_map_var, wb_key, is_opt_val = entry
        self.newline()
        if is_opt_val:
          self.emit(f"{wb_map_var}[{wb_key}] = _SP_RT._wrap_opt({m_name})")
        else:
          self.emit(f"{wb_map_var}[{wb_key}] = {m_name}")
      elif kind == "arr_index":
        wb_recv, wb_key = entry[1], entry[2]
        wrap_some = bool(entry[3]) if len(entry) > 3 else False
        rhs = f"_SP_RT._some({m_name})" if wrap_some else m_name
        self.newline()
        self.emit(f"_SP_RT._sapphire_array_set({wb_recv}, {wb_key}, {rhs})")
      elif kind == "map_index":
        wb_recv, wb_key = entry[1], entry[2]
        wrap_some = bool(entry[3]) if len(entry) > 3 else False
        rhs = f"_SP_RT._some({m_name})" if wrap_some else m_name
        self.newline()
        self.emit(f"_SP_RT._sapphire_map_set({wb_recv}, {wb_key}, {rhs})")
      elif kind == "attr":
        wb_recv, attr_name = entry[1], entry[2]
        wrap_some = bool(entry[3]) if len(entry) > 3 else False
        rhs = f"_SP_RT._some({m_name})" if wrap_some else m_name
        self.newline()
        self.emit(f"{wb_recv}.{attr_name} = {rhs}")
      elif kind == "var":
        target_var = entry[1]
        wrap_some = bool(entry[2]) if len(entry) > 2 else False
        rhs = f"_SP_RT._some({m_name})" if wrap_some else m_name
        self.newline()
        self.emit(f"{target_var} = {rhs}")

  def _emit_binding_rhs_and_writeback(
    self, binding: Any, val_var: str
  ) -> tuple | None:
    """Emits evaluation of a header/guard binding into `val_var` and returns
    writeback metadata.
    """
    from sapphire.code_gen.base_transpiler import optional_depth

    bind_depth = optional_depth(self.get_inferred_type(binding.expr))
    wb_container = self.get_writeback_container(binding)
    if wb_container is not None:
      recv_expr, key_expr, is_arr = wb_container
      wb_recv = self._next_temp_name("_wb_recv")
      wb_key = self._next_temp_name("_wb_key")
      self.emit(f"local {wb_recv} = ")
      self.visit(recv_expr)
      self.newline()
      self.emit(f"local {wb_key} = ")
      self.visit(key_expr)
      self.newline()
      if bind_depth >= 2:
        slot_expr = (
          f"_SP_RT._sapphire_array_get_opt({wb_recv}, {wb_key})"
          if is_arr
          else f"_SP_RT._sapphire_map_get_opt({wb_recv}, {wb_key})"
        )
      else:
        slot_expr = (
          f"_SP_RT._sapphire_array_get({wb_recv}, {wb_key})"
          if is_arr
          else f"_SP_RT._sapphire_map_get({wb_recv}, {wb_key})"
        )
      self.emit(f"local {val_var} = {slot_expr}")
      return ("arr_index" if is_arr else "map_index", wb_recv, wb_key, False)

    if binding.is_unwrap and binding.is_mutable:
      needs_some_wb = bind_depth >= 2
      expr = binding.expr
      if isinstance(expr, IdentifierNode):
        target_var = self._identifier_map.get(
          expr.name, self._mangle_name(expr.name)
        )
        self.emit(f"local {val_var} = {target_var}")
        return ("var", target_var, needs_some_wb)
      if isinstance(expr, MemberAccessNode) and not expr.is_optional:
        wb_recv = self._next_temp_name("_wb_recv")
        m_res = self.get_member_resolution(expr)
        member_name = (
          m_res.target_name
          if m_res is not None and m_res.target_name
          else self._mangle_name(expr.member)
        )
        self.emit(f"local {wb_recv} = ")
        self.visit(expr.receiver)
        self.newline()
        self.emit(f"local {val_var} = {wb_recv}.{member_name}")
        return ("attr", wb_recv, member_name, needs_some_wb)
      if isinstance(expr, IndexExprNode):
        wb_recv = self._next_temp_name("_wb_recv")
        wb_key = self._next_temp_name("_wb_key")
        is_map = self._is_map_expr(expr.array)
        self.emit(f"local {wb_recv} = ")
        self.visit(expr.array)
        self.newline()
        self.emit(f"local {wb_key} = ")
        self.visit(expr.index)
        self.newline()
        slot_expr = (
          f"_SP_RT._sapphire_map_at({wb_recv}, {wb_key})"
          if is_map
          else f"_SP_RT._sapphire_array_at({wb_recv}, {wb_key})"
        )
        self.emit(f"local {val_var} = {slot_expr}")
        return (
          "map_index" if is_map else "arr_index",
          wb_recv,
          wb_key,
          needs_some_wb,
        )

    self.emit(f"local {val_var} = ")
    self.visit(binding.expr)
    return None

  def _emit_lifted_eval_order_struct_init(self, node: Any, plan: Any) -> None:
    """Lifts an out-of-order named-field StructInitializerNode into
    straight-line `local` temporaries so LuaJIT never executes an inline
    `(function() ... end)()` closure (`NYI: bytecode FNEW`).
    """
    from sapphire.semantics.types import StructType

    st_t = self.get_inferred_type(node)
    st_fields = st_t.fields if isinstance(st_t, StructType) else {}
    field_names_by_idx = list(st_fields.keys())
    resolved_exprs = plan.resolved_field_exprs
    opt_explicit_defaults = plan.optional_explicit_default_slots

    if node.arena_expr:
      self._lift_match_expressions(node.arena_expr)

    slot_to_temp: dict[int, str] = {}
    for f_idx, f_arg in enumerate(node.fields):
      self._lift_match_expressions(f_arg.expr)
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
      tmp = self._next_temp_name("_eo")
      self.newline()
      self.emit(f"local {tmp} = ")
      self._emit_nested_opt_wrapped_lua(f_arg.expr, f_t, copy_fixed_array=True)
      slot_to_temp[slot] = tmp

    last_needed = -1
    for idx, expr in enumerate(resolved_exprs):
      if expr is not None or idx in opt_explicit_defaults:
        last_needed = idx

    arg_strs: list[str] = []
    for idx in range(last_needed + 1):
      if idx in slot_to_temp:
        arg_strs.append(slot_to_temp[idx])
      elif idx in opt_explicit_defaults:
        arg_strs.append("_SP_RT._SP_UNSET")
      else:
        arg_strs.append("nil")

    mangled_struct = self._mangle_dotted(node.struct_name)
    res_var = self._next_temp_name("_eo_res")
    self.newline()
    self.emit(f"local {res_var} = ")
    if node.arena_expr:
      self.visit(node.arena_expr)
      self.emit(":register(")
    self.emit(f"{mangled_struct}._new({', '.join(arg_strs)})")
    if node.arena_expr:
      self.emit(")")
    self._lifted_short_circuits[id(node)] = res_var

  def _emit_lifted_eval_order_call(self, node: Any, c_res: Any) -> None:
    """Lifts an out-of-order named-argument CallNode into straight-line `local`
    temporaries to preserve left-to-right source evaluation order without
    emitting an inline `(function() ... end)()` closure (`NYI: bytecode FNEW`).
    """
    from sapphire.semantics.types import (
      FunctionType,
      OptionalType,
      RefType,
      SharedRefType,
    )

    resolved_exprs = c_res.resolved_arguments
    is_local_struct = (
      isinstance(node.callee, IdentifierNode)
      and node.callee.name in self.known_structs
    )
    is_struct_ctor = bool(c_res.is_struct_constructor) or is_local_struct
    # Lifted out-of-order calls bypass `visit_CallNode`, so register consumed
    # `move` arguments here to keep caller-side RAII drop tracking in parity
    # with Python (`python_stmt_lifting.py`).
    if not is_struct_ctor:
      self._record_consumed_call_moves(node.arguments)

    recv_tmp: str | None = None
    fn_tmp: str | None = None
    member_name: str | None = None
    use_colon = False

    if is_struct_ctor:
      self._lift_match_expressions(node.callee)
    elif isinstance(node.callee, MemberAccessNode):
      self._lift_match_expressions(node.callee.receiver)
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
      if use_colon:
        recv_tmp = self._next_temp_name("_eo_r")
        self.newline()
        self.emit(f"local {recv_tmp} = ")
        if unwrap_smart_ref:
          self.emit("_SP_RT._unwrap_read(")
          self.visit(node.callee.receiver)
          self.emit(")")
        else:
          self.visit(node.callee.receiver)
      else:
        fn_tmp = self._next_temp_name("_eo_f")
        self.newline()
        self.emit(f"local {fn_tmp} = ")
        self.visit(node.callee.receiver)
        self.emit(f".{member_name}")
    else:
      self._lift_match_expressions(node.callee)
      fn_tmp = self._next_temp_name("_eo_f")
      self.newline()
      self.emit(f"local {fn_tmp} = ")
      self.visit(node.callee)

    param_types = self._get_callee_param_types(node)
    eval_slots = c_res.eval_order_slots
    slot_to_temp: dict[int, str] = {}
    for arg_idx, arg in enumerate(node.arguments):
      self._lift_match_expressions(arg.expr)
      slot = eval_slots[arg_idx] if arg_idx < len(eval_slots) else arg_idx
      p_t = param_types[slot] if slot < len(param_types) else None
      tmp = self._next_temp_name("_eo")
      self.newline()
      self.emit(f"local {tmp} = ")
      self._emit_nested_opt_wrapped_lua(arg.expr, p_t, copy_fixed_array=True)
      slot_to_temp[slot] = tmp

    total_slots = len(resolved_exprs)
    opt_def_slots = self._get_callee_opt_default_slots(node)
    if opt_def_slots:
      max_opt = max(opt_def_slots)
      if max_opt + 1 > total_slots:
        total_slots = max_opt + 1
    arg_strs: list[str] = []
    for i in range(total_slots):
      if i in slot_to_temp:
        arg_strs.append(slot_to_temp[i])
      elif i in opt_def_slots:
        arg_strs.append("_SP_RT._SP_UNSET")
      else:
        arg_strs.append("nil")

    res_var = self._next_temp_name("_eo_res")
    self.newline()
    self.emit(f"local {res_var} = ")
    if is_struct_ctor:
      self.visit(node.callee)
      self.emit(f"._new({', '.join(arg_strs)})")
    elif use_colon and recv_tmp is not None and member_name is not None:
      self.emit(f"{recv_tmp}:{member_name}({', '.join(arg_strs)})")
    elif fn_tmp is not None:
      self.emit(f"{fn_tmp}({', '.join(arg_strs)})")
    self._lifted_short_circuits[id(node)] = res_var
