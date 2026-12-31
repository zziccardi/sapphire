"""Colocated unit tests for `sapphire.mir.verifier`."""

import unittest

from sapphire.mir import (
  AggregateRvalue,
  ArenaRegisterStmt,
  ArenaType,
  ArrayType,
  AssignStmt,
  BasicBlock,
  BoolType,
  CallTerm,
  CloneProtoRvalue,
  ConstOperand,
  CopyOperand,
  CoroutineFunc,
  DerefProj,
  DirectCallee,
  DropStmt,
  EndLocalStmt,
  ExplicitCopyRvalue,
  ExternCFunc,
  FieldDef,
  FieldProj,
  FixedArrayAggregate,
  FixedArrayType,
  GotoTerm,
  IndexProj,
  IntConst,
  IntrinsicCallee,
  IntType,
  LocalDecl,
  Lvalue,
  MapAggregate,
  MapType,
  MirFunction,
  MirGlobal,
  MirProgram,
  MirTypeDef,
  MirVerificationError,
  MultiReturnAggregate,
  MultiReturnType,
  NormalFunc,
  OptionalAggregate,
  OptionalType,
  ProtoDef,
  ProtoType,
  RefType,
  ReturnTerm,
  SetDropFlagStmt,
  SharedRefType,
  StartLocalStmt,
  StructDef,
  StructType,
  SwitchTarget,
  SwitchTerm,
  TagRvalue,
  TraitDef,
  TraitImplEntry,
  TraitMethodCallee,
  TraitUnionType,
  TraitVariantProj,
  UnwrapOptionalProj,
  UseRvalue,
  VoidType,
  YieldTerm,
  assert_valid_mir,
  verify_mir,
)
from sapphire.mir.serializer_test import build_comprehensive_program


