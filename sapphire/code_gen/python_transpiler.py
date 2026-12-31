"""Code generator to transpile Sapphire AST into executable Python code.


This module implements an AST visitor that formats and outputs Python code
corresponding to the semantic behavior of Sapphire, including a runtime header
for prototypal inheritance delegation.
"""

from __future__ import annotations

from typing import Any, override

from sapphire.code_gen.base_transpiler import (
  BaseTranspiler,
  is_coroutine_func,
)
from sapphire.code_gen.python_decl_emitter import PythonDeclMixin
from sapphire.code_gen.python_expr_emitter import PythonExprMixin
from sapphire.code_gen.python_impl_emitter import PythonImplMixin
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
  LambdaNode,
  LiteralNode,
  MemberAccessNode,
  ProgramNode,
  ReturnNode,
  StmtNode,
  StructDeclNode,
  TraitDeclNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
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
  PythonDeclMixin,  # pyright: ignore[reportGeneralTypeIssues]
  PythonImplMixin,  # pyright: ignore[reportGeneralTypeIssues]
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
    """Resolves a Sapphire variable name through identifier remappings (such as
    `var` parameter boxes and `clone` `self`) and keyword mangling.
    """
    if name in self._identifier_map:
      return self._identifier_map[name]
    return self._mangle_name(name)

  def _declare_local_var(self, raw_name: str) -> str:
    """Declares a local variable in the current lexical scope.

    Inner variable shadowing is forbidden by `shadowing_checker.py`, so
    `_lexical_scopes` is retained for Python `nonlocal` closure analysis rather
    than alpha-renaming. Repeated wildcard discards (`_`) still allocate a
    fresh `_discard` temp while an active RAII `_` handle is live so it is
    never overwritten before scope exit.
    """
    mangled = self._mangle_name(raw_name)
    if not self._lexical_scopes:
      return mangled
    if raw_name == "_" and self._is_active_destructible_var("_"):
      py_name = self._next_temp_name("_discard")
    else:
      py_name = mangled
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
  def scoped_function_state(self):
    """Snapshots/restores shared emitter state plus Python per-function fields.
    """
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
      saved_func_globals = self._current_func_globals
      saved_loop_vars = self._loop_vars_stack
      saved_plain = self._plain_local_containers
      saved_ret_types = self._current_return_types
      saved_coro_yield = self._current_coro_yield_type
      self._current_func_globals = set()
      self._loop_vars_stack = []
      self._plain_local_containers = set()
      self._current_return_types = []
      self._current_coro_yield_type = None
      try:
        with BaseTranspiler.scoped_function_state(self):
          yield
      finally:
        self._current_func_globals = saved_func_globals
        self._loop_vars_stack = saved_loop_vars
        self._plain_local_containers = saved_plain
        self._current_return_types = saved_ret_types
        self._current_coro_yield_type = saved_coro_yield

    return _ctx()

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
      if self._is_var_param(p) and p.name != "self":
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
      is_var_param = self._is_var_param(p)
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
        isinstance(decl, (FuncDeclNode, ImplBlockNode, TraitDeclNode))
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
            b.is_unwrap and b.is_mutable and isinstance(b.expr, IdentifierNode)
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
        for var_arg in self._get_call_mutated_ident_args(n):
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
    export_ann = next((a for a in node.annotations if a.name == "export"), None)
    # Non-reassigned mutable container `var` parameters on module-private
    # functions use the unboxed pass-by-reference ABI (eliminating `[x]` list
    # box allocations and `p[0]` subscripting in CPython).
    unboxed_names = self._unboxed_var_params_by_decl.get(id(node), set())
    self._setup_py_func_params(
      node.parameters,
      node.body,
      unboxed_names=set() if export_ann else unboxed_names,
      skip_boxing=bool(export_ann),
    )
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

  def _emit_struct_helpers(
    self,
    node: StructDeclNode,
    cls_name: str,
    flat_fields: list[Any],
    all_parents_local: bool,
  ) -> None:
    """Emits `_sp_copy` and structural `__eq__` on Python structs."""
    if node.name in self._copyable_structs:
      self._emit_python_struct_copy_helper(node, cls_name, flat_fields)
    if not node.is_prototype:
      self._emit_python_struct_eq_method(
        cls_name, flat_fields, all_parents_local
      )

  def _emit_python_struct_eq_method(
    self,
    cls_name: str,
    flat_fields: list[Any],
    all_parents_local: bool,
  ) -> None:
    """Emits structural `__eq__` for value structs (protos keep identity)."""
    if all_parents_local:
      if flat_fields:
        cmps = " and ".join(
          f"_sapphire_eq(self.{self._mangle_name(f.name)}, "
          f"other.{self._mangle_name(f.name)})"
          for f in flat_fields
        )
        ret_expr = f"({cmps})"
      else:
        ret_expr = "True"
    else:
      ret_expr = "_sapphire_struct_eq(self, other)"
    pad = "  " * self.indent_level
    lines = (
      "def __eq__(self, other):",
      "  if _sp_builtins.type(other) is _LazyCoWProxy:",
      "    other = other._sapphire_get_active_()",
      f"  if _sp_builtins.type(other) is not {cls_name}:",
      "    return False",
      f"  return {ret_expr}",
    )
    self.emit("".join(f"\n{pad}{line}" for line in lines))


Transpiler = PythonTranspiler
