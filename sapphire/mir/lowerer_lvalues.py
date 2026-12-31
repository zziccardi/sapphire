"""Lvalue, borrow, explicit-copy, and member-access lowering for Sapphire MIR.

Extracted from `sapphire/mir/lowerer_calls.py` to keep call dispatch and
addressable lvalue/borrow lowering in separate, cohesive modules.
"""

from __future__ import annotations

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  CopyNode,
  IdentifierNode,
  IndexExprNode,
  MemberAccessNode,
)
from sapphire.semantics.symbol_table import ModuleType as SemaModuleType
from sapphire.semantics.types import EnumType as SemaEnumType
from sapphire.semantics.types import StructType as SemaStructType

from ._lowerer_host import _MirLowererHost
from .lowerer_state import (
  _FunctionBuilder,
)
from .schema import (
  ArrayType,
  AssignStmt,
  BorrowOperand,
  BorrowType,
  ConstOperand,
  CopyOperand,
  DerefProj,
  EnumType,
  EnumVariantConst,
  ExplicitCopyRvalue,
  FieldProj,
  FixedArrayType,
  Lvalue,
  MapType,
  MirSpan,
  MoveOperand,
  Operand,
  OptionalType,
  ProtoType,
  RefType,
  StructDef,
  StructType,
  TypeId,
  UseRvalue,
)


