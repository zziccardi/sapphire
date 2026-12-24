"""Canonical `.smir.json` serialization for Sapphire MIR.

All sum types encode with an explicit `"kind"` tag field matching Rust's
`#[serde(tag = "kind")]` enums in `compiler/sapphire-mir`.
"""

from __future__ import annotations

import json
from typing import Any

from sapphire.mir.schema import (
  AggregateKind,
  AggregateRvalue,
  ArenaRegisterStmt,
  ArenaType,
  ArrayAggregate,
  ArrayType,
  AssignStmt,
  BasicBlock,
  BinaryOpRvalue,
  BinOp,
  BoolConst,
  BoolType,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  Callee,
  CallTerm,
  CastRvalue,
  CloneOverride,
  CloneProtoRvalue,
  ClosureFunc,
  ConstOperand,
  ConstValue,
  CopyOperand,
  CoroutineFunc,
  CoroutineType,
  DerefProj,
  DestructorFunc,
  DirectCallee,
  DropStmt,
  DynamicTraitType,
  EndLocalStmt,
  EnumDef,
  EnumType,
  EnumVariantConst,
  EnumVariantDef,
  ExplicitCopyRvalue,
  ExternCCallee,
  ExternCFunc,
  FieldDef,
  FieldProj,
  FixedArrayAggregate,
  FixedArrayType,
  FloatConst,
  FloatType,
  FuncItemConst,
  FuncKind,
  FunctionType,
  GotoTerm,
  IndexProj,
  IndirectCallee,
  IntConst,
  IntrinsicCallee,
  IntType,
  LocalDecl,
  Lvalue,
  MakeClosureRvalue,
  MakeDynamicTraitRvalue,
  MakeTraitUnionRvalue,
  MapAggregate,
  MapType,
  MirFunction,
  MirGlobal,
  MirProgram,
  MirSpan,
  MirType,
  MirTypeDef,
  MoveOperand,
  MultiReturnAggregate,
  MultiReturnType,
  NoneConst,
  NoOpStmt,
  NormalFunc,
  Operand,
  OptionalAggregate,
  OptionalType,
  PanicTerm,
  Projection,
  ProtoDef,
  ProtoType,
  RangeType,
  ReceiverKind,
  RefType,
  ReturnTerm,
  Rvalue,
  SetDropFlagStmt,
  SharedRefType,
  StartLocalStmt,
  Statement,
  StringConst,
  StringType,
  StructAggregate,
  StructDef,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TagRvalue,
  Terminator,
  TestFunc,
  TraitDef,
  TraitImplEntry,
  TraitMethodCallee,
  TraitMethodSig,
  TraitUnionType,
  TraitVariantProj,
  TypeDefKind,
  UnaryOpRvalue,
  UnOp,
  UnreachableTerm,
  UnwrapOptionalProj,
  UseRvalue,
  VoidConst,
  VoidType,
  WeakRefType,
  YieldTerm,
)


def _span_to_dict(span: MirSpan) -> dict[str, Any]:
  return {
    "file": span.file,
    "start_line": span.start_line,
    "start_column": span.start_column,
    "end_line": span.end_line,
    "end_column": span.end_column,
  }


def _span_from_dict(data: dict[str, Any]) -> MirSpan:
  return MirSpan(
    file=str(data.get("file", "")),
    start_line=int(data.get("start_line", 0)),
    start_column=int(data.get("start_column", 0)),
    end_line=int(data.get("end_line", 0)),
    end_column=int(data.get("end_column", 0)),
  )


_UNIT_TYPE_TO_KIND: dict[type[MirType], str] = {
  IntType: "Int",
  FloatType: "Float",
  BoolType: "Bool",
  VoidType: "Void",
  StringType: "String",
  ArenaType: "Arena",
  RangeType: "Range",
}
_UNIT_TYPE_FROM_KIND: dict[str, Any] = {
  "Int": IntType,
  "Float": FloatType,
  "Bool": BoolType,
  "Void": VoidType,
  "String": StringType,
  "Arena": ArenaType,
  "Range": RangeType,
}

_INNER_TYPE_TO_KIND: dict[type[MirType], str] = {
  OptionalType: "Optional",
  RefType: "Ref",
  SharedRefType: "SharedRef",
  WeakRefType: "WeakRef",
}
_INNER_TYPE_FROM_KIND: dict[str, Any] = {
  "Optional": OptionalType,
  "Ref": RefType,
  "SharedRef": SharedRefType,
  "WeakRef": WeakRefType,
}

