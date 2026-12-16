"""Control-flow (if, while, for, match, yield, guard) mixin for Python."""

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  BreakNode,
  CallNode,
  ContinueNode,
  EllipsisPatternNode,
  ForNode,
  GuardClauseNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  LiteralNode,
  MatchExprNode,
  ReturnNode,
  WhileNode,
  YieldNode,
)

if TYPE_CHECKING:
  from sapphire.code_gen.python_transpiler import (
    PythonTranspiler as _PythonTranspilerBase,
  )
else:
  _PythonTranspilerBase = object

class PythonControlFlowMixin(_PythonTranspilerBase):
  """Control-flow (if, while, for, match, yield, guard) mixin for Python."""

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
    subj_t = self.get_inferred_type(node.subject)
    match_t = self.get_inferred_type(node)
    self.newline()
    self.emit(f"{subj_var} = ")
    self.visit(node.subject)
    self._drain_pending_null_vars("None")

    if done_flag:
      self.newline()
      self.emit(f"{done_flag} = False")

    prev_target = self._current_match_target
    prev_done = self._current_match_done_flag
    prev_loop_depth = self._match_loop_depth
    prev_match_node = self._current_match_node
    self._current_match_target = target_var
    self._current_match_done_flag = done_flag
    self._match_loop_depth = 0
    self._current_match_node = node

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
              self._emit_nested_opt_wrapped_py(pat, subj_t)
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
                self._emit_match_pattern_py(pat, subj_t)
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
              self._emit_nested_opt_wrapped_py(
                case.body, match_t, copy_fixed_array=True
              )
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
      self._current_match_node = prev_match_node

    return target_var or ""

  def visit_YieldNode(self, node: YieldNode) -> None:
    exprs = node.expressions
    self._lift_match_expressions(exprs)
    target = self._current_match_target
    done_flag = self._current_match_done_flag
    self.newline()
    if target:
      match_t = (
        self.get_inferred_type(self._current_match_node)
        if self._current_match_node is not None
        else None
      )
      self.emit(f"{target} = ")
      if not exprs:
        self.emit("None")
      elif len(exprs) == 1:
        self._emit_nested_opt_wrapped_py(
          exprs[0], match_t, copy_fixed_array=True
        )
      else:
        for idx, expr in enumerate(exprs):
          if idx > 0:
            self.emit(", ")
          self.visit(expr)
      if done_flag:
        self.newline()
        self.emit(f"{done_flag} = True")
    else:
      yield_t = getattr(self, "_current_coro_yield_type", None)
      self.emit("yield")
      if not exprs:
        self.emit(" None")
      elif len(exprs) == 1:
        self.emit(" ")
        self._emit_nested_opt_wrapped_py(
          exprs[0], yield_t, copy_fixed_array=True
        )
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

  def _emit_match_pattern_py(self, pat: ASTNode, subj_t: Any) -> None:
    """Emits a match pattern, resolving unqualified enum shorthands."""
    from sapphire.common.string_escapes import (
      decode_sapphire_string,
      encode_python_string,
    )
    from sapphire.semantics.types import EnumType, OptionalType

    if isinstance(pat, IdentifierNode):
      enum_t = subj_t.base_type if isinstance(subj_t, OptionalType) else subj_t
      if isinstance(enum_t, EnumType) and pat.name in enum_t.variants:
        val = enum_t.variants[pat.name]
        if isinstance(val, str):
          self.emit(encode_python_string(decode_sapphire_string(val)))
        else:
          self.emit(str(val))
        return
    self._emit_nested_opt_wrapped_py(pat, subj_t)

  def visit_EllipsisPatternNode(self, node: EllipsisPatternNode) -> None:
    self.emit("_")

  def _emit_simple_if(self, node: IfNode) -> None:
    """Emits a standard `if cond: ... else: ...` statement."""
    if node.condition and self._contains_liftable_expr(
      node.condition, include_moves=True
    ):
      self._lift_match_expressions(node.condition)
      cond_tmp = self._next_temp_name("_if_cond")
      self.newline()
      self.emit(f"{cond_tmp} = ")
      self.visit(node.condition)
      self._drain_pending_null_vars("None")
      self.newline()
      self.emit(f"if {cond_tmp}:")
    else:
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
      self._drain_pending_null_vars("None")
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
        self._drain_pending_null_vars("None")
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
          self._drain_pending_null_vars("None")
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
            self._drain_pending_null_vars("None")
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
            if self._contains_liftable_expr(
              node.condition, include_moves=True
            ):
              cond_tmp = self._next_temp_name("_if_cond")
              self.newline()
              self.emit(f"{cond_tmp} = ")
              self.visit(node.condition)
              self._drain_pending_null_vars("None")
              self.newline()
              self.emit(f"if {cond_tmp}:")
            else:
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
    self._mark_closure_boxed_loop_decls(node.block)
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
        cond_tmp = self._next_temp_name("_while_cond")
        self.newline()
        self.emit(f"{cond_tmp} = ")
        self.visit(node.condition)
        self._drain_pending_null_vars("None")
        self.newline()
        self.emit(f"if not ({cond_tmp}):")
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
    self._mark_closure_boxed_loop_decls(node.block)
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
            f"_sp_builtins.enumerate(_sapphire_unwrap_write({iter_tmp})):"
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
          self._drain_pending_null_vars("None")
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
          if self._contains_liftable_expr(
            clause.condition, include_moves=True
          ):
            cond_tmp = self._next_temp_name("_guard_cond")
            self.newline()
            self.emit(f"{cond_tmp} = ")
            self.visit(clause.condition)
            self._drain_pending_null_vars("None")
            self.newline()
            self.emit(f"if not ({cond_tmp}):")
          else:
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
        self._drain_pending_null_vars("None")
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
        if self._contains_liftable_expr(clause.condition, include_moves=True):
          cond_tmp = self._next_temp_name("_guard_cond")
          self.newline()
          self.emit(f"{cond_tmp} = ")
          self.visit(clause.condition)
          self._drain_pending_null_vars("None")
          self.newline()
          self.emit(f"if not ({cond_tmp}):")
        else:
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
