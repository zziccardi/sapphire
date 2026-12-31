"""Code generator to transpile Sapphire AST into executable Lua 5.1 code.


This module implements an AST visitor that formats and outputs Lua 5.1 code
corresponding to the semantic behavior of Sapphire, including a runtime header
for prototypal inheritance delegation and Arena memory management.
"""

from __future__ import annotations

import json
from dataclasses import fields as dataclass_fields
from typing import Any, override

from sapphire.code_gen.base_transpiler import (
  BaseTranspiler,
  is_coroutine_func,
)
from sapphire.code_gen.lua_decl_emitter import LuaDeclMixin
from sapphire.code_gen.lua_expr_emitter import LuaExprMixin
from sapphire.code_gen.lua_impl_emitter import LuaImplMixin
from sapphire.code_gen.lua_match_emitter import LuaMatchMixin
from sapphire.code_gen.lua_runtime import (
  LUA_DEV_RELOAD_WATCHER,
  LUA_RUNTIME_PREAMBLE,
  LUA_SOURCEMAP_DEMANGLER,
)
from sapphire.code_gen.lua_stmt_emitter import LuaStmtMixin
from sapphire.code_gen.source_map import SourceMapBuilder
from sapphire.code_gen.transpiler_registry import TranspilerRegistry
from sapphire.parser.ast import (
  ASTNode,
  EnumDeclNode,
  ExportStmtNode,
  FuncDeclNode,
  ImplBlockNode,
  ImplMemberNode,
  ImportStmtNode,
  ProgramNode,
  StructDeclNode,
  TraitDeclNode,
  VarDeclNode,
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


@TranspilerRegistry.register(
  aliases=["lua", "lua5.1", "love2d", "love"],
  display_name="Lua 5.1",
  default_extension=".lua",
)
class LuaTranspiler(
  LuaStmtMixin,  # pyright: ignore[reportGeneralTypeIssues]
  LuaMatchMixin,  # pyright: ignore[reportGeneralTypeIssues]
  LuaExprMixin,  # pyright: ignore[reportGeneralTypeIssues]
  LuaDeclMixin,  # pyright: ignore[reportGeneralTypeIssues]
  LuaImplMixin,  # pyright: ignore[reportGeneralTypeIssues]
  BaseTranspiler,
):
  """AST visitor to transpile Sapphire code to Lua 5.1."""

  @override
  def _mangle_name(self, name: str) -> str:
    """Mangles Sapphire identifiers that collide with Lua reserved keywords."""
    if not name:
      return name
    if name in ("self", "__init__", "__del__", "_init_sapphire"):
      return name
    if name.rstrip("_") in LUA_RESERVED_WORDS:
      return f"{name}_"
    return name

  def _lua_mod_sym(self, raw_name: str) -> str:
    """Resolves a top-level Lua module symbol (using `_MOD.<name>` on spill)."""
    m = self._mangle_name(raw_name)
    if raw_name in self._module_ns_names:
      return f"_MOD.{m}"
    return m

  def _mangle_dotted(self, name: str) -> str:
    """Mangles each segment of a dotted identifier path."""
    if not name:
      return name
    if "." not in name:
      return self._lua_mod_sym(name)
    return ".".join(self._mangle_name(part) for part in name.split("."))

  def __init__(
    self,
    source_file: str | None = None,
    source_map_builder: SourceMapBuilder | None = None,
    test_mode: bool = False,
    dev_mode: bool = False,
    use_runtime_module: bool = False,
    semantic_context: Any = None,
  ):
    super().__init__(
      test_mode=test_mode,
      use_runtime_module=use_runtime_module,
      semantic_context=semantic_context,
    )
    # Lua-specific source-map and module metadata
    self.current_line = 1
    self.current_column = 0
    self.source_file = source_file
    self.source_map_builder = source_map_builder
    self._pending_source_mapping: tuple[str, int, int] | None = None
    self._module_top_level_names: set[str] = set()
    self._exported_struct_names: set[str] = set()
    self._has_export_block: bool = False
    self.dev_mode = dev_mode
    self.on_reload_callbacks: list[str] = []
    self.declared_symbols: list[str] = []
    self.known_structs: set[str] = set()
    self.imported_modules: set[str] = set()
    self._loop_stack: list[bool] = []
    self._lifted_match_arity: dict[int, int] = {}
    self._module_ns_names: set[str] = set()
    self._lifted_short_circuits: dict[int, str] = {}
    self._multi_parent_structs: list[tuple[str, list[str]]] = []
    self._current_return_types: list[Any] = []

  @override
  def scoped_function_state(self):
    """Snapshots/restores shared emitter state plus Lua loop/container sets."""
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
      saved_loop_stack = self._loop_stack
      saved_plain = self._plain_local_containers
      saved_ret_types = self._current_return_types
      self._loop_stack = []
      self._plain_local_containers = set()
      self._current_return_types = []
      try:
        with BaseTranspiler.scoped_function_state(self):
          yield
      finally:
        self._loop_stack = saved_loop_stack
        self._plain_local_containers = saved_plain
        self._current_return_types = saved_ret_types

    return _ctx()

  @override
  def emit(self, text: str) -> None:
    """Emits text on the current line and updates line/column numbers."""
    if self.is_root_buffer:
      if self._pending_source_mapping is not None and text.strip():
        src, orig_line, orig_col = self._pending_source_mapping
        self._pending_source_mapping = None
        if self.source_map_builder:
          self.source_map_builder.add_mapping(
            gen_line=self.current_line,
            gen_col=self.current_column,
            source_file=src,
            orig_line=orig_line,
            orig_col=orig_col,
          )
      lines = text.split("\n")
      if len(lines) == 1:
        self.current_column += len(text)
      else:
        self.current_line += len(lines) - 1
        self.current_column = len(lines[-1])
    super().emit(text)

  @override
  def newline(self) -> None:
    """Starts a new line with the current level of indentation."""
    indent_str = "  " * self.indent_level
    super().emit("\n" + indent_str)
    if self.is_root_buffer:
      self.current_line += 1
      self.current_column = len(indent_str)

  @staticmethod
  def _is_bare_extern_decl(decl: VarDeclNode) -> bool:
    """Returns True for bare `@extern` globals (no module path argument)."""
    return any(a.name == "extern" and not a.arg for a in decl.annotations)

  @override
  def transpile(
    self,
    program: ProgramNode,
    source_file: str | None = None,
    source_map_builder: SourceMapBuilder | None = None,
  ) -> str:
    """Main entry point to transpile a Sapphire ProgramNode to Lua 5.1."""
    if source_file:
      self.source_file = source_file
    if source_map_builder:
      self.source_map_builder = source_map_builder

    self._lifted_matches = {}
    self._lifted_match_arity = {}
    self._lifted_short_circuits = {}
    self._temp_name_counters = {}
    self._pending_null_vars = []
    self._pending_unconditional_null_vars = []
    self._module_ns_names = set()
    self._identifier_map = {}
    self._init_lowering_state()
    self._has_export_block = program.export_block is not None
    self._exported_struct_names = (
      {
        spec.symbol
        for spec in program.export_block.specifiers
        if spec.module_prefix is None
      }
      if program.export_block
      else set()
    )
    self._module_top_level_names = {
      "print",
      "range",
      "Arena",
      "Ref",
      "SharedRef",
      "WeakRef",
      "none",
      "true",
      "false",
      "String",
      "int",
      "float",
      "bool",
      "assert",
      "panic",
    }

    # 1. Output runtime preamble or shared runtime module import
    preamble = (
      LUA_RUNTIME_MODULE_IMPORT
      if self.use_runtime_module
      else LUA_RUNTIME_PREAMBLE
    )
    self.emit(preamble)
    self.newline()

    if self.dev_mode:
      self.emit(LUA_DEV_RELOAD_WATCHER)
      self.newline()

    # 1b. Transpile module imports
    for imp in program.imports:
      self.visit(imp)
      mod_alias = imp.alias or imp.path.split(".")[-1]
      self._module_top_level_names.add(mod_alias)

    # 2. Collect known struct names and impl block methods
    self._collect_struct_metadata(program, track_known_structs=True)
    # 2a. Collect all acyclic composite value structs eligible for specialized
    # field-wise `Struct._copy(v)` in Lua (avoids generic `_sapphire_copy`
    # `seen = {}` hash-table allocation and `pairs()` traversal).
    self._collect_copyable_structs(program)
    # 2b. Compute non-reassigned table/struct `var` parameters eligible for
    # unboxed pass-by-reference lowering (eliminates `{val}` heap boxes).
    self._collect_unboxed_var_params(program)

    struct_decls = []
    func_decls = []
    has_main = False

    generic_static_structs: list[StructDeclNode] = []
    for decl in program.declarations:
      if isinstance(decl, StructDeclNode) and decl.type_params:
        if any(f.is_static for f in decl.fields):
          generic_static_structs.append(decl)
        continue
      if (
        isinstance(decl, (FuncDeclNode, ImplBlockNode, TraitDeclNode))
        and decl.type_params
      ):
        continue
      if isinstance(decl, ImplBlockNode):
        continue
      elif isinstance(decl, FuncDeclNode):
        if decl.name == "main":
          has_main = True
        func_decls.append(decl)
      elif isinstance(
        decl, (StructDeclNode, EnumDeclNode, TraitDeclNode, VarDeclNode)
      ):
        struct_decls.append(decl)

    forward_raw_names: list[str] = []
    extra_top_raw_names: list[str] = []
    if not self.dev_mode:
      forward_raw_names.extend(gdecl.name for gdecl in generic_static_structs)
      for decl in struct_decls:
        if isinstance(decl, StructDeclNode) or (
          isinstance(decl, TraitDeclNode)
          and any(m.body is not None for m in decl.members)
        ):
          forward_raw_names.append(decl.name)
        elif isinstance(decl, EnumDeclNode):
          extra_top_raw_names.append(decl.name)
        elif isinstance(decl, VarDeclNode) and not self._is_bare_extern_decl(
          decl
        ):
          extra_top_raw_names.extend(decl.names)
      for decl in func_decls:
        anns = decl.annotations
        if any(a.name == "export" for a in anns):
          continue
        if not self.test_mode and any(a.name == "test" for a in anns):
          continue
        forward_raw_names.append(decl.name)

    if len(forward_raw_names) + len(extra_top_raw_names) > 120:
      self._module_ns_names = set(forward_raw_names) | set(extra_top_raw_names)
      for raw in self._module_ns_names:
        self._identifier_map[raw] = f"_MOD.{self._mangle_name(raw)}"
      self.emit("local _MOD = {}")
      self.newline()
    elif forward_raw_names:
      forward_names = [self._mangle_name(n) for n in forward_raw_names]
      self.emit(f"local {', '.join(forward_names)}")
      self.newline()

    # Reserve a slot right after forward declarations for module-local `_SP_RT`
    # helper caches (`local _sp_arr_at = _SP_RT._sapphire_array_at_val`) so hot
    # loops use Lua upvalue loads (`UGET`) instead of repeated `_SP_RT` hash
    # lookups (`TGETS`).
    rt_cache_slot = len(self._buffers[0].chunks)
    self.emit("")

    # Reserve a slot to splice forward declarations for hoisted non-capturing
    # lambdas (`local _sp_fn_1, ...`) so methods and functions can capture
    # them as constant upvalues without per-frame FNEW allocations.
    hoist_fwd_slot = len(self._buffers[0].chunks)
    self.emit("")

    top_level_decls = struct_decls + func_decls
    for d in top_level_decls:
      if hasattr(d, "name") and d.name:
        self._module_top_level_names.add(d.name)
      elif isinstance(d, VarDeclNode):
        for v_name in d.names:
          self._module_top_level_names.add(v_name)
    for gdecl in generic_static_structs:
      self._module_top_level_names.add(gdecl.name)
    self._multi_parent_structs: list[tuple[str, list[str]]] = []

    # Emit static-constant holder tables for generic structs declaring
    # `static let` fields (e.g. `SpatialGrid.DEFAULT_WIDTH`).
    for gdecl in generic_static_structs:
      m_name = self._lua_mod_sym(gdecl.name)
      self.emit(f"{m_name} = {{}}")
      self.newline()
      for f in gdecl.fields:
        if f.is_static and f.default_expr is not None:
          self.emit(f"{m_name}.{self._mangle_name(f.name)} = ")
          self.visit(f.default_expr)
          self.newline()

    # 3. Transpile all top-level declarations (types, functions, global
    # variables)
    for decl in top_level_decls:
      self.visit(decl)
      self.newline()

    # 3b. Bind default trait methods onto implementing structs
    for struct_name, bindings in self.struct_default_trait_methods.items():
      m_struct = self._lua_mod_sym(struct_name)
      for trait_ref, m_name, _modifier, member in bindings:
        m_trait = self._mangle_dotted(trait_ref)
        m_method = self._mangle_name(m_name)
        self.emit(f"{m_struct}.{m_method} = {m_trait}.{m_method}")
        self.newline()
        export_ann = next(
          (a for a in member.annotations if a.name == "export"),
          None,
        )
        if export_ann and export_ann.arg:
          alias_name = self._mangle_name(export_ann.arg)
          if alias_name != m_method:
            self.emit(f"{m_struct}.{alias_name} = {m_struct}.{m_method}")
            self.newline()

    # 3c. Flatten multi-parent struct methods directly onto child struct tables
    if self._multi_parent_structs:
      pending = dict(self._multi_parent_structs)
      emitted_multi: set[str] = set()

      def _emit_multi_chain(raw_name: str) -> None:
        if raw_name in emitted_multi or raw_name not in pending:
          return
        emitted_multi.add(raw_name)
        for p in pending[raw_name]:
          _emit_multi_chain(p)
        m_child = self._lua_mod_sym(raw_name)
        m_parents = ", ".join(self._mangle_dotted(p) for p in pending[raw_name])
        self.emit(f"_SP_RT._inherit_multi({m_child}, {m_parents})")
        self.newline()

      for raw_name, _ in self._multi_parent_structs:
        _emit_multi_chain(raw_name)

    # 3d. Emit hoisted non-capturing lambdas (after all enums, structs, and
    # forward-declared functions are in scope) and splice their forward
    # declarations at the module top.
    if self._hoisted_lambdas:
      if not self._module_ns_names:
        fwd_syms = ", ".join(sym for sym, _ in self._hoisted_lambdas)
        self._buffers[0].chunks[hoist_fwd_slot] = f"local {fwd_syms}\n"
      for sym, fn_src in self._hoisted_lambdas:
        self.emit(f"{sym} = {fn_src}")
        self.newline()

    # 4. Transpile main invocation if present (guarded so imported modules do
    # not execute main() at require time, matching Python's __main__ guard)
    if has_main:
      self.emit(
        'if (_SP_RT._debug_getinfo and _SP_RT._debug_getinfo(3, "n") == nil) '
        'or (not _SP_RT._debug_getinfo and _SP_RT._select("#", ...) == 0) then'
      )
      self.newline()
      self.indent()
      self.emit(f"{self._lua_mod_sym('main')}()")
      self.dedent()
      self.newline()
      self.emit("end")
      self.newline()

    if self.on_reload_callbacks:
      self._emit_on_reload_hooks()

    # 6. Append inline source map table and Love2D error demangler if sourcemap
    # builder present
    if self.source_map_builder and self.source_map_builder.mappings:
      self.newline()
      self.emit(self.source_map_builder.to_lua_line_map_table())
      self.newline()
      self.emit(LUA_SOURCEMAP_DEMANGLER)
      self.newline()

    if program.export_block:
      self.visit(program.export_block)
    elif self.test_mode and self.declared_symbols:
      self.newline()
      self.emit("local _M = {}")
      for sym in self.declared_symbols:
        m_sym = self._mangle_name(sym)
        sym_ref = self._lua_mod_sym(sym)
        self.newline()
        self.emit(f"_M.{m_sym} = {sym_ref}")
        if sym in LUA_RESERVED_WORDS:
          self.newline()
          self.emit(f'_M["{sym}"] = {sym_ref}')
      self.newline()
      self.emit("return _M")
    elif not self.dev_mode:
      self.newline()
      self.emit('if _SP_RT._select("#", ...) > 0 then return {} end')

    # Cache frequently used `_SP_RT` helpers (>= 3 occurrences in user code) as
    # module-level locals when the module has not spilled to `_MOD`. Upvalue
    # loads (`UGET`) avoid repeated `_SP_RT` table hash lookups (`TGETS`) in
    # hot game loops and shrink LuaJIT trace IR.
    if not self.dev_mode and not self._module_ns_names:
      self._apply_module_local_rt_cache(rt_cache_slot)

    return self.get_output()

  def _emit_on_reload_hooks(self) -> None:
    """Emits `@on_reload` callbacks gated to run only on subsequent reloads."""
    mod_key = self.source_file or "<chunk>"
    self.newline()
    self.emit(
      "local _sp_rl = _G._SP_LOADED_RELOAD_HOOKS"
      " or {}; _G._SP_LOADED_RELOAD_HOOKS = _sp_rl"
    )
    for cb in self.on_reload_callbacks:
      hook_key = json.dumps(f"{mod_key}:{cb}")
      self.newline()
      self.emit(
        f"if _sp_rl[{hook_key}] then if {cb} then {cb}() end "
        f"else _sp_rl[{hook_key}] = true end"
      )

  # ==========================================
  # Visitor Dispatcher
  # ==========================================

  @override
  def visit(self, node: ASTNode | None) -> None:
    """Visit an AST node and emit its corresponding Lua code."""
    if node is None:
      return
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    if self.source_map_builder and node.start_line is not None:
      src = self.source_file
      if src:
        self._pending_source_mapping = (
          src,
          node.start_line,
          node.start_column or 0,
        )
    method_name = f"visit_{node.__class__.__name__}"
    visitor = getattr(self, method_name, self.generic_visit)
    visitor(node)

  @override
  def generic_visit(self, node: ASTNode) -> None:
    raise NotImplementedError(
      f"Lua Transpilation for visitor visit_{node.__class__.__name__}"
      f" is not implemented."
    )

  # ==========================================
  # Declarations Visitor
  # ==========================================

  @override
  def visit_EnumDeclNode(self, node: EnumDeclNode) -> None:
    self.newline()
    if node.name in self._module_ns_names:
      self.emit(f"{self._lua_mod_sym(node.name)} = {{")
    else:
      enum_name = self._mangle_name(node.name)
      self.emit(f"local {enum_name} = {{")
    self.indent()
    current_val: int | str = 0
    is_string_enum = any(isinstance(m.value, str) for m in node.members)
    for idx, member in enumerate(node.members):
      if member.value is not None:
        current_val = member.value
      elif is_string_enum:
        current_val = member.name
      self.newline()
      m_name = self._mangle_name(member.name)
      if isinstance(current_val, str):
        from sapphire.common.string_escapes import (
          decode_sapphire_string,
          encode_lua_string,
        )

        decoded = (
          decode_sapphire_string(current_val)
          if member.value is not None
          else current_val
        )
        self.emit(f"{m_name} = {encode_lua_string(decoded)}")
      else:
        self.emit(f"{m_name} = {current_val}")
        current_val += 1
      if idx < len(node.members) - 1:
        self.emit(",")
    self.dedent()
    self.newline()
    self.emit("}")
    self.newline()

  @override
  def visit_ImportStmtNode(self, node: ImportStmtNode) -> None:
    raw_alias = node.alias or node.path.split(".")[-1]
    alias_name = self._mangle_name(raw_alias)
    self.imported_modules.add(alias_name)
    if node.path.startswith(("std.", "lib.")):
      self.emit(f'local {alias_name} = require("{node.path}")')
    else:
      self.emit(
        f'local {alias_name} = _SP_RT._sapphire_require_local("{node.path}")'
      )
    if self.dev_mode:
      file_path = node.path.replace(".", "/") + ".lua"
      self.newline()
      self.emit(
        "if _SP_DEV_WATCHER and _SP_DEV_WATCHER.register_file then "
        f'_SP_DEV_WATCHER.register_file("{file_path}") end'
      )
    self.newline()

  def _emit_export_prop(
    self, target_tbl: str, exp_name: str, value_expr: str
  ) -> None:
    """Emits an export property assignment using consistent Sapphire mangling.
    """
    mangled_exp = self._mangle_name(exp_name)
    self.emit(f"{target_tbl}.{mangled_exp} = {value_expr}")
    self.newline()
    if exp_name in LUA_RESERVED_WORDS:
      self.emit(f'{target_tbl}["{exp_name}"] = {value_expr}')
      self.newline()

  @override
  def visit_ExportStmtNode(self, node: ExportStmtNode) -> None:
    self.newline()
    default_spec = next(
      (
        s
        for s in node.specifiers
        if (s.alias == "default" or s.exported_name == "default")
        and not s.module_prefix
        and s.symbol in self.known_structs
      ),
      None,
    )
    if (
      default_spec is None
      and len(node.specifiers) == 1
      and not node.specifiers[0].module_prefix
    ) and node.specifiers[0].symbol in self.known_structs:
      default_spec = node.specifiers[0]

    if default_spec is not None:
      primary_raw = default_spec.symbol
      primary_sym = self._lua_mod_sym(primary_raw)
      self._emit_export_prop(primary_sym, primary_raw, primary_sym)
      self.emit(f"{primary_sym}.default = {primary_sym}")
      self.newline()
      for spec in node.specifiers:
        if spec is default_spec and (
          spec.alias == "default" or spec.exported_name == "default"
        ):
          continue
        exp_name = spec.exported_name
        if exp_name == primary_raw and not spec.module_prefix:
          continue
        if spec.module_prefix:
          mod_prefix = self._mangle_dotted(spec.module_prefix)
          val_expr = f"{mod_prefix}.{self._mangle_name(spec.symbol)}"
        else:
          val_expr = self._lua_mod_sym(spec.symbol)
        self._emit_export_prop(primary_sym, exp_name, val_expr)
      self.emit(f"return {primary_sym}")
      self.newline()
    else:
      self.emit("local _M = {}")
      self.newline()
      for spec in node.specifiers:
        exp_name = spec.exported_name
        if spec.module_prefix:
          mod_prefix = self._mangle_dotted(spec.module_prefix)
          val_expr = f"{mod_prefix}.{self._mangle_name(spec.symbol)}"
        else:
          val_expr = self._lua_mod_sym(spec.symbol)
        self._emit_export_prop("_M", exp_name, val_expr)
      self.emit("return _M")
      self.newline()

  def _emit_impl_member_body(
    self,
    node: ImplMemberNode,
    func: FuncDeclNode,
    struct_name: str,
    params: list[str],
  ) -> None:
    """Emits the body of a struct method (coroutine, __init__, __del__, or
    regular method).
    """
    if is_coroutine_func(func):
      self.newline()
      all_params = (["self"] if node.modifier != "static" else []) + params
      if all_params:
        self.emit(
          f"return _SP_RT._Coroutine.create(function({', '.join(all_params)})"
        )
      else:
        self.emit("return _SP_RT._Coroutine.create(function()")
      self.indent()
      self.visit(func.body)
      self.dedent()
      self.newline()
      if all_params:
        self.emit(f"end, {', '.join(all_params)})")
      else:
        self.emit("end)")
    else:
      if func.name == "__init__" and func.base_initializers:
        self._emit_base_initializers(func)

      if func.name == "__del__" and (
        struct_name in self._diamond_destructible_structs
      ):
        self._emit_diamond_del_guard(struct_name)

      has_auto_teardown = (
        func.name == "__del__"
        and struct_name not in self.proto_structs
        and bool(
          self.struct_destructible_fields.get(struct_name)
          or any(
            p in self.structs_with_destructor
            for p in self.struct_parent_names.get(struct_name, [])
          )
        )
      )
      if has_auto_teardown:
        from sapphire.parser.ast import (
          ForNode,
          LambdaNode,
          ReturnNode,
          WhileNode,
        )

        def _scan_returns(n: Any, in_loop: bool = False) -> tuple[bool, bool]:
          if isinstance(n, ReturnNode):
            return True, in_loop
          if isinstance(n, (LambdaNode, FuncDeclNode)):
            return False, False
          next_loop = in_loop or isinstance(n, (WhileNode, ForNode))
          any_ret = False
          in_l_ret = False
          for f in dataclass_fields(n):
            if f.name.startswith("_"):
              continue
            v = getattr(n, f.name)
            if isinstance(v, ASTNode):
              r, lr = _scan_returns(v, next_loop)
              any_ret = any_ret or r
              in_l_ret = in_l_ret or lr
            elif isinstance(v, list):
              for item in v:
                if isinstance(item, ASTNode):
                  r, lr = _scan_returns(item, next_loop)
                  any_ret = any_ret or r
                  in_l_ret = in_l_ret or lr
          return any_ret, in_l_ret

        has_ret, has_loop_ret = _scan_returns(func.body)
        if not has_ret:
          self.visit(func.body)
        elif not has_loop_ret:
          self.newline()
          self.emit("repeat")
          self.indent()
          prev_in_del = self._in_del_repeat
          self._in_del_repeat = True
          try:
            self.visit(func.body)
          finally:
            self._in_del_repeat = prev_in_del
          self.dedent()
          self.newline()
          self.emit("until true")
        else:
          self.newline()
          self.emit("(function()")
          self.indent()
          self.visit(func.body)
          self.dedent()
          self.newline()
          self.emit("end)()")
        self._emit_struct_auto_teardown(struct_name, call_parents=True)
      else:
        self.visit(func.body)

  @override
  def visit_TraitDeclNode(self, node: TraitDeclNode) -> None:
    default_members = [m for m in node.members if m.body is not None]
    if not default_members:
      # Pure abstract traits are compile-time contracts erased at runtime
      return
    m_trait = self._lua_mod_sym(node.name)
    self.newline()
    if self.dev_mode:
      self.emit(f"{m_trait} = {m_trait} or {{}}")
    else:
      self.emit(f"{m_trait} = {{}}")
    self.newline()
    for member in default_members:
      synth_func = FuncDeclNode(
        member.name,
        member.parameters,
        member.return_types,
        member.body,
        annotations=member.annotations,
      )
      synth_member = ImplMemberNode(member.modifier, synth_func)
      self._visit_ImplMemberNode_for_struct(synth_member, node.name)

  @override
  def visit_FuncDeclNode(self, node: FuncDeclNode) -> None:
    is_test_func = any(a.name == "test" for a in node.annotations)
    if is_test_func and not self.test_mode:
      return
    if is_test_func:
      self.declared_symbols.append(node.name)

    fn_name = self._mangle_name(node.name)
    fn_sym = self._lua_mod_sym(node.name)
    if any(a.name == "on_reload" for a in node.annotations):
      self.on_reload_callbacks.append(fn_sym)

    export_ann = next((a for a in node.annotations if a.name == "export"), None)
    has_opt_default = self._has_optional_default_param(node.parameters)
    use_varargs = has_opt_default and export_ann is not None
    params = [self._mangle_name(p.name) for p in node.parameters]
    sig_params = "..." if use_varargs else ", ".join(params)

    self.newline()
    if export_ann:
      target_path = export_ann.arg or fn_name
      self.emit(f"function {target_path}({sig_params})")
    else:
      self.emit(f"function {fn_sym}({sig_params})")

    self.indent()
    prev_plain = self._plain_local_containers
    prev_ret_types = self._current_return_types
    self._plain_local_containers = set()
    self._current_return_types = list(node.return_types or [])
    self._in_function_depth += 1
    try:
      if self.dev_mode and export_ann and export_ann.arg == "love.update":
        dt_param = params[0] if params else "dt"
        self.newline()
        self.emit(
          f"if _SP_DEV_WATCHER then _SP_DEV_WATCHER.check({dt_param}) end"
        )

      self._emit_default_params(
        node.parameters, has_opt_default, use_varargs=use_varargs
      )
      self._register_consuming_param_destructibles(node.parameters, node.body)

      unboxed_names = self._unboxed_var_params_by_decl.get(id(node), set())
      var_params_to_box = (
        []
        if export_ann
        else [
          p
          for p in node.parameters
          if not (self._is_var_param(p) and p.name in unboxed_names)
        ]
      )
      with self.bind_var_param_boxes(var_params_to_box, "[1]"):
        if is_coroutine_func(node):
          self.newline()
          if params:
            self.emit(
              f"return _SP_RT._Coroutine.create(function({', '.join(params)})"
            )
          else:
            self.emit("return _SP_RT._Coroutine.create(function()")
          self.indent()
          self.visit(node.body)
          self.dedent()
          self.newline()
          if params:
            self.emit(f"end, {', '.join(params)})")
          else:
            self.emit("end)")
        else:
          self.visit(node.body)
    finally:
      self._in_function_depth -= 1
      self._plain_local_containers = prev_plain
      self._current_return_types = prev_ret_types
    self.dedent()
    self.newline()
    self.emit("end")
    self.newline()

  # ==========================================
  # Composite Struct._copy & Local _SP_RT Cache
  # ==========================================

  def _emit_struct_copy_helper(
    self, node: StructDeclNode, struct_name: str
  ) -> None:
    """Emits a specialized field-wise `Struct._copy(v)` helper.

    Rationale: Generic `_SP_RT._sapphire_copy` allocates a cycle-detection
    `seen = {}` hash table and traverses every nested table via `pairs()`.
    Because Sapphire value structs are acyclic DAGs (cycles require `Ref` /
    `SharedRef`), emitting a single pre-sized table literal that dispatches
    each field by its static `FieldCopyStrategy` (`v.f`, `Inner._copy(v.f)`,
    `_sapphire_copy_array_flat`, `_sapphire_copy_map_flat`) eliminates both
    `seen` allocations and polymorphic `pairs()` loops in LuaJIT.
    """
    from sapphire.code_gen.base_transpiler_lowering import FieldCopyStrategy
    from sapphire.semantics.types import StructType

    flat_fields, _ = self._get_flattened_struct_fields(node)
    st_t = (
      self.semantic_context.symbol_table.lookup_type(node.name)
      if self.semantic_context is not None
      else None
    )
    st_fields = st_t.fields if isinstance(st_t, StructType) else {}

    def _copy_expr_for_field(m_f: str, raw_f: str) -> str:
      f_obj = st_fields.get(raw_f)
      if f_obj is None:
        return f"v.{m_f}"
      strategy, inner_struct, is_opt = self._classify_struct_copy_field(
        f_obj.field_type
      )
      if strategy is FieldCopyStrategy.DIRECT:
        return f"v.{m_f}"
      if (
        strategy is FieldCopyStrategy.NESTED_STRUCT_COPY
        and inner_struct is not None
      ):
        inner_sym = self._lua_mod_sym(inner_struct.name)
        if is_opt:
          return f"(v.{m_f} ~= nil and {inner_sym}._copy(v.{m_f}) or nil)"
        return f"{inner_sym}._copy(v.{m_f})"
      if strategy is FieldCopyStrategy.FLAT_ARRAY:
        return f"_SP_RT._sapphire_copy_array_flat(v.{m_f})"
      if strategy is FieldCopyStrategy.FLAT_MAP:
        return f"_SP_RT._sapphire_copy_map_flat(v.{m_f})"
      return f"_SP_RT._sapphire_copy(v.{m_f}, nil, true)"

    entries = [
      f"{self._mangle_name(f.name)} = "
      f"{_copy_expr_for_field(self._mangle_name(f.name), f.name)}"
      for f in flat_fields
    ]
    tbl_lit = "{ " + ", ".join(entries) + " }" if entries else "{}"
    self.emit(f"function {struct_name}._copy(v)")
    self.indent()
    self.newline()
    self.emit(f"if v == {struct_name} then return v end")
    self.newline()
    self.emit("v = _SP_RT._unwrap_read(v)")
    self.newline()
    self.emit(f"return _SP_RT._setmetatable({tbl_lit}, {struct_name})")
    self.dedent()
    self.newline()
    self.emit("end")
    self.newline()

  _HOT_RT_ALIASES: tuple[tuple[str, str], ...] = (
    ("_SP_RT._setmetatable", "_sp_setmt"),
    ("_SP_RT._unwrap_read", "_sp_unw_r"),
    ("_SP_RT._unwrap_opt", "_sp_unw_o"),
    ("_SP_RT._sapphire_array_at_val", "_sp_arr_at"),
    ("_SP_RT._sapphire_array_size", "_sp_arr_sz"),
    ("_SP_RT._sapphire_array_push_val", "_sp_arr_push"),
    ("_SP_RT._sapphire_array_set_val", "_sp_arr_set"),
    ("_SP_RT._sapphire_map_get", "_sp_map_get"),
    ("_SP_RT._sapphire_map_set", "_sp_map_set"),
  )

  def _apply_module_local_rt_cache(self, cache_slot_idx: int) -> None:
    """Caches hot `_SP_RT` helpers (>= 3 uses in user code) as module-level
    locals so inner loops execute upvalue loads (`UGET`) instead of repeated
    `_SP_RT` hash-table lookups (`TGETS`).

    Uses a Lua-lexical scanner rather than regex replacement so occurrences
    inside string literals (`"..."`, `'...'`, `[=[...]=]`) or comments
    (`--...`, `--[=[...]=]`) are never counted or corrupted.
    """
    chunks = self._buffers[0].chunks
    body_text = "".join(chunks[cache_slot_idx + 1 :])
    if "_SP_RT._" not in body_text:
      return
    alias_map = dict(self._HOT_RT_ALIASES)
    occurrences, counts = _scan_lua_rt_refs(body_text, alias_map)
    active_aliases = [
      (full_ref, local_alias)
      for full_ref, local_alias in self._HOT_RT_ALIASES
      if counts.get(full_ref, 0) >= 3
    ]
    if not active_aliases:
      return
    active_map = dict(active_aliases)
    rewritten_parts: list[str] = []
    cursor = 0
    for start, end, full_ref in occurrences:
      local_alias = active_map.get(full_ref)
      if local_alias is None:
        continue
      rewritten_parts.append(body_text[cursor:start])
      rewritten_parts.append(local_alias)
      cursor = end
    rewritten_parts.append(body_text[cursor:])
    chunks[cache_slot_idx + 1 :] = ["".join(rewritten_parts)]
    decls = [
      f"local {local_alias} = {full_ref}"
      for full_ref, local_alias in active_aliases
    ]
    chunks[cache_slot_idx] = "\n".join(decls) + "\n"


def _is_lua_ident_char(ch: str) -> bool:
  """Returns True if *ch* can appear inside a Lua identifier."""
  return ch.isalnum() or ch == "_"


def _skip_lua_long_bracket(text: str, pos: int) -> int | None:
  """If `text[pos:]` starts a Lua `[=[...]=]` long bracket, returns the index
  immediately after the closing bracket (or `len(text)` if unterminated).
  """
  n = len(text)
  if pos >= n or text[pos] != "[":
    return None
  eq_end = pos + 1
  while eq_end < n and text[eq_end] == "=":
    eq_end += 1
  if eq_end >= n or text[eq_end] != "[":
    return None
  closer = "]" + ("=" * (eq_end - pos - 1)) + "]"
  close_idx = text.find(closer, eq_end + 1)
  return n if close_idx == -1 else close_idx + len(closer)


def _scan_lua_rt_refs(
  text: str, alias_map: dict[str, str]
) -> tuple[list[tuple[int, int, str]], dict[str, int]]:
  """Scans *text* skipping Lua strings and comments, returning code-position
  `(start, end, ref)` spans and per-helper counts for *alias_map* keys.
  """
  occurrences: list[tuple[int, int, str]] = []
  counts: dict[str, int] = {}
  n = len(text)
  i = 0
  while i < n:
    ch = text[i]
    if ch in ('"', "'"):
      quote = ch
      i += 1
      while i < n:
        c = text[i]
        if c == "\\":
          i += 2
          continue
        i += 1
        if c == quote:
          break
      continue
    if ch == "-" and i + 1 < n and text[i + 1] == "-":
      long_end = _skip_lua_long_bracket(text, i + 2)
      if long_end is not None:
        i = long_end
      else:
        nl = text.find("\n", i + 2)
        i = n if nl == -1 else nl + 1
      continue
    if ch == "[":
      long_end = _skip_lua_long_bracket(text, i)
      if long_end is not None:
        i = long_end
        continue
    if (
      ch == "_"
      and text.startswith("_SP_RT._", i)
      and (
        i == 0
        or (not _is_lua_ident_char(text[i - 1]) and text[i - 1] != ".")
      )
    ):
      end = i + 8
      while end < n and _is_lua_ident_char(text[end]):
        end += 1
      ref = text[i:end]
      if ref in alias_map:
        occurrences.append((i, end, ref))
        counts[ref] = counts.get(ref, 0) + 1
      i = end
      continue
    i += 1
  return occurrences, counts
