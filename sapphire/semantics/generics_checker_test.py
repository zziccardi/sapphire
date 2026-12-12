"""Unit tests for GenericsChecker in src/semantics/generics_checker.py."""

import unittest

from sapphire.parser.ast import BasicTypeNode
from sapphire.semantics.generics_checker import GenericsChecker
from sapphire.semantics.symbol_table import (
  ArrayType,
  FunctionType,
  MapType,
  OptionalType,
  PrimitiveType,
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


