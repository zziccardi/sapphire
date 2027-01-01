"""Optionals (`T?`, `T??`), `?.`, `??`, `if let`/`var`, and `guard` lowering.

Provides `_MirOptionalsLoweringMixin` for:

- Null-coalescing (`a ?? b`) with short-circuiting RHS evaluation
- Optional equality (`opt == none`, `opt != none`, `opt == val`, `opt1 == opt2`)
- Optional chaining (`a?.field` and `a?.method(...)`) with flattened results
- `if let` / `if var` multi-binding unwrapping and `guard` clauses with scope
  promotion (mutable `var b ?= lvalue` binds `borrow var T` directly into the
  unwrapped payload slot so mutations write back in place)
- `std.testing.assert_not_none(opt)` intrinsic lowering
"""

from __future__ import annotations

from sapphire.parser.ast import (
  ASTNode,
  BinaryOpNode,
  CallNode,
  MemberAccessNode,
)
from sapphire.semantics.types import CoroutineType as SemaCoroutineType
from sapphire.semantics.types import OptionalType as SemaOptionalType
from sapphire.semantics.types import RefType as SemaRefType
from sapphire.semantics.types import SharedRefType as SemaSharedRefType
from sapphire.semantics.types import StructType as SemaStructType
from sapphire.semantics.types import TraitType as SemaTraitType
from sapphire.semantics.types import Type as SemaType
from sapphire.semantics.types import WeakRefType as SemaWeakRefType

from ._lowerer_host import _MirLowererHost
from .lowerer_state import (
  _FunctionBuilder,
)
from .schema import (
  AggregateRvalue,
  ArrayType,
  AssignStmt,
  BlockId,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  ConstOperand,
  CopyOperand,
  CoroutineType,
  DerefProj,
  FieldProj,
  FixedArrayType,
  GotoTerm,
  Lvalue,
  MapType,
  MirSpan,
  MoveOperand,
  NoneConst,
  Operand,
  OptionalAggregate,
  OptionalType,
  PanicTerm,
  ProtoType,
  ReceiverKind,
  RefType,
  SharedRefType,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TagRvalue,
  TraitUnionType,
  TypeId,
  UnwrapOptionalProj,
  UseRvalue,
  WeakRefType,
)


