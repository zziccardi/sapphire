"""Statement and control-flow code generation mixin for PythonTranspiler."""

from typing import Any

from sapphire.code_gen.base_transpiler import (
  extract_type_name,
  get_default_value_for_type_node,
)
from sapphire.code_gen.python_control_flow_emitter import (
  PythonControlFlowMixin,
)
from sapphire.code_gen.python_stmt_lifting import PythonStmtLiftingMixin
from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  ExprStmtNode,
  IdentifierNode,
  IndexExprNode,
  LiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  VarDeclNode,
)


class PythonStmtMixin(PythonStmtLiftingMixin, PythonControlFlowMixin):
  """Statement and control-flow code generation mixin for PythonTranspiler."""

  def _emit_value_expr(self, expr: Any) -> None:
    """Emits *expr*, choosing the fastest type-directed value copy."""
    from sapphire.semantics.types import (
      ArrayType,
      MapType,
      OptionalType,
      StructType,
    )

    kind, unwrapped_t = self._classify_value_copy(expr)
    if (
      kind == "NONE"
      and isinstance(expr, BinaryOpNode)
      and expr.op == "??"
      and not self.is_implicit_move(expr)
    ):
      # Match Lua's value-isolation invariant for `??`: when the LHS is a
      # borrowed container/struct view (e.g. `grid.get(1) ?? {}`), copy the
      # coalesced result so mutating the bound variable cannot silently alias
      # the source container in Python while Lua deep-copies it.
      inferred = self.get_inferred_type(expr)
      if inferred is not None:
        is_opt = isinstance(inferred, OptionalType)
        t = inferred
        while isinstance(t, OptionalType):
          t = t.base_type
        if isinstance(t, ArrayType) and not self._type_needs_destructor(t):
          kind = (
            "DEEP"
            if is_opt
            or t.is_fixed_size
            or not self._is_immutable_value_type(t.element_type)
            else "SHALLOW_ARRAY"
          )
          unwrapped_t = t
        elif isinstance(t, MapType) and not self._type_needs_destructor(t):
          kind = (
            "DEEP"
            if is_opt or not self._is_immutable_value_type(t.value_type)
            else "SHALLOW_MAP"
          )
          unwrapped_t = t
        elif (
          isinstance(t, StructType)
          and not t.is_prototype
          and not self._type_needs_destructor(t)
        ):
          kind = (
            "FLAT_STRUCT"
            if not is_opt and t.name in self._flat_value_structs
            else "DEEP"
          )
          unwrapped_t = t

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
    elif (
      isinstance(unwrapped_t, StructType)
      and unwrapped_t.name in self._copyable_structs
      and self._is_local_struct_type(unwrapped_t)
    ):
      cls_name = self._mangle_dotted(unwrapped_t.name)
      self.emit(f"{cls_name}._sp_copy(")
      self.visit(expr)
      self.emit(", False)")
    else:
      self.emit("_sapphire_copy(")
      self.visit(expr)
      self.emit(")")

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
    prev_var_boxes = self._var_param_boxes.copy()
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
      opened_guard = False
      if not node.statements:
        self.newline()
        self.emit("pass")
      else:
        opened_guard = self._visit_statements(node.statements)
      current_destructors = self.destructor_stack.pop()
      has_returned = bool(
        not opened_guard
        and node.statements
        and isinstance(node.statements[-1], ReturnNode)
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
      self._var_param_boxes = prev_var_boxes
      self._unwrap_writebacks = prev_wb
      self._plain_local_containers = prev_plain

  def visit_BlockNode(self, node: BlockNode) -> None:
    self._visit_block(node)

  def _emit_extern_var_decl(self, node: VarDeclNode, extern_ann: Any) -> None:
    """Emits `@extern` ambient host symbol imports."""
    for name in node.names:
      m_name = self._mangle_name(name)
      ext_target = extern_ann.arg or name
      self.extern_vars[name] = ext_target
      if extern_ann.arg:
        self.newline()
        self.emit("try:")
        self.indent()
        self.newline()
        self.emit(f"import {extern_ann.arg} as {m_name}")
        self.dedent()
        self.newline()
        self.emit("except _sp_builtins.ImportError:")
        self.indent()
        self.newline()
        self.emit("pass")
        self.dedent()

  def _emit_var_decl_rhs(self, node: VarDeclNode, single_boxed: bool) -> None:
    """Emits the `= ...` initializer or default values for a `VarDeclNode`."""
    if node.exprs:
      self.emit(" = [" if single_boxed else " = ")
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
      if single_boxed:
        self.emit("]")
      return
    defaults = []
    for idx in range(len(node.names)):
      val_type = node.val_types[idx] if idx < len(node.val_types) else None
      default_expr = get_default_value_for_type_node(val_type)
      defaults.append(
        self.capture_expr(default_expr) if default_expr else "None"
      )
    if single_boxed:
      self.emit(" = [" + defaults[0] + "]")
    else:
      self.emit(" = " + ", ".join(defaults))

  def _resolve_var_decl_destructor(
    self, node: VarDeclNode, idx: int
  ) -> str | None:
    """Resolves the destructible struct name for binding *idx* of *node*."""
    val_type = node.val_types[idx] if idx < len(node.val_types) else None
    type_name = extract_type_name(val_type) if val_type else None
    if type_name and type_name in self.structs_with_destructor:
      return type_name
    if (
      val_type
      and (val_inferred := self.get_inferred_type(val_type)) is not None
    ):
      return self._type_needs_destructor(val_inferred)
    if node.exprs and idx < len(node.exprs):
      return self._expr_destructible_struct(node.exprs[idx])
    if node.exprs and len(node.exprs) == 1:
      return self._expr_destructible_struct(node.exprs[0], return_index=idx)
    if node.expr:
      return self._expr_destructible_struct(node.expr, return_index=idx)
    return None

  def _commit_var_decl_binding(
    self, node: VarDeclNode, idx: int, name: str, py_name: str, is_boxed: bool
  ) -> None:
    """Registers a newly declared binding in lexical scope and RAII tracking."""
    if self._lexical_scopes:
      self._lexical_scopes[-1].add(name)
      if is_boxed:
        self._var_param_boxes[name] = py_name
        self._identifier_map[name] = f"{py_name}[0]"
      else:
        self._var_param_boxes.pop(name, None)
        self._identifier_map.pop(name, None)
      if self._loop_vars_stack and py_name not in self._loop_vars_stack[-1]:
        self._loop_vars_stack[-1].append(py_name)

    st_name = self._resolve_var_decl_destructor(node, idx)
    if st_name and not self.is_borrowed_decl(node):
      del_target = f"{py_name}[0]" if is_boxed else py_name
      self.variable_types[del_target] = st_name
      if self.destructor_stack:
        self.destructor_stack[-1].append(del_target)
        self._var_branch_depth[del_target] = self._branch_depth
    if (
      not is_boxed
      and self._lexical_scopes
      and node.exprs
      and len(node.exprs) == len(node.names)
      and self._is_fresh_plain_container_expr(node.exprs[idx])
    ):
      self._plain_local_containers.add(name)
    else:
      self._plain_local_containers.discard(name)

  def visit_VarDeclNode(self, node: VarDeclNode) -> None:
    extern_ann = next(
      (a for a in node.annotations if a.name == "extern"), None
    )
    if extern_ann:
      self._emit_extern_var_decl(node, extern_ann)
      return

    # Lift any match / block-lambda / clone expressions in RHS before binding
    # the newly declared locals.
    self._lift_match_expressions(node.exprs)

    planned_decls: list[tuple[int, str, str]] = []
    for idx, name in enumerate(node.names):
      if (
        self._lexical_scopes
        and name == "_"
        and (
          self._is_active_destructible_var("_")
          or any(p == "_" for _, _, p in planned_decls)
        )
      ):
        py_name = self._next_temp_name("_discard")
      else:
        py_name = self._mangle_name(name)
      planned_decls.append((idx, name, py_name))

    boxed_indices = {
      idx
      for idx in range(len(node.names))
      if (id(node), idx) in self._closure_boxed_decls
    }
    single_boxed = len(node.names) == 1 and 0 in boxed_indices

    self.newline()
    self.record_line(node.start_line)
    names_str = ", ".join(py_name for _, _, py_name in planned_decls)
    self.emit(f"{names_str}")
    self._emit_var_decl_rhs(node, single_boxed)

    if boxed_indices and not single_boxed:
      for idx, _name, py_name in planned_decls:
        if idx in boxed_indices:
          self.newline()
          self.emit(f"{py_name} = [{py_name}]")

    for idx, name, py_name in planned_decls:
      self._commit_var_decl_binding(
        node, idx, name, py_name, idx in boxed_indices
      )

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

  def _collect_destructible_assign_targets(
    self, node: AssignmentNode
  ) -> tuple[list[tuple[Any, ...]], dict[int, tuple[Any, ...]]]:
    """Captures receivers/indices of destructible LHS targets before RHS eval.

    Rationale: LHS sub-expressions must evaluate once before RHS expressions so
    reassignment tears down the exact overwritten slot without re-evaluating
    side-effecting receivers or indices.
    """
    from sapphire.semantics.types import (
      ArrayType,
      OptionalType,
      RefType,
      SharedRefType,
    )

    live_targets: list[tuple[Any, ...]] = []
    slot_overrides: dict[int, tuple[Any, ...]] = {}
    for idx, t in enumerate(node.targets):
      if isinstance(t, IdentifierNode):
        py_t = self._resolve_var_name(t.name)
        if (
          self._is_active_destructible_var(py_t)
          or self._is_destructible_var_param(t)
        ) and py_t not in self.moved_vars:
          live_targets.append(("ident", py_t))
      elif isinstance(t, MemberAccessNode):
        t_type = self.get_inferred_type(t)
        if t_type is not None and self._type_needs_destructor(t_type):
          obj_tmp = self._next_temp_name("_raii_obj")
          m_res = self.get_member_resolution(t)
          member_name = (
            m_res.target_name
            if m_res is not None and m_res.target_name
            else self._mangle_name(t.member)
          )
          self.newline()
          self.emit(f"{obj_tmp} = ")
          self.visit(t.receiver)
          live_targets.append(("attr", obj_tmp, member_name))
          slot_overrides[idx] = ("attr", obj_tmp, member_name)
      elif isinstance(t, IndexExprNode):
        t_type = self.get_inferred_type(t)
        if t_type is not None and self._type_needs_destructor(t_type):
          c_tmp = self._next_temp_name("_raii_c")
          i_tmp = self._next_temp_name("_raii_i")
          self.newline()
          self.emit(f"{c_tmp} = ")
          self.visit(t.array)
          arr_t = self.get_inferred_type(t.array)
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
            self.visit(t.index)
            self.emit(")")
          else:
            self.visit(t.index)
          live_targets.append(("index", c_tmp, i_tmp))
          slot_overrides[idx] = ("index", c_tmp, i_tmp)
    return live_targets, slot_overrides

  def _emit_raii_assignment(
    self,
    node: AssignmentNode,
    live_targets: list[tuple[Any, ...]],
    slot_overrides: dict[int, tuple[Any, ...]],
  ) -> None:
    """Emits `=` overwriting live destructible bindings or slots.

    Rationale: Evaluate RHS into temporaries BEFORE destroying old LHS values so
    self-referential assignments (`x = transform(x)`) read live state; then
    destroy overwritten slots, drain moved-out sources (excluding reassigned
    targets), and finally commit temporaries to LHS targets.
    """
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
        self._nested_opt_wraps(expr, t_type) if isinstance(expr, ASTNode) else 0
      )
      if wraps > 0:
        self.emit("_SapphireSome(" * wraps)
        self._emit_value_expr(expr)
        self.emit(")" * wraps)
      else:
        self._emit_value_expr(expr)
    for entry in live_targets:
      kind = entry[0]
      if kind == "ident":
        py_t = entry[1]
        if (
          py_t not in self.moved_vars
          and py_t not in self._pending_null_vars
          and py_t not in self._pending_unconditional_null_vars
        ):
          self.newline()
          self.emit(f"_sapphire_del({py_t})")
      elif kind == "attr":
        _, obj_tmp, member_name = entry
        self.newline()
        self.emit(f"_sapphire_del_attr({obj_tmp}, {member_name!r})")
      elif kind == "index":
        _, c_tmp, i_tmp = entry
        self.newline()
        self.emit(f"_sapphire_del_item({c_tmp}, {i_tmp})")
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
      if idx in slot_overrides:
        ov = slot_overrides[idx]
        target_code = (
          f"{ov[1]}.{ov[2]}" if ov[0] == "attr" else f"{ov[1]}[{ov[2]}]"
        )
        self.emit(target_code)
      elif (
        isinstance(target, IdentifierNode) and target.name in self.extern_vars
      ):
        self.emit(f"_sp_builtins.{self.extern_vars[target.name]}")
      else:
        self.visit(target)
    self.emit(" = " + ", ".join(tmp_names))
    self._emit_writebacks(node.targets)

  def _emit_plain_assignment(self, node: AssignmentNode) -> None:
    """Emits `=` when no overwritten target requires RAII teardown."""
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
        self.emit(f"_sp_builtins.{self.extern_vars[target.name]}")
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

  def _emit_compound_op_assignment(
    self, node: AssignmentNode, op_helper: str
  ) -> None:
    """Emits `/=` or `%=` using runtime truncating div/mod helpers."""
    self.newline()
    self.record_line(node.start_line)
    if isinstance(node.target, IdentifierNode):
      py_t = self._resolve_var_name(node.target.name)
      self.moved_vars.discard(py_t)
      lhs = (
        f"_sp_builtins.{self.extern_vars[node.target.name]}"
        if node.target.name in self.extern_vars
        else py_t
      )
      self.emit(f"{lhs} = {op_helper}({lhs}, ")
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
      self.emit(f"{arr_tmp}[{idx_tmp}] = {op_helper}({arr_tmp}[{idx_tmp}], ")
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

  def visit_AssignmentNode(self, node: AssignmentNode) -> None:
    self._lift_match_expressions(node.targets)
    self._lift_match_expressions(node.exprs)

    if node.op == "=":
      live_targets, slot_overrides = self._collect_destructible_assign_targets(
        node
      )
      if live_targets:
        self._emit_raii_assignment(node, live_targets, slot_overrides)
      else:
        self._emit_plain_assignment(node)
      return

    # Compound assignment (+=, -=, *=, /=, %=)
    op_helper = self._compound_op_helper(node)
    if op_helper is not None:
      self._emit_compound_op_assignment(node, op_helper)
      return

    self.newline()
    self.record_line(node.start_line)
    if isinstance(node.target, IdentifierNode):
      self.moved_vars.discard(self._resolve_var_name(node.target.name))
      if node.target.name in self.extern_vars:
        self.emit(f"_sp_builtins.{self.extern_vars[node.target.name]}")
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
      from sapphire.semantics.types import ArrayType

      recv_t = self.get_inferred_type(callee.receiver)
      elem_t = recv_t.element_type if isinstance(recv_t, ArrayType) else None
      self.visit(callee.receiver)
      self.emit(".append(")
      self._emit_nested_opt_wrapped_py(
        expr.arguments[0].expr, elem_t, copy_fixed_array=True
      )
      self.emit(")")
      return True
    # Skip inline `.clear()` / `m[k] = v` for RAII containers so runtime helpers
    # run element destructors on cleared or overwritten slots.
    recv_t = self.get_inferred_type(callee.receiver)
    has_raii = self._type_needs_destructor(recv_t)
    if (
      (is_arr or is_map)
      and callee.member == "clear"
      and not expr.arguments
      and not has_raii
    ):
      self.visit(callee.receiver)
      self.emit(".clear()")
      return True
    c_res = self.get_call_resolution(expr)
    if (
      is_map
      and callee.member == "insert"
      and len(expr.arguments) == 2
      and not has_raii
      and not (c_res is not None and c_res.requires_eval_order_temps)
    ):
      from sapphire.semantics.types import MapType

      key_expr = None
      val_expr = None
      for idx, arg in enumerate(expr.arguments):
        if arg.name == "key" or (idx == 0 and not arg.name):
          key_expr = arg.expr
        elif arg.name == "value" or (idx == 1 and not arg.name):
          val_expr = arg.expr
      if key_expr is not None and val_expr is not None:
        recv_t = self.get_inferred_type(callee.receiver)
        val_t = recv_t.value_type if isinstance(recv_t, MapType) else None
        self.visit(callee.receiver)
        self.emit("[")
        self.visit(key_expr)
        self.emit("] = ")
        self._emit_nested_opt_wrapped_py(
          val_expr, val_t, copy_fixed_array=True
        )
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
      self.emit("raise _sp_builtins.AssertionError(")
      self.visit(msg_expr)
      self.emit(")")
    else:
      self.newline()
      self.emit('raise _sp_builtins.AssertionError("assertion failed")')
    self.dedent()
    return True

  def _emit_expr_stmt(self, expr: ASTNode, line: int | None = None) -> None:
    """Emits an expression evaluated for side effects as a Python statement."""
    if isinstance(expr, MatchExprNode):
      self._emit_match_statement(expr, target_var=None)
      return
    if self._try_emit_lazy_assert_stmt(expr):
      return
    self._lift_match_expressions(expr)
    if id(expr) in self._lifted_short_circuits:
      return
    self.newline()
    self.record_line(line if line is not None else expr.start_line)
    if not self._try_emit_plain_container_stmt(expr):
      self.visit(expr)

  def visit_ExprStmtNode(self, node: ExprStmtNode) -> None:
    self._emit_expr_stmt(node.expr, line=node.start_line)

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
        self._emit_nested_opt_wrapped_py(
          expr, ret_t, copy_fixed_array=True
        )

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
        self._emit_nested_opt_wrapped_py(
          expr, ret_t, copy_fixed_array=True
        )
    self._pending_null_vars.clear()
    self._pending_unconditional_null_vars.clear()
    self._pending_destroy_moved_vars.clear()
