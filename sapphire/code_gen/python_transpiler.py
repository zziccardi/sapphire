"""Code generator to transpile Sapphire AST into executable Python code.

This module implements an AST visitor that formats and outputs Python code
corresponding to the semantic behavior of Sapphire, including a runtime header
for prototypal inheritance delegation.
"""
from typing import Any, override

from sapphire.code_gen.base_transpiler import (
  BaseTranspiler,
  get_default_value_for_type_node,
  is_coroutine_func,
)
from sapphire.code_gen.python_expr_emitter import PythonExprMixin
from sapphire.code_gen.python_runtime import (
  PYTHON_RESERVED_WORDS,
  PYTHON_RUNTIME_MODULE_IMPORT,
  PYTHON_RUNTIME_PREAMBLE,
)
from sapphire.code_gen.python_runtime import (
  RUNTIME_PREAMBLE as RUNTIME_PREAMBLE,
)
from sapphire.code_gen.python_stmt_emitter import PythonStmtMixin
from sapphire.code_gen.transpiler_registry import TranspilerRegistry
from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BlockNode,
  CallNode,
  EnumDeclNode,
  ExportStmtNode,
  ForNode,
  FuncDeclNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  ImplBlockNode,
  ImplMemberNode,
  ImportStmtNode,
  IndexExprNode,
  LambdaNode,
  LiteralNode,
  MatchExprNode,
  MemberAccessNode,
  ProgramNode,
  ReturnNode,
  StmtNode,
  StructDeclNode,
  StructFieldNode,
  TraitDeclNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)

_PYTHON_RESERVED_INTERNAL_STEMS = frozenset(
  {
    "_sapphire_proxy_parent",
    "_sapphire_proxy_name",
    "_sapphire_proxy_target",
    "_sapphire_ref_value",
    "_sapphire_sref_cb",
    "_sapphire_wref_cb",
    "_sapphire_disposed",
    "_sapphire_destroyed_classes",
    "_sapphire_get_parent",
    "_sapphire_get_active",
    "_sapphire_ensure_cow",
    "_sp_builtins",
    "_SpEnum",
    "_SpIntEnum",
    "_sp_copy",
    "_sp_math",
    "_sp_os",
    "_sp_sys",
    "_sp_types",
  }
)


