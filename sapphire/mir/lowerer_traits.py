"""Trait registration, TraitUnion coercion, and trait-method lowering mixin.

Provides `_MirTraitsLoweringMixin` for Phase 6A closed-world trait lowering:

- Registers concrete (including monomorphized generic) `TraitDeclNode` /
  `TraitType` definitions into `MirTypeDef(kind=TraitDef(...))`
- Collects closed-world `implementors` across all loaded modules and binds each
  implementor's concrete method `FuncId` table (handling direct `impl`,
  inherited `impl`, and trait default methods) onto `StructDef.traits` /
  `ProtoDef.traits`
- Coerces concrete struct/proto operands to `TraitUnion` via
  `MakeTraitUnionRvalue`
- Specializes direct calls to functions with trait-typed parameters when given
  concrete struct/proto arguments (preserving zero-overhead dispatch and
  in-place `var` parameter mutation)
- Lowers polymorphic `TraitUnion` method calls into `TraitMethodCallee` for
  Rust's `trait_lowering` pass to lower into tag-switched jump tables
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  IdentifierNode,
  MemberAccessNode,
  ParameterNode,
  TraitDeclNode,
  TraitMemberNode,
)
from sapphire.semantics.types import ArrayType as SemaArrayType
from sapphire.semantics.types import EnumType as SemaEnumType
from sapphire.semantics.types import MapType as SemaMapType
from sapphire.semantics.types import OptionalType as SemaOptionalType
from sapphire.semantics.types import PrimitiveType as SemaPrimitiveType
from sapphire.semantics.types import RefType as SemaRefType
from sapphire.semantics.types import SharedRefType as SemaSharedRefType
from sapphire.semantics.types import StringType as SemaStringType
from sapphire.semantics.types import StructType as SemaStructType
from sapphire.semantics.types import TraitType as SemaTraitType
from sapphire.semantics.types import Type as SemaType
from sapphire.semantics.types import WeakRefType as SemaWeakRefType

from .lowerer_state import (
  MirLoweringError,
  _FuncEntry,
  _FunctionBuilder,
  _ModuleSession,
  _StructInfo,
  _TraitInfo,
  _TypeInterner,
)
from .lowerer_structs import _qualify
from .schema import (
  AssignStmt,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  CallTerm,
  CopyOperand,
  FuncId,
  Lvalue,
  MakeTraitUnionRvalue,
  MirSpan,
  MirTypeDef,
  MoveOperand,
  Operand,
  ProtoType,
  ReceiverKind,
  StructType,
  TraitDef,
  TraitImplEntry,
  TraitMethodCallee,
  TraitMethodSig,
  TraitUnionType,
  TypeDefId,
  TypeId,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


def _mangle_type_arg(sema_type: SemaType) -> str:
  """Produces a deterministic identifier fragment for a generic trait arg."""
  if isinstance(sema_type, SemaPrimitiveType):
    return sema_type.name
  if isinstance(sema_type, SemaStringType):
    return "String"
  if isinstance(sema_type, (SemaStructType, SemaEnumType)):
    return sema_type.name
  if isinstance(sema_type, SemaTraitType):
    if sema_type.type_args:
      args = "_".join(_mangle_type_arg(a) for a in sema_type.type_args)
      return f"{sema_type.name}__{args}"
    return sema_type.name
  if isinstance(sema_type, SemaOptionalType):
    return f"Opt_{_mangle_type_arg(sema_type.base_type)}"
  if isinstance(sema_type, SemaArrayType):
    return f"Arr_{_mangle_type_arg(sema_type.element_type)}"
  if isinstance(sema_type, SemaMapType):
    return (
      f"Map_{_mangle_type_arg(sema_type.key_type)}_"
      f"{_mangle_type_arg(sema_type.value_type)}"
    )
  if isinstance(sema_type, SemaRefType):
    return f"Ref_{_mangle_type_arg(sema_type.inner_type)}"
  if isinstance(sema_type, SemaSharedRefType):
    return f"Shared_{_mangle_type_arg(sema_type.inner_type)}"
  if isinstance(sema_type, SemaWeakRefType):
    return f"Weak_{_mangle_type_arg(sema_type.inner_type)}"
  return str(sema_type).replace(" ", "_").replace("<", "_").replace(">", "")


class _MirTraitsLoweringMixin:
  """Lowers Sapphire traits, `TraitUnion` coercions, and trait dispatch."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _current_module_key: str
    _sessions: dict[str, _ModuleSession]
    _interner: _TypeInterner
    _type_defs: list[MirTypeDef]
    _struct_by_def_id: dict[TypeDefId, _StructInfo]
    _trait_by_key: dict[tuple[str, str], _TraitInfo]
    _trait_by_def_id: dict[TypeDefId, _TraitInfo]
    _trait_param_specs: dict[
      tuple[FuncId, tuple[tuple[str, TypeDefId], ...]], _FuncEntry
    ]
    _func_entries: list[_FuncEntry]

    def _in_module(self, module_key: str) -> AbstractContextManager[None]: ...
    def _module_key_for_defining_module(
      self, defining_module: str | None
    ) -> str | None: ...
    def _span(self, node: ASTNode | None) -> MirSpan: ...
    def _error(
      self, message: str, node: ASTNode | None = None
    ) -> MirLoweringError: ...
    def _intern_sema_type(
      self, sema_type: SemaType | None, node: ASTNode | None = None
    ) -> TypeId: ...
    def _type_needs_drop(self, tid: TypeId) -> bool: ...
    def _param_passed_by_borrow(self, tid: TypeId) -> bool: ...
    def _lookup_struct_info(
      self, sema_struct: SemaStructType, node: ASTNode | None = None
    ) -> _StructInfo: ...
    def _resolve_instance_method(
      self, info: _StructInfo, method_name: str, node: ASTNode
    ) -> _FuncEntry: ...
    def _update_struct_def(
      self,
      def_id: TypeDefId,
      *,
      destructor: FuncId | None = None,
      copy_hook: FuncId | None = None,
      parent_destructors: tuple[FuncId, ...] | None = None,
      has_diamond_destructor: bool | None = None,
      traits: tuple[TraitImplEntry, ...] | None = None,
    ) -> None: ...
    def _try_resolve_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _try_resolve_mut_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _lower_expr(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      *,
      expected_tid: TypeId | None = None,
    ) -> tuple[Operand, TypeId]: ...
    def _materialize_temp_local(
      self,
      fb: _FunctionBuilder,
      op: Operand,
      tid: TypeId,
      span: MirSpan,
      *,
      scope_owned: bool = False,
    ) -> Lvalue: ...
    def _lower_args_for_signature(
      self,
      fb: _FunctionBuilder,
      call: CallNode,
      params: list[ParameterNode],
      sema_param_types: list[SemaType],
      def_module_key: str,
      span: MirSpan,
      *,
      arg_slot_offset: int = 0,
      callee_label: str = "<trait method>",
    ) -> list[Operand]: ...

  def _trait_canonical_key(self, sema_trait: SemaTraitType) -> tuple[str, str]:
    """Returns `(module_key, canonical_name)` uniquely identifying a trait."""
    mod_key = (
      self._module_key_for_defining_module(sema_trait.defining_module) or ""
    )
    if sema_trait.type_args:
      suffix = "_".join(_mangle_type_arg(a) for a in sema_trait.type_args)
      return mod_key, f"{sema_trait.name}__{suffix}"
    return mod_key, sema_trait.name

  def _find_trait_decl(
    self, sema_trait: SemaTraitType, mod_key: str
  ) -> TraitDeclNode | None:
    if isinstance(sema_trait.ast_decl, TraitDeclNode):
      return sema_trait.ast_decl
    if sema_trait.generic_base is not None and isinstance(
      sema_trait.generic_base.ast_decl, TraitDeclNode
    ):
      return sema_trait.generic_base.ast_decl
    sess = self._sessions.get(mod_key)
    if sess is not None:
      for decl in sess.program.declarations:
        if isinstance(decl, TraitDeclNode) and decl.name == sema_trait.name:
          return decl
    return None

  def _ensure_trait_info(
    self, sema_trait: SemaTraitType, node: ASTNode | None = None
  ) -> _TraitInfo:
    """Lazily registers a concrete `TraitType` shell and populates its sigs."""
    if sema_trait.type_params and not sema_trait.type_args:
      raise self._error(
        f"Uninstantiated generic trait '{sema_trait.name}' cannot be lowered",
        node,
      )
    key = self._trait_canonical_key(sema_trait)
    existing = self._trait_by_key.get(key)
    if existing is not None:
      return existing

    mod_key, canonical_name = key
    def_id = len(self._type_defs)
    mir_name = _qualify(mod_key, canonical_name)
    self._type_defs.append(
      MirTypeDef(
        id=def_id,
        name=mir_name,
        kind=TraitDef(
          is_arena_safe=sema_trait.is_arena_safe,
          methods=(),
          implementors=(),
        ),
      )
    )
    tid = self._interner.intern(TraitUnionType(def_id=def_id))
    info = _TraitInfo(
      def_id=def_id,
      type_id=tid,
      mir_name=mir_name,
      module_key=mod_key,
      sema_trait=sema_trait,
      is_arena_safe=sema_trait.is_arena_safe,
    )
    self._trait_by_key[key] = info
    self._trait_by_def_id[def_id] = info
    return info

  def _populate_trait_methods(self, info: _TraitInfo) -> None:
    """Populates `TraitMethodSig` entries on *info* once types are ready."""
    if info.populated:
      return
    info.populated = True
    trait_decl = self._find_trait_decl(info.sema_trait, info.module_key)
    decl_by_name: dict[str, TraitMemberNode] = {}
    ordered_names: list[str] = []
    if trait_decl is not None:
      for member in trait_decl.members:
        if member.name in info.sema_trait.methods:
          decl_by_name[member.name] = member
          ordered_names.append(member.name)
    ordered_names.extend(
      m_name for m_name in info.sema_trait.methods if m_name not in decl_by_name
    )

    with self._in_module(info.module_key):
      for m_name in ordered_names:
        fn_type = info.sema_trait.methods[m_name]
        member_node = decl_by_name.get(m_name)
        mod_str = member_node.modifier if member_node is not None else None
        if mod_str == "var":
          recv_kind = ReceiverKind.MUTABLE
        elif mod_str == "static":
          recv_kind = ReceiverKind.STATIC
        else:
          recv_kind = ReceiverKind.IMMUTABLE

        # Match concrete struct method calling conventions: `var` params pass
        # as `borrow var`, and composite/RC params pass as `borrow`.
        param_tids: list[TypeId] = []
        ast_params = member_node.parameters if member_node is not None else []
        for idx, p_sema_t in enumerate(fn_type.param_types):
          p_tid = self._intern_sema_type(p_sema_t, member_node)
          is_mut_param = (
            idx < len(ast_params) and ast_params[idx].is_mutable
          ) or (
            idx < len(fn_type.param_mutabilities)
            and fn_type.param_mutabilities[idx]
          )
          if is_mut_param:
            p_tid = self._interner.intern(BorrowType(inner=p_tid, mutable=True))
          elif self._param_passed_by_borrow(p_tid):
            p_tid = self._interner.intern(
              BorrowType(inner=p_tid, mutable=False)
            )
          param_tids.append(p_tid)
        ret_tid = self._intern_sema_type(fn_type.return_type, member_node)
        sig = TraitMethodSig(
          name=m_name,
          receiver_kind=recv_kind,
          params=tuple(param_tids),
          return_type=ret_tid,
        )
        info.method_index[m_name] = len(info.method_order)
        info.method_order.append(m_name)
        info.method_sigs.append(sig)
        info.method_decls[m_name] = member_node
        info.method_sema_fns[m_name] = fn_type

    self._sync_trait_typedef(info)

  def _sync_trait_typedef(self, info: _TraitInfo) -> None:
    self._type_defs[info.def_id] = MirTypeDef(
      id=info.def_id,
      name=info.mir_name,
      kind=TraitDef(
        is_arena_safe=info.is_arena_safe,
        methods=tuple(info.method_sigs),
        implementors=tuple(info.implementors),
      ),
    )

  def _register_trait_shell(
    self,
    decl: TraitDeclNode,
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
    sema_trait = sym.symbol_type if sym is not None else None
    if isinstance(sema_trait, SemaTraitType):
      self._ensure_trait_info(sema_trait, decl)

  def _collect_struct_implemented_traits(
    self, sinfo: _StructInfo
  ) -> list[SemaTraitType]:
    """Returns concrete `TraitType`s implemented by *sinfo* (incl. parents)."""
    raw: list[SemaTraitType] = []
    if sinfo.sema_struct.implemented_trait_instances:
      raw.extend(sinfo.sema_struct.implemented_trait_instances)
    else:
      raw.extend(sinfo.sema_struct.implemented_trait_types.values())
    seen: set[tuple[str, str]] = set()
    result: list[SemaTraitType] = []
    for t_obj in raw:
      if t_obj.type_params and not t_obj.type_args:
        continue
      key = self._trait_canonical_key(t_obj)
      if key in seen:
        continue
      seen.add(key)
      result.append(t_obj)
    return result

  def _finalize_traits(self) -> None:
    """Populates trait method signatures and closed-world implementor tables."""
    # First discover any traits implemented by registered structs/protos
    # (including monomorphized generic traits like `Container<int>`).
    struct_traits_map: dict[TypeDefId, list[_TraitInfo]] = {}
    for sinfo in list(self._struct_by_def_id.values()):
      t_infos = [
        self._ensure_trait_info(sema_trait, sinfo.decl)
        for sema_trait in self._collect_struct_implemented_traits(sinfo)
      ]
      if t_infos:
        struct_traits_map[sinfo.def_id] = t_infos

    # Populate method signatures for every known trait (loop in case a trait
    # method references another generic trait instantiation).
    idx = 0
    while idx < len(self._trait_by_def_id):
      t_info = list(self._trait_by_def_id.values())[idx]
      self._populate_trait_methods(t_info)
      idx += 1

    # Bind each concrete struct/proto's trait method FuncIds and record it in
    # the trait's closed-world `implementors` list.
    for sinfo_def_id, t_infos in struct_traits_map.items():
      sinfo = self._struct_by_def_id[sinfo_def_id]
      impl_entries: list[TraitImplEntry] = []
      for t_info in t_infos:
        self._populate_trait_methods(t_info)
        method_fids: list[FuncId] = []
        for m_name in t_info.method_order:
          entry = self._resolve_instance_method(sinfo, m_name, sinfo.decl)
          method_fids.append(entry.func_id)
        impl_entries.append(
          TraitImplEntry(
            trait_def=t_info.def_id, methods=tuple(method_fids)
          )
        )
        if sinfo.def_id not in t_info.implementors:
          t_info.implementors.append(sinfo.def_id)
      self._update_struct_def(sinfo.def_id, traits=tuple(impl_entries))

    for t_info in self._trait_by_def_id.values():
      self._sync_trait_typedef(t_info)

  def _coerce_to_trait_union(
    self,
    fb: _FunctionBuilder,
    op: Operand,
    actual_t: StructType | ProtoType,
    expected_tid: TypeId,
    expected_t: TraitUnionType,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Wraps a concrete struct/proto operand into a closed-world TraitUnion."""
    needs_drop = self._type_needs_drop(expected_tid)
    tmp = fb.alloc_local(
      expected_tid, mutable=False, needs_drop=needs_drop, span=span
    )
    if needs_drop:
      fb.start_temp_local(tmp)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=tmp),
        rvalue=MakeTraitUnionRvalue(
          value=op,
          trait_def=expected_t.def_id,
          concrete_def=actual_t.def_id,
        ),
        span=span,
      )
    )
    out_op: Operand = (
      MoveOperand(Lvalue(local=tmp))
      if needs_drop
      else CopyOperand(Lvalue(local=tmp))
    )
    return out_op, expected_tid

  def _resolve_expr_sema_type(
    self, fb: _FunctionBuilder, expr: ASTNode
  ) -> SemaType | None:
    """Returns *expr*'s semantic type, honoring trait-param specializations."""
    if isinstance(expr, IdentifierNode):
      if expr.name == "self" and fb.self_struct is not None:
        return fb.self_struct.sema_struct
      override_t = fb.param_sema_overrides.get(expr.name)
      if override_t is not None:
        return override_t
    return self._ctx.get_type(expr)

  def _map_call_args_by_slot(
    self,
    call: CallNode,
    params: list[ParameterNode],
    arg_slot_offset: int,
  ) -> dict[int, ASTNode]:
    """Maps parameter indices to caller argument AST nodes."""
    call_res = self._ctx.get_call(call)
    if call_res is not None and call_res.resolved_arguments is not None:
      return {
        idx: arg_expr
        for idx, arg_expr in enumerate(
          call_res.resolved_arguments[arg_slot_offset:]
        )
        if arg_expr is not None and idx < len(params)
      }
    param_index = {p.name: idx for idx, p in enumerate(params)}
    expr_by_slot: dict[int, ASTNode] = {}
    next_pos = 0
    for arg in call.arguments[arg_slot_offset:]:
      if arg.name is not None:
        slot = param_index.get(arg.name)
        if slot is not None:
          expr_by_slot[slot] = arg.expr
      else:
        while next_pos in expr_by_slot:
          next_pos += 1
        if next_pos < len(params):
          expr_by_slot[next_pos] = arg.expr
          next_pos += 1
    return expr_by_slot

  def _maybe_specialize_trait_param_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    entry: _FuncEntry,
    *,
    arg_slot_offset: int = 0,
  ) -> _FuncEntry:
    """Monomorphizes direct calls passing concrete types to trait params.

    When a function declares `p: Trait` or `var p: Trait` and a call site
    passes a concrete struct/proto value (rather than a `TraitUnion`), we
    specialize the callee for those concrete types. This achieves zero-cost
    static dispatch and allows `var` trait parameters to mutate the caller's
    concrete struct or proto lvalue in place without union boxing.
    """
    if not any(isinstance(t, SemaTraitType) for t in entry.sema_fn.param_types):
      return entry
    params = entry.decl.parameters
    expr_by_slot = self._map_call_args_by_slot(call, params, arg_slot_offset)

    # Collect concrete struct/proto overrides at trait-typed parameter slots.
    overrides: dict[str, SemaType] = {}
    key_parts: list[tuple[str, TypeDefId]] = []
    suffix_parts: list[str] = []
    for idx, (param, p_sema_t) in enumerate(
      zip(params, entry.sema_fn.param_types, strict=True)
    ):
      if not isinstance(p_sema_t, SemaTraitType):
        continue
      arg_expr = expr_by_slot.get(idx)
      if arg_expr is None:
        continue
      arg_sema = self._resolve_expr_sema_type(fb, arg_expr)
      if isinstance(arg_sema, SemaStructType):
        sinfo = self._lookup_struct_info(arg_sema, arg_expr)
        overrides[param.name] = arg_sema
        key_parts.append((param.name, sinfo.def_id))
        suffix_parts.append(sinfo.sema_struct.name)

    if not overrides:
      return entry

    cache_key = (entry.func_id, tuple(key_parts))
    cached = self._trait_param_specs.get(cache_key)
    if cached is not None:
      return cached

    fid = len(self._func_entries)
    spec_name = f"{entry.mir_name}__spec_{'_'.join(suffix_parts)}"
    spec_entry = _FuncEntry(
      func_id=fid,
      mir_name=spec_name,
      decl=entry.decl,
      sema_fn=entry.sema_fn,
      module_key=entry.module_key,
      self_struct=entry.self_struct,
      self_mutable=entry.self_mutable,
      is_test=False,
      param_type_overrides=overrides,
    )
    self._func_entries.append(spec_entry)
    self._trait_param_specs[cache_key] = spec_entry
    return spec_entry

  def _lower_trait_method_on_lvalue(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method_name: str,
    recv_lv: Lvalue,
    trait_def_id: TypeDefId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Emits a `TraitMethodCallee` call against an addressable TraitUnion."""
    t_info = self._trait_by_def_id[trait_def_id]
    self._populate_trait_methods(t_info)
    method_idx = t_info.method_index.get(method_name)
    if method_idx is None:
      raise self._error(
        f"Method '{method_name}' not found on trait '{t_info.mir_name}'", call
      )
    sig = t_info.method_sigs[method_idx]
    self_op: Operand = (
      BorrowVarOperand(recv_lv)
      if sig.receiver_kind == ReceiverKind.MUTABLE
      else BorrowOperand(recv_lv)
    )
    member_node = t_info.method_decls.get(method_name)
    fn_type = t_info.method_sema_fns[method_name]
    ast_params = member_node.parameters if member_node is not None else []
    arg_ops = self._lower_args_for_signature(
      fb, call, ast_params, fn_type.param_types, t_info.module_key, span
    )

    ret_tid = sig.return_type
    dest = dest_lvalue
    needs_drop = self._type_needs_drop(ret_tid)
    if dest is None:
      dest_loc = fb.alloc_local(
        ret_tid, mutable=True, needs_drop=needs_drop, span=span
      )
      if needs_drop:
        fb.start_temp_local(dest_loc)
      dest = Lvalue(local=dest_loc)

    next_bb = fb.new_block()
    fb.terminate(
      CallTerm(
        callee=TraitMethodCallee(
          trait_def=trait_def_id, method_index=method_idx
        ),
        args=(self_op, *arg_ops),
        dest=dest,
        next_block=next_bb,
        span=span,
      )
    )
    fb.switch_to(next_bb)
    out_op: Operand = (
      MoveOperand(dest)
      if dest_lvalue is None and needs_drop
      else CopyOperand(dest)
    )
    return out_op, ret_tid

  def _lower_trait_member_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    sema_trait: SemaTraitType,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `trait_val.method(...)` on a `TraitUnion` receiver."""
    t_info = self._ensure_trait_info(sema_trait, call)
    self._populate_trait_methods(t_info)
    method_idx = t_info.method_index.get(callee.member)
    if method_idx is None:
      raise self._error(
        f"Method '{callee.member}' not found on trait '{t_info.mir_name}'", call
      )
    is_mut = (
      t_info.method_sigs[method_idx].receiver_kind == ReceiverKind.MUTABLE
    )
    resolved = (
      self._try_resolve_mut_lvalue(fb, callee.receiver)
      if is_mut
      else self._try_resolve_lvalue(fb, callee.receiver)
    )
    if resolved is not None:
      recv_lv, _recv_tid = resolved
    else:
      recv_op, recv_tid = self._lower_expr(fb, callee.receiver)
      recv_lv = self._materialize_temp_local(fb, recv_op, recv_tid, span)
    return self._lower_trait_method_on_lvalue(
      fb, call, callee.member, recv_lv, t_info.def_id, dest_lvalue, span
    )