_DEF_ID_TYPE_TO_KIND: dict[type[MirType], str] = {
  StructType: "Struct",
  ProtoType: "Proto",
  EnumType: "Enum",
  TraitUnionType: "TraitUnion",
  DynamicTraitType: "DynamicTrait",
}
_DEF_ID_TYPE_FROM_KIND: dict[str, Any] = {
  "Struct": StructType,
  "Proto": ProtoType,
  "Enum": EnumType,
  "TraitUnion": TraitUnionType,
  "DynamicTrait": DynamicTraitType,
}


def _type_to_dict(typ: MirType) -> dict[str, Any]:
  # Fast-path unit, single-inner, and def_id types via lookup tables so the
  # tag mapping stays synchronized with Rust's `#[serde(tag = "kind")]` enum.
  unit_kind = _UNIT_TYPE_TO_KIND.get(type(typ))
  if unit_kind is not None:
    return {"kind": unit_kind}
  if isinstance(typ, (OptionalType, RefType, SharedRefType, WeakRefType)):
    return {"kind": _INNER_TYPE_TO_KIND[type(typ)], "inner": typ.inner}
  if isinstance(
    typ, (StructType, ProtoType, EnumType, TraitUnionType, DynamicTraitType)
  ):
    return {"kind": _DEF_ID_TYPE_TO_KIND[type(typ)], "def_id": typ.def_id}

  match typ:
    case MultiReturnType(types=types):
      return {"kind": "MultiReturn", "types": list(types)}
    case FunctionType(params=params, return_type=ret):
      return {"kind": "Function", "params": list(params), "return_type": ret}
    case ArrayType(elem=elem):
      return {"kind": "Array", "elem": elem}
    case FixedArrayType(elem=elem, length=length):
      return {"kind": "FixedArray", "elem": elem, "length": length}
    case MapType(key=key, value=value):
      return {"kind": "Map", "key": key, "value": value}
    case CoroutineType(coroutine_id=cid, yield_type=yt):
      return {"kind": "Coroutine", "coroutine_id": cid, "yield_type": yt}
    case BorrowType(inner=inner, mutable=mutable):
      return {"kind": "Borrow", "inner": inner, "mutable": mutable}
  raise ValueError(f"Unsupported MirType: {typ!r}")  # pragma: no cover


def _type_from_dict(data: dict[str, Any]) -> MirType:
  kind = data["kind"]
  if kind in _UNIT_TYPE_FROM_KIND:
    return _UNIT_TYPE_FROM_KIND[kind]()
  if kind in _INNER_TYPE_FROM_KIND:
    return _INNER_TYPE_FROM_KIND[kind](inner=int(data["inner"]))
  if kind in _DEF_ID_TYPE_FROM_KIND:
    return _DEF_ID_TYPE_FROM_KIND[kind](def_id=int(data["def_id"]))
  if kind == "MultiReturn":
    return MultiReturnType(types=tuple(int(t) for t in data["types"]))
  if kind == "Function":
    return FunctionType(
      params=tuple(int(p) for p in data["params"]),
      return_type=int(data["return_type"]),
    )
  if kind == "Array":
    return ArrayType(elem=int(data["elem"]))
  if kind == "FixedArray":
    return FixedArrayType(elem=int(data["elem"]), length=int(data["length"]))
  if kind == "Map":
    return MapType(key=int(data["key"]), value=int(data["value"]))
  if kind == "Coroutine":
    return CoroutineType(
      coroutine_id=int(data["coroutine_id"]),
      yield_type=int(data["yield_type"]),
    )
  if kind == "Borrow":
    return BorrowType(inner=int(data["inner"]), mutable=bool(data["mutable"]))
  raise ValueError(f"Unknown MirType kind: {kind!r}")


def _const_to_dict(val: ConstValue) -> dict[str, Any]:
  match val:
    case IntConst(value=v):
      return {"kind": "Int", "value": v}
    case FloatConst(value=v):
      return {"kind": "Float", "value": v}
    case BoolConst(value=v):
      return {"kind": "Bool", "value": v}
    case StringConst(value=v):
      return {"kind": "String", "value": v}
    case VoidConst():
      return {"kind": "Void"}
    case NoneConst():
      return {"kind": "None"}
    case EnumVariantConst(def_id=did, variant=var):
      return {"kind": "EnumVariant", "def_id": did, "variant": var}
    case FuncItemConst(func_id=fid):
      return {"kind": "FuncItem", "func_id": fid}


