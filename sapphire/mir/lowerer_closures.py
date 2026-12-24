"""Closures, first-class functions, indirect calls, and array HOF MIR lowering.

Provides `_MirClosuresLoweringMixin` for Phase 5A:

- `LambdaNode` lowering via synthesized `__Env_N` capture structs, lifted
  `ClosureFunc` functions, and `MakeClosureRvalue` (`{ fn_ptr, env_ptr }`).
- First-class named function references wrapped in zero-allocation captureless
  closure trampolines.
- `IndirectCallee` calls on any `FunctionType` value (locals, fields, array/map
  elements, optional callbacks).
- Inline MIR loop lowering for `Array.map`, `Array.filter`, and `Array.reduce`
  (supporting `in_place = true`, `reverse = true`, and fixed `[T; N]`), plus
  `Array.sort(by = ...)` lowering via `@intrinsic(Array.sort_by)`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  CallNode,
  FuncDeclNode,
  LambdaNode,
)
from sapphire.semantics.types import CoroutineType as SemaCoroutineType
from sapphire.semantics.types import FunctionType as SemaFunctionType
from sapphire.semantics.types import Type as SemaType

from .lowerer_collections import _bind_collection_args
from .lowerer_state import (
  MirLoweringError,
  _FuncEntry,
  _FunctionBuilder,
  _TypeInterner,
)
from .schema import (
  AggregateRvalue,
  ArrayType,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BlockId,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  CallTerm,
  ClosureFunc,
  ConstOperand,
  CopyOperand,
  DerefProj,
  DirectCallee,
  FieldDef,
  FieldProj,
  FixedArrayType,
  FuncId,
  FunctionType,
  GotoTerm,
  IndexProj,
  IndirectCallee,
  IntConst,
  Lvalue,
  MakeClosureRvalue,
  MirSpan,
  MirTypeDef,
  MoveOperand,
  Operand,
  ReturnTerm,
  StructAggregate,
  StructDef,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TypeDefId,
  TypeId,
  UnreachableTerm,
  UseRvalue,
  VoidConst,
  VoidType,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


class _MirClosuresLoweringMixin:
  """Lowers lambdas, closure captures, indirect calls, and array HOFs."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _current_module_key: str
    _interner: _TypeInterner
    _type_defs: list[MirTypeDef]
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
    def _param_passed_by_borrow(self, tid: TypeId) -> bool: ...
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
    def _borrow_operand(
      self,
      fb: _FunctionBuilder,
      op: Operand,
      tid: TypeId,
      span: MirSpan,
    ) -> Operand: ...
    def _borrow_expr(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      *,
      mutable: bool,
      span: MirSpan,
      expected_inner_tid: TypeId | None = None,
    ) -> Operand: ...
    def _materialize_arg(
      self,
      fb: _FunctionBuilder,
      arg_expr: ASTNode,
      param_tid: TypeId,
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
    def _lower_optional_bool_flag(
      self,
      fb: _FunctionBuilder,
      bound: dict[str, ASTNode],
      name: str,
      span: MirSpan,
    ) -> tuple[Operand, bool]: ...
    def _lower_coroutine_lambda(
      self,
      fb: _FunctionBuilder,
      node: LambdaNode,
      sema_t: SemaFunctionType,
      fn_tid: TypeId,
      fn_mir_t: FunctionType,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...

  def _intern_function_type(
    self, sema_fn: SemaFunctionType, node: ASTNode | None = None
  ) -> TypeId:
    """Interns a Sapphire `FunctionType` using standard MIR borrow ABI."""
    param_tids: list[TypeId] = []
    muts = sema_fn.param_mutabilities
    for idx, p_sema in enumerate(sema_fn.param_types):
      base_tid = self._intern_sema_type(p_sema, node)
      is_var = idx < len(muts) and bool(muts[idx])
      if is_var:
        param_tids.append(
          self._interner.intern(BorrowType(inner=base_tid, mutable=True))
        )
      elif self._param_passed_by_borrow(base_tid):
        param_tids.append(
          self._interner.intern(BorrowType(inner=base_tid, mutable=False))
        )
      else:
        param_tids.append(base_tid)
    ret_tid = self._intern_sema_type(sema_fn.return_type, node)
    return self._interner.intern(
      FunctionType(params=tuple(param_tids), return_type=ret_tid)
    )

  def _register_synth_func_slot(
    self, name: str, sema_fn: SemaFunctionType, span: MirSpan
  ) -> FuncId:
    """Reserves a `FuncId` in `_func_entries` for a synthesized closure fn."""
    fid = len(self._func_entries)
    _ = span
    dummy_decl = FuncDeclNode(
      name=name,
      parameters=[],
      return_type=None,
      body=None,
    )
    self._func_entries.append(
      _FuncEntry(
        func_id=fid,
        mir_name=name,
        decl=dummy_decl,
        sema_fn=sema_fn,
        module_key=self._current_module_key,
      )
    )
    return fid

  def _alloc_closure_env_def(
    self,
    cid: int,
    fields: tuple[FieldDef, ...],
    span: MirSpan,
  ) -> tuple[TypeDefId, TypeId, TypeId]:
    """Creates `__Env_<cid>` struct def and returns `(def_id, struct, ptr)`."""
    env_def_id: TypeDefId = len(self._type_defs)
    self._type_defs.append(
      MirTypeDef(
        id=env_def_id,
        name=f"__Env_{cid}",
        kind=StructDef(fields=fields),
      )
    )
    env_struct_tid = self._interner.intern(StructType(def_id=env_def_id))
    env_param_tid = self._interner.intern(
      BorrowType(inner=env_struct_tid, mutable=True)
    )
    return env_def_id, env_struct_tid, env_param_tid

  def _emit_make_closure_value(
    self,
    fb: _FunctionBuilder,
    closure_fid: FuncId,
    fn_tid: TypeId,
    env_def_id: TypeDefId,
    env_struct_tid: TypeId,
    init_ops: tuple[Operand, ...],
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Packs *init_ops* into `__Env_N` and constructs a `FunctionType` value."""
    # `env_loc` is immediately moved into `MakeClosureRvalue`, which transfers
    # ownership of all captured fields to `sp_closure_env_alloc`.
    env_loc = fb.alloc_local(
      env_struct_tid, mutable=False, needs_drop=False, span=span
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=env_loc),
        rvalue=AggregateRvalue(
          aggregate_kind=StructAggregate(def_id=env_def_id),
          fields=init_ops,
        ),
        span=span,
      )
    )
    out_loc = fb.alloc_local(fn_tid, mutable=False, needs_drop=True, span=span)
    fb.start_temp_local(out_loc)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=out_loc),
        rvalue=MakeClosureRvalue(
          func_id=closure_fid, env=MoveOperand(Lvalue(local=env_loc))
        ),
        span=span,
      )
    )
    return MoveOperand(Lvalue(local=out_loc)), fn_tid

  def _resolve_captured_outer(
    self,
    outer_fb: _FunctionBuilder,
    name: str,
    is_mutated: bool,
  ) -> tuple[TypeId, Operand, bool] | None:
    """Resolves how outer local/capture *name* is stored in a closure env.

    Returns `(env_field_tid, init_operand, is_borrow_field)` or `None` if *name*
    is not an enclosing local (e.g. module global or function name).
    """
    outer_lid = outer_fb.lookup_local(name)
    if outer_lid is not None:
      outer_tid = outer_fb.locals[outer_lid].type_id
      outer_t = self._interner.get(outer_tid)
      if isinstance(outer_t, BorrowType):
        # Forward existing `borrow`/`borrow var` pointer (e.g. `self` or `var`
        # param) directly into the env without double-indirection.
        return outer_tid, CopyOperand(Lvalue(local=outer_lid)), True
      if is_mutated:
        borrow_tid = self._interner.intern(
          BorrowType(inner=outer_tid, mutable=True)
        )
        return borrow_tid, BorrowVarOperand(Lvalue(local=outer_lid)), True
      return outer_tid, CopyOperand(Lvalue(local=outer_lid)), False

    # Transitive capture: outer function is itself a closure capturing *name*.
    inherited = outer_fb.captured_env_fields.get(name)
    if inherited is None:
      return None
    parent_idx, parent_tid, parent_is_borrow = inherited
    field_lv = Lvalue(
      local=1, projections=(DerefProj(), FieldProj(index=parent_idx))
    )
    if parent_is_borrow:
      return parent_tid, CopyOperand(field_lv), True
    if is_mutated:
      borrow_tid = self._interner.intern(
        BorrowType(inner=parent_tid, mutable=True)
      )
      return borrow_tid, BorrowVarOperand(field_lv), True
    return parent_tid, CopyOperand(field_lv), False

  def _collect_lambda_captures(
    self, outer_fb: _FunctionBuilder, node: LambdaNode
  ) -> list[tuple[str, TypeId, Operand, bool]]:
    """Collects deterministic ordered captures for *node* from *outer_fb*."""
    captures = self._ctx.get_closure_captures(node)
    if captures is None:
      return []
    param_names = {p.name for p in node.parameters}
    candidate_names = sorted(
      (
        captures.read
        | captures.mutated
        | captures.value_reads
        | captures.shared_ref_captures
      )
      - param_names
    )
    resolved: list[tuple[str, TypeId, Operand, bool]] = []
    for name in candidate_names:
      is_mutated = name in captures.mutated
      entry = self._resolve_captured_outer(outer_fb, name, is_mutated)
      if entry is not None:
        field_tid, init_op, is_borrow = entry
        resolved.append((name, field_tid, init_op, is_borrow))
    return resolved

  def _lower_lambda(
    self,
    fb: _FunctionBuilder,
    node: LambdaNode,
    expected_tid: TypeId | None = None,
  ) -> tuple[Operand, TypeId]:
    """Lowers `LambdaNode` into `__Env_N`, `ClosureFunc`, and `MakeClosure`."""
    _ = expected_tid
    span = self._span(node)
    sema_t = self._ctx.get_type(node)
    if not isinstance(sema_t, SemaFunctionType):
      raise self._error("Lambda expression missing resolved FunctionType", node)

    fn_tid = self._intern_function_type(sema_t, node)
    fn_mir_t = self._interner.get(fn_tid)
    assert isinstance(fn_mir_t, FunctionType)
    if isinstance(sema_t.return_type, SemaCoroutineType):
      return self._lower_coroutine_lambda(
        fb, node, sema_t, fn_tid, fn_mir_t, span
      )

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

    closure_name = f"__closure_{cid}"
    closure_fid = self._register_synth_func_slot(closure_name, sema_t, span)
    closure_fb = _FunctionBuilder(
      func_id=closure_fid,
      name=closure_name,
      kind=ClosureFunc(env_def=env_def_id),
      return_type=fn_mir_t.return_type,
      span=span,
    )
    # Local `_1` is always the hidden `borrow var __Env_N` pointer.
    closure_fb.add_param("__env", env_param_tid, mutable=False, span=span)
    for idx, (name, field_tid, _, is_borrow) in enumerate(captured):
      closure_fb.captured_env_fields[name] = (idx, field_tid, is_borrow)
    for param_node, param_tid in zip(
      node.parameters, fn_mir_t.params, strict=False
    ):
      closure_fb.add_param(
        param_node.name,
        param_tid,
        mutable=False,
        span=self._span(param_node),
      )

    self._lower_closure_body(closure_fb, node, fn_mir_t.return_type, span)
    self._func_entries[closure_fid].prebuilt_fn = closure_fb.build()

    init_ops = tuple(init_op for _, _, init_op, _ in captured)
    return self._emit_make_closure_value(
      fb, closure_fid, fn_tid, env_def_id, env_struct_tid, init_ops, span
    )

  def _lower_closure_body(
    self,
    closure_fb: _FunctionBuilder,
    node: LambdaNode,
    ret_tid: TypeId,
    span: MirSpan,
  ) -> None:
    """Lowers an expression- or block-body lambda into *closure_fb*."""
    if isinstance(node.body, BlockNode):
      self._lower_block_stmts(closure_fb, node.body.statements)
      if not closure_fb.is_terminated():
        if isinstance(self._interner.get(ret_tid), VoidType):
          closure_fb.emit_end_locals_for_scopes(0)
          closure_fb.terminate(ReturnTerm())
        else:
          closure_fb.terminate(UnreachableTerm())
      return

    with closure_fb.temp_scope():
      val_op, val_tid = self._lower_expr(
        closure_fb, node.body, expected_tid=ret_tid
      )
      if not isinstance(self._interner.get(ret_tid), VoidType):
        val_op, _ = self._coerce_operand(
          closure_fb, val_op, val_tid, ret_tid, span
        )
        closure_fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=0), rvalue=UseRvalue(val_op), span=span
          )
        )
    closure_fb.emit_end_locals_for_scopes(0)
    closure_fb.terminate(ReturnTerm())

  def _lower_func_ref_value(
    self,
    fb: _FunctionBuilder,
    entry: _FuncEntry,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Wraps a named module function into a zero-alloc captureless closure."""
    fn_tid = self._intern_function_type(entry.sema_fn, entry.decl)
    fn_mir_t = self._interner.get(fn_tid)
    assert isinstance(fn_mir_t, FunctionType)

    cid = self._closure_counter
    self._closure_counter += 1
    env_def_id, env_struct_tid, env_param_tid = self._alloc_closure_env_def(
      cid, (), span
    )

    tramp_name = f"__fnref_{cid}_{entry.mir_name}"
    tramp_fid = self._register_synth_func_slot(tramp_name, entry.sema_fn, span)
    tramp_fb = _FunctionBuilder(
      func_id=tramp_fid,
      name=tramp_name,
      kind=ClosureFunc(env_def=env_def_id),
      return_type=fn_mir_t.return_type,
      span=span,
    )
    tramp_fb.add_param("__env", env_param_tid, mutable=False, span=span)
    fwd_args: list[Operand] = []
    for idx, p_tid in enumerate(fn_mir_t.params):
      plid = tramp_fb.add_param(f"_p{idx}", p_tid, mutable=False, span=span)
      fwd_args.append(CopyOperand(Lvalue(local=plid)))

    ret_bb = tramp_fb.new_block()
    tramp_fb.terminate(
      CallTerm(
        callee=DirectCallee(func_id=entry.func_id),
        args=tuple(fwd_args),
        dest=Lvalue(local=0),
        next_block=ret_bb,
        span=span,
      )
    )
    tramp_fb.switch_to(ret_bb)
    tramp_fb.terminate(ReturnTerm())
    self._func_entries[tramp_fid].prebuilt_fn = tramp_fb.build()

    return self._emit_make_closure_value(
      fb, tramp_fid, fn_tid, env_def_id, env_struct_tid, (), span
    )

  def _lower_indirect_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers an indirect call `callee(args...)` on any `FunctionType` value."""
    callee_op, callee_tid = self._lower_expr(fb, call.callee)
    callee_t = self._interner.get(callee_tid)
    if not isinstance(callee_t, FunctionType):
      raise self._error(
        f"Expected FunctionType callee for indirect call, got '{callee_t}'",
        call,
      )
    # Borrow the closure value without retaining so invoking it incurs zero
    # RC churn and never leaks; rvalue callees drop when `temp_scope` exits.
    callee_b = self._borrow_operand(fb, callee_op, callee_tid, span)

    lowered_args: list[Operand] = []
    for arg_node, param_tid in zip(
      call.arguments, callee_t.params, strict=False
    ):
      param_t = self._interner.get(param_tid)
      if isinstance(param_t, BorrowType):
        lowered_args.append(
          self._borrow_expr(
            fb,
            arg_node.expr,
            mutable=param_t.mutable,
            span=span,
            expected_inner_tid=param_t.inner,
          )
        )
      else:
        lowered_args.append(
          self._materialize_arg(fb, arg_node.expr, param_tid, span)
        )

    return self._emit_indirect_call(
      fb, callee_b, tuple(lowered_args), callee_t.return_type, dest_lvalue, span
    )

  def _emit_indirect_call(
    self,
    fb: _FunctionBuilder,
    callee_b: Operand,
    args: tuple[Operand, ...],
    ret_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Emits a `CallTerm(IndirectCallee(...))` and advances to `next_bb`."""
    next_bb = fb.new_block()
    if isinstance(self._interner.get(ret_tid), VoidType):
      tmp = fb.alloc_local(ret_tid, mutable=False, span=span)
      fb.terminate(
        CallTerm(
          callee=IndirectCallee(operand=callee_b),
          args=args,
          dest=Lvalue(local=tmp),
          next_block=next_bb,
          span=span,
        )
      )
      fb.switch_to(next_bb)
      return ConstOperand(VoidConst(), ret_tid), ret_tid

    needs_drop = self._type_needs_drop(ret_tid)
    if dest_lvalue is not None:
      dest = dest_lvalue
    else:
      tmp = fb.alloc_local(
        ret_tid, mutable=True, needs_drop=needs_drop, span=span
      )
      if needs_drop:
        fb.start_temp_local(tmp)
      dest = Lvalue(local=tmp)
    out_op: Operand = MoveOperand(dest) if needs_drop else CopyOperand(dest)

    fb.terminate(
      CallTerm(
        callee=IndirectCallee(operand=callee_b),
        args=args,
        dest=dest,
        next_block=next_bb,
        span=span,
      )
    )
    fb.switch_to(next_bb)
    return out_op, ret_tid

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
    """Initializes an index loop and emits its header check block.

    Returns `(idx_loc, head_bb, body_bb, exit_bb)` with *fb* positioned in
    `body_bb`.
    """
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

    head_bb = fb.new_block()
    body_bb = fb.new_block()
    exit_bb = fb.new_block()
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
    _, is_in_place = self._lower_optional_bool_flag(fb, bound, "in_place", span)

    out_elem_tid = fn_t.return_type
    out_arr_tid = self._interner.intern(ArrayType(elem=out_elem_tid))
    ret_tid = self._intern_sema_type(self._ctx.get_type(call), call)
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
    _, is_in_place = self._lower_optional_bool_flag(fb, bound, "in_place", span)

    elem_tid = recv_t.elem
    out_arr_tid = self._interner.intern(ArrayType(elem=elem_tid))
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
    if is_in_place:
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
    return MoveOperand(Lvalue(local=out_loc)), out_arr_tid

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
    keep_bb = fb.new_block()
    step_bb = fb.new_block()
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
    fn_op, fn_tid = self._lower_expr(fb, bound["fn"])
    fn_t = self._interner.get(fn_tid)
    assert isinstance(fn_t, FunctionType)
    fn_b = self._borrow_operand(fb, fn_op, fn_tid, span)

    acc_tid = fn_t.return_type
    init_op, init_tid = self._lower_expr(
      fb, bound["initial"], expected_tid=acc_tid
    )
    init_op, _ = self._coerce_operand(fb, init_op, init_tid, acc_tid, span)
    _, is_rev = self._lower_optional_bool_flag(fb, bound, "reverse", span)

    len_op = self._emit_array_len(fb, recv_lv, recv_t, span)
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

    idx_loc, head_bb, _, exit_bb = self._emit_index_loop_header(
      fb, len_op, reverse=is_rev, span=span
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
    self._emit_index_loop_step(fb, idx_loc, head_bb, reverse=is_rev, span=span)

    fb.switch_to(exit_bb)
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
    ip_op, is_in_place = self._lower_optional_bool_flag(
      fb, bound, "in_place", span
    )
    recv_arg: Operand = (
      BorrowVarOperand(recv_lv) if is_in_place else BorrowOperand(recv_lv)
    )
    return self._emit_intrinsic_call(
      fb,
      "Array.sort_by",
      (recv_arg, fn_b, rev_op, ip_op),
      ret_tid,
      dest_lvalue,
      span,
    )
