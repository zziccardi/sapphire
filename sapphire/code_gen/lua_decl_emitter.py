"""Struct, constructor, and base-initializer codegen for LuaTranspiler.

Extracted from `sapphire/code_gen/lua_transpiler.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, override

from sapphire.code_gen.base_transpiler import (
  get_default_value_for_type_node,
)
from sapphire.parser.ast import (
  ASTNode,
  FuncDeclNode,
  IdentifierNode,
  ImplMemberNode,
  LiteralNode,
  OptionalTypeNode,
  StructDeclNode,
  StructFieldNode,
)

# Cache the shared runtime table in _G._SP_RT so every module in the Lua VM
# references identical function prototypes. LuaJIT specializes traces on
# function prototype identity; re-executing _sapphire_runtime.lua via loadfile()
# per module would allocate duplicate closures, prevent cross-module trace
# sharing, and exhaust LuaJIT's maxtrace budget (default 1,000).
LUA_RUNTIME_MODULE_IMPORT = """-- Sapphire Lua 5.1 Runtime Module Import
local function _sp_load_runtime()
  if type(_G._SP_RT) == "table" then return _G._SP_RT end
  local info = debug and debug.getinfo and debug.getinfo(2, "S")
  if info and info.source and info.source:sub(1, 1) == "@" then
    local curr_dir = info.source:sub(2):match("^(.*[/\\\\])") or "./"
    local chunk = loadfile(curr_dir .. "_sapphire_runtime.lua")
    if chunk then
      local rt = chunk()
      if type(rt) == "table" then
        _G._SP_RT = rt
        return rt
      end
    end
  end
  local ok, rt = pcall(require, "_sapphire_runtime")
  if ok and type(rt) == "table" then
    _G._SP_RT = rt
    return rt
  end
  error("Could not load _sapphire_runtime.lua")