def _const_from_dict(data: dict[str, Any]) -> ConstValue:
  kind = data["kind"]
  if kind == "Int":
    return IntConst(value=int(data["value"]))
  if kind == "Float":
    return FloatConst(value=float(data["value"]))
  if kind == "Bool":
    return BoolConst(value=bool(data["value"]))
  if kind == "String":
    return StringConst(value=str(data["value"]))
  if kind == "Void":
    return VoidConst()
  if kind == "None":
    return NoneConst()
  if kind == "EnumVariant":
    return EnumVariantConst(
      def_id=int(data["def_id"]), variant=str(data["variant"])
    )
  if kind == "FuncItem":
    return FuncItemConst(func_id=int(data["func_id"]))
  raise ValueError(f"Unknown ConstValue kind: {kind!r}")


def _field_to_dict(fld: FieldDef) -> dict[str, Any]:
  return {"name": fld.name, "type_id": fld.type_id, "mutable": fld.mutable}


def _field_from_dict(data: dict[str, Any]) -> FieldDef:
  return FieldDef(
    name=str(data["name"]),
    type_id=int(data["type_id"]),
    mutable=bool(data["mutable"]),
  )


def _trait_impl_to_dict(entry: TraitImplEntry) -> dict[str, Any]:
  return {"trait_def": entry.trait_def, "methods": list(entry.methods)}


def _trait_impl_from_dict(data: dict[str, Any]) -> TraitImplEntry:
  return TraitImplEntry(
    trait_def=int(data["trait_def"]),
    methods=tuple(int(m) for m in data["methods"]),
  )


def _typedef_kind_to_dict(kind: TypeDefKind) -> dict[str, Any]:
  match kind:
    case StructDef():
      return {
        "kind": "Struct",
        "fields": [_field_to_dict(f) for f in kind.fields],
        "destructor": kind.destructor,
        "copy_hook": kind.copy_hook,
        "has_diamond_destructor": kind.has_diamond_destructor,
        "parent_destructors": list(kind.parent_destructors),
        "traits": [_trait_impl_to_dict(t) for t in kind.traits],
      }
    case ProtoDef():
      return {
        "kind": "Proto",
        "fields": [_field_to_dict(f) for f in kind.fields],
        "parent": kind.parent,
        "destructor": kind.destructor,
        "traits": [_trait_impl_to_dict(t) for t in kind.traits],
      }
    case EnumDef():
      return {
        "kind": "Enum",
        "is_string_backed": kind.is_string_backed,
        "variants": [
          {"name": v.name, "value": _const_to_dict(v.value)}
          for v in kind.variants
        ],
      }
    case TraitDef():
      return {
        "kind": "Trait",
        "is_arena_safe": kind.is_arena_safe,
        "methods": [
          {
            "name": m.name,
            "receiver_kind": m.receiver_kind.value,
            "params": list(m.params),
            "return_type": m.return_type,
          }
          for m in kind.methods
        ],
        "implementors": list(kind.implementors),
      }


def _typedef_kind_from_dict(data: dict[str, Any]) -> TypeDefKind:
  kind = data["kind"]
  if kind == "Struct":
    return StructDef(
      fields=tuple(_field_from_dict(f) for f in data["fields"]),
      destructor=(
        int(data["destructor"]) if data["destructor"] is not None else None
      ),
      copy_hook=(
        int(data["copy_hook"]) if data["copy_hook"] is not None else None
      ),
      has_diamond_destructor=bool(data["has_diamond_destructor"]),
      parent_destructors=tuple(int(p) for p in data["parent_destructors"]),
      traits=tuple(_trait_impl_from_dict(t) for t in data["traits"]),
    )
  if kind == "Proto":
    return ProtoDef(
      fields=tuple(_field_from_dict(f) for f in data["fields"]),
      parent=int(data["parent"]) if data["parent"] is not None else None,
      destructor=(
        int(data["destructor"]) if data["destructor"] is not None else None
      ),
      traits=tuple(_trait_impl_from_dict(t) for t in data["traits"]),
    )
  if kind == "Enum":
    return EnumDef(
      is_string_backed=bool(data["is_string_backed"]),
      variants=tuple(
        EnumVariantDef(name=str(v["name"]), value=_const_from_dict(v["value"]))
        for v in data["variants"]
      ),
    )
  if kind == "Trait":
    return TraitDef(
      is_arena_safe=bool(data["is_arena_safe"]),
      methods=tuple(
        TraitMethodSig(
          name=str(m["name"]),
          receiver_kind=ReceiverKind(m["receiver_kind"]),
          params=tuple(int(p) for p in m["params"]),
          return_type=int(m["return_type"]),
        )
        for m in data["methods"]
      ),
      implementors=tuple(int(i) for i in data["implementors"]),
    )
  raise ValueError(f"Unknown TypeDefKind: {kind!r}")


