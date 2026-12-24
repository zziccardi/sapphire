"""Control-flow (if, while, for, match, yield, guard) mixin for Lua."""

from dataclasses import fields as dataclass_fields
from typing import TYPE_CHECKING, Any

from sapphire.code_gen.intrinsics import _resolve_range_args
from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  BreakNode,
  CallNode,
  ContinueNode,
  EllipsisPatternNode,
  ForNode,
  FuncDeclNode,
  GuardClauseNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  LambdaNode,
  LiteralNode,
  MatchExprNode,
  UnaryOpNode,
  WhileNode,
  YieldNode,
)
from sapphire.semantics.symbol_table import RangeType
from sapphire.semantics.types import (
  ArrayType,
  GenericTypeParameter,
  MapType,
  StructType,
  TraitType,
)

_LUA_MATCH_EQ_TYPES = (
  ArrayType, MapType, StructType, TraitType, GenericTypeParameter
)


def _extract_const_int(expr: Any) -> int | None:
  """Extracts a compile-time integer literal (with optional unary +/-)."""
  if isinstance(expr, LiteralNode) and expr.lit_type == "int":
    return int(expr.value)
  if isinstance(expr, UnaryOpNode) and expr.op in ("-", "+"):
    inner = _extract_const_int(expr.expr)
    if inner is not None:
      return -inner if expr.op == "-" else inner
  return None


def _has_continue_node(node: ASTNode) -> bool:
  if isinstance(node, ContinueNode):
    return True
  if isinstance(node, (WhileNode, ForNode, LambdaNode, FuncDeclNode)):
    return False
  for f in dataclass_fields(node):
    if f.name.startswith("_"):
      continue
    attr_val = getattr(node, f.name)
    if isinstance(attr_val, ASTNode):
      if _has_continue_node(attr_val):
        return True
    elif isinstance(attr_val, list):
      for item in attr_val:
        if isinstance(item, ASTNode) and _has_continue_node(item):
          return True
  return False


if TYPE_CHECKING:
  from sapphire.code_gen.lua_transpiler import (
    LuaTranspiler as _LuaTranspilerBase,
  )
else:
  _LuaTranspilerBase = object

