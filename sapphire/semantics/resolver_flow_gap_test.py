"""Gap-filling tests for control-flow, resolver, and declaration passes."""

import unittest

from sapphire.semantics.symbol_table import SymbolTable
from sapphire.semantics.type_checker import SemanticError
from sapphire.semantics.types import (
  ArenaType,
  ArrayType,
  CoroutineType,
  EnumType,
  ErrorType,
  FunctionType,
  InferredType,
  MapType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StructType,
  TraitType,
  WeakRefType,
  _modules_match,
  describe_invariance_mismatch,
  is_invariant_compatible,
  strip_dynamic_array_sizes,
)
from testing.test_utils import TypeCheckerTestBase


class TestControlFlowGaps(TypeCheckerTestBase, unittest.TestCase):
  """Exercises rarely hit control-flow visitor diagnostics and branches."""

  def _fails(self, code: str, message: str) -> None:
    """Asserts that checking `code` raises an error containing `message`."""
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(message, str(context.exception))

  def test_unpack_single_value_into_many(self):
    """Unpacking a single optional value into two names is rejected."""
    self._fails(
      """
      func f(): int {
        let a: int? = 1;
        if let x, y ?= a { return 1; }
        return 0;
      }
      """,
      "Cannot unpack single value of type 'int' into 2 variable(s).",
    )

  def test_optional_enum_match_not_exhaustive(self):
    """An optional enum match missing the other variants is rejected."""
    self._fails(
      """
      enum Color { Red, Green }
      func f(c: Color?): int {
        return match c { Color.Red -> 1, none -> 2 };
      }
      """,
      "is not exhaustive",
    )

  def test_optional_bool_match(self):
    """Optional bool matches require true, false, and none arms."""
    self._check(
      """
      func f(c: bool?): int {
        return match c { true -> 1, false -> 3, none -> 2 };
      }
      """
    )
    for arms in ("true -> 1, none -> 2", "d -> 1, none -> 2"):
      self._fails(
        f"""
        func f(c: bool?, d: bool): int {{
          return match c {{ {arms} }};
        }}
        """,
        "Match expression for optional 'bool?' is not exhaustive.",
      )

  def test_optional_match_pattern_type_mismatch(self):
    """A literal of the wrong type against an optional is rejected."""
    self._fails(
      """
      func f(c: int?): int {
        return match c { "a" -> 1, none -> 2 };
      }
      """,
      "Pattern type 'String' is incompatible with optional inner type",
    )

  def test_enum_type_as_pattern(self):
    """Using the enum type itself as a pattern is rejected."""
    self._fails(
      """
      enum Color { Red, Green }
      func f(c: Color): int {
        return match c { Color -> 1, ... -> 2 };
      }
      """,
      "is an enum type, not a valid variant",
    )

  def test_mutable_unwrap_through_shared_ref(self):
    """`if var` cannot unwrap an optional behind a SharedRef."""
    self._fails(
      """
      struct A { var v: int; }
      func f(a: SharedRef<A?>) { if var x ?= a { } }
      """,
      "Mutable optional unwrap",
    )


INT = PrimitiveType("int")
STR_ARRAY = ArrayType(PrimitiveType("String"))