def _func_kind_to_dict(kind: FuncKind) -> dict[str, Any]:
  match kind:
    case NormalFunc():
      return {"kind": "Normal"}
    case TestFunc():
      return {"kind": "Test"}
    case CoroutineFunc(yield_type=yt, state_def=sd):
      return {"kind": "Coroutine", "yield_type": yt, "state_def": sd}
    case DestructorFunc(owner=owner):
      return {"kind": "Destructor", "owner": owner}
    case ClosureFunc(env_def=env_def):
      return {"kind": "Closure", "env_def": env_def}
    case ExternCFunc(symbol=sym):
      return {"kind": "ExternC", "symbol": sym}


def _func_kind_from_dict(data: dict[str, Any]) -> FuncKind:
  kind = data["kind"]
  if kind == "Normal":
    return NormalFunc()
  if kind == "Test":
    return TestFunc()
  if kind == "Coroutine":
    return CoroutineFunc(
      yield_type=int(data["yield_type"]),
      state_def=(
        int(data["state_def"]) if data["state_def"] is not None else None
      ),
    )
  if kind == "Destructor":
    return DestructorFunc(owner=int(data["owner"]))
  if kind == "Closure":
    return ClosureFunc(env_def=int(data["env_def"]))
  if kind == "ExternC":
    return ExternCFunc(symbol=str(data["symbol"]))
  raise ValueError(f"Unknown FuncKind: {kind!r}")


def _proj_to_dict(proj: Projection) -> dict[str, Any]:
  match proj:
    case DerefProj():
      return {"kind": "Deref"}
    case FieldProj(index=idx):
      return {"kind": "Field", "index": idx}
    case IndexProj(local=loc):
      return {"kind": "Index", "local": loc}
    case UnwrapOptionalProj():
      return {"kind": "UnwrapOptional"}
    case TraitVariantProj(index=idx):
      return {"kind": "TraitVariant", "index": idx}


def _proj_from_dict(data: dict[str, Any]) -> Projection:
  kind = data["kind"]
  if kind == "Deref":
    return DerefProj()
  if kind == "Field":
    return FieldProj(index=int(data["index"]))
  if kind == "Index":
    return IndexProj(local=int(data["local"]))
  if kind == "UnwrapOptional":
    return UnwrapOptionalProj()
  if kind == "TraitVariant":
    return TraitVariantProj(index=int(data["index"]))
  raise ValueError(f"Unknown Projection kind: {kind!r}")


def _lvalue_to_dict(lv: Lvalue) -> dict[str, Any]:
  out: dict[str, Any] = {
    "local": lv.local,
    "projections": [_proj_to_dict(p) for p in lv.projections],
  }
  if lv.global_id is not None:
    out["global_id"] = lv.global_id
  return out


def _lvalue_from_dict(data: dict[str, Any]) -> Lvalue:
  raw_gid = data.get("global_id")
  return Lvalue(
    local=int(data["local"]),
    projections=tuple(_proj_from_dict(p) for p in data["projections"]),
    global_id=int(raw_gid) if raw_gid is not None else None,
  )


def _operand_to_dict(op: Operand) -> dict[str, Any]:
  match op:
    case CopyOperand(lvalue=lv):
      return {"kind": "Copy", "lvalue": _lvalue_to_dict(lv)}
    case MoveOperand(lvalue=lv):
      return {"kind": "Move", "lvalue": _lvalue_to_dict(lv)}
    case ConstOperand(value=val, type_id=tid):
      return {
        "kind": "Const",
        "value": _const_to_dict(val),
        "type_id": tid,
      }
    case BorrowOperand(lvalue=lv):
      return {"kind": "Borrow", "lvalue": _lvalue_to_dict(lv)}
    case BorrowVarOperand(lvalue=lv):
      return {"kind": "BorrowVar", "lvalue": _lvalue_to_dict(lv)}


