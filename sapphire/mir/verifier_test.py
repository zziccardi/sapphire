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


if __name__ == "__main__":
  unittest.main()
