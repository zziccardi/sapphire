"""Unit tests for ASTBuilder visitor defined in ast_builder.py.

This module parses Sapphire source code snippets into ASTs using ANTLR and the
ASTBuilder visitor, verifying the correctness of the translation.
"""

import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.parser.ast import (
  ArrayTypeNode,
  BasicTypeNode,
  BinaryOpNode,
  BreakNode,
  CallNode,
  CastExprNode,
  CloneNode,
  ContinueNode,
  IdentifierNode,
  IfNode,
  InterpolatedStringNode,
  LiteralNode,
  MapTypeNode,
  MoveNode,
  ProgramNode,
  StructDeclNode,
  StructInitializerNode,
  VarDeclNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser


class TestASTBuilder(unittest.TestCase):
  """Unit tests for ASTBuilder visitor class."""

  def _get_ast(self, code: str) -> ProgramNode:
    """Helper to parse a Sapphire code string and return the Program AST Node."""
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    lexer.removeErrorListeners()
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    parser.removeErrorListeners()
    tree = parser.program()
    if parser.getNumberOfSyntaxErrors() > 0:
      raise SyntaxError(f"Syntax error while parsing code string:\n{code}")
    builder = ASTBuilder()
    return builder.visit(tree)

  def test_variable_declaration(self):
    """Verifies parsing of a simple variable declaration."""
    ast = self._get_ast("let x: int = 42;")
    self.assertIsInstance(ast, ProgramNode)
    self.assertEqual(len(ast.declarations), 1)

    decl = ast.declarations[0]
    self.assertIsInstance(decl, VarDeclNode)
    self.assertFalse(decl.is_mutable)
    self.assertEqual(decl.name, "x")

    # Check type
    self.assertIsInstance(decl.val_type, BasicTypeNode)
    self.assertEqual(decl.val_type.name, "int")

    # Check expression value
    self.assertIsInstance(decl.expr, LiteralNode)
    self.assertEqual(decl.expr.value, 42)
    self.assertEqual(decl.expr.lit_type, "int")

  def test_mutable_variable_declaration(self):
    """Verifies parsing of a mutable variable declaration without explicit type."""
    ast = self._get_ast('var name = "Sapphire";')
    self.assertEqual(len(ast.declarations), 1)

    decl = ast.declarations[0]
    self.assertIsInstance(decl, VarDeclNode)
    self.assertTrue(decl.is_mutable)
    self.assertEqual(decl.name, "name")
    self.assertIsNone(decl.val_type)

    self.assertIsInstance(decl.expr, LiteralNode)
    self.assertEqual(decl.expr.value, "Sapphire")
    self.assertEqual(decl.expr.lit_type, "string")

  def test_binary_operators(self):
    """Verifies parsing of arithmetic and comparative expression operations."""
    ast = self._get_ast("let result = 10 + 20 * 30;")
    self.assertEqual(len(ast.declarations), 1)

    decl = ast.declarations[0]
    self.assertIsInstance(decl, VarDeclNode)
    expr = decl.expr
    self.assertIsInstance(expr, BinaryOpNode)
    self.assertEqual(expr.op, "+")
    self.assertIsInstance(expr.left, LiteralNode)
    self.assertEqual(expr.left.value, 10)

    self.assertIsInstance(expr.right, BinaryOpNode)
    self.assertEqual(expr.right.op, "*")
    self.assertEqual(expr.right.left.value, 20)
    self.assertEqual(expr.right.right.value, 30)

  def test_cast_expression(self):
    """Verifies type cast expressions ('expr as type') are built into CastExprNode."""
    ast = self._get_ast("let f = 10 as float;")
    stmt = ast.declarations[0]
    self.assertIsInstance(stmt, VarDeclNode)
    expr = stmt.exprs[0]
    self.assertIsInstance(expr, CastExprNode)
    self.assertIsInstance(expr.expr, LiteralNode)
    self.assertEqual(expr.expr.value, 10)
    self.assertEqual(expr.target_type.name, "float")

  def test_struct_declaration(self):
    """Verifies struct declarations are parsed with correct field attributes."""
    code = """
    struct Point {
      let x: float;
      var y: float;
    }
    """
    ast = self._get_ast(code)
    self.assertEqual(len(ast.declarations), 1)

    struct_decl = ast.declarations[0]
    self.assertIsInstance(struct_decl, StructDeclNode)
    self.assertEqual(struct_decl.name, "Point")
    self.assertIsNone(struct_decl.parent_name)
    self.assertEqual(len(struct_decl.fields), 2)

    field1 = struct_decl.fields[0]
    self.assertFalse(field1.is_mutable)
    self.assertEqual(field1.name, "x")
    self.assertEqual(field1.field_type.name, "float")

    field2 = struct_decl.fields[1]
    self.assertTrue(field2.is_mutable)
    self.assertEqual(field2.name, "y")
    self.assertEqual(field2.field_type.name, "float")

  def test_multi_parent_struct_declaration(self):
    """Verifies parsing of multi-parent struct declarations."""
    ast = self._get_ast("""
    struct Position { var x: float; var y: float; }
    struct Health { var hp: int; }
    struct Player: Position, Health { var name: string; }
    """)
    player_decl = ast.declarations[2]
    self.assertEqual(player_decl.name, "Player")
    self.assertEqual(player_decl.parent_names, ["Position", "Health"])
    self.assertEqual(player_decl.parent_name, "Position")
    self.assertEqual(len(player_decl.parent_spans), 2)
    self.assertEqual(player_decl.parent_spans[0].name, "Position")
    self.assertEqual(player_decl.parent_spans[1].name, "Health")

  def test_dotted_parent_struct_declaration(self):
    """Verifies parsing of struct declarations inheriting from imported modules (e.g. struct Character: entity.Entity)."""
    ast = self._get_ast("""
    struct Character: entity.Entity { var x: float; }
    """)
    char_decl = ast.declarations[0]
    self.assertEqual(char_decl.name, "Character")
    self.assertEqual(char_decl.parent_names, ["entity.Entity"])
    self.assertEqual(char_decl.parent_name, "entity.Entity")
    self.assertEqual(len(char_decl.parent_spans), 1)
    self.assertEqual(char_decl.parent_spans[0].name, "entity.Entity")

  def test_additional_syntax(self):
    """Verifies parsing of standard if/else, multi-parameter lambdas, and other literals/expressions."""
    ast = self._get_ast("""
    func demo() {
      if true {
        let x = 1;
      } else if false {
        let y = 2;
      } else {
        let z = (3);
      }
    }
    """)
    self.assertEqual(len(ast.declarations), 1)

    ast_lambda = self._get_ast("let f = (a: int, b: float) -> int { return a; };")
    self.assertEqual(len(ast_lambda.declarations), 1)

  def test_proto_declaration(self):
    """Verifies that proto declarations are parsed correctly."""
    ast = self._get_ast("""
    proto Enemy {
      var health: int;
    }
    """)
    self.assertEqual(len(ast.declarations), 1)
    struct_decl = ast.declarations[0]
    self.assertIsInstance(struct_decl, StructDeclNode)
    self.assertEqual(struct_decl.name, "Enemy")
    self.assertTrue(struct_decl.is_prototype)

  def test_struct_initializer(self):
    """Verifies parsing of curly-brace struct initializers."""
    ast = self._get_ast("let sword = Weapon { damage = 45, durability = 100, };")
    self.assertEqual(len(ast.declarations), 1)
    decl = ast.declarations[0]
    self.assertIsInstance(decl, VarDeclNode)

    struct_init = decl.expr
    self.assertIsInstance(struct_init, StructInitializerNode)
    self.assertEqual(struct_init.struct_name, "Weapon")
    self.assertEqual(len(struct_init.fields), 2)
    self.assertEqual(struct_init.fields[0].name, "damage")
    self.assertEqual(struct_init.fields[0].expr.value, 45)
    self.assertEqual(struct_init.fields[1].name, "durability")
    self.assertEqual(struct_init.fields[1].expr.value, 100)

  def test_dotted_struct_initializer(self):
    """Verifies parsing of struct initializers using dotted module names (e.g. character.Unit { name = name })."""
    ast = self._get_ast("let u = character.Unit { name = name, stats = stats };")
    decl = ast.declarations[0]
    struct_init = decl.expr
    self.assertIsInstance(struct_init, StructInitializerNode)
    self.assertEqual(struct_init.struct_name, "character.Unit")
    self.assertEqual(len(struct_init.fields), 2)
    self.assertEqual(struct_init.fields[0].name, "name")


  def test_arena_parsing(self):
    """Verifies parsing of proto literal and clone expressions with explicit arenas and rejection of call-in-arena."""
    ast = self._get_ast("""
    let x = Point { x = 10 } in my_arena;
    let y = clone base in other_arena;
    """)
    self.assertEqual(len(ast.declarations), 2)

    decl1 = ast.declarations[0]
    self.assertIsInstance(decl1.expr, StructInitializerNode)
    self.assertEqual(decl1.expr.arena_expr.name, "my_arena")

    decl2 = ast.declarations[1]
    self.assertIsInstance(decl2.expr, CloneNode)
    self.assertEqual(decl2.expr.arena_expr.name, "other_arena")

    # Call expressions do not support trailing 'in <arena>'
    with self.assertRaises(SyntaxError):
      self._get_ast("let z = Enemy(hp = 100) in third_arena;")

  def test_enum_declaration(self):
    """Verifies parsing of enum declarations with auto and explicit values and trailing commas."""
    ast = self._get_ast("""
    enum Direction {
        North,
        East,
        South,
        West,
    }
    enum Status {
        Ok = 200,
        NotFound = 404,
    }
    """)
    self.assertEqual(len(ast.declarations), 2)

    enum1 = ast.declarations[0]
    self.assertEqual(enum1.name, "Direction")
    self.assertEqual(len(enum1.members), 4)
    self.assertEqual(enum1.members[0].name, "North")
    self.assertIsNone(enum1.members[0].value)

    enum2 = ast.declarations[1]
    self.assertEqual(enum2.name, "Status")
    self.assertEqual(len(enum2.members), 2)
    self.assertEqual(enum2.members[0].name, "Ok")
    self.assertEqual(enum2.members[0].value, 200)
    self.assertEqual(enum2.members[1].name, "NotFound")
    self.assertEqual(enum2.members[1].value, 404)

  def test_multi_return_and_bindings(self):
    """Verifies AST construction for multi-return functions and multi-variable declarations/assignments."""
    ast = self._get_ast("""
    func getPos(): float, float {
      return 10.0, 20.0;
    }
    let x, y = getPos();
    var a: float, b: float = 1.0, 2.0;
    a, b = getPos();
    """)
    self.assertEqual(len(ast.declarations), 4)

    # Multi-return function
    fn = ast.declarations[0]
    self.assertEqual(fn.name, "getPos")
    self.assertEqual(len(fn.return_types), 2)
    self.assertEqual(fn.return_types[0].name, "float")
    self.assertEqual(fn.return_types[1].name, "float")
    ret_stmt = fn.body.statements[0]
    self.assertEqual(len(ret_stmt.expressions), 2)

    # Multi-variable declaration unboxing function call
    var_decl1 = ast.declarations[1]
    self.assertEqual(var_decl1.names, ["x", "y"])
    self.assertEqual(len(var_decl1.exprs), 1)

    # Multi-variable declaration with literal list
    var_decl2 = ast.declarations[2]
    self.assertEqual(var_decl2.names, ["a", "b"])
    self.assertEqual(len(var_decl2.exprs), 2)

    # Multi-variable assignment
    assign_stmt = ast.declarations[3]
    self.assertEqual(len(assign_stmt.targets), 2)
    self.assertEqual(len(assign_stmt.exprs), 1)

  def test_visit_statement_directly(self):
    """Verifies direct invocation of visitStatement on ASTBuilder."""
    input_stream = InputStream("let x = 1;")
    lexer = SapphireLexer(input_stream)
    lexer.removeErrorListeners()
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    parser.removeErrorListeners()
    stmt_ctx = parser.statement()
    builder = ASTBuilder()
    stmt_node = builder.visitStatement(stmt_ctx)
    self.assertIsInstance(stmt_node, VarDeclNode)

  def test_function_type_with_multi_return(self):
    """Verifies parsing of function type signatures returning multiple types."""
    ast = self._get_ast("var fn: (int) -> (float, bool);")
    var_decl = ast.declarations[0]
    self.assertEqual(len(var_decl.val_types[0].return_types), 2)

  def test_string_enum_parsing(self):
    """Verifies AST construction for string-backed enum declarations."""
    ast = self._get_ast("""
    enum DrawMode {
      Fill = "fill",
      Line = "line",
      Default,
    }
    """)
    enum_decl = ast.declarations[0]
    self.assertEqual(enum_decl.name, "DrawMode")
    self.assertEqual(enum_decl.members[0].value, "fill")
    self.assertEqual(enum_decl.members[1].value, "line")
    self.assertIsNone(enum_decl.members[2].value)

  def test_trait_self_parameter_parsing(self):
    """Verifies AST construction for trait declarations with explicit self parameter."""
    ast = self._get_ast("""
    trait ImageHandle {
      func draw(self, x: float, y: float);
      func getWidth(var self): float;
    }
    """)
    trait_decl = ast.declarations[0]
    self.assertEqual(trait_decl.name, "ImageHandle")
    self.assertEqual(len(trait_decl.members), 2)
    self.assertEqual(trait_decl.members[0].parameters[0].name, "self")
    self.assertFalse(trait_decl.members[0].parameters[0].is_mutable)
    self.assertEqual(trait_decl.members[1].parameters[0].name, "self")
    self.assertTrue(trait_decl.members[1].parameters[0].is_mutable)

  def test_trait_export_annotation_parsing(self):
    """Verifies AST construction for trait methods with @export annotations."""
    ast = self._get_ast("""
    trait Graphics {
      @export("setColor")
      func setColorRGBA(r: float, g: float, b: float);
    }
    """)
    trait_decl = ast.declarations[0]
    self.assertEqual(len(trait_decl.members[0].annotations), 1)
    self.assertEqual(trait_decl.members[0].annotations[0].name, "export")
    self.assertEqual(trait_decl.members[0].annotations[0].arg, "setColor")

  def test_impl_member_leading_annotation_parsing(self):
    """Verifies AST construction for impl methods with annotations preceding static or var."""
    ast = self._get_ast("""
    impl Graphics for MockGraphics {
      @export("setColor")
      static func setColorRgba(r: float, g: float, b: float, a: float = 1.0) {}

      @export("mutate")
      var func mutateState() {}
    }
    """)
    impl_decl = ast.declarations[0]
    self.assertEqual(len(impl_decl.members), 2)

    m0 = impl_decl.members[0]
    self.assertEqual(m0.modifier, "static")
    self.assertEqual(m0.func_decl.name, "setColorRgba")
    self.assertEqual(len(m0.func_decl.annotations), 1)
    self.assertEqual(m0.func_decl.annotations[0].name, "export")
    self.assertEqual(m0.func_decl.annotations[0].arg, "setColor")

    m1 = impl_decl.members[1]
    self.assertEqual(m1.modifier, "var")
    self.assertEqual(m1.func_decl.name, "mutateState")
    self.assertEqual(len(m1.func_decl.annotations), 1)
    self.assertEqual(m1.func_decl.annotations[0].name, "export")
    self.assertEqual(m1.func_decl.annotations[0].arg, "mutate")


  def test_import_and_export_parsing(self):
    """Verifies AST construction for module imports and explicit export manifest."""
    ast = self._get_ast("""
    import lib.love2d.enums;
    import lib.love2d.graphics as gfx;

    export {
      Image,
      new_image as create_image,
      enums.DrawMode as mode,
    }

    struct Image {
      var handle: int;
    }
    """)
    self.assertEqual(len(ast.imports), 2)
    self.assertEqual(ast.imports[0].path, "lib.love2d.enums")
    self.assertIsNone(ast.imports[0].alias)
    self.assertEqual(ast.imports[1].path, "lib.love2d.graphics")
    self.assertEqual(ast.imports[1].alias, "gfx")

    self.assertIsNotNone(ast.export_block)
    specs = ast.export_block.specifiers
    self.assertEqual(len(specs), 3)
    self.assertEqual(specs[0].symbol, "Image")
    self.assertIsNone(specs[0].alias)
    self.assertEqual(specs[1].symbol, "new_image")
    self.assertEqual(specs[1].alias, "create_image")
    self.assertEqual(specs[2].module_prefix, "enums")
    self.assertEqual(specs[2].symbol, "DrawMode")

  def test_multiple_export_blocks_error(self):
    """Verifies that multiple export blocks raise a SapphireSyntaxError."""
    from sapphire.common.errors import SapphireSyntaxError
    with self.assertRaises(SapphireSyntaxError):
      self._get_ast("""
      export { A }
      export { B }
      """)

  def test_export_semicolon_error(self):
    """Verifies that an export block with a trailing semicolon causes a syntax error."""
    input_stream = InputStream("export { A };")
    lexer = SapphireLexer(input_stream)
    lexer.removeErrorListeners()
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    parser.removeErrorListeners()
    parser.program()
    self.assertGreater(parser.getNumberOfSyntaxErrors(), 0)


  def test_match_expression_ast(self):
    """Verifies AST construction for match expressions, match cases, yield statements, and ellipsis patterns."""
    from sapphire.parser.ast import (
      EllipsisPatternNode,
      MatchCaseNode,
      MatchExprNode,
      YieldNode,
    )


    ast = self._get_ast("""
    let res = match status {
      HttpStatus.Ok -> "OK",
      HttpStatus.NotFound -> {
        log("Not found");
        yield "Error";
      },
      ... -> "Fallback",
    };
    """)
    decl = ast.declarations[0]
    match_expr = decl.expr
    self.assertIsInstance(match_expr, MatchExprNode)
    self.assertEqual(len(match_expr.cases), 3)

    # Case 0: single expression
    self.assertIsInstance(match_expr.cases[0], MatchCaseNode)

    # Case 1: multi-statement block with yield
    self.assertIsInstance(match_expr.cases[1].body.statements[1], YieldNode)

    # Case 2: ellipsis pattern
    self.assertIsInstance(match_expr.cases[2].pattern, EllipsisPatternNode)

  def test_multi_pattern_match_expression_ast(self):
    """Verifies AST construction for comma-separated multi-pattern match arms."""
    ast = self._get_ast("""
    let res = match key {
      "up", "w" -> 1,
      "down", "s" -> -1,
      ... -> 0,
    };
    """)
    match_expr = ast.declarations[0].expr
    self.assertEqual(len(match_expr.cases), 3)
    self.assertEqual(len(match_expr.cases[0].patterns), 2)
    self.assertEqual(len(match_expr.cases[1].patterns), 2)
    self.assertEqual(len(match_expr.cases[2].patterns), 1)

  def test_map_literal_parsing(self):
    """Verifies AST construction for map literals with colons, commas, and trailing commas."""
    from sapphire.parser.ast import MapEntryNode, MapLiteralNode


    ast = self._get_ast("""
    let scores = {"alice": 100, "bob": 95,};
    """)
    decl = ast.declarations[0]
    map_expr = decl.expr
    self.assertIsInstance(map_expr, MapLiteralNode)
    self.assertEqual(len(map_expr.entries), 2)
    self.assertIsInstance(map_expr.entries[0], MapEntryNode)
    self.assertEqual(map_expr.entries[0].key.value, "alice")
    self.assertEqual(map_expr.entries[0].value.value, 100)
    self.assertEqual(map_expr.entries[1].key.value, "bob")
    self.assertEqual(map_expr.entries[1].value.value, 95)

  def test_map_for_loop_parsing(self):
    """Verifies AST construction for map for-in loop with key, val bindings."""
    from sapphire.parser.ast import ForNode, FuncDeclNode


    ast = self._get_ast("""
    func test() {
      for k, v in my_map {
        print(k);
      }
    }
    """)
    func_decl = ast.declarations[0]
    self.assertIsInstance(func_decl, FuncDeclNode)
    for_node = func_decl.body.statements[0]
    self.assertIsInstance(for_node, ForNode)
    self.assertEqual(for_node.key_var, "k")
    self.assertEqual(for_node.val_var, "v")


  def test_impl_block_generic_type_args(self):
    """Verifies AST construction for generic impl blocks with various type arguments."""
    from sapphire.parser.ast import ImplBlockNode


    ast1 = self._get_ast("impl Trait<int> for Struct<float> {}")
    impl1 = ast1.declarations[0]
    self.assertIsInstance(impl1, ImplBlockNode)
    self.assertEqual(len(impl1.trait_type_args), 1)
    self.assertEqual(len(impl1.struct_type_args), 1)

    ast2 = self._get_ast("impl Trait<int> for Struct {}")
    impl2 = ast2.declarations[0]
    self.assertIsInstance(impl2, ImplBlockNode)
    self.assertEqual(len(impl2.trait_type_args), 1)

    ast3 = self._get_ast("impl Trait for Struct<float> {}")
    impl3 = ast3.declarations[0]
    self.assertIsInstance(impl3, ImplBlockNode)
    self.assertEqual(len(impl3.struct_type_args), 1)

    ast4 = self._get_ast("impl Struct<int> {}")
    impl4 = ast4.declarations[0]
    self.assertIsInstance(impl4, ImplBlockNode)
    self.assertEqual(len(impl4.struct_type_args), 1)

    ast5 = self._get_ast("impl Trait<int, MyCustomArg> for Struct {}")
    impl5 = ast5.declarations[0]
    self.assertIsInstance(impl5, ImplBlockNode)
    self.assertEqual(len(impl5.trait_type_args), 2)
    self.assertEqual(impl5.type_params, [])

    ast6 = self._get_ast("impl<T> Trait<int, T> for Struct {}")
    impl6 = ast6.declarations[0]
    self.assertIsInstance(impl6, ImplBlockNode)
    self.assertIn("T", impl6.type_params)

  def test_interpolated_string(self):
    """Verifies parsing of Python-style f-strings."""
    ast = self._get_ast('let s = f"Hello {name}!";')
    var_decl = ast.declarations[0]
    self.assertIsInstance(var_decl.exprs[0], InterpolatedStringNode)
    parts = var_decl.exprs[0].parts
    self.assertEqual(len(parts), 3)
    self.assertIsInstance(parts[0], LiteralNode)
    self.assertEqual(parts[0].value, "Hello ")
    self.assertIsInstance(parts[1], IdentifierNode)
    self.assertEqual(parts[1].name, "name")
    self.assertEqual(parts[1].name_span.line, 1)
    self.assertEqual(parts[1].name_span.column, 17)
    self.assertIsInstance(parts[2], LiteralNode)
    self.assertEqual(parts[2].value, "!")

  def test_interpolated_string_escaped_braces_and_nested_quotes(self):
    """Verifies parsing of f-strings with escaped braces and nested quotes."""
    ast = self._get_ast('let s = f"Val: {{lit}} {user.get("id")}";')
    var_decl = ast.declarations[0]
    self.assertIsInstance(var_decl.exprs[0], InterpolatedStringNode)
    parts = var_decl.exprs[0].parts
    self.assertEqual(len(parts), 2)
    self.assertEqual(parts[0].value, "Val: {lit} ")

  def test_interpolated_string_escapes_and_branches(self):
    """Verifies parsing of empty f-string, escape sequences, single brace, and nested expr braces."""
    # Empty
    ast_empty = self._get_ast('let s = f"";')
    self.assertEqual(len(ast_empty.declarations[0].exprs[0].parts), 0)

    # Escape sequences \n \t \r \" \\ \{ \} \x
    ast_esc = self._get_ast('let s = f"a\\nb\\tc\\rd\\"e\\\\f\\{g\\}h\\x";')
    parts = ast_esc.declarations[0].exprs[0].parts
    self.assertEqual(parts[0].value, "a\nb\tc\rd\"e\\f{g}h\\x")

    # Escaped closing brace & nested brace in expression
    ast_brace = self._get_ast('let s = f"a}}b { {1: 2}[1] }";')
    parts2 = ast_brace.declarations[0].exprs[0].parts
    self.assertEqual(parts2[0].value, "a}b ")

    # PG-22: Lone '}' rejected, /* } */ comment inside interpolation works,
    # and \xNN / \uXXXX escapes match regular strings
    from sapphire.common.errors import SapphireSyntaxError

    with self.assertRaises(SapphireSyntaxError):
      self._get_ast('let s = f"lone }";')
    ast_comment = self._get_ast('let b = f"{1 /* } */}";')
    self.assertEqual(len(ast_comment.declarations[0].exprs[0].parts), 1)
    ast_hex = self._get_ast(r'let h = f"\x41\u0042\0";')
    self.assertEqual(ast_hex.declarations[0].exprs[0].parts[0].value, "AB\x00")

    # Escaped backslash inside expression quotes
    ast_expr_esc = self._get_ast('let s = f" { "\\"hello\\" "} ";')
    parts3 = ast_expr_esc.declarations[0].exprs[0].parts
    self.assertEqual(len(parts3), 3)

    # Direct parse with trailing backslash
    node_trailing = ASTBuilder()._parse_interpolated_string("hello\\")
    self.assertEqual(node_trailing.parts[0].value, "hello\\")

  def test_invalid_struct_initializer_syntax(self):
    """Verifies that malformed struct initializer field syntax without expression raises a clean SapphireSyntaxError."""
    from sapphire.common.errors import SapphireSyntaxError
    class MockToken:
      def getText(self): return "item"
    class MockCtx:
      def IDENTIFIER(self): return MockToken()
      def expression(self): return None
    with self.assertRaises(SapphireSyntaxError) as ctx:
      ASTBuilder().visitStructInitField(MockCtx())
    self.assertIn("must be assigned an expression using '='", str(ctx.exception))


  def test_collection_type_annotations(self):
    """Verifies parsing of array [T], fixed-size array [T; N], and map [K: V] type annotations."""
    ast_arr = self._get_ast('let arr: [int] = [1, 2];')
    decl_arr = ast_arr.declarations[0]
    self.assertIsInstance(decl_arr.val_types[0], ArrayTypeNode)
    self.assertEqual(decl_arr.val_types[0].element_type.name, "int")
    self.assertIsNone(decl_arr.val_types[0].size)

    ast_fixed = self._get_ast('let fixed_arr: [int; 3] = [1, 2, 3];')
    decl_fixed = ast_fixed.declarations[0]
    self.assertIsInstance(decl_fixed.val_types[0], ArrayTypeNode)
    self.assertEqual(decl_fixed.val_types[0].element_type.name, "int")
    self.assertEqual(decl_fixed.val_types[0].size, 3)

    ast_map = self._get_ast('let m: [String: int] = {"a": 1};')
    decl_map = ast_map.declarations[0]
    self.assertIsInstance(decl_map.val_types[0], MapTypeNode)
    self.assertEqual(decl_map.val_types[0].key_type.name, "String")
    self.assertEqual(decl_map.val_types[0].val_type.name, "int")

  def test_break_and_continue_statements(self):
    """Verifies AST construction for break and continue statements."""
    ast = self._get_ast('while true { continue; break; }')
    while_stmt = ast.declarations[0]
    stmts = while_stmt.block.statements
    self.assertIsInstance(stmts[0], ContinueNode)
    self.assertIsInstance(stmts[1], BreakNode)

  def test_while_statement_pure_condition_and_rejected_init(self):
    """Verifies that while loops accept pure boolean conditions and reject init statements."""
    from sapphire.parser.ast import WhileNode
    ast = self._get_ast("while count > 0 { count -= 1; }")
    while_stmt = ast.declarations[0]
    self.assertIsInstance(while_stmt, WhileNode)
    self.assertIsNotNone(while_stmt.condition)

    with self.assertRaises(SyntaxError):
      self._get_ast("while let x = 5; x > 0 { }")

  def test_const_keyword_rejected(self):
    """Verifies that the deprecated/dead 'const' keyword in parameters is rejected by grammar."""
    with self.assertRaises(SyntaxError):
      self._get_ast("func foo(const x: int) {}")

  def test_impl_trait_prefix(self):
    """Verifies AST building for trait prefix in impl block."""
    ast = self._get_ast('impl pkg.Trait for TargetStruct {}')
    impl = ast.declarations[0]
    self.assertEqual(impl.trait_name, "pkg.Trait")
    self.assertEqual(impl.struct_name, "TargetStruct")

  def test_guard_statement_ast(self):
    """Verifies AST construction for guard statements with semicolon clause separation and multi-variable binding."""
    from sapphire.parser.ast import GuardStmtNode

    code = """
    func test() {
      guard let x ?= opt; let a, b ?= get_pair(); x > 0 else {
        return;
      }
    }
    """
    ast = self._get_ast(code)
    func_decl = ast.declarations[0]
    guard_node = func_decl.body.statements[0]
    self.assertIsInstance(guard_node, GuardStmtNode)
    self.assertEqual(len(guard_node.clauses), 3)

    # Clause 1: let x ?= opt
    self.assertIsNotNone(guard_node.clauses[0].binding)
    self.assertEqual(guard_node.clauses[0].binding.let_name, "x")
    self.assertEqual(guard_node.clauses[0].binding.let_names, ["x"])

    # Clause 2: let a, b ?= get_pair()
    self.assertIsNotNone(guard_node.clauses[1].binding)
    self.assertEqual(guard_node.clauses[1].binding.let_names, ["a", "b"])

    # Clause 3: x > 0
    self.assertIsNotNone(guard_node.clauses[2].condition)


  def test_struct_field_omitted_type(self):
    """Verifies AST building for struct fields with omitted explicit types when assigned default values."""
    ast = self._get_ast('struct Point { var x = 10; let name = "origin"; }')
    struct_decl = ast.declarations[0]
    self.assertIsInstance(struct_decl, StructDeclNode)
    self.assertEqual(len(struct_decl.fields), 2)
    self.assertTrue(struct_decl.fields[0].is_mutable)
    self.assertEqual(struct_decl.fields[0].name, "x")
    self.assertIsNone(struct_decl.fields[0].field_type)
    self.assertIsInstance(struct_decl.fields[0].default_expr, LiteralNode)

    self.assertFalse(struct_decl.fields[1].is_mutable)
    self.assertEqual(struct_decl.fields[1].name, "name")
    self.assertIsNone(struct_decl.fields[1].field_type)
    self.assertIsInstance(struct_decl.fields[1].default_expr, LiteralNode)


  def test_yield_node_variants_and_to_dict(self):
    from sapphire.parser.ast import LiteralNode, YieldNode
    lit1 = LiteralNode(1, "int")
    node_single = YieldNode(expr=lit1)
    self.assertEqual(node_single.expr, lit1)
    d_single = node_single.to_dict()
    self.assertIn("exprs", d_single)
    self.assertIn("expr", d_single)

    node_single_exprs = YieldNode(exprs=lit1)
    self.assertEqual(node_single_exprs.expr, lit1)

    node_empty = YieldNode()
    self.assertIsNone(node_empty.expr)
    d_empty = node_empty.to_dict()
    self.assertIsNone(d_empty["expr"])

  def test_multi_binding_if_statement_ast(self):
    """Verifies AST construction for multi-binding if statements with and without conditions."""

    code = """
    func test() {
      if let a ?= opt1; let b ?= opt2; a > 0 && b > 0 {
        let x = 1;
      } else {
        let y = 2;
      }
    }
    """
    ast = self._get_ast(code)
    func_decl = ast.declarations[0]
    if_node = func_decl.body.statements[0]
    self.assertIsInstance(if_node, IfNode)
    self.assertEqual(len(if_node.bindings), 2)
    self.assertEqual(if_node.bindings[0].let_name, "a")
    self.assertTrue(if_node.bindings[0].is_unwrap)
    self.assertEqual(if_node.bindings[1].let_name, "b")
    self.assertTrue(if_node.bindings[1].is_unwrap)
    self.assertIsNotNone(if_node.condition)
    self.assertIsNotNone(if_node.then_block)
    self.assertIsNotNone(if_node.else_block)

    # Conditionless multi-binding
    code_no_cond = """
    func test2() {
      if let x ?= opt1; let y ?= opt2 {
        let z = 3;
      }
    }
    """
    ast2 = self._get_ast(code_no_cond)
    if_node2 = ast2.declarations[0].body.statements[0]
    self.assertEqual(len(if_node2.bindings), 2)
    self.assertIsNone(if_node2.condition)

  def test_move_expression(self):
    """Verifies parsing of explicit move expressions on variables."""
    ast = self._get_ast("let b = move a;")
    self.assertEqual(len(ast.declarations), 1)
    decl = ast.declarations[0]
    self.assertIsInstance(decl, VarDeclNode)
    self.assertIsInstance(decl.expr, MoveNode)
    self.assertEqual(decl.expr.name, "a")

  def test_move_in_function_calls(self):
    """Verifies move expressions in positional and named call arguments."""
    ast = self._get_ast("""
    func run() {
      consume(move resource);
      render(target = move buffer);
    }
    """)
    func_node = ast.declarations[0]
    stmt1 = func_node.body.statements[0]
    self.assertIsInstance(stmt1.expr, CallNode)
    self.assertIsInstance(stmt1.expr.arguments[0].expr, MoveNode)
    self.assertEqual(stmt1.expr.arguments[0].expr.name, "resource")

    stmt2 = func_node.body.statements[1]
    self.assertIsInstance(stmt2.expr, CallNode)
    self.assertEqual(stmt2.expr.arguments[0].name, "target")
    self.assertIsInstance(stmt2.expr.arguments[0].expr, MoveNode)
    self.assertEqual(stmt2.expr.arguments[0].expr.name, "buffer")

  def test_move_in_assignment(self):
    """Verifies move expression on the RHS of an assignment."""
    from sapphire.parser.ast import AssignmentNode
    ast = self._get_ast("""
    func run() {
      b = move a;
    }
    """)
    stmt = ast.declarations[0].body.statements[0]
    self.assertIsInstance(stmt, AssignmentNode)
    self.assertIsInstance(stmt.expr, MoveNode)
    self.assertEqual(stmt.expr.name, "a")

  def test_move_invalid_syntax(self):
    """Verifies that moving a non-identifier is rejected by the parser."""
    with self.assertRaises(SyntaxError):
      self._get_ast("let x = move 42;")

    with self.assertRaises(SyntaxError):
      self._get_ast("let x = move (a);")

    with self.assertRaises(SyntaxError):
      self._get_ast("let x = move;")

  def test_copy_expression_variants(self):
    """Verifies parsing of explicit copy expressions across postfix operands."""
    from sapphire.parser.ast import (
      BinaryOpNode,
      CopyNode,
      IndexExprNode,
      MemberAccessNode,
    )

    ast = self._get_ast("""
    func run() {
      let a = copy x;
      let b = copy obj.items;
      let c = copy arr[0];
      let d = copy get_items();
      let eq = copy x == copy y;
    }
    """)
    stmts = ast.declarations[0].body.statements
    self.assertIsInstance(stmts[0].expr, CopyNode)
    self.assertIsInstance(stmts[0].expr.expr, IdentifierNode)
    self.assertEqual(stmts[0].expr.expr.name, "x")

    self.assertIsInstance(stmts[1].expr, CopyNode)
    self.assertIsInstance(stmts[1].expr.expr, MemberAccessNode)

    self.assertIsInstance(stmts[2].expr, CopyNode)
    self.assertIsInstance(stmts[2].expr.expr, IndexExprNode)

    self.assertIsInstance(stmts[3].expr, CopyNode)
    self.assertIsInstance(stmts[3].expr.expr, CallNode)

    self.assertIsInstance(stmts[4].expr, BinaryOpNode)
    self.assertEqual(stmts[4].expr.op, "==")
    self.assertIsInstance(stmts[4].expr.left, CopyNode)
    self.assertIsInstance(stmts[4].expr.right, CopyNode)

    with self.assertRaises(SyntaxError):
      self._get_ast("let x = copy;")

  def test_match_identifier_patterns_not_hijacked_by_lambda(self):
    """Verifies match arms with bare identifiers and lambda bodies parse cleanly."""
    from sapphire.parser.ast import (
        EllipsisPatternNode,
        IdentifierNode,
        LambdaNode,
        LiteralNode,
        MatchExprNode,
    )

    ast = self._get_ast("""
    func f(x: int): int {
      return match x {
        A -> 10,
        B -> 20,
        C, D -> 30,
        ... -> 0
      };
    }
    """)
    match_node = ast.declarations[0].body.statements[0].expr
    self.assertIsInstance(match_node, MatchExprNode)
    self.assertEqual(len(match_node.cases), 4)
    self.assertIsInstance(match_node.cases[0].patterns[0], IdentifierNode)
    self.assertEqual(match_node.cases[0].patterns[0].name, "A")
    self.assertIsInstance(match_node.cases[0].body, LiteralNode)
    self.assertEqual(match_node.cases[0].body.value, 10)
    self.assertEqual(match_node.cases[1].patterns[0].name, "B")
    self.assertEqual(match_node.cases[1].body.value, 20)
    self.assertEqual([p.name for p in match_node.cases[2].patterns], ["C", "D"])
    self.assertIsInstance(match_node.cases[3].patterns[0], EllipsisPatternNode)

    # Match arm returning a lambda expression
    ast_lambda = self._get_ast("""
    func make_fn(k: int): (int) -> int {
      return match k {
        FOO -> y -> y + 1,
        ... -> y -> y
      };
    }
    """)
    m2 = ast_lambda.declarations[0].body.statements[0].expr
    self.assertEqual(len(m2.cases), 2)
    self.assertEqual(m2.cases[0].patterns[0].name, "FOO")
    self.assertIsInstance(m2.cases[0].body, LambdaNode)
    self.assertEqual(m2.cases[0].body.parameters[0].name, "y")

  def test_generic_trait_method_syntax(self):
    """Verifies generic type parameters appear after method name in trait declarations."""
    from sapphire.parser.ast import TraitDeclNode

    ast = self._get_ast("""
    trait Mapper {
      func map<T>(x: T): T;
      static func pair<A, B>(a: A, b: B): (A);
    }
    """)
    trait_decl = ast.declarations[0]
    self.assertIsInstance(trait_decl, TraitDeclNode)
    self.assertEqual(len(trait_decl.members), 2)
    self.assertEqual(trait_decl.members[0].name, "map")
    self.assertEqual(trait_decl.members[0].type_params, ["T"])
    self.assertEqual(trait_decl.members[1].name, "pair")
    self.assertEqual(trait_decl.members[1].type_params, ["A", "B"])
    self.assertEqual(trait_decl.members[1].modifier, "static")

  def test_interpolated_string_escaped_braces_and_nested_struct_init(self):
    """Verifies standalone {{ / }} escapes, triple braces, and nested braces with quotes in f-strings."""
    # Standalone {{ without a later }
    ast_open = self._get_ast('let s = f"open: {{";')
    parts_open = ast_open.declarations[0].exprs[0].parts
    self.assertEqual(len(parts_open), 1)
    self.assertEqual(parts_open[0].value, "open: {")

    # Standalone }}
    ast_close = self._get_ast('let s = f"close: }}";')
    parts_close = ast_close.declarations[0].exprs[0].parts
    self.assertEqual(len(parts_close), 1)
    self.assertEqual(parts_close[0].value, "close: }")

    # Triple braces {{{x}}}
    ast_triple = self._get_ast('let s = f"{{{x}}}";')
    parts_triple = ast_triple.declarations[0].exprs[0].parts
    self.assertEqual(len(parts_triple), 3)
    self.assertEqual(parts_triple[0].value, "{")
    self.assertIsInstance(parts_triple[1], IdentifierNode)
    self.assertEqual(parts_triple[1].name, "x")
    self.assertEqual(parts_triple[2].value, "}")

    # Nested struct initializer braces and quoted string inside interpolation
    ast_nested = self._get_ast('let s = f"{foo(Point { x = 1 }, "bar")}";')
    parts_nested = ast_nested.declarations[0].exprs[0].parts
    self.assertEqual(len(parts_nested), 1)
    call = parts_nested[0]
    self.assertIsInstance(call, CallNode)
    self.assertEqual(call.callee.name, "foo")
    self.assertIsInstance(call.arguments[0].expr, StructInitializerNode)
    self.assertEqual(call.arguments[0].expr.struct_name, "Point")
    self.assertIsInstance(call.arguments[1].expr, LiteralNode)
    self.assertEqual(call.arguments[1].expr.value, "bar")

    # Nested f-string inside interpolation
    ast_inner_f = self._get_ast('let s = f"{f"inner {x}"}";')
    parts_inner_f = ast_inner_f.declarations[0].exprs[0].parts
    self.assertEqual(len(parts_inner_f), 1)
    self.assertIsInstance(parts_inner_f[0], InterpolatedStringNode)

  def test_interpolated_string_syntax_errors_and_multiline_spans(self):
    """Verifies invalid f-string interpolations raise SapphireSyntaxError with accurate spans."""
    from sapphire.common.errors import SapphireSyntaxError

    # Empty interpolation
    with self.assertRaises(SapphireSyntaxError) as ctx_empty:
      self._get_ast('let s = f"{}";')
    self.assertIn("Empty interpolation", str(ctx_empty.exception))
    self.assertEqual(ctx_empty.exception.line, 1)
    self.assertEqual(ctx_empty.exception.column, 11)

    # Whitespace-only interpolation
    with self.assertRaises(SapphireSyntaxError):
      self._get_ast('let s = f"{   }";')

    # Trailing unexpected tokens
    with self.assertRaises(SapphireSyntaxError) as ctx_extra:
      self._get_ast('let s = f"{1 2 3}";')
    self.assertIn("Unexpected token '2'", str(ctx_extra.exception))
    self.assertEqual(ctx_extra.exception.line, 1)
    self.assertEqual(ctx_extra.exception.column, 13)

    # Incomplete expression
    with self.assertRaises(SapphireSyntaxError) as ctx_inc:
      self._get_ast('let s = f"{(1 + )}";')
    self.assertIn(
      "Invalid expression in f-string interpolation", str(ctx_inc.exception)
    )

    # Unterminated brace via direct helper invocation
    with self.assertRaises(SapphireSyntaxError) as ctx_unterm:
      ASTBuilder()._parse_interpolated_string("abc {x")
    self.assertIn("Unterminated '{'", str(ctx_unterm.exception))

    # Multiline f-string accurate line/column offsets
    code = 'let s = f"line1\n  {my_var}\n  {other + 1}";'
    ast = self._get_ast(code)
    parts = ast.declarations[0].exprs[0].parts
    ident1 = parts[1]
    self.assertIsInstance(ident1, IdentifierNode)
    self.assertEqual(ident1.name, "my_var")
    self.assertEqual(ident1.name_span.line, 2)
    self.assertEqual(ident1.name_span.column, 3)

    bin_expr = parts[3]
    self.assertIsInstance(bin_expr, BinaryOpNode)
    self.assertEqual(bin_expr.left.name, "other")
    self.assertEqual(bin_expr.left.name_span.line, 3)
    self.assertEqual(bin_expr.left.name_span.column, 3)

  def test_arena_in_and_clone_precedence(self):
    """Verifies tight precedence for 'in <arena>' suffixes and 'clone' operands."""
    from sapphire.parser.ast import CloneNode, IndexExprNode, MemberAccessNode

    # StructInitializer in arena == none
    ast1 = self._get_ast("let b = Enemy {} in arena == none;")
    expr1 = ast1.declarations[0].exprs[0]
    self.assertIsInstance(expr1, BinaryOpNode)
    self.assertEqual(expr1.op, "==")
    self.assertIsInstance(expr1.left, StructInitializerNode)
    self.assertIsInstance(expr1.left.arena_expr, IdentifierNode)
    self.assertEqual(expr1.left.arena_expr.name, "arena")

    # StructInitializer in self.arena + 1
    ast2 = self._get_ast("let x = Enemy {} in self.arena + 1;")
    expr2 = ast2.declarations[0].exprs[0]
    self.assertIsInstance(expr2, BinaryOpNode)
    self.assertEqual(expr2.op, "+")
    self.assertIsInstance(expr2.left, StructInitializerNode)
    self.assertIsInstance(expr2.left.arena_expr, MemberAccessNode)
    self.assertEqual(expr2.left.arena_expr.member, "arena")

    # StructInitializer in arenas[0] == none
    ast3 = self._get_ast("let b = Enemy { x = 1 } in arenas[0] == none;")
    expr3 = ast3.declarations[0].exprs[0]
    self.assertIsInstance(expr3, BinaryOpNode)
    self.assertEqual(expr3.op, "==")
    self.assertIsInstance(expr3.left, StructInitializerNode)
    self.assertIsInstance(expr3.left.arena_expr, IndexExprNode)

    # clone a + b -> (clone a) + b
    ast4 = self._get_ast("let x = clone a + b;")
    expr4 = ast4.declarations[0].exprs[0]
    self.assertIsInstance(expr4, BinaryOpNode)
    self.assertEqual(expr4.op, "+")
    self.assertIsInstance(expr4.left, CloneNode)
    self.assertEqual(expr4.left.expr.name, "a")

    # clone self.base { hp = 50; } in self.get_arena() == none
    ast5 = self._get_ast(
      "let b = clone self.base { hp = 50; } in self.get_arena() == none;"
    )
    expr5 = ast5.declarations[0].exprs[0]
    self.assertIsInstance(expr5, BinaryOpNode)
    self.assertEqual(expr5.op, "==")
    self.assertIsInstance(expr5.left, CloneNode)
    self.assertIsInstance(expr5.left.expr, MemberAccessNode)
    self.assertIsInstance(expr5.left.arena_expr, CallNode)

  def test_relational_binds_tighter_than_equality(self):
    """Verifies <, <=, >, >= have strictly higher precedence than == and !=."""
    ast1 = self._get_ast("let b = a < b == c < d;")
    expr1 = ast1.declarations[0].exprs[0]
    self.assertIsInstance(expr1, BinaryOpNode)
    self.assertEqual(expr1.op, "==")
    self.assertIsInstance(expr1.left, BinaryOpNode)
    self.assertEqual(expr1.left.op, "<")
    self.assertIsInstance(expr1.right, BinaryOpNode)
    self.assertEqual(expr1.right.op, "<")

    ast2 = self._get_ast("let b = a == b >= c;")
    expr2 = ast2.declarations[0].exprs[0]
    self.assertIsInstance(expr2, BinaryOpNode)
    self.assertEqual(expr2.op, "==")
    self.assertIsInstance(expr2.left, IdentifierNode)
    self.assertIsInstance(expr2.right, BinaryOpNode)
    self.assertEqual(expr2.right.op, ">=")

  def test_function_type_parenthesized_optional_returns(self):
    """Verifies () -> ((int) -> int)? and () -> (int)? attach '?' to the return type."""
    from sapphire.parser.ast import FunctionTypeNode, OptionalTypeNode

    ast1 = self._get_ast("let f: () -> ((int) -> int)?;")
    t1 = ast1.declarations[0].val_types[0]
    self.assertIsInstance(t1, FunctionTypeNode)
    self.assertEqual(len(t1.param_types), 0)
    self.assertEqual(len(t1.return_types), 1)
    self.assertIsInstance(t1.return_types[0], OptionalTypeNode)
    self.assertIsInstance(t1.return_types[0].base_type, FunctionTypeNode)

    ast2 = self._get_ast("let f: () -> (int)?;")
    t2 = ast2.declarations[0].val_types[0]
    self.assertIsInstance(t2, FunctionTypeNode)
    self.assertIsInstance(t2.return_types[0], OptionalTypeNode)
    self.assertEqual(t2.return_types[0].base_type.name, "int")

    ast3 = self._get_ast("let f: (() -> (int))?;")
    t3 = ast3.declarations[0].val_types[0]
    self.assertIsInstance(t3, OptionalTypeNode)
    self.assertIsInstance(t3.base_type, FunctionTypeNode)
    self.assertEqual(t3.base_type.return_types[0].name, "int")

    ast4 = self._get_ast("let f: () -> ();")
    t4 = ast4.declarations[0].val_types[0]
    self.assertIsInstance(t4, FunctionTypeNode)
    self.assertEqual(len(t4.return_types), 0)

    ast5 = self._get_ast("let f: () -> (int, String);")
    t5 = ast5.declarations[0].val_types[0]
    self.assertIsInstance(t5, FunctionTypeNode)
    self.assertEqual([rt.name for rt in t5.return_types], ["int", "String"])

    ast6 = self._get_ast("let f: () -> ((int, int) -> int)?;")
    t6 = ast6.declarations[0].val_types[0]
    self.assertIsInstance(t6, FunctionTypeNode)
    self.assertIsInstance(t6.return_types[0], OptionalTypeNode)
    inner_fn = t6.return_types[0].base_type
    self.assertIsInstance(inner_fn, FunctionTypeNode)
    self.assertEqual(len(inner_fn.param_types), 2)

  def test_qualified_base_type_name_length(self):
    """Verifies BasicTypeNode.name_span.length covers full qualified identifier paths."""
    ast = self._get_ast("let x: mod.MyStruct; let y: a.b.Box<int>;")
    t1 = ast.declarations[0].val_types[0]
    self.assertIsInstance(t1, BasicTypeNode)
    self.assertEqual(t1.name, "mod.MyStruct")
    self.assertEqual(t1.name_span.length, len("mod.MyStruct"))

    t2 = ast.declarations[1].val_types[0]
    self.assertIsInstance(t2, BasicTypeNode)
    self.assertEqual(t2.name, "a.b.Box")
    self.assertEqual(t2.name_span.length, len("a.b.Box"))

  def test_generic_call_with_multiple_identifier_type_args(self):
    """Verifies convert<String, User>(x) parses as a single generic CallNode in comma lists."""
    ast = self._get_ast("""
    func f(x: String): User {
      let r = convert<String, User>(x);
      let a = [convert<String, User>(x)];
      foo(convert<String, User>(x));
      return convert<String, User>(x);
    }
    """)
    stmts = ast.declarations[0].body.statements
    self.assertEqual(len(stmts[0].exprs), 1)
    self.assertIsInstance(stmts[0].exprs[0], CallNode)
    self.assertEqual(len(stmts[0].exprs[0].type_args), 2)
    self.assertEqual(len(stmts[1].exprs[0].elements), 1)
    self.assertIsInstance(stmts[1].exprs[0].elements[0], CallNode)
    self.assertEqual(len(stmts[2].expr.arguments), 1)
    self.assertIsInstance(stmts[2].expr.arguments[0].expr, CallNode)
    self.assertEqual(len(stmts[3].expressions), 1)
    self.assertIsInstance(stmts[3].expressions[0], CallNode)

  def test_nested_fstring_with_quoted_braces(self):
    """Verifies nested f-strings containing quoted '{' or '}' parse cleanly."""
    ast1 = self._get_ast('let s = f"{f"a {"}"}"}";')
    self.assertIsInstance(ast1.declarations[0].exprs[0], InterpolatedStringNode)
    ast2 = self._get_ast('let s = f"{f"a {"{"}"}";')
    self.assertIsInstance(ast2.declarations[0].exprs[0], InterpolatedStringNode)

  def test_match_expression_rejects_lone_and_double_commas(self):
    """Verifies match expressions reject lone commas and double trailing commas."""
    with self.assertRaises(SyntaxError):
      self._get_ast("let r = match x { , };")
    with self.assertRaises(SyntaxError):
      self._get_ast("let r = match x { 1 -> 2,, };")

  def test_ternary_allows_unparenthesized_lambda_in_false_branch(self):
    """Verifies ternary false branch accepts unparenthesized lambdas."""
    from sapphire.parser.ast import LambdaNode, TernaryExprNode

    ast = self._get_ast("let f = cond ? a : x -> x + 1;")
    expr = ast.declarations[0].exprs[0]
    self.assertIsInstance(expr, TernaryExprNode)
    self.assertIsInstance(expr.false_expr, LambdaNode)
    self.assertEqual(expr.false_expr.parameters[0].name, "x")

  def test_empty_clone_initializer_block_and_missing_spans(self):
    """Verifies empty clone {} preserves [] and ASTBuilder populates all spans."""
    from sapphire.parser.ast import (
      CloneNode,
      EllipsisPatternNode,
      OptionalTypeNode,
    )

    ast_clone = self._get_ast("let x = clone a {};")
    clone_node = ast_clone.declarations[0].exprs[0]
    self.assertIsInstance(clone_node, CloneNode)
    self.assertEqual(clone_node.initializer_block, [])

    ast_base = self._get_ast("impl Child { func __init__(): Base(1) {} }")
    base_init = (
      ast_base.declarations[0].members[0].func_decl.base_initializers[0]
    )
    self.assertIsNotNone(base_init.end_column)
    self.assertIsNotNone(base_init.callee.name_span)

    ast_lam = self._get_ast(
      "let f1 = x -> x + 1; let f2 = (y: int) -> y + 1;"
    )
    p1 = ast_lam.declarations[0].exprs[0].parameters[0]
    p2 = ast_lam.declarations[1].exprs[0].parameters[0]
    self.assertIsNotNone(p1.start_line)
    self.assertIsNotNone(p1.name_span)
    self.assertIsNotNone(p2.name_span)

    ast_match = self._get_ast("let r = match x { ... -> 1 };")
    ell = ast_match.declarations[0].exprs[0].cases[0].patterns[0]
    self.assertIsInstance(ell, EllipsisPatternNode)
    self.assertIsNotNone(ell.start_line)
    self.assertEqual(ell.length, 3)

    ast_opt = self._get_ast("let x: int??;")
    outer_opt = ast_opt.declarations[0].val_types[0]
    self.assertIsInstance(outer_opt, OptionalTypeNode)
    self.assertIsInstance(outer_opt.base_type, OptionalTypeNode)
    self.assertIsNotNone(outer_opt.base_type.start_line)
    self.assertIsNotNone(outer_opt.base_type.end_column)

  def test_header_binding_multi_type_nodes(self):
    """Verifies HeaderBindingNode stores per-binding type_nodes for if/guard."""
    from sapphire.parser.ast import GuardStmtNode

    code = """
    func test() {
      if let a: int, b: String = get_pair(); a > 0 {
        let x = 1;
      }
      if let p, q: String, r = get_triple(); p > 0 {
        let y = 2;
      }
      guard let u: int, v: bool ?= opt_arr else {
        return;
      }
    }
    """
    ast = self._get_ast(code)
    stmts = ast.declarations[0].body.statements

    # 1. Both bindings annotated on `if let`
    if1 = stmts[0]
    self.assertIsInstance(if1, IfNode)
    b1 = if1.bindings[0]
    self.assertEqual(b1.let_names, ["a", "b"])
    self.assertEqual(len(b1.type_nodes), 2)
    self.assertIsInstance(b1.type_nodes[0], BasicTypeNode)
    self.assertEqual(b1.type_nodes[0].name, "int")
    self.assertIsInstance(b1.type_nodes[1], BasicTypeNode)
    self.assertEqual(b1.type_nodes[1].name, "String")
    self.assertIs(b1.type_node, b1.type_nodes[0])
    d1 = b1.to_dict()
    self.assertEqual(len(d1["type_nodes"]), 2)
    self.assertEqual(d1["type_node"]["name"], "int")

    # 2. Mixed annotated/unannotated bindings preserve None slots
    if2 = stmts[1]
    self.assertIsInstance(if2, IfNode)
    b2 = if2.bindings[0]
    self.assertEqual(b2.let_names, ["p", "q", "r"])
    self.assertEqual(len(b2.type_nodes), 3)
    self.assertIsNone(b2.type_nodes[0])
    self.assertIsInstance(b2.type_nodes[1], BasicTypeNode)
    self.assertEqual(b2.type_nodes[1].name, "String")
    self.assertIsNone(b2.type_nodes[2])
    self.assertIsNone(b2.type_node)

    # 3. Multi-binding optional unwrap on `guard let`
    guard_stmt = stmts[2]
    self.assertIsInstance(guard_stmt, GuardStmtNode)
    b3 = guard_stmt.bindings[0]
    self.assertTrue(b3.is_unwrap)
    self.assertEqual(b3.let_names, ["u", "v"])
    self.assertEqual(len(b3.type_nodes), 2)
    self.assertIsInstance(b3.type_nodes[0], BasicTypeNode)
    self.assertEqual(b3.type_nodes[0].name, "int")
    self.assertIsInstance(b3.type_nodes[1], BasicTypeNode)
    self.assertEqual(b3.type_nodes[1].name, "bool")
    self.assertIs(b3.type_node, b3.type_nodes[0])

  def test_pg8_malformed_parse_trees_do_not_crash(self):
    """PG-8: Malformed mid-typing parse trees do not crash ASTBuilder."""
    snippets = [
      "func (",
      "impl for {",
      "func foo(a: ) {}",
      "func main() { let x: = 1; }",
      "func main() { guard else { return; } }",
      "func main() { let a = copy ; }",
      "func main() { for in arr {} }",
      "func main() { let x = clone ; }",
    ]
    for src in snippets:
      with self.subTest(src=src):
        stream = CommonTokenStream(SapphireLexer(InputStream(src)))
        parser = SapphireParser(stream)
        parser.removeErrorListeners()
        tree = parser.program()
        ASTBuilder().visit(tree)

  def test_pg10_clone_method_chaining(self):
    """PG-10: Method call chaining on clone expressions parses cleanly."""
    from sapphire.parser.ast import MemberAccessNode

    ast = self._get_ast(
      "proto P { var x: int = 1; }\n"
      "impl P { func get_x(): int { return self.x; } }\n"
      "func main() {\n"
      "  var a = Arena();\n"
      "  let p = P {} in a;\n"
      "  let v = clone p { self.x = 2; }.get_x();\n"
      "}\n"
    )
    main_fn = ast.declarations[2]
    call_expr = main_fn.body.statements[2].exprs[0]
    self.assertIsInstance(call_expr, CallNode)
    self.assertIsInstance(call_expr.callee, MemberAccessNode)
    self.assertEqual(call_expr.callee.member, "get_x")

  def test_pg12_negative_enum_values(self):
    """PG-12: Negative integer enum values parse and auto-increment cleanly."""
    import subprocess
    import sys

    from sapphire.cli.test_runner import find_lua_binary
    from sapphire.code_gen.lua_transpiler import LuaTranspiler
    from sapphire.code_gen.python_transpiler import PythonTranspiler
    from sapphire.semantics.type_checker import TypeChecker

    src = (
      "enum Err { Fail = -2, Warn, Ok }\n"
      "func main() {\n"
      "  let a = Err.Fail as int;\n"
      "  let b = Err.Warn as int;\n"
      "  let c = Err.Ok as int;\n"
      "  let found = Err.from(-2);\n"
      '  print(f"{a},{b},{c},{found != none}");\n'
      "}\n"
    )
    ast = self._get_ast(src)
    members = ast.declarations[0].members
    self.assertEqual(members[0].value, -2)
    self.assertIsNone(members[1].value)

    checker = TypeChecker(source_content=src)
    checker.check(ast)
    py_code = PythonTranspiler(semantic_context=checker.context).transpile(ast)
    py_res = subprocess.run(
      [sys.executable, "-c", py_code],
      capture_output=True,
      text=True,
      check=True,
    )
    self.assertEqual(py_res.stdout.strip(), "-2,-1,0,true")
    lua_bin = find_lua_binary()
    if lua_bin:
      lua_code = LuaTranspiler(semantic_context=checker.context).transpile(ast)
      lua_res = subprocess.run(
        [lua_bin, "-e", lua_code],
        capture_output=True,
        text=True,
        check=True,
      )
      self.assertEqual(lua_res.stdout.strip(), "-2,-1,0,true")

  def test_pg13_const_array_sizes(self):
    """PG-13: Fixed-size array [T; N] accepts compile-time let constants."""
    import os
    import tempfile

    from sapphire.semantics.type_checker import SemanticError, TypeChecker

    # Local let constant and arithmetic constant
    ok_src = (
      "let N = 3;\n"
      "let M = N + 1;\n"
      "func main() {\n"
      "  let arr: [int; N] = [1, 2, 3];\n"
      "  let arr2: [int; M] = [1, 2, 3, 4];\n"
      "}\n"
    )
    checker = TypeChecker(source_content=ok_src)
    checker.check(self._get_ast(ok_src))

    # Imported module constant
    with tempfile.TemporaryDirectory() as tmpdir:
      with open(os.path.join(tmpdir, "consts.sp"), "w", encoding="utf-8") as f:
        f.write("export { LEN }\nlet LEN = 2;\n")
      main_path = os.path.join(tmpdir, "main.sp")
      main_src = (
        "import consts;\n"
        "func main() {\n"
        "  let a: [int; consts.LEN] = [10, 20];\n"
        "}\n"
      )
      with open(main_path, "w", encoding="utf-8") as f:
        f.write(main_src)
      imp_checker = TypeChecker(
        source_file_path=main_path, source_content=main_src
      )
      imp_checker.check(self._get_ast(main_src))

    # Reject mutable var, negative, non-int, wrong element count, undefined
    for bad in (
      "var N = 3;\nfunc main() { let a: [int; N] = [1, 2, 3]; }",
      "let N = -1;\nfunc main() { let a: [int; N] = []; }",
      'let N = "3";\nfunc main() { let a: [int; N] = [1, 2, 3]; }',
      "let N = 3;\nfunc main() { let a: [int; N] = [1, 2]; }",
      "func main() { let a: [int; MISSING] = [1]; }",
    ):
      with self.subTest(bad=bad), self.assertRaises(SemanticError):
        c = TypeChecker(source_content=bad)
        c.check(self._get_ast(bad))

  def test_pg11_empty_map_in_match_and_lambda(self):
    """PG-11: Empty {} reinterprets as empty map in map-expected match/lambda."""
    import subprocess
    import sys

    from sapphire.cli.test_runner import find_lua_binary
    from sapphire.code_gen.lua_transpiler import LuaTranspiler
    from sapphire.code_gen.python_transpiler import PythonTranspiler
    from sapphire.semantics.type_checker import TypeChecker

    src = (
      "struct Point { var x: int = 7; }\n"
      "func main() {\n"
      '  let m: [String: int] = match true { true -> {}, false -> {"a": 1}, };\n'
      "  let make_empty: () -> [String: int] = () -> {};\n"
      "  let mk_pt = (n: int) -> (Point { x = n });\n"
      '  print(f"{m.size()},{make_empty().size()},{mk_pt(9).x}");\n'
      "}\n"
    )
    ast = self._get_ast(src)
    checker = TypeChecker(source_content=src)
    checker.check(ast)
    py_code = PythonTranspiler(semantic_context=checker.context).transpile(ast)
    py_res = subprocess.run(
      [sys.executable, "-c", py_code],
      capture_output=True,
      text=True,
      check=True,
    )
    self.assertEqual(py_res.stdout.strip(), "0,0,9")
    lua_bin = find_lua_binary()
    if lua_bin:
      lua_code = LuaTranspiler(semantic_context=checker.context).transpile(ast)
      lua_res = subprocess.run(
        [lua_bin, "-e", lua_code],
        capture_output=True,
        text=True,
        check=True,
      )
      self.assertEqual(lua_res.stdout.strip(), "0,0,9")


if __name__ == "__main__":
  unittest.main()

