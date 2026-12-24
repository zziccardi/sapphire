"""Inline MIR loop lowering for `Array.{map, filter, reduce}` and `sort`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.parser.ast import ASTNode, CallNode
from sapphire.semantics.types import Type as SemaType

from .lowerer_collections import _bind_collection_args
from .lowerer_state import MirLoweringError, _FunctionBuilder, _TypeInterner
from .schema import (
  ArrayType,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BlockId,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  ConstOperand,
  CopyOperand,
  FixedArrayType,
  FunctionType,
  GotoTerm,
  IndexProj,
  IntConst,
  Lvalue,
  MirSpan,
  MoveOperand,
  Operand,
  SwitchTarget,
  SwitchTerm,
  TypeId,
  UseRvalue,
  VoidConst,
  VoidType,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


class _MirHofsLoweringMixin:
  """Lowers `Array.{map, filter, reduce}` loops and `Array.sort(by=...)`."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _interner: _TypeInterner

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
    def _borrow_operand(
      self,
      fb: _FunctionBuilder,
      op: Operand,
      tid: TypeId,
      span: MirSpan,
    ) -> Operand: ...
    def _emit_intrinsic_call(
      self,
      fb: _FunctionBuilder,
      intrinsic_name: str,
      args: tuple[Operand, ...],
      ret_tid: TypeId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _emit_indirect_call(
      self,
      fb: _FunctionBuilder,
      callee_b: Operand,
      args: tuple[Operand, ...],
      ret_tid: TypeId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_optional_bool_flag(
      self,
      fb: _FunctionBuilder,
      bound: dict[str, ASTNode],
      name: str,
      span: MirSpan,
    ) -> tuple[Operand, bool | None]: ...

  def _emit_array_len(
    self,
    fb: _FunctionBuilder,
    recv_lv: Lvalue,
    recv_t: ArrayType | FixedArrayType,
    span: MirSpan,
  ) -> Operand:
    int_id = self._interner.int_id
    if isinstance(recv_t, FixedArrayType):
      return ConstOperand(IntConst(recv_t.length), int_id)
    len_op, _ = self._emit_intrinsic_call(
      fb, "Array.size", (BorrowOperand(recv_lv),), int_id, None, span
    )
    return len_op

  def _load_array_elem(
    self,
    fb: _FunctionBuilder,
    recv_lv: Lvalue,
    recv_t: ArrayType | FixedArrayType,
    idx_loc: int,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Loads element `recv[idx_loc]` as a value operand for inline HOF loops."""
    elem_tid = recv_t.elem
    if isinstance(recv_t, FixedArrayType):
      elem_lv = Lvalue(
        local=recv_lv.local,
        projections=(*recv_lv.projections, IndexProj(local=idx_loc)),
        global_id=recv_lv.global_id,
      )
      return CopyOperand(elem_lv), elem_tid
    return self._emit_intrinsic_call(
      fb,
      "Array.get_checked",
      (BorrowOperand(recv_lv), CopyOperand(Lvalue(local=idx_loc))),
      elem_tid,
      None,
      span,
    )

  def _adapt_value_for_param(
    self,
    fb: _FunctionBuilder,
    val_op: Operand,
    val_tid: TypeId,
    param_tid: TypeId,
    span: MirSpan,
  ) -> Operand:
    """Adapts *val_op* to match a closure parameter (`borrow T` vs value)."""
    param_t = self._interner.get(param_tid)
    if isinstance(param_t, BorrowType):
      coerced, _ = self._coerce_operand(
        fb, val_op, val_tid, param_t.inner, span
      )
      return self._borrow_operand(fb, coerced, param_t.inner, span)
    coerced, _ = self._coerce_operand(fb, val_op, val_tid, param_tid, span)
    return coerced

  def _emit_index_loop_header(
    self,
    fb: _FunctionBuilder,
    len_op: Operand,
    *,
    reverse: bool,
    span: MirSpan,
  ) -> tuple[int, BlockId, BlockId, BlockId]:
    """Initializes an index loop and emits its header check block."""
    int_id = self._interner.int_id
    idx_loc = fb.alloc_local(int_id, mutable=True, span=span)
    init_rv = (
      BinaryOpRvalue(
        op=BinOp.SUB, lhs=len_op, rhs=ConstOperand(IntConst(1), int_id)
      )
      if reverse
      else UseRvalue(ConstOperand(IntConst(0), int_id))
    )
    fb.emit(AssignStmt(lvalue=Lvalue(local=idx_loc), rvalue=init_rv, span=span))
    head_bb, body_bb, exit_bb = fb.new_block(), fb.new_block(), fb.new_block()
    fb.terminate(GotoTerm(target=head_bb))
    fb.switch_to(head_bb)
    cond_loc = fb.alloc_local(self._interner.bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=cond_loc),
        rvalue=BinaryOpRvalue(
          op=BinOp.GE if reverse else BinOp.LT,
          lhs=CopyOperand(Lvalue(local=idx_loc)),
          rhs=ConstOperand(IntConst(0), int_id) if reverse else len_op,
        ),
        span=span,
      )
    )
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=cond_loc)),
        targets=(SwitchTarget(value=1, target=body_bb),),
        otherwise=exit_bb,
      )
    )
    fb.switch_to(body_bb)
    return idx_loc, head_bb, body_bb, exit_bb

  def _emit_index_loop_step(
    self,
    fb: _FunctionBuilder,
    idx_loc: int,
    head_bb: BlockId,
    *,
    reverse: bool,
    span: MirSpan,
  ) -> None:
    """Steps *idx_loc* by ±1 and jumps back to *head_bb*."""
    int_id = self._interner.int_id
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=idx_loc),
        rvalue=BinaryOpRvalue(
          op=BinOp.SUB if reverse else BinOp.ADD,
          lhs=CopyOperand(Lvalue(local=idx_loc)),
          rhs=ConstOperand(IntConst(1), int_id),
        ),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=head_bb))

  def _lower_array_hof_method(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_lv: Lvalue,
    recv_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `Array.{map, filter, reduce}` into inline MIR loops."""
    _ = dest_lvalue
    recv_t = self._interner.get(recv_tid)
    assert isinstance(recv_t, (ArrayType, FixedArrayType))
    if method == "map":
      return self._lower_array_map(fb, call, recv_lv, recv_t, span)
    if method == "filter":
      return self._lower_array_filter(fb, call, recv_lv, recv_t, span)
    if method == "reduce":
      return self._lower_array_reduce(fb, call, recv_lv, recv_t, span)
    raise self._error(f"Array.{method}() is not supported", call)

  def _emit_array_map_loop(
    self,
    fb: _FunctionBuilder,
    recv_lv: Lvalue,
    recv_t: ArrayType | FixedArrayType,
    fn_b: Operand,
    fn_t: FunctionType,
    ret_tid: TypeId,
    is_in_place: bool,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Emits the `Array.map` loop for a known `is_in_place` mode."""
    out_elem_tid = fn_t.return_type
    out_arr_tid = self._interner.intern(ArrayType(elem=out_elem_tid))
    len_op = self._emit_array_len(fb, recv_lv, recv_t, span)
    out_loc: int | None = None
    if not is_in_place:
      out_op, _ = self._emit_intrinsic_call(
        fb, "Array.init", (), out_arr_tid, None, span
      )
      out_loc = fb.alloc_local(
        out_arr_tid, mutable=True, needs_drop=True, span=span
      )
      fb.start_temp_local(out_loc)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=out_loc), rvalue=UseRvalue(out_op), span=span
        )
      )
    idx_loc, head_bb, _, exit_bb = self._emit_index_loop_header(
      fb, len_op, reverse=False, span=span
    )
    with fb.temp_scope():
      el_op, el_tid = self._load_array_elem(fb, recv_lv, recv_t, idx_loc, span)
      arg_op = self._adapt_value_for_param(
        fb, el_op, el_tid, fn_t.params[0], span
      )
      mapped_op, _ = self._emit_indirect_call(
        fb, fn_b, (arg_op,), out_elem_tid, None, span
      )
      self._store_mapped_elem(
        fb, recv_lv, recv_t, out_loc, idx_loc, mapped_op, is_in_place, span
      )
    self._emit_index_loop_step(fb, idx_loc, head_bb, reverse=False, span=span)
    fb.switch_to(exit_bb)
    if is_in_place:
      if isinstance(self._interner.get(ret_tid), VoidType):
        return ConstOperand(VoidConst(), ret_tid), ret_tid
      return CopyOperand(recv_lv), ret_tid
    assert out_loc is not None
    return MoveOperand(Lvalue(local=out_loc)), out_arr_tid

  def _lower_array_map(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    recv_lv: Lvalue,
    recv_t: ArrayType | FixedArrayType,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `arr.map(fn, in_place = false/true)` as an inline MIR loop."""
    bound = _bind_collection_args(call.arguments, ["fn", "in_place"])
    fn_op, fn_tid = self._lower_expr(fb, bound["fn"])
    fn_t = self._interner.get(fn_tid)
    assert isinstance(fn_t, FunctionType)
    fn_b = self._borrow_operand(fb, fn_op, fn_tid, span)
    ip_op, ip_const = self._lower_optional_bool_flag(
      fb, bound, "in_place", span
    )
    ret_tid = self._intern_sema_type(self._ctx.get_type(call), call)
    if ip_const is not None:
      return self._emit_array_map_loop(
        fb, recv_lv, recv_t, fn_b, fn_t, ret_tid, ip_const, span
      )
    is_void = isinstance(self._interner.get(ret_tid), VoidType)
    res_drop = not is_void and self._type_needs_drop(ret_tid)
    res_loc = (
      None
      if is_void
      else fb.alloc_local(ret_tid, mutable=True, needs_drop=res_drop, span=span)
    )
    if res_loc is not None and res_drop:
      fb.start_temp_local(res_loc)
    ip_bb, cp_bb, done_bb = fb.new_block(), fb.new_block(), fb.new_block()
    fb.terminate(
      SwitchTerm(
        value=ip_op,
        targets=(SwitchTarget(value=1, target=ip_bb),),
        otherwise=cp_bb,
      )
    )
    for bb, mode in ((ip_bb, True), (cp_bb, False)):
      fb.switch_to(bb)
      with fb.temp_scope():
        b_op, b_tid = self._emit_array_map_loop(
          fb, recv_lv, recv_t, fn_b, fn_t, ret_tid, mode, span
        )
        if res_loc is not None:
          b_op, _ = self._coerce_operand(fb, b_op, b_tid, ret_tid, span)
          fb.emit(
            AssignStmt(
              lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(b_op), span=span
            )
          )
      fb.terminate(GotoTerm(target=done_bb))
    fb.switch_to(done_bb)
    if res_loc is None:
      return ConstOperand(VoidConst(), ret_tid), ret_tid
    return (
      MoveOperand(Lvalue(local=res_loc))
      if res_drop
      else CopyOperand(Lvalue(local=res_loc))
    ), ret_tid

  def _store_mapped_elem(
    self,
    fb: _FunctionBuilder,
    recv_lv: Lvalue,
    recv_t: ArrayType | FixedArrayType,
    out_loc: int | None,
    idx_loc: int,
    mapped_op: Operand,
    is_in_place: bool,
    span: MirSpan,
  ) -> None:
    """Stores one mapped element into the target array (in-place or pushed)."""
    if is_in_place:
      if isinstance(recv_t, FixedArrayType):
        slot_lv = Lvalue(
          local=recv_lv.local,
          projections=(*recv_lv.projections, IndexProj(local=idx_loc)),
          global_id=recv_lv.global_id,
        )
        fb.emit(
          AssignStmt(lvalue=slot_lv, rvalue=UseRvalue(mapped_op), span=span)
        )
      else:
        self._emit_intrinsic_call(
          fb,
          "Array.set",
          (
            BorrowVarOperand(recv_lv),
            CopyOperand(Lvalue(local=idx_loc)),
            mapped_op,
          ),
          self._interner.void_id,
          None,
          span,
        )
      return
    assert out_loc is not None
    self._emit_intrinsic_call(
      fb,
      "Array.push",
      (BorrowVarOperand(Lvalue(local=out_loc)), mapped_op),
      self._interner.void_id,
      None,
      span,
    )

  def _finish_dynamic_filter(
    self,
    fb: _FunctionBuilder,
    recv_lv: Lvalue,
    out_loc: int,
    out_arr_tid: TypeId,
    ret_tid: TypeId,
    ip_op: Operand,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Commits a filtered array conditionally in-place on runtime *ip_op*."""
    is_void = isinstance(self._interner.get(ret_tid), VoidType)
    res_loc = (
      None
      if is_void
      else fb.alloc_local(out_arr_tid, mutable=True, needs_drop=True, span=span)
    )
    if res_loc is not None:
      fb.start_temp_local(res_loc)
    ip_bb, cp_bb, done_bb = fb.new_block(), fb.new_block(), fb.new_block()
    fb.terminate(
      SwitchTerm(
        value=ip_op,
        targets=(SwitchTarget(value=1, target=ip_bb),),
        otherwise=cp_bb,
      )
    )
    fb.switch_to(ip_bb)
    fb.emit(
      AssignStmt(
        lvalue=recv_lv,
        rvalue=UseRvalue(MoveOperand(Lvalue(local=out_loc))),
        span=span,
      )
    )
    if res_loc is not None:
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc),
          rvalue=UseRvalue(CopyOperand(recv_lv)),
          span=span,
        )
      )
    fb.terminate(GotoTerm(target=done_bb))
    fb.switch_to(cp_bb)
    if res_loc is not None:
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc),
          rvalue=UseRvalue(MoveOperand(Lvalue(local=out_loc))),
          span=span,
        )
      )
    fb.terminate(GotoTerm(target=done_bb))
    fb.switch_to(done_bb)
    if res_loc is None:
      return ConstOperand(VoidConst(), ret_tid), ret_tid
    return MoveOperand(Lvalue(local=res_loc)), out_arr_tid

  def _lower_array_filter(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    recv_lv: Lvalue,
    recv_t: ArrayType | FixedArrayType,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `arr.filter(fn, in_place = false/true)` as an inline MIR loop."""
    bound = _bind_collection_args(call.arguments, ["fn", "in_place"])
    fn_op, fn_tid = self._lower_expr(fb, bound["fn"])
    fn_t = self._interner.get(fn_tid)
    assert isinstance(fn_t, FunctionType)
    fn_b = self._borrow_operand(fb, fn_op, fn_tid, span)
    ip_op, ip_const = self._lower_optional_bool_flag(
      fb, bound, "in_place", span
    )

    out_arr_tid = self._interner.intern(ArrayType(elem=recv_t.elem))
    ret_tid = self._intern_sema_type(self._ctx.get_type(call), call)
    len_op = self._emit_array_len(fb, recv_lv, recv_t, span)
    init_arr_op, _ = self._emit_intrinsic_call(
      fb, "Array.init", (), out_arr_tid, None, span
    )
    out_loc = fb.alloc_local(
      out_arr_tid, mutable=True, needs_drop=True, span=span
    )
    fb.start_temp_local(out_loc)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=out_loc), rvalue=UseRvalue(init_arr_op), span=span
      )
    )
    idx_loc, head_bb, _, exit_bb = self._emit_index_loop_header(
      fb, len_op, reverse=False, span=span
    )
    self._emit_filter_body_step(
      fb, recv_lv, recv_t, out_loc, idx_loc, fn_b, fn_t.params[0], span
    )
    self._emit_index_loop_step(fb, idx_loc, head_bb, reverse=False, span=span)
    fb.switch_to(exit_bb)
    if ip_const is True:
      fb.emit(
        AssignStmt(
          lvalue=recv_lv,
          rvalue=UseRvalue(MoveOperand(Lvalue(local=out_loc))),
          span=span,
        )
      )
      if isinstance(self._interner.get(ret_tid), VoidType):
        return ConstOperand(VoidConst(), ret_tid), ret_tid
      return CopyOperand(recv_lv), ret_tid
    if ip_const is False:
      return MoveOperand(Lvalue(local=out_loc)), out_arr_tid
    return self._finish_dynamic_filter(
      fb, recv_lv, out_loc, out_arr_tid, ret_tid, ip_op, span
    )

  def _emit_filter_body_step(
    self,
    fb: _FunctionBuilder,
    recv_lv: Lvalue,
    recv_t: ArrayType | FixedArrayType,
    out_loc: int,
    idx_loc: int,
    fn_b: Operand,
    param_tid: TypeId,
    span: MirSpan,
  ) -> None:
    """Evaluates the filter predicate for `recv[idx_loc]` and pushes if true."""
    keep_bb, step_bb = fb.new_block(), fb.new_block()
    elem_tid = recv_t.elem
    elem_needs_drop = self._type_needs_drop(elem_tid)
    with fb.temp_scope():
      el_loc = fb.alloc_local(
        elem_tid, mutable=True, needs_drop=elem_needs_drop, span=span
      )
      if elem_needs_drop:
        fb.start_temp_local(el_loc)
      el_op, el_tid = self._load_array_elem(fb, recv_lv, recv_t, idx_loc, span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=el_loc), rvalue=UseRvalue(el_op), span=span
        )
      )
      arg_op = self._adapt_value_for_param(
        fb, CopyOperand(Lvalue(local=el_loc)), el_tid, param_tid, span
      )
      keep_op, _ = self._emit_indirect_call(
        fb, fn_b, (arg_op,), self._interner.bool_id, None, span
      )
      fb.terminate(
        SwitchTerm(
          value=keep_op,
          targets=(SwitchTarget(value=1, target=keep_bb),),
          otherwise=step_bb,
        )
      )
      fb.switch_to(keep_bb)
      push_op: Operand = (
        MoveOperand(Lvalue(local=el_loc))
        if elem_needs_drop
        else CopyOperand(Lvalue(local=el_loc))
      )
      self._emit_intrinsic_call(
        fb,
        "Array.push",
        (BorrowVarOperand(Lvalue(local=out_loc)), push_op),
        self._interner.void_id,
        None,
        span,
      )
      fb.terminate(GotoTerm(target=step_bb))
      fb.switch_to(step_bb)

  def _emit_reduce_loop(
    self,
    fb: _FunctionBuilder,
    recv_lv: Lvalue,
    recv_t: ArrayType | FixedArrayType,
    acc_loc: int,
    acc_tid: TypeId,
    fn_b: Operand,
    fn_t: FunctionType,
    len_op: Operand,
    reverse: bool,
    span: MirSpan,
  ) -> None:
    """Emits a forward or reverse `Array.reduce` accumulation loop."""
    idx_loc, head_bb, _, exit_bb = self._emit_index_loop_header(
      fb, len_op, reverse=reverse, span=span
    )
    with fb.temp_scope():
      el_op, el_tid = self._load_array_elem(fb, recv_lv, recv_t, idx_loc, span)
      acc_arg = self._adapt_value_for_param(
        fb, CopyOperand(Lvalue(local=acc_loc)), acc_tid, fn_t.params[0], span
      )
      el_arg = self._adapt_value_for_param(
        fb, el_op, el_tid, fn_t.params[1], span
      )
      next_acc, _ = self._emit_indirect_call(
        fb, fn_b, (acc_arg, el_arg), acc_tid, None, span
      )
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=acc_loc), rvalue=UseRvalue(next_acc), span=span
        )
      )
    self._emit_index_loop_step(fb, idx_loc, head_bb, reverse=reverse, span=span)
    fb.switch_to(exit_bb)

  def _lower_array_reduce(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    recv_lv: Lvalue,
    recv_t: ArrayType | FixedArrayType,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `arr.reduce(initial, fn, reverse = false/true)` as a MIR loop."""
    bound = _bind_collection_args(call.arguments, ["initial", "fn", "reverse"])
    acc_tid = self._intern_sema_type(self._ctx.get_type(call), call)
    # Evaluate `initial` before `fn` to preserve left-to-right argument order.
    init_op, init_tid = self._lower_expr(
      fb, bound["initial"], expected_tid=acc_tid
    )
    init_op, _ = self._coerce_operand(fb, init_op, init_tid, acc_tid, span)
    acc_needs_drop = self._type_needs_drop(acc_tid)
    acc_loc = fb.alloc_local(
      acc_tid, mutable=True, needs_drop=acc_needs_drop, span=span
    )
    if acc_needs_drop:
      fb.start_temp_local(acc_loc)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=acc_loc), rvalue=UseRvalue(init_op), span=span
      )
    )
    fn_op, fn_tid = self._lower_expr(fb, bound["fn"])
    fn_t = self._interner.get(fn_tid)
    assert isinstance(fn_t, FunctionType)
    fn_b = self._borrow_operand(fb, fn_op, fn_tid, span)
    rev_op, rev_const = self._lower_optional_bool_flag(
      fb, bound, "reverse", span
    )
    len_op = self._emit_array_len(fb, recv_lv, recv_t, span)
    if rev_const is not None:
      self._emit_reduce_loop(
        fb, recv_lv, recv_t, acc_loc, acc_tid, fn_b, fn_t, len_op, rev_const,
        span,
      )
    else:
      rev_bb, fwd_bb, done_bb = fb.new_block(), fb.new_block(), fb.new_block()
      fb.terminate(
        SwitchTerm(
          value=rev_op,
          targets=(SwitchTarget(value=1, target=rev_bb),),
          otherwise=fwd_bb,
        )
      )
      fb.switch_to(rev_bb)
      self._emit_reduce_loop(
        fb, recv_lv, recv_t, acc_loc, acc_tid, fn_b, fn_t, len_op, True, span
      )
      fb.terminate(GotoTerm(target=done_bb))
      fb.switch_to(fwd_bb)
      self._emit_reduce_loop(
        fb, recv_lv, recv_t, acc_loc, acc_tid, fn_b, fn_t, len_op, False, span
      )
      fb.terminate(GotoTerm(target=done_bb))
      fb.switch_to(done_bb)
    out_op: Operand = (
      MoveOperand(Lvalue(local=acc_loc))
      if acc_needs_drop
      else CopyOperand(Lvalue(local=acc_loc))
    )
    return out_op, acc_tid

  def _lower_array_sort_by(
    self,
    fb: _FunctionBuilder,
    bound: dict[str, ASTNode],
    recv_lv: Lvalue,
    ret_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `arr.sort(by = cmp, reverse = ..., in_place = ...)`."""
    fn_op, fn_tid = self._lower_expr(fb, bound["by"])
    fn_b = self._borrow_operand(fb, fn_op, fn_tid, span)
    rev_op, _ = self._lower_optional_bool_flag(fb, bound, "reverse", span)
    ip_op, ip_const = self._lower_optional_bool_flag(
      fb, bound, "in_place", span
    )
    recv_arg: Operand = (
      BorrowVarOperand(recv_lv)
      if ip_const is not False
      else BorrowOperand(recv_lv)
    )
    return self._emit_intrinsic_call(
      fb,
      "Array.sort_by",
      (recv_arg, fn_b, rev_op, ip_op),
      ret_tid,
      dest_lvalue,
      span,
    )
