"""Heap smart-reference MIR lowering (`Ref<T>`, `SharedRef<T>`, `WeakRef<T>`).

Provides `_MirRefsLoweringMixin` for Phase 5B:

- `Ref(val)` (`@intrinsic(RefInit)`), `SharedRef(val)` / `SharedRef(move r)`
  (`@intrinsic(SharedRefInit)`).
- `SharedRef.share()` (`@intrinsic(SharedRefShare)`), `SharedRef.downgrade()`
  (`@intrinsic(SharedRefDowngrade)`), and `WeakRef.upgrade()`
  (`@intrinsic(WeakRefUpgrade)`).
- Transparent auto-deref (`DerefProj`) for field access, indexing, and method
  dispatch on `Ref<T>` and `SharedRef<T>`.
"""

from __future__ import annotations

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  MemberAccessNode,
  VarDeclNode,
)
from sapphire.semantics.types import RefType as SemaRefType
from sapphire.semantics.types import SharedRefType as SemaSharedRefType
from sapphire.semantics.types import WeakRefType as SemaWeakRefType

from ._lowerer_host import _MirLowererHost
from .lowerer_state import (
  _FunctionBuilder,
)
from .schema import (
  AggregateRvalue,
  AssignStmt,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  CopyOperand,
  DerefProj,
  ExplicitCopyRvalue,
  Lvalue,
  MirSpan,
  MoveOperand,
  Operand,
  OptionalAggregate,
  OptionalType,
  RefType,
  SharedRefType,
  TypeId,
  UseRvalue,
  WeakRefType,
)


