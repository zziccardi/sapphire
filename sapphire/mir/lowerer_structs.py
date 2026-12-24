"""Structs, modules, generics, and constant-folding mixin for MIR lowering.

Provides `_MirStructsLoweringMixin` for Phase 2A struct/module registration:

- Cross-module context switching and stdlib file filtering
- Struct shells, canonical flattened fields, static `let` constants, and
  `impl` / concrete `impl Trait for Struct` method registration
- Lazy specialization of inherited methods and qualified ancestor dispatch
  (`Parent.method(self, ...)`) against each concrete child struct layout
- Compile-time scalar/enum constant folding and struct literal initializers
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ASTNode,
  BinaryOpNode,
  FuncDeclNode,
  IdentifierNode,
  ImplBlockNode,
  LiteralNode,
  MemberAccessNode,
  StructDeclNode,
  StructInitializerNode,
  TernaryExprNode,
  TraitDeclNode,
  TraitMemberNode,
  UnaryOpNode,
)
from sapphire.semantics.symbol_table import ModuleSymbol
from sapphire.semantics.symbol_table import ModuleType as SemaModuleType
from sapphire.semantics.types import CoroutineType as SemaCoroutineType
from sapphire.semantics.types import EnumType as SemaEnumType
from sapphire.semantics.types import StructMethod as SemaStructMethod
from sapphire.semantics.types import StructType as SemaStructType
from sapphire.semantics.types import Type as SemaType

from .lowerer_state import (
  MirLoweringError,
  _FuncEntry,
  _FunctionBuilder,
  _ModuleSession,
  _StructInfo,
  _TypeInterner,
)
from .schema import (
  AggregateRvalue,
  ArenaType,
  ArrayType,
  AssignStmt,
  BoolConst,
  BoolType,
  ConstOperand,
  ConstValue,
  CopyOperand,
  EnumDef,
  EnumType,
  EnumVariantConst,
  FieldDef,
  FloatConst,
  FloatType,
  FuncId,
  FunctionType,
  IntConst,
  IntType,
  Lvalue,
  MapType,
  MirSpan,
  MirTypeDef,
  MoveOperand,
  NoneConst,
  Operand,
  OptionalType,
  ProtoDef,
  ProtoType,
  RefType,
  SharedRefType,
  StringConst,
  StringType,
  StructAggregate,
  StructDef,
  StructType,
  TraitImplEntry,
  TypeDefId,
  TypeId,
  WeakRefType,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext

_STDLIB_ROOT = (Path(__file__).resolve().parent.parent / "lib").resolve()


def _is_stdlib_file(file_path: str) -> bool:
  """Returns True when *file_path* lives inside Sapphire's `sapphire/lib/`."""
  try:
    resolved = Path(file_path).resolve()
    resolved.relative_to(_STDLIB_ROOT)
    return True
  except (OSError, ValueError):
    return False


def _qualify(module_key: str, name: str) -> str:
  return f"{module_key}.{name}" if module_key else name