end
local _SP_RT = _sp_load_runtime()
local Arena, Ref = _SP_RT.Arena, _SP_RT.Ref
local SharedRef, WeakRef = _SP_RT.SharedRef, _SP_RT.WeakRef
"""

LUA_RUNTIME_MODULE_EXPORTS = """
return _SP_RT
"""


LUA_RESERVED_WORDS = {
  "and",
  "break",
  "do",
  "else",
  "elseif",
  "end",
  "false",
  "for",
  "function",
  "goto",
  "if",
  "in",
  "local",
  "nil",
  "not",
  "or",
  "repeat",
  "return",
  "then",
  "true",
  "until",
  "while",
}


if TYPE_CHECKING:
  from sapphire.code_gen.lua_transpiler import (
    LuaTranspiler as _LuaTranspilerBase,
  )
else:
  _LuaTranspilerBase = object


class LuaDeclMixin(_LuaTranspilerBase):
  """Emits Lua metatables, constructors, and struct impl members."""

  def _emit_struct_init_fields(self, node: StructDeclNode) -> None:
    """Emits `Struct._init_fields(self)` to apply parent and field defaults."""
    struct_name = self._lua_mod_sym(node.name)
    self.emit(f"function {struct_name}._init_fields(self)")
    self.indent()
    if node.parent_names:
      for p in node.parent_names:
        mp = self._mangle_dotted(p)
        self.newline()
        self.emit(f"if {mp}._init_fields then {mp}._init_fields(self) end")
    for f in node.fields:
      if f.is_static:
        continue
      default_expr = f.default_expr or get_default_value_for_type_node(
        f.field_type
      )
      if default_expr:
        if self._contains_liftable_expr(default_expr, include_moves=True):
          self._lift_match_expressions(default_expr)
          self.newline()
          self.emit(f"self.{self._mangle_name(f.name)} = ")
          self._emit_nested_opt_wrapped_lua(
            default_expr, f.field_type, copy_fixed_array=True
          )
        else:
          self.newline()
          self.emit(f"self.{self._mangle_name(f.name)} = ")
          self._emit_nested_opt_wrapped_lua(
            default_expr, f.field_type, copy_fixed_array=True
          )
    self.dedent()
    self.newline()
    self.emit("end")
    self.newline()

  def _emit_struct_init_constructor(
    self, node: StructDeclNode, methods: list[Any]
  ) -> None:
    """Emits `Struct.init(...)` handling proto delegation, `__init__`, and
    kwargs.
    """
    struct_name = self._lua_mod_sym(node.name)
    is_proto = node.is_prototype
    self.emit(f"function {struct_name}.init(...)")
    self.indent()
    self.newline()
    self.emit('local _n_args = _SP_RT._select("#", ...)')
    self.newline()
    self.emit("local self")
    self.newline()
    if is_proto:
      self.emit(
        "local proto = (_n_args == 2 and "
        '_SP_RT._type(_SP_RT._select(2, ...)) == "table") '
        "and _SP_RT._select(2, ...) or nil"
      )
      self.newline()
      self.emit(f"self = _SP_RT._create_proto_object(proto, {struct_name})")
      self.newline()
      self.emit("if proto == nil then")
      self.indent()
      self.newline()
      self.emit(f"{struct_name}._init_fields(self)")
      self.dedent()
      self.newline()
      self.emit("end")
    else:
      self.emit(f"self = _SP_RT._setmetatable({{}}, {struct_name})")
      self.newline()
      self.emit(f"{struct_name}._init_fields(self)")

    init_member = next(
      (m for m in methods if m.func_decl.name == "__init__"), None
    )
    if init_member:
      init_params = [
        p for p in init_member.func_decl.parameters if p.name != "self"
      ]
      opt_def_indices = {
        i for i, p in enumerate(init_params) if self._is_opt_non_none_default(p)
      }
      max_opt_len = max(opt_def_indices) + 1 if opt_def_indices else 0

      def _pad_init_args(prefix: list[str], provided: int) -> str:
        args = list(prefix)
        args.extend(
          "_SP_RT._SP_UNSET" if i in opt_def_indices else "nil"
          for i in range(provided, max_opt_len)
        )
        return ", ".join(args)

      self.newline()
      self.emit(f"if {struct_name}._init_sapphire then")
      self.indent()
      self.newline()
      self.emit("if _n_args > 1 then")
      self.indent()
      if opt_def_indices:
        pvars = [f"_a{i + 1}" for i in range(len(init_params))]
        self.newline()
        self.emit(f"local {', '.join(pvars)} = ...")
        for i in sorted(opt_def_indices):
          self.newline()
          self.emit(
            f"if _n_args < {i + 1} then {pvars[i]} = _SP_RT._SP_UNSET end"
          )
        self.newline()
        self.emit(f"{struct_name}._init_sapphire(self, {', '.join(pvars)})")
      else:
        self.newline()
        self.emit(f"{struct_name}._init_sapphire(self, ...)")
      self.dedent()
      self.newline()
      self.emit("elseif _n_args == 1 then")
      self.indent()
      self.newline()
      self.emit("local _arg1 = ...")
      self.newline()
      if len(init_params) == 0:
        self.emit(f"{struct_name}._init_sapphire(self)")
      else:
        param_checks = " or ".join(
          f"_arg1['{self._mangle_name(p.name)}'] ~= nil" for p in init_params
        )
        pos_checks = " or ".join(
          f"_arg1[{idx + 1}] ~= nil" for idx in range(len(init_params))
        )
        self.emit(
          f'if _SP_RT._type(_arg1) == "table" and '
          f"({param_checks} or {pos_checks} or _SP_RT._next(_arg1) == nil) then"
        )
        self.indent()
        call_args = ["self"]
        for idx, p in enumerate(init_params):
          pname = self._mangle_name(p.name)
          unset_val = "_SP_RT._SP_UNSET" if idx in opt_def_indices else "nil"
          tmp = f"_p{idx + 1}"
          call_args.append(tmp)
          self.newline()
          self.emit(
            f"local {tmp}; if _arg1['{pname}'] ~= nil then "
            f"{tmp} = _SP_RT._unwrap_opt(_arg1['{pname}']) "
            f"elseif _arg1[{idx + 1}] ~= nil then "
            f"{tmp} = _SP_RT._unwrap_opt(_arg1[{idx + 1}]) "
            f"else {tmp} = {unset_val} end"
          )
        self.newline()
        self.emit(f"{struct_name}._init_sapphire({', '.join(call_args)})")
        self.dedent()
        self.newline()
        self.emit("else")
        self.indent()
        self.newline()
        padded = _pad_init_args(["self", "_arg1"], 1)
        self.emit(f"{struct_name}._init_sapphire({padded})")
        self.dedent()
        self.newline()
        self.emit("end")
      self.dedent()
      self.newline()
      self.emit("else")
      self.indent()
      self.newline()
      self.emit(f"{struct_name}._init_sapphire({_pad_init_args(['self'], 0)})")
      self.dedent()
      self.newline()
      self.emit("end")
      self.dedent()
      self.newline()
      self.emit("end")
    else:
      self.newline()
      self.emit("if _n_args > 1 then")
      self.indent()
      self.newline()
      self.emit("local _args = { ... }")
      instance_fields = [f for f in node.fields if not f.is_static]
      for idx, f in enumerate(instance_fields):
        self.newline()
        mangled_f = self._mangle_name(f.name)
        self.emit(
          f"if _args[{idx + 1}] ~= nil then "
          f"self.{mangled_f} = _args[{idx + 1}] end"
        )
      self.dedent()
      self.newline()
      self.emit("elseif _n_args == 1 then")
      self.indent()
      self.newline()
      self.emit("local _arg1 = ...")
      self.newline()
      self.emit('if _SP_RT._type(_arg1) == "table" then')
      self.indent()
      self.newline()
      self.emit("for k, v in _SP_RT._pairs(_arg1) do")
      self.indent()
      self.newline()
      self.emit(
        'if _SP_RT._type(k) == "string" then '
        "self[k] = _SP_RT._unwrap_opt(v) end"
      )
      self.dedent()
      self.newline()
      self.emit("end")
      for idx, f in enumerate(instance_fields):
        fname = self._mangle_name(f.name)
        self.newline()
        self.emit(
          f"if _arg1[{idx + 1}] ~= nil and _arg1['{fname}'] == nil then "
          f"self.{fname} = _SP_RT._unwrap_opt(_arg1[{idx + 1}]) end"
        )
      self.dedent()
      self.newline()
      self.emit("else")
      self.indent()
      if instance_fields:
        self.newline()
        self.emit(f"self.{self._mangle_name(instance_fields[0].name)} = _arg1")
      self.dedent()
      self.newline()
      self.emit("end")
      self.dedent()
      self.newline()
      self.emit("end")

    self.newline()
    self.emit("return self")
    self.dedent()
    self.newline()
    self.emit("end")
    self.newline()

  def _emit_struct_new_constructor(
    self, node: StructDeclNode, methods: list[Any]
  ) -> None:
    """Emits fixed-arity `Struct._new(...)` used by compiled Sapphire calls."""
    from sapphire.semantics.types import OptionalType, StructType

    struct_name = self._lua_mod_sym(node.name)
    is_proto = node.is_prototype
    init_member = next(
      (m for m in methods if m.func_decl.name == "__init__"), None
    )
    flat_fields, all_parents_local = self._get_flattened_struct_fields(node)
    can_inline_defaults = all_parents_local and all(
      f.default_expr is None
      or not self._contains_liftable_expr(f.default_expr, include_moves=True)
      for f in flat_fields
    )

    if init_member:
      init_params = [
        p for p in init_member.func_decl.parameters if p.name != "self"
      ]
      mangled_params = [self._mangle_name(p.name) for p in init_params]
      self.emit(f"function {struct_name}._new({', '.join(mangled_params)})")
      self.indent()
      self.newline()
      if can_inline_defaults:
        entries: list[str] = []
        for f in flat_fields:
          d_expr = f.default_expr or get_default_value_for_type_node(
            f.field_type
          )
          if d_expr is not None and not (
            isinstance(d_expr, LiteralNode) and d_expr.lit_type == "none"
          ):
            with self.scoped_buffer() as buf:
              self._emit_nested_opt_wrapped_lua(
                d_expr, f.field_type, copy_fixed_array=True
              )
              d_code = buf.get_output()
            entries.append(f"{self._mangle_name(f.name)} = {d_code}")
        tbl_lit = "{ " + ", ".join(entries) + " }" if entries else "{}"
        if is_proto:
          self.emit(
            f"local self = _SP_RT._create_proto_object(nil, {struct_name}, "
            f"{tbl_lit})"
          )
        else:
          self.emit(
            f"local self = _SP_RT._setmetatable({tbl_lit}, {struct_name})"
          )
      else:
        if is_proto:
          self.emit(
            f"local self = _SP_RT._create_proto_object(nil, {struct_name})"
          )
        else:
          self.emit(f"local self = _SP_RT._setmetatable({{}}, {struct_name})")
        self.newline()
        self.emit(f"{struct_name}._init_fields(self)")
      self.newline()
      if mangled_params:
        self.emit(
          f"{struct_name}._init_sapphire(self, {', '.join(mangled_params)})"
        )
      else:
        self.emit(f"{struct_name}._init_sapphire(self)")
      self.newline()
      self.emit("return self")
      self.dedent()
      self.newline()
      self.emit("end")
      self.newline()
      return

    if can_inline_defaults:
      param_names = [self._mangle_name(f.name) for f in flat_fields]
      self.emit(f"function {struct_name}._new({', '.join(param_names)})")
      self.indent()
      for f, m_f in zip(flat_fields, param_names, strict=True):
        if isinstance(f.field_type, OptionalTypeNode):
          if f.default_expr is not None:
            with self.scoped_buffer() as buf:
              self._emit_nested_opt_wrapped_lua(
                f.default_expr, f.field_type, copy_fixed_array=True
              )
              d_code = buf.get_output()
            self.newline()
            self.emit(f"if {m_f} == _SP_RT._SP_UNSET then {m_f} = {d_code} end")
        else:
          d_expr = f.default_expr or get_default_value_for_type_node(
            f.field_type
          )
          if d_expr is not None:
            with self.scoped_buffer() as buf:
              self._emit_nested_opt_wrapped_lua(
                d_expr, f.field_type, copy_fixed_array=True
              )
              d_code = buf.get_output()
            self.newline()
            self.emit(f"if {m_f} == nil then {m_f} = {d_code} end")
      entries = [f"{m_f} = {m_f}" for m_f in param_names]
      tbl_lit = "{ " + ", ".join(entries) + " }" if entries else "{}"
      self.newline()
      if is_proto:
        self.emit(
          f"return _SP_RT._create_proto_object(nil, {struct_name}, {tbl_lit})"
        )
      else:
        self.emit(f"return _SP_RT._setmetatable({tbl_lit}, {struct_name})")
      self.dedent()
      self.newline()
      self.emit("end")
      self.newline()
      return

    canonical_fields = self.get_canonical_fields(node)
    if canonical_fields is None and self.semantic_context is not None:
      struct_type = self.semantic_context.symbol_table.lookup_type(node.name)
      if isinstance(struct_type, StructType):
        canonical_fields = [
          (
            fn,
            isinstance(f_obj.field_type, OptionalType)
            and f_obj.has_explicit_default,
          )
          for fn, f_obj in struct_type.fields.items()
        ]
    if canonical_fields is not None:
      param_names = [self._mangle_name(fn) for fn, _ in canonical_fields]
      self.emit(f"function {struct_name}._new({', '.join(param_names)})")
      self.indent()
      self.newline()
      if is_proto:
        self.emit(
          f"local self = _SP_RT._create_proto_object(nil, {struct_name})"
        )
      else:
        self.emit(f"local self = _SP_RT._setmetatable({{}}, {struct_name})")
      self.newline()
      self.emit(f"{struct_name}._init_fields(self)")
      for (_fn, is_opt_default), m_f in zip(
        canonical_fields, param_names, strict=True
      ):
        self.newline()
        if is_opt_default:
          self.emit(f"if {m_f} ~= _SP_RT._SP_UNSET then self.{m_f} = {m_f} end")
        else:
          self.emit(f"if {m_f} ~= nil then self.{m_f} = {m_f} end")
      self.newline()
      self.emit("return self")
      self.dedent()
      self.newline()
      self.emit("end")
      self.newline()
      return

    self.emit(
      f"function {struct_name}._new(...) return {struct_name}.init(...) end"
    )
    self.newline()

  def _emit_diamond_del_guard(self, raw_struct_name: str) -> None:
    """Emits per-class destruction tracking so diamond bases run `__del__` once.
    """
    self.newline()
    self.emit(
      'local _sp_d = _SP_RT._rawget(self, "_sapphire_destroyed_classes_")'
    )
    self.newline()
    self.emit(
      "if not _sp_d then _sp_d = {}; "
      '_SP_RT._rawset(self, "_sapphire_destroyed_classes_", _sp_d) end'
    )
    self.newline()
    self.emit(f'if _sp_d["{raw_struct_name}"] then return end')
    self.newline()
    self.emit(f'_sp_d["{raw_struct_name}"] = true')

  @override
  def visit_StructDeclNode(self, node: StructDeclNode) -> None:
    """Emits Lua table, metatable inheritance, constructor, methods, and
    `__del__`.
    """
    self.known_structs.add(node.name)
    self.declared_symbols.append(node.name)
    is_proto = node.is_prototype
    raw_name = node.name
    struct_name = self._lua_mod_sym(raw_name)
    methods = self.struct_methods.get(raw_name, [])

    self.newline()
    if self.dev_mode:
      self.emit(f"{struct_name} = {struct_name} or {{}}")
    else:
      self.emit(f"{struct_name} = {{}}")
    self.newline()
    self.emit(f"{struct_name}.__index = {struct_name}")
    self.newline()
    if not is_proto:
      self.emit(f"{struct_name}.__sp_value_struct = true")
      self.newline()

    if node.parent_names:
      mangled_parents = [self._mangle_dotted(p) for p in node.parent_names]
      if len(mangled_parents) == 1:
        self.emit(
          f"_SP_RT._setmetatable({struct_name}, "
          f"{{ __index = {mangled_parents[0]} }})"
        )
        self.newline()
      else:
        self._multi_parent_structs.append((raw_name, list(node.parent_names)))

    for f in node.fields:
      if f.is_static and f.default_expr is not None:
        with self.scoped_buffer() as buf:
          self._emit_nested_opt_wrapped_lua(
            f.default_expr, f.field_type, copy_fixed_array=True
          )
          default_code = buf.get_output()
        self.emit(f"{struct_name}.{self._mangle_name(f.name)} = {default_code}")
        self.newline()

    self._emit_struct_init_fields(node)
    # Elide vararg `Struct.init(...)` for non-exported internal structs in
    # modules with an export manifest: internal Sapphire code always constructs
    # structs via fixed-arity `Struct._new(...)`, saving ~25 lines of dead
    # bytecode per internal struct.
    should_emit_init = (
      self.semantic_context is None
      or self.dev_mode
      or not self._has_export_block
      or raw_name in self._exported_struct_names
      or any(m.func_decl.name == "__init__" for m in methods)
    )
    if should_emit_init:
      self._emit_struct_init_constructor(node, methods)
    self._emit_struct_new_constructor(node, methods)
    if raw_name in self._copyable_structs:
      self._emit_struct_copy_helper(node, struct_name)

    has_explicit_del = any(m.func_decl.name == "__del__" for m in methods)
    destructible_parents = [
      p for p in (node.parent_names or []) if p in self.structs_with_destructor
    ]
    needs_synth_del = (
      not is_proto
      and not has_explicit_del
      and raw_name in self.structs_with_destructor
      and bool(
        self.struct_destructible_fields.get(raw_name)
        or len(destructible_parents) > 1
      )
    )

    for m in methods:
      self._visit_ImplMemberNode_for_struct(m, raw_name)

    if needs_synth_del:
      self.newline()
      self.emit(f"function {struct_name}:__del__()")
      self.indent()
      if raw_name in self._diamond_destructible_structs:
        self._emit_diamond_del_guard(raw_name)
      self._emit_struct_auto_teardown(raw_name, call_parents=True)
      self.dedent()
      self.newline()
      self.emit("end")
      self.newline()

  @override
  def _emit_destructor_call(self, var_name: str) -> None:
    """Emits Lua destructor teardown (`destroy()` for Arena,
    `_SP_RT._sapphire_del`
    otherwise).
    """
    if self.variable_types.get(var_name) == "Arena":
      self.emit(f"if {var_name} ~= nil then {var_name}:destroy() end")
    else:
      self.emit(f"_SP_RT._sapphire_del({var_name})")

  def _emit_struct_auto_teardown(
    self, struct_name: str, call_parents: bool = True
  ) -> None:
    """Emits LIFO `_SP_RT._sapphire_del` calls for destructible fields and
    parents
    in Lua.
    """
    for f_name in reversed(
      self.struct_destructible_fields.get(struct_name, [])
    ):
      self.newline()
      self.emit(f"_SP_RT._sapphire_del(self.{self._mangle_name(f_name)})")
    if call_parents:
      for p_name in reversed(self.struct_parent_names.get(struct_name, [])):
        if p_name in self.structs_with_destructor:
          mp = self._mangle_dotted(p_name)
          self.newline()
          self.emit(f"if {mp}.__del__ then {mp}.__del__(self) end")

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
      is_var_param = bool(getattr(p, "is_mutable", False))
      is_opt = isinstance(p.param_type, OptionalTypeNode)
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
    prev_id_map = self._identifier_map.copy() if self._module_ns_names else None
    self._plain_local_containers = set()
    self._current_return_types = list(func.return_types or [])
    self._in_function_depth += 1
    if prev_id_map is not None:
      for p in non_self_params:
        self._identifier_map.pop(p.name, None)
    try:
      self._emit_default_params(
        non_self_params, has_opt_default, use_varargs=use_varargs
      )
      unboxed_names = self._get_method_unboxed_var_param_names(
        node, struct_name
      )
      boxed_params = (
        []
        if export_ann
        else [
          p
          for p in non_self_params
          if not (getattr(p, "is_mutable", False) and p.name in unboxed_names)
        ]
      )
      with self.bind_var_param_boxes(boxed_params, "[1]"):
        self._emit_impl_member_body(node, func, struct_name, params)
    finally:
      self._in_function_depth -= 1
      self._plain_local_containers = prev_plain
      self._current_return_types = prev_ret_types
      if prev_id_map is not None:
        self._identifier_map = prev_id_map
    self.dedent()
    self.newline()
    self.emit("end")
    if export_ann and export_ann.arg:
      alias_name = self._mangle_name(export_ann.arg)
      if alias_name != func_name:
        self.newline()
        self.emit(f"{m_struct}.{alias_name} = {m_struct}.{func_name}")
    self.newline()

  def _emit_base_initializers(self, func: FuncDeclNode) -> None:
    """Emits `: Base(...)` initializer calls with `var` parameter boxing,
    post-call lvalue writebacks, and nested-optional wrapping.
    """
    from sapphire.parser.ast import IndexExprNode, MemberAccessNode
    from sapphire.semantics.types import StructType

    for base_init in func.base_initializers:
      assert isinstance(base_init.callee, IdentifierNode)
      raw_parent = base_init.callee.name
      parent_name = self._mangle_dotted(raw_parent)
      bi_res = self.get_call_resolution(base_init)
      resolved = bi_res.resolved_arguments if bi_res is not None else None
      omitted_slots = bi_res.omitted_arg_slots if bi_res is not None else set()
      p_members = self.struct_methods.get(raw_parent, [])
      p_init = next(
        (m for m in p_members if m.func_decl.name == "__init__"),
        None,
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
            if (
              sig.has_self and sig.param_names and sig.param_names[0] == "self"
            ):
              p_param_types = list(sig.param_types[1:])
            else:
              p_param_types = list(sig.param_types)
      p_opt_def_slots = {
        i
        for i, p in enumerate(p_init_params)
        if self._is_opt_non_none_default(p)
      }
      var_slots: set[int] = (
        set(bi_res.var_param_slots)
        if bi_res is not None and bi_res.var_param_slots
        else {
          i
          for i, p in enumerate(p_init_params)
          if getattr(p, "is_mutable", False)
        }
      )

      def _prepare_var_slots(
        slot_exprs: dict[int, ASTNode],
        _var_slots: set[int] = var_slots,
        _omitted_slots: set[int] = omitted_slots,
      ) -> tuple[dict[int, str], list[tuple[Any, ...]]]:
        # Lua passes locals by value, so mutable `var` args are wrapped in
        # 1-element tables (`{val}`) and written back after the call unless the
        # caller already holds an active box for that parameter.
        boxes: dict[int, str] = {}
        wbs: list[tuple[Any, ...]] = []
        for s_idx in sorted(_var_slots):
          if s_idx in _omitted_slots or s_idx not in slot_exprs:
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
            boxes[s_idx] = box
            wbs.append(("index", setter, c_tmp, i_tmp, box, init_tmp))
          else:
            box = self._next_temp_name("_vb")
            self.newline()
            self.emit(f"local {box} = {{")
            self.visit(expr)
            self.emit("}")
            boxes[s_idx] = box
        return boxes, wbs

      def _emit_var_wbs(wbs: list[tuple[Any, ...]]) -> None:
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
              f"if {box}[1] ~= {init_tmp} then "
              f"{obj_tmp}.{member} = {box}[1] end"
            )
          elif kind == "index":
            _, setter, c_tmp, i_tmp, box, init_tmp = wb
            self.newline()
            self.emit(
              f"if {box}[1] ~= {init_tmp} then "
              f"{setter}({c_tmp}, {i_tmp}, {box}[1]) end"
            )

      def _capture_arg(
        expr: ASTNode,
        slot_idx: int,
        _param_types: list[Any] = p_param_types,
      ) -> str:
        p_t = _param_types[slot_idx] if slot_idx < len(_param_types) else None
        with self.scoped_buffer() as buf:
          self._emit_nested_opt_wrapped_lua(expr, p_t)
          return buf.get_output()

      if resolved is not None:
        total_base_slots = len(resolved)
        if p_opt_def_slots and max(p_opt_def_slots) + 1 > total_base_slots:
          total_base_slots = max(p_opt_def_slots) + 1
        slot_exprs = {
          idx: expr
          for idx, expr in enumerate(resolved)
          if idx not in omitted_slots
        }
        for s_idx, expr in slot_exprs.items():
          if s_idx not in var_slots:
            self._lift_match_expressions(expr)
        var_boxes, var_wbs = _prepare_var_slots(slot_exprs)
        if bi_res is not None and bi_res.requires_eval_order_temps:
          temp_binds = []
          for arg_idx, arg in enumerate(base_init.arguments):
            slot = (
              bi_res.eval_order_slots[arg_idx]
              if arg_idx < len(bi_res.eval_order_slots)
              else arg_idx
            )
            if slot in var_boxes:
              temp_binds.append(f"local _a{arg_idx} = {var_boxes[slot]}")
            else:
              val = _capture_arg(arg.expr, slot)
              temp_binds.append(f"local _a{arg_idx} = {val}")
          slot_to_temp = {
            slot: f"_a{arg_idx}"
            for arg_idx, slot in enumerate(bi_res.eval_order_slots)
          }
          call_args = ["self"]
          for i in range(total_base_slots):
            if i in slot_to_temp:
              call_args.append(slot_to_temp[i])
            elif i in p_opt_def_slots:
              call_args.append("_SP_RT._SP_UNSET")
            else:
              call_args.append("nil")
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
            elif idx < len(resolved):
              if idx in omitted_slots and idx in p_opt_def_slots:
                args_strs.append("_SP_RT._SP_UNSET")
              else:
                args_strs.append(_capture_arg(resolved[idx], idx))
            elif idx in p_opt_def_slots:
              args_strs.append("_SP_RT._SP_UNSET")
            else:
              args_strs.append("nil")
          self.newline()
          self.emit(f"{parent_name}._init_sapphire({', '.join(args_strs)})")
        _emit_var_wbs(var_wbs)
        continue

      param_names = [p.name for p in p_init_params]
      slot_exprs_fb: dict[int, ASTNode] = {}
      if param_names:
        for idx, arg in enumerate(base_init.arguments):
          if arg.name and arg.name in param_names:
            slot_exprs_fb[param_names.index(arg.name)] = arg.expr
          elif idx < len(param_names):
            slot_exprs_fb[idx] = arg.expr
      else:
        for idx, arg in enumerate(base_init.arguments):
          slot_exprs_fb[idx] = arg.expr
      var_boxes, var_wbs = _prepare_var_slots(slot_exprs_fb)
      args_strs = ["self"]
      if param_names:
        for idx in range(len(param_names)):
          if idx in var_boxes:
            args_strs.append(var_boxes[idx])
          elif idx in slot_exprs_fb:
            args_strs.append(_capture_arg(slot_exprs_fb[idx], idx))
          elif idx in p_opt_def_slots:
            args_strs.append("_SP_RT._SP_UNSET")
          else:
            args_strs.append("nil")
      else:
        for idx, arg in enumerate(base_init.arguments):
          if idx in var_boxes:
            args_strs.append(var_boxes[idx])
          else:
            args_strs.append(_capture_arg(arg.expr, idx))
      self.newline()
      self.emit(f"{parent_name}._init_sapphire({', '.join(args_strs)})")
      _emit_var_wbs(var_wbs)