class MirVerifierTest(unittest.TestCase):
  def test_comprehensive_program_is_valid(self) -> None:
    prog = build_comprehensive_program()
    self.assertEqual(verify_mir(prog), [])
    assert_valid_mir(prog)

  def test_post_pass_flags_reject_remaining_traits_and_yields(self) -> None:
    prog = build_comprehensive_program()
    trait_errs = verify_mir(prog, post_trait_lowering=True)
    self.assertTrue(any("TraitUnion remains" in e for e in trait_errs))
    self.assertTrue(any("TraitMethod call remains" in e for e in trait_errs))

    coro_errs = verify_mir(prog, post_coroutine_transform=True)
    self.assertTrue(any("Yield remains" in e for e in coro_errs))
    with self.assertRaises(MirVerificationError):
      assert_valid_mir(prog, post_coroutine_transform=True)

  def test_invalid_schema_versions(self) -> None:
    bad_fmt = verify_mir(MirProgram(schema_version="v1"))
    self.assertTrue(any("invalid SemVer" in e for e in bad_fmt))
    bad_major = verify_mir(MirProgram(schema_version="2.0.0"))
    self.assertTrue(
      any("incompatible schema_version major" in e for e in bad_major)
    )
    # Compatible minor bump passes cleanly
    self.assertEqual(verify_mir(MirProgram(schema_version="0.2.0")), [])

  def test_multi_return_restrictions(self) -> None:
    # MultiReturn cannot be in struct fields, arrays, maps, globals, or ordinary locals
    prog = MirProgram(
      types=(
        IntType(),
        MultiReturnType(types=(0, 0)),
        ArrayType(elem=1),
        MapType(key=0, value=1),
        RefType(inner=1),
        MultiReturnType(types=(0,)),
      ),
      type_defs=(
        MirTypeDef(
          id=0,
          name="BadStruct",
          kind=StructDef(fields=(FieldDef("pair", 1),)),
        ),
      ),
      globals=(MirGlobal(id=0, name="G", type_id=1, mutable=False),),
      functions=(
        MirFunction(
          id=0,
          name="f",
          kind=NormalFunc(),
          params=(),
          return_type=0,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="bad_local", type_id=1),
          ),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=UseRvalue(ConstOperand(IntConst(0), type_id=0)),
                ),
              ),
              terminator=ReturnTerm(),
            ),
          ),
        ),
      ),
    )
    errs = verify_mir(prog)
    self.assertTrue(any("at least 2 types" in e for e in errs))
    self.assertTrue(any("array element" in e for e in errs))
    self.assertTrue(any("Map type" in e for e in errs))
    self.assertTrue(any("Ref/SharedRef" in e for e in errs))
    self.assertTrue(any("struct field" in e for e in errs))
    self.assertTrue(any("global type" in e for e in errs))
    self.assertTrue(any("only allowed as _0" in e for e in errs))

  def test_arena_safe_and_proto_boxing_invariants(self) -> None:
    prog = MirProgram(
      types=(
        ProtoType(def_id=0),
        TraitUnionType(def_id=1),
        TraitUnionType(def_id=2),
        RefType(inner=0),
        SharedRefType(inner=1),
      ),
      type_defs=(
        MirTypeDef(
          id=0,
          name="Mob",
          kind=ProtoDef(traits=(TraitImplEntry(trait_def=2, methods=()),)),
        ),
        MirTypeDef(
          id=1,
          name="ArenaTrait",
          kind=TraitDef(is_arena_safe=True, implementors=(0,)),
        ),
        MirTypeDef(
          id=2,
          name="HeapTrait",
          kind=TraitDef(is_arena_safe=False, implementors=(0,)),
        ),
      ),
    )
    errs = verify_mir(prog)
    self.assertTrue(any("Proto cannot be boxed" in e for e in errs))
    self.assertTrue(any("arena_safe trait 'ArenaTrait'" in e for e in errs))
    self.assertTrue(any("non-arena_safe trait 'HeapTrait'" in e for e in errs))
    self.assertTrue(any("lists proto implementor 'Mob'" in e for e in errs))

  def test_return_definite_assignment_on_all_paths(self) -> None:
    prog = MirProgram(
      types=(IntType(), BoolType()),
      functions=(
        MirFunction(
          id=0,
          name="maybe_uninit",
          kind=NormalFunc(),
          params=(1,),
          return_type=0,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="flag", type_id=1),
          ),
          blocks=(
            BasicBlock(
              id=0,
              statements=(),
              terminator=SwitchTerm(
                value=CopyOperand(Lvalue(local=1)),
                targets=(SwitchTarget(value=1, target=1),),
                otherwise=2,
              ),
            ),
            BasicBlock(
              id=1,
              statements=(
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=UseRvalue(ConstOperand(IntConst(1), type_id=0)),
                ),
              ),
              terminator=GotoTerm(target=2),
            ),
            BasicBlock(id=2, statements=(), terminator=ReturnTerm()),
          ),
        ),
      ),
    )
    errs = verify_mir(prog)
    self.assertTrue(any("without definite assignment" in e for e in errs))

  def test_bad_projections_statements_and_terminators(self) -> None:
    prog = MirProgram(
      types=(
        IntType(),
        VoidType(),
        OptionalType(inner=0),
        StructType(def_id=0),
        TraitUnionType(def_id=1),
        FixedArrayType(elem=0, length=-1),
        ArenaType(),
      ),
      type_defs=(
        MirTypeDef(id=0, name="S", kind=StructDef(fields=(FieldDef("a", 0),))),
        MirTypeDef(id=1, name="T", kind=TraitDef(implementors=(0,))),
      ),
      functions=(
        MirFunction(
          id=0,
          name="bad",
          kind=NormalFunc(),
          params=(99,),
          return_type=1,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="n", type_id=0),
            LocalDecl(id=2, name="s", type_id=3),
            LocalDecl(id=3, name="t", type_id=4),
          ),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                StartLocalStmt(local=99),
                EndLocalStmt(local=99),
                DropStmt(lvalue=Lvalue(local=1), flag=1),
                SetDropFlagStmt(flag=1, active=True),
                ArenaRegisterStmt(arena=Lvalue(local=1), value=Lvalue(local=2)),
                AssignStmt(
                  lvalue=Lvalue(local=1, projections=(DerefProj(),)),
                  rvalue=TagRvalue(lvalue=Lvalue(local=1)),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=1, projections=(UnwrapOptionalProj(),)),
                  rvalue=AggregateRvalue(
                    aggregate_kind=FixedArrayAggregate(elem_type=0, length=2),
                    fields=(ConstOperand(IntConst(1), type_id=0),),
                  ),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=3, projections=(TraitVariantProj(5),)),
                  rvalue=AggregateRvalue(
                    aggregate_kind=MapAggregate(key_type=0, value_type=0),
                    fields=(ConstOperand(IntConst(1), type_id=0),),
                  ),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=2, projections=(FieldProj(9),)),
                  rvalue=AggregateRvalue(
                    aggregate_kind=OptionalAggregate(inner_type=0),
                    fields=(),
                  ),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=1, projections=(IndexProj(local=2),)),
                  rvalue=AggregateRvalue(
                    aggregate_kind=MultiReturnAggregate(),
                    fields=(ConstOperand(IntConst(1), type_id=0),),
                  ),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=1),
                  rvalue=CloneProtoRvalue(
                    proto=CopyOperand(Lvalue(local=2)),
                    arena=Lvalue(local=1),
                  ),
                ),
              ),
              terminator=CallTerm(
                callee=IntrinsicCallee(name="Unknown.op"),
                args=(),
                dest=Lvalue(local=0),
                next_block=99,
              ),
            ),
            BasicBlock(
              id=1,
              statements=(),
              terminator=YieldTerm(
                value=ConstOperand(IntConst(0), type_id=0),
                resume=0,
              ),
            ),
            BasicBlock(
              id=2,
              statements=(),
              terminator=SwitchTerm(
                value=CopyOperand(Lvalue(local=1)),
                targets=(
                  SwitchTarget(value=0, target=0),
                  SwitchTarget(value=0, target=0),
                ),
                otherwise=99,
              ),
            ),
            BasicBlock(
              id=3,
              statements=(),
              terminator=CallTerm(
                callee=TraitMethodCallee(trait_def=1, method_index=3),
                args=(),
                dest=Lvalue(local=0),
                next_block=0,
              ),
            ),
          ),
        ),
        MirFunction(
          id=1,
          name="ext",
          kind=ExternCFunc(symbol="ext"),
          params=(),
          return_type=1,
          locals=(),
          blocks=(BasicBlock(id=0, statements=(), terminator=ReturnTerm()),),
        ),
        MirFunction(
          id=2,
          name="empty_coro",
          kind=CoroutineFunc(yield_type=99),
          params=(),
          return_type=1,
          locals=(),
          blocks=(),
        ),
      ),
      entry_point=99,
      init_globals=99,
    )
    errs = verify_mir(prog)
    for expected in (
      "invalid FuncId 99",
      "FixedArray length",
      "does not match return_type",
      "drop flag _1 must have Bool",
      "ArenaRegister arena must be Arena",
      "Deref applied to non-reference",
      "Tag requires Optional or TraitUnion",
      "UnwrapOptional requires Optional",
      "TraitVariant index 5 out of bounds",
      "field index 9 out of range",
      "FixedArrayAggregate expects 2",
      "MapAggregate requires even",
      "OptionalAggregate requires exactly 1",
      "MultiReturnAggregate requires >= 2",
      "CloneProto arena must be Arena",
      "unknown intrinsic 'Unknown.op'",
      "invalid BlockId bb99",
      "Yield only allowed in Coroutine",
      "duplicate switch case value 0",
      "trait method index 3 out of bounds",
      "ExternC function must not have basic blocks",
      "must have at least entry bb0",
    ):
      self.assertTrue(
        any(expected in e for e in errs),
        f"Expected error matching {expected!r}, got: {errs}",
      )

  def test_valid_direct_call_assigning_return_zero(self) -> None:
    prog = MirProgram(
      types=(IntType(),),
      functions=(
        MirFunction(
          id=0,
          name="callee",
          kind=NormalFunc(),
          params=(),
          return_type=0,
          locals=(LocalDecl(id=0, name=None, type_id=0, mutable=True),),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=UseRvalue(ConstOperand(IntConst(7), type_id=0)),
                ),
              ),
              terminator=ReturnTerm(),
            ),
          ),
        ),
        MirFunction(
          id=1,
          name="caller",
          kind=NormalFunc(),
          params=(),
          return_type=0,
          locals=(LocalDecl(id=0, name=None, type_id=0, mutable=True),),
          blocks=(
            BasicBlock(
              id=0,
              statements=(),
              terminator=CallTerm(
                callee=DirectCallee(func_id=0),
                args=(),
                dest=Lvalue(local=0),
                next_block=1,
              ),
            ),
            BasicBlock(id=1, statements=(), terminator=ReturnTerm()),
          ),
        ),
      ),
    )
    self.assertEqual(verify_mir(prog), [])

  def test_strict_map_keys_params_types_and_dataflow(self) -> None:
    from sapphire.mir.schema import (
      BinaryOpRvalue,
      BinOp,
      BoolConst,
      FloatConst,
      FloatType,
      MoveOperand,
      StringType,
    )

    prog = MirProgram(
      types=(
        IntType(),
        FloatType(),
        BoolType(),
        StringType(),
        MapType(key=1, value=0),  # invalid: float key
        MapType(key=2, value=0),  # invalid: bool key
        MapType(key=3, value=0),  # valid: String key
        MultiReturnType(types=(0, 0)),
        OptionalType(inner=7),  # invalid: MultiReturn inside Optional
      ),
      globals=(
        MirGlobal(
          id=0,
          name="BAD_NAN",
          type_id=1,
          mutable=False,
          initializer=FloatConst(float("nan")),
        ),
        MirGlobal(
          id=1,
          name="BAD_TYPE",
          type_id=0,
          mutable=False,
          initializer=BoolConst(True),
        ),
      ),
      functions=(
        MirFunction(
          id=0,
          name="bad_fn",
          kind=NormalFunc(),
          params=(0, 1, 1),
          return_type=0,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="x", type_id=0, mutable=True),
            LocalDecl(id=2, name="f", type_id=1, mutable=True),
          ),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                StartLocalStmt(local=1),
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=UseRvalue(ConstOperand(IntConst(1), type_id=0)),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=1),
                  rvalue=UseRvalue(MoveOperand(Lvalue(local=0))),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=1),
                  rvalue=BinaryOpRvalue(
                    op=BinOp.ADD,
                    lhs=CopyOperand(Lvalue(local=1)),
                    rhs=CopyOperand(Lvalue(local=2)),
                  ),
                ),
                EndLocalStmt(local=1),
                AssignStmt(
                  lvalue=Lvalue(local=2),
                  rvalue=UseRvalue(CopyOperand(Lvalue(local=1))),
                ),
              ),
              terminator=ReturnTerm(),
            ),
          ),
        ),
      ),
    )
    errs = verify_mir(prog)
    for expected in (
      "Map key must be String, Int, or Enum",
      "MultiReturn cannot appear inside OptionalType",
      "non-finite FloatConst",
      "BoolConst requires Bool",
      "return local _0 cannot appear in params",
      "duplicate param LocalId _1",
      "BinaryOp Add operand type mismatch",
      "use of local _1 after EndLocal",
      "Assign type mismatch",
      "Return reached without definite assignment",
    ):
      self.assertTrue(
        any(expected in e for e in errs),
        f"Expected error matching {expected!r}, got: {errs}",
      )

  def test_rejects_type_cycles_dos_limits_and_struct_proto_cycles(self) -> None:
    """Covers cyclic MirType, depth > 128, DAG budget > 4096, and def cycles."""
    from sapphire.mir import (
      CoroutineType,
      FixedArrayType,
      MapType,
      MirGlobal,
      MultiReturnType,
      OptionalType,
      ProtoDef,
      RefType,
      StructDef,
      StructType,
      VoidType,
      WeakRefType,
    )

    # 1. Cyclic MirType + cyclic by-value Struct (via FixedArray) + cyclic Proto
    #    + MultiReturn in Coroutine yield + Ref<Optional<Proto>> target check.
    cyc_prog = MirProgram(
      types=(
        OptionalType(inner=0),  # 0: cyclic type
        StructType(def_id=0),  # 1: self-referential struct via FixedArray
        FixedArrayType(elem=1, length=2),  # 2
        MultiReturnType(types=(4, 4)),  # 3
        IntType(),  # 4
        CoroutineType(coroutine_id=0, yield_type=3),  # 5: MultiReturn yield
        VoidType(),  # 6
        RefType(inner=8),  # 7: Ref<Optional<Proto>>
        OptionalType(inner=9),  # 8
        WeakRefType(inner=4),  # 9
      ),
      type_defs=(
        MirTypeDef(
          id=0, name="BadS", kind=StructDef(fields=(FieldDef("a", 2),))
        ),
        MirTypeDef(id=1, name="P1", kind=ProtoDef(parent=2)),
        MirTypeDef(id=2, name="P2", kind=ProtoDef(parent=1)),
      ),
      functions=(
        MirFunction(
          id=0,
          name="f",
          kind=NormalFunc(),
          params=(1,),
          return_type=6,
          locals=(
            LocalDecl(id=0, name=None, type_id=6, mutable=True),
            LocalDecl(id=1, name="mr", type_id=3),
          ),
          blocks=(BasicBlock(id=0, statements=(), terminator=ReturnTerm()),),
        ),
      ),
    )
    errs = verify_mir(cyc_prog)
    for snippet in (
      "cyclic MirType definition",
      "cyclic by-value Struct layout",
      "cyclic Proto parent chain",
      "MultiReturn cannot be a Coroutine yield type",
      "param _1 cannot have MultiReturn type",
    ):
      self.assertTrue(any(snippet in e for e in errs), f"{snippet} not in {errs}")

    # 2. Nesting depth > 128.
    deep = tuple([IntType()] + [OptionalType(inner=i) for i in range(132)])
    errs_deep = verify_mir(
      MirProgram(
        types=deep,
        globals=(MirGlobal(id=0, name="G", type_id=132, mutable=False),),
      )
    )
    self.assertTrue(any("exceeds limit (128)" in e for e in errs_deep))

    # 3. Exponential DAG (> 4096 nodes) with depth <= 15.
    dag = [IntType()]
    for i in range(14):
      dag.append(MapType(key=i, value=i))
    errs_dag = verify_mir(
      MirProgram(
        types=tuple(dag),
        globals=(MirGlobal(id=0, name="D", type_id=14, mutable=False),),
      )
    )
    self.assertTrue(any("DAG node limit (4096)" in e for e in errs_dag))

  def test_rejects_invalid_rvalues_casts_and_enums(self) -> None:
    """Covers BinaryOp, UnaryOp, Cast, Enum, WeakRef deref, and Switch."""
    from sapphire.mir import (
      ArenaType,
      BinaryOpRvalue,
      BinOp,
      BoolConst,
      BorrowOperand,
      CastRvalue,
      DerefProj,
      EnumDef,
      EnumType,
      EnumVariantConst,
      EnumVariantDef,
      FuncItemConst,
      MirGlobal,
      StringConst,
      StringType,
      SwitchTarget,
      SwitchTerm,
      UnaryOpRvalue,
      UnOp,
      WeakRefType,
    )

    prog = MirProgram(
      types=(
        IntType(),  # 0
        BoolType(),  # 1
        StringType(),  # 2
        WeakRefType(inner=0),  # 3
        EnumType(def_id=0),  # 4
        EnumType(def_id=1),  # 5
        ArenaType(),  # 6
      ),
      type_defs=(
        MirTypeDef(
          id=0,
          name="StrE",
          kind=EnumDef(
            is_string_backed=True,
            variants=(EnumVariantDef("A", IntConst(1)),),
          ),
        ),
        MirTypeDef(
          id=1,
          name="IntE",
          kind=EnumDef(
            is_string_backed=False,
            variants=(EnumVariantDef("B", StringConst("x")),),
          ),
        ),
      ),
      globals=(
        MirGlobal(
          id=0,
          name="G0",
          type_id=0,
          mutable=False,
          initializer=EnumVariantConst(def_id=0, variant="A"),
        ),
        MirGlobal(
          id=1,
          name="G1",
          type_id=4,
          mutable=False,
          initializer=EnumVariantConst(def_id=0, variant="NOPE"),
        ),
        MirGlobal(
          id=2,
          name="G2",
          type_id=0,
          mutable=False,
          initializer=FuncItemConst(func_id=0),
        ),
      ),
      functions=(
        MirFunction(
          id=0,
          name="ops",
          kind=NormalFunc(),
          params=(),
          return_type=0,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="b", type_id=1, mutable=True),
            LocalDecl(id=2, name="s", type_id=2, mutable=True),
            LocalDecl(id=3, name="w", type_id=3, mutable=True),
            LocalDecl(id=4, name="ar", type_id=6, mutable=True),
          ),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=BinaryOpRvalue(
                    BinOp.ADD,
                    BorrowOperand(Lvalue(local=0)),
                    CopyOperand(Lvalue(local=0)),
                  ),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=BinaryOpRvalue(
                    BinOp.ADD,
                    CopyOperand(Lvalue(local=1)),
                    CopyOperand(Lvalue(local=1)),
                  ),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=1),
                  rvalue=BinaryOpRvalue(
                    BinOp.EQ,
                    CopyOperand(Lvalue(local=4)),
                    CopyOperand(Lvalue(local=4)),
                  ),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=UnaryOpRvalue(
                    UnOp.NEG, BorrowOperand(Lvalue(local=0))
                  ),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=UnaryOpRvalue(UnOp.NEG, CopyOperand(Lvalue(local=1))),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=1),
                  rvalue=UnaryOpRvalue(UnOp.NOT, CopyOperand(Lvalue(local=0))),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=CastRvalue(BorrowOperand(Lvalue(local=0)), 0),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=CastRvalue(CopyOperand(Lvalue(local=1)), 0),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=2),
                  rvalue=CastRvalue(CopyOperand(Lvalue(local=2)), 2),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=CastRvalue(CopyOperand(Lvalue(local=2)), 0),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=UseRvalue(
                    CopyOperand(Lvalue(local=3, projections=(DerefProj(),)))
                  ),
                ),
                AssignStmt(
                  lvalue=Lvalue(local=1),
                  rvalue=UseRvalue(ConstOperand(BoolConst(True), type_id=1)),
                ),
                EndLocalStmt(local=2),
              ),
              terminator=SwitchTerm(
                value=CopyOperand(Lvalue(local=2)),
                targets=(SwitchTarget(value=1, target=1),),
                otherwise=1,
              ),
            ),
            BasicBlock(id=1, statements=(), terminator=ReturnTerm()),
          ),
        ),
      ),
    )
    errs = verify_mir(prog)
    for snippet in (
      "string-backed enum variant must have StringConst",
      "int-backed enum variant must have IntConst",
      "EnumVariantConst def 0 does not match",
      "unknown variant 'NOPE'",
      "FuncItemConst requires Function type",
      "cannot operate on borrowed operands",
      "requires Int or Float",
      "unsupported operand type",
      "cannot operate on borrowed operand",
      "UnaryOp Neg requires Int or Float",
      "UnaryOp Not requires Bool",
      "Cast cannot operate on borrowed operand",
      "unsupported Cast from",
      "Deref cannot be applied directly to WeakRef",
      "Switch scrutinee must be Int, Bool, or Enum",
      "use of local _2 after EndLocal in terminator",
    ):
      self.assertTrue(
        any(snippet in e for e in errs), f"{snippet} not in {errs}"
      )

  def test_rejects_invalid_calls_aggregates_closures_traits_and_yields(
    self,
  ) -> None:
    """Covers Call/TraitMethod/Indirect, Aggregates, MakeClosure/Trait, Yield."""
    from sapphire.mir import (
      ArenaType,
      ArrayAggregate,
      ArrayType,
      BorrowOperand,
      BorrowType,
      CallTerm,
      CloneOverride,
      CloneProtoRvalue,
      ClosureFunc,
      CoroutineFunc,
      DirectCallee,
      FixedArrayAggregate,
      FixedArrayType,
      FloatType,
      FunctionType,
      IndirectCallee,
      IntrinsicCallee,
      MakeClosureRvalue,
      MakeTraitUnionRvalue,
      MapAggregate,
      MapType,
      MultiReturnAggregate,
      MultiReturnType,
      OptionalAggregate,
      OptionalType,
      ProtoDef,
      ProtoType,
      ReceiverKind,
      StructAggregate,
      StructDef,
      StructType,
      TraitDef,
      TraitMethodCallee,
      TraitMethodSig,
      TraitUnionType,
      VoidType,
      YieldTerm,
    )

    prog = MirProgram(
      types=(
        IntType(),  # 0
        BoolType(),  # 1
        FloatType(),  # 2
        VoidType(),  # 3
        StructType(def_id=0),  # 4
        ProtoType(def_id=1),  # 5
        BorrowType(inner=5, mutable=False),  # 6
        TraitUnionType(def_id=2),  # 7
        FunctionType(params=(0,), return_type=0),  # 8
        BorrowType(inner=8, mutable=False),  # 9
        BorrowType(inner=0, mutable=True),  # 10: borrow var int
        BorrowType(inner=0, mutable=False),  # 11: borrow int
        ArrayType(elem=0),  # 12
        FixedArrayType(elem=0, length=1),  # 13
        MapType(key=2, value=0),  # 14 (invalid float key)
        OptionalType(inner=0),  # 15
        MultiReturnType(types=(0, 1)),  # 16
        ArenaType(),  # 17
      ),
      type_defs=(
        MirTypeDef(id=0, name="S", kind=StructDef(fields=(FieldDef("x", 0),))),
        MirTypeDef(id=1, name="P", kind=ProtoDef(fields=(FieldDef("a", 0),))),
        MirTypeDef(
          id=2,
          name="T",
          kind=TraitDef(
            methods=(
              TraitMethodSig(
                name="m",
                receiver_kind=ReceiverKind.IMMUTABLE,
                params=(0,),
                return_type=0,
              ),
            ),
            implementors=(0,),
          ),
        ),
      ),
      functions=(
        MirFunction(
          id=0,
          name="callee",
          kind=NormalFunc(),
          params=(1,),
          return_type=0,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="p", type_id=10),
          ),
          blocks=(BasicBlock(id=0, statements=(), terminator=ReturnTerm()),),
        ),
        MirFunction(
          id=1,
          name="clo",
          kind=ClosureFunc(env_def=0),
          params=(1,),
          return_type=0,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="env", type_id=4),
          ),
          blocks=(BasicBlock(id=0, statements=(), terminator=ReturnTerm()),),
        ),
        MirFunction(
          id=2,
          name="bad_coro",
          kind=CoroutineFunc(yield_type=0),
          params=(),
          return_type=3,
          locals=(
            LocalDecl(id=0, name=None, type_id=3, mutable=True),
            LocalDecl(id=1, name="b", type_id=1, mutable=True),
            LocalDecl(id=2, name="i", type_id=0, mutable=True),
            LocalDecl(id=3, name="fn_b", type_id=9),
            LocalDecl(id=4, name="p_b", type_id=6),
            LocalDecl(id=5, name="ar", type_id=17),
            LocalDecl(id=6, name="mr", type_id=16, mutable=True),
            LocalDecl(id=7, name="bi", type_id=11),
          ),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                AssignStmt(
                  Lvalue(local=2),
                  AggregateRvalue(StructAggregate(def_id=2), ()),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  AggregateRvalue(StructAggregate(def_id=0), ()),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  AggregateRvalue(
                    StructAggregate(def_id=0), (CopyOperand(Lvalue(local=1)),)
                  ),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  AggregateRvalue(
                    MapAggregate(key_type=2, value_type=0),
                    (CopyOperand(Lvalue(local=1)), CopyOperand(Lvalue(local=1))),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  AggregateRvalue(
                    MultiReturnAggregate(),
                    (CopyOperand(Lvalue(local=2)), CopyOperand(Lvalue(local=1))),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=6),
                  AggregateRvalue(
                    MultiReturnAggregate(),
                    (
                      CopyOperand(Lvalue(local=2)),
                      CopyOperand(Lvalue(local=1)),
                      CopyOperand(Lvalue(local=2)),
                    ),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=6),
                  AggregateRvalue(
                    MultiReturnAggregate(),
                    (CopyOperand(Lvalue(local=1)), CopyOperand(Lvalue(local=2))),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  AggregateRvalue(
                    ArrayAggregate(elem_type=0), (CopyOperand(Lvalue(local=1)),)
                  ),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  AggregateRvalue(
                    FixedArrayAggregate(elem_type=0, length=1),
                    (CopyOperand(Lvalue(local=1)),),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  AggregateRvalue(
                    OptionalAggregate(inner_type=0),
                    (CopyOperand(Lvalue(local=1)),),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  MakeClosureRvalue(func_id=0, env=CopyOperand(Lvalue(local=1))),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  MakeClosureRvalue(func_id=1, env=CopyOperand(Lvalue(local=1))),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  MakeTraitUnionRvalue(
                    trait_def=0,
                    concrete_def=0,
                    value=CopyOperand(Lvalue(local=1)),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  MakeTraitUnionRvalue(
                    trait_def=2,
                    concrete_def=1,
                    value=CopyOperand(Lvalue(local=1)),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  MakeTraitUnionRvalue(
                    trait_def=2,
                    concrete_def=0,
                    value=CopyOperand(Lvalue(local=1)),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=2),
                  CloneProtoRvalue(
                    proto=CopyOperand(Lvalue(local=4)),
                    arena=Lvalue(local=5),
                    overrides=(
                      CloneOverride(5, CopyOperand(Lvalue(local=2))),
                      CloneOverride(0, CopyOperand(Lvalue(local=1))),
                    ),
                  ),
                ),
              ),
              terminator=CallTerm(
                callee=DirectCallee(func_id=0),
                args=(),
                dest=Lvalue(local=1),
                next_block=1,
              ),
            ),
            BasicBlock(
              id=1,
              statements=(),
              terminator=CallTerm(
                callee=DirectCallee(func_id=0),
                args=(BorrowOperand(Lvalue(local=2)),),
                dest=Lvalue(local=1),
                next_block=2,
              ),
            ),
            BasicBlock(
              id=2,
              statements=(),
              terminator=CallTerm(
                callee=DirectCallee(func_id=0),
                args=(CopyOperand(Lvalue(local=7)),),
                dest=Lvalue(local=1),
                next_block=3,
              ),
            ),
            BasicBlock(
              id=3,
              statements=(),
              terminator=CallTerm(
                callee=TraitMethodCallee(trait_def=2, method_index=0),
                args=(),
                dest=Lvalue(local=1),
                next_block=4,
              ),
            ),
            BasicBlock(
              id=4,
              statements=(),
              terminator=CallTerm(
                callee=IndirectCallee(CopyOperand(Lvalue(local=2))),
                args=(),
                dest=Lvalue(local=1),
                next_block=5,
              ),
            ),
            BasicBlock(
              id=5,
              statements=(),
              terminator=CallTerm(
                callee=IndirectCallee(CopyOperand(Lvalue(local=3))),
                args=(),
                dest=Lvalue(local=1),
                next_block=6,
              ),
            ),
            BasicBlock(
              id=6,
              statements=(),
              terminator=CallTerm(
                callee=IndirectCallee(CopyOperand(Lvalue(local=3))),
                args=(CopyOperand(Lvalue(local=1)),),
                dest=Lvalue(local=1),
                next_block=7,
              ),
            ),
            BasicBlock(
              id=7,
              statements=(),
              terminator=CallTerm(
                callee=IntrinsicCallee(name="Coroutine.step"),
                args=(),
                dest=Lvalue(local=1),
                next_block=8,
              ),
            ),
            BasicBlock(
              id=8,
              statements=(),
              terminator=YieldTerm(
                value=CopyOperand(Lvalue(local=1)), resume=9
              ),
            ),
            BasicBlock(id=9, statements=(), terminator=ReturnTerm()),
          ),
        ),
      ),
    )
    errs = verify_mir(prog, post_coroutine_transform=True)
    for snippet in (
      "StructAggregate references non-struct def",
      "StructAggregate S expects 1",
      "StructAggregate S.x (field 0)",
      "MapAggregate key must be String, Int, or Enum",
      "MapAggregate key 0 mismatch",
      "MapAggregate value 0 mismatch",
      "MultiReturnAggregate has 3 slots",
      "MultiReturnAggregate slot 0 mismatch",
      "ArrayAggregate elem 0 mismatch",
      "FixedArrayAggregate elem 0 mismatch",
      "OptionalAggregate operand mismatch",
      "MakeClosure func 0 is not a ClosureFunc",
      "MakeClosure env type",
      "MakeClosure dest must be Function",
      "trait_def 0 is not a Trait",
      "concrete_def 1 is not an implementor of T",
      "MakeTrait value",
      "CloneProto override field 5 out of range",
      "CloneProto override field 0 mismatch",
      "Direct call to 'callee' expects 1",
      "Direct call to 'callee' arg 0 type mismatch",
      "Direct call to 'callee' dest type mismatch",
      "TraitMethod T.m expects 2 args",
      "TraitMethod T.m dest type mismatch",
      "Indirect callee must be Function",
      "Indirect call expects 1 args",
      "Indirect call arg 0 type mismatch",
      "Indirect call dest type mismatch",
      "Coroutine intrinsic 'Coroutine.step' remains",
      "Yield value type",
    ):
      self.assertTrue(
        any(snippet in e for e in errs), f"{snippet} not in {errs}"
      )

  def test_rejects_oob_ids_and_return_local_drop_move_invalidation(
    self,
  ) -> None:
    """Covers out-of-range ID fallbacks and _0 Drop/Move invalidation."""
    from sapphire.mir import (
      BinaryOpRvalue,
      BinOp,
      CallTerm,
      CastRvalue,
      CloneProtoRvalue,
      DirectCallee,
      DropStmt,
      IndirectCallee,
      MakeTraitUnionRvalue,
      MirGlobal,
      MoveOperand,
      StructAggregate,
      SwitchTarget,
      SwitchTerm,
      TraitMethodCallee,
      UnaryOpRvalue,
      UnOp,
    )

    prog = MirProgram(
      types=(IntType(),),
      globals=(
        MirGlobal(
          id=0,
          name="BAD_G",
          type_id=99,
          mutable=False,
          initializer=IntConst(1),
        ),
      ),
      functions=(
        MirFunction(
          id=0,
          name="bad_refs",
          kind=NormalFunc(),
          params=(),
          return_type=0,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="bad", type_id=99, mutable=True),
          ),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                AssignStmt(
                  Lvalue(local=0),
                  UseRvalue(ConstOperand(IntConst(1), type_id=0)),
                ),
                DropStmt(lvalue=Lvalue(local=0)),
                AssignStmt(
                  Lvalue(local=0),
                  BinaryOpRvalue(
                    BinOp.ADD,
                    CopyOperand(Lvalue(local=1)),
                    CopyOperand(Lvalue(local=0)),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=0),
                  UnaryOpRvalue(UnOp.NEG, CopyOperand(Lvalue(local=1))),
                ),
                AssignStmt(
                  Lvalue(local=0),
                  CastRvalue(CopyOperand(Lvalue(local=1)), 0),
                ),
                AssignStmt(
                  Lvalue(local=0),
                  AggregateRvalue(StructAggregate(def_id=99), ()),
                ),
                AssignStmt(
                  Lvalue(local=0),
                  MakeTraitUnionRvalue(
                    trait_def=99,
                    concrete_def=99,
                    value=CopyOperand(Lvalue(local=1)),
                  ),
                ),
                AssignStmt(
                  Lvalue(local=0),
                  CloneProtoRvalue(proto=CopyOperand(Lvalue(local=1))),
                ),
              ),
              terminator=CallTerm(
                callee=DirectCallee(func_id=99),
                args=(MoveOperand(Lvalue(local=0)),),
                dest=Lvalue(local=1),
                next_block=1,
              ),
            ),
            BasicBlock(
              id=1,
              statements=(),
              terminator=CallTerm(
                callee=TraitMethodCallee(trait_def=99, method_index=0),
                args=(),
                dest=Lvalue(local=1),
                next_block=2,
              ),
            ),
            BasicBlock(
              id=2,
              statements=(),
              terminator=CallTerm(
                callee=IndirectCallee(CopyOperand(Lvalue(local=1))),
                args=(),
                dest=Lvalue(local=1),
                next_block=3,
              ),
            ),
            BasicBlock(
              id=3,
              statements=(),
              terminator=SwitchTerm(
                value=MoveOperand(Lvalue(local=0)),
                targets=(SwitchTarget(value=1, target=4),),
                otherwise=4,
              ),
            ),
            BasicBlock(id=4, statements=(), terminator=ReturnTerm()),
          ),
        ),
      ),
    )
    errs = verify_mir(prog)
    self.assertTrue(
      any("Return reached without definite assignment" in e for e in errs)
    )
    self.assertTrue(any("99" in e for e in errs))

  def test_static_trait_method_requires_receiver_arg(self) -> None:
    """Verifies `ReceiverKind.STATIC` TraitMethod expects `len(params) + 1`."""
    from sapphire.mir import (
      BorrowOperand,
      BorrowType,
      CallTerm,
      ConstOperand,
      IntConst,
      ReceiverKind,
      StructDef,
      StructType,
      TraitDef,
      TraitImplEntry,
      TraitMethodCallee,
      TraitMethodSig,
      TraitUnionType,
    )

    def _build(call_args: tuple[object, ...]) -> MirProgram:
      return MirProgram(
        types=(
          IntType(),
          StructType(def_id=0),
          TraitUnionType(def_id=1),
          BorrowType(inner=2, mutable=False),
        ),
        type_defs=(
          MirTypeDef(
            id=0,
            name="Impl",
            kind=StructDef(
              fields=(),
              traits=(TraitImplEntry(trait_def=1, methods=(0,)),),
            ),
          ),
          MirTypeDef(
            id=1,
            name="Api",
            kind=TraitDef(
              methods=(
                TraitMethodSig(
                  name="scale",
                  receiver_kind=ReceiverKind.STATIC,
                  params=(0,),
                  return_type=0,
                ),
              ),
              implementors=(0,),
            ),
          ),
        ),
        functions=(
          MirFunction(
            id=0,
            name="Impl.scale",
            kind=NormalFunc(),
            params=(1,),
            return_type=0,
            locals=(
              LocalDecl(id=0, name=None, type_id=0, mutable=True),
              LocalDecl(id=1, name="x", type_id=0),
            ),
            blocks=(
              BasicBlock(
                id=0,
                statements=(
                  AssignStmt(
                    lvalue=Lvalue(local=0),
                    rvalue=UseRvalue(CopyOperand(Lvalue(local=1))),
                  ),
                ),
                terminator=ReturnTerm(),
              ),
            ),
          ),
          MirFunction(
            id=1,
            name="caller",
            kind=NormalFunc(),
            params=(1,),
            return_type=0,
            locals=(
              LocalDecl(id=0, name=None, type_id=0, mutable=True),
              LocalDecl(id=1, name="api", type_id=3),
            ),
            blocks=(
              BasicBlock(
                id=0,
                statements=(),
                terminator=CallTerm(
                  callee=TraitMethodCallee(trait_def=1, method_index=0),
                  args=call_args,  # type: ignore[arg-type]
                  dest=Lvalue(local=0),
                  next_block=1,
                ),
              ),
              BasicBlock(id=1, statements=(), terminator=ReturnTerm()),
            ),
          ),
        ),
      )

    ok_prog = _build(
      (
        BorrowOperand(Lvalue(local=1)),
        ConstOperand(IntConst(7), type_id=0),
      )
    )
    self.assertEqual(verify_mir(ok_prog), [])

    bad_prog = _build((ConstOperand(IntConst(7), type_id=0),))
    bad_errs = verify_mir(bad_prog)
    self.assertTrue(
      any("TraitMethod Api.scale expects 2 args, got 1" in e for e in bad_errs),
      f"unexpected errors: {bad_errs}",
    )

  def test_explicit_copy_rejects_trait_union(self) -> None:
    prog = MirProgram(
      types=(
        VoidType(),
        StructType(def_id=0),
        TraitUnionType(def_id=1),
      ),
      type_defs=(
        MirTypeDef(
          id=0,
          name="Item",
          kind=StructDef(fields=(), traits=(TraitImplEntry(1, ()),)),
        ),
        MirTypeDef(
          id=1,
          name="Token",
          kind=TraitDef(is_arena_safe=False, methods=(), implementors=(0,)),
        ),
      ),
      functions=(
        MirFunction(
          id=0,
          name="bad_copy",
          kind=NormalFunc(),
          params=(1,),
          return_type=0,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="t", type_id=2),
            LocalDecl(id=2, name="t2", type_id=2, mutable=True),
          ),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                AssignStmt(
                  lvalue=Lvalue(local=2),
                  rvalue=ExplicitCopyRvalue(lvalue=Lvalue(local=1)),
                ),
              ),
              terminator=ReturnTerm(),
            ),
          ),
        ),
      ),
    )
    errs = verify_mir(prog)
    self.assertTrue(
      any("ExplicitCopy cannot copy move-only TraitUnion" in e for e in errs),
      f"unexpected errors: {errs}",
    )

  def test_rejects_bad_intrinsic_arity_and_odd_map_init(self) -> None:
    """Rejects missing/extra intrinsic arguments and odd Map.init pairs."""
    int_arg = ConstOperand(IntConst(1), type_id=1)
    prog = MirProgram(
      types=(VoidType(), IntType()),
      functions=(
        MirFunction(
          id=0,
          name="bad_intrinsics",
          kind=NormalFunc(),
          params=(),
          return_type=0,
          locals=(LocalDecl(id=0, name=None, type_id=0, mutable=True),),
          blocks=(
            BasicBlock(
              id=0,
              statements=(),
              terminator=CallTerm(
                callee=IntrinsicCallee(name="String.size"),
                args=(),
                dest=Lvalue(local=0),
                next_block=1,
              ),
            ),
            BasicBlock(
              id=1,
              statements=(),
              terminator=CallTerm(
                callee=IntrinsicCallee(name="ProtoAlloc"),
                args=(),
                dest=Lvalue(local=0),
                next_block=2,
              ),
            ),
            BasicBlock(
              id=2,
              statements=(),
              terminator=CallTerm(
                callee=IntrinsicCallee(name="Assert"),
                args=(int_arg, int_arg, int_arg),
                dest=Lvalue(local=0),
                next_block=3,
              ),
            ),
            BasicBlock(
              id=3,
              statements=(),
              terminator=CallTerm(
                callee=IntrinsicCallee(name="Map.init"),
                args=(int_arg,),
                dest=Lvalue(local=0),
                next_block=4,
              ),
            ),
            BasicBlock(id=4, statements=(), terminator=ReturnTerm()),
          ),
        ),
      ),
    )
    errs = verify_mir(prog)
    for snippet in (
      "Intrinsic 'String.size' expects 1 arg(s), got 0",
      "Intrinsic 'ProtoAlloc' expects at least 1 arg(s), got 0",
      "Intrinsic 'Assert' expects 1..=2 args, got 3",
      "Intrinsic 'Map.init' expects an even number of key/value args, got 1",
    ):
      self.assertTrue(
        any(snippet in e for e in errs), f"{snippet!r} not in {errs}"
      )


if __name__ == "__main__":
  unittest.main()
