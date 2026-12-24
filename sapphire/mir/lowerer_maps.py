"""MIR lowering for CoW maps (`[K: V]`), `.get()` borrows, and collection loops.

Provides `_MirMapsLoweringMixin` for Phase 4B map and iteration lowering:

- Map literals (`Map.init`) and built-in `Map.*` methods
- Scoped mutable unwraps (`if var row ?= container.get(k)` / `var opt = m.get`)
  producing direct in-place `Optional<borrow var V>` handles without proxies
- Collection `for` loops (`for [var] x in arr`, `for [var] k, v in map`)
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  ForNode,
  MapLiteralNode,
  MemberAccessNode,
)
from sapphire.semantics.types import Type as SemaType

from .lowerer_collections import _bind_collection_args
from .lowerer_state import MirLoweringError, _FunctionBuilder, _TypeInterner
from .schema import (
  AggregateRvalue,
  ArrayType,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BlockId,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  ConstOperand,
  CopyOperand,
  FixedArrayType,
  GotoTerm,
  IndexProj,
  IntConst,
  LocalId,
  Lvalue,
  MapType,
  MirSpan,
  NoneConst,
  Operand,
  OptionalAggregate,
  OptionalType,
  SwitchTarget,
  SwitchTerm,
  TypeId,
  UseRvalue,
)

if TYPE_CHECKING:
  from sapphire.semantics.semantic_context import SemanticContext


class _MirMapsLoweringMixin:
  """Lowers Sapphire maps, scoped `.get()` borrows, and collection loops."""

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
    def _type_has_unique_ownership(self, tid: TypeId) -> bool: ...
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
    def _unwrap_smart_ref_lvalue(
      self, lv: Lvalue, tid: TypeId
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
    def _materialize_temp_local(
      self,
      fb: _FunctionBuilder,
      op: Operand,
      tid: TypeId,
      span: MirSpan,
      *,
      scope_owned: bool = False,
    ) -> Lvalue: ...
    def _lower_index_to_local(
      self, fb: _FunctionBuilder, idx_expr: ASTNode, span: MirSpan
    ) -> LocalId: ...

  # ---- Map literals -------------------------------------------------------

  def _lower_map_literal(
    self,
    fb: _FunctionBuilder,
    expr: MapLiteralNode,
    expected_tid: TypeId | None,
  ) -> tuple[Operand, TypeId]:
    """Lowers `{k: v, ...}` into `Map.init` with alternating key/value args."""
    span = self._span(expr)
    target_tid = (
      expected_tid
      if expected_tid is not None
      and isinstance(self._interner.get(expected_tid), MapType)
      else self._intern_sema_type(self._ctx.get_type(expr), expr)
    )
    mir_t = self._interner.get(target_tid)
    if not isinstance(mir_t, MapType):
      raise self._error("Expected map type for map literal", expr)
    map_tid = target_tid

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
    if method in ("insert", "get_or_insert"):
      val_param = "value" if method == "insert" else "default"
      bound = _bind_collection_args(call.arguments, ["key", val_param])
      k_op, kt = self._lower_expr(fb, bound["key"], expected_tid=recv_t.key)
      k_op, _ = self._coerce_operand(fb, k_op, kt, recv_t.key, span)
      v_op, vt = self._lower_expr(
        fb, bound[val_param], expected_tid=recv_t.value
      )
      v_op, _ = self._coerce_operand(fb, v_op, vt, recv_t.value, span)
      ret_tid = self._intern_sema_type(self._ctx.get_type(call), call)
      return self._emit_intrinsic_call(
        fb,
        f"Map.{method}",
        (BorrowVarOperand(recv_lv), k_op, v_op),
        ret_tid,
        dest_lvalue,
        span,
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

  # ---- Scoped `if var` / `var x = container.get(...)` in-place borrows ----

  def _try_lower_collection_get_mut_unwrap(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    span: MirSpan,
  ) -> tuple[Lvalue, TypeId, TypeId] | None:
    """Lowers `container.get(k)` to an `Optional<borrow var V>` lvalue."""
    if not (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and not expr.callee.is_optional
      and expr.callee.member == "get"
    ):
      return None
    resolved = self._try_resolve_mut_lvalue(fb, expr.callee.receiver)
    if resolved is None:
      return None
    base_lv, base_tid = self._unwrap_smart_ref_lvalue(*resolved)
    base_t = self._interner.get(base_tid)

    if isinstance(base_t, ArrayType):
      bound = _bind_collection_args(expr.arguments, ["index"])
      int_id = self._interner.int_id
      idx_op, idx_tid = self._lower_expr(
        fb, bound["index"], expected_tid=int_id
      )
      idx_op, _ = self._coerce_operand(fb, idx_op, idx_tid, int_id, span)
      borrow_tid = self._interner.intern(
        BorrowType(inner=base_t.elem, mutable=True)
      )
      opt_borrow = self._interner.intern(OptionalType(inner=borrow_tid))
      loc = fb.alloc_local(opt_borrow, mutable=True, span=span)
      self._emit_intrinsic_call(
        fb,
        "Array.get_ptr_mut",
        (BorrowVarOperand(base_lv), idx_op),
        opt_borrow,
        Lvalue(local=loc),
        span,
      )
      return Lvalue(local=loc), opt_borrow, borrow_tid

    if isinstance(base_t, MapType):
      bound = _bind_collection_args(expr.arguments, ["key"])
      k_b = self._lower_borrowed_map_key(fb, bound["key"], base_t.key, span)
      borrow_tid = self._interner.intern(
        BorrowType(inner=base_t.value, mutable=True)
      )
      opt_borrow = self._interner.intern(OptionalType(inner=borrow_tid))
      loc = fb.alloc_local(opt_borrow, mutable=True, span=span)
      self._emit_intrinsic_call(
        fb,
        "Map.get_ptr_mut",
        (BorrowVarOperand(base_lv), k_b),
        opt_borrow,
        Lvalue(local=loc),
        span,
      )
      return Lvalue(local=loc), opt_borrow, borrow_tid

    if isinstance(base_t, FixedArrayType):
      return self._lower_fixed_array_get_mut_unwrap(
        fb, expr, base_lv, base_t, span
      )
    return None

  def _emit_int_cmp_branch(
    self,
    fb: _FunctionBuilder,
    op: BinOp,
    lhs: Operand,
    rhs: Operand,
    true_bb: BlockId,
    false_bb: BlockId,
    span: MirSpan,
  ) -> None:
    """Emits an integer comparison and switches to *true_bb* or *false_bb*."""
    cond_loc = fb.alloc_local(self._interner.bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=cond_loc),
        rvalue=BinaryOpRvalue(op=op, lhs=lhs, rhs=rhs),
        span=span,
      )
    )
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=cond_loc)),
        targets=(SwitchTarget(value=1, target=true_bb),),
        otherwise=false_bb,
      )
    )

  def _lower_fixed_array_get_mut_unwrap(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    base_lv: Lvalue,
    base_t: FixedArrayType,
    span: MirSpan,
  ) -> tuple[Lvalue, TypeId, TypeId]:
    """Bounds-checks `[T; N].get(i)` into `Optional<borrow var T>`."""
    bound = _bind_collection_args(call.arguments, ["index"])
    idx_loc = self._lower_index_to_local(fb, bound["index"], span)
    borrow_tid = self._interner.intern(
      BorrowType(inner=base_t.elem, mutable=True)
    )
    opt_borrow = self._interner.intern(OptionalType(inner=borrow_tid))
    res_loc = fb.alloc_local(opt_borrow, mutable=True, span=span)
    int_id = self._interner.int_id

    check_hi_bb = fb.new_block()
    in_bounds_bb = fb.new_block()
    oob_bb = fb.new_block()
    done_bb = fb.new_block()
    self._emit_int_cmp_branch(
      fb,
      BinOp.GE,
      CopyOperand(Lvalue(local=idx_loc)),
      ConstOperand(IntConst(0), int_id),
      check_hi_bb,
      oob_bb,
      span,
    )
    fb.switch_to(check_hi_bb)
    self._emit_int_cmp_branch(
      fb,
      BinOp.LT,
      CopyOperand(Lvalue(local=idx_loc)),
      ConstOperand(IntConst(base_t.length), int_id),
      in_bounds_bb,
      oob_bb,
      span,
    )
    fb.switch_to(in_bounds_bb)
    elem_lv = Lvalue(
      local=base_lv.local,
      projections=(*base_lv.projections, IndexProj(local=idx_loc)),
      global_id=base_lv.global_id,
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=AggregateRvalue(
          aggregate_kind=OptionalAggregate(inner_type=borrow_tid),
          fields=(BorrowVarOperand(elem_lv),),
        ),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=done_bb))
    fb.switch_to(oob_bb)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc),
        rvalue=UseRvalue(ConstOperand(NoneConst(), opt_borrow)),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=done_bb))
    fb.switch_to(done_bb)
    return Lvalue(local=res_loc), opt_borrow, borrow_tid

  # ---- Collection `for` loops ---------------------------------------------

  def _lower_for_collection(self, fb: _FunctionBuilder, stmt: ForNode) -> None:
    """Lowers `for [var] x in arr` and `for [var] k, v in map` loops."""
    span = self._span(stmt)
    fb.push_scope()
    resolved = (
      self._try_resolve_mut_lvalue(fb, stmt.iterable)
      if stmt.is_mutable
      else self._try_resolve_lvalue(fb, stmt.iterable)
    )
    if stmt.is_mutable:
      if resolved is None:
        raise self._error("Cannot mutably iterate a temporary collection", stmt)
      coll_lv, coll_tid = self._unwrap_smart_ref_lvalue(*resolved)
    elif resolved is not None:
      coll_lv, coll_tid = self._unwrap_smart_ref_lvalue(*resolved)
    else:
      with fb.temp_scope():
        coll_op, coll_tid = self._lower_expr(fb, stmt.iterable)
        coll_lv = self._materialize_temp_local(
          fb, coll_op, coll_tid, span, scope_owned=True
        )
        coll_lv, coll_tid = self._unwrap_smart_ref_lvalue(coll_lv, coll_tid)
    coll_t = self._interner.get(coll_tid)
    if isinstance(coll_t, (ArrayType, FixedArrayType)):
      self._lower_for_array(fb, stmt, coll_lv, coll_t, span)
    elif isinstance(coll_t, MapType):
      self._lower_for_map(fb, stmt, coll_lv, coll_t, span)
    else:
      raise self._error(
        f"Unsupported 'for ... in' iterable type '{coll_t}'", stmt
      )
    fb.pop_scope()

  def _emit_loop_step_add_one(
    self,
    fb: _FunctionBuilder,
    dest_loc: LocalId,
    src_loc: LocalId,
    check_bb: BlockId,
    span: MirSpan,
  ) -> None:
    """Emits `dest_loc = src_loc + 1; goto check_bb;` for collection loops."""
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=dest_loc),
        rvalue=BinaryOpRvalue(
          op=BinOp.ADD,
          lhs=CopyOperand(Lvalue(local=src_loc)),
          rhs=ConstOperand(IntConst(1), self._interner.int_id),
        ),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=check_bb))

  def _lower_for_array(
    self,
    fb: _FunctionBuilder,
    stmt: ForNode,
    arr_lv: Lvalue,
    arr_t: ArrayType | FixedArrayType,
    span: MirSpan,
  ) -> None:
    """Lowers `for [var] elem in arr` via an index loop over `[0, len)`."""
    int_id = self._interner.int_id
    idx_loc = fb.alloc_local(int_id, mutable=True, span=span)
    len_loc = fb.alloc_local(int_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=idx_loc),
        rvalue=UseRvalue(ConstOperand(IntConst(0), int_id)),
        span=span,
      )
    )
    if isinstance(arr_t, FixedArrayType):
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=len_loc),
          rvalue=UseRvalue(ConstOperand(IntConst(arr_t.length), int_id)),
          span=span,
        )
      )
    else:
      self._emit_intrinsic_call(
        fb,
        "Array.size",
        (BorrowOperand(arr_lv),),
        int_id,
        Lvalue(local=len_loc),
        span,
      )

    check_bb = fb.new_block()
    body_bb = fb.new_block()
    step_bb = fb.new_block()
    exit_bb = fb.new_block()
    fb.terminate(GotoTerm(target=check_bb))

    fb.switch_to(check_bb)
    self._emit_int_cmp_branch(
      fb,
      BinOp.LT,
      CopyOperand(Lvalue(local=idx_loc)),
      CopyOperand(Lvalue(local=len_loc)),
      body_bb,
      exit_bb,
      span,
    )

    fb.switch_to(body_bb)
    fb.push_scope()
    self._bind_for_array_elem(fb, stmt, arr_lv, arr_t, idx_loc, span)
    fb.loop_stack.append(
      (step_bb, exit_bb, len(fb.scopes) - 1, len(fb.temp_scopes))
    )
    self._lower_block_stmts(fb, stmt.block.statements)
    fb.loop_stack.pop()
    fb.pop_scope()
    if not fb.is_terminated():
      fb.terminate(GotoTerm(target=step_bb))

    fb.switch_to(step_bb)
    self._emit_loop_step_add_one(fb, idx_loc, idx_loc, check_bb, span)
    fb.switch_to(exit_bb)

  def _bind_borrowed_array_elem(
    self,
    fb: _FunctionBuilder,
    vname: str,
    arr_lv: Lvalue,
    arr_t: ArrayType | FixedArrayType,
    idx_loc: LocalId,
    *,
    mutable: bool,
    span: MirSpan,
  ) -> None:
    """Binds a loop element as an in-place `borrow [var]` local."""
    borrow_tid = self._interner.intern(
      BorrowType(inner=arr_t.elem, mutable=mutable)
    )
    var_loc = fb.alloc_local(
      borrow_tid, name=vname, mutable=False, is_borrowed_local=True, span=span
    )
    if isinstance(arr_t, FixedArrayType):
      elem_lv = Lvalue(
        local=arr_lv.local,
        projections=(*arr_lv.projections, IndexProj(local=idx_loc)),
        global_id=arr_lv.global_id,
      )
      b_op = BorrowVarOperand(elem_lv) if mutable else BorrowOperand(elem_lv)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=var_loc), rvalue=UseRvalue(b_op), span=span
        )
      )
    else:
      intr = "Array.elem_ptr_mut" if mutable else "Array.elem_ptr"
      arr_b = BorrowVarOperand(arr_lv) if mutable else BorrowOperand(arr_lv)
      self._emit_intrinsic_call(
        fb,
        intr,
        (arr_b, CopyOperand(Lvalue(local=idx_loc))),
        borrow_tid,
        Lvalue(local=var_loc),
        span,
      )
    fb.bind_local(vname, var_loc)

  def _bind_for_array_elem(
    self,
    fb: _FunctionBuilder,
    stmt: ForNode,
    arr_lv: Lvalue,
    arr_t: ArrayType | FixedArrayType,
    idx_loc: LocalId,
    span: MirSpan,
  ) -> None:
    """Binds loop element as a value copy or an in-place `borrow [var]`."""
    vname = stmt.loop_var
    if vname == "_":
      return
    elem_tid = arr_t.elem
    # Mutable loops and immutable loops over unique Ref<T>/RAII types borrow in
    # place so iteration never creates a shallow copy that frees owned handles.
    if stmt.is_mutable or self._type_has_unique_ownership(elem_tid):
      self._bind_borrowed_array_elem(
        fb, vname, arr_lv, arr_t, idx_loc, mutable=stmt.is_mutable, span=span
      )
      return

    needs_drop = self._type_needs_drop(elem_tid)
    var_loc = fb.alloc_local(
      elem_tid, name=vname, mutable=False, needs_drop=needs_drop, span=span
    )
    if needs_drop:
      fb.start_owned_local(var_loc)
    if isinstance(arr_t, FixedArrayType):
      elem_lv = Lvalue(
        local=arr_lv.local,
        projections=(*arr_lv.projections, IndexProj(local=idx_loc)),
        global_id=arr_lv.global_id,
      )
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=var_loc),
          rvalue=UseRvalue(CopyOperand(elem_lv)),
          span=span,
        )
      )
    else:
      self._emit_intrinsic_call(
        fb,
        "Array.get_checked",
        (BorrowOperand(arr_lv), CopyOperand(Lvalue(local=idx_loc))),
        elem_tid,
        Lvalue(local=var_loc),
        span,
      )
    fb.bind_local(vname, var_loc)

  def _lower_for_map(
    self,
    fb: _FunctionBuilder,
    stmt: ForNode,
    map_lv: Lvalue,
    map_t: MapType,
    span: MirSpan,
  ) -> None:
    """Lowers `for [var] k, v in map` using insertion-order index iteration."""
    int_id = self._interner.int_id
    if stmt.is_mutable:
      # Ensure unique CoW ownership once before taking in-place value pointers.
      self._emit_intrinsic_call(
        fb,
        "Map.ensure_unique",
        (BorrowVarOperand(map_lv),),
        self._interner.void_id,
        None,
        span,
      )

    cursor_loc = fb.alloc_local(int_id, mutable=True, span=span)
    entry_loc = fb.alloc_local(int_id, mutable=True, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=cursor_loc),
        rvalue=UseRvalue(ConstOperand(IntConst(0), int_id)),
        span=span,
      )
    )

    check_bb = fb.new_block()
    body_bb = fb.new_block()
    step_bb = fb.new_block()
    exit_bb = fb.new_block()
    fb.terminate(GotoTerm(target=check_bb))

    fb.switch_to(check_bb)
    self._emit_intrinsic_call(
      fb,
      "Map.iter_next_index",
      (BorrowOperand(map_lv), CopyOperand(Lvalue(local=cursor_loc))),
      int_id,
      Lvalue(local=entry_loc),
      span,
    )
    self._emit_int_cmp_branch(
      fb,
      BinOp.GE,
      CopyOperand(Lvalue(local=entry_loc)),
      ConstOperand(IntConst(0), int_id),
      body_bb,
      exit_bb,
      span,
    )

    fb.switch_to(body_bb)
    fb.push_scope()
    self._bind_for_map_entry(fb, stmt, map_lv, map_t, entry_loc, span)
    fb.loop_stack.append(
      (step_bb, exit_bb, len(fb.scopes) - 1, len(fb.temp_scopes))
    )
    self._lower_block_stmts(fb, stmt.block.statements)
    fb.loop_stack.pop()
    fb.pop_scope()
    if not fb.is_terminated():
      fb.terminate(GotoTerm(target=step_bb))

    fb.switch_to(step_bb)
    self._emit_loop_step_add_one(fb, cursor_loc, entry_loc, check_bb, span)
    fb.switch_to(exit_bb)

  def _bind_for_map_entry(
    self,
    fb: _FunctionBuilder,
    stmt: ForNode,
    map_lv: Lvalue,
    map_t: MapType,
    entry_loc: LocalId,
    span: MirSpan,
  ) -> None:
    """Binds key and optional value variables for the current map entry."""
    k_name = stmt.key_var if stmt.key_var is not None else stmt.loop_var
    v_name = stmt.val_var if stmt.key_var is not None else None
    entry_op = CopyOperand(Lvalue(local=entry_loc))
    if k_name != "_":
      k_drop = self._type_needs_drop(map_t.key)
      k_loc = fb.alloc_local(
        map_t.key, name=k_name, mutable=False, needs_drop=k_drop, span=span
      )
      if k_drop:
        fb.start_owned_local(k_loc)
      self._emit_intrinsic_call(
        fb,
        "Map.entry_key",
        (BorrowOperand(map_lv), entry_op),
        map_t.key,
        Lvalue(local=k_loc),
        span,
      )
      fb.bind_local(k_name, k_loc)
    if v_name is None or v_name == "_":
      return
    # Mutable loops and immutable loops over unique Ref<T>/RAII values borrow
    # in place so iteration does not shallow-copy and double-free owned handles.
    if stmt.is_mutable or self._type_has_unique_ownership(map_t.value):
      borrow_tid = self._interner.intern(
        BorrowType(inner=map_t.value, mutable=stmt.is_mutable)
      )
      v_loc = fb.alloc_local(
        borrow_tid,
        name=v_name,
        mutable=False,
        is_borrowed_local=True,
        span=span,
      )
      intr = "Map.entry_val_ptr_mut" if stmt.is_mutable else "Map.entry_val_ptr"
      map_b = (
        BorrowVarOperand(map_lv) if stmt.is_mutable else BorrowOperand(map_lv)
      )
      self._emit_intrinsic_call(
        fb, intr, (map_b, entry_op), borrow_tid, Lvalue(local=v_loc), span
      )
      fb.bind_local(v_name, v_loc)
      return
    v_drop = self._type_needs_drop(map_t.value)
    v_loc = fb.alloc_local(
      map_t.value, name=v_name, mutable=False, needs_drop=v_drop, span=span
    )
    if v_drop:
      fb.start_owned_local(v_loc)
    self._emit_intrinsic_call(
      fb,
      "Map.entry_val",
      (BorrowOperand(map_lv), entry_op),
      map_t.value,
      Lvalue(local=v_loc),
      span,
    )
    fb.bind_local(v_name, v_loc)