class _MirStructsLoweringMixin:
  """Lowers Sapphire structs, modules, generics, and constant expressions."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _source_file: str
    _current_module_key: str
    _sessions: dict[str, _ModuleSession]
    _path_to_module_key: dict[str, str]
    _interner: _TypeInterner
    _type_defs: list[MirTypeDef]
    _enum_defs: dict[tuple[str, str], tuple[TypeDefId, dict[str, int]]]
    _struct_by_key: dict[tuple[str, str], _StructInfo]
    _struct_by_def_id: dict[TypeDefId, _StructInfo]
    _const_global_values: dict[tuple[str, str], ConstValue]
    _func_entries: list[_FuncEntry]
    _func_by_key: dict[tuple[str, str], _FuncEntry]

    def _span(self, node: ASTNode | None) -> MirSpan: ...
    def _error(
      self, message: str, node: ASTNode | None = None
    ) -> MirLoweringError: ...
    def _intern_sema_type(
      self, sema_type: SemaType | None, node: ASTNode | None = None
    ) -> TypeId: ...
    def _type_needs_drop(self, tid: TypeId) -> bool: ...
    def _coerce_operand(
      self,
      fb: _FunctionBuilder,
      op: Operand,
      actual_tid: TypeId,
      expected_tid: TypeId | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_expr(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      *,
      expected_tid: TypeId | None = None,
    ) -> tuple[Operand, TypeId]: ...
    def _materialize_arg(
      self,
      fb: _FunctionBuilder,
      arg_expr: ASTNode,
      param_tid: TypeId,
      span: MirSpan,
    ) -> Operand: ...
    def _lower_proto_alloc(
      self,
      fb: _FunctionBuilder,
      expr: StructInitializerNode,
      info: _StructInfo,
      ordered_ops: tuple[Operand, ...],
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...

  @contextmanager
  def _in_module(self, module_key: str) -> Iterator[None]:
    """Switches active semantic context and file path to *module_key*."""
    prev_key = self._current_module_key
    prev_ctx = self._ctx
    prev_file = self._source_file
    session = self._sessions[module_key]
    self._current_module_key = module_key
    self._ctx = session.ctx
    self._source_file = session.file_path
    try:
      yield
    finally:
      self._current_module_key = prev_key
      self._ctx = prev_ctx
      self._source_file = prev_file

  def _module_key_for_defining_module(
    self, defining_module: str | None
  ) -> str | None:
    if not defining_module:
      return None
    direct = self._path_to_module_key.get(defining_module)
    if direct is not None:
      return direct
    return self._path_to_module_key.get(str(Path(defining_module).resolve()))

  def _module_key_for_module_type(
    self, mod_type: SemaModuleType, receiver_node: ASTNode
  ) -> str | None:
    """Resolves a `ModuleType` receiver expression to its module key."""
    if isinstance(receiver_node, IdentifierNode):
      sym = self._ctx.symbol_table.lookup(receiver_node.name)
      if isinstance(sym, ModuleSymbol) and sym.file_path:
        return self._module_key_for_defining_module(sym.file_path)
    return None

  def _resolve_module_func_entry(
    self, mod_key: str, member_name: str
  ) -> _FuncEntry | None:
    """Resolves a module function, following `export { sym as alias }` links."""
    direct = self._func_by_key.get((mod_key, member_name))
    if direct is not None:
      return direct
    sess = self._sessions.get(mod_key)
    if sess is None or sess.program.export_block is None:
      return None
    for spec in sess.program.export_block.specifiers:
      if spec.exported_name != member_name:
        continue
      if spec.module_prefix is None:
        return self._func_by_key.get((mod_key, spec.symbol))
      mod_sym = sess.ctx.symbol_table.lookup(spec.module_prefix)
      if isinstance(mod_sym, ModuleSymbol) and mod_sym.file_path:
        target_key = self._module_key_for_defining_module(mod_sym.file_path)
        if target_key is not None:
          return self._resolve_module_func_entry(target_key, spec.symbol)
    return None

  def _lookup_enum_entry(
    self, name: str, defining_module: str | None = None
  ) -> tuple[TypeDefId, dict[str, int]] | None:
    mod_key = self._module_key_for_defining_module(defining_module)
    for key in (mod_key, self._current_module_key, ""):
      if key is not None and (key, name) in self._enum_defs:
        return self._enum_defs[(key, name)]
    return None

  def _lookup_struct_info(
    self, sema_struct: SemaStructType, node: ASTNode | None = None
  ) -> _StructInfo:
    mod_key = self._module_key_for_defining_module(sema_struct.defining_module)
    for key in (mod_key, self._current_module_key, ""):
      if key is not None and (key, sema_struct.name) in self._struct_by_key:
        return self._struct_by_key[(key, sema_struct.name)]
    raise self._error(f"Unregistered struct type '{sema_struct.name}'", node)

  def _register_struct_shell(
    self,
    decl: StructDeclNode,
    module_key: str,
    reachable: set[str] | None,
  ) -> None:
    if decl.type_params:
      return
    if (
      module_key == "" and reachable is not None and decl.name not in reachable
    ):
      return
    sym = self._ctx.symbol_table.lookup(decl.name)
    sema_struct = sym.symbol_type if sym is not None else None
    if not isinstance(sema_struct, SemaStructType):
      raise self._error(
        f"Missing resolved struct metadata for '{decl.name}'", decl
      )
    if (module_key, decl.name) in self._struct_by_key:
      return
    def_id = len(self._type_defs)
    mir_name = _qualify(module_key, decl.name)
    if decl.is_prototype:
      self._type_defs.append(
        MirTypeDef(id=def_id, name=mir_name, kind=ProtoDef(fields=()))
      )
      tid = self._interner.intern(ProtoType(def_id=def_id))
    else:
      self._type_defs.append(
        MirTypeDef(id=def_id, name=mir_name, kind=StructDef(fields=()))
      )
      tid = self._interner.intern(StructType(def_id=def_id))
    info = _StructInfo(
      def_id=def_id,
      type_id=tid,
      mir_name=mir_name,
      module_key=module_key,
      decl=decl,
      sema_struct=sema_struct,
    )
    self._struct_by_key[(module_key, decl.name)] = info
    self._struct_by_def_id[def_id] = info

  def _find_field_default_owner(
    self, info: _StructInfo, field_name: str
  ) -> tuple[ASTNode | None, str]:
    """Finds the default expression and owning module for an instance field."""
    for fnode in info.decl.fields:
      if not fnode.is_static and fnode.name == field_name:
        return fnode.default_expr, info.module_key
    for parent_sema in info.sema_struct.parent_types:
      parent_mod = (
        self._module_key_for_defining_module(parent_sema.defining_module)
        or info.module_key
      )
      parent_info = self._struct_by_key.get((parent_mod, parent_sema.name))
      if parent_info is not None:
        expr, mod_key = self._find_field_default_owner(parent_info, field_name)
        if expr is not None:
          return expr, mod_key
    return None, info.module_key

  def _collect_static_consts(
    self, info: _StructInfo
  ) -> dict[str, tuple[ASTNode, TypeId, str]]:
    """Collects static `let` constants from ancestors and this struct."""
    result: dict[str, tuple[ASTNode, TypeId, str]] = {}
    for parent_sema in info.sema_struct.parent_types:
      parent_mod = (
        self._module_key_for_defining_module(parent_sema.defining_module)
        or info.module_key
      )
      parent_info = self._struct_by_key.get((parent_mod, parent_sema.name))
      if parent_info is not None:
        result.update(self._collect_static_consts(parent_info))
    with self._in_module(info.module_key):
      for fnode in info.decl.fields:
        if not fnode.is_static or fnode.default_expr is None:
          continue
        sfield = info.sema_struct.static_fields.get(fnode.name)
        sema_t = sfield.field_type if sfield is not None else None
        tid = self._intern_sema_type(sema_t, fnode)
        result[fnode.name] = (fnode.default_expr, tid, info.module_key)
    return result

  def _populate_struct_fields(self, info: _StructInfo) -> None:
    with self._in_module(info.module_key):
      canonical: Any = self._ctx.canonical_struct_fields.get(info.decl)
      if canonical is not None:
        field_names: list[str] = [
          entry[0] if isinstance(entry, tuple) else entry.name
          for entry in canonical
        ]
      else:
        field_names = list(info.sema_struct.fields.keys())
      field_defs: list[FieldDef] = []
      for fname in field_names:
        sfield = info.sema_struct.fields.get(fname)
        if sfield is None or sfield.is_static:
          continue
        ftid = self._intern_sema_type(sfield.field_type, info.decl)
        idx = len(field_defs)
        info.field_order.append(fname)
        info.field_index[fname] = idx
        info.field_types[fname] = ftid
        default_expr, default_mod = self._find_field_default_owner(info, fname)
        info.field_default_exprs[fname] = default_expr
        info.field_default_modules[fname] = default_mod
        field_defs.append(
          FieldDef(name=fname, type_id=ftid, mutable=sfield.is_mutable)
        )
      info.static_const_exprs = self._collect_static_consts(info)
      if info.decl.is_prototype:
        parent_def_id: TypeDefId | None = None
        if info.sema_struct.parent_types:
          p_sema = info.sema_struct.parent_types[0]
          p_mod = (
            self._module_key_for_defining_module(p_sema.defining_module)
            or info.module_key
          )
          p_info = self._struct_by_key.get((p_mod, p_sema.name))
          if p_info is not None:
            parent_def_id = p_info.def_id
        self._type_defs[info.def_id] = MirTypeDef(
          id=info.def_id,
          name=info.mir_name,
          kind=ProtoDef(fields=tuple(field_defs), parent=parent_def_id),
        )
      else:
        self._type_defs[info.def_id] = MirTypeDef(
          id=info.def_id,
          name=info.mir_name,
          kind=StructDef(fields=tuple(field_defs)),
        )

  def _update_struct_def(
    self,
    def_id: TypeDefId,
    *,
    destructor: FuncId | None = None,
    copy_hook: FuncId | None = None,
    parent_destructors: tuple[FuncId, ...] | None = None,
    has_diamond_destructor: bool | None = None,
    traits: tuple[TraitImplEntry, ...] | None = None,
  ) -> None:
    """Rebuilds a `StructDef`/`ProtoDef` entry with updated hook metadata."""
    td = self._type_defs[def_id]
    if isinstance(td.kind, ProtoDef):
      self._type_defs[def_id] = MirTypeDef(
        id=td.id,
        name=td.name,
        kind=ProtoDef(
          fields=td.kind.fields,
          parent=td.kind.parent,
          destructor=(
            destructor if destructor is not None else td.kind.destructor
          ),
          traits=traits if traits is not None else td.kind.traits,
        ),
      )
      return
    if not isinstance(td.kind, StructDef):
      return
    self._type_defs[def_id] = MirTypeDef(
      id=td.id,
      name=td.name,
      kind=StructDef(
        fields=td.kind.fields,
        destructor=(
          destructor if destructor is not None else td.kind.destructor
        ),
        parent_destructors=(
          parent_destructors
          if parent_destructors is not None
          else td.kind.parent_destructors
        ),
        copy_hook=copy_hook if copy_hook is not None else td.kind.copy_hook,
        traits=traits if traits is not None else td.kind.traits,
        has_diamond_destructor=(
          has_diamond_destructor
          if has_diamond_destructor is not None
          else td.kind.has_diamond_destructor
        ),
      ),
    )

  def _register_impl_block(self, impl: ImplBlockNode, module_key: str) -> None:
    if impl.type_params:
      return
    info = self._struct_by_key.get((module_key, impl.struct_name))
    if info is None:
      return
    for member in impl.members:
      fdecl = member.func_decl
      if fdecl.type_params:
        continue
      sema_method = info.sema_struct.methods.get(fdecl.name)
      if sema_method is None:
        continue
      is_static = member.modifier == "static"
      is_dtor = fdecl.name == "__del__"
      is_mut_self = (
        member.modifier == "var" or fdecl.name == "__init__" or is_dtor
      )
      is_suite_test = (
        module_key == ""
        and impl.trait_name is not None
        and (
          impl.trait_name == "TestCase"
          or impl.trait_name.endswith(".TestCase")
        )
        and any(ann.name == "test" for ann in fdecl.annotations)
      )
      mir_name = (
        f"{info.mir_name}.__suite_impl_{fdecl.name}"
        if is_suite_test
        else f"{info.mir_name}.{fdecl.name}"
      )
      fid = len(self._func_entries)
      entry = _FuncEntry(
        func_id=fid,
        mir_name=mir_name,
        decl=fdecl,
        sema_fn=sema_method.method_type,
        module_key=module_key,
        self_struct=None if is_static else info,
        self_mutable=is_mut_self,
        is_test=False,
        is_destructor=is_dtor,
        is_coroutine=isinstance(
          sema_method.method_type.return_type, SemaCoroutineType
        ),
        dtor_owner_def_id=info.def_id if is_dtor else None,
      )
      self._func_entries.append(entry)
      info.methods[fdecl.name] = fid
      if fdecl.name == "__init__":
        info.init_func_id = fid
      elif fdecl.name == "__copy__":
        info.copy_func_id = fid
        self._update_struct_def(info.def_id, copy_hook=fid)
      elif is_dtor:
        info.dtor_func_id = fid
        self._update_struct_def(info.def_id, destructor=fid)

  def _collect_parent_destructors(
    self, info: _StructInfo
  ) -> tuple[tuple[FuncId, ...], bool]:
    """Computes deduplicated reverse-DFS ancestor `__del__` order for *info*.

    Sapphire prohibits struct up-casting, so every value struct's concrete
    destructor chain—including diamond deduplication where a shared base runs
    once in reverse parent order—is statically determined per concrete child
    and specialized against the child's flattened field indices.
    """
    ordered: list[FuncId] = []
    visited: set[tuple[str | None, str]] = set()
    has_diamond = False

    def walk(sema_struct: SemaStructType) -> None:
      nonlocal has_diamond
      for parent in reversed(sema_struct.parent_types):
        pkey = (parent.defining_module, parent.name)
        if pkey in visited:
          has_diamond = True
          continue
        visited.add(pkey)
        dtor_method = parent.methods.get("__del__")
        if dtor_method is not None and isinstance(
          dtor_method.ast_decl, FuncDeclNode
        ):
          entry = self._resolve_ancestor_method(
            info, parent, "__del__", dtor_method, info.decl
          )
          entry.is_destructor = True
          entry.dtor_owner_def_id = info.def_id
          entry.self_mutable = True
          ordered.append(entry.func_id)
        walk(parent)

    walk(info.sema_struct)
    return tuple(ordered), has_diamond

  def _finalize_struct_destructors(self) -> None:
    """Populates `parent_destructors` and diamond flags on all structs."""
    for info in self._struct_by_def_id.values():
      if not info.sema_struct.parent_types:
        continue
      parent_dtors, has_diamond = self._collect_parent_destructors(info)
      if parent_dtors or has_diamond:
        self._update_struct_def(
          info.def_id,
          parent_destructors=parent_dtors,
          has_diamond_destructor=has_diamond,
        )

  def _find_method_owner_module(
    self, info: _StructInfo, ast_decl: FuncDeclNode | TraitMemberNode
  ) -> str:
    """Finds the module key that defined *ast_decl* along *info*'s hierarchy."""
    for sess in self._sessions.values():
      for decl in sess.program.declarations:
        if isinstance(decl, ImplBlockNode):
          for member in decl.members:
            if member.func_decl is ast_decl:
              return sess.key
        elif isinstance(decl, TraitDeclNode):
          for tmember in decl.members:
            if tmember is ast_decl:
              return sess.key
    return info.module_key

  def _lookup_sema_method(
    self, sema_struct: SemaStructType, method_name: str
  ) -> SemaStructMethod | None:
    """Looks up *method_name* on *sema_struct* or its ancestor structs."""
    method = sema_struct.methods.get(method_name)
    if method is not None:
      return method
    for parent in sema_struct.parent_types:
      found = self._lookup_sema_method(parent, method_name)
      if found is not None:
        return found
    return None

  def _resolve_instance_method(
    self, info: _StructInfo, method_name: str, node: ASTNode
  ) -> _FuncEntry:
    """Returns a method `_FuncEntry`, specializing inherited/default methods."""
    existing_fid = info.methods.get(method_name)
    if existing_fid is not None:
      return self._func_entries[existing_fid]
    sema_method = self._lookup_sema_method(info.sema_struct, method_name)
    if sema_method is None or not isinstance(
      sema_method.ast_decl, (FuncDeclNode, TraitMemberNode)
    ):
      raise self._error(
        f"Method '{method_name}' not found on struct '{info.mir_name}'", node
      )
    owner_mod = self._find_method_owner_module(info, sema_method.ast_decl)
    fid = len(self._func_entries)
    entry = _FuncEntry(
      func_id=fid,
      mir_name=f"{info.mir_name}.{method_name}",
      decl=sema_method.ast_decl,
      sema_fn=sema_method.method_type,
      module_key=owner_mod,
      self_struct=info,
      self_mutable=sema_method.modifier == "var",
      is_test=False,
      is_coroutine=isinstance(
        sema_method.method_type.return_type, SemaCoroutineType
      ),
    )
    self._func_entries.append(entry)
    info.methods[method_name] = fid
    return entry

  def _resolve_ancestor_method(
    self,
    child_info: _StructInfo,
    ancestor_sema: SemaStructType,
    method_name: str,
    sema_method: SemaStructMethod,
    node: ASTNode,
  ) -> _FuncEntry:
    """Specializes a qualified ancestor method (`Parent.m(self, ...)`).

    Because Sapphire flattens multiple-inheritance parent fields into each child
    struct at distinct indices, specializing ancestor methods per concrete child
    keeps `self.<field>` field indices exact without pointer adjustment.
    """
    ancestor_mod = (
      self._module_key_for_defining_module(ancestor_sema.defining_module)
      or child_info.module_key
    )
    ancestor_key = _qualify(ancestor_mod, ancestor_sema.name)
    cache_key = (ancestor_key, method_name)
    existing_fid = child_info.ancestor_methods.get(cache_key)
    if existing_fid is not None:
      return self._func_entries[existing_fid]
    if not isinstance(sema_method.ast_decl, (FuncDeclNode, TraitMemberNode)):
      raise self._error(
        f"Missing AST body for ancestor method "
        f"'{ancestor_sema.name}.{method_name}'",
        node,
      )
    owner_mod = self._find_method_owner_module(child_info, sema_method.ast_decl)
    fid = len(self._func_entries)
    entry = _FuncEntry(
      func_id=fid,
      mir_name=f"{child_info.mir_name}.__ancestor__{ancestor_key}.{method_name}",
      decl=sema_method.ast_decl,
      sema_fn=sema_method.method_type,
      module_key=owner_mod,
      self_struct=child_info,
      self_mutable=sema_method.modifier == "var",
      is_test=False,
    )
    self._func_entries.append(entry)
    child_info.ancestor_methods[cache_key] = fid
    return entry

  def _try_eval_binary_const(
    self, op: str, lhs: ConstValue, rhs: ConstValue
  ) -> ConstValue | None:
    if isinstance(lhs, BoolConst) and isinstance(rhs, BoolConst):
      bool_ops = {
        "&&": lhs.value and rhs.value,
        "||": lhs.value or rhs.value,
        "==": lhs.value == rhs.value,
        "!=": lhs.value != rhs.value,
      }
      return BoolConst(bool_ops[op]) if op in bool_ops else None
    if not isinstance(lhs, (IntConst, FloatConst)) or not isinstance(
      rhs, (IntConst, FloatConst)
    ):
      return None
    use_float = isinstance(lhs, FloatConst) or isinstance(rhs, FloatConst)
    if use_float:
      lv_f, rv_f = float(lhs.value), float(rhs.value)
      res_f: float | None = None
      if op == "+":
        res_f = lv_f + rv_f
      elif op == "-":
        res_f = lv_f - rv_f
      elif op == "*":
        res_f = lv_f * rv_f
      elif op == "/" and rv_f != 0.0:
        res_f = lv_f / rv_f
      if res_f is not None:
        return FloatConst(res_f) if math.isfinite(res_f) else None
    else:
      lv_i, rv_i = int(lhs.value), int(rhs.value)
      res_i: int | None = None
      if op == "+":
        res_i = lv_i + rv_i
      elif op == "-":
        res_i = lv_i - rv_i
      elif op == "*":
        res_i = lv_i * rv_i
      elif op in ("/", "%") and rv_i != 0:
        sign = -1 if (lv_i < 0) ^ (rv_i < 0) else 1
        q = (abs(lv_i) // abs(rv_i)) * sign
        res_i = q if op == "/" else lv_i - q * rv_i
      if res_i is not None:
        return IntConst(res_i) if -(1 << 63) <= res_i < (1 << 63) else None
    lv: int | float = float(lhs.value) if use_float else lhs.value
    rv: int | float = float(rhs.value) if use_float else rhs.value
    cmp_ops = {
      "==": lv == rv,
      "!=": lv != rv,
      "<": lv < rv,
      "<=": lv <= rv,
      ">": lv > rv,
      ">=": lv >= rv,
    }
    return BoolConst(cmp_ops[op]) if op in cmp_ops else None

  def _try_eval_literal_const(
    self, expr: LiteralNode, expected: Any
  ) -> ConstValue | None:
    if expr.lit_type == "int":
      val = int(expr.value)
      if isinstance(expected, FloatType):
        fv = float(val)
        return FloatConst(fv) if math.isfinite(fv) else None
      return IntConst(val) if -(1 << 63) <= val < (1 << 63) else None
    if expr.lit_type == "float":
      fv = float(expr.value)
      return FloatConst(fv) if math.isfinite(fv) else None
    if expr.lit_type == "bool":
      return BoolConst(bool(expr.value))
    if expr.lit_type == "string":
      from sapphire.common.string_escapes import decode_sapphire_string

      return StringConst(decode_sapphire_string(str(expr.value)))
    return None

  def _try_eval_unary_const(
    self, expr: UnaryOpNode, expected_tid: TypeId
  ) -> ConstValue | None:
    inner = self._try_eval_const_expr(expr.expr, expected_tid)
    if inner is None:
      return None
    if expr.op == "+":
      return inner
    if expr.op == "-" and isinstance(inner, IntConst):
      neg = -inner.value
      return IntConst(neg) if -(1 << 63) <= neg < (1 << 63) else None
    if expr.op == "-" and isinstance(inner, FloatConst):
      neg_f = -inner.value
      return FloatConst(neg_f) if math.isfinite(neg_f) else None
    if expr.op == "!" and isinstance(inner, BoolConst):
      return BoolConst(not inner.value)
    return None

  def _try_eval_const_expr(
    self, expr: ASTNode, expected_tid: TypeId
  ) -> ConstValue | None:
    """Attempts compile-time constant folding for scalar/string/enum globals."""
    expected = self._interner.get(expected_tid)
    if isinstance(expected, OptionalType):
      if isinstance(expr, LiteralNode) and expr.lit_type == "none":
        return NoneConst()
      return None
    if not isinstance(
      expected, (IntType, FloatType, BoolType, StringType, EnumType)
    ):
      return None
    val = self._eval_const_node(expr, expected, expected_tid)
    if isinstance(expected, FloatType) and isinstance(val, IntConst):
      fv = float(val.value)
      return FloatConst(fv) if math.isfinite(fv) else None
    if isinstance(val, FloatConst) and not math.isfinite(val.value):
      return None
    return val

  def _eval_const_node(
    self, expr: ASTNode, expected: Any, expected_tid: TypeId
  ) -> ConstValue | None:
    """Evaluates a single constant-foldable AST node."""
    if isinstance(expr, LiteralNode):
      return self._try_eval_literal_const(expr, expected)
    if isinstance(expr, IdentifierNode):
      return self._const_global_values.get(
        (self._current_module_key, expr.name)
      )
    if isinstance(expr, UnaryOpNode):
      return self._try_eval_unary_const(expr, expected_tid)
    if isinstance(expr, BinaryOpNode):
      lhs_tid = self._intern_sema_type(self._ctx.get_type(expr.left), expr.left)
      rhs_tid = self._intern_sema_type(
        self._ctx.get_type(expr.right), expr.right
      )
      lhs = self._try_eval_const_expr(expr.left, lhs_tid)
      rhs = self._try_eval_const_expr(expr.right, rhs_tid)
      if lhs is None or rhs is None:
        return None
      if (
        expr.op == "+"
        and isinstance(lhs, StringConst)
        and isinstance(rhs, StringConst)
      ):
        return StringConst(lhs.value + rhs.value)
      return self._try_eval_binary_const(expr.op, lhs, rhs)
    if isinstance(expr, TernaryExprNode):
      cond = self._try_eval_const_expr(expr.condition, self._interner.bool_id)
      if not isinstance(cond, BoolConst):
        return None
      branch = expr.true_expr if cond.value else expr.false_expr
      return self._try_eval_const_expr(branch, expected_tid)
    if isinstance(expr, MemberAccessNode):
      return self._try_eval_member_const(expr)
    return None

  def _lookup_static_const(
    self, sema_struct: SemaStructType, member: str, node: ASTNode
  ) -> tuple[ASTNode, TypeId, str] | None:
    """Resolves a `static let` on a concrete struct or generic template."""
    mod_key = self._module_key_for_defining_module(sema_struct.defining_module)
    for key in (mod_key, self._current_module_key, ""):
      if key is not None and (key, sema_struct.name) in self._struct_by_key:
        info = self._struct_by_key[(key, sema_struct.name)]
        return info.static_const_exprs.get(member)
    # Generic struct templates are not instantiated into `_struct_by_key`, so
    # resolve their `static let` field directly from the defining module AST.
    target_mod = mod_key if mod_key is not None else self._current_module_key
    sess = self._sessions.get(target_mod)
    if sess is None:
      return None
    for stmt in sess.program.declarations:
      if not isinstance(stmt, StructDeclNode) or stmt.name != sema_struct.name:
        continue
      for fnode in stmt.fields:
        if (
          fnode.is_static
          and fnode.name == member
          and fnode.default_expr is not None
        ):
          sfield = sema_struct.static_fields.get(member)
          sema_t = sfield.field_type if sfield is not None else None
          with self._in_module(target_mod):
            tid = self._intern_sema_type(sema_t, fnode)
          return fnode.default_expr, tid, target_mod
    return None

  def _try_eval_member_const(self, expr: MemberAccessNode) -> ConstValue | None:
    recv_t = self._ctx.get_type(expr.receiver)
    if isinstance(recv_t, SemaEnumType):
      entry = self._lookup_enum_entry(recv_t.name, recv_t.defining_module)
      if entry is not None and expr.member in entry[1]:
        return EnumVariantConst(def_id=entry[0], variant=expr.member)
    if isinstance(recv_t, SemaStructType):
      sc = self._lookup_static_const(recv_t, expr.member, expr)
      if sc is not None:
        sc_expr, sc_tid, sc_mod = sc
        with self._in_module(sc_mod):
          return self._try_eval_const_expr(sc_expr, sc_tid)
    return None

  def _zero_const_for_type(self, tid: TypeId, node: ASTNode) -> Operand:
    mir_t = self._interner.get(tid)
    if isinstance(mir_t, IntType):
      return ConstOperand(IntConst(0), tid)
    if isinstance(mir_t, FloatType):
      return ConstOperand(FloatConst(0.0), tid)
    if isinstance(mir_t, BoolType):
      return ConstOperand(BoolConst(False), tid)
    if isinstance(mir_t, StringType):
      return ConstOperand(StringConst(""), tid)
    if isinstance(
      mir_t,
      (
        OptionalType,
        ArenaType,
        ProtoType,
        ArrayType,
        MapType,
        RefType,
        SharedRefType,
        WeakRefType,
        FunctionType,
      ),
    ):
      return ConstOperand(NoneConst(), tid)
    if isinstance(mir_t, EnumType):
      td = self._type_defs[mir_t.def_id]
      if isinstance(td.kind, EnumDef) and td.kind.variants:
        return ConstOperand(
          EnumVariantConst(
            def_id=mir_t.def_id, variant=td.kind.variants[0].name
          ),
          tid,
        )
    raise self._error(
      f"Cannot synthesize default zero value for MIR type {mir_t}", node
    )

  def _emit_default_struct_into(
    self,
    fb: _FunctionBuilder,
    info: _StructInfo,
    dest_lv: Lvalue,
    node: ASTNode,
    span: MirSpan,
  ) -> None:
    """Initializes *dest_lv* with default or zero field values for *info*."""
    field_ops: list[Operand] = []
    for fname in info.field_order:
      ftid = info.field_types[fname]
      default_expr = info.field_default_exprs[fname]
      if default_expr is not None:
        with self._in_module(info.field_default_modules[fname]):
          op, actual_tid = self._lower_expr(fb, default_expr, expected_tid=ftid)
          op, _ = self._coerce_operand(fb, op, actual_tid, ftid, span)
        field_ops.append(op)
      else:
        ft = self._interner.get(ftid)
        if isinstance(ft, StructType):
          sub_info = self._struct_by_def_id[ft.def_id]
          sub_drop = self._type_needs_drop(ftid)
          sub_loc = fb.alloc_local(
            ftid, mutable=True, needs_drop=sub_drop, span=span
          )
          if sub_drop:
            fb.start_temp_local(sub_loc)
          self._emit_default_struct_into(
            fb, sub_info, Lvalue(local=sub_loc), node, span
          )
          field_ops.append(
            MoveOperand(Lvalue(local=sub_loc))
            if sub_drop
            else CopyOperand(Lvalue(local=sub_loc))
          )
        else:
          field_ops.append(self._zero_const_for_type(ftid, node))
    fb.emit(
      AssignStmt(
        lvalue=dest_lv,
        rvalue=AggregateRvalue(
          aggregate_kind=StructAggregate(def_id=info.def_id),
          fields=tuple(field_ops),
        ),
        span=span,
      )
    )

  def _lower_struct_init(
    self, fb: _FunctionBuilder, expr: StructInitializerNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    sema_t = self._ctx.get_type(expr)
    if not isinstance(sema_t, SemaStructType):
      raise self._error(
        f"Expected struct type for initializer '{expr.struct_name}'", expr
      )
    info = self._lookup_struct_info(sema_t, expr)
    plan = self._ctx.get_struct_init_plan(expr)
    field_ops: dict[str, Operand] = {}

    if plan is not None and plan.resolved_field_names:
      # Evaluate explicitly supplied fields in exact source order first.
      for slot in plan.eval_order_slots:
        fname = plan.resolved_field_names[slot]
        fexpr = plan.resolved_field_exprs[slot]
        if fexpr is None:
          continue
        ftid = info.field_types[fname]
        field_ops[fname] = self._materialize_arg(fb, fexpr, ftid, span)

    # Populate omitted fields from their declared default expressions.
    ordered_ops: list[Operand] = []
    for fname in info.field_order:
      if fname in field_ops:
        ordered_ops.append(field_ops[fname])
        continue
      ftid = info.field_types[fname]
      default_expr = info.field_default_exprs[fname]
      if default_expr is None:
        if isinstance(self._interner.get(ftid), OptionalType):
          ordered_ops.append(ConstOperand(NoneConst(), ftid))
          continue
        raise self._error(
          f"Missing value and default for field '{fname}' on '{info.mir_name}'",
          expr,
        )
      with self._in_module(info.field_default_modules[fname]):
        op, actual_tid = self._lower_expr(fb, default_expr, expected_tid=ftid)
        op, _ = self._coerce_operand(fb, op, actual_tid, ftid, span)
      ordered_ops.append(op)

    if isinstance(self._interner.get(info.type_id), ProtoType):
      return self._lower_proto_alloc(fb, expr, info, tuple(ordered_ops), span)

    needs_drop = self._type_needs_drop(info.type_id)
    dest_loc = fb.alloc_local(
      info.type_id, mutable=True, needs_drop=needs_drop, span=span
    )
    if needs_drop:
      fb.start_temp_local(dest_loc)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=dest_loc),
        rvalue=AggregateRvalue(
          aggregate_kind=StructAggregate(def_id=info.def_id),
          fields=tuple(ordered_ops),
        ),
        span=span,
      )
    )
    dest_op: Operand = (
      MoveOperand(Lvalue(local=dest_loc))
      if needs_drop
      else CopyOperand(Lvalue(local=dest_loc))
    )
    return dest_op, info.type_id
