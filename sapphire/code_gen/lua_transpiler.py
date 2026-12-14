"""Code generator to transpile Sapphire AST into executable Lua 5.1 code.

This module implements an AST visitor that formats and outputs Lua 5.1 code
corresponding to the semantic behavior of Sapphire, including a runtime header
for prototypal inheritance delegation and Arena memory management.
"""

from dataclasses import fields as dataclass_fields
from typing import Any

from sapphire.code_gen.base_transpiler import (
  BaseTranspiler,
  get_default_value_for_type_node,
  is_coroutine_func,
)
from sapphire.code_gen.lua_expr_emitter import LuaExprMixin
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
  IdentifierNode,
  ImplBlockNode,
  ImplMemberNode,
  ImportStmtNode,
  LiteralNode,
  OptionalTypeNode,
  ProgramNode,
  StructDeclNode,
  StructFieldNode,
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
  LuaExprMixin,  # pyright: ignore[reportGeneralTypeIssues]
  BaseTranspiler,
):
  """AST visitor to transpile Sapphire code to Lua 5.1."""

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
    self._hoisted_lambdas: list[tuple[str, str]] = []
    self._in_function_depth: int = 0
    self._module_top_level_names: set[str] = set()
    self._unboxed_var_params_by_decl: dict[int, set[str]] = {}
    self._local_unboxed_func_slots: dict[str, set[int]] = {}
    self._method_unboxed_slots_cache: dict[int, set[int]] = {}
    self._lua_copyable_structs: set[str] = set()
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

  def newline(self) -> None:
    """Starts a new line with the current level of indentation."""
    indent_str = "  " * self.indent_level
    super().emit("\n" + indent_str)
    if self.is_root_buffer:
      self.current_line += 1
      self.current_column = len(indent_str)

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
    self._hoisted_lambdas = []
    self._in_function_depth = 0
    self._unboxed_var_params_by_decl = {}
    self._local_unboxed_func_slots = {}
    self._method_unboxed_slots_cache = {}
    self._lua_copyable_structs = set()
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
      mod_alias = imp.alias if imp.alias else imp.path.split(".")[-1]
      self._module_top_level_names.add(mod_alias)

    # 2. Collect known struct names and impl block methods
    self._collect_struct_metadata(program, track_known_structs=True)
    # 2a. Collect all acyclic composite value structs eligible for specialized
    # field-wise `Struct._copy(v)` in Lua (avoids generic `_sapphire_copy`
    # `seen = {}` hash-table allocation and `pairs()` traversal).
    self._collect_lua_copyable_structs(program)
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
        isinstance(
          decl, (FuncDeclNode, ImplBlockNode, TraitDeclNode)
        )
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
      for gdecl in generic_static_structs:
        forward_raw_names.append(gdecl.name)
      for decl in struct_decls:
        if isinstance(decl, StructDeclNode):
          forward_raw_names.append(decl.name)
        elif isinstance(decl, TraitDeclNode) and any(
          m.body is not None for m in decl.members
        ):
          forward_raw_names.append(decl.name)
        elif isinstance(decl, EnumDeclNode):
          extra_top_raw_names.append(decl.name)
        elif isinstance(decl, VarDeclNode):
          is_extern = any(a.name == "extern" for a in decl.annotations)
          if not is_extern:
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

    for cb in self.on_reload_callbacks:
      self.newline()
      self.emit(f"if {cb} then {cb}() end")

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

  # ==========================================
  # Visitor Dispatcher
  # ==========================================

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

  def generic_visit(self, node: ASTNode) -> None:
    raise NotImplementedError(
      f"Lua Transpilation for visitor visit_{node.__class__.__name__}"
      f" is not implemented."
    )

  # ==========================================
  # Declarations Visitor
  # ==========================================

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

  def visit_ImportStmtNode(self, node: ImportStmtNode) -> None:
    raw_alias = node.alias if node.alias else node.path.split(".")[-1]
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
    ):
      if node.specifiers[0].symbol in self.known_structs:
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
        'local proto = (_n_args == 2 and '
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
        for i in range(provided, max_opt_len):
          args.append("_SP_RT._SP_UNSET" if i in opt_def_indices else "nil")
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
        self.emit(
          f"{struct_name}._init_sapphire(self, {', '.join(pvars)})"
        )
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
          unset_val = (
            "_SP_RT._SP_UNSET" if idx in opt_def_indices else "nil"
          )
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
        self.emit(
          f"self.{self._mangle_name(instance_fields[0].name)} = _arg1"
        )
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
        self.emit(
          f"{struct_name}.{self._mangle_name(f.name)} = {default_code}"
        )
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
    if raw_name in self._lua_copyable_structs:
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

  def visit_StructFieldNode(self, node: StructFieldNode) -> None:
    pass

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
    prev_id_map = (
      self._identifier_map.copy() if self._module_ns_names else None
    )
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
    """Emits `: Base(...)` initializer calls with `var` param boxing/forwarding
    (PYG-1) and nested-optional wrapping (LUA-6).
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
      if not p_param_types and self.semantic_context is not None:
        p_st = self.semantic_context.symbol_table.lookup_type(raw_parent)
        if isinstance(p_st, StructType):
          p_im = p_st.methods.get("__init__")
          if p_im is not None:
            sig = p_im.method_type
            if (
              sig.has_self
              and sig.param_names
              and sig.param_names[0] == "self"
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
      target_path = export_ann.arg if export_ann.arg else fn_name
      self.emit(f"function {target_path}({sig_params})")
    else:
      self.emit(f"function {fn_sym}({sig_params})")

    self.indent()
    prev_plain = self._plain_local_containers
    prev_ret_types = self._current_return_types
    prev_id_map = (
      self._identifier_map.copy() if self._module_ns_names else None
    )
    self._plain_local_containers = set()
    self._current_return_types = list(node.return_types or [])
    self._in_function_depth += 1
    if prev_id_map is not None:
      for p in node.parameters:
        self._identifier_map.pop(p.name, None)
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

      unboxed_names = self._unboxed_var_params_by_decl.get(id(node), set())
      var_params_to_box = (
        []
        if export_ann
        else [
          p
          for p in node.parameters
          if not (getattr(p, "is_mutable", False) and p.name in unboxed_names)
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
      if prev_id_map is not None:
        self._identifier_map = prev_id_map
    self.dedent()
    self.newline()
    self.emit("end")
    self.newline()

  # ==========================================
  # Unboxed `var` Parameter Analysis (LuaJIT)
  # ==========================================

  @staticmethod
  def _is_lua_table_var_param_type(t: Any) -> bool:
    """Returns True if *t* is always represented as a mutable Lua table passed
    by reference (non-optional, non-proto StructType, ArrayType, or MapType).

    Soundness rationale:
    In Lua, tables are passed by reference. If a `var` parameter has a
    guaranteed table type and its callee never reassigns the parameter binding
    itself (only mutating fields/elements in place), passing the table directly
    preserves exact pass-by-reference semantics while eliminating the 1-element
    `local _vb_1 = {val}` heap box allocation at every call site (which LuaJIT
    cannot sink across NYI/C boundaries such as Love2D calls).
    Primitives, Strings, Enums, Optionals, Traits, Protos, and SmartRefs
    return False and retain the boxed `{val}` ABI.
    """
    from sapphire.semantics.types import ArrayType, MapType, StructType

    if isinstance(t, (ArrayType, MapType)):
      return True
    if isinstance(t, StructType):
      return not t.is_prototype
    return False

  @staticmethod
  def _scan_var_param_unsafe_uses(
    body: Any,
    candidate_names: set[str],
    *,
    allow_local_call_forwarding: bool = False,
  ) -> tuple[set[str], list[tuple[str, str, int]]]:
    """Scans *body* for uses that require boxing a `var` parameter.

    A candidate `var` parameter requires a `{val}` box if it is:
    1. Directly reassigned (`p = ...` or `p += ...`).
    2. Explicitly moved (`move p`).
    3. Captured by a nested lambda or local function.
    4. Passed directly as an argument to another call's `var` slot (unless
       `allow_local_call_forwarding` is True, in which case local direct calls
       are returned as `(param_name, callee_name, arg_idx)` edges for
       fixed-point resolution).
    """
    from sapphire.parser.ast import (
      AssignmentNode,
      CallNode,
      LambdaNode,
      MoveNode,
    )

    must_box: set[str] = set()
    fwd_edges: list[tuple[str, str, int]] = []
    if not candidate_names or body is None:
      return must_box, fwd_edges

    def _walk(node: Any, in_nested_fn: bool = False) -> None:
      if node is None:
        return
      if isinstance(node, (LambdaNode, FuncDeclNode)):
        _walk(node.body, in_nested_fn=True)
        return
      if in_nested_fn:
        if isinstance(node, IdentifierNode) and node.name in candidate_names:
          must_box.add(node.name)
          return
      if isinstance(node, AssignmentNode):
        for target in node.targets:
          if (
            isinstance(target, IdentifierNode)
            and target.name in candidate_names
          ):
            must_box.add(target.name)
          else:
            _walk(target, in_nested_fn)
        _walk(node.exprs, in_nested_fn)
        return
      if isinstance(node, MoveNode):
        if node.name in candidate_names:
          must_box.add(node.name)
        return
      if isinstance(node, CallNode):
        _walk(node.callee, in_nested_fn)
        callee_name = (
          node.callee.name if isinstance(node.callee, IdentifierNode) else None
        )
        for idx, arg in enumerate(node.arguments):
          if (
            isinstance(arg.expr, IdentifierNode)
            and arg.expr.name in candidate_names
          ):
            if allow_local_call_forwarding and callee_name is not None:
              fwd_edges.append((arg.expr.name, callee_name, idx))
            else:
              # Conservatively mark as needing a box unless we know the callee
              # slot is not a boxed var param; checked below via semantic ctx.
              fwd_edges.append((arg.expr.name, "", idx))
          _walk(arg.expr, in_nested_fn)
        return
      if isinstance(node, list):
        for item in node:
          _walk(item, in_nested_fn)
        return
      if isinstance(node, ASTNode):
        for k, v in node.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _walk(v, in_nested_fn)

    _walk(body)
    return must_box, fwd_edges

  def _compute_unboxed_slots_for_method(self, method: Any) -> set[int]:
    """Deterministically computes unboxed `var` parameter slots (0-based,
    excluding `self`) for a non-trait, non-static `StructMethod`.

    Because `StructMethod` carries `method_type` and `ast_decl` across module
    imports, both the defining module and every importing call site compute the
    exact same slot set, guaranteeing 100% caller/callee ABI agreement.
    """
    cache_key = id(method)
    if cache_key in self._method_unboxed_slots_cache:
      return self._method_unboxed_slots_cache[cache_key]

    result: set[int] = set()
    self._method_unboxed_slots_cache[cache_key] = result
    if (
      method is None
      or getattr(method, "impl_trait_name", None) is not None
      or getattr(method, "is_trait_default", False)
      or getattr(method, "modifier", "") == "static"
    ):
      return result

    sig = getattr(method, "method_type", None)
    ast_decl = getattr(method, "ast_decl", None) or (
      getattr(sig, "ast_decl", None) if sig is not None else None
    )
    func = getattr(ast_decl, "func_decl", ast_decl)
    if not isinstance(func, FuncDeclNode) or func.body is None:
      return result
    if func.name == "__init__":
      return result
    if func.type_params or any(a.name == "export" for a in func.annotations):
      return result
    if is_coroutine_func(func):
      return result

    if sig is None:
      return result
    param_types = (
      list(sig.param_types[1:])
      if getattr(sig, "has_self", False)
      else list(sig.param_types)
    )
    non_self = [p for p in func.parameters if p.name != "self"]
    if len(non_self) != len(param_types):
      return result

    candidates: dict[str, int] = {}
    for idx, (p, pt) in enumerate(zip(non_self, param_types, strict=False)):
      if (
        getattr(p, "is_mutable", False)
        and p.default_expr is None
        and self._is_lua_table_var_param_type(pt)
      ):
        candidates[p.name] = idx
    if not candidates:
      return result

    must_box, fwd_edges = self._scan_var_param_unsafe_uses(
      func.body, set(candidates.keys()), allow_local_call_forwarding=False
    )
    # Conservatively box any method `var` parameter that is forwarded as a bare
    # identifier argument to another call. Relying solely on the method AST
    # (never the caller's SemanticContext) guarantees the defining module and
    # every importing call site compute the exact same unboxed slot set.
    for pname, _, _ in fwd_edges:
      must_box.add(pname)

    for pname, idx in candidates.items():
      if pname not in must_box:
        result.add(idx)
    return result

  def _param_passed_to_any_var_slot(self, body: Any, pname: str) -> bool:
    """Returns True if identifier *pname* is passed into any `var` slot of any
    call in *body* (conservatively True when semantic CallResolution is absent).
    """
    from sapphire.parser.ast import CallNode

    found = False

    def _walk(node: Any) -> None:
      nonlocal found
      if found or node is None:
        return
      if isinstance(node, CallNode):
        c_res = self.get_call_resolution(node)
        eval_slots = c_res.eval_order_slots if c_res is not None else []
        for a_idx, arg in enumerate(node.arguments):
          if isinstance(arg.expr, IdentifierNode) and arg.expr.name == pname:
            if c_res is None:
              # Without semantic info for this call (e.g. imported method body
              # analyzed outside its defining checker), conservatively assume
              # forwarding to another call might pass into a `var` slot.
              found = True
              return
            slot = eval_slots[a_idx] if a_idx < len(eval_slots) else a_idx
            if slot in c_res.var_param_slots:
              found = True
              return
          _walk(arg.expr)
        _walk(node.callee)
        return
      if isinstance(node, list):
        for item in node:
          _walk(item)
        return
      if isinstance(node, ASTNode):
        for k, v in node.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _walk(v)

    _walk(body)
    return found

  def _get_method_unboxed_var_param_names(
    self, node: ImplMemberNode, struct_name: str
  ) -> set[str]:
    """Returns unboxed `var` param names for an `ImplMemberNode` definition."""
    if self.semantic_context is None:
      return set()
    st_t = self.semantic_context.symbol_table.lookup_type(struct_name)
    if st_t is None or not hasattr(st_t, "methods"):
      return set()
    method = st_t.methods.get(node.func_decl.name)
    if method is None:
      return set()
    unboxed_slots = self._compute_unboxed_slots_for_method(method)
    if not unboxed_slots:
      return set()
    non_self = [p for p in node.func_decl.parameters if p.name != "self"]
    return {
      non_self[idx].name
      for idx in unboxed_slots
      if idx < len(non_self)
    }

  def _collect_unboxed_var_params(self, program: ProgramNode) -> None:
    """Computes unboxed `var` parameter sets for module-private functions.

    Only module-private, non-`@export`, non-generic functions that are never
    referenced as first-class function values are eligible here so external
    importers and indirect function pointers always keep the uniform boxed ABI.
    """
    from sapphire.parser.ast import CallNode
    from sapphire.semantics.types import FunctionType

    if self.semantic_context is None:
      return

    exported_names: set[str] = set()
    if program.export_block:
      for spec in program.export_block.specifiers:
        if spec.module_prefix is None:
          exported_names.add(spec.symbol)

    # Scan for any function name used outside `CallNode.callee` (first-class
    # function values must retain the uniform boxed ABI).
    indirect_refs: set[str] = set()
    call_callee_ids: set[int] = set()

    def _collect_callees(node: Any) -> None:
      if node is None:
        return
      if isinstance(node, CallNode) and isinstance(node.callee, IdentifierNode):
        call_callee_ids.add(id(node.callee))
      if isinstance(node, list):
        for item in node:
          _collect_callees(item)
      elif isinstance(node, ASTNode):
        for k, v in node.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _collect_callees(v)

    def _collect_indirect(node: Any) -> None:
      if node is None:
        return
      if isinstance(node, IdentifierNode) and id(node) not in call_callee_ids:
        indirect_refs.add(node.name)
      if isinstance(node, list):
        for item in node:
          _collect_indirect(item)
      elif isinstance(node, ASTNode):
        for k, v in node.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _collect_indirect(v)

    _collect_callees(program)
    _collect_indirect(program)

    # Collect eligible module-private functions and candidate table params.
    func_decls_by_name: dict[str, FuncDeclNode] = {}
    candidates_by_func: dict[str, dict[str, int]] = {}
    must_box_by_func: dict[str, set[str]] = {}
    fwd_edges_by_func: dict[str, list[tuple[str, str, int]]] = {}

    for decl in program.declarations:
      if not isinstance(decl, FuncDeclNode) or decl.body is None:
        continue
      if (
        decl.type_params
        or decl.name in exported_names
        or decl.name in indirect_refs
        or any(a.name == "export" for a in decl.annotations)
        or is_coroutine_func(decl)
      ):
        continue
      sym = self.semantic_context.symbol_table.lookup(decl.name)
      if sym is None or not isinstance(sym.symbol_type, FunctionType):
        continue
      param_types = sym.symbol_type.param_types
      if len(decl.parameters) != len(param_types):
        continue
      cands: dict[str, int] = {}
      for idx, (p, pt) in enumerate(
        zip(decl.parameters, param_types, strict=False)
      ):
        if (
          getattr(p, "is_mutable", False)
          and p.default_expr is None
          and self._is_lua_table_var_param_type(pt)
        ):
          cands[p.name] = idx
      if not cands:
        continue
      func_decls_by_name[decl.name] = decl
      candidates_by_func[decl.name] = cands
      mb, edges = self._scan_var_param_unsafe_uses(
        decl.body, set(cands.keys()), allow_local_call_forwarding=True
      )
      must_box_by_func[decl.name] = mb
      fwd_edges_by_func[decl.name] = edges

    # Fixed-point propagation for local forwarding edges (e.g.,
    # `clear_entity_coord_or_by_id` forwarding `coords` to
    # `clear_entity_coord`).
    changed = True
    while changed:
      changed = False
      for fname, edges in fwd_edges_by_func.items():
        mb = must_box_by_func[fname]
        for pname, callee_name, arg_idx in edges:
          if pname in mb:
            continue
          if callee_name in candidates_by_func:
            # Find whether callee's arg_idx is currently unboxed.
            callee_cands = candidates_by_func[callee_name]
            callee_mb = must_box_by_func[callee_name]
            callee_decl = func_decls_by_name[callee_name]
            if arg_idx < len(callee_decl.parameters):
              cp = callee_decl.parameters[arg_idx]
              if getattr(cp, "is_mutable", False) and (
                cp.name not in callee_cands or cp.name in callee_mb
              ):
                mb.add(pname)
                changed = True
          else:
            # Non-local or ineligible callee: check if passed to any var slot.
            if self._param_passed_to_any_var_slot(
              func_decls_by_name[fname].body, pname
            ):
              mb.add(pname)
              changed = True

    for fname, decl in func_decls_by_name.items():
      cands = candidates_by_func[fname]
      mb = must_box_by_func[fname]
      unboxed_names = {p for p in cands if p not in mb}
      if unboxed_names:
        self._unboxed_var_params_by_decl[id(decl)] = unboxed_names
        self._local_unboxed_func_slots[fname] = {
          cands[p] for p in unboxed_names
        }

  def _lua_boxed_var_param_slots(self, node: Any) -> set[int]:
    """Returns the subset of `call_res.var_param_slots` that actually require
    `{val}` heap boxing in Lua for *node*.
    """
    from sapphire.parser.ast import MemberAccessNode
    from sapphire.semantics.types import OptionalType, StructType

    call_res = self.get_call_resolution(node)
    if not call_res or not call_res.var_param_slots:
      return set()
    if self._is_export_callee(node):
      return set()

    unboxed: set[int] = set()
    if isinstance(node.callee, IdentifierNode):
      unboxed = self._local_unboxed_func_slots.get(node.callee.name, set())
    elif isinstance(node.callee, MemberAccessNode):
      recv_t = call_res.receiver_type or self.get_inferred_type(
        node.callee.receiver
      )
      if isinstance(recv_t, OptionalType):
        recv_t = recv_t.base_type
      if isinstance(recv_t, StructType):
        method = recv_t.methods.get(node.callee.member)
        if method is not None:
          unboxed = self._compute_unboxed_slots_for_method(method)

    if not unboxed:
      return set(call_res.var_param_slots)
    return set(call_res.var_param_slots) - unboxed

  # ==========================================
  # Composite Struct._copy & Local _SP_RT Cache
  # ==========================================

  def _collect_lua_copyable_structs(self, program: ProgramNode) -> None:
    """Collects all non-proto, non-destructible structs without custom
    `__copy__` that have locally known flattened fields, enabling specialized
    field-wise `Struct._copy(v)` generation instead of generic `_sapphire_copy`.
    """
    self._lua_copyable_structs = set(self._flat_value_structs)
    for decl in program.declarations:
      if (
        isinstance(decl, StructDeclNode)
        and not decl.type_params
        and not decl.is_prototype
        and decl.name not in self.structs_with_destructor
        and decl.name not in self.structs_with_custom_copy
      ):
        _flat_fields, all_local = self._get_flattened_struct_fields(decl)
        if all_local:
          self._lua_copyable_structs.add(decl.name)

  def _emit_struct_copy_helper(
    self, node: StructDeclNode, struct_name: str
  ) -> None:
    """Emits a specialized field-wise `Struct._copy(v)` helper.

    Rationale: Generic `_SP_RT._sapphire_copy` allocates a cycle-detection
    `seen = {}` hash table and traverses every nested table via `pairs()`.
    Because Sapphire value structs are acyclic DAGs (cycles require `Ref` /
    `SharedRef`), emitting a single pre-sized table literal that dispatches
    each field by its static type (`v.f`, `Inner._copy(v.f)`,
    `_sapphire_copy_array_flat`, `_sapphire_copy_map_flat`) eliminates both
    `seen` allocations and polymorphic `pairs()` loops in LuaJIT.
    """
    from sapphire.semantics.types import (
      ArrayType,
      MapType,
      OptionalType,
      RefType,
      StructType,
    )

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
      ft = f_obj.field_type
      is_opt = isinstance(ft, OptionalType)
      inner = ft
      while isinstance(inner, OptionalType):
        inner = inner.base_type
      # `Ref<T>` requires deep copy when `copy_refs=true` (`copy expr`).
      if isinstance(inner, RefType):
        return f"_SP_RT._sapphire_copy(v.{m_f}, nil, true)"
      if self._is_immutable_value_type(ft):
        return f"v.{m_f}"
      if (
        isinstance(inner, StructType)
        and not inner.is_prototype
        and not self._type_needs_destructor(inner)
        and inner.name in self._lua_copyable_structs
        and self._is_local_struct_type(inner)
      ):
        inner_sym = self._lua_mod_sym(inner.name)
        if is_opt:
          return f"(v.{m_f} ~= nil and {inner_sym}._copy(v.{m_f}) or nil)"
        return f"{inner_sym}._copy(v.{m_f})"
      if isinstance(inner, ArrayType):
        elem = inner.element_type
        while isinstance(elem, OptionalType):
          elem = elem.base_type
        if not isinstance(elem, RefType) and self._is_immutable_value_type(
          inner.element_type
        ):
          return f"_SP_RT._sapphire_copy_array_flat(v.{m_f})"
        return f"_SP_RT._sapphire_copy(v.{m_f}, nil, true)"
      if isinstance(inner, MapType):
        val_t = inner.value_type
        while isinstance(val_t, OptionalType):
          val_t = val_t.base_type
        if not isinstance(val_t, RefType) and self._is_immutable_value_type(
          inner.value_type
        ):
          return f"_SP_RT._sapphire_copy_map_flat(v.{m_f})"
        return f"_SP_RT._sapphire_copy(v.{m_f}, nil, true)"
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
    """
    import re

    chunks = self._buffers[0].chunks
    body_text = "".join(chunks[cache_slot_idx + 1 :])
    aliases_to_emit: list[tuple[str, str, re.Pattern[str]]] = []
    for full_ref, local_alias in self._HOT_RT_ALIASES:
      pat = re.compile(re.escape(full_ref) + r"\b")
      if len(pat.findall(body_text)) >= 3:
        aliases_to_emit.append((full_ref, local_alias, pat))
    if not aliases_to_emit:
      return
    for idx in range(cache_slot_idx + 1, len(chunks)):
      chunk = chunks[idx]
      if "_SP_RT._" not in chunk:
        continue
      for _full_ref, local_alias, pat in aliases_to_emit:
        chunk = pat.sub(local_alias, chunk)
      chunks[idx] = chunk
    decls = [
      f"local {local_alias} = {full_ref}"
      for full_ref, local_alias, _ in aliases_to_emit
    ]
    chunks[cache_slot_idx] = "\n".join(decls) + "\n"

  # ==========================================
  # Statements Visitor
  # ==========================================
