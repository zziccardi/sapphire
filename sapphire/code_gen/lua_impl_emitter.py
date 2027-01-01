"""Impl-member, default-parameter, and base-initializer codegen for Lua.

Extracted from `sapphire/code_gen/lua_decl_emitter.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, override

from sapphire.parser.ast import (
  ASTNode,
  FuncDeclNode,
  IdentifierNode,
  ImplMemberNode,
  LiteralNode,
  OptionalTypeNode,
  StructFieldNode,
)

if TYPE_CHECKING:
  from sapphire.code_gen.lua_transpiler import (
    LuaTranspiler as _LuaTranspilerBase,
  )
else:
  _LuaTranspilerBase = object


class LuaImplMixin(_LuaTranspilerBase):
  """Emits Lua impl methods, default parameters, and base initializers."""

  @override
  def visit_StructFieldNode(self, node: StructFieldNode) -> None:
    pass

  @override
  def visit_ImplMemberNode(self, node: ImplMemberNode) -> None:
    """Public visitor satisfying the BaseTranspiler contract.

    Impl members are not visited standalone in the Lua backend -- they are
    emitted as part of `visit_StructDeclNode` via the private helper. This
    method exists solely to fulfil the abstract-method contract so that the
    class hierarchy remains structurally symmetric with `PythonTranspiler`.
    """
    # Struct name is unavailable at this call site; callers that need to emit
    # a specific impl member should use _visit_ImplMemberNode_for_struct.
    raise NotImplementedError(
      "visit_ImplMemberNode must be called via visit_StructDeclNode in the "
      "Lua backend, not directly on a standalone ImplMemberNode."
    )

  @staticmethod
  def _is_opt_non_none_default(p: Any) -> bool:
    """Returns True if *p* is an OptionalTypeNode with a non-none default."""
    return (
      p.default_expr is not None
      and isinstance(p.param_type, OptionalTypeNode)
      and not (
        isinstance(p.default_expr, LiteralNode)
        and p.default_expr.lit_type == "none"
      )
    )

  def _has_optional_default_param(self, params: list[Any]) -> bool:
    """Returns True if any parameter has both an optional type and a non-none
    default value.
    """
    return any(self._is_opt_non_none_default(p) for p in params)

  def _emit_default_params(
    self,
    params: list[Any],
    has_opt_default: bool,
    use_varargs: bool = False,
  ) -> None:
    """Emits parameter unpacking (for exported vararg optional defaults) and
    default assignments.
    """
    if use_varargs:
      self.newline()
      self.emit('local _n_args = _SP_RT._select("#", ...)')
      if params:
        pnames = ", ".join(self._mangle_name(p.name) for p in params)
        self.newline()
        self.emit(f"local {pnames} = ...")

    for idx, p in enumerate(params):
      if p.default_expr is None:
        continue
      pname = self._mangle_name(p.name)
      is_var_param = self._is_var_param(p)
      is_opt = isinstance(p.param_type, OptionalTypeNode)
      # Optional parameters with non-none defaults use `_SP_UNSET` to
      # distinguish omitted arguments from an explicit `none` (`nil`).
      if is_opt:
        if (
          not is_var_param
          and isinstance(p.default_expr, LiteralNode)
          and p.default_expr.lit_type == "none"
        ):
          continue
        cond = (
          f"_n_args < {idx + 1} or {pname} == _SP_RT._SP_UNSET"
          if use_varargs
          else (
            f"{pname} == nil or {pname} == _SP_RT._SP_UNSET"
            if is_var_param
            else f"{pname} == _SP_RT._SP_UNSET"
          )
        )
      elif use_varargs or is_var_param:
        cond = f"{pname} == nil or {pname} == _SP_RT._SP_UNSET"
      else:
        cond = f"{pname} == nil"

      if self._contains_liftable_expr(p.default_expr, include_moves=True):
        self.newline()
        self.emit(f"if {cond} then")
        self.indent()
        self._lift_match_expressions(p.default_expr)
        self.newline()
        if is_var_param:
          self.emit(f"{pname} = {{")
          self._emit_nested_opt_wrapped_lua(p.default_expr, p.param_type)
          self.emit("}")
        else:
          self.emit(f"{pname} = ")
          self._emit_nested_opt_wrapped_lua(p.default_expr, p.param_type)
        self.dedent()
        self.newline()
        self.emit("end")
      else:
        self.newline()
        with self.scoped_buffer() as buf:
          self._emit_nested_opt_wrapped_lua(p.default_expr, p.param_type)
          default_code = buf.get_output()
        if is_var_param:
          self.emit(f"if {cond} then {pname} = {{{default_code}}} end")
        else:
          self.emit(f"if {cond} then {pname} = {default_code} end")

  def _visit_ImplMemberNode_for_struct(
    self, node: ImplMemberNode, struct_name: str
  ) -> None:
    func = node.func_decl
    is_test_func = any(a.name == "test" for a in func.annotations)
    if is_test_func and not self.test_mode:
      return

    m_struct = self._lua_mod_sym(struct_name)
    func_name = (
      "_init_sapphire"
      if func.name == "__init__"
      else self._mangle_name(func.name)
    )
    export_ann = next(
      (a for a in func.annotations if a.name == "export"),
      None,
    )
    non_self_params = [p for p in func.parameters if p.name != "self"]
    has_opt_default = self._has_optional_default_param(non_self_params)
    use_varargs = has_opt_default and export_ann is not None
    params = [self._mangle_name(p.name) for p in non_self_params]
    sig_params = "..." if use_varargs else ", ".join(params)

    self.newline()
    if node.modifier == "static":
      self.emit(f"function {m_struct}.{func_name}({sig_params})")
    else:
      self.emit(f"function {m_struct}:{func_name}({sig_params})")

    self.indent()
    prev_plain = self._plain_local_containers
    prev_ret_types = self._current_return_types
    prev_hoistable = self._hoistable_const_literals
    self._plain_local_containers = set()
    self._current_return_types = list(func.return_types or [])
    self._in_function_depth += 1
    self._hoistable_const_literals = self._compute_hoistable_const_literals(
      func.body
    )
    try:
      self._emit_default_params(
        non_self_params, has_opt_default, use_varargs=use_varargs
      )
      unboxed_names = self._get_method_unboxed_var_param_names(
        node, struct_name
      )
      # Exported methods are called directly from host Lua without box tables;
      # non-reassigned container `var` params also stay unboxed for LuaJIT perf.
      boxed_params = (
        []
        if export_ann
        else [
          p
          for p in non_self_params
          if not (self._is_var_param(p) and p.name in unboxed_names)
        ]
      )
      with self.bind_var_param_boxes(boxed_params, "[1]"):
        self._register_consuming_param_destructibles(func.parameters, func.body)
        self._emit_impl_member_body(node, func, struct_name, params)
    finally:
      self._in_function_depth -= 1
      self._plain_local_containers = prev_plain
      self._current_return_types = prev_ret_types
      self._hoistable_const_literals = prev_hoistable
    self.dedent()
    self.newline()
    self.emit("end")
    if export_ann and export_ann.arg:
      alias_name = self._mangle_name(export_ann.arg)
      if alias_name != func_name:
        self.newline()
        self.emit(f"{m_struct}.{alias_name} = {m_struct}.{func_name}")
    self.newline()

  def _resolve_lua_base_init_meta(
    self, raw_parent: str, bi_res: Any
  ) -> tuple[list[Any], list[Any], set[int], set[int]]:
    """Collects parent `__init__` params, types, defaults, and var slots."""
    from sapphire.semantics.types import StructType

    p_members = self.struct_methods.get(raw_parent, [])
    p_init = next(
      (m for m in p_members if m.func_decl.name == "__init__"), None
    )
    p_init_params = (
      [p for p in p_init.func_decl.parameters if p.name != "self"]
      if p_init
      else []
    )
    p_param_types: list[Any] = [p.param_type for p in p_init_params]
    # Fall back to SemanticContext for imported parent structs whose AST
    # `__init__` declaration is not present in the current module.
    if not p_param_types and self.semantic_context is not None:
      p_st = self.semantic_context.symbol_table.lookup_type(raw_parent)
      if isinstance(p_st, StructType):
        p_im = p_st.methods.get("__init__")
        if p_im is not None:
          sig = p_im.method_type
          if sig.has_self and sig.param_names and sig.param_names[0] == "self":
            p_param_types = list(sig.param_types[1:])
          else:
            p_param_types = list(sig.param_types)
    p_opt_def_slots = {
      i for i, p in enumerate(p_init_params) if self._is_opt_non_none_default(p)
    }
    var_slots: set[int] = (
      set(bi_res.var_param_slots)
      if bi_res is not None and bi_res.var_param_slots
      else {i for i, p in enumerate(p_init_params) if self._is_var_param(p)}
    )
    return p_init_params, p_param_types, p_opt_def_slots, var_slots

  def _prepare_lua_base_var_slots(
    self,
    slot_exprs: dict[int, ASTNode],
    var_slots: set[int],
    omitted_slots: set[int],
  ) -> tuple[dict[int, str], list[tuple[Any, ...]]]:
    """Boxes mutable `var` base-initializer arguments into 1-element tables."""
    from sapphire.parser.ast import IndexExprNode, MemberAccessNode

    # Lua passes locals by value, so mutable `var` args are wrapped in
    # 1-element tables (`{val}`) and written back after the call unless the
    # caller already holds an active box for that parameter.
    boxes: dict[int, str] = {}
    wbs: list[tuple[Any, ...]] = []
    for s_idx in sorted(var_slots):
      if s_idx in omitted_slots or s_idx not in slot_exprs:
        continue
      expr = slot_exprs[s_idx]
      if (
        isinstance(expr, IdentifierNode)
        and expr.name in self._var_param_boxes
      ):
        boxes[s_idx] = self._var_param_boxes[expr.name]
      elif isinstance(expr, IdentifierNode):
        box = self._next_temp_name("_vb")
        t_name = self._resolve_var_name(expr.name)
        self.newline()
        self.emit(f"local {box} = {{{t_name}}}")
        boxes[s_idx] = box
        wbs.append(("ident", expr, t_name, box))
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
        boxes[s_idx] = box
        wbs.append(("member", obj_tmp, member, box, init_tmp))
      elif isinstance(expr, IndexExprNode):
        boxes[s_idx], wb = self._box_lua_base_index_var(expr)
        wbs.append(wb)
      else:
        box = self._next_temp_name("_vb")
        self.newline()
        self.emit(f"local {box} = {{")
        self.visit(expr)
        self.emit("}")
        boxes[s_idx] = box
    return boxes, wbs

  def _box_lua_base_index_var(
    self, expr: Any
  ) -> tuple[str, tuple[Any, ...]]:
    """Boxes an indexed container element for a Lua base-init `var` arg."""
    c_tmp = self._next_temp_name("_vc")
    i_tmp = self._next_temp_name("_vi")
    self.newline()
    self.emit(f"local {c_tmp} = ")
    self.visit(expr.array)
    self.newline()
    self.emit(f"local {i_tmp} = ")
    self.visit(expr.index)
    is_map = self._is_map_expr(expr.array)
    is_non_opt = not is_map and self._is_non_opt_array_expr(expr.array)
    getter = (
      "_SP_RT._sapphire_map_at"
      if is_map
      else (
        "_SP_RT._sapphire_array_at_val"
        if is_non_opt
        else "_SP_RT._sapphire_array_at"
      )
    )
    setter = (
      "_SP_RT._sapphire_map_set"
      if is_map
      else (
        "_SP_RT._sapphire_array_set_val"
        if is_non_opt
        else "_SP_RT._sapphire_array_set"
      )
    )
    init_tmp = self._next_temp_name("_vinit")
    self.newline()
    self.emit(f"local {init_tmp} = {getter}({c_tmp}, {i_tmp})")
    box = self._next_temp_name("_vb")
    self.newline()
    self.emit(f"local {box} = {{{init_tmp}}}")
    return box, ("index", setter, c_tmp, i_tmp, box, init_tmp)

  def _emit_lua_base_var_wbs(self, wbs: list[tuple[Any, ...]]) -> None:
    """Writes back mutated `var` boxes after a Lua base-initializer call."""
    for wb in wbs:
      kind = wb[0]
      if kind == "ident":
        _, expr, t_name, box = wb
        self.newline()
        self.emit(f"{t_name} = {box}[1]")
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

  def _capture_lua_base_arg(
    self, expr: ASTNode, slot_idx: int, param_types: list[Any]
  ) -> str:
    """Renders a base-initializer argument with nested-optional wrapping."""
    p_t = param_types[slot_idx] if slot_idx < len(param_types) else None
    with self.scoped_buffer() as buf:
      self._emit_nested_opt_wrapped_lua(expr, p_t)
      return buf.get_output()

  def _emit_resolved_lua_base_init(
    self,
    base_init: Any,
    parent_name: str,
    bi_res: Any,
    p_param_types: list[Any],
    p_opt_def_slots: set[int],
    var_slots: set[int],
  ) -> None:
    """Emits a resolved `: Base(...)` call with optional eval-order temps."""
    resolved = bi_res.resolved_arguments
    omitted_slots = bi_res.omitted_arg_slots
    total_base_slots = max(
      len(resolved), (max(p_opt_def_slots) + 1) if p_opt_def_slots else 0
    )
    slot_exprs = {
      idx: expr for idx, expr in enumerate(resolved) if idx not in omitted_slots
    }
    for s_idx, expr in slot_exprs.items():
      if s_idx not in var_slots:
        self._lift_match_expressions(expr)
    var_boxes, var_wbs = self._prepare_lua_base_var_slots(
      slot_exprs, var_slots, omitted_slots
    )
    # Materialize source-order temps when reordered named args have side
    # effects so Lua evaluates left-to-right before calling `_init_sapphire`.
    if bi_res.requires_eval_order_temps:
      temp_binds: list[str] = []
      for arg_idx, arg in enumerate(base_init.arguments):
        slot = (
          bi_res.eval_order_slots[arg_idx]
          if arg_idx < len(bi_res.eval_order_slots)
          else arg_idx
        )
        val = (
          var_boxes[slot]
          if slot in var_boxes
          else self._capture_lua_base_arg(arg.expr, slot, p_param_types)
        )
        temp_binds.append(f"local _a{arg_idx} = {val}")
      slot_to_temp = {
        slot: f"_a{arg_idx}"
        for arg_idx, slot in enumerate(bi_res.eval_order_slots)
      }
      call_args = [
        "self",
        *[
          slot_to_temp[i]
          if i in slot_to_temp
          else ("_SP_RT._SP_UNSET" if i in p_opt_def_slots else "nil")
          for i in range(total_base_slots)
        ],
      ]
      self.newline()
      self.emit(
        f"do {'; '.join(temp_binds)}; "
        f"{parent_name}._init_sapphire({', '.join(call_args)}) end"
      )
    else:
      args_strs = ["self"]
      for idx in range(total_base_slots):
        if idx in var_boxes:
          args_strs.append(var_boxes[idx])
        elif idx < len(resolved) and not (
          idx in omitted_slots and idx in p_opt_def_slots
        ):
          args_strs.append(
            self._capture_lua_base_arg(resolved[idx], idx, p_param_types)
          )
        elif idx in p_opt_def_slots:
          args_strs.append("_SP_RT._SP_UNSET")
        else:
          args_strs.append("nil")
      self.newline()
      self.emit(f"{parent_name}._init_sapphire({', '.join(args_strs)})")
    self._emit_lua_base_var_wbs(var_wbs)

  def _emit_base_initializers(self, func: FuncDeclNode) -> None:
    """Emits `: Base(...)` initializer calls with `var` parameter boxing,
    post-call lvalue writebacks, and nested-optional wrapping.
    """
    for base_init in func.base_initializers:
      assert isinstance(base_init.callee, IdentifierNode)
      raw_parent = base_init.callee.name
      parent_name = self._mangle_dotted(raw_parent)
      bi_res = self.get_call_resolution(base_init)
      p_init_params, p_param_types, p_opt_def_slots, var_slots = (
        self._resolve_lua_base_init_meta(raw_parent, bi_res)
      )
      if bi_res is not None and bi_res.resolved_arguments is not None:
        self._emit_resolved_lua_base_init(
          base_init,
          parent_name,
          bi_res,
          p_param_types,
          p_opt_def_slots,
          var_slots,
        )
        continue

      param_names = [p.name for p in p_init_params]
      slot_exprs_fb: dict[int, ASTNode] = {}
      for idx, arg in enumerate(base_init.arguments):
        if param_names and arg.name and arg.name in param_names:
          slot_exprs_fb[param_names.index(arg.name)] = arg.expr
        elif not param_names or idx < len(param_names):
          slot_exprs_fb[idx] = arg.expr
      var_boxes, var_wbs = self._prepare_lua_base_var_slots(
        slot_exprs_fb, var_slots, set()
      )
      slot_count = len(param_names) if param_names else len(base_init.arguments)
      args_strs = ["self"]
      for idx in range(slot_count):
        if idx in var_boxes:
          args_strs.append(var_boxes[idx])
        elif idx in slot_exprs_fb:
          args_strs.append(
            self._capture_lua_base_arg(slot_exprs_fb[idx], idx, p_param_types)
          )
        elif idx in p_opt_def_slots:
          args_strs.append("_SP_RT._SP_UNSET")
        else:
          args_strs.append("nil")
      self.newline()
      self.emit(f"{parent_name}._init_sapphire({', '.join(args_strs)})")
      self._emit_lua_base_var_wbs(var_wbs)
