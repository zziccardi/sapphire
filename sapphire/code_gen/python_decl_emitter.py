"""Struct, impl-member, and base-initializer codegen for PythonTranspiler.

Extracted from `sapphire/code_gen/python_transpiler.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, override

from sapphire.code_gen.base_transpiler import (
  get_default_value_for_type_node,
)
from sapphire.parser.ast import (
  CallNode,
  FuncDeclNode,
  IdentifierNode,
  IndexExprNode,
  MemberAccessNode,
  ProgramNode,
  StructDeclNode,
  StructFieldNode,
)

if TYPE_CHECKING:
  from sapphire.code_gen.python_transpiler import (
    PythonTranspiler as _PythonTranspilerBase,
  )
else:
  _PythonTranspilerBase = object


class PythonDeclMixin(_PythonTranspilerBase):
  """Emits Python classes for structs, constructors, and impl members."""

  def _compute_slotted_structs(self, program: ProgramNode) -> None:
    """Determines which Python structs safely emit `__slots__`."""
    self._slotted_structs: set[str] = set()
    self._struct_slot_names: dict[str, set[str]] = {}
    decls = [
      d
      for d in program.declarations
      if isinstance(d, StructDeclNode) and not d.type_params
    ]
    changed = True
    while changed:
      changed = False
      for decl in decls:
        if decl.name in self._slotted_structs:
          continue
        if decl.is_prototype or decl.name in self._multi_parent_bases:
          continue
        traits = self.struct_traits.get(decl.name, set())
        if any("TestCase" in t for t in traits):
          continue
        p_names = decl.parent_names or []
        if len(p_names) > 1:
          continue
        if len(p_names) == 1 and p_names[0] not in self._slotted_structs:
          continue
        ancestor_slots = (
          set(self._struct_slot_names[p_names[0]]) if p_names else set()
        )
        own_slots = {
          self._mangle_name(f.name) for f in decl.fields if not f.is_static
        }
        if decl.name in self.structs_with_destructor:
          own_slots.add("_sapphire_disposed_")
          if decl.name in self._diamond_destructible_structs:
            own_slots.add("_sapphire_destroyed_classes_")
        self._slotted_structs.add(decl.name)
        self._struct_slot_names[decl.name] = ancestor_slots | own_slots
        changed = True

  def _resolve_base_init_signature(
    self, base_init: CallNode
  ) -> tuple[set[int], list[Any], list[str]]:
    """Returns `(var_param_slots, param_types, param_names)` for a `: Base(...)`
    initializer call.
    """
    from sapphire.semantics.types import FunctionType, StructType

    assert isinstance(base_init.callee, IdentifierNode)
    parent_name = base_init.callee.name
    call_res = self.get_call_resolution(base_init)
    var_slots: set[int] = (
      set(call_res.var_param_slots)
      if call_res and call_res.var_param_slots
      else set()
    )
    param_types: list[Any] = []
    param_names: list[str] = []

    if self.semantic_context is not None:
      parent_type = self.semantic_context.symbol_table.lookup_type(parent_name)
      if isinstance(parent_type, StructType):
        init_method = parent_type.methods.get("__init__")
        if init_method and isinstance(init_method.method_type, FunctionType):
          sig = init_method.method_type
          param_types = list(sig.param_types)
          param_names = list(sig.param_names or [])
          if sig.has_self:
            param_types = param_types[1:]
            param_names = param_names[1:] if param_names else []
          if not var_slots and sig.param_mutabilities:
            muts = (
              sig.param_mutabilities[1:]
              if sig.has_self
              else sig.param_mutabilities
            )
            for idx, is_mut in enumerate(muts):
              if is_mut:
                var_slots.add(idx)

    if not param_names:
      for m in self.struct_methods.get(parent_name, []):
        if m.func_decl.name == "__init__":
          init_ps = [p for p in m.func_decl.parameters if p.name != "self"]
          param_names = [p.name for p in init_ps]
          if not param_types:
            param_types = [
              self.get_inferred_type(p.param_type) or p.param_type
              for p in init_ps
            ]
          if not var_slots:
            for idx, p in enumerate(init_ps):
              if self._is_var_param(p):
                var_slots.add(idx)
          break

    return var_slots, param_types, param_names

  def _emit_var_box_temp(self, init_expr_code: str) -> str:
    """Emits `_vbN = [<init_expr_code>]` and returns the box variable name."""
    box = self._next_temp_name("_vb")
    self.newline()
    self.emit(f"{box} = [{init_expr_code}]")
    return box

  def _box_base_init_var_arg(
    self,
    expr: Any,
    p_t: Any,
    writebacks: list[tuple[Any, ...]],
  ) -> str:
    """Emits var-boxing setup for a `: Base(...)` `var` arg and returns box."""
    from sapphire.semantics.types import (
      ArrayType,
      OptionalType,
      RefType,
      SharedRefType,
    )

    if isinstance(expr, MemberAccessNode):
      self._lift_match_expressions(expr.receiver)
    elif isinstance(expr, IndexExprNode):
      self._lift_match_expressions(expr.array)
      self._lift_match_expressions(expr.index)
    elif not isinstance(expr, IdentifierNode):
      self._lift_match_expressions(expr)

    # Forward already-boxed `var` parameters directly to preserve aliasing;
    # otherwise wrap the lvalue in a 1-element list and schedule a writeback.
    if isinstance(expr, IdentifierNode) and expr.name in self._var_param_boxes:
      return self._var_param_boxes[expr.name]
    if isinstance(expr, IdentifierNode):
      target_name = self._resolve_var_name(expr.name)
      box = self._emit_var_box_temp(target_name)
      writebacks.append(("ident", expr, target_name, box))
      return box
    if isinstance(expr, MemberAccessNode):
      obj_tmp = self._next_temp_name("_vobj")
      self.newline()
      self.emit(f"{obj_tmp} = ")
      self.visit(expr.receiver)
      member = self._mangle_name(expr.member)
      init_tmp = self._next_temp_name("_vinit")
      self.newline()
      self.emit(f"{init_tmp} = {obj_tmp}.{member}")
      box = self._emit_var_box_temp(init_tmp)
      writebacks.append(("member", obj_tmp, member, box, init_tmp))
      return box
    if isinstance(expr, IndexExprNode):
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
      box = self._emit_var_box_temp(init_tmp)
      writebacks.append(("index", c_tmp, i_tmp, box, init_tmp))
      return box
    box = self._next_temp_name("_vb")
    self.newline()
    self.emit(f"{box} = [")
    self._emit_nested_opt_wrapped_py(expr, p_t)
    self.emit("]")
    return box

  def _emit_base_init_writebacks(
    self, writebacks: list[tuple[Any, ...]]
  ) -> None:
    """Emits post-call writebacks for boxed `: Base(...)` `var` arguments."""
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

  def _emit_base_initializers(self, base_initializers: list[CallNode]) -> None:
    """Emits `: Base(...)` initializer calls with proper `var` boxing/forwarding
    and nested-optional wrapping.
    """
    for base_init in base_initializers:
      assert isinstance(base_init.callee, IdentifierNode)
      base_name = self._mangle_dotted(base_init.callee.name)
      var_slots, param_types, param_names = self._resolve_base_init_signature(
        base_init
      )
      arg_slots = [
        param_names.index(arg.name)
        if arg.name and param_names and arg.name in param_names
        else idx
        for idx, arg in enumerate(base_init.arguments)
      ]
      # Hoist non-trivial args appearing before any `var`/liftable arg so
      # left-to-right Sapphire evaluation order is preserved.
      last_special = max(
        (
          idx
          for idx, (arg, p_idx) in enumerate(
            zip(base_init.arguments, arg_slots, strict=False)
          )
          if p_idx in var_slots or self._contains_liftable_expr(arg.expr)
        ),
        default=-1,
      )

      var_boxes: dict[int, str] = {}
      writebacks: list[tuple[Any, ...]] = []
      for idx, (arg, p_idx) in enumerate(
        zip(base_init.arguments, arg_slots, strict=False)
      ):
        expr = arg.expr
        if p_idx in var_slots:
          p_t = param_types[p_idx] if p_idx < len(param_types) else None
          var_boxes[idx] = self._box_base_init_var_arg(expr, p_t, writebacks)
        else:
          self._lift_match_expressions(expr)
          if idx < last_special and not self._is_eval_order_trivial(expr):
            self._hoist_expr_to_temp(expr)

      self.newline()
      self.emit(f"{base_name}._init_sapphire(self")
      for idx, (arg, p_idx) in enumerate(
        zip(base_init.arguments, arg_slots, strict=False)
      ):
        self.emit(", ")
        if arg.name:
          self.emit(f"{self._mangle_name(arg.name)}=")
        if idx in var_boxes:
          self.emit(var_boxes[idx])
        else:
          p_t = param_types[p_idx] if p_idx < len(param_types) else None
          self._emit_nested_opt_wrapped_py(arg.expr, p_t)
      self.emit(")")

      self._emit_base_init_writebacks(writebacks)
      self._drain_pending_null_vars("None")

  def _emit_struct_field_default_assign(
    self,
    m_f: str,
    d_expr: Any,
    *,
    guard_unset: bool = False,
    f_type: Any = None,
  ) -> None:
    """Emits `self.<m_f> = <d_expr>`, lifting match/clone/var-call defaults."""
    needs_lift = self._contains_liftable_expr(d_expr)
    if guard_unset:
      if not needs_lift:
        val_s = self._format_const_field_default(d_expr, f_type)
        self.newline()
        self.emit(f"self.{m_f} = {val_s} if {m_f} is _SP_UNSET else {m_f}")
        return
      self.newline()
      self.emit(f"if {m_f} is _SP_UNSET:")
      self.indent()
      with self.scoped_branch_state():
        self._lift_match_expressions(d_expr)
        val_s = self._format_const_field_default(d_expr, f_type)
        self.newline()
        self.emit(f"self.{m_f} = {val_s}")
      self.dedent()
      self.newline()
      self.emit("else:")
      self.indent()
      self.newline()
      self.emit(f"self.{m_f} = {m_f}")
      self.dedent()
      return
    if needs_lift:
      self._lift_match_expressions(d_expr)
    val_s = self._format_const_field_default(d_expr, f_type)
    self.newline()
    self.emit(f"self.{m_f} = {val_s}")

  def _emit_struct_init_body(
    self,
    node: StructDeclNode,
    func: FuncDeclNode,
    flat_fields: list[StructFieldNode],
    all_parents_local: bool,
    instance_fields: list[StructFieldNode],
  ) -> None:
    """Emits an inlined `__init__` method directly on the Python class."""
    is_proto = node.is_prototype
    init_params = [p for p in func.parameters if p.name != "self"]
    params = ["self"] + [self._format_param(p) for p in init_params]
    raw_params = ["self"] + [self._mangle_name(p.name) for p in init_params]
    param_raw_names = {"self"} | {p.name for p in init_params}

    prev_scopes = self._lexical_scopes
    prev_id_map = self._identifier_map
    prev_var_boxes = self._var_param_boxes
    prev_func_globals = self._current_func_globals
    prev_loop_vars = self._loop_vars_stack
    prev_plain = self._plain_local_containers
    prev_ret_types = self._current_return_types
    assigned_globals = self._find_assigned_globals(
      [func.base_initializers, func.body], local_params=set(raw_params)
    )
    self._lexical_scopes = [set(param_raw_names)]
    self._setup_py_func_params(init_params, func.body)
    self._current_func_globals = set(assigned_globals)
    self._loop_vars_stack = []
    self._plain_local_containers = set()
    self._current_return_types = []
    self._in_function_depth += 1
    try:
      self.emit(f"def __init__({', '.join(params)}):")
      self.indent()
      if assigned_globals:
        self.newline()
        self.emit(f"global {', '.join(sorted(assigned_globals))}")
      if is_proto:
        self.newline()
        self.emit("self.__dict__['__proto__'] = None")
      if node.name in self.structs_with_destructor:
        self.newline()
        self.emit("self._sapphire_disposed_ = False")
      if all_parents_local:
        for f in flat_fields:
          d_expr = f.default_expr or get_default_value_for_type_node(
            f.field_type
          )
          if d_expr:
            self._emit_struct_field_default_assign(
              self._mangle_name(f.name), d_expr
            )
      else:
        for p in node.parent_names or []:
          p_m = self._mangle_dotted(p)
          self.newline()
          self.emit(
            f"{p_m}._init_fields(self) if "
            f"_sp_builtins.hasattr({p_m}, '_init_fields') "
            f"else {p_m}.__init__(self)"
          )
        for f in instance_fields:
          d_expr = f.default_expr or get_default_value_for_type_node(
            f.field_type
          )
          if d_expr:
            self._emit_struct_field_default_assign(
              self._mangle_name(f.name), d_expr
            )
      self._emit_deferred_default_inits(func.parameters)
      if func.base_initializers:
        self._emit_base_initializers(func.base_initializers)
      self.visit(func.body)
      self.dedent()
    finally:
      self._in_function_depth -= 1
      self._lexical_scopes = prev_scopes
      self._identifier_map = prev_id_map
      self._var_param_boxes = prev_var_boxes
      self._current_func_globals = prev_func_globals
      self._loop_vars_stack = prev_loop_vars
      self._plain_local_containers = prev_plain
      self._current_return_types = prev_ret_types

  def _emit_struct_slots(
    self,
    node: StructDeclNode,
    raw_parents: list[str],
    instance_fields: list[Any],
  ) -> None:
    """Emits `__slots__` for eligible Python value structs."""
    if node.name not in self._slotted_structs:
      return
    # Omit slots already declared by a single local parent to avoid redundant
    # descriptors and keep Python's fixed-slot memory layout compact.
    ancestor_slots = (
      self._struct_slot_names.get(raw_parents[0], set())
      if len(raw_parents) == 1
      else set()
    )
    slot_list = [
      self._mangle_name(f.name)
      for f in instance_fields
      if self._mangle_name(f.name) not in ancestor_slots
    ]
    if node.name in self.structs_with_destructor:
      # Diamond destructible hierarchies track visited base classes per
      # instance so shared ancestors are torn down exactly once.
      ra_slots = (
        ("_sapphire_disposed_", "_sapphire_destroyed_classes_")
        if node.name in self._diamond_destructible_structs
        else ("_sapphire_disposed_",)
      )
      for ra_slot in ra_slots:
        if ra_slot not in ancestor_slots and ra_slot not in slot_list:
          slot_list.append(ra_slot)
    self.newline()
    if len(slot_list) == 1:
      self.emit(f"__slots__ = ('{slot_list[0]}',)")
    else:
      slots_str = ", ".join(f"'{s}'" for s in slot_list)
      self.emit(f"__slots__ = ({slots_str})")

  def _emit_struct_custom_init_wrapper(
    self,
    node: StructDeclNode,
    func: Any,
    raw_parents: list[str],
    flat_fields: list[Any],
    all_parents_local: bool,
    instance_fields: list[Any],
  ) -> None:
    """Emits `__init__` + `_init_fields` wrapper calling `_init_sapphire`."""
    init_params = [p for p in func.parameters if p.name != "self"]
    sig_params = ["self"] + [self._format_param(p) for p in init_params]
    raw_arg_names = [self._mangle_name(p.name) for p in init_params]
    self.emit(f"def __init__({', '.join(sig_params)}):")
    self.indent()
    if node.is_prototype:
      self.newline()
      self.emit("self.__dict__['__proto__'] = None")
    if node.name in self.structs_with_destructor:
      self.newline()
      self.emit("self._sapphire_disposed_ = False")
    if all_parents_local:
      for f in flat_fields:
        d_expr = f.default_expr or get_default_value_for_type_node(f.field_type)
        if d_expr:
          self._emit_struct_field_default_assign(
            self._mangle_name(f.name), d_expr
          )
    else:
      for p in raw_parents:
        p_m = self._mangle_dotted(p)
        self.newline()
        self.emit(
          f"{p_m}._init_fields(self) if "
          f"_sp_builtins.hasattr({p_m}, '_init_fields') "
          f"else {p_m}.__init__(self)"
        )
      for f in instance_fields:
        d_expr = f.default_expr or get_default_value_for_type_node(f.field_type)
        if d_expr:
          self._emit_struct_field_default_assign(
            self._mangle_name(f.name), d_expr
          )
    self.newline()
    self.emit(f"self._init_sapphire({', '.join(raw_arg_names)})")
    self.dedent()

    self.newline()
    self.emit("def _init_fields(self):")
    self.indent()
    emitted_if = False
    for p in raw_parents:
      p_m = self._mangle_dotted(p)
      self.newline()
      self.emit(
        f"{p_m}._init_fields(self) if "
        f"_sp_builtins.hasattr({p_m}, '_init_fields') "
        f"else {p_m}.__init__(self)"
      )
      emitted_if = True
    for f in instance_fields:
      d_expr = f.default_expr or get_default_value_for_type_node(f.field_type)
      if d_expr:
        self._emit_struct_field_default_assign(
          self._mangle_name(f.name), d_expr
        )
        emitted_if = True
    if not emitted_if:
      self.newline()
      self.emit("pass")
    self.dedent()

  def _emit_struct_default_init_local(
    self, node: StructDeclNode, flat_fields: list[Any]
  ) -> None:
    """Emits synthesized `__init__` when all parent fields are known locally."""
    sig_parts = ["self"]
    deferred_defaults: dict[str, Any] = {}
    for f in flat_fields:
      m_f = self._mangle_name(f.name)
      part, deferred = self._field_sig_default(m_f, f)
      sig_parts.append(part)
      if deferred is not None:
        deferred_defaults[m_f] = deferred
    self.emit(f"def __init__({', '.join(sig_parts)}):")
    self.indent()
    emitted_body = False
    if node.is_prototype:
      self.newline()
      self.emit("self.__dict__['__proto__'] = None")
      emitted_body = True
    if node.name in self.structs_with_destructor:
      self.newline()
      self.emit("self._sapphire_disposed_ = False")
      emitted_body = True
    for f in flat_fields:
      m_f = self._mangle_name(f.name)
      if m_f in deferred_defaults:
        d_e, d_ft = deferred_defaults[m_f]
        self._emit_struct_field_default_assign(
          m_f, d_e, guard_unset=True, f_type=d_ft
        )
      else:
        self.newline()
        self.emit(f"self.{m_f} = {m_f}")
      emitted_body = True
    if not emitted_body:
      self.newline()
      self.emit("pass")
    self.dedent()

  def _emit_struct_default_init_external(
    self,
    node: StructDeclNode,
    raw_parents: list[str],
    instance_fields: list[Any],
  ) -> None:
    """Emits synthesized `__init__` when one or more parents are imported."""
    from sapphire.semantics.types import StructType

    canonical_fields = self.get_canonical_fields(node)
    all_names: list[str] | None = None
    if canonical_fields is not None:
      all_names = [fn for fn, _ in canonical_fields]
    elif self.semantic_context is not None:
      struct_type = self.semantic_context.symbol_table.lookup_type(node.name)
      if isinstance(struct_type, StructType):
        all_names = list(struct_type.fields.keys())
    if all_names is None:
      self.emit("def __init__(self, *args, **kwargs):")
      self.indent()
      if node.is_prototype:
        self.newline()
        self.emit("self.__dict__['__proto__'] = None")
      for p in raw_parents:
        self.newline()
        self.emit(f"{self._mangle_dotted(p)}.__init__(self)")
      for f in instance_fields:
        d_expr = f.default_expr or get_default_value_for_type_node(f.field_type)
        if d_expr:
          self._emit_struct_field_default_assign(
            self._mangle_name(f.name), d_expr
          )
      self.newline()
      self.emit("for k, v in kwargs.items():")
      self.indent()
      self.newline()
      self.emit("_sp_builtins.setattr(self, k, v)")
      self.dedent()
      self.dedent()
      return

    own_map = {f.name: f for f in instance_fields}
    sig_parts = ["self"]
    for fn in all_names:
      m_f = self._mangle_name(fn)
      if fn in own_map:
        part, _ = self._field_sig_default(m_f, own_map[fn])
        sig_parts.append(part)
      else:
        sig_parts.append(f"{m_f}=_SP_UNSET")
    self.emit(f"def __init__({', '.join(sig_parts)}):")
    self.indent()
    if node.is_prototype:
      self.newline()
      self.emit("self.__dict__['__proto__'] = None")
    if node.name in self.structs_with_destructor:
      self.newline()
      self.emit("self._sapphire_disposed_ = False")
    for p in raw_parents:
      self.newline()
      self.emit(f"{self._mangle_dotted(p)}.__init__(self)")
    for fn in all_names:
      m_f = self._mangle_name(fn)
      if fn in own_map:
        f = own_map[fn]
        d_expr = f.default_expr or get_default_value_for_type_node(f.field_type)
        if d_expr is not None and not self._is_const_default_expr(d_expr):
          self._emit_struct_field_default_assign(m_f, d_expr, guard_unset=True)
        else:
          self.newline()
          self.emit(f"self.{m_f} = {m_f}")
      else:
        self.newline()
        self.emit(f"if {m_f} is not _SP_UNSET:")
        self.indent()
        self.newline()
        self.emit(f"self.{m_f} = {m_f}")
        self.dedent()
    self.dedent()

  @override
  def visit_StructDeclNode(self, node: StructDeclNode) -> None:
    is_proto = node.is_prototype
    traits = self.struct_traits.get(node.name, set())
    is_test_case = any(
      t == "TestCase" or t.endswith(".TestCase") for t in traits
    )
    test_base = f"{self.testing_alias}.TestCase"
    cls_name = self._mangle_name(node.name)

    raw_parents = list(node.parent_names or [])
    ext_ancestor_parents = [
      p for p in raw_parents if self._has_external_ancestor(p)
    ]
    # Defer secondary parents when multiple external ancestors exist so Python
    # does not raise a C3 MRO or incompatible-slot layout conflict at class
    # definition time; deferred parents are attached after class creation.
    defer_multi_parents: list[str] = []
    if len(raw_parents) > 1 and len(ext_ancestor_parents) >= 2:
      parents = [self._mangle_dotted(raw_parents[0])]
      defer_multi_parents = [self._mangle_dotted(p) for p in raw_parents[1:]]
    else:
      parents = [self._mangle_dotted(p) for p in raw_parents]

    if is_proto and not any(p in self.proto_structs for p in raw_parents):
      parents.append("SapphireObject")
    if is_test_case and test_base not in parents:
      parents.append(test_base)
    parent_class = (
      ", ".join(parents)
      if parents
      else ("SapphireObject" if is_proto else "_sp_builtins.object")
    )

    self.newline()
    self.emit(f"class {cls_name}({parent_class}):")
    self.indent()

    methods = self.struct_methods.get(node.name, [])
    init_member = next(
      (m for m in methods if m.func_decl.name == "__init__"), None
    )
    static_fields = [f for f in node.fields if f.is_static]
    instance_fields = [f for f in node.fields if not f.is_static]

    self._emit_struct_slots(node, raw_parents, instance_fields)

    for f in static_fields:
      if f.default_expr is not None:
        if self._contains_liftable_expr(f.default_expr):
          self._lift_match_expressions(f.default_expr)
        self.newline()
        default_code = self.capture_expr(f.default_expr)
        self.emit(f"{self._mangle_name(f.name)} = {default_code}")

    flat_fields, all_parents_local = self._get_flattened_struct_fields(node)
    # Inline `__init__` directly for non-exported leaf structs with constant
    # defaults to skip an extra `_init_sapphire` call frame on every allocation.
    needs_init_sapphire = init_member is not None and (
      node.name in self._local_parent_names
      or node.name in self._exported_symbols
      or not all(
        f.default_expr is None or self._is_const_default_expr(f.default_expr)
        for f in flat_fields
      )
    )
    inlined_init = init_member is not None and not needs_init_sapphire

    self.newline()
    if init_member is not None:
      if inlined_init:
        self._emit_struct_init_body(
          node,
          init_member.func_decl,
          flat_fields,
          all_parents_local,
          instance_fields,
        )
      else:
        self._emit_struct_custom_init_wrapper(
          node,
          init_member.func_decl,
          raw_parents,
          flat_fields,
          all_parents_local,
          instance_fields,
        )
    elif all_parents_local:
      self._emit_struct_default_init_local(node, flat_fields)
    else:
      self._emit_struct_default_init_external(
        node, raw_parents, instance_fields
      )

    self._emit_struct_helpers(node, cls_name, flat_fields, all_parents_local)

    has_explicit_del = any(m.func_decl.name == "__del__" for m in methods)
    destructible_parents = [
      p for p in raw_parents if p in self.structs_with_destructor
    ]
    needs_synth_del = (
      not is_proto
      and not has_explicit_del
      and node.name in self.structs_with_destructor
      and bool(
        self.struct_destructible_fields.get(node.name)
        or len(destructible_parents) > 1
      )
    )

    old_struct_name = self._current_struct_name
    self._current_struct_name = node.name
    try:
      emit_methods = [
        m
        for m in methods
        if not (inlined_init and m.func_decl.name == "__init__")
      ]
      for m in emit_methods:
        self.visit(m)
      if needs_synth_del:
        self.newline()
        self.emit("def _sapphire_destroy(self):")
        self.indent()
        if node.name in self._diamond_destructible_structs:
          self._emit_py_diamond_del_guard(cls_name)
        self._emit_struct_auto_teardown(node.name, call_parents=True)
        self._emit_py_mark_disposed(node.name, cls_name)
        self.dedent()
    finally:
      self._current_struct_name = old_struct_name

    self.dedent()
    if defer_multi_parents:
      self.newline()
      self.emit(
        f"_inherit_multi_py({cls_name}, {', '.join(defer_multi_parents)})"
      )
    self.newline()

