"""Unit tests for DeclarationPass in src/semantics/declaration_pass.py."""

import os
import tempfile
import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.common.errors import SemanticError
from sapphire.parser.ast import IdentifierNode, ParameterNode
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.declaration_pass import DeclarationPass
from sapphire.semantics.type_checker import TypeChecker


def _parse_program(source: str):
  """Parses *source* into a Sapphire AST ProgramNode."""
  lexer = SapphireLexer(InputStream(source))
  lexer.removeErrorListeners()
  parser = SapphireParser(CommonTokenStream(lexer))
  parser.removeErrorListeners()
  return ASTBuilder().visit(parser.program())


class TestDeclarationPass(unittest.TestCase):
  """Unit tests for parameter default validation and declaration helpers."""

  def setUp(self):
    DeclarationPass.clear_cache()

  def test_validate_parameter_defaults_valid(self):
    checker = TypeChecker()
    p1 = ParameterNode(False, "a")
    p2 = ParameterNode(False, "b", default_expr=IdentifierNode("x"))
    DeclarationPass.validate_parameter_defaults(checker, [p1, p2])
    self.assertEqual(len(checker.errors), 0)

  def test_validate_parameter_defaults_invalid_ordering(self):
    checker = TypeChecker()
    p1 = ParameterNode(False, "a", default_expr=IdentifierNode("x"))
    p2 = ParameterNode(False, "b")
    DeclarationPass.validate_parameter_defaults(checker, [p1, p2])
    self.assertEqual(len(checker.errors), 1)
    self.assertIn("cannot follow a parameter with a default value", checker.errors[0])

  def test_imported_mutable_var_export_propagates_without_cascading(self):
    """Verifies imported mutable export error propagates while valid sibling exports still resolve."""
    with tempfile.TemporaryDirectory() as tmpdir:
      dep_sp = os.path.join(tmpdir, "dep_mod.sp")
      with open(dep_sp, "w", encoding="utf-8") as f:
        f.write(
            "export {\n"
            "  StructA,\n"
            "  state\n"
            "}\n"
            "struct StructA {\n"
            "  var value: int = 1;\n"
            "}\n"
            "var state: int = 0;\n"
        )
      main_sp = os.path.join(tmpdir, "main.sp")
      main_code = (
          "import dep_mod;\n"
          "func use_valid(): int {\n"
          "  let item = dep_mod.StructA {};\n"
          "  return item.value;\n"
          "}\n"
      )
      checker = TypeChecker(source_file_path=main_sp, source_content=main_code)
      with self.assertRaises(SemanticError):
        checker.check(_parse_program(main_code))
      self.assertEqual(len(checker.errors), 1)
      self.assertIn("dep_mod.sp", checker.errors[0])
      self.assertNotIn("StructA", checker.errors[0])

  def test_imported_duplicate_export_block_reports_syntax_error(self):
    """Verifies duplicate export block SyntaxError from ASTBuilder propagates."""
    with tempfile.TemporaryDirectory() as tmpdir:
      dup_sp = os.path.join(tmpdir, "dup_export.sp")
      with open(dup_sp, "w", encoding="utf-8") as f:
        f.write(
            "export { foo }\n"
            "export { foo }\n"
            "func foo(): int { return 1; }\n"
        )
      main_sp = os.path.join(tmpdir, "main.sp")
      main_code = "import dup_export;\n"
      checker = TypeChecker(source_file_path=main_sp, source_content=main_code)
      with self.assertRaises(SemanticError) as ctx:
        checker.check(_parse_program(main_code))
      self.assertIn("Syntax Error [E_SYNTAX]:", str(ctx.exception))
      self.assertIn("Only a single export block is allowed", str(ctx.exception))

  def test_diamond_import_deduplicates_errors(self):
    """Verifies diamond imports report errors from shared leaf module only once."""
    with tempfile.TemporaryDirectory() as tmpdir:
      broken_sp = os.path.join(tmpdir, "leaf.sp")
      left_sp = os.path.join(tmpdir, "left.sp")
      right_sp = os.path.join(tmpdir, "right.sp")
      main_sp = os.path.join(tmpdir, "main.sp")
      with open(broken_sp, "w", encoding="utf-8") as f:
        f.write("let broken: int = \"bad\";\n")
      with open(left_sp, "w", encoding="utf-8") as f:
        f.write("import leaf;\n")
      with open(right_sp, "w", encoding="utf-8") as f:
        f.write("import leaf;\n")

      main_code = "import left;\nimport right;\n"
      checker = TypeChecker(source_file_path=main_sp, source_content=main_code)
      with self.assertRaises(SemanticError):
        checker.check(_parse_program(main_code))
      self.assertEqual(len(checker.errors), 1)
      self.assertIn("leaf.sp", checker.errors[0])
      self.assertNotIn(os.path.abspath(broken_sp), DeclarationPass._module_cache)
      self.assertNotIn(os.path.abspath(left_sp), DeclarationPass._module_cache)
      self.assertNotIn(os.path.abspath(right_sp), DeclarationPass._module_cache)

  def test_circular_import_terminates_without_caching(self):
    """Verifies mutually importing modules report E_INVALID_MODULE without caching."""
    with tempfile.TemporaryDirectory() as tmpdir:
      a_sp = os.path.join(tmpdir, "mod_a.sp")
      b_sp = os.path.join(tmpdir, "mod_b.sp")
      main_sp = os.path.join(tmpdir, "main.sp")
      with open(a_sp, "w", encoding="utf-8") as f:
        f.write("import mod_b;\n")
      with open(b_sp, "w", encoding="utf-8") as f:
        f.write("import mod_a;\n")

      main_code = "import mod_a;\n"
      checker = TypeChecker(source_file_path=main_sp, source_content=main_code)
      with self.assertRaises(SemanticError) as ctx:
        checker.check(_parse_program(main_code))
      self.assertIn("E_INVALID_MODULE", str(ctx.exception))
      self.assertIn("Circular import detected", str(ctx.exception))
      self.assertTrue(
        any(
          d.code == "E_INVALID_MODULE" and "Circular import detected" in d.message
          for d in checker.diagnostics
        )
      )
      self.assertNotIn(os.path.abspath(a_sp), DeclarationPass._module_cache)
      self.assertNotIn(os.path.abspath(b_sp), DeclarationPass._module_cache)

  def test_self_import_and_three_way_cycle_rejected(self):
    """Verifies self-imports and 3-way circular import chains emit E_INVALID_MODULE."""
    with tempfile.TemporaryDirectory() as tmpdir:
      self_sp = os.path.join(tmpdir, "self_mod.sp")
      self_code = "import self_mod;\nfunc main() {}\n"
      with open(self_sp, "w", encoding="utf-8") as f:
        f.write(self_code)

      checker_self = TypeChecker(
        source_file_path=self_sp, source_content=self_code
      )
      with self.assertRaises(SemanticError) as ctx_self:
        checker_self.check(_parse_program(self_code))
      self.assertIn("E_INVALID_MODULE", str(ctx_self.exception))
      self.assertIn("cannot import itself", str(ctx_self.exception))
      self.assertNotIn(os.path.abspath(self_sp), DeclarationPass._module_cache)

      # Importing a self-importing module also fails and does not cache it.
      entry_sp = os.path.join(tmpdir, "entry.sp")
      entry_code = "import self_mod;\nfunc main() {}\n"
      checker_entry = TypeChecker(
        source_file_path=entry_sp, source_content=entry_code
      )
      with self.assertRaises(SemanticError) as ctx_entry:
        checker_entry.check(_parse_program(entry_code))
      self.assertIn("E_INVALID_MODULE", str(ctx_entry.exception))
      self.assertIn("cannot import itself", str(ctx_entry.exception))
      self.assertNotIn(os.path.abspath(self_sp), DeclarationPass._module_cache)

      # 3-way circular import chain: cycle_a -> cycle_b -> cycle_c -> cycle_a.
      a_sp = os.path.join(tmpdir, "cycle_a.sp")
      b_sp = os.path.join(tmpdir, "cycle_b.sp")
      c_sp = os.path.join(tmpdir, "cycle_c.sp")
      with open(a_sp, "w", encoding="utf-8") as f:
        f.write(
          "import cycle_b;\nexport { fa }\nfunc fa(): int { return cycle_b.fb(); }\n"
        )
      with open(b_sp, "w", encoding="utf-8") as f:
        f.write(
          "import cycle_c;\nexport { fb }\nfunc fb(): int { return cycle_c.fc(); }\n"
        )
      with open(c_sp, "w", encoding="utf-8") as f:
        f.write(
          "import cycle_a;\nexport { fc }\nfunc fc(): int { return 1; }\n"
        )

      root_sp = os.path.join(tmpdir, "root.sp")
      root_code = "import cycle_a;\nfunc main() {}\n"
      checker_3 = TypeChecker(
        source_file_path=root_sp, source_content=root_code
      )
      with self.assertRaises(SemanticError) as ctx_3:
        checker_3.check(_parse_program(root_code))
      self.assertIn("E_INVALID_MODULE", str(ctx_3.exception))
      self.assertIn(
        "Circular import detected involving module 'cycle_a'.",
        str(ctx_3.exception),
      )
      for path in (a_sp, b_sp, c_sp):
        self.assertNotIn(os.path.abspath(path), DeclarationPass._module_cache)

  def test_mutable_var_type_alias_rejected(self):
    """Verifies PG-1: mutable `var` cannot alias a struct, enum, or trait type."""
    local_struct_code = """
    struct Foo { var x: int = 1; }
    var a = Foo;
    func main() {}
    """
    with self.assertRaises(SemanticError) as ctx1:
      TypeChecker().check(_parse_program(local_struct_code))
    self.assertIn(
      "Type alias 'a' cannot be declared mutable with 'var'",
      str(ctx1.exception),
    )

    local_enum_code = """
    enum Color { Red, Blue }
    var c = Color;
    func main() {}
    """
    with self.assertRaises(SemanticError) as ctx2:
      TypeChecker().check(_parse_program(local_enum_code))
    self.assertIn(
      "Type alias 'c' cannot be declared mutable with 'var'",
      str(ctx2.exception),
    )

    local_trait_code = """
    trait Greeter { func hi(): String; }
    var g = Greeter;
    func main() {}
    """
    with self.assertRaises(SemanticError) as ctx3:
      TypeChecker().check(_parse_program(local_trait_code))
    self.assertIn(
      "Type alias 'g' cannot be declared mutable with 'var'",
      str(ctx3.exception),
    )

    # Immutable `let` type alias remains valid.
    valid_let_alias = """
    struct Foo { var x: int = 1; }
    let Alias = Foo;
    func main() {
      let inst = Alias { x = 2 };
    }
    """
    TypeChecker().check(_parse_program(valid_let_alias))

    # Imported struct/value distinction: `var a = dep.Foo` fails,
    # while `var v = dep.VALUE` succeeds.
    with tempfile.TemporaryDirectory() as tmpdir:
      dep_sp = os.path.join(tmpdir, "dep.sp")
      with open(dep_sp, "w", encoding="utf-8") as f:
        f.write(
          "export { Foo, VALUE }\n"
          "struct Foo { var x: int = 1; }\n"
          "let VALUE: int = 42;\n"
        )
      main_sp = os.path.join(tmpdir, "main.sp")
      bad_imported = "import dep;\nvar a = dep.Foo;\nfunc main() {}\n"
      with self.assertRaises(SemanticError) as ctx4:
        TypeChecker(
          source_file_path=main_sp, source_content=bad_imported
        ).check(_parse_program(bad_imported))
      self.assertIn(
        "Type alias 'a' cannot be declared mutable with 'var'",
        str(ctx4.exception),
      )

      ok_imported = (
        "import dep;\n"
        "let Alias = dep.Foo;\n"
        "var v = dep.VALUE;\n"
        "func main() { v = 10; let f = Alias { x = v }; }\n"
      )
      TypeChecker(source_file_path=main_sp, source_content=ok_imported).check(
        _parse_program(ok_imported)
      )

  def test_omitted_parameter_type_rejected(self):
    """Verifies PG-7: named functions, trait methods, and impl methods require parameter types."""
    invalid_cases = [
      ("func foo(x) {}\nfunc main() {}\n", "x", "foo"),
      ("func foo(x = 5) {}\nfunc main() {}\n", "x", "foo"),
      ("func id<T>(x) {}\nfunc main() {}\n", "x", "id"),
      ("trait T { func bar(x); }\nfunc main() {}\n", "x", "bar"),
      ("trait T { func bar(x) {} }\nfunc main() {}\n", "x", "bar"),
      (
        "struct S {}\nimpl S { func baz(x) {} }\nfunc main() {}\n",
        "x",
        "baz",
      ),
      (
        "struct S {}\nimpl S { var func mut_baz(var x) {} }\nfunc main() {}\n",
        "x",
        "mut_baz",
      ),
      (
        "struct S {}\nimpl S { static func make(x) {} }\nfunc main() {}\n",
        "x",
        "make",
      ),
      (
        "struct S { var v: int; }\n"
        "impl S { func __init__(x) { self.v = 1; } }\n"
        "func main() {}\n",
        "x",
        "__init__",
      ),
      (
        "trait T { func run(x: int); }\n"
        "struct S {}\n"
        "impl T for S { func run(x) {} }\n"
        "func main() {}\n",
        "x",
        "run",
      ),
    ]
    for code, param_name, fn_name in invalid_cases:
      with self.subTest(code=code):
        with self.assertRaises(SemanticError) as ctx:
          TypeChecker().check(_parse_program(code))
        self.assertIn(
          f"Parameter '{param_name}' of '{fn_name}' requires an explicit type annotation.",
          str(ctx.exception),
        )

    # Untyped lambda parameters must continue to work via contextual inference.
    valid_lambda = """
    func apply(f: (int) -> int, v: int): int {
      return f(v);
    }
    func main() {
      let doubled = apply(x -> x * 2, 21);
      let f: (int) -> int = (n) -> n + 1;
      let res = f(doubled);
    }
    """
    TypeChecker().check(_parse_program(valid_lambda))

  def test_broken_module_not_cached_and_transitive_edit_invalidates_mid(self):
    """Verifies broken modules skip cache and transitive dependency edits invalidate mid cache."""
    with tempfile.TemporaryDirectory() as tmpdir:
      leaf_sp = os.path.join(tmpdir, "leaf.sp")
      mid_sp = os.path.join(tmpdir, "mid.sp")
      main_sp = os.path.join(tmpdir, "main.sp")
      with open(leaf_sp, "w", encoding="utf-8") as f:
        f.write("export { val }\nlet val: int = 10;\n")
      with open(mid_sp, "w", encoding="utf-8") as f:
        f.write("import leaf;\nexport { get_v }\nfunc get_v(): int { return leaf.val; }\n")

      main_code = "import mid;\nfunc main(): int { return mid.get_v(); }\n"
      checker1 = TypeChecker(source_file_path=main_sp, source_content=main_code)
      checker1.check(_parse_program(main_code))
      real_leaf = os.path.realpath(leaf_sp)
      real_mid = os.path.realpath(mid_sp)
      self.assertIn(real_leaf, DeclarationPass._module_cache)
      self.assertIn(real_mid, DeclarationPass._module_cache)

      # Break leaf.sp with a different file size/content; cached mid must invalidate.
      with open(leaf_sp, "w", encoding="utf-8") as f:
        f.write('export { val }\nlet val: int = "broken_leaf_value";\n')

      checker2 = TypeChecker(source_file_path=main_sp, source_content=main_code)
      with self.assertRaises(SemanticError) as ctx:
        checker2.check(_parse_program(main_code))
      self.assertIn("leaf.sp", str(ctx.exception))
      self.assertNotIn(real_leaf, DeclarationPass._module_cache)
      self.assertNotIn(real_mid, DeclarationPass._module_cache)

  def test_pg16_builtin_shadowing_rejected(self):
    """PG-16: Import aliases, lets, and funcs cannot shadow built-in types/funcs."""
    cases = [
      'import std.math as String;\nfunc main() { let s: String = "hi"; }',
      'import std.math as print;\nfunc main() { print("hi"); }',
      "let String = 1;\nfunc main() {}",
      "func Arena() {}\nfunc main() {}",
    ]
    for src in cases:
      with self.subTest(src=src):
        with self.assertRaises(SemanticError) as ctx:
          TypeChecker(source_content=src).check(_parse_program(src))
        self.assertIn("E_DUPLICATE_SYMBOL", str(ctx.exception))

  def test_pg20_type_aliases_in_traits_and_forward_funcs(self):
    """PG-20: Module type aliases resolve in traits, forward funcs, and chains."""
    src = """
    func use_forward(a: ChainedAlias): int { return a.x; }
    trait Consumer { func take(a: Alias): int; }
    struct Foo { var x: int = 1; }
    let ChainedAlias = Alias;
    let Alias = Foo;
    func main() {
      let f = ChainedAlias { x = 42 };
      let _ = use_forward(f);
    }
    """
    TypeChecker(source_content=src).check(_parse_program(src))

  def test_phase5_poisoned_parse_error_module_suppresses_cascades(self):
    """Phase 5: Failed-to-parse imported modules suppress secondary member/type cascades."""
    with tempfile.TemporaryDirectory() as tmpdir:
      broken_sp = os.path.join(tmpdir, "broken.sp")
      importer_sp = os.path.join(tmpdir, "importer.sp")
      with open(broken_sp, "w", encoding="utf-8") as f:
        f.write('export { SomeType, some_fn }\nfunc some_fn() { print(f"{1}}"); }\n')

      importer_code = (
        "import broken;\n"
        "func use_it(x: broken.SomeType): int {\n"
        "  let y = broken.some_fn(x);\n"
        "  return 0;\n"
        "}\n"
      )
      checker = TypeChecker(
        source_file_path=importer_sp, source_content=importer_code
      )
      with self.assertRaises(SemanticError) as ctx:
        checker.check(_parse_program(importer_code))
      err_str = str(ctx.exception)
      self.assertIn("E_SYNTAX", err_str)
      self.assertNotIn("has no exported member", err_str)
      self.assertNotIn("does not export type", err_str)
      self.assertNotIn("Target is not callable", err_str)

  def test_phase4_source_overrides_bypass_cache_and_trait_alias(self):
    """Covers LSP source_overrides bypassing module cache and module trait aliases."""
    with tempfile.TemporaryDirectory() as tmpdir:
      lib_sp = os.path.join(tmpdir, "lib_mod.sp")
      app_sp = os.path.join(tmpdir, "app.sp")
      with open(lib_sp, "w", encoding="utf-8") as f:
        f.write("export { val }\nfunc val(): int { return 1; }\n")
      app_src = "import lib_mod;\nfunc main(): int { return lib_mod.val(); }\n"
      with open(app_sp, "w", encoding="utf-8") as f:
        f.write(app_src)

      # Prime global module cache from disk
      TypeChecker(source_file_path=app_sp, source_content=app_src).check(
        _parse_program(app_src)
      )
      real_lib = os.path.realpath(lib_sp)
      self.assertIn(real_lib, DeclarationPass._module_cache)

      # Override in-memory buffer with incompatible return type; must bypass cache
      override_src = 'export { val }\nfunc val(): String { return "x"; }\n'
      with self.assertRaises(SemanticError) as ctx:
        TypeChecker(
          source_file_path=app_sp,
          source_content=app_src,
          source_overrides={real_lib: override_src},
        ).check(_parse_program(app_src))
      self.assertIn("E_INVALID_RETURN", str(ctx.exception))

    # Module-level trait alias
    trait_alias_src = """
    trait Drawable { func draw(): int; }
    let Renderable = Drawable;
    struct Box { var id: int; }
    impl Drawable for Box { func draw(): int { return self.id; } }
    func paint(r: Renderable): int { return r.draw(); }
    func main(): int { return paint(Box { id = 9 }); }
    """
    TypeChecker(source_content=trait_alias_src).check(
      _parse_program(trait_alias_src)
    )


if __name__ == "__main__":
  unittest.main()
