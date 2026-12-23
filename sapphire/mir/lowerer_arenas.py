"""Lexical `Arena`, `proto` CoW delegation, `clone`, and struct `==` lowering.

Provides `_MirArenasLoweringMixin` for Phase 5C:

- `Arena()` (`@intrinsic(ArenaInit)`) and `arena.reset()`
  (`@intrinsic(ArenaReset)`).
- `Proto { ... } in arena` (`@intrinsic(ProtoAlloc)`).
- `clone base [in arena] [{ self.field = ...; }]` (`CloneProtoRvalue` + scoped
  `self` initializer block).
- `p.field` reads (`@intrinsic(ProtoFieldPtr)`), nested CoW mutations
  (`@intrinsic(ProtoFieldPtrMut)`), direct overwrites
  (`@intrinsic(ProtoSetField)`), and `p.__proto__`
  (`@intrinsic(ProtoGetParent)`).
- Structural equality (`==` / `!=`) on value `StructType`s.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ASTNode,
  CloneNode,
  MemberAccessNode,
  StructInitializerNode,
)
from sapphire.semantics.types import StructType as SemaStructType
from sapphire.semantics.types import Type as SemaType

from .lowerer_state import (
  MirLoweringError,
  _FunctionBuilder,
  _StructInfo,
  _TypeInterner,
)
from .schema import (
  ArrayType,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BoolConst,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  CloneProtoRvalue,
  ConstOperand,
  CopyOperand,
  DerefProj,
  FieldProj,
  GotoTerm,
  IntConst,
  Lvalue,
  MapType,
  MirSpan,
  Operand,
  OptionalType,
  ProtoType,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TypeDefId,
  TypeId,
  UnaryOpRvalue,
  UnOp,
  UseRvalue,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


class _MirArenasLoweringMixin:
  """Lowers `Arena`, `proto`, `clone`, and structural struct equality."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _interner: _TypeInterner
    _struct_by_def_id: dict[TypeDefId, _StructInfo]

    def _span(self, node: ASTNode | None) -> MirSpan: ...
    def _error(
      self, message: str, node: ASTNode | None = None
    ) -> MirLoweringError: ...
    def _intern_sema_type(
      self, sema_type: SemaType | None, node: ASTNode | None = None
    ) -> TypeId: ...
    def _is_string_like_tid(self, tid: TypeId) -> bool: ...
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
    def _try_resolve_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _try_resolve_mut_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _borrow_expr(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      *,
      mutable: bool,
      span: MirSpan,
      expected_inner_tid: TypeId | None = None,
    ) -> Operand: ...
    def _materialize_temp_local(
      self,
      fb: _FunctionBuilder,
      op: Operand,
      tid: TypeId,
      span: MirSpan,
      *,
      scope_owned: bool = False,
    ) -> Lvalue: ...
    def _emit_intrinsic_call(
      self,
      fb: _FunctionBuilder,
      intrinsic_name: str,
      args: tuple[Operand, ...],
      ret_tid: TypeId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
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

  def _lower_arena_init(
    self,
    fb: _FunctionBuilder,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `Arena()` into `@intrinsic(ArenaInit)`."""
    from .schema import ArenaType

    arena_tid = self._interner.intern(ArenaType())
    return self._emit_intrinsic_call(
      fb, "ArenaInit", (), arena_tid, dest_lvalue, span
    )

  def _lower_arena_reset(
    self,
    fb: _FunctionBuilder,
    receiver: ASTNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `arena.reset()` into `@intrinsic(ArenaReset)`."""
    arena_b = self._borrow_expr(fb, receiver, mutable=True, span=span)
    return self._emit_intrinsic_call(
      fb, "ArenaReset", (arena_b,), self._interner.void_id, dest_lvalue, span
    )

  def _lower_proto_alloc(
    self,
    fb: _FunctionBuilder,
    expr: StructInitializerNode,
    info: _StructInfo,
    ordered_ops: tuple[Operand, ...],
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `Proto { ... } in arena` into `@intrinsic(ProtoAlloc)`."""
    if expr.arena_expr is None:
      raise self._error(
        f"Prototype '{info.mir_name}' instantiation requires "
        "an 'in arena' clause",
        expr,
      )
    arena_b = self._borrow_expr(fb, expr.arena_expr, mutable=True, span=span)
    return self._emit_intrinsic_call(
      fb, "ProtoAlloc", (arena_b, *ordered_ops), info.type_id, None, span
    )

  def _lower_clone_expr(
    self, fb: _FunctionBuilder, expr: CloneNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    """Lowers `clone base [in arena] [{ self.x = ...; }]`."""
    base_op, proto_tid = self._lower_expr(fb, expr.expr)
    arena_lv: Lvalue | None = None
    if expr.arena_expr is not None:
      resolved = self._try_resolve_mut_lvalue(fb, expr.arena_expr)
      if resolved is None:
        raise self._error(
          "clone 'in arena' target must be an Arena lvalue", expr
        )
      arena_lv = resolved[0]

    clone_loc = fb.alloc_local(
      proto_tid, mutable=True, needs_drop=False, span=span
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=clone_loc),
        rvalue=CloneProtoRvalue(proto=base_op, arena=arena_lv, overrides=()),
        span=span,
      )
    )
    if expr.initializer_block:
      # Bind `self` in a nested scope to the fresh clone so `self.field = ...`
      # mutations inside the initializer block shadow fields on `clone_loc`.
      fb.push_scope()
      fb.scopes[-1]["self"] = clone_loc
      self._lower_block_stmts(fb, expr.initializer_block)
      fb.pop_scope()
    return CopyOperand(Lvalue(local=clone_loc)), proto_tid

  def _emit_proto_field_ptr(
    self,
    fb: _FunctionBuilder,
    proto_lv: Lvalue,
    info: _StructInfo,
    field_idx: int,
    *,
    mutable: bool,
    span: MirSpan,
  ) -> tuple[Lvalue, TypeId]:
    """Resolves a proto field pointer via `ProtoFieldPtr[Mut]`."""
    field_name = info.field_order[field_idx]
    field_tid = info.field_types[field_name]
    borrow_tid = self._interner.intern(
      BorrowType(inner=field_tid, mutable=mutable)
    )
    ptr_loc = fb.alloc_local(borrow_tid, mutable=False, span=span)
    intrinsic = "ProtoFieldPtrMut" if mutable else "ProtoFieldPtr"
    proto_arg: Operand = (
      BorrowVarOperand(proto_lv) if mutable else BorrowOperand(proto_lv)
    )
    idx_const = ConstOperand(IntConst(field_idx), self._interner.int_id)
    self._emit_intrinsic_call(
      fb,
      intrinsic,
      (proto_arg, idx_const),
      borrow_tid,
      Lvalue(local=ptr_loc),
      span,
    )
    return Lvalue(local=ptr_loc, projections=(DerefProj(),)), field_tid

  def _try_lower_proto_field_assign(
    self,
    fb: _FunctionBuilder,
    target: MemberAccessNode,
    rhs_expr: ASTNode,
    span: MirSpan,
  ) -> bool:
    """Lowers direct `proto.field = rhs` via `@intrinsic(ProtoSetField)`."""
    if target.is_optional:
      return False
    recv_sema = self._ctx.get_type(target.receiver)
    if not (isinstance(recv_sema, SemaStructType) and recv_sema.is_prototype):
      return False
    resolved = self._try_resolve_mut_lvalue(fb, target.receiver)
    if resolved is None:
      return False
    proto_lv, proto_tid = resolved
    proto_t = self._interner.get(proto_tid)
    if not isinstance(proto_t, ProtoType):
      return False
    info = self._struct_by_def_id[proto_t.def_id]
    field_idx = info.field_index.get(target.member)
    if field_idx is None:
      return False
    field_tid = info.field_types[target.member]
    val_op, val_tid = self._lower_expr(fb, rhs_expr, expected_tid=field_tid)
    val_op, _ = self._coerce_operand(fb, val_op, val_tid, field_tid, span)
    idx_const = ConstOperand(IntConst(field_idx), self._interner.int_id)
    self._emit_intrinsic_call(
      fb,
      "ProtoSetField",
      (BorrowVarOperand(proto_lv), idx_const, val_op),
      self._interner.void_id,
      None,
      span,
    )
    return True

  def _lower_proto_get_parent(
    self, fb: _FunctionBuilder, expr: MemberAccessNode, span: MirSpan
  ) -> tuple[Operand, TypeId]:
    """Lowers `p.__proto__` into `@intrinsic(ProtoGetParent)`."""
    resolved = self._try_resolve_lvalue(fb, expr.receiver)
    if resolved is not None:
      proto_lv, proto_tid = resolved
    else:
      proto_op, proto_tid = self._lower_expr(fb, expr.receiver)
      proto_lv = self._materialize_temp_local(fb, proto_op, proto_tid, span)
    opt_tid = self._interner.intern(OptionalType(inner=proto_tid))
    return self._emit_intrinsic_call(
      fb, "ProtoGetParent", (BorrowOperand(proto_lv),), opt_tid, None, span
    )

  def _emit_struct_eq(
    self,
    fb: _FunctionBuilder,
    lhs_op: Operand,
    rhs_op: Operand,
    struct_tid: TypeId,
    *,
    want_eq: bool,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers structural `==` / `!=` on `StructType` field by field."""
    bool_id = self._interner.bool_id
    struct_t = self._interner.get(struct_tid)
    assert isinstance(struct_t, StructType)
    info = self._struct_by_def_id[struct_t.def_id]

    lhs_lv = self._materialize_temp_local(fb, lhs_op, struct_tid, span)
    rhs_lv = self._materialize_temp_local(fb, rhs_op, struct_tid, span)
    res_loc = fb.alloc_local(bool_id, mutable=True, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=UseRvalue(ConstOperand(BoolConst(True), bool_id)),
        span=span,
      )
    )
    done_bb = fb.new_block()
    for idx, fname in enumerate(info.field_order):
      ftid = info.field_types[fname]
      flhs = CopyOperand(
        Lvalue(
          local=lhs_lv.local,
          projections=(*lhs_lv.projections, FieldProj(idx)),
        )
      )
      frhs = CopyOperand(
        Lvalue(
          local=rhs_lv.local,
          projections=(*rhs_lv.projections, FieldProj(idx)),
        )
      )
      eq_op = self._emit_field_eq_value(fb, flhs, frhs, ftid, span)
      next_bb = fb.new_block()
      false_bb = fb.new_block()
      fb.terminate(
        SwitchTerm(
          value=eq_op,
          targets=(SwitchTarget(value=1, target=next_bb),),
          otherwise=false_bb,
        )
      )
      fb.switch_to(false_bb)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc),
          rvalue=UseRvalue(ConstOperand(BoolConst(False), bool_id)),
          span=span,
        )
      )
      fb.terminate(GotoTerm(target=done_bb))
      fb.switch_to(next_bb)
    fb.terminate(GotoTerm(target=done_bb))
    fb.switch_to(done_bb)

    if want_eq:
      return CopyOperand(Lvalue(local=res_loc)), bool_id
    inv_loc = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=inv_loc),
        rvalue=UnaryOpRvalue(
          op=UnOp.NOT, operand=CopyOperand(Lvalue(local=res_loc))
        ),
        span=span,
      )
    )
    return CopyOperand(Lvalue(local=inv_loc)), bool_id

  def _emit_field_eq_value(
    self,
    fb: _FunctionBuilder,
    lhs_op: Operand,
    rhs_op: Operand,
    ftid: TypeId,
    span: MirSpan,
  ) -> Operand:
    """Compares two field operands of identical *ftid* for equality."""
    ft = self._interner.get(ftid)
    if self._is_string_like_tid(ftid):
      op, _ = self._emit_string_eq(
        fb, lhs_op, ftid, rhs_op, ftid, want_eq=True, span=span
      )
      return op
    if isinstance(ft, (ArrayType, MapType)):
      op, _ = self._emit_collection_eq(
        fb, lhs_op, ftid, rhs_op, ftid, want_eq=True, span=span
      )
      return op
    if isinstance(ft, StructType):
      op, _ = self._emit_struct_eq(
        fb, lhs_op, rhs_op, ftid, want_eq=True, span=span
      )
      return op
    tmp = fb.alloc_local(self._interner.bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=tmp),
        rvalue=BinaryOpRvalue(op=BinOp.EQ, lhs=lhs_op, rhs=rhs_op),
        span=span,
      )
    )
    return CopyOperand(Lvalue(local=tmp))
