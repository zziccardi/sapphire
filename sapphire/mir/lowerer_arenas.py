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
  _TraitInfo,
  _TypeInterner,
)
from .schema import (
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
  FixedArrayType,
  GotoTerm,
  IndexProj,
  IntConst,
  Lvalue,
  MirSpan,
  Operand,
  OptionalType,
  ProtoType,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TagRvalue,
  TraitUnionType,
  TraitVariantProj,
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
    _trait_by_def_id: dict[TypeDefId, _TraitInfo]

    def _span(self, node: ASTNode | None) -> MirSpan: ...
    def _error(
      self, message: str, node: ASTNode | None = None
    ) -> MirLoweringError: ...
    def _intern_sema_type(
      self, sema_type: SemaType | None, node: ASTNode | None = None
    ) -> TypeId: ...
    def _is_string_like_tid(self, tid: TypeId) -> bool: ...
    def _emit_value_eq(
      self,
      fb: _FunctionBuilder,
      lhs_op: Operand,
      rhs_op: Operand,
      tid: TypeId,
      *,
      want_eq: bool,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _emit_tag_branch(
      self,
      fb: _FunctionBuilder,
      opt_lv: Lvalue,
      some_bb: int,
      none_bb: int,
      span: MirSpan,
    ) -> None: ...
    def _unwrap_optional_payload(
      self, opt_lv: Lvalue, inner_tid: TypeId
    ) -> tuple[Lvalue, TypeId]: ...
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
      # Bind `self` in a nested scope to the fresh clone and clear any
      # enclosing struct method's `self_struct` so it does not shadow the proto.
      saved_self_struct = fb.self_struct
      fb.self_struct = None
      fb.push_scope()
      fb.scopes[-1]["self"] = clone_loc
      try:
        self._lower_block_stmts(fb, expr.initializer_block)
      finally:
        fb.pop_scope()
        fb.self_struct = saved_self_struct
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
          global_id=lhs_lv.global_id,
        )
      )
      frhs = CopyOperand(
        Lvalue(
          local=rhs_lv.local,
          projections=(*rhs_lv.projections, FieldProj(idx)),
          global_id=rhs_lv.global_id,
        )
      )
      with fb.temp_scope():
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

  def _emit_trait_union_eq(
    self,
    fb: _FunctionBuilder,
    lhs_op: Operand,
    rhs_op: Operand,
    trait_tid: TypeId,
    *,
    want_eq: bool,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers structural `==` / `!=` on closed-world `TraitUnionType`."""
    bool_id = self._interner.bool_id
    int_id = self._interner.int_id
    trait_t = self._interner.get(trait_tid)
    assert isinstance(trait_t, TraitUnionType)
    t_info = self._trait_by_def_id[trait_t.def_id]

    lhs_lv = self._materialize_temp_local(fb, lhs_op, trait_tid, span)
    rhs_lv = self._materialize_temp_local(fb, rhs_op, trait_tid, span)
    res_loc = fb.alloc_local(bool_id, mutable=True, span=span)
    false_c = ConstOperand(BoolConst(False), bool_id)
    fb.emit(AssignStmt(Lvalue(res_loc), UseRvalue(false_c), span=span))
    l_tag = fb.alloc_local(int_id, mutable=False, span=span)
    r_tag = fb.alloc_local(int_id, mutable=False, span=span)
    fb.emit(AssignStmt(Lvalue(l_tag), TagRvalue(lhs_lv), span=span))
    fb.emit(AssignStmt(Lvalue(r_tag), TagRvalue(rhs_lv), span=span))
    same_tag = fb.alloc_local(bool_id, mutable=False, span=span)
    tag_eq = BinaryOpRvalue(
      BinOp.EQ, CopyOperand(Lvalue(l_tag)), CopyOperand(Lvalue(r_tag))
    )
    fb.emit(AssignStmt(Lvalue(same_tag), tag_eq, span=span))
    done_bb = fb.new_block()
    dispatch_bb = fb.new_block()
    fb.terminate(
      SwitchTerm(
        CopyOperand(Lvalue(same_tag)),
        (SwitchTarget(1, dispatch_bb),),
        done_bb,
      )
    )
    fb.switch_to(dispatch_bb)
    arm_bbs = [fb.new_block() for _ in t_info.implementors]
    targets = tuple(SwitchTarget(i, bb) for i, bb in enumerate(arm_bbs))
    fb.terminate(SwitchTerm(CopyOperand(Lvalue(l_tag)), targets, done_bb))
    for idx, (impl_def_id, arm_bb) in enumerate(
      zip(t_info.implementors, arm_bbs, strict=True)
    ):
      fb.switch_to(arm_bb)
      impl_tid = self._struct_by_def_id[impl_def_id].type_id
      lhs_v = CopyOperand(
        Lvalue(
          lhs_lv.local, (*lhs_lv.projections, TraitVariantProj(idx)),
          lhs_lv.global_id,
        )
      )
      rhs_v = CopyOperand(
        Lvalue(
          rhs_lv.local, (*rhs_lv.projections, TraitVariantProj(idx)),
          rhs_lv.global_id,
        )
      )
      with fb.temp_scope():
        eq_op = self._emit_field_eq_value(fb, lhs_v, rhs_v, impl_tid, span)
      fb.emit(AssignStmt(Lvalue(res_loc), UseRvalue(eq_op), span=span))
      fb.terminate(GotoTerm(target=done_bb))

    fb.switch_to(done_bb)
    if want_eq:
      return CopyOperand(Lvalue(res_loc)), bool_id
    inv_loc = fb.alloc_local(bool_id, mutable=False, span=span)
    inv_rv = UnaryOpRvalue(UnOp.NOT, CopyOperand(Lvalue(res_loc)))
    fb.emit(AssignStmt(Lvalue(inv_loc), inv_rv, span=span))
    return CopyOperand(Lvalue(inv_loc)), bool_id

  def _emit_field_eq_value(
    self,
    fb: _FunctionBuilder,
    lhs_op: Operand,
    rhs_op: Operand,
    ftid: TypeId,
    span: MirSpan,
  ) -> Operand:
    """Compares two field operands of identical *ftid* for equality."""
    op, _ = self._emit_value_eq(
      fb, lhs_op, rhs_op, ftid, want_eq=True, span=span
    )
    return op

  def _emit_fixed_array_eq_loop(
    self,
    fb: _FunctionBuilder,
    lhs_lv: Lvalue,
    rhs_lv: Lvalue,
    arr_t: FixedArrayType,
    res_loc: int,
    span: MirSpan,
  ) -> None:
    """Emits the elementwise comparison loop for `_emit_fixed_array_eq`."""
    bool_id, int_id = self._interner.bool_id, self._interner.int_id
    idx_loc = fb.alloc_local(int_id, mutable=True, span=span)
    idx_lv = Lvalue(local=idx_loc)
    fb.emit(
      AssignStmt(
        lvalue=idx_lv, rvalue=UseRvalue(ConstOperand(IntConst(0), int_id)),
        span=span,
      )
    )
    head_bb, body_bb = fb.new_block(), fb.new_block()
    step_bb, false_bb, done_bb = fb.new_block(), fb.new_block(), fb.new_block()
    fb.terminate(GotoTerm(target=head_bb))

    fb.switch_to(head_bb)
    cond_loc = fb.alloc_local(bool_id, mutable=False, span=span)
    cond_rv = BinaryOpRvalue(
      op=BinOp.LT,
      lhs=CopyOperand(idx_lv),
      rhs=ConstOperand(IntConst(arr_t.length), int_id),
    )
    cond_lv = Lvalue(local=cond_loc)
    fb.emit(AssignStmt(lvalue=cond_lv, rvalue=cond_rv, span=span))
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(cond_lv),
        targets=(SwitchTarget(value=1, target=body_bb),),
        otherwise=done_bb,
      )
    )

    fb.switch_to(body_bb)
    el_lhs = CopyOperand(
      Lvalue(
        local=lhs_lv.local,
        projections=(*lhs_lv.projections, IndexProj(local=idx_loc)),
        global_id=lhs_lv.global_id,
      )
    )
    el_rhs = CopyOperand(
      Lvalue(
        local=rhs_lv.local,
        projections=(*rhs_lv.projections, IndexProj(local=idx_loc)),
        global_id=rhs_lv.global_id,
      )
    )
    with fb.temp_scope():
      eq_op, _ = self._emit_value_eq(
        fb, el_lhs, el_rhs, arr_t.elem, want_eq=True, span=span
      )
    fb.terminate(
      SwitchTerm(
        value=eq_op,
        targets=(SwitchTarget(value=1, target=step_bb),),
        otherwise=false_bb,
      )
    )

    fb.switch_to(step_bb)
    one = ConstOperand(IntConst(1), int_id)
    step_rv = BinaryOpRvalue(op=BinOp.ADD, lhs=CopyOperand(idx_lv), rhs=one)
    fb.emit(AssignStmt(lvalue=idx_lv, rvalue=step_rv, span=span))
    fb.terminate(GotoTerm(target=head_bb))

    fb.switch_to(false_bb)
    res_lv = Lvalue(local=res_loc)
    false_rv = UseRvalue(ConstOperand(BoolConst(False), bool_id))
    fb.emit(AssignStmt(lvalue=res_lv, rvalue=false_rv, span=span))
    fb.terminate(GotoTerm(target=done_bb))
    fb.switch_to(done_bb)

  def _emit_fixed_array_eq(
    self,
    fb: _FunctionBuilder,
    lhs_op: Operand,
    rhs_op: Operand,
    arr_tid: TypeId,
    *,
    want_eq: bool,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers structural `==` / `!=` on `FixedArrayType` element by element."""
    arr_t = self._interner.get(arr_tid)
    assert isinstance(arr_t, FixedArrayType)
    bool_id = self._interner.bool_id
    lhs_lv = self._materialize_temp_local(fb, lhs_op, arr_tid, span)
    rhs_lv = self._materialize_temp_local(fb, rhs_op, arr_tid, span)
    res_loc = fb.alloc_local(bool_id, mutable=True, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=UseRvalue(ConstOperand(BoolConst(True), bool_id)),
        span=span,
      )
    )
    self._emit_fixed_array_eq_loop(fb, lhs_lv, rhs_lv, arr_t, res_loc, span)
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

  def _emit_two_optional_eq(
    self,
    fb: _FunctionBuilder,
    lhs_lv: Lvalue,
    rhs_lv: Lvalue,
    opt_tid: TypeId,
    want_eq: bool,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Compares two already-materialized `Optional<T>` lvalues structurally."""
    bool_id = self._interner.bool_id
    res_loc = fb.alloc_local(bool_id, mutable=True, span=span)
    l_some_bb, l_none_bb = fb.new_block(), fb.new_block()
    both_some_bb, diff_bb = fb.new_block(), fb.new_block()
    both_none_bb, merge_bb = fb.new_block(), fb.new_block()

    self._emit_tag_branch(fb, lhs_lv, l_some_bb, l_none_bb, span)
    fb.switch_to(l_some_bb)
    self._emit_tag_branch(fb, rhs_lv, both_some_bb, diff_bb, span)
    fb.switch_to(l_none_bb)
    self._emit_tag_branch(fb, rhs_lv, diff_bb, both_none_bb, span)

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
    with fb.temp_scope():
      self._emit_unwrapped_payload_eq(
        fb, lhs_lv, rhs_lv, opt_tid, res_loc, want_eq, span
      )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    return CopyOperand(Lvalue(local=res_loc)), bool_id

  def _emit_unwrapped_payload_eq(
    self,
    fb: _FunctionBuilder,
    lhs_lv: Lvalue,
    rhs_lv: Lvalue,
    opt_tid: TypeId,
    res_loc: int,
    want_eq: bool,
    span: MirSpan,
  ) -> None:
    """Compares unwrapped payloads of two `Some` optionals."""
    opt_t = self._interner.get(opt_tid)
    assert isinstance(opt_t, OptionalType)
    lhs_u, inner_tid = self._unwrap_optional_payload(lhs_lv, opt_t.inner)
    rhs_u, _ = self._unwrap_optional_payload(rhs_lv, opt_t.inner)
    eq_op, _ = self._emit_value_eq(
      fb, CopyOperand(lhs_u), CopyOperand(rhs_u), inner_tid, want_eq=want_eq,
      span=span,
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(eq_op), span=span
      )
    )