class LuaControlFlowMixin(_LuaTranspilerBase):
  """Control-flow (if, while, for, match, yield, guard) mixin for Lua."""

  def _scan_match_yield_arity(self, node: MatchExprNode) -> int:
    """Returns the output arity (>= 1) of a MatchExprNode."""
    from sapphire.semantics.types import MultiReturnType

    inferred = self.get_inferred_type(node)
    if isinstance(inferred, MultiReturnType):
      return max(1, len(inferred.types))
    max_arity = 1

    def _walk(n: Any) -> None:
      nonlocal max_arity
      if n is None or isinstance(n, (MatchExprNode, LambdaNode, FuncDeclNode)):
        return
      if isinstance(n, YieldNode):
        exprs = n.expressions
        if len(exprs) > max_arity:
          max_arity = len(exprs)
        return
      if isinstance(n, list):
        for item in n:
          _walk(item)
        return
      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if not k.startswith("_") and isinstance(v, (ASTNode, list)):
            _walk(v)

    for case in node.cases:
      if isinstance(case.body, BlockNode):
        _walk(case.body)
    return max_arity

  def _emit_match_statement(
    self, node: MatchExprNode, target_var: str | None = ""
  ) -> str:
    self._lift_match_expressions(node.subject)

    if target_var == "":
      arity = self._scan_match_yield_arity(node)
      base_var = self._next_temp_name("_match_res")
      if arity > 1:
        vars_list = [f"{base_var}_{i + 1}" for i in range(arity)]
        target_var = ", ".join(vars_list)
        self.newline()
        self.emit(f"local {target_var}")
      else:
        target_var = base_var
        self.newline()
        self.emit(f"local {target_var} = nil")

    subj_var = self._next_temp_name("_subj")
    self.newline()
    self.emit(f"local {subj_var} = ")
    self.visit(node.subject)
    self._drain_pending_null_vars("nil")

    from sapphire.code_gen.base_transpiler import optional_depth
    from sapphire.code_gen.lua_expr_emitter import _unwrap_ref_opt_type
    from sapphire.semantics.types import ArrayType

    raw_subj_t = self.get_inferred_type(node.subject)
    subj_t = _unwrap_ref_opt_type(raw_subj_t)
    subj_is_nested_opt = optional_depth(raw_subj_t) >= 2
    match_res_t = self.get_inferred_type(node)

    done_flag: str | None = None
    if target_var and any(
      self._arm_needs_done_flag(c.body) for c in node.cases
    ):
      done_flag = self._next_temp_name("_match_done")
      self.newline()
      self.emit(f"local {done_flag} = false")

    prev_target = self._current_match_target
    prev_match_node = self._current_match_node
    prev_done = self._current_match_done_flag
    prev_loop_depth = self._match_loop_depth
    self._current_match_target = target_var
    self._current_match_node = node
    self._current_match_done_flag = done_flag
    self._match_loop_depth = 0

    try:
      for idx, case in enumerate(node.cases):
        has_ellipsis = any(
          isinstance(p, EllipsisPatternNode) for p in case.patterns
        )
        self.newline()
        if has_ellipsis:
          if idx == 0:
            self.emit("if true then")
          elif idx == len(node.cases) - 1:
            self.emit("else")
          else:
            self.emit("elseif true then")
        else:
          kw = "if" if idx == 0 else "elseif"
          self.emit(f"{kw} ")
          for p_idx, pat in enumerate(case.patterns):
            if p_idx > 0:
              self.emit(" or ")
            if isinstance(pat, EllipsisPatternNode):
              self.emit("true")
            else:
              raw_pat_t = self.get_inferred_type(pat)
              pat_t = _unwrap_ref_opt_type(raw_pat_t)
              is_nested_opt_cmp = (
                subj_is_nested_opt or optional_depth(raw_pat_t) >= 2
              )
              if (
                is_nested_opt_cmp
                or isinstance(subj_t, _LUA_MATCH_EQ_TYPES)
                or isinstance(pat_t, _LUA_MATCH_EQ_TYPES)
              ):
                eq_fn = (
                  "_SP_RT._sapphire_array_eq"
                  if not is_nested_opt_cmp
                  and isinstance(subj_t, ArrayType)
                  and isinstance(pat_t, ArrayType)
                  else "_SP_RT._sapphire_eq"
                )
                p_wraps = self._nested_opt_wraps(pat, raw_subj_t)
                self.emit(f"{eq_fn}({subj_var}, ")
                if p_wraps > 0:
                  self.emit("_SP_RT._some(" * p_wraps)
                self._emit_match_pattern_lua(pat, raw_subj_t)
                if p_wraps > 0:
                  self.emit(")" * p_wraps)
                self.emit(")")
              else:
                self.emit(f"{subj_var} == ")
                self._emit_match_pattern_lua(pat, raw_subj_t)
          self.emit(" then")

        self.indent()
        self._branch_depth += 1
        try:
          if isinstance(case.body, BlockNode):
            self.visit(case.body)
          else:
            self._lift_match_expressions(case.body)
            self.newline()
            if target_var:
              self.emit(f"{target_var} = ")
              self._emit_nested_opt_wrapped_lua(
                case.body, match_res_t, copy_fixed_array=True
              )
            else:
              self.visit(case.body)  # pragma: no cover
          self._drain_pending_null_vars("nil")
        finally:
          self._branch_depth -= 1
        self.dedent()

      self.newline()
      self.emit("end")
    finally:
      self._current_match_target = prev_target
      self._current_match_node = prev_match_node
      self._current_match_done_flag = prev_done
      self._match_loop_depth = prev_loop_depth

    return target_var or ""

  def visit_YieldNode(self, node: YieldNode) -> None:
    from sapphire.semantics.types import CoroutineType, MultiReturnType

    exprs = node.expressions
    self._lift_match_expressions(exprs)
    target = self._current_match_target
    done_flag = self._current_match_done_flag
    self.newline()
    if target:
      match_node = self._current_match_node
      match_t = (
        self.get_inferred_type(match_node) if match_node is not None else None
      )
      if isinstance(match_t, MultiReturnType):
        yield_types: list[Any] = list(match_t.types)
      elif match_t is not None:
        yield_types = [match_t]
      else:
        yield_types = []
      self.emit(f"{target} = ")
      if not exprs:
        self.emit("nil")
      else:
        for idx, expr in enumerate(exprs):
          if idx > 0:
            self.emit(", ")
          y_t = yield_types[idx] if idx < len(yield_types) else None
          self._emit_nested_opt_wrapped_lua(expr, y_t, copy_fixed_array=True)
      if done_flag:
        self.newline()
        self.emit(f"{done_flag} = true")
        if self._match_loop_depth > 0:
          self._emit_loop_destructors()
          self.newline()
          if self._loop_stack and self._loop_stack[-1]:
            self.emit("_break_outer = true")
            self.newline()
          self.emit("break")
    else:
      coro_yield_t: Any = None
      if self._current_return_types:
        ret_t = self._current_return_types[0]
        resolved_ret = (
          self.get_inferred_type(ret_t) if isinstance(ret_t, ASTNode) else ret_t
        )
        if isinstance(resolved_ret, CoroutineType):
          coro_yield_t = resolved_ret.yield_type
      if not exprs:
        self.emit("_SP_RT._co_yield()")
      elif len(exprs) == 1:
        self.emit("_SP_RT._co_yield(")
        self._emit_nested_opt_wrapped_lua(
          exprs[0], coro_yield_t, copy_fixed_array=True
        )
        self.emit(")")
      else:
        self.emit("_SP_RT._co_yield(")
        for idx, expr in enumerate(exprs):
          if idx > 0:
            self.emit(", ")
          self.visit(expr)
        self.emit(")")

  def visit_MatchExprNode(self, node: MatchExprNode) -> None:
    if id(node) not in self._lifted_matches:
      self._lifted_matches[id(node)] = self._emit_match_statement(node)
    self.emit(self._lifted_matches[id(node)])

  def _emit_match_pattern_lua(self, pat: ASTNode, subj_t: Any) -> None:
    """Emits a match pattern, resolving unqualified enum shorthands."""
    from sapphire.common.string_escapes import (
      decode_sapphire_string,
      encode_lua_string,
    )
    from sapphire.semantics.types import EnumType, OptionalType

    if isinstance(pat, IdentifierNode):
      enum_t = subj_t.base_type if isinstance(subj_t, OptionalType) else subj_t
      if isinstance(enum_t, EnumType) and pat.name in enum_t.variants:
        val = enum_t.variants[pat.name]
        if isinstance(val, str):
          self.emit(encode_lua_string(decode_sapphire_string(val)))
        else:
          self.emit(str(val))
        return
    self.visit(pat)

  def visit_EllipsisPatternNode(self, node: EllipsisPatternNode) -> None:
    pass

  def _eval_cond_with_move_drain(self, cond: Any) -> str:
    """Evaluates *cond* into a Lua expression, draining any moved-var destroys
    queued during condition evaluation right after the header (PYG-5).
    """
    cond_code = self.capture_expr(cond) if cond is not None else ""
    if (
      self._pending_destroy_moved_vars
      or self._pending_null_vars
      or self._pending_unconditional_null_vars
    ):
      cond_tmp = self._next_temp_name("_cond")
      self.newline()
      self.emit(f"local {cond_tmp} = {cond_code}")
      self._drain_pending_null_vars("nil")
      return cond_tmp
    return cond_code

  def _emit_simple_if(self, node: IfNode) -> None:
    """Emits a standard `if cond then ... else ... end` statement."""
    if node.condition:
      self._lift_match_expressions(node.condition)
    cond_code = self._eval_cond_with_move_drain(node.condition)
    self.newline()
    self.emit(f"if {cond_code} then")
    self.indent()
    self._visit_in_branch(node.then_block)
    self.dedent()
    if node.else_block:
      self.newline()
      self.emit("else")
      self.indent()
      self._visit_in_branch(node.else_block)
      self.dedent()
    self.newline()
    self.emit("end")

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

    if node.condition and (cond_has_liftable or is_owned_destructible):
      self._emit_multi_binding_if(node, [binding])
      return

    self.newline()
    if binding.is_unwrap:
      val_var = self._next_temp_name(f"_val_{self._mangle_name(let_name)}")
      wb_entry = self._emit_binding_rhs_and_writeback(binding, val_var)
      self._drain_pending_null_vars("nil")
      self.newline()

      from sapphire.code_gen.base_transpiler import optional_depth

      unbox = (
        ".v"
        if optional_depth(self.get_inferred_type(binding.expr)) >= 2
        else ""
      )
      # Map unwrapped identifier(s) to the temporary during condition eval.
      old_map = self._identifier_map.copy()
      if len(let_names) == 1:
        self._identifier_map[let_name] = f"{val_var}{unbox}"
      else:
        for idx, name in enumerate(let_names):
          self._identifier_map[name] = f"{val_var}[{idx + 1}]"

      self.emit(f"if {val_var} ~= nil")
      if node.condition:
        self.emit(" and ")
        self.visit(node.condition)
      self.emit(" then")
      self._identifier_map = old_map

      self.indent()
      self.newline()
      mangled_names: list[str] = []
      renamed_map: dict[str, str | None] = {}
      if len(let_names) > 1:
        for idx, name in enumerate(let_names):
          m_n, was_renamed = self._plan_local_name(name)
          renamed_map[name] = m_n if was_renamed else None
          mangled_names.append(m_n)
          self.emit(f"local {m_n} = {val_var}[{idx + 1}]")
          if idx < len(let_names) - 1:
            self.newline()
      else:
        m_n, was_renamed = self._plan_local_name(let_name)
        renamed_map[let_name] = m_n if was_renamed else None
        mangled_names.append(m_n)
        self.emit(f"local {m_n} = {val_var}{unbox}")

      extra_destructibles: list[str] = []
      if is_owned_destructible and st_name is not None:
        for m_n in mangled_names:
          self.variable_types[m_n] = st_name
          extra_destructibles.append(m_n)

      prev_wb = self._unwrap_writebacks.copy()
      prev_id_map = self._identifier_map.copy()
      for name, r_name in renamed_map.items():
        if r_name is not None:
          self._identifier_map[name] = r_name
        else:
          self._identifier_map.pop(name, None)
      if wb_entry and len(mangled_names) == 1:
        self._unwrap_writebacks[mangled_names[0]] = wb_entry
      self._branch_depth += 1
      try:
        self._visit_block(
          node.then_block, extra_destructibles=extra_destructibles
        )
      finally:
        self._branch_depth -= 1
        self._unwrap_writebacks = prev_wb
        self._identifier_map = prev_id_map
      self.dedent()
    else:
      m_n, was_renamed = self._plan_local_name(let_name)
      self.emit(f"local {m_n} = ")
      self._emit_value_expr(binding.expr)
      self._drain_pending_null_vars("nil")
      extra_destructibles = []
      if st_name:
        self.variable_types[m_n] = st_name
        extra_destructibles.append(m_n)
      prev_id_map = self._identifier_map.copy()
      if was_renamed:
        self._identifier_map[let_name] = m_n
      else:
        self._identifier_map.pop(let_name, None)
      try:
        cond_code = self._eval_cond_with_move_drain(node.condition)
        self.newline()
        self.emit(f"if {cond_code} then")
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
        self._identifier_map = prev_id_map

    if node.else_block:
      self.newline()
      self.emit("else")
      self.indent()
      self._visit_in_branch(node.else_block)
      self.dedent()

    self.newline()
    self.emit("end")

  def _emit_multi_binding_if(self, node: IfNode, bindings: list[Any]) -> None:
    """Emits multi-binding `if` with sequential short-circuiting and LIFO
    cleanup.
    """
    cond_flag = self._next_temp_name("_if_ok")

    self.newline()
    self.emit(f"local {cond_flag} = false")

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
          self._drain_pending_null_vars("nil")
          self.newline()
          self.emit(f"if {val_var} ~= nil then")
          self.indent()
          self.newline()
          mangled_names: list[str] = []
          renamed_map: dict[str, str | None] = {}
          if len(let_names) > 1:
            for n_idx, name in enumerate(let_names):
              m_n, was_renamed = self._plan_local_name(name)
              renamed_map[name] = m_n if was_renamed else None
              mangled_names.append(m_n)
              self.emit(f"local {m_n} = {val_var}[{n_idx + 1}]")
              if n_idx < len(let_names) - 1:
                self.newline()
          else:
            from sapphire.code_gen.base_transpiler import optional_depth

            unbox = (
              ".v"
              if optional_depth(self.get_inferred_type(b.expr)) >= 2
              else ""
            )
            m_n, was_renamed = self._plan_local_name(let_name)
            renamed_map[let_name] = m_n if was_renamed else None
            mangled_names.append(m_n)
            self.emit(f"local {m_n} = {val_var}{unbox}")

          current_destructibles = list(prior_destructibles)
          if is_owned and st_name is not None:
            for m_n in mangled_names:
              self.variable_types[m_n] = st_name
              current_destructibles.append(m_n)

          next_wbs = dict(wb_entries)
          if wb_entry and len(mangled_names) == 1:
            next_wbs[mangled_names[0]] = wb_entry

          prev_id_map = self._identifier_map.copy()
          for name, r_name in renamed_map.items():
            if r_name is not None:
              self._identifier_map[name] = r_name
            else:
              self._identifier_map.pop(name, None)
          try:
            emit_binding_level(idx + 1, current_destructibles, next_wbs)
          finally:
            self._identifier_map = prev_id_map
          self.dedent()
          if prior_destructibles:
            self.newline()
            self.emit("else")
            self.indent()
            for d_var in reversed(prior_destructibles):
              self.newline()
              self._emit_destructor_call(d_var)
            self.dedent()
          self.newline()
          self.emit("end")
        else:
          self.newline()
          m_n, was_renamed = self._plan_local_name(let_name)
          self.emit(f"local {m_n} = ")
          self._emit_value_expr(b.expr)
          self._drain_pending_null_vars("nil")
          current_destructibles = list(prior_destructibles)
          if is_owned and st_name is not None:
            self.variable_types[m_n] = st_name
            current_destructibles.append(m_n)
          prev_id_map = self._identifier_map.copy()
          if was_renamed:
            self._identifier_map[let_name] = m_n
          else:
            self._identifier_map.pop(let_name, None)
          try:
            emit_binding_level(idx + 1, current_destructibles, wb_entries)
          finally:
            self._identifier_map = prev_id_map
      else:
        prev_wb = self._unwrap_writebacks.copy()
        self._unwrap_writebacks = dict(prev_wb)
        self._unwrap_writebacks.update(wb_entries)
        try:
          if node.condition:
            self._lift_match_expressions(node.condition)
            cond_code = self._eval_cond_with_move_drain(node.condition)
            self.newline()
            self.emit(f"if {cond_code} then")
            self.indent()
            self.newline()
            self.emit(f"{cond_flag} = true")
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
              self.emit("else")
              self.indent()
              for d_var in reversed(prior_destructibles):
                self.newline()
                self._emit_destructor_call(d_var)
              self.dedent()
            self.newline()
            self.emit("end")
          else:
            self.newline()
            self.emit(f"{cond_flag} = true")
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

    if node.else_block:
      self.newline()
      self.emit(f"if not {cond_flag} then")
      self.indent()
      self._visit_in_branch(node.else_block)
      self.dedent()
      self.newline()
      self.emit("end")

  def visit_IfNode(self, node: IfNode) -> None:
    bindings = node.bindings
    if not bindings:
      self._emit_simple_if(node)
    elif len(bindings) == 1:
      self._emit_single_binding_if(node, bindings[0])
    else:
      self._emit_multi_binding_if(node, bindings)

  def _visit_loop_body(self, block: BlockNode, has_continue: bool) -> None:
    done_flag = self._current_match_done_flag
    if has_continue:
      self.newline()
      self.emit("local _break_outer = false")
      self.newline()
      self.emit("repeat")
      self.indent()
      self.visit(block)
      self.dedent()
      self.newline()
      self.emit("until true")
      self.newline()
      self.emit("if _break_outer then break end")
    else:
      self.visit(block)
    if done_flag and self._stmt_contains_match_yield(block):
      self.newline()
      self.emit(f"if {done_flag} then break end")

  def visit_WhileNode(self, node: WhileNode) -> None:
    has_continue = _has_continue_node(node.block)
    self._loop_stack.append(has_continue)
    self.loop_destructor_depth.append(len(self.destructor_stack))
    self._match_loop_depth = self._match_loop_depth + 1
    try:
      cond_liftable = bool(
        node.condition
        and self._contains_liftable_expr(node.condition, include_moves=True)
      )
      if cond_liftable:
        self.newline()
        self.emit("while true do")
        self.indent()
        self._lift_match_expressions(node.condition)
        cond_code = self._eval_cond_with_move_drain(node.condition)
        self.newline()
        self.emit(f"if not ({cond_code}) then break end")
        self._visit_loop_body(node.block, has_continue)
        self.dedent()
        self.newline()
        self.emit("end")
      else:
        self.newline()
        self.emit("while ")
        self.visit(node.condition)
        self.emit(" do")
        self.indent()
        self._visit_loop_body(node.block, has_continue)
        self.dedent()
        self.newline()
        self.emit("end")
    finally:
      self._match_loop_depth -= 1
      self.loop_destructor_depth.pop()
      self._loop_stack.pop()

  def visit_ForNode(self, node: ForNode) -> None:  # noqa: C901
    has_continue = _has_continue_node(node.block)
    self._loop_stack.append(has_continue)
    self.loop_destructor_depth.append(len(self.destructor_stack))
    self._match_loop_depth = self._match_loop_depth + 1
    prev_wb = self._unwrap_writebacks.copy()
    prev_plain = self._plain_local_containers.copy()
    try:
      from sapphire.semantics.types import MapType, OptionalType

      self._lift_match_expressions(node.iterable)
      raw_val_var = node.val_var or node.loop_var
      val_var, val_renamed = self._plan_local_name(raw_val_var)
      if node.key_var is not None:
        key_var, key_renamed = self._plan_local_name(node.key_var)
      else:
        key_var, key_renamed = None, False
      self._plain_local_containers.discard(raw_val_var)
      if node.key_var is not None:
        self._plain_local_containers.discard(node.key_var)
      is_mut = node.is_mutable
      is_non_opt_arr = self._is_non_opt_array_expr(node.iterable)

      close_guard_if = False
      array_elem_binding: str | None = None
      is_direct_range = (
        isinstance(node.iterable, CallNode)
        and isinstance(node.iterable.callee, IdentifierNode)
        and node.iterable.callee.name == "range"
        and not (
          (c_res := self.get_call_resolution(node.iterable)) is not None
          and c_res.requires_eval_order_temps
        )
      )

      if node.key_var is not None:
        from sapphire.semantics.types import RefType, SharedRefType, WeakRefType

        iter_t = self.get_inferred_type(node.iterable)
        while isinstance(
          iter_t, (OptionalType, RefType, SharedRefType, WeakRefType)
        ):
          iter_t = (
            iter_t.base_type
            if isinstance(iter_t, OptionalType)
            else iter_t.inner_type
          )
        is_non_opt_map = isinstance(iter_t, MapType) and not isinstance(
          iter_t.value_type, OptionalType
        )
        if is_non_opt_map:
          map_tmp = self._next_temp_name("_for_map")
          unwrap_fn = (
            "_SP_RT._unwrap_write" if is_mut else "_SP_RT._unwrap_read"
          )
          self.newline()
          self.emit(f"local {map_tmp} = {unwrap_fn}(")
          self.visit(node.iterable)
          self.emit(")")
          self._drain_pending_null_vars("nil")
          self.newline()
          self.emit(f'if _SP_RT._type({map_tmp}) == "table" then')
          self.indent()
          self.newline()
          self.emit(f"for {key_var}, {val_var} in _SP_RT._pairs({map_tmp}) do")
          if is_mut:
            self._unwrap_writebacks[val_var] = (
              "direct_map_index",
              map_tmp,
              key_var,
              False,
            )
          close_guard_if = True
        elif is_mut:
          iter_tmp = self._next_temp_name("_for_iter")
          self.newline()
          self.emit(f"local {iter_tmp} = _SP_RT._unwrap_write(")
          self.visit(node.iterable)
          self.emit(")")
          self._drain_pending_null_vars("nil")
          self.newline()
          self.emit(
            f"for {key_var}, {val_var} in "
            f"_SP_RT._sapphire_iter_map({iter_tmp}) do"
          )
          self._unwrap_writebacks[val_var] = ("map_index", iter_tmp, key_var)
        else:
          self.newline()
          self.emit(f"for {key_var}, {val_var} in _SP_RT._sapphire_iter_map(")
          self.visit(node.iterable)
          self.emit(") do")
      elif is_direct_range and isinstance(node.iterable, CallNode):
        range_args = _resolve_range_args(node.iterable)
        if len(range_args) == 1:
          self.newline()
          self.emit(f"for {val_var} = 0, (")
          self.visit(range_args[0])
          self.emit(") - 1 do")
        elif len(range_args) == 2:
          self.newline()
          self.emit(f"for {val_var} = (")
          self.visit(range_args[0])
          self.emit("), (")
          self.visit(range_args[1])
          self.emit(") - 1 do")
        else:
          const_step = _extract_const_int(range_args[2])
          if const_step is not None and const_step > 0:
            self.newline()
            self.emit(f"for {val_var} = (")
            self.visit(range_args[0])
            self.emit("), (")
            self.visit(range_args[1])
            self.emit(f") - 1, {const_step} do")
          elif const_step is not None and const_step < 0:
            self.newline()
            self.emit(f"for {val_var} = (")
            self.visit(range_args[0])
            self.emit("), (")
            self.visit(range_args[1])
            self.emit(f") + 1, {const_step} do")
          else:
            start_tmp = self._next_temp_name("_r_start")
            stop_raw_tmp = self._next_temp_name("_r_stop_raw")
            step_tmp = self._next_temp_name("_r_step")
            stop_tmp = self._next_temp_name("_r_stop")
            self.newline()
            self.emit(f"local {start_tmp} = ")
            self.visit(range_args[0])
            self.newline()
            self.emit(f"local {stop_raw_tmp} = ")
            self.visit(range_args[1])
            self.newline()
            self.emit(f"local {step_tmp} = ")
            self.visit(range_args[2])
            self.newline()
            self.emit(
              f'if {step_tmp} == 0 then '
              f'_SP_RT._error("range() step argument must not be zero") end'
            )
            self.newline()
            self.emit(
              f"local {stop_tmp} = ({step_tmp} > 0) and "
              f"({stop_raw_tmp} - 1) or ({stop_raw_tmp} + 1)"
            )
            self.newline()
            self.emit(f"for {val_var} = {start_tmp}, {stop_tmp}, {step_tmp} do")
      elif isinstance(self.get_inferred_type(node.iterable), RangeType) or (
        isinstance(node.iterable, CallNode)
        and isinstance(node.iterable.callee, IdentifierNode)
        and node.iterable.callee.name == "range"
      ):
        self.newline()
        self.emit(f"for {val_var} in ")
        self.visit(node.iterable)
        self.emit(" do")
      elif is_mut:
        arr_tmp = self._next_temp_name("_for_arr")
        idx_tmp = self._next_temp_name("_for_idx")
        self.newline()
        self.emit(f"local {arr_tmp} = _SP_RT._unwrap_write(")
        self.visit(node.iterable)
        self.emit(")")
        self._drain_pending_null_vars("nil")
        self.newline()
        self.emit(f'if _SP_RT._type({arr_tmp}) == "table" then')
        self.indent()
        self.newline()
        self.emit(f"for {idx_tmp} = 1, #{arr_tmp} do")
        self._unwrap_writebacks[val_var] = (
          "direct_arr_index",
          arr_tmp,
          idx_tmp,
          not is_non_opt_arr,
        )
        close_guard_if = True
        if is_non_opt_arr:
          array_elem_binding = f"local {val_var} = {arr_tmp}[{idx_tmp}]"
        else:
          array_elem_binding = (
            f"local {val_var} = _SP_RT._unwrap_opt({arr_tmp}[{idx_tmp}])"
          )
      else:
        arr_tmp = self._next_temp_name("_for_arr")
        idx_tmp = self._next_temp_name("_for_idx")
        self.newline()
        self.emit(f"local {arr_tmp} = _SP_RT._unwrap_read(")
        self.visit(node.iterable)
        self.emit(")")
        self._drain_pending_null_vars("nil")
        self.newline()
        self.emit(f'if _SP_RT._type({arr_tmp}) == "table" then')
        self.indent()
        self.newline()
        self.emit(f"for {idx_tmp} = 1, #{arr_tmp} do")
        close_guard_if = True
        if is_non_opt_arr:
          array_elem_binding = f"local {val_var} = {arr_tmp}[{idx_tmp}]"
        else:
          array_elem_binding = (
            f"local {val_var} = _SP_RT._unwrap_opt({arr_tmp}[{idx_tmp}])"
          )
      self.indent()
      if array_elem_binding:
        self.newline()
        self.emit(array_elem_binding)
      prev_id_map = self._identifier_map.copy()
      if val_renamed:
        self._identifier_map[raw_val_var] = val_var
      else:
        self._identifier_map.pop(raw_val_var, None)
      if node.key_var is not None:
        if key_renamed and key_var is not None:
          self._identifier_map[node.key_var] = key_var
        else:
          self._identifier_map.pop(node.key_var, None)
      try:
        self._visit_loop_body(node.block, has_continue)
      finally:
        self._identifier_map = prev_id_map
      self.dedent()
      self.newline()
      self.emit("end")
      if close_guard_if:
        self.dedent()
        self.newline()
        self.emit("end")
    finally:
      self._unwrap_writebacks = prev_wb
      self._plain_local_containers = prev_plain
      self._match_loop_depth -= 1
      self.loop_destructor_depth.pop()
      self._loop_stack.pop()

  def visit_BreakNode(self, node: BreakNode) -> None:
    self._emit_loop_destructors()
    self.newline()
    if self._loop_stack and self._loop_stack[-1]:
      self.emit("_break_outer = true")
      self.newline()
    self.emit("break")

  def visit_ContinueNode(self, node: ContinueNode) -> None:
    self._emit_loop_destructors()
    self.newline()
    self.emit("break")

  # ==========================================
  # Guard Statements Visitor
  # ==========================================

  def _emit_guard_else_block(self, else_block: BlockNode | None) -> None:
    """Emits a guard `else` block with isolated expression-lift caches so
    multi-clause guards declare fresh `local` temps in every branch.
    """
    if else_block is None:
      return
    with self.scoped_branch_state():
      self._visit_in_branch(else_block)

  def visit_GuardStmtNode(self, node: GuardStmtNode) -> None:
    # Snapshot outer identifier mappings so every clause's `else` block sees
    # pre-guard outer bindings rather than newly introduced guard variables.
    # For multi-clause guards, Lua's lexical `local x` would shadow an outer
    # `x` inside later clauses' `else` blocks, so we bind each guard local
    # under a fresh non-shadowing name and map it in `_identifier_map`.
    pre_guard_id_map = dict(self._identifier_map)
    multi_clause = len(node.clauses) > 1

    def _emit_else_with_pre_guard_scope() -> None:
      saved_id_map = self._identifier_map
      self._identifier_map = dict(pre_guard_id_map)
      try:
        self._emit_guard_else_block(node.else_block)
      finally:
        self._identifier_map = saved_id_map

    for clause in node.clauses:
      if clause.binding:
        binding = clause.binding
        self._lift_match_expressions(binding.expr)
        let_names = binding.let_names or [binding.let_name]
        tmp_var = self._next_temp_name("_guard_val")

        self.newline()
        wb_entry = self._emit_binding_rhs_and_writeback(binding, tmp_var)
        self._drain_pending_null_vars("nil")
        self.newline()

        if binding.is_unwrap:
          self.emit(f"if {tmp_var} == nil then")
          self.indent()
          _emit_else_with_pre_guard_scope()
          self.dedent()
          self.newline()
          self.emit("end")
          self.newline()

        mangled_names: list[str] = []
        if len(let_names) > 1:
          for idx, name in enumerate(let_names):
            if multi_clause:
              m_n = self._next_temp_name(f"_g_{self._mangle_name(name)}")
              self._identifier_map[name] = m_n
            else:
              m_n, was_renamed = self._plan_local_name(name)
              if was_renamed:
                self._identifier_map[name] = m_n
              else:
                self._identifier_map.pop(name, None)
            mangled_names.append(m_n)
            self.emit(f"local {m_n} = {tmp_var}[{idx + 1}]")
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
          if multi_clause:
            m_n = self._next_temp_name(
              f"_g_{self._mangle_name(binding.let_name)}"
            )
            self._identifier_map[binding.let_name] = m_n
          else:
            m_n, was_renamed = self._plan_local_name(binding.let_name)
            if was_renamed:
              self._identifier_map[binding.let_name] = m_n
            else:
              self._identifier_map.pop(binding.let_name, None)
          mangled_names.append(m_n)
          self.emit(f"local {m_n} = {tmp_var}{unbox}")

        st_name = self._expr_destructible_struct(binding.expr)
        if st_name and (
          not binding.is_unwrap or self._is_owned_unwrap_expr(binding.expr)
        ):
          for m_n in mangled_names:
            self.variable_types[m_n] = st_name
            if self.destructor_stack:
              self.destructor_stack[-1].append(m_n)
              self._var_branch_depth[m_n] = self._branch_depth

        if wb_entry and len(mangled_names) == 1:
          self._unwrap_writebacks[mangled_names[0]] = wb_entry
      elif clause.condition:
        self._lift_match_expressions(clause.condition)
        cond_code = self._eval_cond_with_move_drain(clause.condition)
        self.newline()
        self.emit(f"if not ({cond_code}) then")
        self.indent()
        _emit_else_with_pre_guard_scope()
        self.dedent()
        self.newline()
        self.emit("end")

  def visit_GuardClauseNode(self, node: GuardClauseNode) -> None:
    if node.binding:
      self.visit(node.binding.expr)
    elif node.condition:
      self.visit(node.condition)