def _operand_from_dict(data: dict[str, Any]) -> Operand:
  kind = data["kind"]
  if kind == "Copy":
    return CopyOperand(lvalue=_lvalue_from_dict(data["lvalue"]))
  if kind == "Move":
    return MoveOperand(lvalue=_lvalue_from_dict(data["lvalue"]))
  if kind == "Const":
    return ConstOperand(
      value=_const_from_dict(data["value"]),
      type_id=int(data["type_id"]),
    )
  if kind == "Borrow":
    return BorrowOperand(lvalue=_lvalue_from_dict(data["lvalue"]))
  if kind == "BorrowVar":
    return BorrowVarOperand(lvalue=_lvalue_from_dict(data["lvalue"]))
  raise ValueError(f"Unknown Operand kind: {kind!r}")


def _agg_kind_to_dict(kind: AggregateKind) -> dict[str, Any]:
  match kind:
    case StructAggregate(def_id=did):
      return {"kind": "Struct", "def_id": did}
    case MultiReturnAggregate():
      return {"kind": "MultiReturn"}
    case ArrayAggregate(elem_type=et):
      return {"kind": "Array", "elem_type": et}
    case FixedArrayAggregate(elem_type=et, length=length):
      return {"kind": "FixedArray", "elem_type": et, "length": length}
    case MapAggregate(key_type=kt, value_type=vt):
      return {"kind": "Map", "key_type": kt, "value_type": vt}
    case OptionalAggregate(inner_type=it):
      return {"kind": "Optional", "inner_type": it}


def _agg_kind_from_dict(data: dict[str, Any]) -> AggregateKind:
  kind = data["kind"]
  if kind == "Struct":
    return StructAggregate(def_id=int(data["def_id"]))
  if kind == "MultiReturn":
    return MultiReturnAggregate()
  if kind == "Array":
    return ArrayAggregate(elem_type=int(data["elem_type"]))
  if kind == "FixedArray":
    return FixedArrayAggregate(
      elem_type=int(data["elem_type"]), length=int(data["length"])
    )
  if kind == "Map":
    return MapAggregate(
      key_type=int(data["key_type"]), value_type=int(data["value_type"])
    )
  if kind == "Optional":
    return OptionalAggregate(inner_type=int(data["inner_type"]))
  raise ValueError(f"Unknown AggregateKind: {kind!r}")


def _rvalue_to_dict(rv: Rvalue) -> dict[str, Any]:
  # Tag names and field keys mirror Rust `Rvalue` (`#[serde(tag = "kind")]`).
  match rv:
    case UseRvalue(operand=op):
      return {"kind": "Use", "operand": _operand_to_dict(op)}
    case BinaryOpRvalue(op=op, lhs=lhs, rhs=rhs):
      return {
        "kind": "BinaryOp",
        "op": op.value,
        "lhs": _operand_to_dict(lhs),
        "rhs": _operand_to_dict(rhs),
      }
    case UnaryOpRvalue(op=op, operand=operand):
      return {
        "kind": "UnaryOp",
        "op": op.value,
        "operand": _operand_to_dict(operand),
      }
    case CastRvalue(operand=operand, target_type=tt):
      return {
        "kind": "Cast",
        "operand": _operand_to_dict(operand),
        "target_type": tt,
      }
    case AggregateRvalue(aggregate_kind=ak, fields=fields):
      return {
        "kind": "Aggregate",
        "aggregate_kind": _agg_kind_to_dict(ak),
        "fields": [_operand_to_dict(f) for f in fields],
      }
    case TagRvalue(lvalue=lv):
      return {"kind": "Tag", "lvalue": _lvalue_to_dict(lv)}
    case CloneProtoRvalue(proto=proto, arena=arena, overrides=overrides):
      return {
        "kind": "CloneProto",
        "proto": _operand_to_dict(proto),
        "arena": _lvalue_to_dict(arena) if arena is not None else None,
        "overrides": [
          {
            "field_index": ov.field_index,
            "value": _operand_to_dict(ov.value),
          }
          for ov in overrides
        ],
      }
    case ExplicitCopyRvalue(lvalue=lv):
      return {"kind": "ExplicitCopy", "lvalue": _lvalue_to_dict(lv)}
    case MakeClosureRvalue(func_id=fid, env=env):
      return {
        "kind": "MakeClosure",
        "func_id": fid,
        "env": _operand_to_dict(env),
      }
    case MakeTraitUnionRvalue(value=val, trait_def=td, concrete_def=cd):
      return {
        "kind": "MakeTraitUnion",
        "value": _operand_to_dict(val),
        "trait_def": td,
        "concrete_def": cd,
      }
    case MakeDynamicTraitRvalue(value=val, trait_def=td, concrete_def=cd):
      return {
        "kind": "MakeDynamicTrait",
        "value": _operand_to_dict(val),
        "trait_def": td,
        "concrete_def": cd,
      }


