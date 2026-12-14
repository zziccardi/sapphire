"""Unit tests for Sapphire type system and symbol table in symbol_table.py.

This module verifies type compatibility rules, lexical scope resolution,
shadowing, and error handling for the Sapphire symbol table.
"""

import unittest

from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  EnumType,
  FunctionType,
  NoneType,
  OptionalType,
  PrimitiveType,
  StringType,
  StructType,
  SymbolTable,
  TraitType,
  Type,
  VariableSymbol,
)


class TestSymbolTable(unittest.TestCase):
  """Unit tests for the SymbolTable and Sapphire Type System."""

  def setUp(self):
    self.sym_tab = SymbolTable()
    self.int_type = PrimitiveType("int")
    self.float_type = PrimitiveType("float")
    self.string_type = StringType()
    self.bool_type = PrimitiveType("bool")

  def test_primitive_type_equality(self):
    """Verifies that primitive types equal only their identical type counterparts."""
    self.assertEqual(self.int_type, PrimitiveType("int"))
    self.assertNotEqual(self.int_type, self.float_type)
    self.assertNotEqual(self.int_type, self.string_type)

  def test_type_compatibility_primitives(self):
    """Verifies assignment compatibility of primitive types."""
    # int is compatible with float
    self.assertTrue(self.int_type.is_compatible(self.float_type))
    # float is NOT compatible with int
    self.assertFalse(self.float_type.is_compatible(self.int_type))
    # int is not compatible with string
    self.assertFalse(self.int_type.is_compatible(self.string_type))

  def test_optional_compatibility(self):
    """Verifies assignment compatibility rules regarding optional types (null safety)."""
    opt_int = OptionalType(self.int_type)
    opt_float = OptionalType(self.float_type)

    # T is compatible with T?
    self.assertTrue(self.int_type.is_compatible(opt_int))
    # T? is NOT compatible with T
    self.assertFalse(opt_int.is_compatible(self.int_type))

    # none is compatible with any optional T?
    self.assertTrue(NoneType().is_compatible(opt_int))
    self.assertTrue(NoneType().is_compatible(opt_float))
    # none is NOT compatible with non-optionals
    self.assertFalse(NoneType().is_compatible(self.int_type))

    # Compatible primitives inside optionals (int -> float?)
    self.assertTrue(self.int_type.is_compatible(opt_float))

  def test_array_compatibility(self):
    """Verifies assignment compatibility of array types."""
    arr_int = ArrayType(self.int_type)
    arr_float = ArrayType(self.float_type)
    arr_int_size = ArrayType(self.int_type, size=3)

    self.assertEqual(arr_int, ArrayType(self.int_type))
    self.assertNotEqual(arr_int, arr_float)
    self.assertEqual(arr_int_size, ArrayType(self.int_type, size=3))
    self.assertNotEqual(arr_int, arr_int_size)
    self.assertTrue(arr_int_size.is_compatible(arr_int))
    self.assertFalse(arr_int.is_compatible(arr_int_size))
    self.assertTrue(arr_int.is_compatible(OptionalType(arr_int)))
    self.assertFalse(arr_int.is_compatible(self.int_type))

  def test_lexical_scoping(self):
    """Verifies that nested scopes resolve identifiers and support shadowing."""
    # Define in global scope
    var_a = VariableSymbol("a", self.int_type, is_mutable=False)
    self.sym_tab.define("a", var_a)

    self.assertEqual(self.sym_tab.lookup("a"), var_a)

    # Enter nested scope
    self.sym_tab.enter_scope()
    self.assertEqual(self.sym_tab.lookup("a"), var_a)  # Resolves to parent scope

    # Shadow 'a' in nested scope
    var_a_shadowed = VariableSymbol("a", self.string_type, is_mutable=True)
    self.sym_tab.define("a", var_a_shadowed)
    self.assertEqual(self.sym_tab.lookup("a"), var_a_shadowed)  # Resolves to current scope

    # Exit nested scope
    self.sym_tab.exit_scope()
    self.assertEqual(self.sym_tab.lookup("a"), var_a)  # Restored to original

  def test_exit_global_scope_fails(self):
    """Verifies that exiting the global scope raises a RuntimeError."""
    with self.assertRaises(RuntimeError):
      self.sym_tab.exit_scope()

  def test_type_formatting_and_non_comparisons(self):
    """Verifies repr strings and comparing types/symbols with incompatible classes or objects."""
    # Lookup non-existent
    self.assertIsNone(self.sym_tab.lookup("non-existent-symbol"))
    self.assertIsNone(self.sym_tab.lookup_type("NonExistentType"))

    # PrimitiveType non-equality with other classes
    self.assertFalse(self.int_type == 42)
    self.assertFalse(self.int_type == PrimitiveType("float"))

    # Type __eq__ fallback
    self.assertFalse(Type() == "not-a-type")

    # OptionalType repr and non-equality
    opt_int = OptionalType(self.int_type)
    self.assertEqual(repr(opt_int), "int?")
    self.assertFalse(opt_int == self.int_type)
    self.assertTrue(opt_int == OptionalType(self.int_type))

    # FunctionType non-equality
    func_type = FunctionType([self.int_type], self.float_type)
    self.assertFalse(func_type == self.int_type)

    # FunctionType repr with var parameter
    func_type_var = FunctionType([self.int_type], self.float_type, [True])
    self.assertEqual(repr(func_type_var), "(var int) -> float")

    # StructType __eq__ and __repr__
    st1 = StructType("A")
    st2 = StructType("B")
    self.assertFalse(st1 == st2)
    self.assertFalse(st1 == self.int_type)
    self.assertEqual(repr(st1), "A")

    # TraitType __eq__ and __repr__
    tr1 = TraitType("T1")
    tr2 = TraitType("T2")
    self.assertFalse(tr1 == tr2)
    self.assertFalse(tr1 == self.int_type)
    self.assertEqual(repr(tr1), "trait T1")

    # NoneType repr
    self.assertEqual(repr(NoneType()), "none")

    # ArrayType repr and non-equality
    arr = ArrayType(self.int_type)
    self.assertEqual(repr(arr), "[int]")
    arr_sized = ArrayType(self.int_type, size=5)
    self.assertEqual(repr(arr_sized), "[int; 5]")
    self.assertFalse(arr == self.int_type)

    # EnumType __eq__, __repr__, and compatibility
    e1 = EnumType("Color", {"Red": 0})
    e2 = EnumType("Status", {"Ok": 200})
    self.assertEqual(e1, EnumType("Color"))
    self.assertFalse(e1 == e2)
    self.assertFalse(e1 == "not an EnumType")
    self.assertEqual(e1.value_type, "int")
    e_str = EnumType("Mode", {"Fill": "fill"})
    self.assertEqual(e_str.value_type, "String")
    self.assertFalse(self.int_type.is_compatible(e1))
    self.assertFalse(e1.is_compatible(self.int_type))
    self.assertTrue(e1.is_compatible(e1))

  def test_multi_return_type_methods(self):
    """Verifies MultiReturnType repr, equality, and FunctionType.return_types property."""
    from sapphire.semantics.symbol_table import (
      FunctionType,
      MultiReturnType,
      PrimitiveType,
    )


    m1 = MultiReturnType([PrimitiveType("float"), PrimitiveType("float")])
    m2 = MultiReturnType([PrimitiveType("float"), PrimitiveType("float")])
    self.assertEqual(m1, m2)
    self.assertFalse(m1 == "not a MultiReturnType")
    self.assertEqual(repr(m1), "(float, float)")

    fn_multi = FunctionType([], [PrimitiveType("int"), PrimitiveType("float")])
    self.assertEqual(fn_multi.return_types, [PrimitiveType("int"), PrimitiveType("float")])

    fn_single = FunctionType([], PrimitiveType("int"))
    self.assertEqual(fn_single.return_types, [PrimitiveType("int")])

    fn_void = FunctionType([], PrimitiveType("none"))
    self.assertEqual(fn_void.return_types, [])

    fn_empty_list = FunctionType([], [])
    self.assertEqual(fn_empty_list.return_types, [])

  def test_module_symbol_and_type(self):
    """Verifies ModuleType repr and ModuleSymbol lookup_export."""
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      ModuleType,
      PrimitiveType,
      VariableSymbol,
    )


    mod_t = ModuleType("lib.love2d.enums")
    self.assertEqual(repr(mod_t), "module(lib.love2d.enums)")

    sym_x = VariableSymbol("x", PrimitiveType("int"), is_mutable=False)
    mod_sym = ModuleSymbol("enums", "lib.love2d.enums", exports={"x": sym_x})
    self.assertEqual(mod_sym.lookup_export("x"), sym_x)
    self.assertIsNone(mod_sym.lookup_export("y"))

  def test_lookup_type_dotted_wrapped_symbol(self):
    """Verifies that lookup_type unwraps exp.symbol_type when exported item is a StructSymbol."""
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      StructSymbol,
      StructType,
      SymbolTable,
    )
    st = SymbolTable()
    s_type = StructType("Entity")
    s_sym = StructSymbol("Entity", s_type)
    mod_sym = ModuleSymbol("entity", "game.entities.entity", exports={"Entity": s_sym})
    st.define("entity", mod_sym)
    resolved = st.lookup_type("entity.Entity")
    self.assertEqual(resolved, s_type)

  def test_map_type_methods(self):
    """Verifies MapType __eq__, __repr__, and is_compatible methods."""
    from sapphire.semantics.symbol_table import (
      ArrayType,
      MapType,
      NoneType,
      OptionalType,
      PrimitiveType,
      StringType,
    )


    m1 = MapType(StringType(), PrimitiveType("int"))
    m2 = MapType(StringType(), PrimitiveType("int"))
    m3 = MapType(PrimitiveType("int"), PrimitiveType("int"))
    m_none = MapType(NoneType(), NoneType())

    self.assertEqual(m1, m2)
    self.assertNotEqual(m1, m3)
    self.assertFalse(m1 == "not a MapType")
    self.assertEqual(repr(m1), "[String: int]")

    self.assertTrue(m1.is_compatible(m2))
    self.assertFalse(m1.is_compatible(m_none))
    self.assertTrue(m_none.is_compatible(m1))
    self.assertTrue(m1.is_compatible(OptionalType(m2)))
    self.assertFalse(m1.is_compatible(PrimitiveType("int")))

    arr_int = ArrayType(PrimitiveType("int"))
    arr_none = ArrayType(NoneType())
    self.assertFalse(arr_int.is_compatible(arr_none))
    self.assertTrue(arr_none.is_compatible(arr_int))

  def test_struct_implements_trait(self):
    """Verifies StructType.implements_trait explicit nominal and inherited trait checks."""
    from sapphire.semantics.symbol_table import (
      FunctionType,
      PrimitiveType,
      StructType,
      SymbolTable,
      TraitType,
    )

    st = StructType("MyStruct")
    tr = TraitType("MyTrait")
    tr.methods["foo"] = FunctionType([], PrimitiveType("none"))

    # Initially missing nominal impl -> False
    self.assertFalse(st.implements_trait(tr))

    # Adding method without nominal impl -> still False (no structural fallback)
    st.methods["foo"] = FunctionType([], PrimitiveType("none"))
    self.assertFalse(st.implements_trait(tr))

    # Nominal implementation -> True
    st2 = StructType("OtherStruct")
    st2.implemented_traits.add("MyTrait")
    self.assertTrue(st2.implements_trait(tr))

    # Inherited nominal implementation via parent_names and symbol_table -> True
    sym_tab = SymbolTable()
    sym_tab.define_type("OtherStruct", st2)
    child_st = StructType("ChildStruct", parent_names=["OtherStruct"])
    self.assertTrue(child_st.implements_trait(tr, sym_tab))

    # Empty trait methods without nominal impl -> False
    tr_empty = TraitType("EmptyTrait")
    self.assertFalse(st.implements_trait(tr_empty))

  def test_struct_type_parent_name_and_get_method(self):
    """Verifies StructType parent_name getter/setter and recursive get_method with parent lookup."""
    from sapphire.semantics.symbol_table import (
      FunctionType,
      PrimitiveType,
      StructMethod,
      StructType,
      SymbolTable,
    )


    st1 = StructType("Child", parent_name="Parent1")
    self.assertEqual(st1.parent_name, "Parent1")
    self.assertEqual(st1.parent_names, ["Parent1"])

    st2 = StructType("Child", parent_names="Parent2")
    self.assertEqual(st2.parent_name, "Parent2")

    st3 = StructType("Child")
    self.assertIsNone(st3.parent_name)
    st3.parent_name = "Parent3"
    self.assertEqual(st3.parent_name, "Parent3")
    st3.parent_name = None
    self.assertIsNone(st3.parent_name)

    sym_tab = SymbolTable()
    parent_st = StructType("Parent")
    method_sig = FunctionType([], PrimitiveType("none"))
    parent_st.methods["parent_func"] = StructMethod("parent_func", method_sig, None)
    sym_tab.define_type("Parent", parent_st)

    child_st = StructType("Child", parent_names=["Parent"])
    sym_tab.define_type("Child", child_st)

    resolved = child_st.get_method("parent_func", sym_tab)
    self.assertIsNotNone(resolved)
    self.assertEqual(resolved.name, "parent_func")

  def test_coroutine_type(self):
    """Verifies CoroutineType equality, repr, and compatibility rules."""
    coro_void = CoroutineType()
    coro_void_explicit = CoroutineType(NoneType())
    coro_int = CoroutineType(PrimitiveType("int"))
    coro_float = CoroutineType(PrimitiveType("float"))

    # Repr
    self.assertEqual(repr(coro_void), "Coroutine<void>")
    self.assertEqual(repr(coro_int), "Coroutine<int>")

    # Equality
    self.assertEqual(coro_void, coro_void_explicit)
    self.assertEqual(coro_int, CoroutineType(PrimitiveType("int")))
    self.assertNotEqual(coro_int, coro_float)
    self.assertNotEqual(coro_void, coro_int)
    self.assertFalse(coro_int == "not-a-coroutine")

    # Compatibility
    self.assertTrue(coro_void.is_compatible(coro_void_explicit))
    self.assertFalse(coro_void.is_compatible(coro_int))
    self.assertFalse(coro_int.is_compatible(coro_void))
    self.assertTrue(coro_int.is_compatible(coro_float))
    self.assertFalse(coro_float.is_compatible(coro_int))
    self.assertTrue(coro_int.is_compatible(OptionalType(coro_int)))
    self.assertFalse(coro_int.is_compatible(PrimitiveType("int")))

  def test_smart_ref_and_generic_types(self):
    """Verifies RefType, SharedRefType, WeakRefType, GenericTypeParameter, and StructField methods."""
    from sapphire.semantics.symbol_table import (
      GenericTypeParameter,
      RefType,
      SharedRefType,
      StructField,
      WeakRefType,
    )

    ref_int = RefType(self.int_type)
    ref_float = RefType(self.float_type)
    self.assertEqual(ref_int, RefType(self.int_type))
    self.assertNotEqual(ref_int, ref_float)
    self.assertFalse(ref_int == "not-a-ref")
    self.assertEqual(repr(ref_int), "Ref<int>")
    self.assertTrue(ref_int.is_compatible(OptionalType(ref_int)))
    self.assertFalse(ref_int.is_compatible(self.int_type))

    sref_int = SharedRefType(self.int_type)
    sref_float = SharedRefType(self.float_type)
    self.assertEqual(sref_int, SharedRefType(self.int_type))
    self.assertNotEqual(sref_int, sref_float)
    self.assertFalse(sref_int == "not-a-shared-ref")
    self.assertEqual(repr(sref_int), "SharedRef<int>")
    self.assertTrue(sref_int.is_compatible(sref_float))
    self.assertTrue(sref_int.is_compatible(OptionalType(sref_int)))
    self.assertFalse(sref_int.is_compatible(self.int_type))

    wref_int = WeakRefType(self.int_type)
    wref_float = WeakRefType(self.float_type)
    self.assertEqual(wref_int, WeakRefType(self.int_type))
    self.assertNotEqual(wref_int, wref_float)
    self.assertFalse(wref_int == "not-a-weak-ref")
    self.assertEqual(repr(wref_int), "WeakRef<int>")
    self.assertTrue(wref_int.is_compatible(wref_float))
    self.assertTrue(wref_int.is_compatible(OptionalType(wref_int)))
    self.assertFalse(wref_int.is_compatible(self.int_type))

    gtp = GenericTypeParameter("T")
    self.assertEqual(gtp, GenericTypeParameter("T"))
    self.assertFalse(gtp == "T")
    self.assertEqual(repr(gtp), "T")

    sf = StructField("hp", self.int_type, is_mutable=True)
    self.assertEqual(sf.field_type, self.int_type)

    # NoneType and PrimitiveType("none") equality and compatibility
    self.assertTrue(PrimitiveType("none") == NoneType())
    self.assertTrue(NoneType() == PrimitiveType("none"))
    self.assertTrue(NoneType().is_compatible(NoneType()))
    self.assertTrue(NoneType().is_compatible(PrimitiveType("none")))

    # FunctionType compatibility mismatches
    fn1 = FunctionType([self.int_type], self.int_type)
    fn2 = FunctionType([self.int_type, self.int_type], self.int_type)
    fn3 = FunctionType([self.string_type], self.int_type)
    self.assertFalse(fn1.is_compatible(self.int_type))
    self.assertFalse(fn1.is_compatible(fn2))
    self.assertFalse(fn1.is_compatible(fn3))

  def test_symbols_and_types_reject_undeclared_attributes(self):
    """Verifies __slots__ prevents dynamic monkey-patching on Symbols/Types."""
    sym = VariableSymbol("x", self.int_type, is_mutable=False)
    with self.assertRaises(AttributeError):
      sym.undeclared_attr = 1  # type: ignore[attr-defined]
    st = StructType("Hero")
    with self.assertRaises(AttributeError):
      st.undeclared_attr = 2  # type: ignore[attr-defined]

  def test_void_type_separation_and_collection_wildcards(self):
    """Verifies VoidType is distinct from NoneType and collections never widen to void/none (SEM-2)."""
    from sapphire.semantics.symbol_table import (
      NONE_TYPE,
      VOID_TYPE,
      ErrorType,
      MapType,
      VoidType,
      is_void_or_none_return,
      is_void_type,
    )

    sym_tab = SymbolTable()
    void_t = sym_tab.lookup_type("void")
    none_t = sym_tab.lookup_type("none")
    self.assertIsInstance(void_t, VoidType)
    self.assertIsInstance(none_t, NoneType)
    self.assertNotEqual(void_t, none_t)
    self.assertEqual(void_t, VOID_TYPE)
    self.assertEqual(none_t, NONE_TYPE)
    self.assertTrue(is_void_type(void_t))
    self.assertTrue(is_void_type(PrimitiveType("void")))
    self.assertFalse(is_void_type(none_t))
    self.assertTrue(is_void_or_none_return(void_t))
    self.assertTrue(is_void_or_none_return(none_t))

    # void cannot coerce to/from none or optional types
    self.assertFalse(VOID_TYPE.is_compatible(NONE_TYPE))
    self.assertFalse(NONE_TYPE.is_compatible(VOID_TYPE))
    self.assertFalse(VOID_TYPE.is_compatible(OptionalType(self.int_type)))
    self.assertFalse(VOID_TYPE.is_compatible(OptionalType(VOID_TYPE)))
    self.assertTrue(VOID_TYPE.is_compatible(VOID_TYPE))
    self.assertTrue(VOID_TYPE.is_compatible(ErrorType()))

    # [int] -> [void] -> [String] transmutation is blocked
    arr_int = ArrayType(self.int_type)
    arr_void = ArrayType(VOID_TYPE)
    arr_str = ArrayType(self.string_type)
    arr_empty = ArrayType(NONE_TYPE)
    self.assertFalse(arr_int.is_compatible(arr_void))
    self.assertFalse(arr_void.is_compatible(arr_str))
    self.assertFalse(arr_empty.is_compatible(arr_void))
    self.assertTrue(arr_empty.is_compatible(arr_str))
    self.assertFalse(arr_int.is_compatible(arr_empty))

    # [String: int] -> [void: void] -> [String: String] transmutation is blocked
    map_si = MapType(self.string_type, self.int_type)
    map_vv = MapType(VOID_TYPE, VOID_TYPE)
    map_ss = MapType(self.string_type, self.string_type)
    map_empty = MapType(NONE_TYPE, NONE_TYPE)
    self.assertFalse(map_si.is_compatible(map_vv))
    self.assertFalse(map_vv.is_compatible(map_ss))
    self.assertFalse(map_empty.is_compatible(map_vv))
    self.assertTrue(map_empty.is_compatible(map_ss))
    self.assertFalse(map_si.is_compatible(map_empty))

    # Coroutine<void> normalizes VoidType to void coroutine
    coro_v = CoroutineType(VOID_TYPE)
    self.assertEqual(repr(coro_v), "Coroutine<void>")
    self.assertEqual(coro_v, CoroutineType())

    # void-returning functions remain compatible with omitted-return functions
    fn_void = FunctionType([], VOID_TYPE)
    fn_none = FunctionType([], PrimitiveType("none"))
    self.assertEqual(fn_void, fn_none)
    self.assertTrue(fn_void.is_compatible(fn_none))
    self.assertEqual(fn_void.return_types, [])

  def test_invariance_helpers(self):
    """Verifies is_invariant_compatible and describe_invariance_mismatch (SEM-14)."""
    from sapphire.semantics.symbol_table import (
      MapType,
      RefType,
      TraitType,
      describe_invariance_mismatch,
      is_invariant_compatible,
    )

    animal = TraitType("Animal")
    dog = StructType("Dog")
    dog.add_implemented_trait(animal)

    # Covariant array/map aliasing rejected
    self.assertFalse(
      is_invariant_compatible(ArrayType(dog), ArrayType(animal))
    )
    self.assertIsNotNone(
      describe_invariance_mismatch(ArrayType(dog), ArrayType(animal))
    )
    self.assertFalse(
      is_invariant_compatible(
        ArrayType(self.int_type), ArrayType(OptionalType(self.int_type))
      )
    )
    self.assertFalse(
      is_invariant_compatible(
        ArrayType(ArrayType(dog)), ArrayType(ArrayType(animal))
      )
    )
    self.assertFalse(
      is_invariant_compatible(
        MapType(self.string_type, dog), MapType(self.string_type, animal)
      )
    )
    # Fixed-to-dynamic array widening rejected
    self.assertFalse(
      is_invariant_compatible(
        ArrayType(dog, size=1, is_fixed_size=True),
        ArrayType(dog, is_fixed_size=False),
      )
    )
    # Dynamic array with literal inferred size matches unsized dynamic array
    self.assertTrue(
      is_invariant_compatible(
        ArrayType(self.int_type, size=3, is_fixed_size=False),
        ArrayType(self.int_type, size=None, is_fixed_size=False),
      )
    )
    # Optional, Trait, Primitive, and Ref invariance
    self.assertFalse(
      is_invariant_compatible(self.int_type, OptionalType(self.int_type))
    )
    self.assertFalse(is_invariant_compatible(dog, animal))
    self.assertFalse(is_invariant_compatible(self.int_type, self.float_type))
    self.assertFalse(is_invariant_compatible(RefType(dog), RefType(animal)))
    self.assertTrue(is_invariant_compatible(animal, animal))
    self.assertTrue(
      is_invariant_compatible(
        OptionalType(self.int_type), OptionalType(self.int_type)
      )
    )
    self.assertIsNone(
      describe_invariance_mismatch(self.int_type, self.int_type)
    )

  def test_function_var_param_and_generic_param_soundness(self):
    """Verifies FunctionType var-param invariance & GenericTypeParameter identity (SEM-15)."""
    from sapphire.semantics.symbol_table import (
      VOID_TYPE,
      ErrorType,
      GenericTypeParameter,
    )

    take_int = FunctionType(
      [self.int_type], VOID_TYPE, param_mutabilities=[True]
    )
    take_opt = FunctionType(
      [OptionalType(self.int_type)], VOID_TYPE, param_mutabilities=[True]
    )
    # var parameters are invariant: neither direction is compatible
    self.assertFalse(take_opt.is_compatible(take_int))
    self.assertFalse(take_int.is_compatible(take_opt))
    self.assertTrue(take_int.is_compatible(take_int))

    # Read-only parameters remain contravariant
    read_int = FunctionType(
      [self.int_type], VOID_TYPE, param_mutabilities=[False]
    )
    read_opt = FunctionType(
      [OptionalType(self.int_type)], VOID_TYPE, param_mutabilities=[False]
    )
    self.assertTrue(read_opt.is_compatible(read_int))
    self.assertFalse(read_int.is_compatible(read_opt))

    # Distinct generic type parameters T and U are not compatible
    t_param = GenericTypeParameter("T")
    u_param = GenericTypeParameter("U")
    self.assertTrue(t_param.is_compatible(GenericTypeParameter("T")))
    self.assertTrue(t_param.is_compatible(OptionalType(t_param)))
    self.assertFalse(t_param.is_compatible(u_param))
    self.assertFalse(t_param.is_compatible(OptionalType(u_param)))
    self.assertTrue(t_param.is_compatible(ErrorType()))

  def test_struct_method_ast_decl_populated(self):
    """Phase 2: StructMethod.ast_decl is populated for impl, default trait, and generic methods."""
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast import FuncDeclNode, TraitMemberNode
    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.type_checker import TypeChecker

    code = """
    trait Greet {
      func greet(): int { return 1; }
    }
    struct Plain { var x: int = 0; }
    impl Plain {
      func inc(): int { return self.x + 1; }
    }
    impl Greet for Plain {}

    struct Box<T> { var v: T; }
    impl<T> Box<T> {
      func get(): T { return self.v; }
    }
    impl<T> Greet for Box<T> {}

    func main(): int {
      let b = Box<int> { v = 7 };
      return b.get() + b.greet();
    }
    """
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    ast = ASTBuilder().visit(parser.program())
    checker = TypeChecker()
    checker.check(ast)
    self.assertEqual(checker.errors, [])

    plain = checker.symbol_table.lookup_type("Plain")
    self.assertIsInstance(plain, StructType)
    assert isinstance(plain, StructType)
    self.assertIsInstance(plain.methods["inc"].ast_decl, FuncDeclNode)
    self.assertIsInstance(plain.methods["greet"].ast_decl, TraitMemberNode)

    mono_box = checker.symbol_table.lookup_type("Box__int")
    self.assertIsInstance(mono_box, StructType)
    assert isinstance(mono_box, StructType)
    self.assertIsInstance(mono_box.methods["get"].ast_decl, FuncDeclNode)
    self.assertIsInstance(mono_box.methods["greet"].ast_decl, TraitMemberNode)


if __name__ == "__main__":
  unittest.main()


