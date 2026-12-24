"""Statement and control-flow lowering mixin for Sapphire MIR lowering."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BlockNode,
  BreakNode,
  CallNode,
  ContinueNode,
  ExprStmtNode,
  ForNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LiteralNode,
  MatchExprNode,
  MemberAccessNode,
  ReturnNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)
from sapphire.semantics.types import MultiReturnType as SemaMultiReturnType

from .lowerer_state import (
  MirLoweringError,
  _FunctionBuilder,
  _TypeInterner,
)
from .schema import (
  AggregateRvalue,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BlockId,
  BorrowType,
  BorrowVarOperand,
  ConstOperand,
  CopyOperand,
  FieldProj,
  GotoTerm,
  IntConst,
  LocalId,
  Lvalue,
  MirSpan,
  MoveOperand,
  MultiReturnAggregate,
  MultiReturnType,
  Operand,
  PanicTerm,
  ReturnTerm,
  StringType,
  SwitchTarget,
  SwitchTerm,
  TypeId,
  UnreachableTerm,
  UseRvalue,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext
  from sapphire.semantics.types import Type as SemaType

_COMPOUND_OP_MAP: dict[str, BinOp] = {
  "+=": BinOp.ADD,
  "-=": BinOp.SUB,
  "*=": BinOp.MUL,
  "/=": BinOp.DIV,
  "%=": BinOp.REM,
}


class _MirStmtLoweringMixin:
  """Lowers Sapphire statements and loop control flow to MIR."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _interner: _TypeInterner

    def _span(self, node: ASTNode | None) -> MirSpan: ...
    def _error(
      self, message: str, node: ASTNode | None = None
    ) -> MirLoweringError: ...
    def _intern_sema_type(
      self, sema_type: SemaType | None, node: ASTNode | None = None
    ) -> TypeId: ...
    def _intern_type_node(self, type_node: ASTNode) -> TypeId: ...
    def _type_needs_drop(self, tid: TypeId) -> bool: ...
    def _is_string_like_tid(self, tid: TypeId) -> bool: ...
    def _emit_string_concat(
      self,
      fb: _FunctionBuilder,
      lhs_op: Operand,
      rhs_op: Operand,
      span: MirSpan,
      dest_lvalue: Lvalue | None = None,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_match(
      self,
      fb: _FunctionBuilder,
      node: MatchExprNode,
      *,
      dest_lvalues: list[Lvalue] | None,
      dest_type_ids: list[TypeId] | None,
    ) -> None: ...
    def _coerce_operand(
      self,
      fb: _FunctionBuilder,
      op: Operand,
      actual_tid: TypeId,
      expected_tid: TypeId | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _try_resolve_mut_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _try_lower_proto_field_assign(
      self,
      fb: _FunctionBuilder,
      target: MemberAccessNode,
      rhs_expr: ASTNode,
      span: MirSpan,
    ) -> bool: ...
    def _try_lower_index_compound_assign(
      self,
      fb: _FunctionBuilder,
      stmt: AssignmentNode,
      span: MirSpan,
    ) -> bool: ...
    def _try_lower_collection_get_mut_unwrap(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      span: MirSpan,
    ) -> tuple[Lvalue, TypeId, TypeId] | None: ...
    def _lower_index_assign(
      self,
      fb: _FunctionBuilder,
      target: IndexExprNode,
      rhs_expr: ASTNode,
      span: MirSpan,
    ) -> None: ...
    def _lower_for_collection(
      self, fb: _FunctionBuilder, stmt: ForNode
    ) -> None: ...
    def _try_resolve_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _is_type_reference_expr(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> bool: ...
    def _lower_if_with_bindings(
      self, fb: _FunctionBuilder, stmt: IfNode
    ) -> None: ...
    def _lower_guard(
      self, fb: _FunctionBuilder, stmt: GuardStmtNode
    ) -> None: ...
    def _lower_coroutine_yield(
      self, fb: _FunctionBuilder, stmt: YieldNode
    ) -> None: ...
    def _zero_const_for_type(self, tid: TypeId, node: ASTNode) -> Operand: ...
    def _emit_intrinsic_call(
      self,
      fb: _FunctionBuilder,
      intrinsic_name: str,
      args: tuple[Operand, ...],
      ret_tid: TypeId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_expr(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      *,
      expected_tid: TypeId | None = None,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_call(
      self,
      fb: _FunctionBuilder,
      call: CallNode,
      *,
      dest_lvalue: Lvalue | None,
    ) -> tuple[Operand, TypeId]: ...

  def _lower_block(self, fb: _FunctionBuilder, block: BlockNode) -> None:
    fb.push_scope()
    self._lower_block_stmts(fb, block.statements)
    fb.pop_scope()

  def _lower_block_stmts(
    self, fb: _FunctionBuilder, statements: list[Any]
  ) -> None:
    for stmt in statements:
      if fb.is_terminated():
        break
      self._lower_stmt(fb, stmt)

  def _lower_stmt(self, fb: _FunctionBuilder, stmt: ASTNode) -> None:
    match stmt:
      case BlockNode():
        self._lower_block(fb, stmt)
      case VarDeclNode():
        self._lower_var_decl(fb, stmt)
      case AssignmentNode():
        self._lower_assignment(fb, stmt)
      case ExprStmtNode():
        self._lower_expr_stmt(fb, stmt)
      case ReturnNode():
        self._lower_return(fb, stmt)
      case YieldNode():
        self._lower_yield(fb, stmt)
      case IfNode():
        self._lower_if(fb, stmt)
      case GuardStmtNode():
        self._lower_guard(fb, stmt)
      case WhileNode():
        self._lower_while(fb, stmt)
      case ForNode():
        self._lower_for(fb, stmt)
      case BreakNode():
        if not fb.loop_stack:
          raise self._error("'break' outside of loop", stmt)
        _cont_bb, brk_bb, scope_depth, temp_depth = fb.loop_stack[-1]
        fb.emit_end_locals_for_temps(temp_depth)
        fb.emit_end_locals_for_scopes(scope_depth)
        fb.terminate(GotoTerm(target=brk_bb))
      case ContinueNode():
        if not fb.loop_stack:
          raise self._error("'continue' outside of loop", stmt)
        cont_bb, _brk_bb, scope_depth, temp_depth = fb.loop_stack[-1]
        fb.emit_end_locals_for_temps(temp_depth)
        fb.emit_end_locals_for_scopes(scope_depth)
        fb.terminate(GotoTerm(target=cont_bb))
      case MatchExprNode():
        self._lower_match(fb, stmt, dest_lvalues=None, dest_type_ids=None)
      case _:
        raise self._error(
          f"Statement '{type(stmt).__name__}' is not supported in Phase 2", stmt
        )

  def _lower_expr_stmt(self, fb: _FunctionBuilder, stmt: ExprStmtNode) -> None:
    if isinstance(stmt.expr, MatchExprNode):
      self._lower_match(fb, stmt.expr, dest_lvalues=None, dest_type_ids=None)
      return
    with fb.temp_scope():
      self._lower_expr(fb, stmt.expr)

  def _resolve_var_binding_type(
    self, decl: VarDeclNode, idx: int, name: str
  ) -> TypeId:
    if name in decl.binding_types and decl.binding_types[name] is not None:
      return self._intern_sema_type(decl.binding_types[name], decl)
    if idx < len(decl.val_types):
      val_type = decl.val_types[idx]
      if val_type is not None:
        return self._intern_type_node(val_type)
    if len(decl.names) == 1:
      node_t = self._ctx.get_type(decl)
      if node_t is not None:
        return self._intern_sema_type(node_t, decl)
      if decl.exprs:
        expr_t = self._ctx.get_type(decl.exprs[0])
        if expr_t is not None:
          return self._intern_sema_type(expr_t, decl)
    if len(decl.exprs) == 1:
      rhs_t = self._ctx.get_type(decl.exprs[0])
      if isinstance(rhs_t, SemaMultiReturnType) and idx < len(rhs_t.types):
        return self._intern_sema_type(rhs_t.types[idx], decl)
    if idx < len(decl.exprs):
      expr_t = self._ctx.get_type(decl.exprs[idx])
      if expr_t is not None:
        return self._intern_sema_type(expr_t, decl)
    raise self._error(f"Could not resolve type for variable '{name}'", decl)

  def _try_lower_mut_borrowed_var_decl(
    self, fb: _FunctionBuilder, decl: VarDeclNode, span: MirSpan
  ) -> bool:
    """Lowers `var` declarations marked as scoped local borrows in-place."""
    if not (
      decl.is_mutable
      and decl in self._ctx.borrowed_decls
      and len(decl.names) == 1
      and len(decl.exprs) == 1
      and decl.names[0] != "_"
    ):
      return False
    name = decl.names[0]
    expr = decl.exprs[0]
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

  def _lower_var_decl(self, fb: _FunctionBuilder, decl: VarDeclNode) -> None:
    if (
      len(decl.names) == 1
      and len(decl.exprs) == 1
      and self._is_type_reference_expr(fb, decl.exprs[0])
    ):
      fb.type_aliases.add(decl.names[0])
      return
    span = self._span(decl)
    if self._try_lower_mut_borrowed_var_decl(fb, decl, span):
      return
    # Multi-variable destructuring from a single multi-return expression.
    if len(decl.names) > 1 and len(decl.exprs) == 1:
      rhs_expr = decl.exprs[0]
      slot_tids = [
        self._resolve_var_binding_type(decl, i, name)
        for i, name in enumerate(decl.names)
      ]
      dest_lvalues: list[Lvalue] = []
      bound_pairs: list[tuple[str, LocalId]] = []
      with fb.temp_scope():
        for name, tid in zip(decl.names, slot_tids, strict=True):
          needs_drop = self._type_needs_drop(tid)
          lid = fb.alloc_local(
            tid,
            name=None if name == "_" else name,
            mutable=decl.is_mutable,
            needs_drop=needs_drop,
            span=span,
          )
          if needs_drop:
            if name == "_":
              fb.start_temp_local(lid)
            else:
              fb.start_owned_local(lid)
          dest_lvalues.append(Lvalue(local=lid))
          if name != "_":
            bound_pairs.append((name, lid))
        self._lower_multi_expr_into(fb, rhs_expr, dest_lvalues, slot_tids, span)
      for name, lid in bound_pairs:
        fb.bind_local(name, lid)
      return

    # Single or parallel bindings: evaluate all RHS expressions before binding.
    with fb.temp_scope():
      evaluated: list[tuple[str, TypeId, Operand]] = []
      for idx, name in enumerate(decl.names):
        tid = self._resolve_var_binding_type(decl, idx, name)
        if idx < len(decl.exprs):
          expr = decl.exprs[idx]
          op, actual_tid = self._lower_expr(fb, expr, expected_tid=tid)
          op, _ = self._coerce_operand(fb, op, actual_tid, tid, span)
        else:
          op = self._zero_const_for_type(tid, decl)
        evaluated.append((name, tid, op))

      for name, tid, op in evaluated:
        if name == "_":
          continue
        needs_drop = self._type_needs_drop(tid)
        lid = fb.alloc_local(
          tid,
          name=name,
          mutable=decl.is_mutable,
          needs_drop=needs_drop,
          span=span,
        )
        if needs_drop:
          fb.start_owned_local(lid)
        fb.emit(
          AssignStmt(lvalue=Lvalue(local=lid), rvalue=UseRvalue(op), span=span)
        )
        fb.bind_local(name, lid)

  def _resolve_target_lvalue(
    self, fb: _FunctionBuilder, target: ASTNode
  ) -> tuple[Lvalue, TypeId]:
    resolved = self._try_resolve_mut_lvalue(fb, target)
    if resolved is not None:
      return resolved
    raise self._error(
      f"Assignment target '{type(target).__name__}' is not supported "
      "in Phase 4B",
      target,
    )

  def _lower_assignment(
    self, fb: _FunctionBuilder, stmt: AssignmentNode
  ) -> None:
    span = self._span(stmt)
    with fb.temp_scope():
      # Multi-target destructuring from a single multi-return expression.
      if len(stmt.targets) > 1 and len(stmt.exprs) == 1:
        targets_resolved = [
          self._resolve_target_lvalue(fb, t) for t in stmt.targets
        ]
        lvalues = [lv for lv, _ in targets_resolved]
        tids = [tid for _, tid in targets_resolved]
        self._lower_multi_expr_into(fb, stmt.exprs[0], lvalues, tids, span)
        return

      # Parallel multi-target assignment (e.g. `a, b = b, a;`).
      if len(stmt.targets) > 1:
        targets_resolved = [
          self._resolve_target_lvalue(fb, t) for t in stmt.targets
        ]
        temps: list[tuple[Lvalue, LocalId, bool]] = []
        for (lv, tid), expr in zip(targets_resolved, stmt.exprs, strict=True):
          op, actual_tid = self._lower_expr(fb, expr, expected_tid=tid)
          op, _ = self._coerce_operand(fb, op, actual_tid, tid, span)
          needs_drop = self._type_needs_drop(tid)
          tmp = fb.alloc_local(
            tid, mutable=False, needs_drop=needs_drop, span=span
          )
          if needs_drop:
            fb.start_temp_local(tmp)
          fb.emit(
            AssignStmt(
              lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span
            )
          )
          temps.append((lv, tmp, needs_drop))
        for lv, tmp, needs_drop in temps:
          src_op: Operand = (
            MoveOperand(Lvalue(local=tmp))
            if needs_drop
            else CopyOperand(Lvalue(local=tmp))
          )
          fb.emit(AssignStmt(lvalue=lv, rvalue=UseRvalue(src_op), span=span))
        return

      self._lower_single_assignment(fb, stmt, span)

  def _lower_single_assignment(
    self, fb: _FunctionBuilder, stmt: AssignmentNode, span: MirSpan
  ) -> None:
    if stmt.op == "=" and isinstance(stmt.targets[0], IndexExprNode):
      self._lower_index_assign(fb, stmt.targets[0], stmt.exprs[0], span)
      return
    if stmt.op != "=" and self._try_lower_index_compound_assign(fb, stmt, span):
      return
    if (
      stmt.op == "="
      and isinstance(stmt.targets[0], MemberAccessNode)
      and self._try_lower_proto_field_assign(
        fb, stmt.targets[0], stmt.exprs[0], span
      )
    ):
      return
    lv, target_tid = self._resolve_target_lvalue(fb, stmt.targets[0])
    rhs_expr = stmt.exprs[0]
    if stmt.op == "=":
      op, actual_tid = self._lower_expr(fb, rhs_expr, expected_tid=target_tid)
      op, _ = self._coerce_operand(fb, op, actual_tid, target_tid, span)
      # Materialize copied `needs_drop` RHS into a temp so self-assignment
      # (`s = s`) retains before `DropElaborationPass` drops the old value.
      if self._type_needs_drop(target_tid) and isinstance(op, CopyOperand):
        tmp = fb.alloc_local(
          target_tid, mutable=False, needs_drop=True, span=span
        )
        fb.start_temp_local(tmp)
        fb.emit(
          AssignStmt(lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span)
        )
        op = MoveOperand(Lvalue(local=tmp))
      fb.emit(AssignStmt(lvalue=lv, rvalue=UseRvalue(op), span=span))
      return

    if stmt.op == "+=" and isinstance(
      self._interner.get(target_tid), StringType
    ):
      rhs_op, rhs_tid = self._lower_expr(fb, rhs_expr, expected_tid=target_tid)
      rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, target_tid, span)
      joined_op, _ = self._emit_string_concat(fb, CopyOperand(lv), rhs_op, span)
      fb.emit(AssignStmt(lvalue=lv, rvalue=UseRvalue(joined_op), span=span))
      return

    bin_op = _COMPOUND_OP_MAP.get(stmt.op)
    if bin_op is None:
      raise self._error(
        f"Compound assignment operator '{stmt.op}' is not supported "
        "in Phase 4A",
        stmt,
      )
    rhs_op, rhs_tid = self._lower_expr(fb, rhs_expr, expected_tid=target_tid)
    rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, target_tid, span)
    fb.emit(
      AssignStmt(
        lvalue=lv,
        rvalue=BinaryOpRvalue(op=bin_op, lhs=CopyOperand(lv), rhs=rhs_op),
        span=span,
      )
    )

  def _lower_multi_call_slots(
    self,
    fb: _FunctionBuilder,
    expr: CallNode,
    dest_tids: list[TypeId],
    span: MirSpan,
  ) -> list[Operand]:
    """Lowers a multi-return `CallNode` and coerces each slot to *dest_tids*."""
    call_sema = self._ctx.get_type(expr)
    act_mr_tid = (
      self._intern_sema_type(call_sema, expr)
      if call_sema is not None
      else self._interner.intern(MultiReturnType(types=tuple(dest_tids)))
    )
    act_mr_t = self._interner.get(act_mr_tid)
    tids = (
      list(act_mr_t.types)
      if isinstance(act_mr_t, MultiReturnType)
      else dest_tids
    )
    call_tmp = fb.alloc_local(act_mr_tid, mutable=True, span=span)
    self._lower_call(fb, expr, dest_lvalue=Lvalue(local=call_tmp))
    out: list[Operand] = []
    for idx, (act_tid, exp_tid) in enumerate(zip(tids, dest_tids, strict=True)):
      lv = Lvalue(local=call_tmp, projections=(FieldProj(index=idx),))
      op: Operand = (
        MoveOperand(lv) if self._type_needs_drop(act_tid) else CopyOperand(lv)
      )
      out.append(self._coerce_operand(fb, op, act_tid, exp_tid, span)[0])
    return out

  def _lower_multi_expr_into(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    dest_lvalues: list[Lvalue],
    dest_tids: list[TypeId],
    span: MirSpan,
  ) -> None:
    if isinstance(expr, MatchExprNode):
      self._lower_match(
        fb, expr, dest_lvalues=dest_lvalues, dest_type_ids=dest_tids
      )
      return
    if isinstance(expr, CallNode):
      slots = self._lower_multi_call_slots(fb, expr, dest_tids, span)
      for dest_lv, op in zip(dest_lvalues, slots, strict=True):
        fb.emit(AssignStmt(lvalue=dest_lv, rvalue=UseRvalue(op), span=span))
      return
    raise self._error(
      f"Multi-value destructuring of '{type(expr).__name__}' is not supported",
      expr,
    )

  def _finish_return(self, fb: _FunctionBuilder) -> None:
    """Unwinds all active temp and lexical scopes in LIFO order and returns."""
    if not fb.is_terminated():
      fb.emit_end_locals_for_temps(0)
      fb.emit_end_locals_for_scopes(0)
      fb.terminate(ReturnTerm())

  def _rvo_move_operand(self, fb: _FunctionBuilder, op: Operand) -> Operand:
    """Transfers ownership of a returned owned local for RVO drop elision."""
    if (
      isinstance(op, CopyOperand)
      and op.lvalue.global_id is None
      and not op.lvalue.projections
    ):
      decl = fb.locals[op.lvalue.local]
      if decl.needs_drop and not decl.is_borrowed_local:
        return MoveOperand(op.lvalue)
    return op

  def _lower_multi_return(
    self,
    fb: _FunctionBuilder,
    stmt: ReturnNode,
    ret_t: MultiReturnType,
    span: MirSpan,
  ) -> None:
    """Lowers `return expr1, expr2;` or forwarding `return call()`."""
    if len(stmt.expressions) == 1:
      expr = stmt.expressions[0]
      if isinstance(expr, MatchExprNode):
        self._lower_match(
          fb, expr, dest_lvalues=[Lvalue(local=0)],
          dest_type_ids=[fb.return_type],
        )
        return
      if isinstance(expr, CallNode):
        call_sema = self._ctx.get_type(expr)
        act_tid = (
          self._intern_sema_type(call_sema, expr)
          if call_sema is not None
          else fb.return_type
        )
        if act_tid == fb.return_type:
          self._lower_call(fb, expr, dest_lvalue=Lvalue(local=0))
          return
        vals = self._lower_multi_call_slots(fb, expr, list(ret_t.types), span)
        agg = AggregateRvalue(MultiReturnAggregate(), tuple(vals))
        fb.emit(AssignStmt(lvalue=Lvalue(local=0), rvalue=agg, span=span))
        return
      raise self._error("Unsupported multi-return expression", expr)

    # Count direct local refs so `return s, s` keeps CopyOperand (retains).
    lowered = [
      (*self._lower_expr(fb, e, expected_tid=t), t)
      for e, t in zip(stmt.expressions, ret_t.types, strict=True)
    ]
    counts: dict[int, int] = {}
    for op, _, _ in lowered:
      if (
        isinstance(op, CopyOperand)
        and op.lvalue.global_id is None
        and not op.lvalue.projections
      ):
        counts[op.lvalue.local] = counts.get(op.lvalue.local, 0) + 1
    ops: list[Operand] = []
    for op, act_tid, slot_tid in lowered:
      if (
        isinstance(op, CopyOperand)
        and op.lvalue.global_id is None
        and not op.lvalue.projections
        and counts.get(op.lvalue.local, 0) == 1
      ):
        op = self._rvo_move_operand(fb, op)
      ops.append(self._coerce_operand(fb, op, act_tid, slot_tid, span)[0])
    agg = AggregateRvalue(MultiReturnAggregate(), tuple(ops))
    fb.emit(AssignStmt(lvalue=Lvalue(local=0), rvalue=agg, span=span))

  def _lower_return(self, fb: _FunctionBuilder, stmt: ReturnNode) -> None:
    span = self._span(stmt)
    ret_t = self._interner.get(fb.return_type)
    if not stmt.expressions:
      self._finish_return(fb)
      return

    with fb.temp_scope():
      if isinstance(ret_t, MultiReturnType):
        self._lower_multi_return(fb, stmt, ret_t, span)
      else:
        expr = stmt.expressions[0]
        if isinstance(expr, MatchExprNode):
          self._lower_match(
            fb,
            expr,
            dest_lvalues=[Lvalue(local=0)],
            dest_type_ids=[fb.return_type],
          )
        else:
          op, actual_tid = self._lower_expr(
            fb, expr, expected_tid=fb.return_type
          )
          op = self._rvo_move_operand(fb, op)
          op, _ = self._coerce_operand(fb, op, actual_tid, fb.return_type, span)
          fb.emit(
            AssignStmt(lvalue=Lvalue(local=0), rvalue=UseRvalue(op), span=span)
          )
    self._finish_return(fb)

  def _lower_yield(self, fb: _FunctionBuilder, stmt: YieldNode) -> None:
    if not fb.match_stack:
      if fb.coroutine_yield_tid is not None:
        self._lower_coroutine_yield(fb, stmt)
        return
      raise self._error(
        "Coroutine 'yield' is only valid inside a Coroutine function",
        stmt,
      )
    span = self._span(stmt)
    target = fb.match_stack[-1]
    with fb.temp_scope():
      if len(target.dest_lvalues) == 1:
        dest_tid = target.dest_type_ids[0]
        dest_t = self._interner.get(dest_tid)
        if isinstance(dest_t, MultiReturnType) and len(stmt.expressions) > 1:
          ops: list[Operand] = []
          for expr, slot_tid in zip(
            stmt.expressions, dest_t.types, strict=True
          ):
            op, actual_tid = self._lower_expr(fb, expr, expected_tid=slot_tid)
            op, _ = self._coerce_operand(fb, op, actual_tid, slot_tid, span)
            ops.append(op)
          fb.emit(
            AssignStmt(
              lvalue=target.dest_lvalues[0],
              rvalue=AggregateRvalue(
                aggregate_kind=MultiReturnAggregate(),
                fields=tuple(ops),
              ),
              span=span,
            )
          )
        elif len(stmt.expressions) == 1:
          op, actual_tid = self._lower_expr(
            fb, stmt.expressions[0], expected_tid=dest_tid
          )
          op, _ = self._coerce_operand(fb, op, actual_tid, dest_tid, span)
          fb.emit(
            AssignStmt(
              lvalue=target.dest_lvalues[0], rvalue=UseRvalue(op), span=span
            )
          )
        else:
          raise self._error("Unsupported match yield arity", stmt)
      else:
        for expr, lv, tid in zip(
          stmt.expressions,
          target.dest_lvalues,
          target.dest_type_ids,
          strict=True,
        ):
          op, actual_tid = self._lower_expr(fb, expr, expected_tid=tid)
          op, _ = self._coerce_operand(fb, op, actual_tid, tid, span)
          fb.emit(AssignStmt(lvalue=lv, rvalue=UseRvalue(op), span=span))
    fb.emit_end_locals_for_temps(target.temp_depth)
    fb.emit_end_locals_for_scopes(target.scope_depth)
    target.reached = True
    fb.terminate(GotoTerm(target=target.merge_bb))

  def _lower_if(self, fb: _FunctionBuilder, stmt: IfNode) -> None:
    if stmt.bindings:
      self._lower_if_with_bindings(fb, stmt)
      return
    if stmt.condition is None or stmt.then_block is None:
      raise self._error("Malformed 'if' statement", stmt)

    with fb.temp_scope():
      cond_op, _ = self._lower_expr(
        fb, stmt.condition, expected_tid=self._interner.bool_id
      )
    then_bb = fb.new_block()
    else_bb = fb.new_block() if stmt.else_block is not None else None
    merge_bb = fb.new_block()

    fb.terminate(
      SwitchTerm(
        value=cond_op,
        targets=(SwitchTarget(value=1, target=then_bb),),
        otherwise=else_bb if else_bb is not None else merge_bb,
      )
    )

    merge_reached = else_bb is None

    fb.switch_to(then_bb)
    self._lower_block(fb, stmt.then_block)
    if not fb.is_terminated():
      merge_reached = True
      fb.terminate(GotoTerm(target=merge_bb))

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

  def _lower_while(self, fb: _FunctionBuilder, stmt: WhileNode) -> None:
    cond_bb = fb.new_block()
    body_bb = fb.new_block()
    exit_bb = fb.new_block()

    fb.terminate(GotoTerm(target=cond_bb))

    fb.switch_to(cond_bb)
    with fb.temp_scope():
      cond_op, _ = self._lower_expr(
        fb, stmt.condition, expected_tid=self._interner.bool_id
      )
    fb.terminate(
      SwitchTerm(
        value=cond_op,
        targets=(SwitchTarget(value=1, target=body_bb),),
        otherwise=exit_bb,
      )
    )

    fb.switch_to(body_bb)
    fb.loop_stack.append(
      (cond_bb, exit_bb, len(fb.scopes), len(fb.temp_scopes))
    )
    self._lower_block(fb, stmt.block)
    fb.loop_stack.pop()
    if not fb.is_terminated():
      fb.terminate(GotoTerm(target=cond_bb))

    fb.switch_to(exit_bb)

  def _parse_range_args(
    self, call: CallNode
  ) -> tuple[ASTNode, ASTNode, ASTNode]:
    pos: list[ASTNode] = []
    named: dict[str, ASTNode] = {}
    for arg in call.arguments:
      if arg.name is not None:
        named[arg.name] = arg.expr
      else:
        pos.append(arg.expr)

    zero = LiteralNode(0, "int")
    one = LiteralNode(1, "int")
    start_e: ASTNode = zero
    stop_e: ASTNode = zero
    step_e: ASTNode = one

    if len(pos) == 1 and "start" not in named and "stop" not in named:
      stop_e = pos[0]
    elif len(pos) == 1 and "stop" in named:
      start_e = pos[0]
      stop_e = named["stop"]
    elif len(pos) == 2:
      start_e, stop_e = pos[0], pos[1]
    elif len(pos) == 3:
      start_e, stop_e, step_e = pos[0], pos[1], pos[2]
    elif len(pos) == 0:
      start_e = named.get("start", zero)
      stop_e = named["stop"]
    if "start" in named:
      start_e = named["start"]
    if "stop" in named:
      stop_e = named["stop"]
    if "step" in named:
      step_e = named["step"]
    return start_e, stop_e, step_e

  def _emit_range_cmp_block(
    self,
    fb: _FunctionBuilder,
    block: BlockId,
    op: BinOp,
    cur_loc: LocalId,
    stop_loc: LocalId,
    body_bb: BlockId,
    exit_bb: BlockId,
    span: MirSpan,
  ) -> None:
    fb.switch_to(block)
    cond = fb.alloc_local(self._interner.bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=cond),
        rvalue=BinaryOpRvalue(
          op=op,
          lhs=CopyOperand(Lvalue(local=cur_loc)),
          rhs=CopyOperand(Lvalue(local=stop_loc)),
        ),
        span=span,
      )
    )
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=cond)),
        targets=(SwitchTarget(value=1, target=body_bb),),
        otherwise=exit_bb,
      )
    )

  def _emit_range_header(
    self,
    fb: _FunctionBuilder,
    cur_loc: LocalId,
    stop_loc: LocalId,
    step_loc: LocalId,
    body_bb: BlockId,
    exit_bb: BlockId,
    span: MirSpan,
  ) -> BlockId:
    int_id = self._interner.int_id
    bool_id = self._interner.bool_id
    # Guard against step == 0 (fail-fast parity with Python and Lua).
    is_zero = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=is_zero),
        rvalue=BinaryOpRvalue(
          op=BinOp.EQ,
          lhs=CopyOperand(Lvalue(local=step_loc)),
          rhs=ConstOperand(IntConst(0), int_id),
        ),
        span=span,
      )
    )
    zero_panic_bb = fb.new_block()
    check_bb = fb.new_block()
    pos_check_bb = fb.new_block()
    neg_check_bb = fb.new_block()

    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=is_zero)),
        targets=(SwitchTarget(value=1, target=zero_panic_bb),),
        otherwise=check_bb,
      )
    )
    fb.switch_to(zero_panic_bb)
    fb.terminate(
      PanicTerm(message="range() step argument must not be zero", span=span)
    )

    fb.switch_to(check_bb)
    is_pos = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=is_pos),
        rvalue=BinaryOpRvalue(
          op=BinOp.GT,
          lhs=CopyOperand(Lvalue(local=step_loc)),
          rhs=ConstOperand(IntConst(0), int_id),
        ),
        span=span,
      )
    )
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=is_pos)),
        targets=(SwitchTarget(value=1, target=pos_check_bb),),
        otherwise=neg_check_bb,
      )
    )
    self._emit_range_cmp_block(
      fb, pos_check_bb, BinOp.LT, cur_loc, stop_loc, body_bb, exit_bb, span
    )
    self._emit_range_cmp_block(
      fb, neg_check_bb, BinOp.GT, cur_loc, stop_loc, body_bb, exit_bb, span
    )
    return check_bb

  def _lower_range_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers standalone `range(...)` into `@intrinsic(Range.init)`."""
    from .schema import RangeType

    int_id = self._interner.int_id
    rng_tid = self._interner.intern(RangeType())
    start_e, stop_e, step_e = self._parse_range_args(call)
    start_op, _ = self._lower_expr(fb, start_e, expected_tid=int_id)
    stop_op, _ = self._lower_expr(fb, stop_e, expected_tid=int_id)
    step_op, _ = self._lower_expr(fb, step_e, expected_tid=int_id)
    return self._emit_intrinsic_call(
      fb, "Range.init", (start_op, stop_op, step_op), rng_tid, dest_lvalue, span
    )

  def _lower_for_range_bounds(
    self,
    fb: _FunctionBuilder,
    iterable: ASTNode,
    is_direct_range: bool,
    span: MirSpan,
  ) -> tuple[Operand, Operand, Operand]:
    """Lowers `range(...)` or a `Range` value into `(start, stop, step)`."""
    int_id = self._interner.int_id
    with fb.temp_scope():
      if is_direct_range:
        assert isinstance(iterable, CallNode)
        start_e, stop_e, step_e = self._parse_range_args(iterable)
        start_op, _ = self._lower_expr(fb, start_e, expected_tid=int_id)
        stop_op, _ = self._lower_expr(fb, stop_e, expected_tid=int_id)
        step_op, _ = self._lower_expr(fb, step_e, expected_tid=int_id)
        return start_op, stop_op, step_op
      rng_op, rng_tid = self._lower_expr(fb, iterable)
      rng_loc = fb.alloc_local(rng_tid, mutable=False, span=span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=rng_loc), rvalue=UseRvalue(rng_op), span=span
        )
      )
      rng_copy = CopyOperand(Lvalue(local=rng_loc))
      start_op, _ = self._emit_intrinsic_call(
        fb, "Range.start", (rng_copy,), int_id, None, span
      )
      stop_op, _ = self._emit_intrinsic_call(
        fb, "Range.stop", (rng_copy,), int_id, None, span
      )
      step_op, _ = self._emit_intrinsic_call(
        fb, "Range.step", (rng_copy,), int_id, None, span
      )
      return start_op, stop_op, step_op

  def _lower_for(self, fb: _FunctionBuilder, stmt: ForNode) -> None:
    span = self._span(stmt)
    int_id = self._interner.int_id
    is_direct_range = (
      isinstance(stmt.iterable, CallNode)
      and isinstance(stmt.iterable.callee, IdentifierNode)
      and stmt.iterable.callee.name == "range"
    )
    iter_sema = self._ctx.get_type(stmt.iterable)
    from sapphire.semantics.types import RangeType as SemaRangeType

    if not is_direct_range and not isinstance(iter_sema, SemaRangeType):
      self._lower_for_collection(fb, stmt)
      return

    start_op, stop_op, step_op = self._lower_for_range_bounds(
      fb, stmt.iterable, is_direct_range, span
    )

    cur_loc = fb.alloc_local(int_id, mutable=True, span=span)
    stop_loc = fb.alloc_local(int_id, mutable=False, span=span)
    step_loc = fb.alloc_local(int_id, mutable=False, span=span)
    for loc, op in (
      (cur_loc, start_op),
      (stop_loc, stop_op),
      (step_loc, step_op),
    ):
      fb.emit(AssignStmt(Lvalue(local=loc), UseRvalue(op), span=span))

    body_bb = fb.new_block()
    step_bb = fb.new_block()
    exit_bb = fb.new_block()
    check_bb = self._emit_range_header(
      fb, cur_loc, stop_loc, step_loc, body_bb, exit_bb, span
    )

    fb.switch_to(body_bb)
    fb.push_scope()
    if stmt.loop_var != "_":
      var_loc = fb.alloc_local(
        int_id, name=stmt.loop_var, mutable=stmt.is_mutable, span=span
      )
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=var_loc),
          rvalue=UseRvalue(CopyOperand(Lvalue(local=cur_loc))),
          span=span,
        )
      )
      fb.bind_local(stmt.loop_var, var_loc)
    fb.loop_stack.append(
      (step_bb, exit_bb, len(fb.scopes) - 1, len(fb.temp_scopes))
    )
    self._lower_block_stmts(fb, stmt.block.statements)
    fb.loop_stack.pop()
    fb.pop_scope()
    if not fb.is_terminated():
      fb.terminate(GotoTerm(target=step_bb))

    fb.switch_to(step_bb)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=cur_loc),
        rvalue=BinaryOpRvalue(
          op=BinOp.ADD,
          lhs=CopyOperand(Lvalue(local=cur_loc)),
          rhs=CopyOperand(Lvalue(local=step_loc)),
        ),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=check_bb))
    fb.switch_to(exit_bb)
