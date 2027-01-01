"""Struct, constructor, and base-initializer codegen for LuaTranspiler.

Extracted from `sapphire/code_gen/lua_transpiler.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, override

from sapphire.code_gen.base_transpiler import (
  get_default_value_for_type_node,
)
from sapphire.parser.ast import (
  LiteralNode,
  OptionalTypeNode,
  StructDeclNode,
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

  def _build_init_default_entries(
    self, node: StructDeclNode, init_func: Any, flat_fields: list[Any]
  ) -> list[str]:
    """Builds Lua table-literal default entries for `__init__` `Struct._new`,
    omitting pure defaults unconditionally overwritten in `__init__`.
    """
    own_field_names = {f.name for f in node.fields if not f.is_static}
    elided_fields = self.collect_definitely_assigned_init_fields(
      init_func, own_field_names
    )
    entries: list[str] = []
    for f in flat_fields:
      if f.name in elided_fields and self._is_pure_field_default(
        f.default_expr
      ):
        continue
      d_expr = f.default_expr or get_default_value_for_type_node(f.field_type)
      if d_expr is not None and not (
        isinstance(d_expr, LiteralNode) and d_expr.lit_type == "none"
      ):
        with self.scoped_buffer() as buf:
          self._emit_nested_opt_wrapped_lua(
            d_expr, f.field_type, copy_fixed_array=True
          )
          d_code = buf.get_output()
        entries.append(f"{self._mangle_name(f.name)} = {d_code}")
    return entries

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
        entries = self._build_init_default_entries(
          node, init_member.func_decl, flat_fields
        )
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

