"""MIR lowering for CoW maps (`[K: V]`), `.get()` borrows, and collection loops.

Provides `_MirMapsLoweringMixin` for Phase 4B map and iteration lowering:

- Map literals (`Map.init`) and built-in `Map.*` methods
- Scoped mutable unwraps (`if var row ?= container.get(k)` / `var opt = m.get`)
  producing direct in-place `Optional<borrow var V>` handles without proxies
- Collection `for` loops (`for [var] x in arr`, `for [var] k, v in map`)
"""

from __future__ import annotations

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  MapLiteralNode,
  MemberAccessNode,
)

from ._lowerer_host import _MirLowererHost
from .lowerer_collections import _bind_collection_args
from .lowerer_state import (
  _FunctionBuilder,
  _unwrap_optional_type_id,
)
from .schema import (
  ArrayType,
  AssignStmt,
  BlockId,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  ConstOperand,
  CopyOperand,
  DerefProj,
  GotoTerm,
  LocalId,
  Lvalue,
  MapType,
  MirSpan,
  MoveOperand,
  Operand,
  OptionalType,
  TypeId,
  UnwrapOptionalProj,
  UseRvalue,
  VoidConst,
)


class _MirMapsLoweringMixin(_MirLowererHost):
  """Lowers Sapphire map literals, map methods, and `get_or_insert`."""

  # ---- Map literals -------------------------------------------------------

  def _lower_map_literal(
    self,
    fb: _FunctionBuilder,
    expr: MapLiteralNode,
    expected_tid: TypeId | None,
  ) -> tuple[Operand, TypeId]:
    """Lowers `{k: v, ...}` into `Map.init` with alternating key/value args."""
    span = self._span(expr)
    unwrapped_expected_type_id = _unwrap_optional_type_id(
      self._interner, expected_tid
    )
    target_type_id = (
      unwrapped_expected_type_id
      if unwrapped_expected_type_id is not None
      and isinstance(self._interner.get(unwrapped_expected_type_id), MapType)
      else self._intern_sema_type(self._ctx.get_type(expr), expr)
    )
    mir_t = self._interner.get(target_type_id)
    if not isinstance(mir_t, MapType):
      raise self._error("Expected map type for map literal", expr)
    map_tid = target_type_id

    kv_args: list[Operand] = []
    for entry in expr.entries:
      k_op, k_tid = self._lower_expr(fb, entry.key, expected_tid=mir_t.key)
      k_op, _ = self._coerce_operand(fb, k_op, k_tid, mir_t.key, span)
      v_op, v_tid = self._lower_expr(fb, entry.value, expected_tid=mir_t.value)
      v_op, _ = self._coerce_operand(fb, v_op, v_tid, mir_t.value, span)
      kv_args.append(k_op)
      kv_args.append(v_op)
    return self._emit_intrinsic_call(
      fb, "Map.init", tuple(kv_args), map_tid, None, span
    )

  # ---- Map methods --------------------------------------------------------

  def _lower_borrowed_map_key(
    self,
    fb: _FunctionBuilder,
    key_expr: ASTNode,
    key_tid: TypeId,
    span: MirSpan,
  ) -> Operand:
    """Lowers a map key argument and borrows it for runtime lookup/removal."""
    k_op, kt = self._lower_expr(fb, key_expr, expected_tid=key_tid)
    k_op, _ = self._coerce_operand(fb, k_op, kt, key_tid, span)
    return self._borrow_operand(fb, k_op, key_tid, span)

  def _lower_map_method_on_lvalue(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_lv: Lvalue,
    recv_tid: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Dispatches `Map.*` query and mutating intrinsics on *recv_lv*."""
    recv_t = self._interner.get(recv_tid)
    if not isinstance(recv_t, MapType):
      raise self._error("Expected map receiver", call)
    int_id = self._interner.int_id
    bool_id = self._interner.bool_id
    opt_val = self._interner.intern(OptionalType(inner=recv_t.value))

    # Read-only queries borrow the map immutably and never trigger CoW clones.
    if method == "size":
      return self._emit_intrinsic_call(
        fb, "Map.size", (BorrowOperand(recv_lv),), int_id, dest_lvalue, span
      )
    if method == "empty":
      return self._emit_intrinsic_call(
        fb, "Map.empty", (BorrowOperand(recv_lv),), bool_id, dest_lvalue, span
      )
    if method in ("contains", "get"):
      bound = _bind_collection_args(call.arguments, ["key"])
      k_b = self._lower_borrowed_map_key(fb, bound["key"], recv_t.key, span)
      ret = bool_id if method == "contains" else opt_val
      return self._emit_intrinsic_call(
        fb, f"Map.{method}", (BorrowOperand(recv_lv), k_b), ret, dest_lvalue,
        span,
      )
    if method == "keys":
      keys_tid = self._interner.intern(ArrayType(elem=recv_t.key))
      return self._emit_intrinsic_call(
        fb, "Map.keys", (BorrowOperand(recv_lv),), keys_tid, dest_lvalue, span
      )
    if method == "values":
      vals_tid = self._interner.intern(ArrayType(elem=recv_t.value))
      return self._emit_intrinsic_call(
        fb, "Map.values", (BorrowOperand(recv_lv),), vals_tid, dest_lvalue, span
      )
    return self._lower_map_mut_method(
      fb, call, method, recv_lv, recv_t, opt_val, dest_lvalue, span
    )

  def _lower_map_mut_method(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    method: str,
    recv_lv: Lvalue,
    recv_t: MapType,
    opt_val: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers mutating `Map.{insert, get_or_insert, remove, clear}` calls."""
    if method == "insert":
      bound = _bind_collection_args(call.arguments, ["key", "value"])
      k_op, kt = self._lower_expr(fb, bound["key"], expected_tid=recv_t.key)
      k_op, _ = self._coerce_operand(fb, k_op, kt, recv_t.key, span)
      v_op, vt = self._lower_expr(fb, bound["value"], expected_tid=recv_t.value)
      v_op, _ = self._coerce_operand(fb, v_op, vt, recv_t.value, span)
      ret_tid = self._intern_sema_type(self._ctx.get_type(call), call)
      return self._emit_intrinsic_call(
        fb,
        "Map.insert",
        (BorrowVarOperand(recv_lv), k_op, v_op),
        ret_tid,
        dest_lvalue,
        span,
      )
    if method == "get_or_insert":
      discard = self._type_has_unique_ownership(recv_t.value)
      return self._lower_map_get_or_insert(
        fb, call, recv_lv, recv_t, dest_lvalue, span, discard_result=discard
      )
    if method == "remove":
      bound = _bind_collection_args(call.arguments, ["key"])
      k_b = self._lower_borrowed_map_key(fb, bound["key"], recv_t.key, span)
      return self._emit_intrinsic_call(
        fb,
        "Map.remove",
        (BorrowVarOperand(recv_lv), k_b),
        opt_val,
        dest_lvalue,
        span,
      )
    if method == "clear":
      return self._emit_intrinsic_call(
        fb,
        "Map.clear",
        (BorrowVarOperand(recv_lv),),
        self._interner.void_id,
        dest_lvalue,
        span,
      )
    raise self._error(f"Unknown Map method '.{method}()'", call)

  def _resolve_map_get_or_insert_lvalue(
    self, fb: _FunctionBuilder, expr: ASTNode
  ) -> tuple[CallNode, Lvalue, MapType] | None:
    """Resolves a non-optional `map.get_or_insert(...)` call to its map lvalue.
    """
    if not (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and not expr.callee.is_optional
      and expr.callee.member == "get_or_insert"
    ):
      return None
    m_res = self._ctx.get_member(expr.callee)
    if m_res is None or not (
      m_res.is_map_method and m_res.map_method == "get_or_insert"
    ):
      return None
    resolved = self._try_resolve_mut_lvalue(fb, expr.callee.receiver)
    if resolved is None:
      return None
    base_lv, base_tid = self._unwrap_smart_ref_lvalue(*resolved)
    base_t = self._interner.get(base_tid)
    if not isinstance(base_t, MapType):
      return None
    return expr, base_lv, base_t

  def _emit_map_get_or_insert_probe(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    recv_lv: Lvalue,
    recv_t: MapType,
    span: MirSpan,
  ) -> tuple[LocalId, LocalId, TypeId, ASTNode, BlockId, BlockId, BlockId]:
    """Lowers `key` once and probes `Map.get_ptr_mut`, branching hit vs miss."""
    bound = _bind_collection_args(call.arguments, ["key", "default"])
    k_op, kt = self._lower_expr(fb, bound["key"], expected_tid=recv_t.key)
    k_op, _ = self._coerce_operand(fb, k_op, kt, recv_t.key, span)
    k_needs_drop = self._type_needs_drop(recv_t.key)
    key_loc = fb.alloc_local(
      recv_t.key, mutable=False, needs_drop=k_needs_drop, span=span
    )
    if k_needs_drop:
      fb.start_temp_local(key_loc)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=key_loc), rvalue=UseRvalue(k_op), span=span
      )
    )
    mut_borrow_tid = self._interner.intern(
      BorrowType(inner=recv_t.value, mutable=True)
    )
    opt_borrow_tid = self._interner.intern(OptionalType(inner=mut_borrow_tid))
    opt_ptr_loc = fb.alloc_local(opt_borrow_tid, mutable=False, span=span)
    self._emit_intrinsic_call(
      fb,
      "Map.get_ptr_mut",
      (BorrowVarOperand(recv_lv), BorrowOperand(Lvalue(local=key_loc))),
      opt_borrow_tid,
      Lvalue(local=opt_ptr_loc),
      span,
    )
    hit_bb = fb.new_block()
    miss_bb = fb.new_block()
    merge_bb = fb.new_block()
    self._emit_tag_branch(fb, Lvalue(local=opt_ptr_loc), hit_bb, miss_bb, span)
    return (
      key_loc,
      opt_ptr_loc,
      mut_borrow_tid,
      bound["default"],
      hit_bb,
      miss_bb,
      merge_bb,
    )

  def _emit_map_get_or_insert_miss_insert(
    self,
    fb: _FunctionBuilder,
    recv_lv: Lvalue,
    recv_t: MapType,
    key_loc: LocalId,
    default_expr: ASTNode,
    ret_tid: TypeId,
    res_lv: Lvalue | None,
    span: MirSpan,
  ) -> None:
    """Evaluates `default_expr` on cache miss and calls `Map.insert`."""
    with fb.temp_scope():
      v_op, vt = self._lower_expr(fb, default_expr, expected_tid=recv_t.value)
      v_op, _ = self._coerce_operand(fb, v_op, vt, recv_t.value, span)
      self._emit_intrinsic_call(
        fb,
        "Map.insert",
        (BorrowVarOperand(recv_lv), CopyOperand(Lvalue(local=key_loc)), v_op),
        ret_tid,
        res_lv,
        span,
      )

  def _lower_map_get_or_insert(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    recv_lv: Lvalue,
    recv_t: MapType,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
    *,
    discard_result: bool = False,
  ) -> tuple[Operand, TypeId]:
    """Lowers `map.get_or_insert(k, default)` lazily via `Map.get_ptr_mut`."""
    key_loc, opt_ptr_loc, _, default_expr, hit_bb, miss_bb, merge_bb = (
      self._emit_map_get_or_insert_probe(fb, call, recv_lv, recv_t, span)
    )
    if discard_result:
      fb.switch_to(hit_bb)
      fb.terminate(GotoTerm(target=merge_bb))
      fb.switch_to(miss_bb)
      self._emit_map_get_or_insert_miss_insert(
        fb, recv_lv, recv_t, key_loc, default_expr, self._interner.void_id,
        None, span,
      )
      fb.terminate(GotoTerm(target=merge_bb))
      fb.switch_to(merge_bb)
      return (
        ConstOperand(value=VoidConst(), type_id=self._interner.void_id),
        self._interner.void_id,
      )

    res_needs_drop = self._type_needs_drop(recv_t.value)
    owned_temp = dest_lvalue is None
    if dest_lvalue is not None:
      res_lv = dest_lvalue
    else:
      res_loc = fb.alloc_local(
        recv_t.value, mutable=False, needs_drop=res_needs_drop, span=span
      )
      if res_needs_drop:
        fb.start_temp_local(res_loc)
      res_lv = Lvalue(local=res_loc)

    fb.switch_to(hit_bb)
    hit_lv = Lvalue(
      local=opt_ptr_loc, projections=(UnwrapOptionalProj(), DerefProj())
    )
    fb.emit(
      AssignStmt(
        lvalue=res_lv, rvalue=UseRvalue(CopyOperand(hit_lv)), span=span
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(miss_bb)
    self._emit_map_get_or_insert_miss_insert(
      fb, recv_lv, recv_t, key_loc, default_expr, recv_t.value, res_lv, span
    )
    fb.terminate(GotoTerm(target=merge_bb))
    fb.switch_to(merge_bb)
    op: Operand = (
      MoveOperand(res_lv)
      if (owned_temp and res_needs_drop)
      else CopyOperand(res_lv)
    )
    return op, recv_t.value

  def _try_lower_discarded_map_get_or_insert(
    self, fb: _FunctionBuilder, expr: ASTNode, span: MirSpan
  ) -> bool:
    """Lowers statement/wildcard `map.get_or_insert(k, default)` without copy.
    """
    resolved = self._resolve_map_get_or_insert_lvalue(fb, expr)
    if resolved is None:
      return False
    call, base_lv, base_t = resolved
    self._lower_map_get_or_insert(
      fb, call, base_lv, base_t, None, span, discard_result=True
    )
    return True

  def _try_lower_borrowed_map_get_or_insert(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    is_mutable: bool,
    name: str,
    span: MirSpan,
  ) -> bool:
    """Lowers `let`/`var x = map.get_or_insert(k, default)` to an in-place
    `BorrowType(inner=V, mutable=is_mutable)` local.
    """
    resolved = self._resolve_map_get_or_insert_lvalue(fb, expr)
    if resolved is None:
      return False
    call, base_lv, base_t = resolved
    with fb.temp_scope():
      key_loc, opt_ptr_loc, mut_bt, default_expr, hit_bb, miss_bb, merge_bb = (
        self._emit_map_get_or_insert_probe(fb, call, base_lv, base_t, span)
      )
      ptr_loc = fb.alloc_local(
        mut_bt, name=name if is_mutable else None, mutable=False,
        is_borrowed_local=True, span=span,
      )
      fb.switch_to(hit_bb)
      hit_ptr = Lvalue(local=opt_ptr_loc, projections=(UnwrapOptionalProj(),))
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=ptr_loc),
          rvalue=UseRvalue(CopyOperand(hit_ptr)),
          span=span,
        )
      )
      fb.terminate(GotoTerm(target=merge_bb))

      fb.switch_to(miss_bb)
      self._emit_map_get_or_insert_miss_insert(
        fb, base_lv, base_t, key_loc, default_expr, self._interner.void_id,
        None, span,
      )
      self._emit_intrinsic_call(
        fb,
        "Map.elem_ptr_mut",
        (BorrowVarOperand(base_lv), BorrowOperand(Lvalue(local=key_loc))),
        mut_bt,
        Lvalue(local=ptr_loc),
        span,
      )
      fb.terminate(GotoTerm(target=merge_bb))
      fb.switch_to(merge_bb)

    if is_mutable:
      fb.bind_local(name, ptr_loc)
    else:
      const_bt = self._interner.intern(
        BorrowType(inner=base_t.value, mutable=False)
      )
      lid = fb.alloc_local(
        const_bt, name=name, mutable=False, is_borrowed_local=True, span=span
      )
      deref_lv = Lvalue(local=ptr_loc, projections=(DerefProj(),))
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=lid),
          rvalue=UseRvalue(BorrowOperand(deref_lv)),
          span=span,
        )
      )
      fb.bind_local(name, lid)
    return True
