"""Structural and type-invariant verifier for Sapphire MIR (`mir_verify`).

Enforces every invariant specified in `docs/mir_design.md` before and after
MIR transformation passes, matching the Rust verifier in
`compiler/sapphire-mir/verifier/`.
"""

from __future__ import annotations

import re
from typing import override

from sapphire.mir.schema import (
  KNOWN_INTRINSICS,
  MIR_SCHEMA_VERSION,
  AggregateRvalue,
  ArenaRegisterStmt,
  ArenaType,
  ArrayType,
  AssignStmt,
  BinaryOpRvalue,
  BoolType,
  BorrowOperand,
  BorrowType,
  BorrowVarOperand,
  CallTerm,
  CastRvalue,
  CloneProtoRvalue,
  ClosureFunc,
  ConstOperand,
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
  ExplicitCopyRvalue,
  ExternCFunc,
  FieldProj,
  FixedArrayType,
  FunctionType,
  GotoTerm,
  IndexProj,
  IndirectCallee,
  IntrinsicCallee,
  IntType,
  Lvalue,
  MakeClosureRvalue,
  MakeDynamicTraitRvalue,
  MakeTraitUnionRvalue,
  MapType,
  MirFunction,
  MirGlobal,
  MirProgram,
  MirType,
  MirTypeDef,
  MoveOperand,
  MultiReturnType,
  NoOpStmt,
  Operand,
  OptionalType,
  PanicTerm,
  ProtoDef,
  ProtoType,
  RefType,
  ReturnTerm,
  Rvalue,
  SetDropFlagStmt,
  SharedRefType,
  StartLocalStmt,
  Statement,
  StructDef,
  StructType,
  SwitchTerm,
  TagRvalue,
  Terminator,
  TraitDef,
  TraitMethodCallee,
  TraitUnionType,
  TraitVariantProj,
  TypeDefId,
  TypeId,
  UnaryOpRvalue,
  UnreachableTerm,
  UnwrapOptionalProj,
  UseRvalue,
  VoidType,
  WeakRefType,
  YieldTerm,
)
from sapphire.mir.verifier_checks import (
  _BorrowVal,
  _MirStrictChecksMixin,
  _ResolvedType,
  _transfer_return_local,
)

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


class MirVerificationError(ValueError):
  """Raised by `assert_valid_mir` when one or more MIR invariants fail."""

  def __init__(self, errors: list[str]) -> None:
    self.errors = errors
    super().__init__(
      "MIR verification failed:\n" + "\n".join(f"  - {e}" for e in errors)
    )


