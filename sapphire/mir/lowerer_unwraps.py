"""MIR lowering for `if let`/`var` binding chains and `guard` clauses.

Extracted from `sapphire/mir/lowerer_optionals.py` to separate unwrap control
flow and scope promotion from optional chaining/coalescing helpers.
"""

from __future__ import annotations

from sapphire.parser.ast import (
  ASTNode,
  GuardStmtNode,
  HeaderBindingNode,
  IfNode,
)

from ._lowerer_host import _MirLowererHost
from .lowerer_state import (
  _FunctionBuilder,
)
from .schema import (
  AssignStmt,
  BlockId,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  CopyOperand,
  EndLocalStmt,
  GotoTerm,
  Lvalue,
  MirSpan,
  MoveOperand,
  Operand,
  OptionalType,
  SwitchTarget,
  SwitchTerm,
  TypeId,
  UnreachableTerm,
  UnwrapOptionalProj,
  UseRvalue,
)


class _MirUnwrapLoweringMixin(_MirLowererHost):
  """Lowers `if let`/`if var` binding headers and `guard` clauses."""

  def _bind_borrowed_unwrap(
    self,
    fb: _FunctionBuilder,
    bname: str,
    inner_tid: TypeId,
    unwrapped_lv: Lvalue,
    *,
    mutable: bool,
    span: MirSpan,
  ) -> None:
    """Binds an unwrapped optional payload as `borrow` or `borrow var`."""
    borrow_tid = self._interner.intern(
      BorrowType(inner=inner_tid, mutable=mutable)
    )
    lid = fb.alloc_local(
      borrow_tid,
      name=bname,
      mutable=False,
      is_borrowed_local=True,
      span=span,
    )
    borrow_op: Operand = (
      BorrowVarOperand(unwrapped_lv) if mutable else BorrowOperand(unwrapped_lv)
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=lid),
        rvalue=UseRvalue(borrow_op),
        span=span,
      )
    )
    fb.bind_local(bname, lid)

  def _bind_opt_borrow_unwrap(
    self,
    fb: _FunctionBuilder,
    bname: str,
    opt_borrow_lv: Lvalue,
    borrow_tid: TypeId,
    fail_bb: BlockId,
    span: MirSpan,
  ) -> None:
    """Unwraps `Optional<borrow var V>` directly into a borrowed local."""
    ok_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_borrow_lv, ok_bb, fail_bb, span)
    fb.switch_to(ok_bb)
    if bname == "_":
      return
    unwrapped_ptr = Lvalue(
      local=opt_borrow_lv.local,
      projections=(*opt_borrow_lv.projections, UnwrapOptionalProj()),
      global_id=opt_borrow_lv.global_id,
    )
    lid = fb.alloc_local(
      borrow_tid,
      name=bname,
      mutable=False,
      is_borrowed_local=True,
      span=span,
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=lid),
        rvalue=UseRvalue(CopyOperand(unwrapped_ptr)),
        span=span,
      )
    )
    fb.bind_local(bname, lid)

  def _lower_non_unwrap_header_binding(
    self,
    fb: _FunctionBuilder,
    binding: HeaderBindingNode,
    span: MirSpan,
  ) -> None:
    """Lowers a plain `let`/`var` binding inside an `if`/`guard` header."""
    bname = binding.let_name
    sema_t = binding.binding_types.get(bname) or self._ctx.get_type(
      binding.expr
    )
    tid = self._intern_sema_type(sema_t, binding)
    with fb.temp_scope():
      op, actual_tid = self._lower_expr(fb, binding.expr, expected_tid=tid)
      op, _ = self._coerce_operand(fb, op, actual_tid, tid, span)
      if bname != "_":
        needs_drop = self._type_needs_drop(tid)
        lid = fb.alloc_local(
          tid,
          name=bname,
          mutable=binding.is_mutable,
          needs_drop=needs_drop,
          span=span,
        )
        if needs_drop:
          fb.start_owned_local(lid)
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=lid), rvalue=UseRvalue(op), span=span
          )
        )
        fb.bind_local(bname, lid)

  def _is_fresh_owned_opt_expr(
    self, fb: _FunctionBuilder, expr: ASTNode, *, prefer_mut: bool
  ) -> bool:
    """Returns True when *expr* produces a fresh owned optional temporary."""
    resolved = (
      self._try_resolve_mut_lvalue(fb, expr)
      if prefer_mut
      else self._try_resolve_lvalue(fb, expr)
    )
    if resolved is None and prefer_mut:
      resolved = self._try_resolve_lvalue(fb, expr)
    return not (
      resolved is not None
      and isinstance(self._interner.get(resolved[1]), OptionalType)
    )

  def _bind_consuming_unwrap(
    self,
    fb: _FunctionBuilder,
    bname: str,
    unwrapped_lv: Lvalue,
    inner_tid: TypeId,
    *,
    mutable: bool,
    span: MirSpan,
  ) -> None:
    """Moves or copies a freshly unwrapped optional payload into an owned local.

    `drop_elaboration` recognizes `MoveOperand` on `[UnwrapOptional]` and marks
    the temporary optional local moved so `EndLocal` never double-drops.
    """
    inner_needs_drop = self._type_needs_drop(inner_tid)
    lid = fb.alloc_local(
      inner_tid,
      name=bname,
      mutable=mutable,
      needs_drop=inner_needs_drop,
      span=span,
    )
    if inner_needs_drop:
      fb.start_owned_local(lid)
    payload_op: Operand = (
      MoveOperand(unwrapped_lv)
      if inner_needs_drop
      else CopyOperand(unwrapped_lv)
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=lid),
        rvalue=UseRvalue(payload_op),
        span=span,
      )
    )
    fb.bind_local(bname, lid)

  def _lower_header_binding(
    self,
    fb: _FunctionBuilder,
    binding: HeaderBindingNode,
    fail_bb: BlockId,
  ) -> None:
    """Lowers one `let`/`var` binding in an `if` or `guard` header."""
    span = self._span(binding)
    bname = binding.let_name
    if not binding.is_unwrap:
      self._lower_non_unwrap_header_binding(fb, binding, span)
      return

    if binding.is_mutable:
      coll_mut = self._try_lower_collection_get_mut_unwrap(
        fb, binding.expr, span
      )
      if coll_mut is not None:
        opt_borrow_lv, _opt_tid, borrow_tid = coll_mut
        self._bind_opt_borrow_unwrap(
          fb, bname, opt_borrow_lv, borrow_tid, fail_bb, span
        )
        return

    is_fresh_owned_opt = self._is_fresh_owned_opt_expr(
      fb, binding.expr, prefer_mut=binding.is_mutable
    )
    opt_lv, _opt_tid, inner_tid = self._materialize_optional_lvalue(
      fb, binding.expr, span, scope_owned=True, prefer_mut=binding.is_mutable
    )
    if isinstance(self._interner.get(inner_tid), BorrowType):
      self._bind_opt_borrow_unwrap(fb, bname, opt_lv, inner_tid, fail_bb, span)
      return

    ok_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_lv, ok_bb, fail_bb, span)

    fb.switch_to(ok_bb)
    if bname == "_":
      return
    unwrapped_lv = Lvalue(
      local=opt_lv.local,
      projections=(*opt_lv.projections, UnwrapOptionalProj()),
      global_id=opt_lv.global_id,
    )
    if is_fresh_owned_opt:
      self._bind_consuming_unwrap(
        fb,
        bname,
        unwrapped_lv,
        inner_tid,
        mutable=binding.is_mutable,
        span=span,
      )
      return
    if binding.is_mutable or self._type_needs_drop(inner_tid):
      # Borrow mutable or RAII/RC optional payloads without taking ownership so
      # exiting the `if`/`guard` scope never double-drops the inner value.
      self._bind_borrowed_unwrap(
        fb,
        bname,
        inner_tid,
        unwrapped_lv,
        mutable=binding.is_mutable,
        span=span,
      )
      return

    lid = fb.alloc_local(inner_tid, name=bname, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=lid),
        rvalue=UseRvalue(CopyOperand(unwrapped_lv)),
        span=span,
      )
    )
    fb.bind_local(bname, lid)

  def _lower_if_with_bindings(self, fb: _FunctionBuilder, stmt: IfNode) -> None:
    """Lowers `if let ...; let ...; cond { ... } else { ... }`."""
    if stmt.then_block is None:
      raise self._error("Malformed 'if' statement", stmt)
    else_bb = fb.new_block() if stmt.else_block is not None else None
    merge_bb = fb.new_block()
    fail_bb = else_bb if else_bb is not None else merge_bb
    header_fail_bb = fb.new_block()
    merge_reached = else_bb is None

    fb.push_scope()
    for binding in stmt.bindings:
      self._lower_header_binding(fb, binding, header_fail_bb)

    if stmt.condition is not None:
      with fb.temp_scope():
        cond_op, _ = self._lower_expr(
          fb, stmt.condition, expected_tid=self._interner.bool_id
        )
      then_bb = fb.new_block()
      fb.terminate(
        SwitchTerm(
          value=cond_op,
          targets=(SwitchTarget(value=1, target=then_bb),),
          otherwise=header_fail_bb,
        )
      )
      fb.switch_to(then_bb)

    header_owned = list(fb.scope_owned[-1])
    self._lower_block(fb, stmt.then_block)
    fb.pop_scope()
    if not fb.is_terminated():
      merge_reached = True
      fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(header_fail_bb)
    for lid in reversed(header_owned):
      fb.emit(EndLocalStmt(local=lid))
    fb.terminate(GotoTerm(target=fail_bb))

    if else_bb is not None and stmt.else_block is not None:
      fb.switch_to(else_bb)
      if isinstance(stmt.else_block, IfNode):
        self._lower_if(fb, stmt.else_block)
      else:
        self._lower_block(fb, stmt.else_block)
      if not fb.is_terminated():
        merge_reached = True
        fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    if not merge_reached:
      fb.terminate(UnreachableTerm())

  def _lower_guard(self, fb: _FunctionBuilder, stmt: GuardStmtNode) -> None:
    """Lowers `guard <clauses> else { ... }` with scope promotion."""
    if stmt.else_block is None:
      raise self._error("Malformed 'guard' statement without else block", stmt)
    else_bb = fb.new_block()
    # Snapshot outer scope names so the diverging `else` block cannot observe
    # bindings introduced by earlier guard clauses (e.g. `guard let x ?= opt`).
    outer_names = dict(fb.scopes[-1])

    for clause in stmt.clauses:
      if clause.binding is not None:
        self._lower_header_binding(fb, clause.binding, else_bb)
      elif clause.condition is not None:
        with fb.temp_scope():
          cond_op, _ = self._lower_expr(
            fb, clause.condition, expected_tid=self._interner.bool_id
          )
        cont_bb = fb.new_block()
        fb.terminate(
          SwitchTerm(
            value=cond_op,
            targets=(SwitchTarget(value=1, target=cont_bb),),
            otherwise=else_bb,
          )
        )
        fb.switch_to(cont_bb)

    # All guard clauses succeeded; preserve promoted bindings in current scope
    # and jump over the diverging else block into the continuation block.
    promoted_names = dict(fb.scopes[-1])
    after_bb = fb.new_block()
    fb.terminate(GotoTerm(target=after_bb))

    fb.switch_to(else_bb)
    fb.scopes[-1] = outer_names
    self._lower_block(fb, stmt.else_block)
    if not fb.is_terminated():
      fb.terminate(UnreachableTerm())

    fb.switch_to(after_bb)
    fb.scopes[-1] = promoted_names
