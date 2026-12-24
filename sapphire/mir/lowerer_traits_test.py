"""Unit tests for Phase 6A trait lowering in `sapphire/mir/lowerer_traits.py`."""

from __future__ import annotations

import os
import unittest

from sapphire.mir import (
  MakeTraitUnionRvalue,
  MirProgram,
  ReceiverKind,
  TraitDef,
  TraitMethodCallee,
  TraitUnionType,
  assert_valid_mir,
  lower_file,
  lower_source,
)
from sapphire.mir.schema import AssignStmt, CallTerm, StructDef

_E2E_DIR = os.path.abspath(
  os.path.join(os.path.dirname(__file__), "..", "..", "testing", "e2e")
)


def _find_rvalues(program: MirProgram, cls: type) -> list[object]:
  found: list[object] = []
  for fn in program.functions:
    for bb in fn.blocks:
      for stmt in bb.statements:
        if isinstance(stmt, AssignStmt) and isinstance(stmt.rvalue, cls):
          found.append(stmt.rvalue)
  return found


def _find_trait_calls(program: MirProgram) -> list[TraitMethodCallee]:
  found: list[TraitMethodCallee] = []
  for fn in program.functions:
    for bb in fn.blocks:
      term = bb.terminator
      if isinstance(term, CallTerm) and isinstance(
        term.callee, TraitMethodCallee
      ):
        found.append(term.callee)
  return found


class LowererTraitsTest(unittest.TestCase):
  """Tests AST-to-MIR lowering of closed-world traits and TraitUnions."""

  def test_trait_union_array_and_mutating_method(self) -> None:
    src = """
trait Counter {
  var func bump(delta: int);
  func value(): int;
}
struct StepCounter { var count: int = 0; }
impl Counter for StepCounter {
  var func bump(delta: int) { self.count += delta; }
  func value(): int { return self.count; }
}
struct DoubleCounter { var count: int = 10; }
impl Counter for DoubleCounter {
  var func bump(delta: int) { self.count += delta * 2; }
  func value(): int { return self.count; }
}
@test
func test_counters(): int {
  var xs: [Counter] = [StepCounter {}, DoubleCounter {}];
  xs[0].bump(5);
  return xs[0].value() + xs[1].value();
}
"""
    prog = lower_source(src)
    assert_valid_mir(prog)

    trait_defs = [
      td for td in prog.type_defs if isinstance(td.kind, TraitDef)
    ]
    self.assertEqual(len(trait_defs), 1)
    tr_def = trait_defs[0].kind
    assert isinstance(tr_def, TraitDef)
    self.assertEqual(len(tr_def.implementors), 2)
    self.assertEqual(
      [m.name for m in tr_def.methods],
      ["bump", "value"],
    )
    self.assertEqual(tr_def.methods[0].receiver_kind, ReceiverKind.MUTABLE)
    self.assertEqual(tr_def.methods[1].receiver_kind, ReceiverKind.IMMUTABLE)

    self.assertTrue(
      any(isinstance(t, TraitUnionType) for t in prog.types)
    )
    self.assertGreaterEqual(len(_find_rvalues(prog, MakeTraitUnionRvalue)), 2)
    self.assertGreaterEqual(len(_find_trait_calls(prog)), 3)

  def test_direct_trait_param_monomorphizes_concrete_calls(self) -> None:
    src = """
trait Greeter { func greet(): int; }
struct A { var v: int = 1; }
impl Greeter for A { func greet(): int { return self.v; } }
func run(g: Greeter): int { return g.greet(); }
@test
func test_run(): int {
  let a = A {};
  return run(a);
}
"""
    prog = lower_source(src)
    assert_valid_mir(prog)
    fn_names = [fn.name for fn in prog.functions]
    self.assertIn("run__spec_A", fn_names)

  def test_trait_default_method_and_inheritance_lowering(self) -> None:
    src = """
trait Scorable {
  func raw(): int;
  func bonus(): int { return 10; }
  func total(): int { return self.raw() + self.bonus(); }
}
struct Base { var v: int; }
impl Scorable for Base { func raw(): int { return self.v; } }
struct Child : Base {}
@test
func test_default(): int {
  let c = Child { v = 7 };
  return c.total();
}
"""
    prog = lower_source(src)
    assert_valid_mir(prog)
    child_defs = [
      td for td in prog.type_defs if td.name == "Child"
    ]
    self.assertEqual(len(child_defs), 1)
    assert isinstance(child_defs[0].kind, StructDef)
    self.assertEqual(len(child_defs[0].kind.traits), 1)
    self.assertEqual(len(child_defs[0].kind.traits[0].methods), 3)

  def test_e2e_trait_and_generic_trait_fixtures_verify(self) -> None:
    for fname in (
      "traits_polymorphism_test.sp",
      "generics_traits_and_modules_test.sp",
      "cross_module_test.sp",
    ):
      prog = lower_file(os.path.join(_E2E_DIR, fname))
      assert_valid_mir(prog)


if __name__ == "__main__":
  unittest.main()
