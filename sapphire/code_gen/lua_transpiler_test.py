"""Unit tests for the Sapphire-to-Lua 5.1 transpiler.

This module validates that transpiled Lua 5.1 code is syntactically correct
and preserves all Sapphire runtime semantics, including prototypal delegation,
compound assignment expansion, and array indexing adjustments.
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.source_map import SourceMapBuilder
from sapphire.code_gen.transpiler import transpile_file
from sapphire.parser.ast import (
  ArgumentNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  ExprStmtNode,
  GuardClauseNode,
  HeaderBindingNode,
  IdentifierNode,
  LambdaNode,
  LambdaParamNode,
  LiteralNode,
  MemberAccessNode,
  StructFieldNode,
  StructInitializerNode,
  TraitDeclNode,
  UnaryOpNode,
  YieldNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.type_checker import TypeChecker


class DummyNode(ASTNode):
  pass


class TestLuaTranspiler(unittest.TestCase):
  """Suite of unit tests verifying correct Lua code generation and execution."""

  def _transpile(self, code: str) -> str:
    """Helper to parse Sapphire code string and return transpiled Lua code."""
    from sapphire.parser.parse_utils import parse_source as parse_sll_ll

    tree = parse_sll_ll(code).tree

    builder = ASTBuilder()
    ast = builder.visit(tree)

    checker = TypeChecker()
    checker.check(ast)
    if checker.errors:
      raise AssertionError(f"Type errors in code:\n{code}\nErrors: {checker.errors}")

    transpiler = LuaTranspiler()
    return transpiler.transpile(ast)

  def test_generic_visit(self):
    """Verifies generic_visit raises NotImplementedError for unknown AST nodes."""
    transpiler = LuaTranspiler()
    with self.assertRaises(NotImplementedError):
      transpiler.visit(DummyNode())

  def test_direct_visitor_nodes(self):
    """Verifies direct visitor execution for edge-case AST nodes."""
    transpiler = LuaTranspiler()
    transpiler.known_structs.add("Point")

    # StructFieldNode, TraitDeclNode, empty BlockNode, ExprStmtNode
    transpiler.visit(StructFieldNode(False, "x", None))
    transpiler.visit(TraitDeclNode("T", []))
    transpiler.visit(BlockNode([]))
    transpiler.visit(ExprStmtNode(IdentifierNode("x")))

    # visit_ImplMemberNode raises when called directly (impl members are emitted
    # via visit_StructDeclNode in the Lua backend, not standalone)
    from sapphire.parser.ast import BlockNode as _BlockNode
    from sapphire.parser.ast import FuncDeclNode as _FuncDeclNode
    from sapphire.parser.ast import ImplMemberNode as _ImplMemberNode

    _dummy_func = _FuncDeclNode("do_thing", [], None, _BlockNode([]), [])
    with self.assertRaises(NotImplementedError):
      LuaTranspiler().visit_ImplMemberNode(_ImplMemberNode(_dummy_func, None))

    # BinaryOpNode with right-operand string concatenation
    transpiler.visit(BinaryOpNode(LiteralNode(10, "int"), "+", LiteralNode("items", "string")))

    # CallNode calling struct constructor with multiple args (named & positional)
    transpiler.visit(CallNode(IdentifierNode("Point"), [ArgumentNode("x", LiteralNode(1, "int")), ArgumentNode(None, LiteralNode(2, "int"))]))

    # CallNode static method on struct name vs instance call
    transpiler.visit(CallNode(MemberAccessNode(IdentifierNode("Point"), "create", False), [ArgumentNode(None, LiteralNode(1, "int")), ArgumentNode(None, LiteralNode(2, "int"))]))
    transpiler.visit(CallNode(MemberAccessNode(IdentifierNode("pt"), "get_x", False), []))

    # LambdaNode with expression body
    transpiler.visit(LambdaNode([LambdaParamNode("x")], None, BinaryOpNode(IdentifierNode("x"), "*", LiteralNode(2, "int"))))

    # StructInitializerNode with arena_expr and positional/named fields
    transpiler.visit(StructInitializerNode("Point", [ArgumentNode("x", LiteralNode(1, "int")), ArgumentNode(None, LiteralNode(2, "int"))], arena_expr=IdentifierNode("my_arena")))

    # UnaryOpNode with unary plus
    transpiler.visit(UnaryOpNode("+", LiteralNode(10, "int")))

    # String concat with CallNode and non-literal AST node
    transpiler.visit(BinaryOpNode(LiteralNode("Val: ", "string"), "+", CallNode(IdentifierNode("get_val"), [])))
    transpiler.visit(BinaryOpNode(LiteralNode("Res: ", "string"), "+", UnaryOpNode("-", LiteralNode(5, "int"))))

    # Chained member call without static/instance annotation
    transpiler.visit(CallNode(MemberAccessNode(MemberAccessNode(IdentifierNode("a"), "b", False), "c", False), []))

    output = transpiler.get_output()
    self.assertIn("-- pass", output)
    self.assertIn('10 .. "items"', output)
    self.assertIn("Point.init({x = 1, [2] = 2})", output)
    self.assertIn("Point.create(1, 2)", output)
    self.assertIn("pt:get_x()", output)
    self.assertIn("my_arena:register(Point.init({x = 1, [2] = 2}))", output)
    self.assertIn("(10)", output)
    self.assertIn('"Val: " .. _SP_RT._tostring(get_val())', output)
    self.assertIn('"Res: " .. (-5)', output)
    self.assertIn("a.b.c()", output)

  def test_basic_arithmetic(self):
    """Verifies that variable declarations and arithmetic expressions transpile to Lua."""
    code = """
    let x = 10;
    let y = 20;
    let z = x + y * 3;
    """
    lua_code = self._transpile(code)
    self.assertIn("local x = 10", lua_code)
    self.assertIn("local y = 20", lua_code)
    self.assertIn("local z = (x + (y * 3))", lua_code)

  def test_enum_declaration(self):
    """Verifies enum declarations with custom values transpile to Lua tables."""
    code = """
    enum State {
      Idle,
      Running = 10,
      Jumping
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local State = {", lua_code)
    self.assertIn("Idle = 0", lua_code)
    self.assertIn("Running = 10", lua_code)
    self.assertIn("Jumping = 11", lua_code)

  def test_compound_assignments(self):
    """Verifies that compound assignments (+=, -=) expand to simple assignments in Lua 5.1."""
    code = """
    func test() {
      var val = 10;
      val += 5;
      val -= 2;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local val = 10", lua_code)
    self.assertIn("val = val + 5", lua_code)
    self.assertIn("val = val - 2", lua_code)

  def test_optional_unwrapping(self):
    """Verifies that optional unwrapping transpiles to Lua nil checks."""
    code = """
    func check_opt() {
      var opt_val: int? = 42;
      if let active ?= opt_val {
        let x = active;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local _val_active_1 = opt_val", lua_code)
    self.assertIn("if _val_active_1 ~= nil then", lua_code)
    self.assertIn("local active = _val_active_1", lua_code)

  def test_init_statements_and_coalesce(self):
    """Verifies Lua transpilation of init-statements and ?? coalescing."""
    # 1. if let with condition
    code1 = """
    func check_if_cond() {
      var opt_val: int? = 42;
      if let active ?= opt_val; active > 40 {
        let x = active;
      }
    }
    """
    lua_code1 = self._transpile(code1)
    self.assertIn("local _val_active_1 = opt_val", lua_code1)
    self.assertIn("if _val_active_1 ~= nil and (_val_active_1 > 40) then", lua_code1)

    # 2. standard while loop
    code2 = """
    func check_while() {
      var count = 5;
      while count > 0 {
        count -= 1;
      }
    }
    """
    lua_code2 = self._transpile(code2)
    self.assertIn("while (count > 0) do", lua_code2)

    # 3. ?? operator
    code3 = """
    func check_coalesce() {
      var opt_val: int? = none;
      let val = opt_val ?? 99;
    }
    """
    lua_code3 = self._transpile(code3)
    self.assertIn(
      "local val\n  do\n    local _sc_1 = opt_val\n    if _sc_1 == nil then\n      _sc_1 = 99\n    end\n    val = _sc_1\n  end",
      lua_code3,
    )
    self.assertNotIn("((function()", lua_code3)

    # 4. standard if let (no unwrap)
    code4 = """
    func check_std_if() {
      if let x = 10; x > 5 {
        let y = x;
      }
    }
    """
    lua_code4 = self._transpile(code4)
    self.assertIn("local x = 10", lua_code4)
    self.assertIn("if (x > 5) then", lua_code4)

    # 5. multi-binding if
    code5 = """
    func check_multi_if() {
      let a: int? = 10;
      let b: int? = 20;
      if let x ?= a; let y ?= b; x + y > 15 {
        let z = x + y;
      }
    }
    """
    lua_code5 = self._transpile(code5)
    self.assertIn("local _val_x_1 = a", lua_code5)
    self.assertIn("local _val_y_1 = b", lua_code5)
    self.assertIn("if ((x + y) > 15) then", lua_code5)

  def test_array_indexing_and_loops(self):
    """Verifies that 0-based array indexing routes through bounds-checked Lua helpers."""
    code = """
    func test() {
      let numbers = [10, 20, 30];
      let first = numbers[0];
      var idx = 1;
      let dynamic_elem = numbers[idx];
      for n in numbers {
        let x = n;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local numbers = _sp_const_1", lua_code)
    self.assertIn("_sp_const_1 = {10, 20, 30}", lua_code)
    self.assertIn("local first = _SP_RT._sapphire_array_at_val(numbers, 0)", lua_code)
    self.assertIn("_SP_RT._sapphire_array_at_val(numbers, idx)", lua_code)
    self.assertIn("local _for_arr_1 = numbers", lua_code)
    self.assertIn("for _for_idx_1 = 1, #_for_arr_1 do", lua_code)
    self.assertIn("local n = _for_arr_1[_for_idx_1]", lua_code)

  def test_fixed_size_array_and_first_last(self):
    """Verifies Lua code generation for fixed-size arrays and .first()/.last()."""
    code = """
    func test() {
      let scores: [int; 3] = [10, 20, 30];
      let last = scores.last();
      let first = scores.first();
      var idx = 1;
      let dynamic_val = scores[idx];
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local scores = _sp_const_1", lua_code)
    self.assertIn("_sp_const_1 = {10, 20, 30}", lua_code)
    self.assertIn("_SP_RT._sapphire_array_last_val(scores)", lua_code)
    self.assertIn("_SP_RT._sapphire_array_first_val(scores)", lua_code)
    self.assertIn("_SP_RT._sapphire_array_at_val(scores, idx)", lua_code)

  def test_struct_declaration_and_impl(self):
    """Verifies struct constructor generation, field defaults, static methods, and traits."""
    code = """
    trait Damageable {
      func take_damage(dmg: int);
    }
    struct Item {
      var price: int = 100;
    }
    impl Item {
      func __init__(p: int) {
        self.price = p;
      }
      static func create_default(): Item {
        return Item(100);
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("Item = {}", lua_code)
    self.assertIn("function Item.init(...)", lua_code)
    self.assertIn("Item._init_sapphire", lua_code)
    self.assertIn("Item._new(100)", lua_code)

  def test_constructor_chaining_lua(self):
    """Verifies that constructor chaining emits parent _init_sapphire calls in Lua."""
    code = """
    struct Transform2D {
      var x: float;
      var y: float;
    }
    impl Transform2D {
      func __init__(x: float, y: float) {
        self.x = x;
        self.y = y;
      }
    }
    struct Player: Transform2D {
      var name: String;
    }
    impl Player {
      func __init__(name: String, x: float, y: float): Transform2D(x = x, y = y) {
        self.name = name;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("Transform2D._init_sapphire(self, x, y)", lua_code)

  def test_func_default_params_and_void_return(self):
    """Verifies default parameters and void returns transpile cleanly."""
    code = """
    func compute(x: int, y: int = 5): int {
      if x > 0 {
        return x + y;
      } else {
        return 0;
      }
    }
    func void_action() {
      return;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("if y == nil then y = 5 end", lua_code)
    self.assertIn("return (x + y)", lua_code)
    self.assertIn("return", lua_code)

  def test_arena_scoped_execution(self):
    """Verifies RAII Arena block scoping generates pcall cleanup."""
    code = """
    func run_arena() {
      var local_arena = Arena();
      let val = 42;
      return;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local local_arena = Arena.init()", lua_code)
    self.assertIn("local_arena:destroy()", lua_code)

  def test_literals_unary_and_string_concat(self):
    """Verifies boolean, none, string literals, string concatenation +, and unary ! ops."""
    code = """
    let is_active = false;
    let opt_name: String? = none;
    let greeting = "Hello " + "World";
    var msg = f"Score: {10}";
    let not_active = !is_active;
    """
    lua_code = self._transpile(code)
    self.assertIn("local is_active = false", lua_code)
    self.assertIn("local opt_name = nil", lua_code)
    self.assertIn('"Hello " .. "World"', lua_code)
    self.assertIn("Score: ", lua_code)
    self.assertIn("not is_active", lua_code)

  def test_optional_chaining_and_while_loop(self):
    """Verifies optional chaining and while loops."""
    code = """
    struct Target {
      var hp: int;
    }
    impl Target {
      var func set_hp(val: int = 42) {
        self.hp = val;
      }
    }
    func test_opt_chain(t: Target?) {
      let hp_val = t?.hp;
      var count = 3;
      while count > 0 {
        count -= 1;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn(
      "local hp_val\n  do\n    local _opt_r_1 = t\n    local _opt_res_1 = nil\n    if _opt_r_1 ~= nil then\n      _opt_res_1 = _opt_r_1.hp\n    end\n    hp_val = _opt_res_1\n  end",
      lua_code,
    )
    self.assertNotIn("((function(_r)", lua_code)
    self.assertIn("while (count > 0) do", lua_code)

  def test_optional_chaining_method_call(self):
    """Verifies optional chaining on method calls emits safe guard block."""
    code = """
    struct Target {
      var hp: int;
    }
    impl Target {
      func get_hp(): int {
        return self.hp;
      }
    }
    func test_call(t: Target?): int {
      let val = t?.get_hp();
      return val ?? 0;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn(
      "local val\n  do\n    local _opt_r_1 = t\n    local _opt_res_1 = nil\n    if _opt_r_1 ~= nil then\n      _opt_res_1 = _opt_r_1:get_hp()\n    end\n    val = _opt_res_1\n  end",
      lua_code,
    )
    self.assertNotIn("((function(_r)", lua_code)

  def test_prototypal_inheritance_and_clone_variations(self):
    """Verifies clone node transpilation with arena and without initializer block."""
    code = """
    proto Monster {
      var hp: int;
    }
    func test_clone() {
      var arena = Arena();
      var base = Monster { hp = 100 } in arena;
      var sub = clone base {
        self.hp = 80;
      };
      var sub2 = clone base in arena;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_create_proto_object", lua_code)
    self.assertIn("_clone_helper(base", lua_code)
    self.assertIn("_clone_helper(base, nil, arena)", lua_code)

  def test_multi_hop_nested_struct_cow_lua(self):
    """Verifies multi-hop nested struct Copy-on-Write materializes ancestors in Lua without corrupting prototype."""
    code = """
    struct Stats {
      var hp: int;
    }
    impl Stats {
      var func take_damage(dmg: int) {
        self.hp -= dmg;
      }
    }
    struct Unit {
      var stats: Stats;
    }
    proto Monster {
      var unit: Unit;
    }
    func main() {
      var a = Arena();
      let base = Monster { unit = Unit { stats = Stats { hp = 20 } } } in a;
      var c1 = clone base in a;
      var c2 = clone c1 in a;
      c1.unit.stats.hp = 100;
      c1.unit.stats.take_damage(15);
      c2.unit.stats.hp = 50;
      let res = c1.unit.stats.hp * 10000 + c2.unit.stats.hp * 100 + base.unit.stats.hp;
      print(String.from(res));
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("__ensure_cow", lua_code)
    lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua5.4")
    if lua_bin:
      with tempfile.NamedTemporaryFile(mode="w", suffix=".lua", delete=False, encoding="utf-8") as f:
        f.write(lua_code)
        tmp_lua = f.name
      try:
        proc = subprocess.run([lua_bin, tmp_lua], capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), "855020")
      finally:
        if os.path.exists(tmp_lua):
          os.remove(tmp_lua)

  def test_lambdas_and_struct_initializer_with_arena(self):
    """Verifies single-expression and block lambdas, and struct initializers with arenas."""
    code = """
    struct Point {
      var x: int;
      var y: int;
    }
    func test_init() {
      let pt = Point { x = 10, y = 20 };
      let doubler = (x: int) -> int { return x * 2; };
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("Point._new(10, 20)", lua_code)
    self.assertIn("function(x)", lua_code)
    self.assertIn("return (x * 2)", lua_code)

  def test_export_annotation_lua(self):
    """Verifies that @export("target.path") transpiles to function target.path(...)."""
    code = """
    @export("love.update")
    func update(dt: float) {
      let step = dt;
    }

    @export
    func global_callback() {
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("function love.update(dt)", lua_code)
    self.assertIn("function global_callback()", lua_code)
    self.assertNotIn("local function update", lua_code)

  def test_extern_annotations_lua(self):
    """Verifies bare @extern omits init while @extern('mod') emits require."""
    code = """
    trait Graphics {
      func setColor(r: float);
    }

    struct Love {
      var graphics: Graphics;
    }

    @extern
    var love: Love;

    @extern("host.mod")
    var host_mod: Graphics;
    """
    lua_code = self._transpile(code)
    self.assertNotIn("local love =", lua_code)
    self.assertIn(
      'local host_mod = _SP_RT._sapphire_require_extern("host.mod", "host_mod")',
      lua_code,
    )

  def test_extern_module_import_lua_runtime(self):
    """Verifies @extern('mod') loads a Lua host module and falls back cleanly."""
    lua_bin = (
      shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
    )
    if not lua_bin:
      self.skipTest("No Lua 5.1 / LuaJIT binary installed")

    code = """
    @extern
    trait HostHelper {
      func answer(): int;
    }

    @extern("my_host_mock")
    var host_mock: HostHelper;

    @extern("missing_ambient")
    var ambient_obj: HostHelper;

    func run_checks(): int {
      return host_mock.answer() + ambient_obj.answer();
    }
    """
    lua_code = self._transpile(code)
    with tempfile.TemporaryDirectory() as tmpdir:
      pathlib.Path(tmpdir, "my_host_mock.lua").write_text(
        "return { answer = function(_) return 40 end }\n",
        encoding="utf-8",
      )
      mod_path = pathlib.Path(tmpdir, "entry.lua")
      mod_path.write_text(
        lua_code + "\nprint(run_checks())\n",
        encoding="utf-8",
      )
      harness = (
        f"package.path = {tmpdir!r} .. '/?.lua;' .. package.path\n"
        f"_G.ambient_obj = {{ answer = function(_) return 2 end }}\n"
        f"dofile({str(mod_path)!r})\n"
      )
      proc = subprocess.run(
        [lua_bin, "-e", harness],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
      )
      self.assertEqual(proc.stdout.strip(), "42")

  def test_extern_module_import_lua_propagates_module_error(self):
    """Verifies syntax/runtime errors inside a real host Lua module fail fast."""
    import pathlib
    import shutil
    import subprocess

    lua_bin = (
      shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
    )
    if not lua_bin:
      self.skipTest("No Lua 5.1 / LuaJIT binary installed")

    code = """
    @extern
    trait BrokenHost {
      func ping(): int;
    }

    @extern("broken_host_mod")
    var broken_host: BrokenHost;
    """
    lua_code = self._transpile(code)
    with tempfile.TemporaryDirectory() as tmpdir:
      pathlib.Path(tmpdir, "broken_host_mod.lua").write_text(
        'error("intentional host mock error")\n',
        encoding="utf-8",
      )
      mod_path = pathlib.Path(tmpdir, "entry.lua")
      mod_path.write_text(lua_code, encoding="utf-8")
      proc = subprocess.run(
        [
          lua_bin,
          "-e",
          (
            f"package.path = {tmpdir!r} .. '/?.lua;' .. package.path; "
            f"dofile({str(mod_path)!r})"
          ),
        ],
        capture_output=True,
        text=True,
        timeout=5,
      )
      self.assertNotEqual(proc.returncode, 0)
      self.assertIn("intentional host mock error", proc.stderr)

  def test_extern_module_import_lua_module_ns_and_dev_mode(self):
    """Verifies @extern('mod') respects _MOD spill (>120 vars) and dev_mode."""
    # Large module (>120 top-level vars) should bind @extern("mod") on _MOD.
    filler = "\n".join(f"let v{i}: int = {i};" for i in range(125))
    large_code = (
      """
      @extern
      trait HostApi {
        func ok(): int;
      }

      @extern("pkg.host_api")
      var host_api: HostApi;
      """
      + filler
    )
    large_lua = self._transpile(large_code)
    self.assertIn(
      '_MOD.host_api = _SP_RT._sapphire_require_extern("pkg.host_api", "host_api")',
      large_lua,
    )

    # dev_mode should emit top-level assignment without `local`.
    dev_code = """
    @extern
    trait HostApi {
      func ok(): int;
    }

    @extern("pkg.host_api")
    var host_api: HostApi;
    """
    from sapphire.parser.parse_utils import parse_source as parse_sll_ll

    ast = ASTBuilder().visit(parse_sll_ll(dev_code).tree)
    checker = TypeChecker()
    checker.check(ast)
    self.assertEqual(checker.errors, [])
    dev_lua = LuaTranspiler(
      dev_mode=True, semantic_context=checker.context
    ).transpile(ast)
    self.assertIn(
      '\nhost_api = _SP_RT._sapphire_require_extern("pkg.host_api", "host_api")',
      dev_lua,
    )

  def test_transpile_file_write_error_lua(self):
    """Verifies transpile_file handles Lua target write failure by exiting."""
    with tempfile.TemporaryDirectory() as temp_dir:
      sp_file = os.path.join(temp_dir, "test.sp")
      with open(sp_file, "w", encoding="utf-8") as f:
        f.write("let x: int = 1;\n")
      with self.assertRaises(SystemExit) as cm:
        transpile_file(sp_file, output_file="/invalid_dir_xyz/out.lua", target="lua", quiet=True, raise_on_error=False)
      self.assertEqual(cm.exception.code, 1)

  def test_trait_member_modifiers(self):
    """Verifies parsing and building AST for var and static trait members."""
    code = """
    trait Printable {
      static func create(): Printable;
      var func display(): String;
    }
    """
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    builder = ASTBuilder()
    ast = builder.visit(tree)
    self.assertEqual(ast.declarations[0].members[0].modifier, "static")
    self.assertEqual(ast.declarations[0].members[1].modifier, "var")

  def test_lua_execution_if_available(self):
    """Executes transpiled Lua code using system Lua interpreter if present."""
    lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1")
    if not lua_bin:
      self.skipTest("No Lua interpreter found in system PATH.")
    try:
      test_run = subprocess.run([lua_bin, "-v"], capture_output=True, timeout=2)
      if test_run.returncode != 0:
        self.skipTest("Lua interpreter is not executable in current environment.")
    except Exception:
      self.skipTest("Lua interpreter execution failed.")

    code = """
    func main(): int {
      let x = 10;
      let y = 20;
      let sum = x + y;
      if sum == 30 {
        return 0;
      }
      return 1;
    }
    """
    with tempfile.NamedTemporaryFile(suffix=".sp", mode="w", delete=False) as f:
      f.write(code)
      sp_path = f.name

    lua_path = sp_path[:-3] + ".lua"
    try:
      transpile_file(sp_path, output_file=lua_path, target="lua", quiet=True)
      result = subprocess.run([lua_bin, lua_path], capture_output=True, text=True)
      self.assertEqual(result.returncode, 0)
    finally:
      if os.path.exists(sp_path):
        os.remove(sp_path)
      if os.path.exists(lua_path):
        os.remove(lua_path)


  def test_lua_multi_return_transpilation(self):
    """Verifies Lua transpilation for multi-return functions, declarations, and assignments."""
    code = """
    func get_pos(): float, float {
      return 10.0, 20.0;
    }
    func test() {
      let x, y = get_pos();
      var a, b = 1.0, 2.0;
      a, b = get_pos();
    }
    """
    output = self._transpile(code)
    self.assertIn("local get_pos", output)
    self.assertIn("function get_pos()", output)
    self.assertIn("return 10.0, 20.0", output)
    self.assertIn("local x, y = get_pos()", output)
    self.assertIn("local a, b = 1.0, 2.0", output)
    self.assertIn("a, b = get_pos()", output)

  def test_lua_compound_assignment(self):
    """Verifies Lua transpilation of compound assignment operators."""
    code = """
    func test() {
      var x = 10;
      x += 5;
      var a = 1.0;
      var b = 2.0;
      a, b = 3.0, 4.0;
    }
    """
    output = self._transpile(code)
    self.assertIn("x = x + 5", output)
    self.assertIn("a, b = 3.0, 4.0", output)

  def test_lua_string_enum_transpilation(self):
    """Verifies Lua transpilation for string-backed enums."""
    code = """
    enum Mode {
      Fill = "fill",
      Line = "line",
      Default,
    }
    """
    out = self._transpile(code)
    self.assertIn('local Mode = {', out)
    self.assertIn('Fill = "fill"', out)
    self.assertIn('Line = "line"', out)
    self.assertIn('Default = "Default"', out)

  def test_lua_resource_handle_method_transpilation(self):
    """Verifies Lua transpilation for resource handles with colon vs dot calls."""
    code = """
    trait ImageHandle {
      func draw(x: float, y: float);
    }
    trait Graphics {
      static func rectangle(mode: String, x: float, y: float, w: float, h: float);
    }

    struct Love {
      var graphics: Graphics;
    }

    @extern("love")
    var love: Love;

    @extern("hero")
    var hero_img: ImageHandle;

    func main() {
      love.graphics.rectangle("fill", 10.0, 20.0, 100.0, 50.0);
      hero_img.draw(10.0, 20.0);
    }
    """
    output = self._transpile(code)
    self.assertIn('love.graphics.rectangle("fill", 10.0, 20.0, 100.0, 50.0)', output)
    self.assertIn('hero_img:draw(10.0, 20.0)', output)

  def test_lua_export_method_alias_transpilation(self):
    """Verifies Lua transpilation for trait methods with @export method aliases."""
    code = """
    trait Graphics {
      @export("setColor")
      static func setColorRGBA(r: float, g: float, b: float);
    }
    struct Love {
      var graphics: Graphics;
    }
    @extern("love")
    var love: Love;

    func main() {
      love.graphics.setColorRGBA(1.0, 0.0, 0.0);
    }
    """
    out = self._transpile(code)
    self.assertIn('love.graphics.setColor(1.0, 0.0, 0.0)', out)


  def test_lua_module_import_and_export_transpilation(self):
    """Verifies Lua 5.1 transpilation for module imports and export manifests."""
    code = """
    import lib.love2d.enums;
    import lib.love2d.graphics as gfx;

    export {
      Player,
      create_player,
      enums.DrawMode,
    }

    struct Player {
      var name: String;
    }

    func create_player(name: String): Player {
      return Player { name = name };
    }
    """
    output = self._transpile(code)
    self.assertIn('local enums = require("lib.love2d.enums")', output)
    self.assertIn('local gfx = require("lib.love2d.graphics")', output)
    self.assertIn('local _M = {}', output)
    self.assertIn('_M.Player = Player', output)
    self.assertIn('_M.create_player = create_player', output)
    self.assertIn('_M.DrawMode = enums.DrawMode', output)
    self.assertIn('return _M', output)

  def test_lua_imported_module_function_call(self):
    """Verifies that calling a function on an imported module uses dot syntax, not colon syntax."""
    code = """
    import std.math as math;

    func test(): float {
      return math.min(5.0, 10.0);
    }
    """
    output = self._transpile(code)
    self.assertIn("local math = require(\"std.math\")", output)
    self.assertIn("math.min__float(5.0, 10.0)", output)
    self.assertNotIn("math:min__float(", output)

  def test_lua_preamble_contains_relative_loader(self):
    """Verifies that the Lua preamble includes the dynamic relative module loader hook."""
    output = self._transpile("let x: int = 10;")
    self.assertIn("_sp_install_loader", output)
    self.assertIn("package.searchers or package.loaders", output)
    self.assertIn("relative_loader", output)

  def test_coroutine_transpilation(self):
    """Verifies that Coroutines transpile to Lua coroutine wrappers and execute correctly."""
    code = """
    func count_down(from_val: int): Coroutine<int> {
      var curr = from_val;
      while curr > 0 {
        yield curr;
        curr -= 1;
      }
    }

    func main() {
      var co = count_down(3);
      let v1 = co.step();
      let v2 = co.step();
      let v3 = co.step();
      let done1 = co.is_done();
      let v4 = co.step();
      let done2 = co.is_done();
      co.reset();
      let v_reset = co.step();
    }
    """
    output = self._transpile(code)
    self.assertIn("_Coroutine.create", output)
    self.assertIn("coroutine.yield", output)
    self.assertIn(":step()", output)
    self.assertIn(":is_done()", output)
    self.assertIn(":reset()", output)

    lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1")
    if lua_bin:
      test_driver = output + """
      local co = count_down(3)
      assert(co:step() == 3)
      assert(co:step() == 2)
      assert(co:step() == 1)
      assert(co:step() == nil)
      assert(co:is_done() == true)
      assert(co:step() == nil)
      co:reset()
      assert(co:is_done() == false)
      assert(co:step() == 3)
      """
      with tempfile.NamedTemporaryFile(suffix=".lua", mode="w", delete=False) as f:
        f.write(test_driver)
        tmp_path = f.name
      try:
        proc = subprocess.run([lua_bin, tmp_path], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"Lua execution failed: {proc.stderr}")
      finally:
        os.unlink(tmp_path)

  def test_heap_smart_refs_lua_execution(self):
    """Verifies Ref, SharedRef, and WeakRef execution in Lua backend."""
    code = """
    struct Node {
      var val: int;
    }
    impl Node {
      func double_val(): int {
        return self.val * 2;
      }
    }

    func test_ref(): int {
      let r = Ref(Node { val = 21 });
      return r.double_val();
    }

    func test_shared_ref(): int {
      let s1 = SharedRef(Node { val = 42 });
      let s2 = s1.share();
      let w = s1.downgrade();
      if let active ?= w.upgrade() {
        return active.val;
      }
      return 0;
    }

    func test_shared_from_move(): int {
      var r = Ref(Node { val = 99 });
      let s = SharedRef(move r);
      return s.val;
    }
    """
    lua_code = self._transpile(code)
    lua_bin = shutil.which("lua") or shutil.which("luajit")
    if not lua_bin:
      self.skipTest("Lua binary not found")
    test_driver = f"""
    {lua_code}
    assert(test_ref() == 42, "test_ref failed")
    assert(test_shared_ref() == 42, "test_shared_ref failed")
    assert(test_shared_from_move() == 99, "test_shared_from_move failed")
    """
    with tempfile.NamedTemporaryFile(suffix=".lua", mode="w", delete=False) as f:
      f.write(test_driver)
      tmp_path = f.name
    try:
      proc = subprocess.run([lua_bin, tmp_path], capture_output=True, text=True)
      self.assertEqual(proc.returncode, 0, f"Lua execution failed: {proc.stderr}")
    finally:
      os.unlink(tmp_path)

  def test_dev_mode_hot_reloading(self):
    """Verifies that dev_mode emits reload-safe structs, @on_reload hooks, and watcher checks."""
    code_v1 = """
    var reload_calls: int = 0;

    struct Player {
      var name: String;
    }
    impl Player {
      func get_speed(): int {
        return 10;
      }
    }

    @on_reload
    func on_reload_hook() {
      reload_calls += 1;
    }

    @export("love.update")
    func update(dt: float) {
      let s = 1;
    }
    """
    input_stream = InputStream(code_v1)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    builder = ASTBuilder()
    ast = builder.visit(tree)
    transpiler = LuaTranspiler(dev_mode=True)
    out_v1 = transpiler.transpile(ast)

    self.assertIn("Player = Player or {}", out_v1)
    self.assertIn("_SP_DEV_WATCHER", out_v1)
    self.assertIn("if on_reload_hook then on_reload_hook() end", out_v1)
    self.assertIn("if _SP_DEV_WATCHER then _SP_DEV_WATCHER.check(dt) end", out_v1)

    code_v2 = """
    var reload_calls: int = 0;

    struct Player {
      var name: String;
    }
    impl Player {
      func get_speed(): int {
        return 50;
      }
    }

    @on_reload
    func on_reload_hook() {
      reload_calls += 1;
    }
    """
    input_stream2 = InputStream(code_v2)
    lexer2 = SapphireLexer(input_stream2)
    stream2 = CommonTokenStream(lexer2)
    parser2 = SapphireParser(stream2)
    tree2 = parser2.program()
    builder2 = ASTBuilder()
    ast2 = builder2.visit(tree2)
    transpiler2 = LuaTranspiler(dev_mode=True)
    out_v2 = transpiler2.transpile(ast2)

    lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1")
    if lua_bin:
      # Test in-place method patching at Lua runtime
      test_driver = f"""
      love = {{}}
      {out_v1}
      local p = Player.init({{ name = "Hero" }})
      assert(p:get_speed() == 10)
      assert(reload_calls == 0, "expected @on_reload not to fire on initial load")

      -- Simulate live hot reload chunk execution
      local reload_chunk = assert(loadstring or load)({out_v2!r})
      reload_chunk()

      -- The existing living instance p now receives the updated method get_speed == 50
      assert(p:get_speed() == 50)
      assert(reload_calls == 1, "expected @on_reload to fire once on reload")
      """
      with tempfile.NamedTemporaryFile(suffix=".lua", mode="w", delete=False) as f:
        f.write(test_driver)
        tmp_path = f.name
      try:
        proc = subprocess.run([lua_bin, tmp_path], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"Lua execution failed: {proc.stderr}")
      finally:
        os.unlink(tmp_path)

  def test_dev_mode_import_registration(self):
    """Verifies that import statements in dev_mode register dependencies with _SP_DEV_WATCHER."""
    code = """
    import lib.love2d.graphics;
    """
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    builder = ASTBuilder()
    ast = builder.visit(tree)
    transpiler = LuaTranspiler(dev_mode=True)
    out = transpiler.transpile(ast)
    self.assertIn('_SP_DEV_WATCHER.register_file("lib/love2d/graphics.lua")', out)


  def test_transpile_file_with_imports(self):
    """Verifies that transpile_file recursively transpiles imported module dependencies."""
    with tempfile.TemporaryDirectory() as tmpdir:
      sub_sp = os.path.join(tmpdir, "sub.sp")
      with open(sub_sp, "w") as f:
        f.write("export { item } let item = 42;\n")

      main_sp = os.path.join(tmpdir, "main.sp")
      with open(main_sp, "w") as f:
        f.write("import sub;\n")

      out_lua = os.path.join(tmpdir, "main.lua")
      transpile_file(main_sp, output_file=out_lua, target="lua", quiet=True)
      self.assertTrue(os.path.exists(out_lua))
      sub_lua = os.path.join(tmpdir, "sub.lua")
      self.assertTrue(os.path.exists(sub_lua))

  def test_transpile_file_missing_file(self):
    """Verifies SystemExit on missing file input when raise_on_error=False."""
    with self.assertRaises(SystemExit):
      transpile_file("/non_existent_path_xyz_123.sp", quiet=True, raise_on_error=False)


  def test_lua_match_expression_transpilation(self):
    """Verifies generated Lua code for match expressions."""
    code = """
    enum Status { Ok, NotFound, Error }

    func get_code(s: Status): int {
      let code = match s {
        Status.Ok -> 200,
        Status.NotFound -> {
          yield 404;
        },
        ... -> 500,
      };
      return code;
    }
    """
    output = self._transpile(code)
    self.assertIn("local _subj_", output)
    self.assertIn("if _subj_", output)
    self.assertIn("elseif _subj_", output)
    self.assertIn("else", output)
    self.assertIn("_match_res_", output)

  def test_lua_multi_pattern_match(self):
    """Verifies Lua transpilation for comma-separated multi-pattern match arms."""
    code = """
    func map_key(k: String): String {
      return match k {
        "up", "w" -> "up",
        "down", "s" -> "down",
        ... -> "other",
      };
    }
    """
    output = self._transpile(code)
    self.assertIn('or _subj_', output)
    self.assertIn('== "w"', output)
    self.assertIn('elseif _subj_', output)

    # Match in assignment statement
    assign_code = """
    func test_assign(n: int): int {
      var x = 0;
      x = match n {
        1 -> 10,
        ... -> 20,
      };
      return x;
    }
    """
    lua_out1 = self._transpile(assign_code)
    self.assertIn("x = _match_res_", lua_out1)

    # Match in return statement
    ret_code = """
    func test_ret(n: int): int {
      return match n {
        1 -> 100,
        ... -> 200,
      };
    }
    """
    lua_out2 = self._transpile(ret_code)
    self.assertIn("return _match_res_", lua_out2)

    # Match in expression statement
    stmt_code = """
    func test_stmt(n: int) {
      match n {
        1 -> {},
        ... -> {},
      };
    }
    """
    lua_out3 = self._transpile(stmt_code)
    self.assertIn("if _subj_1 == 1 then", lua_out3)

    # Multi-target assignment with match
    multi_code = """
    func test_multi(n: int): int {
      var a = 0;
      var b = 0;
      a, b = match n { 1 -> 10, ... -> 20 }, 30;
      return a + b;
    }
    """
    lua_out4 = self._transpile(multi_code)
    self.assertIn("_match_res_", lua_out4)

    # Arena destruction inside match return
    arena_ret = """
    proto Item {}
    func test_arena(): int {
      var a = Arena();
      let _item = Item {} in a;
      return match 1 {
        1 -> 10,
        ... -> 20,
      };
    }
    """
    lua_out5 = self._transpile(arena_ret)
    self.assertIn("a:destroy()", lua_out5)

    # Wildcard ...
    wild_code = "func test_w(n: int): int { return match n { ... -> 99 }; }"
    lua_out6 = self._transpile(wild_code)
    self.assertIn("if true then", lua_out6)

    # Compound assignment with match
    comp_code = """
    func test_comp(n: int): int {
      var x = 1;
      x += match n { 1 -> 2, ... -> 3 };
      return x;
    }
    """
    lua_out7 = self._transpile(comp_code)
    self.assertIn("x = x + _match_res_", lua_out7)

    # Direct visitor calls
    from sapphire.code_gen.lua_transpiler import LuaTranspiler
    from sapphire.parser.ast import (
      EllipsisPatternNode,
      LiteralNode,
      MatchCaseNode,
      MatchExprNode,
    )


    lt = LuaTranspiler()
    lt.visit(MatchExprNode(LiteralNode(1, "int"), [MatchCaseNode(EllipsisPatternNode(), LiteralNode(2, "int"))]))
    lt.visit_EllipsisPatternNode(EllipsisPatternNode())
    self.assertIn("_match_res_1", "".join(lt.code))

  def test_lua_map_literal_transpilation(self):
    """Verifies Lua transpilation for map literals and map indexing (without +1 offset)."""
    code = """
    func test() {
      let scores = {"alice": 100, "bob": 95,};
      let score = scores["alice"];
      let arr = [10, 20];
      let elem = arr[0];
    }
    """
    lua_out = self._transpile(code)
    self.assertIn('{["alice"] = 100, ["bob"] = 95}', lua_out)
    self.assertIn('_SP_RT._sapphire_map_at(scores, "alice")', lua_out)
    self.assertIn('_SP_RT._sapphire_array_at_val(arr, 0)', lua_out)

  def test_lua_while_loop(self):
    """Verifies that Lua transpilation emits while loops correctly."""
    code = """
    func test_while() {
      var count = 5;
      while count > 0 {
        count = 0;
      }
    }
    """
    lua_out = self._transpile(code)
    self.assertIn("while (count > 0) do", lua_out)

  def test_lua_map_for_loop(self):
    """Verifies that Lua transpilation lowers non-optional map for-loops to unwrapped pairs()."""
    code = """
    func test_map_for() {
      let m = {"a": 1, "b": 2};
      for k, v in m {
        print(k);
      }
    }
    """
    lua_out = self._transpile(code)
    self.assertIn("local _for_map_1 = m", lua_out)
    self.assertIn("for k, v in _SP_RT._pairs(_for_map_1) do", lua_out)


  def test_lua_string_methods(self):
    """Verifies Lua transpilation of String methods."""
    code = """
    func test_str() {
      let s = "  hello world  ";
      let sz = s.size();
      let emp = s.empty();
      let clean = s.strip();
      let slashed = "///path///".strip("/");
      let low = clean.lower();
      let up = clean.upper();
      let has = clean.contains("world");
      let pos_fwd = clean.find("o");
      let pos = clean.find("o", reverse = true);
      let parts = clean.split(",");
    }
    """
    lua_out = self._transpile(code)
    self.assertIn("local sz = _SP_RT._sapphire_string_size(s)", lua_out)
    self.assertIn("local emp = (#s == 0)", lua_out)
    self.assertIn("local clean = _SP_RT._sapphire_string_strip(s)", lua_out)
    self.assertIn('local slashed = _SP_RT._sapphire_string_strip("///path///", "/")', lua_out)
    self.assertIn("local low = _SP_RT._str_lower(clean)", lua_out)
    self.assertIn("local up = _SP_RT._str_upper(clean)", lua_out)
    self.assertIn('local has = (_SP_RT._str_find(clean, "world", 1, true) ~= nil)', lua_out)
    self.assertIn('local pos_fwd = _SP_RT._sapphire_string_find(clean, "o")', lua_out)
    self.assertIn('local pos = _SP_RT._sapphire_string_find(clean, "o", nil, true)', lua_out)
    self.assertIn('local parts = _SP_RT._sapphire_string_split(clean, ",")', lua_out)

  def test_string_slice_and_assert_lua(self):
    code = """
    func main() {
      let s = "hello world";
      let a = s.slice(0, 5);
      let b = s.slice(6);
      assert(a == "hello");
      assert(b == "world", "expected world");
    }
    """
    lua_out = self._transpile(code)
    self.assertIn("_SP_RT._sapphire_string_slice(s, 0, 5)", lua_out)
    self.assertIn("_SP_RT._sapphire_string_slice(s, 6)", lua_out)
    self.assertIn('if not ((a == "hello")) then', lua_out)
    self.assertIn('_SP_RT._error("assertion failed")', lua_out)
    self.assertIn('if not ((b == "world")) then', lua_out)
    self.assertIn('_SP_RT._error("expected world")', lua_out)

  def test_transpile_with_explicit_args(self):
    """Verifies passing source_file and source_map_builder directly to transpile method."""
    input_stream = InputStream("let x = 10;")
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    builder = ASTBuilder()
    ast = builder.visit(tree)

    transpiler = LuaTranspiler()
    sm_builder = SourceMapBuilder("direct.sp")
    transpiler.transpile(ast, source_file="direct.sp", source_map_builder=sm_builder)
    self.assertEqual(transpiler.source_file, "direct.sp")
    self.assertEqual(transpiler.source_map_builder, sm_builder)

  def test_casting_and_conversions_lua(self):
    """Verifies Lua transpilation of casting (as) and String conversions."""
    code = """
    enum Status { Active = 1 }
    enum LogLevel { Info = "INFO" }

    struct Parent { var hp: int; }
    struct Child: Parent { var mp: int; }

    func test_conv() {
      let f = 10 as float;
      let i = 3.14 as int;
      let b = 1 as bool;
      let s0 = String.from(10);
      let s1 = String.from(42);
      let s2 = String.from(true);

      let p_int = "123".to_int();
      let p_hex = "FF".to_int(radix = 16);
      let p_float = "3.14".to_float();
      let p_bool = "true".to_bool();

      let e1 = Status.from(1);
      let l1 = LogLevel.from("INFO");

      let c = Child { hp = 100, mp = 50 };
      let hp = c.hp;
    }
    """
    lua = self._transpile(code)
    self.assertIn("local f = 10", lua)
    self.assertIn("_SP_RT._sapphire_trunc(3.14)", lua)
    self.assertIn("(1 ~= false and 1 ~= nil and 1 ~= 0)", lua)
    self.assertIn("tostring(10)", lua)
    self.assertIn("tostring(42)", lua)
    self.assertIn("tostring(true)", lua)
    self.assertIn("_SP_RT._sapphire_string_to_int(", lua)
    self.assertIn("_SP_RT._sapphire_string_to_float(", lua)
    self.assertIn("_SP_RT._sapphire_string_to_bool(", lua)
    self.assertIn("_SP_RT._sapphire_enum_from(Status", lua)
    self.assertIn("_SP_RT._sapphire_enum_from(LogLevel", lua)

  def test_implicit_struct_field_and_var_defaults_lua(self):
    """Verifies Lua transpilation of implicit struct field defaults (int=0, float=0.0, bool=false, T?=nil)."""
    code = """
    struct DefaultsTest {
      var i: int;
      var f: float;
      var b: bool;
      var opt: String?;
    }

    func test() {
      var d = DefaultsTest {};
      var local_i: int, local_s: String;
      var local_f: float;
      var local_b: bool;
      var local_opt: String?;
    }
    """
    lua = self._transpile(code)
    self.assertIn("self.i = 0", lua)
    self.assertIn("self.f = 0.0", lua)
    self.assertIn("self.b = false", lua)
    self.assertIn('local local_i, local_s = 0, ""', lua)
    self.assertIn("local local_f = 0.0", lua)
    self.assertIn("local local_b = false", lua)

  def test_array_methods_lua(self):
    """Verifies transpilation of Array built-in methods to Lua."""
    code = """
    func test_array_ops() {
      let nums = [1, 2, 3, 4, 5];
      let sz = nums.size();
      let is_empty = nums.empty();

      let doubled = nums.map(x -> x * 2);
      let evens = nums.filter(x -> x % 2 == 0);
      let sum = nums.reduce(0, (acc, x) -> acc + x);
      let sum_rev = nums.reduce(0, (acc, x) -> acc + x, reverse = true);
      let named_red = nums.reduce(initial = 0, fn = (acc, x) -> acc + x);
      let pos3_red = nums.reduce(0, (acc, x) -> acc + x, true);

      let has_three = nums.contains(3);
      let rev = nums.reverse();
      let sorted_asc = [3, 1, 2].sort();
      let sorted_pos = [3, 1, 2].sort((a, b) -> a - b, true);
      let sorted_named = [3, 1, 2].sort(by = (a, b) -> a - b, reverse = true);
      let got_val = nums.get(1);
      let joined = ["a", "b"].join("-");

      var mut_arr = [10, 20];
      let p_val = mut_arr.push(30);
      let i_val = mut_arr.insert(1, 15);
      let i_named = mut_arr.insert(index = 0, element = 5);
      let pop_val = mut_arr.pop();
      let rem_val = mut_arr.remove(1);
      mut_arr.clear();

      mut_arr.map(x -> x * 2, in_place = true);
      mut_arr.map(fn = x -> x * 2, false);
      mut_arr.filter(x -> x > 4, in_place = true);
      mut_arr.filter(fn = x -> x > 4, false);
      mut_arr.reverse(in_place = true);
      mut_arr.reverse(false);
      mut_arr.sort(in_place = true);
      mut_arr.sort((a, b) -> a - b, false, true);
    }
    """
    lua = self._transpile(code)
    self.assertIn("#nums", lua)
    self.assertIn("(#nums == 0)", lua)
    self.assertIn("_SP_RT._sapphire_array_get_val(nums, 1)", lua)
    self.assertIn("_SP_RT._sapphire_array_map(nums", lua)
    self.assertIn("_SP_RT._sapphire_array_filter(nums", lua)
    self.assertIn("_SP_RT._sapphire_array_reduce(nums, 0", lua)
    self.assertIn("_SP_RT._sapphire_array_contains(nums, 3)", lua)
    self.assertIn("_SP_RT._sapphire_array_reverse(nums)", lua)
    self.assertIn("_SP_RT._sapphire_array_sort(", lua)
    self.assertIn("_SP_RT._sapphire_array_join(", lua)
    self.assertIn("_SP_RT._sapphire_array_push_val(mut_arr, 30)", lua)
    self.assertIn("_SP_RT._sapphire_array_insert(mut_arr, 1, 15)", lua)
    self.assertIn("_SP_RT._sapphire_array_pop(mut_arr)", lua)
    self.assertIn("_SP_RT._sapphire_array_remove(mut_arr, 1)", lua)
    self.assertIn("_SP_RT._sapphire_array_clear(mut_arr)", lua)

  def test_map_methods_lua(self):
    """Verifies Lua transpilation of map built-in methods."""
    code = """
    func main() {
      let m = {"a": 10, "b": 20};
      let sz = m.size();
      let is_empty = m.empty();
      let has_a = m.contains("a");
      let got_a = m.get("a");
      let k_list = m.keys();
      let v_list = m.values();

      var mut_m = {"x": 100};
      let ins_val = mut_m.insert("y", 200);
      let ins_named = mut_m.insert(key = "z", value = 300);
      let rem_val = mut_m.remove("x");
      mut_m.clear();
    }
    """
    lua = self._transpile(code)
    self.assertIn("_sapphire_map_size(m)", lua)
    self.assertIn("_sapphire_map_empty(m)", lua)
    self.assertIn("_sapphire_map_contains(m, \"a\")", lua)
    self.assertIn("_sapphire_map_get(m, \"a\")", lua)
    self.assertIn("_sapphire_map_keys(m)", lua)
    self.assertIn("_sapphire_map_values(m)", lua)
    self.assertIn("_sapphire_map_insert(mut_m, \"y\", 200)", lua)
    self.assertIn("_sapphire_map_insert(mut_m, \"z\", 300)", lua)
    self.assertIn("_sapphire_map_remove(mut_m, \"x\")", lua)
    self.assertIn("_sapphire_map_clear(mut_m)", lua)

  def test_interpolated_string(self):
    """Verifies transpilation of f-strings to Lua string concatenation."""
    code = """
    func main() {
      let name = "Hero";
      let count = 42;
      let msg = f"Hello {name}, count: {count}!";
      let empty_str = f"";
      let single_lit = f"just text";
      let single_expr = f"{count}";
    }
    """
    lua = self._transpile(code)
    self.assertIn(
      '("Hello " .. _SP_RT._tostring(name) .. ", count: " .. _SP_RT._tostring(count) .. "!")',
      lua,
    )
    self.assertIn('local empty_str = ""', lua)
    self.assertIn('local single_lit = "just text"', lua)
    self.assertIn("local single_expr = _SP_RT._tostring(count)", lua)

  def test_interpolated_string_enum_and_nested_quotes_lua(self):
    """Verifies Lua transpilation of enum and nested unescaped quotes in f-strings."""
    code = """
    enum Direction { North = 1, South = 2 }

    func main() {
      let d = Direction.South;
      let s = f"Direction: {d}";
      let m = {"key": 100};
      let s_quote = f"Has key: {m.contains("key")}";
    }
    """
    lua = self._transpile(code)
    self.assertIn('("Direction: " .. _SP_RT._tostring(d))', lua)
    self.assertIn(
      '("Has key: " .. _SP_RT._tostring(_SP_RT._sapphire_map_contains(m, "key")))',
      lua,
    )

  def test_nested_match_expression_transpilation_lua(self):
    """Verifies Lua transpilation of match expressions used inline within sub-expressions."""
    code = """
    func test_nested_match(val: int): int {
      let x = (match val { 1 -> 10, ... -> 20 }) + 5;
      return x;
    }
    """
    lua = self._transpile(code)
    self.assertIn("local _match_res_1 = nil", lua)
    self.assertIn("local x", lua)
    self.assertIn("x = (_match_res_1 + 5)", lua)

  def test_generic_struct_optional_mangling_lua(self):
    """Verifies that generic structs instantiated with optional types generate valid mangled Lua identifiers."""
    code = """
    struct Box<T> {
      var item: T;
    }
    func test_opt_box() {
      let b = Box<int?> { item = none };
    }
    """
    lua = self._transpile(code)
    self.assertIn("Box__Opt_int", lua)

  def test_proto_array_iteration_lua(self):
    """Verifies Lua transpilation unwraps and lowers array iteration to numeric for."""
    code = """
    func test_proto_loop() {
      let tags = ["a", "b"];
      for t in tags {
        let name = t;
      }
    }
    """
    lua = self._transpile(code)
    self.assertIn("local _for_arr_1 = tags", lua)
    self.assertIn("for _for_idx_1 = 1, #_for_arr_1 do", lua)
    self.assertIn("local t = _for_arr_1[_for_idx_1]", lua)

  def test_lift_match_expressions_none_lua(self):
    """Verifies _lift_match_expressions handles None gracefully in Lua transpiler."""
    lt = LuaTranspiler()
    lt._lift_match_expressions(None)

  def test_lua_match_empty_and_multi_yield_inline(self):
    """Verifies Lua transpilation of empty yield and multi-yield inline match expressions."""
    code = """
    func test_yields(val: int): int, int {
      let opt_val: int? = (match val {
        1 -> { yield 10; },
        2 -> { yield; },
        ... -> { yield 30; }
      });
      return match val {
        1 -> { yield 10, 20; },
        ... -> { yield 30, 40; }
      };
    }
    """
    lua = self._transpile(code)
    self.assertIn("_match_res_2_1, _match_res_2_2", lua)
    self.assertNotIn("(table.unpack or unpack)", lua)
    self.assertIn("nil", lua)

  def test_break_and_continue_lua(self):
    """Verifies Lua transpilation of break and continue statements in while and for loops."""
    code = """
    func test_break_continue() {
      var i = 0;
      while i < 10 {
        i += 1;
        if i % 2 == 0 {
          continue;
        }
        if i > 6 {
          break;
        }
      }
    }
    """
    lua = self._transpile(code)
    self.assertIn("repeat", lua)
    self.assertIn("local _break_outer = false", lua)
    self.assertIn("if _break_outer then break end", lua)

  def test_has_continue_node_nested_and_private_attr(self):
    """Verifies _has_continue_node behavior for nested loops and private attributes."""
    from sapphire.code_gen.lua_stmt_emitter import _has_continue_node
    from sapphire.parser.ast import BlockNode


    code_nested = """
    func test_nested() {
      while true {
        while false {
          continue;
        }
      }
    }
    """
    lua = self._transpile(code_nested)
    self.assertIn("while true do", lua)

    b = BlockNode([])
    self.assertFalse(_has_continue_node(b))

  def test_multi_parent_struct_lua(self):
    """Verifies transpilation of multi-parent struct declarations in Lua."""
    code = """
    struct Position {
      var x: int = 10;
      var y: int = 20;
    }
    struct Health {
      var hp: int = 100;
    }
    struct Player: Position, Health {
      var name: String;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_SP_RT._inherit_multi(Player, Position, Health)", lua_code)
    self.assertIn("Position._init_fields(self)", lua_code)
    self.assertIn("Health._init_fields(self)", lua_code)

  def test_range_iteration_lua(self):
    """Verifies transpilation of range() loops in Lua."""
    code = """
    func test_range() {
      var sum = 0;
      for i in range(0, 10, 2) {
        sum += i;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("for i = (0), (10) - 1, 2 do", lua_code)
    self.assertIn("_SP_RT._sapphire_range =", lua_code)

  def test_guard_statement_lua(self):
    """Verifies Lua transpilation of guard statements."""
    code = """
    func test_guard(opt: int?, flag: bool): int {
      guard let x ?= opt; flag && x > 0 else {
        return -1;
      }
      return x * 10;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local _guard_val_1 = opt", lua_code)
    self.assertIn("if _guard_val_1 == nil then", lua_code)
    self.assertIn("return (-1)", lua_code)
    self.assertIn("local x = _guard_val_1", lua_code)
    self.assertIn("if not ((flag and (x > 0))) then", lua_code)

  def test_guard_destructuring_and_clause_node_lua(self):
    """Verifies Lua transpilation of multi-variable destructuring guard and GuardClauseNode visitor."""
    code = """
    func test_destruct(arr: [int]): int {
      guard let a, b = arr else {
        return 0;
      }
      return a + b;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local a = _guard_val_1[1]", lua_code)
    self.assertIn("local b = _guard_val_1[2]", lua_code)

    # Directly visit GuardClauseNode to cover visitor
    clause1 = GuardClauseNode(binding=HeaderBindingNode(is_mutable=False, let_name="x", type_node=None, expr=LiteralNode(1, "int"), is_unwrap=False))
    clause2 = GuardClauseNode(condition=LiteralNode(True, "bool"))
    tr = LuaTranspiler()
    tr.visit_GuardClauseNode(clause1)
    tr.visit_GuardClauseNode(clause2)
    self.assertIn("1", tr.get_output())

  def test_multi_binding_if_statement_lua(self):
    """Verifies Lua transpilation of multi-binding if statements."""
    code = """
    func test_multi_if(opt_a: int?, opt_b: int?, flag: bool): int {
      if let a ?= opt_a; let b ?= opt_b; flag && (a + b > 10) {
        return a + b;
      } else {
        return -1;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local _val_a_1 = opt_a", lua_code)
    self.assertIn("if _val_a_1 ~= nil then", lua_code)
    self.assertIn("local a = _val_a_1", lua_code)
    self.assertIn("local _val_b_1 = opt_b", lua_code)
    self.assertIn("if _val_b_1 ~= nil then", lua_code)
    self.assertIn("local b = _val_b_1", lua_code)
    self.assertIn("if (flag and ((a + b) > 10)) then", lua_code)
    self.assertIn("local _if_ok_1 = false", lua_code)
    self.assertIn("_if_ok_1 = true", lua_code)
    self.assertIn("if not _if_ok_1 then", lua_code)

  def test_multi_binding_if_raii_lifo_cleanup_lua(self):
    """Verifies that multi-binding if cleans up partially acquired resources on failure and all on block exit in Lua."""
    code = """
    struct Resource {
      var name: String;
    }
    impl Resource {
      func __del__() {}
    }

    func get_res(name: String, ok: bool): Resource? {
      if ok {
        return Resource { name = name };
      }
      return none;
    }

    func run_test(ok_a: bool, ok_b: bool, cond: bool) {
      if let a ?= get_res(name = "resA", ok = ok_a);
         let b ?= get_res(name = "resB", ok = ok_b);
         cond {
        let x = 1;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_sapphire_del(b)", lua_code)
    self.assertIn("_sapphire_del(a)", lua_code)

  def test_coroutine_transpilation_and_methods(self):
    """Verifies Lua transpilation of top-level coroutines, struct method coroutines, and yields."""
    code = """
    func zero_param_coro(): Coroutine<void> {
      yield;
    }

    struct GenHolder {
      var val: int;
    }

    impl GenHolder {
      func inst_gen(): Coroutine<int> {
        yield self.val;
      }

      static func stat_gen(): Coroutine<int> {
        yield 42;
      }
    }
    """
    output = self._transpile(code)
    self.assertIn("function zero_param_coro()", output)
    self.assertIn("return _SP_RT._Coroutine.create(_sp_coro_3)", output)
    self.assertIn("_SP_RT._co_yield()", output)
    self.assertIn("function GenHolder:inst_gen()", output)
    self.assertIn("return _SP_RT._Coroutine.create(_sp_coro_1, self)", output)
    self.assertIn("_sp_coro_1 = function(self)", output)
    self.assertIn("function GenHolder.stat_gen()", output)
    self.assertIn("return _SP_RT._Coroutine.create(_sp_coro_2)", output)

    # Directly verify YieldNode with multiple expressions
    transpiler = LuaTranspiler()
    multi_yield = YieldNode(exprs=[LiteralNode(1, "int"), LiteralNode(2, "int")])
    transpiler.visit(multi_yield)
    self.assertIn("_SP_RT._co_yield(1, 2)", transpiler.get_output())

  def test_lua_export_default_explicit(self):
    """Verifies that an explicit 'as default' export emits the primary symbol directly with attached exports."""
    code = """
    export {
      Combat as default,
      CombatResult,
    }

    struct CombatResult {
      var victory: bool;
    }

    struct Combat {
      var turns: int;
    }
    """
    output = self._transpile(code)
    self.assertIn("Combat.Combat = Combat", output)
    self.assertIn("Combat.default = Combat", output)
    self.assertIn("Combat.CombatResult = CombatResult", output)
    self.assertIn("return Combat", output)
    self.assertNotIn("local _M = {}", output)

  def test_lua_export_single_struct_default(self):
    """Verifies that exporting a single struct treats it as the default export."""
    code = """
    export {
      Combat,
    }

    struct Combat {
      var turns: int;
    }
    """
    output = self._transpile(code)
    self.assertIn("Combat.Combat = Combat", output)
    self.assertIn("Combat.default = Combat", output)
    self.assertIn("return Combat", output)
    self.assertNotIn("local _M = {}", output)

  def test_lua_struct_init_positional_and_kwargs(self):
    """Verifies flexible constructor invocation supporting multi-arg positional, single-arg positional, and kwargs."""
    code = """
    struct Combat {
      var rounds: int;
      var debug: bool;
    }

    impl Combat {
      func __init__(rounds: int, debug: bool) {
        self.rounds = rounds;
        self.debug = debug;
      }
    }
    """
    output = self._transpile(code)
    self.assertIn("function Combat.init(...)", output)
    self.assertIn('local _n_args = _SP_RT._select("#", ...)', output)
    self.assertIn("if _n_args > 1 then", output)
    self.assertIn("Combat._init_sapphire(self, ...)", output)
    self.assertIn("elseif _n_args == 1 then", output)
    self.assertIn("Combat._init_sapphire(self)", output)

  def test_lua_plain_struct_positional_and_table(self):
    """Verifies plain data structs support both positional and table initialization."""
    code = """
    struct Point {
      var x: float;
      var y: float;
    }
    """
    output = self._transpile(code)
    self.assertIn("function Point.init(...)", output)
    self.assertIn("if _args[1] ~= nil then self.x = _args[1] end", output)
    self.assertIn("if _args[2] ~= nil then self.y = _args[2] end", output)

  def test_lua_interop_execution(self):
    """Executes transpiled Lua code to verify drop-in require and positional constructor calls from Lua."""
    lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1")
    if not lua_bin:
      self.skipTest("No Lua interpreter found in system PATH.")
    try:
      test_run = subprocess.run([lua_bin, "-v"], capture_output=True, timeout=2)
      if test_run.returncode != 0:
        self.skipTest("Lua interpreter is not executable in current environment.")
    except Exception:
      self.skipTest("Lua interpreter execution failed.")

    code = """
    export {
      Combat as default,
      CombatResult,
    }

    struct CombatResult {
      var victory: bool;
    }

    struct Combat {
      var enemies: int;
      var rounds: int;
      var mode: String;
    }

    impl Combat {
      func __init__(enemies: int, rounds: int, mode: String) {
        self.enemies = enemies;
        self.rounds = rounds;
        self.mode = mode;
      }

      func get_summary(): String {
        return f"{self.enemies}_{self.rounds}_{self.mode}";
      }
    }
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
      sp_file = os.path.join(tmp_dir, "combat.sp")
      lua_file = os.path.join(tmp_dir, "combat.lua")
      with open(sp_file, "w") as f:
        f.write(code)
      transpile_file(sp_file, output_file=lua_file, target="lua", quiet=True)

      test_lua = os.path.join(tmp_dir, "test_interop.lua")
      with open(test_lua, "w") as f:
        f.write("""
        package.path = package.path .. ";./?.lua"
        local Combat = require("combat")
        assert(Combat ~= nil, "Combat module is nil")

        local c1 = Combat.init(5, 10, "hard")
        assert(c1.enemies == 5, "enemies mismatch")
        assert(c1.rounds == 10, "rounds mismatch")
        assert(c1.mode == "hard", "mode mismatch")
        assert(c1:get_summary() == "5_10_hard", "method call failed")

        assert(Combat.CombatResult ~= nil, "CombatResult missing")
        local res = Combat.CombatResult.init({ victory = true })
        assert(res.victory == true, "CombatResult init failed")

        local mod = require("combat")
        local c2 = mod.Combat.init({ enemies = 3, rounds = 7, mode = "easy" })
        assert(c2:get_summary() == "3_7_easy", "kwargs call failed")

        os.exit(0)
        """)
      res = subprocess.run([lua_bin, "test_interop.lua"], cwd=tmp_dir, capture_output=True, text=True)
      self.assertEqual(res.returncode, 0, f"Lua error: {res.stderr}")

  def test_destructor_block_exit_lifo(self):
    """Verifies that destructors are called in reverse order of declaration (LIFO) at block exit."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func test() {
      let r1 = Resource { id = 1 };
      let r2 = Resource { id = 2 };
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_sapphire_del(r2)", lua_code)
    self.assertIn("_sapphire_del(r1)", lua_code)
    # Check LIFO order: r2 destroyed before r1
    idx_r2 = lua_code.index("_sapphire_del(r2)")
    idx_r1 = lua_code.index("_sapphire_del(r1)")
    self.assertLess(idx_r2, idx_r1)

  def test_destructor_return_rvo_elision(self):
    """Verifies that returned identifiers are elided from local destructor calls upon function return."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func create_resource(): Resource {
      let temp = Resource { id = 10 };
      let keep = Resource { id = 20 };
      return keep;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_sapphire_del(temp)", lua_code)
    self.assertNotIn("_sapphire_del(keep)", lua_code)

  def test_destructor_loop_break(self):
    """Verifies that destructors run before break statements in loops."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func loop_test() {
      while true {
        let r = Resource { id = 1 };
        break;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_sapphire_del(r)", lua_code)
    func_idx = lua_code.index("loop_test")
    del_idx = lua_code.index("_sapphire_del(r)", func_idx)
    break_idx = lua_code.index("break\n", func_idx)
    self.assertLess(del_idx, break_idx)

  def test_destructor_return_complex_expression(self):
    """Verifies that non-trivial return expressions evaluate to temporaries before destructors run."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func calc(): int {
      let r = Resource { id = 10 };
      return r.id * 2;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("local _ret_val_1 = ", lua_code)
    self.assertIn("_sapphire_del(r)", lua_code)
    self.assertIn("return _ret_val_1", lua_code)
    ret_calc_idx = lua_code.index("local _ret_val_1 = ")
    del_idx = lua_code.index("_sapphire_del(r)", ret_calc_idx)
    ret_idx = lua_code.index("return _ret_val_1", del_idx)
    self.assertLess(ret_calc_idx, del_idx)
    self.assertLess(del_idx, ret_idx)

  def test_destructor_loop_continue(self):
    """Verifies that destructors run before continue statements in loops."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func loop_test() {
      for i in range(5) {
        let r = Resource { id = i };
        continue;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_sapphire_del(r)", lua_code)
    func_idx = lua_code.index("loop_test")
    del_idx = lua_code.index("_sapphire_del(r)", func_idx)
    break_idx = lua_code.index("break\n", func_idx)
    self.assertLess(del_idx, break_idx)

  def test_destructor_from_function_and_method_call(self):
    """Verifies that variables receiving results from functions/methods returning destructible types are tracked."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
      static func create(): Resource {
        return Resource { id = 1 };
      }
    }
    func make_res(): Resource {
      return Resource { id = 2 };
    }
    func test() {
      let r1 = make_res();
      let r2 = Resource.create();
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_sapphire_del(r1)", lua_code)
    self.assertIn("_sapphire_del(r2)", lua_code)

  def test_destructor_from_variable_assignment(self):
    """Verifies that variables moved from destructible variables are tracked and conditional moves emit drop-flag resets in Lua."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func consume(r: Resource) {}
    func test(cond: bool) {
      let a = Resource { id = 1 };
      if cond {
        let b = move a;
        consume(move b);
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("a = nil", lua_code)
    self.assertIn("_sapphire_del(a)", lua_code)

  def test_destructor_live_var_reassignment(self):
    """Verifies reassigning a live destructible var destroys the prior value first in Lua."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func test() {
      var a = Resource { id = 1 };
      a = Resource { id = 2 };
    }
    """
    lua_code = self._transpile(code)
    test_idx = lua_code.index("function test()")
    test_body = lua_code[test_idx:]
    self.assertGreaterEqual(test_body.count("_sapphire_del(a)"), 2)

  def test_destructor_move_suppresses_source_destructor(self):
    """Verifies moving a resource suppresses destructor on source in Lua."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func test() {
      let a = Resource { id = 1 };
      let b = move a;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_sapphire_del(b)", lua_code)
    self.assertNotIn("_sapphire_del(a)", lua_code)

  def test_destructor_move_into_function_destroys_once_after_call(self):
    """Verifies move into borrowed function destroys source once after call (no leak or double-drop)."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func consume(r: Resource) {}
    func test() {
      let a = Resource { id = 1 };
      consume(move a);
    }
    """
    lua_code = self._transpile(code)
    test_idx = lua_code.index("function test()")
    test_body = lua_code[test_idx:]
    self.assertEqual(test_body.count("_sapphire_del(a)"), 1)
    self.assertLess(test_body.index("consume(a)"), test_body.index("_sapphire_del(a)"))
    self.assertLess(test_body.index("_sapphire_del(a)"), test_body.index("a = nil"))

  def test_destructor_move_reinitialization(self):
    """Verifies reinitializing a moved variable restores its destructor."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func consume(r: Resource) {}
    func test() {
      var a = Resource { id = 1 };
      consume(move a);
      a = Resource { id = 2 };
    }
    """
    lua_code = self._transpile(code)
    test_idx = lua_code.index("function test()")
    test_body = lua_code[test_idx:]
    self.assertIn("_sapphire_del(a)", test_body)

  def test_destructor_inherited_from_parent(self):
    """Verifies that child structs inherit parent destructor tracking."""
    code = """
    struct BaseResource {
      var id: int;
    }
    impl BaseResource {
      func __del__() {}
    }
    struct ChildResource: BaseResource {
      var tag: String;
    }
    func test() {
      let c = ChildResource { id = 1, tag = "test" };
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_sapphire_del(c)", lua_code)

  def test_destructor_optional_unwrapping(self):
    """Verifies that variables unwrapped via `if let x ?= opt` have their destructors called at block exit."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func get_opt(ok: bool): Resource? {
      if ok {
        return Resource { id = 1 };
      }
      return none;
    }
    func test() {
      if let r ?= get_opt(ok = true) {
        let x = r.id;
      }
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_sapphire_del(r)", lua_code)

  def test_destructor_multi_return_destructuring(self):
    """Verifies that multi-return values are both elided on return, and tracked on destructuring assignment."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
    }
    func make_pair(): Resource, Resource {
      let a = Resource { id = 1 };
      let b = Resource { id = 2 };
      return a, b;
    }
    func test() {
      let x, y = make_pair();
    }
    """
    lua_code = self._transpile(code)
    func_pair = lua_code.index("make_pair")
    func_test = lua_code.index("function test()")
    # In make_pair, neither a nor b should be destroyed (both elided by RVO)
    make_pair_code = lua_code[func_pair:func_test]
    self.assertNotIn("_sapphire_del(a)", make_pair_code)
    self.assertNotIn("_sapphire_del(b)", make_pair_code)
    # In test(), both x and y should be destroyed in LIFO order (y then x)
    test_code = lua_code[func_test:]
    self.assertIn("_sapphire_del(y)", test_code)
    self.assertIn("_sapphire_del(x)", test_code)
    self.assertLess(test_code.index("_sapphire_del(y)"), test_code.index("_sapphire_del(x)"))

  def test_coroutine_yield_in_match_statement(self):
    """Verifies Lua transpilation of coroutine yield inside a statement-level match block."""
    code = """
    enum Step { First, Second }

    func gen(s: Step): Coroutine<int> {
      match s {
        Step.First -> {
          yield 10;
        },
        Step.Second -> {
          yield 20;
        },
      };
      yield 30;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("_SP_RT._co_yield(10)", lua_code)
    self.assertIn("_SP_RT._co_yield(20)", lua_code)
    self.assertIn("_SP_RT._co_yield(30)", lua_code)

  def test_transpile_file_with_shared_runtime_module_lua(self):
    """Verifies that transpile_file(use_runtime_module=True) emits _sapphire_runtime.lua and executes cleanly."""
    code = """
    func main() {
      var arr = [1, 2, 3];
      arr.push(4);
      let doubled = arr.map(x -> x * 2);
      print(doubled.join(","));
    }
    """
    with tempfile.TemporaryDirectory() as tmpdir:
      sp_path = os.path.join(tmpdir, "app.sp")
      lua_path = os.path.join(tmpdir, "app.lua")
      with open(sp_path, "w", encoding="utf-8") as f:
        f.write(code)
      transpile_file(sp_path, lua_path, target="lua", quiet=True, use_runtime_module=True)
      rt_path = os.path.join(tmpdir, "_sapphire_runtime.lua")
      self.assertTrue(os.path.exists(rt_path))
      with open(lua_path, encoding="utf-8") as f:
        lua_content = f.read()
      self.assertIn("_sp_load_runtime()", lua_content)
      self.assertNotIn("local function _create_proto_object", lua_content)
      lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua5.4")
      if lua_bin:
        proc = subprocess.run([lua_bin, lua_path], capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), "2,4,6,8")

  def test_lua_runtime_prefers_colocated_over_stale_luapath(self):
    """Verifies _sp_load_runtime() loads colocated _sapphire_runtime.lua before LUA_PATH."""
    import shutil
    import subprocess
    import tempfile
    code = """
    func main() {
      var arr = [1, 2, 3];
      arr.push(4);
      let doubled = arr.map(x -> x * 2);
      print(doubled.join(","));
    }
    """
    with tempfile.TemporaryDirectory() as out_dir, tempfile.TemporaryDirectory() as stale_dir:
      stale_rt = os.path.join(stale_dir, "_sapphire_runtime.lua")
      with open(stale_rt, "w", encoding="utf-8") as f:
        f.write("return {}\n")
      sp_path = os.path.join(out_dir, "app.sp")
      lua_path = os.path.join(out_dir, "app.lua")
      with open(sp_path, "w", encoding="utf-8") as f:
        f.write(code)
      transpile_file(sp_path, lua_path, target="lua", quiet=True, use_runtime_module=True)
      lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua5.4")
      if lua_bin:
        env = os.environ.copy()
        env["LUA_PATH"] = f"{stale_dir}/?.lua;;"
        proc = subprocess.run([lua_bin, lua_path], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), "2,4,6,8")

  def test_lua_imported_module_skips_main_while_direct_run_executes_main(self):
    """Verifies Lua guards main() on imported modules while executing main() on direct run."""
    import shutil
    import subprocess
    import tempfile
    lib_code = """
    export {
      double_val,
    }

    func double_val(x: int): int {
      return x * 2;
    }

    func main() {
      print("LIB_MAIN_RAN");
    }
    """
    app_code = """
    import lib_mod as lm;

    func main() {
      print(f"result={lm.double_val(21)}");
    }
    """
    with tempfile.TemporaryDirectory() as tmpdir:
      lib_sp = os.path.join(tmpdir, "lib_mod.sp")
      app_sp = os.path.join(tmpdir, "app.sp")
      lib_lua = os.path.join(tmpdir, "lib_mod.lua")
      app_lua = os.path.join(tmpdir, "app.lua")
      with open(lib_sp, "w", encoding="utf-8") as f:
        f.write(lib_code)
      with open(app_sp, "w", encoding="utf-8") as f:
        f.write(app_code)
      transpile_file(lib_sp, lib_lua, target="lua", quiet=True, use_runtime_module=True)
      transpile_file(app_sp, app_lua, target="lua", quiet=True, use_runtime_module=True)
      lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua5.4")
      if lua_bin:
        env = os.environ.copy()
        env["LUA_PATH"] = f"{tmpdir}/?.lua;;"
        proc_direct = subprocess.run([lua_bin, lib_lua], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(proc_direct.stdout.strip(), "LIB_MAIN_RAN")
        proc_app = subprocess.run([lua_bin, app_lua], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(proc_app.stdout.strip(), "result=42")

  def test_lua_fstring_formats_arrays_and_maps(self):
    """Verifies Lua f-strings format arrays and maps like Python instead of table: 0x..."""
    import shutil
    import subprocess
    import tempfile
    code = """
    func main() {
      let nums = [1, 2, 3];
      let words = ["a", "b"];
      let empty_arr: [int] = [];
      let nested = [[1, 2], []];
      let opt_arr: [int?] = [1, none, 3];
      let empty_map: [String: int] = {};
      let scores: [String: int] = {"alice": 10};
      let grouped: [String: [int]] = {"k": [4, 5]};
      print(f"{nums}");
      print(f"{words}");
      print(f"{empty_arr}");
      print(f"{nested}");
      print(f"{opt_arr}");
      print(f"{empty_map}");
      print(f"{scores}");
      print(f"{grouped}");
    }
    """
    with tempfile.TemporaryDirectory() as tmpdir:
      sp_path = os.path.join(tmpdir, "fmt.sp")
      lua_path = os.path.join(tmpdir, "fmt.lua")
      with open(sp_path, "w", encoding="utf-8") as f:
        f.write(code)
      transpile_file(sp_path, lua_path, target="lua", quiet=True, use_runtime_module=True)
      lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua5.4")
      if lua_bin:
        proc = subprocess.run([lua_bin, lua_path], capture_output=True, text=True, check=True)
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(
          lines,
          [
            "[1, 2, 3]",
            "['a', 'b']",
            "[]",
            "[[1, 2], []]",
            "[1, None, 3]",
            "{}",
            "{'alice': 10}",
            "{'k': [4, 5]}",
          ],
        )

  def test_defaults_and_base_init_preserve_module_context_lua(self):
    """Verifies _make_expr_transpiler preserves imported_modules, _identifier_map, and constants in defaults/base_inits."""
    code = """
    let STANDING_FRAME: int = 1;

    struct Base {
      var val: int;
    }
    impl Base {
      func __init__(val: int) {
        self.val = val;
      }
    }

    struct Child: Base {
      var frame: int = STANDING_FRAME;
    }
    impl Child {
      func __init__(v: int): Base(val = v + STANDING_FRAME) {}
      func reset(frame: int = STANDING_FRAME): int {
        return self.val + self.frame + frame;
      }
    }

    func global_fn(frame: int = STANDING_FRAME): int {
      return frame * 10;
    }

    func main() {
      let c = Child(v = 5);
      print(f"{c.reset()},{global_fn()}");
    }
    """
    with tempfile.TemporaryDirectory() as tmpdir:
      dep_sp = os.path.join(tmpdir, "helpers.sp")
      with open(dep_sp, "w", encoding="utf-8") as f:
        f.write(
            "export {\n"
            "  STEP,\n"
            "  bonus,\n"
            "}\n"
            "let STEP: int = 3;\n"
            "func bonus(): int {\n"
            "  return 4;\n"
            "}\n"
        )

      main_code = (
          "import helpers;\n"
          + code.replace("func global_fn(frame: int = STANDING_FRAME): int {\n",
                         "struct HelperUser {\n"
                         "  var s: int = helpers.STEP;\n"
                         "}\n"
                         "func global_fn(frame: int = helpers.STEP + helpers.bonus()): int {\n")
      )
      main_sp = os.path.join(tmpdir, "main.sp")
      dep_lua = os.path.join(tmpdir, "helpers.lua")
      main_lua = os.path.join(tmpdir, "main.lua")
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(main_code)

      transpile_file(dep_sp, dep_lua, target="lua", quiet=True)
      transpile_file(main_sp, main_lua, target="lua", quiet=True)
      with open(main_lua, encoding="utf-8") as f:
        main_lua_text = f.read()

      self.assertIn("helpers.STEP", main_lua_text)
      self.assertIn("helpers.bonus()", main_lua_text)
      self.assertNotIn("helpers:bonus()", main_lua_text)

      lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua5.4")
      if lua_bin:
        env = os.environ.copy()
        env["LUA_PATH"] = f"{tmpdir}/?.lua;;"
        proc = subprocess.run([lua_bin, main_lua], capture_output=True, text=True, check=True, env=env)
        self.assertEqual(proc.stdout.strip(), "8,70")

  def test_scoped_buffer_preserves_identifier_map_lua(self):
    """Verifies LuaTranspiler.capture_expr preserves _identifier_map and imported_modules."""
    lt = LuaTranspiler()
    lt.known_structs.add("MyStruct")
    lt.imported_modules.add("mod")
    lt._identifier_map["local_var"] = "_val_local_var"
    lt.emit("root")
    captured = lt.capture_expr(
        CallNode(
            MemberAccessNode(IdentifierNode("mod"), "fn", False),
            [ArgumentNode(None, IdentifierNode("local_var"))],
        )
    )
    self.assertEqual(captured, "mod.fn(_val_local_var)")
    self.assertEqual(lt.get_output(), "root")
    self.assertEqual(lt.current_column, 4)

  def _run_lua_project(self, files: dict[str, str], entry: str = "main.sp") -> str:
    """Transpiles and executes a multi-file Sapphire project via Lua."""
    lua_bin = (
        shutil.which("lua")
        or shutil.which("luajit")
        or shutil.which("lua5.1")
        or shutil.which("lua5.4")
    )
    if not lua_bin:
      self.skipTest("lua interpreter not found in PATH")
    with tempfile.TemporaryDirectory() as tmp_dir:
      tmp_path = pathlib.Path(tmp_dir)
      for rel_path, content in files.items():
        sp_file = tmp_path / rel_path
        sp_file.parent.mkdir(parents=True, exist_ok=True)
        sp_file.write_text(content, encoding="utf-8")
      main_sp = tmp_path / entry
      main_lua = main_sp.with_suffix(".lua")
      for rel_path in files:
        if rel_path != entry:
          mod_sp = tmp_path / rel_path
          transpile_file(
              str(mod_sp),
              output_file=str(mod_sp.with_suffix(".lua")),
              target="lua",
              quiet=True,
          )
      transpile_file(
          str(main_sp),
          output_file=str(main_lua),
          target="lua",
          quiet=True,
      )
      env = os.environ.copy()
      env["LUA_PATH"] = f"{tmp_dir}/?.lua;{tmp_dir}/?/init.lua;" + env.get(
          "LUA_PATH", ""
      )
      res = subprocess.run(
          [lua_bin, str(main_lua)],
          cwd=tmp_dir,
          capture_output=True,
          text=True,
          check=True,
          env=env,
      )
      return res.stdout.strip()

  def test_named_args_skipped_middle_default_and_cross_module_private_lua(self):
    """Verifies skipped middle defaults locally and across modules with private defaults."""
    out = self._run_lua_project({
        "defs.sp": """
        let PRIVATE_DEFAULT_HP: int = 10;

        func create_enemy(id: int, hp: int = PRIVATE_DEFAULT_HP, unit_hp: int = 5): int {
          return id * 100 + hp + unit_hp;
        }

        struct Builder {
          var prefix: int;
        }

        impl Builder {
          func __init__(prefix: int = PRIVATE_DEFAULT_HP) {
            self.prefix = prefix;
          }

          func make_score(a: int, b: int = PRIVATE_DEFAULT_HP, c: int = 1): int {
            return self.prefix + a + b + c;
          }
        }

        export {
          create_enemy,
          Builder,
        }
        """,
        "main.sp": """
        import defs;

        func local_enemy(id: int, hp: int = 10, unit_hp: int = 5): int {
          return id * 100 + hp + unit_hp;
        }

        func main() {
          let r1 = local_enemy(id = 1, unit_hp = 19);
          let r2 = defs.create_enemy(id = 1, unit_hp = 19);
          let b = defs.Builder();
          let r3 = b.make_score(c = 7, a = 2);
          let r4 = defs.Builder(prefix = 3).make_score(a = 1);
          print(f"{r1},{r2},{r3},{r4}");
        }
        """,
    })
    self.assertEqual(out, "129,129,29,15")

  def test_cross_module_optional_sentinels_lua(self):
    """Verifies _SP_UNSET and _SP_NONE sentinels match across compiled Lua modules."""
    out = self._run_lua_project({
        "defs.sp": """
        struct Config {
          var label: String = "default";
          var opt: String? = "fallback";
        }

        func make_label(a: int, mid: String? = none, tail: String? = none): String {
          let m = mid ?? "none";
          let t = tail ?? "none";
          return f"{a}:{m}:{t}";
        }

        func read_opt(c: Config): String {
          return c.opt ?? "was_none";
        }

        export {
          Config,
          make_label,
          read_opt,
        }
        """,
        "main.sp": """
        import defs;

        func main() {
          let s1 = defs.make_label(a = 7, tail = "end");
          let cfg = defs.Config { label = "x", opt = none };
          let s2 = defs.read_opt(cfg);
          print(f"{s1}|{s2}");
        }
        """,
    })
    self.assertEqual(out, "7:none:end|was_none")

  def test_love2d_new_font_sized_export_lua(self):
    """Verifies love.graphics.newFontSized emits love.graphics.newFont(size[, hinting])."""
    code = """
    import lib.love2d.enums;
    import lib.love2d.graphics;
    import lib.love2d.love2d;

    @extern
    var love: love2d.Love;

    func load_fonts(): graphics.Font, graphics.Font {
      let f1 = love.graphics.newFontSized(16);
      let f2 = love.graphics.newFontSized(8, enums.HintingMode.Mono);
      return f1, f2;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("love.graphics.newFont(16)", lua_code)
    self.assertIn("love.graphics.newFont(8, enums.HintingMode.Mono)", lua_code)

  def test_love2d_joystick_module_static_dot_calls_lua(self):
    """Verifies love.joystick module methods emit Lua dot-calls while Joystick methods use colon-calls."""
    code = """
    import lib.love2d.joystick;
    import lib.love2d.love2d;

    @extern
    var love: love2d.Love;

    func inspect_joysticks(): int {
      let count = love.joystick.getJoystickCount();
      let sticks = love.joystick.getJoysticks();
      if count > 0 {
        let first = sticks[0];
        let name = first.getName();
        let pad = first.isGamepad();
        if pad && name != "" {
          return count;
        }
      }
      return 0;
    }
    """
    lua_code = self._transpile(code)
    self.assertIn("love.joystick.getJoystickCount()", lua_code)
    self.assertIn("love.joystick.getJoysticks()", lua_code)
    self.assertNotIn("love.joystick:getJoystickCount()", lua_code)
    self.assertNotIn("love.joystick:getJoysticks()", lua_code)
    self.assertIn(":getName()", lua_code)
    self.assertIn(":isGamepad()", lua_code)

  def test_reordered_named_args_preserve_left_to_right_eval_order_lua(self):
    """Verifies left-to-right side effects across expr, multi-return, and stmt calls."""
    out = self._run_lua_project({
        "main.sp": """
        var log: String = "";

        func step(tag: String, val: int): int {
          log = log + tag;
          return val;
        }

        func pair_calc(a: int, b: int, c: int): int, int {
          return a * 100 + b * 10 + c, a + b + c;
        }

        func record(a: int, b: int = 2, c: int = 3) {
          log = f"{log}[{a},{b},{c}]";
        }

        func main() {
          let x, y = pair_calc(c = step("C", 3), b = step("B", 2), a = step("A", 1));
          record(c = step("Z", 9), a = step("X", 4));
          print(f"{x},{y},{log}");
        }
        """,
    })
    self.assertEqual(out, "123,6,CBAZX[4,2,9]")

  def test_optional_chaining_reordered_named_args_lua(self):
    """Verifies obj?.compute(...) short-circuits on none and preserves eval order otherwise."""
    out = self._run_lua_project({
        "main.sp": """
        var log: String = "";

        func step(n: int): int {
          log = f"{log}{n}";
          return n;
        }

        struct Worker {
          var base: int;
        }

        impl Worker {
          func compute(a: int, b: int = 10, c: int = 20): int {
            return self.base + a * 100 + b * 10 + c;
          }
        }

        func run_none(w: Worker?): int? {
          return w?.compute(c = step(1), a = step(2));
        }

        func main() {
          let w1: Worker? = Worker { base = 1000 };
          let w2: Worker? = none;
          let r1 = w1?.compute(c = step(1), a = step(2));
          w1?.compute(c = step(3), a = step(4));
          let r2 = run_none(w2);
          let has_r2 = r2 != none;
          print(f"{r1 ?? -1},{has_r2},{log}");
        }
        """,
    })
    self.assertEqual(out, "1301,false,1234")

  def test_constructors_base_init_cross_module_and_false_bool_lua(self):
    """Verifies constructor skipped defaults, : Parent(...), cross-module, and false bool."""
    out = self._run_lua_project({
        "shapes.sp": """
        struct Box {
          var w: int;
          var h: int;
          var ok: bool;
        }

        impl Box {
          func __init__(w: int, h: int = 10, ok: bool = true) {
            self.w = w;
            self.h = h;
            self.ok = ok;
          }
        }

        export {
          Box,
        }
        """,
        "main.sp": """
        import shapes;

        var log: String = "";

        func step(tag: String, val: int): int {
          log = log + tag;
          return val;
        }

        struct Base {
          var a: int;
          var b: int;
          var c: int;
        }

        impl Base {
          func __init__(a: int, b: int = 10, c: int = 20) {
            self.a = a;
            self.b = b;
            self.c = c;
          }
        }

        struct Child: Base {
          var d: int;
        }

        impl Child {
          func __init__(x: int, z: int) : Base(c = step("C", z), a = step("A", x)) {
            self.d = 1;
          }
        }

        func main() {
          let b = shapes.Box(ok = false, w = 5);
          let c = Child(z = 7, x = 3);
          print(f"{b.w},{b.h},{b.ok},{c.a},{c.b},{c.c},{log}");
        }
        """,
    })
    self.assertEqual(out, "5,10,false,3,10,7,CA")

  def test_range_named_args_lua(self):
    """Verifies range(stop = 10, step = 2) and range(start = 2, stop = 8) in Lua."""
    out = self._run_lua_project({
        "main.sp": """
        func main() {
          var s1 = "";
          for i in range(stop = 10, step = 2) {
            s1 = f"{s1}{i}";
          }
          var s2 = "";
          for j in range(start = 2, stop = 8) {
            s2 = f"{s2}{j}";
          }
          print(f"{s1}|{s2}");
        }
        """,
    })
    self.assertEqual(out, "02468|234567")

  def test_qualified_ancestor_static_dispatch_cross_module_lua(self):
    """Verifies 3-level cross-module, multi-parent, named-arg, and coroutine ancestor dispatch in Lua."""
    out = self._run_lua_project({
        "entity.sp": """
        struct Entity {
          var hp: int;
        }

        impl Entity {
          var func update(dt: int, bonus: int = 10, mult: int = 2) {
            self.hp = self.hp + dt * mult + bonus;
          }

          func base_tag(): int {
            return self.hp;
          }
        }

        export {
          Entity,
        }
        """,
        "character.sp": """
        import entity;

        struct Character: entity.Entity {
          var shield: int;
        }

        impl Character {
          var func update(dt: int, bonus: int = 10, mult: int = 2) {
            entity.Entity.update(self, mult = mult, dt = dt);
            self.shield = self.shield + 1;
          }
        }

        export {
          Character,
        }
        """,
        "main.sp": """
        import character;

        struct Flyer {
          var alt: int;
        }

        impl Flyer {
          var func glide(d: int) {
            self.alt = self.alt + d;
          }
        }

        struct Enemy: character.Character, Flyer {
          var rage: int;
        }

        impl Enemy {
          var func update(dt: int, bonus: int = 10, mult: int = 2) {
            character.Character.update(self, mult = mult, dt = dt);
            Flyer.glide(self, 3);
            self.rage = character.Character.base_tag(self);
          }
        }

        func main() {
          var e = Enemy { hp = 5, shield = 0, alt = 2, rage = 0 };
          e.update(4, mult = 3);
          print(f"{e.hp},{e.shield},{e.alt},{e.rage}");
        }
        """,
    })
    self.assertEqual(out, "27,1,5,27")

  def test_cross_module_trait_inheritance_and_partial_override_lua(self):
    """Verifies 3-level cross-module transitive trait inheritance and partial overrides in Lua."""
    out = self._run_lua_project({
        "base.sp": """
        trait Greeter {
          func prefix(): String;
          func suffix(): String;
        }

        struct Base {
          var name: String;
        }

        impl Greeter for Base {
          func prefix(): String {
            return "Hello";
          }

          func suffix(): String {
            return self.name;
          }
        }

        export {
          Greeter,
          Base,
        }
        """,
        "mid.sp": """
        import base;

        struct Mid: base.Base {
          var tag: String;
        }

        export {
          Mid,
        }
        """,
        "leaf.sp": """
        import base;
        import mid;

        struct Leaf: mid.Mid {
          var badge: String;
        }

        impl base.Greeter for Leaf {
          func suffix(): String {
            return f"{self.name}:{self.tag}:{self.badge}";
          }
        }

        export {
          Leaf,
        }
        """,
        "main.sp": """
        import base;
        import mid;
        import leaf;

        func greet(g: base.Greeter): String {
          return f"{g.prefix()}-{g.suffix()}";
        }

        func main() {
          let m = mid.Mid { name = "A", tag = "M" };
          let l = leaf.Leaf { name = "B", tag = "M", badge = "L" };
          let s1 = greet(m);
          let s2 = greet(l);
          let s3 = f"{l.prefix()}-{l.suffix()}";
          print(f"{s1}|{s2}|{s3}");
        }
        """,
    })
    self.assertEqual(out, "Hello-A|Hello-B:M:L|Hello-B:M:L")

  def test_cross_module_trait_default_methods_lua(self):
    """Verifies cross-module default trait methods, defining-module lexical scope, and overrides in Lua."""
    out = self._run_lua_project({
        "hooks.sp": """
        let PRIVATE_PREFIX = "HOOK";

        trait Lifecycle {
          func id(): String;

          func label(): String {
            return f"{PRIVATE_PREFIX}:{self.id()}";
          }

          var func on_enter() {}
        }

        export {
          Lifecycle,
        }
        """,
        "main.sp": """
        import hooks;

        struct BaseState {
          var name: String;
          var entered: int = 0;
        }

        impl hooks.Lifecycle for BaseState {
          func id(): String {
            return self.name;
          }
        }

        struct CustomState: BaseState {}

        impl hooks.Lifecycle for CustomState {
          var func on_enter() {
            self.entered += 1;
          }
        }

        func run_hook(var h: hooks.Lifecycle): String {
          h.on_enter();
          return h.label();
        }

        func main() {
          var b = BaseState { name = "base" };
          var c = CustomState { name = "custom" };
          let s1 = run_hook(b);
          let s2 = run_hook(c);
          print(f"{s1}|{s2}|{b.entered},{c.entered}");
        }
        """,
    })
    self.assertEqual(out, "HOOK:base|HOOK:custom|0,1")

  def _run_lua_code(self, lua_code: str, check: bool = True) -> subprocess.CompletedProcess:
    """Executes raw Lua code via the available Lua interpreter."""
    lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1")
    self.assertIsNotNone(lua_bin, "Lua interpreter required to run Lua runtime tests.")
    with tempfile.NamedTemporaryFile(
        suffix=".lua", mode="w", delete=False, encoding="utf-8"
    ) as tmp:
      tmp.write(lua_code)
      tmp_path = tmp.name
    try:
      proc = subprocess.run(
          [lua_bin, tmp_path],
          capture_output=True, text=True, timeout=10,
      )
      if check and proc.returncode != 0:
        self.fail(f"Lua execution failed:\n{proc.stderr}\nCode:\n{lua_code[-1000:]}")
      return proc
    finally:
      os.unlink(tmp_path)

  def test_lua_oob_array_and_missing_map_key_panic(self):
    """Verifies dynamic OOB array access and missing map key access panic in Lua."""
    arr_code = """
    func main() {
      let arr = [1, 2, 3];
      var i = 5;
      let v = arr[i];
      print(String.from(v));
    }
    """
    arr_lua = self._transpile(arr_code)
    arr_proc = self._run_lua_code(arr_lua, check=False)
    self.assertNotEqual(arr_proc.returncode, 0)
    self.assertIn("out of bounds", arr_proc.stderr.lower())

    map_code = """
    func main() {
      let m = {"a": 1};
      let v = m["missing"];
      print(String.from(v));
    }
    """
    map_lua = self._transpile(map_code)
    map_proc = self._run_lua_code(map_lua, check=False)
    self.assertNotEqual(map_proc.returncode, 0)
    self.assertIn("keyerror", map_proc.stderr.lower())

  def test_lua_export_function_as_default_and_bijective_keyword_mangling(self):
    """Verifies `export { fn as default }` does not index a function and `end` vs `end_` never collide."""
    code = """
    export {
      helper as default,
      end,
      end_,
    }

    func helper(x: int): int {
      return x * 2;
    }

    func end(a: int, b: int): int {
      return a + b;
    }

    func end_(v: int): int {
      return v + 100;
    }
    """
    lua_mod = self._transpile(code)
    driver = (
        "local mod = (function()\n"
        f"{lua_mod}\n"
        "end)()\n"
        "print(mod.default(5), mod.end_(2, 3), mod.end__(7))\n"
    )
    proc = self._run_lua_code(driver)
    self.assertEqual(proc.stdout.strip().split(), ["10", "5", "107"])

  def test_lua_dev_mode_preserves_false_global(self):
    """Verifies dev_mode=True preserves pre-existing boolean `false` module globals across hot reload."""
    code = """
    var flag: bool = true;
    """
    lexer = SapphireLexer(InputStream(code))
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    ast = ASTBuilder().visit(parser.program())
    TypeChecker().check(ast)
    lua_code = LuaTranspiler(dev_mode=True).transpile(ast)
    driver = (
        "flag = false\n"
        f"{lua_code}\n"
        "print(tostring(flag))\n"
    )
    proc = self._run_lua_code(driver)
    self.assertEqual(proc.stdout.strip(), "false")

  def test_lua_dev_mode_refreshes_let_constants_and_preserves_var_state(self):
    """Verifies dev_mode refreshes top-level `let` constants while preserving `var` state."""
    code_v1 = """
    let SPEED: float = 140.0;
    var score: int = 0;
    var active_id: int?;
    """
    code_v2 = """
    let SPEED: float = 280.0;
    var score: int = 0;
    var active_id: int?;
    """

    def _compile_dev(src: str) -> str:
      lexer = SapphireLexer(InputStream(src))
      parser = SapphireParser(CommonTokenStream(lexer))
      ast = ASTBuilder().visit(parser.program())
      TypeChecker().check(ast)
      return LuaTranspiler(dev_mode=True).transpile(ast)

    out_v1 = _compile_dev(code_v1)
    out_v2 = _compile_dev(code_v2)
    self.assertIn("SPEED = 140.0", out_v1)
    self.assertNotIn("if SPEED == nil", out_v1)
    self.assertIn("if score == nil then score = 0 end", out_v1)
    self.assertIn("if active_id == nil then active_id = nil end", out_v1)

    driver = (
      f"assert((loadstring or load)({out_v1!r}))()\n"
      "score = 42\n"
      "active_id = 7\n"
      f"assert((loadstring or load)({out_v2!r}))()\n"
      'print(string.format("%.1f,%d,%d", SPEED, score, active_id))\n'
    )
    proc = self._run_lua_code(driver)
    self.assertEqual(proc.stdout.strip(), "280.0,42,7")

  def test_lua_200_local_limit_stress(self):
    """Verifies _SP_RT consolidation and @test filtering keep large modules under Lua 5.1's 200-local limit."""
    lines = []
    for i in range(175):
      lines.append(f"func fn_{i}(): int {{ return {i}; }}")
    for i in range(30):
      lines.append(f"@test\nfunc test_fn_{i}() {{ let x = fn_{i}(); }}")
    lines.append("func main() { print(String.from(fn_0() + fn_174())); }")
    source = "\n".join(lines)
    lua_code = self._transpile(source)
    self.assertNotIn("test_fn_0", lua_code)
    proc = self._run_lua_code(lua_code)
    self.assertEqual(proc.stdout.strip(), "174")

  def test_lua_sourcemap_demangler_percent_escaping(self):
    """Verifies LUA_SOURCEMAP_DEMANGLER escapes `%` characters before gsub replacement."""
    from sapphire.code_gen.lua_runtime import LUA_SOURCEMAP_DEMANGLER
    chunk_src = (
      'local _SP_LINE_MAP = { [10] = { file = "app.sp", line = 42, text = "let s = 100% %1" } }\n'
      f"{LUA_SOURCEMAP_DEMANGLER}\n"
      'local msg = "app.lua:10: error 100% failed %s %1"\n'
      "print(_sapphire_demangle_traceback(msg))\n"
    )
    driver = f'local fn = assert((loadstring or load)({chunk_src!r}, "@app.lua"))\nfn()\n'
    proc = self._run_lua_code(driver)
    self.assertIn("app.sp:42: (at app.lua:10) -> `let s = 100% %1`", proc.stdout.strip())
    self.assertIn("error 100% failed %s %1", proc.stdout.strip())

  def test_cross_module_static_let_and_deep_struct_copy_lua(self):
    """Verifies cross-module static let constants and deep value-struct copy in Lua."""
    lua_bin = shutil.which("lua5.1") or shutil.which("lua")
    if not lua_bin:
      self.skipTest("lua5.1 / lua binary not found")

    with tempfile.TemporaryDirectory() as tmpdir:
      consts_sp = os.path.join(tmpdir, "combat_consts.sp")
      main_sp = os.path.join(tmpdir, "main_mod.sp")
      with open(consts_sp, "w", encoding="utf-8") as f:
        f.write(
          "export { CombatConstants, Inner, Unit, TEMPLATE }\n"
          "struct CombatConstants {\n"
          "  static let SPEED_THRESHOLD = 5;\n"
          "}\n"
          "struct Inner { var hp: int = 20; }\n"
          "struct Unit { var inner: Inner = Inner {}; }\n"
          "let TEMPLATE = Unit {};\n"
        )
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(
          "import combat_consts;\n"
          "func main() {\n"
          "  var copy_a = copy combat_consts.TEMPLATE;\n"
          "  copy_a.inner.hp = 7;\n"
          "  let res = combat_consts.CombatConstants.SPEED_THRESHOLD +\n"
          "            copy_a.inner.hp + combat_consts.TEMPLATE.inner.hp;\n"
          "  print(String.from(res));\n"
          "}\n"
        )

      out_lua = os.path.join(tmpdir, "main_mod.lua")
      transpile_file(main_sp, output_file=out_lua, target="lua", quiet=True)
      lib_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "lib")
      )
      env = dict(os.environ)
      env["LUA_PATH"] = (
        f"{tmpdir}/?.lua;{lib_path}/?.lua;{lib_path}/?/init.lua;;"
      )
      proc = subprocess.run(
        [lua_bin, out_lua],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
      )
      self.assertEqual(proc.returncode, 0, proc.stderr)
      # 5 + 7 + 20 = 32
      self.assertEqual(proc.stdout.strip(), "32")

  def test_deep_copy_preserves_proto_handle_identity_lua(self):
    """Verifies recursive value-struct copy isolates nested value structs while preserving proto handles."""
    source = """
    proto Node {
      var tag: int = 10;
    }
    struct Inner {
      var hp: int = 20;
    }
    struct Holder {
      var inner: Inner = Inner {};
      var handle: Node;
    }
    func main() {
      var arena = Arena();
      let n = Node {} in arena;
      var h1 = Holder { handle = n };
      var h2 = copy h1;
      h2.inner.hp = 5;
      h2.handle.tag = 99;
      // h1.inner.hp (20) + h2.inner.hp (5) + h1.handle.tag (99) = 124
      print(String.from(h1.inner.hp + h2.inner.hp + h1.handle.tag));
    }
    """
    lua_code = self._transpile(source)
    proc = self._run_lua_code(lua_code)
    self.assertEqual(proc.stdout.strip(), "124")

  def test_lua_200_local_module_spillover(self):
    """Verifies modules with >120 top-level decls spill into local _MOD = {}."""
    funcs = "\n".join(
      f"func f{i}(x: int): int {{ return x + {i}; }}" for i in range(210)
    )
    source = f"""
    enum Tag {{ A = 1, B = 2 }}
    let BASE: int = 10;
    struct Box {{ var v: int; }}
    {funcs}
    func main() {{
      let b = Box {{ v = BASE + (Tag.B as int) }};
      let r = f0(b.v) + f209(1);
      print(String.from(r));
    }}
    """
    lua_code = self._transpile(source)
    self.assertIn("local _MOD = {}", lua_code)
    proc = self._run_lua_code(lua_code)
    self.assertEqual(proc.stdout.strip(), "222")

  def test_lua_unboxed_multi_return_fixed_arity_opt_defaults_and_raii(self):
    """Verifies unboxed multi-return with RAII, fixed-arity opt defaults, and
    elided diamond destructor guards on non-diamond structs.
    """
    source = """
    var drops: int = 0;
    struct Guard { var id: int; }
    impl Guard {
      func __del__() { drops += self.id; }
    }
    func pair(x: int): int, int { return x + 1, x + 2; }
    func with_guard(x: int): int, int {
      let g = Guard { id = x };
      return pair(x);
    }
    func add_opt(a: int, b: int? = 42): int {
      return a + (b ?? 0);
    }
    func main() {
      let a, b = with_guard(10);
      let c1 = add_opt(1);
      let c2 = add_opt(1, none);
      let c3 = add_opt(1, 5);
      print(String.from(a + b + drops + c1 + c2 + c3));
    }
    """
    from sapphire.code_gen.lua_runtime import LUA_RUNTIME_PREAMBLE

    lua_code = self._transpile(source)
    user_lua = lua_code.replace(LUA_RUNTIME_PREAMBLE, "", 1)
    self.assertNotIn("(table.unpack or unpack)", lua_code)
    self.assertIn("function add_opt(a, b)", lua_code)
    self.assertNotIn("_sapphire_destroyed_classes_", user_lua)
    proc = self._run_lua_code(lua_code)
    # a=11, b=12, drops=10, c1=43, c2=1, c3=6 -> 83
    self.assertEqual(proc.stdout.strip(), "83")

  def test_lua_sourcemap_demangler_installs_errorhandler_once(self):
    """Verifies LUA_SOURCEMAP_DEMANGLER wraps love.errorhandler only once."""
    from sapphire.code_gen.lua_runtime import LUA_SOURCEMAP_DEMANGLER

    driver = (
      "local calls = 0\n"
      "love = { errorhandler = function(m) calls = calls + 1; return m end }\n"
      'local _SP_LINE_MAP = { [1] = { file = "a.sp", line = 1, text = "" } }\n'
      f"{LUA_SOURCEMAP_DEMANGLER}\n"
      "local first_fn = love.errorhandler\n"
      f"{LUA_SOURCEMAP_DEMANGLER}\n"
      "assert(love.errorhandler == first_fn, 'wrapped twice')\n"
      'love.errorhandler("boom")\n'
      "print(calls)\n"
    )
    proc = self._run_lua_code(driver)
    self.assertEqual(proc.stdout.strip().splitlines()[-1], "1")

  def test_lua_sourcemap_demangler_wraps_love_errhand_fallback(self):
    """Verifies Love2D 11.x love.errhand fallback when love.errorhandler is nil."""
    from sapphire.code_gen.lua_runtime import LUA_SOURCEMAP_DEMANGLER

    chunk_src = (
      'local _SP_LINE_MAP = { [42] = { file = "game.sp", line = 175, text = "let d = drones[99];" } }\n'
      f"{LUA_SOURCEMAP_DEMANGLER}\n"
    )
    driver = (
      "local captured = nil\n"
      "love = { errhand = function(m) captured = m; return m end }\n"
      f'assert((loadstring or load)({chunk_src!r}, "@main.lua"))()\n'
      "assert(type(love.errorhandler) == 'function', 'errorhandler not installed')\n"
      "local first_fn = love.errorhandler\n"
      f'assert((loadstring or load)({chunk_src!r}, "@main.lua"))()\n'
      "assert(love.errorhandler == first_fn, 'wrapped twice')\n"
      'love.errorhandler("main.lua:42: Array index out of bounds")\n'
      'print("CAPTURED=" .. tostring(captured))\n'
    )
    proc = self._run_lua_code(driver)
    self.assertIn("game.sp:175: Array index out of bounds", proc.stdout)
    self.assertIn("(at main.lua:42)", proc.stdout)
    self.assertIn("-> `let d = drones[99];`", proc.stdout)
    self.assertNotIn("stack traceback:", proc.stdout)

  def test_lua_sourcemap_demangler_updates_map_on_hot_reload(self):
    """Verifies reloading @main.lua refreshes _G._SP_LINE_MAPS for the installed hook."""
    from sapphire.code_gen.lua_runtime import LUA_SOURCEMAP_DEMANGLER

    chunk_v1 = (
      'local _SP_LINE_MAP = { [42] = { file = "game.sp", line = 10, text = "old_line();" } }\n'
      f"{LUA_SOURCEMAP_DEMANGLER}\n"
    )
    chunk_v2 = (
      'local _SP_LINE_MAP = { [42] = { file = "game.sp", line = 175, text = "let x = drones[99];" } }\n'
      f"{LUA_SOURCEMAP_DEMANGLER}\n"
    )
    driver = (
      "local captured = nil\n"
      "love = { errhand = function(m) captured = m; return m end }\n"
      f'assert((loadstring or load)({chunk_v1!r}, "@main.lua"))()\n'
      f'assert((loadstring or load)({chunk_v2!r}, "@main.lua"))()\n'
      'love.errorhandler("main.lua:42: boom")\n'
      'print("CAPTURED=" .. tostring(captured))\n'
    )
    proc = self._run_lua_code(driver)
    self.assertIn("game.sp:175: boom", proc.stdout)
    self.assertIn("(at main.lua:42)", proc.stdout)
    self.assertIn("-> `let x = drones[99];`", proc.stdout)
    self.assertNotIn("old_line();", proc.stdout)

  def test_lua_sourcemap_demangler_formats_clean_love_error_without_duplicates(self):
    """Verifies Love2D crash text strips runtime prefix and omits raw Lua/boot noise."""
    from sapphire.code_gen.lua_runtime import LUA_SOURCEMAP_DEMANGLER

    chunk_src = (
      'local _SP_LINE_MAP = {\n'
      '  [120] = { file = "game.sp", line = 55, text = "let x = arr[99];" },\n'
      '  [432] = { file = "game.sp", line = 175, text = "step();" },\n'
      '}\n'
      "local orig_tb = debug.traceback\n"
      "debug.traceback = function()\n"
      '  return "stack traceback:\\n'
      '\\t[love \\"boot.lua\\"]:352: in function <[love \\"boot.lua\\"]:348>\\n'
      '\\t[C]: in function \'_error\'\\n'
      '\\t_sapphire_runtime.lua:1194: in function \'_sapphire_array_at_val\'\\n'
      '\\tmain.lua:120: in function \'step\'\\n'
      '\\tmain.lua:432: in function \'update\'\\n'
      '\\t[love \\"callbacks.lua\\"]:162: in function <[love \\"callbacks.lua\\"]:144>"\n'
      "end\n"
      f"{LUA_SOURCEMAP_DEMANGLER}\n"
      "debug.traceback = orig_tb\n"
    )
    driver = (
      "local captured = nil\n"
      "love = { errhand = function(m) captured = m; return m end }\n"
      "local orig_tb = debug.traceback\n"
      f'assert((loadstring or load)({chunk_src!r}, "@main.lua"))()\n'
      "debug.traceback = function()\n"
      '  return "stack traceback:\\n'
      '\\t[love \\"boot.lua\\"]:352: in function <[love \\"boot.lua\\"]:348>\\n'
      '\\t[C]: in function \'_error\'\\n'
      '\\t_sapphire_runtime.lua:1194: in function \'_sapphire_array_at_val\'\\n'
      '\\tmain.lua:120: in function \'step\'\\n'
      '\\tmain.lua:432: in function \'update\'\\n'
      '\\t[love \\"callbacks.lua\\"]:162: in function <[love \\"callbacks.lua\\"]:144>"\n'
      "end\n"
      'love.errorhandler("_sapphire_runtime.lua:1194: Array index out of bounds: 99 (size 4)")\n'
      "debug.traceback = orig_tb\n"
      'print(captured)\n'
    )
    proc = self._run_lua_code(driver)
    out = proc.stdout
    self.assertIn("game.sp:55: Array index out of bounds: 99 (size 4)", out)
    self.assertIn("-> `let x = arr[99];`", out)
    self.assertIn("Sapphire Traceback", out)
    self.assertIn("game.sp:55: in function 'step' (at main.lua:120)", out)
    self.assertIn("game.sp:175: in function 'update' (at main.lua:432)", out)
    self.assertNotIn("stack traceback:", out)
    self.assertNotIn('[love "boot.lua"]', out)
    self.assertNotIn('[love "callbacks.lua"]', out)
    self.assertNotIn("_sapphire_runtime.lua:1194", out)

  def test_lua_sourcemap_demangler_does_not_misattribute_runtime_or_love_frames(self):
    """Verifies runtime and Love2D internal frames never fall back to main.lua's map."""
    from sapphire.code_gen.lua_runtime import LUA_SOURCEMAP_DEMANGLER

    chunk_src = (
      'local _SP_LINE_MAP = { [10] = { file = "game.sp", line = 5, text = "let wrong = 1;" } }\n'
      f"{LUA_SOURCEMAP_DEMANGLER}\n"
      'local msg = "_sapphire_runtime.lua:10: OOB\\n'
      '\\t[love \\"callbacks.lua\\"]:10: in function \'handler\'\\n'
      '\\tother.lua:10: in function \'helper\'\\n'
      '\\tmain.lua:10: in function \'update\'"\n'
      "print(_sapphire_demangle_traceback(msg))\n"
    )
    driver = f'assert((loadstring or load)({chunk_src!r}, "@main.lua"))()\n'
    proc = self._run_lua_code(driver)
    out = proc.stdout
    self.assertIn("_sapphire_runtime.lua:10: OOB", out)
    self.assertIn('[love "callbacks.lua"]:10: in function \'handler\'', out)
    self.assertIn("other.lua:10: in function 'helper'", out)
    self.assertIn("game.sp:5: (at main.lua:10) -> `let wrong = 1;`", out)
    self.assertEqual(out.count("game.sp:5:"), 1)

  def test_diamond_imports_and_cross_module_trait_collections_lua(self):
    """Verifies diamond imports, cross-module trait collections, and var trait mutation in Lua."""
    files = {
        "shared.sp": """
        export {
          Kind,
          Worker,
        }

        enum Kind {
          Alpha,
          Beta,
        }

        trait Worker {
          func score(): int;
          var func boost(delta: int);
        }
        """,
        "left.sp": """
        import shared;

        export {
          LeftWorker,
        }

        struct LeftWorker {
          var val: int;
        }

        impl shared.Worker for LeftWorker {
          func score(): int {
            return self.val;
          }

          var func boost(delta: int) {
            self.val += delta;
          }
        }
        """,
        "right.sp": """
        import shared;

        export {
          RightWorker,
        }

        struct RightWorker {
          var val: int;
        }

        impl shared.Worker for RightWorker {
          func score(): int {
            return self.val * 2;
          }

          var func boost(delta: int) {
            self.val += delta;
          }
        }
        """,
        "main.sp": """
        import left;
        import right;
        import shared;

        func boost_worker(var w: shared.Worker, d: int) {
          w.boost(d);
        }

        func main() {
          var workers: [shared.Worker] = [
            left.LeftWorker { val = 10 },
            right.RightWorker { val = 5 },
          ];
          var by_kind: [shared.Kind: shared.Worker] = {
            shared.Kind.Alpha: left.LeftWorker { val = 3 },
            shared.Kind.Beta: right.RightWorker { val = 4 },
          };
          if var w ?= by_kind.get(shared.Kind.Alpha) {
            boost_worker(w, 7);
          }
          var total = 0;
          for w in workers {
            total += w.score();
          }
          total += by_kind[shared.Kind.Alpha].score();
          total += by_kind[shared.Kind.Beta].score();
          // 10 + 10 + 10 + 8 = 38
          print(f"{total}");
        }
        """,
    }
    out = self._run_lua_project(files)
    self.assertEqual(out, "38")

  def test_reexport_symbol_execution_lua(self):
    """Verifies module re-exports (`export { sub.Sym }`) execute cleanly on Lua 5.1."""
    files = {
        "leaf.sp": """
        export {
          compute,
        }

        func compute(x: int): int {
          return x * 3 + 1;
        }
        """,
        "mid.sp": """
        import leaf;

        export {
          leaf.compute,
        }
        """,
        "main.sp": """
        import mid;

        func main() {
          print(f"{mid.compute(14)}");
        }
        """,
    }
    out = self._run_lua_project(files)
    self.assertEqual(out, "43")


# ---------------------------------------------------------------------------
# End-to-end integration tests
# ---------------------------------------------------------------------------

_E2E_DIR = pathlib.Path(__file__).parent.parent.parent / "testing" / "e2e"
_FIXTURES_DIR = _E2E_DIR


class TestSharedFixtures(unittest.TestCase):
  """Transpiles each shared .sp e2e test with LuaTranspiler and verifies output.

  Two levels of verification are performed:

  1. **Transpilation succeeds** — the test file must produce Lua output without
     raising `NotImplementedError` from `generic_visit`. This confirms
     that the Lua backend covers every AST node used by the test file.

  2. **Execution matches expectations** (optional) — if a Lua 5.1+ binary is
     available in `PATH`, the generated Lua is executed and the return value
     of each `@test` function is compared against the shared ground truth in
     `testing/e2e/_expectations.py`. Skipped automatically when Lua is
     not installed.

  This class is structurally mirrored by `TestSharedFixtures` in
  `python_transpiler_test.py`.
  """

  @classmethod
  def _load_expectations(cls):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_expectations", _E2E_DIR / "_expectations.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.EXPECTATIONS

  def _transpile_fixture(
      self, source: str, source_file_path: str | None = None
  ) -> str:
    """Parse *source* and return the generated Lua code string."""
    from sapphire.parser.ast_builder import ASTBuilder as _Builder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer as _Lexer
    from sapphire.parser.gen.SapphireParser import SapphireParser as _Parser
    from sapphire.semantics.type_checker import TypeChecker as _Checker


    input_stream = InputStream(source)
    lexer = _Lexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = _Parser(stream)
    tree = parser.program()
    ast = _Builder().visit(tree)
    checker = _Checker(source_file_path=source_file_path)
    checker.check(ast)
    if checker.errors:
      raise AssertionError(f"Type errors in fixture:\n{source}\nErrors: {checker.errors}")
    self._last_imported_sessions = checker._imported_module_sessions
    return LuaTranspiler(
        test_mode=True, semantic_context=checker.context
    ).transpile(ast)

  def test_lua_if_let_destructuring_and_optional_method_args(self):
    """Verifies multi-binding if-let tuple destructuring, RAII if-let bindings, and optional method arguments."""
    code = """
    struct Resource {
      var id: int;
    }
    impl Resource {
      func __del__() {}
      func add(a: int, b: int): int {
        return self.id + a + b;
      }
    }

    func maybe_pair(ok: bool): [int]? {
      if ok {
        return [2, 3];
      }
      return none;
    }

    func test_edges(): int {
      var opt_res: Resource? = Resource { id = 10 };
      let sum_opt = opt_res?.add(4, 5) ?? 0;

      var acc = sum_opt;
      if let a, b ?= maybe_pair(true); a > 0 {
        acc = acc + a + b;
      }
      if let r = Resource { id = 1 }; r.id > 0 {
        acc = acc + r.id;
      }
      if let x = 5; let p1, p2 ?= maybe_pair(true) {
        acc = acc + x + p1 + p2;
      }
      return acc;
    }
    """
    lua_code = self._transpile_fixture(code)
    self.assertIn("_val_a", lua_code)
    self.assertIn(":add(4, 5)", lua_code)
    self.assertIn("_sapphire_del(r)", lua_code)

  def test_host_interop_extern_trait_export_and_on_reload(self):
    """Verifies trait-typed @extern var, reassignment, @export in trait impl, and @on_reload."""
    code = """
    trait Bridge {
      func compute(x: int): int;
    }

    @extern var ext_bridge: Bridge;
    var reload_count: int = 0;

    struct MockBridge {
      var factor: int = 3;
    }

    impl Bridge for MockBridge {
      @export("compute")
      func compute(x: int): int {
        return x * self.factor;
      }

      static func make_default(): MockBridge {
        return MockBridge { factor = 4 };
      }
    }

    @on_reload
    func handle_reload() {
      reload_count += 1;
    }

    func run_interop(): int {
      let initial = ext_bridge.compute(5);
      ext_bridge = MockBridge.make_default();
      let swapped = ext_bridge.compute(5);
      handle_reload();
      return initial * 100 + swapped * 10 + reload_count;
    }

    export {
      run_interop,
    }
    """
    lua_code = self._transpile_fixture(code)
    lua_bin = shutil.which("lua") or shutil.which("lua5.1") or shutil.which("lua5.4")
    if not lua_bin:
      self.skipTest("Lua interpreter not found on PATH")
    driver = (
        "ext_bridge = { compute = function(self, x) return x * 2 end }\n"
        "local __mod = (function()\n"
        f"{lua_code}\n"
        "end)()\n"
        "local fn = (__mod and __mod.run_interop) or run_interop\n"
        "print(tostring(fn()))\n"
    )
    with tempfile.NamedTemporaryFile(
        suffix=".lua", mode="w", delete=False, encoding="utf-8"
    ) as tmp:
      tmp.write(driver)
      tmp_path = tmp.name
    try:
      proc = subprocess.run(
          [lua_bin, tmp_path],
          capture_output=True, text=True, timeout=10,
      )
      if proc.returncode != 0:
        self.fail(f"Lua execution failed: {proc.stderr.strip()}")
      self.assertEqual(int(float(proc.stdout.strip())), 1201)
    finally:
      os.unlink(tmp_path)

  def test_love2d_mock_host_bindings_runtime_lua(self):
    """Verifies lib.love2d bindings, @export('love.load'), and multi-return host calls in Lua."""
    from sapphire.code_gen.transpiler import transpile_file

    lua_bin = shutil.which("lua") or shutil.which("lua5.1") or shutil.which("lua5.4")
    if not lua_bin:
      self.skipTest("Lua interpreter not found on PATH")
    code = """
    import lib.love2d.love2d;

    @extern
    var love: love2d.Love;

    var loaded_sum: int = 0;

    @export("love.load")
    func on_load() {
      let r, g, b, a = love.graphics.getColor();
      let w, h = love.graphics.getDimensions();
      loaded_sum = (r * 10.0) as int + (g * 10.0) as int +
          (b * 10.0) as int + (a * 10.0) as int + (w as int) + (h as int);
    }

    func get_loaded_sum(): int {
      return loaded_sum;
    }

    export {
      get_loaded_sum,
    }
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
      src_path = os.path.join(tmp_dir, "main.sp")
      out_path = os.path.join(tmp_dir, "main.lua")
      with open(src_path, "w", encoding="utf-8") as fh:
        fh.write(code)
      transpile_file(
          src_path,
          output_file=out_path,
          target="lua",
          quiet=True,
          raise_on_error=True,
      )
      sapphire_root = str(_E2E_DIR.parent.parent / "sapphire")
      driver_path = os.path.join(tmp_dir, "driver.lua")
      driver = (
          f"package.path = \"{tmp_dir}/?.lua;{sapphire_root}/?.lua;{tmp_dir}/?/init.lua;\" .. package.path\n"
          "love = {\n"
          "  graphics = {\n"
          "    getColor = function() return 0.5, 0.2, 0.1, 1.0 end,\n"
          "    getDimensions = function() return 800, 600 end,\n"
          "  }\n"
          "}\n"
          "local __mod = require('main')\n"
          "love.load()\n"
          "print(tostring(__mod.get_loaded_sum()))\n"
      )
      with open(driver_path, "w", encoding="utf-8") as fh:
        fh.write(driver)
      proc = subprocess.run(
          [lua_bin, driver_path],
          capture_output=True, text=True, timeout=10,
      )
      if proc.returncode != 0:
        self.fail(f"Lua execution failed: {proc.stderr.strip()}")
      # (5 + 2 + 1 + 10) + 800 + 600 = 1418
      self.assertEqual(int(float(proc.stdout.strip())), 1418)

  def test_std_utf8_pure_lua_fallback_sub(self):
    """Verifies std.utf8 pure-Lua fallback matches 0-based exclusive slicing."""
    lua_bin = (
        shutil.which("lua")
        or shutil.which("luajit")
        or shutil.which("lua5.1")
        or shutil.which("lua5.4")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found on PATH")
    lib_path = str(_E2E_DIR.parent.parent / "sapphire" / "lib")
    driver = (
        "_G.utf8 = nil\n"
        "package.preload['utf8'] = nil\n"
        "package.preload['lua-utf8'] = nil\n"
        f"package.path = \"{lib_path}/?.lua;{lib_path}/?/init.lua;\"\n"
        "local u = require('std.utf8')\n"
        "assert(u.sub('hello', 1, 3) == 'el')\n"
        "assert(u.sub('hello', 1, -1) == 'ell')\n"
        "assert(u.sub('hello', 0, 0) == '')\n"
        "assert(u.sub('a💡b', 1, 2) == '💡')\n"
        "print('OK')\n"
    )
    with tempfile.NamedTemporaryFile(
        suffix=".lua", mode="w", delete=False, encoding="utf-8"
    ) as tmp:
      tmp.write(driver)
      tmp_path = tmp.name
    try:
      proc = subprocess.run(
          [lua_bin, tmp_path],
          capture_output=True, text=True, timeout=10,
      )
      if proc.returncode != 0:
        self.fail(f"Lua execution failed: {proc.stderr.strip()}")
      self.assertEqual(proc.stdout.strip(), "OK")
    finally:
      os.unlink(tmp_path)

  def _make_fixture_test(fixture_name: str):
    """Factory producing a test method for *fixture_name*."""
    def _test(self):
      fixture_path = _FIXTURES_DIR / fixture_name
      if not fixture_path.exists():
        self.skipTest(f"Fixture not found: {fixture_path}")
      source = fixture_path.read_text(encoding="utf-8")

      # Level 1: transpilation must not raise
      lua_code = self._transpile_fixture(
          source, source_file_path=str(fixture_path)
      )
      self.assertIsInstance(lua_code, str)
      self.assertGreater(len(lua_code), 0)

      # Level 2: optional execution via a Lua binary
      lua_bin = (
          shutil.which("lua")
          or shutil.which("luajit")
          or shutil.which("lua5.1")
          or shutil.which("lua5.4")
      )
      if not lua_bin:
        return  # Lua not available — transpilation check is sufficient

      expectations = self._load_expectations().get(fixture_name, {})
      if not expectations:
        return  # Nothing to assert at runtime

      repo_root = _E2E_DIR.parent.parent
      lib_path = str(repo_root / "sapphire" / "lib")
      extra_lua_path = ""
      dep_tmp_ctx = None
      from sapphire.semantics.module_resolver import (
        resolve_module_path as _resolve_mod,
      )
      local_queue: list[tuple[str, str]] = []
      for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("import "):
          mod_path = stripped.split()[1].rstrip(";")
          if not mod_path.startswith(("std.", "lib.")):
            local_queue.append((mod_path, str(fixture_path)))
      if local_queue:
        dep_tmp_ctx = tempfile.TemporaryDirectory()
        dep_root = pathlib.Path(dep_tmp_ctx.name)
        sessions = dict(getattr(self, "_last_imported_sessions", {}))
        seen_local: set[str] = set()
        while local_queue:
          mod_path, from_file = local_queue.pop(0)
          if mod_path in seen_local:
            continue
          seen_local.add(mod_path)
          sp_resolved = _resolve_mod(mod_path, source_file_path=from_file)
          if sp_resolved and os.path.isfile(sp_resolved):
            sp_path = pathlib.Path(sp_resolved)
            dep_src = sp_path.read_text(encoding="utf-8")
            session = sessions.get(os.path.abspath(sp_resolved)) or sessions.get(
                os.path.realpath(sp_resolved)
            )
            if session is not None:
              dep_ast, _, dep_checker = session
              dep_lua = LuaTranspiler(
                  test_mode=True, semantic_context=dep_checker.context
              ).transpile(dep_ast)
            else:
              dep_lua = self._transpile_fixture(
                  dep_src,
                  source_file_path=str(sp_path),
              )
            out_file = dep_root.joinpath(*mod_path.split(".")).with_suffix(".lua")
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(dep_lua, encoding="utf-8")
            for dep_line in dep_src.splitlines():
              dep_stripped = dep_line.strip()
              if dep_stripped.startswith("import "):
                nested_mod = dep_stripped.split()[1].rstrip(";")
                if not nested_mod.startswith(("std.", "lib.")):
                  local_queue.append((nested_mod, str(sp_path)))
        extra_lua_path = f"{dep_root}/?.lua;{dep_root}/?/init.lua;"
      try:
        for fn_name, expected in expectations.items():
          with self.subTest(fixture=fixture_name, fn=fn_name):
            # Wrap the fixture in a Lua driver that executes within an IIFE
            # and has package.path configured for std and lib modules.
            driver = (
                f"package.path = \"{extra_lua_path}{lib_path}/?.lua;{lib_path}/?/init.lua;\" .. package.path\n"
                "local __mod = (function()\n"
                f"{lua_code}\n"
                "end)()\n"
                f"local fn = (__mod and __mod.{fn_name}) or {fn_name}\n"
                f"print(tostring(fn()))\n"
            )
            with tempfile.NamedTemporaryFile(
                suffix=".lua", mode="w", delete=False, encoding="utf-8"
            ) as tmp:
              tmp.write(driver)
              tmp_path = tmp.name
            try:
              proc = subprocess.run(
                  [lua_bin, tmp_path],
                  capture_output=True, text=True, timeout=10,
              )
              if proc.returncode != 0:
                self.fail(
                    f"Lua execution failed for {fn_name}: {proc.stderr.strip()}"
                )
              raw = proc.stdout.strip()
              # Coerce to the same Python type as the expected value
              if isinstance(expected, bool):
                actual = raw == "true"
              elif isinstance(expected, int):
                actual = int(float(raw))
              elif isinstance(expected, float):
                actual = float(raw)
              else:
                actual = raw
              self.assertEqual(
                  actual, expected,
                  f"{fixture_name}::{fn_name} expected {expected!r}, Lua returned {raw!r}",
              )
            finally:
              os.unlink(tmp_path)
      finally:
        if dep_tmp_ctx is not None:
          dep_tmp_ctx.cleanup()

    _test.__name__ = f"test_fixture_{fixture_name.removesuffix('.sp')}"
    _test.__doc__ = f"Shared fixture: {fixture_name}"
    return _test

  # Dynamically generate one test method per fixture file
  if _FIXTURES_DIR.exists():
    for _fixture_file in sorted(_FIXTURES_DIR.glob("*_test.sp")):
      _name = f"test_fixture_{_fixture_file.stem}"
      locals()[_name] = _make_fixture_test(_fixture_file.name)


class TestLuaPreReleaseBugFixes(unittest.TestCase):
  """Runtime regression tests for Phase 4 Wave 4A Lua codegen & runtime fixes."""

  def _transpile_checked(self, code: str) -> str:
    from sapphire.parser.parse_utils import parse_source as parse_sll_ll

    ast = ASTBuilder().visit(parse_sll_ll(code).tree)
    checker = TypeChecker()
    checker.check(ast)
    self.assertFalse(checker.errors, f"Semantic errors: {checker.errors}")
    return LuaTranspiler(semantic_context=checker.context).transpile(ast)

  def _run_sp(self, code: str) -> str:
    from sapphire.parser.parse_utils import parse_source as parse_sll_ll

    lua_bin = (
      shutil.which("lua")
      or shutil.which("luajit")
      or shutil.which("lua5.1")
      or shutil.which("lua5.4")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found on PATH")
    ast = ASTBuilder().visit(parse_sll_ll(code).tree)
    checker = TypeChecker()
    checker.check(ast)
    self.assertFalse(checker.errors, f"Semantic errors: {checker.errors}")
    transpiler = LuaTranspiler(semantic_context=checker.context)
    lua_code = transpiler.transpile(ast)
    with tempfile.NamedTemporaryFile(
      suffix=".lua", mode="w", delete=False, encoding="utf-8"
    ) as tmp:
      tmp.write(lua_code)
      tmp_path = tmp.name
    try:
      proc = subprocess.run(
        [lua_bin, tmp_path],
        capture_output=True,
        text=True,
        timeout=10,
      )
      if proc.returncode != 0:
        self.fail(
          f"Lua execution failed:\n{proc.stderr}\n"
          f"Tail:\n{lua_code[-1500:]}"
        )
      return proc.stdout.strip()
    finally:
      os.unlink(tmp_path)

  def test_lua_1_shadowed_stdlib_globals(self):
    """LUA-1: User identifiers shadowing Lua stdlib globals must not crash."""
    code = """
    func gen(): Coroutine<int> {
      let coroutine = 99;
      yield coroutine;
    }
    func main() {
      let type = "enemy";
      let pairs = 10;
      let tostring = 20;
      let select = 30;
      var arr = [1, 2, 3];
      var sum = 0;
      for x in arr { sum += x; }
      var m = {"a": 4, "b": 5};
      for k, v in m { sum += v; }
      var c = gen();
      let g = c.step() ?? 0;
      print(f"{type}:{sum}:{pairs}:{tostring}:{select}:{g}");
    }
    """
    self.assertEqual(self._run_sp(code), "enemy:15:10:20:30:99")

  def test_lua_2_coroutine_lambdas(self):
    """LUA-2 & PYG-12: Yielding and yieldless coroutine lambdas work in Lua."""
    code = """
    func main() {
      let mk = (start: int) -> Coroutine<int> {
        yield start;
        yield start + 1;
      };
      var c = mk(10);
      let a = c.step() ?? -1;
      let b = c.step() ?? -1;
      let d = c.step() ?? -1;

      let empty_co = () -> Coroutine<int> {
        let unused = 1;
      };
      var c2 = empty_co();
      let e = c2.step() ?? -9;
      print(f"{a},{b},{d},{e}");
    }
    """
    self.assertEqual(self._run_sp(code), "10,11,-1,-9")

  def test_lua_3_optional_chaining_var_args(self):
    """LUA-3: Optional chaining with var arguments boxes and writes back."""
    code = """
    struct Adder {
      var delta: int;
    }
    impl Adder {
      func apply(var target: int): int {
        target += self.delta;
        return target;
      }
      func apply2(extra: int, var target: int): int {
        target += self.delta + extra;
        return target;
      }
    }
    func main() {
      let opt: Adder? = Adder { delta = 5 };
      let missing: Adder? = none;
      var total = 10;
      let r1 = opt?.apply(total) ?? -1;
      let r2 = missing?.apply(total) ?? -1;
      let r3 = opt?.apply2(match total { 15 -> 3, ... -> 0 }, total) ?? -1;
      print(f"{r1},{r2},{r3},{total}");
    }
    """
    self.assertEqual(self._run_sp(code), "15,-1,23,23")

  def test_lua_4_cow_proto_indexed_var_arg(self):
    """LUA-4: Passing cloned proto indexed container elements to var params."""
    code = """
    struct Item {
      var val: int;
    }
    proto Bag {
      var items: [Item];
      var table_m: [String: Item];
    }
    func bump(var it: Item) {
      it.val += 10;
    }
    func main() {
      var arena = Arena();
      var orig = Bag {
        items = [Item { val = 1 }],
        table_m = {"k": Item { val = 2 }},
      } in arena;
      var c = clone orig;
      bump(c.items[0]);
      bump(c.table_m["k"]);
      print(f"{orig.items[0].val},{c.items[0].val},{orig.table_m["k"].val},{c.table_m["k"].val}");
    }
    """
    self.assertEqual(self._run_sp(code), "1,11,2,12")

  def test_lua_6_nested_optionals(self):
    """LUA-5 & LUA-6: Nested optionals preserve Some(none) across all sinks."""
    code = """
    struct Box {
      var v: int??;
    }
    func ret_some_none(): int?? {
      let inner: int? = none;
      return inner;
    }
    func describe(x: int??): String {
      if let inner ?= x {
        return f"some({inner ?? -1})";
      }
      return "none";
    }
    func main() {
      let inner_none: int? = none;
      var arr: [int??] = [inner_none, none, 7];
      let s_lit = describe(arr[0]);
      let s_none = describe(arr[1]);
      let s_val = describe(arr[2]);
      let s_ret = describe(ret_some_none());
      let bx = Box { v = inner_none };
      let s_st = describe(bx.v);
      var opt_arr: [int?] = [none, 5];
      var got = "miss";
      if var x ?= opt_arr.get(0) {
        got = f"got({x ?? -1})";
        x = 99;
      }
      print(f"{s_lit}|{s_none}|{s_val}|{s_ret}|{s_st}|{got}|{opt_arr[0] ?? -1}");
    }
    """
    self.assertEqual(
      self._run_sp(code),
      "some(-1)|none|some(7)|some(-1)|some(-1)|got(-1)|99",
    )

  def test_pyg_1_base_init_var_param(self):
    """PYG-1: Base initializer forwarding/boxing var param in Lua."""
    code = """
    struct Base {
      var x: int;
    }
    impl Base {
      func __init__(var v: int) {
        v += 10;
        self.x = v;
      }
    }
    struct Child : Base {
      var y: int;
    }
    impl Child {
      func __init__(var v: int) : Base(v) {
        self.y = v * 2;
      }
    }
    func main() {
      var n = 5;
      let c = Child(n);
      print(f"{n},{c.x},{c.y}");
    }
    """
    self.assertEqual(self._run_sp(code), "15,15,30")

  def test_pyg_4_cow_shared_ref_and_custom_copy(self):
    """PYG-4: CoW cloning shares SharedRef and dispatches custom __copy__."""
    code = """
    var dels = 0;
    struct Res {
      var id: int;
    }
    impl Res {
      func __del__() { dels += 1; }
    }
    struct Custom {
      var n: int;
      var tag: int;
    }
    impl Custom {
      func __copy__(): Custom {
        return Custom { n = self.n + 100, tag = self.tag };
      }
    }
    proto Holder {
      var sr: SharedRef<Res>;
      var cu: Custom;
    }
    func run_scope() {
      var arena = Arena();
      var orig = Holder {
        sr = SharedRef(Res { id = 1 }),
        cu = Custom { n = 1, tag = 0 },
      } in arena;
      var c = clone orig;
      c.cu.tag = 2;
      print(f"{orig.cu.n},{c.cu.n},{c.cu.tag}");
    }
    func main() {
      run_scope();
      print(f"dels={dels}");
    }
    """
    self.assertEqual(self._run_sp(code), "1,101,2\ndels=1")

  def test_pyg_5_and_pyg_6_raii_header_move_and_field_reassign(self):
    """PYG-5 & PYG-6: Header moves destroy right after header; field reassign destroys old."""
    code = """
    var log: [String] = [];
    struct Res {
      var id: int;
    }
    impl Res {
      func __del__() { log.push(f"del:{self.id}"); }
    }
    struct Holder {
      var r: Res;
    }
    func check_res(r: Res): bool {
      log.push(f"chk:{r.id}");
      return false;
    }
    func main() {
      var r = Res { id = 1 };
      if check_res(move r) {
        log.push("then");
      }
      log.push("after_if");
      var h = Holder { r = Res { id = 2 } };
      h.r = Res { id = 3 };
      log.push("after_reassign");
      print(log.join(","));
    }
    """
    self.assertEqual(
      self._run_sp(code),
      "chk:1,del:1,after_if,del:2,after_reassign",
    )

  def test_pyg_8_fixed_array_value_copy(self):
    """PYG-8: Fixed arrays copy by value across ??, literals, struct init, and returns."""
    code = """
    struct Wrap {
      var arr: [int; 2];
    }
    func ret_arr(a: [int; 2]): [int; 2] {
      return a;
    }
    func main() {
      var orig: [int; 2] = [1, 2];
      let opt_none: [int; 2]? = none;
      var c1 = opt_none ?? orig;
      c1[0] = 99;
      let w = Wrap { arr = orig };
      var c2 = ret_arr(orig);
      c2[1] = 77;
      print(f"{orig[0]},{orig[1]},{w.arr[0]},{w.arr[1]}");
    }
    """
    self.assertEqual(self._run_sp(code), "1,2,1,2")

  def test_pyg_9_ltr_eval_order_lifting(self):
    """PYG-9: Left-to-right evaluation order preserved across statement lifting."""
    code = """
    var trace: [String] = [];
    func first(): int {
      trace.push("first");
      return 1;
    }
    func second(): int {
      trace.push("second");
      return 2;
    }
    func main() {
      let x = first() + (match second() { 2 -> 20, ... -> 0 });
      print(f"{trace.join(",")}:{x}");
    }
    """
    self.assertEqual(self._run_sp(code), "first,second:21")

  def test_lua_7_plain_local_containers_block_scope(self):
    """LUA-7: Inner block plain containers do not corrupt outer CoW proxy size/empty."""
    code = """
    proto Box {
      var arr: [int];
    }
    func main() {
      var arena = Arena();
      var orig = Box { arr = [10, 20, 30] } in arena;
      var c = clone orig;
      var arr = c.arr;
      if true {
        var inner_arr = [1];
        let inner_sz = inner_arr.size();
        let _ = inner_sz;
      }
      print(f"{arr.size()},{arr.empty()}");
    }
    """
    self.assertEqual(self._run_sp(code), "3,false")

  def test_lua_8_utf8_string_strip(self):
    """LUA-8: String.strip strips multi-byte UTF-8 characters by code point."""
    code = """
    func main() {
      let s = "éàé".strip("é");
      print(s);
    }
    """
    self.assertEqual(self._run_sp(code), "à")

  def test_lua_9_cow_for_var_optional_map(self):
    """LUA-9: for var k, v in c.map isolates mutations on Map<K, Struct?>."""
    code = """
    struct Point {
      var x: int;
    }
    proto Bag {
      var m: [String: Point?];
    }
    func main() {
      var arena = Arena();
      var orig = Bag { m = {"a": Point { x = 1 }} } in arena;
      var c = clone orig;
      for var k, v in c.m {
        if var p ?= v {
          p.x = 99;
        }
      }
      let ox = orig.m["a"]?.x ?? -1;
      let cx = c.m["a"]?.x ?? -1;
      print(f"{ox},{cx}");
    }
    """
    self.assertEqual(self._run_sp(code), "1,99")

  def test_lua_10_format_cloned_proto_collections(self):
    """LUA-10: Formatting cloned proto collections unwraps CoW proxies."""
    code = """
    proto Bag {
      var arr: [int];
      var m: [String: int];
    }
    func main() {
      var arena = Arena();
      var orig = Bag { arr = [1, 2], m = {"k": 3} } in arena;
      var c = clone orig;
      print(f"{c.arr}|{c.m}");
    }
    """
    self.assertEqual(self._run_sp(code), "[1, 2]|{'k': 3}")

  def test_lua_11_raii_shadowed_locals_and_guard(self):
    """LUA-11: Destructible locals in blocks & guard run all destructors in LIFO."""
    code = """
    var log: [String] = [];
    struct Res {
      var tag: String;
    }
    impl Res {
      func __del__() { log.push(self.tag); }
    }
    func make_opt(t: String): Res? {
      return Res { tag = t };
    }
    func run_test() {
      let r = Res { tag = "outer" };
      if true {
        let blk_r = Res { tag = "inner_blk" };
      }
      guard let guard_r ?= make_opt("inner_guard") else {
        return;
      }
      let _ = r.tag;
      let _ = guard_r.tag;
    }
    func main() {
      run_test();
      print(log.join(","));
    }
    """
    self.assertEqual(self._run_sp(code), "inner_blk,inner_guard,outer")

  def test_lua_13_statement_lifting_200_local_limit(self):
    """LUA-13: 110+ lifted statements in one function stay under Lua 5.1 200-local limit."""
    lines = ["func main() {", "  var total = 0;", "  let o: int? = 1;"]
    for i in range(110):
      lines.append(f"  total += (o ?? {i});")
    lines.append('  print(f"{total}");')
    lines.append("}")
    self.assertEqual(self._run_sp("\n".join(lines)), "110")

  def test_lua_14_match_array_map_nested_opt(self):
    """LUA-14: match compares Array, Map, and T?? structurally in Lua."""
    code = """
    func main() {
      let a = [1, 2];
      let r1 = match a { [1, 2] -> "hit", ... -> "miss" };
      let m = {"k": 3};
      let r2 = match m { {"k": 3} -> "hit", ... -> "miss" };
      let inner_none: int? = none;
      let nn: int?? = inner_none;
      let r3 = match nn { none -> "outer_none", inner_none -> "some_none", ... -> "other" };
      print(f"{r1}|{r2}|{r3}");
    }
    """
    self.assertEqual(self._run_sp(code), "hit|hit|some_none")

  def test_runtime_singleton_and_flag_checks(self):
    """Phase 1: _G._SP_RT singleton caching and flag-based metatable checks."""
    from sapphire.code_gen.lua_runtime import LUA_RUNTIME_PREAMBLE
    from sapphire.code_gen.lua_transpiler import LUA_RUNTIME_MODULE_IMPORT

    self.assertIn('if type(_G._SP_RT) == "table" then return _G._SP_RT end', LUA_RUNTIME_MODULE_IMPORT)
    self.assertIn("_G._SP_RT = rt", LUA_RUNTIME_MODULE_IMPORT)
    self.assertIn("local _SP_RT = _G._SP_RT", LUA_RUNTIME_PREAMBLE)
    self.assertIn("if not _SP_RT then", LUA_RUNTIME_PREAMBLE)
    self.assertIn("mt.__is_cow", LUA_RUNTIME_PREAMBLE)
    self.assertIn("mt.__is_arena", LUA_RUNTIME_PREAMBLE)
    self.assertIn("mt.__is_some", LUA_RUNTIME_PREAMBLE)
    self.assertNotIn("_getmetatable(orig) == _COW_MT", LUA_RUNTIME_PREAMBLE)
    self.assertNotIn("if mt == Arena then", LUA_RUNTIME_PREAMBLE)
    self.assertNotIn("== _SOME_MT", LUA_RUNTIME_PREAMBLE)

  def test_structural_is_some_in_string_and_scalar_formatters(self):
    """Phase 1: _sapphire_string_from and _sp_format_scalar unwrap foreign __is_some wrappers."""
    from sapphire.code_gen.lua_runtime import LUA_RUNTIME_PREAMBLE

    lua_bin = (
      shutil.which("lua")
      or shutil.which("luajit")
      or shutil.which("lua5.1")
      or shutil.which("lua5.4")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found on PATH")

    script = (
      LUA_RUNTIME_PREAMBLE
      + "\n"
      + """
local foreign_mt = { __is_some = true }
local foreign_num = setmetatable({ v = 42 }, foreign_mt)
local foreign_str = setmetatable({ v = "hi" }, foreign_mt)
local nested_none = setmetatable({ v = _SP_NONE }, foreign_mt)
print(_SP_RT._sapphire_string_from(foreign_num))
print(_SP_RT._sapphire_string_from(nested_none))
print(_SP_RT._sapphire_format_collection({ foreign_num, foreign_str }, "a"))
"""
    )
    res = subprocess.run(
      [lua_bin, "-"],
      input=script,
      text=True,
      capture_output=True,
      check=True,
    )
    self.assertEqual(res.stdout.strip().splitlines(), ["42", "None", "[42, 'hi']"])

  def test_closure_captures_value_reads_and_lambda_hoisting(self):
    """Phase 3: ClosureCaptures.value_reads drives hoisting accurately for loops, bindings, locals, and globals."""
    code = """
let GLOBAL_OFFSET: int = 100;

func run(): int {
  let local_offset: int = 10;
  let add_global = (x: int) -> x + GLOBAL_OFFSET;
  let add_local = (x: int) -> x + local_offset;
  let sum_range = (n: int) -> int {
    var acc = 0;
    for i in range(n) {
      acc += i;
    }
    return acc;
  };
  let unwrap_or_zero = (opt: int?) -> int {
    if let v ?= opt {
      return v;
    }
    return 0;
  };
  return add_global(1) + add_local(2) + sum_range(5) + unwrap_or_zero(3);
}
func main() {
  print(f"{run()}");
}
"""
    lua = self._transpile_checked(code)
    # add_global, sum_range, and unwrap_or_zero are capture-free -> hoisted;
    # add_local captures local_offset (value_reads) -> NOT hoisted.
    self.assertIn("_sp_fn_1 = function(", lua)
    self.assertIn("_sp_fn_2 = function(", lua)
    self.assertIn("_sp_fn_3 = function(", lua)
    self.assertNotIn("_sp_fn_4 = function(", lua)
    out = self._run_sp(code)
    self.assertEqual(out.strip(), "126")

  def test_export_var_struct_param_mutates_in_place(self):
    """Phase 4: @export function with var struct param mutates host and Sapphire tables in place."""
    code = """
struct WinCfg { var title: String = ""; var width: int = 0; }
struct Cfg { var window: WinCfg = WinCfg {}; var console: bool = false; }

@export
func configure(var t: Cfg) {
  t.window.title = "FS2";
  t.window.width = 480;
  t.console = true;
}

func main() {
  var c = Cfg {};
  configure(c);
  print(f"{c.window.title}:{c.window.width}:{c.console}");
}
"""
    lua = self._transpile_checked(code)
    self.assertIn("function configure(t)", lua)
    self.assertIn("configure(c)", lua)
    self.assertNotIn("local _vb_1 = {c}", lua)
    out = self._run_sp(code)
    self.assertEqual(out.strip(), "FS2:480:true")

  def test_cli_runtime_module_and_emit_runtime_only(self):
    """Phase 1: CLI --runtime-module and --emit-runtime-only build flags."""
    import tempfile
    from argparse import Namespace

    from sapphire.cli.sapphire import build_command

    with tempfile.TemporaryDirectory() as tmpdir:
      rt_out = os.path.join(tmpdir, "_sapphire_runtime.lua")
      build_command(
        Namespace(
          source=None,
          output=None,
          target="lua",
          dev=False,
          no_sourcemap=True,
          verbose=False,
          runtime_module=False,
          emit_runtime_only=rt_out,
        )
      )
      self.assertTrue(os.path.exists(rt_out))
      with open(rt_out, encoding="utf-8") as f:
        rt_src = f.read()
      self.assertIn("return _SP_RT", rt_src)

      leaf_sp = os.path.join(tmpdir, "leaf.sp")
      leaf_lua = os.path.join(tmpdir, "leaf.lua")
      with open(leaf_sp, "w", encoding="utf-8") as f:
        f.write("export { add }\nfunc add(a: int, b: int): int { return a + b; }\n")
      build_command(
        Namespace(
          source=leaf_sp,
          output=leaf_lua,
          target="lua",
          dev=False,
          no_sourcemap=True,
          verbose=False,
          runtime_module=True,
          emit_runtime_only=None,
        )
      )
      with open(leaf_lua, encoding="utf-8") as f:
        lua_src = f.read()
      self.assertIn("_sp_load_runtime", lua_src)
      self.assertNotIn("local _COW_MT =", lua_src)

  def test_cross_module_shared_rt_singleton_in_lua(self):
    """Phase 1: Two modules loaded in one Lua VM share identical _G._SP_RT."""
    import subprocess
    import tempfile

    from sapphire.code_gen.transpiler import transpile_file

    with tempfile.TemporaryDirectory() as tmpdir:
      mod_a = os.path.join(tmpdir, "mod_a.sp")
      mod_b = os.path.join(tmpdir, "mod_b.sp")
      with open(mod_a, "w", encoding="utf-8") as f:
        f.write("export { f }\nfunc f(): int { return 1; }\n")
      with open(mod_b, "w", encoding="utf-8") as f:
        f.write("export { g }\nfunc g(): int { return 2; }\n")
      out_a = os.path.join(tmpdir, "mod_a.lua")
      out_b = os.path.join(tmpdir, "mod_b.lua")
      transpile_file(mod_a, out_a, target="lua", sourcemap=False, use_runtime_module=True)
      transpile_file(mod_b, out_b, target="lua", sourcemap=False, use_runtime_module=True)
      driver = os.path.join(tmpdir, "driver.lua")
      with open(driver, "w", encoding="utf-8") as f:
        f.write(
          f'package.path = "{tmpdir}/?.lua;" .. package.path\n'
          'local a = require("mod_a")\n'
          'local rt1 = _G._SP_RT\n'
          'local b = require("mod_b")\n'
          'local rt2 = _G._SP_RT\n'
          'assert(rt1 ~= nil and rt1 == rt2, "expected shared _G._SP_RT")\n'
          'print(a.f() + b.g())\n'
        )
      res = subprocess.run(["lua", driver], capture_output=True, text=True, check=True)
      self.assertEqual(res.stdout.strip(), "3")

  def test_phase2_eval_order_lifted_without_iife(self):
    """Phase 2: Reordered named args lift to straight-line locals (no FNEW IIFE)."""
    code = """
    var order: [String] = [];
    func rec(tag: String, val: int): int {
      order.push(tag);
      return val;
    }
    struct Pair {
      var a: int = 0;
      var b: int = 0;
    }
    func combine(x: int, y: int): int {
      return x * 10 + y;
    }
    func main() {
      let p = Pair { b = rec("b", 2), a = rec("a", 1) };
      let c = combine(y = rec("y", 4), x = rec("x", 3));
      let joined = order.join(",");
      print(f"{p.a},{p.b},{c}|{joined}");
    }
    """
    lua_code = self._transpile_checked(code)
    user_code = lua_code.split("local Pair,", 1)[-1]
    self.assertNotIn("(function()", user_code)
    self.assertEqual(self._run_sp(code), "1,2,34|b,a,y,x")

  def test_phase2_non_capturing_lambda_hoisted_and_sort_closure_free(self):
    """Phase 2: Non-capturing lambdas hoist to module scope; sort has no wrapper closure."""
    from sapphire.code_gen.lua_runtime_collections import (
      _LUA_RUNTIME_COLLECTIONS,
    )

    self.assertIn("local function _stable_sort_cmp", _LUA_RUNTIME_COLLECTIONS)
    self.assertNotIn("return by(_unwrap_opt(a), _unwrap_opt(b)) < 0", _LUA_RUNTIME_COLLECTIONS)

    code = """
    struct Item {
      var k: int;
      var tag: String;
    }
    func sort_items(var items: [Item], offset: int): String {
      items.sort(
        by = (a: Item, b: Item) -> a.k < b.k ? -1 : (a.k > b.k ? 1 : 0),
        in_place = true);
      let cap_fn = (x: int) -> x + offset;
      var out: [String] = [];
      for it in items {
        out.push(f"{it.tag}:{cap_fn(it.k)}");
      }
      return out.join(",");
    }
    func main() {
      var arr = [Item { k = 2, tag = "a" }, Item { k = 1, tag = "b" }, Item { k = 2, tag = "c" }];
      print(sort_items(arr, 10));
    }
    """
    lua_code = self._transpile_checked(code)
    self.assertIn("local _sp_fn_1", lua_code)
    self.assertIn("_sp_fn_1 = function(a, b)", lua_code)
    self.assertIn("_SP_RT._sapphire_array_sort(items, _sp_fn_1, false, true)", lua_code)
    self.assertEqual(self._run_sp(code), "b:11,a:12,c:12")

  def test_phase3_unboxed_var_table_params_and_abi_boundaries(self):
    """Phase 3: Non-reassigned table var params unbox; reassigned/primitive/indirect/trait stay boxed."""
    code = """
    struct Box {
      var x: int = 0;
    }
    trait Mutator {
      func apply(var b: Box);
    }
    struct Worker {
      var delta: int = 1;
    }
    impl Worker {
      func bump(var b: Box) {
        b.x += self.delta;
      }
    }
    impl Mutator for Worker {
      func apply(var b: Box) {
        b.x += 100;
      }
    }
    func mutate_in_place(var b: Box, var arr: [int]) {
      b.x += 5;
      arr.push(b.x);
    }
    func forward_in_place(var b: Box, var arr: [int]) {
      mutate_in_place(b, arr);
    }
    func reassign_box(var b: Box) {
      b = Box { x = 99 };
    }
    func bump_int(var n: int) {
      n += 7;
    }
    func indirect_bump(var b: Box) {
      b.x += 2;
    }
    func main() {
      var b = Box { x = 1 };
      var arr: [int] = [];
      let w = Worker { delta = 3 };
      w.bump(b);
      forward_in_place(b, arr);
      let fn_ref = indirect_bump;
      fn_ref(b);
      var n = 10;
      bump_int(n);
      var r = Box { x = 0 };
      reassign_box(r);
      var t_box = Box { x = 1 };
      w.apply(t_box);
      print(f"{b.x}|{arr[0]}|{n}|{r.x}|{t_box.x}");
    }
    """
    lua_code = self._transpile_checked(code)
    # In-place function & method should access `b.x` directly (no `b[1].x`).
    self.assertIn("function Worker:bump(b)", lua_code)
    self.assertIn("function mutate_in_place(b, arr)", lua_code)
    self.assertIn("w:bump(b)", lua_code)
    self.assertIn("forward_in_place(b, arr)", lua_code)
    # Reassigned, primitive, indirect, and trait calls must still box.
    self.assertIn("b[1] = Box._new(99)", lua_code)
    self.assertIn("n[1] = n[1] + 7", lua_code)
    self.assertIn("local _cobj_4 = b[1]", lua_code)
    self.assertEqual(self._run_sp(code), "11|9|17|99|101")

  def test_phase4_composite_struct_copy_rt_cache_and_init_elision(self):
    """Phase 4: Composite Struct._copy, module-local _SP_RT cache, and Struct.init elision."""
    code = """
    export { Outer, run_test }

    struct Inner {
      var hp: int = 10;
    }
    struct Outer {
      var inner: Inner = Inner {};
      var opt_inner: Inner? = none;
      var nums: [int] = [];
      var tags: [String: int] = {};
    }
    func run_test(): String {
      var a = Outer {
        inner = Inner { hp = 20 },
        opt_inner = Inner { hp = 5 },
        nums = [1, 2, 3],
        tags = { "k": 7 },
      };
      var b = copy a;
      b.inner.hp = 99;
      if var oi ?= b.opt_inner {
        oi.hp = 88;
      }
      b.nums.push(4);
      b.nums[0] = 42;
      b.tags["k"] = 77;
      let a_opt = a.opt_inner?.hp ?? -1;
      let b_opt = b.opt_inner?.hp ?? -1;
      return f"{a.inner.hp},{b.inner.hp}|{a_opt},{b_opt}|{a.nums[0]},{b.nums[0]},{a.nums.size()},{b.nums.size()}|{a.tags['k']},{b.tags['k']}";
    }
    func main() {
      print(run_test());
    }
    """
    code = code.replace("a.tags['k']", 'a.tags["k"]').replace("b.tags['k']", 'b.tags["k"]')
    lua_code = self._transpile_checked(code)
    # Specialized composite Outer._copy without generic _sapphire_copy(a, nil, true)
    self.assertIn("function Outer._copy(v)", lua_code)
    self.assertIn("Inner._copy(v.inner)", lua_code)
    self.assertIn("Outer._copy(a)", lua_code)
    # Non-exported Inner elides Inner.init; exported Outer keeps Outer.init
    self.assertNotIn("function Inner.init(", lua_code)
    self.assertIn("function Outer.init(", lua_code)
    # Hot _SP_RT helpers cached as module-level locals
    self.assertIn("local _sp_setmt = _SP_RT._setmetatable", lua_code)
    self.assertEqual(self._run_sp(code), "20,99|5,88|1,42,3,4|7,77")

  def test_phase3_unboxed_var_param_method_with_move_node(self):
    """Method with unboxed var table param handles MoveNode in body."""
    code = """
    struct Box {
      var items: [int] = [];
    }
    struct Worker {}
    impl Worker {
      func push_all(var dst: Box, src: [int]) {
        var tmp = copy src;
        dst.items = move tmp;
      }
    }
    func main() {
      let w = Worker {};
      var b = Box {};
      w.push_all(b, [3, 4]);
      print(f"{b.items.size()},{b.items[0]},{b.items[1]}");
    }
    """
    self.assertEqual(self._run_sp(code), "2,3,4")

  def test_phase2_hoisted_lambda_with_for_and_if_let(self):
    """Hoisted lambda scan handles ForNode and HeaderBindingNode fields."""
    code = """
    func apply_fn(xs: [int?]): int {
      let f = (arr: [int?]) -> int {
        var total = 0;
        for item in arr {
          if let v ?= item {
            total += v;
          }
        }
        return total;
      };
      return f(xs);
    }
    func main() {
      print(f"{apply_fn([1, none, 4, 5])}");
    }
    """
    lua_code = self._transpile_checked(code)
    self.assertIn("_sp_fn_1 = function(arr)", lua_code)
    self.assertEqual(self._run_sp(code), "10")

  def test_phase3_var_param_forwarding_capture_and_fixed_point_boxing(self):
    """Phase 3: Capturing or forwarding var table params to boxed callees forces boxing."""
    code = """
    export { ext_bump, main }
    struct Counter {
      var n: int = 0;
    }
    func ext_bump(var c: Counter) {
      c.n += 10;
    }
    func reassign_inner(var c: Counter) {
      c = Counter { n = c.n + 1 };
    }
    func fwd_to_reassign(var c: Counter) {
      reassign_inner(c);
    }
    func fwd_to_export(var c: Counter) {
      ext_bump(c);
    }
    func capture_in_lambda(var c: Counter) {
      let inc = () -> { c.n += 5; };
      inc();
    }
    func read_only(c: Counter): int {
      return c.n;
    }
    struct Runner {}
    impl Runner {
      func fwd_method(var c: Counter) {
        ext_bump(c);
      }
      func read_and_bump(var c: Counter): int {
        let before = read_only(c);
        c.n += 2;
        return before;
      }
    }
    func main() {
      var c = Counter { n = 1 };
      fwd_to_reassign(c);
      fwd_to_export(c);
      capture_in_lambda(c);
      let r = Runner {};
      r.fwd_method(c);
      let b = r.read_and_bump(c);
      print(f"{b},{c.n}");
    }
    """
    self.assertEqual(self._run_sp(code), "27,29")

  def test_phase4_composite_copy_nested_arrays_and_opt_maps(self):
    """Phase 4: Struct._copy handles [Struct], [String: int?], [String: Struct]."""
    code = """
    struct Leaf {
      var v: int = 1;
    }
    struct Holder {
      var leaves: [Leaf];
      var opt_map: [String: int?];
      var leaf_map: [String: Leaf];
    }
    func main() {
      var h1 = Holder {
        leaves = [Leaf { v = 20 }],
        opt_map = { "a": 3, "b": none },
        leaf_map = { "k": Leaf { v = 10 } },
      };
      var h2 = copy h1;
      h2.leaves[0].v = 88;
      h2.opt_map["a"] = 77;
      h2.leaf_map["k"].v = 99;
      let m1 = h1.opt_map["a"] ?? -1;
      let m2 = h2.opt_map["a"] ?? -1;
      let l1 = h1.leaf_map["k"].v;
      let l2 = h2.leaf_map["k"].v;
      print(f"{l1},{l2}|{h1.leaves[0].v},{h2.leaves[0].v}|{m1},{m2}");
    }
    """
    lua_code = self._transpile_checked(code)
    self.assertIn("function Holder._copy(v)", lua_code)
    self.assertEqual(self._run_sp(code), "10,99|20,88|3,77")

  def test_phase2_eval_order_methods_static_and_omitted_defaults(self):
    """Phase 2: Lifted eval-order handles methods, statics, and defaults."""
    code = """
    var log: [String] = [];
    func mark(tag: String, val: int): int {
      log.push(tag);
      return val;
    }
    struct Rec {
      var a: int = 1;
      var b: int? = 2;
      var c: int = 3;
    }
    struct Ops {
      var base: int = 100;
    }
    impl Ops {
      func inst(x: int = 1, y: int? = 2, z: int = 3): int {
        return self.base + x * 10 + (y ?? 0) + z;
      }
      static func stat(x: int = 1, y: int? = 2, z: int = 3): int {
        return x * 10 + (y ?? 0) + z;
      }
    }
    func main() {
      let r = Rec { c = mark("c", 9), a = mark("a", 4) };
      let op = Ops {};
      let v1 = op.inst(z = mark("z1", 5), x = mark("x1", 2));
      let v2 = Ops.stat(z = mark("z2", 6), x = mark("x2", 3));
      let joined = log.join(",");
      print(f"{r.a},{r.b ?? -1},{r.c}|{v1},{v2}|{joined}");
    }
    """
    lua_code = self._transpile_checked(code)
    user_code = lua_code.split("local Rec,", 1)[-1]
    self.assertNotIn("(function()", user_code)
    self.assertEqual(self._run_sp(code), "4,2,9|127,38|c,a,z1,x1,z2,x2")

  def test_phase2_lambda_hoist_nested_guard_match_and_outer_captures(self):
    """Phase 2: Lambda hoisting respects nested lambdas, guard let, match, captures."""
    code = """
    func run_cases(outer_xs: [int], bias: int): String {
      let nested = (x: int) -> int {
        let inner = (y: int) -> x + y;
        return inner(5);
      };
      let with_guard = (opt: int?) -> int {
        guard let v ?= opt else { return 0; }
        return v * 2;
      };
      let with_match = (k: int) -> match k {
        1 -> 10,
        ... -> 20,
      };
      let cap_for = () -> int {
        var s = 0;
        for n in outer_xs { s += n; }
        return s;
      };
      let cap_decl = () -> int {
        let b = bias;
        return b + 1;
      };
      return f"{nested(3)},{with_guard(4)},{with_match(1)},{cap_for()},{cap_decl()}";
    }
    func main() {
      print(run_cases([2, 3, 4], 7));
    }
    """
    lua_code = self._transpile_checked(code)
    self.assertIn("_sp_fn_1 = function", lua_code)
    self.assertEqual(self._run_sp(code), "8,8,10,9,8")

  def test_cli_emit_runtime_only_custom_path_and_missing_source(self):
    """Phase 1: --emit-runtime-only custom filename and missing-source error."""
    import tempfile
    from argparse import Namespace

    from sapphire.cli.sapphire import build_command

    with tempfile.TemporaryDirectory() as tmpdir:
      custom_rt = os.path.join(tmpdir, "custom_rt.lua")
      build_command(
        Namespace(
          source=None,
          output=None,
          target="lua",
          dev=False,
          no_sourcemap=True,
          verbose=False,
          runtime_module=False,
          emit_runtime_only=custom_rt,
        )
      )
      self.assertTrue(os.path.exists(custom_rt))

      with self.assertRaises(SystemExit) as ctx_none:
        build_command(
          Namespace(
            source=None,
            output=None,
            target="lua",
            dev=False,
            no_sourcemap=True,
            verbose=False,
            runtime_module=False,
            emit_runtime_only=None,
          )
        )
      self.assertEqual(ctx_none.exception.code, 1)

  def test_phase2_eval_order_fallback_in_ternary_and_lambda_expr(self):
    """Phase 2: Reordered struct init in ternary/lambda expr preserves order."""
    code = """
    var seen: [int] = [];
    func rec_val(v: int): int {
      seen.push(v);
      return v;
    }
    struct Pair {
      var a: int = 1;
      var b: int? = 2;
      var c: int = 3;
    }
    func pick(flag: bool): Pair {
      return flag ? Pair { c = rec_val(9), a = rec_val(4) } : Pair {};
    }
    func main() {
      let p = pick(true);
      print(f"{p.a},{p.b ?? -1},{p.c}|{seen[0]},{seen[1]}");
    }
    """
    self.assertEqual(self._run_sp(code), "4,2,9|9,4")

  def test_null_coalescing_value_copy_isolation_array_map_struct(self):
    """Value-copying `??` results isolates array, map, and struct fallbacks."""
    code = """
    struct Pt {
      var x: int = 1;
    }
    func run_case(): String {
      var fb_arr = [10, 20];
      var fb_map = { "k": 5 };
      var fb_pt = Pt { x = 3 };
      var opt_arr: [int]? = none;
      var opt_map: [String: int]? = none;
      var opt_pt: Pt? = none;
      var a = opt_arr ?? copy fb_arr;
      var m = opt_map ?? copy fb_map;
      var p = opt_pt ?? copy fb_pt;
      a[0] = 99;
      m["k"] = 88;
      p.x = 77;
      let mk = fb_map["k"];
      let mk2 = m["k"];
      return f"{fb_arr[0]},{a[0]}|{mk},{mk2}|{fb_pt.x},{p.x}";
    }
    func main() {
      print(run_case());
    }
    """
    self.assertEqual(self._run_sp(code), "10,99|5,88|3,77")

  def test_module_namespace_top_level_uninit_and_lifted_decl(self):
    """Module namespace mode handles uninitialized vars and lifted top decls."""
    filler = "\n".join(f"func f{i}(): int {{ return {i}; }}" for i in range(160))
    code = f"""
    {filler}
    var g_uninit: int;
    let g_lifted: int = true ? 42 : 7;
    func main() {{
      print(f"{{g_uninit}},{{g_lifted}}");
    }}
    """
    lua_code = self._transpile_checked(code)
    self.assertIn("local _MOD = {}", lua_code)
    self.assertEqual(self._run_sp(code), "0,42")

  def test_base_init_named_defaults_and_casts(self):
    """`: Base(...)` with named/default arguments and primitive casts."""
    code = """
    struct Base {
      var a: int = 0;
      var b: int? = 5;
      var c: int = 0;
    }
    impl Base {
      func __init__(a: int, b: int? = 5, c: int = 9) {
        self.a = a;
        self.b = b;
        self.c = c;
      }
    }
    struct Child: Base {
      var extra: int = 0;
    }
    impl Child {
      func __init__(x: int): Base(c = x + 1, a = x) {
        self.extra = x * 2;
      }
    }
    func main() {
      let ch = Child(4);
      let ci = 3.9 as int;
      let cf = 2 as float;
      print(f"{ch.a},{ch.b ?? -1},{ch.c},{ch.extra}|{ci},{cf}");
    }
    """
    self.assertEqual(self._run_sp(code), "4,5,5,8|3,2")

  def test_lua_impl_emitter_fallback_base_init_and_export_alias(self):
    """Covers AST-only base init fallback, method @export alias, and _MOD shadowing."""
    fallback_code = """
    struct Base {
      var a: int = 0;
      var b: int? = 5;
      var c: int = 0;
      var d: int = 0;
    }
    impl Base {
      func __init__(var a: int, b: int? = 5, c: int = 9, d: int = 1) {
        a = a + 1;
        self.a = a;
        self.b = b;
        self.c = c;
        self.d = d;
      }
      @export("run_alias")
      func compute(x: int): int {
        return x + 1;
      }
    }
    struct Child: Base {}
    impl Child {
      func __init__(var v: int): Base(c = 7, a = v) {}
    }
    """
    # `_transpile` skips semantic analysis so `: Base(...)` exercises the
    # AST-only fallback path (`bi_res is None`) with var, named, optional
    # default (`_SP_UNSET`), and omitted (`nil`) slots.
    from sapphire.parser.parse_utils import parse_source as parse_sll_ll

    ast_fallback = ASTBuilder().visit(parse_sll_ll(fallback_code).tree)
    lua_fallback = LuaTranspiler().transpile(ast_fallback)
    self.assertIn("Base._init_sapphire(self, ", lua_fallback)
    self.assertIn("_SP_RT._SP_UNSET", lua_fallback)
    self.assertIn(", nil)", lua_fallback)
    self.assertIn("Base.run_alias = Base.compute", lua_fallback)

    filler = "\n".join(f"func mf{i}(): int {{ return {i}; }}" for i in range(160))
    ns_code = f"""
    {filler}
    let mod_val: int = 100;
    struct Box {{}}
    impl Box {{
      func echo(val: int): int {{
        return val + 1;
      }}
    }}
    func main() {{
      let b = Box {{}};
      print(f"{{b.echo(5) + (mod_val - mod_val)}}");
    }}
    """
    self.assertEqual(self._run_sp(ns_code), "6")

  def test_lua_rt_cache_preserves_string_literals_and_comments(self):
    """Lexical `_SP_RT` caching must never corrupt string literals or count
    mentions inside strings toward the >= 3 alias threshold.
    """
    code_with_real_calls = """
    struct P1 { var v: int; }
    struct P2 { var v: int; }
    struct P3 { var v: int; }
    func main() {
      let a = P1 { v = 1 };
      let b = P2 { v = 2 };
      let c = P3 { v = 3 };
      let s = "_SP_RT._setmetatable";
      print(f"{a.v + b.v + c.v}:{s}");
    }
    """
    from sapphire.parser.parse_utils import parse_source as parse_sll_ll

    ast = ASTBuilder().visit(parse_sll_ll(code_with_real_calls).tree)
    tc = TypeChecker()
    tc.check(ast)
    self.assertEqual(tc.errors, [])
    lua_code = LuaTranspiler(
      use_runtime_module=True, semantic_context=tc.context
    ).transpile(ast)
    self.assertIn("local _sp_setmt = _SP_RT._setmetatable", lua_code)
    self.assertIn('"_SP_RT._setmetatable"', lua_code)
    self.assertEqual(self._run_sp(code_with_real_calls), "6:_SP_RT._setmetatable")

    code_only_strings = """
    func main() {
      let s1 = "_SP_RT._setmetatable";
      let s2 = "_SP_RT._setmetatable";
      let s3 = "_SP_RT._setmetatable";
      let s4 = "_SP_RT._setmetatable";
      print(f"{s1}|{s2}|{s3}|{s4}");
    }
    """
    ast2 = ASTBuilder().visit(parse_sll_ll(code_only_strings).tree)
    tc2 = TypeChecker()
    tc2.check(ast2)
    self.assertEqual(tc2.errors, [])
    lua_code2 = LuaTranspiler(
      use_runtime_module=True, semantic_context=tc2.context
    ).transpile(ast2)
    self.assertNotIn("local _sp_setmt = _SP_RT._setmetatable", lua_code2)

    from sapphire.code_gen.lua_rt_cache import (
      HOT_RT_ALIASES,
      apply_module_local_rt_cache,
    )

    chunks = [
      "",
      'local a = "\\"_SP_RT._setmetatable\\""\n'
      "local b = [=[_SP_RT._setmetatable]=]\n"
      "-- _SP_RT._setmetatable\n"
      "--[[ _SP_RT._setmetatable ]]\n"
      "local x = foo._SP_RT._setmetatable\n"
      "_SP_RT._setmetatable(t1, m)\n"
      "_SP_RT._setmetatable(t2, m)\n"
      "_SP_RT._setmetatable(t3, m)\n"
      "_SP_RT._unwrap_read(v)\n",
    ]
    apply_module_local_rt_cache(chunks, 0, hot_aliases=HOT_RT_ALIASES)
    self.assertEqual(chunks[0], "local _sp_setmt = _SP_RT._setmetatable\n")
    self.assertIn('local a = "\\"_SP_RT._setmetatable\\""', chunks[1])
    self.assertIn("local b = [=[_SP_RT._setmetatable]=]", chunks[1])
    self.assertIn("-- _SP_RT._setmetatable", chunks[1])
    self.assertIn("--[[ _SP_RT._setmetatable ]]", chunks[1])
    self.assertIn("foo._SP_RT._setmetatable", chunks[1])
    self.assertIn("_sp_setmt(t1, m)", chunks[1])
    self.assertIn("_SP_RT._unwrap_read(v)", chunks[1])

  def test_lua_reordered_named_intrinsic_args_emit_zero_iife_and_preserve_ast(
    self,
  ):
    """Reordered named intrinsic args hoist into straight-line locals with zero
    `(function(` IIFEs and leave AST/SemanticContext unmutated.
    """
    code = """
    var log: Array<String> = [];
    func step(tag: String, val: int): int {
      log.push(tag);
      return val;
    }
    func main() {
      let arr = [10, 20, 30, 40];
      let sub = arr.slice(end = step("e1", 3), start = step("s1", 1));
      let opt_arr: Array<int>? = [1, 2, 3, 4];
      let sub2 = opt_arr?.slice(end = step("e2", 2), start = step("s2", 0));
      var m: Map<int, int> = {};
      m.insert(value = step("v", 99), key = step("k", 7));
      let s = "abcdef".slice(end = step("se", 4), start = step("ss", 1));
      let n2 = sub2?.size() ?? -1;
      let joined = log.join(",");
      print(f"{sub.size()},{n2},{m[7]},{s}|{joined}");
    }
    """
    from sapphire.parser.parse_utils import parse_source as parse_sll_ll

    ast = ASTBuilder().visit(parse_sll_ll(code).tree)
    tc = TypeChecker()
    tc.check(ast)
    self.assertEqual(tc.errors, [])
    node_types_before = len(tc.context.node_types)
    lua_code = LuaTranspiler(
      use_runtime_module=True, semantic_context=tc.context
    ).transpile(ast)
    self.assertEqual(len(tc.context.node_types), node_types_before)
    self.assertNotIn("(function(", lua_code)
    self.assertEqual(
      self._run_sp(code), "2,2,99,bcd|e1,s1,e2,s2,v,k,se,ss"
    )

  def test_bidirectional_lua_sapphire_incremental_interop_runtime(self):
    """Verifies bidirectional Lua <-> Sapphire interop documented in host_interop.md.

    1. Plain Lua `require()`s a compiled Sapphire module, constructs an exported
       struct via `.init(...)`, invokes a mutating method, and reads a returned
       Sapphire `[int]` array using 1-based Lua indexing.
    2. A Sapphire module imports third-party Lua libraries (`bump`, `json`) via
       `@extern("...")` and `@extern trait` handles.
    """
    from sapphire.code_gen.transpiler import transpile_file

    lua_bin = (
      shutil.which("luajit")
      or shutil.which("lua5.1")
      or shutil.which("lua")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found on PATH")

    combat_sp = """
    export {
      Unit,
      calc_damage,
      roll_hits,
    }

    struct Unit {
      var hp: int = 100;
      let name: String;
    }

    impl Unit {
      var func take_damage(amount: int) {
        self.hp = self.hp > amount ? self.hp - amount : 0;
      }
    }

    func calc_damage(attacker_atk: int, target: Unit): int {
      return target.hp > 0 ? attacker_atk : 0;
    }

    func roll_hits(base: int): [int] {
      return [base, base + 2, base + 5];
    }
    """

    bridge_sp = """
    export { run_step }

    @extern
    trait BumpWorld {
      func add(item: String, x: float, y: float, w: float, h: float);

      @export("move")
      func moveItem(item: String, goal_x: float, goal_y: float): float, float;
    }

    @extern
    trait BumpModule {
      static func newWorld(cell_size: float = 64.0): BumpWorld;
    }

    @extern("bump")
    var bump: BumpModule;

    @extern
    trait JsonModule {
      @export("encode")
      static func encodeScores(scores: [String: int]): String;
    }

    @extern("json")
    var json: JsonModule;

    func run_step(): float, float, String {
      let world = bump.newWorld(64.0);
      world.add("player", 0.0, 0.0, 16.0, 16.0);
      let nx, ny = world.moveItem("player", 12.0, 4.0);
      let payload = json.encodeScores({"score": 42});
      return nx, ny, payload;
    }
    """

    with tempfile.TemporaryDirectory() as tmp:
      combat_src = os.path.join(tmp, "combat.sp")
      bridge_src = os.path.join(tmp, "bridge.sp")
      with open(combat_src, "w", encoding="utf-8") as fh:
        fh.write(combat_sp)
      with open(bridge_src, "w", encoding="utf-8") as fh:
        fh.write(bridge_sp)
      transpile_file(
        combat_src,
        output_file=os.path.join(tmp, "combat.lua"),
        target="lua",
        use_runtime_module=True,
        quiet=True,
        raise_on_error=True,
      )
      transpile_file(
        bridge_src,
        output_file=os.path.join(tmp, "bridge.lua"),
        target="lua",
        use_runtime_module=True,
        quiet=True,
        raise_on_error=True,
      )

      # Write plain third-party Lua library stubs (`bump.lua`, `json.lua`).
      with open(os.path.join(tmp, "bump.lua"), "w", encoding="utf-8") as fh:
        fh.write(
          "local M = {}\n"
          "function M.newWorld(cell)\n"
          "  local items = {}\n"
          "  local w = { cell = cell }\n"
          "  function w:add(name, x, y, width, height)\n"
          "    items[name] = { x = x, y = y, w = width, h = height }\n"
          "  end\n"
          "  function w:move(name, gx, gy)\n"
          "    assert(items[name] ~= nil)\n"
          "    items[name].x, items[name].y = gx, gy\n"
          "    return gx, gy\n"
          "  end\n"
          "  return w\n"
          "end\n"
          "return M\n"
        )
      with open(os.path.join(tmp, "json.lua"), "w", encoding="utf-8") as fh:
        fh.write(
          "local M = {}\n"
          "function M.encode(tbl)\n"
          "  return '{\"score\":' .. tostring(tbl.score) .. '}'\n"
          "end\n"
          "return M\n"
        )

      driver = os.path.join(tmp, "host_app.lua")
      with open(driver, "w", encoding="utf-8") as fh:
        fh.write(
          f'package.path = {tmp!r} .. "/?.lua;" .. package.path\n'
          'local combat = require("combat")\n'
          'local hero = combat.Unit.init({ name = "Aria", hp = 100 })\n'
          "local dmg = combat.calc_damage(15, hero)\n"
          "hero:take_damage(dmg)\n"
          "local hits = combat.roll_hits(10)\n"
          "assert(hero.hp == 85 and hits[1] == 10 and hits[3] == 15)\n"
          'local bridge = require("bridge")\n'
          "local nx, ny, payload = bridge.run_step()\n"
          'assert(nx == 12.0 and ny == 4.0 and payload == \'{"score":42}\')\n'
          'print("OK:" .. tostring(hero.hp) .. ":" .. payload)\n'
        )
      proc = subprocess.run(
        [lua_bin, driver], capture_output=True, text=True, timeout=10
      )
      if proc.returncode != 0:
        self.fail(f"Lua execution failed: {proc.stderr.strip()}")
      self.assertEqual(proc.stdout.strip(), 'OK:85:{"score":42}')

  def test_extern_trait_adapter_and_dotted_export_var_struct_lua(self):
    """Covers @extern trait adapter struct, @extern('mod') static defaults, and dotted @export var struct."""
    lua_bin = (
      shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
    )
    if not lua_bin:
      self.skipTest("No Lua 5.1 / LuaJIT binary installed")

    code = """
    struct HostCfg {
      var width: int = 0;
      var enabled: bool = false;
    }

    @extern
    trait ExternBridge {
      static func compute(base: int, scale: int = 3): int;
    }

    trait BridgePort {
      func run_query(base: int): int;
    }

    struct BridgeAdapter {
      let host: ExternBridge;
    }

    impl BridgePort for BridgeAdapter {
      func run_query(base: int): int {
        return self.host.compute(base) + self.host.compute(base, 5);
      }
    }

    struct Runner {
      var port: BridgePort;
    }

    @extern("host_bridge_mod")
    var bridge_mod: ExternBridge;

    @export("app.configure")
    func configure(var cfg: HostCfg) {
      cfg.width = 640;
      cfg.enabled = true;
    }

    func run_adapter(): int {
      let adapter = BridgeAdapter { host = bridge_mod };
      let runner = Runner { port = move adapter };
      return runner.port.run_query(4);
    }
    """
    lua_code = self._transpile_checked(code)
    with tempfile.TemporaryDirectory() as tmpdir:
      pathlib.Path(tmpdir, "host_bridge_mod.lua").write_text(
        "return {\n"
        "  compute = function(base, scale)\n"
        "    return base * (scale or 3)\n"
        "  end\n"
        "}\n",
        encoding="utf-8",
      )
      mod_path = pathlib.Path(tmpdir, "entry.lua")
      mod_path.write_text(
        lua_code
        + "\nlocal cfg = { width = 0, enabled = false }\n"
        + "app.configure(cfg)\n"
        + "print(tostring(run_adapter()) .. ':' .. tostring(cfg.width)"
        + " .. ':' .. tostring(cfg.enabled))\n",
        encoding="utf-8",
      )
      harness = (
        f"package.path = {tmpdir!r} .. '/?.lua;' .. package.path\n"
        "app = {}\n"
        f"dofile({str(mod_path)!r})\n"
      )
      proc = subprocess.run(
        [lua_bin, "-e", harness],
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
      )
      self.assertEqual(proc.stdout.strip(), "32:640:true")


if __name__ == "__main__":
  unittest.main()
