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
  EllipsisPatternNode,
  ExprStmtNode,
  ForNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  LiteralNode,
  MatchCaseNode,
  MatchExprNode,
  MemberAccessNode,
  ReturnNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)
from sapphire.semantics.types import MultiReturnType as SemaMultiReturnType

from .lowerer_state import (
  MirLoweringError,
  _FunctionBuilder,
  _MatchYieldTarget,
  _TypeInterner,
)
from .schema import (
  AggregateRvalue,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BlockId,
  BoolType,
  ConstOperand,
  CopyOperand,
  EnumDef,
  EnumType,
  FieldProj,
  GotoTerm,
  IntConst,
  IntType,
  LocalId,
  Lvalue,
  MirSpan,
  MirTypeDef,
  MoveOperand,
  MultiReturnAggregate,
  MultiReturnType,
  Operand,
  PanicTerm,
  ReturnTerm,
  StringType,
  SwitchTarget,
  SwitchTerm,
  TypeDefId,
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
  """Lowers Sapphire statements, loops, and `match` control flow to MIR."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _interner: _TypeInterner
    _type_defs: list[MirTypeDef]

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
    def _lower_string_match(
      self,
      fb: _FunctionBuilder,
      node: MatchExprNode,
      subj_op: Operand,
      subj_tid: TypeId,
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
    def _try_resolve_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _is_type_reference_expr(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> bool: ...
    def _lookup_enum_entry(
      self, name: str, defining_module: str | None = None
    ) -> tuple[TypeDefId, dict[str, int]] | None: ...
    def _lower_if_with_bindings(
      self, fb: _FunctionBuilder, stmt: IfNode
    ) -> None: ...
    def _lower_guard(
      self, fb: _FunctionBuilder, stmt: GuardStmtNode
    ) -> None: ...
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

  def _lower_var_decl(self, fb: _FunctionBuilder, decl: VarDeclNode) -> None:
    if (
      len(decl.names) == 1
      and len(decl.exprs) == 1
      and self._is_type_reference_expr(fb, decl.exprs[0])
    ):
      fb.type_aliases.add(decl.names[0])
      return
    span = self._span(decl)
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
        expr = decl.exprs[idx]
        op, actual_tid = self._lower_expr(fb, expr, expected_tid=tid)
        op, _ = self._coerce_operand(fb, op, actual_tid, tid, span)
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
    resolved = self._try_resolve_lvalue(fb, target)
    if resolved is not None:
      return resolved
    raise self._error(
      f"Assignment target '{type(target).__name__}' is not supported "
      "in Phase 2A",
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
          AssignStmt(
            lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span
          )
        )
        op = MoveOperand(Lvalue(local=tmp))
      fb.emit(AssignStmt(lvalue=lv, rvalue=UseRvalue(op), span=span))
      return

    if stmt.op == "+=" and isinstance(
      self._interner.get(target_tid), StringType
    ):
      rhs_op, rhs_tid = self._lower_expr(
        fb, rhs_expr, expected_tid=target_tid
      )
      rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, target_tid, span)
      joined_op, _ = self._emit_string_concat(
        fb, CopyOperand(lv), rhs_op, span
      )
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
      mr_tid = self._interner.intern(MultiReturnType(types=tuple(dest_tids)))
      call_tmp = fb.alloc_local(mr_tid, mutable=True, span=span)
      self._lower_call(fb, expr, dest_lvalue=Lvalue(local=call_tmp))
      for idx, (dest_lv, expected_tid) in enumerate(
        zip(dest_lvalues, dest_tids, strict=True)
      ):
        slot_lv = Lvalue(local=call_tmp, projections=(FieldProj(index=idx),))
        slot_op: Operand = (
          MoveOperand(slot_lv)
          if self._type_needs_drop(expected_tid)
          else CopyOperand(slot_lv)
        )
        op, _ = self._coerce_operand(
          fb, slot_op, dest_tids[idx], expected_tid, span
        )
        fb.emit(AssignStmt(lvalue=dest_lv, rvalue=UseRvalue(op), span=span))
      return
    raise self._error(
      f"Multi-value destructuring of '{type(expr).__name__}' is not supported "
      "in Phase 1",
      expr,
    )

  def _finish_return(self, fb: _FunctionBuilder) -> None:
    """Unwinds all active temp and lexical scopes in LIFO order and returns."""
    if not fb.is_terminated():
      fb.emit_end_locals_for_temps(0)
      fb.emit_end_locals_for_scopes(0)
      fb.terminate(ReturnTerm())

  def _lower_return(self, fb: _FunctionBuilder, stmt: ReturnNode) -> None:
    span = self._span(stmt)
    ret_t = self._interner.get(fb.return_type)
    if not stmt.expressions:
      self._finish_return(fb)
      return

    with fb.temp_scope():
      if isinstance(ret_t, MultiReturnType):
        if len(stmt.expressions) == 1:
          expr = stmt.expressions[0]
          if isinstance(expr, MatchExprNode):
            self._lower_match(
              fb,
              expr,
              dest_lvalues=[Lvalue(local=0)],
              dest_type_ids=[fb.return_type],
            )
          elif isinstance(expr, CallNode):
            self._lower_call(fb, expr, dest_lvalue=Lvalue(local=0))
          else:
            raise self._error("Unsupported multi-return expression", expr)
        else:
          ops: list[Operand] = []
          for expr, slot_tid in zip(stmt.expressions, ret_t.types, strict=True):
            op, actual_tid = self._lower_expr(fb, expr, expected_tid=slot_tid)
            op, _ = self._coerce_operand(fb, op, actual_tid, slot_tid, span)
            ops.append(op)
          fb.emit(
            AssignStmt(
              lvalue=Lvalue(local=0),
              rvalue=AggregateRvalue(
                aggregate_kind=MultiReturnAggregate(),
                fields=tuple(ops),
              ),
              span=span,
            )
          )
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
          op, _ = self._coerce_operand(fb, op, actual_tid, fb.return_type, span)
          fb.emit(
            AssignStmt(lvalue=Lvalue(local=0), rvalue=UseRvalue(op), span=span)
          )
    self._finish_return(fb)

  def _lower_yield(self, fb: _FunctionBuilder, stmt: YieldNode) -> None:
    if not fb.match_stack:
      raise self._error(
        "Coroutine 'yield' is scheduled for Phase 6B; only match-block "
        "'yield' is supported in Phase 1",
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

  def _lower_for(self, fb: _FunctionBuilder, stmt: ForNode) -> None:
    if not (
      isinstance(stmt.iterable, CallNode)
      and isinstance(stmt.iterable.callee, IdentifierNode)
      and stmt.iterable.callee.name == "range"
    ):
      raise self._error(
        "Only 'for ... in range(...)' is supported in Phase 1 "
        "(array/map iteration is scheduled for Phase 4B)",
        stmt,
      )
    span = self._span(stmt)
    int_id = self._interner.int_id

    start_e, stop_e, step_e = self._parse_range_args(stmt.iterable)
    with fb.temp_scope():
      start_op, _ = self._lower_expr(fb, start_e, expected_tid=int_id)
      stop_op, _ = self._lower_expr(fb, stop_e, expected_tid=int_id)
      step_op, _ = self._lower_expr(fb, step_e, expected_tid=int_id)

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

  def _eval_switch_pattern_value(self, pat: ASTNode) -> int:
    if isinstance(pat, LiteralNode):
      if pat.lit_type == "int":
        return int(pat.value)
      if pat.lit_type == "bool":
        return 1 if pat.value else 0
    if isinstance(pat, UnaryOpNode) and pat.op == "-":
      return -self._eval_switch_pattern_value(pat.expr)
    if isinstance(pat, MemberAccessNode):
      recv_t = self._ctx.get_type(pat.receiver)
      enum_entry = None
      if recv_t is not None and hasattr(recv_t, "value_type"):
        enum_entry = self._lookup_enum_entry(
          getattr(recv_t, "name", ""),
          getattr(recv_t, "defining_module", None),
        )
      if enum_entry is not None and pat.member in enum_entry[1]:
        td = self._type_defs[enum_entry[0]]
        if isinstance(td.kind, EnumDef):
          variant = td.kind.variants[enum_entry[1][pat.member]]
          if isinstance(variant.value, IntConst):
            return variant.value.value
    raise self._error(
      f"Match pattern '{type(pat).__name__}' is not supported in Phase 2A", pat
    )

  def _lower_match_arm(
    self,
    fb: _FunctionBuilder,
    case: MatchCaseNode,
    arm_bb: BlockId,
    merge_bb: BlockId,
    yield_target: _MatchYieldTarget | None,
    dest_lvalues: list[Lvalue] | None,
    dest_type_ids: list[TypeId] | None,
  ) -> bool:
    fb.switch_to(arm_bb)
    if isinstance(case.body, BlockNode):
      if yield_target is not None:
        fb.match_stack.append(yield_target)
        self._lower_block(fb, case.body)
        fb.match_stack.pop()
      else:
        self._lower_block(fb, case.body)
    elif dest_lvalues is not None and dest_type_ids is not None:
      if len(dest_lvalues) == 1:
        if isinstance(case.body, MatchExprNode):
          self._lower_match(
            fb,
            case.body,
            dest_lvalues=dest_lvalues,
            dest_type_ids=dest_type_ids,
          )
        else:
          with fb.temp_scope():
            arm_op, arm_tid = self._lower_expr(
              fb, case.body, expected_tid=dest_type_ids[0]
            )
            arm_op, _ = self._coerce_operand(
              fb, arm_op, arm_tid, dest_type_ids[0], self._span(case.body)
            )
            fb.emit(
              AssignStmt(
                lvalue=dest_lvalues[0],
                rvalue=UseRvalue(arm_op),
                span=self._span(case.body),
              )
            )
      else:
        with fb.temp_scope():
          self._lower_multi_expr_into(
            fb, case.body, dest_lvalues, dest_type_ids, self._span(case.body)
          )
    else:
      with fb.temp_scope():
        self._lower_expr(fb, case.body)

    if not fb.is_terminated():
      fb.terminate(GotoTerm(target=merge_bb))
      return True
    return False

  def _lower_string_match_scoped(
    self,
    fb: _FunctionBuilder,
    node: MatchExprNode,
    span: MirSpan,
    *,
    dest_lvalues: list[Lvalue] | None,
    dest_type_ids: list[TypeId] | None,
  ) -> None:
    fb.push_scope()
    with fb.temp_scope():
      subj_op, subj_tid = self._lower_expr(fb, node.subject)
      subj_needs_drop = self._type_needs_drop(subj_tid)
      subj_loc = fb.alloc_local(
        subj_tid, mutable=False, needs_drop=subj_needs_drop, span=span
      )
      if subj_needs_drop:
        fb.start_owned_local(subj_loc)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=subj_loc), rvalue=UseRvalue(subj_op), span=span
        )
      )
    self._lower_string_match(
      fb,
      node,
      CopyOperand(Lvalue(local=subj_loc)),
      subj_tid,
      dest_lvalues=dest_lvalues,
      dest_type_ids=dest_type_ids,
    )
    fb.pop_scope()

  def _lower_match_arms_and_merge(
    self,
    fb: _FunctionBuilder,
    arm_blocks: list[tuple[MatchCaseNode, BlockId]],
    merge_bb: BlockId,
    dest_lvalues: list[Lvalue] | None,
    dest_type_ids: list[TypeId] | None,
  ) -> None:
    yield_target = (
      _MatchYieldTarget(
        dest_lvalues=dest_lvalues,
        dest_type_ids=dest_type_ids,
        merge_bb=merge_bb,
        scope_depth=len(fb.scopes),
        temp_depth=len(fb.temp_scopes),
      )
      if dest_lvalues is not None and dest_type_ids is not None
      else None
    )
    merge_reached = False
    for case, arm_bb in arm_blocks:
      if self._lower_match_arm(
        fb, case, arm_bb, merge_bb, yield_target, dest_lvalues, dest_type_ids
      ):
        merge_reached = True

    if yield_target is not None and yield_target.reached:
      merge_reached = True

    fb.switch_to(merge_bb)
    if not merge_reached:
      fb.terminate(UnreachableTerm())

  def _lower_match(
    self,
    fb: _FunctionBuilder,
    node: MatchExprNode,
    *,
    dest_lvalues: list[Lvalue] | None,
    dest_type_ids: list[TypeId] | None,
  ) -> None:
    span = self._span(node)
    subj_sema = self._ctx.get_type(node.subject)
    subj_preview_tid = (
      self._intern_sema_type(subj_sema, node.subject)
      if subj_sema is not None
      else None
    )
    if subj_preview_tid is not None and self._is_string_like_tid(
      subj_preview_tid
    ):
      self._lower_string_match_scoped(
        fb,
        node,
        span,
        dest_lvalues=dest_lvalues,
        dest_type_ids=dest_type_ids,
      )
      return

    with fb.temp_scope():
      subj_op, subj_tid = self._lower_expr(fb, node.subject)
    subj_t = self._interner.get(subj_tid)
    if not isinstance(subj_t, (IntType, BoolType, EnumType)):
      raise self._error(
        f"Match subject type '{subj_t}' is not supported in Phase 4A",
        node.subject,
      )

    merge_bb = fb.new_block()
    arm_blocks: list[tuple[MatchCaseNode, BlockId]] = []
    targets: list[SwitchTarget] = []
    wildcard_bb: BlockId | None = None

    for case in node.cases:
      arm_bb = fb.new_block()
      arm_blocks.append((case, arm_bb))
      if any(isinstance(p, EllipsisPatternNode) for p in case.patterns):
        if wildcard_bb is None:
          wildcard_bb = arm_bb
      else:
        for pat in case.patterns:
          val = self._eval_switch_pattern_value(pat)
          targets.append(SwitchTarget(value=val, target=arm_bb))

    # Exhaustive matches without `...` terminate fallback with `unreachable;`
    # so LLVM can prove no dead edge escapes; non-exhaustive matches panic.
    fallback_bb = fb.new_block() if wildcard_bb is None else None
    otherwise_bb = fallback_bb if fallback_bb is not None else wildcard_bb
    assert otherwise_bb is not None
    fb.terminate(
      SwitchTerm(value=subj_op, targets=tuple(targets), otherwise=otherwise_bb)
    )
    if fallback_bb is not None:
      fb.switch_to(fallback_bb)
      if self._ctx.is_exhaustive_match(node):
        fb.terminate(UnreachableTerm())
      else:
        fb.terminate(PanicTerm(message="non-exhaustive match", span=span))

    self._lower_match_arms_and_merge(
      fb, arm_blocks, merge_bb, dest_lvalues, dest_type_ids
    )
