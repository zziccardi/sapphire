"""Canonical Sapphire-aligned textual printer for Sapphire MIR (`dump-mir`).

Produces deterministic, output-only text conforming to `docs/mir_design.md`
(ADR-5). Output must be byte-for-byte identical to the Rust printer in
`compiler/sapphire-mir/printer/`.
"""

from __future__ import annotations

import json

from sapphire.mir.schema import (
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
  Callee,
  CallTerm,
  CastRvalue,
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
  ExplicitCopyRvalue,
  ExternCCallee,
  ExternCFunc,
  FieldProj,
  FixedArrayAggregate,
  FixedArrayType,
  FloatConst,
  FloatType,
  FuncId,
  FuncItemConst,
  FunctionType,
  GotoTerm,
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
  MirGlobal,
  MirProgram,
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
  SwitchTerm,
  TagRvalue,
  Terminator,
  TestFunc,
  TraitDef,
  TraitMethodCallee,
  TraitUnionType,
  TraitVariantProj,
  TypeDefId,
  TypeId,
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

_BINOP_TEXT: dict[BinOp, str] = {
  BinOp.ADD: "+",
  BinOp.SUB: "-",
  BinOp.MUL: "*",
  BinOp.DIV: "/",
  BinOp.REM: "%",
  BinOp.EQ: "==",
  BinOp.NE: "!=",
  BinOp.LT: "<",
  BinOp.LE: "<=",
  BinOp.GT: ">",
  BinOp.GE: ">=",
}

_UNOP_TEXT: dict[UnOp, str] = {
  UnOp.NEG: "-",
  UnOp.NOT: "!",
}


_SIMPLE_TYPE_NAMES: dict[type[MirType], str] = {
  IntType: "int",
  FloatType: "float",
  BoolType: "bool",
  VoidType: "void",
  StringType: "String",
  ArenaType: "Arena",
  RangeType: "Range",
}


class _MirPrinter:
  """Internal formatter keeping symbol lookup tables for one `MirProgram`."""

  def __init__(self, program: MirProgram) -> None:
    self._program = program
    self._type_defs: dict[TypeDefId, MirTypeDef] = {
      td.id: td for td in program.type_defs
    }
    self._funcs: dict[FuncId, MirFunction] = {
      fn.id: fn for fn in program.functions
    }
    self._globals: dict[int, MirGlobal] = {g.id: g for g in program.globals}

  def _type_def_name(self, def_id: TypeDefId) -> str:
    td = self._type_defs.get(def_id)
    return td.name if td is not None else f"<typedef#{def_id}>"

  def _func_name(self, func_id: FuncId) -> str:
    fn = self._funcs.get(func_id)
    return fn.name if fn is not None else f"<func#{func_id}>"

  def _get_type(self, type_id: TypeId) -> MirType | None:
    if 0 <= type_id < len(self._program.types):
      return self._program.types[type_id]
    return None

  def _format_type(self, type_id: TypeId) -> str:
    return self._format_type_bounded(type_id, 0, set(), [4096])

  def _format_type_bounded(
    self,
    type_id: TypeId,
    depth: int,
    visiting: set[TypeId],
    budget: list[int],
  ) -> str:
    typ = self._get_type(type_id)
    if typ is None:
      return f"<type#{type_id}>"
    if depth > 128 or budget[0] <= 0:
      return f"<type#{type_id}:truncated>"
    if type_id in visiting:
      return f"<cycle#{type_id}>"
    budget[0] -= 1
    simple = _SIMPLE_TYPE_NAMES.get(type(typ))
    if simple is not None:
      return simple
    visiting.add(type_id)
    try:
      return self._format_compound_type(typ, type_id, depth, visiting, budget)
    finally:
      visiting.discard(type_id)

  def _format_compound_type(
    self,
    typ: MirType,
    type_id: TypeId,
    depth: int,
    visiting: set[TypeId],
    budget: list[int],
  ) -> str:
    def fmt(tid: TypeId) -> str:
      return self._format_type_bounded(tid, depth + 1, visiting, budget)
    match typ:
      case OptionalType(inner=inner):
        return f"{fmt(inner)}?"
      case MultiReturnType(types=types):
        return ", ".join(fmt(t) for t in types)
      case FunctionType(params=params, return_type=ret):
        p_str = ", ".join(fmt(p) for p in params)
        return f"({p_str}) -> {fmt(ret)}"
      case (
        StructType(def_id=did)
        | ProtoType(def_id=did)
        | EnumType(def_id=did)
        | TraitUnionType(def_id=did)
      ):
        return self._type_def_name(did)
      case ArrayType(elem=elem):
        return f"[{fmt(elem)}]"
      case FixedArrayType(elem=elem, length=length):
        return f"[{fmt(elem)}; {length}]"
      case MapType(key=key, value=val):
        return f"[{fmt(key)}: {fmt(val)}]"
      case CoroutineType(yield_type=yt):
        return f"Coroutine<{fmt(yt)}>"
      case RefType(inner=inner):
        return f"Ref<{fmt(inner)}>"
      case SharedRefType(inner=inner):
        return f"SharedRef<{fmt(inner)}>"
      case WeakRefType(inner=inner):
        return f"WeakRef<{fmt(inner)}>"
      case DynamicTraitType(def_id=did):
        return f"Dynamic<{self._type_def_name(did)}>"
      case BorrowType(inner=inner, mutable=mutable):
        prefix = "borrow var" if mutable else "borrow"
        return f"{prefix} {fmt(inner)}"
    return f"<type#{type_id}>"  # pragma: no cover

  def _format_const(self, val: ConstValue) -> str:
    match val:
      case IntConst(value=v):
        return str(v)
      case FloatConst(value=v):
        return repr(v)
      case BoolConst(value=v):
        return "true" if v else "false"
      case StringConst(value=v):
        return json.dumps(v, ensure_ascii=False)
      case VoidConst():
        return "void"
      case NoneConst():
        return "none"
      case EnumVariantConst(def_id=did, variant=var):
        return f"{self._type_def_name(did)}.{var}"
      case FuncItemConst(func_id=fid):
        return self._func_name(fid)

  def _resolve_field_name(
    self, current_type: MirType | None, index: int
  ) -> tuple[str, MirType | None]:
    if isinstance(current_type, (StructType, ProtoType)):
      td = self._type_defs.get(current_type.def_id)
      if (
        td is not None
        and isinstance(td.kind, (StructDef, ProtoDef))
        and 0 <= index < len(td.kind.fields)
      ):
        fld = td.kind.fields[index]
        return fld.name, self._get_type(fld.type_id)
    if isinstance(current_type, MultiReturnType) and 0 <= index < len(
      current_type.types
    ):
      return str(index), self._get_type(current_type.types[index])
    return str(index), None

  def _format_lvalue(self, lv: Lvalue, fn: MirFunction) -> str:
    if lv.global_id is not None:
      glob = self._globals.get(lv.global_id)
      text = (
        f"@{glob.name}" if glob is not None else f"@<global#{lv.global_id}>"
      )
      cur_type = self._get_type(glob.type_id) if glob is not None else None
    else:
      text = f"_{lv.local}"
      cur_type = None
      if 0 <= lv.local < len(fn.locals):
        cur_type = self._get_type(fn.locals[lv.local].type_id)

    for proj in lv.projections:
      match proj:
        case DerefProj():
          text = f"*{text}"
          if isinstance(
            cur_type, (BorrowType, RefType, SharedRefType, WeakRefType)
          ):
            cur_type = self._get_type(cur_type.inner)
          else:
            cur_type = None
        case FieldProj(index=idx):
          fname, cur_type = self._resolve_field_name(cur_type, idx)
          text = f"{text}.{fname}"
        case IndexProj(local=idx_local):
          text = f"{text}[_{idx_local}]"
          if isinstance(cur_type, (ArrayType, FixedArrayType)):
            cur_type = self._get_type(cur_type.elem)
          else:
            cur_type = None
        case UnwrapOptionalProj():
          text = f"({text} as value)"
          if isinstance(cur_type, OptionalType):
            cur_type = self._get_type(cur_type.inner)
          else:
            cur_type = None
        case TraitVariantProj(index=idx):
          variant_name = f"variant#{idx}"
          next_type: MirType | None = None
          if isinstance(cur_type, TraitUnionType):
            td = self._type_defs.get(cur_type.def_id)
            if (
              td is not None
              and isinstance(td.kind, TraitDef)
              and 0 <= idx < len(td.kind.implementors)
            ):
              impl_id = td.kind.implementors[idx]
              variant_name = self._type_def_name(impl_id)
              impl_td = self._type_defs.get(impl_id)
              if impl_td is not None and isinstance(impl_td.kind, ProtoDef):
                next_type = ProtoType(def_id=impl_id)
              else:
                next_type = StructType(def_id=impl_id)
          text = f"({text} as {variant_name})"
          cur_type = next_type
    return text

  def _format_operand(self, op: Operand, fn: MirFunction) -> str:
    match op:
      case CopyOperand(lvalue=lv):
        return f"copy {self._format_lvalue(lv, fn)}"
      case MoveOperand(lvalue=lv):
        return f"move {self._format_lvalue(lv, fn)}"
      case ConstOperand(value=val):
        return self._format_const(val)
      case BorrowOperand(lvalue=lv):
        return f"borrow {self._format_lvalue(lv, fn)}"
      case BorrowVarOperand(lvalue=lv):
        return f"borrow var {self._format_lvalue(lv, fn)}"

  def _format_rvalue(self, rv: Rvalue, fn: MirFunction) -> str:
    match rv:
      case UseRvalue(operand=op):
        return self._format_operand(op, fn)
      case BinaryOpRvalue(op=op, lhs=lhs, rhs=rhs):
        l_str = self._format_operand(lhs, fn)
        r_str = self._format_operand(rhs, fn)
        return f"{l_str} {_BINOP_TEXT[op]} {r_str}"
      case UnaryOpRvalue(op=op, operand=operand):
        return f"{_UNOP_TEXT[op]}{self._format_operand(operand, fn)}"
      case CastRvalue(operand=operand, target_type=tt):
        return f"{self._format_operand(operand, fn)} as {self._format_type(tt)}"
      case AggregateRvalue(aggregate_kind=ak, fields=fields):
        return self._format_aggregate(ak, fields, fn)
      case TagRvalue(lvalue=lv):
        return f"tag({self._format_lvalue(lv, fn)})"
      case CloneProtoRvalue(proto=proto, arena=arena, overrides=overrides):
        base = f"clone {self._format_operand(proto, fn)}"
        if arena is not None:
          base += f" in {self._format_lvalue(arena, fn)}"
        proto_def = self._proto_def_for_operand(proto, fn)
        parts: list[str] = []
        for ov in overrides:
          fname = (
            proto_def.fields[ov.field_index].name
            if proto_def is not None
            and 0 <= ov.field_index < len(proto_def.fields)
            else str(ov.field_index)
          )
          parts.append(f"{fname} = {self._format_operand(ov.value, fn)}")
        inner = f" {', '.join(parts)} " if parts else ""
        return f"{base} {{{inner}}}"
      case ExplicitCopyRvalue(lvalue=lv):
        return f"explicit_copy {self._format_lvalue(lv, fn)}"
      case MakeClosureRvalue(func_id=fid, env=env):
        e_str = self._format_operand(env, fn)
        return f"closure {self._func_name(fid)}({e_str})"
      case MakeTraitUnionRvalue(value=val, trait_def=td):
        v_str = self._format_operand(val, fn)
        return f"trait_union({v_str} as {self._type_def_name(td)})"
      case MakeDynamicTraitRvalue(value=val, trait_def=td):
        v_str = self._format_operand(val, fn)
        return f"dynamic_trait({v_str} as Dynamic<{self._type_def_name(td)}>)"

  def _proto_def_for_operand(
    self, op: Operand, fn: MirFunction
  ) -> ProtoDef | None:
    if isinstance(
      op, (CopyOperand, MoveOperand, BorrowOperand, BorrowVarOperand)
    ):
      base_tid: int | None = None
      if op.lvalue.global_id is not None:
        glob = self._globals.get(op.lvalue.global_id)
        if glob is not None:
          base_tid = glob.type_id
      elif 0 <= op.lvalue.local < len(fn.locals):
        base_tid = fn.locals[op.lvalue.local].type_id
      if base_tid is not None:
        typ = self._get_type(base_tid)
        if isinstance(typ, BorrowType):
          typ = self._get_type(typ.inner)
        if isinstance(typ, ProtoType):
          td = self._type_defs.get(typ.def_id)
          if td is not None and isinstance(td.kind, ProtoDef):
            return td.kind
    return None

  def _format_aggregate(
    self,
    ak: object,
    fields: tuple[Operand, ...],
    fn: MirFunction,
  ) -> str:
    if isinstance(ak, StructAggregate):
      name = self._type_def_name(ak.def_id)
      td = self._type_defs.get(ak.def_id)
      parts: list[str] = []
      for i, fld_op in enumerate(fields):
        fname = (
          td.kind.fields[i].name
          if td is not None
          and isinstance(td.kind, StructDef)
          and i < len(td.kind.fields)
          else str(i)
        )
        parts.append(f"{fname} = {self._format_operand(fld_op, fn)}")
      inner = f" {', '.join(parts)} " if parts else ""
      return f"{name} {{{inner}}}"
    if isinstance(ak, MultiReturnAggregate):
      inner = ", ".join(self._format_operand(f, fn) for f in fields)
      return f"return_pack({inner})"
    if isinstance(ak, ArrayAggregate):
      inner = ", ".join(self._format_operand(f, fn) for f in fields)
      return f"[{inner}]"
    if isinstance(ak, FixedArrayAggregate):
      inner = ", ".join(self._format_operand(f, fn) for f in fields)
      return f"[{inner}; {ak.length}]"
    if isinstance(ak, MapAggregate):
      pairs: list[str] = []
      for i in range(0, len(fields), 2):
        k_str = self._format_operand(fields[i], fn)
        v_str = (
          self._format_operand(fields[i + 1], fn)
          if i + 1 < len(fields)
          else "none"
        )
        pairs.append(f"{k_str}: {v_str}")
      inner = f" {', '.join(pairs)} " if pairs else ""
      return f"{{{inner}}}"
    if isinstance(ak, OptionalAggregate):
      inner = self._format_operand(fields[0], fn) if fields else "none"
      return f"optional({inner})"
    return f"<aggregate:{ak!r}>"  # pragma: no cover

  def _format_stmt(self, stmt: Statement, fn: MirFunction) -> str:
    match stmt:
      case AssignStmt(lvalue=lv, rvalue=rv):
        return f"{self._format_lvalue(lv, fn)} = {self._format_rvalue(rv, fn)};"
      case StartLocalStmt(local=loc):
        return f"start _{loc};"
      case EndLocalStmt(local=loc):
        return f"end _{loc};"
      case DropStmt(lvalue=lv, flag=flag):
        lv_str = self._format_lvalue(lv, fn)
        if flag is not None:
          return f"drop {lv_str} if _{flag};"
        return f"drop {lv_str};"
      case SetDropFlagStmt(flag=flag, active=active):
        val = "true" if active else "false"
        return f"drop_flag _{flag} = {val};"
      case ArenaRegisterStmt(arena=arena, value=val, destructor=dtor):
        a_str = self._format_lvalue(arena, fn)
        v_str = self._format_lvalue(val, fn)
        if dtor is not None:
          d_name = self._func_name(dtor)
          return f"arena_register {a_str}, {v_str}, dtor {d_name};"
        return f"arena_register {a_str}, {v_str};"
      case NoOpStmt():
        return "noop;"

  def _format_callee(self, callee: Callee, fn: MirFunction) -> str:
    match callee:
      case DirectCallee(func_id=fid):
        return self._func_name(fid)
      case IndirectCallee(operand=op):
        if isinstance(op, (CopyOperand, MoveOperand)):
          return f"(*{self._format_lvalue(op.lvalue, fn)})"
        return f"({self._format_operand(op, fn)})"
      case TraitMethodCallee(trait_def=td_id, method_index=mi):
        tname = self._type_def_name(td_id)
        td = self._type_defs.get(td_id)
        mname = (
          td.kind.methods[mi].name
          if td is not None
          and isinstance(td.kind, TraitDef)
          and 0 <= mi < len(td.kind.methods)
          else f"method#{mi}"
        )
        return f"{tname}.{mname}"
      case IntrinsicCallee(name=name):
        return f"@intrinsic({name})"
      case ExternCCallee(symbol=sym):
        return f"@extern({json.dumps(sym, ensure_ascii=False)})"

  def _is_bool_operand(self, op: Operand, fn: MirFunction) -> bool:
    if isinstance(op, ConstOperand):
      return isinstance(op.value, BoolConst)
    if isinstance(op, (CopyOperand, MoveOperand)) and not op.lvalue.projections:
      if op.lvalue.global_id is not None:
        glob = self._globals.get(op.lvalue.global_id)
        return glob is not None and isinstance(
          self._get_type(glob.type_id), BoolType
        )
      loc = op.lvalue.local
      if 0 <= loc < len(fn.locals):
        return isinstance(self._get_type(fn.locals[loc].type_id), BoolType)
    return False

  def _format_term(self, term: Terminator, fn: MirFunction) -> str:
    match term:
      case GotoTerm(target=t):
        return f"goto bb{t};"
      case SwitchTerm(value=val, targets=targets, otherwise=other):
        is_bool = self._is_bool_operand(val, fn)
        arms: list[str] = []
        for st in targets:
          if is_bool:
            pat = "true" if st.value != 0 else "false"
          else:
            pat = str(st.value)
          arms.append(f"{pat} -> bb{st.target}")
        arms.append(f"... -> bb{other}")
        val_str = self._format_operand(val, fn)
        return f"switch {val_str} {{ {', '.join(arms)} }};"
      case CallTerm(callee=c, args=args, dest=dest, next_block=nxt):
        dest_str = self._format_lvalue(dest, fn)
        c_str = self._format_callee(c, fn)
        a_str = ", ".join(self._format_operand(a, fn) for a in args)
        return f"{dest_str} = call {c_str}({a_str}) -> bb{nxt};"
      case YieldTerm(value=val, resume=res):
        return f"yield {self._format_operand(val, fn)} -> bb{res};"
      case ReturnTerm():
        return "return;"
      case PanicTerm(message=msg):
        return f"panic {json.dumps(msg, ensure_ascii=False)};"
      case UnreachableTerm():
        return "unreachable;"

  def _format_type_def(self, td: MirTypeDef) -> list[str]:
    match td.kind:
      case StructDef() as sd:
        attrs: list[str] = []
        if sd.destructor is not None:
          attrs.append(f"dtor: {self._func_name(sd.destructor)}")
        if sd.copy_hook is not None:
          attrs.append(f"copy: {self._func_name(sd.copy_hook)}")
        if sd.has_diamond_destructor:
          attrs.append("diamond_dtor")
        attr_str = f" [{', '.join(attrs)}]" if attrs else ""
        fields = ", ".join(
          f"{f.name}: {self._format_type(f.type_id)}" for f in sd.fields
        )
        body = f" {fields} " if fields else ""
        return [f"struct {td.name}{attr_str} {{{body}}};"]
      case ProtoDef() as pd:
        parent = (
          f": {self._type_def_name(pd.parent)}" if pd.parent is not None else ""
        )
        attrs = []
        if pd.destructor is not None:
          attrs.append(f"dtor: {self._func_name(pd.destructor)}")
        attr_str = f" [{', '.join(attrs)}]" if attrs else ""
        fields = ", ".join(
          f"{f.name}: {self._format_type(f.type_id)}" for f in pd.fields
        )
        body = f" {fields} " if fields else ""
        return [f"proto {td.name}{parent}{attr_str} {{{body}}};"]
      case EnumDef() as ed:
        backing = "String" if ed.is_string_backed else "int"
        variants = ", ".join(
          f"{v.name} = {self._format_const(v.value)}" for v in ed.variants
        )
        body = f" {variants} " if variants else ""
        return [f"enum {td.name}: {backing} {{{body}}};"]
      case TraitDef() as trd:
        attrs = []
        if trd.is_arena_safe:
          attrs.append("arena_safe")
        if trd.implementors:
          impls = ", ".join(self._type_def_name(i) for i in trd.implementors)
          attrs.append(f"impls: {impls}")
        attr_str = f" [{', '.join(attrs)}]" if attrs else ""
        lines = [f"trait {td.name}{attr_str} {{"]
        for m in trd.methods:
          prefix = {
            ReceiverKind.IMMUTABLE: "func",
            ReceiverKind.MUTABLE: "var func",
            ReceiverKind.STATIC: "static func",
          }[m.receiver_kind]
          p_str = ", ".join(self._format_type(p) for p in m.params)
          r_str = self._format_type(m.return_type)
          lines.append(f"  {prefix} {m.name}({p_str}): {r_str};")
        lines.append("}")
        return lines

  def _format_global(self, g: MirGlobal) -> str:
    kw = "var" if g.mutable else "let"
    t_str = self._format_type(g.type_id)
    if g.initializer is not None:
      init_str = self._format_const(g.initializer)
      return f"global {kw} {g.name}: {t_str} = {init_str};"
    return f"global {kw} {g.name}: {t_str};"

  def _format_func_header(self, fn: MirFunction) -> str:
    param_strs: list[str] = []
    for p_id in fn.params:
      if 0 <= p_id < len(fn.locals):
        p_ty = self._format_type(fn.locals[p_id].type_id)
      else:
        p_ty = "<unknown>"
      param_strs.append(f"_{p_id}: {p_ty}")
    params = ", ".join(param_strs)
    ret = self._format_type(fn.return_type)
    match fn.kind:
      case NormalFunc():
        prefix = "func"
      case TestFunc():
        prefix = "test func"
      case CoroutineFunc():
        prefix = "coro func"
      case DestructorFunc():
        prefix = "dtor func"
      case ClosureFunc():
        prefix = "closure func"
      case ExternCFunc():
        prefix = 'extern "C" func'
    return f"{prefix} {fn.name}({params}): {ret}"

  def _format_function(self, fn: MirFunction) -> list[str]:
    header = self._format_func_header(fn)
    if isinstance(fn.kind, ExternCFunc):
      return [f"{header};"]

    lines = [f"{header} {{"]
    param_set = set(fn.params)
    for loc in fn.locals:
      if loc.id in param_set:
        continue
      kw = "var" if loc.mutable else "let"
      t_str = self._format_type(loc.type_id)
      tags: list[str] = []
      if loc.is_borrowed_local:
        tags.append("borrowed")
      if loc.needs_drop:
        tags.append("needs_drop")
      comment = f"  // {', '.join(tags)}" if tags else ""
      lines.append(f"  {kw} _{loc.id}: {t_str};{comment}")

    for bb in fn.blocks:
      lines.append("")
      lines.append(f"  bb{bb.id}: {{")
      lines.extend(
        f"    {self._format_stmt(stmt, fn)}" for stmt in bb.statements
      )
      lines.append(f"    {self._format_term(bb.terminator, fn)}")
      lines.append("  }")

    lines.append("}")
    return lines

  def render(self) -> str:
    sections: list[str] = [f"mir_version {self._program.schema_version};"]
    if self._program.type_defs:
      td_lines: list[str] = []
      for td in self._program.type_defs:
        td_lines.extend(self._format_type_def(td))
      sections.append("\n".join(td_lines))
    if self._program.globals:
      sections.append(
        "\n".join(self._format_global(g) for g in self._program.globals)
      )
    sections.extend(
      "\n".join(self._format_function(fn)) for fn in self._program.functions
    )
    return "\n\n".join(sections) + "\n"


def print_mir(program: MirProgram) -> str:
  """Renders *program* in Sapphire's canonical textual MIR format."""
  return _MirPrinter(program).render()
