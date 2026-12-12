"""Unit tests for GenericsChecker in src/semantics/generics_checker.py."""

import unittest

from sapphire.parser.ast import BasicTypeNode
from sapphire.semantics.generics_checker import GenericsChecker
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  EnumType,
  FunctionType,
  MapType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StructType,
  TraitType,
  WeakRefType,
)
from sapphire.semantics.type_checker import SemanticError


class TestGenericsChecker(unittest.TestCase):
  """Unit tests for generic AST substitution and type mangling."""

  def test_substitute_ast_basic_type(self):
    node = BasicTypeNode("T")
    mapping = {"T": BasicTypeNode("int")}
    res = GenericsChecker.substitute_ast(node, mapping)
    self.assertEqual(res.name, "int")

  def test_substitute_ast_nested_type_args(self):
    node = BasicTypeNode("Vector", type_args=[BasicTypeNode("T")])
    mapping = {"T": BasicTypeNode("float")}
    res = GenericsChecker.substitute_ast(node, mapping)
    self.assertEqual(res.name, "Vector")
    self.assertEqual(res.type_args[0].name, "float")

  def test_mangle_type_name(self):
    opt_type = OptionalType(PrimitiveType("int"))
    self.assertEqual(GenericsChecker.mangle_type_name(opt_type), "Opt_int")

    arr_type = ArrayType(PrimitiveType("float"))
    self.assertEqual(GenericsChecker.mangle_type_name(arr_type), "Arr_float")

    map_type = MapType(PrimitiveType("String"), PrimitiveType("bool"))
    self.assertEqual(GenericsChecker.mangle_type_name(map_type), "Map_String_bool")

    fn_type = FunctionType([PrimitiveType("int")], PrimitiveType("void"))
    self.assertEqual(GenericsChecker.mangle_type_name(fn_type), "Fn_int_to_void")

  def test_substitute_ast_none_and_non_ast(self):
    self.assertIsNone(GenericsChecker.substitute_ast(None, {}))
    self.assertEqual(GenericsChecker.substitute_ast("literal_string", {}), "literal_string")

  def test_mangle_fixed_array_includes_size(self):
    fixed2 = ArrayType(PrimitiveType("int"), size=2, is_fixed_size=True)
    fixed3 = ArrayType(PrimitiveType("int"), size=3, is_fixed_size=True)
    dyn = ArrayType(PrimitiveType("int"), is_fixed_size=False)
    self.assertEqual(GenericsChecker.mangle_type_name(fixed2), "FixedArr_2_int")
    self.assertEqual(GenericsChecker.mangle_type_name(fixed3), "FixedArr_3_int")
    self.assertEqual(GenericsChecker.mangle_type_name(dyn), "Arr_int")

  def _check_code(self, code: str):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.type_checker import TypeChecker

    stream = CommonTokenStream(SapphireLexer(InputStream(code)))
    parser = SapphireParser(stream)
    tree = parser.program()
    self.assertEqual(parser.getNumberOfSyntaxErrors(), 0)
    ast = ASTBuilder().visit(tree)
    checker = TypeChecker()
    checker.check(ast)
    return checker

  def test_phase4_generic_monomorphization_and_inference(self):
    from sapphire.common.errors import SemanticError

    # 1. Generic struct implementing trait + impl block with renamed param U
    self._check_code("""
    trait Showable {
      func show(): String;
    }
    struct Box<T> {
      var val: T;
    }
    impl Box<U> {
      func get(): U { return self.val; }
    }
    impl Showable for Box<T> {
      func show(): String { return "box"; }
    }
    func print_it(s: Showable): String { return s.show(); }
    func main() {
      let b = Box<int> { val = 42 };
      let v: int = b.get();
      let s: String = print_it(b);
    }
    """)

    # 2. Compound generic function inference ([T], T?) + move arg without double-move
    self._check_code("""
    func first_elem<T>(arr: [T]): T {
      return arr[0];
    }
    func consume<T>(x: T) {}
    func main() {
      let n: int = first_elem([1, 2, 3]);
      let r = Ref(10);
      consume(move r);
    }
    """)

    # 3. Uninferrable generic type param reports error instead of defaulting to int
    with self.assertRaises(SemanticError) as ctx:
      self._check_code("""
      func make_none<T>(): T? { return none; }
      func main() { let x = make_none(); }
      """)
    self.assertIn("Cannot infer generic type parameter 'T'", str(ctx.exception))

    # 4. Recursive generic instantiation hits depth guard instead of RecursionError
    with self.assertRaises(SemanticError) as ctx:
      self._check_code("""
      struct Wrap<T> { var inner: T; }
      func boom<T>(x: T) {
        let w = Wrap<T> { inner = x };
        boom<Wrap<T>>(w);
      }
      func main() { boom<int>(1); }
      """)
    self.assertIn("Maximum generic monomorphization recursion depth", str(ctx.exception))

    # 5. Generic type-arg arity mismatch
    with self.assertRaises(SemanticError) as ctx:
      self._check_code("""
      struct Pair<A, B> { var a: A; var b: B; }
      func main() { let p = Pair<int> { a = 1, b = 2 }; }
      """)
    self.assertIn("expects 2 type argument(s), got 1", str(ctx.exception))

    # 6. Concrete struct with typo trait type arg is NOT silently skipped
    with self.assertRaises(SemanticError) as ctx:
      self._check_code("""
      trait Producer<T> { func produce(): T; }
      struct Concrete { var x: int; }
      impl Producer<TypoType> for Concrete {
        func produce(): int { return self.x; }
      }
      """)
    self.assertIn("Undefined type 'TypoType'", str(ctx.exception))

    # 7. Calling generic function inside a loop/freeze does not leak caller scope
    self._check_code("""
    func id<T>(x: T): T { return x; }
    func main() {
      var arr = [1, 2, 3];
      for x in arr {
        let y: int = id(x);
      }
    }
    """)

  def test_generic_struct_static_fields_inheritance_and_default_traits(self):
    with self.assertRaises(SemanticError):
      self._check_code("""
      struct Box<T> { static var BAD: int = 42; let val: T; }
      func main() { let _ = Box<int> { val = 1 }; }
      """)

    self._check_code("""
    struct Base { let x: int = 1; }
    struct Child<T> : Base { let v: T; }
    func main() {
      let c = Child<int> { x = 2, v = 3 };
      let _ = c.x;
    }
    """)

    self._check_code("""
    trait Greet {
      func name(): String;
      func hello(): String { return self.name(); }
    }
    struct Box<T> { let v: T; }
    impl Greet for Box<T> {
      func name(): String { return "box"; }
    }
    func main() {
      let b = Box<int> { v = 1 };
      let _: String = b.hello();
    }
    """)

  def test_generic_function_inference_with_trait_type(self):
    self._check_code("""
    trait Speak { func say(): int; }
    func id<T>(x: T): T { return copy x; }
    func take(s: Speak) { let _ = id(s); }
    """)

  def test_dynamic_array_reverse_map_sort_preserves_dynamic_mutability(self):
    self._check_code("""
    func main() {
      var a = [1, 2, 3];
      var b = a.reverse();
      b.push(4);
      var c = a.map(x -> x + 1);
      c.push(5);
      var d = a.sort();
      d.push(6);
    }
    """)

  def test_compound_assignment_rejects_non_numeric_and_forward_refs_work(self):
    with self.assertRaises(SemanticError):
      self._check_code("""
      func main() {
        var b = true;
        b += false;
      }
      """)

    self._check_code("""
    func foo(s: MyStruct): int { return s.x; }
    struct MyStruct { let x: int = 1; }
    """)

    with self.assertRaises(SemanticError):
      self._check_code("""
      trait Factory { static func make(): int; }
      struct S {}
      impl S { func make(): int { return 1; } }
      impl Factory for S {}
      """)

  def test_generic_struct_special_methods_and_static_fields(self):
    # Valid static let on generic struct
    self._check_code("""
    struct Counter<T> {
      static let ZERO: int = 0;
      let val: T;
    }
    func main() {
      let c = Counter<int> { val = 1 };
      let _ = c.val;
    }
    """)

    # Static field without initializer on generic struct
    with self.assertRaises(SemanticError):
      self._check_code("""
      struct Bad<T> {
        static let X: int;
        let v: T;
      }
      func main() { let _ = Bad<int> { v = 1 }; }
      """)

    # Undefined trait impl on generic struct
    with self.assertRaises(SemanticError):
      self._check_code("""
      struct Box<T> { let v: T; }
      impl MissingTrait for Box<T> {}
      func main() { let _ = Box<int> { v = 1 }; }
      """)

    # Arena-backed generic struct implementing non-@arena_safe trait
    with self.assertRaises(SemanticError):
      self._check_code("""
      proto Node { var x: int = 0; }
      trait Renderable { func draw(); }
      struct Holder<T> { var item: T; }
      impl Renderable for Holder<T> { func draw() {} }
      func main() {
        let a = Arena();
        let n = a.alloc(Node { x = 1 });
        let _ = Holder<Node> { item = n };
      }
      """)

    # Invalid __del__, __init__, __copy__, and duplicate method on generic struct
    bad_specials = [
      """
      struct B<T> { let v: T; }
      impl B<T> {
        static func __del__() {}
      }
      func main() { let _ = B<int> { v = 1 }; }
      """,
      """
      struct B<T> { let v: T; }
      impl B<T> {
        func __del__(x: int): int { return x; }
      }
      func main() { let _ = B<int> { v = 1 }; }
      """,
      """
      struct B<T> { let v: T; }
      impl B<T> {
        static func __init__(): int { return 1; }
      }
      func main() { let _ = B<int> { v = 1 }; }
      """,
      """
      struct B<T> { let v: T; }
      impl B<T> {
        static func __copy__(x: int): int { return x; }
      }
      func main() { let _ = B<int> { v = 1 }; }
      """,
      """
      struct B<T> { let v: T; }
      impl B<T> {
        var func __copy__(): int { return 1; }
      }
      func main() { let _ = B<int> { v = 1 }; }
      """,
      """
      struct B<T> { let v: T; }
      impl B<T> {
        func dup(): int { return 1; }
        func dup(): int { return 2; }
      }
      func main() { let _ = B<int> { v = 1 }; }
      """,
    ]
    for src in bad_specials:
      with self.assertRaises(SemanticError):
        self._check_code(src)

  def test_generic_instantiation_notes_and_error_type_cascade_suppression(self):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.type_checker import TypeChecker

    def _collect(code: str) -> TypeChecker:
      stream = CommonTokenStream(SapphireLexer(InputStream(code)))
      parser = SapphireParser(stream)
      tree = parser.program()
      self.assertEqual(parser.getNumberOfSyntaxErrors(), 0)
      ast = ASTBuilder().visit(tree)
      checker = TypeChecker(source_file_path="gen.sp", source_content=code)
      try:
        checker.check(ast)
      except SemanticError:
        pass
      return checker

    # 1. Generic function instantiation error attaches call-site Note and no cascading return error.
    c1 = _collect("""
struct Empty {}
func doubled<T>(x: T): T {
  return x + x;
}
func main() {
  let e = Empty {};
  let _ = doubled(e);
}
""")
    self.assertEqual(len(c1.diagnostics), 1)
    d1 = c1.diagnostics[0]
    self.assertIn("got 'Empty' and 'Empty'", d1.message)
    self.assertTrue(
      any("while instantiating 'doubled<Empty>'" in r.message and r.line == 8 for r in d1.related),
      d1.related,
    )

    # 2. Generic struct method instantiation attaches struct instantiation Note.
    c2 = _collect("""
struct Empty {}
struct Box<T> { var val: T; }
impl Box<T> {
  func doubled(): T {
    return self.val + self.val;
  }
}
func main() {
  let b = Box<Empty> { val = Empty {} };
  let _ = b.doubled();
}
""")
    self.assertEqual(len(c2.diagnostics), 1)
    d2 = c2.diagnostics[0]
    self.assertIn("got 'Empty' and 'Empty'", d2.message)
    self.assertTrue(
      any("while instantiating 'Box<Empty>'" in r.message and r.line == 10 for r in d2.related),
      d2.related,
    )

  def _check_file(self, path: str):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.type_checker import TypeChecker

    with open(path, encoding="utf-8") as f:
      code = f.read()
    stream = CommonTokenStream(SapphireLexer(InputStream(code)))
    parser = SapphireParser(stream)
    tree = parser.program()
    self.assertEqual(parser.getNumberOfSyntaxErrors(), 0)
    ast = ASTBuilder().visit(tree)
    checker = TypeChecker(source_file_path=path, source_content=code)
    checker.check(ast)
    return checker

  def test_sem22_cross_module_generic_function_private_symbols(self):
    """Verifies cross-module generic functions resolve defining-module private symbols (SEM-22)."""
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
      lib_path = os.path.join(tmpdir, "gen_lib.sp")
      with open(lib_path, "w", encoding="utf-8") as f:
        f.write(
          """
          export { wrap_double }

          let SECRET_MULT: int = 2;

          func secret_helper(): int {
            return 21;
          }

          func wrap_double<T>(x: T): T, int {
            return copy x, secret_helper() * SECRET_MULT;
          }
          """
        )

      lib_b_path = os.path.join(tmpdir, "gen_lib_b.sp")
      with open(lib_b_path, "w", encoding="utf-8") as f:
        f.write(
          """
          export { wrap_double }

          func private_offset(): int {
            return 100;
          }

          func wrap_double<T>(x: T): T, int {
            return x, private_offset();
          }
          """
        )

      main_path = os.path.join(tmpdir, "main.sp")
      with open(main_path, "w", encoding="utf-8") as f:
        f.write(
          """
          import gen_lib;
          import gen_lib_b;

          struct Local {
            var n: int;
          }

          func main() {
            let v1, d1 = gen_lib.wrap_double(10);
            let v2, d2 = gen_lib_b.wrap_double(10);
            let loc, d3 = gen_lib.wrap_double(Local { n = 7 });
            let arr, d4 = gen_lib.wrap_double([Local { n = 8 }]);
            let sum: int = v1 + d1 + v2 + d2 + loc.n + d3 + arr[0].n + d4;
          }
          """
        )

      checker = self._check_file(main_path)
      self.assertEqual(checker.errors, [])
      # Both modules' monomorphized functions were emitted in their own ASTs
      lib_ast, _, _ = checker._imported_module_sessions[
        os.path.abspath(lib_path)
      ]
      lib_b_ast, _, _ = checker._imported_module_sessions[
        os.path.abspath(lib_b_path)
      ]
      self.assertTrue(
        any(
          getattr(d, "name", None) == "wrap_double__int"
          for d in lib_ast.declarations
        )
      )
      self.assertTrue(
        any(
          getattr(d, "name", None) == "wrap_double__int"
          for d in lib_b_ast.declarations
        )
      )

  def test_sem23_cross_module_generic_struct_compound_shadowing_and_mangling(
    self,
  ):
    """Verifies compound local type args, private-type anti-shadowing, and collision-free mangling (SEM-23)."""
    import os
    import tempfile

    from sapphire.semantics.symbol_table import StructType

    # 1. Mangling disambiguates underscore splits and cross-module same-named types
    s_ab = StructType("A_B")
    s_c = StructType("C")
    s_a = StructType("A")
    s_bc = StructType("B_C")
    m1 = GenericsChecker._mangle_generic_name("Pair", [s_ab, s_c])
    m2 = GenericsChecker._mangle_generic_name("Pair", [s_a, s_bc])
    self.assertNotEqual(m1, m2)

    item_a = StructType("Item", defining_module="/tmp/mod_a.sp")
    item_b = StructType("Item", defining_module="/tmp/mod_b.sp")
    self.assertNotEqual(
      GenericsChecker._mangle_generic_name("Box", [item_a]),
      GenericsChecker._mangle_generic_name("Box", [item_b]),
    )
    self.assertNotEqual(
      GenericsChecker.mangle_type_name(ArrayType(item_a)),
      GenericsChecker.mangle_type_name(ArrayType(item_b)),
    )

    # 2. Compound local type args, private-type shadowing, and Box<ma.Item> vs Box<mb.Item>
    with tempfile.TemporaryDirectory() as tmpdir:
      mod_box_path = os.path.join(tmpdir, "mod_box.sp")
      with open(mod_box_path, "w", encoding="utf-8") as f:
        f.write(
          """
          export { Box }

          struct Local {
            var secret: String;
          }

          struct Box<T> {
            var val: T;
          }

          impl Box<T> {
            func unwrap(): T {
              return copy self.val;
            }
          }
          """
        )

      mod_a_path = os.path.join(tmpdir, "mod_a.sp")
      with open(mod_a_path, "w", encoding="utf-8") as f:
        f.write(
          """
          export { Item }
          struct Item { var a_val: int; }
          """
        )

      mod_b_path = os.path.join(tmpdir, "mod_b.sp")
      with open(mod_b_path, "w", encoding="utf-8") as f:
        f.write(
          """
          export { Item }
          struct Item { var b_val: String; }
          """
        )

      main_path = os.path.join(tmpdir, "main.sp")
      with open(main_path, "w", encoding="utf-8") as f:
        f.write(
          """
          import mod_box;
          import mod_a;
          import mod_b;

          struct Local {
            var num: int;
          }

          func main() {
            // Anti-shadowing: caller's Local (num: int), not mod_box's private Local (secret: String)
            let b_local = mod_box.Box<Local> { val = Local { num = 42 } };
            let n1: int = b_local.val.num;

            // Compound local type args: [Local], Local?, [String: Local]
            let b_arr = mod_box.Box<[Local]> { val = [Local { num = 1 }] };
            let n2: int = b_arr.val[0].num;
            let b_opt = mod_box.Box<Local?> { val = Local { num = 2 } };
            let b_map = mod_box.Box<[String: Local]> { val = {"k": Local { num = 3 }} };

            // Same-named structs from different modules do not collide
            let ba = mod_box.Box<mod_a.Item> { val = mod_a.Item { a_val = 9 } };
            let bb = mod_box.Box<mod_b.Item> { val = mod_b.Item { b_val = "ok" } };
            let av: int = ba.val.a_val;
            let bv: String = bb.val.b_val;
          }
          """
        )

      checker = self._check_file(main_path)
      self.assertEqual(checker.errors, [])