@TranspilerRegistry.register(
  aliases=["python", "py"], display_name="Python", default_extension=".py"
)
class PythonTranspiler(
  PythonStmtMixin,  # pyright: ignore[reportGeneralTypeIssues]
  PythonExprMixin,  # pyright: ignore[reportGeneralTypeIssues]
  BaseTranspiler,
):
  """AST visitor to transpile Sapphire code to Python."""

  @override
  def visit(self, node: ASTNode | None) -> Any:
    if node is not None and id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return None
    return super().visit(node)

  @override
  def _mangle_name(self, name: str) -> str:
    """Mangles Sapphire identifiers that collide with Python reserved keywords
    or internal runtime wrapper slots/aliases.

    Uses a strict bijection (`pass` -> `pass_`, `pass_` -> `pass__`, ...) so
    user identifiers ending in `_` never collide with mangled reserved words.
    """
    if not name:
      return name
    if name in ("self", "__init__", "__del__", "main"):
      return name
    stripped = name.rstrip("_")
    if (
      stripped in PYTHON_RESERVED_WORDS
      or stripped in _PYTHON_RESERVED_INTERNAL_STEMS
    ):
      return f"{name}_"
    return name

  def _mangle_dotted(self, name: str) -> str:
    """Mangles each segment of a dotted identifier (e.g. `mod.class` ->
    `mod.class_`).
    """
    if not name:
      return name
    if "." in name:
      return ".".join(self._mangle_name(part) for part in name.split("."))
    return self._mangle_name(name)

  @override
  def _resolve_var_name(self, name: str) -> str:
    """Resolves a Sapphire variable name through lexical shadowing and keyword
    mangling.
    """
    if name in self._identifier_map:
      return self._identifier_map[name]
    return self._mangle_name(name)

  def _declare_local_var(self, raw_name: str) -> str:
    """Declares a local variable in the current lexical scope, alpha-renaming if
    shadowed (including same-scope `guard` shadowing so outer RAII handles are
    never overwritten).
    """
    mangled = self._mangle_name(raw_name)
    if not self._lexical_scopes:
      return mangled
    enclosing_has = any(raw_name in scope for scope in self._lexical_scopes)
    clashes_func_global = mangled in self._current_func_globals
    if enclosing_has or clashes_func_global:
      py_name = self._next_temp_name(f"_{mangled}_s")
      self._identifier_map[raw_name] = py_name
    else:
      py_name = mangled
      if raw_name in self._identifier_map:
        self._identifier_map.pop(raw_name, None)
    self._lexical_scopes[-1].add(raw_name)
    if self._loop_vars_stack and py_name not in self._loop_vars_stack[-1]:
      self._loop_vars_stack[-1].append(py_name)
    return py_name

  def __init__(
    self,
    test_mode: bool = False,
    use_runtime_module: bool = False,
    semantic_context: Any = None,
  ):
    super().__init__(
      test_mode=test_mode,
      use_runtime_module=use_runtime_module,
      semantic_context=semantic_context,
    )
    # Python-specific metadata & scoping state
    self.struct_traits: dict[str, set[str]] = {}
    self._current_struct_name: str | None = None
    self.testing_alias: str = "testing"
    self._slotted_structs: set[str] = set()
    self._struct_slot_names: dict[str, set[str]] = {}
    self.clone_helper_counter = 0
    self._lexical_scopes: list[set[str]] = []
    self._current_func_globals: set[str] = set()
    self._loop_vars_stack: list[list[str]] = []
    self._closure_boxed_decls: set[tuple[int, int]] = set()
    self._current_return_types: list[Any] = []
    self._current_coro_yield_type: Any = None
    self._lifted_lambdas: dict[int, str] = {}
    self._lifted_clones: dict[int, str] = {}
    self.extern_vars: dict[str, str] = {}
    self.global_vars: set[str] = set()
    self._mono_fn_bodies: dict[str, str] = {}
    # Source line map: Python output line -> Sapphire source line
    self._py_lineno = 1
    self._line_map: dict[int, int] = {}
    self._mono_buf_line_map: dict[int, int] | None = None
    self._mono_buf_lineno = 0

  @override
  def _is_local_struct_type(self, st: Any) -> bool:
    """Returns True if *st* is a StructType declared in the current module."""
    from sapphire.semantics.types import StructType

    if not isinstance(st, StructType):
      return False
    local_decl = self._struct_decl_map.get(st.name)
    if local_decl is None:
      return False
    if self.semantic_context is not None:
      local_st = self.semantic_context.node_types.get(local_decl)
      if local_st is not None:
        return local_st is st
    return True

  def _has_external_ancestor(
    self, struct_name: str, _seen: set[str] | None = None
  ) -> bool:
    """Returns True if *struct_name* is external or transitively inherits an
    external struct (which may define `__slots__`).
    """
    if struct_name not in self._struct_decl_map:
      return True
    seen = set() if _seen is None else _seen
    if struct_name in seen:
      return False
    seen.add(struct_name)
    for p in self.struct_parent_names.get(struct_name, []):
      if self._has_external_ancestor(p, seen):
        return True
    return False

  def _resolve_func_return_types(self, func: Any) -> list[Any]:
    """Resolves semantic return types (falling back to AST TypeNodes)."""
    from sapphire.semantics.types import FunctionType

    inferred = self.get_inferred_type(func)
    if isinstance(inferred, FunctionType) and inferred.return_types:
      return list(inferred.return_types)
    raw = getattr(func, "return_types", None)
    if raw:
      return [self.get_inferred_type(rt) or rt for rt in raw]
    ret_single = getattr(func, "return_type", None)
    if ret_single is not None:
      return [self.get_inferred_type(ret_single) or ret_single]
    return []

  def _resolve_coro_yield_type(self, func: Any) -> Any:
    """Resolves the yield element type for a coroutine function/lambda."""
    from sapphire.semantics.types import CoroutineType

    ret_types = self._resolve_func_return_types(func)
    if ret_types:
      rt0 = ret_types[0]
      if isinstance(rt0, CoroutineType):
        return rt0.yield_type
    return None

  @override
  def newline(self) -> None:
    """Starts a new line with the current level of indentation."""
    if self.is_root_buffer:
      self._py_lineno += 1
    elif self._mono_buf_line_map is not None:
      self._mono_buf_lineno += 1
    self.emit("\n" + "  " * self.indent_level)

  def record_line(self, sp_line: int | None) -> None:
    """Records a mapping from the current Python output line to a Sapphire
    source
    line.
    """
    if sp_line is not None and sp_line > 0:
      if self.is_root_buffer:
        self._line_map[self._py_lineno] = sp_line
      elif self._mono_buf_line_map is not None:
        self._mono_buf_line_map[self._mono_buf_lineno] = sp_line

  @staticmethod
  def _is_const_default_expr(expr: Any) -> bool:
    """Returns True if *expr* is an immutable literal safe as a Python def
    default.
    """
    if isinstance(expr, LiteralNode):
      return True
    return bool(
      isinstance(expr, UnaryOpNode) and isinstance(expr.expr, LiteralNode)
    )

  def _format_param(self, p) -> str:
    pname = self._mangle_name(p.name)
    if p.default_expr:
      if getattr(p, "is_mutable", False) and p.name != "self":
        return f"{pname}=_SP_UNSET"
      if self._is_const_default_expr(p.default_expr):
        p_t = self.get_inferred_type(p.param_type) if p.param_type else None
        if self._nested_opt_wraps(p.default_expr, p_t, p.param_type) > 0:
          return f"{pname}=_SP_UNSET"
        return f"{pname}={self.capture_expr(p.default_expr)}"
      return f"{pname}=_SP_UNSET"
    return pname

  def _emit_deferred_default_inits(self, parameters: list[Any]) -> None:
    """Emits runtime initialization for non-literal and `var` default
    parameters inside the body.
    """
    for p in parameters:
      if p.name == "self" or not p.default_expr:
        continue
      is_var_param = bool(getattr(p, "is_mutable", False))
      p_t = self.get_inferred_type(p.param_type) if p.param_type else None
      wraps = self._nested_opt_wraps(p.default_expr, p_t, p.param_type)
      if (
        not is_var_param
        and wraps == 0
        and self._is_const_default_expr(p.default_expr)
      ):
        continue
      pname = self._mangle_name(p.name)
      self.newline()
      self.emit(f"if {pname} is _SP_UNSET:")
      self.indent()
      self._lift_match_expressions(p.default_expr)
      self.newline()
      if is_var_param:
        self.emit(f"{pname} = [")
        if wraps > 0:
          self.emit("_SapphireSome(" * wraps)
        self._emit_value_expr(p.default_expr)
        if wraps > 0:
          self.emit(")" * wraps)
        self.emit("]")
      else:
        self.emit(f"{pname} = ")
        if wraps > 0:
          self.emit("_SapphireSome(" * wraps)
        self._emit_value_expr(p.default_expr)
        if wraps > 0:
          self.emit(")" * wraps)
      self._drain_pending_null_vars("None")
      self.dedent()

  @override
  def transpile(self, program: ProgramNode) -> str:
    """Entry point to transpile a ProgramNode AST into Python source code
    string.
    """
    self.code = []
    self._py_lineno = 1
    self._line_map = {}
    self._lifted_matches = {}
    self._lifted_lambdas = {}
    self._lifted_clones = {}
    self._lifted_short_circuits = {}
    self._temp_name_counters = {}
    self._lexical_scopes = []
    self._identifier_map = {}
    self._current_func_globals = set()
    self._loop_vars_stack = []
    self._closure_boxed_decls = set()
    self._current_return_types = []
    self._current_coro_yield_type = None
    self._mono_fn_bodies = {}
    self._init_lowering_state()

    # 1. Output runtime preamble or shared runtime module import
    preamble = (
      PYTHON_RUNTIME_MODULE_IMPORT
      if self.use_runtime_module
      else PYTHON_RUNTIME_PREAMBLE
    )
    self.emit(preamble)
    self._py_lineno += preamble.count("\n")
    self.newline()

    # Detect testing module import alias
    self.testing_alias = "testing"
    self._slotted_structs: set[str] = set()
    self._struct_slot_names: dict[str, set[str]] = {}
    self._current_struct_name: str | None = None
    for imp in program.imports:
      if imp.path == "std.testing" or imp.path.startswith("std.testing"):
        self.testing_alias = imp.alias or imp.path.split(".")[-1]

    # 1. Imports
    for imp in program.imports:
      self.visit(imp)

    # 2. Collect impl block methods to attach to class definitions
    self._collect_struct_metadata(program, track_known_structs=False)
    self._collect_unboxed_var_params(program)
    self._collect_copyable_structs(program)
    self._compute_slotted_structs(program)

    top_level_decls = []
    has_main = False

    self.global_vars = set()
    for decl in program.declarations:
      if isinstance(decl, VarDeclNode):
        for name in decl.names:
          self.global_vars.add(self._mangle_name(name))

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
        top_level_decls.append(decl)
      elif isinstance(
        decl, (StructDeclNode, EnumDeclNode, TraitDeclNode, VarDeclNode)
      ):
        top_level_decls.append(decl)

    # Emit static-constant holder classes for generic structs declaring
    # `static let` fields (e.g. `SpatialGrid.DEFAULT_WIDTH`).
    for gdecl in generic_static_structs:
      m_name = self._mangle_name(gdecl.name)
      self.emit(f"class {m_name}:")
      self.indent_level += 1
      for f in gdecl.fields:
        if f.is_static and f.default_expr is not None:
          self.newline()
          self.emit(f"{self._mangle_name(f.name)} = ")
          self.visit(f.default_expr)
      self.indent_level -= 1
      self.newline()
      self.newline()

    # 3. Transpile all top-level declarations (types, functions, global
    # variables)
    for decl in top_level_decls:
      self.visit(decl)
      self.newline()

    # 3b. Bind default trait methods onto implementing structs
    for struct_name, bindings in self.struct_default_trait_methods.items():
      m_struct = self._mangle_name(struct_name)
      for trait_ref, m_name, modifier, _member in bindings:
        m_trait = self._mangle_dotted(trait_ref)
        m_method = self._mangle_name(m_name)
        self.newline()
        if modifier == "static":
          self.emit(
            f"{m_struct}.{m_method} = "
            f"_sp_builtins.staticmethod({m_trait}.{m_method})"
          )
        else:
          self.emit(f"{m_struct}.{m_method} = {m_trait}.{m_method}")
      self.newline()

    # 3c. Emit module-scope hoisted non-capturing lambdas
    if self._hoisted_lambdas:
      for _sym, fn_src in self._hoisted_lambdas:
        self.newline()
        self.emit(fn_src)
        self._py_lineno += fn_src.count("\n")
      self.newline()

    # 4. Transpile main call
    if has_main:
      self.newline()
      self.emit('if __name__ == "__main__":')
      self.indent()
      self.newline()
      self.emit("main()")
      self.dedent()
      self.newline()

    # 5. Transpile export manifest to __all__
    if program.export_block:
      self.visit(program.export_block)

    # 6. Emit source line map for test runner demangling
    if self.test_mode and self._line_map:
      self.newline()
      self.emit("_SP_LINE_MAP = {")
      for py_line, sp_line in sorted(self._line_map.items()):
        self.emit(f"{py_line}: {sp_line}, ")
      self.emit("}")
      self.newline()

    return self.get_output()

  # ==========================================
  # Visitor Dispatcher
  # ==========================================

  @override
  def generic_visit(self, node: ASTNode) -> None:
    raise NotImplementedError(
      f"Transpilation for visitor visit_{node.__class__.__name__} is not"
      " implemented."
    )

  # ==========================================
  # Visitor Implementations
  # ==========================================

  @override
  def visit_EnumDeclNode(self, node: EnumDeclNode) -> None:
    self.newline()
    is_string_enum = any(isinstance(m.value, str) for m in node.members)
    base_class = "_sp_builtins.str, _SpEnum" if is_string_enum else "_SpIntEnum"
    self.emit(f"class {self._mangle_name(node.name)}({base_class}):")
    self.indent()
    if not node.members:
      self.newline()
      self.emit("pass")
    else:
      current_val: Any = 0
      for member in node.members:
        self.newline()
        m_name = self._mangle_name(member.name)
        if member.value is not None:
          current_val = member.value
        elif is_string_enum:
          current_val = member.name
        if isinstance(current_val, str):
          from sapphire.common.string_escapes import (
            decode_sapphire_string,
            encode_python_string,
          )

          decoded = (
            decode_sapphire_string(current_val)
            if member.value is not None
            else current_val
          )
          self.emit(f"{m_name} = {encode_python_string(decoded)}")
        else:
          self.emit(f"{m_name} = {current_val}")
          current_val += 1
    self.dedent()
    self.newline()

  @override
  def visit_ImportStmtNode(self, node: ImportStmtNode) -> None:
    raw_alias = node.alias or node.path.split(".")[-1]
    alias = self._mangle_name(raw_alias)
    if node.path.startswith(("std.", "lib.")):
      if node.alias or "." in node.path or alias != raw_alias:
        self.emit(f"import {node.path} as {alias}")
      else:
        self.emit(f"import {node.path}")
    else:
      self.emit(
        f'{alias} = _sapphire_import_local("{node.path}", '
        '__file__ if "__file__" in _sp_builtins.globals() else None)'
      )
    self.newline()

  @override
  def visit_ExportStmtNode(self, node: ExportStmtNode) -> None:
    exported_names = []
    for spec in node.specifiers:
      exp_name = self._mangle_name(spec.exported_name)
      exported_names.append(f'"{exp_name}"')
      if spec.module_prefix:
        mod_prefix = self._mangle_dotted(spec.module_prefix)
        sym_name = self._mangle_name(spec.symbol)
        src_expr = f"{mod_prefix}.{sym_name}"
        self.newline()
        self.emit(f"{exp_name} = {src_expr}")
      elif spec.alias:
        orig_name = self._mangle_name(spec.symbol)
        if exp_name != orig_name:
          self.newline()
          self.emit(f"{exp_name} = {orig_name}")
    self.newline()
    self.emit(f"__all__ = [{', '.join(exported_names)}]")
    self.newline()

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
    needs_init_sapphire = (
      init_member is not None
      and (
        node.name in self._local_parent_names
        or node.name in self._exported_symbols
        or not all(
          f.default_expr is None or self._is_const_default_expr(f.default_expr)
          for f in flat_fields
        )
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
    export_ann = next(
      (a for a in func.annotations if a.name == "export"), None
    )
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

  def _get_call_var_slot_args(self, node: CallNode) -> list[ASTNode]:
    """Returns argument expressions passed into `var` parameter slots of
    *node*.
    """
    from sapphire.semantics.types import FunctionType

    call_res = self.get_call_resolution(node)
    boxed_slots = self._get_boxed_var_param_slots(node)
    if not call_res or not boxed_slots:
      return []
    callee_t = self.get_inferred_type(node.callee)
    param_names: list[str] = []
    if isinstance(callee_t, FunctionType):
      param_names = list(callee_t.param_names or [])
      if (
        callee_t.has_self
        and isinstance(node.callee, MemberAccessNode)
        and not self._is_struct_constructor_call(node)
      ):
        param_names = param_names[1:] if param_names else []
    elif isinstance(node.callee, IdentifierNode):
      _, _, param_names = self._resolve_base_init_signature(node)

    res: list[ASTNode] = []
    for idx, arg in enumerate(node.arguments):
      p_idx = idx
      if arg.name and param_names and arg.name in param_names:
        p_idx = param_names.index(arg.name)
      if p_idx in boxed_slots:
        res.append(arg.expr)
    return res

  def _find_assigned_globals(
    self, node: Any, local_params: set[str] | None = None
  ) -> set[str]:
    """Finds all global variables assigned within *node* without lexical local
    shadowing (including implicit writebacks from `var` arguments and mutable
    `if var`/`guard var` unwraps).
    """
    if not self.global_vars:
      return set()

    local_vars = set(local_params) if local_params else set()
    assigned: set[str] = set()

    def _mark_global(raw_name: str, current_locals: set[str]) -> None:
      m_name = self._mangle_name(raw_name)
      if (
        m_name in self.global_vars
        and m_name not in current_locals
        and raw_name not in current_locals
      ):
        assigned.add(m_name)

    def _collect_locals_and_assignments(
      n: Any, current_locals: set[str]
    ) -> None:
      if n is None:
        return
      if isinstance(n, list):
        for item in n:
          _collect_locals_and_assignments(item, current_locals)
        return
      if isinstance(n, (FuncDeclNode, LambdaNode)):
        return

      if isinstance(n, BlockNode):
        block_locals = set(current_locals)
        for stmt in n.statements:
          _collect_locals_and_assignments(stmt, block_locals)
        return

      if isinstance(n, IfNode):
        branch_locals = set(current_locals)
        for b in n.bindings:
          _collect_locals_and_assignments(b.expr, branch_locals)
          if (
            b.is_unwrap
            and b.is_mutable
            and isinstance(b.expr, IdentifierNode)
          ):
            _mark_global(b.expr.name, branch_locals)
          for name in b.let_names or [b.let_name]:
            if name:
              branch_locals.add(name)
              branch_locals.add(self._mangle_name(name))
        if n.condition:
          _collect_locals_and_assignments(n.condition, branch_locals)
        _collect_locals_and_assignments(n.then_block, set(branch_locals))
        if n.else_block:
          _collect_locals_and_assignments(n.else_block, set(current_locals))
        return

      if isinstance(n, ForNode):
        _collect_locals_and_assignments(n.iterable, current_locals)
        loop_locals = set(current_locals)
        if n.val_var:
          loop_locals.add(n.val_var)
          loop_locals.add(self._mangle_name(n.val_var))
        if n.key_var:
          loop_locals.add(n.key_var)
          loop_locals.add(self._mangle_name(n.key_var))
        _collect_locals_and_assignments(n.block, loop_locals)
        return

      if isinstance(n, WhileNode):
        _collect_locals_and_assignments(n.condition, current_locals)
        _collect_locals_and_assignments(n.block, set(current_locals))
        return

      if isinstance(n, VarDeclNode):
        for expr in n.exprs or []:
          _collect_locals_and_assignments(expr, current_locals)
        for name in n.names:
          current_locals.add(name)
          current_locals.add(self._mangle_name(name))
        return

      if isinstance(n, GuardStmtNode):
        for clause in n.clauses:
          if clause.binding:
            _collect_locals_and_assignments(clause.binding.expr, current_locals)
            if (
              clause.binding.is_unwrap
              and clause.binding.is_mutable
              and isinstance(clause.binding.expr, IdentifierNode)
            ):
              _mark_global(clause.binding.expr.name, current_locals)
            for name in clause.binding.let_names or [clause.binding.let_name]:
              if name:
                current_locals.add(name)
                current_locals.add(self._mangle_name(name))
          elif clause.condition:
            _collect_locals_and_assignments(clause.condition, current_locals)
        _collect_locals_and_assignments(n.else_block, set(current_locals))
        return

      if isinstance(n, AssignmentNode):
        for t in n.targets:
          if isinstance(t, IdentifierNode):
            _mark_global(t.name, current_locals)
      elif isinstance(n, CallNode):
        for var_arg in self._get_call_var_slot_args(n):
          if isinstance(var_arg, IdentifierNode):
            _mark_global(var_arg.name, current_locals)

      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, list):
            for item in v:
              _collect_locals_and_assignments(item, current_locals)
          elif isinstance(v, ASTNode):
            _collect_locals_and_assignments(v, current_locals)

    _collect_locals_and_assignments(node, set(local_vars))
    return assigned

  @override
  def visit_TraitDeclNode(self, node: TraitDeclNode) -> None:
    default_members = [m for m in node.members if m.body is not None]
    cls_name = self._mangle_name(node.name)
    self.newline()
    self.emit(f"class {cls_name}:")
    self.indent()
    if not default_members:
      # Emit an empty placeholder class even for pure abstract traits so that
      # cross-module trait aliases (`let T = mod.Trait;`), re-exports
      # (`export { mod.Trait }`), and `__all__` entries resolve cleanly at
      # import time instead of raising AttributeError in Python. (In Lua,
      # indexing a missing table key yields nil, whereas Python raises
      # AttributeError.)
      self.newline()
      self.emit("pass")
    else:
      for member in default_members:
        synth_func = FuncDeclNode(
          member.name,
          member.parameters,
          member.return_types,
          member.body,
          annotations=member.annotations,
        )
        synth_member = ImplMemberNode(member.modifier, synth_func)
        self.visit_ImplMemberNode(synth_member)
    self.dedent()
    self.newline()

  @override
  def visit_FuncDeclNode(self, node: FuncDeclNode) -> None:
    is_test_func = any(a.name == "test" for a in node.annotations)
    if is_test_func and not self.test_mode:
      return

    self.newline()
    fn_name = self._mangle_name(node.name)
    params = [self._format_param(p) for p in node.parameters]
    raw_params = [self._mangle_name(p.name) for p in node.parameters]
    param_raw_names = {p.name for p in node.parameters}

    prev_scopes = self._lexical_scopes
    prev_id_map = self._identifier_map
    prev_var_boxes = self._var_param_boxes
    prev_func_globals = self._current_func_globals
    prev_loop_vars = self._loop_vars_stack
    prev_plain = self._plain_local_containers
    prev_ret_types = self._current_return_types
    prev_coro_yield_t = self._current_coro_yield_type
    assigned_globals = self._find_assigned_globals(
      node.body, local_params=set(raw_params)
    )
    self._lexical_scopes = [set(param_raw_names)]
    self._identifier_map = {}
    self._var_param_boxes = {}
    export_ann = next(
      (a for a in node.annotations if a.name == "export"), None
    )
    # Non-reassigned mutable container `var` parameters on module-private
    # functions use the unboxed pass-by-reference ABI (eliminating `[x]` list
    # box allocations and `p[0]` subscripting in CPython).
    unboxed_names = self._unboxed_var_params_by_decl.get(id(node), set())
    if not export_ann:
      for p in node.parameters:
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
    self._current_return_types = self._resolve_func_return_types(node)
    self._current_coro_yield_type = self._resolve_coro_yield_type(node)
    self._in_function_depth += 1
    try:
      if is_coroutine_func(node):
        gen_name = f"_sp_gen_{fn_name}"
        needs_dummy_yield = not self._body_has_coroutine_yield(node.body)
        self.emit(f"def {gen_name}({', '.join(raw_params)}):")
        self.indent()
        if assigned_globals:
          self.newline()
          self.emit(f"global {', '.join(sorted(assigned_globals))}")
        self.visit(node.body)
        if needs_dummy_yield:
          self.newline()
          self.emit("if False: yield")
        self.dedent()
        self.newline()
        self.emit(f"def {fn_name}({', '.join(params)}):")
        self.indent()
        self._emit_deferred_default_inits(node.parameters)
        self.newline()
        if raw_params:
          self.emit(
            f"return _SapphireCoroutine({gen_name}, {', '.join(raw_params)})"
          )
        else:
          self.emit(f"return _SapphireCoroutine({gen_name})")
        self.dedent()
      elif node.is_monomorphized and not export_ann:
        prev_mono_map = self._mono_buf_line_map
        prev_mono_line = self._mono_buf_lineno
        local_line_map: dict[int, int] = {}
        self._mono_buf_line_map = local_line_map
        self._mono_buf_lineno = 0
        try:
          with self.scoped_buffer() as buf:
            self.emit(f"({', '.join(params)}):")
            self.indent()
            if assigned_globals:
              self.newline()
              self.emit(f"global {', '.join(sorted(assigned_globals))}")
            self._emit_deferred_default_inits(node.parameters)
            self.visit(node.body)
            self.dedent()
            sig_and_body = buf.get_output()
        finally:
          self._mono_buf_line_map = prev_mono_map
          self._mono_buf_lineno = prev_mono_line
        if fn_name not in sig_and_body:
          prev_fn = self._mono_fn_bodies.get(sig_and_body)
          if prev_fn is not None:
            self.emit(f"{fn_name} = {prev_fn}")
          else:
            self._mono_fn_bodies[sig_and_body] = fn_name
            if self.is_root_buffer:
              for rel_line, sp_line in local_line_map.items():
                self._line_map[self._py_lineno + rel_line] = sp_line
            self.emit(f"def {fn_name}{sig_and_body}")
            if self.is_root_buffer:
              self._py_lineno += sig_and_body.count("\n")
        else:
          if self.is_root_buffer:
            for rel_line, sp_line in local_line_map.items():
              self._line_map[self._py_lineno + rel_line] = sp_line
          self.emit(f"def {fn_name}{sig_and_body}")
          if self.is_root_buffer:
            self._py_lineno += sig_and_body.count("\n")
      else:
        self.emit(f"def {fn_name}({', '.join(params)}):")
        self.indent()
        if assigned_globals:
          self.newline()
          self.emit(f"global {', '.join(sorted(assigned_globals))}")
        self._emit_deferred_default_inits(node.parameters)
        self.visit(node.body)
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
    if export_ann:
      target_path = export_ann.arg or fn_name
      if "." in target_path:
        self.newline()
        self.emit("try:")
        self.indent()
        self.newline()
        self.emit(f"{target_path} = {fn_name}")
        self.dedent()
        self.newline()
        self.emit(
          "except (_sp_builtins.NameError, _sp_builtins.AttributeError):"
        )
        self.indent()
        self.newline()
        self.emit("pass")
        self.dedent()
      elif target_path != fn_name:
        self.newline()
        self.emit(f"{target_path} = {fn_name}")

  def _visit_statements(self, statements: list[StmtNode]) -> bool:
    """Emits *statements*, guarding post-yield tails inside `match` arms.

    Returns True if any `if not _match_done:` tail guard was opened (meaning
    a trailing `ReturnNode` is conditional rather than unconditional).
    """
    done_flag = self._current_match_done_flag
    guarded_depth = 0
    try:
      for idx, stmt in enumerate(statements):
        self.visit(stmt)
        if not isinstance(stmt, ReturnNode):
          self._drain_pending_null_vars("None")
        if (
          done_flag
          and idx < len(statements) - 1
          and self._stmt_contains_match_yield(stmt)
        ):
          self.newline()
          self.emit(f"if not {done_flag}:")
          self.indent()
          self._branch_depth += 1
          self.destructor_stack.append([])
          guarded_depth += 1
    finally:
      has_returned = bool(statements and isinstance(statements[-1], ReturnNode))
      for _ in range(guarded_depth):
        tail_destructors = self.destructor_stack.pop()
        if not has_returned:
          for var_name in reversed(tail_destructors):
            if var_name not in self.moved_vars:
              self.newline()
              self.emit(f"_sapphire_del({var_name})")
        for var_name in tail_destructors:
          self.moved_vars.discard(var_name)
          self._var_branch_depth.pop(var_name, None)
        self._branch_depth -= 1
        self.dedent()
    return guarded_depth > 0

  def _emit_python_struct_copy_helper(
    self,
    node: StructDeclNode,
    cls_name: str,
    flat_fields: list[Any],
  ) -> None:
    """Emits a specialized field-wise `@staticmethod` `_sp_copy` helper
    for acyclic value structs (flat and composite).

    Rationale: Generic `_sapphire_copy` allocates a cycle-tracking `_seen = {}`
    dict and reflects over `__slots__` / `__dict__` with `hasattr` / `getattr`
    / `object.__setattr__` on every copy. Dispatching each field by its static
    `FieldCopyStrategy` (`v.f`, `Inner._sp_copy(v.f, _copy_refs)`, `v.f.copy()`,
    or `_sapphire_copy(v.f, None, _copy_refs)`) eliminates reflection overhead
    while preserving exact `_copy_refs` semantics for both `copy expr` (`True`)
    and value-copy assignments (`False`).
    """
    from sapphire.code_gen.base_transpiler_lowering import FieldCopyStrategy
    from sapphire.semantics.types import StructType

    st_t = (
      self.semantic_context.symbol_table.lookup_type(node.name)
      if self.semantic_context is not None
      else None
    )
    st_fields = st_t.fields if isinstance(st_t, StructType) else {}

    self.newline()
    self.emit("@_sp_builtins.staticmethod")
    self.newline()
    self.emit("def _sp_copy(v, _copy_refs=True):")
    self.indent()
    self.newline()
    self.emit(f"if v is None or v is {cls_name}:")
    self.indent()
    self.newline()
    self.emit("return v")
    self.dedent()
    self.newline()
    self.emit("v = _sapphire_unwrap_read(v)")
    self.newline()
    self.emit(f"c = {cls_name}.__new__({cls_name})")
    for f in flat_fields:
      m_f = self._mangle_name(f.name)
      f_obj = st_fields.get(f.name)
      if f_obj is None:
        expr = f"v.{m_f}"
      else:
        strategy, inner_struct, is_opt = self._classify_struct_copy_field(
          f_obj.field_type
        )
        if strategy is FieldCopyStrategy.DIRECT:
          expr = f"v.{m_f}"
        elif (
          strategy is FieldCopyStrategy.NESTED_STRUCT_COPY
          and inner_struct is not None
        ):
          inner_cls = self._mangle_dotted(inner_struct.name)
          if is_opt:
            expr = (
              f"None if v.{m_f} is None "
              f"else {inner_cls}._sp_copy(v.{m_f}, _copy_refs)"
            )
          else:
            expr = f"{inner_cls}._sp_copy(v.{m_f}, _copy_refs)"
        elif strategy in (
          FieldCopyStrategy.FLAT_ARRAY,
          FieldCopyStrategy.FLAT_MAP,
        ):
          if is_opt:
            expr = f"None if v.{m_f} is None else v.{m_f}.copy()"
          else:
            expr = f"v.{m_f}.copy()"
        else:
          expr = f"_sapphire_copy(v.{m_f}, None, _copy_refs)"
      self.newline()
      self.emit(f"c.{m_f} = {expr}")
    self.newline()
    self.emit("return c")
    self.dedent()


Transpiler = PythonTranspiler
