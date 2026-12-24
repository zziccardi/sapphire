"""MIR lowering for native `std.*` standard library modules (Phase 4C).

Provides `_MirStdlibLoweringMixin` covering:

- `std.math`: `abs`, `min`, `max`, `safe_div`, `sqrt`, `log`, `pow`, `ceil`,
  `floor`
- `std.fs`: `read_file`, `write_file`, `remove_file`, `exists`
- `std.os`: `args`, `get_env`, `set_env`, `exit`
- `std.time`: `now`, `sleep`
- `std.utf8`: `size`, `offset`, `sub`
- `std.testing`: `assert_*`, `expect_*`, `fail` (preserving left-to-right
  evaluation order for reordered named arguments)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.parser.ast import ASTNode, CallNode, ImplBlockNode
from sapphire.semantics.testing_assertions import TESTING_ASSERTION_SPECS
from sapphire.semantics.types import FunctionType as SemaFunctionType
from sapphire.semantics.types import Type as SemaType

from .lowerer_state import (
  MirLoweringError,
  _FuncEntry,
  _FunctionBuilder,
  _ModuleSession,
  _StructInfo,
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
  BorrowVarOperand,
  ConstOperand,
  CopyOperand,
  ExplicitCopyRvalue,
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
  ReturnTerm,
  StringConst,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TestFunc,
  TypeId,
  UseRvalue,
  VoidConst,
)

if TYPE_CHECKING:
  from contextlib import AbstractContextManager

  from sapphire.semantics.semantic_context import SemanticContext


def _strip_mono_suffix(member_name: str) -> str:
  """Strips generic specialization suffixes like `min__int` -> `min`."""
  return member_name.split("__", 1)[0]


def _order_named_args(
  call: CallNode, param_names: tuple[str, ...]
) -> list[tuple[str, ASTNode]]:
  """Returns `(param_name, expr)` pairs in source textual evaluation order."""
  ordered: list[tuple[str, ASTNode]] = []
  pos = 0
  for arg in call.arguments:
    if arg.name is not None:
      ordered.append((arg.name, arg.expr))
    elif pos < len(param_names):
      ordered.append((param_names[pos], arg.expr))
      pos += 1
  return ordered


class _MirStdlibLoweringMixin:
  """Lowers `std.{math, fs, os, time, utf8, testing}` module calls."""

  if TYPE_CHECKING:
    _ctx: SemanticContext
    _interner: _TypeInterner
    _sessions: dict[str, _ModuleSession]
    _struct_by_key: dict[tuple[str, str], _StructInfo]
    _func_entries: list[_FuncEntry]

    def _in_module(self, module_key: str) -> AbstractContextManager[None]: ...
    def _span(self, node: ASTNode | None) -> MirSpan: ...
    def _emit_default_struct_into(
      self,
      fb: _FunctionBuilder,
      info: _StructInfo,
      dest_lv: Lvalue,
      node: ASTNode,
      span: MirSpan,
    ) -> None: ...
    def _emit_direct_call(
      self,
      fb: _FunctionBuilder,
      entry: _FuncEntry,
      args: tuple[Operand, ...],
      dest_lvalue: Lvalue | None,
      span: MirSpan,
    ) -> tuple[Operand, TypeId]: ...
    def _resolve_instance_method(
      self, info: _StructInfo, method_name: str, node: ASTNode
    ) -> _FuncEntry: ...
    def _error(
      self, message: str, node: ASTNode | None = None
    ) -> MirLoweringError: ...
    def _intern_sema_type(
      self, sema_type: SemaType | None, node: ASTNode | None = None
    ) -> TypeId: ...
    def _type_needs_drop(self, tid: TypeId) -> bool: ...
    def _is_string_like_tid(self, tid: TypeId) -> bool: ...
    def _optional_depth(self, tid: TypeId) -> int: ...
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
    def _emit_tag_branch(
      self,
      fb: _FunctionBuilder,
      opt_lv: Lvalue,
      some_bb: BlockId,
      none_bb: BlockId,
      span: MirSpan,
    ) -> None: ...
    def _unwrap_optional_payload(
      self, opt_lv: Lvalue, inner_tid: TypeId
    ) -> tuple[Lvalue, TypeId]: ...

  def _lower_stdlib_call(
    self,
    fb: _FunctionBuilder,
    mod_path: str,
    member_name: str,
    call: CallNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId] | None:
    """Dispatches `std.{math, fs, os, time, utf8, testing}` calls."""
    if mod_path == "std.math":
      return self._lower_std_math_call(
        fb, call, member_name, dest_lvalue, span
      )
    if mod_path == "std.fs":
      return self._lower_std_fs_call(fb, call, member_name, dest_lvalue, span)
    if mod_path == "std.os":
      return self._lower_std_os_call(fb, call, member_name, dest_lvalue, span)
    if mod_path == "std.time":
      return self._lower_std_time_call(
        fb, call, member_name, dest_lvalue, span
      )
    if mod_path == "std.utf8":
      return self._lower_std_utf8_call(
        fb, call, member_name, dest_lvalue, span
      )
    if mod_path == "std.testing":
      return self._lower_std_testing_call(
        fb, call, member_name, dest_lvalue, span
      )
    return None

  # ---- Shared arg-evaluation helper ---------------------------------------

  def _eval_std_args(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    param_names: tuple[str, ...],
    expected_tids: dict[str, TypeId | None],
    span: MirSpan,
  ) -> dict[str, tuple[Operand, TypeId]]:
    """Evaluates positional/named arguments in exact source order."""
    evaluated: dict[str, tuple[Operand, TypeId]] = {}
    for pname, expr in _order_named_args(call, param_names):
      exp_tid = expected_tids.get(pname)
      op, actual_tid = self._lower_expr(fb, expr, expected_tid=exp_tid)
      if exp_tid is not None:
        op, actual_tid = self._coerce_operand(
          fb, op, actual_tid, exp_tid, span
        )
      evaluated[pname] = (op, actual_tid)
    return evaluated

  def _borrow_string_arg(
    self,
    fb: _FunctionBuilder,
    evaluated: dict[str, tuple[Operand, TypeId]],
    name: str,
    span: MirSpan,
  ) -> Operand:
    str_tid = self._interner.string_id()
    op, tid = evaluated[name]
    op, tid = self._coerce_operand(fb, op, tid, str_tid, span)
    return self._borrow_operand(fb, op, tid, span)

  # ---- std.math -----------------------------------------------------------

  def _lower_std_math_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    member_name: str,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `std.math.*` calls into `StdMath.*` intrinsics."""
    base = _strip_mono_suffix(member_name)
    ret_tid = self._intern_sema_type(self._ctx.get_type(call), call)
    float_id = self._interner.float_id
    int_id = self._interner.int_id

    if base == "abs":
      ev = self._eval_std_args(fb, call, ("x",), {"x": ret_tid}, span)
      return self._emit_intrinsic_call(
        fb, "StdMath.abs", (ev["x"][0],), ret_tid, dest_lvalue, span
      )
    if base in ("min", "max"):
      ev = self._eval_std_args(
        fb, call, ("a", "b"), {"a": ret_tid, "b": ret_tid}, span
      )
      return self._emit_intrinsic_call(
        fb,
        f"StdMath.{base}",
        (ev["a"][0], ev["b"][0]),
        ret_tid,
        dest_lvalue,
        span,
      )
    if base == "safe_div":
      ret_t = self._interner.get(ret_tid)
      inner_tid = ret_t.inner if isinstance(ret_t, OptionalType) else float_id
      ev = self._eval_std_args(
        fb, call, ("a", "b"), {"a": inner_tid, "b": inner_tid}, span
      )
      return self._emit_intrinsic_call(
        fb,
        "StdMath.safe_div",
        (ev["a"][0], ev["b"][0]),
        ret_tid,
        dest_lvalue,
        span,
      )
    return self._lower_std_math_float_call(
      fb, call, base, ret_tid, int_id, float_id, dest_lvalue, span
    )

  def _lower_std_math_float_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    base: str,
    ret_tid: TypeId,
    int_id: TypeId,
    float_id: TypeId,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers float-domain `std.math.{sqrt, log, pow, ceil, floor}` calls."""
    if base == "sqrt":
      ev = self._eval_std_args(fb, call, ("x",), {"x": float_id}, span)
      return self._emit_intrinsic_call(
        fb, "StdMath.sqrt", (ev["x"][0],), ret_tid, dest_lvalue, span
      )
    if base == "pow":
      ev = self._eval_std_args(
        fb, call, ("base", "exp"), {"base": float_id, "exp": float_id}, span
      )
      return self._emit_intrinsic_call(
        fb,
        "StdMath.pow",
        (ev["base"][0], ev["exp"][0]),
        float_id,
        dest_lvalue,
        span,
      )
    if base == "log":
      opt_float = self._interner.intern(OptionalType(inner=float_id))
      ev = self._eval_std_args(
        fb, call, ("x", "base"), {"x": float_id, "base": opt_float}, span
      )
      base_op = (
        ev["base"][0]
        if "base" in ev
        else ConstOperand(NoneConst(), opt_float)
      )
      return self._emit_intrinsic_call(
        fb, "StdMath.log", (ev["x"][0], base_op), ret_tid, dest_lvalue, span
      )
    if base in ("ceil", "floor"):
      ev = self._eval_std_args(fb, call, ("x",), {"x": None}, span)
      x_op, x_tid = ev["x"]
      if isinstance(self._interner.get(x_tid), IntType):
        # Integer inputs are already exact; avoid precision loss via float.
        if dest_lvalue is not None:
          fb.emit(
            AssignStmt(lvalue=dest_lvalue, rvalue=UseRvalue(x_op), span=span)
          )
          return CopyOperand(dest_lvalue), int_id
        return x_op, int_id
      x_f, _ = self._coerce_operand(fb, x_op, x_tid, float_id, span)
      return self._emit_intrinsic_call(
        fb, f"StdMath.{base}", (x_f,), int_id, dest_lvalue, span
      )
    raise self._error(f"Unsupported std.math function '{base}'", call)

  # ---- std.fs, std.os, std.time, std.utf8 ---------------------------------

  def _lower_std_fs_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    member_name: str,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    str_tid = self._interner.string_id()
    bool_id = self._interner.bool_id
    opt_str = self._interner.intern(OptionalType(inner=str_tid))
    if member_name == "read_file":
      ev = self._eval_std_args(fb, call, ("path",), {"path": str_tid}, span)
      p_b = self._borrow_string_arg(fb, ev, "path", span)
      return self._emit_intrinsic_call(
        fb, "StdFs.read_file", (p_b,), opt_str, dest_lvalue, span
      )
    if member_name == "write_file":
      ev = self._eval_std_args(
        fb, call, ("path", "content"), {"path": str_tid, "content": str_tid},
        span,
      )
      p_b = self._borrow_string_arg(fb, ev, "path", span)
      c_b = self._borrow_string_arg(fb, ev, "content", span)
      return self._emit_intrinsic_call(
        fb, "StdFs.write_file", (p_b, c_b), bool_id, dest_lvalue, span
      )
    if member_name in ("remove_file", "exists"):
      ev = self._eval_std_args(fb, call, ("path",), {"path": str_tid}, span)
      p_b = self._borrow_string_arg(fb, ev, "path", span)
      intr = "StdFs.remove" if member_name == "remove_file" else "StdFs.exists"
      return self._emit_intrinsic_call(
        fb, intr, (p_b,), bool_id, dest_lvalue, span
      )
    raise self._error(f"Unsupported std.fs function '{member_name}'", call)

  def _lower_std_os_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    member_name: str,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    str_tid = self._interner.string_id()
    int_id = self._interner.int_id
    void_id = self._interner.void_id
    if member_name == "args":
      arr_str = self._interner.intern(ArrayType(elem=str_tid))
      return self._emit_intrinsic_call(
        fb, "StdOs.args", (), arr_str, dest_lvalue, span
      )
    if member_name == "get_env":
      opt_str = self._interner.intern(OptionalType(inner=str_tid))
      ev = self._eval_std_args(fb, call, ("name",), {"name": str_tid}, span)
      n_b = self._borrow_string_arg(fb, ev, "name", span)
      return self._emit_intrinsic_call(
        fb, "StdOs.get_env", (n_b,), opt_str, dest_lvalue, span
      )
    if member_name == "set_env":
      ev = self._eval_std_args(
        fb, call, ("name", "value"), {"name": str_tid, "value": str_tid}, span
      )
      n_b = self._borrow_string_arg(fb, ev, "name", span)
      v_b = self._borrow_string_arg(fb, ev, "value", span)
      return self._emit_intrinsic_call(
        fb, "StdOs.set_env", (n_b, v_b), void_id, dest_lvalue, span
      )
    if member_name == "exit":
      ev = self._eval_std_args(fb, call, ("code",), {"code": int_id}, span)
      code_op = (
        ev["code"][0] if "code" in ev else ConstOperand(IntConst(0), int_id)
      )
      return self._emit_intrinsic_call(
        fb, "StdOs.exit", (code_op,), void_id, dest_lvalue, span
      )
    raise self._error(f"Unsupported std.os function '{member_name}'", call)

  def _lower_std_time_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    member_name: str,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    float_id = self._interner.float_id
    if member_name == "now":
      return self._emit_intrinsic_call(
        fb, "StdTime.now", (), float_id, dest_lvalue, span
      )
    if member_name == "sleep":
      ev = self._eval_std_args(
        fb, call, ("seconds",), {"seconds": float_id}, span
      )
      return self._emit_intrinsic_call(
        fb,
        "StdTime.sleep",
        (ev["seconds"][0],),
        self._interner.void_id,
        dest_lvalue,
        span,
      )
    raise self._error(f"Unsupported std.time function '{member_name}'", call)

  def _lower_std_utf8_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    member_name: str,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    str_tid = self._interner.string_id()
    int_id = self._interner.int_id
    opt_int = self._interner.intern(OptionalType(inner=int_id))
    if member_name == "size":
      ev = self._eval_std_args(fb, call, ("s",), {"s": str_tid}, span)
      s_b = self._borrow_string_arg(fb, ev, "s", span)
      return self._emit_intrinsic_call(
        fb, "StdUtf8.size", (s_b,), opt_int, dest_lvalue, span
      )
    if member_name == "offset":
      ev = self._eval_std_args(
        fb,
        call,
        ("s", "n", "i"),
        {"s": str_tid, "n": int_id, "i": opt_int},
        span,
      )
      s_b = self._borrow_string_arg(fb, ev, "s", span)
      i_op = ev["i"][0] if "i" in ev else ConstOperand(NoneConst(), opt_int)
      return self._emit_intrinsic_call(
        fb, "StdUtf8.offset", (s_b, ev["n"][0], i_op), opt_int, dest_lvalue,
        span,
      )
    if member_name == "sub":
      ev = self._eval_std_args(
        fb,
        call,
        ("s", "start_char", "end_char"),
        {"s": str_tid, "start_char": int_id, "end_char": opt_int},
        span,
      )
      s_b = self._borrow_string_arg(fb, ev, "s", span)
      end_op = (
        ev["end_char"][0]
        if "end_char" in ev
        else ConstOperand(NoneConst(), opt_int)
      )
      return self._emit_intrinsic_call(
        fb,
        "StdUtf8.sub",
        (s_b, ev["start_char"][0], end_op),
        str_tid,
        dest_lvalue,
        span,
      )
    raise self._error(f"Unsupported std.utf8 function '{member_name}'", call)

  # ---- std.testing --------------------------------------------------------

  def _emit_testing_fail_if_false(
    self,
    fb: _FunctionBuilder,
    cond_op: Operand,
    msg_op: Operand,
    span: MirSpan,
    *,
    non_fatal: bool = False,
  ) -> tuple[Operand, TypeId]:
    """Branches on *cond_op* and invokes `StdTesting.{fail,expect_fail}`."""
    str_tid = self._interner.string_id()
    void_id = self._interner.void_id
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
    with fb.temp_scope():
      msg_b = self._borrow_operand(fb, msg_op, str_tid, span)
      intrinsic = "StdTesting.expect_fail" if non_fatal else "StdTesting.fail"
      self._emit_intrinsic_call(fb, intrinsic, (msg_b,), void_id, None, span)
    fb.terminate(GotoTerm(target=ok_bb))
    fb.switch_to(ok_bb)
    return ConstOperand(VoidConst(), void_id), void_id

  def _msg_or_default(
    self,
    evaluated: dict[str, tuple[Operand, TypeId]],
    default_msg: str,
  ) -> Operand:
    str_tid = self._interner.string_id()
    if "msg" in evaluated:
      return evaluated["msg"][0]
    return ConstOperand(StringConst(default_msg), str_tid)

  def _emit_testing_eq_operand(
    self,
    fb: _FunctionBuilder,
    lhs_op: Operand,
    lhs_tid: TypeId,
    rhs_op: Operand,
    rhs_tid: TypeId,
    *,
    want_eq: bool,
    span: MirSpan,
  ) -> Operand:
    """Computes equality/inequality across scalars, strings, structs, optionals,
    and collections.
    """
    lhs_t = self._interner.get(lhs_tid)
    rhs_t = self._interner.get(rhs_tid)
    # Promote optionals to the deeper Optional<T> before structural comparison.
    if isinstance(lhs_t, OptionalType) or isinstance(rhs_t, OptionalType):
      l_depth = self._optional_depth(lhs_tid)
      r_depth = self._optional_depth(rhs_tid)
      if l_depth > r_depth:
        opt_tid = lhs_tid
      elif r_depth > l_depth or (
        isinstance(lhs_t, OptionalType)
        and lhs_t.inner == self._interner.void_id
      ):
        opt_tid = rhs_tid
      else:
        opt_tid = lhs_tid
      lhs_op, _ = self._coerce_operand(fb, lhs_op, lhs_tid, opt_tid, span)
      rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, opt_tid, span)
      return self._emit_value_eq(
        fb, lhs_op, rhs_op, opt_tid, want_eq=want_eq, span=span
      )[0]
    if self._is_string_like_tid(lhs_tid) or self._is_string_like_tid(rhs_tid):
      return self._emit_string_eq(
        fb, lhs_op, lhs_tid, rhs_op, rhs_tid, want_eq=want_eq, span=span
      )[0]
    if isinstance(lhs_t, (ArrayType, MapType)) or isinstance(
      rhs_t, (ArrayType, MapType)
    ):
      if isinstance(lhs_t, ArrayType) and not isinstance(rhs_t, ArrayType):
        rhs_op, rhs_tid = self._coerce_operand(
          fb, rhs_op, rhs_tid, lhs_tid, span
        )
      elif isinstance(rhs_t, ArrayType) and not isinstance(lhs_t, ArrayType):
        lhs_op, lhs_tid = self._coerce_operand(
          fb, lhs_op, lhs_tid, rhs_tid, span
        )
      return self._emit_collection_eq(
        fb, lhs_op, lhs_tid, rhs_op, rhs_tid, want_eq=want_eq, span=span
      )[0]
    if isinstance(lhs_t, (StructType, FixedArrayType)):
      return self._emit_value_eq(
        fb, lhs_op, rhs_op, lhs_tid, want_eq=want_eq, span=span
      )[0]
    if isinstance(lhs_t, FloatType) or isinstance(rhs_t, FloatType):
      float_id = self._interner.float_id
      lhs_op, _ = self._coerce_operand(fb, lhs_op, lhs_tid, float_id, span)
      rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, float_id, span)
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
    return CopyOperand(Lvalue(local=res_loc))

  def _infer_testing_eq_expected_tids(
    self, call: CallNode, str_tid: TypeId
  ) -> dict[str, TypeId | None]:
    """Propagates concrete sibling array/map types to empty `[]`/`{}`."""
    from sapphire.parser.ast import ArrayLiteralNode, MapLiteralNode

    ordered = dict(_order_named_args(call, ("actual", "expected", "msg")))
    exp_map: dict[str, TypeId | None] = {
      "actual": None,
      "expected": None,
      "msg": str_tid,
    }
    act_e = ordered.get("actual")
    exp_e = ordered.get("expected")
    if act_e is None or exp_e is None:
      return exp_map
    act_empty = (
      isinstance(act_e, ArrayLiteralNode) and not act_e.elements
    ) or (isinstance(act_e, MapLiteralNode) and not act_e.entries)
    exp_empty = (
      isinstance(exp_e, ArrayLiteralNode) and not exp_e.elements
    ) or (isinstance(exp_e, MapLiteralNode) and not exp_e.entries)
    if exp_empty and not act_empty:
      act_sema = self._ctx.get_type(act_e)
      if act_sema is not None:
        exp_map["expected"] = self._intern_sema_type(act_sema, act_e)
    elif act_empty and not exp_empty:
      exp_sema = self._ctx.get_type(exp_e)
      if exp_sema is not None:
        exp_map["actual"] = self._intern_sema_type(exp_sema, exp_e)
    return exp_map

  def _lower_std_testing_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    member_name: str,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `std.testing.*` assertions with left-to-right arg evaluation."""
    base = _strip_mono_suffix(member_name)
    non_fatal = base.startswith("expect_")
    str_tid = self._interner.string_id()
    bool_id = self._interner.bool_id

    if base == "fail":
      ev = self._eval_std_args(fb, call, ("msg",), {"msg": str_tid}, span)
      msg_b = self._borrow_operand(
        fb, self._msg_or_default(ev, "test failed"), str_tid, span
      )
      return self._emit_intrinsic_call(
        fb, "StdTesting.fail", (msg_b,), self._interner.void_id, dest_lvalue,
        span,
      )
    if base in ("assert_true", "expect_true", "assert_false", "expect_false"):
      ev = self._eval_std_args(
        fb, call, ("cond", "msg"), {"cond": bool_id, "msg": str_tid}, span
      )
      cond_op = ev["cond"][0]
      if base.endswith("_false"):
        inv = fb.alloc_local(bool_id, mutable=False, span=span)
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=inv),
            rvalue=BinaryOpRvalue(
              op=BinOp.EQ,
              lhs=cond_op,
              rhs=ConstOperand(BoolConst(False), bool_id),
            ),
            span=span,
          )
        )
        cond_op = CopyOperand(Lvalue(local=inv))
      return self._emit_testing_fail_if_false(
        fb,
        cond_op,
        self._msg_or_default(ev, f"{base} failed"),
        span,
        non_fatal=non_fatal,
      )
    if base in ("assert_eq", "expect_eq", "assert_ne", "expect_ne"):
      ev = self._eval_std_args(
        fb,
        call,
        ("actual", "expected", "msg"),
        self._infer_testing_eq_expected_tids(call, str_tid),
        span,
      )
      want_eq = base.endswith("_eq")
      ok_op = self._emit_testing_eq_operand(
        fb,
        ev["actual"][0],
        ev["actual"][1],
        ev["expected"][0],
        ev["expected"][1],
        want_eq=want_eq,
        span=span,
      )
      return self._emit_testing_fail_if_false(
        fb,
        ok_op,
        self._msg_or_default(ev, f"{base} failed"),
        span,
        non_fatal=non_fatal,
      )
    return self._lower_std_testing_opt_or_almost(
      fb, call, base, dest_lvalue, span
    )

  def _lower_std_testing_opt_or_almost(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    base: str,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers `assert/expect_{almost_eq, none, not_none}`."""
    non_fatal = base.startswith("expect_")
    str_tid = self._interner.string_id()
    float_id = self._interner.float_id
    bool_id = self._interner.bool_id

    if base in ("assert_almost_eq", "expect_almost_eq"):
      ev = self._eval_std_args(
        fb,
        call,
        ("actual", "expected", "epsilon", "msg"),
        {
          "actual": float_id,
          "expected": float_id,
          "epsilon": float_id,
          "msg": str_tid,
        },
        span,
      )
      eps_op = (
        ev["epsilon"][0]
        if "epsilon" in ev
        else ConstOperand(FloatConst(1e-5), float_id)
      )
      diff_loc = fb.alloc_local(float_id, mutable=False, span=span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=diff_loc),
          rvalue=BinaryOpRvalue(
            op=BinOp.SUB, lhs=ev["actual"][0], rhs=ev["expected"][0]
          ),
          span=span,
        )
      )
      abs_op, _ = self._emit_intrinsic_call(
        fb,
        "StdMath.abs",
        (CopyOperand(Lvalue(local=diff_loc)),),
        float_id,
        None,
        span,
      )
      ok_loc = fb.alloc_local(bool_id, mutable=False, span=span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=ok_loc),
          rvalue=BinaryOpRvalue(op=BinOp.LE, lhs=abs_op, rhs=eps_op),
          span=span,
        )
      )
      return self._emit_testing_fail_if_false(
        fb,
        CopyOperand(Lvalue(local=ok_loc)),
        self._msg_or_default(ev, f"{base} failed"),
        span,
        non_fatal=non_fatal,
      )

    if base in (
      "assert_none",
      "expect_none",
      "assert_not_none",
      "expect_not_none",
    ):
      return self._lower_std_testing_opt_check(
        fb, call, base, dest_lvalue, span
      )
    raise self._error(f"Unsupported std.testing function '{base}'", call)

  def _lower_std_testing_opt_check(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    base: str,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    """Lowers optional presence/absence checks for `std.testing`."""
    non_fatal = base.startswith("expect_")
    str_tid = self._interner.string_id()
    void_id = self._interner.void_id
    ev = self._eval_std_args(
      fb, call, ("opt", "msg"), {"opt": None, "msg": str_tid}, span
    )
    opt_op, opt_tid = ev["opt"]
    opt_t = self._interner.get(opt_tid)
    if not isinstance(opt_t, OptionalType):
      raise self._error(f"{base} expects an optional argument", call)
    borrowed = isinstance(opt_op, CopyOperand)
    if borrowed:
      opt_lv = opt_op.lvalue
    else:
      # On `assert_not_none`, ownership transfers out of the unwrapped payload
      # on `ok_bb` while `fail_bb` panics, so the wrapper temp must not drop.
      needs_drop = base != "assert_not_none" and self._type_needs_drop(opt_tid)
      opt_loc = fb.alloc_local(
        opt_tid, mutable=True, needs_drop=needs_drop, span=span
      )
      if needs_drop:
        fb.start_temp_local(opt_loc)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=opt_loc), rvalue=UseRvalue(opt_op), span=span
        )
      )
      opt_lv = Lvalue(local=opt_loc)
    msg_op = self._msg_or_default(ev, f"{base} failed")

    ok_bb = fb.new_block()
    fail_bb = fb.new_block()
    if base.endswith("_none") and not base.endswith("_not_none"):
      self._emit_tag_branch(fb, opt_lv, fail_bb, ok_bb, span)
    else:
      self._emit_tag_branch(fb, opt_lv, ok_bb, fail_bb, span)

    fb.switch_to(fail_bb)
    with fb.temp_scope():
      msg_b = self._borrow_operand(fb, msg_op, str_tid, span)
      intrinsic = "StdTesting.expect_fail" if non_fatal else "StdTesting.fail"
      self._emit_intrinsic_call(fb, intrinsic, (msg_b,), void_id, None, span)
    fb.terminate(GotoTerm(target=ok_bb))

    fb.switch_to(ok_bb)
    if base == "assert_not_none":
      unwrapped_lv, inner_tid = self._unwrap_optional_payload(
        opt_lv, opt_t.inner
      )
      # Borrowed optionals remain owned by the caller; deep-copy the payload so
      # unique Ref<T> values do not alias and double-free.
      rval = (
        ExplicitCopyRvalue(lvalue=unwrapped_lv)
        if borrowed
        else UseRvalue(MoveOperand(unwrapped_lv))
      )
      if dest_lvalue is not None:
        fb.emit(AssignStmt(lvalue=dest_lvalue, rvalue=rval, span=span))
        return CopyOperand(dest_lvalue), inner_tid
      inner_drop = self._type_needs_drop(inner_tid)
      res_loc = fb.alloc_local(
        inner_tid, mutable=False, needs_drop=inner_drop, span=span
      )
      if inner_drop:
        fb.start_temp_local(res_loc)
      fb.emit(AssignStmt(lvalue=Lvalue(local=res_loc), rvalue=rval, span=span))
      return MoveOperand(Lvalue(local=res_loc)), inner_tid
    return ConstOperand(VoidConst(), void_id), void_id

  def _try_lower_testcase_method_call(
    self,
    fb: _FunctionBuilder,
    info: _StructInfo,
    member_name: str,
    call: CallNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId] | None:
    """Lowers `self.assert_*`/`self.expect_*` inside `TestCase` suites."""
    if member_name not in TESTING_ASSERTION_SPECS:
      return None
    implements_tc = any(
      t.name == "TestCase" and "assert_eq" in t.methods
      for t in info.sema_struct.implemented_trait_types.values()
    )
    if not implements_tc:
      return None
    sema_method = info.sema_struct.methods.get(member_name)
    if sema_method is not None and sema_method.ast_decl is not None:
      return None
    return self._lower_std_testing_call(
      fb, call, member_name, dest_lvalue, span
    )

  def _synthesize_test_suite_wrapper(
    self,
    suite_info: _StructInfo,
    impl: ImplBlockNode,
    test_entry: _FuncEntry,
    wrapper_name: str,
    setup_entry: _FuncEntry | None,
    teardown_entry: _FuncEntry | None,
  ) -> _FuncEntry:
    """Synthesizes a zero-arg `TestFunc` calling `set_up`/test/`tear_down`."""
    span = self._span(test_entry.decl)
    void_id = self._interner.void_id
    fid = len(self._func_entries)
    fb = _FunctionBuilder(
      func_id=fid,
      name=wrapper_name,
      kind=TestFunc(),
      return_type=void_id,
      span=span,
    )
    fb.push_scope()
    needs_drop = self._type_needs_drop(suite_info.type_id)
    suite_loc = fb.alloc_local(
      suite_info.type_id,
      name="suite",
      mutable=True,
      needs_drop=needs_drop,
      span=span,
    )
    fb.start_owned_local(suite_loc)
    suite_lv = Lvalue(local=suite_loc)
    self._emit_default_struct_into(fb, suite_info, suite_lv, impl, span)

    def _call_member(entry: _FuncEntry) -> None:
      self_op: Operand = (
        BorrowVarOperand(suite_lv)
        if entry.self_mutable
        else BorrowOperand(suite_lv)
      )
      self._emit_direct_call(fb, entry, (self_op,), None, span)

    if setup_entry is not None:
      _call_member(setup_entry)
    _call_member(test_entry)
    if teardown_entry is not None:
      _call_member(teardown_entry)

    fb.pop_scope()
    fb.terminate(ReturnTerm())
    return _FuncEntry(
      func_id=fid,
      mir_name=wrapper_name,
      decl=test_entry.decl,
      sema_fn=SemaFunctionType([], test_entry.sema_fn.return_type),
      module_key="",
      is_test=True,
      prebuilt_fn=fb.build(),
    )

  def _register_test_suite_wrappers(self) -> None:
    """Synthesizes zero-arg `TestFunc` entries for root `TestCase` suites."""
    root_session = self._sessions.get("")
    if root_session is None:
      return
    with self._in_module(""):
      for decl in root_session.program.declarations:
        if not isinstance(decl, ImplBlockNode) or decl.type_params:
          continue
        if decl.trait_name is None or not (
          decl.trait_name == "TestCase"
          or decl.trait_name.endswith(".TestCase")
        ):
          continue
        suite_info = self._struct_by_key.get(("", decl.struct_name))
        if suite_info is None:
          continue
        setup_entry = (
          self._resolve_instance_method(suite_info, "set_up", decl)
          if "set_up" in suite_info.sema_struct.methods
          and suite_info.sema_struct.methods["set_up"].ast_decl is not None
          else None
        )
        teardown_entry = (
          self._resolve_instance_method(suite_info, "tear_down", decl)
          if "tear_down" in suite_info.sema_struct.methods
          and suite_info.sema_struct.methods["tear_down"].ast_decl is not None
          else None
        )
        for member in decl.members:
          fdecl = member.func_decl
          if not any(ann.name == "test" for ann in fdecl.annotations):
            continue
          test_fid = suite_info.methods.get(fdecl.name)
          if test_fid is None:
            continue
          wrapper = self._synthesize_test_suite_wrapper(
            suite_info,
            decl,
            self._func_entries[test_fid],
            f"{suite_info.mir_name}.{fdecl.name}",
            setup_entry,
            teardown_entry,
          )
          self._func_entries.append(wrapper)
