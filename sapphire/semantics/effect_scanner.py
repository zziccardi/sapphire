"""Global access, method self-field, and lambda capture effect scanners.

Extracted from `sapphire/semantics/type_resolver.py`.
"""

from __future__ import annotations

from dataclasses import fields as dataclass_fields
from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BasicTypeNode,
  BlockNode,
  CallNode,
  CloneNode,
  CopyNode,
  ForNode,
  FuncDeclNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  ImplBlockNode,
  LambdaNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  ProgramNode,
  StructInitializerNode,
  TraitDeclNode,
  TraitMemberNode,
  VarDeclNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  FunctionSymbol,
  FunctionType,
  MapType,
  ModuleSymbol,
  OptionalType,
  RefType,
  SharedRefType,
  StructType,
  TraitType,
  VariableSymbol,
  WeakRefType,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


class EffectScannerMixin(_TypeCheckerBase):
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
      "push",
      "pop",
      "insert",
      "remove",
      "clear",
      "set",
      "sort",
      "swap",
      "reverse",
      "get_or_insert",
      "extend",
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

  def _scan_func_global_accesses(
    self,
    func_id: str,
    decl: FuncDeclNode | TraitMemberNode,
    struct_name: str | None = None,
  ) -> None:
    direct_globals: set[str] = set()
    direct_global_writes: set[str] = set()
    direct_calls: set[str] = set()
    local_names: set[str] = {p.name for p in decl.parameters}
    local_var_types: dict[str, str] = {}
    for p in decl.parameters:
      p_sn = self._extract_struct_name_from_type_node(p.param_type)
      if p_sn is not None:
        local_var_types[p.name] = p_sn
    if struct_name:
      local_names.add("self")
      local_var_types["self"] = struct_name

    def mark_read(name: str, node: ASTNode) -> None:
      if name in self.module_var_globals and name not in local_names:
        direct_globals.add(name)
        self.func_global_access_nodes.setdefault((func_id, name), node)

    def mark_write(expr: Any, site_node: ASTNode) -> None:
      if not isinstance(expr, ASTNode):
        return
      root = ArenaChecker.get_root_identifier(expr)
      if (
        root is not None
        and root.name in self.module_var_globals
        and root.name not in local_names
      ):
        direct_globals.add(root.name)
        direct_global_writes.add(root.name)
        self.func_global_access_nodes.setdefault(
          (func_id, root.name), site_node
        )
        self.func_global_write_nodes.setdefault((func_id, root.name), site_node)

    def _callee_param_is_mutable(
      callee_node: Any,
      arg_idx: int,
      arg_name: str | None,
      recv_struct: str | None = None,
    ) -> bool:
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
          if p_idx < len(muts):
            return bool(muts[p_idx])
          return False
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
            if p_idx < len(muts):
              return bool(muts[p_idx])
            return False
      # Unknown / dynamic / method callee: conservatively assume mutable if
      # parameter signature is not directly resolved here.
      return True

    def _bind_local(name: str, s_name: str | None) -> None:
      local_names.add(name)
      if s_name is not None:
        local_var_types[name] = s_name
      else:
        local_var_types.pop(name, None)

    def walk(node: Any) -> None:
      if node is None:
        return
      if isinstance(node, list):
        for item in node:
          walk(item)
        return
      if isinstance(node, BlockNode):
        saved = set(local_names)
        saved_types = dict(local_var_types)
        walk(node.statements)
        local_names.clear()
        local_names.update(saved)
        local_var_types.clear()
        local_var_types.update(saved_types)
        return
      if isinstance(node, IfNode):
        saved = set(local_names)
        saved_types = dict(local_var_types)
        for b in node.bindings:
          if b.is_mutable:
            mark_write(b.expr, node)
          walk(b.expr)
          b_sn = self._infer_expr_struct_name(
            b.expr, local_var_types, struct_name=struct_name
          )
          names = b.let_names or [b.let_name]
          for n in names:
            _bind_local(n, b_sn if len(names) == 1 else None)
        walk(node.condition)
        walk(node.then_block)
        local_names.clear()
        local_names.update(saved)
        local_var_types.clear()
        local_var_types.update(saved_types)
        walk(node.else_block)
        return
      if isinstance(node, GuardStmtNode):
        saved_for_else = set(local_names)
        saved_types_for_else = dict(local_var_types)
        for clause in node.clauses:
          if clause.binding is not None:
            if clause.binding.is_mutable:
              mark_write(clause.binding.expr, node)
            walk(clause.binding.expr)
            b_sn = self._infer_expr_struct_name(
              clause.binding.expr, local_var_types, struct_name=struct_name
            )
            names = clause.binding.let_names or [clause.binding.let_name]
            for n in names:
              _bind_local(n, b_sn if len(names) == 1 else None)
          elif clause.condition is not None:
            walk(clause.condition)
        post_guard = set(local_names)
        post_guard_types = dict(local_var_types)
        local_names.clear()
        local_names.update(saved_for_else)
        local_var_types.clear()
        local_var_types.update(saved_types_for_else)
        walk(node.else_block)
        local_names.clear()
        local_names.update(post_guard)
        local_var_types.clear()
        local_var_types.update(post_guard_types)
        return
      if isinstance(node, ForNode):
        if node.is_mutable:
          mark_write(node.iterable, node)
        walk(node.iterable)
        saved = set(local_names)
        saved_types = dict(local_var_types)
        if node.key_var:
          _bind_local(node.key_var, None)
        if node.val_var:
          _bind_local(node.val_var, None)
        walk(node.block)
        local_names.clear()
        local_names.update(saved)
        local_var_types.clear()
        local_var_types.update(saved_types)
        return
      if isinstance(node, VarDeclNode):
        for e in node.exprs:
          if node.is_mutable:
            mark_write(e, node)
          walk(e)
        for idx, n in enumerate(node.names):
          tnode = node.val_types[idx] if idx < len(node.val_types) else None
          expr = node.exprs[idx] if idx < len(node.exprs) else None
          s_name = self._extract_struct_name_from_type_node(tnode)
          if s_name is None:
            s_name = self._infer_expr_struct_name(
              expr, local_var_types, struct_name=struct_name
            )
          _bind_local(n, s_name)
        return
      if isinstance(node, AssignmentNode):
        for tgt in node.targets:
          mark_write(tgt, node)
          walk(tgt)
        for e in node.exprs:
          walk(e)
        return
      if isinstance(node, (StructInitializerNode, CloneNode)):
        if node.arena_expr is not None:
          mark_write(node.arena_expr, node)
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)):
            walk(v)
        return
      if isinstance(node, LambdaNode):
        saved = set(local_names)
        saved_types = dict(local_var_types)
        for p in node.parameters or []:
          p_sn = self._extract_struct_name_from_type_node(p.param_type)
          _bind_local(p.name, p_sn)
        walk(node.body)
        local_names.clear()
        local_names.update(saved)
        local_var_types.clear()
        local_var_types.update(saved_types)
        return
      if isinstance(node, IdentifierNode):
        mark_read(node.name, node)
        return
      if isinstance(node, CallNode):
        recv_struct: str | None = None
        if isinstance(node.callee, IdentifierNode):
          callee_name = node.callee.name
          if callee_name in local_names:
            self.func_has_dynamic.add(func_id)
          elif callee_name in self.module_var_globals:
            mark_read(callee_name, node)
            self.func_has_dynamic.add(func_id)
          elif isinstance(
            self.symbol_table.lookup_type(callee_name), StructType
          ):
            direct_calls.update(
              self._resolve_struct_method_callees(callee_name, "__init__")
            )
          else:
            direct_calls.add(callee_name)
        elif isinstance(node.callee, MemberAccessNode):
          walk(node.callee.receiver)
          m_name = node.callee.member
          recv = node.callee.receiver
          is_static_struct = (
            isinstance(recv, IdentifierNode)
            and recv.name not in local_names
            and isinstance(self.symbol_table.lookup_type(recv.name), StructType)
          )
          is_module_call = (
            isinstance(recv, IdentifierNode)
            and recv.name not in local_names
            and isinstance(self.symbol_table.lookup(recv.name), ModuleSymbol)
          )
          if is_static_struct and isinstance(recv, IdentifierNode):
            recv_struct = recv.name
            direct_calls.update(
              self._resolve_struct_method_callees(recv.name, m_name)
            )
          elif is_module_call:
            pass
          else:
            recv_struct = self._infer_expr_struct_name(
              recv, local_var_types, struct_name=struct_name
            )
            if recv_struct is not None:
              direct_calls.update(
                self._resolve_struct_method_callees(recv_struct, m_name)
              )
            else:
              direct_calls.add(f"*.{m_name}")
          is_mut_method: bool | None = None
          if recv_struct is not None:
            st = self.symbol_table.lookup_type(recv_struct)
            if isinstance(st, StructType):
              m_info = st.get_method(m_name, self.symbol_table)
              if m_info is not None:
                is_mut_method = m_info.modifier == "var"
          if is_mut_method is None:
            is_mut_method = m_name in self._mutating_method_names or (
              m_name in ("filter", "map")
              and any(a.name == "in_place" for a in node.arguments)
            )
          if is_mut_method:
            mark_write(recv, node)
        else:
          walk(node.callee)
          self.func_has_dynamic.add(func_id)
        for idx, arg in enumerate(node.arguments):
          if _callee_param_is_mutable(
            node.callee, idx, arg.name, recv_struct=recv_struct
          ):
            mark_write(arg.expr, node)
          walk(arg.expr)
        return
      if isinstance(node, ASTNode):
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)):
            walk(v)

    walk(decl.body)
    self.func_direct_globals[func_id] = direct_globals
    self.func_direct_global_writes[func_id] = direct_global_writes
    self.func_direct_calls[func_id] = direct_calls

  def _scan_lambda_stack_borrows(self, lambda_node: LambdaNode) -> set[str]:
    """Finds enclosing local stack non-copyable or var bindings in lambda."""
    local_names: set[str] = {p.name for p in lambda_node.parameters}
    borrows: set[str] = set()

    def walk(node: Any) -> None:
      if node is None:
        return
      if isinstance(node, list):
        for item in node:
          walk(item)
        return
      if isinstance(node, BlockNode):
        saved = set(local_names)
        walk(node.statements)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, IfNode):
        saved = set(local_names)
        for b in node.bindings:
          walk(b.expr)
          for n in b.let_names or [b.let_name]:
            local_names.add(n)
        walk(node.condition)
        walk(node.then_block)
        local_names.clear()
        local_names.update(saved)
        walk(node.else_block)
        return
      if isinstance(node, GuardStmtNode):
        saved_for_else = set(local_names)
        for clause in node.clauses:
          if clause.binding is not None:
            walk(clause.binding.expr)
            for n in clause.binding.let_names or [clause.binding.let_name]:
              local_names.add(n)
          if clause.condition is not None:
            walk(clause.condition)
        after_guard = set(local_names)
        local_names.clear()
        local_names.update(saved_for_else)
        walk(node.else_block)
        local_names.clear()
        local_names.update(after_guard)
        return
      if isinstance(node, ForNode):
        walk(node.iterable)
        saved = set(local_names)
        if node.key_var:
          local_names.add(node.key_var)
        if node.val_var:
          local_names.add(node.val_var)
        walk(node.block)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, VarDeclNode):
        for e in node.exprs:
          walk(e)
        for n in node.names:
          local_names.add(n)
        return
      if isinstance(node, LambdaNode):
        saved = set(local_names)
        for p in node.parameters:
          local_names.add(p.name)
        walk(node.body)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, (IdentifierNode, MoveNode)):
        if node.name not in local_names:
          sym = self.symbol_table.lookup(node.name)
          if isinstance(sym, VariableSymbol) and (
            sym.scope_defined is not None
            and sym.scope_defined.parent is not None
          ):
            is_copyable = sym.symbol_type.is_implicitly_copyable_type(
              self.symbol_table
            )
            is_plain_stack = (
              not is_copyable
              and not sym.arena_dep_records
              and not sym.symbol_type.is_shared_ref_lvalue_type()
            )
            if sym.is_mutable or is_plain_stack or sym.stack_borrow_symbols:
              borrows.add(sym.name)
              borrows.update(sym.stack_borrow_symbols)
        return
      if isinstance(node, ASTNode):
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)):
            walk(v)

    walk(lambda_node.body)
    return borrows

  def _scan_lambda_capture_modes(
    self, lambda_node: LambdaNode
  ) -> tuple[set[str], set[str], set[str]]:
    """Returns `(mutated_captures, read_captures, value_read_captures)` for
    outer variables in *lambda_node*.

    `read_captures` tracks reference-type outer variables (for borrow/arena
    checks). `value_read_captures` tracks non-global value-type outer variables
    (primitives, enums, local closures) so codegen hoisting passes know whether
    the lambda depends on any enclosing local lexical scope.
    """
    local_names: set[str] = {p.name for p in lambda_node.parameters}
    mutated: set[str] = set()
    read: set[str] = set()
    value_reads: set[str] = set()
    root_scope = self.symbol_table.current_scope
    while root_scope.parent is not None:
      root_scope = root_scope.parent
    collection_mutators = {
      "push",
      "pop",
      "insert",
      "get_or_insert",
      "remove",
      "clear",
      "swap",
      "reverse",
      "sort",
    }

    def record_mutated(expr: ASTNode) -> None:
      root = ArenaChecker.get_root_identifier(expr)
      if root and root.name not in local_names:
        sym = self.symbol_table.lookup(root.name)
        if isinstance(sym, VariableSymbol):
          mutated.add(sym.name)

    def walk(node: Any) -> None:
      if node is None:
        return
      if isinstance(node, list):
        for item in node:
          walk(item)
        return
      if isinstance(node, BlockNode):
        saved = set(local_names)
        walk(node.statements)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, IfNode):
        saved = set(local_names)
        for b in node.bindings:
          walk(b.expr)
          if b.is_mutable:
            record_mutated(b.expr)
          for n in b.let_names or [b.let_name]:
            local_names.add(n)
        walk(node.condition)
        walk(node.then_block)
        local_names.clear()
        local_names.update(saved)
        walk(node.else_block)
        return
      if isinstance(node, GuardStmtNode):
        saved_for_else = set(local_names)
        for clause in node.clauses:
          if clause.binding is not None:
            walk(clause.binding.expr)
            if clause.binding.is_mutable:
              record_mutated(clause.binding.expr)
            for n in clause.binding.let_names or [clause.binding.let_name]:
              local_names.add(n)
          if clause.condition is not None:
            walk(clause.condition)
        after_guard = set(local_names)
        local_names.clear()
        local_names.update(saved_for_else)
        walk(node.else_block)
        local_names.clear()
        local_names.update(after_guard)
        return
      if isinstance(node, ForNode):
        walk(node.iterable)
        if node.is_mutable:
          record_mutated(node.iterable)
        saved = set(local_names)
        if node.key_var:
          local_names.add(node.key_var)
        if node.val_var:
          local_names.add(node.val_var)
        walk(node.block)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, VarDeclNode):
        for e in node.exprs:
          if node.is_mutable:
            record_mutated(e)
          walk(e)
        for n in node.names:
          local_names.add(n)
        return
      if isinstance(node, AssignmentNode):
        for target in node.targets:
          record_mutated(target)
          walk(target)
        for e in node.exprs:
          walk(e)
        return
      if isinstance(node, CallNode):
        if isinstance(node.callee, MemberAccessNode):
          recv = node.callee.receiver
          recv_type = self.node_types.get(recv)
          if isinstance(recv_type, OptionalType):
            recv_type = recv_type.base_type
          if isinstance(recv_type, RefType):
            recv_type = recv_type.inner_type
          is_mut_method = False
          if isinstance(recv_type, StructType):
            m = recv_type.get_method(node.callee.member, self.symbol_table)
            is_mut_method = bool(m and m.modifier == "var")
          elif isinstance(recv_type, TraitType):
            fn = recv_type.methods.get(node.callee.member)
            is_mut_method = bool(
              fn
              and isinstance(fn.ast_decl, TraitMemberNode)
              and fn.ast_decl.modifier == "var"
            )
          elif isinstance(recv_type, (ArrayType, MapType)):
            if node.callee.member in collection_mutators:
              is_mut_method = True
            elif node.callee.member in ("map", "filter"):
              from sapphire.parser.ast import LiteralNode

              has_in_place = False
              for a_idx, a in enumerate(node.arguments):
                # Treat any non-`false` literal (e.g. `true` or dynamic bool)
                # as potentially mutating in place.
                if (
                  a.name == "in_place" or (a.name is None and a_idx == 1)
                ) and not (
                  isinstance(a.expr, LiteralNode)
                  and a.expr.lit_type == "bool"
                  and a.expr.value is False
                ):
                  has_in_place = True
                  break
              if has_in_place:
                is_mut_method = True
          elif isinstance(recv_type, CoroutineType) and node.callee.member in (
            "step",
            "reset",
          ):
            is_mut_method = True
          if is_mut_method:
            record_mutated(recv)
          walk(recv)
        else:
          walk(node.callee)
        callee_type = self.node_types.get(node.callee)
        if isinstance(callee_type, FunctionType):
          param_muts = callee_type.param_mutabilities or []
          param_names = callee_type.param_names or []
          if callee_type.has_self and isinstance(node.callee, MemberAccessNode):
            param_muts = param_muts[1:]
            param_names = param_names[1:] if param_names else []
          for idx, arg in enumerate(node.arguments):
            p_idx = idx
            if arg.name and param_names and arg.name in param_names:
              p_idx = param_names.index(arg.name)
            if p_idx < len(param_muts) and param_muts[p_idx]:
              record_mutated(arg.expr)
        for arg in node.arguments:
          walk(arg.expr)
        return
      if isinstance(node, LambdaNode):
        saved = set(local_names)
        for p in node.parameters:
          local_names.add(p.name)
        walk(node.body)
        local_names.clear()
        local_names.update(saved)
        return
      if isinstance(node, (IdentifierNode, MoveNode)):
        if node.name not in local_names:
          sym = self.symbol_table.lookup(node.name)
          if isinstance(sym, VariableSymbol):
            if ArenaChecker.is_reference_type(sym.symbol_type):
              read.add(sym.name)
            elif root_scope.symbols.get(sym.name) is not sym:
              value_reads.add(sym.name)
            mutated.update(sym.closure_mutated_captures)
            read.update(sym.closure_read_captures)
        return
      if isinstance(node, ASTNode):
        for f in dataclass_fields(node):
          v = getattr(node, f.name)
          if isinstance(v, (ASTNode, list)):
            walk(v)

    walk(lambda_node.body)
    read -= mutated
    value_reads -= mutated | read
    return (mutated, read, value_reads)
