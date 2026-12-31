"""Statement lifting, lambda capture, and writeback mixin for Python."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ArrayLiteralNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CloneNode,
  EllipsisPatternNode,
  FuncDeclNode,
  IdentifierNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
  YieldNode,
)

if TYPE_CHECKING:
  from sapphire.code_gen.python_transpiler import (
    PythonTranspiler as _PythonTranspilerBase,
  )
else:
  _PythonTranspilerBase = object

from sapphire.code_gen.python_closure_analysis import (
  PythonClosureAnalysisMixin,
)


class PythonStmtLiftingMixin(PythonClosureAnalysisMixin):
  """Statement lifting, lambda capture, and writeback mixin for Python."""

  def _contains_liftable_expr(
    self, node: Any, include_moves: bool = False
  ) -> bool:
    """Returns True if *node* contains a match, block lambda, complex clone, or
    (optionally) move.
    """
    if node is None:
      return False
    if isinstance(node, MatchExprNode):
      return True
    if isinstance(node, CallNode) and (
      self._call_has_var_param_slots(node)
      or self._is_optional_extract_call(node)
      or self._is_map_get_or_insert_call(node, allow_optional=True)
    ):
      return True
    if isinstance(node, MoveNode):
      return include_moves
    if isinstance(node, CloneNode) and node.initializer_block:
      return True
    if isinstance(node, LambdaNode):
      return self._lambda_needs_py_lifting(node)
    if isinstance(node, FuncDeclNode):
      return False
    if isinstance(node, list):
      return any(
        self._contains_liftable_expr(item, include_moves=include_moves)
        for item in node
      )
    if isinstance(node, ASTNode):
      for k, v in node.iter_fields():
        if k.startswith("_"):
          continue
        if isinstance(v, (ASTNode, list)) and self._contains_liftable_expr(
          v, include_moves=include_moves
        ):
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
        if isinstance(v, (ASTNode, list)) and self._stmt_contains_match_yield(
          v
        ):
          return True
    return False

  def _arm_needs_done_flag(self, body: Any) -> bool:
    """Returns True if a block arm can yield before the end of the block."""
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

  def _is_eval_order_trivial(self, node: Any) -> bool:
    """Returns True if *node* is a pure constant/already-lifted expression
    whose evaluation cannot be affected by side effects in later siblings.
    """
    if node is None:
      return True
    if (
      id(node) in self._lifted_short_circuits
      or id(node) in self._lifted_matches
      or id(node) in self._lifted_lambdas
    ):
      return True
    if isinstance(node, (LiteralNode, EllipsisPatternNode)):
      return True
    if isinstance(node, UnaryOpNode):
      return self._is_eval_order_trivial(node.expr)
    return False

  def _hoist_expr_to_temp(self, expr: ASTNode) -> str:
    """Evaluates *expr* immediately into a temporary and records it in
    `_lifted_short_circuits` so subsequent `visit(expr)` emits the temp.
    """
    existing = self._lifted_short_circuits.get(id(expr))
    if existing is not None:
      return existing
    tmp = self._next_temp_name("_eo")
    self.newline()
    self.emit(f"{tmp} = ")
    self.visit(expr)
    self._lifted_short_circuits[id(expr)] = tmp
    return tmp

  def _lift_ordered_exprs(self, exprs: list[ASTNode]) -> None:
    """Lifts expressions left-to-right, hoisting non-trivial operands that
    precede a later liftable expression to preserve evaluation order.
    """
    last_lift = -1
    for idx, expr in enumerate(exprs):
      if self._contains_liftable_expr(expr):
        last_lift = idx
    for idx, expr in enumerate(exprs):
      self._lift_match_expressions(expr)
      if idx < last_lift and not self._is_eval_order_trivial(expr):
        self._hoist_expr_to_temp(expr)

  def _emit_lifted_optional_extract(self, node: CallNode) -> None:
    """Lifts `opt.extract()` into a read + None writeback without RAII drop."""
    from sapphire.code_gen.base_transpiler_lowering import OptionalExtractKind

    plan = self._plan_optional_extract(node)
    if plan is None:
      return
    res_var = self._next_temp_name("_ext")
    if plan.kind is OptionalExtractKind.IDENT:
      assert isinstance(plan.receiver, IdentifierNode)
      target = self._identifier_map.get(
        plan.receiver.name, self._mangle_name(plan.receiver.name)
      )
      self.newline()
      self.emit(f"{res_var} = {target}")
      self.newline()
      self.emit(f"{target} = None")
    elif plan.kind is OptionalExtractKind.MEMBER:
      assert plan.member_name is not None
      self._lift_match_expressions(plan.receiver)
      obj_tmp = self._next_temp_name("_ext_obj")
      self.newline()
      self.emit(f"{obj_tmp} = ")
      self.visit(plan.receiver)
      self.newline()
      self.emit(f"{res_var} = {obj_tmp}.{plan.member_name}")
      self.newline()
      self.emit(f"{obj_tmp}.{plan.member_name} = None")
    else:
      assert plan.container_expr is not None and plan.index_expr is not None
      self._lift_ordered_exprs([plan.container_expr, plan.index_expr])
      c_tmp = self._next_temp_name("_ext_c")
      i_tmp = self._next_temp_name("_ext_i")
      self.newline()
      self.emit(f"{c_tmp} = ")
      self.visit(plan.container_expr)
      self.newline()
      self.emit(f"{i_tmp} = ")
      if plan.kind is OptionalExtractKind.ARRAY_INDEX:
        self.emit("_sapphire_array_idx(")
        self.visit(plan.index_expr)
        self.emit(")")
      else:
        self.visit(plan.index_expr)
      self.newline()
      self.emit(f"{res_var} = {c_tmp}[{i_tmp}]")
      self.newline()
      self.emit(f"{c_tmp}[{i_tmp}] = None")
    self._lifted_short_circuits[id(node)] = res_var

  def _emit_lifted_map_get_or_insert(self, node: CallNode) -> None:
    """Desugars `map.get_or_insert(k, default)` into lazy Python statements.

    Evaluates `default` only on a cache miss without closure thunks, and tracks
    conditional moves via `_branch_depth` so RAII locals are dropped on hits.
    """
    plan = self._plan_map_get_or_insert(node)
    if plan is None:
      return
    self._lift_ordered_exprs([plan.receiver, plan.key_expr])
    m_tmp = self._next_temp_name("_goi_m")
    k_tmp = self._next_temp_name("_goi_k")
    v_tmp = self._next_temp_name("_goi_v")
    self.newline()
    self.emit(f"{m_tmp} = _sapphire_unwrap_write(")
    self.visit(plan.receiver)
    self.emit(")")
    self.newline()
    self.emit(f"{k_tmp} = ")
    self.visit(plan.key_expr)
    self.newline()
    self.emit(f"if {k_tmp} in {m_tmp}:")
    self.indent()
    self.newline()
    self.emit(f"{v_tmp} = {m_tmp}[{k_tmp}]")
    self.dedent()
    self.newline()
    self.emit("else:")
    self.indent()
    self._branch_depth += 1
    try:
      self._lift_match_expressions(plan.default_expr)
      self.newline()
      self.emit(f"{v_tmp} = _sapphire_unwrap_cow(")
      self._emit_nested_opt_wrapped_py(
        plan.default_expr, plan.value_type, copy_fixed_array=True
      )
      self.emit(")")
      self.newline()
      self.emit(f"{m_tmp}[{k_tmp}] = {v_tmp}")
      self._drain_pending_null_vars("None")
    finally:
      self._branch_depth -= 1
    self.dedent()
    self._lifted_short_circuits[id(node)] = v_tmp

  def _lift_call_node(self, node: CallNode) -> None:
    """Lifts optional-extract, map get_or_insert, var-param, and ordered calls.
    """
    if self._is_optional_extract_call(node):
      if id(node) not in self._lifted_short_circuits:
        self._emit_lifted_optional_extract(node)
    elif self._is_map_get_or_insert_call(node):
      if id(node) not in self._lifted_short_circuits:
        self._emit_lifted_map_get_or_insert(node)
    elif self._call_has_var_param_slots(node):
      if id(node) not in self._lifted_short_circuits:
        self._emit_lifted_var_call(node)
    else:
      self._lift_match_expressions(node.callee)
      self._lift_ordered_exprs([arg.expr for arg in node.arguments])

  def _lift_optional_call_node(self, node: CallNode) -> bool:
    """Lifts optional-chained `recv?.method(...)` when args or method need it.
    """
    assert isinstance(node.callee, MemberAccessNode)
    has_var_slots = self._call_has_var_param_slots(node)
    is_goi = self._is_map_get_or_insert_call(node, allow_optional=True)
    if not (
      has_var_slots
      or is_goi
      or any(
        self._contains_liftable_expr(arg.expr, include_moves=True)
        for arg in node.arguments
      )
    ):
      return False
    if id(node) in self._lifted_short_circuits:
      return True
    self._lift_match_expressions(node.callee.receiver)
    recv_tmp = self._next_temp_name("_opt_r")
    res_var = self._next_temp_name("_opt_res")
    self.newline()
    self.emit(f"{recv_tmp} = ")
    self.visit(node.callee.receiver)
    self.newline()
    self.emit(f"if {recv_tmp} is not None:")
    self.indent()
    self._branch_depth += 1
    try:
      with self.scoped_non_optional_member(node.callee, recv_tmp):
        if is_goi:
          self._emit_lifted_map_get_or_insert(node)
          goi_var = self._lifted_short_circuits.pop(id(node))
          self.newline()
          self.emit(f"{res_var} = {goi_var}")
        elif has_var_slots:
          self._emit_lifted_var_call(node)
          vcall_var = self._lifted_short_circuits.pop(id(node))
          self.newline()
          self.emit(f"{res_var} = {vcall_var}")
        else:
          self._lift_ordered_exprs([arg.expr for arg in node.arguments])
          self.newline()
          self.emit(f"{res_var} = ")
          self.visit(node)
        self._drain_pending_null_vars("None")
    finally:
      self._branch_depth -= 1
    self.dedent()
    self.newline()
    self.emit("else:")
    self.indent()
    self.newline()
    self.emit(f"{res_var} = None")
    self.dedent()
    self._lifted_short_circuits[id(node)] = res_var
    return True

  def _emit_lifted_var_call(self, node: CallNode) -> None:
    """Lifts a `CallNode` with boxed `var` arguments into box-wrap + call +
    writeback statements.

    Rationale: Wrapping each `var` argument in a 1-element `[val]` box avoids
    rewriting return tuples, preserves early/multiple returns, and keeps
    first-class function/closure/trait ABIs uniform.
    """
    from sapphire.semantics.types import (
      ArrayType,
      FunctionType,
      OptionalType,
      RefType,
      SharedRefType,
    )

    call_res = self.get_call_resolution(node)
    boxed_slots = self._get_boxed_var_param_slots(node)
    if not call_res or not boxed_slots:
      return

    callee_t = self.get_inferred_type(node.callee)
    param_types: list[Any] = []
    param_names: list[str] = []
    if isinstance(callee_t, FunctionType):
      param_types = list(callee_t.param_types)
      param_names = list(callee_t.param_names or [])
      if (
        callee_t.has_self
        and isinstance(node.callee, MemberAccessNode)
        and not self._is_struct_constructor_call(node)
      ):
        param_types = param_types[1:]
        param_names = param_names[1:] if param_names else []

    arg_slots: list[int] = []
    for idx, arg in enumerate(node.arguments):
      p_idx = idx
      if arg.name and param_names and arg.name in param_names:
        p_idx = param_names.index(arg.name)
      arg_slots.append(p_idx)

    # Lift callee first, then process arguments in a single left-to-right pass
    # so non-trivial arguments preceding a boxed `var` or liftable argument are
    # hoisted in strict source order.
    self._lift_match_expressions(node.callee)
    last_special = -1
    for idx, (arg, p_idx) in enumerate(
      zip(node.arguments, arg_slots, strict=False)
    ):
      if p_idx in boxed_slots or self._contains_liftable_expr(arg.expr):
        last_special = idx

    var_boxes: dict[int, str] = {}
    writebacks: list[tuple[Any, ...]] = []
    for idx, (arg, p_idx) in enumerate(
      zip(node.arguments, arg_slots, strict=False)
    ):
      expr = arg.expr
      if p_idx in boxed_slots:
        if isinstance(expr, MemberAccessNode):
          self._lift_match_expressions(expr.receiver)
        elif isinstance(expr, IndexExprNode):
          self._lift_match_expressions(expr.array)
          if self._contains_liftable_expr(
            expr.index
          ) and not self._is_eval_order_trivial(expr.array):
            self._hoist_expr_to_temp(expr.array)
          self._lift_match_expressions(expr.index)
        elif not isinstance(expr, IdentifierNode):
          self._lift_match_expressions(expr)

        if (
          isinstance(expr, IdentifierNode)
          and expr.name in self._var_param_boxes
        ):
          var_boxes[idx] = self._var_param_boxes[expr.name]
        elif isinstance(expr, IdentifierNode):
          box = self._next_temp_name("_vb")
          target_name = self._resolve_var_name(expr.name)
          self.newline()
          self.emit(f"{box} = [{target_name}]")
          var_boxes[idx] = box
          writebacks.append(("ident", expr, target_name, box))
        elif isinstance(expr, MemberAccessNode):
          obj_tmp = self._next_temp_name("_vobj")
          self.newline()
          self.emit(f"{obj_tmp} = ")
          self.visit(expr.receiver)
          member = self._mangle_name(expr.member)
          init_tmp = self._next_temp_name("_vinit")
          self.newline()
          self.emit(f"{init_tmp} = {obj_tmp}.{member}")
          box = self._next_temp_name("_vb")
          self.newline()
          self.emit(f"{box} = [{init_tmp}]")
          var_boxes[idx] = box
          writebacks.append(("member", obj_tmp, member, box, init_tmp))
        elif isinstance(expr, IndexExprNode):
          c_tmp = self._next_temp_name("_vc")
          i_tmp = self._next_temp_name("_vi")
          self.newline()
          self.emit(f"{c_tmp} = ")
          self.visit(expr.array)
          arr_t = self.get_inferred_type(expr.array)
          while isinstance(arr_t, (OptionalType, RefType, SharedRefType)):
            arr_t = (
              arr_t.base_type
              if isinstance(arr_t, OptionalType)
              else arr_t.inner_type
            )
          self.newline()
          self.emit(f"{i_tmp} = ")
          if isinstance(arr_t, ArrayType):
            self.emit("_sapphire_array_idx(")
            self.visit(expr.index)
            self.emit(")")
          else:
            self.visit(expr.index)
          init_tmp = self._next_temp_name("_vinit")
          self.newline()
          self.emit(f"{init_tmp} = {c_tmp}[{i_tmp}]")
          box = self._next_temp_name("_vb")
          self.newline()
          self.emit(f"{box} = [{init_tmp}]")
          var_boxes[idx] = box
          writebacks.append(("index", c_tmp, i_tmp, box, init_tmp))
        else:
          box = self._next_temp_name("_vb")
          self.newline()
          self.emit(f"{box} = [")
          p_t = param_types[p_idx] if p_idx < len(param_types) else None
          self._emit_nested_opt_wrapped_py(expr, p_t)
          self.emit("]")
          var_boxes[idx] = box
      else:
        self._lift_match_expressions(expr)
        if idx < last_special and not self._is_eval_order_trivial(expr):
          self._hoist_expr_to_temp(expr)

    self._record_borrowed_call_moves(node)

    res_var = self._next_temp_name("_vcall")
    self.newline()
    self.emit(f"{res_var} = ")
    self.visit(node.callee)
    self.emit("(")
    for idx, (arg, p_idx) in enumerate(
      zip(node.arguments, arg_slots, strict=False)
    ):
      if idx > 0:
        self.emit(", ")
      if arg.name:
        self.emit(f"{self._mangle_name(arg.name)}=")
      if idx in var_boxes:
        self.emit(var_boxes[idx])
      else:
        p_t = param_types[p_idx] if p_idx < len(param_types) else None
        self._emit_nested_opt_wrapped_py(arg.expr, p_t)
    self.emit(")")

    for wb in writebacks:
      kind = wb[0]
      if kind == "ident":
        _, expr, target_name, box = wb
        self.newline()
        self.emit(f"{target_name} = {box}[0]")
        self._emit_writebacks([expr])
      elif kind == "member":
        _, obj_tmp, member, box, init_tmp = wb
        self.newline()
        self.emit(f"if {box}[0] is not {init_tmp}:")
        self.indent()
        self.newline()
        self.emit(f"{obj_tmp}.{member} = {box}[0]")
        self.dedent()
      elif kind == "index":
        _, c_tmp, i_tmp, box, init_tmp = wb
        self.newline()
        self.emit(f"if {box}[0] is not {init_tmp}:")
        self.indent()
        self.newline()
        self.emit(f"{c_tmp}[{i_tmp}] = {box}[0]")
        self.dedent()

    self._lifted_short_circuits[id(node)] = res_var

  def _lift_match_expressions(self, node: Any) -> None:
    """Lifts MatchExprNode, block/complex LambdaNode, CloneNode init, and
    short-circuiting exprs.
    """
    if node is None or id(node) in self._lifted_short_circuits:
      return

    # Lift short-circuiting ternary branches into `if`/`else` statements when
    # either branch contains a liftable construct or `move`, preserving lazy
    # evaluation and branch-scoped move-nulling without emitting Python IIFEs.
    if isinstance(node, TernaryExprNode):
      if self._contains_liftable_expr(
        node.true_expr, include_moves=True
      ) or self._contains_liftable_expr(node.false_expr, include_moves=True):
        if id(node) not in self._lifted_short_circuits:
          self._lift_match_expressions(node.condition)
          res_var = self._next_temp_name("_cond_res")
          res_t = self.get_inferred_type(node)
          self.newline()
          self.emit("if ")
          self.visit(node.condition)
          self.emit(":")
          self.indent()
          self._branch_depth += 1
          try:
            self._lift_match_expressions(node.true_expr)
            self.newline()
            self.emit(f"{res_var} = ")
            self._emit_nested_opt_wrapped_py(node.true_expr, res_t)
            self._drain_pending_null_vars("None")
          finally:
            self._branch_depth -= 1
          self.dedent()
          self.newline()
          self.emit("else:")
          self.indent()
          self._branch_depth += 1
          try:
            self._lift_match_expressions(node.false_expr)
            self.newline()
            self.emit(f"{res_var} = ")
            self._emit_nested_opt_wrapped_py(node.false_expr, res_t)
            self._drain_pending_null_vars("None")
          finally:
            self._branch_depth -= 1
          self.dedent()
          self._lifted_short_circuits[id(node)] = res_var
        return
      self._lift_match_expressions(node.condition)
      self._lift_match_expressions(node.true_expr)
      self._lift_match_expressions(node.false_expr)
      return

    if isinstance(node, BinaryOpNode) and node.op in ("??", "&&", "||"):
      if self._contains_liftable_expr(node.right, include_moves=True):
        if id(node) not in self._lifted_short_circuits:
          self._lift_match_expressions(node.left)
          res_var = self._next_temp_name("_sc_res")
          res_t = self.get_inferred_type(node)
          self.newline()
          self.emit(f"{res_var} = ")
          self.visit(node.left)
          self.newline()
          if node.op == "??":
            from sapphire.code_gen.base_transpiler import optional_depth

            is_nested_opt = (
              optional_depth(self.get_inferred_type(node.left)) >= 2
            )
            self.emit(f"if {res_var} is None:")
          elif node.op == "&&":
            is_nested_opt = False
            self.emit(f"if {res_var}:")
          else:
            is_nested_opt = False
            self.emit(f"if not {res_var}:")
          self.indent()
          self._branch_depth += 1
          try:
            self._lift_match_expressions(node.right)
            self.newline()
            self.emit(f"{res_var} = ")
            if node.op == "??":
              self._emit_nested_opt_wrapped_py(node.right, res_t)
            else:
              self.visit(node.right)
            self._drain_pending_null_vars("None")
          finally:
            self._branch_depth -= 1
          self.dedent()
          if is_nested_opt:
            self.newline()
            self.emit("else:")
            self.indent()
            self.newline()
            self.emit(f"{res_var} = {res_var}.v")
            self.dedent()
          self._lifted_short_circuits[id(node)] = res_var
        return
      self._lift_match_expressions(node.left)
      self._lift_match_expressions(node.right)
      return

    if isinstance(node, BinaryOpNode):
      self._lift_match_expressions(node.left)
      if self._contains_liftable_expr(
        node.right
      ) and not self._is_eval_order_trivial(node.left):
        self._hoist_expr_to_temp(node.left)
      self._lift_match_expressions(node.right)
      return

    if isinstance(node, IndexExprNode):
      self._lift_match_expressions(node.array)
      if self._contains_liftable_expr(
        node.index
      ) and not self._is_eval_order_trivial(node.array):
        self._hoist_expr_to_temp(node.array)
      self._lift_match_expressions(node.index)
      return

    if (
      isinstance(node, CallNode)
      and isinstance(node.callee, MemberAccessNode)
      and self._is_optional_member(node.callee)
      and self._lift_optional_call_node(node)
    ):
      return

    if isinstance(node, CallNode):
      self._lift_call_node(node)
      return

    if isinstance(node, ArrayLiteralNode):
      self._lift_ordered_exprs(list(node.elements))
      return

    if isinstance(node, StructInitializerNode):
      self._lift_ordered_exprs([f.expr for f in node.fields])
      if node.arena_expr:
        self._lift_match_expressions(node.arena_expr)
      return

    if isinstance(node, InterpolatedStringNode):
      self._lift_ordered_exprs(
        [p for p in node.parts if isinstance(p, ASTNode)]
      )
      return

    if isinstance(node, MapLiteralNode):
      ordered_map_exprs: list[ASTNode] = []
      for entry in node.entries:
        ordered_map_exprs.append(entry.key)
        ordered_map_exprs.append(entry.value)
      self._lift_ordered_exprs(ordered_map_exprs)
      return

    if isinstance(node, LambdaNode):
      if (
        self._lambda_needs_py_lifting(node)
        and id(node) not in self._lifted_lambdas
      ):
        self._lifted_lambdas[id(node)] = self._emit_lifted_lambda(node)
      return

    if isinstance(node, CloneNode):
      self._lift_match_expressions(node.expr)
      if node.arena_expr:
        self._lift_match_expressions(node.arena_expr)
      if node.initializer_block and id(node) not in self._lifted_short_circuits:
        clone_var = self._next_temp_name("_clone")
        self.newline()
        self.emit(f"{clone_var} = _clone_helper(")
        self.visit(node.expr)
        if node.arena_expr:
          self.emit(", None, arena=")
          self.visit(node.arena_expr)
        self.emit(")")
        prev_id_map = self._identifier_map.copy()
        self._lexical_scopes.append({"self"})
        self._identifier_map["self"] = clone_var
        try:
          self._visit_block(BlockNode(node.initializer_block))
        finally:
          self._lexical_scopes.pop()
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
      py_name = self._resolve_var_name(target.name)
      entry = wb_map.get(py_name)
      if not entry:
        continue
      kind = entry[0]
      if kind == "index":
        wb_recv, wb_key = entry[1], entry[2]
        wrap_some = bool(entry[3]) if len(entry) > 3 else False
        val_expr = f"_SapphireSome({py_name})" if wrap_some else py_name
        self.newline()
        self.emit(f"{wb_recv}[{wb_key}] = {val_expr}")
      elif kind == "attr":
        wb_recv, attr_name = entry[1], entry[2]
        wrap_some = bool(entry[3]) if len(entry) > 3 else False
        val_expr = f"_SapphireSome({py_name})" if wrap_some else py_name
        self.newline()
        self.emit(f"{wb_recv}.{attr_name} = {val_expr}")
      elif kind == "var":
        target_var = entry[1]
        wrap_some = bool(entry[2]) if len(entry) > 2 else False
        val_expr = f"_SapphireSome({py_name})" if wrap_some else py_name
        self.newline()
        self.emit(f"{target_var} = {val_expr}")

  def _emit_binding_rhs_and_writeback(
    self, binding: Any, val_var: str
  ) -> tuple | None:
    """Emits evaluation of a header/guard binding into `val_var` and returns
    writeback metadata.
    """
    from sapphire.code_gen.base_transpiler import optional_depth
    from sapphire.semantics.types import (
      ArrayType,
      OptionalType,
      RefType,
      SharedRefType,
    )

    depth = optional_depth(self.get_inferred_type(binding.expr))
    wb_container = self.get_writeback_container(binding)
    if wb_container is not None:
      recv_expr, key_expr, is_arr = wb_container
      wb_recv = self._next_temp_name("_wb_recv")
      wb_key = self._next_temp_name("_wb_key")
      self.emit(f"{wb_recv} = ")
      self.visit(recv_expr)
      self.newline()
      self.emit(f"{wb_key} = ")
      self.visit(key_expr)
      self.newline()
      if depth >= 2:
        slot_expr = (
          f"_sapphire_array_get_opt({wb_recv}, {wb_key})"
          if is_arr
          else f"_sapphire_map_get_opt({wb_recv}, {wb_key})"
        )
      else:
        slot_expr = (
          f"_sapphire_array_get({wb_recv}, {wb_key})"
          if is_arr
          else f"_sapphire_map_get({wb_recv}, {wb_key})"
        )
      self.emit(f"{val_var} = {slot_expr}")
      return ("index", wb_recv, wb_key, False)

    if binding.is_unwrap and binding.is_mutable:
      expr = binding.expr
      wrap_some = depth >= 2
      if isinstance(expr, IdentifierNode):
        target_var = self._resolve_var_name(expr.name)
        self.emit(f"{val_var} = {target_var}")
        return ("var", target_var, wrap_some)
      if isinstance(expr, MemberAccessNode) and not expr.is_optional:
        wb_recv = self._next_temp_name("_wb_recv")
        m_res = self.get_member_resolution(expr)
        member_name = (
          m_res.target_name
          if m_res is not None and m_res.target_name
          else self._mangle_name(expr.member)
        )
        self.emit(f"{wb_recv} = ")
        self.visit(expr.receiver)
        self.newline()
        self.emit(f"{val_var} = {wb_recv}.{member_name}")
        return ("attr", wb_recv, member_name, wrap_some)
      if isinstance(expr, IndexExprNode):
        wb_recv = self._next_temp_name("_wb_recv")
        wb_key = self._next_temp_name("_wb_key")
        self.emit(f"{wb_recv} = ")
        self.visit(expr.array)
        arr_t = self.get_inferred_type(expr.array)
        while isinstance(arr_t, (OptionalType, RefType, SharedRefType)):
          arr_t = (
            arr_t.base_type
            if isinstance(arr_t, OptionalType)
            else arr_t.inner_type
          )
        self.newline()
        self.emit(f"{wb_key} = ")
        if isinstance(arr_t, ArrayType):
          self.emit("_sapphire_array_idx(")
          self.visit(expr.index)
          self.emit(")")
        else:
          self.visit(expr.index)
        self.newline()
        self.emit(f"{val_var} = {wb_recv}[{wb_key}]")
        return ("index", wb_recv, wb_key, wrap_some)

    self.emit(f"{val_var} = ")
    self.visit(binding.expr)
    return None
