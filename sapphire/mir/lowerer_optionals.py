"""Optionals (`T?`, `T??`), `?.`, `??`, `if let`/`var`, and `guard` lowering.

Provides `_MirOptionalsLoweringMixin` for Phase 2B constructs:

- Null-coalescing (`a ?? b`) with short-circuiting RHS evaluation
- Optional equality (`opt == none`, `opt != none`, `opt == val`, `opt1 == opt2`)
- Optional chaining (`a?.field` and `a?.method(...)`) with flattened results
- `if let` / `if var` multi-binding unwrapping and `guard` clauses with scope
  promotion (mutable `var b ?= lvalue` binds `borrow var T` directly into the
  unwrapped payload slot so mutations write back in place)
- `std.testing.assert_not_none(opt)` intrinsic lowering
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ASTNode,
  BinaryOpNode,
  CallNode,
  GuardStmtNode,
  HeaderBindingNode,
  IfNode,
  LiteralNode,
  MemberAccessNode,
)
from sapphire.semantics.types import OptionalType as SemaOptionalType
from sapphire.semantics.types import StructType as SemaStructType
from sapphire.semantics.types import TraitType as SemaTraitType
from sapphire.semantics.types import Type as SemaType

from .lowerer_state import (
  MirLoweringError,
  _FuncEntry,
  _FunctionBuilder,
  _StructInfo,
  _TraitInfo,
  _TypeInterner,
)
from .schema import (
  ArrayType,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BlockId,
  BoolConst,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  ConstOperand,
  CopyOperand,
  DerefProj,
  EndLocalStmt,
  FieldProj,
  FixedArrayType,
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
  ProtoType,
  ReceiverKind,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TagRvalue,
  TraitUnionType,
  TypeDefId,
  TypeId,
  UnreachableTerm,
  UnwrapOptionalProj,
  UseRvalue,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


class _MirOptionalsLoweringMixin:
  """Lowers Sapphire optionals, `?.`, `??`, `if let`/`var`, and `guard`."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _interner: _TypeInterner
    _struct_by_def_id: dict[TypeDefId, _StructInfo]
    _trait_by_def_id: dict[TypeDefId, _TraitInfo]

    def _ensure_trait_info(
      self, sema_trait: SemaTraitType, node: ASTNode | None = None
    ) -> _TraitInfo: ...
    def _populate_trait_methods(self, info: _TraitInfo) -> None: ...
    def _lower_trait_method_on_lvalue(
      self,
      fb: _FunctionBuilder,
      call: CallNode,
      method_name: str,
      recv_lv: Lvalue,
      trait_def_id: TypeDefId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _span(self, node: ASTNode | None) -> MirSpan: ...
    def _error(
      self, message: str, node: ASTNode | None = None
    ) -> MirLoweringError: ...
    def _intern_sema_type(
      self, sema_type: SemaType | None, node: ASTNode | None = None
    ) -> TypeId: ...
    def _type_needs_drop(self, tid: TypeId) -> bool: ...
    def _is_string_like_tid(self, tid: TypeId) -> bool: ...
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
    def _emit_proto_field_ptr(
      self,
      fb: _FunctionBuilder,
      proto_lv: Lvalue,
      info: _StructInfo,
      field_idx: int,
      *,
      mutable: bool,
      span: MirSpan,
    ) -> tuple[Lvalue, TypeId]: ...
    def _emit_intrinsic_call(
      self,
      fb: _FunctionBuilder,
      intrinsic_name: str,
      args: tuple[Operand, ...],
      ret_tid: TypeId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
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
    def _lower_block(self, fb: _FunctionBuilder, block: ASTNode) -> None: ...
    def _lower_if(self, fb: _FunctionBuilder, stmt: IfNode) -> None: ...
    def _try_resolve_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _try_resolve_mut_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _lookup_struct_info(
      self, sema_struct: SemaStructType, node: ASTNode | None = None
    ) -> _StructInfo: ...
    def _resolve_instance_method(
      self, info: _StructInfo, method_name: str, node: ASTNode
    ) -> _FuncEntry: ...
    def _lower_ordered_call_args(
      self,
      fb: _FunctionBuilder,
      call: CallNode,
      entry: _FuncEntry,
      span: MirSpan,
      *,
      arg_slot_offset: int = 0,
    ) -> list[Operand]: ...
    def _emit_direct_call(
      self,
      fb: _FunctionBuilder,
      entry: _FuncEntry,
      args: tuple[Operand, ...],
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_array_method_on_lvalue(
      self,
      fb: _FunctionBuilder,
      call: CallNode,
      method: str,
      recv_lv: Lvalue,
      recv_tid: TypeId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_map_method_on_lvalue(
      self,
      fb: _FunctionBuilder,
      call: CallNode,
      method: str,
      recv_lv: Lvalue,
      recv_tid: TypeId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _try_lower_collection_get_mut_unwrap(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      span: MirSpan,
    ) -> tuple[Lvalue, TypeId, TypeId] | None: ...

  def _unwrap_optional_payload(
    self, opt_lv: Lvalue, inner_tid: TypeId
  ) -> tuple[Lvalue, TypeId]:
    """Unwraps `opt_lv`, dereferencing through `Optional<borrow var V>`."""
    unwrapped = Lvalue(
      local=opt_lv.local,
      projections=(*opt_lv.projections, UnwrapOptionalProj()),
      global_id=opt_lv.global_id,
    )
    inner_t = self._interner.get(inner_tid)
    if isinstance(inner_t, BorrowType):
      return (
        Lvalue(
          local=unwrapped.local,
          projections=(*unwrapped.projections, DerefProj()),
          global_id=unwrapped.global_id,
        ),
        inner_t.inner,
      )
    return unwrapped, inner_tid

  def _materialize_optional_lvalue(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    span: MirSpan,
    *,
    scope_owned: bool = False,
    prefer_mut: bool = False,
  ) -> tuple[Lvalue, TypeId, TypeId]:
    """Evaluates an optional expression into an addressable lvalue.

    Returns `(opt_lvalue, opt_type_id, inner_type_id)`. When *scope_owned* is
    True, any synthesized temporary optional is bound to the current lexical
    scope so borrowed `if let`/`guard` bindings cannot outlive it.
    """
    resolved = (
      self._try_resolve_mut_lvalue(fb, expr)
      if prefer_mut
      else self._try_resolve_lvalue(fb, expr)
    )
    if resolved is None and prefer_mut:
      resolved = self._try_resolve_lvalue(fb, expr)
    if resolved is not None:
      lv, tid = resolved
      mir_t = self._interner.get(tid)
      if isinstance(mir_t, OptionalType):
        return lv, tid, mir_t.inner
    op, tid = self._lower_expr(fb, expr)
    mir_t = self._interner.get(tid)
    if not isinstance(mir_t, OptionalType):
      raise self._error("Expected optional expression", expr)
    needs_drop = self._type_needs_drop(tid)
    loc = fb.alloc_local(tid, mutable=True, needs_drop=needs_drop, span=span)
    if needs_drop:
      if scope_owned:
        fb.start_owned_local(loc)
      else:
        fb.start_temp_local(loc)
    fb.emit(
      AssignStmt(lvalue=Lvalue(local=loc), rvalue=UseRvalue(op), span=span)
    )
    return Lvalue(local=loc), tid, mir_t.inner

  def _emit_tag_branch(
    self,
    fb: _FunctionBuilder,
    opt_lv: Lvalue,
    some_bb: BlockId,
    none_bb: BlockId,
    span: MirSpan,
  ) -> None:
    """Emits `tag(opt_lv)` and branches to `some_bb` if 1 or `none_bb` if 0."""
    tag_loc = fb.alloc_local(self._interner.int_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=tag_loc),
        rvalue=TagRvalue(lvalue=opt_lv),
        span=span,
      )
    )
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=tag_loc)),
        targets=(SwitchTarget(value=1, target=some_bb),),
        otherwise=none_bb,
      )
    )

  def _lower_coalesce(
    self,
    fb: _FunctionBuilder,
    expr: BinaryOpNode,
    expected_tid: TypeId | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers short-circuiting null-coalescing `lhs ?? rhs`."""
    opt_lv, _opt_tid, inner_tid = self._materialize_optional_lvalue(
      fb, expr.left, span
    )
    res_sema = self._ctx.get_type(expr)
    res_tid = (
      self._intern_sema_type(res_sema, expr)
      if res_sema is not None
      else (expected_tid if expected_tid is not None else inner_tid)
    )
    res_needs_drop = self._type_needs_drop(res_tid)
    res_loc = fb.alloc_local(
      res_tid, mutable=True, needs_drop=res_needs_drop, span=span
    )
    if res_needs_drop:
      fb.start_temp_local(res_loc)

    some_bb = fb.new_block()
    none_bb = fb.new_block()
    merge_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_lv, some_bb, none_bb, span)

    fb.switch_to(some_bb)
    unwrapped_lv = Lvalue(
      local=opt_lv.local,
      projections=(*opt_lv.projections, UnwrapOptionalProj()),
      global_id=opt_lv.global_id,
    )
    some_op, _ = self._coerce_operand(
      fb, CopyOperand(unwrapped_lv), inner_tid, res_tid, span
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(some_op), span=span
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(none_bb)
    with fb.temp_scope():
      rhs_op, rhs_tid = self._lower_expr(fb, expr.right, expected_tid=res_tid)
      rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, res_tid, span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(rhs_op), span=span
        )
      )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    out_op: Operand = (
      MoveOperand(Lvalue(local=res_loc))
      if res_needs_drop
      else CopyOperand(Lvalue(local=res_loc))
    )
    return out_op, res_tid

  def _is_none_literal(self, node: ASTNode) -> bool:
    return isinstance(node, LiteralNode) and node.lit_type == "none"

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

    # General path: coerce both sides to a common Optional<T>, compare tags,
    # then compare unwrapped payloads only when both are present.
    lhs_op, lhs_tid = self._lower_expr(fb, expr.left)
    rhs_op, rhs_tid = self._lower_expr(fb, expr.right)
    opt_tid = (
      lhs_tid
      if isinstance(self._interner.get(lhs_tid), OptionalType)
      else rhs_tid
    )
    lhs_op, _ = self._coerce_operand(fb, lhs_op, lhs_tid, opt_tid, span)
    rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, opt_tid, span)
    opt_needs_drop = self._type_needs_drop(opt_tid)
    lhs_loc = fb.alloc_local(
      opt_tid, mutable=False, needs_drop=opt_needs_drop, span=span
    )
    rhs_loc = fb.alloc_local(
      opt_tid, mutable=False, needs_drop=opt_needs_drop, span=span
    )
    if opt_needs_drop:
      fb.start_temp_local(lhs_loc)
      fb.start_temp_local(rhs_loc)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=lhs_loc), rvalue=UseRvalue(lhs_op), span=span
      )
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=rhs_loc), rvalue=UseRvalue(rhs_op), span=span
      )
    )
    return self._emit_two_optional_eq(fb, lhs_loc, rhs_loc, want_eq, span)

  def _emit_two_optional_eq(
    self,
    fb: _FunctionBuilder,
    lhs_loc: int,
    rhs_loc: int,
    want_eq: bool,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    bool_id = self._interner.bool_id
    res_loc = fb.alloc_local(bool_id, mutable=True, span=span)
    l_some_bb = fb.new_block()
    l_none_bb = fb.new_block()
    both_some_bb = fb.new_block()
    diff_bb = fb.new_block()
    both_none_bb = fb.new_block()
    merge_bb = fb.new_block()

    self._emit_tag_branch(fb, Lvalue(local=lhs_loc), l_some_bb, l_none_bb, span)
    fb.switch_to(l_some_bb)
    self._emit_tag_branch(
      fb, Lvalue(local=rhs_loc), both_some_bb, diff_bb, span
    )
    fb.switch_to(l_none_bb)
    self._emit_tag_branch(
      fb, Lvalue(local=rhs_loc), diff_bb, both_none_bb, span
    )

    fb.switch_to(both_none_bb)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=UseRvalue(ConstOperand(BoolConst(want_eq), bool_id)),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(diff_bb)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=UseRvalue(ConstOperand(BoolConst(not want_eq), bool_id)),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(both_some_bb)
    self._emit_unwrapped_payload_eq(
      fb, lhs_loc, rhs_loc, res_loc, want_eq, span
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    return CopyOperand(Lvalue(local=res_loc)), bool_id

  def _emit_unwrapped_payload_eq(
    self,
    fb: _FunctionBuilder,
    lhs_loc: int,
    rhs_loc: int,
    res_loc: int,
    want_eq: bool,
    span: MirSpan,
  ) -> None:
    opt_t = self._interner.get(fb.locals[lhs_loc].type_id)
    inner_tid = opt_t.inner if isinstance(opt_t, OptionalType) else None
    lhs_unwrapped = CopyOperand(
      Lvalue(local=lhs_loc, projections=(UnwrapOptionalProj(),))
    )
    rhs_unwrapped = CopyOperand(
      Lvalue(local=rhs_loc, projections=(UnwrapOptionalProj(),))
    )
    if inner_tid is not None and self._is_string_like_tid(inner_tid):
      eq_op, _ = self._emit_string_eq(
        fb,
        lhs_unwrapped,
        inner_tid,
        rhs_unwrapped,
        inner_tid,
        want_eq=want_eq,
        span=span,
      )
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(eq_op), span=span
        )
      )
      return
    if inner_tid is not None and isinstance(
      self._interner.get(inner_tid), StructType
    ):
      eq_op, _ = self._emit_struct_eq(
        fb,
        lhs_unwrapped,
        rhs_unwrapped,
        inner_tid,
        want_eq=want_eq,
        span=span,
      )
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(eq_op), span=span
        )
      )
      return
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=BinaryOpRvalue(
          op=BinOp.EQ if want_eq else BinOp.NE,
          lhs=lhs_unwrapped,
          rhs=rhs_unwrapped,
        ),
        span=span,
      )
    )

  def _lower_optional_member_some(
    self,
    fb: _FunctionBuilder,
    expr: MemberAccessNode,
    unwrapped_lv: Lvalue,
    inner_tid: TypeId,
    inner_mir_t: StructType | ProtoType,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Reads `expr.member` from an already-unwrapped Struct or Proto lvalue."""
    if isinstance(inner_mir_t, ProtoType) and expr.member == "__proto__":
      return self._emit_intrinsic_call(
        fb,
        "ProtoGetParent",
        (BorrowOperand(unwrapped_lv),),
        self._interner.intern(OptionalType(inner=inner_tid)),
        None,
        span,
      )
    info = self._struct_by_def_id[inner_mir_t.def_id]
    field_idx = info.field_index.get(expr.member)
    if field_idx is None:
      raise self._error(
        f"Field '{expr.member}' not found on struct '{info.mir_name}'", expr
      )
    field_tid = info.field_types[expr.member]
    if isinstance(inner_mir_t, ProtoType):
      field_lv, field_tid = self._emit_proto_field_ptr(
        fb, unwrapped_lv, info, field_idx, mutable=False, span=span
      )
    else:
      field_lv = Lvalue(
        local=unwrapped_lv.local,
        projections=(*unwrapped_lv.projections, FieldProj(index=field_idx)),
        global_id=unwrapped_lv.global_id,
      )
    return CopyOperand(field_lv), field_tid

  def _lower_optional_member_access(
    self, fb: _FunctionBuilder, expr: MemberAccessNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    """Lowers optional field chaining `receiver?.field`."""
    opt_lv, _opt_tid, inner_tid = self._materialize_optional_lvalue(
      fb, expr.receiver, span
    )
    inner_mir_t = self._interner.get(inner_tid)
    if not isinstance(inner_mir_t, (StructType, ProtoType)):
      raise self._error(
        f"Optional field access '.{expr.member}' requires Optional<Struct>",
        expr,
      )
    res_tid = self._intern_sema_type(self._ctx.get_type(expr), expr)
    res_needs_drop = self._type_needs_drop(res_tid)
    res_loc = fb.alloc_local(
      res_tid, mutable=True, needs_drop=res_needs_drop, span=span
    )
    if res_needs_drop:
      fb.start_temp_local(res_loc)

    some_bb = fb.new_block()
    none_bb = fb.new_block()
    merge_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_lv, some_bb, none_bb, span)

    fb.switch_to(some_bb)
    unwrapped_lv = Lvalue(
      local=opt_lv.local,
      projections=(*opt_lv.projections, UnwrapOptionalProj()),
      global_id=opt_lv.global_id,
    )
    val_op, field_tid = self._lower_optional_member_some(
      fb, expr, unwrapped_lv, inner_tid, inner_mir_t, span
    )
    val_op, _ = self._coerce_operand(fb, val_op, field_tid, res_tid, span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(val_op), span=span
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(none_bb)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=UseRvalue(ConstOperand(NoneConst(), res_tid)),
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
    return out_op, res_tid

  def _is_mutating_optional_method(
    self, callee: MemberAccessNode, call: CallNode
  ) -> bool:
    """Returns True when `receiver?.method(...)` mutates its receiver."""
    recv_sema = self._ctx.get_type(callee.receiver)
    inner_sema = (
      recv_sema.base_type if isinstance(recv_sema, SemaOptionalType) else None
    )
    if isinstance(inner_sema, SemaStructType):
      info = self._lookup_struct_info(inner_sema, call)
      entry = self._resolve_instance_method(info, callee.member, call)
      return entry.self_mutable
    if isinstance(inner_sema, SemaTraitType):
      t_info = self._ensure_trait_info(inner_sema, call)
      self._populate_trait_methods(t_info)
      m_idx = t_info.method_index.get(callee.member)
      if m_idx is not None:
        return t_info.method_sigs[m_idx].receiver_kind == ReceiverKind.MUTABLE
      return False
    mut_methods = {
      "push",
      "pop",
      "insert",
      "remove",
      "clear",
      "swap",
      "get_or_insert",
    }
    if callee.member in mut_methods:
      return True
    if callee.member in ("reverse", "sort"):
      return any(arg.name == "in_place" for arg in call.arguments)
    return False

  def _dispatch_optional_receiver_method(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    unwrapped_lv: Lvalue,
    inner_tid: TypeId,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Dispatches the inner method call inside the `some` branch of `?.`."""
    inner_mir_t = self._interner.get(inner_tid)
    if isinstance(inner_mir_t, (StructType, ProtoType)):
      info = self._struct_by_def_id[inner_mir_t.def_id]
      entry = self._resolve_instance_method(info, callee.member, call)
      self_op: Operand = (
        BorrowVarOperand(unwrapped_lv)
        if entry.self_mutable
        else BorrowOperand(unwrapped_lv)
      )
      args = self._lower_ordered_call_args(fb, call, entry, span)
      return self._emit_direct_call(fb, entry, (self_op, *args), None, span)
    if isinstance(inner_mir_t, TraitUnionType):
      return self._lower_trait_method_on_lvalue(
        fb, call, callee.member, unwrapped_lv, inner_mir_t.def_id, None, span
      )
    if isinstance(inner_mir_t, (ArrayType, FixedArrayType)):
      return self._lower_array_method_on_lvalue(
        fb, call, callee.member, unwrapped_lv, inner_tid, None, span
      )
    if isinstance(inner_mir_t, MapType):
      return self._lower_map_method_on_lvalue(
        fb, call, callee.member, unwrapped_lv, inner_tid, None, span
      )
    raise self._error(
      f"Optional method call '.{callee.member}()' is not supported on "
      f"'{inner_mir_t}'",
      call,
    )

  def _lower_optional_method_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers optional method chaining `receiver?.method(args...)`."""
    prefer_mut = self._is_mutating_optional_method(callee, call)
    opt_lv, _opt_tid, raw_inner_tid = self._materialize_optional_lvalue(
      fb, callee.receiver, span, prefer_mut=prefer_mut
    )
    res_tid = self._intern_sema_type(self._ctx.get_type(call), call)
    res_needs_drop = self._type_needs_drop(res_tid)
    if dest_lvalue is not None:
      dest = dest_lvalue
    else:
      dest_loc = fb.alloc_local(
        res_tid, mutable=True, needs_drop=res_needs_drop, span=span
      )
      if res_needs_drop:
        fb.start_temp_local(dest_loc)
      dest = Lvalue(local=dest_loc)

    some_bb = fb.new_block()
    none_bb = fb.new_block()
    merge_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_lv, some_bb, none_bb, span)

    fb.switch_to(some_bb)
    unwrapped_lv, inner_tid = self._unwrap_optional_payload(
      opt_lv, raw_inner_tid
    )
    ret_op, ret_tid = self._dispatch_optional_receiver_method(
      fb, call, callee, unwrapped_lv, inner_tid, span
    )
    if isinstance(self._interner.get(res_tid), OptionalType):
      coerced_op, _ = self._coerce_operand(fb, ret_op, ret_tid, res_tid, span)
      fb.emit(AssignStmt(lvalue=dest, rvalue=UseRvalue(coerced_op), span=span))
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(none_bb)
    if isinstance(self._interner.get(res_tid), OptionalType):
      fb.emit(
        AssignStmt(
          lvalue=dest,
          rvalue=UseRvalue(ConstOperand(NoneConst(), res_tid)),
          span=span,
        )
      )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    out_op: Operand = (
      MoveOperand(dest)
      if dest_lvalue is None and res_needs_drop
      else CopyOperand(dest)
    )
    return out_op, res_tid

  def _lower_assert_not_none_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `std.testing.assert_not_none(opt)` into tag check + unwrap."""
    opt_lv, _opt_tid, inner_tid = self._materialize_optional_lvalue(
      fb, call.arguments[0].expr, span
    )
    ok_bb = fb.new_block()
    fail_bb = fb.new_block()
    self._emit_tag_branch(fb, opt_lv, ok_bb, fail_bb, span)

    fb.switch_to(fail_bb)
    fb.terminate(
      PanicTerm(
        message="assert_not_none failed: value was none",
        span=span,
      )
    )

    fb.switch_to(ok_bb)
    unwrapped_lv = Lvalue(
      local=opt_lv.local,
      projections=(*opt_lv.projections, UnwrapOptionalProj()),
      global_id=opt_lv.global_id,
    )
    return CopyOperand(unwrapped_lv), inner_tid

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

    opt_lv, _opt_tid, inner_tid = self._materialize_optional_lvalue(
      fb, binding.expr, span, scope_owned=True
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

    for clause in stmt.clauses:
      if clause.binding is not None:
        self._lower_header_binding(fb, clause.binding, else_bb)
      elif clause.condition is not None:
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
    after_bb = fb.new_block()
    fb.terminate(GotoTerm(target=after_bb))

    fb.switch_to(else_bb)
    self._lower_block(fb, stmt.else_block)
    if not fb.is_terminated():
      fb.terminate(UnreachableTerm())

    fb.switch_to(after_bb)

  def _is_optional_sema_type(self, sema_t: SemaType | None) -> bool:
    return isinstance(sema_t, SemaOptionalType)