class TestTypeGaps(unittest.TestCase):
  """Directly exercises helper logic in `types.py`."""

  def test_modules_match_main_vs_path(self):
    """`__main__` only matches itself or an unspecified module."""
    self.assertTrue(_modules_match(None, "a.sp"))
    self.assertFalse(_modules_match("__main__", "a.sp"))
    self.assertFalse(_modules_match("a.sp", "__main__"))
    self.assertTrue(_modules_match("./a.sp", "a.sp"))

  def test_is_compatible_accepts_error_type(self):
    """Every type treats ErrorType as compatible to avoid cascades."""
    err = ErrorType()
    types = [
      FunctionType([], INT),
      NoneType(),
      InferredType(),
      ArrayType(INT),
      MapType(INT, INT),
      CoroutineType(INT),
      RefType(INT),
      SharedRefType(INT),
      WeakRefType(INT),
    ]
    for type_obj in types:
      with self.subTest(type=type(type_obj).__name__):
        self.assertTrue(type_obj.is_compatible(err))
    self.assertTrue(INT.is_invariant_compatible(INT))

  def test_explicit_copy_errors_for_containers(self):
    """Nested uncopyable types explain which inner type blocks `copy`."""
    arena = ArenaType()
    for type_obj, text in (
      (RefType(arena), "inner type"),
      (ArrayType(arena), "element type"),
      (MapType(arena, INT), "key type"),
      (MapType(INT, arena), "value type"),
    ):
      ok, err = type_obj.is_explicitly_copyable_type()
      self.assertFalse(ok)
      self.assertIn(text, err or "")

  def test_struct_cycle_guards_and_parent_lookup(self):
    """Ancestor walks tolerate cycles and resolve parents by name."""
    symbols = SymbolTable()
    parent = StructType("Parent")
    child = StructType("Child", parent_names=["Parent"])
    loop = StructType("Loop", parent_names=["Loop"])
    symbols.define_type("Parent", parent)
    symbols.define_type("Child", child)
    symbols.define_type("Loop", loop)
    parent.static_fields["count"] = object()
    parent.methods["__copy__"] = object()
    self.assertIs(
      child.get_static_field("count", symbols), parent.static_fields["count"]
    )
    self.assertTrue(child.ancestor_has_custom_copy(symbols))
    self.assertFalse(loop.ancestor_has_custom_copy(symbols))
    self.assertFalse(loop.ancestor_has_custom_copy(symbols, {"Loop"}))
    self.assertFalse(loop.has_ancestor(parent, symbols))
    self.assertTrue(child.has_ancestor(parent, symbols))
    self.assertFalse(child.has_any_destructor(symbols))
    parent.methods["__del__"] = object()
    self.assertTrue(child.has_any_destructor(symbols))
    typed_child = StructType("Typed")
    typed_child.parent_types = [parent]
    self.assertTrue(typed_child.has_any_destructor())
    self.assertTrue(typed_child.ancestor_has_custom_copy())

  def test_struct_repr_and_generic_equality(self):
    """Generic struct instances compare by type arguments."""
    base = StructType("Box", type_params=["T"])
    int_box = StructType("Box", type_params=["T"])
    int_box.generic_base = base
    int_box.type_args = [INT]
    other = StructType("Box", type_params=["T"])
    other.generic_base = base
    other.type_args = [PrimitiveType("float")]
    self.assertNotEqual(int_box, other)
    self.assertEqual(repr(int_box), "Box<int>")
    self.assertEqual(repr(base), "Box<T>")

  def test_implements_trait_paths(self):
    """Trait lookup follows parents and tolerates revisits."""
    symbols = SymbolTable()
    trait = TraitType("Drawable")
    parent = StructType("Parent")
    parent.add_implemented_trait(trait)
    child = StructType("Child", parent_names=["Parent"])
    symbols.define_type("Parent", parent)
    self.assertTrue(child.implements_trait(trait, symbols))
    self.assertFalse(child.implements_trait(trait, symbols, {id(child)}))
    legacy = StructType("Legacy")
    legacy.implemented_traits.add("Drawable")
    self.assertTrue(legacy.implements_trait(trait))

  def test_strip_dynamic_array_sizes(self):
    """Fixed arrays keep their size while nested dynamic arrays are widened."""
    sized = ArrayType(INT, size=2, is_fixed_size=False)
    fixed_outer = ArrayType(sized, size=3, is_fixed_size=True)
    stripped = strip_dynamic_array_sizes(fixed_outer)
    self.assertTrue(stripped.is_fixed_size)
    self.assertEqual(stripped.size, 3)
    self.assertIsNone(stripped.element_type.size)
    fixed = ArrayType(INT, size=3, is_fixed_size=True)
    self.assertIs(strip_dynamic_array_sizes(fixed), fixed)
    plain = MapType(INT, INT)
    self.assertIs(strip_dynamic_array_sizes(plain), plain)
    widened = strip_dynamic_array_sizes(MapType(INT, sized))
    self.assertIsNone(widened.value_type.size)

  def test_invariant_compatibility_shapes(self):
    """Invariance rejects mismatched type families."""
    void = PrimitiveType("void")
    self.assertFalse(is_invariant_compatible(void, INT))
    self.assertFalse(is_invariant_compatible(INT, ArrayType(INT)))
    self.assertTrue(is_invariant_compatible(ArrayType(NoneType()), STR_ARRAY))
    self.assertFalse(is_invariant_compatible(STR_ARRAY, ArrayType(NoneType())))
    self.assertFalse(is_invariant_compatible(INT, MapType(INT, INT)))
    self.assertTrue(
      is_invariant_compatible(
        MapType(NoneType(), NoneType()), MapType(INT, INT)
      )
    )
    self.assertFalse(
      is_invariant_compatible(MapType(INT, INT), MapType(NoneType(), INT))
    )
    self.assertFalse(is_invariant_compatible(INT, CoroutineType(INT)))
    self.assertFalse(
      is_invariant_compatible(CoroutineType(), CoroutineType(INT))
    )
    self.assertTrue(is_invariant_compatible(CoroutineType(), CoroutineType()))
    self.assertFalse(is_invariant_compatible(RefType(INT), SharedRefType(INT)))

  def test_describe_invariance_mismatch_messages(self):
    """Each mismatch family yields a distinct explanation."""
    fixed = ArrayType(INT, size=2, is_fixed_size=True)
    cases = (
      (fixed, ArrayType(INT), "fixed-size"),
      (ArrayType(INT), STR_ARRAY, "arrays are invariant"),
      (MapType(INT, INT), MapType(INT, STR_ARRAY), "maps are invariant"),
      (INT, OptionalType(INT), "optional bindings"),
      (INT, PrimitiveType("float"), "primitive bindings"),
      (RefType(INT), SharedRefType(INT), "bindings require an exact"),
      (INT, INT, None),
    )
    for src, dst, text in cases:
      message = describe_invariance_mismatch(src, dst)
      if text is None:
        self.assertIsNone(message)
      else:
        self.assertIn(text, message or "")
    trait_msg = describe_invariance_mismatch(
      StructType("Rect"), TraitType("Shape")
    )
    self.assertIn("trait bindings", trait_msg or "")

  def test_enum_and_array_misc(self):
    """Enum and array types compare as expected."""
    self.assertEqual(EnumType("E"), EnumType("E"))