class _MirLvalueBorrowLoweringMixin(_MirLowererHost):
  """Lowers addressable lvalues, borrows, explicit copies, and member access."""

  def _resolve_ident_lvalue(
    self, fb: _FunctionBuilder, expr: IdentifierNode
  ) -> tuple[Lvalue, TypeId] | None:
    """Resolves a local variable, captured env field, or module global."""
    lid = fb.lookup_local(expr.name)
    if lid is not None:
      ltid = fb.locals[lid].type_id
      lt = self._interner.get(ltid)
      if isinstance(lt, BorrowType):
        # Auto-dereference `borrow` / `borrow var` params and local borrows so
        # downstream projections address the underlying pointee slot directly.
        return Lvalue(local=lid, projections=(DerefProj(),)), lt.inner
      return Lvalue(local=lid), ltid
    captured = fb.captured_env_fields.get(expr.name)
    if captured is not None:
      field_idx, field_tid, is_borrow = captured
      if is_borrow:
        field_t = self._interner.get(field_tid)
        assert isinstance(field_t, BorrowType)
        projs = (DerefProj(), FieldProj(index=field_idx), DerefProj())
        return Lvalue(local=1, projections=projs), field_t.inner
      projs_val = (DerefProj(), FieldProj(index=field_idx))
      return Lvalue(local=1, projections=projs_val), field_tid
    glob = self._global_by_key.get((self._current_module_key, expr.name))
    if glob is not None:
      return Lvalue(local=0, global_id=glob[0]), glob[1]
    return None

  def _try_resolve_lvalue(
    self, fb: _FunctionBuilder, expr: ASTNode
  ) -> tuple[Lvalue, TypeId] | None:
    """Resolves locals, globals, borrows, fixed indices, and struct fields."""
    if isinstance(expr, IdentifierNode):
      return self._resolve_ident_lvalue(fb, expr)

    if isinstance(expr, IndexExprNode):
      return self._try_resolve_const_index_lvalue(fb, expr)

    if isinstance(expr, MemberAccessNode) and not expr.is_optional:
      recv_t = self._ctx.get_type(expr.receiver)
      if isinstance(recv_t, SemaModuleType):
        mod_key = self._module_key_for_module_type(recv_t, expr.receiver)
        if mod_key is not None:
          glob = self._global_by_key.get((mod_key, expr.member))
          if glob is not None:
            return Lvalue(local=0, global_id=glob[0]), glob[1]
        return None
      base = self._try_resolve_lvalue(fb, expr.receiver)
      if base is None:
        return None
      base_lv, base_tid = self._unwrap_smart_ref_lvalue(*base)
      base_mir_t = self._interner.get(base_tid)
      if isinstance(base_mir_t, ProtoType):
        if expr.member == "__proto__":
          return None
        info = self._struct_by_def_id[base_mir_t.def_id]
        field_idx = info.field_index.get(expr.member)
        if field_idx is None:
          return None
        return self._emit_proto_field_ptr(
          fb, base_lv, info, field_idx, mutable=False, span=self._span(expr)
        )
      if not isinstance(base_mir_t, StructType):
        return None
      info = self._struct_by_def_id[base_mir_t.def_id]
      field_idx = info.field_index.get(expr.member)
      if field_idx is None:
        return None
      return (
        Lvalue(
          local=base_lv.local,
          projections=(*base_lv.projections, FieldProj(index=field_idx)),
          global_id=base_lv.global_id,
        ),
        info.field_types[expr.member],
      )
    return None

  def _try_resolve_mut_lvalue(
    self, fb: _FunctionBuilder, expr: ASTNode
  ) -> tuple[Lvalue, TypeId] | None:
    """Resolves a mutable lvalue, including dynamic `arr[i]` and `m[k]`."""
    if isinstance(expr, IndexExprNode):
      return self._resolve_index_mut_lvalue(fb, expr)
    if isinstance(expr, MemberAccessNode) and not expr.is_optional:
      recv_t = self._ctx.get_type(expr.receiver)
      if not isinstance(recv_t, SemaModuleType):
        base = self._try_resolve_mut_lvalue(fb, expr.receiver)
        if base is not None:
          base_lv, base_tid = self._unwrap_smart_ref_lvalue(*base)
          base_mir_t = self._interner.get(base_tid)
          if isinstance(base_mir_t, ProtoType):
            info = self._struct_by_def_id[base_mir_t.def_id]
            field_idx = info.field_index.get(expr.member)
            if field_idx is not None:
              return self._emit_proto_field_ptr(
                fb,
                base_lv,
                info,
                field_idx,
                mutable=True,
                span=self._span(expr),
              )
          if isinstance(base_mir_t, StructType):
            info = self._struct_by_def_id[base_mir_t.def_id]
            field_idx = info.field_index.get(expr.member)
            if field_idx is not None:
              return (
                Lvalue(
                  local=base_lv.local,
                  projections=(*base_lv.projections, FieldProj(field_idx)),
                  global_id=base_lv.global_id,
                ),
                info.field_types[expr.member],
              )
    return self._try_resolve_lvalue(fb, expr)

  def _borrow_expr(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    *,
    mutable: bool,
    span: MirSpan,
    expected_inner_tid: TypeId | None = None,
  ) -> Operand:
    """Borrows *expr* as `borrow T` or `borrow var T`, forwarding borrows."""
    if isinstance(expr, IdentifierNode):
      lid = fb.lookup_local(expr.name)
      if lid is not None:
        lt = self._interner.get(fb.locals[lid].type_id)
        if isinstance(lt, BorrowType) and (
          expected_inner_tid is None or lt.inner == expected_inner_tid
        ):
          if lt.mutable == mutable:
            return CopyOperand(Lvalue(local=lid))
          if lt.mutable and not mutable:
            return BorrowOperand(Lvalue(local=lid, projections=(DerefProj(),)))
    resolved = (
      self._try_resolve_mut_lvalue(fb, expr)
      if mutable
      else self._try_resolve_lvalue(fb, expr)
    )
    if resolved is not None:
      lv, actual_tid = resolved
      coerced = self._try_borrow_coerced_lvalue(
        fb, lv, actual_tid, expected_inner_tid, mutable=mutable, span=span
      )
      if coerced is not None:
        return coerced
    return self._borrow_rvalue(
      fb, expr, expected_inner_tid, mutable=mutable, span=span
    )

  def _type_already_deep_copied_by_retain(
    self, tid: TypeId, seen: set[TypeId] | None = None
  ) -> bool:
    """Returns True when `SpTypeDesc.retain_fn` already deep-copies *tid*.

    `Map.get` and `Array.{get,first,last}` copy elements via `copy_and_retain`,
    which invokes custom `__copy__()` hooks via `td_retain` but only shallow-
    retains dynamic `Array`/`Map` handles and `Ref<T>`. Eliding the outer
    `ExplicitCopyRvalue` when `retain_fn` already performs a complete deep copy
    prevents invoking custom `__copy__()` twice on Native LLVM.
    """
    mir_t = self._interner.get(tid)
    if isinstance(mir_t, (ArrayType, MapType, RefType)):
      return False
    if isinstance(mir_t, OptionalType):
      return self._type_already_deep_copied_by_retain(mir_t.inner, seen)
    if isinstance(mir_t, FixedArrayType):
      return self._type_already_deep_copied_by_retain(mir_t.elem, seen)
    if isinstance(mir_t, StructType):
      td = self._type_defs[mir_t.def_id]
      if isinstance(td.kind, StructDef):
        if td.kind.copy_hook is not None:
          return True
        visited = set() if seen is None else set(seen)
        if tid in visited:
          return True
        visited.add(tid)
        return all(
          self._type_already_deep_copied_by_retain(f.type_id, visited)
          for f in td.kind.fields
        )
    return True

  def _is_collection_get_already_copied(
    self, expr: ASTNode, tid: TypeId
  ) -> bool:
    """Returns True when a `.get`/`.first`/`.last` view is already copied."""
    if not (
      isinstance(expr, CallNode) and isinstance(expr.callee, MemberAccessNode)
    ):
      return False
    m_res = self._ctx.get_member(expr.callee)
    if m_res is None:
      return False
    is_get_view = (m_res.is_map_method and m_res.map_method == "get") or (
      m_res.is_array_method and m_res.array_method in ("get", "first", "last")
    )
    if not is_get_view:
      return False
    return self._type_already_deep_copied_by_retain(tid)

  def _lower_copy_expr(
    self, fb: _FunctionBuilder, expr: CopyNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    resolved = self._try_resolve_lvalue(fb, expr.expr)
    if resolved is not None:
      lv, tid = resolved
    else:
      op, tid = self._lower_expr(fb, expr.expr)
      if self._is_collection_get_already_copied(expr.expr, tid):
        return op, tid
      src_needs_drop = self._type_needs_drop(tid)
      src_loc = fb.alloc_local(
        tid, mutable=False, needs_drop=src_needs_drop, span=span
      )
      if src_needs_drop:
        fb.start_temp_local(src_loc)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=src_loc), rvalue=UseRvalue(op), span=span
        )
      )
      lv = Lvalue(local=src_loc)
    dest_needs_drop = self._type_needs_drop(tid)
    dest_loc = fb.alloc_local(
      tid, mutable=True, needs_drop=dest_needs_drop, span=span
    )
    if dest_needs_drop:
      fb.start_temp_local(dest_loc)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=dest_loc),
        rvalue=ExplicitCopyRvalue(lvalue=lv),
        span=span,
      )
    )
    out_op: Operand = (
      MoveOperand(Lvalue(local=dest_loc))
      if dest_needs_drop
      else CopyOperand(Lvalue(local=dest_loc))
    )
    return out_op, tid

  def _is_type_reference_expr(
    self, fb: _FunctionBuilder, expr: ASTNode
  ) -> bool:
    """Returns True when *expr* names a type/alias rather than a value."""
    if isinstance(expr, IdentifierNode):
      if fb.lookup_local(expr.name) is not None:
        return False
      if (self._current_module_key, expr.name) in self._global_by_key:
        return False
      if expr.name in fb.type_aliases:
        return True
      key = (self._current_module_key, expr.name)
      return (
        key in self._type_aliases
        or key in self._struct_by_key
        or key in self._enum_defs
        or isinstance(self._ctx.get_type(expr), (SemaStructType, SemaEnumType))
      )
    if isinstance(expr, MemberAccessNode):
      recv_t = self._ctx.get_type(expr.receiver)
      if isinstance(recv_t, SemaModuleType):
        mod_key = self._module_key_for_module_type(recv_t, expr.receiver)
        if mod_key is not None:
          key = (mod_key, expr.member)
          if key in self._global_by_key or key in self._func_by_key:
            return False
          return (
            key in self._struct_by_key
            or key in self._enum_defs
            or key in self._type_aliases
            or isinstance(
              self._ctx.get_type(expr), (SemaStructType, SemaEnumType)
            )
          )
    return False

  def _lower_member_access(
    self, fb: _FunctionBuilder, expr: MemberAccessNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    if expr.is_optional:
      return self._lower_optional_member_access(fb, expr, span)
    recv_t = self._ctx.get_type(expr.receiver)

    # Enum variant access (`Status.OK` or `types.Status.OK`).
    if isinstance(recv_t, SemaEnumType):
      entry = self._lookup_enum_entry(recv_t.name, recv_t.defining_module)
      if entry is not None and expr.member in entry[1]:
        enum_tid = self._interner.intern(EnumType(def_id=entry[0]))
        return (
          ConstOperand(
            EnumVariantConst(def_id=entry[0], variant=expr.member), enum_tid
          ),
          enum_tid,
        )

    # Static `let` struct constant (`CombatConstants.SPEED_THRESHOLD` or
    # `gen_lib.Cell.DEFAULT_SCALE`).
    if isinstance(recv_t, SemaStructType) and self._is_type_reference_expr(
      fb, expr.receiver
    ):
      sc = self._lookup_static_const(recv_t, expr.member, expr)
      if sc is not None:
        sc_expr, sc_tid, sc_mod = sc
        with self._in_module(sc_mod):
          op, actual_tid = self._lower_expr(fb, sc_expr, expected_tid=sc_tid)
          return self._coerce_operand(fb, op, actual_tid, sc_tid, span)

    # Prototype parent link (`p.__proto__`).
    if (
      isinstance(recv_t, SemaStructType)
      and recv_t.is_prototype
      and expr.member == "__proto__"
    ):
      return self._lower_proto_get_parent(fb, expr, span)

    # Addressable lvalue chain (struct/proto field or `mod.GLOBAL`).
    resolved = self._try_resolve_lvalue(fb, expr)
    if resolved is not None:
      lv, tid = resolved
      return CopyOperand(lv), tid

    # Rvalue struct field access (e.g. `make_point().x`).
    if isinstance(recv_t, SemaStructType):
      info = self._lookup_struct_info(recv_t, expr)
      field_idx = info.field_index.get(expr.member)
      if field_idx is not None:
        recv_op, recv_tid = self._lower_expr(fb, expr.receiver)
        recv_needs_drop = self._type_needs_drop(recv_tid)
        tmp = fb.alloc_local(
          recv_tid, mutable=False, needs_drop=recv_needs_drop, span=span
        )
        if recv_needs_drop:
          fb.start_temp_local(tmp)
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=tmp), rvalue=UseRvalue(recv_op), span=span
          )
        )
        if recv_t.is_prototype:
          flv, ftid = self._emit_proto_field_ptr(
            fb, Lvalue(local=tmp), info, field_idx, mutable=False, span=span
          )
          return CopyOperand(flv), ftid
        return (
          CopyOperand(Lvalue(local=tmp, projections=(FieldProj(field_idx),))),
          info.field_types[expr.member],
        )

    raise self._error(
      f"Member access '.{expr.member}' is not supported in MIR lowering", expr
    )
