"""Code generator to transpile Sapphire AST into executable Python code.

This module implements an AST visitor that formats and outputs Python code
corresponding to the semantic behavior of Sapphire, including a runtime header
for prototypal inheritance delegation.
"""

from typing import Any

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
  MatchExprNode,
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


@TranspilerRegistry.register(
  aliases=["python", "py"], display_name="Python", default_extension=".py"
)
class PythonTranspiler(
  PythonStmtMixin,  # pyright: ignore[reportGeneralTypeIssues]
  PythonExprMixin,  # pyright: ignore[reportGeneralTypeIssues]
  BaseTranspiler,
):
  """AST visitor to transpile Sapphire code to Python."""

  def _mangle_name(self, name: str) -> str:
    """Mangles Sapphire identifiers that collide with Python reserved keywords.

    Uses a strict bijection (`pass` -> `pass_`, `pass_` -> `pass__`, ...) so
    user identifiers ending in `_` never collide with mangled reserved words.
    """
    if not name:
      return name
    if name in ("self", "__init__", "__del__", "main"):
      return name
    stripped = name.rstrip("_")
    if stripped in PYTHON_RESERVED_WORDS:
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

  def _resolve_var_name(self, name: str) -> str:
    """Resolves a Sapphire variable name through lexical shadowing and keyword
    mangling.
    """
    if name in self._identifier_map:
      return self._identifier_map[name]
    return self._mangle_name(name)

  def _declare_local_var(self, raw_name: str) -> str:
    """Declares a local variable in the current lexical scope, alpha-renaming if
    shadowed.
    """
    mangled = self._mangle_name(raw_name)
    if not self._lexical_scopes:
      return mangled
    enclosing_has = any(
      raw_name in scope for scope in self._lexical_scopes[:-1]
    )
    clashes_func_global = mangled in self._current_func_globals
    if enclosing_has or clashes_func_global:
      py_name = self._next_temp_name(f"_{mangled}_s")
      self._identifier_map[raw_name] = py_name
    else:
      py_name = mangled
      if raw_name in self._identifier_map:
        self._identifier_map.pop(raw_name, None)
    self._lexical_scopes[-1].add(raw_name)
    if self._loop_vars_stack:
      if py_name not in self._loop_vars_stack[-1]:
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
    self._lifted_lambdas: dict[int, str] = {}
    self._lifted_clones: dict[int, str] = {}
    self.extern_vars: dict[str, str] = {}
    self.global_vars: set[str] = set()
    self._mono_fn_bodies: dict[str, str] = {}
    # Source line map: Python output line -> Sapphire source line
    self._py_lineno = 1
    self._line_map: dict[int, int] = {}

  def newline(self) -> None:
    """Starts a new line with the current level of indentation."""
    if self.is_root_buffer:
      self._py_lineno += 1
    self.emit("\n" + "  " * self.indent_level)

  def record_line(self, sp_line: int | None) -> None:
    """Records a mapping from the current Python output line to a Sapphire
    source
    line.
    """
    if sp_line is not None and sp_line > 0:
      self._line_map[self._py_lineno] = sp_line

  @staticmethod
  def _is_const_default_expr(expr: Any) -> bool:
    """Returns True if *expr* is an immutable literal safe as a Python def
    default.
    """
    if isinstance(expr, LiteralNode):
      return True
    if isinstance(expr, UnaryOpNode) and isinstance(expr.expr, LiteralNode):
      return True
    return False

  def _format_param(self, p) -> str:
    pname = self._mangle_name(p.name)
    if p.default_expr:
      if getattr(p, "is_mutable", False) and p.name != "self":
        return f"{pname}=_SP_UNSET"
      if self._is_const_default_expr(p.default_expr):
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
      if not is_var_param and self._is_const_default_expr(p.default_expr):
        continue
      pname = self._mangle_name(p.name)
      self.newline()
      self.emit(f"if {pname} is _SP_UNSET:")
      self.indent()
      self._lift_match_expressions(p.default_expr)
      self.newline()
      if is_var_param:
        self.emit(f"{pname} = [")
        self._emit_value_expr(p.default_expr)
        self.emit("]")
      else:
        self.emit(f"{pname} = ")
        self._emit_value_expr(p.default_expr)
      self._drain_pending_null_vars("None")
      self.dedent()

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
    self._mono_fn_bodies = {}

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
        self.testing_alias = imp.alias if imp.alias else imp.path.split(".")[-1]

    # 1. Imports
    for imp in program.imports:
      self.visit(imp)

    # 2. Collect impl block methods to attach to class definitions
    self._collect_struct_metadata(program, track_known_structs=False)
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
            f"{m_struct}.{m_method} = staticmethod({m_trait}.{m_method})"
          )
        else:
          self.emit(f"{m_struct}.{m_method} = {m_trait}.{m_method}")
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

  def generic_visit(self, node: ASTNode) -> None:
    raise NotImplementedError(
      f"Transpilation for visitor visit_{node.__class__.__name__} is not"
      " implemented."
    )

  # ==========================================
  # Visitor Implementations
  # ==========================================

  def visit_EnumDeclNode(self, node: EnumDeclNode) -> None:
    self.newline()
    is_string_enum = any(isinstance(m.value, str) for m in node.members)
    base_class = "str, Enum" if is_string_enum else "IntEnum"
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
          escaped = current_val.replace("\\", "\\\\").replace('"', '\\"')
          self.emit(f'{m_name} = "{escaped}"')
        else:
          self.emit(f"{m_name} = {current_val}")
          current_val += 1
    self.dedent()
    self.newline()

  def visit_ImportStmtNode(self, node: ImportStmtNode) -> None:
    raw_alias = node.alias if node.alias else node.path.split(".")[-1]
    alias = self._mangle_name(raw_alias)
    if node.path.startswith(("std.", "lib.")):
      if node.alias or "." in node.path or alias != raw_alias:
        self.emit(f"import {node.path} as {alias}")
      else:
        self.emit(f"import {node.path}")
    else:
      self.emit(
        f'{alias} = _sapphire_import_local("{node.path}", '
        '__file__ if "__file__" in globals() else None)'
      )
    self.newline()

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
    prev_func_globals = self._current_func_globals
    prev_loop_vars = self._loop_vars_stack
    prev_plain = self._plain_local_containers
    assigned_globals = self._find_assigned_globals(
      func.body, local_params=set(raw_params)
    )
    self._lexical_scopes = [set(param_raw_names)]
    self._identifier_map = {}
    self._current_func_globals = set(assigned_globals)
    self._loop_vars_stack = []
    self._plain_local_containers = set()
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
            self.newline()
            self.emit(
              f"self.{self._mangle_name(f.name)} = {self.capture_expr(d_expr)}"
            )
      else:
        for p in node.parent_names or []:
          p_m = self._mangle_dotted(p)
          self.newline()
          self.emit(
            f"{p_m}._init_fields(self) if hasattr({p_m}, '_init_fields') "
            f"else {p_m}.__init__(self)"
          )
        for f in instance_fields:
          d_expr = f.default_expr or get_default_value_for_type_node(
            f.field_type
          )
          if d_expr:
            self.newline()
            self.emit(
              f"self.{self._mangle_name(f.name)} = {self.capture_expr(d_expr)}"
            )
      self._emit_deferred_default_inits(func.parameters)
      if func.base_initializers:
        for base_init in func.base_initializers:
          self.newline()
          args_list = ["self"]
          for arg in base_init.arguments:
            val = self.capture_expr(arg.expr)
            if arg.name:
              args_list.append(f"{self._mangle_name(arg.name)}={val}")
            else:
              args_list.append(val)
          assert isinstance(base_init.callee, IdentifierNode)
          base_name = self._mangle_dotted(base_init.callee.name)
          self.emit(f"{base_name}._init_sapphire({', '.join(args_list)})")
      self.visit(func.body)
      self.dedent()
    finally:
      self._lexical_scopes = prev_scopes
      self._identifier_map = prev_id_map
      self._current_func_globals = prev_func_globals
      self._loop_vars_stack = prev_loop_vars
      self._plain_local_containers = prev_plain

  def visit_StructDeclNode(self, node: StructDeclNode) -> None:
    from sapphire.semantics.types import StructType

    is_proto = node.is_prototype
    traits = self.struct_traits.get(node.name, set())
    is_test_case = any("TestCase" in t for t in traits)
    test_base = f"{self.testing_alias}.TestCase"
    cls_name = self._mangle_name(node.name)

    raw_parents = list(node.parent_names or [])
    ext_parents = [p for p in raw_parents if p not in self._struct_decl_map]
    defer_multi_parents: list[str] = []
    if len(raw_parents) > 1 and len(ext_parents) >= 2:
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
      else ("SapphireObject" if is_proto else "object")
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
        self.newline()
        default_code = self.capture_expr(f.default_expr)
        self.emit(f"{self._mangle_name(f.name)} = {default_code}")

    flat_fields, all_parents_local = self._get_flattened_struct_fields(node)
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
              self.newline()
              self.emit(
                f"self.{self._mangle_name(f.name)} = "
                f"{self.capture_expr(d_expr)}"
              )
        else:
          for p in raw_parents:
            p_m = self._mangle_dotted(p)
            self.newline()
            self.emit(
              f"{p_m}._init_fields(self) if hasattr({p_m}, '_init_fields') "
              f"else {p_m}.__init__(self)"
            )
          for f in instance_fields:
            d_expr = f.default_expr or get_default_value_for_type_node(
              f.field_type
            )
            if d_expr:
              self.newline()
              self.emit(
                f"self.{self._mangle_name(f.name)} = "
                f"{self.capture_expr(d_expr)}"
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
            f"{p_m}._init_fields(self) if hasattr({p_m}, '_init_fields') "
            f"else {p_m}.__init__(self)"
          )
          emitted_if = True
        for f in instance_fields:
          d_expr = f.default_expr or get_default_value_for_type_node(
            f.field_type
          )
          if d_expr:
            self.newline()
            self.emit(
              f"self.{self._mangle_name(f.name)} = {self.capture_expr(d_expr)}"
            )
            emitted_if = True
        if not emitted_if:
          self.newline()
          self.emit("pass")
        self.dedent()
    elif all_parents_local:
      sig_parts = ["self"]
      deferred_defaults: list[tuple[str, str]] = []
      for f in flat_fields:
        m_f = self._mangle_name(f.name)
        d_expr = f.default_expr or get_default_value_for_type_node(f.field_type)
        if d_expr is None:
          sig_parts.append(f"{m_f}=None")
        elif self._is_const_default_expr(d_expr):
          sig_parts.append(f"{m_f}={self.capture_expr(d_expr)}")
        else:
          sig_parts.append(f"{m_f}=_SP_UNSET")
          deferred_defaults.append((m_f, self.capture_expr(d_expr)))
      deferred_map = dict(deferred_defaults)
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
        self.newline()
        if m_f in deferred_map:
          self.emit(
            f"self.{m_f} = {deferred_map[m_f]} if {m_f} is _SP_UNSET else {m_f}"
          )
        else:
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
            self.newline()
            if d_expr is not None and not self._is_const_default_expr(d_expr):
              d_code = self.capture_expr(d_expr)
              self.emit(
                f"self.{m_f} = {d_code} if {m_f} is _SP_UNSET else {m_f}"
              )
            else:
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
            self.newline()
            self.emit(
              f"self.{self._mangle_name(f.name)} = {self.capture_expr(d_expr)}"
            )
        self.newline()
        self.emit("for k, v in kwargs.items():")
        self.indent()
        self.newline()
        self.emit("setattr(self, k, v)")
        self.dedent()
        self.dedent()

    if node.name in self._flat_value_structs:
      self.newline()
      self.emit("@staticmethod")
      self.newline()
      self.emit("def _sp_copy(v):")
      self.indent()
      self.newline()
      self.emit(f"if v is {cls_name}:")
      self.indent()
      self.newline()
      self.emit("return v")
      self.dedent()
      self.newline()
      self.emit(f"c = {cls_name}.__new__({cls_name})")
      for f in flat_fields:
        m_f = self._mangle_name(f.name)
        self.newline()
        self.emit(f"c.{m_f} = v.{m_f}")
      self.newline()
      self.emit("return c")
      self.dedent()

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
      "_sp_destroyed = getattr(self, '_sapphire_destroyed_classes_', None)"
    )
    self.newline()
    self.emit("if _sp_destroyed is None:")
    self.indent()
    self.newline()
    self.emit("_sp_destroyed = set()")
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
      self.emit(f"if type(self) is {cls_name}:")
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
        if not k.startswith("_") and isinstance(v, (ASTNode, list)):
          if cls._body_has_coroutine_yield(v):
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
        if not k.startswith("_") and isinstance(v, (ASTNode, list)):
          if cls._body_has_return(v):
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
        f"_sapphire_del(getattr(self, '{self._mangle_name(f_name)}', None))"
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

  def visit_StructFieldNode(self, node: StructFieldNode) -> None:
    # Fields are dynamically initialized in __init__, so we do not declare them
    # at class level.
    pass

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
    assigned_globals = self._find_assigned_globals(
      func.body, local_params=set(raw_params)
    )
    self._lexical_scopes = [set(param_raw_names)]
    self._identifier_map = {}
    self._var_param_boxes = {}
    for p in func.parameters:
      if p.name != "self" and getattr(p, "is_mutable", False):
        mangled_p = self._mangle_name(p.name)
        self._var_param_boxes[p.name] = mangled_p
        self._identifier_map[p.name] = f"{mangled_p}[0]"
    self._current_func_globals = set(assigned_globals)
    self._loop_vars_stack = []
    self._plain_local_containers = set()
    try:
      cur_struct = self._current_struct_name
      cur_cls = self._mangle_name(cur_struct) if cur_struct else ""
      if is_coroutine_func(func):
        needs_dummy_yield = not self._body_has_coroutine_yield(func.body)
        if cur_cls:
          gen_name = f"_sp_gen_{func_name}"
          self.newline()
          if node.modifier == "static":
            self.emit("@staticmethod")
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
            self.emit("@staticmethod")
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
            self.emit("@staticmethod")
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
          self.emit("@staticmethod")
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
          for base_init in func.base_initializers:
            self.newline()
            args_list = ["self"]
            for arg in base_init.arguments:
              val = self.capture_expr(arg.expr)
              if arg.name:
                args_list.append(f"{self._mangle_name(arg.name)}={val}")
              else:
                args_list.append(val)
            assert isinstance(base_init.callee, IdentifierNode)
            base_name = self._mangle_dotted(base_init.callee.name)
            args_str = ", ".join(args_list)
            self.emit(f"{base_name}._init_sapphire({args_str})")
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
      self._lexical_scopes = prev_scopes
      self._identifier_map = prev_id_map
      self._var_param_boxes = prev_var_boxes
      self._current_func_globals = prev_func_globals
      self._loop_vars_stack = prev_loop_vars
      self._plain_local_containers = prev_plain

    export_ann = next(
      (a for a in func.annotations if a.name == "export"),
      None,
    )
    if export_ann and export_ann.arg:
      alias_name = self._mangle_name(export_ann.arg)
      if alias_name != func_name:
        self.newline()
        self.emit(f"{alias_name} = {func_name}")

  def _find_assigned_globals(
    self, node: Any, local_params: set[str] | None = None
  ) -> set[str]:
    """Finds all global variables assigned within *node* without lexical local
    shadowing.
    """
    if not self.global_vars:
      return set()

    local_vars = set(local_params) if local_params else set()
    assigned: set[str] = set()

    def _collect_locals_and_assignments(
      n: Any, current_locals: set[str]
    ) -> None:
      if n is None:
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
            for name in clause.binding.let_names or [clause.binding.let_name]:
              if name:
                current_locals.add(name)
                current_locals.add(self._mangle_name(name))
          elif clause.condition:
            _collect_locals_and_assignments(clause.condition, current_locals)
        _collect_locals_and_assignments(n.else_block, set(current_locals))
        return

      if isinstance(n, AssignmentNode):
        targets = n.targets
        for t in targets:
          if isinstance(t, IdentifierNode):
            m_name = self._mangle_name(t.name)
            if (
              m_name in self.global_vars
              and m_name not in current_locals
              and t.name not in current_locals
            ):
              assigned.add(m_name)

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
    assigned_globals = self._find_assigned_globals(
      node.body, local_params=set(raw_params)
    )
    self._lexical_scopes = [set(param_raw_names)]
    self._identifier_map = {}
    self._var_param_boxes = {}
    export_ann = next(
      (a for a in node.annotations if a.name == "export"), None
    )
    if not export_ann:
      for p in node.parameters:
        if p.name != "self" and getattr(p, "is_mutable", False):
          mangled_p = self._mangle_name(p.name)
          self._var_param_boxes[p.name] = mangled_p
          self._identifier_map[p.name] = f"{mangled_p}[0]"
    self._current_func_globals = set(assigned_globals)
    self._loop_vars_stack = []
    self._plain_local_containers = set()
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
        if fn_name not in sig_and_body:
          prev_fn = self._mono_fn_bodies.get(sig_and_body)
          if prev_fn is not None:
            self.emit(f"{fn_name} = {prev_fn}")
          else:
            self._mono_fn_bodies[sig_and_body] = fn_name
            self.emit(f"def {fn_name}{sig_and_body}")
            if self.is_root_buffer:
              self._py_lineno += sig_and_body.count("\n")
        else:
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
        prev_ret_types = getattr(self, "_current_return_types", [])
        self._current_return_types = list(node.return_types or [])
        try:
          self.visit(node.body)
        finally:
          self._current_return_types = prev_ret_types
        self.dedent()
    finally:
      self._lexical_scopes = prev_scopes
      self._identifier_map = prev_id_map
      self._var_param_boxes = prev_var_boxes
      self._current_func_globals = prev_func_globals
      self._loop_vars_stack = prev_loop_vars
      self._plain_local_containers = prev_plain
    if export_ann:
      target_path = export_ann.arg if export_ann.arg else fn_name
      if "." in target_path:
        self.newline()
        self.emit("try:")
        self.indent()
        self.newline()
        self.emit(f"{target_path} = {fn_name}")
        self.dedent()
        self.newline()
        self.emit("except (NameError, AttributeError):")
        self.indent()
        self.newline()
        self.emit("pass")
        self.dedent()
      elif target_path != fn_name:
        self.newline()
        self.emit(f"{target_path} = {fn_name}")

  def _visit_statements(self, statements: list[StmtNode]) -> None:
    done_flag = self._current_match_done_flag
    guarded_depth = 0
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
        guarded_depth += 1
    for _ in range(guarded_depth):
      self.dedent()


Transpiler = PythonTranspiler
