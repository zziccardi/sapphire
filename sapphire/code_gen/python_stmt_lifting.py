"""Statement lifting, lambda capture, and writeback mixin for Python."""

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ArrayLiteralNode,
  AssignmentNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CloneNode,
  EllipsisPatternNode,
  ForNode,
  FuncDeclNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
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

class PythonStmtLiftingMixin(_PythonTranspilerBase):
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

  def _find_assigned_nonlocals(
    self, node: Any, local_params: set[str] | None = None
  ) -> set[str]:
    """Finds enclosing function-local Python var names assigned within *node*
    (including implicit writebacks from `var` arguments and mutable
    `if var`/`guard var` unwraps).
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

    def _mark_nonlocal(raw_name: str, inner_locals: set[str]) -> None:
      if (
        raw_name in outer_raws
        and raw_name not in inner_locals
        and raw_name not in param_raws
      ):
        py_n = self._resolve_var_name(raw_name)
        if py_n not in self._current_func_globals and "[" not in py_n:
          assigned_py.add(py_n)

    def _walk(n: Any, inner_locals: set[str]) -> None:
      if n is None:
        return
      if isinstance(n, list):
        for item in n:
          _walk(item, inner_locals)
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
          if (
            b.is_unwrap
            and b.is_mutable
            and isinstance(b.expr, IdentifierNode)
          ):
            _mark_nonlocal(b.expr.name, br)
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
            if (
              cl.binding.is_unwrap
              and cl.binding.is_mutable
              and isinstance(cl.binding.expr, IdentifierNode)
            ):
              _mark_nonlocal(cl.binding.expr.name, inner_locals)
            for name in cl.binding.let_names or [cl.binding.let_name]:
              if name:
                inner_locals.add(name)
          elif cl.condition:
            _walk(cl.condition, inner_locals)
        _walk(n.else_block, set(inner_locals))
        return
      if isinstance(n, AssignmentNode):
        for t in n.targets:
          if isinstance(t, IdentifierNode):
            _mark_nonlocal(t.name, inner_locals)
      elif isinstance(n, CallNode):
        for var_arg in self._get_call_var_slot_args(n):
          if isinstance(var_arg, IdentifierNode):
            _mark_nonlocal(var_arg.name, inner_locals)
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

  def _mark_closure_boxed_loop_decls(self, block: Any) -> None:
    """Marks loop-local `var` declarations mutated by nested closures so they
    are allocated as per-iteration 1-element mutable cells.
    """
    if block is None:
      return

    # Python closures bind loop variables by cell reference across iterations;
    # boxing mutated loop-local `var` bindings into per-iteration 1-element
    # lists ensures each iteration's closure mutates its own independent cell.
    def _find_mutated_in_lambda(
      n: Any, active_decls: dict[str, tuple[int, int]], shadowed: set[str]
    ) -> None:
      # Stop at nested `FuncDeclNode` boundaries because Sapphire named
      # functions cannot capture enclosing locals.
      if n is None or isinstance(n, FuncDeclNode):
        return
      if isinstance(n, list):
        for item in n:
          _find_mutated_in_lambda(item, active_decls, shadowed)
        return
      if isinstance(n, LambdaNode):
        lam_sh = set(shadowed)
        for p in n.parameters:
          lam_sh.add(p.name)
        _find_mutated_in_lambda(n.body, active_decls, lam_sh)
        return
      if isinstance(n, BlockNode):
        blk_sh = set(shadowed)
        for s in n.statements:
          _find_mutated_in_lambda(s, active_decls, blk_sh)
        return
      if isinstance(n, VarDeclNode):
        for e in n.exprs or []:
          _find_mutated_in_lambda(e, active_decls, shadowed)
        for name in n.names:
          shadowed.add(name)
        return
      if isinstance(n, IfNode):
        br_sh = set(shadowed)
        for b in n.bindings:
          _find_mutated_in_lambda(b.expr, active_decls, br_sh)
          if (
            b.is_unwrap
            and b.is_mutable
            and isinstance(b.expr, IdentifierNode)
            and b.expr.name in active_decls
            and b.expr.name not in br_sh
          ):
            self._closure_boxed_decls.add(active_decls[b.expr.name])
          for name in b.let_names or [b.let_name]:
            if name:
              br_sh.add(name)
        if n.condition:
          _find_mutated_in_lambda(n.condition, active_decls, br_sh)
        _find_mutated_in_lambda(n.then_block, active_decls, set(br_sh))
        if n.else_block:
          _find_mutated_in_lambda(n.else_block, active_decls, set(shadowed))
        return
      if isinstance(n, GuardStmtNode):
        for cl in n.clauses:
          if cl.binding:
            _find_mutated_in_lambda(cl.binding.expr, active_decls, shadowed)
            if (
              cl.binding.is_unwrap
              and cl.binding.is_mutable
              and isinstance(cl.binding.expr, IdentifierNode)
            ):
              raw = cl.binding.expr.name
              if raw in active_decls and raw not in shadowed:
                self._closure_boxed_decls.add(active_decls[raw])
            for name in cl.binding.let_names or [cl.binding.let_name]:
              if name:
                shadowed.add(name)
          elif cl.condition:
            _find_mutated_in_lambda(cl.condition, active_decls, shadowed)
        _find_mutated_in_lambda(n.else_block, active_decls, set(shadowed))
        return
      if isinstance(n, ForNode):
        _find_mutated_in_lambda(n.iterable, active_decls, shadowed)
        lp_sh = set(shadowed)
        if n.val_var:
          lp_sh.add(n.val_var)
        if n.key_var:
          lp_sh.add(n.key_var)
        _find_mutated_in_lambda(n.block, active_decls, lp_sh)
        return
      if isinstance(n, AssignmentNode):
        for t in n.targets:
          if (
            isinstance(t, IdentifierNode)
            and t.name in active_decls
            and t.name not in shadowed
          ):
            self._closure_boxed_decls.add(active_decls[t.name])
      elif isinstance(n, CallNode):
        for var_arg in self._get_call_var_slot_args(n):
          if (
            isinstance(var_arg, IdentifierNode)
            and var_arg.name in active_decls
            and var_arg.name not in shadowed
          ):
            self._closure_boxed_decls.add(active_decls[var_arg.name])
      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _find_mutated_in_lambda(v, active_decls, shadowed)

    def _scan_loop(n: Any, active_decls: dict[str, tuple[int, int]]) -> None:
      if n is None or isinstance(n, FuncDeclNode):
        return
      if isinstance(n, list):
        for item in n:
          _scan_loop(item, active_decls)
        return
      if isinstance(n, LambdaNode):
        lam_sh = {p.name for p in n.parameters}
        _find_mutated_in_lambda(n.body, active_decls, lam_sh)
        return
      if isinstance(n, BlockNode):
        blk_decls = dict(active_decls)
        for s in n.statements:
          _scan_loop(s, blk_decls)
        return
      if isinstance(n, VarDeclNode):
        for e in n.exprs or []:
          _scan_loop(e, active_decls)
        for idx, name in enumerate(n.names):
          if n.is_mutable:
            active_decls[name] = (id(n), idx)
          else:
            active_decls.pop(name, None)
        return
      if isinstance(n, IfNode):
        br_decls = dict(active_decls)
        for b in n.bindings:
          _scan_loop(b.expr, br_decls)
          for name in b.let_names or [b.let_name]:
            if name:
              br_decls.pop(name, None)
        if n.condition:
          _scan_loop(n.condition, br_decls)
        _scan_loop(n.then_block, dict(br_decls))
        if n.else_block:
          _scan_loop(n.else_block, dict(active_decls))
        return
      if isinstance(n, ForNode):
        _scan_loop(n.iterable, active_decls)
        lp_decls = dict(active_decls)
        if n.val_var:
          lp_decls.pop(n.val_var, None)
        if n.key_var:
          lp_decls.pop(n.key_var, None)
        _scan_loop(n.block, lp_decls)
        return
      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _scan_loop(v, active_decls)

    _scan_loop(block, {})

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
          if n.name in self._var_param_boxes:
            referenced_pys.add(self._var_param_boxes[n.name])
          else:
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

  def _emit_lifted_lambda(self, node: LambdaNode) -> str:
    params = [self._mangle_name(p.name) for p in node.parameters]
    param_raw_names = {p.name for p in node.parameters}
    from sapphire.code_gen.base_transpiler import is_coroutine_func
    from sapphire.semantics.types import CoroutineType, FunctionType

    lam_t = self.get_inferred_type(node)
    is_coro = is_coroutine_func(node) or (
      isinstance(lam_t, FunctionType)
      and isinstance(lam_t.return_type, CoroutineType)
    )

    caps = self._find_captured_loop_vars(node.body, param_raw_names)
    sref_caps = self._find_captured_shared_refs(node)
    sref_cap_set = set(sref_caps)
    bound_caps = list(caps)
    for sc in sref_caps:
      if sc not in bound_caps:
        bound_caps.append(sc)
    make_fn = ""
    cap_param_str = ""
    cap_arg_str = ""
    assigned_nonlocals = self._find_assigned_nonlocals(
      node.body, param_raw_names
    )
    assigned_globals = self._find_assigned_globals(
      node.body, local_params=set(params)
    )
    # Any outer local that is NOT a global uses nonlocal; globals that are not
    # shadowed use global.
    assigned_globals = assigned_globals - assigned_nonlocals

    hoist_to_module = (
      not bound_caps
      and not assigned_nonlocals
      and self._can_hoist_lambda(node, is_coro=is_coro)
    )
    if hoist_to_module:
      hoist_idx = len(self._hoisted_lambdas) + 1
      fn_name = f"_sp_fn_{hoist_idx}"
    else:
      fn_name = self._next_temp_name("_lambda")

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
      self._current_return_types,
      self._current_coro_yield_type,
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
    self._current_return_types = self._resolve_func_return_types(node)
    self._current_coro_yield_type = self._resolve_coro_yield_type(node)

    try:
      if bound_caps:
        make_fn = f"_make_{fn_name}"
        cap_param_str = ", ".join(bound_caps)
        cap_arg_str = ", ".join(
          f"_sapphire_retain_shared_ref({c})" if c in sref_cap_set else c
          for c in bound_caps
        )
        self.newline()
        self.emit(f"def {make_fn}({cap_param_str}):")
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
          if not self._body_has_coroutine_yield(node.body):
            self.newline()
            self.emit("if False: yield")
        else:
          self._lift_match_expressions(node.body)
          self.newline()
          self.emit("yield ")
          self._emit_nested_opt_wrapped_py(
            node.body, self._current_coro_yield_type, copy_fixed_array=True
          )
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
        if hoist_to_module:
          prev_indent = self.indent_level
          self.indent_level = 0
          self._identifier_map = {
            p.name: f"{self._mangle_name(p.name)}[0]"
            for p in node.parameters
            if getattr(p, "is_mutable", False)
          }
          self._var_param_boxes = {
            p.name: self._mangle_name(p.name)
            for p in node.parameters
            if getattr(p, "is_mutable", False)
          }
          try:
            with self.scoped_buffer() as buf:
              self.emit(f"def {fn_name}({', '.join(params)}):")
              self.indent()
              if assigned_globals:
                self.newline()
                self.emit(f"global {', '.join(sorted(assigned_globals))}")
              if isinstance(node.body, BlockNode):
                self.visit(node.body)
              else:
                self._lift_match_expressions(node.body)
                self.newline()
                self.emit("return ")
                ret_t = (
                  self._current_return_types[0]
                  if self._current_return_types
                  else None
                )
                self._emit_nested_opt_wrapped_py(
                  node.body, ret_t, copy_fixed_array=True
                )
                self._drain_pending_null_vars("None")
              self.dedent()
          finally:
            self.indent_level = prev_indent
          self._hoisted_lambdas.append((fn_name, buf.get_output()))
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
            ret_t = (
              self._current_return_types[0]
              if self._current_return_types
              else None
            )
            self._emit_nested_opt_wrapped_py(
              node.body, ret_t, copy_fixed_array=True
            )
            self._drain_pending_null_vars("None")

          self.dedent()

      if bound_caps:
        self.newline()
        self.emit(f"return {fn_name}")
        self.dedent()
        self.newline()
        self.emit(f"{fn_name} = {make_fn}({cap_arg_str})")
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
        self._current_return_types,
        self._current_coro_yield_type,
      ) = saved_state

    return fn_name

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
      if p_idx in boxed_slots or self._contains_liftable_expr(
        arg.expr
      ):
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

    if not self._is_struct_constructor_call(node):
      self._record_consumed_call_moves(node.arguments)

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
    if node is None:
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
      and node.callee.is_optional
    ):
      has_var_slots = self._call_has_var_param_slots(node)
      if has_var_slots or any(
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
            node.callee.receiver = IdentifierNode(recv_tmp)
            node.callee.is_optional = False
            if has_var_slots:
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

    if isinstance(node, CallNode):
      self._lift_match_expressions(node.callee)
      self._lift_ordered_exprs([arg.expr for arg in node.arguments])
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
        isinstance(node.body, BlockNode)
        or self._contains_liftable_expr(node.body)
      ) and id(node) not in self._lifted_lambdas:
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
