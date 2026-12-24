"""Colocated unit tests for `sapphire.mir.serializer`."""

import unittest

from sapphire.mir import (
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
  CallTerm,
  CastRvalue,
  CloneOverride,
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
  MirTypeDef,
  MoveOperand,
  MultiReturnAggregate,
  MultiReturnType,
  NoneConst,
  NoOpStmt,
  NormalFunc,
  OptionalAggregate,
  OptionalType,
  PanicTerm,
  ProtoDef,
  ProtoType,
  RangeType,
  ReceiverKind,
  RefType,
  ReturnTerm,
  SetDropFlagStmt,
  SharedRefType,
  StartLocalStmt,
  StringConst,
  StringType,
  StructAggregate,
  StructDef,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TagRvalue,
  TestFunc,
  TraitDef,
  TraitImplEntry,
  TraitMethodCallee,
  TraitMethodSig,
  TraitUnionType,
  TraitVariantProj,
  UnaryOpRvalue,
  UnOp,
  UnreachableTerm,
  UnwrapOptionalProj,
  UseRvalue,
  VoidConst,
  VoidType,
  WeakRefType,
  YieldTerm,
  dumps_mir_json,
  loads_mir_json,
  program_from_dict,
)


def build_comprehensive_program() -> MirProgram:
  """Constructs a rich MIR program exercising every IR node kind."""
  span = MirSpan(
    file="sample.sp",
    start_line=1,
    start_column=0,
    end_line=1,
    end_column=10,
  )
  # Type IDs:
  # 0: int, 1: float, 2: bool, 3: void, 4: String
  # 5: int?, 6: (int, bool) MultiReturn, 7: (int) -> int
  # 8: Struct(0 Stats), 9: Proto(1 Goblin), 10: Enum(2 WeaponType)
  # 11: [int], 12: [int; 2], 13: [String: int]
  # 14: Arena, 15: Range, 16: Coroutine<int>
  # 17: Ref<int>, 18: SharedRef<int>, 19: WeakRef<int>
  # 20: TraitUnion(3 Combatant), 21: DynamicTrait(3 Combatant)
  # 22: borrow Struct(0), 23: borrow var Struct(0), 24: borrow String
  # 25: borrow Proto(1), 26: borrow var Arena
  types = (
    IntType(),
    FloatType(),
    BoolType(),
    VoidType(),
    StringType(),
    OptionalType(inner=0),
    MultiReturnType(types=(0, 2)),
    FunctionType(params=(0,), return_type=0),
    StructType(def_id=0),
    ProtoType(def_id=1),
    EnumType(def_id=2),
    ArrayType(elem=0),
    FixedArrayType(elem=0, length=2),
    MapType(key=4, value=0),
    ArenaType(),
    RangeType(),
    CoroutineType(coroutine_id=0, yield_type=0),
    RefType(inner=0),
    SharedRefType(inner=0),
    WeakRefType(inner=0),
    TraitUnionType(def_id=3),
    DynamicTraitType(def_id=3),
    BorrowType(inner=8, mutable=False),
    BorrowType(inner=8, mutable=True),
    BorrowType(inner=4, mutable=False),
    BorrowType(inner=9, mutable=False),
    BorrowType(inner=14, mutable=True),
  )

  type_defs = (
    MirTypeDef(
      id=0,
      name="Stats",
      kind=StructDef(
        fields=(
          FieldDef(name="hp", type_id=0, mutable=True),
          FieldDef(name="atk", type_id=0, mutable=False),
        ),
        destructor=3,
        copy_hook=None,
        has_diamond_destructor=True,
        parent_destructors=(),
        traits=(TraitImplEntry(trait_def=3, methods=(0,)),),
      ),
    ),
    MirTypeDef(
      id=1,
      name="Goblin",
      kind=ProtoDef(
        fields=(FieldDef(name="hp", type_id=0, mutable=True),),
        parent=None,
        destructor=None,
        traits=(TraitImplEntry(trait_def=3, methods=(0,)),),
      ),
    ),
    MirTypeDef(
      id=2,
      name="WeaponType",
      kind=EnumDef(
        is_string_backed=False,
        variants=(
          EnumVariantDef(name="SWORD", value=IntConst(0)),
          EnumVariantDef(name="AXE", value=IntConst(1)),
        ),
      ),
    ),
    MirTypeDef(
      id=3,
      name="Combatant",
      kind=TraitDef(
        is_arena_safe=True,
        methods=(
          TraitMethodSig(
            name="get_hp",
            receiver_kind=ReceiverKind.IMMUTABLE,
            params=(),
            return_type=0,
          ),
          TraitMethodSig(
            name="damage",
            receiver_kind=ReceiverKind.MUTABLE,
            params=(0,),
            return_type=3,
          ),
          TraitMethodSig(
            name="label",
            receiver_kind=ReceiverKind.STATIC,
            params=(),
            return_type=4,
          ),
        ),
        implementors=(0, 1),
      ),
    ),
  )

  globals_ = (
    MirGlobal(
      id=0,
      name="MAX_HP",
      type_id=0,
      mutable=False,
      initializer=IntConst(100),
      span=span,
    ),
    MirGlobal(
      id=1,
      name="PI",
      type_id=1,
      mutable=False,
      initializer=FloatConst(3.14),
      span=span,
    ),
    MirGlobal(
      id=2,
      name="DEFAULT_WEAPON",
      type_id=10,
      mutable=True,
      initializer=EnumVariantConst(def_id=2, variant="SWORD"),
      span=span,
    ),
    MirGlobal(
      id=3,
      name="RUNTIME_STR",
      type_id=4,
      mutable=False,
      initializer=None,
      span=span,
    ),
  )

  fn0 = MirFunction(
    id=0,
    name="exercise",
    kind=NormalFunc(),
    params=(1, 2),
    return_type=0,
    locals=(
      LocalDecl(id=0, name=None, type_id=0, mutable=True, span=span),
      LocalDecl(id=1, name="x", type_id=0, mutable=False, span=span),
      LocalDecl(id=2, name="flag", type_id=2, mutable=False, span=span),
      LocalDecl(id=3, name="opt", type_id=5, mutable=True, span=span),
      LocalDecl(
        id=4, name="st", type_id=8, mutable=True, needs_drop=True, span=span
      ),
      LocalDecl(id=5, name="arr", type_id=11, mutable=True, span=span),
      LocalDecl(id=6, name="farr", type_id=12, mutable=True, span=span),
      LocalDecl(id=7, name="mp", type_id=13, mutable=True, span=span),
      LocalDecl(
        id=8, name="arena", type_id=14, mutable=True, needs_drop=True, span=span
      ),
      LocalDecl(id=9, name="gob", type_id=9, mutable=True, span=span),
      LocalDecl(id=10, name="tu", type_id=20, mutable=True, span=span),
      LocalDecl(id=11, name="dt", type_id=21, mutable=True, span=span),
      LocalDecl(id=12, name="fnv", type_id=7, mutable=True, span=span),
      LocalDecl(id=13, name="mr", type_id=6, mutable=True, span=span),
      LocalDecl(
        id=14,
        name="bref",
        type_id=22,
        mutable=False,
        is_borrowed_local=True,
        span=span,
      ),
      LocalDecl(id=15, name="tag", type_id=0, mutable=True, span=span),
      LocalDecl(id=16, name="df", type_id=2, mutable=True, span=span),
      LocalDecl(id=17, name="flt", type_id=1, mutable=True, span=span),
    ),
    blocks=(
      BasicBlock(
        id=0,
        statements=(
          StartLocalStmt(local=3),
          SetDropFlagStmt(flag=16, active=True),
          AssignStmt(
            lvalue=Lvalue(local=3),
            rvalue=AggregateRvalue(
              aggregate_kind=OptionalAggregate(inner_type=0),
              fields=(CopyOperand(Lvalue(local=1)),),
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=15),
            rvalue=TagRvalue(lvalue=Lvalue(local=3)),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=4),
            rvalue=AggregateRvalue(
              aggregate_kind=StructAggregate(def_id=0),
              fields=(
                CopyOperand(Lvalue(local=1)),
                ConstOperand(IntConst(5), type_id=0),
              ),
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=14),
            rvalue=UseRvalue(BorrowOperand(Lvalue(local=4))),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=17),
            rvalue=CastRvalue(
              operand=CopyOperand(
                Lvalue(local=14, projections=(DerefProj(), FieldProj(0)))
              ),
              target_type=1,
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=5),
            rvalue=AggregateRvalue(
              aggregate_kind=ArrayAggregate(elem_type=0),
              fields=(CopyOperand(Lvalue(local=1)),),
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=6),
            rvalue=AggregateRvalue(
              aggregate_kind=FixedArrayAggregate(elem_type=0, length=2),
              fields=(
                ConstOperand(IntConst(1), type_id=0),
                ConstOperand(IntConst(2), type_id=0),
              ),
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=7),
            rvalue=AggregateRvalue(
              aggregate_kind=MapAggregate(key_type=4, value_type=0),
              fields=(
                ConstOperand(StringConst("a"), type_id=4),
                ConstOperand(IntConst(7), type_id=0),
              ),
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=9),
            rvalue=CloneProtoRvalue(
              proto=BorrowOperand(Lvalue(local=9)),
              arena=Lvalue(local=8),
              overrides=(
                CloneOverride(
                  field_index=0, value=ConstOperand(IntConst(20), type_id=0)
                ),
              ),
            ),
            span=span,
          ),
          ArenaRegisterStmt(
            arena=Lvalue(local=8),
            value=Lvalue(local=9),
            destructor=3,
          ),
          AssignStmt(
            lvalue=Lvalue(local=4),
            rvalue=ExplicitCopyRvalue(lvalue=Lvalue(local=4)),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=12),
            rvalue=MakeClosureRvalue(
              func_id=4,
              env=MoveOperand(Lvalue(local=4)),
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=10),
            rvalue=MakeTraitUnionRvalue(
              value=MoveOperand(Lvalue(local=4)),
              trait_def=3,
              concrete_def=0,
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=11),
            rvalue=MakeDynamicTraitRvalue(
              value=MoveOperand(Lvalue(local=4)),
              trait_def=3,
              concrete_def=0,
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=0),
            rvalue=BinaryOpRvalue(
              op=BinOp.ADD,
              lhs=CopyOperand(
                Lvalue(local=3, projections=(UnwrapOptionalProj(),))
              ),
              rhs=CopyOperand(
                Lvalue(local=5, projections=(IndexProj(local=1),))
              ),
            ),
            span=span,
          ),
          AssignStmt(
            lvalue=Lvalue(local=0),
            rvalue=UnaryOpRvalue(
              op=UnOp.NEG,
              operand=CopyOperand(
                Lvalue(
                  local=10,
                  projections=(TraitVariantProj(0), FieldProj(0)),
                )
              ),
            ),
            span=span,
          ),
          NoOpStmt(),
          DropStmt(lvalue=Lvalue(local=4), flag=16, span=span),
          EndLocalStmt(local=3),
        ),
        terminator=CallTerm(
          callee=DirectCallee(func_id=1),
          args=(ConstOperand(FuncItemConst(0), type_id=7),),
          dest=Lvalue(local=13),
          next_block=1,
          span=span,
        ),
      ),
      BasicBlock(
        id=1,
        statements=(
          AssignStmt(
            lvalue=Lvalue(local=0),
            rvalue=UseRvalue(
              CopyOperand(Lvalue(local=13, projections=(FieldProj(0),)))
            ),
            span=span,
          ),
        ),
        terminator=SwitchTerm(
          value=CopyOperand(Lvalue(local=2)),
          targets=(SwitchTarget(value=1, target=2),),
          otherwise=3,
        ),
      ),
      BasicBlock(
        id=2,
        statements=(),
        terminator=CallTerm(
          callee=IndirectCallee(operand=CopyOperand(Lvalue(local=12))),
          args=(CopyOperand(Lvalue(local=1)),),
          dest=Lvalue(local=0),
          next_block=4,
          span=span,
        ),
      ),
      BasicBlock(
        id=3,
        statements=(),
        terminator=CallTerm(
          callee=TraitMethodCallee(trait_def=3, method_index=0),
          args=(BorrowOperand(Lvalue(local=10)),),
          dest=Lvalue(local=0),
          next_block=5,
          span=span,
        ),
      ),
      BasicBlock(
        id=4,
        statements=(),
        terminator=CallTerm(
          callee=IntrinsicCallee(name="StdMath.abs"),
          args=(CopyOperand(Lvalue(local=0)),),
          dest=Lvalue(local=0),
          next_block=6,
          span=span,
        ),
      ),
      BasicBlock(
        id=5,
        statements=(),
        terminator=CallTerm(
          callee=ExternCCallee(symbol="c_sin"),
          args=(CopyOperand(Lvalue(local=17)),),
          dest=Lvalue(local=17),
          next_block=6,
          span=span,
        ),
      ),
      BasicBlock(
        id=6,
        statements=(),
        terminator=GotoTerm(target=7),
      ),
      BasicBlock(
        id=7,
        statements=(),
        terminator=ReturnTerm(),
      ),
    ),
    span=span,
  )

  fn1 = MirFunction(
    id=1,
    name="make_pair",
    kind=TestFunc(),
    params=(1,),
    return_type=6,
    locals=(
      LocalDecl(id=0, name=None, type_id=6, mutable=True, span=span),
      LocalDecl(id=1, name="f", type_id=7, mutable=False, span=span),
    ),
    blocks=(
      BasicBlock(
        id=0,
        statements=(
          AssignStmt(
            lvalue=Lvalue(local=0),
            rvalue=AggregateRvalue(
              aggregate_kind=MultiReturnAggregate(),
              fields=(
                ConstOperand(IntConst(1), type_id=0),
                ConstOperand(BoolConst(True), type_id=2),
              ),
            ),
            span=span,
          ),
        ),
        terminator=ReturnTerm(),
      ),
    ),
    span=span,
  )

  fn2 = MirFunction(
    id=2,
    name="ticker",
    kind=CoroutineFunc(yield_type=0, state_def=None),
    params=(),
    return_type=3,
    locals=(LocalDecl(id=0, name=None, type_id=3, mutable=True, span=span),),
    blocks=(
      BasicBlock(
        id=0,
        statements=(),
        terminator=YieldTerm(
          value=ConstOperand(IntConst(1), type_id=0),
          resume=1,
          span=span,
        ),
      ),
      BasicBlock(id=1, statements=(), terminator=ReturnTerm()),
    ),
    span=span,
  )

  fn3 = MirFunction(
    id=3,
    name="Stats.__del__",
    kind=DestructorFunc(owner=0),
    params=(1,),
    return_type=3,
    locals=(
      LocalDecl(id=0, name=None, type_id=3, mutable=True, span=span),
      LocalDecl(id=1, name="self", type_id=23, mutable=False, span=span),
      LocalDecl(
        id=2,
        name="alias",
        type_id=23,
        mutable=False,
        is_borrowed_local=True,
        span=span,
      ),
    ),
    blocks=(
      BasicBlock(
        id=0,
        statements=(
          AssignStmt(
            lvalue=Lvalue(local=2),
            rvalue=UseRvalue(
              BorrowVarOperand(Lvalue(local=1, projections=(DerefProj(),)))
            ),
            span=span,
          ),
        ),
        terminator=PanicTerm(message="boom", span=span),
      ),
    ),
    span=span,
  )

  fn4 = MirFunction(
    id=4,
    name="__closure_0",
    kind=ClosureFunc(env_def=0),
    params=(1,),
    return_type=5,
    locals=(
      LocalDecl(id=0, name=None, type_id=5, mutable=True, span=span),
      LocalDecl(id=1, name="env", type_id=22, mutable=False, span=span),
    ),
    blocks=(
      BasicBlock(
        id=0,
        statements=(
          AssignStmt(
            lvalue=Lvalue(local=0),
            rvalue=UseRvalue(ConstOperand(NoneConst(), type_id=5)),
            span=span,
          ),
        ),
        terminator=UnreachableTerm(),
      ),
    ),
    span=span,
  )

  fn5 = MirFunction(
    id=5,
    name="c_sin",
    kind=ExternCFunc(symbol="sin"),
    params=(1,),
    return_type=1,
    locals=(
      LocalDecl(id=0, name=None, type_id=1, mutable=True, span=span),
      LocalDecl(id=1, name="x", type_id=1, mutable=False, span=span),
    ),
    blocks=(),
    span=span,
  )

  fn6 = MirFunction(
    id=6,
    name="ticker_void",
    kind=CoroutineFunc(yield_type=3, state_def=None),
    params=(),
    return_type=3,
    locals=(LocalDecl(id=0, name=None, type_id=3, mutable=True, span=span),),
    blocks=(
      BasicBlock(id=0, statements=(), terminator=GotoTerm(target=1)),
      BasicBlock(
        id=1,
        statements=(),
        terminator=YieldTerm(
          value=ConstOperand(VoidConst(), type_id=3),
          resume=2,
          span=span,
        ),
      ),
      BasicBlock(id=2, statements=(), terminator=ReturnTerm()),
    ),
    span=span,
  )

  return MirProgram(
    types=types,
    type_defs=type_defs,
    globals=globals_,
    init_globals=None,
    functions=(fn0, fn1, fn2, fn3, fn4, fn5, fn6),
    entry_point=0,
  )


