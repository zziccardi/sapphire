"""Unit tests for Generics (Parametric Polymorphism) in Sapphire."""

import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.python_transpiler import PythonTranspiler
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.symbol_table import (
  GenericTypeParameter,
  PrimitiveType,
  StructType,
  TraitType,
)
from sapphire.semantics.type_checker import SemanticError, TypeChecker


class TestGenerics(unittest.TestCase):
  """Suite of unit tests verifying generic struct and function behavior."""

  def _check(self, code: str):
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    lexer.removeErrorListeners()
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    parser.removeErrorListeners()
    tree = parser.program()
    if parser.getNumberOfSyntaxErrors() > 0:
      raise SyntaxError(f"Syntax error while parsing code string for type checking:\n{code}")
    builder = ASTBuilder()
    ast = builder.visit(tree)
    checker = TypeChecker()
    checker.check(ast)
    return ast

  def test_generic_struct_and_impl(self):
    """Verifies that generic structs and generic impl blocks monomorphize cleanly."""
    code = """
    struct Box<T> {
      var val: T;
    }

    impl Box<T> {
      func __init__(val: T) {
        self.val = val;
      }
    }

    func main() {
      let b1 = Box<int>(val = 42);
      let b2 = Box<int>(val = 100);
    }
    """
    ast = self._check(code)
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("class Box__int", py_code)
    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn("Box__int", lua_code)

  def test_generic_function_inference(self):
    """Verifies contextual inference for generic function arguments."""
    code = """
    func identity<T>(val: T): T {
      return val;
    }

    func main() {
      let x = identity(100);
      let y = identity<float>(3.14);
      let z = identity(200);
    }
    """
    ast = self._check(code)
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("def identity__int", py_code)
    self.assertIn("identity__float = identity__int", py_code)
    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn("function identity__int", lua_code)
    self.assertIn("function identity__float", lua_code)

  def test_generic_struct_initializer(self):
    """Verifies struct initializers with generic type arguments."""
    code = """
    struct Pair<K, V> {
      var key: K;
      var value: V;
    }

    func main() {
      let p = Pair<String, int> {
        key = "score",
        value = 100,
      };
    }
    """
    ast = self._check(code)
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("class Pair__String_int", py_code)
    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn("Pair__String_int", lua_code)

  def test_generic_trait_declaration_and_impl_variations(self):
    """Verifies generic trait declarations and impl syntax variations."""
    code = """
    trait Container<T> {
      func get(): T;
    }

    struct Item<T> {
      var val: T;
    }

    struct Simple {
      var count: int;
    }

    impl Container<T> for Item<T> {
      func get(): T {
        return self.val;
      }
    }

    impl Container<T> for Simple {
      func get(): T {
        return 0;
      }
    }

    impl Container for Item<T> {
      func get(): int {
        return 1;
      }
    }

    func main() {}
    """
    self._check(code)

    # Verify concrete struct type argument in impl is type-checked
    concrete_impl_code = """
    trait Container<T> {
      func get(): T;
    }
    struct Payload {
      var v: int;
    }
    struct Box {
      var p: Payload;
    }
    impl Container<Payload> for Box {
      func get(): Payload {
        return copy self.p;
      }
    }
    func main(): int {
      let b = Box { p = Payload { v = 7 } };
      return b.get().v;
    }
    """
    ast_concrete = self._check(concrete_impl_code)
    py_code = PythonTranspiler().transpile(ast_concrete)
    self.assertIn("def get(self)", py_code)

    bad_concrete_impl_code = """
    trait Container<T> {
      func get(): T;
    }
    struct Payload {
      var v: int;
    }
    struct Box {
      var p: Payload;
    }
    impl Container<Payload> for Box {
      func get(): int {
        return 123;
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(bad_concrete_impl_code)
    self.assertIn("has signature () -> int, but trait 'Container' requires () -> Payload", str(ctx.exception))

  def test_nested_generic_type_substitution(self):
    """Verifies nested generic type parameter substitution."""
    code = """
    struct Inner<T> {
      var val: T;
    }

    struct Outer<U> {
      var item: Inner<U>;
    }

    func main() {
      let o = Outer<int> {
        item = Inner<int> { val = 10 }
      };
    }
    """
    self._check(code)

  def test_generic_type_errors(self):
    """Verifies errors when invoking generic struct constructor or initializer without type arguments."""
    code1 = """
    struct Box<T> {
      var val: T;
    }
    impl<T> Box<T> {
      func __init__(val: T) { self.val = val; }
    }
    func main() {
      let b = Box(val = 1);
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code1)
    self.assertIn("requires explicit type arguments", str(ctx.exception))

    code2 = """
    struct Box<T> {
      var val: T;
    }
    func main() {
      let b = Box { val = 1 };
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code2)
    self.assertIn("requires explicit type arguments", str(ctx.exception))

  def test_generic_symbol_table_helpers(self):
    """Verifies GenericTypeParameter methods and repr output for generic types."""
    gt1 = GenericTypeParameter("T")
    gt2 = GenericTypeParameter("T")
    gt3 = GenericTypeParameter("U")
    self.assertEqual(gt1, gt2)
    self.assertNotEqual(gt1, gt3)
    self.assertNotEqual(gt1, "T")
    self.assertTrue(gt1.is_compatible(gt2))
    self.assertFalse(gt1.is_compatible(gt3))
    self.assertEqual(repr(gt1), "T")

    st = StructType("Box", type_params=["T"])
    self.assertEqual(repr(st), "Box<T>")

    tt = TraitType("Container", type_params=["T"])
    self.assertEqual(repr(tt), "trait Container<T>")

  def test_substitute_ast_helpers(self):
    """Verifies AST substitution on None and non-generic BasicTypeNode."""
    tc = TypeChecker()
    self.assertIsNone(tc._substitute_ast(None, {}))
    from sapphire.parser.ast import BasicTypeNode

    btn = BasicTypeNode("int")
    sub = tc._substitute_ast(btn, {})
    self.assertEqual(sub.name, "int")

  def test_complex_generic_monomorphization(self):
    """Verifies monomorphization for generic structs with optional and primitive types."""
    code = """
    struct Box<T> {
      var item: T;
    }
    func main() {
      let b1 = Box<int?> { item = none };
      let b2 = Box<String> { item = "hello" };
    }
    """
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    builder = ASTBuilder()
    ast = builder.visit(tree)
    checker = TypeChecker()
    checker.check(ast)
    self.assertIsNotNone(checker.symbol_table.lookup_type("Box__Opt_int"))
    self.assertIsNotNone(checker.symbol_table.lookup_type("Box__String"))

  def test_mangle_type_name_complex_types(self):
    from sapphire.semantics.symbol_table import (
      ArrayType,
      FunctionType,
      MapType,
      StringType,
    )

    tc = TypeChecker()
    arr_t = ArrayType(PrimitiveType("int"))
    map_t = MapType(StringType(), PrimitiveType("int"))
    fn_t = FunctionType([PrimitiveType("int")], PrimitiveType("float"))
    self.assertEqual(tc._mangle_type_name(arr_t), "Arr_int")
    self.assertEqual(tc._mangle_type_name(map_t), "Map_String_int")
    self.assertEqual(tc._mangle_type_name(fn_t), "Fn_int_to_float")

  def test_imported_module_generic_function_call(self):
    """Verifies monomorphization when calling a generic function exported by a module with explicit type args."""
    from sapphire.parser.ast import (
      BasicTypeNode,
      BlockNode,
      FuncDeclNode,
      IdentifierNode,
      ParameterNode,
      ReturnNode,
    )
    from sapphire.semantics.symbol_table import (
      FunctionSymbol,
      FunctionType,
      GenericTypeParameter,
      ModuleSymbol,
    )

    tc = TypeChecker()
    mod_sym = ModuleSymbol("math_utils", "lib.math_utils")
    fn_type = FunctionType([GenericTypeParameter("T")], GenericTypeParameter("T"))
    func_ast = FuncDeclNode("identity", parameters=[ParameterNode(False, "x", BasicTypeNode("T"))], return_type=BasicTypeNode("T"), type_params=["T"], body=BlockNode([ReturnNode([IdentifierNode("x")])]))
    fn_sym = FunctionSymbol("identity", fn_type, type_params=["T"], ast_decl=func_ast)
    mod_sym.exports["identity"] = fn_sym
    tc.symbol_table.define("math_utils", mod_sym)

    code = """
    func main() {
      let x = math_utils.identity<int>(42);
    }
    """
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    ast = ASTBuilder().visit(tree)
    tc.check(ast)
    self.assertIsNotNone(tc.symbol_table.lookup("identity__int"))
    self.assertEqual(mod_sym.exports["identity__int"].name, "identity__int")

  def test_generic_struct_in_multiple_function_signatures(self):
    """Verifies generic structs with impls can appear in multiple signatures."""
    code = """
    struct Box<T> {
      var val: T;
    }

    impl Box<T> {
      func __init__(val: T) {
        self.val = val;
      }

      func get(): T {
        return copy self.val;
      }

      var func set(val: T) {
        self.val = copy val;
      }
    }

    func read_box(b: Box<int>): int {
      return b.get();
    }

    func bump_box(delta: int, var b: Box<int>): Box<int> {
      b.set(b.get() + delta);
      return Box<int>(val = b.get());
    }

    func main() {
      var b = Box<int>(val = 10);
      let c = bump_box(5, b);
      let total = read_box(b) + read_box(c);
    }
    """
    ast = self._check(code)
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("class Box__int", py_code)
    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn("Box__int", lua_code)

  def test_generic_struct_in_trait_and_impl_signatures(self):
    """Verifies generic structs in trait and other impl method signatures."""
    code = """
    struct Wrapper<T> {
      var value: T;
    }

    impl Wrapper<T> {
      func unwrap(): T {
        return copy self.value;
      }
    }

    trait Reader {
      func extract(w: Wrapper<int>): int;
    }

    struct IntReader {}

    impl Reader for IntReader {
      func extract(w: Wrapper<int>): int {
        return w.unwrap();
      }
    }

    impl IntReader {
      func double_extract(w: Wrapper<int>): int {
        return self.extract(w) * 2;
      }
    }

    func main() {
      let r = IntReader {};
      let w = Wrapper<int> { value = 21 };
      let res = r.double_extract(w);
    }
    """
    ast = self._check(code)
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("class Wrapper__int", py_code)
    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn("Wrapper__int", lua_code)

  def test_pre_pass3_monomorphized_struct_layout_and_arena_safety(self):
    """Verifies deferred @arena_safe, arena ordering, and parent inheritance."""
    # 1. @arena_safe triggers exactly once (no duplicate, no false negative)
    #    even when a generic struct wraps a concrete struct holding a proto.
    arena_code = """
    trait HeapOnly {
      func ping(): int;
    }

    proto Node {
      var id: int;
    }

    struct ProtoHolder {
      var node: Node;
    }

    struct Holder<T> {
      var inner: T;
    }

    impl HeapOnly for Holder<T> {
      func ping(): int {
        return 1;
      }
    }

    func accept(h: Holder<ProtoHolder>): int {
      return h.ping();
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(arena_code)
    err_msg = str(ctx.exception)
    self.assertEqual(err_msg.count("cannot implement heap-safe trait"), 1)

    # 2. Arena field ordering still enforced when concrete ProtoHolder is laid
    #    out in Pass 3 after Holder<ProtoHolder> was monomorphized in Pass 1.
    ordering_code = """
    proto Node {
      var id: int;
    }

    struct ProtoHolder {
      var node: Node;
    }

    struct BadOrder<T> {
      var payload: T;
      var arena: Arena;
    }

    func touch(b: BadOrder<ProtoHolder>) {}
    """
    with self.assertRaises(SemanticError) as order_ctx:
      self._check(ordering_code)
    self.assertIn(
      "must be declared before prototype-referencing field",
      str(order_ctx.exception),
    )

    # 3. Generic struct inheriting a concrete parent backfills parent fields.
    inherit_code = """
    struct Base {
      var tag: int;
    }

    struct Tagged<T>: Base {
      var value: T;
    }

    func read_tag(t: Tagged<int>): int {
      return t.tag + t.value;
    }

    func main() {
      let t = Tagged<int> { tag = 10, value = 32 };
      let total = read_tag(t);
    }
    """
    self._check(inherit_code)

  def test_generic_struct_static_let_constants(self):
    """Verifies static let constants on generic struct templates."""
    ok_code = """
    struct Grid<T> {
      static let DEFAULT_W: int = 6;
      static let DEFAULT_H: int = 4;
      var value: T;
    }

    impl Grid<T> {
      func area(w: int = Grid.DEFAULT_W, h: int = Grid.DEFAULT_H): int {
        return w * h;
      }
    }

    func main(): int {
      let g = Grid<int> { value = 1 };
      return Grid.DEFAULT_W + g.area();
    }
    """
    self._check(ok_code)

    bad_type_param_code = """
    struct BadGrid<T> {
      static let DEFAULT_VAL: T = 0;
      var value: T;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(bad_type_param_code)
    self.assertIn("cannot depend on type parameter 'T'", str(ctx.exception))

    bad_var_code = """
    struct MutGrid<T> {
      static var COUNT: int = 0;
      var value: T;
    }
    """
    with self.assertRaises(SemanticError) as ctx2:
      self._check(bad_var_code)
    self.assertIn("must be immutable ('static let')", str(ctx2.exception))

  def test_sem2_void_collection_transmutation_and_value_positions_rejected(self):
    """Verifies [void]/[void: void]/void?/Ref<void>/void field/param are rejected (SEM-2)."""
    bad_cases = [
      """
      func main() {
        let nums: [int] = [1, 2, 3];
        let erased: [void] = nums;
        let strs: [String] = erased;
      }
      """,
      """
      func main() {
        let m: [String: int] = {"a": 1};
        let erased: [void: void] = m;
        let m2: [String: String] = erased;
      }
      """,
      """
      struct BadField { var x: void; }
      func main() {}
      """,
      """
      func main() {
        let x: void? = none;
      }
      """,
      """
      func main() {
        let r: Ref<void>? = none;
      }
      """,
      """
      func main() {
        let f: ((void) -> int)? = none;
      }
      """,
    ]
    for src in bad_cases:
      with self.assertRaises(SemanticError):
        self._check(src)

  def test_sem13_generic_and_trait_global_reentrancy_and_lambda_var_alias(self):
    """Verifies generic/trait global reentrancy tracking and lambda var alias capture (SEM-13)."""
    # 1. Generic function mutating aliased module global
    with self.assertRaises(SemanticError) as ctx1:
      self._check("""
      var g: [int] = [1, 2, 3];
      func mutate_g<T>(var xs: [int], d: T) {
        g.clear();
        xs.push(42);
      }
      func main() {
        mutate_g(g, 1);
      }
      """)
    self.assertIn("reentrant global aliasing hazard", str(ctx1.exception))

    # 2. Generic struct method mutating aliased module global
    with self.assertRaises(SemanticError) as ctx2:
      self._check("""
      var g: [int] = [1, 2, 3];
      struct Box<T> { var v: T; }
      impl Box<T> {
        func touch(var xs: [int]) {
          g.clear();
          xs.push(1);
        }
      }
      func main() {
        let b = Box<int> { v = 1 };
        b.touch(g);
      }
      """)
    self.assertIn("reentrant global aliasing hazard", str(ctx2.exception))

    # 3. Trait default method mutating aliased module global
    with self.assertRaises(SemanticError) as ctx3:
      self._check("""
      var g: [int] = [1, 2, 3];
      trait Wipe {
        func wipe(var xs: [int]) {
          g.clear();
          xs.push(1);
        }
      }
      struct S {}
      impl Wipe for S {}
      func main() {
        let s = S {};
        s.wipe(g);
      }
      """)
    self.assertIn("reentrant global aliasing hazard", str(ctx3.exception))

    # 4. Lambda `var alias = outer_arr; alias.clear();` rejected in call-site aliasing
    with self.assertRaises(SemanticError) as ctx4:
      self._check("""
      func run_with(xs: [int], cb: () -> void) {
        cb();
        let _ = xs.size();
      }
      func main() {
        var outer_arr: [int] = [1, 2, 3];
        let f = () -> void {
          var alias = outer_arr;
          alias.clear();
        };
        run_with(outer_arr, f);
      }
      """)
    self.assertIn("aliasing conflict", str(ctx4.exception).lower())

  def test_sem15_function_var_param_and_generic_tu_transmutation_rejected(self):
    """Verifies var-param function contravariance and T->U cross-compatibility are rejected (SEM-15)."""
    with self.assertRaises(SemanticError):
      self._check("""
      func take_opt(var x: int?) { x = none; }
      func take_int(var x: int) { x += 1; }
      func main() {
        var cb = take_int;
        cb = take_opt;
      }
      """)

    # Distinct GenericTypeParameter instances T and U are never cross-compatible
    self.assertFalse(
      GenericTypeParameter("T").is_compatible(GenericTypeParameter("U"))
    )
    self.assertTrue(
      GenericTypeParameter("T").is_compatible(GenericTypeParameter("T"))
    )

  def test_sem20_generic_struct_trait_default_method_emitted_both_backends(
    self,
  ):
    """Verifies generic structs inherit trait default methods cleanly on Python & Lua (SEM-20)."""
    import shutil
    import subprocess
    import sys

    code = """
    trait Greetable {
      func label(): String;
      func greet(): String {
        return "hi " + self.label();
      }
    }
    struct Box<T> {
      var val: T;
    }
    impl Greetable for Box<T> {
      func label(): String {
        return "box";
      }
    }
    func main() {
      let b = Box<int> { val = 1 };
      print(b.greet());
    }
    """
    ast = self._check(code)
    py_code = PythonTranspiler(ast.semantic_context).transpile(ast)
    lua_code = LuaTranspiler(ast.semantic_context).transpile(ast)

    # Verify default method binding is emitted on Python & Lua
    self.assertIn("Box__int.greet = Greetable.greet", py_code)
    self.assertIn("Box__int.greet = Greetable.greet", lua_code)

    # Execute Python output
    py_res = subprocess.run(
      [sys.executable, "-c", py_code],
      capture_output=True,
      text=True,
      check=True,
    )
    self.assertEqual(py_res.stdout.strip(), "hi box")

    # Execute Lua output if luajit/lua5.1/lua is installed. Pass source via
    # stdin (`-`) instead of `-e` because transpiled Lua starts with `-- `,
    # which Lua 5.5's CLI parser treats as the end-of-options marker after `-e`.
    lua_bin = (
      shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
    )
    if lua_bin:
      lua_res = subprocess.run(
        [lua_bin, "-"],
        input=lua_code,
        capture_output=True,
        text=True,
        check=True,
      )
      self.assertEqual(lua_res.stdout.strip(), "hi box")

  def test_pg15_duplicate_type_params_rejected(self):
    """PG-15: Duplicate type parameters (<T, T>) are rejected."""
    cases = [
      "struct Box<T, T> { var x: T; }\nfunc main() {}",
      "trait Foo<T, T> { func get(): T; }\nfunc main() {}",
      "func id<T, T>(x: T): T { return x; }\nfunc main() {}",
      "struct Box<A, B> { var a: A; var b: B; }\n"
      "impl<T, T> Box<T, T> {}\nfunc main() {}",
    ]
    for src in cases:
      with self.subTest(src=src):
        with self.assertRaises(SemanticError) as ctx:
          self._check(src)
        self.assertIn("Duplicate type parameter 'T'", str(ctx.exception))
