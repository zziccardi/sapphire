"""Expression and call lowering mixin for Sapphire AST-to-MIR lowering."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ASTNode,
  BinaryOpNode,
  CallNode,
  CastExprNode,
  FuncDeclNode,
  IdentifierNode,
  LiteralNode,
  MatchExprNode,
  MemberAccessNode,
  TernaryExprNode,
  UnaryOpNode,
)

from .lowerer_state import MirLoweringError, _FunctionBuilder, _TypeInterner
from .schema import (
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BoolConst,
  CallTerm,
  CastRvalue,
  ConstOperand,
  CopyOperand,
  DirectCallee,
  EnumType,
  EnumVariantConst,
  FloatConst,
  FloatType,
  FuncId,
  GlobalId,
  GotoTerm,
  IntConst,
  Lvalue,
  MirSpan,
  Operand,
  PanicTerm,
  SwitchTarget,
  SwitchTerm,
  TypeDefId,
  TypeId,
  UnaryOpRvalue,
  UnOp,
  UseRvalue,
  VoidConst,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext
  from sapphire.semantics.types import FunctionType as SemaFunctionType
  from sapphire.semantics.types import Type as SemaType

_BINOP_MAP: dict[str, BinOp] = {
  "+": BinOp.ADD,
  "-": BinOp.SUB,
  "*": BinOp.MUL,
  "/": BinOp.DIV,
  "%": BinOp.REM,
  "==": BinOp.EQ,
  "!=": BinOp.NE,
  "<": BinOp.LT,
  "<=": BinOp.LE,
  ">": BinOp.GT,
  ">=": BinOp.GE,
}

_CMP_BINOPS: frozenset[BinOp] = frozenset(
  {BinOp.EQ, BinOp.NE, BinOp.LT, BinOp.LE, BinOp.GT, BinOp.GE}
)


class _MirExprLoweringMixin:
  """Lowers Sapphire scalar, enum, ternary, and direct-call expressions."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _interner: _TypeInterner
    _enum_defs: dict[str, tuple[TypeDefId, dict[str, int]]]
    _global_by_name: dict[str, tuple[GlobalId, TypeId, bool]]
    _func_by_name: dict[str, tuple[FuncId, FuncDeclNode, SemaFunctionType]]

    def _span(self, node: ASTNode | None) -> MirSpan: ...
    def _error(
      self, message: str, node: ASTNode | None = None
    ) -> MirLoweringError: ...
    def _intern_sema_type(
      self, sema_type: SemaType | None, node: ASTNode | None = None
    ) -> TypeId: ...
    def _coerce_operand(
      self,
      fb: _FunctionBuilder,
      op: Operand,
      actual_tid: TypeId,
      expected_tid: TypeId | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_match(
      self,
      fb: _FunctionBuilder,
      node: MatchExprNode,
      *,
      dest_lvalues: list[Lvalue] | None,
      dest_type_ids: list[TypeId] | None,
    ) -> None: ...

  def _lower_literal_expr(self, expr: LiteralNode) -> tuple[Operand, TypeId]:
    if expr.lit_type == "int":
      int_id = self._interner.int_id
      return ConstOperand(IntConst(int(expr.value)), int_id), int_id
    if expr.lit_type == "float":
      float_id = self._interner.float_id
      return ConstOperand(FloatConst(float(expr.value)), float_id), float_id
    if expr.lit_type == "bool":
      bool_id = self._interner.bool_id
      return ConstOperand(BoolConst(bool(expr.value)), bool_id), bool_id
    raise self._error(
      f"Literal type '{expr.lit_type}' is not supported in Phase 1", expr
    )

  def _lower_identifier_expr(
    self, fb: _FunctionBuilder, expr: IdentifierNode
  ) -> tuple[Operand, TypeId]:
    lid = fb.lookup_local(expr.name)
    if lid is not None:
      return CopyOperand(Lvalue(local=lid)), fb.locals[lid].type_id
    glob = self._global_by_name.get(expr.name)
    if glob is not None:
      return CopyOperand(Lvalue(local=0, global_id=glob[0])), glob[1]
    raise self._error(f"Unknown identifier '{expr.name}'", expr)

  def _lower_unary_expr(
    self, fb: _FunctionBuilder, expr: UnaryOpNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    inner_op, inner_tid = self._lower_expr(fb, expr.expr)
    if expr.op == "+":
      return inner_op, inner_tid
    if expr.op == "-":
      tmp = fb.alloc_local(inner_tid, mutable=False, span=span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=tmp),
          rvalue=UnaryOpRvalue(op=UnOp.NEG, operand=inner_op),
          span=span,
        )
      )
      return CopyOperand(Lvalue(local=tmp)), inner_tid
    if expr.op == "!":
      bool_id = self._interner.bool_id
      tmp = fb.alloc_local(bool_id, mutable=False, span=span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=tmp),
          rvalue=UnaryOpRvalue(op=UnOp.NOT, operand=inner_op),
          span=span,
        )
      )
      return CopyOperand(Lvalue(local=tmp)), bool_id
    raise self._error(
      f"Unary operator '{expr.op}' is not supported in Phase 1", expr
    )

  def _lower_cast_expr(
    self, fb: _FunctionBuilder, expr: CastExprNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    target_tid = self._intern_sema_type(self._ctx.get_type(expr), expr)
    src_op, src_tid = self._lower_expr(fb, expr.expr)
    if src_tid == target_tid:
      return src_op, target_tid
    tmp = fb.alloc_local(target_tid, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=tmp),
        rvalue=CastRvalue(operand=src_op, target_type=target_tid),
        span=span,
      )
    )
    return CopyOperand(Lvalue(local=tmp)), target_tid

  def _lower_member_access_expr(
    self, expr: MemberAccessNode
  ) -> tuple[Operand, TypeId]:
    if isinstance(expr.receiver, IdentifierNode):
      enum_entry = self._enum_defs.get(expr.receiver.name)
      if enum_entry is not None and expr.member in enum_entry[1]:
        enum_tid = self._interner.intern(EnumType(def_id=enum_entry[0]))
        return (
          ConstOperand(
            EnumVariantConst(def_id=enum_entry[0], variant=expr.member),
            enum_tid,
          ),
          enum_tid,
        )
    raise self._error(
      f"Member access '.{expr.member}' is not supported in Phase 1", expr
    )

  def _lower_match_expr(
    self,
    fb: _FunctionBuilder,
    expr: MatchExprNode,
    expected_tid: TypeId | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    res_tid = (
      expected_tid
      if expected_tid is not None
      else self._intern_sema_type(self._ctx.get_type(expr), expr)
    )
    res_loc = fb.alloc_local(res_tid, mutable=True, span=span)
    self._lower_match(
      fb,
      expr,
      dest_lvalues=[Lvalue(local=res_loc)],
      dest_type_ids=[res_tid],
    )
    return CopyOperand(Lvalue(local=res_loc)), res_tid

  def _lower_expr(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    *,
    expected_tid: TypeId | None = None,
  ) -> tuple[Operand, TypeId]:
    span = self._span(expr)
    match expr:
      case LiteralNode():
        return self._lower_literal_expr(expr)
      case IdentifierNode():
        return self._lower_identifier_expr(fb, expr)
      case UnaryOpNode():
        return self._lower_unary_expr(fb, expr, span)
      case BinaryOpNode():
        return self._lower_binary_op(fb, expr)
      case TernaryExprNode():
        return self._lower_ternary(fb, expr, expected_tid=expected_tid)
      case CastExprNode():
        return self._lower_cast_expr(fb, expr, span)
      case MemberAccessNode():
        return self._lower_member_access_expr(expr)
      case CallNode():
        return self._lower_call(fb, expr, dest_lvalue=None)
      case MatchExprNode():
        return self._lower_match_expr(fb, expr, expected_tid, span)
      case _:
        raise self._error(
          f"Expression '{type(expr).__name__}' is not supported in Phase 1",
          expr,
        )

  def _lower_short_circuit_op(
    self, fb: _FunctionBuilder, expr: BinaryOpNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    bool_id = self._interner.bool_id
    res_loc = fb.alloc_local(bool_id, mutable=True, span=span)
    lhs_op, _ = self._lower_expr(fb, expr.left, expected_tid=bool_id)
    rhs_bb = fb.new_block()
    short_bb = fb.new_block()
    merge_bb = fb.new_block()

    if expr.op == "&&":
      true_target, false_target, short_val = rhs_bb, short_bb, False
    else:
      true_target, false_target, short_val = short_bb, rhs_bb, True

    fb.terminate(
      SwitchTerm(
        value=lhs_op,
        targets=(SwitchTarget(value=1, target=true_target),),
        otherwise=false_target,
      )
    )
    fb.switch_to(short_bb)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=UseRvalue(ConstOperand(BoolConst(short_val), bool_id)),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(rhs_bb)
    rhs_op, _ = self._lower_expr(fb, expr.right, expected_tid=bool_id)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(rhs_op), span=span
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    return CopyOperand(Lvalue(local=res_loc)), bool_id

  def _lower_binary_op(
    self, fb: _FunctionBuilder, expr: BinaryOpNode
  ) -> tuple[Operand, TypeId]:
    span = self._span(expr)
    if expr.op in ("&&", "||"):
      return self._lower_short_circuit_op(fb, expr, span)

    bin_op = _BINOP_MAP.get(expr.op)
    if bin_op is None:
      raise self._error(
        f"Binary operator '{expr.op}' is not supported in Phase 1", expr
      )

    lhs_op, lhs_tid = self._lower_expr(fb, expr.left)
    rhs_op, rhs_tid = self._lower_expr(fb, expr.right)
    lhs_t = self._interner.get(lhs_tid)
    rhs_t = self._interner.get(rhs_tid)

    operand_tid = lhs_tid
    if isinstance(lhs_t, FloatType) or isinstance(rhs_t, FloatType):
      operand_tid = self._interner.float_id
      lhs_op, lhs_tid = self._coerce_operand(
        fb, lhs_op, lhs_tid, operand_tid, span
      )
      rhs_op, rhs_tid = self._coerce_operand(
        fb, rhs_op, rhs_tid, operand_tid, span
      )

    res_tid = self._interner.bool_id if bin_op in _CMP_BINOPS else operand_tid
    tmp = fb.alloc_local(res_tid, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=tmp),
        rvalue=BinaryOpRvalue(op=bin_op, lhs=lhs_op, rhs=rhs_op),
        span=span,
      )
    )
    return CopyOperand(Lvalue(local=tmp)), res_tid

  def _lower_ternary(
    self,
    fb: _FunctionBuilder,
    expr: TernaryExprNode,
    *,
    expected_tid: TypeId | None,
  ) -> tuple[Operand, TypeId]:
    span = self._span(expr)
    res_sema = self._ctx.get_type(expr)
    res_tid = (
      expected_tid
      if expected_tid is not None
      else self._intern_sema_type(res_sema, expr)
    )
    res_loc = fb.alloc_local(res_tid, mutable=True, span=span)

    cond_op, _ = self._lower_expr(
      fb, expr.condition, expected_tid=self._interner.bool_id
    )
    true_bb = fb.new_block()
    false_bb = fb.new_block()
    merge_bb = fb.new_block()

    fb.terminate(
      SwitchTerm(
        value=cond_op,
        targets=(SwitchTarget(value=1, target=true_bb),),
        otherwise=false_bb,
      )
    )

    for arm_bb, arm_expr in (
      (true_bb, expr.true_expr),
      (false_bb, expr.false_expr),
    ):
      fb.switch_to(arm_bb)
      arm_op, arm_tid = self._lower_expr(fb, arm_expr, expected_tid=res_tid)
      arm_op, _ = self._coerce_operand(fb, arm_op, arm_tid, res_tid, span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(arm_op), span=span
        )
      )
      fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    return CopyOperand(Lvalue(local=res_loc)), res_tid

  def _lower_assert(
    self, fb: _FunctionBuilder, call: CallNode
  ) -> tuple[Operand, TypeId]:
    span = self._span(call)
    msg = "assertion failed"
    if len(call.arguments) >= 2:
      msg_expr = call.arguments[1].expr
      if isinstance(msg_expr, LiteralNode) and msg_expr.lit_type == "string":
        msg = str(msg_expr.value)
    cond_expr = call.arguments[0].expr
    void_const = ConstOperand(VoidConst(), self._interner.void_id)
    if isinstance(cond_expr, LiteralNode) and cond_expr.lit_type == "bool":
      if not cond_expr.value:
        fb.terminate(PanicTerm(message=msg, span=span))
      return void_const, self._interner.void_id

    cond_op, _ = self._lower_expr(
      fb, cond_expr, expected_tid=self._interner.bool_id
    )
    ok_bb = fb.new_block()
    fail_bb = fb.new_block()
    fb.terminate(
      SwitchTerm(
        value=cond_op,
        targets=(SwitchTarget(value=1, target=ok_bb),),
        otherwise=fail_bb,
      )
    )
    fb.switch_to(fail_bb)
    fb.terminate(PanicTerm(message=msg, span=span))
    fb.switch_to(ok_bb)
    return void_const, self._interner.void_id

  def _materialize_arg(
    self,
    fb: _FunctionBuilder,
    arg_expr: ASTNode,
    param_tid: TypeId,
    span: MirSpan,
  ) -> Operand:
    op, actual_tid = self._lower_expr(fb, arg_expr, expected_tid=param_tid)
    op, _ = self._coerce_operand(fb, op, actual_tid, param_tid, span)
    # Materialize non-constants into a fresh temporary so subsequent
    # side-effecting arguments cannot mutate a local/global before the call.
    if not isinstance(op, ConstOperand):
      tmp = fb.alloc_local(param_tid, mutable=False, span=span)
      fb.emit(
        AssignStmt(lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span)
      )
      return CopyOperand(Lvalue(local=tmp))
    return op

  def _lower_call_args(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee_name: str,
    fn_decl: FuncDeclNode,
    param_tids: list[TypeId],
    span: MirSpan,
  ) -> tuple[Operand, ...]:
    call_res = self._ctx.get_call(call)
    slot_ops: dict[int, Operand] = {}

    if (
      call_res is not None
      and call_res.resolved_arguments is not None
      and call_res.eval_order_slots
    ):
      for slot in call_res.eval_order_slots:
        arg_expr = call_res.resolved_arguments[slot]
        slot_ops[slot] = self._materialize_arg(
          fb, arg_expr, param_tids[slot], span
        )
    else:
      for idx, arg in enumerate(call.arguments):
        slot_ops[idx] = self._materialize_arg(
          fb, arg.expr, param_tids[idx], span
        )

    # Fill omitted default parameters in declaration order.
    for slot, param_node in enumerate(fn_decl.parameters):
      if slot in slot_ops:
        continue
      if param_node.default_expr is None:
        raise self._error(
          f"Missing argument for parameter '{param_node.name}' in call to "
          f"'{callee_name}'",
          call,
        )
      op, actual_tid = self._lower_expr(
        fb, param_node.default_expr, expected_tid=param_tids[slot]
      )
      op, _ = self._coerce_operand(fb, op, actual_tid, param_tids[slot], span)
      slot_ops[slot] = op

    return tuple(slot_ops[i] for i in range(len(param_tids)))

  def _lower_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    *,
    dest_lvalue: Lvalue | None,
  ) -> tuple[Operand, TypeId]:
    span = self._span(call)
    if not isinstance(call.callee, IdentifierNode):
      raise self._error(
        "Only direct free-function calls and built-in assert() are supported "
        "in Phase 1",
        call,
      )
    callee_name = call.callee.name
    if callee_name == "assert":
      return self._lower_assert(fb, call)

    fn_entry = self._func_by_name.get(callee_name)
    if fn_entry is None:
      raise self._error(
        f"Callee '{callee_name}' is not supported in Phase 1", call
      )
    fid, fn_decl, sema_fn = fn_entry
    param_tids = [
      self._intern_sema_type(pt, fn_decl) for pt in sema_fn.param_types
    ]
    ret_tid = self._intern_sema_type(sema_fn.return_type, fn_decl)
    ordered_args = self._lower_call_args(
      fb, call, callee_name, fn_decl, param_tids, span
    )

    dest = dest_lvalue
    if dest is None:
      dest_loc = fb.alloc_local(ret_tid, mutable=True, span=span)
      dest = Lvalue(local=dest_loc)
    next_bb = fb.new_block()
    fb.terminate(
      CallTerm(
        callee=DirectCallee(func_id=fid),
        args=ordered_args,
        dest=dest,
        next_block=next_bb,
        span=span,
      )
    )
    fb.switch_to(next_bb)
    return CopyOperand(dest), ret_tid