def _rvalue_from_dict(data: dict[str, Any]) -> Rvalue:
  # Keep branch order aligned with `_rvalue_to_dict` for 1:1 round-trip parity.
  kind = data["kind"]
  if kind == "Use":
    return UseRvalue(operand=_operand_from_dict(data["operand"]))
  if kind == "BinaryOp":
    return BinaryOpRvalue(
      op=BinOp(data["op"]),
      lhs=_operand_from_dict(data["lhs"]),
      rhs=_operand_from_dict(data["rhs"]),
    )
  if kind == "UnaryOp":
    return UnaryOpRvalue(
      op=UnOp(data["op"]),
      operand=_operand_from_dict(data["operand"]),
    )
  if kind == "Cast":
    return CastRvalue(
      operand=_operand_from_dict(data["operand"]),
      target_type=int(data["target_type"]),
    )
  if kind == "Aggregate":
    return AggregateRvalue(
      aggregate_kind=_agg_kind_from_dict(data["aggregate_kind"]),
      fields=tuple(_operand_from_dict(f) for f in data["fields"]),
    )
  if kind == "Tag":
    return TagRvalue(lvalue=_lvalue_from_dict(data["lvalue"]))
  if kind == "CloneProto":
    return CloneProtoRvalue(
      proto=_operand_from_dict(data["proto"]),
      arena=(
        _lvalue_from_dict(data["arena"]) if data["arena"] is not None else None
      ),
      overrides=tuple(
        CloneOverride(
          field_index=int(ov["field_index"]),
          value=_operand_from_dict(ov["value"]),
        )
        for ov in data["overrides"]
      ),
    )
  if kind == "ExplicitCopy":
    return ExplicitCopyRvalue(lvalue=_lvalue_from_dict(data["lvalue"]))
  if kind == "MakeClosure":
    return MakeClosureRvalue(
      func_id=int(data["func_id"]), env=_operand_from_dict(data["env"])
    )
  if kind == "MakeTraitUnion":
    return MakeTraitUnionRvalue(
      value=_operand_from_dict(data["value"]),
      trait_def=int(data["trait_def"]),
      concrete_def=int(data["concrete_def"]),
    )
  if kind == "MakeDynamicTrait":
    return MakeDynamicTraitRvalue(
      value=_operand_from_dict(data["value"]),
      trait_def=int(data["trait_def"]),
      concrete_def=int(data["concrete_def"]),
    )
  raise ValueError(f"Unknown Rvalue kind: {kind!r}")


def _stmt_to_dict(stmt: Statement) -> dict[str, Any]:
  match stmt:
    case AssignStmt(lvalue=lv, rvalue=rv, span=span):
      return {
        "kind": "Assign",
        "lvalue": _lvalue_to_dict(lv),
        "rvalue": _rvalue_to_dict(rv),
        "span": _span_to_dict(span),
      }
    case StartLocalStmt(local=loc):
      return {"kind": "StartLocal", "local": loc}
    case EndLocalStmt(local=loc):
      return {"kind": "EndLocal", "local": loc}
    case DropStmt(lvalue=lv, flag=flag, span=span):
      return {
        "kind": "Drop",
        "lvalue": _lvalue_to_dict(lv),
        "flag": flag,
        "span": _span_to_dict(span),
      }
    case SetDropFlagStmt(flag=flag, active=active):
      return {"kind": "SetDropFlag", "flag": flag, "active": active}
    case ArenaRegisterStmt(arena=arena, value=val, destructor=dtor):
      return {
        "kind": "ArenaRegister",
        "arena": _lvalue_to_dict(arena),
        "value": _lvalue_to_dict(val),
        "destructor": dtor,
      }
    case NoOpStmt():
      return {"kind": "NoOp"}


def _stmt_from_dict(data: dict[str, Any]) -> Statement:
  kind = data["kind"]
  if kind == "Assign":
    return AssignStmt(
      lvalue=_lvalue_from_dict(data["lvalue"]),
      rvalue=_rvalue_from_dict(data["rvalue"]),
      span=_span_from_dict(data["span"]),
    )
  if kind == "StartLocal":
    return StartLocalStmt(local=int(data["local"]))
  if kind == "EndLocal":
    return EndLocalStmt(local=int(data["local"]))
  if kind == "Drop":
    return DropStmt(
      lvalue=_lvalue_from_dict(data["lvalue"]),
      flag=int(data["flag"]) if data["flag"] is not None else None,
      span=_span_from_dict(data["span"]),
    )
  if kind == "SetDropFlag":
    return SetDropFlagStmt(flag=int(data["flag"]), active=bool(data["active"]))
  if kind == "ArenaRegister":
    return ArenaRegisterStmt(
      arena=_lvalue_from_dict(data["arena"]),
      value=_lvalue_from_dict(data["value"]),
      destructor=(
        int(data["destructor"]) if data["destructor"] is not None else None
      ),
    )
  if kind == "NoOp":
    return NoOpStmt()
  raise ValueError(f"Unknown Statement kind: {kind!r}")


