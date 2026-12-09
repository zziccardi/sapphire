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
  TernaryExprNode,
  VarDeclNode,
  YieldNode,
)

_OPTIONAL_CAST_FN_MAP = {
  "float": "_SP_RT._sapphire_cast_float",
  "int": "_SP_RT._sapphire_cast_int",
  "bool": "_SP_RT._sapphire_cast_bool",
  "String": "tostring",
}


def _get_optional_cast_fn(node: CastExprNode) -> str | None:
  """Returns the Lua cast helper for an optional primitive cast, or None."""
  if not isinstance(node.target_type, OptionalTypeNode):
    return None
  inner = node.target_type.base_type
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

  def _emit_lifted_var_call(self, node: CallNode) -> None:
    """Lifts a `CallNode` with boxed `var` arguments into box-wrap + call +
    writeback statements.

    Rationale: Wrapping each `var` argument in a 1-element `{val}` box avoids
    rewriting return tuples, preserves early/multiple returns, and keeps
    first-class function/closure/trait ABIs uniform.
    """
    from sapphire.semantics.types import MultiReturnType

    call_res = self.get_call_resolution(node)
    if not call_res or not call_res.var_param_slots:
      return
    resolved_args = call_res.resolved_arguments or []

    # Lift callee and argument sub-expressions (excluding outer var lvalue).
    self._lift_match_expressions(node.callee)
    for slot_idx, arg_expr in enumerate(resolved_args):
      if slot_idx in call_res.omitted_arg_slots:
        continue
      if slot_idx in call_res.var_param_slots:
        if isinstance(arg_expr, MemberAccessNode):
          self._lift_match_expressions(arg_expr.receiver)
        elif isinstance(arg_expr, IndexExprNode):
          self._lift_match_expressions(arg_expr.array)
          self._lift_match_expressions(arg_expr.index)
        elif not isinstance(arg_expr, IdentifierNode):
          self._lift_match_expressions(arg_expr)
      else:
        self._lift_match_expressions(arg_expr)

    var_boxes: dict[int, str] = {}
    writebacks: list[tuple[Any, ...]] = []
    for slot_idx in sorted(call_res.var_param_slots):
      if slot_idx >= len(resolved_args):
        continue
      expr = resolved_args[slot_idx]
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
        box = self._next_temp_name("_vb")
        self.newline()
        self.emit(f"local {box} = {{{getter}({c_tmp}, {i_tmp})}}")
        var_boxes[slot_idx] = box
        writebacks.append(("index", setter, c_tmp, i_tmp, box))
      else:
        box = self._next_temp_name("_vb")
        self.newline()
        self.emit(f"local {box} = {{")
        self.visit(expr)
        self.emit("}")
        var_boxes[slot_idx] = box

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
        _, setter, c_tmp, i_tmp, box = wb
        self.newline()
        self.emit(f"{setter}({c_tmp}, {i_tmp}, {box}[1])")

    if is_multi:
      assert isinstance(call_t, MultiReturnType)
      self._lifted_multi_calls[id(node)] = (res_var, len(call_t.types))
    else:
      self._lifted_short_circuits[id(node)] = res_var

  def _lift_match_expressions(self, node: Any) -> None:
    """Lifts MatchExprNode and IIFE-prone short-circuit/optional expressions."""
    if node is None:
      return

    if isinstance(node, TernaryExprNode):
      if id(node) not in self._lifted_short_circuits:
        self._lift_match_expressions(node.condition)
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
          self.visit(node.true_expr)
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
          self.visit(node.false_expr)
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
          res_var = self._next_temp_name("_sc")
          self.newline()
          self.emit(f"local {res_var} = ")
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
          for arg in node.arguments:
            self._lift_match_expressions(arg.expr)
          recv_id = IdentifierNode(recv_tmp)
          orig_t = self.get_inferred_type(orig_recv)
          if orig_t is not None and self.semantic_context is not None:
            self.semantic_context.record_type(recv_id, orig_t)
          node.callee.receiver = recv_id
          node.callee.is_optional = False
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
        src_base = src_t.base_type if isinstance(src_t, OptionalType) else src_t
        assert isinstance(node.target_type, OptionalTypeNode)
        inner = node.target_type.base_type
        target = inner.name if isinstance(inner, BasicTypeNode) else str(inner)
        if isinstance(src_base, PrimitiveType) and (
          src_base.name == target
          or (src_base.name == "int" and target == "float")
        ):
          self._lift_match_expressions(node.expr)
          return
        if (
          target == "int"
          and isinstance(src_t, OptionalType)
          and isinstance(src_t.base_type, PrimitiveType)
          and src_t.base_type.name == "float"
        ):
          cast_fn = "_SP_RT._sapphire_trunc"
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
          self._lifted_short_circuits[id(node)] = res_var
        return

    if isinstance(node, (LambdaNode, FuncDeclNode)):
      return

    if isinstance(node, CloneNode):
      self._lift_match_expressions(node.expr)
      if node.arena_expr:
        self._lift_match_expressions(node.arena_expr)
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

    if isinstance(node, list):
      for item in node:
        self._lift_match_expressions(item)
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
        _, wb_map, wb_key, is_opt_val = entry
        self.newline()
        if is_opt_val:
          self.emit(f"{wb_map}[{wb_key}] = _SP_RT._wrap_opt({m_name})")
        else:
          self.emit(f"{wb_map}[{wb_key}] = {m_name}")
      elif kind == "arr_index":
        _, wb_recv, wb_key = entry
        self.newline()
        self.emit(f"_SP_RT._sapphire_array_set({wb_recv}, {wb_key}, {m_name})")
      elif kind == "map_index":
        _, wb_recv, wb_key = entry
        self.newline()
        self.emit(f"_SP_RT._sapphire_map_set({wb_recv}, {wb_key}, {m_name})")
      elif kind == "attr":
        _, wb_recv, attr_name = entry
        self.newline()
        self.emit(f"{wb_recv}.{attr_name} = {m_name}")
      elif kind == "var":
        _, target_var = entry
        self.newline()
        self.emit(f"{target_var} = {m_name}")

  def _emit_binding_rhs_and_writeback(
    self, binding: Any, val_var: str
  ) -> tuple | None:
    """Emits evaluation of a header/guard binding into `val_var` and returns
    writeback metadata.
    """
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
      slot_expr = (
        f"_SP_RT._sapphire_array_get({wb_recv}, {wb_key})"
        if is_arr
        else f"_SP_RT._sapphire_map_get({wb_recv}, {wb_key})"
      )
      self.emit(f"local {val_var} = {slot_expr}")
      return ("arr_index" if is_arr else "map_index", wb_recv, wb_key)

    if binding.is_unwrap and binding.is_mutable:
      expr = binding.expr
      if isinstance(expr, IdentifierNode):
        target_var = self._identifier_map.get(
          expr.name, self._mangle_name(expr.name)
        )
        self.emit(f"local {val_var} = {target_var}")
        return ("var", target_var)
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
        return ("attr", wb_recv, member_name)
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
        return ("map_index" if is_map else "arr_index", wb_recv, wb_key)

    self.emit(f"local {val_var} = ")
    self.visit(binding.expr)
    return None