class _MirOptionalsLoweringMixin(_MirLowererHost):
  """Lowers Sapphire optionals, `?.`, `??`, and optional method calls."""

  def _unwrap_optional_payload(
    self, opt_lv: Lvalue, inner_tid: TypeId
  ) -> tuple[Lvalue, TypeId]:
    """Unwraps `opt_lv`, dereferencing through `Optional<borrow var V>`."""
    unwrapped = Lvalue(
      local=opt_lv.local,
      projections=(*opt_lv.projections, UnwrapOptionalProj()),
      global_id=opt_lv.global_id,
    )
    inner_t = self._interner.get(inner_tid)
    if isinstance(inner_t, BorrowType):
      return (
        Lvalue(
          local=unwrapped.local,
          projections=(*unwrapped.projections, DerefProj()),
          global_id=unwrapped.global_id,
        ),
        inner_t.inner,
      )
    return unwrapped, inner_tid

  def _materialize_optional_lvalue(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    span: MirSpan,
    *,
    scope_owned: bool = False,
    prefer_mut: bool = False,
  ) -> tuple[Lvalue, TypeId, TypeId]:
    """Evaluates an optional expression into an addressable lvalue.

    Returns `(opt_lvalue, opt_type_id, inner_type_id)`. When *scope_owned* is
    True, any synthesized temporary optional is bound to the current lexical
    scope so borrowed `if let`/`guard` bindings cannot outlive it.
    """
    resolved = (
      self._try_resolve_mut_lvalue(fb, expr)
      if prefer_mut
      else self._try_resolve_lvalue(fb, expr)
    )
    if resolved is None and prefer_mut:
      resolved = self._try_resolve_lvalue(fb, expr)
    if resolved is not None:
      lv, tid = resolved
      mir_t = self._interner.get(tid)
      if isinstance(mir_t, OptionalType):
        return lv, tid, mir_t.inner
    op, tid = self._lower_expr(fb, expr)
    mir_t = self._interner.get(tid)
    if not isinstance(mir_t, OptionalType):
      raise self._error("Expected optional expression", expr)
    needs_drop = self._type_needs_drop(tid)
    loc = fb.alloc_local(tid, mutable=True, needs_drop=needs_drop, span=span)
    if needs_drop:
      if scope_owned:
        fb.start_owned_local(loc)
      else:
        fb.start_temp_local(loc)
    fb.emit(
      AssignStmt(lvalue=Lvalue(local=loc), rvalue=UseRvalue(op), span=span)
    )
    return Lvalue(local=loc), tid, mir_t.inner

  def _emit_tag_branch(
    self,
    fb: _FunctionBuilder,
    opt_lv: Lvalue,
    some_bb: BlockId,
    none_bb: BlockId,
    span: MirSpan,
  ) -> None:
    """Emits `tag(opt_lv)` and branches to `some_bb` if 1 or `none_bb` if 0."""
    tag_loc = fb.alloc_local(self._interner.int_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=tag_loc),
        rvalue=TagRvalue(lvalue=opt_lv),
        span=span,
      )
    )
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=tag_loc)),
        targets=(SwitchTarget(value=1, target=some_bb),),
        otherwise=none_bb,
      )
    )

  def _lower_coalesce(
    self,
    fb: _FunctionBuilder,
    expr: BinaryOpNode,
    expected_tid: TypeId | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers short-circuiting null-coalescing `lhs ?? rhs`."""
    resolved = self._try_resolve_lvalue(fb, expr.left)
    owned_temp = not (
      resolved is not None
      and isinstance(self._interner.get(resolved[1]), OptionalType)
    )
    opt_lv, _opt_tid, raw_inner_tid = self._materialize_optional_lvalue(
      fb, expr.left, span
    )
    unwrapped_lv, inner_tid = self._unwrap_optional_payload(
      opt_lv, raw_inner_tid
    )
    res_sema = self._ctx.get_type(expr)
    res_tid = (
      self._intern_sema_type(res_sema, expr)
      if res_sema is not None
      else (expected_tid if expected_tid is not None else inner_tid)
    )
    res_needs_drop = self._type_needs_drop(res_tid)
    res_loc = fb.alloc_local(
      res_tid, mutable=True, needs_drop=res_needs_drop, span=span
    )
    if res_needs_drop:
      fb.start_temp_local(res_loc)

    some_bb = fb.new_block()
    none_bb = fb.new_block()
    merge_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_lv, some_bb, none_bb, span)

    fb.switch_to(some_bb)
    with fb.temp_scope():
      can_move = (
        owned_temp
        and not isinstance(self._interner.get(raw_inner_tid), BorrowType)
        and self._type_needs_drop(inner_tid)
      )
      payload_op: Operand = (
        MoveOperand(unwrapped_lv) if can_move else CopyOperand(unwrapped_lv)
      )
      some_op, _ = self._coerce_operand(
        fb, payload_op, inner_tid, res_tid, span
      )
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(some_op), span=span
        )
      )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(none_bb)
    with fb.temp_scope():
      rhs_op, rhs_tid = self._lower_expr(fb, expr.right, expected_tid=res_tid)
      rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, res_tid, span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(rhs_op), span=span
        )
      )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    out_op: Operand = (
      MoveOperand(Lvalue(local=res_loc))
      if res_needs_drop
      else CopyOperand(Lvalue(local=res_loc))
    )
    return out_op, res_tid

  def _lower_optional_member_some(
    self,
    fb: _FunctionBuilder,
    expr: MemberAccessNode,
    unwrapped_lv: Lvalue,
    inner_tid: TypeId,
    inner_mir_t: StructType | ProtoType,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Reads `expr.member` from an already-unwrapped Struct or Proto lvalue."""
    if isinstance(inner_mir_t, ProtoType) and expr.member == "__proto__":
      return self._emit_intrinsic_call(
        fb,
        "ProtoGetParent",
        (BorrowOperand(unwrapped_lv),),
        self._interner.intern(OptionalType(inner=inner_tid)),
        None,
        span,
      )
    info = self._struct_by_def_id[inner_mir_t.def_id]
    field_idx = info.field_index.get(expr.member)
    if field_idx is None:
      raise self._error(
        f"Field '{expr.member}' not found on struct '{info.mir_name}'", expr
      )
    field_tid = info.field_types[expr.member]
    if isinstance(inner_mir_t, ProtoType):
      field_lv, field_tid = self._emit_proto_field_ptr(
        fb, unwrapped_lv, info, field_idx, mutable=False, span=span
      )
    else:
      field_lv = Lvalue(
        local=unwrapped_lv.local,
        projections=(*unwrapped_lv.projections, FieldProj(index=field_idx)),
        global_id=unwrapped_lv.global_id,
      )
    return CopyOperand(field_lv), field_tid

  def _lower_optional_member_access(
    self, fb: _FunctionBuilder, expr: MemberAccessNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    """Lowers optional field chaining `receiver?.field`."""
    opt_lv, _opt_tid, raw_inner_tid = self._materialize_optional_lvalue(
      fb, expr.receiver, span
    )
    unwrapped_lv, inner_tid = self._unwrap_optional_payload(
      opt_lv, raw_inner_tid
    )
    unwrapped_lv, inner_tid = self._unwrap_smart_ref_lvalue(
      unwrapped_lv, inner_tid
    )
    inner_mir_t = self._interner.get(inner_tid)
    if not isinstance(inner_mir_t, (StructType, ProtoType)):
      raise self._error(
        f"Optional field access '.{expr.member}' requires Optional<Struct>",
        expr,
      )
    res_tid = self._intern_sema_type(self._ctx.get_type(expr), expr)
    res_needs_drop = self._type_needs_drop(res_tid)
    res_loc = fb.alloc_local(
      res_tid, mutable=True, needs_drop=res_needs_drop, span=span
    )
    if res_needs_drop:
      fb.start_temp_local(res_loc)

    some_bb = fb.new_block()
    none_bb = fb.new_block()
    merge_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_lv, some_bb, none_bb, span)

    fb.switch_to(some_bb)
    with fb.temp_scope():
      val_op, field_tid = self._lower_optional_member_some(
        fb, expr, unwrapped_lv, inner_tid, inner_mir_t, span
      )
      val_op, _ = self._coerce_operand(fb, val_op, field_tid, res_tid, span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(val_op), span=span
        )
      )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(none_bb)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=UseRvalue(ConstOperand(NoneConst(), res_tid)),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    out_op: Operand = (
      MoveOperand(Lvalue(local=res_loc))
      if res_needs_drop
      else CopyOperand(Lvalue(local=res_loc))
    )
    return out_op, res_tid

  def _is_mutating_optional_method(
    self, callee: MemberAccessNode, call: CallNode
  ) -> bool:
    """Returns True when `receiver?.method(...)` mutates its receiver."""
    recv_sema = self._ctx.get_type(callee.receiver)
    inner_sema = (
      recv_sema.base_type if isinstance(recv_sema, SemaOptionalType) else None
    )
    # Check smart-ref inherent methods before auto-dereferencing the pointee.
    if isinstance(inner_sema, SemaSharedRefType) and callee.member in (
      "share",
      "downgrade",
    ):
      return False
    if isinstance(inner_sema, SemaWeakRefType) and callee.member == "upgrade":
      return False
    while isinstance(inner_sema, (SemaRefType, SemaSharedRefType)):
      inner_sema = inner_sema.inner_type
    if isinstance(inner_sema, SemaStructType):
      info = self._lookup_struct_info(inner_sema, call)
      entry = self._resolve_instance_method(info, callee.member, call)
      return entry.self_mutable
    if isinstance(inner_sema, SemaTraitType):
      t_info = self._ensure_trait_info(inner_sema, call)
      self._populate_trait_methods(t_info)
      m_idx = t_info.method_index.get(callee.member)
      if m_idx is not None:
        return t_info.method_sigs[m_idx].receiver_kind == ReceiverKind.MUTABLE
      return False
    if isinstance(inner_sema, SemaCoroutineType):
      return callee.member in ("step", "reset")
    mut_methods = {
      "push",
      "pop",
      "insert",
      "remove",
      "clear",
      "swap",
      "get_or_insert",
    }
    if callee.member in mut_methods:
      return True
    if callee.member in ("reverse", "sort"):
      return any(arg.name == "in_place" for arg in call.arguments)
    return False

  def _try_dispatch_optional_smart_ref_method(
    self,
    fb: _FunctionBuilder,
    method: str,
    unwrapped_lv: Lvalue,
    inner_tid: TypeId,
    span: MirSpan,
  ) -> tuple[Operand, TypeId] | None:
    """Dispatches `?.share()`, `?.downgrade()`, and `?.upgrade()`."""
    inner_mir_t = self._interner.get(inner_tid)
    if isinstance(inner_mir_t, SharedRefType) and method == "share":
      return self._emit_intrinsic_call(
        fb,
        "SharedRefShare",
        (BorrowOperand(unwrapped_lv),),
        inner_tid,
        None,
        span,
      )
    if isinstance(inner_mir_t, SharedRefType) and method == "downgrade":
      weak_tid = self._interner.intern(WeakRefType(inner=inner_mir_t.inner))
      return self._emit_intrinsic_call(
        fb,
        "SharedRefDowngrade",
        (BorrowOperand(unwrapped_lv),),
        weak_tid,
        None,
        span,
      )
    if isinstance(inner_mir_t, WeakRefType) and method == "upgrade":
      opt_shared = self._interner.intern(
        OptionalType(
          inner=self._interner.intern(SharedRefType(inner=inner_mir_t.inner))
        )
      )
      return self._emit_intrinsic_call(
        fb,
        "WeakRefUpgrade",
        (BorrowOperand(unwrapped_lv),),
        opt_shared,
        None,
        span,
      )
    return None

  def _dispatch_optional_receiver_method(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    unwrapped_lv: Lvalue,
    inner_tid: TypeId,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Dispatches the inner method call inside the `some` branch of `?.`."""
    smart_res = self._try_dispatch_optional_smart_ref_method(
      fb, callee.member, unwrapped_lv, inner_tid, span
    )
    if smart_res is not None:
      return smart_res
    inner_mir_t = self._interner.get(inner_tid)
    if isinstance(inner_mir_t, (RefType, SharedRefType)):
      unwrapped_lv, inner_tid = self._unwrap_smart_ref_lvalue(
        unwrapped_lv, inner_tid
      )
      inner_mir_t = self._interner.get(inner_tid)
    if isinstance(inner_mir_t, (StructType, ProtoType)):
      info = self._struct_by_def_id[inner_mir_t.def_id]
      entry = self._resolve_instance_method(info, callee.member, call)
      self_op: Operand = (
        BorrowVarOperand(unwrapped_lv)
        if entry.self_mutable
        else BorrowOperand(unwrapped_lv)
      )
      args = self._lower_ordered_call_args(fb, call, entry, span)
      return self._emit_direct_call(fb, entry, (self_op, *args), None, span)
    if isinstance(inner_mir_t, TraitUnionType):
      return self._lower_trait_method_on_lvalue(
        fb, call, callee.member, unwrapped_lv, inner_mir_t.def_id, None, span
      )
    if isinstance(inner_mir_t, CoroutineType):
      return self._lower_coroutine_method_on_lvalue(
        fb, call, callee.member, unwrapped_lv, inner_tid, None, span
      )
    if isinstance(inner_mir_t, (ArrayType, FixedArrayType)):
      return self._lower_array_method_on_lvalue(
        fb, call, callee.member, unwrapped_lv, inner_tid, None, span
      )
    if isinstance(inner_mir_t, MapType):
      return self._lower_map_method_on_lvalue(
        fb, call, callee.member, unwrapped_lv, inner_tid, None, span
      )
    from .schema import StringType

    if isinstance(inner_mir_t, StringType):
      return self._lower_string_method_on_borrow(
        fb, call, callee.member, BorrowOperand(unwrapped_lv), None, span
      )
    raise self._error(
      f"Optional method call '.{callee.member}()' is not supported on "
      f"'{inner_mir_t}'",
      call,
    )

  def _lower_optional_method_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers optional method chaining `receiver?.method(args...)`."""
    prefer_mut = self._is_mutating_optional_method(callee, call)
    opt_lv, _opt_tid, raw_inner_tid = self._materialize_optional_lvalue(
      fb, callee.receiver, span, prefer_mut=prefer_mut
    )
    res_tid = self._intern_sema_type(self._ctx.get_type(call), call)
    res_needs_drop = self._type_needs_drop(res_tid)
    if dest_lvalue is not None:
      dest = dest_lvalue
    else:
      dest_loc = fb.alloc_local(
        res_tid, mutable=True, needs_drop=res_needs_drop, span=span
      )
      if res_needs_drop:
        fb.start_temp_local(dest_loc)
      dest = Lvalue(local=dest_loc)

    some_bb = fb.new_block()
    none_bb = fb.new_block()
    merge_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_lv, some_bb, none_bb, span)

    fb.switch_to(some_bb)
    with fb.temp_scope():
      unwrapped_lv, inner_tid = self._unwrap_optional_payload(
        opt_lv, raw_inner_tid
      )
      ret_op, ret_tid = self._dispatch_optional_receiver_method(
        fb, call, callee, unwrapped_lv, inner_tid, span
      )
      if isinstance(self._interner.get(res_tid), OptionalType):
        coerced_op, _ = self._coerce_operand(fb, ret_op, ret_tid, res_tid, span)
        fb.emit(
          AssignStmt(lvalue=dest, rvalue=UseRvalue(coerced_op), span=span)
        )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(none_bb)
    if isinstance(self._interner.get(res_tid), OptionalType):
      fb.emit(
        AssignStmt(
          lvalue=dest,
          rvalue=UseRvalue(ConstOperand(NoneConst(), res_tid)),
          span=span,
        )
      )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    out_op: Operand = (
      MoveOperand(dest)
      if dest_lvalue is None and res_needs_drop
      else CopyOperand(dest)
    )
    return out_op, res_tid

  def _lower_assert_not_none_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `std.testing.assert_not_none(opt)` into tag check + unwrap."""
    opt_lv, _opt_tid, raw_inner_tid = self._materialize_optional_lvalue(
      fb, call.arguments[0].expr, span
    )
    ok_bb = fb.new_block()
    fail_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_lv, ok_bb, fail_bb, span)

    fb.switch_to(fail_bb)
    fb.terminate(
      PanicTerm(
        message="assert_not_none failed: value was none",
        span=span,
      )
    )

    fb.switch_to(ok_bb)
    unwrapped_lv, inner_tid = self._unwrap_optional_payload(
      opt_lv, raw_inner_tid
    )
    return CopyOperand(unwrapped_lv), inner_tid

  def _coerce_optional_to_optional(
    self,
    fb: _FunctionBuilder,
    op: Operand,
    actual_tid: TypeId,
    actual_t: OptionalType,
    expected_tid: TypeId,
    expected_t: OptionalType,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Coerces `T?` to `U?` (e.g. `Circle?` -> `Describable?`)."""
    owned_temp = not isinstance(op, CopyOperand)
    if isinstance(op, CopyOperand):
      src_lv = op.lvalue
    else:
      src_drop = self._type_needs_drop(actual_tid)
      src_loc = fb.alloc_local(
        actual_tid, mutable=False, needs_drop=src_drop, span=span
      )
      if src_drop:
        fb.start_temp_local(src_loc)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=src_loc), rvalue=UseRvalue(op), span=span
        )
      )
      src_lv = Lvalue(local=src_loc)

    needs_drop = self._type_needs_drop(expected_tid)
    res_loc = fb.alloc_local(
      expected_tid, mutable=False, needs_drop=needs_drop, span=span
    )
    if needs_drop:
      fb.start_temp_local(res_loc)

    some_bb, none_bb, done_bb = fb.new_block(), fb.new_block(), fb.new_block()
    self._emit_tag_branch(fb, src_lv, some_bb, none_bb, span)

    fb.switch_to(some_bb)
    with fb.temp_scope():
      unwrapped_lv, inner_tid = self._unwrap_optional_payload(
        src_lv, actual_t.inner
      )
      can_move = (
        owned_temp
        and not isinstance(self._interner.get(actual_t.inner), BorrowType)
        and self._type_needs_drop(inner_tid)
      )
      payload_op: Operand = (
        MoveOperand(unwrapped_lv) if can_move else CopyOperand(unwrapped_lv)
      )
      inner_op, _ = self._coerce_operand(
        fb, payload_op, inner_tid, expected_t.inner, span
      )
      agg = AggregateRvalue(
        aggregate_kind=OptionalAggregate(inner_type=expected_t.inner),
        fields=(inner_op,),
      )
      fb.emit(AssignStmt(lvalue=Lvalue(local=res_loc), rvalue=agg, span=span))
    fb.terminate(GotoTerm(target=done_bb))

    fb.switch_to(none_bb)
    none_rv = UseRvalue(ConstOperand(NoneConst(), expected_tid))
    fb.emit(AssignStmt(lvalue=Lvalue(local=res_loc), rvalue=none_rv, span=span))
    fb.terminate(GotoTerm(target=done_bb))
    fb.switch_to(done_bb)
    out_op: Operand = (
      MoveOperand(Lvalue(local=res_loc))
      if needs_drop
      else CopyOperand(Lvalue(local=res_loc))
    )
    return out_op, expected_tid

  def _is_optional_sema_type(self, sema_t: SemaType | None) -> bool:
    return isinstance(sema_t, SemaOptionalType)