class _MirVerifier(_MirStrictChecksMixin):
  """Stateful structural verifier collecting errors across a `MirProgram`."""

  def __init__(
    self,
    program: MirProgram,
    *,
    post_trait_lowering: bool,
    post_coroutine_transform: bool,
  ) -> None:
    self._program = program
    self._post_trait = post_trait_lowering
    self._post_coro = post_coroutine_transform
    self.errors: list[str] = []
    self._expected_major = int(_SEMVER_RE.match(MIR_SCHEMA_VERSION).group(1))  # type: ignore[union-attr]
    self._type_defs: dict[TypeDefId, MirTypeDef] = {}
    self._func_ids: set[int] = set()
    self._funcs: dict[int, MirFunction] = {}
    self._globals: dict[int, MirGlobal] = {}

  @override
  def _err(self, msg: str) -> None:
    self.errors.append(msg)

  @override
  def _check_type_id(self, type_id: TypeId, ctx: str) -> MirType | None:
    if 0 <= type_id < len(self._program.types):
      return self._program.types[type_id]
    self._err(f"{ctx}: invalid TypeId {type_id}")
    return None

  @override
  def _check_typedef_id(self, def_id: TypeDefId, ctx: str) -> MirTypeDef | None:
    td = self._type_defs.get(def_id)
    if td is None:
      self._err(f"{ctx}: invalid TypeDefId {def_id}")
    return td

  @override
  def _check_func_id(self, func_id: int, ctx: str) -> None:
    if func_id not in self._func_ids:
      self._err(f"{ctx}: invalid FuncId {func_id}")

  def _verify_schema_version(self) -> None:
    match = _SEMVER_RE.match(self._program.schema_version)
    if match is None:
      self._err(
        f"invalid SemVer schema_version: {self._program.schema_version!r}"
      )
      return
    major = int(match.group(1))
    if major != self._expected_major:
      self._err(
        f"incompatible schema_version major {major} "
        f"(expected {self._expected_major})"
      )

  def _verify_tables(self) -> None:
    for idx, td in enumerate(self._program.type_defs):
      if td.id != idx:
        self._err(f"type_defs[{idx}]: id {td.id} does not match index {idx}")
      self._type_defs[td.id] = td

    for idx, fn in enumerate(self._program.functions):
      if fn.id != idx:
        self._err(f"functions[{idx}]: id {fn.id} does not match index {idx}")
      self._func_ids.add(fn.id)
      self._funcs[fn.id] = fn

    for idx, glob in enumerate(self._program.globals):
      if glob.id != idx:
        self._err(f"globals[{idx}]: id {glob.id} does not match index {idx}")
      self._globals[glob.id] = glob

    if self._program.init_globals is not None:
      self._check_func_id(self._program.init_globals, "program.init_globals")
    if self._program.entry_point is not None:
      self._check_func_id(self._program.entry_point, "program.entry_point")

  def _verify_ref_target(self, inner: TypeId, ctx: str) -> None:
    inner_t = self._check_type_id(inner, ctx)
    if isinstance(inner_t, MultiReturnType):
      self._err(f"{ctx}: MultiReturn cannot be boxed in Ref/SharedRef")
      return
    self._verify_ref_target_recursive(inner, ctx, set())

  def _verify_ref_target_recursive(
    self, tid: TypeId, ctx: str, visiting: set[TypeId]
  ) -> None:
    if tid in visiting or not (0 <= tid < len(self._program.types)):
      return
    visiting.add(tid)
    typ = self._program.types[tid]
    if isinstance(typ, ProtoType):
      self._err(f"{ctx}: Proto cannot be boxed in Ref/SharedRef")
    elif isinstance(typ, (TraitUnionType, DynamicTraitType)):
      td = self._type_defs.get(typ.def_id)
      if (
        td is not None
        and isinstance(td.kind, TraitDef)
        and td.kind.is_arena_safe
      ):
        self._err(
          f"{ctx}: arena_safe trait {td.name!r} cannot be boxed "
          "in Ref/SharedRef"
        )
    elif isinstance(
      typ,
      (OptionalType, WeakRefType, RefType, SharedRefType),
    ):
      self._verify_ref_target_recursive(typ.inner, ctx, visiting)
    elif isinstance(typ, (ArrayType, FixedArrayType)):
      self._verify_ref_target_recursive(typ.elem, ctx, visiting)
    elif isinstance(typ, MapType):
      self._verify_ref_target_recursive(typ.key, ctx, visiting)
      self._verify_ref_target_recursive(typ.value, ctx, visiting)
    elif isinstance(typ, StructType):
      td = self._type_defs.get(typ.def_id)
      if td is not None and isinstance(td.kind, StructDef):
        for fld in td.kind.fields:
          self._verify_ref_target_recursive(fld.type_id, ctx, visiting)

  def _verify_typedef_ref(
    self, def_id: TypeDefId, expected_kind: type, label: str, ctx: str
  ) -> None:
    td = self._check_typedef_id(def_id, ctx)
    if td is not None and not isinstance(td.kind, expected_kind):
      kind_name = expected_kind.__name__.removesuffix("Def")
      self._err(f"{ctx}: {label} references non-{kind_name} def {def_id}")

  def _verify_one_type(self, typ: MirType, ctx: str) -> None:
    typedef_checks: dict[type[MirType], tuple[type, str]] = {
      StructType: (StructDef, "StructType"),
      ProtoType: (ProtoDef, "ProtoType"),
      EnumType: (EnumDef, "EnumType"),
      TraitUnionType: (TraitDef, "TraitUnion"),
      DynamicTraitType: (TraitDef, "DynamicTrait"),
    }
    check = typedef_checks.get(type(typ))
    if check is not None:
      if isinstance(typ, TraitUnionType) and self._post_trait:
        self._err(f"{ctx}: TraitUnion remains after trait_lowering")
      expected_kind, label = check
      self._verify_typedef_ref(typ.def_id, expected_kind, label, ctx)  # type: ignore[union-attr]
      return

    match typ:
      case CoroutineType(yield_type=inner):
        if self._post_coro:
          self._err(f"{ctx}: Coroutine type remains after coroutine_transform")
        if isinstance(self._check_type_id(inner, ctx), MultiReturnType):
          self._err(f"{ctx}: MultiReturn cannot be a Coroutine yield type")
      case (
        OptionalType(inner=inner)
        | WeakRefType(inner=inner)
        | BorrowType(inner=inner)
      ):
        if isinstance(self._check_type_id(inner, ctx), MultiReturnType):
          self._err(
            f"{ctx}: MultiReturn cannot appear inside {type(typ).__name__}"
          )
      case MultiReturnType(types=subtypes):
        if len(subtypes) < 2:
          self._err(f"{ctx}: MultiReturn must have at least 2 types")
        for st in subtypes:
          if isinstance(self._check_type_id(st, ctx), MultiReturnType):
            self._err(f"{ctx}: nested MultiReturn is prohibited")
      case _:
        self._verify_container_type(typ, ctx)

  def _verify_container_type(self, typ: MirType, ctx: str) -> None:
    match typ:
      case FunctionType(params=params, return_type=ret):
        for p in params:
          if isinstance(self._check_type_id(p, ctx), MultiReturnType):
            self._err(f"{ctx}: MultiReturn cannot be a parameter type")
        self._check_type_id(ret, ctx)
      case ArrayType(elem=elem) | FixedArrayType(elem=elem):
        if isinstance(self._check_type_id(elem, ctx), MultiReturnType):
          self._err(f"{ctx}: MultiReturn cannot be an array element")
        if isinstance(typ, FixedArrayType) and typ.length < 0:
          self._err(f"{ctx}: FixedArray length must be non-negative")
      case MapType(key=key, value=val):
        kt = self._check_type_id(key, ctx)
        vt = self._check_type_id(val, ctx)
        if isinstance(kt, MultiReturnType) or isinstance(vt, MultiReturnType):
          self._err(f"{ctx}: MultiReturn cannot appear in Map type")
        elif kt is not None and not self._is_valid_map_key_type(kt):
          self._err(f"{ctx}: Map key must be String, Int, or Enum, got {kt}")
      case RefType(inner=inner) | SharedRefType(inner=inner):
        self._verify_ref_target(inner, ctx)
      case _:
        pass

  def _verify_types(self) -> None:
    for idx, typ in enumerate(self._program.types):
      self._verify_one_type(typ, f"types[{idx}]")
    self._verify_type_cycles_and_depth()

  def _verify_type_cycles_and_depth(self) -> None:
    color = [0] * len(self._program.types)
    for idx in range(len(self._program.types)):
      if color[idx] == 0:
        self._dfs_type_acyclic(idx, 0, color, [4096])

  def _dfs_type_acyclic(
    self, tid: int, depth: int, color: list[int], budget: list[int]
  ) -> None:
    if not (0 <= tid < len(self._program.types)):
      return
    if depth > 128:
      self._err(f"types[{tid}]: type nesting depth exceeds limit (128)")
      return
    if budget[0] <= 0:
      self._err(f"types[{tid}]: type expansion exceeds DAG node limit (4096)")
      return
    budget[0] -= 1
    if color[tid] == 1:
      self._err(f"types[{tid}]: cyclic MirType definition")
      return
    if color[tid] == 2 and depth == 0:
      return
    color[tid] = 1
    for child in _type_children(self._program.types[tid]):
      self._dfs_type_acyclic(child, depth + 1, color, budget)
    color[tid] = 2

  def _verify_struct_def(self, sd: StructDef, ctx: str) -> None:
    for f in sd.fields:
      ft = self._check_type_id(f.type_id, f"{ctx}.{f.name}")
      if isinstance(ft, MultiReturnType):
        self._err(f"{ctx}.{f.name}: MultiReturn cannot be a struct field")
    if sd.destructor is not None:
      self._check_func_id(sd.destructor, f"{ctx}.destructor")
    if sd.copy_hook is not None:
      self._check_func_id(sd.copy_hook, f"{ctx}.copy_hook")
    for pdtor in sd.parent_destructors:
      self._check_func_id(pdtor, f"{ctx}.parent_destructors")
    for te in sd.traits:
      self._check_typedef_id(te.trait_def, f"{ctx}.traits")
      for mid in te.methods:
        self._check_func_id(mid, f"{ctx}.traits")

  def _verify_proto_def(self, pd: ProtoDef, ctx: str) -> None:
    for f in pd.fields:
      ft = self._check_type_id(f.type_id, f"{ctx}.{f.name}")
      if isinstance(ft, MultiReturnType):
        self._err(f"{ctx}.{f.name}: MultiReturn cannot be a proto field")
    if pd.parent is not None:
      parent_td = self._check_typedef_id(pd.parent, f"{ctx}.parent")
      if parent_td is not None and not isinstance(parent_td.kind, ProtoDef):
        self._err(f"{ctx}: proto parent {pd.parent} is not a Proto")
    if pd.destructor is not None:
      self._check_func_id(pd.destructor, f"{ctx}.destructor")
    for te in pd.traits:
      ttd = self._check_typedef_id(te.trait_def, f"{ctx}.traits")
      if (
        ttd is not None
        and isinstance(ttd.kind, TraitDef)
        and not ttd.kind.is_arena_safe
      ):
        self._err(f"{ctx}: proto implements non-arena_safe trait {ttd.name!r}")
      for mid in te.methods:
        self._check_func_id(mid, f"{ctx}.traits")

  def _verify_trait_def(self, trd: TraitDef, ctx: str) -> None:
    for m in trd.methods:
      for p in m.params:
        self._check_type_id(p, f"{ctx}.{m.name}")
      self._check_type_id(m.return_type, f"{ctx}.{m.name}")
    for impl_id in trd.implementors:
      itd = self._check_typedef_id(impl_id, f"{ctx}.implementors")
      if (
        itd is not None
        and isinstance(itd.kind, ProtoDef)
        and not trd.is_arena_safe
      ):
        self._err(
          f"{ctx}: non-arena_safe trait lists proto implementor {itd.name!r}"
        )

  def _verify_type_defs(self) -> None:
    for td in self._program.type_defs:
      ctx = f"type_defs[{td.id}]({td.name})"
      match td.kind:
        case StructDef() as sd:
          self._verify_struct_def(sd, ctx)
        case ProtoDef() as pd:
          self._verify_proto_def(pd, ctx)
        case EnumDef() as ed:
          self._verify_enum_def(ed, ctx)
        case TraitDef() as trd:
          self._verify_trait_def(trd, ctx)
    self._verify_struct_and_proto_cycles()

  def _verify_struct_and_proto_cycles(self) -> None:
    struct_color: dict[TypeDefId, int] = {}
    for td in self._program.type_defs:
      if isinstance(td.kind, StructDef) and td.id not in struct_color:
        self._dfs_struct_by_value_cycle(td.id, struct_color)
      if isinstance(td.kind, ProtoDef):
        self._check_proto_parent_cycle(td.id)

  def _dfs_struct_by_value_cycle(
    self, def_id: TypeDefId, color: dict[TypeDefId, int]
  ) -> None:
    state = color.get(def_id, 0)
    if state == 1:
      self._err(f"type_defs[{def_id}]: cyclic by-value Struct layout")
      return
    if state == 2:
      return
    color[def_id] = 1
    td = self._type_defs.get(def_id)
    if td is not None and isinstance(td.kind, StructDef):
      for fld in td.kind.fields:
        inline_defs: list[TypeDefId] = []
        _collect_inline_struct_defs(
          self._program.types, fld.type_id, set(), inline_defs
        )
        for child_def in inline_defs:
          self._dfs_struct_by_value_cycle(child_def, color)
    color[def_id] = 2

  def _check_proto_parent_cycle(self, start_id: TypeDefId) -> None:
    seen: set[TypeDefId] = set()
    cur: TypeDefId | None = start_id
    while cur is not None:
      if cur in seen:
        self._err(
          f"type_defs[{start_id}]: cyclic Proto parent chain involving {cur}"
        )
        return
      seen.add(cur)
      td = self._type_defs.get(cur)
      cur = td.kind.parent if td and isinstance(td.kind, ProtoDef) else None

  def _verify_globals(self) -> None:
    for idx, g in enumerate(self._program.globals):
      ctx = f"globals[{idx}]({g.name})"
      if g.id != idx:
        self._err(f"{ctx}: id {g.id} does not match index {idx}")
      gt = self._check_type_id(g.type_id, ctx)
      if isinstance(gt, MultiReturnType):
        self._err(f"{ctx}: MultiReturn cannot be a global type")
      if g.initializer is not None:
        self._verify_const_matches_type(g.initializer, gt, ctx)

  def _verify_field_proj(
    self, cur_type: MirType | None, idx: int, ctx: str
  ) -> MirType | None:
    if isinstance(cur_type, (StructType, ProtoType)):
      td = self._type_defs.get(cur_type.def_id)
      if td is not None and isinstance(td.kind, (StructDef, ProtoDef)):
        if not (0 <= idx < len(td.kind.fields)):
          self._err(f"{ctx}: field index {idx} out of range for {td.name}")
          return None
        return self._check_type_id(td.kind.fields[idx].type_id, ctx)
    if isinstance(cur_type, MultiReturnType):
      if not (0 <= idx < len(cur_type.types)):
        self._err(f"{ctx}: MultiReturn slot {idx} out of range")
        return None
      return self._check_type_id(cur_type.types[idx], ctx)
    self._err(f"{ctx}: Field projection on non-aggregate type {cur_type}")
    return None

  def _verify_trait_variant_proj(
    self, cur_type: MirType | None, idx: int, ctx: str
  ) -> MirType | None:
    if self._post_trait:
      self._err(f"{ctx}: TraitVariant projection remains after trait_lowering")
    if not isinstance(cur_type, TraitUnionType):
      self._err(f"{ctx}: TraitVariant requires TraitUnion, got {cur_type}")
      return None
    td = self._type_defs.get(cur_type.def_id)
    if td is None or not isinstance(td.kind, TraitDef):
      return None
    if not (0 <= idx < len(td.kind.implementors)):
      self._err(f"{ctx}: TraitVariant index {idx} out of bounds for {td.name}")
      return None
    impl_id = td.kind.implementors[idx]
    impl_td = self._type_defs.get(impl_id)
    if impl_td is not None and isinstance(impl_td.kind, ProtoDef):
      return ProtoType(def_id=impl_id)
    return StructType(def_id=impl_id)

  def _verify_lvalue(
    self, lv: Lvalue, fn: MirFunction, ctx: str
  ) -> MirType | None:
    if lv.global_id is not None:
      glob = self._globals.get(lv.global_id)
      if glob is None:
        self._err(f"{ctx}: invalid GlobalId @{lv.global_id}")
        return None
      cur_type = self._check_type_id(glob.type_id, ctx)
    else:
      if not (0 <= lv.local < len(fn.locals)):
        self._err(f"{ctx}: invalid LocalId _{lv.local}")
        return None
      cur_type = self._check_type_id(fn.locals[lv.local].type_id, ctx)
    # Walk projections left-to-right so each step sees the narrowed result type.
    for proj in lv.projections:
      match proj:
        case DerefProj():
          if isinstance(cur_type, (BorrowType, RefType, SharedRefType)):
            cur_type = self._check_type_id(cur_type.inner, ctx)
          elif isinstance(cur_type, WeakRefType):
            self._err(
              f"{ctx}: Deref cannot be applied directly to WeakRef "
              "(use WeakRef.upgrade)"
            )
            return None
          else:
            self._err(f"{ctx}: Deref applied to non-reference type {cur_type}")
            return None
        case FieldProj(index=idx):
          cur_type = self._verify_field_proj(cur_type, idx, ctx)
          if cur_type is None:
            return None
        case IndexProj(local=idx_loc):
          if not (0 <= idx_loc < len(fn.locals)):
            self._err(f"{ctx}: invalid index LocalId _{idx_loc}")
            return None
          idx_t = self._check_type_id(fn.locals[idx_loc].type_id, ctx)
          if not isinstance(idx_t, IntType):
            self._err(f"{ctx}: Index projection local _{idx_loc} must be Int")
          if isinstance(cur_type, (ArrayType, FixedArrayType)):
            cur_type = self._check_type_id(cur_type.elem, ctx)
          else:
            self._err(f"{ctx}: Index projection on non-array type {cur_type}")
            return None
        case UnwrapOptionalProj():
          if isinstance(cur_type, OptionalType):
            cur_type = self._check_type_id(cur_type.inner, ctx)
          else:
            self._err(
              f"{ctx}: UnwrapOptional requires Optional, got {cur_type}"
            )
            return None
        case TraitVariantProj(index=idx):
          cur_type = self._verify_trait_variant_proj(cur_type, idx, ctx)
          if cur_type is None:
            return None
    return cur_type

  def _verify_operand(
    self, op: Operand, fn: MirFunction, ctx: str
  ) -> _ResolvedType | None:
    match op:
      case CopyOperand(lvalue=lv) | MoveOperand(lvalue=lv):
        return self._verify_lvalue(lv, fn, ctx)
      case BorrowOperand(lvalue=lv):
        t = self._verify_lvalue(lv, fn, ctx)
        return _BorrowVal(t, False) if t is not None else None
      case BorrowVarOperand(lvalue=lv):
        t = self._verify_lvalue(lv, fn, ctx)
        return _BorrowVal(t, True) if t is not None else None
      case ConstOperand(value=val, type_id=tid):
        t = self._check_type_id(tid, ctx)
        self._verify_const_matches_type(val, t, ctx)
        return t

  def _verify_rvalue(
    self,
    rv: Rvalue,
    fn: MirFunction,
    dest_t: MirType | None,
    ctx: str,
  ) -> _ResolvedType | None:
    match rv:
      case UseRvalue(operand=op):
        return self._verify_operand(op, fn, ctx)
      case UnaryOpRvalue(op=uop, operand=op):
        return self._verify_unary_op_types(
          uop, self._verify_operand(op, fn, ctx), ctx
        )
      case BinaryOpRvalue(op=bop, lhs=lhs, rhs=rhs):
        lt = self._verify_operand(lhs, fn, ctx)
        rt = self._verify_operand(rhs, fn, ctx)
        return self._verify_binary_op_types(bop, lt, rt, ctx)
      case CastRvalue(operand=op, target_type=tt):
        return self._verify_cast_types(
          self._verify_operand(op, fn, ctx), tt, ctx
        )
      case AggregateRvalue(aggregate_kind=ak, fields=fields):
        ftypes = [self._verify_operand(f, fn, ctx) for f in fields]
        return self._verify_aggregate_types(ak, ftypes, dest_t, ctx)
      case TagRvalue(lvalue=lv):
        t = self._verify_lvalue(lv, fn, ctx)
        if t is not None and not isinstance(t, (OptionalType, TraitUnionType)):
          self._err(f"{ctx}: Tag requires Optional or TraitUnion, got {t}")
        return IntType()
      case CloneProtoRvalue(proto=proto, arena=arena, overrides=overrides):
        pt = self._verify_operand(proto, fn, ctx)
        if arena is not None:
          at = self._verify_lvalue(arena, fn, ctx)
          if at is not None and not isinstance(at, ArenaType):
            self._err(f"{ctx}: CloneProto arena must be Arena, got {at}")
        ov_pairs = [
          (ov.field_index, self._verify_operand(ov.value, fn, ctx))
          for ov in overrides
        ]
        return self._verify_clone_proto_types(pt, ov_pairs, ctx)
      case ExplicitCopyRvalue(lvalue=lv):
        return self._verify_lvalue(lv, fn, ctx)
      case MakeClosureRvalue(func_id=fid, env=env):
        et = self._verify_operand(env, fn, ctx)
        self._verify_make_closure_types(fid, et, dest_t, ctx)
        return None
      case MakeTraitUnionRvalue(value=val, trait_def=td, concrete_def=cd):
        if self._post_trait:
          self._err(f"{ctx}: MakeTraitUnion remains after trait_lowering")
        vt = self._verify_operand(val, fn, ctx)
        return self._verify_make_trait_types(
          vt, td, cd, is_dynamic=False, ctx=ctx
        )
      case MakeDynamicTraitRvalue(value=val, trait_def=td, concrete_def=cd):
        vt = self._verify_operand(val, fn, ctx)
        return self._verify_make_trait_types(
          vt, td, cd, is_dynamic=True, ctx=ctx
        )

  def _verify_drop_flag(self, flag: int, fn: MirFunction, ctx: str) -> None:
    if not (0 <= flag < len(fn.locals)):
      self._err(f"{ctx}: invalid drop flag LocalId _{flag}")
      return
    ft = self._check_type_id(fn.locals[flag].type_id, ctx)
    if not isinstance(ft, BoolType):
      self._err(f"{ctx}: drop flag _{flag} must have Bool type")

  def _verify_stmt(self, stmt: Statement, fn: MirFunction, ctx: str) -> None:
    match stmt:
      case AssignStmt(lvalue=lv, rvalue=rv):
        lv_t = self._verify_lvalue(lv, fn, ctx)
        rv_t = self._verify_rvalue(rv, fn, lv_t, ctx)
        if (
          lv_t is not None
          and rv_t is not None
          and not self._types_match(rv_t, lv_t)
        ):
          self._err(
            f"{ctx}: Assign type mismatch (dest {lv_t} vs rvalue {rv_t})"
          )
      case StartLocalStmt(local=loc) | EndLocalStmt(local=loc):
        if not (0 <= loc < len(fn.locals)):
          self._err(f"{ctx}: invalid LocalId _{loc}")
      case DropStmt(lvalue=lv, flag=flag):
        self._verify_lvalue(lv, fn, ctx)
        if flag is not None:
          self._verify_drop_flag(flag, fn, ctx)
      case SetDropFlagStmt(flag=flag):
        self._verify_drop_flag(flag, fn, ctx)
      case ArenaRegisterStmt(arena=arena, value=val, destructor=dtor):
        at = self._verify_lvalue(arena, fn, ctx)
        if at is not None and not isinstance(at, ArenaType):
          self._err(f"{ctx}: ArenaRegister arena must be Arena, got {at}")
        self._verify_lvalue(val, fn, ctx)
        if dtor is not None:
          self._check_func_id(dtor, ctx)
      case NoOpStmt():
        pass

  def _verify_callee(
    self, callee: object, fn: MirFunction, ctx: str
  ) -> _ResolvedType | None:
    match callee:
      case DirectCallee(func_id=fid):
        self._check_func_id(fid, ctx)
      case IndirectCallee(operand=op):
        return self._verify_operand(op, fn, ctx)
      case TraitMethodCallee(trait_def=td_id, method_index=mi):
        if self._post_trait:
          self._err(f"{ctx}: TraitMethod call remains after trait_lowering")
        td = self._check_typedef_id(td_id, ctx)
        if (
          td is not None
          and isinstance(td.kind, TraitDef)
          and not (0 <= mi < len(td.kind.methods))
        ):
          self._err(
            f"{ctx}: trait method index {mi} out of bounds for {td.name}"
          )
      case IntrinsicCallee(name=name):
        if name not in KNOWN_INTRINSICS:
          self._err(f"{ctx}: unknown intrinsic {name!r}")
        elif self._post_coro and name.startswith("Coroutine."):
          self._err(
            f"{ctx}: Coroutine intrinsic {name!r} remains after "
            "coroutine_transform"
          )
      case _:
        pass
    return None

  def _verify_term(
    self, term: Terminator, fn: MirFunction, num_blocks: int, ctx: str
  ) -> list[int]:
    def _chk_bb(bb_id: int) -> bool:
      if not (0 <= bb_id < num_blocks):
        self._err(f"{ctx}: invalid BlockId bb{bb_id}")
        return False
      return True

    match term:
      case GotoTerm(target=t):
        return [t] if _chk_bb(t) else []
      case SwitchTerm(value=val, targets=targets, otherwise=other):
        vt = self._verify_operand(val, fn, ctx)
        if vt is not None and not isinstance(vt, (IntType, BoolType, EnumType)):
          self._err(
            f"{ctx}: Switch scrutinee must be Int, Bool, or Enum, got {vt}"
          )
        succs: list[int] = []
        seen_vals: set[int] = set()
        for st in targets:
          if st.value in seen_vals:
            self._err(f"{ctx}: duplicate switch case value {st.value}")
          seen_vals.add(st.value)
          if _chk_bb(st.target):
            succs.append(st.target)
        if _chk_bb(other):
          succs.append(other)
        return succs
      case CallTerm(callee=callee, args=args, dest=dest, next_block=nxt):
        callee_t = self._verify_callee(callee, fn, ctx)
        arg_types = [self._verify_operand(arg, fn, ctx) for arg in args]
        dest_t = self._verify_lvalue(dest, fn, ctx)
        if isinstance(callee, IndirectCallee):
          self._verify_indirect_call_types(callee_t, arg_types, dest_t, ctx)
        else:
          self._verify_call_types(callee, arg_types, dest_t, ctx)
        return [nxt] if _chk_bb(nxt) else []
      case YieldTerm(value=val, resume=res):
        if self._post_coro:
          self._err(f"{ctx}: Yield remains after coroutine_transform")
        vt = self._verify_operand(val, fn, ctx)
        if not isinstance(fn.kind, CoroutineFunc):
          self._err(f"{ctx}: Yield only allowed in Coroutine functions")
        else:
          yt = self._type_at(fn.kind.yield_type)
          if (
            vt is not None and yt is not None and not self._types_match(vt, yt)
          ):
            self._err(f"{ctx}: Yield value type {vt} does not match {yt}")
        return [res] if _chk_bb(res) else []
      case ReturnTerm() | PanicTerm() | UnreachableTerm():
        return []

  def _verify_return_assigned(
    self, fn: MirFunction, succs: dict[int, list[int]], ctx: str
  ) -> None:
    """Checks that `_0` is definitely assigned on every path to `Return`."""
    ret_type = self._check_type_id(fn.return_type, ctx)
    if (
      isinstance(ret_type, VoidType)
      or isinstance(fn.kind, CoroutineFunc)
      or not fn.blocks
    ):
      return

    # Forward definite-assignment dataflow for local _0 (cleared on Move/Drop).
    in_assigned: dict[int, bool] = {0: False}
    out_assigned: dict[int, bool] = {}
    changed = True
    while changed:
      changed = False
      for bb in fn.blocks:
        if bb.id not in in_assigned:
          continue
        out_val = _transfer_return_local(bb, in_assigned[bb.id])
        if out_assigned.get(bb.id) != out_val:
          out_assigned[bb.id] = out_val
          changed = True
        for nxt in succs.get(bb.id, []):
          prev = in_assigned.get(nxt)
          merged = out_val if prev is None else (prev and out_val)
          if prev != merged:
            in_assigned[nxt] = merged
            changed = True

    for bb in fn.blocks:
      if (
        bb.id in in_assigned
        and isinstance(bb.terminator, ReturnTerm)
        and not _transfer_return_local(bb, in_assigned[bb.id])
      ):
        self._err(
          f"{ctx}.bb{bb.id}: Return reached without definite assignment "
          "to return lvalue _0"
        )

  def _verify_function_header(self, fn: MirFunction, ctx: str) -> None:
    self._check_type_id(fn.return_type, ctx)
    if isinstance(fn.kind, CoroutineFunc):
      if self._post_coro:
        self._err(
          f"{ctx}: Coroutine function remains after coroutine_transform"
        )
      self._check_type_id(fn.kind.yield_type, f"{ctx}.kind")
      if fn.kind.state_def is not None:
        self._check_typedef_id(fn.kind.state_def, f"{ctx}.kind")
    elif isinstance(fn.kind, DestructorFunc):
      self._check_typedef_id(fn.kind.owner, f"{ctx}.kind")
    elif isinstance(fn.kind, ClosureFunc):
      self._check_typedef_id(fn.kind.env_def, f"{ctx}.kind")

    for idx, loc in enumerate(fn.locals):
      if loc.id != idx:
        self._err(f"{ctx}: locals[{idx}].id is {loc.id}")
      self._check_type_id(loc.type_id, f"{ctx}._{loc.id}")

    seen_params: set[int] = set()
    is_extern = isinstance(fn.kind, ExternCFunc)
    for p in fn.params:
      if not (0 <= p < len(fn.locals)):
        self._err(f"{ctx}: invalid param LocalId _{p}")
        continue
      if not is_extern and p == 0:
        self._err(f"{ctx}: return local _0 cannot appear in params")
      if p in seen_params:
        self._err(f"{ctx}: duplicate param LocalId _{p}")
      seen_params.add(p)
      if isinstance(self._type_at(fn.locals[p].type_id), MultiReturnType):
        self._err(f"{ctx}: param _{p} cannot have MultiReturn type")

  def _verify_multireturn_locals(self, fn: MirFunction, ctx: str) -> None:
    # MultiReturn is a transient call/return pack: only _0 and direct Call
    # destinations may carry it.
    call_dest_locals: set[int] = {
      bb.terminator.dest.local
      for bb in fn.blocks
      if isinstance(bb.terminator, CallTerm)
      and bb.terminator.dest.global_id is None
      and not bb.terminator.dest.projections
    }
    for loc in fn.locals:
      t = self._check_type_id(loc.type_id, f"{ctx}._{loc.id}")
      if (
        isinstance(t, MultiReturnType)
        and loc.id != 0
        and loc.id not in call_dest_locals
      ):
        self._err(
          f"{ctx}._{loc.id}: MultiReturn local is only allowed as _0 or an "
          "immediate Call destination"
        )

  def _verify_function(self, fn: MirFunction) -> None:
    ctx = f"functions[{fn.id}]({fn.name})"
    self._verify_function_header(fn, ctx)

    if isinstance(fn.kind, ExternCFunc):
      if fn.blocks:
        self._err(f"{ctx}: ExternC function must not have basic blocks")
      return

    if not fn.locals:
      self._err(f"{ctx}: non-extern function must declare return local _0")
    elif fn.locals[0].type_id != fn.return_type:
      self._err(
        f"{ctx}: _0 type {fn.locals[0].type_id} does not match "
        f"return_type {fn.return_type}"
      )

    if not fn.blocks:
      self._err(f"{ctx}: non-extern function must have at least entry bb0")
      return

    self._verify_multireturn_locals(fn, ctx)

    succs: dict[int, list[int]] = {}
    num_blocks = len(fn.blocks)
    for idx, bb in enumerate(fn.blocks):
      if bb.id != idx:
        self._err(f"{ctx}: blocks[{idx}].id is {bb.id}")
      bb_ctx = f"{ctx}.bb{bb.id}"
      for s_idx, stmt in enumerate(bb.statements):
        self._verify_stmt(stmt, fn, f"{bb_ctx}.stmt[{s_idx}]")
      succs[bb.id] = self._verify_term(bb.terminator, fn, num_blocks, bb_ctx)

    self._verify_return_assigned(fn, succs, ctx)
    self._verify_use_after_end_local(fn, succs, ctx)

  def verify(self) -> list[str]:
    self._verify_schema_version()
    self._verify_tables()
    self._verify_types()
    self._verify_type_defs()
    self._verify_globals()
    for fn in self._program.functions:
      self._verify_function(fn)
    return self.errors