class TestCanonicalTypeKeysAndMangling(unittest.TestCase):
  """Covers canonical key and mangled-name generation for every type kind."""

  def setUp(self):
    self.int_t = PrimitiveType("int")
    self.str_t = PrimitiveType("String")

  def test_canonical_keys_for_reference_and_coroutine_types(self):
    key = GenericsChecker._canonical_type_key
    self.assertNotEqual(key(RefType(self.int_t)), key(SharedRefType(self.int_t)))
    self.assertNotEqual(key(WeakRefType(self.int_t)), key(RefType(self.int_t)))
    self.assertEqual(key(CoroutineType()), "coro(void)")
    self.assertEqual(
      key(CoroutineType(self.int_t)), f"coro({key(self.int_t)})"
    )

  def test_canonical_keys_for_function_and_nominal_types(self):
    key = GenericsChecker._canonical_type_key
    fn = FunctionType(
      [self.int_t, self.str_t], self.int_t, param_mutabilities=[True, False]
    )
    self.assertIn("var:", key(fn))
    self.assertTrue(key(fn).startswith("fn(["))
    trait = TraitType("Shape", type_args=[self.int_t])
    self.assertTrue(key(trait).startswith("trait("))
    local_struct = StructType("Point")
    other_struct = StructType("Point", defining_module="pkg/other.sp")
    self.assertNotEqual(key(local_struct), key(other_struct))
    self.assertTrue(key(EnumType("Color")).startswith("enum("))
    self.assertTrue(key(local_struct).startswith("struct("))
    self.assertEqual(key(self.int_t), "prim(3:int)")

  def test_mangle_reference_coroutine_and_function_types(self):
    mangle = GenericsChecker.mangle_type_name
    self.assertEqual(mangle(RefType(self.int_t)), "Ref_int")
    self.assertEqual(mangle(SharedRefType(self.int_t)), "SharedRef_int")
    self.assertEqual(mangle(WeakRefType(self.int_t)), "WeakRef_int")
    self.assertEqual(mangle(CoroutineType()), "Coroutine_void")
    self.assertEqual(mangle(CoroutineType(self.int_t)), "Coroutine_int")
    self.assertEqual(
      mangle(FunctionType([self.int_t], self.str_t)), "Fn_int_to_String"
    )
    self.assertEqual(
      mangle(FunctionType([self.int_t], NoneType())).split("_to_")[0],
      "Fn_int",
    )
    mut_fn = FunctionType(
      [self.int_t], self.int_t, param_mutabilities=[True]
    )
    self.assertIn("var_int", mangle(mut_fn))
    hashed = FunctionType(
      [self.int_t, MapType(self.int_t, self.str_t)], self.int_t
    )
    self.assertRegex(mangle(hashed), r"_h[0-9a-f]{8}$")

  def test_mangle_nominal_types_include_module_hash(self):
    mangle = GenericsChecker.mangle_type_name
    plain = StructType("Point")
    imported = StructType("Point", defining_module="pkg/other.sp")
    self.assertEqual(mangle(plain), "Point")
    self.assertNotEqual(mangle(imported), mangle(plain))
    self.assertEqual(mangle(TraitType("Shape")), "Shape")
    self.assertNotEqual(
      mangle(TraitType("Shape", defining_module="pkg/other.sp")), "Shape"
    )
    generic = TraitType("Box", type_args=[self.int_t])
    self.assertIn("int", mangle(generic))
    self.assertEqual(mangle(EnumType("Color")), "Color")
