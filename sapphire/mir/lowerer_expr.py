"""Expression and call lowering mixin for Sapphire AST-to-MIR lowering."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.common.string_escapes import decode_sapphire_string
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
  BoolType,
  BorrowType,
  CastRvalue,
  ConstOperand,
  CopyOperand,
  DerefProj,
  FieldProj,
  FixedArrayType,
  FloatConst,
  FloatType,
  GotoTerm,
  IntConst,
  IntType,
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
  TagRvalue,
  TraitUnionType,
  TypeId,
  UnaryOpRvalue,
  UnOp,
  UnwrapOptionalProj,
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
    def _is_optional_sema_type(self, sema_t: SemaType | None) -> bool: ...
    def _materialize_optional_lvalue(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      span: MirSpan,
      *,
      scope_owned: bool = False,
    ) -> tuple[Lvalue, TypeId, TypeId]: ...
    def _emit_tag_branch(
      self,
      fb: _FunctionBuilder,
      opt_lv: Lvalue,
      some_bb: int,
      none_bb: int,
      span: MirSpan,
    ) -> None: ...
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
    def _emit_trait_union_eq(
      self,
      fb: _FunctionBuilder,
      lhs_op: Operand,
      rhs_op: Operand,
      trait_tid: TypeId,
      *,
      want_eq: bool,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _emit_fixed_array_eq(
      self,
      fb: _FunctionBuilder,
      lhs_op: Operand,
      rhs_op: Operand,
      arr_tid: TypeId,
      *,
      want_eq: bool,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _emit_two_optional_eq(
      self,
      fb: _FunctionBuilder,
      lhs_lv: Lvalue,
      rhs_lv: Lvalue,
      opt_tid: TypeId,
      want_eq: bool,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _unwrap_optional_payload(
      self, opt_lv: Lvalue, inner_tid: TypeId
    ) -> tuple[Lvalue, TypeId]: ...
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
    def _eval_std_args(
      self,
      fb: _FunctionBuilder,
      call: CallNode,
      param_names: tuple[str, ...],
      expected_tids: dict[str, TypeId | None],
      span: MirSpan,
    ) -> dict[str, tuple[Operand, TypeId]]: ...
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
      decoded = decode_sapphire_string(str(expr.value))
      return ConstOperand(StringConst(decoded), str_id), str_id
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
    return self._emit_cast_value(fb, src_op, src_tid, target_tid, span)

  def _emit_cast_value(
    self,
    fb: _FunctionBuilder,
    src_op: Operand,
    src_tid: TypeId,
    target_tid: TypeId,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    if src_tid == target_tid:
      return src_op, target_tid
    src_t = self._interner.get(src_tid)
    target_t = self._interner.get(target_tid)
    if (
      isinstance(src_t, OptionalType)
      and isinstance(target_t, OptionalType)
      and self._optional_depth(src_tid) == self._optional_depth(target_tid)
    ):
      return self._emit_optional_map_cast(
        fb, src_op, src_tid, src_t.inner, target_tid, target_t.inner, span
      )
    if isinstance(target_t, OptionalType):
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

  def _emit_optional_map_cast(
    self,
    fb: _FunctionBuilder,
    src_op: Operand,
    src_tid: TypeId,
    src_inner: TypeId,
    target_tid: TypeId,
    target_inner: TypeId,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Maps a value cast across `Optional<A>` -> `Optional<B>`."""
    from .schema import AggregateRvalue, OptionalAggregate

    src_needs_drop = self._type_needs_drop(src_tid)
    src_loc = fb.alloc_local(
      src_tid, mutable=False, needs_drop=src_needs_drop, span=span
    )
    if src_needs_drop:
      fb.start_temp_local(src_loc)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=src_loc), rvalue=UseRvalue(src_op), span=span
      )
    )
    res_needs_drop = self._type_needs_drop(target_tid)
    res_loc = fb.alloc_local(
      target_tid, mutable=True, needs_drop=res_needs_drop, span=span
    )
    if res_needs_drop:
      fb.start_temp_local(res_loc)
    some_bb = fb.new_block()
    none_bb = fb.new_block()
    merge_bb = fb.new_block()
    self._emit_tag_branch(fb, Lvalue(local=src_loc), some_bb, none_bb, span)

    fb.switch_to(some_bb)
    unwrapped = CopyOperand(
      Lvalue(local=src_loc, projections=(UnwrapOptionalProj(),))
    )
    cast_inner, _ = self._emit_cast_value(
      fb, unwrapped, src_inner, target_inner, span
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=AggregateRvalue(
          aggregate_kind=OptionalAggregate(inner_type=target_inner),
          fields=(cast_inner,),
        ),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(none_bb)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=UseRvalue(ConstOperand(NoneConst(), target_tid)),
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
      tid = fb.locals[lid].type_id
      mir_t = self._interner.get(tid)
      if isinstance(mir_t, BorrowType):
        return (
          MoveOperand(Lvalue(local=lid, projections=(DerefProj(),))),
          mir_t.inner,
        )
      return MoveOperand(Lvalue(local=lid)), tid
    cap = fb.captured_env_fields.get(expr.name)
    if cap is not None:
      fidx, ftid, is_borrow = cap
      projs: tuple[DerefProj | FieldProj, ...] = (
        (DerefProj(), FieldProj(index=fidx), DerefProj())
        if is_borrow
        else (DerefProj(), FieldProj(index=fidx))
      )
      inner_tid = ftid
      if is_borrow:
        bt = self._interner.get(ftid)
        if isinstance(bt, BorrowType):
          inner_tid = bt.inner
      return MoveOperand(Lvalue(local=1, projections=projs)), inner_tid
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
    with fb.temp_scope():
      rhs_op, _ = self._lower_expr(fb, expr.right, expected_tid=bool_id)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(rhs_op), span=span
        )
      )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    return CopyOperand(Lvalue(local=res_loc)), bool_id

  def _snapshot_lhs_for_eval_order(
    self,
    fb: _FunctionBuilder,
    lhs_op: Operand,
    lhs_tid: TypeId,
    rhs_node: ASTNode,
    span: MirSpan,
  ) -> Operand:
    """Snapshots copyable scalar/RC LHS operands before a non-literal RHS."""
    if not isinstance(lhs_op, CopyOperand) or isinstance(rhs_node, LiteralNode):
      return lhs_op
    lhs_t = self._interner.get(lhs_tid)
    if not isinstance(
      lhs_t, (IntType, FloatType, BoolType, StringType, ArrayType, MapType)
    ):
      return lhs_op
    needs_drop = self._type_needs_drop(lhs_tid)
    tmp = fb.alloc_local(
      lhs_tid, mutable=False, needs_drop=needs_drop, span=span
    )
    if needs_drop:
      fb.start_temp_local(tmp)
    fb.emit(
      AssignStmt(lvalue=Lvalue(local=tmp), rvalue=UseRvalue(lhs_op), span=span)
    )
    return (
      MoveOperand(Lvalue(local=tmp))
      if needs_drop
      else CopyOperand(Lvalue(local=tmp))
    )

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
    lhs_op = self._snapshot_lhs_for_eval_order(
      fb, lhs_op, lhs_tid, expr.right, span
    )
    rhs_op, rhs_tid = self._lower_expr(fb, expr.right)
    lhs_t = self._interner.get(lhs_tid)
    rhs_t = self._interner.get(rhs_tid)

    # String concatenation and string/string-enum comparisons lower to runtime
    # intrinsics rather than MIR `BinOp` (which is reserved for scalar values).
    if isinstance(lhs_t, StringType) and expr.op == "+":
      return self._emit_string_concat(fb, lhs_op, rhs_op, span)
    want_eq = expr.op == "=="
    if self._is_string_like_tid(lhs_tid) and self._is_string_like_tid(rhs_tid):
      if expr.op in ("==", "!="):
        return self._emit_string_eq(
          fb, lhs_op, lhs_tid, rhs_op, rhs_tid, want_eq=want_eq, span=span
        )
      if bin_op in _CMP_BINOPS:
        return self._emit_string_cmp(
          fb, bin_op, lhs_op, lhs_tid, rhs_op, rhs_tid, span
        )
    if expr.op in ("==", "!=") and isinstance(lhs_t, (ArrayType, MapType)):
      return self._emit_collection_eq(
        fb, lhs_op, lhs_tid, rhs_op, rhs_tid, want_eq=want_eq, span=span
      )
    if expr.op in ("==", "!=") and isinstance(
      lhs_t, (StructType, FixedArrayType, TraitUnionType)
    ):
      return self._emit_value_eq(
        fb, lhs_op, rhs_op, lhs_tid, want_eq=want_eq, span=span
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
    rv = BinaryOpRvalue(op=bin_op, lhs=lhs_op, rhs=rhs_op)
    fb.emit(AssignStmt(lvalue=Lvalue(local=tmp), rvalue=rv, span=span))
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
    bool_id = self._interner.bool_id
    str_tid = self._interner.string_id()
    void_id = self._interner.void_id
    void_const = ConstOperand(VoidConst(), void_id)

    # Bind `cond` and optional `msg` without eagerly evaluating `msg` (matching
    # Python/Lua short-circuit assert semantics: `msg` only runs on failure).
    cond_expr: ASTNode | None = None
    msg_expr: ASTNode | None = None
    pos_idx = 0
    for arg in call.arguments:
      if arg.name == "cond":
        cond_expr = arg.expr
      elif arg.name == "msg":
        msg_expr = arg.expr
      elif pos_idx == 0:
        cond_expr = arg.expr
        pos_idx += 1
      else:
        msg_expr = arg.expr
        pos_idx += 1
    assert cond_expr is not None
    cond_op, cond_tid = self._lower_expr(fb, cond_expr, expected_tid=bool_id)
    cond_op, _ = self._coerce_operand(fb, cond_op, cond_tid, bool_id, span)

    def _emit_assert_fail(ok_target: int | None) -> None:
      if msg_expr is None:
        fb.terminate(PanicTerm(message="assertion failed", span=span))
        return
      with fb.temp_scope():
        msg_op, msg_tid = self._lower_expr(fb, msg_expr, expected_tid=str_tid)
        msg_op, _ = self._coerce_operand(fb, msg_op, msg_tid, str_tid, span)
        if isinstance(msg_op, ConstOperand) and isinstance(
          msg_op.value, StringConst
        ):
          fb.terminate(PanicTerm(message=msg_op.value.value, span=span))
          return
        msg_b = self._borrow_operand(fb, msg_op, str_tid, span)
        self._emit_intrinsic_call(
          fb, "StdTesting.fail", (msg_b,), void_id, None, span
        )
      if ok_target is not None:
        fb.terminate(GotoTerm(target=ok_target))

    if isinstance(cond_op, ConstOperand) and isinstance(
      cond_op.value, BoolConst
    ):
      if cond_op.value.value:
        return void_const, void_id
      _emit_assert_fail(None)
      return void_const, void_id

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
    _emit_assert_fail(ok_bb)
    fb.switch_to(ok_bb)
    return void_const, void_id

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

  def _is_none_literal(self, node: ASTNode) -> bool:
    return isinstance(node, LiteralNode) and node.lit_type == "none"

  def _emit_value_eq(
    self,
    fb: _FunctionBuilder,
    lhs_op: Operand,
    rhs_op: Operand,
    tid: TypeId,
    *,
    want_eq: bool,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Emits structural/value equality (`==` or `!=`) for any Sapphire type."""
    mir_t = self._interner.get(tid)
    if self._is_string_like_tid(tid):
      return self._emit_string_eq(
        fb, lhs_op, tid, rhs_op, tid, want_eq=want_eq, span=span
      )
    if isinstance(mir_t, (ArrayType, MapType)):
      return self._emit_collection_eq(
        fb, lhs_op, tid, rhs_op, tid, want_eq=want_eq, span=span
      )
    if isinstance(mir_t, StructType):
      return self._emit_struct_eq(
        fb, lhs_op, rhs_op, tid, want_eq=want_eq, span=span
      )
    if isinstance(mir_t, TraitUnionType):
      return self._emit_trait_union_eq(
        fb, lhs_op, rhs_op, tid, want_eq=want_eq, span=span
      )
    if isinstance(mir_t, FixedArrayType):
      return self._emit_fixed_array_eq(
        fb, lhs_op, rhs_op, tid, want_eq=want_eq, span=span
      )
    # Materialize optional operands before comparing tags and inner payloads.
    if isinstance(mir_t, OptionalType):
      if isinstance(lhs_op, CopyOperand):
        lhs_lv = lhs_op.lvalue
      else:
        needs_drop = self._type_needs_drop(tid)
        lhs_loc = fb.alloc_local(
          tid, mutable=False, needs_drop=needs_drop, span=span
        )
        if needs_drop:
          fb.start_temp_local(lhs_loc)
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=lhs_loc), rvalue=UseRvalue(lhs_op), span=span
          )
        )
        lhs_lv = Lvalue(local=lhs_loc)
      if isinstance(rhs_op, CopyOperand):
        rhs_lv = rhs_op.lvalue
      else:
        needs_drop = self._type_needs_drop(tid)
        rhs_loc = fb.alloc_local(
          tid, mutable=False, needs_drop=needs_drop, span=span
        )
        if needs_drop:
          fb.start_temp_local(rhs_loc)
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=rhs_loc), rvalue=UseRvalue(rhs_op), span=span
          )
        )
        rhs_lv = Lvalue(local=rhs_loc)
      return self._emit_two_optional_eq(fb, lhs_lv, rhs_lv, tid, want_eq, span)
    bool_id = self._interner.bool_id
    res_loc = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=BinaryOpRvalue(
          op=BinOp.EQ if want_eq else BinOp.NE, lhs=lhs_op, rhs=rhs_op
        ),
        span=span,
      )
    )
    return CopyOperand(Lvalue(local=res_loc)), bool_id

  def _lower_optional_eq(
    self, fb: _FunctionBuilder, expr: BinaryOpNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    """Lowers `==` and `!=` when at least one operand is optional or `none`."""
    bool_id = self._interner.bool_id
    int_id = self._interner.int_id
    want_eq = expr.op == "=="

    # Fast path: `opt == none` / `none == opt` / `none == none`.
    if self._is_none_literal(expr.left) and self._is_none_literal(expr.right):
      return ConstOperand(BoolConst(want_eq), bool_id), bool_id
    if self._is_none_literal(expr.right) or self._is_none_literal(expr.left):
      opt_node = expr.left if self._is_none_literal(expr.right) else expr.right
      opt_lv, _, _ = self._materialize_optional_lvalue(fb, opt_node, span)
      tag_loc = fb.alloc_local(int_id, mutable=False, span=span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=tag_loc),
          rvalue=TagRvalue(lvalue=opt_lv),
          span=span,
        )
      )
      res_loc = fb.alloc_local(bool_id, mutable=False, span=span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc),
          rvalue=BinaryOpRvalue(
            op=BinOp.EQ if want_eq else BinOp.NE,
            lhs=CopyOperand(Lvalue(local=tag_loc)),
            rhs=ConstOperand(IntConst(0), int_id),
          ),
          span=span,
        )
      )
      return CopyOperand(Lvalue(local=res_loc)), bool_id

    # General path: coerce both sides to the deeper Optional<T> (e.g. int? vs
    # int?? promotes to int??), compare tags, then compare unwrapped payloads.
    lhs_op, lhs_tid = self._lower_expr(fb, expr.left)
    rhs_op, rhs_tid = self._lower_expr(fb, expr.right)
    opt_tid = (
      lhs_tid
      if self._optional_depth(lhs_tid) >= self._optional_depth(rhs_tid)
      else rhs_tid
    )
    lhs_op, _ = self._coerce_operand(fb, lhs_op, lhs_tid, opt_tid, span)
    rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, opt_tid, span)
    return self._emit_value_eq(
      fb, lhs_op, rhs_op, opt_tid, want_eq=want_eq, span=span
    )

  def _optional_depth(self, tid: TypeId) -> int:
    depth = 0
    cur = self._interner.get(tid)
    while isinstance(cur, OptionalType):
      depth += 1
      cur = self._interner.get(cur.inner)
    return depth
