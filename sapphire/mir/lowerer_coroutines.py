"""Coroutine type, `yield`, method, and coroutine-lambda MIR lowering mixin.

Provides `_MirCoroutinesLoweringMixin` for Phase 6B stackless coroutines:

- Interns `Coroutine<T>` (`Coroutine<void>` uses `VoidType`) as
  `CoroutineType(coroutine_id=0, yield_type=T)`
- Lowers `yield expr;` / bare `yield;` inside `FuncKind::Coroutine` bodies into
  `YieldTerm(value=..., resume=resume_bb)`
- Lowers `.step()`, `.is_done()`, and `.reset()` calls on `Coroutine<T>` (both
  direct and via optional chaining `?.`) into `@intrinsic(Coroutine.*)`
- Lowers yielding and yieldless coroutine lambdas (`() -> Coroutine<T> { ... }`)
  into a lifted `CoroutineFunc` wrapped by a `ClosureFunc` trampoline
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  CallNode,
  LambdaNode,
  MemberAccessNode,
  YieldNode,
)
from sapphire.semantics.types import CoroutineType as SemaCoroutineType
from sapphire.semantics.types import FunctionType as SemaFunctionType
from sapphire.semantics.types import Type as SemaType

from .lowerer_state import (
  MirLoweringError,
  _FuncEntry,
  _FunctionBuilder,
  _TypeInterner,
)
from .schema import (
  AggregateRvalue,
  AssignStmt,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  CallTerm,
  ClosureFunc,
  ConstOperand,
  CopyOperand,
  CoroutineFunc,
  CoroutineType,
  DerefProj,
  DirectCallee,
  FieldDef,
  FieldProj,
  FuncId,
  FunctionType,
  Lvalue,
  MakeClosureRvalue,
  MirSpan,
  MoveOperand,
  Operand,
  OptionalType,
  ReturnTerm,
  StructAggregate,
  TypeDefId,
  TypeId,
  UseRvalue,
  VoidConst,
  VoidType,
  YieldTerm,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


class _MirCoroutinesLoweringMixin:
  """Lowers Sapphire coroutines, `yield`, coroutine methods, and lambdas."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _interner: _TypeInterner
    _func_entries: list[_FuncEntry]
    _closure_counter: int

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
    def _lower_block_stmts(
      self, fb: _FunctionBuilder, statements: Sequence[ASTNode]
    ) -> None: ...
    def _try_resolve_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _try_resolve_mut_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _materialize_temp_local(
      self,
      fb: _FunctionBuilder,
      op: Operand,
      tid: TypeId,
      span: MirSpan,
      *,
      scope_owned: bool = False,
    ) -> Lvalue: ...
    def _emit_intrinsic_call(
      self,
      fb: _FunctionBuilder,
      intrinsic_name: str,
      args: tuple[Operand, ...],
      ret_tid: TypeId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _collect_lambda_captures(
      self, outer_fb: _FunctionBuilder, node: LambdaNode
    ) -> list[tuple[str, TypeId, Operand, bool]]: ...
    def _alloc_closure_env_def(
      self, cid: int, fields: tuple[FieldDef, ...], span: MirSpan
    ) -> tuple[TypeDefId, TypeId, TypeId]: ...
    def _register_synth_func_slot(
      self, name: str, sema_fn: SemaFunctionType, span: MirSpan
    ) -> FuncId: ...

  def _intern_coroutine_type(
    self, sema_coro: SemaCoroutineType, node: ASTNode | None = None
  ) -> TypeId:
    """Interns `Coroutine<T>` as `CoroutineType(0, yield_type=T)`."""
    yield_tid = self._intern_sema_type(sema_coro.yield_type, node)
    return self._interner.intern(
      CoroutineType(coroutine_id=0, yield_type=yield_tid)
    )

  def _lower_coroutine_yield(
    self, fb: _FunctionBuilder, stmt: YieldNode
  ) -> None:
    """Lowers `yield expr;` or bare `yield;` inside a coroutine body."""
    yield_tid = fb.coroutine_yield_tid
    if yield_tid is None:
      raise self._error("Coroutine yield outside coroutine body", stmt)
    span = self._span(stmt)
    yield_mir_t = self._interner.get(yield_tid)

    if not stmt.expressions or isinstance(yield_mir_t, VoidType):
      val_op: Operand = ConstOperand(VoidConst(), self._interner.void_id)
      resume_bb = fb.new_block()
      fb.terminate(YieldTerm(value=val_op, resume=resume_bb, span=span))
      fb.switch_to(resume_bb)
      return

    with fb.temp_scope():
      yield_needs_drop = self._type_needs_drop(yield_tid)
      yield_loc = fb.alloc_local(
        yield_tid, mutable=False, needs_drop=yield_needs_drop, span=span
      )
      if yield_needs_drop:
        fb.start_temp_local(yield_loc)
      with fb.temp_scope():
        raw_op, actual_tid = self._lower_expr(
          fb, stmt.expressions[0], expected_tid=yield_tid
        )
        val_op, _ = self._coerce_operand(
          fb, raw_op, actual_tid, yield_tid, span
        )
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=yield_loc), rvalue=UseRvalue(val_op), span=span
          )
        )
      yield_op: Operand = (
        MoveOperand(Lvalue(local=yield_loc))
        if yield_needs_drop
        else CopyOperand(Lvalue(local=yield_loc))
      )
      resume_bb = fb.new_block()
      fb.terminate(YieldTerm(value=yield_op, resume=resume_bb, span=span))
      fb.switch_to(resume_bb)

  def _lower_coroutine_method_on_lvalue(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_lv: Lvalue,
    recv_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Emits `@intrinsic(Coroutine.{step,is_done,reset})` against *recv_lv*."""
    coro_t = self._interner.get(recv_tid)
    if not isinstance(coro_t, CoroutineType):
      raise self._error(
        f"Expected CoroutineType receiver for '.{method}()'", call
      )
    if method == "step":
      yield_mir_t = self._interner.get(coro_t.yield_type)
      ret_tid = (
        self._interner.void_id
        if isinstance(yield_mir_t, VoidType)
        else self._interner.intern(OptionalType(inner=coro_t.yield_type))
      )
      return self._emit_intrinsic_call(
        fb,
        "Coroutine.step",
        (BorrowVarOperand(recv_lv),),
        ret_tid,
        dest_lvalue,
        span,
      )
    if method == "is_done":
      return self._emit_intrinsic_call(
        fb,
        "Coroutine.is_done",
        (BorrowOperand(recv_lv),),
        self._interner.bool_id,
        dest_lvalue,
        span,
      )
    if method == "reset":
      return self._emit_intrinsic_call(
        fb,
        "Coroutine.reset",
        (BorrowVarOperand(recv_lv),),
        self._interner.void_id,
        dest_lvalue,
        span,
      )
    raise self._error(f"Unknown coroutine method '.{method}()'", call)

  def _lower_coroutine_member_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `co.step()`, `co.is_done()`, or `co.reset()`."""
    is_mut = callee.member in ("step", "reset")
    resolved = (
      self._try_resolve_mut_lvalue(fb, callee.receiver)
      if is_mut
      else self._try_resolve_lvalue(fb, callee.receiver)
    )
    if resolved is not None:
      recv_lv, recv_tid = resolved
    else:
      recv_op, recv_tid = self._lower_expr(fb, callee.receiver)
      recv_lv = self._materialize_temp_local(fb, recv_op, recv_tid, span)
    return self._lower_coroutine_method_on_lvalue(
      fb, call, callee.member, recv_lv, recv_tid, dest_lvalue, span
    )

  def _build_coro_lambda_body(
    self,
    cid: int,
    node: LambdaNode,
    sema_t: SemaFunctionType,
    coro_ret_tid: TypeId,
    coro_yield_tid: TypeId,
    captured: list[tuple[str, TypeId, Operand, bool]],
    span: MirSpan,
  ) -> tuple[FuncId, list[TypeId]]:
    """Builds the lifted `CoroutineFunc` taking captures and lambda params."""
    coro_name = f"__closure_{cid}_coro"
    coro_fid = self._register_synth_func_slot(coro_name, sema_t, span)
    coro_fb = _FunctionBuilder(
      func_id=coro_fid,
      name=coro_name,
      kind=CoroutineFunc(yield_type=coro_yield_tid),
      return_type=coro_ret_tid,
      span=span,
      coroutine_yield_tid=coro_yield_tid,
    )
    for name, field_tid, _, _ in captured:
      coro_fb.add_param(name, field_tid, mutable=False, span=span)
    lambda_val_param_tids: list[TypeId] = []
    muts = sema_t.param_mutabilities
    for idx, (param_node, p_sema_t) in enumerate(
      zip(node.parameters, sema_t.param_types, strict=False)
    ):
      p_tid = self._intern_sema_type(p_sema_t, param_node)
      if idx < len(muts) and bool(muts[idx]):
        p_tid = self._interner.intern(BorrowType(inner=p_tid, mutable=True))
      lambda_val_param_tids.append(p_tid)
      coro_fb.add_param(
        param_node.name, p_tid, mutable=False, span=self._span(param_node)
      )
    if isinstance(node.body, BlockNode):
      self._lower_block_stmts(coro_fb, node.body.statements)
    else:
      self._lower_expr(coro_fb, node.body)
    if not coro_fb.is_terminated():
      coro_fb.emit_end_locals_for_scopes(0)
      coro_fb.terminate(ReturnTerm())
    self._func_entries[coro_fid].prebuilt_fn = coro_fb.build()
    return coro_fid, lambda_val_param_tids

  def _build_coro_lambda_trampoline(
    self,
    cid: int,
    node: LambdaNode,
    sema_t: SemaFunctionType,
    fn_mir_t: FunctionType,
    env_def_id: TypeDefId,
    env_param_tid: TypeId,
    coro_fid: FuncId,
    capture_count: int,
    lambda_val_param_tids: list[TypeId],
    span: MirSpan,
  ) -> FuncId:
    """Builds the `ClosureFunc` trampoline unpacking `__env` into `coro_fid`."""
    closure_name = f"__closure_{cid}"
    closure_fid = self._register_synth_func_slot(closure_name, sema_t, span)
    closure_fb = _FunctionBuilder(
      func_id=closure_fid,
      name=closure_name,
      kind=ClosureFunc(env_def=env_def_id),
      return_type=fn_mir_t.return_type,
      span=span,
    )
    closure_fb.add_param("__env", env_param_tid, mutable=False, span=span)
    param_lids = [
      closure_fb.add_param(
        pnode.name, ptid, mutable=False, span=self._span(pnode)
      )
      for pnode, ptid in zip(node.parameters, fn_mir_t.params, strict=False)
    ]
    call_args: list[Operand] = [
      CopyOperand(Lvalue(local=1, projections=(DerefProj(), FieldProj(idx))))
      for idx in range(capture_count)
    ]
    for plid, clo_ptid, coro_ptid in zip(
      param_lids, fn_mir_t.params, lambda_val_param_tids, strict=False
    ):
      clo_is_borrow = isinstance(self._interner.get(clo_ptid), BorrowType)
      coro_is_borrow = isinstance(self._interner.get(coro_ptid), BorrowType)
      if clo_is_borrow and not coro_is_borrow:
        deref_lv = Lvalue(local=plid, projections=(DerefProj(),))
        call_args.append(CopyOperand(deref_lv))
      else:
        call_args.append(CopyOperand(Lvalue(local=plid)))
    ret_bb = closure_fb.new_block()
    closure_fb.terminate(
      CallTerm(
        callee=DirectCallee(func_id=coro_fid),
        args=tuple(call_args),
        dest=Lvalue(local=0),
        next_block=ret_bb,
        span=span,
      )
    )
    closure_fb.switch_to(ret_bb)
    closure_fb.terminate(ReturnTerm())
    self._func_entries[closure_fid].prebuilt_fn = closure_fb.build()
    return closure_fid

  def _lower_coroutine_lambda(
    self,
    fb: _FunctionBuilder,
    node: LambdaNode,
    sema_t: SemaFunctionType,
    fn_tid: TypeId,
    fn_mir_t: FunctionType,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `(...) -> Coroutine<T> { ... }` via a lifted `CoroutineFunc`."""
    coro_mir_t = self._interner.get(fn_mir_t.return_type)
    assert isinstance(coro_mir_t, CoroutineType)
    captured = self._collect_lambda_captures(fb, node)
    cid = self._closure_counter
    self._closure_counter += 1

    env_fields = tuple(
      FieldDef(name=name, type_id=field_tid)
      for name, field_tid, _, _ in captured
    )
    env_def_id, env_struct_tid, env_param_tid = self._alloc_closure_env_def(
      cid, env_fields, span
    )

    # Lift the coroutine body first, then wrap it in a closure trampoline that
    # unpacks `__env` so coroutine lambdas share the standard fat-closure ABI.
    coro_fid, lambda_val_param_tids = self._build_coro_lambda_body(
      cid,
      node,
      sema_t,
      fn_mir_t.return_type,
      coro_mir_t.yield_type,
      captured,
      span,
    )
    closure_fid = self._build_coro_lambda_trampoline(
      cid,
      node,
      sema_t,
      fn_mir_t,
      env_def_id,
      env_param_tid,
      coro_fid,
      len(captured),
      lambda_val_param_tids,
      span,
    )

    return self._emit_coro_closure_value(
      fb, closure_fid, env_def_id, env_struct_tid, fn_tid, captured, span
    )

  def _emit_coro_closure_value(
    self,
    fb: _FunctionBuilder,
    closure_fid: FuncId,
    env_def_id: TypeDefId,
    env_struct_tid: TypeId,
    fn_tid: TypeId,
    captured: list[tuple[str, TypeId, Operand, bool]],
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Assembles the capture env struct and `MakeClosure` value in *fb*."""
    env_needs_drop = self._type_needs_drop(env_struct_tid)
    env_loc = fb.alloc_local(
      env_struct_tid, mutable=False, needs_drop=env_needs_drop, span=span
    )
    if env_needs_drop:
      fb.start_temp_local(env_loc)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=env_loc),
        rvalue=AggregateRvalue(
          aggregate_kind=StructAggregate(def_id=env_def_id),
          fields=tuple(init_op for _, _, init_op, _ in captured),
        ),
        span=span,
      )
    )
    clo_loc = fb.alloc_local(fn_tid, mutable=False, needs_drop=True, span=span)
    fb.start_temp_local(clo_loc)
    env_op: Operand = (
      MoveOperand(Lvalue(local=env_loc))
      if env_needs_drop
      else CopyOperand(Lvalue(local=env_loc))
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=clo_loc),
        rvalue=MakeClosureRvalue(func_id=closure_fid, env=env_op),
        span=span,
      )
    )
    return MoveOperand(Lvalue(local=clo_loc)), fn_tid
