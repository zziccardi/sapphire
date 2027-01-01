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
  ForNode,
  FuncDeclNode,
  GuardClauseNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  LambdaNode,
  LiteralNode,
  UnaryOpNode,
  WhileNode,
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
  """Control-flow (if, while, for, guard) mixin for Lua."""

  def _eval_cond_with_move_drain(self, cond: Any) -> str:
    """Evaluates *cond* into a Lua expression, draining any moved-var destroys
    queued during condition evaluation right after the header.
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
      if len(let_names) > 1:
        for idx, name in enumerate(let_names):
          m_n = self._local_name(name)
          mangled_names.append(m_n)
          self.emit(f"local {m_n} = {val_var}[{idx + 1}]")
          if idx < len(let_names) - 1:
            self.newline()
      else:
        m_n = self._local_name(let_name)
        mangled_names.append(m_n)
        self.emit(f"local {m_n} = {val_var}{unbox}")

      extra_destructibles: list[str] = []
      if is_owned_destructible and st_name is not None:
        for m_n in mangled_names:
          self.variable_types[m_n] = st_name
          extra_destructibles.append(m_n)

      prev_wb = self._unwrap_writebacks.copy()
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
      self.dedent()
    else:
      m_n = self._local_name(let_name)
      self.emit(f"local {m_n} = ")
      self._emit_value_expr(binding.expr)
      self._drain_pending_null_vars("nil")
      extra_destructibles = []
      if st_name:
        self.variable_types[m_n] = st_name
        extra_destructibles.append(m_n)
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
          if len(let_names) > 1:
            for n_idx, name in enumerate(let_names):
              m_n = self._local_name(name)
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
            m_n = self._local_name(let_name)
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

          emit_binding_level(idx + 1, current_destructibles, next_wbs)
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
          m_n = self._local_name(let_name)
          self.emit(f"local {m_n} = ")
          self._emit_value_expr(b.expr)
          self._drain_pending_null_vars("nil")
          current_destructibles = list(prior_destructibles)
          if is_owned and st_name is not None:
            self.variable_types[m_n] = st_name
            current_destructibles.append(m_n)
          emit_binding_level(idx + 1, current_destructibles, wb_entries)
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

  def _emit_for_container_local(
    self, tmp_var: str, iterable: Any, *, is_mut: bool, skip_unwrap: bool
  ) -> bool:
    """Emits the pre-loop container local and optional table guard.

    Returns True if an outer `if _SP_RT._type(tmp) == "table" then` block was
    opened and must be closed after the loop.
    """
    self.newline()
    if skip_unwrap:
      self.emit(f"local {tmp_var} = ")
      self.visit(iterable)
    else:
      unwrap_fn = "_SP_RT._unwrap_write" if is_mut else "_SP_RT._unwrap_read"
      self.emit(f"local {tmp_var} = {unwrap_fn}(")
      self.visit(iterable)
      self.emit(")")
    self._drain_pending_null_vars("nil")
    if skip_unwrap:
      return False
    self.newline()
    self.emit(f'if _SP_RT._type({tmp_var}) == "table" then')
    self.indent()
    return True

  def visit_ForNode(self, node: ForNode) -> None:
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
      val_var = self._local_name(raw_val_var)
      key_var = (
        self._local_name(node.key_var) if node.key_var is not None else None
      )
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
        from sapphire.code_gen.lua_lowering_helpers import expr_may_be_proxied
        from sapphire.semantics.types import RefType, SharedRefType, WeakRefType

        raw_iter_t = self.get_inferred_type(node.iterable)
        iter_t = raw_iter_t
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
          skip_unwrap = isinstance(
            raw_iter_t, MapType
          ) and not expr_may_be_proxied(self, node.iterable)
          close_guard_if = self._emit_for_container_local(
            map_tmp, node.iterable, is_mut=is_mut, skip_unwrap=skip_unwrap
          )
          self.newline()
          self.emit(f"for {key_var}, {val_var} in _SP_RT._pairs({map_tmp}) do")
          if is_mut:
            self._unwrap_writebacks[val_var] = (
              "direct_map_index",
              map_tmp,
              key_var,
              False,
            )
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
      else:
        from sapphire.code_gen.lua_lowering_helpers import expr_may_be_proxied

        arr_tmp = self._next_temp_name("_for_arr")
        idx_tmp = self._next_temp_name("_for_idx")
        raw_arr_t = self.get_inferred_type(node.iterable)
        skip_unwrap = isinstance(
          raw_arr_t, ArrayType
        ) and not expr_may_be_proxied(self, node.iterable)
        close_guard_if = self._emit_for_container_local(
          arr_tmp, node.iterable, is_mut=is_mut, skip_unwrap=skip_unwrap
        )
        self.newline()
        self.emit(f"for {idx_tmp} = 1, #{arr_tmp} do")
        if is_mut:
          self._unwrap_writebacks[val_var] = (
            "direct_arr_index",
            arr_tmp,
            idx_tmp,
            not is_non_opt_arr,
          )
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
      self._visit_loop_body(node.block, has_continue)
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
    # Inner and same-scope shadowing are forbidden, so guard bindings can never
    # shadow outer identifiers referenced in `else`; emit direct locals (with
    # `_local_name` isolating repeated RAII `_` discards).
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
          self._emit_guard_else_block(node.else_block)
          self.dedent()
          self.newline()
          self.emit("end")
          self.newline()

        mangled_names: list[str] = []
        if len(let_names) > 1:
          for idx, name in enumerate(let_names):
            m_n = self._local_name(name)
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
          m_n = self._local_name(binding.let_name)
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
        self._emit_guard_else_block(node.else_block)
        self.dedent()
        self.newline()
        self.emit("end")

  def visit_GuardClauseNode(self, node: GuardClauseNode) -> None:
    if node.binding:
      self.visit(node.binding.expr)
    elif node.condition:
      self.visit(node.condition)
