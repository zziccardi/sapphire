"""MIR lowering for CoW collections (`[T]`, `[T; N]`, `[K: V]`).

Provides `_MirCollectionsLoweringMixin` for Phase 4B constructs:

- Dynamic array literals (`Array.init`), fixed-size array literals
  (`FixedArrayAggregate`), and map literals (`Map.init`)
- Bounds-checked indexing (`arr[i]`, `m[k]`), indexed writes (`arr[i] = v`,
  `m[k] = v`), and mutable element borrows (`arr[i] += ...`, `arr[i].push(...)`,
  `var_fn(arr[i])`)
- Built-in `Array.*` and `Map.*` methods (including `[T; N]` fixed-array
  support and implicit `[T; N] -> [T]` coercion via `Array.from_fixed`)
- Scoped mutable unwraps (`if var row ?= grid.get(k)` / `guard var ...`)
  returning direct in-place `borrow var` handles without write-back proxies
- Collection `for` loops (`for [var] x in arr`, `for [var] k, v in map`)
- Structural equality (`==` / `!=`) on arrays and maps
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ArgumentNode,
  ArrayLiteralNode,
  ASTNode,
  CallNode,
  IndexExprNode,
  MemberAccessNode,
)
from sapphire.semantics.types import ArrayType as SemaArrayType
from sapphire.semantics.types import MapType as SemaMapType
from sapphire.semantics.types import Type as SemaType

from .lowerer_state import MirLoweringError, _FunctionBuilder, _TypeInterner
from .schema import (
  AggregateRvalue,
  ArrayType,
  AssignStmt,
  BoolConst,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  ConstOperand,
  CopyOperand,
  DerefProj,
  FixedArrayAggregate,
  FixedArrayType,
  IndexProj,
  IntConst,
  Lvalue,
  MapType,
  MirSpan,
  MoveOperand,
  NoneConst,
  Operand,
  OptionalType,
  TypeId,
  UnaryOpRvalue,
  UnOp,
  UseRvalue,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


def _bind_collection_args(
  arguments: list[ArgumentNode], param_names: list[str]
) -> dict[str, ASTNode]:
  """Maps positional and named arguments onto *param_names*."""
  bound: dict[str, ASTNode] = {}
  pos = 0
  for arg in arguments:
    if arg.name is not None:
      bound[arg.name] = arg.expr
    elif pos < len(param_names):
      bound[param_names[pos]] = arg.expr
      pos += 1
  return bound


class _MirCollectionsLoweringMixin:
  """Lowers Sapphire arrays, fixed arrays, maps, indexing, and loops."""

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
    def _try_resolve_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
    def _try_resolve_mut_lvalue(
      self, fb: _FunctionBuilder, expr: ASTNode
    ) -> tuple[Lvalue, TypeId] | None: ...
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
    def _lower_array_hof_method(
      self,
      fb: _FunctionBuilder,
      call: CallNode,
      method: str,
      recv_lv: Lvalue,
      recv_tid: TypeId,
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _lower_array_sort_by(
      self,
      fb: _FunctionBuilder,
      bound: dict[str, ASTNode],
      recv_lv: Lvalue,
      ret_tid: TypeId,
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
    def _unwrap_smart_ref_lvalue(
      self, lv: Lvalue, tid: TypeId
    ) -> tuple[Lvalue, TypeId]: ...

  def _materialize_temp_local(
    self,
    fb: _FunctionBuilder,
    op: Operand,
    tid: TypeId,
    span: MirSpan,
    *,
    scope_owned: bool = False,
  ) -> Lvalue:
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
    return Lvalue(local=loc)

  def _lower_array_literal(
    self,
    fb: _FunctionBuilder,
    expr: ArrayLiteralNode,
    expected_tid: TypeId | None,
  ) -> tuple[Operand, TypeId]:
    span = self._span(expr)
    target_tid = (
      expected_tid
      if expected_tid is not None
      and isinstance(
        self._interner.get(expected_tid), (ArrayType, FixedArrayType)
      )
      else self._intern_sema_type(self._ctx.get_type(expr), expr)
    )
    target_t = self._interner.get(target_tid)
    if isinstance(target_t, FixedArrayType):
      elem_ops: list[Operand] = []
      for item in expr.elements:
        item_op, item_tid = self._lower_expr(
          fb, item, expected_tid=target_t.elem
        )
        item_op, _ = self._coerce_operand(
          fb, item_op, item_tid, target_t.elem, span
        )
        elem_ops.append(item_op)
      needs_drop = self._type_needs_drop(target_tid)
      loc = fb.alloc_local(
        target_tid, mutable=True, needs_drop=needs_drop, span=span
      )
      if needs_drop:
        fb.start_temp_local(loc)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=loc),
          rvalue=AggregateRvalue(
            aggregate_kind=FixedArrayAggregate(
              elem_type=target_t.elem, length=target_t.length
            ),
            fields=tuple(elem_ops),
          ),
          span=span,
        )
      )
      out_op: Operand = (
        MoveOperand(Lvalue(local=loc))
        if needs_drop
        else CopyOperand(Lvalue(local=loc))
      )
      return out_op, target_tid

    if not isinstance(target_t, ArrayType):
      raise self._error("Expected array type for array literal", expr)
    elem_ops = []
    for item in expr.elements:
      item_op, item_tid = self._lower_expr(fb, item, expected_tid=target_t.elem)
      item_op, _ = self._coerce_operand(
        fb, item_op, item_tid, target_t.elem, span
      )
      elem_ops.append(item_op)
    return self._emit_intrinsic_call(
      fb, "Array.init", tuple(elem_ops), target_tid, None, span
    )

  def _lower_index_to_local(
    self, fb: _FunctionBuilder, idx_expr: ASTNode, span: MirSpan
  ) -> int:
    int_id = self._interner.int_id
    idx_op, idx_tid = self._lower_expr(fb, idx_expr, expected_tid=int_id)
    idx_op, _ = self._coerce_operand(fb, idx_op, idx_tid, int_id, span)
    idx_loc = fb.alloc_local(int_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=idx_loc), rvalue=UseRvalue(idx_op), span=span
      )
    )
    return idx_loc

  def _lower_index_expr(
    self, fb: _FunctionBuilder, expr: IndexExprNode
  ) -> tuple[Operand, TypeId]:
    span = self._span(expr)
    resolved = self._try_resolve_lvalue(fb, expr.array)
    if resolved is not None:
      base_lv, base_tid = resolved
    else:
      base_op, base_tid = self._lower_expr(fb, expr.array)
      base_lv = self._materialize_temp_local(fb, base_op, base_tid, span)
    base_lv, base_tid = self._unwrap_smart_ref_lvalue(base_lv, base_tid)
    base_t = self._interner.get(base_tid)

    if isinstance(base_t, FixedArrayType):
      idx_loc = self._lower_index_to_local(fb, expr.index, span)
      elem_lv = Lvalue(
        local=base_lv.local,
        projections=(*base_lv.projections, IndexProj(local=idx_loc)),
        global_id=base_lv.global_id,
      )
      return CopyOperand(elem_lv), base_t.elem

    if isinstance(base_t, ArrayType):
      idx_op, idx_tid = self._lower_expr(
        fb, expr.index, expected_tid=self._interner.int_id
      )
      idx_op, _ = self._coerce_operand(
        fb, idx_op, idx_tid, self._interner.int_id, span
      )
      return self._emit_intrinsic_call(
        fb,
        "Array.get_checked",
        (BorrowOperand(base_lv), idx_op),
        base_t.elem,
        None,
        span,
      )

    if isinstance(base_t, MapType):
      k_op, k_tid = self._lower_expr(fb, expr.index, expected_tid=base_t.key)
      k_op, _ = self._coerce_operand(fb, k_op, k_tid, base_t.key, span)
      k_b = self._borrow_operand(fb, k_op, base_t.key, span)
      return self._emit_intrinsic_call(
        fb,
        "Map.get_checked",
        (BorrowOperand(base_lv), k_b),
        base_t.value,
        None,
        span,
      )

    raise self._error(f"Indexing type '{base_t}' is not supported", expr)

  def _try_resolve_const_index_lvalue(
    self, fb: _FunctionBuilder, expr: IndexExprNode
  ) -> tuple[Lvalue, TypeId] | None:
    """Resolves read-only `arr[idx]` in place for `[T; N]` and `[T]`."""
    base = self._try_resolve_lvalue(fb, expr.array)
    if base is None:
      return None
    base_lv, base_tid = self._unwrap_smart_ref_lvalue(*base)
    base_t = self._interner.get(base_tid)
    span = self._span(expr)
    if isinstance(base_t, FixedArrayType):
      idx_loc = self._lower_index_to_local(fb, expr.index, span)
      return (
        Lvalue(
          local=base_lv.local,
          projections=(*base_lv.projections, IndexProj(local=idx_loc)),
          global_id=base_lv.global_id,
        ),
        base_t.elem,
      )
    if isinstance(base_t, ArrayType):
      # Borrow the element pointer directly so `arr[i].field` on move-only
      # RAII structs never copies or double-drops the element.
      idx_op, idx_tid = self._lower_expr(
        fb, expr.index, expected_tid=self._interner.int_id
      )
      idx_op, _ = self._coerce_operand(
        fb, idx_op, idx_tid, self._interner.int_id, span
      )
      borrow_tid = self._interner.intern(
        BorrowType(inner=base_t.elem, mutable=False)
      )
      ptr_loc = fb.alloc_local(
        borrow_tid, mutable=False, is_borrowed_local=True, span=span
      )
      self._emit_intrinsic_call(
        fb,
        "Array.elem_ptr",
        (BorrowOperand(base_lv), idx_op),
        borrow_tid,
        Lvalue(local=ptr_loc),
        span,
      )
      return Lvalue(local=ptr_loc, projections=(DerefProj(),)), base_t.elem
    return None

  def _resolve_index_mut_lvalue(
    self, fb: _FunctionBuilder, expr: IndexExprNode
  ) -> tuple[Lvalue, TypeId]:
    """Resolves `container[idx]` as a mutable lvalue (CoW-unique + checked)."""
    span = self._span(expr)
    resolved = self._try_resolve_mut_lvalue(fb, expr.array)
    if resolved is None:
      raise self._error("Cannot mutably index a temporary collection", expr)
    base_lv, base_tid = resolved
    base_lv, base_tid = self._unwrap_smart_ref_lvalue(base_lv, base_tid)
    base_t = self._interner.get(base_tid)

    if isinstance(base_t, FixedArrayType):
      idx_loc = self._lower_index_to_local(fb, expr.index, span)
      return (
        Lvalue(
          local=base_lv.local,
          projections=(*base_lv.projections, IndexProj(local=idx_loc)),
          global_id=base_lv.global_id,
        ),
        base_t.elem,
      )

    if isinstance(base_t, ArrayType):
      idx_op, idx_tid = self._lower_expr(
        fb, expr.index, expected_tid=self._interner.int_id
      )
      idx_op, _ = self._coerce_operand(
        fb, idx_op, idx_tid, self._interner.int_id, span
      )
      borrow_tid = self._interner.intern(
        BorrowType(inner=base_t.elem, mutable=True)
      )
      ptr_loc = fb.alloc_local(
        borrow_tid, mutable=False, is_borrowed_local=True, span=span
      )
      self._emit_intrinsic_call(
        fb,
        "Array.elem_ptr_mut",
        (BorrowVarOperand(base_lv), idx_op),
        borrow_tid,
        Lvalue(local=ptr_loc),
        span,
      )
      return Lvalue(local=ptr_loc, projections=(DerefProj(),)), base_t.elem

    if isinstance(base_t, MapType):
      k_op, k_tid = self._lower_expr(fb, expr.index, expected_tid=base_t.key)
      k_op, _ = self._coerce_operand(fb, k_op, k_tid, base_t.key, span)
      k_b = self._borrow_operand(fb, k_op, base_t.key, span)
      borrow_tid = self._interner.intern(
        BorrowType(inner=base_t.value, mutable=True)
      )
      ptr_loc = fb.alloc_local(
        borrow_tid, mutable=False, is_borrowed_local=True, span=span
      )
      self._emit_intrinsic_call(
        fb,
        "Map.elem_ptr_mut",
        (BorrowVarOperand(base_lv), k_b),
        borrow_tid,
        Lvalue(local=ptr_loc),
        span,
      )
      return Lvalue(local=ptr_loc, projections=(DerefProj(),)), base_t.value

    raise self._error(f"Mutable indexing on '{base_t}' is not supported", expr)

  def _lower_index_assign(
    self,
    fb: _FunctionBuilder,
    target: IndexExprNode,
    rhs_expr: ASTNode,
    span: MirSpan,
  ) -> None:
    """Lowers `arr[i] = rhs` or `m[k] = rhs` directly."""
    resolved = self._try_resolve_mut_lvalue(fb, target.array)
    if resolved is None:
      raise self._error("Cannot assign into a temporary collection", target)
    base_lv, base_tid = self._unwrap_smart_ref_lvalue(*resolved)
    base_t = self._interner.get(base_tid)

    if isinstance(base_t, FixedArrayType):
      idx_loc = self._lower_index_to_local(fb, target.index, span)
      elem_lv = Lvalue(
        local=base_lv.local,
        projections=(*base_lv.projections, IndexProj(local=idx_loc)),
        global_id=base_lv.global_id,
      )
      rhs_op, rhs_tid = self._lower_expr(fb, rhs_expr, expected_tid=base_t.elem)
      rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, base_t.elem, span)
      fb.emit(AssignStmt(lvalue=elem_lv, rvalue=UseRvalue(rhs_op), span=span))
      return

    if isinstance(base_t, ArrayType):
      idx_op, idx_tid = self._lower_expr(
        fb, target.index, expected_tid=self._interner.int_id
      )
      idx_op, _ = self._coerce_operand(
        fb, idx_op, idx_tid, self._interner.int_id, span
      )
      rhs_op, rhs_tid = self._lower_expr(fb, rhs_expr, expected_tid=base_t.elem)
      rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, base_t.elem, span)
      self._emit_intrinsic_call(
        fb,
        "Array.set",
        (BorrowVarOperand(base_lv), idx_op, rhs_op),
        self._interner.void_id,
        None,
        span,
      )
      return

    if isinstance(base_t, MapType):
      k_op, k_tid = self._lower_expr(fb, target.index, expected_tid=base_t.key)
      k_op, _ = self._coerce_operand(fb, k_op, k_tid, base_t.key, span)
      v_op, v_tid = self._lower_expr(fb, rhs_expr, expected_tid=base_t.value)
      v_op, _ = self._coerce_operand(fb, v_op, v_tid, base_t.value, span)
      self._emit_intrinsic_call(
        fb,
        "Map.insert",
        (BorrowVarOperand(base_lv), k_op, v_op),
        self._interner.void_id,
        None,
        span,
      )
      return

    raise self._error(
      f"Index assignment on '{base_t}' is not supported", target
    )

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
  ) -> tuple[Operand, TypeId]:
    lhs_t = self._interner.get(lhs_tid)
    intrinsic = "Array.eq" if isinstance(lhs_t, ArrayType) else "Map.eq"
    bool_id = self._interner.bool_id
    lhs_b = self._borrow_operand(fb, lhs_op, lhs_tid, span)
    rhs_b = self._borrow_operand(fb, rhs_op, rhs_tid, span)
    eq_op, _ = self._emit_intrinsic_call(
      fb, intrinsic, (lhs_b, rhs_b), bool_id, None, span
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

  def _lower_array_method_on_lvalue(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_lv: Lvalue,
    recv_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    recv_t = self._interner.get(recv_tid)
    if not isinstance(recv_t, (ArrayType, FixedArrayType)):
      raise self._error("Expected array receiver", call)
    elem_tid = recv_t.elem
    int_id = self._interner.int_id
    bool_id = self._interner.bool_id
    opt_elem = self._interner.intern(OptionalType(inner=elem_tid))

    if method == "size":
      if isinstance(recv_t, FixedArrayType):
        return ConstOperand(IntConst(recv_t.length), int_id), int_id
      return self._emit_intrinsic_call(
        fb, "Array.size", (BorrowOperand(recv_lv),), int_id, dest_lvalue, span
      )
    if method == "empty":
      if isinstance(recv_t, FixedArrayType):
        return ConstOperand(BoolConst(recv_t.length == 0), bool_id), bool_id
      return self._emit_intrinsic_call(
        fb, "Array.empty", (BorrowOperand(recv_lv),), bool_id, dest_lvalue, span
      )
    if method in ("first", "last"):
      return self._emit_intrinsic_call(
        fb,
        f"Array.{method}",
        (BorrowOperand(recv_lv),),
        opt_elem,
        dest_lvalue,
        span,
      )
    if method == "get":
      bound = _bind_collection_args(call.arguments, ["index"])
      idx_op, idx_tid = self._lower_expr(
        fb, bound["index"], expected_tid=int_id
      )
      idx_op, _ = self._coerce_operand(fb, idx_op, idx_tid, int_id, span)
      return self._emit_intrinsic_call(
        fb,
        "Array.get",
        (BorrowOperand(recv_lv), idx_op),
        opt_elem,
        dest_lvalue,
        span,
      )
    if method == "contains":
      bound = _bind_collection_args(call.arguments, ["element"])
      el_op, el_tid = self._lower_expr(
        fb, bound["element"], expected_tid=elem_tid
      )
      el_op, _ = self._coerce_operand(fb, el_op, el_tid, elem_tid, span)
      el_b = self._borrow_operand(fb, el_op, elem_tid, span)
      return self._emit_intrinsic_call(
        fb,
        "Array.contains",
        (BorrowOperand(recv_lv), el_b),
        bool_id,
        dest_lvalue,
        span,
      )
    return self._lower_array_mut_or_transform_method(
      fb, call, method, recv_lv, recv_tid, dest_lvalue, span
    )

  def _lower_array_mut_or_transform_method(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_lv: Lvalue,
    recv_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers mutating `Array.{push, pop, insert, remove, clear, swap}`."""
    recv_t = self._interner.get(recv_tid)
    assert isinstance(recv_t, (ArrayType, FixedArrayType))
    elem_tid = recv_t.elem
    int_id = self._interner.int_id
    void_id = self._interner.void_id
    opt_elem = self._interner.intern(OptionalType(inner=elem_tid))
    ret_tid = self._intern_sema_type(self._ctx.get_type(call), call)

    if method == "push":
      bound = _bind_collection_args(call.arguments, ["element"])
      el_op, el_tid = self._lower_expr(
        fb, bound["element"], expected_tid=elem_tid
      )
      el_op, _ = self._coerce_operand(fb, el_op, el_tid, elem_tid, span)
      return self._emit_intrinsic_call(
        fb,
        "Array.push",
        (BorrowVarOperand(recv_lv), el_op),
        ret_tid,
        dest_lvalue,
        span,
      )
    if method == "pop":
      return self._emit_intrinsic_call(
        fb, "Array.pop", (BorrowVarOperand(recv_lv),), opt_elem, dest_lvalue,
        span,
      )
    if method == "insert":
      bound = _bind_collection_args(call.arguments, ["index", "element"])
      idx_op, idx_tid = self._lower_expr(
        fb, bound["index"], expected_tid=int_id
      )
      idx_op, _ = self._coerce_operand(fb, idx_op, idx_tid, int_id, span)
      el_op, el_tid = self._lower_expr(
        fb, bound["element"], expected_tid=elem_tid
      )
      el_op, _ = self._coerce_operand(fb, el_op, el_tid, elem_tid, span)
      return self._emit_intrinsic_call(
        fb,
        "Array.insert",
        (BorrowVarOperand(recv_lv), idx_op, el_op),
        ret_tid,
        dest_lvalue,
        span,
      )
    if method == "remove":
      bound = _bind_collection_args(call.arguments, ["index"])
      idx_op, idx_tid = self._lower_expr(
        fb, bound["index"], expected_tid=int_id
      )
      idx_op, _ = self._coerce_operand(fb, idx_op, idx_tid, int_id, span)
      return self._emit_intrinsic_call(
        fb,
        "Array.remove",
        (BorrowVarOperand(recv_lv), idx_op),
        opt_elem,
        dest_lvalue,
        span,
      )
    if method == "clear":
      return self._emit_intrinsic_call(
        fb, "Array.clear", (BorrowVarOperand(recv_lv),), void_id, dest_lvalue,
        span,
      )
    if method == "swap":
      return self._lower_array_swap(fb, call, recv_lv, dest_lvalue, span)
    return self._lower_array_transform_method(
      fb, call, method, recv_lv, recv_tid, dest_lvalue, span
    )

  def _lower_array_swap(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    recv_lv: Lvalue,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `arr.swap(i, j)` with mutable receiver borrow."""
    int_id = self._interner.int_id
    bound = _bind_collection_args(call.arguments, ["i", "j"])
    i_op, i_tid = self._lower_expr(fb, bound["i"], expected_tid=int_id)
    i_op, _ = self._coerce_operand(fb, i_op, i_tid, int_id, span)
    j_op, j_tid = self._lower_expr(fb, bound["j"], expected_tid=int_id)
    j_op, _ = self._coerce_operand(fb, j_op, j_tid, int_id, span)
    return self._emit_intrinsic_call(
      fb,
      "Array.swap",
      (BorrowVarOperand(recv_lv), i_op, j_op),
      self._interner.void_id,
      dest_lvalue,
      span,
    )

  def _lower_optional_bool_flag(
    self,
    fb: _FunctionBuilder,
    bound: dict[str, ASTNode],
    name: str,
    span: MirSpan,
  ) -> tuple[Operand, bool]:
    """Lowers an optional bool keyword flag (defaulting to `false`)."""
    bool_id = self._interner.bool_id
    if name not in bound:
      return ConstOperand(BoolConst(False), bool_id), False
    op, tid = self._lower_expr(fb, bound[name], expected_tid=bool_id)
    op, _ = self._coerce_operand(fb, op, tid, bool_id, span)
    is_const_true = (
      isinstance(op, ConstOperand)
      and isinstance(op.value, BoolConst)
      and op.value.value
    )
    return op, is_const_true

  def _lower_array_transform_method(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_lv: Lvalue,
    recv_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `Array.{slice, join, reverse, sort}`."""
    recv_t = self._interner.get(recv_tid)
    assert isinstance(recv_t, (ArrayType, FixedArrayType))
    int_id = self._interner.int_id

    if method == "slice":
      opt_int = self._interner.intern(OptionalType(inner=int_id))
      dyn_arr_tid = self._interner.intern(ArrayType(elem=recv_t.elem))
      bound = _bind_collection_args(call.arguments, ["start", "end"])
      s_op, s_tid = self._lower_expr(fb, bound["start"], expected_tid=int_id)
      s_op, _ = self._coerce_operand(fb, s_op, s_tid, int_id, span)
      if "end" in bound:
        e_op, e_tid = self._lower_expr(fb, bound["end"], expected_tid=opt_int)
        e_op, _ = self._coerce_operand(fb, e_op, e_tid, opt_int, span)
      else:
        e_op = ConstOperand(NoneConst(), opt_int)
      return self._emit_intrinsic_call(
        fb,
        "Array.slice",
        (BorrowOperand(recv_lv), s_op, e_op),
        dyn_arr_tid,
        dest_lvalue,
        span,
      )
    if method == "join":
      str_tid = self._interner.string_id()
      opt_str = self._interner.intern(OptionalType(inner=str_tid))
      bound = _bind_collection_args(call.arguments, ["sep"])
      if "sep" in bound:
        sep_op, sep_tid = self._lower_expr(
          fb, bound["sep"], expected_tid=opt_str
        )
        sep_op, _ = self._coerce_operand(fb, sep_op, sep_tid, opt_str, span)
      else:
        sep_op = ConstOperand(NoneConst(), opt_str)
      sep_b = self._borrow_operand(fb, sep_op, opt_str, span)
      return self._emit_intrinsic_call(
        fb,
        "Array.join",
        (BorrowOperand(recv_lv), sep_b),
        str_tid,
        dest_lvalue,
        span,
      )
    if method in ("reverse", "sort"):
      return self._lower_array_reverse_or_sort(
        fb, call, method, recv_lv, recv_tid, dest_lvalue, span
      )
    if method in ("map", "filter", "reduce"):
      return self._lower_array_hof_method(
        fb, call, method, recv_lv, recv_tid, dest_lvalue, span
      )
    raise self._error(
      f"Array.{method}() is not supported in Phase 5A MIR lowering", call
    )

  def _lower_array_reverse_or_sort(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_lv: Lvalue,
    recv_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `Array.reverse` and `Array.sort` with CoW in-place support."""
    ret_tid = self._intern_sema_type(self._ctx.get_type(call), call)
    if method == "reverse":
      bound = _bind_collection_args(call.arguments, ["in_place"])
      in_place_op, is_in_place = self._lower_optional_bool_flag(
        fb, bound, "in_place", span
      )
      # In-place transforms borrow mutably so CoW ensures unique ownership.
      recv_arg: Operand = (
        BorrowVarOperand(recv_lv) if is_in_place else BorrowOperand(recv_lv)
      )
      return self._emit_intrinsic_call(
        fb,
        "Array.reverse",
        (recv_arg, in_place_op),
        ret_tid,
        dest_lvalue,
        span,
      )
    bound = _bind_collection_args(call.arguments, ["by", "reverse", "in_place"])
    if "by" in bound:
      return self._lower_array_sort_by(
        fb, bound, recv_lv, ret_tid, dest_lvalue, span
      )
    rev_op, _ = self._lower_optional_bool_flag(fb, bound, "reverse", span)
    ip_op, is_in_place = self._lower_optional_bool_flag(
      fb, bound, "in_place", span
    )
    recv_arg = (
      BorrowVarOperand(recv_lv) if is_in_place else BorrowOperand(recv_lv)
    )
    return self._emit_intrinsic_call(
      fb,
      "Array.sort",
      (recv_arg, rev_op, ip_op),
      ret_tid,
      dest_lvalue,
      span,
    )

  def _lower_collection_member_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    recv_t: SemaArrayType | SemaMapType,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `.method(...)` calls on `Array` or `Map` receivers."""
    method = callee.member
    mut_array = {"push", "pop", "insert", "remove", "clear", "swap"}
    mut_map = {"insert", "get_or_insert", "remove", "clear"}
    is_mut = (
      isinstance(recv_t, SemaArrayType) and method in mut_array
    ) or (isinstance(recv_t, SemaMapType) and method in mut_map)
    if isinstance(recv_t, SemaArrayType) and method in (
      "reverse",
      "sort",
      "map",
      "filter",
    ):
      # In-place transforms require mutable receiver resolution.
      for arg in call.arguments:
        if arg.name == "in_place":
          is_mut = True
          break
    # Snapshot read-only receivers when arguments exist so side-effecting args
    # (e.g. `MAP_STATE.contains(mutate_map())`) observe the pre-call handle.
    if not is_mut and call.arguments:
      recv_op, recv_tid = self._lower_expr(fb, callee.receiver)
      recv_lv = self._materialize_temp_local(fb, recv_op, recv_tid, span)
    else:
      resolved = (
        self._try_resolve_mut_lvalue(fb, callee.receiver)
        if is_mut
        else self._try_resolve_lvalue(fb, callee.receiver)
      )
      if resolved is not None:
        recv_lv, recv_tid = resolved
      else:
        recv_op, recv_tid = self._lower_expr(fb, callee.receiver)
        recv_lv = self._materialize_temp_local(fb, recv_op, recv_tid, span)
    if isinstance(recv_t, SemaArrayType):
      return self._lower_array_method_on_lvalue(
        fb, call, method, recv_lv, recv_tid, dest_lvalue, span
      )
    return self._lower_map_method_on_lvalue(
      fb, call, method, recv_lv, recv_tid, dest_lvalue, span
    )
