"""Statement and control-flow code generation mixin for LuaTranspiler."""

import json
from typing import Any

from sapphire.code_gen.base_transpiler import (
  extract_type_name,
  get_default_value_for_type_node,
)
from sapphire.code_gen.lua_control_flow_emitter import (
  LuaControlFlowMixin,
)
from sapphire.code_gen.lua_control_flow_emitter import (
  _has_continue_node as _has_continue_node,
)
from sapphire.code_gen.lua_stmt_lifting import LuaStmtLiftingMixin
from sapphire.parser.ast import (
  ArrayLiteralNode,
  AssignmentNode,
  ASTNode,
  BlockNode,
  BreakNode,
  CallNode,
  ContinueNode,
  ExprStmtNode,
  IdentifierNode,
  IndexExprNode,
  InterpolatedStringNode,
  LiteralNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  VarDeclNode,
)
from sapphire.semantics.symbol_table import MapType


class LuaStmtMixin(LuaStmtLiftingMixin, LuaControlFlowMixin):
  """Statement and control-flow code generation mixin for LuaTranspiler."""

  def _is_non_opt_array_expr(self, expr: Any) -> bool:
    """Returns True if *expr* evaluates to an Array of non-optional elements."""
    from sapphire.semantics.types import (
      ArrayType,
      OptionalType,
      RefType,
      SharedRefType,
    )

    t = self.get_inferred_type(expr)
    while isinstance(t, (OptionalType, RefType, SharedRefType)):
      t = t.base_type if isinstance(t, OptionalType) else t.inner_type
    return isinstance(t, ArrayType) and not isinstance(
      t.element_type, OptionalType
    )

  def _emit_value_expr(self, expr: Any) -> None:
    """Emits *expr*, choosing the fastest type-directed value copy helper."""
    from sapphire.parser.ast import BinaryOpNode
    from sapphire.semantics.types import (
      ArrayType,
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
      inferred = self.get_inferred_type(expr)
      if inferred is not None:
        is_opt = isinstance(inferred, OptionalType)
        t = inferred
        while isinstance(t, OptionalType):
          t = t.base_type
        if isinstance(t, ArrayType) and not self._type_needs_destructor(t):
          kind = (
            "DEEP"
            if is_opt or not self._is_immutable_value_type(t.element_type)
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
    elif kind == "SHALLOW_ARRAY":
      self.emit("_SP_RT._sapphire_copy_array_flat(")
      self.visit(expr)
      self.emit(")")
    elif kind == "SHALLOW_MAP":
      self.emit("_SP_RT._sapphire_copy_map_flat(")
      self.visit(expr)
      self.emit(")")
    elif kind == "FLAT_STRUCT" and unwrapped_t is not None:
      from sapphire.semantics.types import StructType

      if isinstance(unwrapped_t, StructType):
        self.emit(f"{self._mangle_dotted(unwrapped_t.name)}._copy(")
        self.visit(expr)
        self.emit(")")
      else:
        self.emit("_SP_RT._sapphire_copy(")
        self.visit(expr)
        self.emit(")")
    elif (
      kind == "DEEP"
      and unwrapped_t is not None
      and isinstance(unwrapped_t, StructType)
      and not isinstance(self.get_inferred_type(expr), OptionalType)
      and unwrapped_t.name in self._copyable_structs
      and self._is_local_struct_type(unwrapped_t)
    ):
      # Composite acyclic value struct: dispatch to specialized `Struct._copy`
      # instead of generic `_SP_RT._sapphire_copy` (`seen = {}` + `pairs()`).
      self.emit(f"{self._mangle_dotted(unwrapped_t.name)}._copy(")
      self.visit(expr)
      self.emit(")")
    else:
      self.emit("_SP_RT._sapphire_copy(")
      self.visit(expr)
      self.emit(")")

  def _is_map_expr(self, expr: Any) -> bool:
    """Returns True if *expr* evaluates to a Map (unwrapping
    Optional/Ref/SharedRef).
    """
    from sapphire.semantics.types import OptionalType, RefType, SharedRefType

    t = self.get_inferred_type(expr)
    while isinstance(t, (OptionalType, RefType, SharedRefType)):
      t = t.base_type if isinstance(t, OptionalType) else t.inner_type
    return isinstance(t, MapType)

  def _is_string_expr(self, expr: Any) -> bool:
    """Returns True if *expr* has String type."""
    from sapphire.semantics.types import PrimitiveType, StringType

    if isinstance(expr, LiteralNode) and expr.lit_type == "string":
      return True
    if isinstance(expr, InterpolatedStringNode):
      return True
    t = self.get_inferred_type(expr)
    return isinstance(t, StringType) or (
      isinstance(t, PrimitiveType) and t.name == "String"
    )

  def _local_name(self, raw_name: str) -> str:
    """Computes the Lua local identifier for *raw_name*.

    Inner variable shadowing is forbidden by `shadowing_checker.py`, so only
    repeated wildcard discards (`_`) can collide with an active RAII local on
    `destructor_stack`. Isolating `_` to a fresh `_discard` temp prevents
    shadowing/leaking the earlier destructible handle without touching
    `_identifier_map` (since `_` cannot be referenced in expressions).
    """
    if raw_name == "_" and self._is_active_destructible_var("_"):
      return self._next_temp_name("_discard")
    return self._mangle_name(raw_name)

  def _visit_block(
    self,
    node: BlockNode | None,
    extra_destructibles: list[str] | None = None,
  ) -> None:
    """Visits a BlockNode with LIFO RAII teardown and Lua 5.1 terminator safety.
    """
    if node is None:
      return
    prev_wb = self._unwrap_writebacks.copy()
    prev_plain = set(self._plain_local_containers)
    prev_id_map = self._identifier_map.copy()
    self._unwrap_writebacks = dict(prev_wb)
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

    terminated = False
    done_flag = self._current_match_done_flag
    guarded_indent = 0
    if not node.statements:
      self.newline()
      self.emit("-- pass")
    else:
      can_have_yielded = False
      for stmt in node.statements:
        if done_flag and can_have_yielded:
          self.newline()
          self.emit(f"if not {done_flag} then")
          self.indent()
          self._branch_depth += 1
          self.destructor_stack.append([])
          guarded_indent += 1
          can_have_yielded = False
        self.visit(stmt)
        if not isinstance(stmt, ReturnNode):
          self._drain_pending_null_vars("nil")
        if isinstance(stmt, (ReturnNode, BreakNode, ContinueNode)):
          terminated = True
          break
        if done_flag and self._stmt_contains_match_yield(stmt):
          can_have_yielded = True

    while guarded_indent > 0:
      guarded_destructors = self.destructor_stack.pop()
      if not terminated:
        for var_name in reversed(guarded_destructors):
          if var_name not in self.moved_vars:
            self.newline()
            self._emit_destructor_call(var_name)
      for var_name in guarded_destructors:
        self.moved_vars.discard(var_name)
        self._var_branch_depth.pop(var_name, None)
      self._branch_depth -= 1
      self.dedent()
      self.newline()
      self.emit("end")
      guarded_indent -= 1

    current_destructors = self.destructor_stack.pop()
    if not terminated:
      for var_name in reversed(current_destructors):
        if var_name not in self.moved_vars:
          self.newline()
          self._emit_destructor_call(var_name)
    for var_name in current_destructors:
      self.moved_vars.discard(var_name)
      self._var_branch_depth.pop(var_name, None)
    self._identifier_map = prev_id_map
    self._plain_local_containers = prev_plain & self._plain_local_containers
    self._unwrap_writebacks = prev_wb

  def visit_BlockNode(self, node: BlockNode) -> None:
    self._visit_block(node)

  def _emit_dev_top_var_decl(self, node: VarDeclNode, name: str) -> None:
    """Emits a top-level `--dev` binding (`var` preserves; `let` refreshes)."""
    self._lift_match_expressions(node.exprs)
    self.newline()
    val_t = node.val_types[0] if node.val_types else None
    dst_t = self.get_inferred_type(val_t) if val_t is not None else None
    if node.is_mutable:
      self.emit(f"if {name} == nil then {name} = ")
      if node.exprs:
        self._emit_nested_opt_wrapped_lua(
          node.exprs[0],
          dst_t,
          val_t,
          value_copy=not self.is_borrowed_decl(node),
        )
      else:
        default_expr = get_default_value_for_type_node(val_t)
        self.emit(self.capture_expr(default_expr) if default_expr else "nil")
      self.emit(" end")
    else:
      self.emit(f"{name} = ")
      self._emit_nested_opt_wrapped_lua(
        node.exprs[0],
        dst_t,
        val_t,
        value_copy=not self.is_borrowed_decl(node),
      )

  def _try_emit_extern_var_decl(self, node: VarDeclNode) -> bool:
    """Handles `@extern` var declarations; emits `require` for `@extern('mod')`.

    Bare `@extern` declarations (without a string argument) bind directly to
    ambient Lua globals and emit nothing.
    """
    extern_ann = next(
      (a for a in node.annotations if a.name == "extern"), None
    )
    if extern_ann is None:
      return False
    if not extern_ann.arg:
      return True
    is_mod_ns_top = bool(
      self._module_ns_names and self.indent_level == 0 and not self.dev_mode
    )
    is_dev_top = bool(self.dev_mode and self.indent_level == 0)
    mod_lit = json.dumps(extern_ann.arg)
    for name in node.names:
      fallback_lit = json.dumps(name)
      self.newline()
      if is_mod_ns_top:
        sym = self._lua_mod_sym(name)
        self.emit(
          f"{sym} = _SP_RT._sapphire_require_extern({mod_lit}, {fallback_lit})"
        )
      elif is_dev_top:
        sym = self._mangle_name(name)
        self.emit(
          f"{sym} = _SP_RT._sapphire_require_extern({mod_lit}, {fallback_lit})"
        )
      else:
        sym = self._local_name(name)
        self.emit(
          f"local {sym} = _SP_RT._sapphire_require_extern("
          f"{mod_lit}, {fallback_lit})"
        )
    return True

  def visit_VarDeclNode(self, node: VarDeclNode) -> None:
    if self._try_emit_extern_var_decl(node):
      return

    is_mod_ns_top = bool(
      self._module_ns_names and self.indent_level == 0 and not self.dev_mode
    )
    is_dev_top = bool(
      self.dev_mode and self.indent_level == 0 and len(node.names) == 1
    )
    has_lifts = bool(
      node.exprs
      and self._contains_liftable_expr(node.exprs, include_moves=False)
    )

    if is_mod_ns_top:
      emit_names = [self._lua_mod_sym(n) for n in node.names]
    elif is_dev_top:
      emit_names = [self._mangle_name(n) for n in node.names]
    else:
      emit_names = [self._local_name(n) for n in node.names]

    names_str = ", ".join(emit_names)

    def _emit_decl_exprs() -> None:
      for idx, expr in enumerate(node.exprs):
        if idx > 0:
          self.emit(", ")
        val_t = node.val_types[idx] if idx < len(node.val_types) else None
        dst_t = self.get_inferred_type(val_t) if val_t is not None else None
        self._emit_nested_opt_wrapped_lua(
          expr,
          dst_t,
          val_t,
          value_copy=not self.is_borrowed_decl(node),
        )

    if is_dev_top:
      self._emit_dev_top_var_decl(node, emit_names[0])
    elif is_mod_ns_top:
      if has_lifts:
        self.newline()
        self.emit("do")
        self.indent()
        self._lift_match_expressions(node.exprs)
        self.newline()
        self.emit(f"{names_str} = ")
        _emit_decl_exprs()
        self.dedent()
        self.newline()
        self.emit("end")
      else:
        self._lift_match_expressions(node.exprs)
        self.newline()
        self.emit(f"{names_str} = ")
        if node.exprs:
          _emit_decl_exprs()
        else:
          defaults = []
          for idx, _name in enumerate(node.names):
            val_type = (
              node.val_types[idx] if idx < len(node.val_types) else None
            )
            default_expr = get_default_value_for_type_node(val_type)
            if default_expr:
              defaults.append(self.capture_expr(default_expr))
            else:
              defaults.append("nil")
          self.emit(", ".join(defaults))
    elif has_lifts:
      # Declare locals in outer scope, then run lifted temps inside `do ... end`
      # so statement-lifting temps release their Lua 5.1 local slots.
      self.newline()
      self.emit(f"local {names_str}")
      self.newline()
      self.emit("do")
      self.indent()
      self._lift_match_expressions(node.exprs)
      self.newline()
      self.emit(f"{names_str} = ")
      _emit_decl_exprs()
      self.dedent()
      self.newline()
      self.emit("end")
    else:
      self._lift_match_expressions(node.exprs)
      self.newline()
      self.emit(f"local {names_str}")
      if node.exprs:
        self.emit(" = ")
        _emit_decl_exprs()
      else:
        defaults = []
        has_non_nil = False
        for idx, _name in enumerate(node.names):
          val_type = node.val_types[idx] if idx < len(node.val_types) else None
          default_expr = get_default_value_for_type_node(val_type)
          if default_expr:
            defaults.append(self.capture_expr(default_expr))
            if not (
              isinstance(default_expr, LiteralNode)
              and default_expr.lit_type == "none"
            ):
              has_non_nil = True
          else:
            defaults.append("nil")
        if has_non_nil:
          self.emit(" = " + ", ".join(defaults))

    for idx, name in enumerate(node.names):
      emit_name = emit_names[idx]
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
        self.variable_types[emit_name] = st_name
        if self.destructor_stack:
          self.destructor_stack[-1].append(emit_name)
          self._var_branch_depth[emit_name] = self._branch_depth
      if (
        self.indent_level > 0
        and node.exprs
        and len(node.exprs) == len(node.names)
        and (
          isinstance(node.exprs[idx], (ArrayLiteralNode, MapLiteralNode))
          or (
            not self.is_borrowed_decl(node)
            and self._is_fresh_plain_container_expr(node.exprs[idx])
          )
        )
      ):
        self._plain_local_containers.add(name)
      else:
        self._plain_local_containers.discard(name)

  def _compound_op_helper(self, node: AssignmentNode) -> str | None:
    """Returns Lua runtime helper for int `/=`, int `%=`, or float `%=`."""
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
      return "_SP_RT._sapphire_div" if is_int_op else None
    if is_int_op:
      return "_SP_RT._sapphire_mod"
    if is_float_op:
      return "_SP_RT._sapphire_fmod"
    return None

  def _is_string_concat_assign(self, node: AssignmentNode) -> bool:
    """Returns True if *node* is a String `+=` compound assignment."""
    if node.op != "+=":
      return False
    return (
      self.is_string_concat(node)
      or self._is_string_expr(node.target)
      or self._is_string_expr(node.expr)
    )

  def _emit_compound_rhs(
    self,
    lhs_code: str,
    node: AssignmentNode,
    op_helper: str | None,
    is_str_concat: bool,
  ) -> None:
    """Emits the RHS computation for a compound assignment given already-safe
    *lhs_code*.
    """
    if op_helper is not None:
      self.emit(f"{op_helper}({lhs_code}, ")
      self.visit(node.expr)
      self.emit(")")
    elif is_str_concat:
      self.emit(f"{lhs_code} .. ")
      self._visit_concat_operand(node.expr, is_string_concat=True)
    else:
      raw_op = node.op[:-1]
      self.emit(f"{lhs_code} {raw_op} ")
      self.visit(node.expr)

  def _is_destructible_slot_target(self, target: Any) -> bool:
    """Returns True if a MemberAccessNode/IndexExprNode target holds an RAII
    value that must be destroyed on reassignment.
    """
    if not isinstance(target, (MemberAccessNode, IndexExprNode)):
      return False
    return bool(self._type_needs_destructor(self.get_inferred_type(target)))

  def visit_AssignmentNode(self, node: AssignmentNode) -> None:
    has_lifts = self._contains_liftable_expr(
      node.targets, include_moves=False
    ) or self._contains_liftable_expr(node.exprs, include_moves=False)
    is_destructible_assign = node.op == "=" and any(
      (
        isinstance(t, IdentifierNode)
        and (
          self._is_active_destructible_var(self._resolve_var_name(t.name))
          or self._is_destructible_var_param(t)
        )
        and self._resolve_var_name(t.name) not in self.moved_vars
      )
      or self._is_destructible_slot_target(t)
      for t in node.targets
    )
    is_compound_temp = node.op != "=" and isinstance(
      node.target, (MemberAccessNode, IndexExprNode)
    )
    wrap_do = has_lifts or is_destructible_assign or is_compound_temp

    if wrap_do:
      self.newline()
      self.emit("do")
      self.indent()
    try:
      self._emit_assignment_body(node)
    finally:
      if wrap_do:
        self.dedent()
        self.newline()
        self.emit("end")

  def _lua_index_setter_for(self, array_expr: ASTNode) -> str:
    """Returns the Lua runtime setter helper for an `IndexExprNode` target."""
    if self._is_map_expr(array_expr):
      return "_SP_RT._sapphire_map_set"
    if self._is_non_opt_array_expr(array_expr):
      return "_SP_RT._sapphire_array_set_val"
    return "_SP_RT._sapphire_array_set"

  def _capture_destructible_slot_temps(
    self, node: AssignmentNode, slot_indices: set[int]
  ) -> dict[int, tuple[Any, ...]]:
    """Captures receivers and indices of destructible LHS slots once."""
    slot_temps: dict[int, tuple[Any, ...]] = {}
    for idx in sorted(slot_indices):
      t = node.targets[idx]
      if isinstance(t, MemberAccessNode):
        obj_tmp = self._next_temp_name("_dt_obj")
        m_res = self.get_member_resolution(t)
        member_name = (
          m_res.target_name
          if m_res is not None and m_res.target_name
          else self._mangle_name(t.member)
        )
        self.newline()
        self.emit(f"local {obj_tmp} = ")
        self.visit(t.receiver)
        slot_temps[idx] = ("member", obj_tmp, member_name)
      elif isinstance(t, IndexExprNode):
        c_tmp = self._next_temp_name("_dt_c")
        i_tmp = self._next_temp_name("_dt_i")
        is_map = self._is_map_expr(t.array)
        self.newline()
        self.emit(f"local {c_tmp} = ")
        self.visit(t.array)
        self.newline()
        self.emit(f"local {i_tmp} = ")
        self.visit(t.index)
        slot_temps[idx] = ("index", c_tmp, i_tmp, is_map)
    return slot_temps

  def _visit_assign_target(self, target: ASTNode) -> None:
    """Visits an assignment LHS while suppressing read-only proto shortcuts."""
    prev_lhs = self._emitting_assign_lhs
    self._emitting_assign_lhs = True
    try:
      self.visit(target)
    finally:
      self._emitting_assign_lhs = prev_lhs

  def _emit_raii_or_multi_index_assignment(
    self,
    node: AssignmentNode,
    live_destructible_ids: list[str],
    destructible_slot_indices: set[int],
  ) -> None:
    """Emits `=` via RHS temps when overwriting live RAII values or multi-index
    targets.

    Rationale: Evaluate RHS into locals BEFORE destroying old LHS values so
    self-referential assignments (`x = f(x)`) observe live state; guard slot
    teardown with `old ~= new` to avoid destroying self-assigned objects; then
    drain moved-out sources and commit temps to targets.
    """
    slot_temps = self._capture_destructible_slot_temps(
      node, destructible_slot_indices
    )
    tmp_base = self._next_temp_name("_reassign")
    tmp_names = [f"{tmp_base}_{i + 1}" for i in range(len(node.targets))]
    self.newline()
    self.emit("local " + ", ".join(tmp_names) + " = ")
    for idx, expr in enumerate(node.exprs):
      if idx > 0:
        self.emit(", ")
      dst_t = (
        self.get_inferred_type(node.targets[idx])
        if idx < len(node.targets)
        else None
      )
      self._emit_nested_opt_wrapped_lua(expr, dst_t, value_copy=True)

    for m_t in live_destructible_ids:
      if (
        m_t not in self.moved_vars
        and m_t not in self._pending_null_vars
        and m_t not in self._pending_unconditional_null_vars
      ):
        self.newline()
        self._emit_destructor_call(m_t)

    for idx in sorted(destructible_slot_indices):
      info = slot_temps[idx]
      old_tmp = self._next_temp_name("_dt_old")
      if info[0] == "member":
        _, obj_tmp, member_name = info
        self.newline()
        self.emit(f"local {old_tmp} = {obj_tmp}.{member_name}")
      else:
        _, c_tmp, i_tmp, is_map = info
        getter = (
          "_SP_RT._sapphire_map_get" if is_map else "_SP_RT._sapphire_array_at"
        )
        self.newline()
        self.emit(f"local {old_tmp} = {getter}({c_tmp}, {i_tmp})")
      self.newline()
      self.emit(
        f"if {old_tmp} ~= {tmp_names[idx]} then "
        f"_SP_RT._sapphire_del({old_tmp}) end"
      )

    assigned_id_names = {
      self._resolve_var_name(t.name)
      for t in node.targets
      if isinstance(t, IdentifierNode)
    }
    self._drain_pending_null_vars("nil", exclude=assigned_id_names)
    for idx, target in enumerate(node.targets):
      if isinstance(target, IdentifierNode):
        self.moved_vars.discard(self._resolve_var_name(target.name))
      self.newline()
      if idx in slot_temps:
        info = slot_temps[idx]
        if info[0] == "member":
          _, obj_tmp, member_name = info
          self.emit(f"{obj_tmp}.{member_name} = {tmp_names[idx]}")
        else:
          _, c_tmp, i_tmp, _is_map = info
          assert isinstance(target, IndexExprNode)
          setter = self._lua_index_setter_for(target.array)
          self.emit(f"{setter}({c_tmp}, {i_tmp}, {tmp_names[idx]})")
      elif isinstance(target, IndexExprNode):
        setter = self._lua_index_setter_for(target.array)
        self.emit(f"{setter}(")
        self.visit(target.array)
        self.emit(", ")
        self.visit(target.index)
        self.emit(f", {tmp_names[idx]})")
      else:
        self._visit_assign_target(target)
        self.emit(f" = {tmp_names[idx]}")
    self._emit_writebacks(node.targets)

  def _emit_plain_assignment(self, node: AssignmentNode) -> None:
    """Emits plain `=` when no overwritten target needs RAII teardown."""
    self.newline()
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
      self._visit_assign_target(target)
    self.emit(" = ")
    for idx, expr in enumerate(node.exprs):
      if idx > 0:
        self.emit(", ")
      dst_t = (
        self.get_inferred_type(node.targets[idx])
        if idx < len(node.targets)
        else None
      )
      self._emit_nested_opt_wrapped_lua(expr, dst_t, value_copy=True)
    self._emit_writebacks(node.targets)

  def _emit_compound_assignment(self, node: AssignmentNode) -> None:
    """Emits compound assignment (`+=`, `-=`, `*=`, `/=`, `%=`) in Lua."""
    op_helper = self._compound_op_helper(node)
    is_str_concat = self._is_string_concat_assign(node)
    self.newline()
    if isinstance(node.target, IdentifierNode):
      m_t = self._identifier_map.get(
        node.target.name, self._mangle_name(node.target.name)
      )
      self.moved_vars.discard(m_t)
      self.emit(f"{m_t} = ")
      self._emit_compound_rhs(m_t, node, op_helper, is_str_concat)
    elif isinstance(node.target, MemberAccessNode):
      obj_tmp = self._next_temp_name("_cobj")
      m_res = self.get_member_resolution(node.target)
      member_name = (
        m_res.target_name
        if m_res is not None and m_res.target_name
        else self._mangle_name(node.target.member)
      )
      self.emit(f"local {obj_tmp} = ")
      self.visit(node.target.receiver)
      self.newline()
      lhs_code = f"{obj_tmp}.{member_name}"
      self.emit(f"{lhs_code} = ")
      self._emit_compound_rhs(lhs_code, node, op_helper, is_str_concat)
    elif isinstance(node.target, IndexExprNode):
      arr_tmp = self._next_temp_name("_carr")
      idx_tmp = self._next_temp_name("_cidx")
      if self._is_map_expr(node.target.array):
        map_tmp = self._next_temp_name("_cmap")
        val_tmp = self._next_temp_name("_cval")
        self.emit(f"local {map_tmp} = ")
        self.visit(node.target.array)
        self.newline()
        self.emit(f"local {idx_tmp} = ")
        self.visit(node.target.index)
        self.newline()
        self.emit(
          f"local {arr_tmp}, {val_tmp} = "
          f"_SP_RT._sapphire_map_ref({map_tmp}, {idx_tmp})"
        )
        self.newline()
        self.emit(f"{arr_tmp}[{idx_tmp}] = ")
        self._emit_compound_rhs(val_tmp, node, op_helper, is_str_concat)
      else:
        self.emit(f"local {arr_tmp}, {idx_tmp} = _SP_RT._sapphire_array_ref(")
        self.visit(node.target.array)
        self.emit(", ")
        self.visit(node.target.index)
        self.emit(")")
        self.newline()
        lhs_code = f"{arr_tmp}[{idx_tmp}]"
        self.emit(f"{lhs_code} = ")
        self._emit_compound_rhs(lhs_code, node, op_helper, is_str_concat)
    else:
      lhs_code = self.capture_expr(node.target)
      self.emit(f"{lhs_code} = ")
      self._emit_compound_rhs(lhs_code, node, op_helper, is_str_concat)
    self._emit_writebacks([node.target])

  def _emit_assignment_body(self, node: AssignmentNode) -> None:
    self._lift_target_subexprs(node.targets)
    self._lift_match_expressions(node.exprs)

    if node.op != "=":
      self._emit_compound_assignment(node)
      return

    has_index_target = any(isinstance(t, IndexExprNode) for t in node.targets)
    live_destructible_ids = [
      self._resolve_var_name(t.name)
      for t in node.targets
      if isinstance(t, IdentifierNode)
      and (
        self._is_active_destructible_var(self._resolve_var_name(t.name))
        or self._is_destructible_var_param(t)
      )
      and self._resolve_var_name(t.name) not in self.moved_vars
    ]
    destructible_slot_indices = {
      idx
      for idx, t in enumerate(node.targets)
      if self._is_destructible_slot_target(t)
    }
    if (
      live_destructible_ids
      or destructible_slot_indices
      or (has_index_target and len(node.targets) > 1)
    ):
      self._emit_raii_or_multi_index_assignment(
        node, live_destructible_ids, destructible_slot_indices
      )
      return

    if has_index_target and len(node.targets) == 1:
      target = node.targets[0]
      assert isinstance(target, IndexExprNode)
      setter = self._lua_index_setter_for(target.array)
      self.newline()
      self.emit(f"{setter}(")
      self.visit(target.array)
      self.emit(", ")
      self.visit(target.index)
      self.emit(", ")
      dst_t = self.get_inferred_type(target)
      self._emit_nested_opt_wrapped_lua(node.exprs[0], dst_t, value_copy=True)
      self.emit(")")
      return

    self._emit_plain_assignment(node)

  def _try_emit_lazy_assert_stmt(self, expr: Any) -> bool:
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
    has_cond_lifts = self._contains_liftable_expr(
      cond_expr, include_moves=False
    )
    if has_cond_lifts:
      self.newline()
      self.emit("do")
      self.indent()
    try:
      self._lift_match_expressions(cond_expr)
      self.newline()
      self.emit("if not (")
      self.visit(cond_expr)
      self.emit(") then")
      self.indent()
      if msg_expr is not None:
        with self.scoped_branch_state():
          self._lift_match_expressions(msg_expr)
          self.newline()
          self.emit("_SP_RT._error(")
          self.visit(msg_expr)
          self.emit(")")
      else:
        self.newline()
        self.emit('_SP_RT._error("assertion failed")')
      self.dedent()
      self.newline()
      self.emit("end")
    finally:
      if has_cond_lifts:
        self.dedent()
        self.newline()
        self.emit("end")
    return True

  def _emit_expr_stmt(self, expr: ASTNode) -> None:
    """Emits an expression evaluated for side effects as a Lua statement."""
    if isinstance(expr, MatchExprNode):
      self.newline()
      self.emit("do")
      self.indent()
      self._emit_match_statement(expr, target_var=None)
      self.dedent()
      self.newline()
      self.emit("end")
      return
    if self._try_emit_lazy_assert_stmt(expr):
      return
    has_lifts = self._contains_liftable_expr(expr, include_moves=False)
    if has_lifts:
      self.newline()
      self.emit("do")
      self.indent()
    try:
      self._lift_match_expressions(expr)
      # Lifted expressions already executed their side effects into a temp;
      # emitting the bare temp identifier is invalid Lua syntax, and discarding
      # it (or unpacking a lifted multi-return call) is a no-op.
      if (
        id(expr) in self._lifted_short_circuits
        or id(expr) in self._lifted_multi_calls
      ):
        return
      self.newline()
      if isinstance(expr, CallNode):
        expr_out = self.capture_expr(expr)
        if expr_out.startswith("(") or not expr_out.endswith(")"):
          self.emit(f"do local _ = {expr_out} end")
        else:
          self.emit(expr_out)
      else:
        self.emit("do local _ = ")
        self.visit(expr)
        self.emit(" end")
    finally:
      if has_lifts:
        self.dedent()
        self.newline()
        self.emit("end")

  def visit_ExprStmtNode(self, node: ExprStmtNode) -> None:
    self._emit_expr_stmt(node.expr)

  def visit_ReturnNode(self, node: ReturnNode) -> None:
    all_active_destructors = [
      d for frame in reversed(self.destructor_stack) for d in reversed(frame)
    ]
    self._lift_match_expressions(node.expressions)

    # RVO: Identifiers returned directly are transferred to caller, so elide
    # local destructor
    returned_ids = {
      self._identifier_map.get(expr.name, self._mangle_name(expr.name))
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

    ret_types = self._current_return_types

    # If return expressions exist alongside destructors, evaluate expressions
    # first
    should_evaluate_first = bool(
      node.expressions
      and destructors_to_run
      and self._return_needs_pre_raii_temp(node)
    )

    if should_evaluate_first:
      from sapphire.semantics.types import MultiReturnType

      if len(node.expressions) == 1:
        inferred = self.get_inferred_type(node.expressions[0])
        if isinstance(inferred, MultiReturnType):
          arity = len(inferred.types)
          ret_base = self._next_temp_name("_ret")
          ret_vars = [f"{ret_base}_{i + 1}" for i in range(arity)]
          ret_list = ", ".join(ret_vars)
          self.newline()
          self.emit(f"local {ret_list} = ")
          self.visit(node.expressions[0])
          self._drain_pending_destroy_moved_vars()
          for var_name in destructors_to_run:
            if (
              var_name not in self.moved_vars
              and var_name not in self._pending_null_vars
              and var_name not in self._pending_unconditional_null_vars
            ):
              self.newline()
              self._emit_destructor_call(var_name)
          self.newline()
          self.emit(f"return {ret_list}")
          self._pending_null_vars.clear()
          self._pending_unconditional_null_vars.clear()
          self._pending_destroy_moved_vars.clear()
          return

      ret_tmps = []
      for idx, expr in enumerate(node.expressions):
        tmp_name = f"_ret_val_{idx + 1}"
        ret_tmps.append(tmp_name)
        ret_t = ret_types[idx] if idx < len(ret_types) else None
        self.newline()
        self.emit(f"local {tmp_name} = ")
        self._emit_nested_opt_wrapped_lua(expr, ret_t, copy_fixed_array=True)

      self._drain_pending_destroy_moved_vars()
      for var_name in destructors_to_run:
        if (
          var_name not in self.moved_vars
          and var_name not in self._pending_null_vars
          and var_name not in self._pending_unconditional_null_vars
        ):
          self.newline()
          self._emit_destructor_call(var_name)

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
        self._emit_destructor_call(var_name)

    self.newline()
    if node.expressions:
      self.emit("return ")
      for idx, expr in enumerate(node.expressions):
        if idx > 0:
          self.emit(", ")
        ret_t = ret_types[idx] if idx < len(ret_types) else None
        self._emit_nested_opt_wrapped_lua(expr, ret_t, copy_fixed_array=True)
    elif self._in_del_repeat:
      self.emit("break")
    else:
      self.emit("return")
    self._pending_null_vars.clear()
    self._pending_unconditional_null_vars.clear()
    self._pending_destroy_moved_vars.clear()
