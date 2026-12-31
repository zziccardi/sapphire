"""Unused import and unused variable semantic lint pass for Sapphire."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sapphire.common.error_codes import WarningCode
from sapphire.parser.ast import (
  ArrayLiteralNode,
  ArrayTypeNode,
  AssignmentNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  EnumDeclNode,
  ExprStmtNode,
  ForNode,
  FuncDeclNode,
  FunctionTypeNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  ImplBlockNode,
  ImportStmtNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  MapLiteralNode,
  MapTypeNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  ProgramNode,
  ReturnNode,
  StructDeclNode,
  StructInitializerNode,
  TernaryExprNode,
  TraitDeclNode,
  TypeNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)
from sapphire.semantics.arena_helpers import type_has_destructor
from sapphire.semantics.lints import node_for_span as _node_for_span
from sapphire.semantics.symbol_table import (
  ModuleSymbol,
  MultiReturnType,
  Type,
  VariableSymbol,
)


def _type_has_destructor(t: Type | None, symbol_table: Any) -> bool:
  """Returns True if *t* is a struct with `__del__` (or contains one)."""
  return type_has_destructor(
    t,
    symbol_table,
    include_smart_refs=False,
    include_arena=False,
    include_containers=False,
    include_traits_and_generics=False,
    treat_unknown_as_true=False,
  )


def _resolve_var_binding_type(
  checker: Any, stmt: VarDeclNode, idx: int, name: str
) -> Type | None:
  """Resolves the semantic Type of binding *idx*/*name* in *stmt* if known."""
  if isinstance(stmt.binding_types, dict):
    bt = stmt.binding_types.get(name)
    if isinstance(bt, Type):
      return bt
  if len(stmt.exprs) == 1:
    rhs_t = checker.node_types.get(stmt.exprs[0])
    if isinstance(rhs_t, MultiReturnType) and idx < len(rhs_t.types):
      return rhs_t.types[idx]
    if len(stmt.names) == 1 and isinstance(rhs_t, Type):
      return rhs_t
  elif idx < len(stmt.exprs):
    rhs_t = checker.node_types.get(stmt.exprs[idx])
    if isinstance(rhs_t, Type):
      return rhs_t
  if len(stmt.names) == 1:
    stmt_t = checker.node_types.get(stmt)
    if isinstance(stmt_t, Type):
      return stmt_t
  return None


@dataclass(slots=True)
class _ImportEntry:
  """Tracked import declaration in a Sapphire module."""

  alias: str
  path: str
  explicit_alias: str | None
  node: ImportStmtNode
  used: bool = False


@dataclass(slots=True)
class _VarBinding:
  """Tracked variable binding in a Sapphire module or function scope."""

  name: str
  node: ASTNode
  kind: str  # "local" | "module" | "for" | "unwrap" | "header"
  used: bool = False


class _UnusedAnalyzer:
  """Lexical-scope analyzer detecting unused imports and unused variables."""

  def __init__(self, checker: Any, program: ProgramNode) -> None:
    self.checker = checker
    self.program = program
    self.imports: dict[str, _ImportEntry] = {}
    # Each scope frame maps identifier -> `_VarBinding` (tracked) or `None`
    # (untracked shadower such as a parameter, `self`, or `_`-prefixed binding).
    self.scopes: list[dict[str, _VarBinding | None]] = []
    # Separate type namespace mirroring `Scope.types`: tracks type-alias `let`
    # bindings independently of value-namespace shadowers while honoring
    # generic type parameters and nested local type aliases.
    self.type_scopes: list[dict[str, _VarBinding | None]] = []
    self.all_bindings: list[_VarBinding] = []

  def analyze(self) -> None:
    """Walks the program AST and emits unused-import and unused-var warnings."""
    self._register_imports()
    exported_locals = self._collect_exports()

    module_scope: dict[str, _VarBinding | None] = {}
    module_type_scope: dict[str, _VarBinding | None] = {}
    self.scopes.append(module_scope)
    self.type_scopes.append(module_type_scope)
    self._register_module_vars(module_scope, module_type_scope, exported_locals)

    for decl in self.program.declarations:
      # Skip monomorphized clones appended during type checking; original
      # templates are walked directly and foreign clones belong to other files.
      if getattr(decl, "is_monomorphized", False):
        continue
      self._walk_top_level_decl(decl)

    self.type_scopes.pop()
    self.scopes.pop()
    self._emit_warnings()

  def _register_imports(self) -> None:
    for imp in self.program.imports:
      alias = imp.alias or imp.path.split(".")[-1]
      if alias in self.imports:
        continue
      # Skip broken/unresolved imports so missing-module errors do not cascade
      # into misleading unused-import warnings.
      sym = self.checker.symbol_table.lookup(alias)
      if not isinstance(sym, ModuleSymbol) or sym.has_parse_error:
        continue
      self.imports[alias] = _ImportEntry(
        alias=alias,
        path=imp.path,
        explicit_alias=imp.alias,
        node=imp,
      )

  def _collect_exports(self) -> set[str]:
    exported_locals: set[str] = set()
    if self.program.export_block is None:
      return exported_locals
    for spec in self.program.export_block.specifiers:
      if spec.module_prefix:
        self._mark_import_used(spec.module_prefix)
      else:
        exported_locals.add(spec.symbol)
    return exported_locals

  def _register_module_vars(
    self,
    module_scope: dict[str, _VarBinding | None],
    module_type_scope: dict[str, _VarBinding | None],
    exported_locals: set[str],
  ) -> None:
    for decl in self.program.declarations:
      if not isinstance(decl, VarDeclNode):
        continue
      has_host_ann = any(
        a.name in ("extern", "export") for a in decl.annotations
      )
      span_map = {bs.name: bs.span for bs in decl.binding_spans}
      for name in decl.names:
        if name == "_":
          continue
        sym = self.checker.symbol_table.lookup_current_scope(name)
        is_type_alias = isinstance(sym, VariableSymbol) and sym.is_type_alias
        if has_host_ann or name in exported_locals or name.startswith("_"):
          module_scope[name] = None
          if is_type_alias:
            module_type_scope[name] = None
          continue
        binding = _VarBinding(
          name=name,
          node=_node_for_span(span_map.get(name), decl),
          kind="module",
        )
        module_scope[name] = binding
        if is_type_alias:
          module_type_scope[name] = binding
        self.all_bindings.append(binding)

  def _mark_import_used(self, name: str) -> None:
    entry = self.imports.get(name)
    if entry is not None:
      entry.used = True

  def _mark_type_used(self, name: str | None) -> None:
    if not name:
      return
    if "." in name:
      self._mark_import_used(name.split(".", 1)[0])
      return
    for frame in reversed(self.type_scopes):
      if name in frame:
        binding = frame[name]
        if binding is not None:
          binding.used = True
        return

  def _mark_ident_used(self, name: str) -> None:
    for frame in reversed(self.scopes):
      if name in frame:
        binding = frame[name]
        if binding is not None:
          binding.used = True
        return
    self._mark_import_used(name)

  def _walk_impl_block(self, decl: ImplBlockNode) -> None:
    # Target struct/trait names resolve in the enclosing module scope before
    # impl-level generic type parameters shadow outer type aliases.
    self._mark_type_used(decl.struct_name)
    self._mark_type_used(decl.trait_name)
    impl_type_params = self.checker._get_impl_type_params(decl)
    self.type_scopes.append(dict.fromkeys(impl_type_params))
    try:
      for arg in decl.struct_type_args:
        self._walk_type(arg)
      for arg in decl.trait_type_args:
        self._walk_type(arg)
      for member in decl.members:
        self._walk_func_like(
          member.func_decl.parameters,
          member.func_decl.return_types,
          member.func_decl.base_initializers,
          member.func_decl.body,
          has_self=member.modifier != "static",
          type_params=member.func_decl.type_params,
        )
    finally:
      self.type_scopes.pop()

  def _walk_top_level_decl(self, decl: ASTNode) -> None:
    match decl:
      case VarDeclNode():
        for vt in decl.val_types:
          self._walk_type(vt)
        for expr in decl.exprs:
          self._walk_expr(expr)
      case StructDeclNode():
        for parent in decl.parent_names:
          self._mark_type_used(parent)
        self.type_scopes.append(dict.fromkeys(decl.type_params))
        try:
          for field in decl.fields:
            self._walk_type(field.field_type)
            self._walk_expr(field.default_expr)
        finally:
          self.type_scopes.pop()
      case EnumDeclNode():
        pass
      case TraitDeclNode():
        self.type_scopes.append(dict.fromkeys(decl.type_params))
        try:
          for member in decl.members:
            self._walk_func_like(
              member.parameters,
              member.return_types,
              [],
              member.body,
              has_self=True,
              type_params=member.type_params,
            )
        finally:
          self.type_scopes.pop()
      case ImplBlockNode():
        self._walk_impl_block(decl)
      case FuncDeclNode():
        self._walk_func_like(
          decl.parameters,
          decl.return_types,
          decl.base_initializers,
          decl.body,
          has_self=False,
          type_params=decl.type_params,
        )

  def _walk_func_like(
    self,
    parameters: list[Any],
    return_types: list[TypeNode],
    base_initializers: list[CallNode],
    body: BlockNode | None,
    *,
    has_self: bool,
    type_params: list[str] | None = None,
  ) -> None:
    self.type_scopes.append(dict.fromkeys(type_params or []))
    try:
      for p in parameters:
        self._walk_type(p.param_type)
        self._walk_expr(p.default_expr)
      for rt in return_types:
        self._walk_type(rt)

      param_scope: dict[str, _VarBinding | None] = {}
      if has_self:
        param_scope["self"] = None
      for p in parameters:
        param_scope[p.name] = None

      self.scopes.append(param_scope)
      try:
        for init_call in base_initializers:
          self._walk_base_initializer(init_call)
        if body is not None:
          self._walk_block(body)
      finally:
        self.scopes.pop()
    finally:
      self.type_scopes.pop()

  def _walk_base_initializer(self, call: CallNode) -> None:
    # Base initializers like `: mod.Parent(x)` reference parent types in
    # callee position (never shadowed by local parameters) while their
    # arguments are normal expressions in parameter scope.
    if isinstance(call.callee, IdentifierNode):
      self._mark_type_used(call.callee.name)
    elif isinstance(call.callee, MemberAccessNode):
      root = call.callee.receiver
      while isinstance(root, MemberAccessNode):
        root = root.receiver
      if isinstance(root, IdentifierNode):
        self._mark_import_used(root.name)
    for arg in call.arguments:
      self._walk_expr(arg.expr)

  def _walk_block(self, block: BlockNode) -> None:
    self.scopes.append({})
    self.type_scopes.append({})
    try:
      for stmt in block.statements:
        self._walk_stmt(stmt)
    finally:
      self.type_scopes.pop()
      self.scopes.pop()

  def _bind_local_var(
    self,
    name: str,
    span_node: ASTNode,
    kind: str,
    *,
    binding_type: Type | None = None,
    is_type_alias: bool = False,
  ) -> None:
    frame = self.scopes[-1]
    if name == "_" or name.startswith("_"):
      frame[name] = None
      if is_type_alias:
        self.type_scopes[-1][name] = None
      return
    if not is_type_alias and _type_has_destructor(
      binding_type, self.checker.symbol_table
    ):
      # Locals holding RAII destructor types run cleanup on scope exit even
      # without explicit subsequent reads (e.g. scope guards/handles).
      frame[name] = None
      return
    binding = _VarBinding(name=name, node=span_node, kind=kind)
    frame[name] = binding
    if is_type_alias:
      self.type_scopes[-1][name] = binding
    self.all_bindings.append(binding)

  def _walk_header_binding(self, binding: HeaderBindingNode) -> None:
    for tn in binding.type_nodes:
      self._walk_type(tn)
    self._walk_expr(binding.expr)
    span_map = {bs.name: bs.span for bs in binding.binding_spans}
    kind = "unwrap" if binding.is_unwrap else "header"
    for name in binding.let_names:
      span = span_map.get(name)
      if span is None and len(binding.let_names) == 1:
        span = binding.let_name_span
      b_type = (
        binding.binding_types.get(name)
        if isinstance(binding.binding_types, dict)
        else None
      )
      self._bind_local_var(
        name,
        _node_for_span(span, binding),
        kind,
        binding_type=b_type if isinstance(b_type, Type) else None,
      )

  def _walk_local_var_decl(self, stmt: VarDeclNode) -> None:
    for vt in stmt.val_types:
      self._walk_type(vt)
    for expr in stmt.exprs:
      self._walk_expr(expr)
    span_map = {bs.name: bs.span for bs in stmt.binding_spans}
    type_alias_bindings = self.checker.context.type_alias_bindings
    for idx, name in enumerate(stmt.names):
      b_type = _resolve_var_binding_type(self.checker, stmt, idx, name)
      self._bind_local_var(
        name,
        _node_for_span(span_map.get(name), stmt),
        "local",
        binding_type=b_type,
        is_type_alias=(stmt, name) in type_alias_bindings,
      )

  def _walk_if_stmt(self, stmt: IfNode) -> None:
    self.scopes.append({})
    try:
      for binding in stmt.bindings:
        self._walk_header_binding(binding)
      self._walk_expr(stmt.condition)
      if stmt.then_block is not None:
        self._walk_block(stmt.then_block)
    finally:
      self.scopes.pop()
    if stmt.else_block is not None:
      self._walk_stmt(stmt.else_block)

  def _walk_for_stmt(self, stmt: ForNode) -> None:
    self._walk_expr(stmt.iterable)
    self.scopes.append({})
    try:
      if stmt.key_var is not None:
        self._bind_local_var(
          stmt.key_var, _node_for_span(stmt.key_var_span, stmt), "for"
        )
        val_name = stmt.val_var or stmt.loop_var
        self._bind_local_var(
          val_name, _node_for_span(stmt.val_var_span, stmt), "for"
        )
      else:
        self._bind_local_var(
          stmt.loop_var, _node_for_span(stmt.loop_var_span, stmt), "for"
        )
      self._walk_block(stmt.block)
    finally:
      self.scopes.pop()

  def _walk_assignment(self, stmt: AssignmentNode) -> None:
    for expr in stmt.exprs:
      self._walk_expr(expr)
    for target in stmt.targets:
      # Bare `x = val;` overwrites `x` without reading it; field/index
      # targets (`x.f = val`, `x[i] = val`) and compound assignments
      # (`x += 1`) read or mutate through `x` and count as uses.
      if stmt.op == "=" and isinstance(target, IdentifierNode):
        continue
      self._walk_expr(target)

  def _walk_guard_stmt(self, stmt: GuardStmtNode) -> None:
    # Guard bindings are not in scope inside `else_block`, so walk
    # `else_block` before registering them in the enclosing block scope.
    if stmt.else_block is not None:
      self._walk_block(stmt.else_block)
    for clause in stmt.clauses:
      if clause.binding is not None:
        self._walk_header_binding(clause.binding)
      if clause.condition is not None:
        self._walk_expr(clause.condition)

  def _walk_stmt(self, stmt: ASTNode | None) -> None:
    if stmt is None:
      return
    match stmt:
      case BlockNode():
        self._walk_block(stmt)
      case VarDeclNode():
        self._walk_local_var_decl(stmt)
      case AssignmentNode():
        self._walk_assignment(stmt)
      case IfNode():
        self._walk_if_stmt(stmt)
      case GuardStmtNode():
        self._walk_guard_stmt(stmt)
      case ForNode():
        self._walk_for_stmt(stmt)
      case WhileNode():
        self._walk_expr(stmt.condition)
        self._walk_block(stmt.block)
      case ReturnNode():
        for expr in stmt.expressions:
          self._walk_expr(expr)
      case YieldNode():
        self._walk_expr(stmt.expr)
      case ExprStmtNode():
        self._walk_expr(stmt.expr)
      case MatchExprNode():
        self._walk_expr(stmt)
      case FuncDeclNode():
        self._walk_func_like(
          stmt.parameters,
          stmt.return_types,
          stmt.base_initializers,
          stmt.body,
          has_self=False,
          type_params=stmt.type_params,
        )

  def _walk_scoped_expr(self, expr: ASTNode) -> None:
    """Walks composite expressions that introduce scopes or type references."""
    match expr:
      case StructInitializerNode():
        orig_name = self.checker.context.original_monomorphized_names.get(
          expr, expr.struct_name
        )
        self._mark_type_used(orig_name)
        for ta in expr.type_args:
          self._walk_type(ta)
        for field_arg in expr.fields:
          self._walk_expr(field_arg.expr)
        self._walk_expr(expr.arena_expr)
      case CloneNode():
        self._walk_expr(expr.expr)
        self._walk_expr(expr.arena_expr)
        if expr.initializer_block is not None:
          self.scopes.append({"self": None})
          self.type_scopes.append({})
          try:
            for stmt in expr.initializer_block:
              self._walk_stmt(stmt)
          finally:
            self.type_scopes.pop()
            self.scopes.pop()
      case LambdaNode():
        for p in expr.parameters:
          self._walk_type(p.param_type)
        self._walk_type(expr.return_type)
        self.scopes.append({p.name: None for p in expr.parameters})
        try:
          if isinstance(expr.body, BlockNode):
            self._walk_block(expr.body)
          else:
            self._walk_expr(expr.body)
        finally:
          self.scopes.pop()
      case MatchExprNode():
        self._walk_expr(expr.subject)
        for case in expr.cases:
          for pat in case.patterns:
            self._walk_expr(pat)
          if isinstance(case.body, BlockNode):
            self._walk_block(case.body)
          else:
            self._walk_expr(case.body)

  def _walk_expr(self, expr: ASTNode | None) -> None:
    if expr is None:
      return
    match expr:
      case IdentifierNode():
        orig_name = self.checker.context.original_monomorphized_names.get(
          expr, expr.name
        )
        self._mark_ident_used(orig_name)
      case MoveNode():
        self._mark_ident_used(expr.name)
      case CopyNode() | UnaryOpNode():
        self._walk_expr(expr.expr)
      case MemberAccessNode():
        # Only walk the receiver; field/method names never reference bindings.
        self._walk_expr(expr.receiver)
      case CallNode():
        self._walk_expr(expr.callee)
        for ta in expr.type_args:
          self._walk_type(ta)
        for arg in expr.arguments:
          self._walk_expr(arg.expr)
      case IndexExprNode():
        self._walk_expr(expr.array)
        self._walk_expr(expr.index)
      case BinaryOpNode():
        self._walk_expr(expr.left)
        self._walk_expr(expr.right)
      case TernaryExprNode():
        self._walk_expr(expr.condition)
        self._walk_expr(expr.true_expr)
        self._walk_expr(expr.false_expr)
      case CastExprNode():
        self._walk_expr(expr.expr)
        self._walk_type(expr.target_type)
      case InterpolatedStringNode():
        for part in expr.parts:
          self._walk_expr(part)
      case ArrayLiteralNode():
        for elem in expr.elements:
          self._walk_expr(elem)
      case MapLiteralNode():
        for entry in expr.entries:
          self._walk_expr(entry.key)
          self._walk_expr(entry.value)
      case (
        StructInitializerNode() | CloneNode() | LambdaNode() | MatchExprNode()
      ):
        self._walk_scoped_expr(expr)

  def _walk_type(self, type_node: TypeNode | None) -> None:
    if type_node is None:
      return
    match type_node:
      case BasicTypeNode():
        self._mark_type_used(type_node.name)
        for ta in type_node.type_args:
          self._walk_type(ta)
      case OptionalTypeNode():
        self._walk_type(type_node.base_type)
      case ArrayTypeNode():
        self._walk_type(type_node.element_type)
        if type_node.size_expr:
          if "." in type_node.size_expr:
            self._mark_import_used(type_node.size_expr.split(".", 1)[0])
          else:
            self._mark_ident_used(type_node.size_expr)
      case MapTypeNode():
        self._walk_type(type_node.key_type)
        self._walk_type(type_node.val_type)
      case FunctionTypeNode():
        for pt in type_node.param_types:
          self._walk_type(pt)
        for rt in type_node.return_types:
          self._walk_type(rt)

  def _emit_warnings(self) -> None:
    for entry in self.imports.values():
      if entry.used:
        continue
      if entry.explicit_alias:
        msg = f"Unused import '{entry.path}' as '{entry.explicit_alias}'."
      else:
        msg = f"Unused import '{entry.path}'."
      self.checker.warning(
        msg,
        node=entry.node,
        hint=f"Remove the unused import '{entry.alias}'.",
        code=str(WarningCode.W_UNUSED_IMPORT),
        tags=["unnecessary"],
      )

    for binding in self.all_bindings:
      if binding.used:
        continue
      hint = _unused_var_hint(binding)
      self.checker.warning(
        f"Unused variable '{binding.name}'.",
        node=binding.node,
        hint=hint,
        code=str(WarningCode.W_UNUSED_VARIABLE),
        tags=["unnecessary"],
      )


def _unused_var_hint(binding: _VarBinding) -> str:
  """Returns an actionable fix-it hint for an unused variable binding."""
  name = binding.name
  if binding.kind == "module":
    return f"Remove the unused module-level variable '{name}' or export it."
  if binding.kind == "unwrap":
    return (
      f"Prefix with '_{name}' if intentionally unused, or check '!= none' "
      "instead."
    )
  if binding.kind == "header":
    return f"Prefix with '_{name}' if intentionally unused."
  return (
    f"Remove it, use '_', or prefix with '_{name}' if intentionally unused."
  )


def check_unused_imports_and_variables(
  checker: Any, program: ProgramNode
) -> None:
  """Checks *program* for unused imports and unused variable bindings."""
  # Skip during monomorphization and when semantic errors already exist to
  # avoid cascading false-positive unused warnings on broken or typo'd code.
  if getattr(checker, "_in_monomorphization", False) or checker.errors:
    return
  _UnusedAnalyzer(checker, program).analyze()