class MirSerializerTest(unittest.TestCase):
  def test_full_round_trip(self) -> None:
    prog = build_comprehensive_program()
    raw = dumps_mir_json(prog)
    restored = loads_mir_json(raw)
    self.assertEqual(restored, prog)
    self.assertEqual(dumps_mir_json(restored), raw)

  def test_rejects_non_object_root(self) -> None:
    with self.assertRaises(ValueError):
      loads_mir_json("[]")

  def test_rejects_unknown_discriminants(self) -> None:
    base = {
      "schema_version": "0.1.0",
      "types": [{"kind": "Bogus"}],
      "type_defs": [],
      "globals": [],
      "init_globals": None,
      "functions": [],
      "entry_point": None,
    }
    with self.assertRaises(ValueError):
      program_from_dict(base)

    for field, bad_obj in (
      ("type_defs", [{"id": 0, "name": "X", "kind": {"kind": "Bogus"}}]),
      (
        "globals",
        [
          {
            "id": 0,
            "name": "G",
            "type_id": 0,
            "mutable": False,
            "initializer": {"kind": "Bogus"},
            "span": {},
          }
        ],
      ),
    ):
      bad = dict(base)
      bad["types"] = [{"kind": "Int"}]
      bad[field] = bad_obj
      with self.assertRaises(ValueError):
        program_from_dict(bad)

  def test_rejects_unknown_nested_kinds(self) -> None:
    def _wrap_fn(
      *,
      kind: object = None,
      stmts: object = None,
      term: object = None,
    ) -> dict[str, object]:
      return {
        "schema_version": "0.1.0",
        "types": [{"kind": "Void"}],
        "type_defs": [],
        "globals": [],
        "init_globals": None,
        "functions": [
          {
            "id": 0,
            "name": "f",
            "kind": kind or {"kind": "Normal"},
            "params": [],
            "return_type": 0,
            "locals": [],
            "blocks": [
              {
                "id": 0,
                "statements": stmts or [],
                "terminator": term or {"kind": "Return"},
              }
            ],
            "span": {},
          }
        ],
        "entry_point": None,
      }

    with self.assertRaises(ValueError):
      program_from_dict(_wrap_fn(kind={"kind": "Bogus"}))
    with self.assertRaises(ValueError):
      program_from_dict(_wrap_fn(stmts=[{"kind": "Bogus"}]))
    with self.assertRaises(ValueError):
      program_from_dict(_wrap_fn(term={"kind": "Bogus"}))
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          stmts=[
            {
              "kind": "Assign",
              "lvalue": {"local": 0, "projections": [{"kind": "Bogus"}]},
              "rvalue": {"kind": "NoSuch"},
              "span": {},
            }
          ]
        )
      )
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          stmts=[
            {
              "kind": "Assign",
              "lvalue": {"local": 0, "projections": []},
              "rvalue": {"kind": "Bogus"},
              "span": {},
            }
          ]
        )
      )
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          stmts=[
            {
              "kind": "Assign",
              "lvalue": {"local": 0, "projections": []},
              "rvalue": {"kind": "Use", "operand": {"kind": "Bogus"}},
              "span": {},
            }
          ]
        )
      )
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          stmts=[
            {
              "kind": "Assign",
              "lvalue": {"local": 0, "projections": []},
              "rvalue": {
                "kind": "Aggregate",
                "aggregate_kind": {"kind": "Bogus"},
                "fields": [],
              },
              "span": {},
            }
          ]
        )
      )
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          term={
            "kind": "Call",
            "callee": {"kind": "Bogus"},
            "args": [],
            "dest": {"local": 0, "projections": []},
            "next_block": 0,
            "span": {},
          }
        )
      )


if __name__ == "__main__":
  unittest.main()