class _MirRefsLoweringMixin(_MirLowererHost):
  """Lowers `Ref<T>`, `SharedRef<T>`, and `WeakRef<T>` operations into MIR."""

  def _unwrap_smart_ref_lvalue(
    self, lv: Lvalue, tid: TypeId
  ) -> tuple[Lvalue, TypeId]:
    """Appends `DerefProj()` while *tid* is `RefType` or `SharedRefType`."""
    cur_lv = lv
    cur_tid = tid
    while True:
      cur_t = self._interner.get(cur_tid)
      if not isinstance(cur_t, (RefType, SharedRefType)):
        return cur_lv, cur_tid
      cur_lv = Lvalue(
        local=cur_lv.local,
        projections=(*cur_lv.projections, DerefProj()),
        global_id=cur_lv.global_id,
      )
      cur_tid = cur_t.inner

  def _coerce_smart_ref_operand(
    self,
    fb: _FunctionBuilder,
    op: Operand,
    actual_tid: TypeId,
    expected_tid: TypeId,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Auto-derefs a smart ref operand before coercing to *expected_tid*."""
    lv = self._materialize_temp_local(fb, op, actual_tid, span)
    cur_lv, cur_tid = self._unwrap_smart_ref_lvalue(lv, actual_tid)
    if self._type_needs_drop(cur_tid):
      dest_loc = fb.alloc_local(
        cur_tid, mutable=False, needs_drop=True, span=span
      )
      fb.start_temp_local(dest_loc)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=dest_loc),
          rvalue=ExplicitCopyRvalue(lvalue=cur_lv),
          span=span,
        )
      )
      return self._coerce_operand(
        fb, MoveOperand(Lvalue(local=dest_loc)), cur_tid, expected_tid, span
      )
    return self._coerce_operand(
      fb, CopyOperand(cur_lv), cur_tid, expected_tid, span
    )

  def _borrow_rvalue(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    expected_inner_tid: TypeId | None,
    *,
    mutable: bool,
    span: MirSpan,
  ) -> Operand:
    """Materializes an rvalue into a temp and borrows it, auto-derefing refs."""
    op, tid = self._lower_expr(fb, expr, expected_tid=expected_inner_tid)
    actual_t = self._interner.get(tid)
    if expected_inner_tid is not None and not isinstance(
      actual_t, (RefType, SharedRefType)
    ):
      op, tid = self._coerce_operand(fb, op, tid, expected_inner_tid, span)
    needs_drop = self._type_needs_drop(tid)
    tmp = fb.alloc_local(tid, mutable=mutable, needs_drop=needs_drop, span=span)
    if needs_drop:
      fb.start_temp_local(tmp)
    fb.emit(
      AssignStmt(lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span)
    )
    coerced = self._try_borrow_coerced_lvalue(
      fb, Lvalue(local=tmp), tid, expected_inner_tid, mutable=mutable, span=span
    )
    if coerced is not None:
      return coerced
    if expected_inner_tid is not None and tid != expected_inner_tid:
      tmp_op: Operand = (
        MoveOperand(Lvalue(local=tmp))
        if needs_drop
        else CopyOperand(Lvalue(local=tmp))
      )
      c_op, c_tid = self._coerce_operand(
        fb, tmp_op, tid, expected_inner_tid, span
      )
      c_drop = self._type_needs_drop(c_tid)
      c_tmp = fb.alloc_local(
        c_tid, mutable=mutable, needs_drop=c_drop, span=span
      )
      if c_drop:
        fb.start_temp_local(c_tmp)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=c_tmp), rvalue=UseRvalue(c_op), span=span
        )
      )
      lv = Lvalue(local=c_tmp)
      return BorrowVarOperand(lv) if mutable else BorrowOperand(lv)
    lv = Lvalue(local=tmp)
    return BorrowVarOperand(lv) if mutable else BorrowOperand(lv)

  def _try_borrow_coerced_lvalue(
    self,
    fb: _FunctionBuilder,
    lv: Lvalue,
    actual_tid: TypeId,
    expected_inner_tid: TypeId | None,
    *,
    mutable: bool,
    span: MirSpan,
  ) -> Operand | None:
    """Borrows *lv*, auto-dereferencing smart refs or viewing `T` as `T?`."""
    if expected_inner_tid is None or actual_tid == expected_inner_tid:
      return BorrowVarOperand(lv) if mutable else BorrowOperand(lv)
    # Auto-deref `Ref<T>` / `SharedRef<T>` lvalues passed where `T` or `T?` is
    # expected without copying or taking ownership of the smart-ref handle.
    cur_lv, cur_tid = self._unwrap_smart_ref_lvalue(lv, actual_tid)
    if cur_tid == expected_inner_tid:
      return BorrowVarOperand(cur_lv) if mutable else BorrowOperand(cur_lv)
    expected_t = self._interner.get(expected_inner_tid)
    if not mutable and isinstance(expected_t, OptionalType):
      view_lv: Lvalue | None = None
      if actual_tid == expected_t.inner:
        # Take a non-owning `borrow T` first and deref it so `MoveOperand`
        # copies payload bits without retaining RC fields (which this
        # `needs_drop=False` view never releases) and without marking `lv`
        # (including bare locals, `__init__` fields, or unwrapped optionals)
        # moved in `drop_elaboration`.
        ptr_tid = self._interner.intern(
          BorrowType(inner=actual_tid, mutable=False)
        )
        ptr_loc = fb.alloc_local(
          ptr_tid,
          mutable=False,
          needs_drop=False,
          is_borrowed_local=True,
          span=span,
        )
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=ptr_loc),
            rvalue=UseRvalue(BorrowOperand(lv)),
            span=span,
          )
        )
        view_lv = Lvalue(local=ptr_loc, projections=(DerefProj(),))
      elif cur_tid == expected_t.inner and cur_lv.projections:
        view_lv = cur_lv
      if view_lv is not None:
        tmp = fb.alloc_local(
          expected_inner_tid,
          mutable=False,
          needs_drop=False,
          is_borrowed_local=True,
          span=span,
        )
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=tmp),
            rvalue=AggregateRvalue(
              aggregate_kind=OptionalAggregate(inner_type=expected_t.inner),
              fields=(MoveOperand(view_lv),),
            ),
            span=span,
          )
        )
        return BorrowOperand(Lvalue(local=tmp))
    return None

  def _lower_ref_constructor_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee_name: str,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `Ref(val)` and `SharedRef(val | move ref)` constructors."""
    if not call.arguments:
      raise self._error(f"{callee_name}() expects 1 argument", call)
    res_tid = self._intern_sema_type(self._ctx.get_type(call), call)
    res_t = self._interner.get(res_tid)
    arg_expr = call.arguments[0].expr

    if callee_name == "Ref":
      assert isinstance(res_t, RefType)
      val_op, val_tid = self._lower_expr(
        fb, arg_expr, expected_tid=res_t.inner
      )
      val_op, _ = self._coerce_operand(fb, val_op, val_tid, res_t.inner, span)
      return self._emit_intrinsic_call(
        fb, "RefInit", (val_op,), res_tid, dest_lvalue, span
      )

    assert isinstance(res_t, SharedRefType)
    arg_sema = self._ctx.get_type(arg_expr)
    expected_arg_tid = (
      self._interner.intern(RefType(inner=res_t.inner))
      if isinstance(arg_sema, SemaRefType)
      else res_t.inner
    )
    val_op, val_tid = self._lower_expr(
      fb, arg_expr, expected_tid=expected_arg_tid
    )
    val_op, _ = self._coerce_operand(
      fb, val_op, val_tid, expected_arg_tid, span
    )
    return self._emit_intrinsic_call(
      fb, "SharedRefInit", (val_op,), res_tid, dest_lvalue, span
    )

  def _lower_smart_ref_member_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    recv_t: SemaRefType | SemaSharedRefType | SemaWeakRefType,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `.share()`, `.downgrade()`, `.upgrade()`, and auto-deref calls."""
    method = callee.member
    if isinstance(recv_t, SemaWeakRefType):
      if method != "upgrade":
        raise self._error(f"WeakRef.{method}() is not supported", call)
      recv_b = self._borrow_expr(fb, callee.receiver, mutable=False, span=span)
      inner_tid = self._intern_sema_type(recv_t.inner_type, call)
      opt_shared = self._interner.intern(
        OptionalType(inner=self._interner.intern(SharedRefType(inner=inner_tid)))
      )
      return self._emit_intrinsic_call(
        fb, "WeakRefUpgrade", (recv_b,), opt_shared, dest_lvalue, span
      )

    if isinstance(recv_t, SemaSharedRefType):
      inner_tid = self._intern_sema_type(recv_t.inner_type, call)
      if method == "share":
        recv_b = self._borrow_expr(
          fb, callee.receiver, mutable=False, span=span
        )
        shared_tid = self._interner.intern(SharedRefType(inner=inner_tid))
        return self._emit_intrinsic_call(
          fb, "SharedRefShare", (recv_b,), shared_tid, dest_lvalue, span
        )
      if method == "downgrade":
        recv_b = self._borrow_expr(
          fb, callee.receiver, mutable=False, span=span
        )
        weak_tid = self._interner.intern(WeakRefType(inner=inner_tid))
        return self._emit_intrinsic_call(
          fb, "SharedRefDowngrade", (recv_b,), weak_tid, dest_lvalue, span
        )

    # Auto-deref method call on `Ref<T>` or `SharedRef<T>` pointee (including
    # nested `Ref<Ref<T>>`, `String`, `Trait`, `Coroutine`, `Proto`, etc.).
    resolved = self._try_resolve_lvalue(fb, callee.receiver)
    if resolved is not None:
      base_lv, base_tid = resolved
    else:
      recv_op, base_tid = self._lower_expr(fb, callee.receiver)
      base_lv = self._materialize_temp_local(fb, recv_op, base_tid, span)
    deref_lv, inner_tid = self._unwrap_smart_ref_lvalue(base_lv, base_tid)
    return self._dispatch_smart_ref_auto_deref(
      fb, call, method, deref_lv, inner_tid, recv_t, dest_lvalue, span
    )

  def _dispatch_smart_ref_auto_deref(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    deref_lv: Lvalue,
    inner_tid: TypeId,
    recv_t: SemaRefType | SemaSharedRefType | SemaWeakRefType,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Dispatches an auto-dereferenced method call against *deref_lv*."""
    from .schema import (
      ArrayType,
      CoroutineType,
      FixedArrayType,
      MapType,
      ProtoType,
      StringType,
      StructType,
      TraitUnionType,
    )

    inner_mir_t = self._interner.get(inner_tid)
    if isinstance(inner_mir_t, (StructType, ProtoType)):
      info = self._struct_by_def_id[inner_mir_t.def_id]
      entry = self._resolve_instance_method(info, method, call)
      self_op: Operand = (
        BorrowVarOperand(deref_lv)
        if entry.self_mutable
        else BorrowOperand(deref_lv)
      )
      args = self._lower_ordered_call_args(fb, call, entry, span)
      return self._emit_direct_call(
        fb, entry, (self_op, *args), dest_lvalue, span
      )
    if isinstance(inner_mir_t, TraitUnionType):
      return self._lower_trait_method_on_lvalue(
        fb, call, method, deref_lv, inner_mir_t.def_id, dest_lvalue, span
      )
    if isinstance(inner_mir_t, CoroutineType):
      return self._lower_coroutine_method_on_lvalue(
        fb, call, method, deref_lv, inner_tid, dest_lvalue, span
      )
    if isinstance(inner_mir_t, (ArrayType, FixedArrayType)):
      return self._lower_array_method_on_lvalue(
        fb, call, method, deref_lv, inner_tid, dest_lvalue, span
      )
    if isinstance(inner_mir_t, MapType):
      return self._lower_map_method_on_lvalue(
        fb, call, method, deref_lv, inner_tid, dest_lvalue, span
      )
    if isinstance(inner_mir_t, StringType):
      return self._lower_string_method_on_borrow(
        fb, call, method, BorrowOperand(deref_lv), dest_lvalue, span
      )
    raise self._error(
      f"Auto-deref method '.{method}()' on '{recv_t}' is not supported", call
    )

  def _lower_optional_extract(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `opt.extract()` to `@intrinsic(Optional.extract)`."""
    resolved = self._try_resolve_mut_lvalue(fb, callee.receiver)
    if resolved is None:
      raise self._error(
        "'.extract()' requires a mutable optional lvalue receiver", call
      )
    recv_lv, opt_tid = resolved
    return self._emit_intrinsic_call(
      fb,
      "Optional.extract",
      (BorrowVarOperand(recv_lv),),
      opt_tid,
      dest_lvalue,
      span,
    )

  def _try_lower_mut_borrowed_var_decl(
    self, fb: _FunctionBuilder, decl: VarDeclNode, span: MirSpan
  ) -> bool:
    """Lowers `let`/`var` declarations marked as scoped local borrows in-place.
    """
    if not (
      decl in self._ctx.borrowed_decls
      and len(decl.names) == 1
      and len(decl.exprs) == 1
      and decl.names[0] != "_"
    ):
      return False
    name = decl.names[0]
    expr = decl.exprs[0]
    if self._try_lower_borrowed_map_get_or_insert(
      fb, expr, decl.is_mutable, name, span
    ):
      return True
    if not decl.is_mutable:
      return False
    with fb.temp_scope():
      # `var opt = container.get(k)` yields `Optional<borrow var V>` directly.
      coll_mut = self._try_lower_collection_get_mut_unwrap(fb, expr, span)
      if coll_mut is not None:
        opt_borrow_lv, opt_borrow_tid, _ = coll_mut
        lid = fb.alloc_local(
          opt_borrow_tid,
          name=name,
          mutable=False,
          is_borrowed_local=True,
          span=span,
        )
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=lid),
            rvalue=UseRvalue(CopyOperand(opt_borrow_lv)),
            span=span,
          )
        )
        fb.bind_local(name, lid)
        return True
      mut_lv = self._try_resolve_mut_lvalue(fb, expr)
      if mut_lv is not None:
        target_lv, inner_tid = mut_lv
        borrow_tid = self._interner.intern(
          BorrowType(inner=inner_tid, mutable=True)
        )
        lid = fb.alloc_local(
          borrow_tid,
          name=name,
          mutable=False,
          is_borrowed_local=True,
          span=span,
        )
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=lid),
            rvalue=UseRvalue(BorrowVarOperand(target_lv)),
            span=span,
          )
        )
        fb.bind_local(name, lid)
        return True
    return False
