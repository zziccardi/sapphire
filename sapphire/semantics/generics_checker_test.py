"""Unit tests for GenericsChecker in src/semantics/generics_checker.py."""

import contextlib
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
    self.assertEqual(
      GenericsChecker.mangle_type_name(map_type), "Map_String_bool"
    )

    fn_type = FunctionType([PrimitiveType("int")], PrimitiveType("void"))
    self.assertEqual(
      GenericsChecker.mangle_type_name(fn_type), "Fn_int_to_void"
    )

  def test_substitute_ast_none_and_non_ast(self):
    self.assertIsNone(GenericsChecker.substitute_ast(None, {}))
    self.assertEqual(
      GenericsChecker.substitute_ast("literal_string", {}), "literal_string"
    )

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
    self.assertIn(
      "Maximum generic monomorphization recursion depth", str(ctx.exception)
    )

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
    func observe<T>(x: T): bool { return true; }
    func take(s: Speak) { let _ = observe(s); }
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
      with contextlib.suppress(SemanticError):
        checker.check(ast)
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
      any(
        "while instantiating 'doubled<Empty>'" in r.message and r.line == 8
        for r in d1.related
      ),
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
      any(
        "while instantiating 'Box<Empty>'" in r.message and r.line == 10
        for r in d2.related
      ),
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
        os.path.realpath(lib_path)
      ]
      lib_b_ast, _, _ = checker._imported_module_sessions[
        os.path.realpath(lib_b_path)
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
          export { Box, Holder, identity }

          struct Local {
            var secret: String;
          }

          struct Box<T> {
            var val: T;
          }

          struct Holder<T> {
            var val: T;
          }

          func identity<T>(item: T): T {
            return copy item;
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

          func gen_local(): Coroutine<Local> {
            yield Local { num = 8 };
          }

          func gen_void(): Coroutine<void> {
            yield;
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

            // Smart-ref, coroutine, and function type args across modules
            let b_ref = mod_box.Holder<Ref<Local>> { val = Ref(Local { num = 4 }) };
            let b_sref = mod_box.Holder<SharedRef<Local>> { val = SharedRef(Local { num = 5 }) };
            let w_src = SharedRef(Local { num = 6 });
            let b_wref = mod_box.Holder<WeakRef<Local>> { val = w_src.downgrade() };
            let b_coro = mod_box.Holder<Coroutine<Local>> { val = gen_local() };
            let b_vcoro = mod_box.Holder<Coroutine<void>> { val = gen_void() };
            let b_fn = mod_box.Holder<(Local) -> int> { val = (x: Local) -> x.num };
            let b_vfn = mod_box.Holder<(Local) -> void> { val = (x: Local) -> { let _ = x.num; } };
            let _ = b_ref.val.num + b_sref.val.num + b_fn.val(Local { num = 7 });
            b_vfn.val(Local { num = 8 });
            let _ = b_wref;
            let _ = b_coro.val.is_done();
            let _ = b_vcoro.val.is_done();
            let _ = b_opt;
            let _ = b_map;

            // Same-named structs from different modules do not collide
            let ba = mod_box.Box<mod_a.Item> { val = mod_a.Item { a_val = 9 } };
            let bb = mod_box.Box<mod_b.Item> { val = mod_b.Item { b_val = "ok" } };
            let echoed = mod_box.identity(mod_a.Item { a_val = 11 });
            let av: int = ba.val.a_val + echoed.a_val;
            let bv: String = bb.val.b_val;
            let _ = n1 + n2 + av;
            let _ = bv;
          }
          """
        )

      checker = self._check_file(main_path)
      self.assertEqual(checker.errors, [])

  def test_generic_trait_default_method_conflict_and_override(self):
    """Inherent method conflicting with a generic trait default method fails."""
    with self.assertRaises(SemanticError) as ctx:
      self._check_code(
        """
        trait Greeter<T> {
          func label(): T;
          func announce(): T { return self.label(); }
        }
        struct Wrapper<T> { var item: T; }
        impl Wrapper<T> {
          func announce(): T { return copy self.item; }
        }
        impl Greeter<T> for Wrapper<T> {
          func label(): T { return copy self.item; }
        }
        func main() {
          let wrapped = Wrapper<int> { item = 7 };
          let _ = wrapped.announce();
        }
        """
      )
    self.assertIn("conflicts with default method of trait", str(ctx.exception))

    # Valid: overriding the default method inside the trait impl block.
    self._check_code(
      """
      trait Greeter<T> {
        func label(): T;
        func announce(): T { return self.label(); }
      }
      struct Wrapper<T> { var item: T; }
      impl Greeter<T> for Wrapper<T> {
        func label(): T { return copy self.item; }
        func announce(): T { return copy self.item; }
      }
      func main() {
        let wrapped = Wrapper<int> { item = 7 };
        let _ = wrapped.announce();
      }
      """
    )


class TestCanonicalTypeKeysAndMangling(unittest.TestCase):
  """Covers canonical key and mangled-name generation for every type kind."""

  def setUp(self):
    self.int_t = PrimitiveType("int")
    self.str_t = PrimitiveType("String")

  def test_canonical_keys_for_reference_and_coroutine_types(self):
    key = GenericsChecker._canonical_type_key
    self.assertEqual(key(RefType(self.int_t)), "RefType(prim(3:int))")
    self.assertEqual(
      key(SharedRefType(self.int_t)), "SharedRefType(prim(3:int))"
    )
    self.assertEqual(key(WeakRefType(self.int_t)), "WeakRefType(prim(3:int))")
    self.assertEqual(key(CoroutineType()), "coro(void)")
    self.assertEqual(key(CoroutineType(self.int_t)), "coro(prim(3:int))")

  def test_canonical_keys_for_function_and_nominal_types(self):
    key = GenericsChecker._canonical_type_key
    fn = FunctionType(
      [self.int_t, self.str_t], self.int_t, param_mutabilities=[True, False]
    )
    self.assertEqual(
      key(fn), "fn([var:prim(3:int),prim(6:String)]->[prim(3:int)])"
    )
    trait = TraitType("Shape", type_args=[self.int_t])
    self.assertEqual(key(trait), "trait(:5:Shape<prim(3:int)>)")
    local_struct = StructType("Point")
    other_struct = StructType("Point", defining_module="pkg/other.sp")
    mod_h = GenericsChecker._module_hash("pkg/other.sp")
    self.assertEqual(key(local_struct), "struct(:5:Point)")
    self.assertEqual(key(other_struct), f"struct({mod_h}:5:Point)")
    self.assertEqual(key(EnumType("Color")), "enum(:5:Color)")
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
      mangle(FunctionType([self.int_t], NoneType())), "Fn_int_to_void"
    )
    mut_fn = FunctionType([self.int_t], self.int_t, param_mutabilities=[True])
    self.assertEqual(mangle(mut_fn), "Fn_var_int_to_int")
    hashed = FunctionType(
      [self.int_t, MapType(self.int_t, self.str_t)], self.int_t
    )
    self.assertRegex(
      mangle(hashed), r"^Fn_int_Map_int_String_to_int_h[0-9a-f]{8}$"
    )

  def test_mangle_nominal_types_include_module_hash(self):
    mangle = GenericsChecker.mangle_type_name
    mod_h = GenericsChecker._module_hash("pkg/other.sp")
    self.assertEqual(mangle(StructType("Point")), "Point")
    self.assertEqual(
      mangle(StructType("Point", defining_module="pkg/other.sp")),
      f"m{mod_h}_Point",
    )
    self.assertEqual(mangle(TraitType("Shape")), "Shape")
    self.assertEqual(
      mangle(TraitType("Shape", defining_module="pkg/other.sp")),
      f"m{mod_h}_Shape",
    )
    self.assertEqual(
      mangle(TraitType("Box", type_args=[self.int_t])), "Box__int"
    )
    self.assertEqual(mangle(EnumType("Color")), "Color")

  def test_phase4_cross_module_generics_proto_and_move_only_trait_impl(self):
    """Covers cross-module generic cache/diagnostics, generic proto, and move-only trait impls."""
    import os
    import tempfile

    from sapphire.common.errors import SemanticError
    from sapphire.semantics.type_checker import TypeChecker
    from testing.test_utils import parse_source

    # 1. Cross-module generic function cache reuse, colliding local type args,
    #    re-exported generic function, and diagnostic forwarding.
    with tempfile.TemporaryDirectory() as tmp:
      base_sp = os.path.join(tmp, "gbase.sp")
      reexp_sp = os.path.join(tmp, "greexp.sp")
      main_sp = os.path.join(tmp, "gmain.sp")
      with open(base_sp, "w", encoding="utf-8") as f:
        f.write(
          "export { Pair, make_id, bad_add }\n"
          "struct Pair<A, B> { var first: A; var second: B; }\n"
          "func make_id<T>(val: T): T { return copy val; }\n"
          "func bad_add<T>(x: T): T { return x + 1; }\n"
        )
      with open(reexp_sp, "w", encoding="utf-8") as f:
        f.write(
          "import gbase;\n"
          "export { gbase.make_id, gbase.Pair }\n"
        )

      ok_src = (
        "import greexp;\n"
        "struct Local { var n: int; }\n"
        "func main(): int {\n"
        "  let a = greexp.make_id<int>(5);\n"
        "  let b = greexp.make_id<int>(6);\n"
        "  let p = greexp.Pair<Local, Local> {\n"
        "    first = Local { n = a }, second = Local { n = b }\n"
        "  };\n"
        "  return p.first.n + p.second.n;\n"
        "}\n"
      )
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(ok_src)
      TypeChecker(source_file_path=main_sp, source_content=ok_src).check(
        parse_source(ok_src)
      )

      # Cross-module generic diagnostic forwarding
      bad_src = (
        "import gbase;\n"
        'func main() { let _ = gbase.bad_add<String>("hi"); }\n'
      )
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(bad_src)
      with self.assertRaises(SemanticError) as ctx_diag:
        TypeChecker(source_file_path=main_sp, source_content=bad_src).check(
          parse_source(bad_src)
        )
      self.assertIn("E_INVALID_OPERATION", str(ctx_diag.exception))
      self.assertIn("bad_add<String>", str(ctx_diag.exception))

    # 2. Move-only type arg on trait-implementing generic struct is allowed
    # because erased traits are move-only by default, while copying is rejected
    src_move_trait = """
    struct Res { var id: int; }
    impl Res { func __del__() {} }
    trait Holder { func tag(): int; }
    struct Wrap<T> { var item: T; }
    impl Holder for Wrap<T> {
      func tag(): int { return 1; }
    }
    func main(): int {
      let w: Holder = Wrap<Res> { item = Res { id = 7 } };
      return w.tag();
    }
    """
    TypeChecker(source_content=src_move_trait).check(
      parse_source(src_move_trait)
    )

    src_move_trait_copy = """
    struct Res { var id: int; }
    impl Res { func __del__() {} }
    trait Holder { func tag(): int; }
    struct Wrap<T> { var item: T; }
    impl Holder for Wrap<T> {
      func tag(): int { return 1; }
    }
    func main(): int {
      let w: Holder = Wrap<Res> { item = Res { id = 7 } };
      let w2: Holder = copy w;
      return w2.tag();
    }
    """
    with self.assertRaises(SemanticError) as ctx_move_trait:
      TypeChecker(source_content=src_move_trait_copy).check(
        parse_source(src_move_trait_copy)
      )
    self.assertIn("E_INVALID_TRAIT_IMPL", str(ctx_move_trait.exception))

    # 3. Generic proto defining __init__, __del__, and __copy__ is rejected
    src_proto_hooks = """
    proto GProto<T> { var val: T; }
    impl GProto<T> {
      func __init__(v: T) { self.val = copy v; }
      func __copy__(): GProto<T> { return GProto<T> { val = copy self.val }; }
      func __del__() {}
    }
    func main() {
      var a = Arena();
      let _ = GProto<int> { val = 9 } in a;
    }
    """
    with self.assertRaises(SemanticError) as ctx_proto:
      TypeChecker(source_content=src_proto_hooks).check(
        parse_source(src_proto_hooks)
      )
    err_p = str(ctx_proto.exception)
    self.assertIn("E_INVALID_PROTO", err_p)
    self.assertIn("__copy__", err_p)

  def test_monomorphization_inside_loop_and_unwrap_isolates_checker_frame(
    self,
  ) -> None:
    """Verifies generic instantiation inside a loop or `if let` never leaks
    `_loop_*_stack` or `_active_unwrap_freezes` across frames.
    """
    from sapphire.common.errors import SemanticError
    from sapphire.semantics.type_checker import TypeChecker
    from testing.test_utils import parse_source

    src = """
    struct Box<T> {
      var val: T;
    }

    func identity_with_loop<T>(x: T): T {
      var i = 0;
      while i < 1 {
        i = i + 1;
        break;
      }
      let opt: int? = 1;
      if let v ?= opt {
        let _ = v;
      }
      return x;
    }

    func main(): int {
      var opt_num: int? = 10;
      var total = 0;
      var outer_i = 0;
      while outer_i < 2 {
        outer_i = outer_i + 1;
        if let n ?= opt_num {
          let b = Box<int> { val = identity_with_loop(n) };
          total = total + b.val;
          // `opt_num` must still be frozen here while `n` is still live below!
          let _ = n;
        }
        // After `if let`, `opt_num` is unfrozen and mutable again.
        opt_num = 20;
      }
      return total;
    }
    """
    checker = TypeChecker(source_content=src)
    checker.check(parse_source(src))
    self.assertEqual(checker.errors, [])
    self.assertEqual(checker._loop_context_stack, [])
    self.assertEqual(checker._loop_break_moved_stack, [])
    self.assertEqual(checker._active_unwrap_freezes, [])

    # Also verify that monomorphization inside `if let` does NOT prematurely
    # unfreeze an outer unwrap binding still live after the generic call.
    src_still_frozen = """
    struct Item { var x: int; }
    func touch<T>(v: T): T {
      let inner_opt: int? = 1;
      if let k ?= inner_opt {
        let _ = k;
        return v;
      }
      return v;
    }
    func main() {
      var opt_item: Item? = Item { x = 1 };
      if let it ?= opt_item {
        let _ = touch(it.x);
        opt_item = none;
        let _ = it.x;
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx_frozen:
      TypeChecker(source_content=src_still_frozen).check(
        parse_source(src_still_frozen)
      )
    self.assertIn("opt_item", str(ctx_frozen.exception))
