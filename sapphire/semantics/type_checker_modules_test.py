"""Module import, export, extern, and global semantic tests."""

import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.symbol_table import (
  PrimitiveType,
  StructField,
  StructType,
  VariableSymbol,
)
from sapphire.semantics.type_checker import SemanticError, TypeChecker
from testing.test_utils import TypeCheckerTestBase


class TestTypeCheckerModules(TypeCheckerTestBase, unittest.TestCase):
  """Module import, export, extern, and global semantic tests."""

  def test_module_level_constant_expressions(self):
    """Verifies valid compile-time constant expressions at module scope."""
    code = """
    let MAX_SPEED: int = 100 + 20 * 2;
    let PI = 3.14159;
    let TITLE = f"Game v{1}";
    let STATUS = true ? "ACTIVE" : "IDLE";
    let NUMBERS = [1, 2, 3];
    let CONFIG = {"timeout": 30};

    struct Point {
      var x: float;
      var y: float;
    }

    let ORIGIN = Point { x = 0.0, y = 0.0 };

    func main() {
      let speed = MAX_SPEED;
    }
    """
    self._check(code)

  def test_module_level_dynamic_initialization_rejected(self):
    """Verifies that dynamic function calls are rejected in module-level initializers."""
    code = """
    func get_default(): int {
      return 42;
    }

    let BAD_VAL = get_default();
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn("must be initialized with a compile-time constant expression", str(context.exception))

  def test_module_level_mutable_export_rejected(self):
    """Verifies that exporting mutable module-level variables is prohibited."""
    code = """
    export {
      my_count,
    }

    var my_count = 0;
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn("Cannot export mutable module-level variable", str(context.exception))

  def test_extern_and_export_type_checking(self):
    """Verifies that @extern var and trait signatures permit type-safe calls and reject invalid arguments."""
    code = """
    trait Graphics {
      func rectangle(mode: String, x: float, y: float, w: float, h: float);
    }

    struct Love {
      var graphics: Graphics;
    }

    @extern("love")
    var love: Love;

    func main() {
      love.graphics.rectangle(mode = "fill", x = 10.0, y = 20.0, w = 100.0, h = 50.0);
    }
    """
    self._check(code)

    bad_code = """
    trait Graphics {
      func rectangle(mode: String, x: float, y: float, w: float, h: float);
    }

    struct Love {
      var graphics: Graphics;
    }

    @extern("love")
    var love: Love;

    func main() {
      love.graphics.rectangle(mode = 123, x = 10.0, y = 20.0, w = 100.0, h = 50.0);
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(bad_code)
    self.assertIn("Argument type mismatch at position 1. Expected 'String', got 'int'.", str(context.exception))

    invalid_member_code = """
    trait Graphics {
      func rectangle(mode: String);
    }

    struct Love {
      var graphics: Graphics;
    }

    @extern("love")
    var love: Love;

    func main() {
      love.graphics.non_existent();
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(invalid_member_code)
    self.assertIn("Trait 'Graphics' has no member 'non_existent'.", str(context.exception))

  def test_extern_var_redefinition(self):
    """Verifies redefinition error for duplicate @extern var identifiers."""
    code = """
    @extern
    var love: int;

    @extern
    var love: float;
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn("Redefinition of identifier 'love'.", str(context.exception))

  def test_extern_var_invalid_declaration(self):
    """Verifies semantic errors for @extern variable declarations with initializers or missing type annotations."""
    code_init = """
    @extern
    let love = 123;
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_init)
    self.assertIn("An '@extern' variable declaration cannot have an initializer expression.", str(context.exception))

    code_missing_type = """
    @extern
    var love;
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_missing_type)
    self.assertIn("An '@extern' variable declaration for 'love' requires an explicit type annotation.", str(context.exception))

  def test_trait_export_method_type_checking(self):
    """Verifies type checking for trait methods annotated with @export."""
    code = """
    trait Graphics {
      @export("setColor")
      func setColorRGBA(r: float, g: float, b: float);
    }

    @extern
    var g: Graphics;

    func main() {
      g.setColorRGBA(1.0, 0.0, 0.0);
    }
    """
    self._check(code)

  def test_module_export_manifest_validation(self):
    """Verifies that export manifests with valid definitions and re-exported symbols type check clean."""
    code = """
    import lib.love2d.enums;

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
    self._check(code)

  def test_undefined_export_symbol_error(self):
    """Verifies that exporting an undefined symbol raises a SemanticError."""
    code = """
    export {
      NonExistentSymbol,
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code)
    self.assertIn("Exported symbol 'NonExistentSymbol' is not defined in module.", str(ctx.exception))

  def test_undefined_export_symbol_with_defined_structs(self):
    """Verifies that exporting an undefined symbol in a module with other defined structs raises a SemanticError."""
    code = """
    export {
      PathNode,
      Enemy,
      create_enemy_archetype,
    }

    struct PathNode {
      let x: int;
      let y: int;
    }

    struct Enemy {
      var id: int = 0;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code)
    self.assertIn("Exported symbol 'create_enemy_archetype' is not defined in module.", str(ctx.exception))

  def test_module_export_errors_and_type_resolution(self):
    """Verifies module type resolution and export error branches."""
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      PrimitiveType,
    )


    # 1. Export from non-imported module
    with self.assertRaises(SemanticError):
      self._check("""
      export {
        unimported.Symbol
      }
      """)

    # 2. Export non-existent symbol from imported module with populated exports
    code = """
    import lib.love2d.enums;
    export {
      enums.MissingSymbol
    }
    """
    checker = TypeChecker()
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    lexer.removeErrorListeners()
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    parser.removeErrorListeners()
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker._declare_imports(ast)
    enums_sym = checker.symbol_table.lookup("enums")
    if isinstance(enums_sym, ModuleSymbol):
      enums_sym.exports["DrawMode"] = VariableSymbol("DrawMode", PrimitiveType("int"), is_mutable=False)

    with self.assertRaises(SemanticError):
      checker.check(ast)

  def test_module_qualified_type_and_member_access(self):
    """Verifies type resolution for dot-qualified types (enums.DrawMode) and member access."""
    from sapphire.semantics.symbol_table import (
      EnumType,
      ModuleSymbol,
    )


    code = """
    import lib.love2d.enums;

    var mode: enums.DrawMode? = none;
    let mode_val = enums.DrawMode;
    """
    checker = TypeChecker()
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker._declare_imports(ast)
    enums_sym = checker.symbol_table.lookup("enums")
    if isinstance(enums_sym, ModuleSymbol):
      enums_sym.exports["DrawMode"] = EnumType("DrawMode")

    checker.check(ast)

    # Unknown exported member on imported module must raise SemanticError
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      import lib.love2d.enums;
      func f() {
        let missing = enums.NonExistent;
      }
      """)
    self.assertIn("has no exported member 'NonExistent'", str(ctx.exception))

  def test_real_file_module_import(self):
    """Verifies that type checking graphics.sp automatically resolves lib.love2d.enums."""
    import os
    graphics_path = os.path.join("sapphire", "lib", "love2d", "graphics.sp")
    with open(graphics_path, encoding="utf-8") as f:
      code = f.read()

    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker(source_file_path=graphics_path)
    checker.check(ast)
    self.assertEqual(len(checker.errors), 0)

  def test_unqualified_module_type_rejected(self):
    """Verifies that using an unqualified type from an imported module raises an error."""
    code = """
    import lib.love2d.enums;
    func test(mode: DrawMode) {}
    """
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker()
    with self.assertRaises(SemanticError) as cm:
      checker.check(ast)
    self.assertIn("Undefined type 'DrawMode'", str(cm.exception))

  def test_qualified_module_type_accepted(self):
    """Verifies that using a dot-qualified type from an imported module succeeds."""
    code = """
    import lib.love2d.enums;
    func test(mode: enums.DrawMode) {}
    """
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker()
    checker.check(ast)
    self.assertEqual(len(checker.errors), 0)

  def test_reexport_module_specifier(self):
    """Verifies re-exporting a symbol from an imported module."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
      mod_a = os.path.join(tmpdir, "mod_a.sp")
      with open(mod_a, "w") as f:
        f.write("import lib.love2d.enums as e;\nexport {\n  e.DrawMode,\n}\n")

      code = "import mod_a;\n"
      input_stream = InputStream(code)
      lexer = SapphireLexer(input_stream)
      stream = CommonTokenStream(lexer)
      parser = SapphireParser(stream)
      tree = parser.program()
      ast = ASTBuilder().visit(tree)

      checker = TypeChecker(source_file_path=os.path.join(tmpdir, "main.sp"))
      checker.check(ast)
      mod_a_sym = checker.symbol_table.lookup("mod_a")
      self.assertIsNotNone(mod_a_sym)
      self.assertIn("DrawMode", mod_a_sym.exports)

  def test_qualified_type_fallback_struct(self):
    """Verifies that referencing an unexported dot-qualified module type raises a semantic error."""
    code = """
    import lib.love2d.enums;
    func test(s: enums.CustomStruct) {}
    """
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker()
    with self.assertRaises(SemanticError) as cm:
      checker.check(ast)
    self.assertIn("Module 'enums' does not export type 'CustomStruct'.", str(cm.exception))

  def test_module_import_with_error(self):
    """Verifies imported module syntax and semantic errors propagate to importer."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
      invalid_sp = os.path.join(tmpdir, "invalid.sp")
      with open(invalid_sp, "w") as f:
        f.write("let x: int = true;\n")

      code = "import invalid;\n"
      input_stream = InputStream(code)
      lexer = SapphireLexer(input_stream)
      stream = CommonTokenStream(lexer)
      parser = SapphireParser(stream)
      tree = parser.program()
      ast = ASTBuilder().visit(tree)

      checker = TypeChecker(source_file_path=os.path.join(tmpdir, "main.sp"))
      with self.assertRaises(SemanticError) as ctx:
        checker.check(ast)
      self.assertIn("invalid.sp", str(ctx.exception))
      self.assertIn("Cannot assign expression of type 'bool'", str(ctx.exception))

      syntax_err_sp = os.path.join(tmpdir, "syntax_err.sp")
      with open(syntax_err_sp, "w") as f:
        f.write("func {\n")

      code2 = "import syntax_err;\n"
      input_stream2 = InputStream(code2)
      lexer2 = SapphireLexer(input_stream2)
      stream2 = CommonTokenStream(lexer2)
      parser2 = SapphireParser(stream2)
      tree2 = parser2.program()
      ast2 = ASTBuilder().visit(tree2)

      checker2 = TypeChecker(source_file_path=os.path.join(tmpdir, "main.sp"))
      with self.assertRaises(SemanticError) as ctx2:
        checker2.check(ast2)
      self.assertIn("syntax_err.sp", str(ctx2.exception))
      self.assertIn("Syntax Error [E_SYNTAX]:", str(ctx2.exception))

  def test_import_module_without_export_block(self):
    """Verifies PG-3 strict private-by-default: modules without export { ... } export nothing."""
    import os
    import tempfile

    from sapphire.code_gen.lua_transpiler import LuaTranspiler

    with tempfile.TemporaryDirectory() as tmpdir:
      no_exp = os.path.join(tmpdir, "no_exp.sp")
      with open(no_exp, "w", encoding="utf-8") as f:
        f.write(
          "struct CustomItem {}\n"
          "var mutable_state: int = 99;\n"
          "func private_fn(): int { return mutable_state; }\n"
        )

      def _parse(src: str):
        lex = SapphireLexer(InputStream(src))
        return ASTBuilder().visit(SapphireParser(CommonTokenStream(lex)).program())

      # 1. Accessing an unexported struct type must fail.
      code_type = "import no_exp;\nvar item: no_exp.CustomItem;\n"
      checker_t = TypeChecker(source_file_path=os.path.join(tmpdir, "main.sp"))
      with self.assertRaises(SemanticError) as ctx_t:
        checker_t.check(_parse(code_type))
      self.assertIn("Module 'no_exp' does not export type 'CustomItem'.", str(ctx_t.exception))

      # 2. Accessing an unexported mutable var or private function must fail.
      code_var = "import no_exp;\nfunc main() { let x = no_exp.mutable_state; }\n"
      checker_v = TypeChecker(source_file_path=os.path.join(tmpdir, "main.sp"))
      with self.assertRaises(SemanticError) as ctx_v:
        checker_v.check(_parse(code_var))
      self.assertIn("Module 'no_exp' has no exported member 'mutable_state'.", str(ctx_v.exception))

      code_fn = "import no_exp;\nfunc main() { let x = no_exp.private_fn(); }\n"
      checker_f = TypeChecker(source_file_path=os.path.join(tmpdir, "main.sp"))
      with self.assertRaises(SemanticError) as ctx_f:
        checker_f.check(_parse(code_fn))
      self.assertIn("Module 'no_exp' has no exported member 'private_fn'.", str(ctx_f.exception))

      # 3. Re-exporting a mutable var from a module without export block fails.
      code_reexp = "import no_exp;\nexport { no_exp.mutable_state }\n"
      checker_r = TypeChecker(source_file_path=os.path.join(tmpdir, "reexp.sp"))
      with self.assertRaises(SemanticError) as ctx_r:
        checker_r.check(_parse(code_reexp))
      self.assertIn("Module 'no_exp' does not export symbol 'mutable_state'.", str(ctx_r.exception))

      # 4. Importing without accessing private members succeeds, and Lua
      # transpiles the private module to return `{}` when required.
      code_empty = "import no_exp;\nfunc main() {}\n"
      checker_ok = TypeChecker(source_file_path=os.path.join(tmpdir, "ok.sp"))
      checker_ok.check(_parse(code_empty))
      no_exp_sym = checker_ok.symbol_table.lookup("no_exp")
      self.assertIsNotNone(no_exp_sym)
      self.assertEqual(no_exp_sym.exports, {})

      with open(no_exp, encoding="utf-8") as f:
        no_exp_ast = _parse(f.read())
      lua_out = LuaTranspiler().transpile(no_exp_ast)
      self.assertIn('if _SP_RT._select("#", ...) > 0 then return {} end', lua_out)

      # 5. Re-exporting a mutable var even when sub-module attempts export { s }
      # is rejected and never exposed in exports.
      bad_sub = os.path.join(tmpdir, "bad_sub.sp")
      with open(bad_sub, "w", encoding="utf-8") as f:
        f.write("export { s }\nvar s: int = 1;\n")
      code_reexp_bad = "import bad_sub;\nexport { bad_sub.s }\n"
      checker_rb = TypeChecker(source_file_path=os.path.join(tmpdir, "reexp_bad.sp"))
      with self.assertRaises(SemanticError) as ctx_rb:
        checker_rb.check(_parse(code_reexp_bad))
      self.assertIn("Cannot export mutable module-level variable 's'", str(ctx_rb.exception))
      bad_sub_sym = checker_rb.symbol_table.lookup("bad_sub")
      self.assertNotIn("s", bad_sub_sym.exports)

  def test_global_variable_omitted_type_inference(self):
    """Verifies type inference for variables declared outside functions."""
    checker = self._check("""
    let GLOBAL_OFFSET = 100;
    var global_flag = true;

    func get_total(x: int): int {
      if global_flag {
        return x + GLOBAL_OFFSET;
      }
      return x;
    }
    """)
    offset_sym = checker.symbol_table.lookup("GLOBAL_OFFSET")
    self.assertEqual(offset_sym.symbol_type.name, "int")
    flag_sym = checker.symbol_table.lookup("global_flag")
    self.assertEqual(flag_sym.symbol_type.name, "bool")

  def test_global_variable_omitted_type_errors(self):
    """Verifies error reporting for global variables without explicit type and initial value."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      let global_x;
      """)
    self.assertIn("Variable 'global_x' requires an explicit type annotation or an initial value.", str(ctx.exception))

  def test_imported_parent_struct_inheritance(self):
    """Verifies that structs statically inheriting from imported module structs (e.g. struct Character: entity.Entity) inherit fields properly."""
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      PrimitiveType,
      StructField,
      StructType,
    )

    code = """
    struct Character: entity.Entity {
      var x: float = 0.0;
    }
    """
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker()
    mod_sym = ModuleSymbol("entity", "game/entities/entity.sp")
    entity_struct = StructType("Entity")
    entity_struct.fields["entity_id"] = StructField("entity_id", PrimitiveType("int"), True)
    mod_sym.exports["Entity"] = entity_struct
    checker.symbol_table.define("entity", mod_sym)

    checker.check(ast)
    char_struct = checker.symbol_table.lookup_type("Character")
    self.assertIsNotNone(char_struct)
    self.assertIn("entity_id", char_struct.fields)
    self.assertIn("x", char_struct.fields)

  def test_import_non_existent_module_error(self):
    """Verifies that attempting to import a non-existent module raises a SemanticError."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      import game.entities.enums;
      """)
    self.assertIn("Cannot resolve imported module 'game.entities.enums'. Module file not found.", str(ctx.exception))

  def test_invalid_prefix_import_error(self):
    """Regression test: verifies that importing with invalid path prefix (e.g. game.entities.character when only character.sp exists) fails with a compiler error."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
      char_sp = os.path.join(tmpdir, "character.sp")
      with open(char_sp, "w") as f:
        f.write("export { Character }\nstruct Character {}\n")

      enemy_sp = os.path.join(tmpdir, "enemy.sp")
      code = "import game.entities.character;\n"

      lexer = SapphireLexer(InputStream(code))
      parser = SapphireParser(CommonTokenStream(lexer))
      tree = parser.program()
      ast = ASTBuilder().visit(tree)

      checker = TypeChecker(source_file_path=enemy_sp)
      with self.assertRaises(SemanticError) as ctx:
        checker.check(ast)
      self.assertIn("Cannot resolve imported module 'game.entities.character'. Module file not found.", str(ctx.exception))

      code_valid = "import character;\n"
      lexer_v = SapphireLexer(InputStream(code_valid))
      parser_v = SapphireParser(CommonTokenStream(lexer_v))
      tree_v = parser_v.program()
      ast_v = ASTBuilder().visit(tree_v)
      checker_v = TypeChecker(source_file_path=enemy_sp)
      checker_v.check(ast_v)

  def test_imported_module_struct_initializer(self):
    """Verifies type checking of struct initializers using dotted imported module struct names (e.g. character.Unit { name = name })."""
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      StringType,
      StructField,
      StructType,
    )

    code = """
    func test_init() {
      let u = character.Unit { name = "Hero" };
    }
    """
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker()
    mod_sym = ModuleSymbol("character", "game/entities/character.sp")
    unit_struct = StructType("Unit")
    unit_struct.fields["name"] = StructField("name", StringType(), False)
    mod_sym.exports["Unit"] = unit_struct
    checker.symbol_table.define("character", mod_sym)

    checker.check(ast)

  def test_host_module_trait_implementation_static_methods(self):
    """Verifies that methods implementing traits with static func are treated as static methods."""
    self._check("""
    trait CustomStaticTrait {
      static func clear(r: float, g: float, b: float);
    }
    struct MockCustom {}
    impl CustomStaticTrait for MockCustom {
      func clear(r: float, g: float, b: float) {}
    }
    """)

  def test_encapsulation_invariant_struct_cross_module(self):
    """Verifies that direct field mutations on imported structs with __init__ are rejected."""
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.symbol_table import (
      FunctionType,
      ModuleSymbol,
      PrimitiveType,
      StructField,
      StructMethod,
      StructType,
    )

    code = """
    func test() {
      var w = weapon.Weapon();
      w.damage = 100;
    }
    """
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker(source_file_path="main.sp")
    mod_sym = ModuleSymbol("weapon", "lib/weapon.sp")
    weapon_struct = StructType("Weapon", defining_module="lib/weapon.sp", is_imported=True)
    weapon_struct.fields["damage"] = StructField("damage", PrimitiveType("int"), is_mutable=True)
    init_sig = FunctionType([], PrimitiveType("none"), has_self=True, param_names=["self"])
    weapon_struct.methods["__init__"] = StructMethod("__init__", init_sig, modifier=None)
    mod_sym.exports["Weapon"] = weapon_struct
    checker.symbol_table.define("weapon", mod_sym)

    with self.assertRaises(SemanticError) as ctx:
      checker.check(ast)
    self.assertIn("Cannot mutate field 'damage' of encapsulated struct 'Weapon' outside its defining module; mutate via methods instead.", str(ctx.exception))

  def test_encapsulation_pod_struct_cross_module_allowed(self):
    """Verifies that POD structs (no __init__) allow cross-module field mutation on var bindings."""
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      PrimitiveType,
      StructField,
      StructType,
    )

    code = """
    func test() {
      var p = math.Point { x = 1.0 };
      p.x = 10.0;
    }
    """
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker(source_file_path="main.sp")
    mod_sym = ModuleSymbol("math", "lib/math.sp")
    point_struct = StructType("Point", defining_module="lib/math.sp", is_imported=True)
    point_struct.fields["x"] = StructField("x", PrimitiveType("float"), is_mutable=True)
    mod_sym.exports["Point"] = point_struct
    checker.symbol_table.define("math", mod_sym)

    checker.check(ast)

  def test_module_var_global_reentrancy(self):
    direct_access_reject = """
    struct Player { var hp: int; }
    var g_player = Player { hp = 100 };
    func update(p: Player) {
      g_player.hp = 0;
    }
    func main() {
      update(g_player);
    }
    """
    with self.assertRaises(SemanticError) as ctx1:
      self._check(direct_access_reject)
    self.assertIn(
        "callee also mutates 'g_player' directly", str(ctx1.exception)
    )

    transitive_access_reject = """
    struct Player { var hp: int; }
    var g_player = Player { hp = 100 };
    func helper() {
      g_player.hp = 50;
    }
    func update(p: Player) {
      helper();
    }
    func main() {
      update(g_player);
    }
    """
    with self.assertRaises(SemanticError) as ctx2:
      self._check(transitive_access_reject)
    self.assertIn(
        "callee also mutates 'g_player' directly", str(ctx2.exception)
    )

    # Read-only const-ref argument + read-only global access is safe.
    readonly_global_ok = """
    struct Player { var hp: int; }
    var g_player = Player { hp = 100 };
    func compare_hp(p: Player): int {
      return p.hp + g_player.hp;
    }
    func main() {
      let _ = compare_hp(g_player);
    }
    """
    self._check(readonly_global_ok)

    # Mutable var parameter + read-only global access is still rejected.
    mut_param_read_global_reject = """
    struct Player { var hp: int; }
    var g_player = Player { hp = 100 };
    func bump(var p: Player): int {
      p.hp += 1;
      return g_player.hp;
    }
    func main() {
      let _ = bump(g_player);
    }
    """
    with self.assertRaises(SemanticError) as ctx_mut_read:
      self._check(mut_param_read_global_reject)
    self.assertIn(
        "callee also accesses 'g_player' directly",
        str(ctx_mut_read.exception),
    )

    # Unrelated higher-order function in the same module must not break
    # direct method calls on module-level var globals.
    unrelated_hof_method_ok = """
    struct Counter { var n: int = 0; }
    impl Counter { var func inc() { self.n += 1; } }
    var g_counter = Counter { n = 0 };
    func unrelated(f: (int) -> int): int { return f(1); }
    func main() {
      g_counter.inc();
    }
    """
    self._check(unrelated_hof_method_ok)

    exported_global_reject = """
    struct Player { var hp: int; }
    var g_player = Player { hp = 100 };
    export {
      g_player
    }
    func inspect(p: Player) {}
    func main() {
      inspect(g_player);
    }
    """
    with self.assertRaises(SemanticError) as ctx3:
      self._check(exported_global_reject)
    self.assertIn(
        "Cannot pass exported mutable global 'g_player' by reference",
        str(ctx3.exception),
    )

    dynamic_callee_reject = """
    struct Player { var hp: int; }
    var g_player = Player { hp = 100 };
    func main() {
      var cb: (Player) -> void = p -> {};
      cb(g_player);
    }
    """
    with self.assertRaises(SemanticError) as ctx4:
      self._check(dynamic_callee_reject)
    self.assertIn(
        "Cannot pass mutable global 'g_player' by reference to a dynamic",
        str(ctx4.exception),
    )

    non_aliasing_method_ok = """
    struct Button { var id: String; }
    impl Button {
      func render() {
        print(self.id);
      }
    }
    var submit_btn = Button { id = "btn" };
    func main() {
      submit_btn.render();
    }
    """
    self._check(non_aliasing_method_ok)

    non_aliasing_func_ok = """
    struct Player { var hp: int; }
    var g_player = Player { hp = 100 };
    func inspect(p: Player) {
      let h = p.hp;
    }
    func main() {
      inspect(g_player);
    }
    """
    self._check(non_aliasing_func_ok)

    let_global_borrow_ok = """
    struct Config { let port: int; }
    let g_cfg = Config { port = 8080 };
    func run_server(c: Config) {}
    func main() {
      run_server(g_cfg);
    }
    """
    self._check(let_global_borrow_ok)

    primitive_var_global_value_ok = """
    var g_count = 10;
    func inc(x: int) {
      g_count += x;
    }
    func main() {
      inc(g_count);
    }
    """
    self._check(primitive_var_global_value_ok)

    primitive_var_global_mut_no_alias_ok = """
    var g_count = 10;
    func bump(var x: int) {
      x += 1;
    }
    func main() {
      bump(g_count);
    }
    """
    self._check(primitive_var_global_mut_no_alias_ok)

    primitive_var_global_mut_alias_err = """
    var g_count = 10;
    func bump(var x: int): int {
      g_count += 1;
      x += 2;
      return g_count;
    }
    func main() {
      let _ = bump(g_count);
    }
    """
    with self.assertRaises(SemanticError) as ctx_prim_mut:
      self._check(primitive_var_global_mut_alias_err)
    self.assertIn(
      "Cannot pass mutable global 'g_count'",
      str(ctx_prim_mut.exception),
    )

    primitive_var_global_mut_read_alias_err = """
    var g_count = 10;
    func bump(var x: int): int {
      x += 2;
      return g_count;
    }
    func main() {
      let _ = bump(g_count);
    }
    """
    with self.assertRaises(SemanticError) as ctx_prim_read:
      self._check(primitive_var_global_mut_read_alias_err)
    self.assertIn(
      "Cannot pass mutable global 'g_count'",
      str(ctx_prim_read.exception),
    )

  def test_glob1_struct_qualified_method_call_graph(self):
    """Verifies GLOB-1: receiver struct resolution avoids suffix collisions."""
    # 1. Positive: helper calls State.tick() (pure), Other.tick() mutates G
    self._check("""
    struct State { var n: int; }
    impl State {
      var func tick() {
        self.n += 1;
      }
    }
    struct Other { var x: int; }
    var G = State { n = 0 };
    impl Other {
      var func tick() {
        G.n += 10;
      }
    }
    func helper(var s: State) {
      s.tick();
    }
    func main() {
      helper(G);
    }
    """)

    # 2. Positive: top-level tick(G) does not collide with Other.tick()
    self._check("""
    struct State { var n: int; }
    struct Other { var x: int; }
    var G = State { n = 0 };
    impl Other {
      var func tick() {
        G.n += 10;
      }
    }
    func tick(var s: State) {
      s.n += 1;
    }
    func main() {
      tick(G);
    }
    """)

    # 3. Positive: Child overrides tick() without touching G while Parent does
    self._check("""
    struct Parent { var n: int; }
    struct Child : Parent {}
    var G_CHILD = Child { n = 0 };
    impl Parent {
      var func tick() {
        G_CHILD.n += 1;
      }
    }
    impl Child {
      var func tick() {
        self.n += 2;
      }
    }
    func helper(var c: Child) {
      c.tick();
    }
    func main() {
      helper(G_CHILD);
    }
    """)

    # 4. Negative: State.tick() genuinely mutates G -> helper(G) rejected
    with self.assertRaises(SemanticError) as ctx_real:
      self._check("""
      struct State { var n: int; }
      var G = State { n = 0 };
      impl State {
        var func tick() {
          G.n += 1;
        }
      }
      func helper(var s: State) {
        s.tick();
      }
      func main() {
        helper(G);
      }
      """)
    self.assertIn("also accesses 'G' directly", str(ctx_real.exception))

    # 5. Negative: inherited Parent.tick() mutates G -> helper(G_CHILD) rejected
    with self.assertRaises(SemanticError) as ctx_inh:
      self._check("""
      struct Parent { var n: int; }
      struct Child : Parent {}
      var G_CHILD = Child { n = 0 };
      impl Parent {
        var func tick() {
          G_CHILD.n += 1;
        }
      }
      func helper(var c: Child) {
        c.tick();
      }
      func main() {
        helper(G_CHILD);
      }
      """)
    self.assertIn("also accesses 'G_CHILD' directly", str(ctx_inh.exception))

    # 6. Negative: trait dispatch d.tick() conservatively catches Other.tick()
    with self.assertRaises(SemanticError) as ctx_trait:
      self._check("""
      trait Tickable {
        var func tick();
      }
      struct State { var n: int; }
      impl Tickable for State {
        var func tick() {
          self.n += 1;
        }
      }
      struct Other { var x: int; }
      var G = State { n = 0 };
      impl Tickable for Other {
        var func tick() {
          G.n += 10;
        }
      }
      func helper(var d: Tickable) {
        d.tick();
      }
      func main() {
        helper(G);
      }
      """)
    self.assertIn("also accesses 'G' directly", str(ctx_trait.exception))

  def test_qualified_import_diagnostic(self):
    """Verifies helpful diagnostics for full package paths of imported modules."""
    # 1. Qualified call std.os.args()
    code1 = """
    import std.os;

    func main() {
      let a = std.os.args();
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code1)
    err = str(ctx.exception)
    self.assertIn(
        "Undefined identifier 'std'. Module 'std.os' was imported as 'os'. "
        "Did you mean 'os.args()'?",
        err,
    )

    # 2. Qualified module access without call std.os
    code2 = """
    import std.os;

    func main() {
      let m = std.os;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code2)
    err = str(ctx.exception)
    self.assertIn(
        "Undefined identifier 'std'. Module 'std.os' was imported as 'os'. "
        "Did you mean 'os'?",
        err,
    )

    # 3. Aliased import std.math as m
    code3 = """
    import std.math as m;

    func main() {
      let val = std.math.abs(-5);
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code3)
    err = str(ctx.exception)
    self.assertIn(
        "Undefined identifier 'std'. Module 'std.math' was imported as 'm'. "
        "Did you mean 'm.abs()'?",
        err,
    )

    # 4. Multiple modules under prefix std used as raw identifier
    code4 = """
    import std.os;
    import std.fs;

    func main() {
      let x = std;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code4)
    err = str(ctx.exception)
    self.assertIn(
        "Undefined identifier 'std'. Modules under 'std' are imported by "
        "their module name directly",
        err,
    )

  def test_module_let_constants_in_struct_and_param_defaults(self):
    """Verifies same-file module let constants in struct field and parameter defaults."""
    code = """
    let STANDING_FRAME: int = 1;
    let SCALED_FRAME = STANDING_FRAME + 2;

    struct Point {
      var x: int = STANDING_FRAME;
      var y = SCALED_FRAME;
    }

    let ORIGIN = Point {};

    struct Character {
      var frame: int = STANDING_FRAME;
      var inferred_frame = SCALED_FRAME;
      var pos: Point = ORIGIN;
    }

    impl Character {
      func reset(frame: int = STANDING_FRAME, y: int = SCALED_FRAME): int {
        return frame + y;
      }
    }

    trait Resettable {
      func reset_to(frame: int = STANDING_FRAME);
    }

    func reset_global(frame: int = STANDING_FRAME): int {
      return frame;
    }
    """
    self._check(code)

  def test_imported_let_constants_in_struct_and_param_defaults(self):
    """Verifies imported module let constants in struct field and parameter defaults."""
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
      consts_sp = os.path.join(tmpdir, "consts.sp")
      with open(consts_sp, "w", encoding="utf-8") as f:
        f.write(
            "export {\n"
            "  DEFAULT_SPEED,\n"
            "}\n"
            "let DEFAULT_SPEED: float = 120.0;\n"
        )

      code = """
      import consts;

      struct Mover {
        var speed: float = consts.DEFAULT_SPEED;
      }

      impl Mover {
        func boost(extra: float = consts.DEFAULT_SPEED): float {
          return self.speed + extra;
        }
      }

      func get_default_speed(speed: float = consts.DEFAULT_SPEED): float {
        return speed;
      }
      """
      lexer = SapphireLexer(InputStream(code))
      stream = CommonTokenStream(lexer)
      parser = SapphireParser(stream)
      ast = ASTBuilder().visit(parser.program())
      checker = TypeChecker(source_file_path=os.path.join(tmpdir, "main.sp"))
      checker.check(ast)
      self.assertEqual(checker.errors, [])

  def test_forward_ref_module_let_constants_rejected(self):
    """Verifies forward references to later module let constants are rejected."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct BadStruct {
        var x: int = LATER;
      }
      let LATER: int = 1;
      """)
    self.assertIn("Undefined identifier 'LATER'", str(ctx.exception))

    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      let EARLIER: int = LATER + 1;
      let LATER: int = 1;
      """)
    self.assertIn("Undefined identifier 'LATER'", str(ctx.exception))

    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func bad_fn(x: int = LATER): int {
        return x;
      }
      let LATER: int = 1;
      """)
    self.assertIn("Undefined identifier 'LATER'", str(ctx.exception))

  def test_module_exported_struct_constant_field_access(self):
    """Verifies chained field access on exported module struct values."""
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      StructSymbol,
      Symbol,
    )

    stats_struct = StructType("Stats")
    stats_struct.fields["hp"] = StructField(
        "hp", PrimitiveType("int"), is_mutable=False
    )
    unit_struct = StructType("Unit")
    unit_struct.fields["stats"] = StructField(
        "stats", stats_struct, is_mutable=False
    )
    mod_sym = ModuleSymbol("units", "units.sp")
    mod_sym.exports["Unit"] = StructSymbol("Unit", unit_struct)
    mod_sym.exports["ELENA_UNIT"] = Symbol("ELENA_UNIT", unit_struct)

    code = """
    func read_hp(): int {
      return units.ELENA_UNIT.stats.hp;
    }
    """
    stream = CommonTokenStream(SapphireLexer(InputStream(code)))
    ast = ASTBuilder().visit(SapphireParser(stream).program())
    checker = TypeChecker()
    checker.symbol_table.define("units", mod_sym)
    checker.check(ast)

    bad_code = """
    func bad(): Stats {
      return units.Unit.stats;
    }
    """
    bad_stream = CommonTokenStream(SapphireLexer(InputStream(bad_code)))
    bad_ast = ASTBuilder().visit(SapphireParser(bad_stream).program())
    bad_checker = TypeChecker()
    bad_checker.symbol_table.define("units", mod_sym)
    with self.assertRaises(SemanticError) as ctx:
      bad_checker.check(bad_ast)
    self.assertIn("Cannot access instance field 'stats' on type 'Unit'",
                  str(ctx.exception))

  def test_struct_type_alias_static_method_and_const(self):
    """Verifies static func and static let resolution on struct type aliases."""
    from sapphire.semantics.symbol_table import (
      FunctionType,
      ModuleSymbol,
      StructMethod,
      StructSymbol,
      Symbol,
    )

    unit_struct = StructType("Unit")
    unit_struct.fields["hp"] = StructField(
      "hp", PrimitiveType("int"), is_mutable=True
    )
    unit_struct.static_fields["MAX_HP"] = StructField(
      "MAX_HP", PrimitiveType("int"), is_mutable=False, is_static=True
    )
    create_sig = FunctionType(
      [PrimitiveType("int")], unit_struct, param_names=["hp"]
    )
    unit_struct.methods["create"] = StructMethod(
      "create", create_sig, modifier="static"
    )
    mod_sym = ModuleSymbol("units", "units.sp")
    mod_sym.exports["Unit"] = StructSymbol("Unit", unit_struct)
    mod_sym.exports["ELENA_UNIT"] = Symbol("ELENA_UNIT", unit_struct)

    code = """
    let Unit = units.Unit;
    let Unit2 = Unit;

    func make_default(): int {
      let LocalUnit = units.Unit;
      let a = Unit.create(10);
      let b = Unit2.create(20);
      let c = LocalUnit.create(Unit.MAX_HP);
      return a.hp + b.hp + c.hp;
    }
    """
    stream = CommonTokenStream(SapphireLexer(InputStream(code)))
    ast = ASTBuilder().visit(SapphireParser(stream).program())
    checker = TypeChecker()
    checker.symbol_table.define("units", mod_sym)
    checker.check(ast)

    # Value constants of struct type must NOT be treated as type aliases.
    bad_code = """
    let ELENA = units.ELENA_UNIT;

    func bad(): Unit {
      return ELENA.create(10);
    }
    """
    bad_stream = CommonTokenStream(SapphireLexer(InputStream(bad_code)))
    bad_ast = ASTBuilder().visit(SapphireParser(bad_stream).program())
    bad_checker = TypeChecker()
    bad_checker.symbol_table.define("units", mod_sym)
    with self.assertRaises(SemanticError) as ctx:
      bad_checker.check(bad_ast)
    self.assertIn(
      "Cannot call static method 'create' on an instance of 'Unit'",
      str(ctx.exception),
    )

  def test_reexported_trait_alias_preserves_type_alias(self):
    """Verifies re-exported trait aliases remain usable in impl blocks."""
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      TraitSymbol,
      TraitType,
    )

    combatant_trait = TraitType("Combatant")
    char_mod = ModuleSymbol("character", "character.sp")
    char_mod.exports["Combatant"] = TraitSymbol("Combatant", combatant_trait)

    code_a = """
    export { Combatant }
    let Combatant = character.Combatant;
    """
    ast_a = ASTBuilder().visit(
      SapphireParser(CommonTokenStream(SapphireLexer(InputStream(code_a)))).program()
    )
    checker_a = TypeChecker()
    checker_a.symbol_table.define("character", char_mod)
    checker_a.check(ast_a)

    combat_mod = ModuleSymbol("combat", "combat.sp")
    combat_mod.exports["Combatant"] = checker_a.symbol_table.lookup("Combatant")

    code_b = """
    let Combatant = combat.Combatant;
    struct Hero {}
    impl Combatant for Hero {}
    """
    ast_b = ASTBuilder().visit(
      SapphireParser(CommonTokenStream(SapphireLexer(InputStream(code_b)))).program()
    )
    checker_b = TypeChecker()
    checker_b.symbol_table.define("combat", combat_mod)
    checker_b.check(ast_b)

  def test_pg18_duplicate_and_module_exports_rejected(self):
    """PG-18: Reject duplicate export names/aliases and bare module exports."""
    with self.assertRaises(SemanticError) as ctx1:
      self._check(
        "export { a as foo, b as foo }\n"
        "func a(): int { return 1; }\n"
        'func b(): String { return "hi"; }\n'
      )
    self.assertIn("Duplicate export name 'foo'", str(ctx1.exception))

    with self.assertRaises(SemanticError) as ctx2:
      self._check("export { a, a }\nfunc a(): int { return 1; }\n")
    self.assertIn("Duplicate export name 'a'", str(ctx2.exception))

    with self.assertRaises(SemanticError) as ctx3:
      self._check("import std.math;\nexport { math }\nfunc main() {}\n")
    self.assertIn("Cannot export module 'math' directly", str(ctx3.exception))

  def test_sem30_non_type_export_rejected_and_cross_module_type_alias_works(
    self,
  ):
    """SEM-30: non-type exports are rejected as types; exported type aliases work."""
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as d:
      with open(os.path.join(d, "mod_a.sp"), "w", encoding="utf-8") as fh:
        fh.write("export { val_a }\nlet val_a: int = 10;\n")
      with open(os.path.join(d, "alias_mod.sp"), "w", encoding="utf-8") as fh:
        fh.write(
          "export { BaseAlias }\n"
          "struct Base { var x: int; }\n"
          "let BaseAlias = Base;\n"
        )

      bad_path = os.path.join(d, "bad.sp")
      bad_src = "import mod_a;\nfunc main() { let y: mod_a.val_a = 42; }\n"
      with open(bad_path, "w", encoding="utf-8") as fh:
        fh.write(bad_src)
      with self.assertRaises(SemanticError) as ctx:
        self._check(bad_src, source_file_path=bad_path)
      self.assertIn("is not a type", str(ctx.exception))

      good_path = os.path.join(d, "good.sp")
      good_src = """
      import alias_mod;
      struct Child: alias_mod.BaseAlias {}
      func main() {
        let b: alias_mod.BaseAlias = alias_mod.BaseAlias { x = 1 };
        let c = Child { x = 2 };
      }
      """
      with open(good_path, "w", encoding="utf-8") as fh:
        fh.write(good_src)
      self._check(good_src, source_file_path=good_path)

  def test_import_loader_session_cache_populates_and_invalidates(self) -> None:
    """Verifies `_session_cache` tracks cached imports and invalidates."""
    import os
    import tempfile
    from pathlib import Path

    from sapphire.semantics.import_loader import ImportLoaderMixin

    ImportLoaderMixin.clear_cache()
    with tempfile.TemporaryDirectory() as tmp:
      leaf_path = str(Path(os.path.join(tmp, "leaf.sp")).resolve())
      mid_path = str(Path(os.path.join(tmp, "mid.sp")).resolve())
      with open(leaf_path, "w", encoding="utf-8") as fh:
        fh.write("export { K }\nlet K: int = 4;\n")
      with open(mid_path, "w", encoding="utf-8") as fh:
        fh.write(
          "import leaf;\n"
          "export { get_k }\n"
          "func get_k(): int { return leaf.K; }\n"
        )

      root_path = os.path.join(tmp, "root.sp")
      root_src = "import mid;\nfunc main(): int { return mid.get_k(); }\n"
      with open(root_path, "w", encoding="utf-8") as fh:
        fh.write(root_src)

      # First check populates both `_module_cache` and `_session_cache`.
      first_checker = self._check(root_src, source_file_path=root_path)
      self.assertIn(mid_path, ImportLoaderMixin._session_cache)
      self.assertIn(leaf_path, ImportLoaderMixin._session_cache)
      first_mid_ast = first_checker._imported_module_sessions[mid_path][0]

      # Second check hits `_module_cache` and reuses exact session ASTs.
      second_checker = self._check(root_src, source_file_path=root_path)
      self.assertIn(mid_path, second_checker._imported_module_sessions)
      self.assertIn(leaf_path, second_checker._imported_module_sessions)
      self.assertIs(
        second_checker._imported_module_sessions[mid_path][0], first_mid_ast
      )

      # Modifying `mid.sp` invalidates and replaces the cached session.
      with open(mid_path, "w", encoding="utf-8") as fh:
        fh.write(
          "import leaf;\n"
          "export { get_k }\n"
          "func get_k(): int { return leaf.K + 1; }\n"
        )
      third_checker = self._check(root_src, source_file_path=root_path)
      self.assertIsNot(
        third_checker._imported_module_sessions[mid_path][0], first_mid_ast
      )

      ImportLoaderMixin.clear_cache()
      self.assertEqual(ImportLoaderMixin._session_cache, {})

  def test_generic_module_parsed_ast_cache_and_monomorphization_isolation(
    self,
  ) -> None:
    """Verifies generic modules reuse `_parsed_ast_cache` with isolated ASTs."""
    import os
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    from sapphire.parser.parse_utils import parse_source as real_parse_source
    from sapphire.semantics.import_loader import ImportLoaderMixin

    ImportLoaderMixin.clear_cache()
    with tempfile.TemporaryDirectory() as tmp:
      box_path = str(Path(os.path.join(tmp, "box_mod.sp")).resolve())
      with open(box_path, "w", encoding="utf-8") as fh:
        fh.write(
          "export { Box }\n"
          "struct Box<T> { let value: T; }\n"
        )
      caller_a_path = os.path.join(tmp, "caller_a.sp")
      caller_b_path = os.path.join(tmp, "caller_b.sp")
      src_a = (
        "import box_mod;\n"
        "func f(): int {\n"
        "  let b = box_mod.Box<int> { value = 7 };\n"
        "  return b.value;\n"
        "}\n"
      )
      src_b = (
        "import box_mod;\n"
        "func g(): String {\n"
        '  let b = box_mod.Box<String> { value = "hi" };\n'
        "  return b.value;\n"
        "}\n"
      )
      with open(caller_a_path, "w", encoding="utf-8") as fh:
        fh.write(src_a)
      with open(caller_b_path, "w", encoding="utf-8") as fh:
        fh.write(src_b)

      with patch(
        "sapphire.semantics.import_loader.parse_source",
        side_effect=real_parse_source,
      ) as mock_parse:
        checker_a = self._check(src_a, source_file_path=caller_a_path)
        self.assertEqual(mock_parse.call_count, 1)
        self.assertIn(box_path, ImportLoaderMixin._parsed_ast_cache)

        # Second caller instantiates a different type arg; AST template cache
        # must prevent re-parsing while giving an isolated AST copy.
        checker_b = self._check(src_b, source_file_path=caller_b_path)
        self.assertEqual(mock_parse.call_count, 1)
        self.assertIsNot(
          checker_a._imported_module_sessions[box_path][0],
          checker_b._imported_module_sessions[box_path][0],
        )

      ImportLoaderMixin.clear_cache()
      self.assertEqual(ImportLoaderMixin._parsed_ast_cache, {})

  def test_open_buffer_override_module_cache_hits_and_invalidates(self) -> None:
    """Verifies content-hashed `_override_module_cache` avoids re-checking."""
    import os
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    from sapphire.semantics.import_loader import ImportLoaderMixin

    ImportLoaderMixin.clear_cache()
    with tempfile.TemporaryDirectory() as tmp:
      dep_path = str(Path(os.path.join(tmp, "dep.sp")).resolve())
      root_path = str(Path(os.path.join(tmp, "root.sp")).resolve())
      disk_dep = "export { val }\nlet val: int = 1;\n"
      mem_dep_v1 = "export { val }\nlet val: int = 10;\n"
      mem_dep_v2 = 'export { val }\nlet val: String = "changed";\n'
      root_src = "import dep;\nfunc main(): int { return dep.val; }\n"

      with open(dep_path, "w", encoding="utf-8") as fh:
        fh.write(disk_dep)
      with open(root_path, "w", encoding="utf-8") as fh:
        fh.write(root_src)

      from sapphire.parser.ast_builder import ASTBuilder
      from sapphire.parser.parse_utils import parse_source
      from sapphire.semantics.type_checker import TypeChecker

      def _check_with_overrides(overrides: dict[str, str]) -> TypeChecker:
        ast = ASTBuilder().visit(parse_source(root_src).tree)
        tc = TypeChecker(
          source_file_path=root_path,
          source_content=root_src,
          source_overrides=overrides,
        )
        tc.check(ast)
        return tc

      orig_parse_check = ImportLoaderMixin._parse_and_check_imported_module
      with patch.object(
        ImportLoaderMixin,
        "_parse_and_check_imported_module",
        side_effect=orig_parse_check,
      ) as mock_check:
        # 1st check with open override populates `_override_module_cache`, NOT
        # on-disk `_module_cache`.
        _check_with_overrides({dep_path: mem_dep_v1})
        self.assertEqual(mock_check.call_count, 1)
        self.assertIn(dep_path, ImportLoaderMixin._override_module_cache)
        self.assertNotIn(dep_path, ImportLoaderMixin._module_cache)

        # 2nd check with identical open override must hit override cache.
        _check_with_overrides({dep_path: mem_dep_v1})
        self.assertEqual(mock_check.call_count, 1)

        # Mutating open buffer invalidates override cache and surfaces new type.
        from sapphire.common.errors import SemanticError

        with self.assertRaises(SemanticError):
          _check_with_overrides({dep_path: mem_dep_v2})
        self.assertEqual(mock_check.call_count, 2)

      ImportLoaderMixin.clear_cache()
      self.assertEqual(ImportLoaderMixin._override_module_cache, {})
      self.assertEqual(ImportLoaderMixin._override_session_cache, {})

  def test_import_loader_ast_syntax_error_and_cache_eviction_caps(self) -> None:
    """Covers ASTBuilder syntax errors, transitive disk deps, and cache caps."""
    import os
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    from sapphire.common.errors import SemanticError
    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.parse_utils import parse_source
    from sapphire.semantics.import_loader import ImportLoaderMixin
    from sapphire.semantics.type_checker import TypeChecker

    ImportLoaderMixin.clear_cache()
    with tempfile.TemporaryDirectory() as tmp:
      # 1. Imported module with f-string ASTBuilder syntax error.
      bad_path = str(Path(os.path.join(tmp, "bad_fstr.sp")).resolve())
      root_bad = str(Path(os.path.join(tmp, "root_bad.sp")).resolve())
      with open(bad_path, "w", encoding="utf-8") as fh:
        fh.write('export { s }\nlet s: String = f"oops {}";\n')
      root_bad_src = "import bad_fstr;\nfunc main(): String { return bad_fstr.s; }\n"
      with open(root_bad, "w", encoding="utf-8") as fh:
        fh.write(root_bad_src)
      with self.assertRaises(SemanticError):
        self._check(root_bad_src, source_file_path=root_bad)

      # 2. Override cache with transitive on-disk dependency + cache eviction.
      leaf_path = str(Path(os.path.join(tmp, "leaf.sp")).resolve())
      mid1_path = str(Path(os.path.join(tmp, "mid1.sp")).resolve())
      mid2_path = str(Path(os.path.join(tmp, "mid2.sp")).resolve())
      root_cap = str(Path(os.path.join(tmp, "root_cap.sp")).resolve())
      with open(leaf_path, "w", encoding="utf-8") as fh:
        fh.write("export { K }\nlet K: int = 3;\n")
      mid1_src = "import leaf;\nexport { v1 }\nlet v1: int = leaf.K;\n"
      mid2_src = "import leaf;\nexport { v2 }\nlet v2: int = leaf.K + 1;\n"
      with open(mid1_path, "w", encoding="utf-8") as fh:
        fh.write(mid1_src)
      with open(mid2_path, "w", encoding="utf-8") as fh:
        fh.write(mid2_src)
      root_cap_src = (
        "import mid1;\nimport mid2;\n"
        "func main(): int { return mid1.v1 + mid2.v2; }\n"
      )
      with open(root_cap, "w", encoding="utf-8") as fh:
        fh.write(root_cap_src)

      with (
        patch.object(ImportLoaderMixin, "_MAX_PARSED_AST_CACHE", 1),
        patch.object(ImportLoaderMixin, "_MAX_OVERRIDE_CACHE", 1),
      ):
        ast = ASTBuilder().visit(parse_source(root_cap_src).tree)
        tc = TypeChecker(
          source_file_path=root_cap,
          source_content=root_cap_src,
          source_overrides={mid1_path: mid1_src, mid2_path: mid2_src},
        )
        tc.check(ast)
        self.assertEqual(len(ImportLoaderMixin._parsed_ast_cache), 1)
        self.assertEqual(len(ImportLoaderMixin._override_module_cache), 1)

      # Missing disk path fingerprint returns None safely.
      self.assertIsNone(
        ImportLoaderMixin._effective_fingerprint(
          os.path.join(tmp, "nonexistent.sp"), None
        )
      )
      ImportLoaderMixin.clear_cache()

  def test_transitive_generic_deps_bypass_session_cache_across_runs(
    self,
  ) -> None:
    """Verifies callers of generic modules never leak or drop monomorphizations.

    Covers:
    1. Importing generic leaf `a` before intermediate caller `b` on a second
       run still monomorphizes `b`'s call onto `a`'s live session.
    2. Sibling callers `b` (`int`) and `c` (`String`) do not overwrite each
       other's monomorphizations in `_session_cache`.
    3. Diamond imports hitting per-compilation `checked_results` still
       propagate `has_generic_dep` so `b2` cannot pollute `_module_cache`.
    4. Open-buffer `source_overrides` uphold the same invariant.
    5. Non-generic sibling `d` remains cached in `_module_cache`/`_session_cache`
       and `_parsed_ast_cache` avoids re-parsing `a`/`b`.
    """
    import os
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.parse_utils import parse_source
    from sapphire.semantics.import_loader import ImportLoaderMixin
    from sapphire.semantics.type_checker import TypeChecker

    ImportLoaderMixin.clear_cache()
    with tempfile.TemporaryDirectory() as tmp:
      a_path = str(Path(os.path.join(tmp, "gen_a.sp")).resolve())
      d_path = str(Path(os.path.join(tmp, "plain_d.sp")).resolve())
      b_path = str(Path(os.path.join(tmp, "caller_b.sp")).resolve())
      c_path = str(Path(os.path.join(tmp, "caller_c.sp")).resolve())
      b2_path = str(Path(os.path.join(tmp, "caller_b2.sp")).resolve())

      with open(a_path, "w", encoding="utf-8") as fh:
        fh.write(
          "export { put }\n"
          "func put<T>(k: int, v: T, var m: [int: T]) {\n"
          "  m[k] = copy v;\n"
          "}\n"
        )
      with open(d_path, "w", encoding="utf-8") as fh:
        fh.write("export { BASE }\nlet BASE: int = 10;\n")
      b_src = (
        "import gen_a;\n"
        "import plain_d;\n"
        "export { store_int }\n"
        "func store_int(var m: [int: int]): int {\n"
        "  gen_a.put(1, plain_d.BASE, m);\n"
        "  return m.get(1) ?? 0;\n"
        "}\n"
      )
      with open(b_path, "w", encoding="utf-8") as fh:
        fh.write(b_src)
      with open(c_path, "w", encoding="utf-8") as fh:
        fh.write(
          "import gen_a;\n"
          "export { store_str }\n"
          "func store_str(var m: [int: String]): String {\n"
          '  gen_a.put(1, "ok", m);\n'
          '  return m.get(1) ?? "";\n'
          "}\n"
        )
      with open(b2_path, "w", encoding="utf-8") as fh:
        fh.write(
          "import gen_a;\n"
          "export { store_bool }\n"
          "func store_bool(var m: [int: bool]): bool {\n"
          "  gen_a.put(1, true, m);\n"
          "  return m.get(1) ?? false;\n"
          "}\n"
        )

      def _mono_names(checker: TypeChecker) -> set[str]:
        a_ast = checker._imported_module_sessions[a_path][0]
        return {
          getattr(decl, "name", "")
          for decl in a_ast.declarations
          if getattr(decl, "is_monomorphized", False)
        }

      t1_path = os.path.join(tmp, "t1.sp")
      t1_src = (
        "import caller_b;\n"
        "func main(): int {\n"
        "  var m: [int: int] = {};\n"
        "  return caller_b.store_int(m);\n"
        "}\n"
      )
      t2_path = os.path.join(tmp, "t2.sp")
      t2_src = (
        "import gen_a;\n"
        "import caller_b;\n"
        "func main(): int {\n"
        "  var m: [int: int] = {};\n"
        "  gen_a.put(2, 99, m);\n"
        "  return caller_b.store_int(m);\n"
        "}\n"
      )
      t3_path = os.path.join(tmp, "t3.sp")
      t3_src = (
        "import caller_c;\n"
        "func main(): String {\n"
        "  var m: [int: String] = {};\n"
        "  return caller_c.store_str(m);\n"
        "}\n"
      )
      t4_path = os.path.join(tmp, "t4.sp")
      t4_src = (
        "import caller_b;\n"
        "import caller_c;\n"
        "import caller_b2;\n"
        "func main(): int {\n"
        "  var mi: [int: int] = {};\n"
        "  var ms: [int: String] = {};\n"
        "  var mb: [int: bool] = {};\n"
        "  let _ = caller_c.store_str(ms);\n"
        "  let _ = caller_b2.store_bool(mb);\n"
        "  return caller_b.store_int(mi);\n"
        "}\n"
      )

      with patch(
        "sapphire.semantics.import_loader.parse_source",
        side_effect=parse_source,
      ) as mock_parse:
        # Run 1: check `caller_b`; `plain_d` is cached, `gen_a`/`caller_b` are not.
        c1 = self._check(t1_src, source_file_path=t1_path)
        self.assertIn("put__int", _mono_names(c1))
        self.assertNotIn(a_path, ImportLoaderMixin._module_cache)
        self.assertNotIn(a_path, ImportLoaderMixin._session_cache)
        self.assertNotIn(b_path, ImportLoaderMixin._module_cache)
        self.assertNotIn(b_path, ImportLoaderMixin._session_cache)
        self.assertIn(d_path, ImportLoaderMixin._module_cache)
        self.assertIn(d_path, ImportLoaderMixin._session_cache)
        parse_count_after_t1 = mock_parse.call_count

        # Run 2: import `gen_a` before `caller_b`; `put__int` must still be
        # monomorphized onto `c2`'s fresh `gen_a` session without re-parsing.
        c2 = self._check(t2_src, source_file_path=t2_path)
        self.assertIn("put__int", _mono_names(c2))
        self.assertEqual(mock_parse.call_count, parse_count_after_t1)

        # Run 3 & 4: sibling `caller_c` and diamond `caller_b` + `caller_c` +
        # `caller_b2` must preserve all monomorphizations without cache leaks.
        c3 = self._check(t3_src, source_file_path=t3_path)
        self.assertIn("put__String", _mono_names(c3))
        self.assertNotIn(c_path, ImportLoaderMixin._module_cache)
        self.assertNotIn(a_path, ImportLoaderMixin._session_cache)

        c4 = self._check(t4_src, source_file_path=t4_path)
        self.assertTrue(
          {"put__int", "put__String", "put__bool"}.issubset(_mono_names(c4))
        )
        self.assertNotIn(b2_path, ImportLoaderMixin._module_cache)
        self.assertNotIn(b2_path, ImportLoaderMixin._session_cache)

      # Open-buffer overrides must also avoid caching generic dependents.
      override_ast = ASTBuilder().visit(parse_source(t1_src).tree)
      override_tc = TypeChecker(
        source_file_path=t1_path,
        source_content=t1_src,
        source_overrides={b_path: b_src},
      )
      override_tc.check(override_ast)
      self.assertNotIn(b_path, ImportLoaderMixin._override_module_cache)
      self.assertNotIn(a_path, ImportLoaderMixin._override_session_cache)
      self.assertNotIn(b_path, ImportLoaderMixin._override_session_cache)

      ImportLoaderMixin.clear_cache()


if __name__ == "__main__":
  unittest.main()
