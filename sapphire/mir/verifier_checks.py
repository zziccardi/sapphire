"""Strict type-compatibility and dataflow helpers for `sapphire.mir.verifier`.

Mirrors the strict checks in `compiler/sapphire-mir/verifier/`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sapphire.mir.schema import (
  INTRINSIC_ARITY_RANGES,
  AggregateRvalue,
  ArenaRegisterStmt,
  ArenaType,
  ArrayAggregate,
  ArrayType,
  AssignStmt,
  BinaryOpRvalue,
  BinOp,
  BoolConst,
  BoolType,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  CallTerm,
  CastRvalue,
  CloneProtoRvalue,
  ClosureFunc,
  ConstValue,
  CopyOperand,
  CoroutineType,
  DirectCallee,
  DropStmt,
  DynamicTraitType,
  EndLocalStmt,
  EnumDef,
  EnumType,
  EnumVariantConst,
  ExplicitCopyRvalue,
  FixedArrayAggregate,
  FixedArrayType,
  FloatConst,
  FloatType,
  FuncItemConst,
  FunctionType,
  IndexProj,
  IndirectCallee,
  IntConst,
  IntrinsicCallee,
  IntType,
  Lvalue,
  MakeClosureRvalue,
  MakeDynamicTraitRvalue,
  MakeTraitUnionRvalue,
  MapAggregate,
  MapType,
  MirFunction,
  MirProgram,
  MirType,
  MirTypeDef,
  MoveOperand,
  MultiReturnAggregate,
  MultiReturnType,
  NoneConst,
  Operand,
  OptionalAggregate,
  OptionalType,
  ProtoDef,
  ProtoType,
  RefType,
  Rvalue,
  SharedRefType,
  StartLocalStmt,
  Statement,
  StringConst,
  StringType,
  StructAggregate,
  StructDef,
  StructType,
  SwitchTerm,
  TagRvalue,
  Terminator,
  TraitDef,
  TraitMethodCallee,
  TraitUnionType,
  TypeDefId,
  TypeId,
  UnaryOpRvalue,
  UnOp,
  UseRvalue,
  VoidConst,
  VoidType,
  WeakRefType,
  YieldTerm,
)

_ARITH_OPS = frozenset({BinOp.ADD, BinOp.SUB, BinOp.MUL, BinOp.DIV, BinOp.REM})
_ORDER_OPS = frozenset({BinOp.LT, BinOp.LE, BinOp.GT, BinOp.GE})
_EQ_OPS = frozenset({BinOp.EQ, BinOp.NE})
_NONE_CONST_TYPES = (
  OptionalType,
  ArenaType,
  ProtoType,
  ArrayType,
  MapType,
  RefType,
  SharedRefType,
  WeakRefType,
  FunctionType,
  CoroutineType,
  TraitUnionType,
  DynamicTraitType,
  StructType,
  FixedArrayType,
)
_SIMPLE_CONST_TYPES: dict[
  type[ConstValue], tuple[type[MirType] | tuple[type[MirType], ...], str]
] = {
  IntConst: (IntType, "Int"),
  FloatConst: (FloatType, "Float"),
  BoolConst: (BoolType, "Bool"),
  StringConst: (StringType, "String"),
  NoneConst: (_NONE_CONST_TYPES, "Optional/handle"),
  VoidConst: (VoidType, "Void"),
}


@dataclass(frozen=True, slots=True)
class _BorrowVal:
  """Resolved type of a `BorrowOperand` / `BorrowVarOperand`."""

  inner: MirType
  mutable: bool


_ResolvedType = MirType | _BorrowVal


def _is_whole_return_local(lv: Lvalue) -> bool:
  return lv.global_id is None and lv.local == 0 and not lv.projections


def _operand_moves_zero(op: Operand) -> bool:
  return isinstance(op, MoveOperand) and _is_whole_return_local(op.lvalue)


def _rvalue_moves_zero(rv: Rvalue) -> bool:
  match rv:
    case (
      UseRvalue(operand=op) | UnaryOpRvalue(operand=op) | CastRvalue(operand=op)
    ):
      return _operand_moves_zero(op)
    case BinaryOpRvalue(lhs=lhs, rhs=rhs):
      return _operand_moves_zero(lhs) or _operand_moves_zero(rhs)
    case AggregateRvalue(fields=fields):
      return any(_operand_moves_zero(f) for f in fields)
    case CloneProtoRvalue(proto=proto, overrides=ovs):
      return _operand_moves_zero(proto) or any(
        _operand_moves_zero(ov.value) for ov in ovs
      )
    case (
      MakeClosureRvalue(env=op)
      | MakeTraitUnionRvalue(value=op)
      | MakeDynamicTraitRvalue(value=op)
    ):
      return _operand_moves_zero(op)
    case _:
      return False


def _transfer_return_local(bb: object, in_val: bool) -> bool:
  """Computes whether `_0` is definitely assigned on exit from *bb*."""
  cur = in_val
  for s in bb.statements:  # type: ignore[attr-defined]
    if isinstance(s, AssignStmt):
      if _rvalue_moves_zero(s.rvalue):
        cur = False
      if _is_whole_return_local(s.lvalue):
        cur = True
    elif (isinstance(s, DropStmt) and _is_whole_return_local(s.lvalue)) or (
      isinstance(s, EndLocalStmt) and s.local == 0
    ):
      cur = False
  term = bb.terminator  # type: ignore[attr-defined]
  if isinstance(term, CallTerm):
    if (
      isinstance(term.callee, IndirectCallee)
      and _operand_moves_zero(term.callee.operand)
    ) or any(_operand_moves_zero(a) for a in term.args):
      cur = False
    if _is_whole_return_local(term.dest):
      cur = True
  elif isinstance(term, (SwitchTerm, YieldTerm)) and _operand_moves_zero(
    term.value
  ):
    cur = False
  return cur


def _collect_lvalue_locals(lv: Lvalue, out: list[int]) -> None:
  if lv.global_id is None:
    out.append(lv.local)
  out.extend(
    proj.local for proj in lv.projections if isinstance(proj, IndexProj)
  )


def _collect_operand_locals(op: Operand, out: list[int]) -> None:
  match op:
    case (
      CopyOperand(lvalue=lv)
      | MoveOperand(lvalue=lv)
      | BorrowOperand(lvalue=lv)
      | BorrowVarOperand(lvalue=lv)
    ):
      _collect_lvalue_locals(lv, out)
    case _:
      pass


def _collect_rvalue_locals(rv: Rvalue, out: list[int]) -> None:
  match rv:
    case (
      UseRvalue(operand=op) | UnaryOpRvalue(operand=op) | CastRvalue(operand=op)
    ):
      _collect_operand_locals(op, out)
    case BinaryOpRvalue(lhs=lhs, rhs=rhs):
      _collect_operand_locals(lhs, out)
      _collect_operand_locals(rhs, out)
    case AggregateRvalue(fields=fields):
      for f in fields:
        _collect_operand_locals(f, out)
    case TagRvalue(lvalue=lv) | ExplicitCopyRvalue(lvalue=lv):
      _collect_lvalue_locals(lv, out)
    case CloneProtoRvalue(proto=proto, arena=arena, overrides=ovs):
      _collect_operand_locals(proto, out)
      if arena is not None:
        _collect_lvalue_locals(arena, out)
      for ov in ovs:
        _collect_operand_locals(ov.value, out)
    case (
      MakeClosureRvalue(env=op)
      | MakeTraitUnionRvalue(value=op)
      | MakeDynamicTraitRvalue(value=op)
    ):
      _collect_operand_locals(op, out)


def _collect_stmt_used_locals(stmt: Statement) -> list[int]:
  out: list[int] = []
  match stmt:
    case AssignStmt(lvalue=lv, rvalue=rv):
      _collect_lvalue_locals(lv, out)
      _collect_rvalue_locals(rv, out)
    case DropStmt(lvalue=lv, flag=flag):
      _collect_lvalue_locals(lv, out)
      if flag is not None:
        out.append(flag)
    case ArenaRegisterStmt(arena=arena, value=val):
      _collect_lvalue_locals(arena, out)
      _collect_lvalue_locals(val, out)
    case _:
      pass
  return out


def _collect_term_used_locals(term: Terminator) -> list[int]:
  out: list[int] = []
  match term:
    case SwitchTerm(value=val):
      _collect_operand_locals(val, out)
    case CallTerm(callee=callee, args=args, dest=dest):
      if isinstance(callee, IndirectCallee):
        _collect_operand_locals(callee.operand, out)
      for a in args:
        _collect_operand_locals(a, out)
      _collect_lvalue_locals(dest, out)
    case YieldTerm(value=val):
      _collect_operand_locals(val, out)
    case _:
      pass
  return out


class _MirStrictChecksMixin:
  """Type-compatibility and dataflow verification helpers for `_MirVerifier`."""

  if TYPE_CHECKING:
    _program: MirProgram
    _type_defs: dict[TypeDefId, MirTypeDef]
    _funcs: dict[int, MirFunction]

    def _err(self, msg: str) -> None: ...
    def _check_type_id(self, type_id: TypeId, ctx: str) -> MirType | None: ...
    def _check_typedef_id(
      self, def_id: TypeDefId, ctx: str
    ) -> MirTypeDef | None: ...
    def _check_func_id(self, func_id: int, ctx: str) -> None: ...

  def _type_at(self, tid: TypeId) -> MirType | None:
    if 0 <= tid < len(self._program.types):
      return self._program.types[tid]
    return None

  def _is_valid_map_key_type(self, typ: MirType) -> bool:
    return isinstance(typ, (StringType, IntType, EnumType))

  def _is_string_backed_enum(self, def_id: TypeDefId) -> bool:
    td = self._type_defs.get(def_id)
    return (
      td is not None
      and isinstance(td.kind, EnumDef)
      and td.kind.is_string_backed
    )

  def _tids_match(self, a: TypeId, b: TypeId, depth: int) -> bool:
    at, bt = self._type_at(a), self._type_at(b)
    return (
      at is not None and bt is not None and self._types_match(at, bt, depth + 1)
    )

  def _types_match(
    self, actual: _ResolvedType, expected: MirType, depth: int = 0
  ) -> bool:
    """Checks structural type compatibility between *actual* and *expected*."""
    if depth > 64:
      return True
    if isinstance(actual, _BorrowVal):
      if not isinstance(expected, BorrowType):
        return False
      if expected.mutable and not actual.mutable:
        return False
      exp_inner = self._type_at(expected.inner)
      return exp_inner is not None and self._types_match(
        actual.inner, exp_inner, depth + 1
      )
    if isinstance(actual, BorrowType) and isinstance(expected, BorrowType):
      if expected.mutable and not actual.mutable:
        return False
      return self._tids_match(actual.inner, expected.inner, depth)
    if type(actual) is not type(expected):
      return False
    return self._same_kind_types_match(actual, expected, depth)

  def _same_kind_types_match(
    self, actual: MirType, expected: MirType, depth: int
  ) -> bool:
    if isinstance(
      actual,
      (StructType, ProtoType, EnumType, TraitUnionType, DynamicTraitType),
    ):
      return actual.def_id == expected.def_id  # type: ignore[union-attr]
    if isinstance(actual, CoroutineType) and isinstance(
      expected, CoroutineType
    ):
      return self._tids_match(actual.yield_type, expected.yield_type, depth)
    if isinstance(actual, (OptionalType, RefType, SharedRefType, WeakRefType)):
      return self._tids_match(actual.inner, expected.inner, depth)  # type: ignore[union-attr]
    if isinstance(actual, ArrayType) and isinstance(expected, ArrayType):
      return self._tids_match(actual.elem, expected.elem, depth)
    if isinstance(actual, FixedArrayType) and isinstance(
      expected, FixedArrayType
    ):
      return actual.length == expected.length and self._tids_match(
        actual.elem, expected.elem, depth
      )
    if isinstance(actual, MapType) and isinstance(expected, MapType):
      return self._tids_match(actual.key, expected.key, depth) and (
        self._tids_match(actual.value, expected.value, depth)
      )
    if isinstance(actual, MultiReturnType) and isinstance(
      expected, MultiReturnType
    ):
      return len(actual.types) == len(expected.types) and all(
        self._tids_match(a, e, depth)
        for a, e in zip(actual.types, expected.types, strict=True)
      )
    if isinstance(actual, FunctionType) and isinstance(expected, FunctionType):
      return (
        len(actual.params) == len(expected.params)
        and self._tids_match(actual.return_type, expected.return_type, depth)
        and all(
          self._tids_match(a, e, depth)
          for a, e in zip(actual.params, expected.params, strict=True)
        )
      )
    return True

  def _verify_const_matches_type(
    self, val: ConstValue, typ: MirType | None, ctx: str
  ) -> None:
    if isinstance(val, FloatConst) and not math.isfinite(val.value):
      self._err(f"{ctx}: non-finite FloatConst {val.value!r} is prohibited")
    if typ is None:
      return
    simple = _SIMPLE_CONST_TYPES.get(type(val))
    if simple is not None:
      exp_cls, label = simple
      if not isinstance(typ, exp_cls):
        self._err(f"{ctx}: {type(val).__name__} requires {label}, got {typ}")
      return
    if isinstance(val, EnumVariantConst):
      td = self._check_typedef_id(val.def_id, ctx)
      if not isinstance(typ, EnumType) or typ.def_id != val.def_id:
        self._err(
          f"{ctx}: EnumVariantConst def {val.def_id} does not match {typ}"
        )
      elif (
        td is not None
        and isinstance(td.kind, EnumDef)
        and not any(v.name == val.variant for v in td.kind.variants)
      ):
        self._err(
          f"{ctx}: unknown variant {val.variant!r} for enum {td.name}"
        )
    elif isinstance(val, FuncItemConst):
      self._check_func_id(val.func_id, ctx)
      if not isinstance(typ, FunctionType):
        self._err(f"{ctx}: FuncItemConst requires Function type, got {typ}")

  def _verify_enum_def(self, ed: EnumDef, ctx: str) -> None:
    for v in ed.variants:
      if ed.is_string_backed and not isinstance(v.value, StringConst):
        self._err(
          f"{ctx}.{v.name}: string-backed enum variant must have StringConst"
        )
      elif not ed.is_string_backed and not isinstance(v.value, IntConst):
        self._err(
          f"{ctx}.{v.name}: int-backed enum variant must have IntConst"
        )

  def _verify_binary_op_types(
    self,
    op: BinOp,
    lt: _ResolvedType | None,
    rt: _ResolvedType | None,
    ctx: str,
  ) -> MirType | None:
    if lt is None or rt is None:
      return None
    if isinstance(lt, _BorrowVal) or isinstance(rt, _BorrowVal):
      self._err(f"{ctx}: BinaryOp {op} cannot operate on borrowed operands")
      return None
    if not self._types_match(lt, rt):
      self._err(f"{ctx}: BinaryOp {op} operand type mismatch ({lt} vs {rt})")
      return None
    if op in _ARITH_OPS or op in _ORDER_OPS:
      if not isinstance(lt, (IntType, FloatType)):
        self._err(f"{ctx}: BinaryOp {op} requires Int or Float, got {lt}")
        return None
      return lt if op in _ARITH_OPS else BoolType()
    if op in _EQ_OPS:
      eq_ok = (
        IntType,
        FloatType,
        BoolType,
        EnumType,
        ProtoType,
        RefType,
        SharedRefType,
        WeakRefType,
      )
      if not isinstance(lt, eq_ok):
        self._err(f"{ctx}: BinaryOp {op} unsupported operand type {lt}")
        return None
      return BoolType()
    return None

  def _verify_unary_op_types(
    self, op: UnOp, ot: _ResolvedType | None, ctx: str
  ) -> MirType | None:
    if ot is None:
      return None
    if isinstance(ot, _BorrowVal):
      self._err(f"{ctx}: UnaryOp {op} cannot operate on borrowed operand")
      return None
    if op == UnOp.NEG:
      if not isinstance(ot, (IntType, FloatType)):
        self._err(f"{ctx}: UnaryOp Neg requires Int or Float, got {ot}")
        return None
      return ot
    if op == UnOp.NOT:
      if not isinstance(ot, BoolType):
        self._err(f"{ctx}: UnaryOp Not requires Bool, got {ot}")
        return None
      return BoolType()
    return None

  def _verify_cast_types(
    self, src: _ResolvedType | None, target_tid: TypeId, ctx: str
  ) -> MirType | None:
    tgt = self._check_type_id(target_tid, ctx)
    if src is None or tgt is None:
      return tgt
    if isinstance(src, _BorrowVal):
      self._err(f"{ctx}: Cast cannot operate on borrowed operand")
      return tgt
    ok = False
    if isinstance(src, IntType):
      ok = isinstance(tgt, (IntType, FloatType, BoolType, StringType)) or (
        isinstance(tgt, EnumType)
        and not self._is_string_backed_enum(tgt.def_id)
      )
    elif isinstance(src, FloatType):
      ok = isinstance(tgt, (IntType, FloatType, StringType))
    elif isinstance(src, BoolType):
      ok = isinstance(tgt, (IntType, FloatType, BoolType, StringType))
    elif isinstance(src, StringType):
      ok = isinstance(tgt, StringType)
    elif isinstance(src, EnumType):
      ok = isinstance(tgt, StringType) or (
        isinstance(tgt, (IntType, FloatType))
        and not self._is_string_backed_enum(src.def_id)
      )
    if not ok:
      self._err(f"{ctx}: unsupported Cast from {src} to {tgt}")
    return tgt

  def _verify_call_types(
    self,
    callee: object,
    arg_types: list[_ResolvedType | None],
    dest_t: MirType | None,
    ctx: str,
  ) -> None:
    if isinstance(callee, DirectCallee):
      self._verify_direct_call_types(callee.func_id, arg_types, dest_t, ctx)
    elif isinstance(callee, TraitMethodCallee):
      self._verify_trait_call_types(callee, arg_types, dest_t, ctx)
    elif isinstance(callee, IntrinsicCallee):
      self._verify_intrinsic_call_arity(callee.name, len(arg_types), ctx)

  def _verify_intrinsic_call_arity(
    self, name: str, arg_count: int, ctx: str
  ) -> None:
    bounds = INTRINSIC_ARITY_RANGES.get(name)
    if bounds is None:
      return
    min_args, max_args = bounds
    if arg_count < min_args or (max_args is not None and arg_count > max_args):
      if max_args == min_args:
        self._err(
          f"{ctx}: Intrinsic {name!r} expects {min_args} arg(s), "
          f"got {arg_count}"
        )
      elif max_args is None:
        self._err(
          f"{ctx}: Intrinsic {name!r} expects at least {min_args} arg(s), "
          f"got {arg_count}"
        )
      else:
        self._err(
          f"{ctx}: Intrinsic {name!r} expects {min_args}..={max_args} args, "
          f"got {arg_count}"
        )
    elif name == "Map.init" and arg_count % 2 != 0:
      self._err(
        f"{ctx}: Intrinsic 'Map.init' expects an even number of key/value "
        f"args, got {arg_count}"
      )

  def _verify_direct_call_types(
    self,
    func_id: int,
    arg_types: list[_ResolvedType | None],
    dest_t: MirType | None,
    ctx: str,
  ) -> None:
    cfn = self._funcs.get(func_id)
    if cfn is None:
      return
    if len(arg_types) != len(cfn.params):
      self._err(
        f"{ctx}: Direct call to {cfn.name!r} expects {len(cfn.params)} "
        f"args, got {len(arg_types)}"
      )
    else:
      for idx, (at, pid) in enumerate(zip(arg_types, cfn.params, strict=True)):
        if at is not None and 0 <= pid < len(cfn.locals):
          pt = self._type_at(cfn.locals[pid].type_id)
          if pt is not None and not self._types_match(at, pt):
            self._err(
              f"{ctx}: Direct call to {cfn.name!r} arg {idx} type mismatch "
              f"({at} vs {pt})"
            )
    rt = self._type_at(cfn.return_type)
    if dest_t is not None and rt is not None and not self._types_match(
      rt, dest_t
    ):
      self._err(
        f"{ctx}: Direct call to {cfn.name!r} dest type mismatch "
        f"({dest_t} vs {rt})"
      )

  def _verify_trait_call_types(
    self,
    callee: TraitMethodCallee,
    arg_types: list[_ResolvedType | None],
    dest_t: MirType | None,
    ctx: str,
  ) -> None:
    td = self._type_defs.get(callee.trait_def)
    if td is None or not isinstance(td.kind, TraitDef):
      return
    if not (0 <= callee.method_index < len(td.kind.methods)):
      return
    sig = td.kind.methods[callee.method_index]
    # Every TraitMethod call passes the TraitUnion receiver as args[0] so
    # `trait_lowering` can switch on `__tag`, even for `static func` methods
    # where the concrete target omits `self`.
    exp_n = len(sig.params) + 1
    if len(arg_types) != exp_n:
      self._err(
        f"{ctx}: TraitMethod {td.name}.{sig.name} expects {exp_n} args, "
        f"got {len(arg_types)}"
      )
    rt = self._type_at(sig.return_type)
    if dest_t is not None and rt is not None and not self._types_match(
      rt, dest_t
    ):
      self._err(
        f"{ctx}: TraitMethod {td.name}.{sig.name} dest type mismatch "
        f"({dest_t} vs {rt})"
      )

  def _verify_indirect_call_types(
    self,
    callee_t: _ResolvedType | None,
    arg_types: list[_ResolvedType | None],
    dest_t: MirType | None,
    ctx: str,
  ) -> None:
    if callee_t is None:
      return
    fn_t: MirType | None = None
    if isinstance(callee_t, FunctionType):
      fn_t = callee_t
    elif isinstance(callee_t, _BorrowVal) and isinstance(
      callee_t.inner, FunctionType
    ):
      fn_t = callee_t.inner
    elif isinstance(callee_t, BorrowType):
      inner = self._type_at(callee_t.inner)
      if isinstance(inner, FunctionType):
        fn_t = inner
    if not isinstance(fn_t, FunctionType):
      self._err(f"{ctx}: Indirect callee must be Function, got {callee_t}")
      return
    if len(arg_types) != len(fn_t.params):
      self._err(
        f"{ctx}: Indirect call expects {len(fn_t.params)} args, "
        f"got {len(arg_types)}"
      )
    else:
      for idx, (at, ptid) in enumerate(
        zip(arg_types, fn_t.params, strict=True)
      ):
        pt = self._type_at(ptid)
        if at is not None and pt is not None and not self._types_match(at, pt):
          self._err(
            f"{ctx}: Indirect call arg {idx} type mismatch ({at} vs {pt})"
          )
    rt = self._type_at(fn_t.return_type)
    if dest_t is not None and rt is not None and not self._types_match(
      rt, dest_t
    ):
      self._err(f"{ctx}: Indirect call dest type mismatch ({dest_t} vs {rt})")

  def _verify_struct_agg(
    self, def_id: TypeDefId, ftypes: list[_ResolvedType | None], ctx: str
  ) -> MirType | None:
    td = self._check_typedef_id(def_id, ctx)
    if td is None:
      return None
    if not isinstance(td.kind, (StructDef, ProtoDef)):
      self._err(f"{ctx}: StructAggregate references non-struct def {def_id}")
      return None
    if len(ftypes) != len(td.kind.fields):
      self._err(
        f"{ctx}: StructAggregate {td.name} expects {len(td.kind.fields)} "
        f"fields, got {len(ftypes)}"
      )
    else:
      for idx, (ft, fdef) in enumerate(
        zip(ftypes, td.kind.fields, strict=True)
      ):
        et = self._type_at(fdef.type_id)
        if ft is not None and et is not None and not self._types_match(ft, et):
          self._err(
            f"{ctx}: StructAggregate {td.name}.{fdef.name} (field {idx}) "
            f"type mismatch ({ft} vs {et})"
          )
    return (
      ProtoType(def_id) if isinstance(td.kind, ProtoDef) else StructType(def_id)
    )

  def _verify_map_agg(
    self, ak: MapAggregate, ftypes: list[_ResolvedType | None], ctx: str
  ) -> MirType:
    kt = self._check_type_id(ak.key_type, ctx)
    vt = self._check_type_id(ak.value_type, ctx)
    if kt is not None and not self._is_valid_map_key_type(kt):
      self._err(f"{ctx}: MapAggregate key must be String, Int, or Enum")
    if len(ftypes) % 2 != 0:
      self._err(f"{ctx}: MapAggregate requires even key/value operands")
    else:
      for idx in range(0, len(ftypes), 2):
        kf, vf = ftypes[idx], ftypes[idx + 1]
        if kt is not None and kf is not None and not self._types_match(kf, kt):
          self._err(f"{ctx}: MapAggregate key {idx // 2} mismatch")
        if vt is not None and vf is not None and not self._types_match(vf, vt):
          self._err(f"{ctx}: MapAggregate value {idx // 2} mismatch")
    return MapType(ak.key_type, ak.value_type)

  def _verify_multireturn_agg(
    self,
    ftypes: list[_ResolvedType | None],
    dest_t: MirType | None,
    ctx: str,
  ) -> None:
    if len(ftypes) < 2:
      self._err(f"{ctx}: MultiReturnAggregate requires >= 2 operands")
      return
    if not isinstance(dest_t, MultiReturnType):
      return
    if len(ftypes) != len(dest_t.types):
      self._err(
        f"{ctx}: MultiReturnAggregate has {len(ftypes)} slots, "
        f"dest expects {len(dest_t.types)}"
      )
      return
    for idx, (ft, stid) in enumerate(zip(ftypes, dest_t.types, strict=True)):
      st = self._type_at(stid)
      if ft is not None and st is not None and not self._types_match(ft, st):
        self._err(f"{ctx}: MultiReturnAggregate slot {idx} mismatch")

  def _verify_aggregate_types(
    self,
    ak: object,
    ftypes: list[_ResolvedType | None],
    dest_t: MirType | None,
    ctx: str,
  ) -> MirType | None:
    if isinstance(ak, StructAggregate):
      return self._verify_struct_agg(ak.def_id, ftypes, ctx)
    if isinstance(ak, ArrayAggregate):
      et = self._check_type_id(ak.elem_type, ctx)
      if et is not None:
        for idx, ft in enumerate(ftypes):
          if ft is not None and not self._types_match(ft, et):
            self._err(
              f"{ctx}: ArrayAggregate elem {idx} mismatch ({ft} vs {et})"
            )
      return ArrayType(ak.elem_type)
    if isinstance(ak, FixedArrayAggregate):
      et = self._check_type_id(ak.elem_type, ctx)
      if len(ftypes) != ak.length:
        self._err(
          f"{ctx}: FixedArrayAggregate expects {ak.length} elements, "
          f"got {len(ftypes)}"
        )
      if et is not None:
        for idx, ft in enumerate(ftypes):
          if ft is not None and not self._types_match(ft, et):
            self._err(
              f"{ctx}: FixedArrayAggregate elem {idx} mismatch ({ft} vs {et})"
            )
      return FixedArrayType(ak.elem_type, ak.length)
    if isinstance(ak, MapAggregate):
      return self._verify_map_agg(ak, ftypes, ctx)
    if isinstance(ak, OptionalAggregate):
      it = self._check_type_id(ak.inner_type, ctx)
      if len(ftypes) != 1:
        self._err(f"{ctx}: OptionalAggregate requires exactly 1 operand")
      elif (
        it is not None
        and ftypes[0] is not None
        and not self._types_match(ftypes[0], it)
      ):
        self._err(
          f"{ctx}: OptionalAggregate operand mismatch ({ftypes[0]} vs {it})"
        )
      return OptionalType(ak.inner_type)
    if isinstance(ak, MultiReturnAggregate):
      self._verify_multireturn_agg(ftypes, dest_t, ctx)
      return None
    return None

  def _verify_make_closure_types(
    self,
    func_id: int,
    env_t: _ResolvedType | None,
    dest_t: MirType | None,
    ctx: str,
  ) -> None:
    self._check_func_id(func_id, ctx)
    cfn = self._funcs.get(func_id)
    if cfn is not None:
      if not isinstance(cfn.kind, ClosureFunc):
        self._err(f"{ctx}: MakeClosure func {func_id} is not a ClosureFunc")
      elif env_t is not None and not self._types_match(
        env_t, StructType(cfn.kind.env_def)
      ):
        self._err(
          f"{ctx}: MakeClosure env type {env_t} does not match "
          f"env_def {cfn.kind.env_def}"
        )
    if dest_t is not None and not isinstance(dest_t, FunctionType):
      self._err(f"{ctx}: MakeClosure dest must be Function, got {dest_t}")

  def _verify_make_trait_types(
    self,
    val_t: _ResolvedType | None,
    trait_def: TypeDefId,
    concrete_def: TypeDefId,
    *,
    is_dynamic: bool,
    ctx: str,
  ) -> MirType | None:
    td = self._check_typedef_id(trait_def, ctx)
    cd = self._check_typedef_id(concrete_def, ctx)
    if td is not None and not isinstance(td.kind, TraitDef):
      self._err(f"{ctx}: trait_def {trait_def} is not a Trait")
    elif (
      not is_dynamic
      and td is not None
      and isinstance(td.kind, TraitDef)
      and concrete_def not in td.kind.implementors
    ):
      self._err(
        f"{ctx}: concrete_def {concrete_def} is not an implementor of {td.name}"
      )
    if cd is not None:
      exp: MirType | None = (
        ProtoType(concrete_def)
        if isinstance(cd.kind, ProtoDef)
        else StructType(concrete_def)
        if isinstance(cd.kind, StructDef)
        else None
      )
      if exp is None:
        self._err(f"{ctx}: concrete_def {concrete_def} is not Struct/Proto")
      elif val_t is not None and not self._types_match(val_t, exp):
        self._err(f"{ctx}: MakeTrait value {val_t} does not match {exp}")
    return (
      DynamicTraitType(trait_def) if is_dynamic else TraitUnionType(trait_def)
    )

  def _verify_clone_proto_types(
    self,
    proto_t: _ResolvedType | None,
    override_pairs: list[tuple[int, _ResolvedType | None]],
    ctx: str,
  ) -> MirType | None:
    # Unwrap borrow around ProtoType since CloneProto accepts `borrow Proto`.
    inner = proto_t
    if isinstance(inner, _BorrowVal):
      inner = inner.inner
    elif isinstance(inner, BorrowType):
      inner = self._type_at(inner.inner)
    if inner is None:
      return None
    if not isinstance(inner, ProtoType):
      self._err(f"{ctx}: CloneProto operand must be Proto, got {proto_t}")
      return None
    td = self._type_defs.get(inner.def_id)
    if td is not None and isinstance(td.kind, ProtoDef):
      for fidx, ov_t in override_pairs:
        if not (0 <= fidx < len(td.kind.fields)):
          self._err(
            f"{ctx}: CloneProto override field {fidx} out of range for "
            f"{td.name}"
          )
        elif ov_t is not None:
          ft = self._type_at(td.kind.fields[fidx].type_id)
          if ft is not None and not self._types_match(ov_t, ft):
            self._err(
              f"{ctx}: CloneProto override field {fidx} mismatch "
              f"({ov_t} vs {ft})"
            )
    return inner

  def _verify_use_after_end_local(
    self, fn: MirFunction, succs: dict[int, list[int]], ctx: str
  ) -> None:
    """Checks no local is used after `EndLocal` without a `StartLocal`."""
    # Forward may-ended dataflow: a local is ended at block entry if it was
    # ended on ANY reachable predecessor path (re-opened by StartLocal).
    in_ended: dict[int, set[int]] = {0: set()}
    changed = True
    while changed:
      changed = False
      for bb in fn.blocks:
        if bb.id not in in_ended:
          continue
        cur = set(in_ended[bb.id])
        for stmt in bb.statements:
          if isinstance(stmt, StartLocalStmt):
            cur.discard(stmt.local)
          elif isinstance(stmt, EndLocalStmt):
            cur.add(stmt.local)
        for nxt in succs.get(bb.id, []):
          prev = in_ended.get(nxt)
          if prev is None:
            in_ended[nxt] = set(cur)
            changed = True
          else:
            before = len(prev)
            prev.update(cur)
            if len(prev) != before:
              changed = True

    for bb in fn.blocks:
      if bb.id not in in_ended:
        continue
      cur = set(in_ended[bb.id])
      for s_idx, stmt in enumerate(bb.statements):
        for loc in _collect_stmt_used_locals(stmt):
          if loc in cur:
            self._err(
              f"{ctx}.bb{bb.id}.stmt[{s_idx}]: use of local _{loc} after "
              "EndLocal"
            )
        if isinstance(stmt, StartLocalStmt):
          cur.discard(stmt.local)
        elif isinstance(stmt, EndLocalStmt):
          cur.add(stmt.local)
      for loc in _collect_term_used_locals(bb.terminator):
        if loc in cur:
          self._err(
            f"{ctx}.bb{bb.id}: use of local _{loc} after EndLocal in terminator"
          )
