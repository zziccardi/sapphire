"""Statement and control-flow code generation mixin for PythonTranspiler."""

from typing import TYPE_CHECKING, Any

from sapphire.code_gen.base_transpiler import (
  extract_type_name,
  get_default_value_for_type_node,
)
from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  BreakNode,
  CallNode,
  CloneNode,
  ContinueNode,
  EllipsisPatternNode,
  ExprStmtNode,
  ForNode,
  FuncDeclNode,
  GuardClauseNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LambdaNode,
  LiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  TernaryExprNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)

if TYPE_CHECKING:
  from sapphire.code_gen.python_transpiler import (
    PythonTranspiler as _PythonTranspilerBase,
  )
else:
  _PythonTranspilerBase = object


class PythonStmtMixin(_PythonTranspilerBase):
  """Provides statement and control-flow AST emission for Python."""

  def _emit_value_expr(self, expr: Any) -> None:
    """Emits *expr*, choosing the fastest type-directed value copy."""
    kind, unwrapped_t = self._classify_value_copy(expr)
    if kind == "NONE":
      self.visit(expr)
    elif kind in ("SHALLOW_ARRAY", "SHALLOW_MAP"):
      if self._is_plain_local_var(expr):
        self.visit(expr)
        self.emit(".copy()")
      else:
        self.emit("_sapphire_unwrap_read(")
        self.visit(expr)
        self.emit(").copy()")
    elif kind == "FLAT_STRUCT" and unwrapped_t is not None:
      cls_name = self._mangle_dotted(unwrapped_t.name)
      if self._is_plain_local_var(expr):
        self.emit(f"{cls_name}._sp_copy(")
        self.visit(expr)
        self.emit(")")
      else:
        self.emit(f"{cls_name}._sp_copy(_sapphire_unwrap_read(")
        self.visit(expr)
        self.emit("))")
    else:
      self.emit("_sapphire_copy(")
      self.visit(expr)
      self.emit(")")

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
    if isinstance(node, CallNode) and self._call_has_var_param_slots(node):
      return True
    if isinstance(node, MoveNode):
      return include_moves
    if isinstance(node, CloneNode) and node.initializer_block:
      return True
    if isinstance(node, LambdaNode):
      if isinstance(node.body, BlockNode):
        return True
      return self._contains_liftable_expr(node.body, include_moves=False)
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

  def _find_assigned_nonlocals(
    self, node: Any, local_params: set[str] | None = None
  ) -> set[str]:
    """Finds enclosing function-local Python var names assigned within *node*.
    """
    if not self._lexical_scopes:
      return set()
    outer_raws: set[str] = set()
    for scope in self._lexical_scopes:
      outer_raws.update(scope)
    outer_raws.difference_update(self._var_param_boxes.keys())
    if not outer_raws:
      return set()

    param_raws = set(local_params) if local_params else set()
    assigned_py: set[str] = set()

    def _walk(n: Any, inner_locals: set[str]) -> None:
      if n is None:
        return
      if isinstance(n, FuncDeclNode):
        return
      if isinstance(n, LambdaNode):
        lam_locals = set(inner_locals)
        for p in n.parameters:
          lam_locals.add(p.name)
        _walk(n.body, lam_locals)
        return
      if isinstance(n, BlockNode):
        blk = set(inner_locals)
        for s in n.statements:
          _walk(s, blk)
        return
      if isinstance(n, VarDeclNode):
        for e in n.exprs or []:
          _walk(e, inner_locals)
        for name in n.names:
          inner_locals.add(name)
        return
      if isinstance(n, IfNode):
        br = set(inner_locals)
        for b in n.bindings:
          _walk(b.expr, br)
          for name in b.let_names or [b.let_name]:
            if name:
              br.add(name)
        if n.condition:
          _walk(n.condition, br)
        _walk(n.then_block, set(br))
        if n.else_block:
          _walk(n.else_block, set(inner_locals))
        return
      if isinstance(n, ForNode):
        _walk(n.iterable, inner_locals)
        lp = set(inner_locals)
        if n.val_var:
          lp.add(n.val_var)
        if n.key_var:
          lp.add(n.key_var)
        _walk(n.block, lp)
        return
      if isinstance(n, WhileNode):
        _walk(n.condition, inner_locals)
        _walk(n.block, set(inner_locals))
        return
      if isinstance(n, GuardStmtNode):
        for cl in n.clauses:
          if cl.binding:
            _walk(cl.binding.expr, inner_locals)
            for name in cl.binding.let_names or [cl.binding.let_name]:
              if name:
                inner_locals.add(name)
          elif cl.condition:
            _walk(cl.condition, inner_locals)
        _walk(n.else_block, set(inner_locals))
        return
      if isinstance(n, AssignmentNode):
        targets = n.targets
        for t in targets:
          if isinstance(t, IdentifierNode):
            if (
              t.name in outer_raws
              and t.name not in inner_locals
              and t.name not in param_raws
            ):
              py_n = self._resolve_var_name(t.name)
              if py_n not in self._current_func_globals:
                assigned_py.add(py_n)
      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, list):
            for item in v:
              _walk(item, inner_locals)
          elif isinstance(v, ASTNode):
            _walk(v, inner_locals)

    _walk(node, set(param_raws))
    return assigned_py

  def _find_captured_loop_vars(
    self, node: Any, local_params: set[str] | None = None
  ) -> list[str]:
    """Finds loop-local Python var names referenced inside a lambda body."""
    if not self._loop_vars_stack:
      return []
    all_loop_vars: list[str] = []
    seen_lv: set[str] = set()
    for frame in self._loop_vars_stack:
      for v in frame:
        if v not in seen_lv:
          seen_lv.add(v)
          all_loop_vars.append(v)
    if not all_loop_vars:
      return []

    param_raws = set(local_params) if local_params else set()
    param_pys = {self._mangle_name(p) for p in param_raws}
    referenced_pys: set[str] = set()

    def _walk(n: Any, inner_locals: set[str]) -> None:
      if n is None:
        return
      if isinstance(n, FuncDeclNode):
        return
      if isinstance(n, LambdaNode):
        lam = set(inner_locals)
        for p in n.parameters:
          lam.add(p.name)
        _walk(n.body, lam)
        return
      if isinstance(n, BlockNode):
        blk = set(inner_locals)
        for s in n.statements:
          _walk(s, blk)
        return
      if isinstance(n, VarDeclNode):
        for e in n.exprs or []:
          _walk(e, inner_locals)
        for name in n.names:
          inner_locals.add(name)
        return
      if isinstance(n, (IdentifierNode, MoveNode)):
        if n.name not in inner_locals and n.name not in param_raws:
          referenced_pys.add(self._resolve_var_name(n.name))
        return
      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, list):
            for item in v:
              _walk(item, inner_locals)
          elif isinstance(v, ASTNode):
            _walk(v, inner_locals)

    _walk(node, set(param_raws))
    return [
      v for v in all_loop_vars if v in referenced_pys and v not in param_pys
    ]

  def _visit_block(
    self,
    node: BlockNode | None,
    extra_destructibles: list[str] | None = None,
  ) -> None:
    """Visits a BlockNode with lexical scope isolation and LIFO RAII teardown.
    """
    if node is None:
      return
    prev_wb = self._unwrap_writebacks.copy()
    self._unwrap_writebacks = dict(prev_wb)
    prev_id_map = self._identifier_map.copy()
    prev_plain = set(self._plain_local_containers)
    pushed_scope = bool(self._lexical_scopes)
    if pushed_scope:
      self._lexical_scopes.append(set())
    loop_frame_len = (
      len(self._loop_vars_stack[-1]) if self._loop_vars_stack else None
    )

    self.destructor_stack.append([])
    for d_var in extra_destructibles or []:
      self.destructor_stack[-1].append(d_var)
      self._var_branch_depth[d_var] = self._branch_depth
    block_destructibles = self._block_destructibles.get(node)
    if block_destructibles:
      for d_var in block_destructibles:
        if d_var not in self.destructor_stack[-1]:
          self.destructor_stack[-1].append(d_var)
          self._var_branch_depth[d_var] = self._branch_depth

    try:
      if not node.statements:
        self.newline()
        self.emit("pass")
      else:
        self._visit_statements(node.statements)
      current_destructors = self.destructor_stack.pop()
      has_returned = bool(
        node.statements and isinstance(node.statements[-1], ReturnNode)
      )
      if not has_returned:
        for var_name in reversed(current_destructors):
          if var_name not in self.moved_vars:
            self.newline()
            self.emit(f"_sapphire_del({var_name})")
      for var_name in current_destructors:
        self.moved_vars.discard(var_name)
        self._var_branch_depth.pop(var_name, None)
    finally:
      if pushed_scope:
        self._lexical_scopes.pop()
      if loop_frame_len is not None and self._loop_vars_stack:
        del self._loop_vars_stack[-1][loop_frame_len:]
      self._identifier_map = prev_id_map
      self._unwrap_writebacks = prev_wb
      self._plain_local_containers = prev_plain

  def visit_BlockNode(self, node: BlockNode) -> None:
    self._visit_block(node)

  def _emit_lifted_lambda(self, node: LambdaNode) -> str:
    fn_name = self._next_temp_name("_lambda")
    params = [self._mangle_name(p.name) for p in node.parameters]
    param_raw_names = {p.name for p in node.parameters}
    from sapphire.code_gen.base_transpiler import is_coroutine_func

    is_coro = is_coroutine_func(node)

    caps = self._find_captured_loop_vars(node.body, param_raw_names)
    make_fn = ""
    cap_str = ""
    assigned_nonlocals = self._find_assigned_nonlocals(
      node.body, param_raw_names
    )
    assigned_globals = self._find_assigned_globals(
      node.body, local_params=set(params)
    )
    # Any outer local that is NOT a global uses nonlocal; globals that are not
    # shadowed use global.
    assigned_globals = assigned_globals - assigned_nonlocals

    # Save and isolate outer RAII / control-flow / match state.
    saved_state = (
      self.destructor_stack,
      self.loop_destructor_depth,
      self.moved_vars,
      self._var_branch_depth,
      self._pending_null_vars,
      self._pending_unconditional_null_vars,
      self._pending_destroy_moved_vars,
      self._branch_depth,
      self._current_match_target,
      self._current_match_done_flag,
      self._match_loop_depth,
      self._unwrap_writebacks,
      self._current_func_globals,
      self._loop_vars_stack,
      self._plain_local_containers,
    )
    prev_id_map = self._identifier_map.copy()
    prev_var_boxes = self._var_param_boxes.copy()
    for p in node.parameters:
      if getattr(p, "is_mutable", False):
        mangled_p = self._mangle_name(p.name)
        self._var_param_boxes[p.name] = mangled_p
        self._identifier_map[p.name] = f"{mangled_p}[0]"
      else:
        self._var_param_boxes.pop(p.name, None)
        self._identifier_map.pop(p.name, None)
    self._lexical_scopes.append(set(param_raw_names))

    self.destructor_stack = []
    self.loop_destructor_depth = []
    self.moved_vars = set()
    self._var_branch_depth = {}
    self._pending_null_vars = []
    self._pending_unconditional_null_vars = []
    self._pending_destroy_moved_vars = []
    self._branch_depth = 0
    self._current_match_target = None
    self._current_match_done_flag = None
    self._match_loop_depth = 0
    self._unwrap_writebacks = {}
    self._current_func_globals = set(assigned_globals)
    self._loop_vars_stack = []
    self._plain_local_containers = set()

    try:
      if caps:
        make_fn = f"_make_{fn_name}"
        cap_str = ", ".join(caps)
        self.newline()
        self.emit(f"def {make_fn}({cap_str}):")
        self.indent()

      if is_coro:
        gen_name = f"_gen_{fn_name}"
        self.newline()
        self.emit(f"def {gen_name}({', '.join(params)}):")
        self.indent()
        if assigned_nonlocals:
          self.newline()
          self.emit(f"nonlocal {', '.join(sorted(assigned_nonlocals))}")
        if assigned_globals:
          self.newline()
          self.emit(f"global {', '.join(sorted(assigned_globals))}")
        if isinstance(node.body, BlockNode):
          self.visit(node.body)
        else:
          self._lift_match_expressions(node.body)
          self.newline()
          self.emit("yield ")
          self.visit(node.body)
          self._drain_pending_null_vars("None")
        self.dedent()
        self.newline()
        self.emit(f"def {fn_name}({', '.join(params)}):")
        self.indent()
        self.newline()
        if params:
          self.emit(
            f"return _SapphireCoroutine({gen_name}, {', '.join(params)})"
          )
        else:
          self.emit(f"return _SapphireCoroutine({gen_name})")
        self.dedent()
      else:
        self.newline()
        self.emit(f"def {fn_name}({', '.join(params)}):")
        self.indent()
        if assigned_nonlocals:
          self.newline()
          self.emit(f"nonlocal {', '.join(sorted(assigned_nonlocals))}")
        if assigned_globals:
          self.newline()
          self.emit(f"global {', '.join(sorted(assigned_globals))}")

        if isinstance(node.body, BlockNode):
          self.visit(node.body)
        else:
          self._lift_match_expressions(node.body)
          self.newline()
          self.emit("return ")
          self.visit(node.body)
          self._drain_pending_null_vars("None")

        self.dedent()

      if caps:
        self.newline()
        self.emit(f"return {fn_name}")
        self.dedent()
        self.newline()
        self.emit(f"{fn_name} = {make_fn}({cap_str})")
    finally:
      self._lexical_scopes.pop()
      self._identifier_map = prev_id_map
      self._var_param_boxes = prev_var_boxes
      (
        self.destructor_stack,
        self.loop_destructor_depth,
        self.moved_vars,
        self._var_branch_depth,
        self._pending_null_vars,
        self._pending_unconditional_null_vars,
        self._pending_destroy_moved_vars,
        self._branch_depth,
        self._current_match_target,
        self._current_match_done_flag,
        self._match_loop_depth,
        self._unwrap_writebacks,
        self._current_func_globals,
        self._loop_vars_stack,
        self._plain_local_containers,
      ) = saved_state

    return fn_name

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
    if not call_res or not call_res.var_param_slots:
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

    # Lift callee and argument sub-expressions (excluding outer var lvalue).
    self._lift_match_expressions(node.callee)
    for arg, p_idx in zip(node.arguments, arg_slots, strict=False):
      if p_idx in call_res.var_param_slots:
        if isinstance(arg.expr, MemberAccessNode):
          self._lift_match_expressions(arg.expr.receiver)
        elif isinstance(arg.expr, IndexExprNode):
          self._lift_match_expressions(arg.expr.array)
          self._lift_match_expressions(arg.expr.index)
        elif not isinstance(arg.expr, IdentifierNode):
          self._lift_match_expressions(arg.expr)
      else:
        self._lift_match_expressions(arg.expr)

    var_boxes: dict[int, str] = {}
    writebacks: list[tuple[Any, ...]] = []
    for idx, (arg, p_idx) in enumerate(
      zip(node.arguments, arg_slots, strict=False)
    ):
      if p_idx not in call_res.var_param_slots:
        continue
      expr = arg.expr
      if (
        isinstance(expr, IdentifierNode) and expr.name in self._var_param_boxes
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
        box = self._next_temp_name("_vb")
        self.newline()
        self.emit(f"{box} = [{c_tmp}[{i_tmp}]]")
        var_boxes[idx] = box
        writebacks.append(("index", c_tmp, i_tmp, box))
      else:
        box = self._next_temp_name("_vb")
        self.newline()
        self.emit(f"{box} = [")
        p_t = param_types[p_idx] if p_idx < len(param_types) else None
        self._emit_nested_opt_wrapped_py(expr, p_t)
        self.emit("]")
        var_boxes[idx] = box

    if not self._is_struct_constructor_call(node):
      self._record_consumed_call_moves(node.arguments)

    res_var = self._next_temp_name("_vcall")
    self.newline()
    self.emit(f"{res_var} = ")
    if node.arena_expr:
      self.visit(node.arena_expr)
      self.emit(".register(")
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
    if node.arena_expr:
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
        _, c_tmp, i_tmp, box = wb
        self.newline()
        self.emit(f"{c_tmp}[{i_tmp}] = {box}[0]")

    self._lifted_short_circuits[id(node)] = res_var

  def _lift_match_expressions(self, node: Any) -> None:
    """Lifts MatchExprNode, block/complex LambdaNode, CloneNode init, and
    short-circuiting exprs.
    """
    if node is None:
      return

    if isinstance(node, TernaryExprNode):
      if self._contains_liftable_expr(
        node.true_expr, include_moves=True
      ) or self._contains_liftable_expr(node.false_expr, include_moves=True):
        if id(node) not in self._lifted_short_circuits:
          self._lift_match_expressions(node.condition)
          res_var = self._next_temp_name("_cond_res")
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
            self.visit(node.true_expr)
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
            self.visit(node.false_expr)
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

    if (
      isinstance(node, CallNode)
      and isinstance(node.callee, MemberAccessNode)
      and node.callee.is_optional
    ):
      if any(
        self._contains_liftable_expr(arg.expr, include_moves=True)
        for arg in node.arguments
      ):
        if id(node) not in self._lifted_short_circuits:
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
          orig_recv = node.callee.receiver
          orig_opt = node.callee.is_optional
          try:
            for arg in node.arguments:
              self._lift_match_expressions(arg.expr)
            node.callee.receiver = IdentifierNode(recv_tmp)
            node.callee.is_optional = False
            self.newline()
            self.emit(f"{res_var} = ")
            self.visit(node)
            self._drain_pending_null_vars("None")
          finally:
            node.callee.receiver = orig_recv
            node.callee.is_optional = orig_opt
            self._branch_depth -= 1
          self.dedent()
          self.newline()
          self.emit("else:")
          self.indent()
          self.newline()
          self.emit(f"{res_var} = None")
          self.dedent()
          self._lifted_short_circuits[id(node)] = res_var
        return

    if isinstance(node, CallNode) and self._call_has_var_param_slots(node):
      if id(node) not in self._lifted_short_circuits:
        self._emit_lifted_var_call(node)
      return

    if isinstance(node, LambdaNode):
      if isinstance(node.body, BlockNode) or self._contains_liftable_expr(
        node.body
      ):
        if id(node) not in self._lifted_lambdas:
          self._lifted_lambdas[id(node)] = self._emit_lifted_lambda(node)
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
        _, wb_recv, wb_key = entry
        self.newline()
        self.emit(f"{wb_recv}[{wb_key}] = {py_name}")
      elif kind == "attr":
        _, wb_recv, attr_name = entry
        self.newline()
        self.emit(f"{wb_recv}.{attr_name} = {py_name}")
      elif kind == "var":
        _, target_var = entry
        self.newline()
        self.emit(f"{target_var} = {py_name}")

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
      self.emit(f"{wb_recv} = ")
      self.visit(recv_expr)
      self.newline()
      self.emit(f"{wb_key} = ")
      self.visit(key_expr)
      self.newline()
      slot_expr = (
        f"_sapphire_array_get({wb_recv}, {wb_key})"
        if is_arr
        else f"_sapphire_map_get({wb_recv}, {wb_key})"
      )
      self.emit(f"{val_var} = {slot_expr}")
      return ("index", wb_recv, wb_key)

    if binding.is_unwrap and binding.is_mutable:
      expr = binding.expr
      if isinstance(expr, IdentifierNode):
        target_var = self._resolve_var_name(expr.name)
        self.emit(f"{val_var} = {target_var}")
        return ("var", target_var)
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
        return ("attr", wb_recv, member_name)
      if isinstance(expr, IndexExprNode):
        wb_recv = self._next_temp_name("_wb_recv")
        wb_key = self._next_temp_name("_wb_key")
        self.emit(f"{wb_recv} = ")
        self.visit(expr.array)
        self.newline()
        self.emit(f"{wb_key} = ")
        self.visit(expr.index)
        self.newline()
        self.emit(f"{val_var} = {wb_recv}[{wb_key}]")
        return ("index", wb_recv, wb_key)

    self.emit(f"{val_var} = ")
    self.visit(binding.expr)
    return None

  def visit_VarDeclNode(self, node: VarDeclNode) -> None:
    extern_ann = next(
      (a for a in node.annotations if a.name == "extern"), None
    )
    if extern_ann:
      # @extern variables represent ambient host symbols (e.g. Love2D engine
      # `love`
      # or Python standard library / host modules).
      for name in node.names:
        m_name = self._mangle_name(name)
        ext_target = extern_ann.arg if extern_ann.arg else name
        self.extern_vars[name] = ext_target
        if extern_ann.arg:
          self.newline()
          self.emit("try:")
          self.indent()
          self.newline()
          self.emit(f"import {extern_ann.arg} as {m_name}")
          self.dedent()
          self.newline()
          self.emit("except ImportError:")
          self.indent()
          self.newline()
          self.emit("pass")
          self.dedent()
      return

    # Lift any match / block-lambda / clone expressions in RHS BEFORE declaring
    # new locals
    # so `var x = match x { ... };` resolves RHS `x` to the outer binding!
    self._lift_match_expressions(node.exprs)

    # Pre-emit RHS into a buffer? No — emit RHS directly via sub-transpiler ONLY
    # if needed,
    # OR simply compute target Python names BEFORE mutating `_identifier_map`!
    planned_decls: list[tuple] = []
    for idx, name in enumerate(node.names):
      mangled = self._mangle_name(name)
      if self._lexical_scopes:
        enclosing_has = any(
          name in scope for scope in self._lexical_scopes[:-1]
        )
        clashes_global = mangled in self._current_func_globals
        if enclosing_has or clashes_global:
          py_name = self._next_temp_name(f"_{mangled}_s")
        else:
          py_name = mangled
      else:
        py_name = mangled
      planned_decls.append((idx, name, py_name))

    self.newline()
    self.record_line(node.start_line)
    names_str = ", ".join(py_name for _, _, py_name in planned_decls)
    self.emit(f"{names_str}")
    if node.exprs:
      self.emit(" = ")
      for idx, expr in enumerate(node.exprs):
        if idx > 0:
          self.emit(", ")
        val_t = node.val_types[idx] if idx < len(node.val_types) else None
        dst_t = self.get_inferred_type(val_t) if val_t is not None else None
        wraps = self._nested_opt_wraps(expr, dst_t, val_t)
        if wraps > 0:
          self.emit("_SapphireSome(" * wraps)
        if self.is_borrowed_decl(node):
          self.visit(expr)
        else:
          self._emit_value_expr(expr)
        if wraps > 0:
          self.emit(")" * wraps)
    else:
      defaults = []
      for idx, _name in enumerate(node.names):
        val_type = node.val_types[idx] if idx < len(node.val_types) else None
        default_expr = get_default_value_for_type_node(val_type)
        if default_expr:
          defaults.append(self.capture_expr(default_expr))
        else:
          defaults.append("None")
      self.emit(" = " + ", ".join(defaults))

    # Now commit the newly declared names into lexical scope, shadowing map, and
    # destructor_stack.
    for idx, name, py_name in planned_decls:
      if self._lexical_scopes:
        self._lexical_scopes[-1].add(name)
        if py_name != self._mangle_name(name):
          self._identifier_map[name] = py_name
        else:
          self._identifier_map.pop(name, None)
        if self._loop_vars_stack and py_name not in self._loop_vars_stack[-1]:
          self._loop_vars_stack[-1].append(py_name)

      val_type = node.val_types[idx] if idx < len(node.val_types) else None
      type_name = extract_type_name(val_type) if val_type else None
      st_name = None
      if type_name and type_name in self.structs_with_destructor:
        st_name = type_name
      elif (
        val_type
        and (val_inferred := self.get_inferred_type(val_type)) is not None
      ):
        st_name = self._type_needs_destructor(val_inferred)
      elif node.exprs and idx < len(node.exprs):
        st_name = self._expr_destructible_struct(node.exprs[idx])
      elif node.exprs and len(node.exprs) == 1:
        st_name = self._expr_destructible_struct(
          node.exprs[0], return_index=idx
        )
      elif node.expr:
        st_name = self._expr_destructible_struct(node.expr, return_index=idx)

      if st_name and not self.is_borrowed_decl(node):
        self.variable_types[py_name] = st_name
        if self.destructor_stack:
          self.destructor_stack[-1].append(py_name)
          self._var_branch_depth[py_name] = self._branch_depth
      if (
        self._lexical_scopes
        and node.exprs
        and len(node.exprs) == len(node.names)
        and self._is_fresh_plain_container_expr(node.exprs[idx])
      ):
        self._plain_local_containers.add(name)
      else:
        self._plain_local_containers.discard(name)

  def _compound_op_helper(self, node: AssignmentNode) -> str | None:
    """Returns runtime helper name for `/=` and `%=` compound assignments."""
    if node.op not in ("/=", "%="):
      return None
    from sapphire.semantics.types import PrimitiveType

    tt = self.get_inferred_type(node.target)
    et = self.get_inferred_type(node.expr)
    is_int_op = (
      isinstance(tt, PrimitiveType)
      and tt.name == "int"
      and isinstance(et, PrimitiveType)
      and et.name == "int"
    )
    is_float_op = (isinstance(tt, PrimitiveType) and tt.name == "float") or (
      isinstance(et, PrimitiveType) and et.name == "float"
    )
    if node.op == "/=":
      if is_int_op:
        return "_sapphire_div"
      if is_float_op:
        return "_sapphire_fdiv"
      return None
    if is_int_op:
      return "_sapphire_mod"
    if is_float_op:
      return "_sapphire_fmod"
    return None

  def visit_AssignmentNode(self, node: AssignmentNode) -> None:
    self._lift_match_expressions(node.targets)
    self._lift_match_expressions(node.exprs)

    if node.op == "=":
      live_destructible_targets = [
        self._resolve_var_name(t.name)
        for t in node.targets
        if isinstance(t, IdentifierNode)
        and (
          self._is_active_destructible_var(self._resolve_var_name(t.name))
          or self._is_destructible_var_param(t)
        )
        and self._resolve_var_name(t.name) not in self.moved_vars
      ]
      if live_destructible_targets:
        tmp_base = self._next_temp_name("_reassign")
        tmp_names = [f"{tmp_base}_{i + 1}" for i in range(len(node.targets))]
        self.newline()
        self.record_line(node.start_line)
        self.emit(", ".join(tmp_names) + " = ")
        for idx, expr in enumerate(node.exprs):
          if idx > 0:
            self.emit(", ")
          t_type = (
            self.get_inferred_type(node.targets[idx])
            if idx < len(node.targets)
            else None
          )
          wraps = (
            self._nested_opt_wraps(expr, t_type)
            if isinstance(expr, ASTNode)
            else 0
          )
          if wraps > 0:
            self.emit("_SapphireSome(" * wraps)
            self._emit_value_expr(expr)
            self.emit(")" * wraps)
          else:
            self._emit_value_expr(expr)
        for py_t in live_destructible_targets:
          if (
            py_t not in self.moved_vars
            and py_t not in self._pending_null_vars
            and py_t not in self._pending_unconditional_null_vars
          ):
            self.newline()
            self.emit(f"_sapphire_del({py_t})")
        assigned_id_names = {
          self._resolve_var_name(t.name)
          for t in node.targets
          if isinstance(t, IdentifierNode)
        }
        self._drain_pending_null_vars("None", exclude=assigned_id_names)
        self.newline()
        for idx, target in enumerate(node.targets):
          if isinstance(target, IdentifierNode):
            self.moved_vars.discard(self._resolve_var_name(target.name))
            self._plain_local_containers.discard(target.name)
          if idx > 0:
            self.emit(", ")
          if (
            isinstance(target, IdentifierNode)
            and target.name in self.extern_vars
          ):
            ext_name = self.extern_vars[target.name]
            self.emit(f"_sp_builtins.{ext_name}")
          else:
            self.visit(target)
        self.emit(" = " + ", ".join(tmp_names))
        self._emit_writebacks(node.targets)
        return

      self.newline()
      self.record_line(node.start_line)
      for idx, target in enumerate(node.targets):
        if isinstance(target, IdentifierNode):
          self.moved_vars.discard(self._resolve_var_name(target.name))
          if not (
            len(node.exprs) == len(node.targets)
            and self._is_fresh_plain_container_expr(node.exprs[idx])
          ):
            self._plain_local_containers.discard(target.name)
        if idx > 0:
          self.emit(", ")
        if (
          isinstance(target, IdentifierNode) and target.name in self.extern_vars
        ):
          ext_name = self.extern_vars[target.name]
          self.emit(f"_sp_builtins.{ext_name}")
        else:
          self.visit(target)
      self.emit(" = ")
      for idx, expr in enumerate(node.exprs):
        if idx > 0:
          self.emit(", ")
        dst_t = (
          self.get_inferred_type(node.targets[idx])
          if idx < len(node.targets)
          else None
        )
        wraps = self._nested_opt_wraps(expr, dst_t)
        if wraps > 0:
          self.emit("_SapphireSome(" * wraps)
        self._emit_value_expr(expr)
        if wraps > 0:
          self.emit(")" * wraps)
      self._emit_writebacks(node.targets)
      return

    # Compound assignment (+=, -=, *=, /=, %=)
    op_helper = self._compound_op_helper(node)
    if op_helper is not None:
      self.newline()
      self.record_line(node.start_line)
      if isinstance(node.target, IdentifierNode):
        py_t = self._resolve_var_name(node.target.name)
        self.moved_vars.discard(py_t)
        if node.target.name in self.extern_vars:
          ext_lhs = (
            f"_sp_builtins.{self.extern_vars[node.target.name]}"
          )
          self.emit(f"{ext_lhs} = {op_helper}({ext_lhs}, ")
          self.visit(node.expr)
          self.emit(")")
        else:
          self.emit(f"{py_t} = {op_helper}({py_t}, ")
          self.visit(node.expr)
          self.emit(")")
      elif isinstance(node.target, MemberAccessNode):
        obj_tmp = self._next_temp_name("_div_obj")
        m_res = self.get_member_resolution(node.target)
        member_name = (
          m_res.target_name
          if m_res is not None and m_res.target_name
          else self._mangle_name(node.target.member)
        )
        self.emit(f"{obj_tmp} = ")
        self.visit(node.target.receiver)
        self.newline()
        self.emit(
          f"{obj_tmp}.{member_name} = {op_helper}({obj_tmp}.{member_name}, "
        )
        self.visit(node.expr)
        self.emit(")")
      elif isinstance(node.target, IndexExprNode):
        from sapphire.semantics.types import (
          ArrayType,
          OptionalType,
          RefType,
          SharedRefType,
        )

        arr_tmp = self._next_temp_name("_div_arr")
        idx_tmp = self._next_temp_name("_div_idx")
        self.emit(f"{arr_tmp} = ")
        self.visit(node.target.array)
        self.newline()
        arr_t = self.get_inferred_type(node.target.array)
        while isinstance(arr_t, (OptionalType, RefType, SharedRefType)):
          arr_t = (
            arr_t.base_type
            if isinstance(arr_t, OptionalType)
            else arr_t.inner_type
          )
        is_non_neg_lit = (
          isinstance(node.target.index, LiteralNode)
          and node.target.index.lit_type == "int"
          and int(node.target.index.value) >= 0
        )
        if isinstance(arr_t, ArrayType) and not is_non_neg_lit:
          self.emit(f"{idx_tmp} = _sapphire_array_idx(")
          self.visit(node.target.index)
          self.emit(")")
        else:
          self.emit(f"{idx_tmp} = ")
          self.visit(node.target.index)
        self.newline()
        self.emit(
          f"{arr_tmp}[{idx_tmp}] = {op_helper}({arr_tmp}[{idx_tmp}], "
        )
        self.visit(node.expr)
        self.emit(")")
      else:
        self.visit(node.target)
        self.emit(f" = {op_helper}(")
        self.visit(node.target)
        self.emit(", ")
        self.visit(node.expr)
        self.emit(")")
      self._emit_writebacks([node.target])
      return

    self.newline()
    self.record_line(node.start_line)
    if isinstance(node.target, IdentifierNode):
      self.moved_vars.discard(self._resolve_var_name(node.target.name))
      if node.target.name in self.extern_vars:
        ext_name = self.extern_vars[node.target.name]
        self.emit(f"_sp_builtins.{ext_name}")
      else:
        self.visit(node.target)
    else:
      self.visit(node.target)
    self.emit(f" {node.op} ")
    self.visit(node.expr)
    self._emit_writebacks([node.target])

  def _try_emit_plain_container_stmt(self, expr: ASTNode) -> bool:
    """Inlines statement-position push/clear/insert on plain local vars."""
    if not isinstance(expr, CallNode):
      return False
    callee = expr.callee
    if not isinstance(callee, MemberAccessNode) or callee.is_optional:
      return False
    if not self._is_plain_local_var(callee.receiver):
      return False
    m_res = self.get_member_resolution(callee)
    is_arr = m_res is not None and m_res.is_array_method
    is_map = m_res is not None and m_res.is_map_method
    if is_arr and callee.member == "push" and len(expr.arguments) == 1:
      self.visit(callee.receiver)
      self.emit(".append(")
      self.visit(expr.arguments[0].expr)
      self.emit(")")
      return True
    if (is_arr or is_map) and callee.member == "clear" and not expr.arguments:
      self.visit(callee.receiver)
      self.emit(".clear()")
      return True
    c_res = self.get_call_resolution(expr)
    if (
      is_map
      and callee.member == "insert"
      and len(expr.arguments) == 2
      and not (c_res is not None and c_res.requires_eval_order_temps)
    ):
      key_expr = None
      val_expr = None
      for idx, arg in enumerate(expr.arguments):
        if arg.name == "key" or (idx == 0 and not arg.name):
          key_expr = arg.expr
        elif arg.name == "value" or (idx == 1 and not arg.name):
          val_expr = arg.expr
      if key_expr is not None and val_expr is not None:
        self.visit(callee.receiver)
        self.emit("[")
        self.visit(key_expr)
        self.emit("] = ")
        self.visit(val_expr)
        return True
    return False

  def _try_emit_lazy_assert_stmt(self, expr: ASTNode) -> bool:
    """Emits statement-position `assert(cond, msg)` with lazy `msg` eval."""
    c_res = (
      self.get_call_resolution(expr) if isinstance(expr, CallNode) else None
    )
    if not (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, IdentifierNode)
      and expr.callee.name == "assert"
      and not (c_res is not None and c_res.requires_eval_order_temps)
    ):
      return False
    from sapphire.code_gen.intrinsics import _resolve_assert_args

    cond_expr, msg_expr = _resolve_assert_args(expr)
    if cond_expr is None:
      return False
    self._lift_match_expressions(cond_expr)
    self.newline()
    self.record_line(expr.start_line)
    self.emit("if not (")
    self.visit(cond_expr)
    self.emit("):")
    self.indent()
    if msg_expr is not None:
      self._lift_match_expressions(msg_expr)
      self.newline()
      self.emit("raise AssertionError(")
      self.visit(msg_expr)
      self.emit(")")
    else:
      self.newline()
      self.emit('raise AssertionError("assertion failed")')
    self.dedent()
    return True

  def visit_ExprStmtNode(self, node: ExprStmtNode) -> None:
    if isinstance(node.expr, MatchExprNode):
      self._emit_match_statement(node.expr, target_var=None)
      return
    if self._try_emit_lazy_assert_stmt(node.expr):
      return
    self._lift_match_expressions(node.expr)
    self.newline()
    self.record_line(node.start_line)
    if not self._try_emit_plain_container_stmt(node.expr):
      self.visit(node.expr)

  def visit_ReturnNode(self, node: ReturnNode) -> None:
    self._lift_match_expressions(node.expressions)
    all_active_destructors = [
      d for frame in reversed(self.destructor_stack) for d in reversed(frame)
    ]
    returned_ids = {
      self._resolve_var_name(expr.name)
      for expr in node.expressions
      if isinstance(expr, (IdentifierNode, MoveNode))
    }
    destructors_to_run = [
      d
      for d in all_active_destructors
      if d not in returned_ids
      and d not in self.moved_vars
      and d not in self._pending_null_vars
      and d not in self._pending_unconditional_null_vars
    ]

    ret_types = getattr(self, "_current_return_types", [])
    if (
      node.expressions
      and destructors_to_run
      and self._return_needs_pre_raii_temp(node)
    ):
      ret_tmps = []
      for idx, expr in enumerate(node.expressions):
        tmp_name = f"_ret_val_{idx + 1}"
        ret_tmps.append(tmp_name)
        self.newline()
        self.emit(f"{tmp_name} = ")
        ret_t = ret_types[idx] if idx < len(ret_types) else None
        self._emit_nested_opt_wrapped_py(expr, ret_t)

      self._drain_pending_destroy_moved_vars()
      for var_name in destructors_to_run:
        if (
          var_name not in self.moved_vars
          and var_name not in self._pending_null_vars
          and var_name not in self._pending_unconditional_null_vars
        ):
          self.newline()
          self.emit(f"_sapphire_del({var_name})")

      self.newline()
      self.emit("return " + ", ".join(ret_tmps))
      self._pending_null_vars.clear()
      self._pending_unconditional_null_vars.clear()
      self._pending_destroy_moved_vars.clear()
      return

    for var_name in destructors_to_run:
      if (
        var_name not in self.moved_vars
        and var_name not in self._pending_null_vars
        and var_name not in self._pending_unconditional_null_vars
      ):
        self.newline()
        self.emit(f"_sapphire_del({var_name})")

    self.newline()
    if not node.expressions:
      self.emit("return")
    else:
      self.emit("return ")
      for idx, expr in enumerate(node.expressions):
        if idx > 0:
          self.emit(", ")
        ret_t = ret_types[idx] if idx < len(ret_types) else None
        self._emit_nested_opt_wrapped_py(expr, ret_t)
    self._pending_null_vars.clear()
    self._pending_unconditional_null_vars.clear()
    self._pending_destroy_moved_vars.clear()

  def _emit_match_statement(
    self, node: MatchExprNode, target_var: str | None = ""
  ) -> str:
    self._lift_match_expressions(node.subject)

    done_flag: str | None = None
    needs_target = target_var == ""
    if needs_target:
      target_var = self._next_temp_name("_match_res")
    if target_var and any(
      self._arm_needs_done_flag(c.body) for c in node.cases
    ):
      done_flag = self._next_temp_name("_match_done")

    if needs_target:
      has_final_catchall = bool(
        node.cases
        and any(
          isinstance(p, EllipsisPatternNode) for p in node.cases[-1].patterns
        )
      )
      all_arms_assign = has_final_catchall and not done_flag and all(
        (not isinstance(c.body, BlockNode))
        or (
          bool(c.body.statements)
          and isinstance(c.body.statements[-1], (YieldNode, ReturnNode))
        )
        for c in node.cases
      )
      if not all_arms_assign:
        self.newline()
        self.emit(f"{target_var} = None")

    subj_var = self._next_temp_name("_match_subj")
    self.newline()
    self.emit(f"{subj_var} = ")
    self.visit(node.subject)

    if done_flag:
      self.newline()
      self.emit(f"{done_flag} = False")

    prev_target = self._current_match_target
    prev_done = self._current_match_done_flag
    prev_loop_depth = self._match_loop_depth
    self._current_match_target = target_var
    self._current_match_done_flag = done_flag
    self._match_loop_depth = 0

    try:
      for c_idx, case in enumerate(node.cases):
        has_ellipsis = any(
          isinstance(p, EllipsisPatternNode) for p in case.patterns
        )
        self.newline()
        if has_ellipsis:
          if c_idx == 0:
            self.emit("if True:")
          elif c_idx == len(node.cases) - 1:
            self.emit("else:")
          else:
            self.emit("elif True:")
        else:
          kw = "if" if c_idx == 0 else "elif"
          if len(case.patterns) > 1 and all(
            isinstance(p, LiteralNode) and p.lit_type != "none"
            for p in case.patterns
          ):
            self.emit(f"{kw} {subj_var} in (")
            for p_idx, pat in enumerate(case.patterns):
              if p_idx > 0:
                self.emit(", ")
              self.visit(pat)
            self.emit("):")
          else:
            self.emit(f"{kw} ")
            for p_idx, pat in enumerate(case.patterns):
              if p_idx > 0:
                self.emit(" or ")
              if isinstance(pat, LiteralNode) and pat.lit_type == "none":
                self.emit(f"({subj_var} is None)")
              else:
                self.emit(f"({subj_var} == ")
                self.visit(pat)
                self.emit(")")
            self.emit(":")

        self.indent()
        self._branch_depth += 1
        try:
          if isinstance(case.body, BlockNode):
            if not case.body.statements:
              self.newline()
              self.emit("pass")
            else:
              self.visit(case.body)
          else:
            self._lift_match_expressions(case.body)
            self.newline()
            if target_var:
              self.emit(f"{target_var} = ")
              self.visit(case.body)
            else:
              self.visit(case.body)
          self._drain_pending_null_vars("None")
        finally:
          self._branch_depth -= 1
        self.dedent()
    finally:
      self._current_match_target = prev_target
      self._current_match_done_flag = prev_done
      self._match_loop_depth = prev_loop_depth

    return target_var or ""

  def visit_YieldNode(self, node: YieldNode) -> None:
    exprs = node.expressions
    self._lift_match_expressions(exprs)
    target = self._current_match_target
    done_flag = self._current_match_done_flag
    self.newline()
    if target:
      self.emit(f"{target} = ")
      if not exprs:
        self.emit("None")
      elif len(exprs) == 1:
        self.visit(exprs[0])
      else:
        for idx, expr in enumerate(exprs):
          if idx > 0:
            self.emit(", ")
          self.visit(expr)
      if done_flag:
        self.newline()
        self.emit(f"{done_flag} = True")
    else:
      self.emit("yield")
      if not exprs:
        self.emit(" None")
      elif len(exprs) == 1:
        self.emit(" ")
        self.visit(exprs[0])
      else:
        self.emit(" ")
        for idx, expr in enumerate(exprs):
          if idx > 0:
            self.emit(", ")
          self.visit(expr)

  def visit_MatchExprNode(self, node: MatchExprNode) -> None:
    if id(node) not in self._lifted_matches:
      self._lifted_matches[id(node)] = self._emit_match_statement(node)
    self.emit(self._lifted_matches[id(node)])

  def visit_EllipsisPatternNode(self, node: EllipsisPatternNode) -> None:
    self.emit("_")

  def _emit_simple_if(self, node: IfNode) -> None:
    """Emits a standard `if cond: ... else: ...` statement."""
    if node.condition:
      self._lift_match_expressions(node.condition)
    self.newline()
    self.emit("if ")
    self.visit(node.condition)
    self.emit(":")
    self.indent()
    self._visit_in_branch(node.then_block)
    self.dedent()
    if node.else_block:
      self.newline()
      self.emit("else:")
      self.indent()
      self._visit_in_branch(node.else_block)
      self.dedent()

  def _emit_single_binding_if(self, node: IfNode, binding: Any) -> None:
    """Emits a single `if let`/`if var` (optional unwrap or init) statement."""
    self._lift_match_expressions(binding.expr)
    let_names = binding.let_names or [binding.let_name]
    let_name = binding.let_name

    st_name = self._expr_destructible_struct(binding.expr)
    is_owned_destructible = bool(
      st_name
      and (not binding.is_unwrap or self._is_owned_unwrap_expr(binding.expr))
    )
    cond_has_liftable = bool(
      node.condition
      and self._contains_liftable_expr(node.condition, include_moves=True)
    )

    # Use sequential flag form when a condition exists with either liftable
    # expressions or owned destructibles.
    if node.condition and (cond_has_liftable or is_owned_destructible):
      self._emit_multi_binding_if(node, [binding])
      return

    self.newline()
    if binding.is_unwrap:
      val_var = self._next_temp_name(f"_val_{self._mangle_name(let_name)}")
      wb_entry = self._emit_binding_rhs_and_writeback(binding, val_var)
      self.newline()

      # Map unwrapped identifier(s) to the temporary during condition eval.
      from sapphire.code_gen.base_transpiler import optional_depth

      unbox = (
        ".v"
        if optional_depth(self.get_inferred_type(binding.expr)) >= 2
        else ""
      )
      old_map = self._identifier_map.copy()
      if len(let_names) == 1:
        self._identifier_map[let_name] = f"{val_var}{unbox}"
      else:
        for idx, name in enumerate(let_names):
          self._identifier_map[name] = f"{val_var}[{idx}]"

      self.emit(f"if {val_var} is not None")
      if node.condition:
        self.emit(" and ")
        self.visit(node.condition)
      self.emit(":")
      self._identifier_map = old_map

      self.indent()
      prev_id_map = self._identifier_map.copy()
      pushed_scope = bool(self._lexical_scopes)
      if pushed_scope:
        self._lexical_scopes.append(set())
      prev_wb = self._unwrap_writebacks.copy()
      extra_destructibles: list[str] = []
      try:
        py_let_names: list[str] = []
        self.newline()
        if len(let_names) > 1:
          for idx, name in enumerate(let_names):
            py_n = self._declare_local_var(name)
            py_let_names.append(py_n)
            self.emit(f"{py_n} = {val_var}[{idx}]")
            if idx < len(let_names) - 1:
              self.newline()
        else:
          py_n = self._declare_local_var(let_name)
          py_let_names.append(py_n)
          self.emit(f"{py_n} = {val_var}{unbox}")

        if is_owned_destructible and st_name is not None:
          for py_n in py_let_names:
            self.variable_types[py_n] = st_name
            extra_destructibles.append(py_n)
        if wb_entry and len(py_let_names) == 1:
          self._unwrap_writebacks[py_let_names[0]] = wb_entry

        self._branch_depth += 1
        try:
          self._visit_block(
            node.then_block, extra_destructibles=extra_destructibles
          )
        finally:
          self._branch_depth -= 1
      finally:
        if pushed_scope:
          self._lexical_scopes.pop()
        self._identifier_map = prev_id_map
        self._unwrap_writebacks = prev_wb
      self.dedent()
    else:
      prev_id_map = self._identifier_map.copy()
      pushed_scope = bool(self._lexical_scopes)
      if pushed_scope:
        self._lexical_scopes.append(set())
      extra_destructibles = []
      try:
        py_n = self._declare_local_var(let_name)
        self.emit(f"{py_n} = ")
        self._emit_value_expr(binding.expr)
        if st_name:
          self.variable_types[py_n] = st_name
          extra_destructibles.append(py_n)
        if node.condition:
          self._lift_match_expressions(node.condition)
        self.newline()
        self.emit("if ")
        self.visit(node.condition)
        self.emit(":")
        self.indent()
        self._branch_depth += 1
        try:
          self._visit_block(
            node.then_block, extra_destructibles=extra_destructibles
          )
        finally:
          self._branch_depth -= 1
        self.dedent()
      finally:
        if pushed_scope:
          self._lexical_scopes.pop()
        self._identifier_map = prev_id_map

    if node.else_block:
      self.newline()
      self.emit("else:")
      self.indent()
      self._visit_in_branch(node.else_block)
      self.dedent()

  def _emit_multi_binding_if(self, node: IfNode, bindings: list[Any]) -> None:
    """Emits multi-binding `if` with sequential short-circuiting and LIFO
    cleanup.
    """
    cond_flag: str | None = None
    if node.else_block:
      cond_flag = self._next_temp_name("_if_ok")
      self.newline()
      self.emit(f"{cond_flag} = False")

    def emit_binding_level(
      idx: int,
      prior_destructibles: list[str],
      wb_entries: dict[str, tuple],
    ) -> None:
      if idx < len(bindings):
        b = bindings[idx]
        let_names = b.let_names or [b.let_name]
        let_name = b.let_name
        self._lift_match_expressions(b.expr)
        st_name = self._expr_destructible_struct(b.expr)
        is_owned = bool(
          st_name and (not b.is_unwrap or self._is_owned_unwrap_expr(b.expr))
        )

        if b.is_unwrap:
          val_var = self._next_temp_name(f"_val_{self._mangle_name(let_name)}")
          self.newline()
          wb_entry = self._emit_binding_rhs_and_writeback(b, val_var)
          self.newline()
          self.emit(f"if {val_var} is not None:")
          self.indent()

          prev_id_map = self._identifier_map.copy()
          pushed_scope = bool(self._lexical_scopes)
          if pushed_scope:
            self._lexical_scopes.append(set())
          try:
            py_let_names: list[str] = []
            self.newline()
            if len(let_names) > 1:
              for n_idx, name in enumerate(let_names):
                py_n = self._declare_local_var(name)
                py_let_names.append(py_n)
                self.emit(f"{py_n} = {val_var}[{n_idx}]")
                if n_idx < len(let_names) - 1:
                  self.newline()
            else:
              from sapphire.code_gen.base_transpiler import optional_depth

              unbox = (
                ".v"
                if optional_depth(self.get_inferred_type(b.expr)) >= 2
                else ""
              )
              py_n = self._declare_local_var(let_name)
              py_let_names.append(py_n)
              self.emit(f"{py_n} = {val_var}{unbox}")

            current_destructibles = list(prior_destructibles)
            if is_owned and st_name is not None:
              for py_n in py_let_names:
                self.variable_types[py_n] = st_name
                current_destructibles.append(py_n)

            next_wbs = dict(wb_entries)
            if wb_entry and len(py_let_names) == 1:
              next_wbs[py_let_names[0]] = wb_entry

            emit_binding_level(idx + 1, current_destructibles, next_wbs)
          finally:
            if pushed_scope:
              self._lexical_scopes.pop()
            self._identifier_map = prev_id_map

          self.dedent()
          if prior_destructibles:
            self.newline()
            self.emit("else:")
            self.indent()
            for d_var in reversed(prior_destructibles):
              self.newline()
              self.emit(f"_sapphire_del({d_var})")
            self.dedent()
        else:
          prev_id_map = self._identifier_map.copy()
          pushed_scope = bool(self._lexical_scopes)
          if pushed_scope:
            self._lexical_scopes.append(set())
          try:
            self.newline()
            py_n = self._declare_local_var(let_name)
            self.emit(f"{py_n} = ")
            self._emit_value_expr(b.expr)
            current_destructibles = list(prior_destructibles)
            if is_owned and st_name is not None:
              self.variable_types[py_n] = st_name
              current_destructibles.append(py_n)
            emit_binding_level(idx + 1, current_destructibles, wb_entries)
          finally:
            if pushed_scope:
              self._lexical_scopes.pop()
            self._identifier_map = prev_id_map
      else:
        prev_wb = self._unwrap_writebacks.copy()
        self._unwrap_writebacks = dict(prev_wb)
        self._unwrap_writebacks.update(wb_entries)
        try:
          if node.condition:
            self._lift_match_expressions(node.condition)
            self.newline()
            self.emit("if ")
            self.visit(node.condition)
            self.emit(":")
            self.indent()
            if cond_flag:
              self.newline()
              self.emit(f"{cond_flag} = True")
            self._branch_depth += 1
            try:
              self._visit_block(
                node.then_block, extra_destructibles=prior_destructibles
              )
            finally:
              self._branch_depth -= 1
            self.dedent()
            if prior_destructibles:
              self.newline()
              self.emit("else:")
              self.indent()
              for d_var in reversed(prior_destructibles):
                self.newline()
                self.emit(f"_sapphire_del({d_var})")
              self.dedent()
          else:
            if cond_flag:
              self.newline()
              self.emit(f"{cond_flag} = True")
            self._branch_depth += 1
            try:
              self._visit_block(
                node.then_block, extra_destructibles=prior_destructibles
              )
            finally:
              self._branch_depth -= 1
        finally:
          self._unwrap_writebacks = prev_wb

    emit_binding_level(0, [], {})

    if node.else_block and cond_flag:
      self.newline()
      self.emit(f"if not {cond_flag}:")
      self.indent()
      self._visit_in_branch(node.else_block)
      self.dedent()

  def visit_IfNode(self, node: IfNode) -> None:
    bindings = node.bindings
    if not bindings:
      self._emit_simple_if(node)
    elif len(bindings) == 1:
      self._emit_single_binding_if(node, bindings[0])
    else:
      self._emit_multi_binding_if(node, bindings)

  def visit_WhileNode(self, node: WhileNode) -> None:
    self.loop_destructor_depth.append(len(self.destructor_stack))
    self._loop_vars_stack.append([])
    self._match_loop_depth += 1
    try:
      cond_liftable = bool(
        node.condition
        and self._contains_liftable_expr(node.condition, include_moves=True)
      )
      if cond_liftable:
        self.newline()
        self.emit("while True:")
        self.indent()
        self._lift_match_expressions(node.condition)
        self.newline()
        self.emit("if not (")
        self.visit(node.condition)
        self.emit("):")
        self.indent()
        self.newline()
        self.emit("break")
        self.dedent()
        self.visit(node.block)
        done_flag = self._current_match_done_flag
        if done_flag and self._stmt_contains_match_yield(node.block):
          self.newline()
          self.emit(f"if {done_flag}:")
          self.indent()
          self.newline()
          self.emit("break")
          self.dedent()
        self.dedent()
      else:
        if node.condition:
          self._lift_match_expressions(node.condition)
        self.newline()
        self.emit("while ")
        self.visit(node.condition)
        self.emit(":")
        self.indent()
        self.visit(node.block)
        done_flag = self._current_match_done_flag
        if done_flag and self._stmt_contains_match_yield(node.block):
          self.newline()
          self.emit(f"if {done_flag}:")
          self.indent()
          self.newline()
          self.emit("break")
          self.dedent()
        self.dedent()
    finally:
      self._match_loop_depth -= 1
      self._loop_vars_stack.pop()
      self.loop_destructor_depth.pop()

  def visit_ForNode(self, node: ForNode) -> None:
    self.loop_destructor_depth.append(len(self.destructor_stack))
    self._match_loop_depth += 1
    prev_id_map = self._identifier_map.copy()
    prev_wb = self._unwrap_writebacks.copy()
    pushed_scope = bool(self._lexical_scopes)
    if pushed_scope:
      self._lexical_scopes.append(set())
    self._loop_vars_stack.append([])
    try:
      self._lift_match_expressions(node.iterable)
      is_mut = node.is_mutable
      is_range_call = (
        isinstance(node.iterable, CallNode)
        and isinstance(node.iterable.callee, IdentifierNode)
        and node.iterable.callee.name == "range"
      )

      if node.key_var is not None:
        if is_mut:
          iter_tmp = self._next_temp_name("_for_iter")
          self.newline()
          self.emit(f"{iter_tmp} = ")
          self.visit(node.iterable)
          k_py = self._declare_local_var(node.key_var)
          v_py = self._declare_local_var(node.val_var or node.loop_var)
          self.newline()
          self.emit(
            f"for {k_py}, {v_py} in "
            f"_sapphire_unwrap_write({iter_tmp}).items():"
          )
          self._unwrap_writebacks[v_py] = ("index", iter_tmp, k_py)
        else:
          iter_code = self.capture_expr(node.iterable)
          k_py = self._declare_local_var(node.key_var)
          v_py = self._declare_local_var(node.val_var or node.loop_var)
          self.newline()
          self.emit(
            f"for {k_py}, {v_py} in _sapphire_unwrap_read({iter_code}).items():"
          )
      else:
        if is_mut and not is_range_call:
          iter_tmp = self._next_temp_name("_for_iter")
          idx_tmp = self._next_temp_name("_for_idx")
          self.newline()
          self.emit(f"{iter_tmp} = ")
          self.visit(node.iterable)
          v_py = self._declare_local_var(node.val_var or node.loop_var)
          self.newline()
          self.emit(
            f"for {idx_tmp}, {v_py} in "
            f"enumerate(_sapphire_unwrap_write({iter_tmp})):"
          )
          self._unwrap_writebacks[v_py] = ("index", iter_tmp, idx_tmp)
        else:
          iter_code = self.capture_expr(node.iterable)
          v_py = self._declare_local_var(node.val_var or node.loop_var)
          self.newline()
          self.emit(f"for {v_py} in {iter_code}:")

      self.indent()
      self.visit(node.block)
      done_flag = self._current_match_done_flag
      if done_flag and self._stmt_contains_match_yield(node.block):
        self.newline()
        self.emit(f"if {done_flag}:")
        self.indent()
        self.newline()
        self.emit("break")
        self.dedent()
      self.dedent()
    finally:
      self._match_loop_depth -= 1
      self._loop_vars_stack.pop()
      if pushed_scope:
        self._lexical_scopes.pop()
      self._identifier_map = prev_id_map
      self._unwrap_writebacks = prev_wb
      self.loop_destructor_depth.pop()

  def visit_BreakNode(self, node: BreakNode) -> None:
    self._emit_loop_destructors()
    self.newline()
    self.emit("break")

  def visit_ContinueNode(self, node: ContinueNode) -> None:
    self._emit_loop_destructors()
    self.newline()
    self.emit("continue")

  def visit_GuardClauseNode(self, node: GuardClauseNode) -> None:
    if node.binding:
      self.visit(node.binding.expr)
    elif node.condition:
      self.visit(node.condition)

  def visit_GuardStmtNode(self, node: GuardStmtNode) -> None:
    pre_guard_id_map = self._identifier_map.copy()
    has_destructible_clause = any(
      clause.binding is not None
      and bool(self._expr_destructible_struct(clause.binding.expr))
      and (
        not clause.binding.is_unwrap
        or self._is_owned_unwrap_expr(clause.binding.expr)
      )
      for clause in node.clauses
    )
    if self._guard_can_fold_else(
      node, has_destructible_clause=has_destructible_clause
    ):
      guard_ok = self._next_temp_name("_guard_ok")
      self.newline()
      self.emit(f"{guard_ok} = True")
      indent_depth = 0
      for clause in node.clauses:
        if clause.binding:
          binding = clause.binding
          self._lift_match_expressions(binding.expr)
          let_names = binding.let_names or [binding.let_name]
          tmp_var = self._next_temp_name("_guard_val")
          self.newline()
          wb_entry = self._emit_binding_rhs_and_writeback(binding, tmp_var)
          if binding.is_unwrap:
            self.newline()
            self.emit(f"if {tmp_var} is None:")
            self.indent()
            self.newline()
            self.emit(f"{guard_ok} = False")
            self.dedent()
            self.newline()
            self.emit("else:")
            self.indent()
            indent_depth += 1
          self.newline()
          py_let_names: list[str] = []
          if len(let_names) > 1:
            for idx, name in enumerate(let_names):
              py_n = self._declare_local_var(name)
              py_let_names.append(py_n)
              self.emit(f"{py_n} = {tmp_var}[{idx}]")
              if idx < len(let_names) - 1:
                self.newline()
          else:
            from sapphire.code_gen.base_transpiler import optional_depth

            unbox = (
              ".v"
              if binding.is_unwrap
              and optional_depth(self.get_inferred_type(binding.expr)) >= 2
              else ""
            )
            py_n = self._declare_local_var(binding.let_name)
            py_let_names.append(py_n)
            self.emit(f"{py_n} = {tmp_var}{unbox}")
          if wb_entry and len(py_let_names) == 1:
            self._unwrap_writebacks[py_let_names[0]] = wb_entry
        elif clause.condition:
          self._lift_match_expressions(clause.condition)
          self.newline()
          self.emit("if not (")
          self.visit(clause.condition)
          self.emit("):")
          self.indent()
          self.newline()
          self.emit(f"{guard_ok} = False")
          self.dedent()
          self.newline()
          self.emit("else:")
          self.indent()
          indent_depth += 1
      if indent_depth > 0:
        # Ensure the innermost `else:` block is non-empty when the last clause
        # was a condition clause.
        if node.clauses[-1].condition is not None:
          self.newline()
          self.emit("pass")
        for _ in range(indent_depth):
          self.dedent()
      self.newline()
      self.emit(f"if not {guard_ok}:")
      self.indent()
      post_guard_id_map = self._identifier_map
      self._identifier_map = pre_guard_id_map
      try:
        self._visit_in_branch(node.else_block)
      finally:
        self._identifier_map = post_guard_id_map
      self.dedent()
      return

    for clause in node.clauses:
      if clause.binding:
        binding = clause.binding
        self._lift_match_expressions(binding.expr)
        let_names = binding.let_names or [binding.let_name]
        tmp_var = self._next_temp_name("_guard_val")

        self.newline()
        wb_entry = self._emit_binding_rhs_and_writeback(binding, tmp_var)
        self.newline()

        if binding.is_unwrap:
          self.emit(f"if {tmp_var} is None:")
          self.indent()
          saved_id_map = self._identifier_map
          self._identifier_map = pre_guard_id_map
          try:
            self._visit_in_branch(node.else_block)
          finally:
            self._identifier_map = saved_id_map
          self.dedent()
          self.newline()

        py_let_names = []
        if len(let_names) > 1:
          for idx, name in enumerate(let_names):
            py_n = self._declare_local_var(name)
            py_let_names.append(py_n)
            self.emit(f"{py_n} = {tmp_var}[{idx}]")
            if idx < len(let_names) - 1:
              self.newline()
        else:
          from sapphire.code_gen.base_transpiler import optional_depth

          unbox = (
            ".v"
            if binding.is_unwrap
            and optional_depth(self.get_inferred_type(binding.expr)) >= 2
            else ""
          )
          py_n = self._declare_local_var(binding.let_name)
          py_let_names.append(py_n)
          self.emit(f"{py_n} = {tmp_var}{unbox}")

        st_name = self._expr_destructible_struct(binding.expr)
        if st_name and (
          not binding.is_unwrap or self._is_owned_unwrap_expr(binding.expr)
        ):
          for py_n in py_let_names:
            self.variable_types[py_n] = st_name
            if self.destructor_stack:
              self.destructor_stack[-1].append(py_n)
              self._var_branch_depth[py_n] = self._branch_depth

        if wb_entry and len(py_let_names) == 1:
          self._unwrap_writebacks[py_let_names[0]] = wb_entry
      elif clause.condition:
        self._lift_match_expressions(clause.condition)
        self.newline()
        self.emit("if not (")
        self.visit(clause.condition)
        self.emit("):")
        self.indent()
        saved_id_map = self._identifier_map
        self._identifier_map = pre_guard_id_map
        try:
          self._visit_in_branch(node.else_block)
        finally:
          self._identifier_map = saved_id_map
        self.dedent()
