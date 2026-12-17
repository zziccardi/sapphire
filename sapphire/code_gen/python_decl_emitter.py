"""Struct, impl-member, and base-initializer codegen for PythonTranspiler.

Extracted from `sapphire/code_gen/python_transpiler.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, override

from sapphire.code_gen.base_transpiler import (
  get_default_value_for_type_node,
  is_coroutine_func,
)
from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  FuncDeclNode,
  IdentifierNode,
  ImplMemberNode,
  IndexExprNode,
  LambdaNode,
  MatchExprNode,
  MemberAccessNode,
  ProgramNode,
  ReturnNode,
  StructDeclNode,
  StructFieldNode,
  YieldNode,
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
              if getattr(p, "is_mutable", False):
                var_slots.add(idx)
          break

    return var_slots, param_types, param_names

  def _emit_base_initializers(self, base_initializers: list[CallNode]) -> None:
    """Emits `: Base(...)` initializer calls with proper `var` boxing/forwarding
    and nested-optional wrapping.
    """
    from sapphire.semantics.types import (
      ArrayType,
      OptionalType,
      RefType,
      SharedRefType,
    )

    for base_init in base_initializers:
      assert isinstance(base_init.callee, IdentifierNode)
      base_name = self._mangle_dotted(base_init.callee.name)
      var_slots, param_types, param_names = self._resolve_base_init_signature(
        base_init
      )
      arg_slots: list[int] = []
      for idx, arg in enumerate(base_init.arguments):
        p_idx = idx
        if arg.name and param_names and arg.name in param_names:
          p_idx = param_names.index(arg.name)
        arg_slots.append(p_idx)

      last_special = -1
      for idx, (arg, p_idx) in enumerate(
        zip(base_init.arguments, arg_slots, strict=False)
      ):
        if p_idx in var_slots or self._contains_liftable_expr(arg.expr):
          last_special = idx

      var_boxes: dict[int, str] = {}
      writebacks: list[tuple[Any, ...]] = []
      for idx, (arg, p_idx) in enumerate(
        zip(base_init.arguments, arg_slots, strict=False)
      ):
        expr = arg.expr
        if p_idx in var_slots:
          if isinstance(expr, MemberAccessNode):
            self._lift_match_expressions(expr.receiver)
          elif isinstance(expr, IndexExprNode):
            self._lift_match_expressions(expr.array)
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
      self._drain_pending_null_vars("None")

  def _emit_struct_field_default_assign(
    self, m_f: str, d_expr: Any, *, guard_unset: bool = False
  ) -> None:
    """Emits `self.<m_f> = <d_expr>`, lifting match/clone/var-call defaults."""
    needs_lift = self._contains_liftable_expr(d_expr)
    if guard_unset:
      if not needs_lift:
        self.newline()
        self.emit(
          f"self.{m_f} = {self.capture_expr(d_expr)} "
          f"if {m_f} is _SP_UNSET else {m_f}"
        )
        return
      self.newline()
      self.emit(f"if {m_f} is _SP_UNSET:")
      self.indent()
      with self.scoped_branch_state():
        self._lift_match_expressions(d_expr)
        self.newline()
        self.emit(f"self.{m_f} = {self.capture_expr(d_expr)}")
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
    self.newline()
    self.emit(f"self.{m_f} = {self.capture_expr(d_expr)}")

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
    self._identifier_map = {}
    self._var_param_boxes = {}
    for p in init_params:
      if getattr(p, "is_mutable", False):
        mangled_p = self._mangle_name(p.name)
        self._var_param_boxes[p.name] = mangled_p
        self._identifier_map[p.name] = f"{mangled_p}[0]"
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

  @override
  def visit_StructDeclNode(self, node: StructDeclNode) -> None:
    from sapphire.semantics.types import StructType

    is_proto = node.is_prototype
    traits = self.struct_traits.get(node.name, set())
    is_test_case = any("TestCase" in t for t in traits)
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

    if node.name in self._slotted_structs:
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
      func = init_member.func_decl
      if inlined_init:
        self._emit_struct_init_body(
          node, func, flat_fields, all_parents_local, instance_fields
        )
      else:
        init_params = [p for p in func.parameters if p.name != "self"]
        sig_params = ["self"] + [self._format_param(p) for p in init_params]
        raw_arg_names = [self._mangle_name(p.name) for p in init_params]
        self.emit(f"def __init__({', '.join(sig_params)}):")
        self.indent()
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
          for p in raw_parents:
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
          d_expr = f.default_expr or get_default_value_for_type_node(
            f.field_type
          )
          if d_expr:
            self._emit_struct_field_default_assign(
              self._mangle_name(f.name), d_expr
            )
            emitted_if = True
        if not emitted_if:
          self.newline()
          self.emit("pass")
        self.dedent()
    elif all_parents_local:
      sig_parts = ["self"]
      deferred_defaults: dict[str, Any] = {}
      for f in flat_fields:
        m_f = self._mangle_name(f.name)
        d_expr = f.default_expr or get_default_value_for_type_node(f.field_type)
        if d_expr is None:
          sig_parts.append(f"{m_f}=None")
        elif self._is_const_default_expr(d_expr):
          sig_parts.append(f"{m_f}={self.capture_expr(d_expr)}")
        else:
          sig_parts.append(f"{m_f}=_SP_UNSET")
          deferred_defaults[m_f] = d_expr
      self.emit(f"def __init__({', '.join(sig_parts)}):")
      self.indent()
      emitted_body = False
      if is_proto:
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
          self._emit_struct_field_default_assign(
            m_f, deferred_defaults[m_f], guard_unset=True
          )
        else:
          self.newline()
          self.emit(f"self.{m_f} = {m_f}")
        emitted_body = True
      if not emitted_body:
        self.newline()
        self.emit("pass")
      self.dedent()
    else:
      canonical_fields = self.get_canonical_fields(node)
      all_names: list[str] | None = None
      if canonical_fields is not None:
        all_names = [fn for fn, _ in canonical_fields]
      elif self.semantic_context is not None:
        struct_type = self.semantic_context.symbol_table.lookup_type(node.name)
        if isinstance(struct_type, StructType):
          all_names = list(struct_type.fields.keys())
      if all_names is not None:
        own_map = {f.name: f for f in instance_fields}
        sig_parts = ["self"]
        for fn in all_names:
          m_f = self._mangle_name(fn)
          if fn in own_map:
            f = own_map[fn]
            d_expr = f.default_expr or get_default_value_for_type_node(
              f.field_type
            )
            if d_expr is None:
              sig_parts.append(f"{m_f}=None")
            elif self._is_const_default_expr(d_expr):
              sig_parts.append(f"{m_f}={self.capture_expr(d_expr)}")
            else:
              sig_parts.append(f"{m_f}=_SP_UNSET")
          else:
            sig_parts.append(f"{m_f}=_SP_UNSET")
        self.emit(f"def __init__({', '.join(sig_parts)}):")
        self.indent()
        if is_proto:
          self.newline()
          self.emit("self.__dict__['__proto__'] = None")
        if node.name in self.structs_with_destructor:
          self.newline()
          self.emit("self._sapphire_disposed_ = False")
        for p in raw_parents:
          p_m = self._mangle_dotted(p)
          self.newline()
          self.emit(f"{p_m}.__init__(self)")
        for fn in all_names:
          m_f = self._mangle_name(fn)
          if fn in own_map:
            f = own_map[fn]
            d_expr = f.default_expr or get_default_value_for_type_node(
              f.field_type
            )
            if d_expr is not None and not self._is_const_default_expr(d_expr):
              self._emit_struct_field_default_assign(
                m_f, d_expr, guard_unset=True
              )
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
      else:
        self.emit("def __init__(self, *args, **kwargs):")
        self.indent()
        if is_proto:
          self.newline()
          self.emit("self.__dict__['__proto__'] = None")
        for p in raw_parents:
          p_m = self._mangle_dotted(p)
          self.newline()
          self.emit(f"{p_m}.__init__(self)")
        for f in instance_fields:
          d_expr = f.default_expr or get_default_value_for_type_node(
            f.field_type
          )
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

    if node.name in self._copyable_structs:
      self._emit_python_struct_copy_helper(node, cls_name, flat_fields)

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
      if not emit_methods and not needs_synth_del:
        pass
      else:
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

  def _emit_py_diamond_del_guard(self, cls_name: str) -> None:
    """Emits per-class destruction tracking for diamond-destructible structs."""
    self.newline()
    self.emit(
      "_sp_destroyed = _sp_builtins.getattr("
      "self, '_sapphire_destroyed_classes_', None)"
    )
    self.newline()
    self.emit("if _sp_destroyed is None:")
    self.indent()
    self.newline()
    self.emit("_sp_destroyed = _sp_builtins.set()")
    self.newline()
    self.emit("self._sapphire_destroyed_classes_ = _sp_destroyed")
    self.dedent()
    self.newline()
    self.emit(f"if '{cls_name}' in _sp_destroyed:")
    self.indent()
    self.newline()
    self.emit("return")
    self.dedent()
    self.newline()
    self.emit(f"_sp_destroyed.add('{cls_name}')")

  def _emit_py_mark_disposed(
    self, struct_name: str | None, cls_name: str
  ) -> None:
    """Marks the instance disposed at the end of `_sapphire_destroy`."""
    needs_type_check = bool(
      cls_name
      and struct_name
      and (
        struct_name in self._local_parent_names
        or struct_name in self._exported_symbols
      )
    )
    self.newline()
    if needs_type_check:
      self.emit(
        f"if _sp_builtins.type(self)._sapphire_destroy "
        f"is {cls_name}._sapphire_destroy:"
      )
      self.indent()
      self.newline()
      self.emit("self._sapphire_disposed_ = True")
      self.dedent()
    else:
      self.emit("self._sapphire_disposed_ = True")

  @classmethod
  def _body_has_coroutine_yield(cls, node: Any) -> bool:
    """Returns True if *node* contains a coroutine YieldNode (outside match)."""
    if node is None:
      return False
    if isinstance(node, YieldNode):
      return True
    if isinstance(node, (MatchExprNode, LambdaNode, FuncDeclNode)):
      return False
    if isinstance(node, list):
      return any(cls._body_has_coroutine_yield(item) for item in node)
    if isinstance(node, ASTNode):
      for k, v in node.iter_fields():
        if (
          not k.startswith("_")
          and isinstance(v, (ASTNode, list))
          and cls._body_has_coroutine_yield(v)
        ):
          return True
    return False

  @classmethod
  def _body_has_return(cls, node: Any) -> bool:
    """Returns True if *node* contains a ReturnNode (outside nested funcs)."""
    if node is None:
      return False
    if isinstance(node, ReturnNode):
      return True
    if isinstance(node, (LambdaNode, FuncDeclNode)):
      return False
    if isinstance(node, list):
      return any(cls._body_has_return(item) for item in node)
    if isinstance(node, ASTNode):
      for k, v in node.iter_fields():
        if (
          not k.startswith("_")
          and isinstance(v, (ASTNode, list))
          and cls._body_has_return(v)
        ):
          return True
    return False

  def _emit_struct_auto_teardown(
    self, struct_name: str, call_parents: bool = True
  ) -> None:
    """Emits LIFO `_sapphire_del` calls for destructible fields and parents."""
    emitted = False
    for f_name in reversed(
      self.struct_destructible_fields.get(struct_name, [])
    ):
      self.newline()
      self.emit(
        "_sapphire_del(_sp_builtins.getattr("
        f"self, '{self._mangle_name(f_name)}', None))"
      )
      emitted = True
    if call_parents:
      for p_name in reversed(self.struct_parent_names.get(struct_name, [])):
        if p_name in self.structs_with_destructor:
          self.newline()
          self.emit(f"{self._mangle_dotted(p_name)}._sapphire_destroy(self)")
          emitted = True
    if not emitted:
      self.newline()
      self.emit("pass")

  @override
  def visit_StructFieldNode(self, node: StructFieldNode) -> None:
    # Fields are dynamically initialized in __init__, so we do not declare them
    # at class level.
    pass

  @override
  def visit_ImplMemberNode(self, node: ImplMemberNode) -> None:
    func = node.func_decl
    is_test_func = any(a.name == "test" for a in func.annotations)
    if is_test_func and not self.test_mode:
      return

    # Rename __init__ -> _init_sapphire and __del__ -> _sapphire_destroy
    if func.name == "__init__":
      func_name = "_init_sapphire"
    elif func.name == "__del__":
      func_name = "_sapphire_destroy"
    else:
      func_name = self._mangle_name(func.name)

    # Python parameter formatting
    params = []
    raw_params = []
    param_raw_names: set[str] = set()
    if node.modifier != "static":
      params.append("self")
      raw_params.append("self")
      param_raw_names.add("self")
    for p in func.parameters:
      if p.name != "self":
        params.append(self._format_param(p))
        raw_params.append(self._mangle_name(p.name))
        param_raw_names.add(p.name)

    prev_scopes = self._lexical_scopes
    prev_id_map = self._identifier_map
    prev_var_boxes = self._var_param_boxes
    prev_func_globals = self._current_func_globals
    prev_loop_vars = self._loop_vars_stack
    prev_plain = self._plain_local_containers
    prev_ret_types = self._current_return_types
    prev_coro_yield_t = self._current_coro_yield_type
    assigned_globals = self._find_assigned_globals(
      [func.base_initializers, func.body], local_params=set(raw_params)
    )
    self._lexical_scopes = [set(param_raw_names)]
    self._identifier_map = {}
    self._var_param_boxes = {}
    export_ann = next((a for a in func.annotations if a.name == "export"), None)
    unboxed_names = (
      self._get_method_unboxed_var_param_names(node, self._current_struct_name)
      if self._current_struct_name
      else set()
    )
    if not export_ann:
      for p in func.parameters:
        if (
          p.name != "self"
          and getattr(p, "is_mutable", False)
          and p.name not in unboxed_names
        ):
          mangled_p = self._mangle_name(p.name)
          self._var_param_boxes[p.name] = mangled_p
          self._identifier_map[p.name] = f"{mangled_p}[0]"
    self._current_func_globals = set(assigned_globals)
    self._loop_vars_stack = []
    self._plain_local_containers = set()
    self._current_return_types = self._resolve_func_return_types(func)
    self._current_coro_yield_type = self._resolve_coro_yield_type(func)
    self._in_function_depth += 1
    try:
      cur_struct = self._current_struct_name
      cur_cls = self._mangle_name(cur_struct) if cur_struct else ""
      if is_coroutine_func(func):
        needs_dummy_yield = not self._body_has_coroutine_yield(func.body)
        if cur_cls:
          gen_name = f"_sp_gen_{func_name}"
          self.newline()
          if node.modifier == "static":
            self.emit("@_sp_builtins.staticmethod")
            self.newline()
          self.emit(f"def {gen_name}({', '.join(raw_params)}):")
          self.indent()
          if assigned_globals:
            self.newline()
            self.emit(f"global {', '.join(sorted(assigned_globals))}")
          self.visit(func.body)
          if needs_dummy_yield:
            self.newline()
            self.emit("if False: yield")
          self.dedent()
          self.newline()
          if node.modifier == "static":
            self.emit("@_sp_builtins.staticmethod")
            self.newline()
          self.emit(f"def {func_name}({', '.join(params)}):")
          self.indent()
          self._emit_deferred_default_inits(func.parameters)
          self.newline()
          if raw_params:
            self.emit(
              f"return _SapphireCoroutine({cur_cls}.{gen_name}, "
              f"{', '.join(raw_params)})"
            )
          else:
            self.emit(f"return _SapphireCoroutine({cur_cls}.{gen_name})")
          self.dedent()
        else:
          self.newline()
          if node.modifier == "static":
            self.emit("@_sp_builtins.staticmethod")
            self.newline()
          self.emit(f"def {func_name}({', '.join(params)}):")
          self.indent()
          self._emit_deferred_default_inits(func.parameters)
          self.newline()
          self.emit(f"def _gen_{func_name}({', '.join(raw_params)}):")
          self.indent()
          if assigned_globals:
            self.newline()
            self.emit(f"global {', '.join(sorted(assigned_globals))}")
          self.visit(func.body)
          if needs_dummy_yield:
            self.newline()
            self.emit("if False: yield")
          self.dedent()
          self.newline()
          if raw_params:
            self.emit(
              f"return _SapphireCoroutine(_gen_{func_name}, "
              f"{', '.join(raw_params)})"
            )
          else:
            self.emit(f"return _SapphireCoroutine(_gen_{func_name})")
          self.dedent()
      else:
        self.newline()
        if node.modifier == "static":
          self.emit("@_sp_builtins.staticmethod")
          self.newline()
        self.emit(f"def {func_name}({', '.join(params)}):")
        self.indent()
        if func.name == "__del__" and (
          not cur_struct or cur_struct in self._diamond_destructible_structs
        ):
          self._emit_py_diamond_del_guard(cur_cls)
        if assigned_globals:
          self.newline()
          self.emit(f"global {', '.join(sorted(assigned_globals))}")
        self._emit_deferred_default_inits(func.parameters)
        if func.name == "__init__" and func.base_initializers:
          self._emit_base_initializers(func.base_initializers)
        has_auto_teardown = (
          func.name == "__del__"
          and cur_struct
          and cur_struct not in self.proto_structs
          and bool(
            self.struct_destructible_fields.get(cur_struct)
            or any(
              p in self.structs_with_destructor
              for p in self.struct_parent_names.get(cur_struct, [])
            )
          )
        )
        if func.name == "__del__":
          if self._body_has_return(func.body):
            self.newline()
            self.emit("try:")
            self.indent()
            self.visit(func.body)
            self.dedent()
            self.newline()
            self.emit("finally:")
            self.indent()
            if has_auto_teardown and cur_struct is not None:
              self._emit_struct_auto_teardown(cur_struct, call_parents=True)
            self._emit_py_mark_disposed(cur_struct, cur_cls)
            self.dedent()
          else:
            self.visit(func.body)
            if has_auto_teardown and cur_struct is not None:
              self._emit_struct_auto_teardown(cur_struct, call_parents=True)
            self._emit_py_mark_disposed(cur_struct, cur_cls)
        else:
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
      self._current_coro_yield_type = prev_coro_yield_t

    export_ann = next(
      (a for a in func.annotations if a.name == "export"),
      None,
    )
    if export_ann and export_ann.arg:
      alias_name = self._mangle_name(export_ann.arg)
      if alias_name != func_name:
        self.newline()
        self.emit(f"{alias_name} = {func_name}")
