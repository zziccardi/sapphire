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
  DerefProj,
  DirectCallee,
  FieldDef,
  FieldProj,
  FixedArrayType,
  FuncId,
  FunctionType,
  IndirectCallee,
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
    ) -> tuple[Operand, bool | None]: ...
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

  def _type_is_unique_ownership(
    self, tid: TypeId, seen: set[TypeId] | None = None
  ) -> bool:
    """Returns True if copying *tid* bitwise would alias a unique resource."""
    from .schema import (
      ArenaType,
      CoroutineType,
      DynamicTraitType,
      OptionalType,
      RefType,
      TraitUnionType,
    )

    if seen is None:
      seen = set()
    if tid in seen:
      return False
    seen.add(tid)
    mir_t = self._interner.get(tid)
    if isinstance(
      mir_t,
      (RefType, ArenaType, CoroutineType, TraitUnionType, DynamicTraitType),
    ):
      return True
    if isinstance(mir_t, OptionalType):
      return self._type_is_unique_ownership(mir_t.inner, seen)
    if isinstance(mir_t, FixedArrayType):
      return self._type_is_unique_ownership(mir_t.elem, seen)
    if isinstance(mir_t, StructType):
      td = self._type_defs[mir_t.def_id]
      if isinstance(td.kind, StructDef):
        if td.kind.destructor is not None:
          return True
        return any(
          self._type_is_unique_ownership(f.type_id, seen)
          for f in td.kind.fields
        )
    return False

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
      if self._type_is_unique_ownership(outer_tid):
        # Borrow unique-ownership locals immutably instead of shallow-copying
        # into an owning env field (BorrowChecker guarantees non-escape).
        borrow_tid = self._interner.intern(
          BorrowType(inner=outer_tid, mutable=False)
        )
        return borrow_tid, BorrowOperand(Lvalue(local=outer_lid)), True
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
    if self._type_is_unique_ownership(parent_tid):
      borrow_tid = self._interner.intern(
        BorrowType(inner=parent_tid, mutable=False)
      )
      return borrow_tid, BorrowOperand(field_lv), True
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
      p_mir_t = self._interner.get(p_tid)
      if (
        entry.is_coroutine
        and isinstance(p_mir_t, BorrowType)
        and not p_mir_t.mutable
      ):
        deref_lv = Lvalue(local=plid, projections=(DerefProj(),))
        fwd_args.append(CopyOperand(deref_lv))
      else:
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