class TestResolverGaps(TypeCheckerTestBase, unittest.TestCase):
  """Exercises type-resolver diagnostics for generics and protos."""

  def _fails(self, code: str, message: str) -> None:
    """Asserts that checking `code` raises an error containing `message`."""
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(message, str(context.exception))

  def test_generic_trait_impl_arity_mismatch(self):
    """`impl Trait<A, B>` against a one-parameter trait is rejected."""
    self._fails(
      """
      trait Cont<T> { func get(): T; }
      struct B { var v: int; }
      impl Cont<int, int> for B { func get(): int { return 1; } }
      """,
      "Generic trait 'Cont' expects 1 type argument(s), got 2.",
    )

  def test_generic_trait_use_arity_mismatch(self):
    """A trait type annotation with too many arguments is rejected."""
    self._fails(
      """
      trait Cont<T> { func get(): T; }
      func f(c: Cont<int, int>) {}
      """,
      "Generic trait 'Cont' expects 1 type argument(s), got 2.",
    )

  def test_generic_struct_use_arity_mismatch(self):
    """A struct type annotation with too many arguments is rejected."""
    self._fails(
      """
      struct Box<T> { var v: T; }
      func f(b: Box<int, int>) {}
      """,
      "Generic struct 'Box' expects 1 type argument(s), got 2.",
    )

  def test_proto_destructor_rejected(self):
    """Protos cannot define destructors."""
    self._fails(
      """
      proto P { var x: int; }
      impl P { func __del__() { } }
      """,
      "Destructor '__del__' cannot be defined on 'proto' 'P'",
    )

  def test_generic_trait_default_method(self):
    """Default methods of generic traits are usable on implementers."""
    self._check(
      """
      trait Cont<T> {
        func get(): T;
        func twice(): T { return self.get(); }
      }
      struct B { var v: int; }
      impl Cont<int> for B { func get(): int { return self.v; } }
      func main(): int { let b = B { v = 2 }; return b.twice(); }
      """
    )

  def test_undefined_module_qualified_type(self):
    """Unknown module-qualified types are reported as undefined."""
    self._fails(
      "func main() { let x: foo.Bar = 1; }",
      "Undefined type 'foo.Bar'",
    )
