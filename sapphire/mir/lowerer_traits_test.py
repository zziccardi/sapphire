"""Unit tests for trait lowering in `sapphire/mir/lowerer_traits.py`."""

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

    trait_defs = [td for td in prog.type_defs if isinstance(td.kind, TraitDef)]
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

    self.assertTrue(any(isinstance(t, TraitUnionType) for t in prog.types))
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
    self.assertIn("run__spec_p0_A", fn_names)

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
    child_defs = [td for td in prog.type_defs if td.name == "Child"]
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

  def test_filtered_only_functions_pulls_in_reachable_traits(self) -> None:
    prog = lower_file(
      os.path.join(_E2E_DIR, "traits_polymorphism_test.sp"),
      only_functions={"test_polymorphic_trait_call"},
    )
    assert_valid_mir(prog)
    self.assertTrue(
      any(td.name == "Greeter" for td in prog.type_defs),
      "Filtered lowering should retain reachable TraitType definitions",
    )

  def test_cross_module_reexport_function_alias_lowers(self) -> None:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory(prefix="sapphire_reexport_") as tmpdir:
      root = Path(tmpdir)
      (root / "leaf.sp").write_text(
        "export { compute }\nfunc compute(x: int): int { return x + 7; }\n",
        encoding="utf-8",
      )
      (root / "mid.sp").write_text(
        "import leaf;\nexport { leaf.compute as forwarded }\n",
        encoding="utf-8",
      )
      main_sp = root / "entry.sp"
      main_sp.write_text(
        "import mid;\nfunc main(): int { return mid.forwarded(5); }\n",
        encoding="utf-8",
      )
      prog = lower_file(str(main_sp))
      assert_valid_mir(prog)

  def test_mangle_type_arg_handles_all_sema_type_variants(self) -> None:
    from sapphire.mir.lowerer_traits import _mangle_type_arg
    from sapphire.semantics.types import (
      ArrayType as SemaArrayType,
    )
    from sapphire.semantics.types import (
      EnumType as SemaEnumType,
    )
    from sapphire.semantics.types import (
      FunctionType as SemaFunctionType,
    )
    from sapphire.semantics.types import (
      MapType as SemaMapType,
    )
    from sapphire.semantics.types import (
      OptionalType as SemaOptionalType,
    )
    from sapphire.semantics.types import (
      PrimitiveType as SemaPrimitiveType,
    )
    from sapphire.semantics.types import (
      RefType as SemaRefType,
    )
    from sapphire.semantics.types import (
      SharedRefType as SemaSharedRefType,
    )
    from sapphire.semantics.types import (
      StringType as SemaStringType,
    )
    from sapphire.semantics.types import (
      StructType as SemaStructType,
    )
    from sapphire.semantics.types import (
      TraitType as SemaTraitType,
    )
    from sapphire.semantics.types import (
      WeakRefType as SemaWeakRefType,
    )

    int_t = SemaPrimitiveType("int")
    str_t = SemaStringType()
    st_t = SemaStructType("Hero")
    en_t = SemaEnumType("Mode", int_t)
    tr_plain = SemaTraitType("Drawable")
    tr_gen = SemaTraitType("Mapper", type_args=(int_t, str_t))

    self.assertEqual(_mangle_type_arg(int_t), "int")
    self.assertEqual(_mangle_type_arg(str_t), "String")
    self.assertEqual(_mangle_type_arg(st_t), "Hero")
    self.assertEqual(_mangle_type_arg(en_t), "Mode")
    self.assertEqual(_mangle_type_arg(tr_plain), "Drawable")
    self.assertEqual(_mangle_type_arg(tr_gen), "Mapper__int_String")
    self.assertEqual(_mangle_type_arg(SemaOptionalType(int_t)), "Opt_int")
    self.assertEqual(_mangle_type_arg(SemaArrayType(str_t)), "Arr_String")
    self.assertEqual(
      _mangle_type_arg(SemaMapType(str_t, int_t)), "Map_String_int"
    )
    self.assertEqual(_mangle_type_arg(SemaRefType(st_t)), "Ref_Hero")
    self.assertEqual(_mangle_type_arg(SemaSharedRefType(st_t)), "Shared_Hero")
    self.assertEqual(_mangle_type_arg(SemaWeakRefType(st_t)), "Weak_Hero")
    fn_mangled = _mangle_type_arg(SemaFunctionType([int_t], int_t))
    self.assertNotIn(" ", fn_mangled)

  def test_trait_param_specialization_cache_and_boxed_dispatch(self) -> None:
    src = """
trait Val {
  func get(): int;
}
struct BoxA { var x: int; }
impl Val for BoxA { func get(): int { return self.x; } }
struct BoxB { var x: int; }
impl Val for BoxB { func get(): int { return self.x * 2; } }

func read_val(v: Val): int { return v.get(); }

@test
func test_spec_and_boxed(): int {
  let a1 = BoxA { x = 3 };
  let a2 = BoxA { x = 4 };
  let boxed: Val = BoxB { x = 5 };
  // First call specializes for BoxA; second hits cache; third uses TraitUnion.
  return read_val(a1) + read_val(a2) + read_val(boxed);
}
"""
    prog = lower_source(src)
    assert_valid_mir(prog)
    spec_fns = [f for f in prog.functions if "__spec_p0_BoxA" in f.name]
    self.assertEqual(len(spec_fns), 1)

  def test_qualified_ancestor_default_trait_method(self) -> None:
    """Verifies `Parent.trait_method(self)` resolves `TraitMemberNode` bodies."""
    src = """
trait Fighter {
  func base_atk(): int;
  func effective_attack(): int {
    return self.base_atk();
  }
}

struct Unit {
  var atk: int;
}

impl Fighter for Unit {
  func base_atk(): int { return self.atk; }
}

struct Hero: Unit {
  var bonus: int;
}

impl Fighter for Hero {
  func effective_attack(): int {
    return Unit.effective_attack(self) + self.bonus;
  }
}

@test
func test_ancestor_trait(): int {
  let h = Hero { atk = 10, bonus = 5 };
  return h.effective_attack();
}
"""
    prog = lower_source(src)
    assert_valid_mir(prog)
    anc_fns = [
      f for f in prog.functions if "__ancestor__Unit.effective_attack" in f.name
    ]
    self.assertEqual(len(anc_fns), 1)

  def test_optional_struct_coerces_to_optional_trait(self) -> None:
    """Verifies `Circle?` coerces to `Describable?` via tag branch + union."""
    src = """
trait Describable { func tag(): int; }
struct Circle { var r: int; var label: String = "c"; }
impl Describable for Circle { func tag(): int { return self.r; } }
func make_opt(r: int): Circle? { return Circle { r = r }; }
func inspect(item: Describable?): int {
  if let u ?= item { return u.tag(); }
  return 0;
}
func run(c: Circle): int {
  let c_opt: Circle? = c;
  return inspect(c_opt) + inspect(make_opt(3));
}
"""
    prog = lower_source(src)
    assert_valid_mir(prog)
    self.assertGreaterEqual(len(_find_rvalues(prog, MakeTraitUnionRvalue)), 2)

  def test_static_trait_method_on_trait_field_and_love2d_binding(self) -> None:
    """Verifies static trait methods on TraitUnion fields and lib.love2d."""
    src = """
import lib.love2d.enums;

trait Renderer {
  static func scale(factor: int): int;
}
struct FastRenderer {}
impl Renderer for FastRenderer {
  static func scale(factor: int): int { return factor * 3; }
}
struct Engine {
  var renderer: Renderer;
}
@extern
var eng: Engine;

@test
func test_static_dispatch(): int {
  let mode = enums.DrawMode.Fill;
  eng = Engine { renderer = FastRenderer {} };
  let extra = mode == enums.DrawMode.Fill ? 1 : 0;
  return eng.renderer.scale(10) + extra;
}
"""
    prog = lower_source(src)
    assert_valid_mir(prog)
    trait_terms = [
      bb.terminator
      for fn in prog.functions
      for bb in fn.blocks
      if isinstance(bb.terminator, CallTerm)
      and isinstance(bb.terminator.callee, TraitMethodCallee)
    ]
    self.assertEqual(len(trait_terms), 1)
    self.assertEqual(len(trait_terms[0].args), 2)


if __name__ == "__main__":
  unittest.main()
