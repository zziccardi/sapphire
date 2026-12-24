"""MIR lowering for Sapphire `match` statements and expressions.

Provides `_MirMatchLoweringMixin` for integer, boolean, enum, and string
pattern matching, including multi-pattern arms, block arms with `yield`, and
exhaustiveness-driven `unreachable` vs. `panic` fallbacks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  EllipsisPatternNode,
  IdentifierNode,
  LiteralNode,
  MatchCaseNode,
  MatchExprNode,
  MemberAccessNode,
  UnaryOpNode,
)
from sapphire.semantics.types import Type as SemaType

from .lowerer_state import (
  MirLoweringError,
  _FunctionBuilder,
  _MatchYieldTarget,
  _TypeInterner,
)
from .schema import (
  AssignStmt,
  BlockId,
  BoolType,
  CopyOperand,
  EnumDef,
  EnumType,
  GotoTerm,
  IntConst,
  IntType,
  Lvalue,
  MirSpan,
  MirTypeDef,
  Operand,
  PanicTerm,
  SwitchTarget,
  SwitchTerm,
  TypeDefId,
  TypeId,
  UnreachableTerm,
  UseRvalue,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


class _MirMatchLoweringMixin:
  """Lowers Sapphire `match` statements and expressions into MIR CFG."""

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
    def _is_string_like_tid(self, tid: TypeId) -> bool: ...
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
    def _lower_block(self, fb: _FunctionBuilder, block: BlockNode) -> None: ...
    def _lower_multi_expr_into(
      self,
      fb: _FunctionBuilder,
      expr: ASTNode,
      dest_lvalues: list[Lvalue],
      dest_tids: list[TypeId],
      span: MirSpan,
    ) -> None: ...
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

  def _eval_switch_pattern_value(
    self, pat: ASTNode, subj_enum_def: TypeDefId | None = None
  ) -> int:
    if isinstance(pat, LiteralNode):
      if pat.lit_type == "int":
        return int(pat.value)
      if pat.lit_type == "bool":
        return 1 if pat.value else 0
    if isinstance(pat, UnaryOpNode) and pat.op == "-":
      return -self._eval_switch_pattern_value(pat.expr, subj_enum_def)
    if isinstance(pat, IdentifierNode) and subj_enum_def is not None:
      td = self._type_defs[subj_enum_def]
      if isinstance(td.kind, EnumDef):
        for variant in td.kind.variants:
          if variant.name == pat.name and isinstance(variant.value, IntConst):
            return variant.value.value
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

  def _lower_eq_match_scoped(
    self,
    fb: _FunctionBuilder,
    node: MatchExprNode,
    span: MirSpan,
    *,
    dest_lvalues: list[Lvalue] | None,
    dest_type_ids: list[TypeId] | None,
  ) -> None:
    """Lowers `match` on structural/optional/float subjects via `==` chains."""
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

    merge_bb = fb.new_block()
    arm_blocks: list[tuple[MatchCaseNode, BlockId]] = []
    wildcard_bb: BlockId | None = None
    for case in node.cases:
      arm_bb = fb.new_block()
      arm_blocks.append((case, arm_bb))
      if any(isinstance(p, EllipsisPatternNode) for p in case.patterns):
        if wildcard_bb is None:
          wildcard_bb = arm_bb
        continue
      for pat in case.patterns:
        pat_span = self._span(pat)
        with fb.temp_scope():
          pat_op, pat_tid = self._lower_expr(fb, pat, expected_tid=subj_tid)
          pat_op, _ = self._coerce_operand(
            fb, pat_op, pat_tid, subj_tid, pat_span
          )
          eq_op, _ = self._emit_value_eq(
            fb,
            CopyOperand(Lvalue(local=subj_loc)),
            pat_op,
            subj_tid,
            want_eq=True,
            span=pat_span,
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

    self._lower_match_arms_and_merge(
      fb, arm_blocks, merge_bb, dest_lvalues, dest_type_ids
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
        fb, node, span, dest_lvalues=dest_lvalues, dest_type_ids=dest_type_ids
      )
      return

    subj_preview_t = (
      self._interner.get(subj_preview_tid)
      if subj_preview_tid is not None
      else None
    )
    if subj_preview_t is None or not isinstance(
      subj_preview_t, (IntType, BoolType, EnumType)
    ):
      self._lower_eq_match_scoped(
        fb, node, span, dest_lvalues=dest_lvalues, dest_type_ids=dest_type_ids
      )
      return

    with fb.temp_scope():
      subj_op, subj_tid = self._lower_expr(fb, node.subject)
    subj_t = self._interner.get(subj_tid)
    subj_enum_def = subj_t.def_id if isinstance(subj_t, EnumType) else None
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
          val = self._eval_switch_pattern_value(pat, subj_enum_def)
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
