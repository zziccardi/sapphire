"""Expression and call lowering mixin for Sapphire AST-to-MIR lowering."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ArrayLiteralNode,
  ASTNode,
  BinaryOpNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  IdentifierNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
)

from .lowerer_state import (
  MirLoweringError,
  _FuncEntry,
  _FunctionBuilder,
  _TypeInterner,
)
from .schema import (
  ArrayType,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BoolConst,
  CastRvalue,
  ConstOperand,
  CopyOperand,
  FloatConst,
  FloatType,
  GotoTerm,
  IntConst,
  Lvalue,
  MapType,
  MirSpan,
  MoveOperand,
  NoneConst,
  Operand,
  OptionalType,
  PanicTerm,
  StringConst,
  StringType,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TypeId,
  UnaryOpRvalue,
  UnOp,
  UseRvalue,
  VoidConst,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext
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
  """Lowers Sapphire scalar, enum, struct, optional, and call expressions."""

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
    def _type_needs_drop(self, tid: TypeId) -> bool: ...
    def _is_string_like_tid(self, tid: TypeId) -> bool: ...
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
    def _lower_member_access_2a(
      self, fb: _FunctionBuilder, expr: MemberAccessNode, span: MirSpan
    ) -> tuple[Operand, TypeId]: ...
    def _lower_struct_init(
      self, fb: _FunctionBuilder, expr: StructInitializerNode, span: MirSpan
    ) -> tuple[Operand, TypeId]: ...
    def _lower_copy_expr(
      self, fb: _FunctionBuilder, expr: CopyNode, span: MirSpan
    ) -> tuple[Operand, TypeId]: ...
    def _lower_call_2a(
      self,
      fb: _FunctionBuilder,
      call: CallNode,
      *,
      dest_lvalue: Lvalue | None,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_fstring(
      self, fb: _FunctionBuilder, node: InterpolatedStringNode, span: MirSpan
    ) -> tuple[Operand, TypeId]: ...
    def _lower_array_literal(
      self,
      fb: _FunctionBuilder,
      expr: ArrayLiteralNode,
      expected_tid: TypeId | None,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_map_literal(
      self,
      fb: _FunctionBuilder,
      expr: MapLiteralNode,
      expected_tid: TypeId | None,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_index_expr(
      self, fb: _FunctionBuilder, expr: IndexExprNode
    ) -> tuple[Operand, TypeId]: ...
    def _emit_collection_eq(
      self,
      fb: _FunctionBuilder,
      lhs_op: Operand,
      lhs_tid: TypeId,
      rhs_op: Operand,
      rhs_tid: TypeId,
      *,
      want_eq: bool,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _emit_string_concat(
      self,
      fb: _FunctionBuilder,
      lhs_op: Operand,
      rhs_op: Operand,
      span: MirSpan,
      dest_lvalue: Lvalue | None = None,
    ) -> tuple[Operand, TypeId]: ...
    def _emit_string_eq(
      self,
      fb: _FunctionBuilder,
      lhs_op: Operand,
      lhs_tid: TypeId,
      rhs_op: Operand,
      rhs_tid: TypeId,
      *,
      want_eq: bool,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _emit_string_cmp(
      self,
      fb: _FunctionBuilder,
      bin_op: BinOp,
      lhs_op: Operand,
      lhs_tid: TypeId,
      rhs_op: Operand,
      rhs_tid: TypeId,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_coalesce(
      self,
      fb: _FunctionBuilder,
      expr: BinaryOpNode,
      expected_tid: TypeId | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _is_none_literal(self, node: ASTNode) -> bool: ...
    def _is_optional_sema_type(self, sema_t: SemaType | None) -> bool: ...
    def _lower_optional_eq(
      self, fb: _FunctionBuilder, expr: BinaryOpNode, span: MirSpan
    ) -> tuple[Operand, TypeId]: ...
    def _lower_match(
      self,
      fb: _FunctionBuilder,
      node: MatchExprNode,
      *,
      dest_lvalues: list[Lvalue] | None,
      dest_type_ids: list[TypeId] | None,
    ) -> None: ...
    def _lower_lambda(
      self,
      fb: _FunctionBuilder,
      node: LambdaNode,
      expected_tid: TypeId | None = None,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_func_ref_value(
      self,
      fb: _FunctionBuilder,
      entry: _FuncEntry,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_clone_expr(
      self, fb: _FunctionBuilder, expr: CloneNode, span: MirSpan
    ) -> tuple[Operand, TypeId]: ...
    def _emit_struct_eq(
      self,
      fb: _FunctionBuilder,
      lhs_op: Operand,
      rhs_op: Operand,
      struct_tid: TypeId,
      *,
      want_eq: bool,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    _current_module_key: str
    _func_by_key: dict[tuple[str, str], _FuncEntry]

  def _lower_literal_expr(
    self, expr: LiteralNode, *, expected_tid: TypeId | None = None
  ) -> tuple[Operand, TypeId]:
    if expr.lit_type == "int":
      int_id = self._interner.int_id
      return ConstOperand(IntConst(int(expr.value)), int_id), int_id
    if expr.lit_type == "float":
      float_id = self._interner.float_id
      return ConstOperand(FloatConst(float(expr.value)), float_id), float_id
    if expr.lit_type == "bool":
      bool_id = self._interner.bool_id
      return ConstOperand(BoolConst(bool(expr.value)), bool_id), bool_id
    if expr.lit_type == "string":
      str_id = self._interner.string_id()
      return ConstOperand(StringConst(str(expr.value)), str_id), str_id
    if expr.lit_type == "none":
      if expected_tid is not None and isinstance(
        self._interner.get(expected_tid), OptionalType
      ):
        return ConstOperand(NoneConst(), expected_tid), expected_tid
      fallback_tid = self._interner.intern(
        OptionalType(inner=self._interner.void_id)
      )
      return ConstOperand(NoneConst(), fallback_tid), fallback_tid
    raise self._error(
      f"Literal type '{expr.lit_type}' is not supported in Phase 4A", expr
    )

  def _lower_identifier_expr(
    self, fb: _FunctionBuilder, expr: IdentifierNode
  ) -> tuple[Operand, TypeId]:
    resolved = self._try_resolve_lvalue(fb, expr)
    if resolved is not None:
      lv, tid = resolved
      return CopyOperand(lv), tid
    entry = self._func_by_key.get(
      (self._current_module_key, expr.name)
    ) or self._func_by_key.get(("", expr.name))
    if entry is not None:
      return self._lower_func_ref_value(fb, entry, self._span(expr))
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
      f"Unary operator '{expr.op}' is not supported in Phase 4A", expr
    )

  def _lower_cast_expr(
    self, fb: _FunctionBuilder, expr: CastExprNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    target_tid = self._intern_sema_type(self._ctx.get_type(expr), expr)
    src_op, src_tid = self._lower_expr(fb, expr.expr, expected_tid=target_tid)
    if src_tid == target_tid:
      return src_op, target_tid
    if isinstance(self._interner.get(target_tid), OptionalType):
      return self._coerce_operand(fb, src_op, src_tid, target_tid, span)
    needs_drop = self._type_needs_drop(target_tid)
    tmp = fb.alloc_local(
      target_tid, mutable=False, needs_drop=needs_drop, span=span
    )
    if needs_drop:
      fb.start_temp_local(tmp)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=tmp),
        rvalue=CastRvalue(operand=src_op, target_type=target_tid),
        span=span,
      )
    )
    out_op: Operand = (
      MoveOperand(Lvalue(local=tmp))
      if needs_drop
      else CopyOperand(Lvalue(local=tmp))
    )
    return out_op, target_tid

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
    needs_drop = self._type_needs_drop(res_tid)
    res_loc = fb.alloc_local(
      res_tid, mutable=True, needs_drop=needs_drop, span=span
    )
    if needs_drop:
      fb.start_temp_local(res_loc)
    self._lower_match(
      fb,
      expr,
      dest_lvalues=[Lvalue(local=res_loc)],
      dest_type_ids=[res_tid],
    )
    out_op: Operand = (
      MoveOperand(Lvalue(local=res_loc))
      if needs_drop
      else CopyOperand(Lvalue(local=res_loc))
    )
    return out_op, res_tid

  def _lower_move_expr(
    self, fb: _FunctionBuilder, expr: MoveNode
  ) -> tuple[Operand, TypeId]:
    lid = fb.lookup_local(expr.name)
    if lid is not None:
      return MoveOperand(Lvalue(local=lid)), fb.locals[lid].type_id
    raise self._error(f"Unknown local '{expr.name}' in move expression", expr)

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
        return self._lower_literal_expr(expr, expected_tid=expected_tid)
      case InterpolatedStringNode():
        return self._lower_fstring(fb, expr, span)
      case IdentifierNode():
        return self._lower_identifier_expr(fb, expr)
      case UnaryOpNode():
        return self._lower_unary_expr(fb, expr, span)
      case BinaryOpNode():
        return self._lower_binary_op(fb, expr, expected_tid=expected_tid)
      case TernaryExprNode():
        return self._lower_ternary(fb, expr, expected_tid=expected_tid)
      case CastExprNode():
        return self._lower_cast_expr(fb, expr, span)
      case MemberAccessNode():
        return self._lower_member_access_2a(fb, expr, span)
      case StructInitializerNode():
        return self._lower_struct_init(fb, expr, span)
      case ArrayLiteralNode():
        return self._lower_array_literal(fb, expr, expected_tid)
      case MapLiteralNode():
        return self._lower_map_literal(fb, expr, expected_tid)
      case LambdaNode():
        return self._lower_lambda(fb, expr, expected_tid)
      case IndexExprNode():
        return self._lower_index_expr(fb, expr)
      case CopyNode():
        return self._lower_copy_expr(fb, expr, span)
      case CloneNode():
        return self._lower_clone_expr(fb, expr, span)
      case MoveNode():
        return self._lower_move_expr(fb, expr)
      case CallNode():
        return self._lower_call(fb, expr, dest_lvalue=None)
      case MatchExprNode():
        return self._lower_match_expr(fb, expr, expected_tid, span)
      case _:
        raise self._error(
          f"Expression '{type(expr).__name__}' is not supported in Phase 4A",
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
    self,
    fb: _FunctionBuilder,
    expr: BinaryOpNode,
    *,
    expected_tid: TypeId | None = None,
  ) -> tuple[Operand, TypeId]:
    span = self._span(expr)
    if expr.op == "??":
      return self._lower_coalesce(fb, expr, expected_tid, span)
    if expr.op in ("&&", "||"):
      return self._lower_short_circuit_op(fb, expr, span)
    if expr.op in ("==", "!=") and (
      self._is_none_literal(expr.left)
      or self._is_none_literal(expr.right)
      or self._is_optional_sema_type(self._ctx.get_type(expr.left))
      or self._is_optional_sema_type(self._ctx.get_type(expr.right))
    ):
      return self._lower_optional_eq(fb, expr, span)

    bin_op = _BINOP_MAP.get(expr.op)
    if bin_op is None:
      raise self._error(
        f"Binary operator '{expr.op}' is not supported in Phase 4A", expr
      )

    lhs_op, lhs_tid = self._lower_expr(fb, expr.left)
    rhs_op, rhs_tid = self._lower_expr(fb, expr.right)
    lhs_t = self._interner.get(lhs_tid)
    rhs_t = self._interner.get(rhs_tid)

    # String concatenation and string/string-enum comparisons lower to runtime
    # intrinsics rather than MIR `BinOp` (which is reserved for scalar values).
    if isinstance(lhs_t, StringType) and expr.op == "+":
      return self._emit_string_concat(fb, lhs_op, rhs_op, span)
    if self._is_string_like_tid(lhs_tid) and self._is_string_like_tid(rhs_tid):
      if expr.op in ("==", "!="):
        return self._emit_string_eq(
          fb, lhs_op, lhs_tid, rhs_op, rhs_tid, want_eq=(expr.op == "=="),
          span=span,
        )
      if bin_op in _CMP_BINOPS:
        return self._emit_string_cmp(
          fb, bin_op, lhs_op, lhs_tid, rhs_op, rhs_tid, span
        )
    if expr.op in ("==", "!=") and isinstance(lhs_t, (ArrayType, MapType)):
      return self._emit_collection_eq(
        fb, lhs_op, lhs_tid, rhs_op, rhs_tid, want_eq=(expr.op == "=="),
        span=span,
      )
    if expr.op in ("==", "!=") and isinstance(lhs_t, StructType):
      return self._emit_struct_eq(
        fb, lhs_op, rhs_op, lhs_tid, want_eq=(expr.op == "=="), span=span
      )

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
    needs_drop = self._type_needs_drop(res_tid)
    res_loc = fb.alloc_local(
      res_tid, mutable=True, needs_drop=needs_drop, span=span
    )
    if needs_drop:
      fb.start_temp_local(res_loc)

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
      with fb.temp_scope():
        arm_op, arm_tid = self._lower_expr(fb, arm_expr, expected_tid=res_tid)
        arm_op, _ = self._coerce_operand(fb, arm_op, arm_tid, res_tid, span)
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(arm_op), span=span
          )
        )
      fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    out_op: Operand = (
      MoveOperand(Lvalue(local=res_loc))
      if needs_drop
      else CopyOperand(Lvalue(local=res_loc))
    )
    return out_op, res_tid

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
      needs_drop = self._type_needs_drop(param_tid)
      tmp = fb.alloc_local(
        param_tid, mutable=False, needs_drop=needs_drop, span=span
      )
      if needs_drop:
        fb.start_temp_local(tmp)
      fb.emit(
        AssignStmt(lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span)
      )
      return (
        MoveOperand(Lvalue(local=tmp))
        if needs_drop
        else CopyOperand(Lvalue(local=tmp))
      )
    return op

  def _lower_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    *,
    dest_lvalue: Lvalue | None,
  ) -> tuple[Operand, TypeId]:
    return self._lower_call_2a(fb, call, dest_lvalue=dest_lvalue)