def _callee_to_dict(callee: Callee) -> dict[str, Any]:
  match callee:
    case DirectCallee(func_id=fid):
      return {"kind": "Direct", "func_id": fid}
    case IndirectCallee(operand=op):
      return {"kind": "Indirect", "operand": _operand_to_dict(op)}
    case TraitMethodCallee(trait_def=td, method_index=mi):
      return {"kind": "TraitMethod", "trait_def": td, "method_index": mi}
    case IntrinsicCallee(name=name):
      return {"kind": "Intrinsic", "name": name}
    case ExternCCallee(symbol=sym):
      return {"kind": "ExternC", "symbol": sym}


def _callee_from_dict(data: dict[str, Any]) -> Callee:
  kind = data["kind"]
  if kind == "Direct":
    return DirectCallee(func_id=int(data["func_id"]))
  if kind == "Indirect":
    return IndirectCallee(operand=_operand_from_dict(data["operand"]))
  if kind == "TraitMethod":
    return TraitMethodCallee(
      trait_def=int(data["trait_def"]),
      method_index=int(data["method_index"]),
    )
  if kind == "Intrinsic":
    return IntrinsicCallee(name=str(data["name"]))
  if kind == "ExternC":
    return ExternCCallee(symbol=str(data["symbol"]))
  raise ValueError(f"Unknown Callee kind: {kind!r}")


def _term_to_dict(term: Terminator) -> dict[str, Any]:
  match term:
    case GotoTerm(target=t):
      return {"kind": "Goto", "target": t}
    case SwitchTerm(value=val, targets=targets, otherwise=other):
      return {
        "kind": "Switch",
        "value": _operand_to_dict(val),
        "targets": [{"value": st.value, "target": st.target} for st in targets],
        "otherwise": other,
      }
    case CallTerm(callee=c, args=args, dest=dest, next_block=nxt, span=span):
      return {
        "kind": "Call",
        "callee": _callee_to_dict(c),
        "args": [_operand_to_dict(a) for a in args],
        "dest": _lvalue_to_dict(dest),
        "next_block": nxt,
        "span": _span_to_dict(span),
      }
    case YieldTerm(value=val, resume=res, span=span):
      return {
        "kind": "Yield",
        "value": _operand_to_dict(val),
        "resume": res,
        "span": _span_to_dict(span),
      }
    case ReturnTerm():
      return {"kind": "Return"}
    case PanicTerm(message=msg, span=span):
      return {
        "kind": "Panic",
        "message": msg,
        "span": _span_to_dict(span),
      }
    case UnreachableTerm():
      return {"kind": "Unreachable"}


def _term_from_dict(data: dict[str, Any]) -> Terminator:
  kind = data["kind"]
  if kind == "Goto":
    return GotoTerm(target=int(data["target"]))
  if kind == "Switch":
    return SwitchTerm(
      value=_operand_from_dict(data["value"]),
      targets=tuple(
        SwitchTarget(value=int(st["value"]), target=int(st["target"]))
        for st in data["targets"]
      ),
      otherwise=int(data["otherwise"]),
    )
  if kind == "Call":
    return CallTerm(
      callee=_callee_from_dict(data["callee"]),
      args=tuple(_operand_from_dict(a) for a in data["args"]),
      dest=_lvalue_from_dict(data["dest"]),
      next_block=int(data["next_block"]),
      span=_span_from_dict(data["span"]),
    )
  if kind == "Yield":
    return YieldTerm(
      value=_operand_from_dict(data["value"]),
      resume=int(data["resume"]),
      span=_span_from_dict(data["span"]),
    )
  if kind == "Return":
    return ReturnTerm()
  if kind == "Panic":
    return PanicTerm(
      message=str(data["message"]),
      span=_span_from_dict(data["span"]),
    )
  if kind == "Unreachable":
    return UnreachableTerm()
  raise ValueError(f"Unknown Terminator kind: {kind!r}")