def _type_children(typ: MirType) -> tuple[TypeId, ...]:
  match typ:
    case (
      OptionalType(inner=inner)
      | RefType(inner=inner)
      | SharedRefType(inner=inner)
      | WeakRefType(inner=inner)
      | BorrowType(inner=inner)
      | CoroutineType(yield_type=inner)
    ):
      return (inner,)
    case ArrayType(elem=elem) | FixedArrayType(elem=elem):
      return (elem,)
    case MapType(key=key, value=val):
      return (key, val)
    case MultiReturnType(types=subtypes):
      return subtypes
    case FunctionType(params=params, return_type=ret):
      return (*params, ret)
    case _:
      return ()


def _collect_inline_struct_defs(
  types: tuple[MirType, ...],
  tid: TypeId,
  visited: set[TypeId],
  out: list[TypeDefId],
) -> None:
  if tid in visited or not (0 <= tid < len(types)):
    return
  visited.add(tid)
  typ = types[tid]
  if isinstance(typ, StructType):
    out.append(typ.def_id)
  elif isinstance(typ, OptionalType):
    _collect_inline_struct_defs(types, typ.inner, visited, out)
  elif isinstance(typ, FixedArrayType):
    _collect_inline_struct_defs(types, typ.elem, visited, out)


def verify_mir(
  program: MirProgram,
  *,
  post_trait_lowering: bool = False,
  post_coroutine_transform: bool = False,
) -> list[str]:
  """Verifies *program* and returns a list of structural error messages."""
  return _MirVerifier(
    program,
    post_trait_lowering=post_trait_lowering,
    post_coroutine_transform=post_coroutine_transform,
  ).verify()


def assert_valid_mir(
  program: MirProgram,
  *,
  post_trait_lowering: bool = False,
  post_coroutine_transform: bool = False,
) -> None:
  """Raises `MirVerificationError` if *program* violates any MIR invariant."""
  errors = verify_mir(
    program,
    post_trait_lowering=post_trait_lowering,
    post_coroutine_transform=post_coroutine_transform,
  )
  if errors:
    raise MirVerificationError(errors)
