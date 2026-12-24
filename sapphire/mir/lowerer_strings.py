"""String, f-string, string-backed enum, and `print` MIR lowering mixin.

Provides `_MirStringsLoweringMixin` for Phase 4A:

- String literals, `InterpolatedStringNode` (f-strings), `StringConcat`,
  `String.eq`, `String.cmp`, and `Print`
- `String.*` instance methods (`size`, `empty`, `contains`, `starts_with`,
  `ends_with`, `upper`, `lower`, `strip`, `slice`, `find`, `to_int`,
  `to_float`, `to_bool`) and `String.from(val)`
- `EnumName.from(val)` for both int-backed and string-backed enums
- Chained `String.eq` lowering for `match` expressions on `String` and
  string-backed `enum` subjects
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  EllipsisPatternNode,
  InterpolatedStringNode,
  LiteralNode,
  MatchCaseNode,
  MatchExprNode,
  MemberAccessNode,
)
from sapphire.semantics.types import EnumType as SemaEnumType
from sapphire.semantics.types import Type as SemaType

from .lowerer_state import (
  MirLoweringError,
  _FunctionBuilder,
  _MatchYieldTarget,
  _TypeInterner,
)
from .schema import (
  AggregateRvalue,
  ArrayType,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BlockId,
  BoolConst,
  BorrowOperand,
  CallTerm,
  ConstOperand,
  CopyOperand,
  EnumDef,
  EnumType,
  EnumVariantConst,
  GotoTerm,
  IntConst,
  IntrinsicCallee,
  IntType,
  Lvalue,
  MirSpan,
  MirTypeDef,
  MoveOperand,
  NoneConst,
  Operand,
  OptionalAggregate,
  OptionalType,
  PanicTerm,
  StringConst,
  StringType,
  SwitchTarget,
  SwitchTerm,
  TypeDefId,
  TypeId,
  UnaryOpRvalue,
  UnOp,
  UnreachableTerm,
  UseRvalue,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


class _MirStringsLoweringMixin:
  """Lowers Sapphire strings, f-strings, string methods, and `Enum.from`."""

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
    def _type_needs_drop(self, tid: TypeId) -> bool: ...
    def _lookup_enum_entry(
      self, name: str, defining_module: str | None = None
    ) -> tuple[TypeDefId, dict[str, int]] | None: ...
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
    def _borrow_expr(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      *,
      mutable: bool,
      span: MirSpan,
      expected_inner_tid: TypeId | None = None,
    ) -> Operand: ...
    def _lower_match_arm(
      self,
      fb: _FunctionBuilder,
      case: MatchCaseNode,
      arm_bb: BlockId,
      merge_bb: BlockId,
      yield_target: _MatchYieldTarget | None,
      dest_lvalues: list[Lvalue] | None,
      dest_type_ids: list[TypeId] | None,
    ) -> bool: ...

  def _is_string_backed_enum_tid(self, tid: TypeId) -> bool:
    """Returns True when *tid* is a string-backed `EnumType`."""
    mir_t = self._interner.get(tid)
    if not isinstance(mir_t, EnumType):
      return False
    td = self._type_defs[mir_t.def_id]
    return isinstance(td.kind, EnumDef) and td.kind.is_string_backed

  def _is_string_like_tid(self, tid: TypeId) -> bool:
    """Returns True when *tid* uses the `SpString` runtime representation."""
    return isinstance(
      self._interner.get(tid), StringType
    ) or self._is_string_backed_enum_tid(tid)

  def _borrow_operand(
    self, fb: _FunctionBuilder, op: Operand, tid: TypeId, span: MirSpan
  ) -> Operand:
    """Returns a `BorrowOperand` pointing to *op* without moving or leaking."""
    if isinstance(op, (CopyOperand, MoveOperand)):
      return BorrowOperand(op.lvalue)
    needs_drop = self._type_needs_drop(tid)
    tmp = fb.alloc_local(tid, mutable=False, needs_drop=needs_drop, span=span)
    if needs_drop:
      fb.start_temp_local(tmp)
    fb.emit(
      AssignStmt(lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span)
    )
    return BorrowOperand(Lvalue(local=tmp))

  def _emit_intrinsic_call(
    self,
    fb: _FunctionBuilder,
    intrinsic_name: str,
    args: tuple[Operand, ...],
    ret_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Emits a `CallTerm` to a MIR intrinsic, tracking `needs_drop` temps."""
    dest = dest_lvalue
    needs_drop = self._type_needs_drop(ret_tid)
    if dest is None:
      dest_loc = fb.alloc_local(
        ret_tid, mutable=True, needs_drop=needs_drop, span=span
      )
      if needs_drop:
        fb.start_temp_local(dest_loc)
      dest = Lvalue(local=dest_loc)
    next_bb = fb.new_block()
    fb.terminate(
      CallTerm(
        callee=IntrinsicCallee(name=intrinsic_name),
        args=args,
        dest=dest,
        next_block=next_bb,
        span=span,
      )
    )
    fb.switch_to(next_bb)
    out_op: Operand = (
      MoveOperand(dest)
      if dest_lvalue is None and needs_drop
      else CopyOperand(dest)
    )
    return out_op, ret_tid

  def _emit_string_concat(
    self,
    fb: _FunctionBuilder,
    lhs_op: Operand,
    rhs_op: Operand,
    span: MirSpan,
    dest_lvalue: Lvalue | None = None,
  ) -> tuple[Operand, TypeId]:
    str_tid = self._interner.string_id()
    lhs_b = self._borrow_operand(fb, lhs_op, str_tid, span)
    rhs_b = self._borrow_operand(fb, rhs_op, str_tid, span)
    return self._emit_intrinsic_call(
      fb, "StringConcat", (lhs_b, rhs_b), str_tid, dest_lvalue, span
    )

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
  ) -> tuple[Operand, TypeId]:
    bool_id = self._interner.bool_id
    lhs_b = self._borrow_operand(fb, lhs_op, lhs_tid, span)
    rhs_b = self._borrow_operand(fb, rhs_op, rhs_tid, span)
    eq_op, _ = self._emit_intrinsic_call(
      fb, "String.eq", (lhs_b, rhs_b), bool_id, None, span
    )
    if want_eq:
      return eq_op, bool_id
    inv_loc = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=inv_loc),
        rvalue=UnaryOpRvalue(op=UnOp.NOT, operand=eq_op),
        span=span,
      )
    )
    return CopyOperand(Lvalue(local=inv_loc)), bool_id

  def _emit_string_cmp(
    self,
    fb: _FunctionBuilder,
    bin_op: BinOp,
    lhs_op: Operand,
    lhs_tid: TypeId,
    rhs_op: Operand,
    rhs_tid: TypeId,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    int_id = self._interner.int_id
    bool_id = self._interner.bool_id
    lhs_b = self._borrow_operand(fb, lhs_op, lhs_tid, span)
    rhs_b = self._borrow_operand(fb, rhs_op, rhs_tid, span)
    cmp_op, _ = self._emit_intrinsic_call(
      fb, "String.cmp", (lhs_b, rhs_b), int_id, None, span
    )
    res_loc = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=BinaryOpRvalue(
          op=bin_op, lhs=cmp_op, rhs=ConstOperand(IntConst(0), int_id)
        ),
        span=span,
      )
    )
    return CopyOperand(Lvalue(local=res_loc)), bool_id

  def _format_value_to_string(
    self,
    fb: _FunctionBuilder,
    val_op: Operand,
    val_tid: TypeId,
    span: MirSpan,
    dest_lvalue: Lvalue | None = None,
  ) -> tuple[Operand, TypeId]:
    str_tid = self._interner.string_id()
    if isinstance(self._interner.get(val_tid), StringType):
      if dest_lvalue is not None:
        fb.emit(
          AssignStmt(
            lvalue=dest_lvalue, rvalue=UseRvalue(val_op), span=span
          )
        )
        return CopyOperand(dest_lvalue), str_tid
      return val_op, str_tid
    arg_op = (
      self._borrow_operand(fb, val_op, val_tid, span)
      if self._type_needs_drop(val_tid)
      or isinstance(self._interner.get(val_tid), OptionalType)
      else val_op
    )
    return self._emit_intrinsic_call(
      fb, "FormatValue", (arg_op,), str_tid, dest_lvalue, span
    )

  def _lower_fstring(
    self, fb: _FunctionBuilder, node: InterpolatedStringNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    str_tid = self._interner.string_id()
    if not node.parts:
      return ConstOperand(StringConst(""), str_tid), str_tid
    acc_op: Operand | None = None
    for part in node.parts:
      if isinstance(part, LiteralNode) and part.lit_type == "string":
        part_op: Operand = ConstOperand(StringConst(str(part.value)), str_tid)
      else:
        val_op, val_tid = self._lower_expr(fb, part)
        part_op, _ = self._format_value_to_string(
          fb, val_op, val_tid, self._span(part)
        )
      if acc_op is None:
        acc_op = part_op
      else:
        acc_op, _ = self._emit_string_concat(fb, acc_op, part_op, span)
    assert acc_op is not None
    return acc_op, str_tid

  def _lower_print_call(
    self, fb: _FunctionBuilder, call: CallNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    if len(call.arguments) != 1:
      raise self._error("print() expects exactly one argument", call)
    str_tid = self._interner.string_id()
    arg_b = self._borrow_expr(
      fb, call.arguments[0].expr, mutable=False, span=span,
      expected_inner_tid=str_tid,
    )
    return self._emit_intrinsic_call(
      fb, "Print", (arg_b,), self._interner.void_id, None, span
    )

  def _lower_string_from_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    if len(call.arguments) != 1:
      raise self._error("String.from() expects exactly one argument", call)
    val_op, val_tid = self._lower_expr(fb, call.arguments[0].expr)
    return self._format_value_to_string(
      fb, val_op, val_tid, span, dest_lvalue=dest_lvalue
    )

  def _bind_named_args(
    self, call: CallNode, param_names: tuple[str, ...]
  ) -> list[ASTNode | None]:
    """Maps positional and named call arguments to canonical parameter slots."""
    slots: list[ASTNode | None] = [None] * len(param_names)
    for idx, arg in enumerate(call.arguments):
      if arg.name is not None and arg.name in param_names:
        slots[param_names.index(arg.name)] = arg.expr
      elif idx < len(param_names):
        slots[idx] = arg.expr
    return slots

  def _lower_string_strip_slice_find(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_b: Operand,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    str_tid = self._interner.string_id()
    int_tid = self._interner.int_id
    bool_tid = self._interner.bool_id
    if method == "strip":
      opt_str_tid = self._interner.intern(OptionalType(inner=str_tid))
      slots = self._bind_named_args(call, ("chars",))
      if slots[0] is None:
        chars_op: Operand = ConstOperand(NoneConst(), opt_str_tid)
      else:
        raw_op, raw_tid = self._lower_expr(
          fb, slots[0], expected_tid=opt_str_tid
        )
        chars_op, _ = self._coerce_operand(
          fb, raw_op, raw_tid, opt_str_tid, span
        )
      chars_b = self._borrow_operand(fb, chars_op, opt_str_tid, span)
      return self._emit_intrinsic_call(
        fb, "String.strip", (recv_b, chars_b), str_tid, dest_lvalue, span
      )
    if method == "slice":
      opt_int_tid = self._interner.intern(OptionalType(inner=int_tid))
      slots = self._bind_named_args(call, ("start", "end"))
      assert slots[0] is not None
      start_op, _ = self._lower_expr(fb, slots[0], expected_tid=int_tid)
      if slots[1] is None:
        end_op: Operand = ConstOperand(NoneConst(), opt_int_tid)
      else:
        raw_end, raw_end_tid = self._lower_expr(
          fb, slots[1], expected_tid=opt_int_tid
        )
        end_op, _ = self._coerce_operand(
          fb, raw_end, raw_end_tid, opt_int_tid, span
        )
      return self._emit_intrinsic_call(
        fb, "String.slice", (recv_b, start_op, end_op), str_tid, dest_lvalue,
        span,
      )
    opt_int_tid = self._interner.intern(OptionalType(inner=int_tid))
    slots = self._bind_named_args(call, ("sub", "start", "reverse"))
    assert slots[0] is not None
    sub_b = self._borrow_expr(
      fb, slots[0], mutable=False, span=span, expected_inner_tid=str_tid
    )
    start_op = (
      self._lower_expr(fb, slots[1], expected_tid=int_tid)[0]
      if slots[1] is not None
      else ConstOperand(IntConst(0), int_tid)
    )
    rev_op = (
      self._lower_expr(fb, slots[2], expected_tid=bool_tid)[0]
      if slots[2] is not None
      else ConstOperand(BoolConst(False), bool_tid)
    )
    return self._emit_intrinsic_call(
      fb, "String.find", (recv_b, sub_b, start_op, rev_op), opt_int_tid,
      dest_lvalue, span,
    )

  def _lower_string_parse_or_split(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_b: Operand,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `String.{split, to_int, to_float, to_bool}` intrinsics."""
    str_tid = self._interner.string_id()
    int_tid = self._interner.int_id
    if method == "split":
      opt_str_tid = self._interner.intern(OptionalType(inner=str_tid))
      str_arr_tid = self._interner.intern(ArrayType(elem=str_tid))
      slots = self._bind_named_args(call, ("sep",))
      if slots[0] is None:
        sep_op: Operand = ConstOperand(NoneConst(), opt_str_tid)
      else:
        raw_sep, raw_sep_tid = self._lower_expr(
          fb, slots[0], expected_tid=opt_str_tid
        )
        sep_op, _ = self._coerce_operand(
          fb, raw_sep, raw_sep_tid, opt_str_tid, span
        )
      sep_b = self._borrow_operand(fb, sep_op, opt_str_tid, span)
      return self._emit_intrinsic_call(
        fb, "String.split", (recv_b, sep_b), str_arr_tid, dest_lvalue, span
      )
    if method == "to_int":
      opt_int_tid = self._interner.intern(OptionalType(inner=int_tid))
      slots = self._bind_named_args(call, ("radix",))
      radix_op = (
        self._lower_expr(fb, slots[0], expected_tid=int_tid)[0]
        if slots[0] is not None
        else ConstOperand(IntConst(10), int_tid)
      )
      return self._emit_intrinsic_call(
        fb, "String.to_int", (recv_b, radix_op), opt_int_tid, dest_lvalue, span
      )
    if method == "to_float":
      opt_float_tid = self._interner.intern(
        OptionalType(inner=self._interner.float_id)
      )
      return self._emit_intrinsic_call(
        fb, "String.to_float", (recv_b,), opt_float_tid, dest_lvalue, span
      )
    if method == "to_bool":
      opt_bool_tid = self._interner.intern(
        OptionalType(inner=self._interner.bool_id)
      )
      return self._emit_intrinsic_call(
        fb, "String.to_bool", (recv_b,), opt_bool_tid, dest_lvalue, span
      )
    raise self._error(
      f"String method '.{method}()' is not supported in Phase 4A", call
    )

  def _lower_string_method(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    str_tid = self._interner.string_id()
    # Snapshot the receiver before evaluating arguments when arguments exist so
    # side-effecting args (e.g. mutating a global String) preserve L-to-R order.
    if call.arguments:
      recv_op, recv_tid = self._lower_expr(
        fb, callee.receiver, expected_tid=str_tid
      )
      recv_op, _ = self._coerce_operand(fb, recv_op, recv_tid, str_tid, span)
      recv_loc = fb.alloc_local(
        str_tid, mutable=False, needs_drop=True, span=span
      )
      fb.start_temp_local(recv_loc)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=recv_loc), rvalue=UseRvalue(recv_op), span=span
        )
      )
      recv_b: Operand = BorrowOperand(Lvalue(local=recv_loc))
    else:
      recv_b = self._borrow_expr(
        fb,
        callee.receiver,
        mutable=False,
        span=span,
        expected_inner_tid=str_tid,
      )
    return self._lower_string_method_on_borrow(
      fb, call, callee.member, recv_b, dest_lvalue, span
    )

  def _lower_string_method_on_borrow(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_b: Operand,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    str_tid = self._interner.string_id()
    int_tid = self._interner.int_id
    bool_tid = self._interner.bool_id
    if method == "size":
      return self._emit_intrinsic_call(
        fb, "String.size", (recv_b,), int_tid, dest_lvalue, span
      )
    if method == "empty":
      return self._emit_intrinsic_call(
        fb, "String.empty", (recv_b,), bool_tid, dest_lvalue, span
      )
    if method in ("upper", "lower"):
      return self._emit_intrinsic_call(
        fb, f"String.{method}", (recv_b,), str_tid, dest_lvalue, span
      )
    if method in ("contains", "starts_with", "ends_with"):
      arg_b = self._borrow_expr(
        fb,
        call.arguments[0].expr,
        mutable=False,
        span=span,
        expected_inner_tid=str_tid,
      )
      return self._emit_intrinsic_call(
        fb, f"String.{method}", (recv_b, arg_b), bool_tid, dest_lvalue, span
      )
    if method in ("strip", "slice", "find"):
      return self._lower_string_strip_slice_find(
        fb, call, method, recv_b, dest_lvalue, span
      )
    return self._lower_string_parse_or_split(
      fb, call, method, recv_b, dest_lvalue, span
    )

  def _lower_enum_from_int(
    self,
    fb: _FunctionBuilder,
    def_id: TypeDefId,
    enum_def: EnumDef,
    enum_tid: TypeId,
    opt_tid: TypeId,
    arg_op: Operand,
    dest: Lvalue,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    if enum_def.is_string_backed:
      fb.emit(
        AssignStmt(
          lvalue=dest,
          rvalue=UseRvalue(ConstOperand(NoneConst(), opt_tid)),
          span=span,
        )
      )
      return CopyOperand(dest), opt_tid
    merge_bb = fb.new_block()
    none_bb = fb.new_block()
    targets: list[SwitchTarget] = []
    variant_bbs: list[tuple[str, BlockId]] = []
    for variant in enum_def.variants:
      if isinstance(variant.value, IntConst):
        vbb = fb.new_block()
        targets.append(SwitchTarget(value=variant.value.value, target=vbb))
        variant_bbs.append((variant.name, vbb))
    fb.terminate(
      SwitchTerm(value=arg_op, targets=tuple(targets), otherwise=none_bb)
    )
    for vname, vbb in variant_bbs:
      fb.switch_to(vbb)
      fb.emit(
        AssignStmt(
          lvalue=dest,
          rvalue=AggregateRvalue(
            aggregate_kind=OptionalAggregate(inner_type=enum_tid),
            fields=(ConstOperand(EnumVariantConst(def_id, vname), enum_tid),),
          ),
          span=span,
        )
      )
      fb.terminate(GotoTerm(target=merge_bb))
    fb.switch_to(none_bb)
    fb.emit(
      AssignStmt(
        lvalue=dest,
        rvalue=UseRvalue(ConstOperand(NoneConst(), opt_tid)),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))
    fb.switch_to(merge_bb)
    return CopyOperand(dest), opt_tid

  def _lower_enum_from_string(
    self,
    fb: _FunctionBuilder,
    def_id: TypeDefId,
    enum_def: EnumDef,
    enum_tid: TypeId,
    opt_tid: TypeId,
    arg_op: Operand,
    dest: Lvalue,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    # Check string variant values first, then fall back to variant names,
    # matching `_sapphire_enum_from` in Python and Lua runtimes.
    str_tid = self._interner.string_id()
    candidates: list[tuple[str, str]] = []
    if enum_def.is_string_backed:
      candidates.extend(
        (variant.value.value, variant.name)
        for variant in enum_def.variants
        if isinstance(variant.value, StringConst)
      )
    candidates.extend(
      (variant.name, variant.name) for variant in enum_def.variants
    )

    merge_bb = fb.new_block()
    arg_b = self._borrow_operand(fb, arg_op, str_tid, span)
    for match_text, variant_name in candidates:
      hit_bb = fb.new_block()
      next_check_bb = fb.new_block()
      lit_b = self._borrow_operand(
        fb, ConstOperand(StringConst(match_text), str_tid), str_tid, span
      )
      eq_op, _ = self._emit_intrinsic_call(
        fb, "String.eq", (arg_b, lit_b), self._interner.bool_id, None, span
      )
      fb.terminate(
        SwitchTerm(
          value=eq_op,
          targets=(SwitchTarget(value=1, target=hit_bb),),
          otherwise=next_check_bb,
        )
      )
      fb.switch_to(hit_bb)
      fb.emit(
        AssignStmt(
          lvalue=dest,
          rvalue=AggregateRvalue(
            aggregate_kind=OptionalAggregate(inner_type=enum_tid),
            fields=(
              ConstOperand(EnumVariantConst(def_id, variant_name), enum_tid),
            ),
          ),
          span=span,
        )
      )
      fb.terminate(GotoTerm(target=merge_bb))
      fb.switch_to(next_check_bb)

    fb.emit(
      AssignStmt(
        lvalue=dest,
        rvalue=UseRvalue(ConstOperand(NoneConst(), opt_tid)),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))
    fb.switch_to(merge_bb)
    return CopyOperand(dest), opt_tid

  def _lower_enum_from_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    enum_type: SemaEnumType,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `EnumName.from(int | String)` into a chain returning `Enum?`."""
    entry = self._lookup_enum_entry(enum_type.name, enum_type.defining_module)
    if entry is None:
      raise self._error(f"Unregistered enum type '{enum_type.name}'", call)
    def_id = entry[0]
    td = self._type_defs[def_id]
    assert isinstance(td.kind, EnumDef)
    enum_tid = self._interner.intern(EnumType(def_id=def_id))
    opt_tid = self._interner.intern(OptionalType(inner=enum_tid))
    arg_op, arg_tid = self._lower_expr(fb, call.arguments[0].expr)
    dest = dest_lvalue
    if dest is None:
      dest = Lvalue(local=fb.alloc_local(opt_tid, mutable=True, span=span))
    if isinstance(self._interner.get(arg_tid), IntType):
      return self._lower_enum_from_int(
        fb, def_id, td.kind, enum_tid, opt_tid, arg_op, dest, span
      )
    return self._lower_enum_from_string(
      fb, def_id, td.kind, enum_tid, opt_tid, arg_op, dest, span
    )

  def _eval_string_pattern_const(self, pat: ASTNode) -> str:
    if isinstance(pat, LiteralNode) and pat.lit_type == "string":
      from sapphire.common.string_escapes import decode_sapphire_string

      return decode_sapphire_string(str(pat.value))
    if isinstance(pat, MemberAccessNode):
      recv_t = self._ctx.get_type(pat.receiver)
      if isinstance(recv_t, SemaEnumType):
        entry = self._lookup_enum_entry(recv_t.name, recv_t.defining_module)
        if entry is not None and pat.member in entry[1]:
          td = self._type_defs[entry[0]]
          if isinstance(td.kind, EnumDef):
            variant = td.kind.variants[entry[1][pat.member]]
            if isinstance(variant.value, StringConst):
              return variant.value.value
    raise self._error(
      f"String match pattern '{type(pat).__name__}' is not supported", pat
    )

  def _lower_string_match(
    self,
    fb: _FunctionBuilder,
    node: MatchExprNode,
    subj_op: Operand,
    subj_tid: TypeId,
    *,
    dest_lvalues: list[Lvalue] | None,
    dest_type_ids: list[TypeId] | None,
  ) -> None:
    """Lowers `match` on `String` or string-backed `enum` via `String.eq`."""
    span = self._span(node)
    str_tid = self._interner.string_id()
    merge_bb = fb.new_block()
    arm_blocks: list[tuple[MatchCaseNode, BlockId]] = []
    wildcard_bb: BlockId | None = None

    # Keep the subject live in a lexical-scope-safe temp for the comparison
    # chain, then drop it before jumping into arm bodies.
    subj_b = self._borrow_operand(fb, subj_op, subj_tid, span)

    for case in node.cases:
      arm_bb = fb.new_block()
      arm_blocks.append((case, arm_bb))
      if any(isinstance(p, EllipsisPatternNode) for p in case.patterns):
        if wildcard_bb is None:
          wildcard_bb = arm_bb
        continue
      for pat in case.patterns:
        pat_text = self._eval_string_pattern_const(pat)
        with fb.temp_scope():
          lit_b = self._borrow_operand(
            fb, ConstOperand(StringConst(pat_text), str_tid), str_tid, span
          )
          eq_op, _ = self._emit_intrinsic_call(
            fb, "String.eq", (subj_b, lit_b), self._interner.bool_id, None, span
          )
        next_bb = fb.new_block()
        fb.terminate(
          SwitchTerm(
            value=eq_op,
            targets=(SwitchTarget(value=1, target=arm_bb),),
            otherwise=next_bb,
          )
        )
        fb.switch_to(next_bb)

    if wildcard_bb is not None:
      fb.terminate(GotoTerm(target=wildcard_bb))
    elif self._ctx.is_exhaustive_match(node):
      fb.terminate(UnreachableTerm())
    else:
      fb.terminate(PanicTerm(message="non-exhaustive match", span=span))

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