def _function_to_dict(fn: MirFunction) -> dict[str, Any]:
  return {
    "id": fn.id,
    "name": fn.name,
    "kind": _func_kind_to_dict(fn.kind),
    "params": list(fn.params),
    "return_type": fn.return_type,
    "locals": [
      {
        "id": loc.id,
        "name": loc.name,
        "type_id": loc.type_id,
        "mutable": loc.mutable,
        "is_borrowed_local": loc.is_borrowed_local,
        "needs_drop": loc.needs_drop,
        "span": _span_to_dict(loc.span),
      }
      for loc in fn.locals
    ],
    "blocks": [
      {
        "id": bb.id,
        "statements": [_stmt_to_dict(s) for s in bb.statements],
        "terminator": _term_to_dict(bb.terminator),
      }
      for bb in fn.blocks
    ],
    "span": _span_to_dict(fn.span),
  }


def _function_from_dict(fn: dict[str, Any]) -> MirFunction:
  return MirFunction(
    id=int(fn["id"]),
    name=str(fn["name"]),
    kind=_func_kind_from_dict(fn["kind"]),
    params=tuple(int(p) for p in fn["params"]),
    return_type=int(fn["return_type"]),
    locals=tuple(
      LocalDecl(
        id=int(loc["id"]),
        name=str(loc["name"]) if loc["name"] is not None else None,
        type_id=int(loc["type_id"]),
        mutable=bool(loc["mutable"]),
        is_borrowed_local=bool(loc["is_borrowed_local"]),
        needs_drop=bool(loc["needs_drop"]),
        span=_span_from_dict(loc["span"]),
      )
      for loc in fn["locals"]
    ),
    blocks=tuple(
      BasicBlock(
        id=int(bb["id"]),
        statements=tuple(_stmt_from_dict(s) for s in bb["statements"]),
        terminator=_term_from_dict(bb["terminator"]),
      )
      for bb in fn["blocks"]
    ),
    span=_span_from_dict(fn["span"]),
  )


def program_to_dict(program: MirProgram) -> dict[str, Any]:
  """Converts a `MirProgram` into a JSON-serializable dictionary."""
  return {
    "schema_version": program.schema_version,
    "types": [_type_to_dict(t) for t in program.types],
    "type_defs": [
      {
        "id": td.id,
        "name": td.name,
        "kind": _typedef_kind_to_dict(td.kind),
      }
      for td in program.type_defs
    ],
    "globals": [
      {
        "id": g.id,
        "name": g.name,
        "type_id": g.type_id,
        "mutable": g.mutable,
        "initializer": (
          _const_to_dict(g.initializer) if g.initializer is not None else None
        ),
        "span": _span_to_dict(g.span),
      }
      for g in program.globals
    ],
    "init_globals": program.init_globals,
    "functions": [_function_to_dict(fn) for fn in program.functions],
    "entry_point": program.entry_point,
  }


def program_from_dict(data: dict[str, Any]) -> MirProgram:
  """Deserializes a `MirProgram` from a JSON-decoded dictionary."""
  return MirProgram(
    schema_version=str(data["schema_version"]),
    types=tuple(_type_from_dict(t) for t in data["types"]),
    type_defs=tuple(
      MirTypeDef(
        id=int(td["id"]),
        name=str(td["name"]),
        kind=_typedef_kind_from_dict(td["kind"]),
      )
      for td in data["type_defs"]
    ),
    globals=tuple(
      MirGlobal(
        id=int(g["id"]),
        name=str(g["name"]),
        type_id=int(g["type_id"]),
        mutable=bool(g["mutable"]),
        initializer=(
          _const_from_dict(g["initializer"])
          if g["initializer"] is not None
          else None
        ),
        span=_span_from_dict(g["span"]),
      )
      for g in data["globals"]
    ),
    init_globals=(
      int(data["init_globals"]) if data["init_globals"] is not None else None
    ),
    functions=tuple(_function_from_dict(fn) for fn in data["functions"]),
    entry_point=(
      int(data["entry_point"]) if data["entry_point"] is not None else None
    ),
  )


def dumps_mir_json(program: MirProgram, *, indent: int = 2) -> str:
  """Serializes *program* into deterministic `.smir.json` text."""
  return (
    json.dumps(program_to_dict(program), indent=indent, allow_nan=False) + "\n"
  )


def loads_mir_json(raw: str) -> MirProgram:
  """Parses `.smir.json` text into a `MirProgram`."""
  data = json.loads(raw)
  if not isinstance(data, dict):
    raise ValueError("MIR JSON root must be an object")
  return program_from_dict(data)
