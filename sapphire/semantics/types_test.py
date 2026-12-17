"""Unit tests for semantic type representation and invariance helpers."""

import unittest

from sapphire.semantics.symbol_table import SymbolTable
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

INT = PrimitiveType("int")
STR_ARRAY = ArrayType(PrimitiveType("String"))


class TestTypes(unittest.TestCase):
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
      (
        ArrayType(INT),
        STR_ARRAY,
        "arrays must have the exact same element type",
      ),
      (
        MapType(INT, INT),
        MapType(INT, STR_ARRAY),
        "maps must have the exact same key and value types",
      ),
      (INT, OptionalType(INT), "optional bindings"),
      (INT, PrimitiveType("float"), "primitive bindings"),
      (RefType(INT), SharedRefType(INT), "bindings must match the exact type"),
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


if __name__ == "__main__":
  unittest.main()
