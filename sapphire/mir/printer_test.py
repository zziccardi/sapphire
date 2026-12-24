"""Colocated unit tests for `sapphire.mir.printer`."""

import unittest

from sapphire.mir import (
  AssignStmt,
  BasicBlock,
  BoolType,
  BorrowOperand,
  BorrowType,
  CallTerm,
  ConstOperand,
  CopyOperand,
  DirectCallee,
  DropStmt,
  EndLocalStmt,
  EnumDef,
  EnumVariantDef,
  FieldDef,
  IntConst,
  IntType,
  LocalDecl,
  Lvalue,
  MirFunction,
  MirProgram,
  MirTypeDef,
  MoveOperand,
  NormalFunc,
  ProtoDef,
  ReturnTerm,
  SetDropFlagStmt,
  StartLocalStmt,
  StringConst,
  StringType,
  StructDef,
  StructType,
  SwitchTarget,
  SwitchTerm,
  UseRvalue,
  VoidType,
  print_mir,
)
from sapphire.mir.serializer_test import build_comprehensive_program


class MirPrinterTest(unittest.TestCase):
  def test_worked_example_matches_design_doc(self) -> None:
    """Verifies the canonical printer matches `docs/mir_design.md` syntax."""
    types = (
      IntType(),
      BoolType(),
      StringType(),
      VoidType(),
      StructType(def_id=0),
      BorrowType(inner=2, mutable=False),
    )
    type_defs = (
      MirTypeDef(
        id=0,
        name="Resource",
        kind=StructDef(fields=(FieldDef(name="fd", type_id=0),)),
      ),
    )
    open_fn = MirFunction(
      id=0,
      name="Resource.open",
      kind=NormalFunc(),
      params=(1,),
      return_type=4,
      locals=(
        LocalDecl(id=0, name=None, type_id=4, mutable=True),
        LocalDecl(id=1, name="path", type_id=5),
      ),
      blocks=(BasicBlock(id=0, statements=(), terminator=ReturnTerm()),),
    )
    consume_fn = MirFunction(
      id=1,
      name="consume",
      kind=NormalFunc(),
      params=(1,),
      return_type=3,
      locals=(
        LocalDecl(id=0, name=None, type_id=3, mutable=True),
        LocalDecl(id=1, name="r", type_id=4),
      ),
      blocks=(BasicBlock(id=0, statements=(), terminator=ReturnTerm()),),
    )
    process_fn = MirFunction(
      id=2,
      name="process",
      kind=NormalFunc(),
      params=(1, 2),
      return_type=0,
      locals=(
        LocalDecl(id=0, name=None, type_id=0, mutable=True),
        LocalDecl(id=1, name="flag", type_id=1),
        LocalDecl(id=2, name="send", type_id=1),
        LocalDecl(id=3, name="res", type_id=4, mutable=True, needs_drop=True),
        LocalDecl(id=4, name=None, type_id=2),
        LocalDecl(id=5, name=None, type_id=3),
        LocalDecl(id=6, name=None, type_id=1, mutable=True),
      ),
      blocks=(
        BasicBlock(
          id=0,
          statements=(
            StartLocalStmt(local=3),
            SetDropFlagStmt(flag=6, active=False),
            StartLocalStmt(local=4),
            AssignStmt(
              lvalue=Lvalue(local=4),
              rvalue=UseRvalue(ConstOperand(StringConst("log.txt"), type_id=2)),
            ),
          ),
          terminator=CallTerm(
            callee=DirectCallee(func_id=0),
            args=(BorrowOperand(Lvalue(local=4)),),
            dest=Lvalue(local=3),
            next_block=1,
          ),
        ),
        BasicBlock(
          id=1,
          statements=(
            SetDropFlagStmt(flag=6, active=True),
            DropStmt(lvalue=Lvalue(local=4)),
            EndLocalStmt(local=4),
          ),
          terminator=SwitchTerm(
            value=CopyOperand(Lvalue(local=1)),
            targets=(SwitchTarget(value=1, target=3),),
            otherwise=2,
          ),
        ),
        BasicBlock(
          id=2,
          statements=(
            AssignStmt(
              lvalue=Lvalue(local=0),
              rvalue=UseRvalue(ConstOperand(IntConst(-1), type_id=0)),
            ),
            DropStmt(lvalue=Lvalue(local=3)),
            EndLocalStmt(local=3),
          ),
          terminator=ReturnTerm(),
        ),
        BasicBlock(
          id=3,
          statements=(),
          terminator=SwitchTerm(
            value=CopyOperand(Lvalue(local=2)),
            targets=(SwitchTarget(value=1, target=4),),
            otherwise=5,
          ),
        ),
        BasicBlock(
          id=4,
          statements=(
            SetDropFlagStmt(flag=6, active=False),
            StartLocalStmt(local=5),
          ),
          terminator=CallTerm(
            callee=DirectCallee(func_id=1),
            args=(MoveOperand(Lvalue(local=3)),),
            dest=Lvalue(local=5),
            next_block=5,
          ),
        ),
        BasicBlock(
          id=5,
          statements=(
            AssignStmt(
              lvalue=Lvalue(local=0),
              rvalue=UseRvalue(ConstOperand(IntConst(0), type_id=0)),
            ),
            DropStmt(lvalue=Lvalue(local=3), flag=6),
            EndLocalStmt(local=3),
          ),
          terminator=ReturnTerm(),
        ),
      ),
    )
    prog = MirProgram(
      types=types,
      type_defs=type_defs,
      functions=(open_fn, consume_fn, process_fn),
    )
    text = print_mir(prog)
    self.assertIn("mir_version 0.1.0;", text)
    self.assertIn("func process(_1: bool, _2: bool): int {", text)
    self.assertIn("  var _3: Resource;  // needs_drop", text)
    self.assertIn("    start _3;", text)
    self.assertIn("    drop_flag _6 = false;", text)
    self.assertIn("    _3 = call Resource.open(borrow _4) -> bb1;", text)
    self.assertIn("    switch copy _1 { true -> bb3, ... -> bb2 };", text)
    self.assertIn("    drop _3 if _6;", text)
    self.assertIn("    end _3;", text)

  def test_comprehensive_program_prints_all_constructs(self) -> None:
    prog = build_comprehensive_program()
    text = print_mir(prog)
    for snippet in (
      "struct Stats [dtor: Stats.__del__, diamond_dtor] { hp: int, atk: int };",
      "proto Goblin { hp: int };",
      "enum WeaponType: int { SWORD = 0, AXE = 1 };",
      "trait Combatant [arena_safe, impls: Stats, Goblin] {",
      "  func get_hp(): int;",
      "  var func damage(int): void;",
      "  static func label(): String;",
      "global let MAX_HP: int = 100;",
      "global let PI: float = 3.14;",
      "global var DEFAULT_WEAPON: WeaponType = WeaponType.SWORD;",
      "global let RUNTIME_STR: String;",
      "test func make_pair(_1: (int) -> int): int, bool {",
      "coro func ticker(): void {",
      "dtor func Stats.__del__(_1: borrow var Stats): void {",
      "closure func __closure_0(_1: borrow Stats): int? {",
      'extern "C" func c_sin(_1: float): float;',
      "optional(copy _1)",
      "tag(_3)",
      "clone borrow _9 in _8 { hp = 20 }",
      "arena_register _8, _9, dtor Stats.__del__;",
      "explicit_copy _4",
      "closure __closure_0(move _4)",
      "trait_union(move _4 as Combatant)",
      "dynamic_trait(move _4 as Dynamic<Combatant>)",
      "(*_12)(copy _1)",
      "call Combatant.get_hp(borrow _10)",
      "call @intrinsic(StdMath.abs)(copy _0)",
      'call @extern("c_sin")(copy _17)',
      "noop;",
      'panic "boom";',
      "unreachable;",
      "yield 1 -> bb1;",
      "yield void -> bb2;",
    ):
      self.assertIn(snippet, text)

  def test_proto_with_parent_and_string_enum(self) -> None:
    prog = MirProgram(
      types=(IntType(), StringType()),
      type_defs=(
        MirTypeDef(id=0, name="Base", kind=ProtoDef()),
        MirTypeDef(
          id=1,
          name="Child",
          kind=ProtoDef(parent=0, fields=(FieldDef("x", 0),)),
        ),
        MirTypeDef(
          id=2,
          name="Color",
          kind=EnumDef(
            is_string_backed=True,
            variants=(EnumVariantDef("RED", StringConst("red")),),
          ),
        ),
      ),
    )
    text = print_mir(prog)
    self.assertIn("proto Child: Base { x: int };", text)
    self.assertIn('enum Color: String { RED = "red" };', text)

  def test_smart_refs_global_lvalues_and_cycle_truncation_guards(self) -> None:
    """Covers Ref/SharedRef/WeakRef printing, globals, and DoS guards."""
    from sapphire.mir import (
      MirGlobal,
      OptionalType,
      RefType,
      SharedRefType,
      WeakRefType,
    )

    # Smart-ref types + global lvalue operand in a SwitchTerm.
    ref_prog = MirProgram(
      types=(
        IntType(),
        RefType(inner=0),
        SharedRefType(inner=0),
        WeakRefType(inner=0),
        BoolType(),
      ),
      globals=(MirGlobal(id=0, name="FLAG", type_id=4, mutable=False),),
      functions=(
        MirFunction(
          id=0,
          name="check_refs",
          kind=NormalFunc(),
          params=(1, 2, 3),
          return_type=0,
          locals=(
            LocalDecl(id=0, name=None, type_id=0, mutable=True),
            LocalDecl(id=1, name="r", type_id=1),
            LocalDecl(id=2, name="s", type_id=2),
            LocalDecl(id=3, name="w", type_id=3),
          ),
          blocks=(
            BasicBlock(
              id=0,
              statements=(),
              terminator=SwitchTerm(
                value=CopyOperand(Lvalue(local=0, global_id=0)),
                targets=(SwitchTarget(value=1, target=1),),
                otherwise=1,
              ),
            ),
            BasicBlock(id=1, statements=(), terminator=ReturnTerm()),
          ),
        ),
      ),
    )
    text = print_mir(ref_prog)
    self.assertIn("Ref<int>", text)
    self.assertIn("SharedRef<int>", text)
    self.assertIn("WeakRef<int>", text)
    self.assertIn("switch copy @FLAG { true -> bb1, ... -> bb1 };", text)

    # Cyclic MirType prints `<cycle#...>` instead of overflowing recursion.
    cyc_prog = MirProgram(
      types=(OptionalType(inner=0),),
      globals=(MirGlobal(id=0, name="CYC", type_id=0, mutable=False),),
    )
    self.assertIn("<cycle#0>", print_mir(cyc_prog))

    # Deep >128 nested type truncates cleanly via `<type#...:truncated>`.
    deep_types = tuple(
      [IntType()] + [OptionalType(inner=i) for i in range(135)]
    )
    deep_prog = MirProgram(
      types=deep_types,
      globals=(MirGlobal(id=0, name="DEEP", type_id=135, mutable=False),),
    )
    self.assertIn(":truncated>", print_mir(deep_prog))

    # Global proto source in CloneProtoRvalue resolves field name via global.
    from sapphire.mir import CloneOverride, CloneProtoRvalue, ProtoType

    gp_prog = MirProgram(
      types=(IntType(), ProtoType(def_id=0)),
      type_defs=(
        MirTypeDef(id=0, name="GP", kind=ProtoDef(fields=(FieldDef("hp", 0),))),
      ),
      globals=(MirGlobal(id=0, name="ROOT_P", type_id=1, mutable=False),),
      functions=(
        MirFunction(
          id=0,
          name="clone_global",
          kind=NormalFunc(),
          params=(),
          return_type=1,
          locals=(LocalDecl(id=0, name=None, type_id=1, mutable=True),),
          blocks=(
            BasicBlock(
              id=0,
              statements=(
                AssignStmt(
                  lvalue=Lvalue(local=0),
                  rvalue=CloneProtoRvalue(
                    proto=BorrowOperand(Lvalue(local=0, global_id=0)),
                    overrides=(
                      CloneOverride(0, ConstOperand(IntConst(5), type_id=0)),
                    ),
                  ),
                ),
              ),
              terminator=ReturnTerm(),
            ),
          ),
        ),
      ),
    )
    self.assertIn("clone borrow @ROOT_P { hp = 5 }", print_mir(gp_prog))


if __name__ == "__main__":
  unittest.main()
