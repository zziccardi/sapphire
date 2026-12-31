"""Global access, method self-field, and lambda capture effect scanners.

Extracted from `sapphire/semantics/type_resolver.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, override

from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BasicTypeNode,
  CallNode,
  CloneNode,
  CopyNode,
  ForNode,
  FuncDeclNode,
  HeaderBindingNode,
  IdentifierNode,
  ImplBlockNode,
  LambdaCaptureNode,
  LambdaParamNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  ProgramNode,
  StructInitializerNode,
  TraitDeclNode,
  TraitMemberNode,
  VarDeclNode,
)
from sapphire.parser.ast_walker import ScopedASTWalker
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.lambda_capture_scanner import (
  LambdaCaptureScannerMixin,
)
from sapphire.semantics.symbol_table import (
  FunctionSymbol,
  FunctionType,
  ModuleSymbol,
  OptionalType,
  RefType,
  SharedRefType,
  StructType,
  VariableSymbol,
  WeakRefType,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


@dataclass(slots=True)
class _GlobalScanState:
  """Mutable scope and effect accumulator for `_GlobalAccessWalker`."""

  local_names: set[str]
  local_var_types: dict[str, str]
  direct_globals: set[str] = field(default_factory=set)
  direct_global_writes: set[str] = field(default_factory=set)
  direct_calls: set[str] = field(default_factory=set)


class _GlobalAccessWalker(ScopedASTWalker[_GlobalScanState]):
  """Scoped AST walker recording module-global reads, writes, and calls.

  Inherits exact Sapphire lexical scoping from `ScopedASTWalker` (including
  `IfNode.bindings`, `GuardStmtNode.clauses`, `ForNode` loop bindings, and
  `LambdaNode.captures` evaluated in the enclosing scope before binding).
  """

  def __init__(
    self, scanner: Any, func_id: str, struct_name: str | None
  ) -> None:
    self._scanner = scanner
    self._func_id = func_id
    self._struct_name = struct_name

  @override
  def snapshot_scope(
    self, state: _GlobalScanState
  ) -> tuple[set[str], dict[str, str]]:
    return (set(state.local_names), dict(state.local_var_types))

  @override
  def restore_scope(self, state: _GlobalScanState, saved: Any) -> None:
    saved_names, saved_types = saved
    state.local_names.clear()
    state.local_names.update(saved_names)
    state.local_var_types.clear()
    state.local_var_types.update(saved_types)

  def _bind_local(
    self, state: _GlobalScanState, name: str, s_name: str | None
  ) -> None:
    state.local_names.add(name)
    if s_name is not None:
      state.local_var_types[name] = s_name
    else:
      state.local_var_types.pop(name, None)

  @override
  def bind_name(
    self, state: _GlobalScanState, name: str, *, node: ASTNode | None = None
  ) -> None:
    s_name: str | None = None
    if isinstance(node, LambdaParamNode):
      s_name = self._scanner._extract_struct_name_from_type_node(
        node.param_type
      )
    self._bind_local(state, name, s_name)

  def _mark_read(
    self, state: _GlobalScanState, name: str, node: ASTNode
  ) -> None:
    if (
      name in self._scanner.module_var_globals and name not in state.local_names
    ):
      state.direct_globals.add(name)
      self._scanner.func_global_access_nodes.setdefault(
        (self._func_id, name), node
      )

  def _mark_write(
    self, state: _GlobalScanState, expr: Any, site_node: ASTNode
  ) -> None:
    if not isinstance(expr, ASTNode):
      return
    root = ArenaChecker.get_root_identifier(expr)
    if (
      root is not None
      and root.name in self._scanner.module_var_globals
      and root.name not in state.local_names
    ):
      state.direct_globals.add(root.name)
      state.direct_global_writes.add(root.name)
      self._scanner.func_global_access_nodes.setdefault(
        (self._func_id, root.name), site_node
      )
      self._scanner.func_global_write_nodes.setdefault(
        (self._func_id, root.name), site_node
      )

  @override
  def on_header_binding(
    self,
    state: _GlobalScanState,
    binding: HeaderBindingNode,
    owner: ASTNode,
  ) -> None:
    if binding.is_mutable:
      self._mark_write(state, binding.expr, owner)
    self.walk(binding.expr, state)
    b_sn = self._scanner._infer_expr_struct_name(
      binding.expr, state.local_var_types, struct_name=self._struct_name
    )
    names = binding.let_names or (
      [binding.let_name] if binding.let_name else []
    )
    for name in names:
      self._bind_local(state, name, b_sn if len(names) == 1 else None)

  @override
  def walk(
    self,
    node: ASTNode | list[Any] | tuple[Any, ...] | None,
    state: _GlobalScanState,
  ) -> None:
    if isinstance(node, VarDeclNode):
      for expr in node.exprs:
        if node.is_mutable:
          self._mark_write(state, expr, node)
        self.walk(expr, state)
      for idx, name in enumerate(node.names):
        tnode = node.val_types[idx] if idx < len(node.val_types) else None
        expr = node.exprs[idx] if idx < len(node.exprs) else None
        s_name = self._scanner._extract_struct_name_from_type_node(tnode)
        if s_name is None:
          s_name = self._scanner._infer_expr_struct_name(
            expr, state.local_var_types, struct_name=self._struct_name
          )
        self._bind_local(state, name, s_name)
      return
    if isinstance(node, ForNode) and node.is_mutable:
      self._mark_write(state, node.iterable, node)
    super().walk(node, state)

  def _visit_call(self, node: CallNode, state: _GlobalScanState) -> None:
    recv_struct: str | None = None
    if isinstance(node.callee, IdentifierNode):
      callee_name = node.callee.name
      if callee_name in state.local_names:
        self._scanner.func_has_dynamic.add(self._func_id)
      elif callee_name in self._scanner.module_var_globals:
        self._mark_read(state, callee_name, node)
        self._scanner.func_has_dynamic.add(self._func_id)
      elif isinstance(
        self._scanner.symbol_table.lookup_type(callee_name), StructType
      ):
        state.direct_calls.update(
          self._scanner._resolve_struct_method_callees(callee_name, "__init__")
        )
      else:
        state.direct_calls.add(callee_name)
    elif isinstance(node.callee, MemberAccessNode):
      recv_struct = self._visit_member_call_callee(node, node.callee, state)
    else:
      self.walk(node.callee, state)
      self._scanner.func_has_dynamic.add(self._func_id)
    for idx, arg in enumerate(node.arguments):
      if self._scanner._callee_param_is_mutable(
        node.callee, idx, arg.name, recv_struct=recv_struct
      ):
        self._mark_write(state, arg.expr, node)
      self.walk(arg.expr, state)

  def _visit_member_call_callee(
    self,
    node: CallNode,
    callee: MemberAccessNode,
    state: _GlobalScanState,
  ) -> str | None:
    recv = callee.receiver
    self.walk(recv, state)
    m_name = callee.member
    recv_struct: str | None = None
    is_static_struct = (
      isinstance(recv, IdentifierNode)
      and recv.name not in state.local_names
      and isinstance(
        self._scanner.symbol_table.lookup_type(recv.name), StructType
      )
    )
    is_module_call = (
      isinstance(recv, IdentifierNode)
      and recv.name not in state.local_names
      and isinstance(self._scanner.symbol_table.lookup(recv.name), ModuleSymbol)
    )
    if is_static_struct and isinstance(recv, IdentifierNode):
      recv_struct = recv.name
      state.direct_calls.update(
        self._scanner._resolve_struct_method_callees(recv.name, m_name)
      )
    elif not is_module_call:
      recv_struct = self._scanner._infer_expr_struct_name(
        recv, state.local_var_types, struct_name=self._struct_name
      )
      if recv_struct is not None:
        state.direct_calls.update(
          self._scanner._resolve_struct_method_callees(recv_struct, m_name)
        )
      else:
        state.direct_calls.add(f"*.{m_name}")
    is_mut_method: bool | None = None
    if recv_struct is not None:
      st = self._scanner.symbol_table.lookup_type(recv_struct)
      if isinstance(st, StructType):
        m_info = st.get_method(m_name, self._scanner.symbol_table)
        if m_info is not None:
          is_mut_method = m_info.modifier == "var"
    if is_mut_method is None:
      is_mut_method = m_name in self._scanner._mutating_method_names or (
        m_name in ("filter", "map")
        and any(a.name == "in_place" for a in node.arguments)
      )
    if is_mut_method:
      self._mark_write(state, recv, node)
    return recv_struct

  @override
  def visit_node(self, node: ASTNode, state: _GlobalScanState) -> None:
    if isinstance(node, AssignmentNode):
      for tgt in node.targets:
        self._mark_write(state, tgt, node)
        self.walk(tgt, state)
      self.walk(node.exprs, state)
      return
    if isinstance(node, (StructInitializerNode, CloneNode)):
      if node.arena_expr is not None:
        self._mark_write(state, node.arena_expr, node)
      self.walk_children(node, state)
      return
    if isinstance(node, LambdaCaptureNode):
      # Explicit `[move g]` / `[copy g]` capture reads (and on move, mutates)
      # any outer module global before shadowing `g` inside the lambda body.
      self._mark_read(state, node.name, node)
      if node.mode == "move":
        self._mark_write(state, IdentifierNode(node.name), node)
      return
    if isinstance(node, IdentifierNode):
      self._mark_read(state, node.name, node)
      return
    if isinstance(node, CallNode):
      self._visit_call(node, state)
      return
    self.walk_children(node, state)


class EffectScannerMixin(LambdaCaptureScannerMixin, _TypeCheckerBase):
  """Scans module global accesses, method field reads/writes, and captures."""

  def _analyze_global_accesses(self, program: ProgramNode) -> None:
    """Pre-analyzes module-level mutable var globals and call graph accesses."""
    self.module_var_globals: set[str] = set()
    self.exported_symbols: set[str] = set()
    for decl in program.declarations:
      if (
        isinstance(decl, VarDeclNode)
        and decl.is_mutable
        and not any(a.name == "extern" for a in decl.annotations)
      ):
        for name in decl.names:
          self.module_var_globals.add(name)
    if program.export_block:
      for spec in program.export_block.specifiers:
        self.exported_symbols.add(spec.symbol)
    self.exported_var_globals = self.module_var_globals & self.exported_symbols

    self.func_direct_globals: dict[str, set[str]] = {}
    self.func_direct_global_writes: dict[str, set[str]] = {}
    self.func_global_access_nodes: dict[tuple[str, str], ASTNode] = {}
    self.func_global_write_nodes: dict[tuple[str, str], ASTNode] = {}
    self.func_direct_calls: dict[str, set[str]] = {}
    self.func_has_dynamic: set[str] = set()
    self._mutating_method_names: set[str] = {
      "push", "pop", "insert", "remove", "clear", "set",
      "sort", "swap", "reverse", "get_or_insert", "extend", "extract",
    }
    for decl in program.declarations:
      if isinstance(decl, ImplBlockNode):
        for member in decl.members:
          if member.modifier == "var" and isinstance(
            member.func_decl, FuncDeclNode
          ):
            self._mutating_method_names.add(member.func_decl.name)
      elif isinstance(decl, TraitDeclNode):
        for t_member in decl.members:
          if t_member.modifier == "var":
            self._mutating_method_names.add(t_member.name)

    self._module_var_struct_types: dict[str, str] = {}
    for decl in program.declarations:
      if isinstance(decl, VarDeclNode) and not any(
        a.name == "extern" for a in decl.annotations
      ):
        for idx, name in enumerate(decl.names):
          tnode = decl.val_types[idx] if idx < len(decl.val_types) else None
          expr = decl.exprs[idx] if idx < len(decl.exprs) else None
          s_name = self._extract_struct_name_from_type_node(tnode)
          if s_name is None:
            s_name = self._infer_expr_struct_name(
              expr, self._module_var_struct_types
            )
          if s_name is not None:
            self._module_var_struct_types[name] = s_name

    for decl in program.declarations:
      if isinstance(decl, FuncDeclNode):
        self._scan_func_global_accesses(decl.name, decl)
      elif isinstance(decl, TraitDeclNode):
        for t_member in decl.members:
          if t_member.body is not None:
            func_id = f"{decl.name}.{t_member.name}"
            self._scan_func_global_accesses(
              func_id, t_member, struct_name=decl.name
            )
      elif isinstance(decl, ImplBlockNode):
        for member in decl.members:
          fdecl = member.func_decl
          if isinstance(fdecl, FuncDeclNode):
            func_id = f"{decl.struct_name}.{fdecl.name}"
            self._scan_func_global_accesses(
              func_id, fdecl, struct_name=decl.struct_name
            )
        for (
          _trait_ref,
          m_name,
          _modifier,
          t_member,
        ) in self.context.default_trait_members.get(decl, []):
          if t_member.body is not None:
            func_id = f"{decl.struct_name}.{m_name}"
            self._scan_func_global_accesses(
              func_id, t_member, struct_name=decl.struct_name
            )

    self._propagate_transitive_global_accesses()

  def _propagate_transitive_global_accesses(self) -> None:
    """Computes transitive global reads/writes and dynamic calls."""
    self.func_transitive_globals = {
      k: set(v) for k, v in self.func_direct_globals.items()
    }
    self.func_transitive_global_writes = {
      k: set(v) for k, v in self.func_direct_global_writes.items()
    }
    self.func_transitive_dynamic = set(self.func_has_dynamic)
    changed = True
    while changed:
      changed = False
      for f_id, called_set in self.func_direct_calls.items():
        for callee in called_set:
          if callee.startswith("*."):
            suffix = callee[1:]
            matching = [
              k for k in self.func_direct_globals if k.endswith(suffix)
            ]
          else:
            matching = [callee] if callee in self.func_direct_globals else []
          for m in matching:
            before_len = len(self.func_transitive_globals[f_id])
            self.func_transitive_globals[f_id].update(
              self.func_transitive_globals[m]
            )
            if len(self.func_transitive_globals[f_id]) > before_len:
              changed = True
            before_w = len(self.func_transitive_global_writes[f_id])
            self.func_transitive_global_writes[f_id].update(
              self.func_transitive_global_writes[m]
            )
            if len(self.func_transitive_global_writes[f_id]) > before_w:
              changed = True
            if (
              m in self.func_transitive_dynamic
              and f_id not in self.func_transitive_dynamic
            ):
              self.func_transitive_dynamic.add(f_id)
              changed = True

  def _register_monomorphized_global_accesses(
    self,
    func_id: str,
    decl: Any,
    struct_name: str | None = None,
  ) -> None:
    """Scans a monomorphized function/method and updates global summaries."""
    if not hasattr(self, "func_direct_globals"):
      return
    self._scan_func_global_accesses(func_id, decl, struct_name=struct_name)
    self._propagate_transitive_global_accesses()

  def _analyze_method_self_fields(self, program: ProgramNode) -> None:
    """Computes bounded self.<field> access sets for struct methods."""
    self._method_self_field_accesses: dict[
      tuple[str | None, str, str], set[str] | None
    ] = {}
    direct_calls: dict[tuple[str | None, str, str], set[str]] = {}
    default_mod = self.source_file_path or "__main__"

    def _scan_method(
      def_mod: str | None, struct_name: str, fdecl: FuncDeclNode
    ) -> None:
      key = (def_mod, struct_name, fdecl.name)
      if fdecl.body is None:
        self._method_self_field_accesses[key] = None
        return

      fields: set[str] = set()
      calls: set[str] = set()
      unknown = False

      def _walk(node: Any, parent: Any = None) -> None:
        nonlocal unknown
        if unknown or node is None:
          return
        if isinstance(node, MemberAccessNode):
          if (
            isinstance(node.receiver, IdentifierNode)
            and node.receiver.name == "self"
          ):
            if isinstance(parent, CallNode) and parent.callee is node:
              calls.add(node.member)
            else:
              fields.add(node.member)
            return
        elif isinstance(node, IdentifierNode) and node.name == "self":
          unknown = True
          return

        if isinstance(node, list):
          for item in node:
            _walk(item, parent)
        elif isinstance(node, ASTNode):
          for _, attr_val in node.iter_fields():
            if isinstance(attr_val, (ASTNode, list)):
              _walk(attr_val, node)

      _walk(fdecl.body)
      if unknown:
        self._method_self_field_accesses[key] = None
      else:
        self._method_self_field_accesses[key] = fields
        direct_calls[key] = calls

    for decl in program.declarations:
      if isinstance(decl, ImplBlockNode):
        st = self.symbol_table.lookup_type(decl.struct_name)
        def_mod = (
          st.defining_module if isinstance(st, StructType) else default_mod
        )
        for member in decl.members:
          fdecl = member.func_decl
          if isinstance(fdecl, FuncDeclNode):
            _scan_method(def_mod, decl.struct_name, fdecl)

    changed = True
    while changed:
      changed = False
      for key, called_names in direct_calls.items():
        cur = self._method_self_field_accesses.get(key)
        if cur is None:
          continue
        def_mod, struct_name, _ = key
        for callee_name in called_names:
          callee_key = (def_mod, struct_name, callee_name)
          if callee_key not in self._method_self_field_accesses:
            self._method_self_field_accesses[key] = None
            changed = True
            break
          callee_fields = self._method_self_field_accesses[callee_key]
          if callee_fields is None:
            self._method_self_field_accesses[key] = None
            changed = True
            break
          before = len(cur)
          cur.update(callee_fields)
          if len(cur) > before:
            changed = True

  def _extract_struct_name_from_type(self, type_obj: Any) -> str | None:
    """Unwraps optional/ref wrappers and returns struct name if StructType."""
    cur = type_obj
    while isinstance(cur, (OptionalType, RefType, SharedRefType, WeakRefType)):
      cur = cur.base_type if isinstance(cur, OptionalType) else cur.inner_type
    if isinstance(cur, StructType):
      return cur.name
    return None

  def _extract_struct_name_from_type_node(self, type_node: Any) -> str | None:
    """Resolves a TypeNode to a StructType name when statically known."""
    if type_node is None:
      return None
    if isinstance(type_node, OptionalTypeNode):
      return self._extract_struct_name_from_type_node(type_node.base_type)
    if isinstance(type_node, BasicTypeNode):
      if (
        type_node.name in ("Ref", "SharedRef", "WeakRef")
        and type_node.type_args
      ):
        return self._extract_struct_name_from_type_node(type_node.type_args[0])
      resolved = self.symbol_table.lookup_type(type_node.name)
      if isinstance(resolved, StructType):
        return resolved.name
    return None

  def _resolve_struct_method_callees(
    self, struct_name: str, method_name: str
  ) -> list[str]:
    """Resolves defining 'Struct.method' key(s), walking parent structs."""
    st = self.symbol_table.lookup_type(struct_name)
    if not isinstance(st, StructType):
      return [f"{struct_name}.{method_name}"]

    seen: set[int] = set()

    def _find(cur: StructType) -> list[str]:
      if id(cur) in seen:
        return []
      seen.add(id(cur))
      if method_name in cur.methods:
        return [f"{cur.name}.{method_name}"]
      parents: list[StructType] = list(cur.parent_types)
      if not parents and cur.parent_names:
        for p_name in cur.parent_names:
          p_t = self.symbol_table.lookup_type(p_name)
          if isinstance(p_t, StructType):
            parents.append(p_t)
      found: list[str] = []
      for parent in parents:
        found.extend(_find(parent))
      return found

    resolved = _find(st)
    return resolved or [f"{struct_name}.{method_name}"]

  def _infer_expr_struct_name(
    self,
    expr: Any,
    var_types: dict[str, str],
    struct_name: str | None = None,
  ) -> str | None:
    """Infers the nominal struct name of an expression during Pass 3.5."""
    if expr is None:
      return None
    if isinstance(expr, IdentifierNode):
      if expr.name == "self":
        return struct_name
      if expr.name in var_types:
        return var_types[expr.name]
      if expr.name in self._module_var_struct_types:
        return self._module_var_struct_types[expr.name]
      sym = self.symbol_table.lookup(expr.name)
      if isinstance(sym, VariableSymbol):
        return self._extract_struct_name_from_type(sym.symbol_type)
      return None
    if isinstance(expr, StructInitializerNode):
      st = self.symbol_table.lookup_type(expr.struct_name)
      return st.name if isinstance(st, StructType) else None
    if isinstance(expr, CloneNode):
      return self._infer_expr_struct_name(
        expr.expr, var_types, struct_name=struct_name
      )
    if isinstance(expr, CopyNode):
      return self._infer_expr_struct_name(
        expr.expr, var_types, struct_name=struct_name
      )
    if isinstance(expr, MoveNode):
      if expr.name in var_types:
        return var_types[expr.name]
      if expr.name in self._module_var_struct_types:
        return self._module_var_struct_types[expr.name]
      return None
    if isinstance(expr, CallNode):
      if isinstance(expr.callee, IdentifierNode):
        t = self.symbol_table.lookup_type(expr.callee.name)
        if isinstance(t, StructType):
          return t.name
        sym = self.symbol_table.lookup(expr.callee.name)
        if isinstance(sym, FunctionSymbol) and isinstance(
          sym.symbol_type, FunctionType
        ):
          return self._extract_struct_name_from_type(
            sym.symbol_type.return_type
          )
      elif isinstance(expr.callee, MemberAccessNode):
        recv_sn: str | None = None
        if isinstance(expr.callee.receiver, IdentifierNode):
          t = self.symbol_table.lookup_type(expr.callee.receiver.name)
          if isinstance(t, StructType):
            recv_sn = t.name
        if recv_sn is None:
          recv_sn = self._infer_expr_struct_name(
            expr.callee.receiver, var_types, struct_name=struct_name
          )
        if recv_sn is not None:
          st = self.symbol_table.lookup_type(recv_sn)
          if isinstance(st, StructType):
            m_info = st.get_method(expr.callee.member, self.symbol_table)
            if m_info is not None:
              return self._extract_struct_name_from_type(
                m_info.method_type.return_type
              )
      return None
    if isinstance(expr, MemberAccessNode):
      recv_sn = self._infer_expr_struct_name(
        expr.receiver, var_types, struct_name=struct_name
      )
      if recv_sn is not None:
        st = self.symbol_table.lookup_type(recv_sn)
        if isinstance(st, StructType):
          fld = st.fields.get(expr.member)
          if fld is not None:
            return self._extract_struct_name_from_type(fld.field_type)
    return None

  def _callee_param_is_mutable(
    self,
    callee_node: Any,
    arg_idx: int,
    arg_name: str | None,
    recv_struct: str | None = None,
  ) -> bool:
    """Returns True if argument *arg_idx*/*arg_name* of *callee_node* is
    `var`.
    """
    if isinstance(callee_node, IdentifierNode):
      sym = self.symbol_table.lookup(callee_node.name)
      if isinstance(sym, FunctionSymbol) and isinstance(
        sym.symbol_type, FunctionType
      ):
        sig = sym.symbol_type
        muts = sig.param_mutabilities or []
        pnames = sig.param_names or []
        p_idx = (
          pnames.index(arg_name)
          if arg_name and pnames and arg_name in pnames
          else arg_idx
        )
        return bool(muts[p_idx]) if p_idx < len(muts) else False
    elif isinstance(callee_node, MemberAccessNode) and recv_struct:
      st = self.symbol_table.lookup_type(recv_struct)
      if isinstance(st, StructType):
        m_info = st.get_method(callee_node.member, self.symbol_table)
        if m_info is not None:
          sig = m_info.method_type
          muts = list(sig.param_mutabilities or [])
          pnames = list(sig.param_names or [])
          if sig.has_self and pnames and pnames[0] == "self":
            muts = muts[1:]
            pnames = pnames[1:]
          p_idx = (
            pnames.index(arg_name)
            if arg_name and pnames and arg_name in pnames
            else arg_idx
          )
          return bool(muts[p_idx]) if p_idx < len(muts) else False
    # Unknown / dynamic / method callee: conservatively assume mutable if
    # parameter signature is not directly resolved here.
    return True

  def _scan_func_global_accesses(
    self,
    func_id: str,
    decl: FuncDeclNode | TraitMemberNode,
    struct_name: str | None = None,
  ) -> None:
    """Scans *decl.body* for direct module-global reads, writes, and calls."""
    local_names: set[str] = {p.name for p in decl.parameters}
    local_var_types: dict[str, str] = {}
    for p in decl.parameters:
      p_sn = self._extract_struct_name_from_type_node(p.param_type)
      if p_sn is not None:
        local_var_types[p.name] = p_sn
    if struct_name:
      local_names.add("self")
      local_var_types["self"] = struct_name

    state = _GlobalScanState(
      local_names=local_names,
      local_var_types=local_var_types,
    )
    _GlobalAccessWalker(self, func_id, struct_name).walk(decl.body, state)
    self.func_direct_globals[func_id] = state.direct_globals
    self.func_direct_global_writes[func_id] = state.direct_global_writes
    self.func_direct_calls[func_id] = state.direct_calls
