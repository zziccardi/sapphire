import unittest
from unittest.mock import MagicMock, patch

from lsprotocol.types import (
  DocumentSymbolParams,
  SemanticTokensParams,
  TextDocumentIdentifier,
)

# Import server components
from sapphire.lsp.server import (
  SapphireLanguageServer,
  definition,
  did_change,
  did_open,
  did_save,
  document_symbol,
  semantic_tokens_full,
  signature_help,
  validate_source,
)


class TestLSPServer(unittest.TestCase):

  def setUp(self):
    import warnings
    warnings.filterwarnings("ignore", category=DeprecationWarning)
    self.ls = SapphireLanguageServer(
        "test-lsp", "0.1.0", workspace=MagicMock()
    )
    # Mock text_document_publish_diagnostics
    self.ls.text_document_publish_diagnostics = MagicMock()

  def test_validate_source_valid(self):
    doc_uri = "file:///test.sp"
    doc_text = "export {\n  x,\n}\nlet x: int = 42;"
    validate_source(self.ls, doc_uri, doc_text)

    # Check diagnostics published (should be empty list)
    self.ls.text_document_publish_diagnostics.assert_called_once()
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(call_arg.uri, doc_uri)
    self.assertEqual(call_arg.diagnostics, [])
    # Check cache contains encoded tokens
    self.assertIn(doc_uri, self.ls.tokens_cache)
    self.assertTrue(len(self.ls.tokens_cache[doc_uri]) > 0)

  def test_validate_source_syntax_error(self):
    doc_uri = "file:///test.sp"
    doc_text = "let x int 42;"  # Syntax error: missing colon and assignment
    validate_source(self.ls, doc_uri, doc_text)

    # Check diagnostics published
    self.ls.text_document_publish_diagnostics.assert_called_once()
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(call_arg.uri, doc_uri)
    self.assertTrue(len(call_arg.diagnostics) > 0)
    self.assertEqual(call_arg.diagnostics[0].source, "sapphire-parser")

  def test_validate_source_ast_builder_failure(self):
    doc_uri = "file:///test.sp"
    doc_text = "let x: int = 42;"

    # Mock ASTBuilder.visit to throw an exception to simulate compiler error
    # Try importing either local or global path for mock
    try:
      patch_path = "lsp.server.ASTBuilder.visit"
      with patch(patch_path, side_effect=ValueError("Mock AST generation error")):
        validate_source(self.ls, doc_uri, doc_text)
    except (ImportError, ModuleNotFoundError, AttributeError):  # pragma: no cover
      patch_path = "sapphire.lsp.server.ASTBuilder.visit"
      with patch(patch_path, side_effect=ValueError("Mock AST generation error")):
        validate_source(self.ls, doc_uri, doc_text)

    self.ls.text_document_publish_diagnostics.assert_called_once()
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(call_arg.uri, doc_uri)
    self.assertEqual(call_arg.diagnostics[0].source, "sapphire-compiler")
    self.assertIn("Internal AST generation failure", call_arg.diagnostics[0].message)

  def test_validate_source_semantic_error(self):
    doc_uri = "file:///test.sp"
    doc_text = 'let x: int = "string";'  # Type mismatch
    validate_source(self.ls, doc_uri, doc_text)

    # Check diagnostics published
    self.ls.text_document_publish_diagnostics.assert_called_once()
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(call_arg.uri, doc_uri)
    self.assertTrue(len(call_arg.diagnostics) > 0)
    self.assertEqual(call_arg.diagnostics[0].source, "sapphire-semantics")

  def test_did_open_change_save(self):
    doc_uri = "file:///test.sp"
    doc_text = "export {\n  x,\n}\nlet x: int = 42;"

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Mock params
    params = MagicMock()
    params.text_document.uri = doc_uri

    # 1. did_open
    did_open(self.ls, params)
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(call_arg.uri, doc_uri)
    self.assertEqual(call_arg.diagnostics, [])
    self.ls.text_document_publish_diagnostics.reset_mock()

    # 2. did_change
    did_change(self.ls, params)
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(call_arg.uri, doc_uri)
    self.assertEqual(call_arg.diagnostics, [])
    self.ls.text_document_publish_diagnostics.reset_mock()

    # 3. did_save
    did_save(self.ls, params)
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(call_arg.uri, doc_uri)
    self.assertEqual(call_arg.diagnostics, [])

    # 4. did_change_watched_files
    from sapphire.lsp.server import did_change_watched_files

    did_change_watched_files(self.ls, params)

  def test_semantic_tokens_full(self):
    doc_uri = "file:///test.sp"
    doc_text = "func test() { let opt_x: int? = none; if let x = 5; x < 5 { let y = x; } if let x ?= opt_x; x < 5 { let z = x; } }"

    # Mock params
    params = MagicMock()
    params.text_document.uri = doc_uri

    # Mock document lookup
    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # 1. First retrieval when not cached (triggers validation)
    tokens = semantic_tokens_full(self.ls, params)
    self.assertTrue(len(tokens.data) > 0)
    self.assertEqual(self.ls.tokens_cache[doc_uri], tokens.data)

    # 2. Subsequent retrieval from cache
    self.ls.text_document_publish_diagnostics.reset_mock()
    self.ls.workspace.get_text_document.reset_mock()
    tokens2 = semantic_tokens_full(self.ls, params)
    self.assertEqual(tokens2.data, tokens.data)
    # Shouldn't require document lookup or validate again
    self.ls.workspace.get_text_document.assert_not_called()

  def test_hover_and_completion(self):
    from lsprotocol.types import (
      CompletionParams,
      HoverParams,
      Position,
      TextDocumentIdentifier,
    )

    # 1. Setup a valid document that has fields, methods, parameters, etc.
    doc_uri = "file:///test.sp"
    doc_text = """
    // A player character in the game.
    struct Character {
      // The current health of the character.
      var health: int;
    }
    // A base game entity.
    proto Entity {
      let id: int;
    }
    // A contract for damageable entities.
    trait Damageable {
      /*
       * Inflicts damage on the entity.
       */
      func take_damage(var amount: int);
    }
    impl Character {
      /*
       * Damages the character by amount.
       * Decreases self.health.
       */
      func take_damage(var amount: int) {
        self.health = self.health - amount;
      }
    }
    // Implements Damageable for Character
    impl Damageable for Character {
      func take_damage(var amount: int) {
        self.health = self.health - amount;
      }
    }
    // Tests function functionality.
    // Also does some other tests.
    func test_func(char: Character) {
      let score: int = 100;
      char.health = char.health - 10;

      let opt_char: Character? = char;
      if let active ?= opt_char {
        let h: int = active.health;
      }

      let items = [1, 2, 3];
      for x in items {
        let val: int = x;
      }
      let c = Character(health=100);
      let d: Damageable = char;
    }
    // Another test function
    func another_func(char: Character) {
      test_func(char);
    }
    // This comment is separated by an empty line

    func no_param_func() {
    }
    """

    # Populate the LS caches by validating
    validate_source(self.ls, doc_uri, doc_text)
    self.assertIn(doc_uri, self.ls.ast_cache)
    self.assertIn(doc_uri, self.ls.node_types_cache)

    # 2. Test Hover on variable 'char' in `char.health = ...` (LHS of assignment)
    # We test hover at line=36, character=7 (0-based)
    params_hover = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=36, character=7)
    )

    from sapphire.lsp.server import hover
    res_hover = hover(self.ls, params_hover)
    self.assertIsNotNone(res_hover)
    self.assertIn("char", res_hover.contents.value)
    self.assertIn("Character", res_hover.contents.value)

    # Test Hover on field access 'health' in LHS of assignment `char.health = ...`
    # LSP line is 36, character is 13 (in LHS `char.health`)
    params_hover_lhs_field = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=36, character=13)
    )
    res_hover_lhs_field = hover(self.ls, params_hover_lhs_field)
    self.assertIsNotNone(res_hover_lhs_field)
    self.assertIn("health", res_hover_lhs_field.contents.value)
    self.assertIn("int", res_hover_lhs_field.contents.value)
    self.assertIn("The current health of the character.", res_hover_lhs_field.contents.value)

    # Test Hover on variable declaration 'score' (LHS name of declaration)
    # LSP line is 35, character is 11 (in `score` inside `let score: int = ...`)
    params_hover_decl = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=35, character=11)
    )
    res_hover_decl = hover(self.ls, params_hover_decl)
    self.assertIsNotNone(res_hover_decl)
    self.assertIn("score", res_hover_decl.contents.value)
    self.assertIn("int", res_hover_decl.contents.value)

    # Test Hover on field access 'health' in RHS `char.health`
    # LSP line is 36, character is 26 (in right-hand `char.health`)
    params_hover_field = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=36, character=26)
    )
    res_hover_field = hover(self.ls, params_hover_field)
    self.assertIsNotNone(res_hover_field)
    self.assertIn("health", res_hover_field.contents.value)
    self.assertIn("int", res_hover_field.contents.value)
    self.assertIn("The current health of the character.", res_hover_field.contents.value)

    # Test Hover on 'if let' variable 'active'
    # LSP line is 39, character is 14 (inside `if let active = ...`)
    params_hover_if_let = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=39, character=14)
    )
    res_hover_if_let = hover(self.ls, params_hover_if_let)
    self.assertIsNotNone(res_hover_if_let)
    self.assertIn("active", res_hover_if_let.contents.value)
    self.assertIn("Character", res_hover_if_let.contents.value)

    # Test Hover on 'for' loop variable 'x'
    # LSP line is 44, character is 10 (inside `for x in ...`)
    params_hover_for = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=44, character=10)
    )
    res_hover_for = hover(self.ls, params_hover_for)
    self.assertIsNotNone(res_hover_for)
    self.assertIn("x", res_hover_for.contents.value)
    self.assertIn("int", res_hover_for.contents.value)

    # Test Hover on function name 'test_func' at call site
    # LSP line is 52, character is 7 (inside `test_func(char);`)
    params_hover_call = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=52, character=7)
    )
    res_hover_call = hover(self.ls, params_hover_call)
    self.assertIsNotNone(res_hover_call)
    self.assertIn("test_func", res_hover_call.contents.value)
    self.assertIn("Parameters:", res_hover_call.contents.value)
    self.assertIn("char: Character", res_hover_call.contents.value)
    self.assertIn("Returns: `none`", res_hover_call.contents.value)
    self.assertIn("Tests function functionality.", res_hover_call.contents.value)
    self.assertIn("Also does some other tests.", res_hover_call.contents.value)

    # Test Hover on function with no parameters
    # LSP line is 56, character is 10 (inside `no_param_func`)
    params_hover_no_param = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=56, character=10)
    )
    res_hover_no_param = hover(self.ls, params_hover_no_param)
    self.assertIsNotNone(res_hover_no_param)
    self.assertIn("no_param_func", res_hover_no_param.contents.value)
    self.assertIn("Parameters: none", res_hover_no_param.contents.value)
    self.assertNotIn("separated by an empty line", res_hover_no_param.contents.value)

    # Test Hover on method 'take_damage' declaration in impl block
    # LSP line is 22, character is 16 (inside `func take_damage`)
    params_hover_method = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=22, character=16)
    )
    res_hover_method = hover(self.ls, params_hover_method)
    self.assertIsNotNone(res_hover_method)
    self.assertIn("take_damage", res_hover_method.contents.value)
    self.assertIn("var amount: int", res_hover_method.contents.value)
    self.assertIn("Damages the character by amount.", res_hover_method.contents.value)
    self.assertIn("Decreases self.health.", res_hover_method.contents.value)

    # Test Hover on struct name declaration
    params_hover_struct = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=2, character=11)
    )
    res_hover_struct = hover(self.ls, params_hover_struct)
    self.assertIsNotNone(res_hover_struct)
    self.assertIn("struct", res_hover_struct.contents.value)
    self.assertIn("Character", res_hover_struct.contents.value)
    self.assertIn("A player character in the game.", res_hover_struct.contents.value)

    # Test Hover on proto name declaration
    params_hover_proto = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=7, character=10)
    )
    res_hover_proto = hover(self.ls, params_hover_proto)
    self.assertIsNotNone(res_hover_proto)
    self.assertIn("proto", res_hover_proto.contents.value)
    self.assertIn("Entity", res_hover_proto.contents.value)
    self.assertIn("A base game entity.", res_hover_proto.contents.value)

    # Test Hover on trait name declaration
    params_hover_trait = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=11, character=10)
    )
    res_hover_trait = hover(self.ls, params_hover_trait)
    self.assertIsNotNone(res_hover_trait)
    self.assertIn("trait", res_hover_trait.contents.value)
    self.assertIn("Damageable", res_hover_trait.contents.value)
    self.assertIn("A contract for damageable entities.", res_hover_trait.contents.value)

    # Test Hover on struct name in impl block
    params_hover_impl = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=17, character=9)
    )
    res_hover_impl = hover(self.ls, params_hover_impl)
    self.assertIsNotNone(res_hover_impl)
    self.assertIn("struct", res_hover_impl.contents.value)
    self.assertIn("Character", res_hover_impl.contents.value)
    self.assertIn("A player character in the game.", res_hover_impl.contents.value)

    # Test Hover on trait name in impl block (impl Damageable for Character)
    params_hover_impl_trait = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=27, character=9)
    )
    res_hover_impl_trait = hover(self.ls, params_hover_impl_trait)
    self.assertIsNotNone(res_hover_impl_trait)
    self.assertIn("trait", res_hover_impl_trait.contents.value)
    self.assertIn("Damageable", res_hover_impl_trait.contents.value)
    self.assertIn("A contract for damageable entities.", res_hover_impl_trait.contents.value)

    # Test Hover on type identifier reference in signature
    params_hover_ref = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=34, character=25)
    )
    res_hover_ref = hover(self.ls, params_hover_ref)
    self.assertIsNotNone(res_hover_ref)
    self.assertIn("struct", res_hover_ref.contents.value)
    self.assertIn("Character", res_hover_ref.contents.value)
    self.assertIn("A player character in the game.", res_hover_ref.contents.value)

    # Test Hover on instantiation call fallback lookup
    params_hover_instantiation = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=47, character=14)
    )
    res_hover_instantiation = hover(self.ls, params_hover_instantiation)
    self.assertIsNotNone(res_hover_instantiation)
    self.assertIn("struct", res_hover_instantiation.contents.value)
    self.assertIn("Character", res_hover_instantiation.contents.value)

    # Test Hover on trait type reference in variable declaration
    params_hover_trait_ref = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=48, character=13)
    )
    res_hover_trait_ref = hover(self.ls, params_hover_trait_ref)
    self.assertIsNotNone(res_hover_trait_ref)
    self.assertIn("trait", res_hover_trait_ref.contents.value)
    self.assertIn("Damageable", res_hover_trait_ref.contents.value)

    # Test Hover on struct field identifier declaration site (health)
    params_hover_field_decl = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=4, character=10)
    )
    res_hover_field_decl = hover(self.ls, params_hover_field_decl)
    self.assertIsNotNone(res_hover_field_decl)
    self.assertIn("property", res_hover_field_decl.contents.value)
    self.assertIn("health", res_hover_field_decl.contents.value)
    self.assertIn("int", res_hover_field_decl.contents.value)
    self.assertIn("The current health of the character.", res_hover_field_decl.contents.value)

    # Test Hover on trait method identifier declaration site (take_damage)
    params_hover_trait_method_decl = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=15, character=11)
    )
    res_hover_trait_method_decl = hover(self.ls, params_hover_trait_method_decl)
    self.assertIsNotNone(res_hover_trait_method_decl)
    self.assertIn("method", res_hover_trait_method_decl.contents.value)
    self.assertIn("take_damage", res_hover_trait_method_decl.contents.value)
    self.assertIn("Inflicts damage on the entity.", res_hover_trait_method_decl.contents.value)

    # Test Hover on an invalid position
    params_hover_invalid = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=60, character=0)
    )
    res_hover_invalid = hover(self.ls, params_hover_invalid)
    self.assertIsNone(res_hover_invalid)

    # Test Hover when doc is not cached
    params_hover_uncached = HoverParams(
        text_document=TextDocumentIdentifier(uri="file:///uncached.sp"),
        position=Position(line=0, character=0)
    )
    self.assertIsNone(hover(self.ls, params_hover_uncached))

    # 3. Test Completion on 'char.'
    # The dot in `char.` on line 37 (LSP line 36, character 25)
    mock_doc_main = MagicMock()
    mock_doc_main.uri = doc_uri
    mock_doc_main.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc_main

    params_completion = CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=36, character=25) # Position after the dot
    )

    from sapphire.lsp.server import completion
    res_completion = completion(self.ls, params_completion)
    self.assertIsNotNone(res_completion)
    self.assertTrue(len(res_completion.items) > 0)

    # We expect 'health' as field suggestion
    field_item = next((item for item in res_completion.items if item.label == "health"), None)
    self.assertIsNotNone(field_item)
    self.assertEqual(field_item.kind, 10) # Field

    # Test Scope Completion (suggests variables, parameters, functions, structs, types, keywords)
    params_completion_scope = CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=35, character=15)
    )
    res_completion_scope = completion(self.ls, params_completion_scope)
    self.assertIsNotNone(res_completion_scope)
    self.assertTrue(len(res_completion_scope.items) > 0)

    labels = {item.label for item in res_completion_scope.items}
    self.assertIn("char", labels)
    self.assertIn("score", labels)
    self.assertIn("Character", labels)
    self.assertIn("test_func", labels)
    self.assertIn("int", labels)
    self.assertIn("let", labels)
    self.assertIn("match", labels)
    self.assertIn("yield", labels)

    # Test Scope Completion inside if-let block (active variable)
    res_iflet = completion(self.ls, CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=40, character=10)
    ))
    labels_iflet = {item.label for item in res_iflet.items}
    self.assertIn("active", labels_iflet)

    # Test Scope Completion inside for-loop block (x variable)
    res_for = completion(self.ls, CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=45, character=10)
    ))
    labels_for = {item.label for item in res_for.items}
    self.assertIn("x", labels_for)

    # Test Scope Completion inside impl block (self and method parameters)
    res_impl = completion(self.ls, CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=23, character=2)
    ))
    labels_impl = {item.label for item in res_impl.items}
    self.assertIn("self", labels_impl)
    self.assertIn("amount", labels_impl)

    # Test Completion on optional type receiver
    from sapphire.parser.ast import IdentifierNode
    from sapphire.semantics.symbol_table import OptionalType
    mock_opt_node = IdentifierNode("opt_char_test")
    mock_opt_node.start_line = 38
    mock_opt_node.end_line = 38
    mock_opt_node.start_column = 15
    mock_opt_node.end_column = 23
    st_char = self.ls.symbol_table_cache[doc_uri].lookup_type("Character")
    self.ls.node_types_cache[doc_uri][mock_opt_node] = OptionalType(st_char)
    with patch("sapphire.lsp.server.find_node_at_position", return_value=mock_opt_node):
      res_opt = completion(self.ls, CompletionParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=37, character=24)
      ))
      self.assertIn("health", {item.label for item in res_opt.items})

    # Test Completion inside impl block containing let, if-let, and for statements
    doc_impl_stmts = """
    struct Dummy { var val: int; }
    impl Dummy {
      func test_method(var p: int) {
        let local_var: int = 1;
        let opt_d: Dummy? = self;
        if let active_d ?= opt_d {
          let inner: int = 2;
        }
        let arr = [1, 2];
        for loop_i in arr {
          let in_loop: int = 3;
        }
      }
    }
    """
    validate_source(self.ls, doc_uri, doc_impl_stmts)
    mock_doc_impl = MagicMock()
    mock_doc_impl.uri = doc_uri
    mock_doc_impl.source = doc_impl_stmts
    self.ls.workspace.get_text_document.return_value = mock_doc_impl

    # Scope completion inside if-let in impl
    res_impl_iflet = completion(self.ls, CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=7, character=10)
    ))
    labels_impl_iflet = {item.label for item in res_impl_iflet.items}
    self.assertIn("local_var", labels_impl_iflet)
    self.assertIn("active_d", labels_impl_iflet)

    # Scope completion inside for loop in impl
    res_impl_for = completion(self.ls, CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=11, character=10)
    ))
    labels_impl_for = {item.label for item in res_impl_for.items}
    self.assertIn("loop_i", labels_impl_for)

    # Reset workspace mock and doc_text
    validate_source(self.ls, doc_uri, doc_text)
    mock_doc_reset = MagicMock()
    mock_doc_reset.uri = doc_uri
    mock_doc_reset.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc_reset

    # Test VariableSymbol in symbol table scope for completion
    from sapphire.semantics.symbol_table import PrimitiveType, VariableSymbol
    self.ls.symbol_table_cache[doc_uri].define("temp_var", VariableSymbol("temp_var", PrimitiveType("int"), is_mutable=False))
    res_sym_var = completion(self.ls, CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=35, character=15)
    ))
    self.assertIn("temp_var", {item.label for item in res_sym_var.items})

    # Test Completion when doc is not cached
    params_completion_uncached = CompletionParams(
        text_document=TextDocumentIdentifier(uri="file:///uncached.sp"),
        position=Position(line=0, character=0)
    )
    self.assertEqual(len(completion(self.ls, params_completion_uncached).items), 0)

    # 4. Test Completion fallback when document has syntax errors (incomplete receiver at current line)
    doc_text_err = """
    struct Character {
      var health: int;
    }
    func test_func(char: Character) {
      char.health = char.health - 10;
    }
    char.
    """
    validate_source(self.ls, doc_uri, doc_text_err)
    # Mock workspace.get_text_document to return the new document with syntax error
    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text_err
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Position at line 7 (LSP is 0-based), after "char." (character 9)
    params_completion_fallback = CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=7, character=9)
    )
    res_comp_fallback = completion(self.ls, params_completion_fallback)
    self.assertIsNotNone(res_comp_fallback)
    self.assertTrue(len(res_comp_fallback.items) > 0)
    field_item_fallback = next((item for item in res_comp_fallback.items if item.label == "health"), None)
    self.assertIsNotNone(field_item_fallback)

  def test_hover_and_completion_edge_cases(self):
    from lsprotocol.types import (
      CompletionParams,
      HoverParams,
      Position,
      TextDocumentIdentifier,
    )

    from sapphire.lsp.semantic_tokens import find_node_at_position
    from sapphire.parser.ast import (
      ASTNode,
      BasicTypeNode,
      FuncDeclNode,
      IdentifierNode,
      ParameterNode,
      StructFieldNode,
      VarDeclNode,
    )
    from sapphire.semantics.symbol_table import (
      FunctionSymbol,
      FunctionType,
      StructField,
      StructMethod,
      StructSymbol,
      StructType,
      SymbolTable,
      TraitSymbol,
      VariableSymbol,
    )

    # 1. Test find_node_at_position edge cases
    # Node with no start_line
    node_no_lines = ASTNode()
    self.assertIsNone(find_node_at_position(node_no_lines, 1, 1))

    # Node with position
    node_with_pos = ASTNode()
    node_with_pos.start_line = 5
    node_with_pos.end_line = 5
    node_with_pos.start_column = 10
    node_with_pos.end_column = 20

    # Hover before start column
    self.assertIsNone(find_node_at_position(node_with_pos, 5, 5))

    # Hover after end column
    self.assertIsNone(find_node_at_position(node_with_pos, 5, 25))

    # Query inside bounds returns the node itself
    self.assertEqual(find_node_at_position(node_with_pos, 5, 15), node_with_pos)

    # 2. Test Hover edge cases with mocked caches
    doc_uri = "file:///mock.sp"
    self.ls.ast_cache[doc_uri] = node_with_pos
    self.ls.node_types_cache[doc_uri] = {} # Empty, so lookup in node_types fails

    # Mock symbol table
    sym_table = SymbolTable()
    self.ls.symbol_table_cache[doc_uri] = sym_table

    # Hovering on an IdentifierNode which is not in node_types but is in symbol_table
    ident_node = IdentifierNode("x")
    ident_node.start_line = 5
    ident_node.end_line = 5
    ident_node.start_column = 10
    ident_node.end_column = 20

    # Mock find_node_at_position to return ident_node
    with patch("sapphire.lsp.server.find_node_at_position", return_value=ident_node):
      # Case A: sym is VariableSymbol (not parameter)
      sym_var = VariableSymbol("x", "int", is_mutable=True, is_parameter=False)
      sym_var.symbol_type = "int"
      sym_table.define("x", sym_var)

      params = HoverParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=4, character=15)
      )
      from sapphire.lsp.server import hover
      res = hover(self.ls, params)
      self.assertIsNotNone(res)
      self.assertIn("(variable)", res.contents.value)

      # Case B: sym is VariableSymbol (is parameter)
      sym_param = VariableSymbol("x", "int", is_mutable=False, is_parameter=True)
      sym_param.symbol_type = "int"
      sym_table.current_scope.symbols["x"] = sym_param # Overwrite
      res = hover(self.ls, params)
      self.assertIsNotNone(res)
      self.assertIn("(parameter)", res.contents.value)

      # Case C: sym is FunctionSymbol
      sym_func = FunctionSymbol("x", FunctionType([], "void"))
      sym_func.symbol_type = "function_type"
      sym_table.current_scope.symbols["x"] = sym_func
      res = hover(self.ls, params)
      self.assertIsNotNone(res)
      self.assertIn("(function)", res.contents.value)

      # Case D: sym is StructSymbol
      sym_struct = StructSymbol("x", StructType("x"))
      sym_struct.symbol_type = "struct_type"
      sym_table.current_scope.symbols["x"] = sym_struct
      res = hover(self.ls, params)
      self.assertIsNotNone(res)
      self.assertIn("(struct)", res.contents.value)

      # Case E: sym is TraitSymbol
      from sapphire.semantics.symbol_table import TraitType

      sym_trait = TraitSymbol("x", TraitType("x"))
      sym_trait.symbol_type = "trait_type"
      sym_table.current_scope.symbols["x"] = sym_trait
      res = hover(self.ls, params)
      self.assertIsNotNone(res)
      self.assertIn("(trait)", res.contents.value)

      # Case F: hover on ParameterNode directly
      param_node = ParameterNode(False, "p", BasicTypeNode("int"))
      param_node.start_line = 5
      param_node.end_line = 5
      param_node.start_column = 10
      param_node.end_column = 20
      with patch("sapphire.lsp.server.find_node_at_position", return_value=param_node):
        self.ls.node_types_cache[doc_uri] = {param_node: "int"}
        res = hover(self.ls, params)
        self.assertIsNotNone(res)
        self.assertIn("(parameter)", res.contents.value)

      # Case G: hover on StructFieldNode directly
      field_node = StructFieldNode(True, "f", BasicTypeNode("int"))
      field_node.start_line = 5
      field_node.end_line = 5
      field_node.start_column = 10
      field_node.end_column = 20
      with patch("sapphire.lsp.server.find_node_at_position", return_value=field_node):
        self.ls.node_types_cache[doc_uri] = {field_node: "int"}
        res = hover(self.ls, params)
        self.assertIsNotNone(res)
        self.assertIn("(property)", res.contents.value)

      # Case H: hover on VarDeclNode directly
      var_decl = VarDeclNode(True, "v", BasicTypeNode("int"), ASTNode())
      var_decl.start_line = 5
      var_decl.end_line = 5
      var_decl.start_column = 10
      var_decl.end_column = 20
      with patch("sapphire.lsp.server.find_node_at_position", return_value=var_decl):
        self.ls.node_types_cache[doc_uri] = {var_decl: "int"}
        res = hover(self.ls, params)
        self.assertIsNotNone(res)
        self.assertIn("(variable)", res.contents.value)

      # Case I: hover on FuncDeclNode directly
      func_decl = FuncDeclNode("f", [], BasicTypeNode("int"), None)
      func_decl.start_line = 5
      func_decl.end_line = 5
      func_decl.start_column = 10
      func_decl.end_column = 20
      with patch("sapphire.lsp.server.find_node_at_position", return_value=func_decl):
        self.ls.node_types_cache[doc_uri] = {func_decl: "func_type"}
        res = hover(self.ls, params)
        self.assertIsNotNone(res)
        self.assertIn("(function)", res.contents.value)

      # Case J: Hover on node with no resolved type (returns None)
      ident_node_y = IdentifierNode("y")
      ident_node_y.start_line = 5
      ident_node_y.end_line = 5
      ident_node_y.start_column = 10
      ident_node_y.end_column = 20
      with patch("sapphire.lsp.server.find_node_at_position", return_value=ident_node_y):
        self.assertIsNone(hover(self.ls, params))

      # Test visit_IfNode fallback when condition is not OptionalType
      from sapphire.parser.ast import SourceSpan

      mock_if_node = MagicMock()
      mock_if_node.init_binding = MagicMock()
      mock_if_node.init_binding.is_unwrap = True
      mock_if_node.init_binding.binding_spans = []
      mock_if_node.init_binding.let_name_span = SourceSpan(
        start_line=1, start_column=1, length=5
      )
      mock_if_node.init_binding.type_node = None
      mock_if_node.init_binding.expr = MagicMock()
      mock_if_node.init_binding.expr.start_line = None
      mock_if_node.bindings = [mock_if_node.init_binding]
      from sapphire.lsp.semantic_tokens import SemanticTokensTypeChecker

      checker = SemanticTokensTypeChecker()
      from sapphire.semantics.symbol_table import PrimitiveType

      with patch.object(checker, "visit", return_value=PrimitiveType("int")):
        with patch.object(checker, "symbol_table") as mock_st:
          mock_st.lookup.return_value = None
          mock_st.lookup_type.return_value = None
          checker.visit_IfNode(mock_if_node)
          self.assertEqual(checker.node_types[mock_if_node.init_binding], PrimitiveType("int"))

      # Test visit_ForNode fallback when iterable is not ArrayType
      mock_for_node = MagicMock()
      mock_for_node.is_mutable = False
      mock_for_node.key_var = None
      mock_for_node.val_var_span = None
      mock_for_node.loop_var_span = SourceSpan(
        start_line=1, start_column=1, length=5
      )
      mock_for_node.iterable = MagicMock()
      with patch.object(checker, "visit", return_value=PrimitiveType("int")):
        with patch.object(checker, "symbol_table") as mock_st:
          mock_st.lookup.return_value = None
          mock_st.lookup_type.return_value = None
          checker.visit_ForNode(mock_for_node)
          self.assertEqual(checker.node_types[mock_for_node], PrimitiveType("none"))

    # 3. Test Completion edge cases with mocked caches
    # Completion when receiver type lookup in node_types fails but exists in symbol table
    with patch("sapphire.lsp.server.find_node_at_position", return_value=ident_node):
      # Reset node types to empty
      self.ls.node_types_cache[doc_uri] = {}

      # Make sym "x" a StructSymbol with fields/methods
      st_type = StructType("x")
      st_type.fields["f1"] = StructField("f1", "int", is_mutable=True)
      st_type.methods["m1"] = StructMethod("m1", FunctionType([], "void"), None)
      st_type.methods["__init__"] = StructMethod("__init__", FunctionType([], "void"), None) # should be skipped
      st_type.methods["__del__"] = StructMethod("__del__", FunctionType([], "void"), None) # should be skipped

      sym_struct = StructSymbol("x", st_type)
      sym_struct.symbol_type = st_type
      sym_table.current_scope.symbols["x"] = sym_struct

      mock_doc_comp = MagicMock()
      mock_doc_comp.uri = doc_uri
      mock_doc_comp.source = "    let x = x.\n"
      self.ls.workspace.get_text_document.return_value = mock_doc_comp

      params_comp = CompletionParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=0, character=14)
      )
      from sapphire.lsp.server import completion
      res_comp = completion(self.ls, params_comp)
      self.assertIsNotNone(res_comp)
      self.assertEqual(len(res_comp.items), 2) # f1 and m1, __init__ and __del__ skipped
      self.assertIsNone(next((item for item in res_comp.items if item.label == "__init__"), None))
      self.assertIsNone(next((item for item in res_comp.items if item.label == "__del__"), None))

      from sapphire.semantics.symbol_table import StringType, VariableSymbol

      sym_str = VariableSymbol("str_var", StringType(), is_mutable=False)
      sym_table.current_scope.symbols["str_var"] = sym_str

      mock_doc_comp_str = MagicMock()
      mock_doc_comp_str.uri = doc_uri
      mock_doc_comp_str.source = "    let y = str_var.\n"
      self.ls.workspace.get_text_document.return_value = mock_doc_comp_str

      params_comp_str = CompletionParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=0, character=20)
      )
      res_comp_str = completion(self.ls, params_comp_str)
      self.assertIsNotNone(res_comp_str)
      labels = [item.label for item in res_comp_str.items]
      self.assertIn("lower", labels)
      self.assertIn("split", labels)
      self.assertIn("find", labels)

      # Completion on receiver with no resolved type (falls back to scope completion)
      ident_node_y = IdentifierNode("y")
      ident_node_y.start_line = 5
      ident_node_y.end_line = 5
      ident_node_y.start_column = 10
      ident_node_y.end_column = 20
      with patch("sapphire.lsp.server.find_node_at_position", return_value=ident_node_y):
        self.assertTrue(len(completion(self.ls, params_comp).items) > 0)

      # Completion fallback when get_text_document raises an exception
      try:
        self.ls.workspace.get_text_document.side_effect = KeyError("Test get_text_document exception")
        completion(self.ls, params_comp)
      finally:
        self.ls.workspace.get_text_document.side_effect = None
  def test_completion_typing_between_statements(self):
    doc_uri = "file:///between_test.sp"
    doc_text_between = """
    func test_func(char: Character) {
      let score: int = 100;

      let opt_char: Character? = char;
    }
    """
    validate_source(self.ls, doc_uri, doc_text_between)

    # Simulate user typing 'c' on line 3
    doc_text_typing_c = """
    func test_func(char: Character) {
      let score: int = 100;
      c
      let opt_char: Character? = char;
    }
    """
    validate_source(self.ls, doc_uri, doc_text_typing_c)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text_typing_c
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Position on line 3 (LSP 0-based line 3, character 7 after 'c')
    from lsprotocol.types import (
      CompletionParams,
      Position,
      TextDocumentIdentifier,
    )
    params = CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=3, character=7)
    )
    from sapphire.lsp.server import completion
    res = completion(self.ls, params)
    self.assertIsNotNone(res)
    labels = {item.label for item in res.items}
    self.assertIn("char", labels)
    self.assertIn("score", labels)
    self.assertIn("Character", labels)
    self.assertIn("int", labels)
    self.assertIn("let", labels)

  def test_extract_comments_above(self):
    from sapphire.lsp.semantic_tokens import extract_comments_above
    # Test line is None
    self.assertEqual(extract_comments_above("any text", None), "")
    # Test idx <= 0
    self.assertEqual(extract_comments_above("func foo()", 1), "")
    # Test single-line block comment
    doc = "/* Single-line block */\nfunc foo()"
    self.assertEqual(extract_comments_above(doc, 2), "Single-line block")

  def test_enum_lsp_hover_and_completion(self):
    """Verifies LSP hover and completion for enums and enum members."""
    from lsprotocol.types import (
      CompletionParams,
      HoverParams,
      Position,
      TextDocumentIdentifier,
    )

    from sapphire.lsp.server import completion, hover, validate_source


    doc_uri = "file:///enum_test.sp"
    doc_text = """// Cardinal Directions
enum Direction {
    North,
    East,
}
func test() {
    let d: Direction = Direction.North;
}
"""
    validate_source(self.ls, doc_uri, doc_text)

    # 1. Test Hover on Enum Declaration (line 1, col 5)
    params_hover_decl = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=1, character=5)
    )
    hover_res = hover(self.ls, params_hover_decl)
    self.assertIsNotNone(hover_res)
    self.assertIn("(enum)", hover_res.contents.value)
    self.assertIn("Direction", hover_res.contents.value)
    self.assertIn("Cardinal Directions", hover_res.contents.value)

    # 2. Test Hover on Enum Member Declaration (line 2, col 4 -> North)
    params_hover_member = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=2, character=4)
    )
    hover_res_m = hover(self.ls, params_hover_member)
    self.assertIsNotNone(hover_res_m)
    self.assertIn("North", hover_res_m.contents.value)

    # 3. Test Hover on EnumSymbol Identifier (line 6, col 11 -> Direction type annotation)
    params_hover_sym = HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=6, character=11)
    )
    hover_res_sym = hover(self.ls, params_hover_sym)
    self.assertIsNotNone(hover_res_sym)
    self.assertIn("Direction", hover_res_sym.contents.value)

    # 4. Test Dot Completion on Enum (line 6, col 33 -> "Direction.")
    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = """enum Direction {
    North,
    East,
}
func test() {
    let d = Direction.
}"""
    self.ls.workspace.get_text_document.return_value = mock_doc
    params_comp = CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=5, character=22)
    )
    comp_res = completion(self.ls, params_comp)
    labels = [item.label for item in comp_res.items]
    self.assertIn("North", labels)
    self.assertIn("East", labels)

    # 5. Test Scope Completion (line 6, col 4 in empty function body)
    mock_doc_scope = MagicMock()
    mock_doc_scope.uri = doc_uri
    mock_doc_scope.source = """enum Direction { North }
func test() {

}"""
    self.ls.workspace.get_text_document.return_value = mock_doc_scope
    params_scope = CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=2, character=4)
    )
    scope_res = completion(self.ls, params_scope)
    scope_labels = [item.label for item in scope_res.items]
    self.assertIn("Direction", scope_labels)
    self.assertIn("enum", scope_labels)

  def test_annotation_hover_and_completion_and_semantic_tokens(self):
    """Verifies LSP server hover, completion, and semantic tokens for annotations."""
    doc_uri = "file:///annotations_test.sp"
    source = """
    trait Graphics {
      func clear(r: float);
    }

    struct Love {
      var graphics: Graphics;
    }

    @extern("love")
    var love: Love;

    @export("love.update")
    func update(dt: float) {
      love.graphics.clear(dt);
    }
    """
    validate_source(self.ls, doc_uri, source)

    # 1. Semantic tokens cache check
    self.assertIn(doc_uri, self.ls.tokens_cache)
    tokens = self.ls.tokens_cache[doc_uri]
    self.assertTrue(len(tokens) > 0)

    # 2. Hover on @extern
    from lsprotocol.types import (
      HoverParams,
      Position,
      TextDocumentIdentifier,
    )

    from sapphire.lsp.server import hover


    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = source
    self.ls.workspace.get_text_document.return_value = mock_doc

    hover_extern = hover(self.ls, HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=9, character=5)
    ))
    self.assertIsNotNone(hover_extern)
    self.assertIn("@extern", hover_extern.contents.value)
    self.assertIn("external variable", hover_extern.contents.value)

    # 3. Hover on @export
    hover_export = hover(self.ls, HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=12, character=5)
    ))
    self.assertIsNotNone(hover_export)
    self.assertIn("@export", hover_export.contents.value)
    self.assertIn("Exposes a function to the host runtime environment", hover_export.contents.value)

    # 4. Hover on extern variable love
    hover_love = hover(self.ls, HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=10, character=9)
    ))
    self.assertIsNotNone(hover_love)
    self.assertIn("extern variable", hover_love.contents.value)

    # 6. Hover on custom annotation @custom
    custom_source = "@custom func foo() {}"
    validate_source(self.ls, "file:///custom_ann.sp", custom_source)
    mock_doc_custom = MagicMock()
    mock_doc_custom.uri = "file:///custom_ann.sp"
    mock_doc_custom.source = custom_source
    self.ls.workspace.get_text_document.return_value = mock_doc_custom
    hover_custom = hover(self.ls, HoverParams(
        text_document=TextDocumentIdentifier(uri="file:///custom_ann.sp"),
        position=Position(line=0, character=2)
    ))
    self.assertIsNotNone(hover_custom)
    self.assertIn("@custom", hover_custom.contents.value)

    # 7. Hover on enum identifier symbol
    enum_source = "enum Status { Active }\nvar current: Status = Status.Active;"
    validate_source(self.ls, "file:///enum_hover.sp", enum_source)
    mock_doc_enum = MagicMock()
    mock_doc_enum.uri = "file:///enum_hover.sp"
    mock_doc_enum.source = enum_source
    self.ls.workspace.get_text_document.return_value = mock_doc_enum
    hover_enum_id = hover(self.ls, HoverParams(
        text_document=TextDocumentIdentifier(uri="file:///enum_hover.sp"),
        position=Position(line=1, character=22)
    ))
    self.assertIsNotNone(hover_enum_id)

  def test_module_lsp_features(self):
    """Verifies LSP server diagnostics, hover, and completion for module imports and exports."""
    doc_uri = "file:///module_test.sp"
    code = """import lib.love2d.enums as e;

func create_player() {}

export {
  create_player,
  e.DrawMode,
}

func main() {
  let mode = e.DrawMode;
}
"""
    validate_source(self.ls, doc_uri, code)
    self.assertIn(doc_uri, self.ls.ast_cache)

    mod_sym = self.ls.symbol_table_cache[doc_uri].lookup("e")
    if mod_sym and hasattr(mod_sym, "exports"):
      from sapphire.semantics.symbol_table import PrimitiveType, VariableSymbol
      mod_sym.exports["DrawMode"] = VariableSymbol("DrawMode", PrimitiveType("int"), is_mutable=False)

    # 1. Semantic Tokens
    from lsprotocol.types import (
      CompletionParams,
      Position,
      TextDocumentIdentifier,
    )

    from sapphire.lsp.server import completion, semantic_tokens_full

    tokens_res = semantic_tokens_full(self.ls, SemanticTokensParams(text_document=TextDocumentIdentifier(uri=doc_uri)))
    self.assertIsNotNone(tokens_res)
    self.assertTrue(len(tokens_res.data) > 0)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = code
    self.ls.workspace.get_text_document.return_value = mock_doc

    comp_res = completion(self.ls, CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=10, character=15)
    ))
    self.assertIsNotNone(comp_res)
    self.assertIn("DrawMode", [i.label for i in comp_res.items])

  def test_missing_semicolon_after_match_lsp_diagnostic(self):
    """Verifies LSP diagnostics return helpful missing semicolon message for match expressions."""
    doc_uri = "file:///missing_semi.sp"
    doc_text = """
    func main() {
      let x = match 1 {
        1 -> { yield 1; },
        ... -> { yield 2; },
      }
      let y = 10;
    }
    """
    validate_source(self.ls, doc_uri, doc_text)
    self.ls.text_document_publish_diagnostics.assert_called_once()
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertTrue(len(call_arg.diagnostics) > 0)
    self.assertIn("Missing semicolon ';' after closing brace '}' of match expression", call_arg.diagnostics[0].message)

  def test_undefined_export_symbol_lsp_diagnostic(self):
    """Verifies LSP diagnostics report semantic error when exporting an undefined symbol."""
    from lsprotocol.types import DiagnosticSeverity
    doc_uri = "file:///undefined_export.sp"
    doc_text = """
    export {
      PathNode,
      create_enemy_archetype,
    }

    struct PathNode {
      let x: int;
      let y: int;
    }
    """
    validate_source(self.ls, doc_uri, doc_text)
    self.ls.text_document_publish_diagnostics.assert_called_once()
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertTrue(len(call_arg.diagnostics) > 0)
    self.assertEqual(call_arg.diagnostics[0].severity, DiagnosticSeverity.Error)
    self.assertIn("Exported symbol 'create_enemy_archetype' is not defined in module.", call_arg.diagnostics[0].message)

  def test_map_for_loop_lsp_completion(self):
    """Verifies LSP completion for key_var and val_var inside map for loops."""
    from lsprotocol.types import (
      CompletionParams,
      Position,
      TextDocumentIdentifier,
    )

    from sapphire.lsp.server import completion


    doc_uri = "file:///map_completion.sp"
    doc_text = """
    func main() {
      let my_map = {"a": 1};
      for map_k, map_v in my_map {
        let x = 10;
      }
    }
    struct TestStruct { var val: int; }
    impl TestStruct {
      func test_method() {
        let m = {"a": 1};
        for impl_k, impl_v in m {
          let y = 20;
        }
      }
    }
    """
    validate_source(self.ls, doc_uri, doc_text)
    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Completion inside top-level func map for loop
    res_func = completion(self.ls, CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=4, character=10)
    ))
    labels_func = {item.label for item in res_func.items}
    self.assertIn("map_k", labels_func)

    # Completion inside impl block method map for loop
    res_impl = completion(self.ls, CompletionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=11, character=10)
    ))
    labels_impl = {item.label for item in res_impl.items}
    self.assertIn("impl_k", labels_impl)

  def test_impl_block_node_position_missing_fallback(self):
    """Verifies hover on ImplBlockNode gracefully handles missing position metadata."""
    from lsprotocol.types import HoverParams, Position, TextDocumentIdentifier

    from sapphire.lsp.server import hover
    from sapphire.parser.ast import ImplBlockNode

    doc_uri = "file:///impl_fallback.sp"
    doc_text = """
    struct Dummy {}
    impl Dummy {}
    """
    validate_source(self.ls, doc_uri, doc_text)

    # Remove position attributes from ImplBlockNode
    ast = self.ls.ast_cache.get(doc_uri)
    for decl in getattr(ast, "declarations", []):
      if isinstance(decl, ImplBlockNode):
        decl.struct_name_span = None

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Hover on impl block
    res_hover = hover(self.ls, HoverParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=2, character=9)
    ))
    self.assertIsNotNone(res_hover)
    self.assertIn("Dummy", res_hover.contents.value)

  def test_definition_variable_and_function(self):
    """Verifies Go to Definition for functions, parameters, and local variables."""
    from lsprotocol.types import (
      DefinitionParams,
      Position,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///def_test1.sp"
    doc_text = """func add(x: int, y: int): int {
  return x + y;
}
let total: int = add(10, 20);"""

    validate_source(self.ls, doc_uri, doc_text)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Go to Definition for 'add' on line 3 (0-indexed line 3, col 18)
    res_def = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=3, character=18)
    ))
    self.assertIsNotNone(res_def)
    self.assertEqual(res_def.uri, doc_uri)
    self.assertEqual(res_def.range.start.line, 0)
    self.assertEqual(res_def.range.start.character, 5)

    # Go to Definition for 'x' on line 1 (col 9)
    res_x = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=1, character=9)
    ))
    self.assertIsNotNone(res_x)
    self.assertEqual(res_x.range.start.line, 0)
    self.assertEqual(res_x.range.start.character, 9)

  def test_definition_struct_field_and_inheritance(self):
    """Verifies Go to Definition for struct types, fields, and inheritance parents."""
    from lsprotocol.types import (
      DefinitionParams,
      Position,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///def_test2.sp"
    doc_text = """struct Animal {
  var age: int;
}
struct Dog : Animal {
  var breed: String;
}
let d = Dog();
let a = d.age;"""

    validate_source(self.ls, doc_uri, doc_text)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Definition for 'Dog' on line 6 ('Dog()')
    res_dog = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=6, character=9)
    ))
    self.assertIsNotNone(res_dog)
    self.assertEqual(res_dog.range.start.line, 3)

    # Definition for 'Animal' parent on line 3 ('struct Dog : Animal')
    res_animal = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=3, character=14)
    ))
    self.assertIsNotNone(res_animal)
    self.assertEqual(res_animal.range.start.line, 0)

    # Definition for field access 'age' on line 7 ('d.age')
    res_age = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=7, character=11)
    ))
    self.assertIsNotNone(res_age)
    self.assertEqual(res_age.range.start.line, 1)

  def test_definition_enum_and_trait(self):
    """Verifies Go to Definition for enum types and enum variants."""
    from lsprotocol.types import (
      DefinitionParams,
      Position,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///def_test3.sp"
    doc_text = """enum Color { Red, Green, Blue }
let c = Color.Green;"""

    validate_source(self.ls, doc_uri, doc_text)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Definition for 'Color' on line 1
    res_color = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=1, character=9)
    ))
    self.assertIsNotNone(res_color)
    self.assertEqual(res_color.range.start.line, 0)

    # Definition for 'Color.Green' member on line 1
    res_green = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=1, character=15)
    ))
    self.assertIsNotNone(res_green)
    self.assertEqual(res_green.range.start.line, 0)

  def test_definition_none_for_missing(self):
    """Verifies definition returns None when symbol is unknown or position invalid."""
    from lsprotocol.types import (
      DefinitionParams,
      Position,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///def_missing.sp"
    doc_text = "let x = 42;"
    validate_source(self.ls, doc_uri, doc_text)

    # Non-existent URI
    res_bad = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri="file:///nonexistent.sp"),
        position=Position(line=0, character=0)
    ))
    self.assertIsNone(res_bad)

    # Out of bounds position
    res_oob = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=100, character=100)
    ))
    self.assertIsNone(res_oob)

  def test_signature_help_function_call(self):
    """Verifies signature help for function calls and active parameter tracking."""
    from lsprotocol.types import (
      Position,
      SignatureHelpParams,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///sig_test1.sp"
    doc_text = """func calculate(a: int, b: float, msg: String): bool {
  return true;
}
let res = calculate(10, 3.14, "hello");"""

    validate_source(self.ls, doc_uri, doc_text)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Signature help at parameter 0 ('calculate(10,')
    res_sig0 = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=3, character=22)
    ))
    self.assertIsNotNone(res_sig0)
    self.assertEqual(len(res_sig0.signatures), 1)
    self.assertEqual(res_sig0.active_parameter, 0)
    self.assertIn("calculate(a: int, b: float, msg: String) -> bool", res_sig0.signatures[0].label)

    # Signature help at parameter 1 ('calculate(10, 3.14,')
    res_sig1 = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=3, character=28)
    ))
    self.assertIsNotNone(res_sig1)
    self.assertEqual(res_sig1.active_parameter, 1)

  def test_signature_help_method_call(self):
    """Verifies signature help for method calls with 'self' parameter excluded."""
    from lsprotocol.types import (
      Position,
      SignatureHelpParams,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///sig_test2.sp"
    doc_text = """struct Point {
  var x: float;
  var y: float;
}
impl Point {
  var func translate(dx: float, dy: float) {
    self.x = self.x + dx;
  }
}
let p = Point(1.0, 2.0);
p.translate(5.0, 10.0);"""

    validate_source(self.ls, doc_uri, doc_text)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Signature help at parameter 1 in 'p.translate(5.0, 10.0)'
    res_sig = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=10, character=18)
    ))
    self.assertIsNotNone(res_sig)
    self.assertEqual(res_sig.active_parameter, 1)
    # Check parameters count is 2 (dx, dy; self is excluded)
    params_labels = [p.label for p in res_sig.signatures[0].parameters]
    self.assertEqual(params_labels, ["dx: float", "dy: float"])

  def test_signature_help_constructor_and_none(self):
    """Verifies signature help for struct constructors and fallback when not in a call."""
    from lsprotocol.types import (
      Position,
      SignatureHelpParams,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///sig_test3.sp"
    doc_text = """struct Point {
  var x: float;
  var y: float;
}
let p = Point(1.0, 2.0);"""

    validate_source(self.ls, doc_uri, doc_text)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # Signature help for struct constructor 'Point(1.0,'
    from sapphire.semantics.symbol_table import (
      PrimitiveType,
      StructField,
      StructType,
    )
    validate_source(self.ls, doc_uri, doc_text)
    custom_st = StructType("OnlyType")
    custom_st.fields["val"] = StructField("val", PrimitiveType("int"), False)
    self.ls.symbol_table_cache[doc_uri].define_type("OnlyType", custom_st)

    res_ctor = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=4, character=17)
    ))
    self.assertIsNotNone(res_ctor)
    self.assertEqual(len(res_ctor.signatures[0].parameters), 2)

    # Signature help outside any call
    res_none = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=0, character=0)
    ))
    self.assertIsNone(res_none)

  def test_definition_additional_branches(self):
    """Cover additional definition branches (BasicTypeNode, ImplBlockNode, fallback positions, local declarations)."""
    from lsprotocol.types import (
      DefinitionParams,
      Position,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///def_branches.sp"
    doc_text = """struct Item { var id: int; }
trait Action { func do_it(); }
impl Action for Item {
  func do_it() {
    let internal_val = 100;
    let copy_val = internal_val;
    let opt_val: Item? = self;
    if let active ?= opt_val {
      let active_use = active;
    }
    let list = [1, 2];
    for elem in list {
      let elem_use = elem;
    }
  }
}
let item_var: Item = Item(1);
let test_action: Action = item_var;
item_var.do_it();"""

    validate_source(self.ls, doc_uri, doc_text)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # 1. BasicTypeNode annotation 'Action' on line 17 ('let test_action: Action = ...')
    res_type = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=17, character=18)
    ))
    self.assertIsNotNone(res_type)
    self.assertEqual(res_type.range.start.line, 1)

    # 2. Local variable 'internal_val' on line 5
    res_local = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=5, character=20)
    ))
    self.assertIsNotNone(res_local)
    self.assertEqual(res_local.range.start.line, 4)

    # 3. IfNode init binding 'active' on line 8
    res_active = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=8, character=24)
    ))
    self.assertIsNotNone(res_active)
    self.assertEqual(res_active.range.start.line, 7)

    # 4. ForNode loop var 'elem' on line 12
    res_elem = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=12, character=22)
    ))
    self.assertIsNotNone(res_elem)
    self.assertEqual(res_elem.range.start.line, 11)

    # 5. Method call 'item_var.do_it()' on line 18
    res_method = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=18, character=11)
    ))
    self.assertIsNotNone(res_method)

    # 6. ImplBlockNode trait name 'Action' on line 2
    res_impl_trait = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=2, character=7)
    ))
    self.assertIsNotNone(res_impl_trait)

    # 7. ImplBlockNode struct name 'Item' on line 2
    res_impl_struct = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=2, character=18)
    ))
    self.assertIsNotNone(res_impl_struct)

    # 8. Fallback positioning when target_ast has no name_span
    ast = self.ls.ast_cache.get(doc_uri)
    for decl in getattr(ast, "declarations", []):
      decl.name_span = None
    res_fallback = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=17, character=15)
    ))
    self.assertIsNotNone(res_fallback)

  def test_signature_help_additional_branches(self):
    """Cover string methods, constructor lookup, string quotes, and nested parens/brackets."""
    from lsprotocol.types import (
      Position,
      SignatureHelpParams,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///sig_branches.sp"
    doc_text = """struct Config {
  var port: int;
}
func calc(a: int, b: int): int { return a + b; }
func test() {
  let s = "hello world";
  s.split(",");
  let c = Config(8080);
  calc([1, 2], "esc\\\"quote", 3);
}"""

    validate_source(self.ls, doc_uri, doc_text)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # 1. String built-in method 's.split(",")'
    res_str = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=6, character=10)
    ))
    self.assertIsNotNone(res_str)
    self.assertIn("split", res_str.signatures[0].label)

    # 2. Constructor lookup by type name 'Config(8080)'
    res_ctor = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=7, character=17)
    ))
    self.assertIsNotNone(res_ctor)
    self.assertEqual(len(res_ctor.signatures[0].parameters), 1)

    # 3. String quotes with escaped quotes and bracket balance 'calc([1, 2], "esc\"quote", 3)'
    res_esc = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=8, character=30)
    ))
    self.assertIsNotNone(res_esc)
    self.assertEqual(res_esc.active_parameter, 2)

    # 4. Invalid callee regex match (e.g. + ( 10, ))
    mock_doc.source = "let x = + (10, 20);"
    res_invalid = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=0, character=15)
    ))
    self.assertIsNone(res_invalid)

  def test_server_100_percent_coverage(self):
    """Hits all remaining lines in server.py to reach 100% test coverage."""
    from lsprotocol.types import (
      DefinitionParams,
      Position,
      SignatureHelpParams,
      TextDocumentIdentifier,
    )

    doc_uri = "file:///cov100.sp"
    doc_text = """struct Point {
  var x: int;
}
struct Container {
  var p: Point;
}
func top_process(p_param: Point) {
  let top_a = 1, top_b = 2;
  let top_c = top_a;
  if let active ?= p_param; active.x > 0 {
    let active_val = active;
  }
  let m = [1: 2];
  for k, v in m {
    let k_val = k;
    let v_val = v;
  }
}
impl Point {
  func process(p_param: Point) {
    let a = 1, b = 2;
    let c = a;
    if let active ?= p_param; active.x > 0 {
      let active_val = active;
    }
    let m = [1: 2];
    for k, v in m {
      let k_val = k;
      let v_val = v;
    }
  }
}
let pt_var = Point(10);
let c_var = Container(pt_var);
let field_ref = c_var.p.x;
"""

    validate_source(self.ls, doc_uri, doc_text)

    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document.return_value = mock_doc

    # 1. Top-level func WhileNode in _find_local_decl (lines 518-520)
    res_top_while = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=10, character=23)
    ))
    self.assertIsNotNone(res_top_while)

    # 2. Top-level func ForNode in _find_local_decl (lines 522-524)
    res_top_k = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=14, character=16)
    ))
    self.assertIsNotNone(res_top_k)
    res_top_v = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=15, character=16)
    ))
    self.assertIsNotNone(res_top_v)

    # 3. Top-level VarDeclNode match in _find_local_decl (lines 551-553)
    res_top_b = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=8, character=16)
    ))
    self.assertIsNotNone(res_top_b)

    # 4. sym.symbol_type.ast_decl when sym has no ast_decl (line 596)
    from sapphire.semantics.symbol_table import VariableSymbol
    st_point = self.ls.symbol_table_cache[doc_uri].lookup_type("Point")
    sym_no_ast = VariableSymbol("var_no_ast", st_point, is_mutable=False)
    self.ls.symbol_table_cache[doc_uri].define("var_no_ast", sym_no_ast)

    mock_doc.source = "let use_no_ast = var_no_ast;"
    res_sym_type_ast = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=0, character=20)
    ))
    self.assertIsNotNone(res_sym_type_ast)

    # 5. Multi-name VarDeclNode inside func ('let c = a;')
    mock_doc.source = doc_text
    res_b = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=21, character=12)
    ))
    self.assertIsNotNone(res_b)

    # 6. WhileNode in _find_local_decl inside func ('let active_val = active;')
    res_while = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=23, character=23)
    ))
    self.assertIsNotNone(res_while)

    # 7. ForNode in _find_local_decl inside func ('let k_val = k;' and 'let v_val = v;')
    res_k = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=27, character=18)
    ))
    self.assertIsNotNone(res_k)
    res_v = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=28, character=18)
    ))
    self.assertIsNotNone(res_v)

    # 4. ImplBlockNode parameter match in _find_local_decl ('while let active ?= p_param')
    res_p_param = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=10, character=24)
    ))
    self.assertIsNotNone(res_p_param)

    # 5. sym.symbol_type.ast_decl ('let c_var = Container(pt_var)')
    res_sym_type = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=21, character=5)
    ))
    self.assertIsNotNone(res_sym_type)

    # 6. MemberAccessNode receiver symbol lookup & field match ('c_var.p.x')
    res_field = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=22, character=24)
    ))
    self.assertIsNotNone(res_field)

    # 7. StructDeclNode fallback target_ast = node
    res_struct = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=0, character=7)
    ))
    self.assertIsNotNone(res_struct)

    # 8. ImplBlockNode parameter match in _find_local_decl (line 534)
    res_p_param_impl = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=22, character=24)
    ))
    self.assertIsNotNone(res_p_param_impl)

    # 9. sym.symbol_type.ast_decl when sym has no ast_decl (line 596)
    from sapphire.parser.ast import SourceSpan, StructDeclNode
    from sapphire.semantics.symbol_table import StructType, VariableSymbol
    mock_doc.source = "let use_no_ast = var_no_ast;"
    validate_source(self.ls, doc_uri, mock_doc.source)

    target_struct = StructDeclNode("Point", [], [])
    target_struct.name_span = SourceSpan(start_line=1, start_column=0, length=5)
    st_point = StructType("Point", ast_decl=target_struct)

    sym_no_ast = VariableSymbol("var_no_ast", st_point, is_mutable=False)
    self.ls.symbol_table_cache[doc_uri].define("var_no_ast", sym_no_ast)

    res_sym_type_ast = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=0, character=17)
    ))
    self.assertIsNotNone(res_sym_type_ast)

    # 10. Direct _find_local_decl test for top-level VarDeclNode & missing variable (lines 551-553)
    from sapphire.lsp.definition_provider import (
        find_local_decl as _find_local_decl,
    )
    from sapphire.parser.ast import VarDeclNode
    top_var_decl = VarDeclNode(False, ["top_g1", "top_g2"], [], [])
    top_ast = self.ls.ast_cache[doc_uri]
    top_ast.declarations.append(top_var_decl)
    res_local_top = _find_local_decl(top_ast, "top_g2", 1)
    self.assertEqual(res_local_top, top_var_decl)
    res_none_local = _find_local_decl(top_ast, "nonexistent_var_123", 1)
    self.assertIsNone(res_none_local)

    # 11. Direct _find_local_decl test for ImplBlockNode parameter (line 534)
    validate_source(self.ls, doc_uri, doc_text)
    impl_ast = self.ls.ast_cache[doc_uri]
    res_impl_p = _find_local_decl(impl_ast, "p_param", 20)
    self.assertIsNotNone(res_impl_p)

    # 11. MemberAccessNode struct field match (lines 620-621)
    mock_doc.source = doc_text
    validate_source(self.ls, doc_uri, doc_text)
    res_field_match = definition(self.ls, DefinitionParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=34, character=24)
    ))
    self.assertIsNotNone(res_field_match)

    # 12. SignatureHelp constructor lookup by lookup_type (lines 836-841)
    from sapphire.semantics.symbol_table import (
      PrimitiveType,
      StructField,
      StructType,
    )
    mock_doc.source = "OnlyType("
    validate_source(self.ls, doc_uri, mock_doc.source)

    custom_st = StructType("OnlyType")
    custom_st.fields["val"] = StructField("val", PrimitiveType("int"), False)
    self.ls.symbol_table_cache[doc_uri].define_type("OnlyType", custom_st)

    res_ctor = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=0, character=9)
    ))
    self.assertIsNotNone(res_ctor)

    # 9. SignatureHelp method lookup via TraitType.methods without get_method
    from sapphire.semantics.symbol_table import (
      FunctionType,
      PrimitiveType,
      TraitType,
      VariableSymbol,
    )
    fn_t = FunctionType([PrimitiveType("int")], PrimitiveType("none"), param_names=["x"])
    simple_trait = TraitType("SimpleTrait")
    simple_trait.methods["simple_m"] = fn_t

    sym_simple = VariableSymbol("obj_simple", simple_trait, is_mutable=False)
    self.ls.symbol_table_cache[doc_uri].define("obj_simple", sym_simple)

    mock_doc.source = "obj_simple.simple_m("
    res_simple_m = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=0, character=20)
    ))
    self.assertIsNotNone(res_simple_m)

    # 10. SignatureHelp fallback when func_type is None/invalid (line 844)
    mock_doc.source = "let dummy = 5;\ndummy("
    res_not_fn = signature_help(self.ls, SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=doc_uri),
        position=Position(line=1, character=6)
    ))
    self.assertIsNone(res_not_fn)

  def test_trait_method_completion(self):
    """Verifies that LSP completion suggests all methods defined on a trait receiver."""
    from lsprotocol.types import (
      CompletionParams,
      Position,
      TextDocumentIdentifier,
    )

    from sapphire.lsp.server import completion, validate_source

    doc_uri = "file:///test_trait_completion.sp"
    code = """
    trait Graphics {
      func clear(r: float, g: float, b: float);
      func setBackgroundColor(r: float, g: float, b: float);
      func circle(x: float, y: float, r: float);
    }
    struct Love {
      var graphics: Graphics;
    }
    func test(love: Love) {
      love.graphics.
    }
    """
    validate_source(self.ls, doc_uri, code)
    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = code
    with patch.object(self.ls.workspace, "get_text_document", return_value=mock_doc):
      res = completion(self.ls, CompletionParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=11, character=20)
      ))
      self.assertIsNotNone(res)
      labels = {item.label for item in res.items}
      self.assertIn("clear", labels)
      self.assertIn("setBackgroundColor", labels)
      self.assertIn("circle", labels)

  def test_trait_method_signature_help_and_definition(self):
    """Verifies signature help and go to definition for trait methods on member access receivers."""
    from lsprotocol.types import (
      DefinitionParams,
      Position,
      SignatureHelpParams,
      TextDocumentIdentifier,
    )

    from sapphire.lsp.server import definition, signature_help, validate_source

    doc_uri = "file:///test_trait_sig_def.sp"
    code = """
    trait Graphics {
      func rectangle(mode: int, x: float, y: float, w: float, h: float);
    }
    struct Love {
      var graphics: Graphics;
    }
    func test(love: Love) {
      love.graphics.rectangle(1, 10.0, 20.0, 30.0, 40.0);
    }
    """
    validate_source(self.ls, doc_uri, code)
    mock_doc = MagicMock()
    mock_doc.uri = doc_uri
    mock_doc.source = code
    with patch.object(self.ls.workspace, "get_text_document", return_value=mock_doc):
      # Test signature help at line 8 inside rectangle(
      sig_res = signature_help(self.ls, SignatureHelpParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=8, character=30)
      ))
      self.assertIsNotNone(sig_res)
      self.assertTrue(len(sig_res.signatures) > 0)
      sig_label = sig_res.signatures[0].label
      self.assertIn("rectangle", sig_label)
      self.assertIn("mode: int", sig_label)
      self.assertIn("x: float", sig_label)

      # Test definition on 'rectangle' at line 8 character 22
      def_res = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=8, character=22)
      ))
      self.assertIsNotNone(def_res)
      # Definition should point to line 2 (0-indexed line 2: func rectangle...)
      self.assertEqual(def_res.range.start.line, 2)


  def test_definition_cross_file_modules(self):
    """Verifies textDocument/definition for cross-file imports and module member navigation."""
    import os
    import tempfile

    from lsprotocol.types import (
      DefinitionParams,
      Position,
      TextDocumentIdentifier,
    )
    from pygls.uris import from_fs_path

    with tempfile.TemporaryDirectory() as temp_dir:
      # Setup directory structure: temp_dir/lib/love2d/enums.sp
      lib_dir = os.path.join(temp_dir, "lib", "love2d")
      os.makedirs(lib_dir, exist_ok=True)
      enums_file = os.path.join(lib_dir, "enums.sp")
      enums_code = """enum DrawMode {
  Fill,
  Line
}"""
      with open(enums_file, "w", encoding="utf-8") as f:
        f.write(enums_code)

      main_file = os.path.join(temp_dir, "main.sp")
      main_code = """import lib.love2d.enums as enums;
let mode: enums.DrawMode = enums.DrawMode.Fill;"""
      with open(main_file, "w", encoding="utf-8") as f:
        f.write(main_code)

      main_uri = from_fs_path(main_file)
      enums_uri = from_fs_path(os.path.realpath(enums_file))

      # Set workspace root_uri
      self.ls.workspace.root_uri = from_fs_path(temp_dir)

      validate_source(self.ls, main_uri, main_code)

      mock_doc = MagicMock()
      mock_doc.uri = main_uri
      mock_doc.source = main_code
      self.ls.workspace.get_text_document.return_value = mock_doc

      # 1. Definition on import path 'lib.love2d.enums' (line 0, character 10)
      def_import = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=0, character=10)
      ))
      self.assertIsNotNone(def_import)
      self.assertEqual(def_import.uri, enums_uri)

      # 3. Definition on MemberAccessNode on module symbol 'enums.DrawMode' (line 1, character 33)
      def_enum_val = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=1, character=33)
      ))
      self.assertIsNotNone(def_enum_val)
      self.assertEqual(def_enum_val.uri, enums_uri)

      # 4. Test _resolve_module_path fallback and nonexistent paths
      from sapphire.lsp.server import _resolve_module_path
      self.assertIsNone(_resolve_module_path(main_uri, "nonexistent.mod"))
      self.assertIsNone(_resolve_module_path("invalid_uri", "nonexistent.mod"))

      # 5. Create utils.sp with function and struct exports
      utils_file = os.path.join(temp_dir, "utils.sp")
      utils_code = """struct Point { var x: int; }
func calculate() -> int { return 42; }"""
      with open(utils_file, "w", encoding="utf-8") as f:
        f.write(utils_code)
      utils_uri = from_fs_path(os.path.realpath(utils_file))

      # Create broken.sp with syntax error to hit exception handler during import preloading
      broken_file = os.path.join(temp_dir, "broken.sp")
      with open(broken_file, "w", encoding="utf-8") as f:
        f.write("struct Broken { invalid syntax !!!")

      main_utils_code = """import utils as u;
import broken;
func run() {
  u.calculate();
  let p: u.Point;
}"""
      validate_source(self.ls, main_uri, main_utils_code)
      mock_doc.source = main_utils_code

      # Test function definition lookup 'u.calculate()' (line 3, character 4)
      def_func = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=3, character=4)
      ))
      self.assertIsNotNone(def_func)
      self.assertEqual(def_func.uri, utils_uri)

      # Test struct type definition lookup 'u.Point' (line 4, character 12)
      def_struct = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=4, character=12)
      ))
      self.assertIsNotNone(def_struct)
      self.assertEqual(def_struct.uri, utils_uri)

      # Test fallback target_uri matching when target_ast has no file_uri
      from sapphire.parser.ast import FuncDeclNode, SourceSpan
      dummy_func = FuncDeclNode("calculate", [], "int", None)
      dummy_func.name_span = SourceSpan(start_line=1, start_column=5, length=9)

      # Ensure utils_uri is in ast_cache (it should be after validate_source preloads imports)
      if utils_uri not in self.ls.ast_cache:
        # Manually load it for the fallback test
        from antlr4 import CommonTokenStream, InputStream

        from sapphire.parser.ast_builder import ASTBuilder
        from sapphire.parser.gen.SapphireLexer import SapphireLexer
        from sapphire.parser.gen.SapphireParser import SapphireParser
        sub_stream = InputStream(utils_code)
        sub_lexer = SapphireLexer(sub_stream)
        sub_lexer.removeErrorListeners()
        sub_parser = SapphireParser(CommonTokenStream(sub_lexer))
        sub_parser.removeErrorListeners()
        sub_tree = sub_parser.program()
        sub_ast = ASTBuilder().visit(sub_tree)
        sub_ast.file_uri = utils_uri
        self.ls.ast_cache[utils_uri] = sub_ast

      self.ls.ast_cache[utils_uri].declarations.append(dummy_func)
      # Clear file_uri on dummy_func to force c_decl matching fallback
      dummy_func.file_uri = None

      # Member access with target_ast lacking file_uri
      from sapphire.semantics.symbol_table import (
        FunctionSymbol,
        FunctionType,
        PrimitiveType,
      )
      fn_sym = FunctionSymbol("calculate", FunctionType([], PrimitiveType("int"), ast_decl=dummy_func))
      mod_u = self.ls.symbol_table_cache[main_uri].lookup("u")
      if mod_u:
        mod_u.exports["calculate"] = fn_sym

      def_fallback = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=3, character=5)
      ))
      self.assertIsNotNone(def_fallback)
      self.assertEqual(def_fallback.uri, utils_uri)

  def test_server_remaining_coverage_branches(self):
    """Hits remaining uncovered lines in server.py to achieve 100% test coverage."""
    import os
    import tempfile

    from lsprotocol.types import (
      DefinitionParams,
      Position,
      SignatureHelpParams,
      TextDocumentIdentifier,
    )
    from pygls.uris import from_fs_path

    from sapphire.lsp.server import (
      _resolve_module_path,
      definition,
      signature_help,
      validate_source,
    )

    with tempfile.TemporaryDirectory() as temp_dir:
      ws_dir = os.path.join(temp_dir, "ws")
      os.makedirs(ws_dir, exist_ok=True)
      doc_dir = os.path.join(temp_dir, "doc")
      os.makedirs(doc_dir, exist_ok=True)

      doc_file = os.path.join(doc_dir, "test.sp")
      doc_uri = from_fs_path(doc_file)
      ws_uri = from_fs_path(ws_dir)

      # 1. Hit _resolve_module_path workspace_root branch (line 131)
      res_path = _resolve_module_path(doc_uri, "foo.bar", workspace_root=ws_uri)
      self.assertIsNone(res_path)

      # 2. Hit validate_source import error handling (lines 217-218)
      # Create an unreadable directory with module name to throw OSError during open
      unreadable_dir = os.path.join(doc_dir, "badmod.sp")
      os.makedirs(unreadable_dir, exist_ok=True)
      code_bad_imp = "import badmod;"
      validate_source(self.ls, doc_uri, code_bad_imp)

      # 3. Hit struct constructor signature help (lines 983, 986-987)
      struct_code = """struct Vec { var x: int; var y: float; }
func test() {
  let v = Vec(;
}"""
      validate_source(self.ls, doc_uri, struct_code)
      mock_doc = MagicMock()
      mock_doc.uri = doc_uri
      mock_doc.source = struct_code
      self.ls.workspace.get_text_document.return_value = mock_doc

      sig_res = signature_help(self.ls, SignatureHelpParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=2, character=14)
      ))
      self.assertIsNotNone(sig_res)

      # Signature help on invalid callee (line 987 return None)
      sig_none = signature_help(self.ls, SignatureHelpParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=2, character=8)
      ))
      self.assertIsNone(sig_none)

      # 4. MemberAccess & BasicTypeNode ModuleSymbol fallback branches
      # Create module file helper.sp
      helper_file = os.path.join(doc_dir, "helper.sp")
      helper_code = """struct Config { var debug: bool; }
func helper_fn() {}"""
      with open(helper_file, "w", encoding="utf-8") as f:
        f.write(helper_code)

      main_code = """import helper as h;
func run() {
  h.helper_fn();
  let cfg: h.Config;
}"""
      validate_source(self.ls, doc_uri, main_code)
      mock_doc.source = main_code

      # Member access definition
      def_h_fn = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=2, character=5)
      ))
      self.assertIsNotNone(def_h_fn)

      # BasicType definition
      def_h_cfg = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=3, character=14)
      ))
      self.assertIsNotNone(def_h_cfg)

  def test_love2d_demo_definition_navigation(self):
    """Verifies Go to Definition for love.graphics.setBackgroundColor in samples/love2d_demo.sp."""
    import os

    from lsprotocol.types import (
      DefinitionParams,
      Position,
      TextDocumentIdentifier,
    )
    from pygls.uris import from_fs_path

    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    demo_file = os.path.join(repo_root, "samples", "love2d_demo.sp")
    graphics_file = os.path.join(repo_root, "sapphire", "lib", "love2d", "graphics.sp")

    if os.path.exists(demo_file) and os.path.exists(graphics_file):
      demo_uri = from_fs_path(demo_file)
      graphics_uri = from_fs_path(graphics_file)

      self.ls.workspace.root_uri = from_fs_path(repo_root)

      with open(demo_file, encoding="utf-8") as f:
        demo_code = f.read()

      validate_source(self.ls, demo_uri, demo_code)

      mock_doc = MagicMock()
      mock_doc.uri = demo_uri
      mock_doc.source = demo_code
      self.ls.workspace.get_text_document.return_value = mock_doc

      demo_lines = demo_code.splitlines()
      bg_line = next(
          i for i, ln in enumerate(demo_lines) if "setBackgroundColor" in ln
      )
      bg_col = demo_lines[bg_line].index("setBackgroundColor") + 2
      def_res = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=demo_uri),
          position=Position(line=bg_line, character=bg_col)
      ))
      self.assertIsNotNone(def_res)
      self.assertEqual(def_res.uri, graphics_uri)
      with open(graphics_file, encoding="utf-8") as f:
        graphics_lines = f.read().splitlines()
      expected_bg_line = next(
          i for i, ln in enumerate(graphics_lines) if "setBackgroundColor" in ln
      )
      self.assertEqual(def_res.range.start.line, expected_bg_line)

      enums_file = os.path.join(repo_root, "sapphire", "lib", "love2d", "enums.sp")
      enums_uri = from_fs_path(enums_file)

      rect_line = next(
          i for i, ln in enumerate(demo_lines) if "enums.DrawMode.Fill" in ln
      )
      enums_col = demo_lines[rect_line].index("enums.DrawMode") + 1
      def_enums_mod = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=demo_uri),
          position=Position(line=rect_line, character=enums_col)
      ))
      self.assertIsNotNone(def_enums_mod)
      self.assertEqual(def_enums_mod.uri, enums_uri)

      draw_mode_col = demo_lines[rect_line].index("DrawMode") + 1
      def_enum_type = definition(self.ls, DefinitionParams(
          text_document=TextDocumentIdentifier(uri=demo_uri),
          position=Position(line=rect_line, character=draw_mode_col)
      ))
      self.assertIsNotNone(def_enum_type)
      self.assertTrue(def_enum_type.uri.startswith("file:///"))
      self.assertEqual(def_enum_type.uri, enums_uri)
      with open(enums_file, encoding="utf-8") as f:
        enums_lines = f.read().splitlines()
      expected_draw_mode_line = next(
          i for i, ln in enumerate(enums_lines) if "enum DrawMode {" in ln
      )
      self.assertEqual(def_enum_type.range.start.line, expected_draw_mode_line)

  def test_hover_parameter_default_values(self):
    """Verifies that hover on functions/methods displays default values for parameters."""
    import os
    import tempfile

    from lsprotocol.types import HoverParams, Position, TextDocumentIdentifier
    from pygls.uris import from_fs_path

    from sapphire.lsp.server import hover, validate_source

    with tempfile.TemporaryDirectory() as temp_dir:
      self.ls.workspace.root_uri = from_fs_path(os.getcwd())
      doc_file = os.path.realpath(os.path.join(temp_dir, "hover_default_test.sp"))
      doc_uri = from_fs_path(doc_file)
      code = """func test_defaults(
    a: int = 1 + 2,
    b: bool = true,
    c: String = "default",
    d: float = -5.0,
) {}

func set_speed(multiplier: float = 1.5, name: String = "hero") {}

func main() {
  set_speed(1.5, "hero");
  test_defaults(3, true, "default", -5.0);
}"""
      with open(doc_file, "w", encoding="utf-8") as f:
        f.write(code)

      validate_source(self.ls, doc_uri, code)
      mock_doc = MagicMock()
      mock_doc.uri = doc_uri
      mock_doc.source = code
      self.ls.workspace.get_text_document.return_value = mock_doc

      # Hover on set_speed declaration (line 7, character 7)
      res_hover = hover(self.ls, HoverParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=7, character=7)
      ))
      self.assertIsNotNone(res_hover)
      self.assertIn("multiplier: float = 1.5", res_hover.contents.value)
      self.assertIn('name: String = "hero"', res_hover.contents.value)

      # Hover on test_defaults declaration (line 0, character 7)
      res_defaults = hover(self.ls, HoverParams(
          text_document=TextDocumentIdentifier(uri=doc_uri),
          position=Position(line=0, character=7)
      ))
      self.assertIsNotNone(res_defaults)
      self.assertIn("a: int = 1 + 2", res_defaults.contents.value)
      self.assertIn("b: bool = true", res_defaults.contents.value)
      self.assertIn('c: String = "default"', res_defaults.contents.value)
      self.assertIn("d: float = -5.0", res_defaults.contents.value)

  def test_format_ast_expr(self):
    """Tests _format_ast_expr helper on various AST node types."""
    from sapphire.lsp.hover_provider import format_ast_expr as _format_ast_expr
    from sapphire.parser.ast import (
      ArgumentNode,
      BasicTypeNode,
      CallNode,
      IdentifierNode,
      LiteralNode,
      MemberAccessNode,
    )

    self.assertEqual(_format_ast_expr(None), "")
    self.assertEqual(_format_ast_expr(LiteralNode(None, "none")), "none")
    self.assertEqual(_format_ast_expr(LiteralNode(False, "bool")), "false")
    self.assertEqual(_format_ast_expr(IdentifierNode("my_var")), "my_var")

    opt_mem = MemberAccessNode(IdentifierNode("obj"), "field", True)
    self.assertEqual(_format_ast_expr(opt_mem), "obj?.field")

    call_node = CallNode(IdentifierNode("my_func"), [ArgumentNode("val", LiteralNode(123, "int"))])
    self.assertEqual(_format_ast_expr(call_node), "my_func(val = 123)")

    self.assertEqual(_format_ast_expr(BasicTypeNode("int")), "int")
    self.assertEqual(_format_ast_expr("raw_fallback"), "raw_fallback")


  def test_hover_nested_member_access_and_generics(self):
    """Verifies that hover works for nested member accesses and across generic monomorphized functions."""
    import os
    import tempfile

    from lsprotocol.types import HoverParams, Position, TextDocumentIdentifier
    from pygls.uris import from_fs_path

    from sapphire.lsp.server import hover, validate_source

    with tempfile.TemporaryDirectory() as temp_dir:
      self.ls.workspace.root_uri = from_fs_path(temp_dir)

      # 1. Create a module with struct/trait hierarchy
      mod_file = os.path.join(temp_dir, "graphics.sp")
      mod_code = """export { Graphics }
trait Graphics {
  func draw(x: float, y: float);
}
"""
      with open(mod_file, "w", encoding="utf-8") as f:
        f.write(mod_code)

      engine_file = os.path.join(temp_dir, "engine.sp")
      engine_code = """import graphics;
export { Engine, love }
struct Engine {
  var gfx: graphics.Graphics;
}
@extern
var love: Engine;
"""
      with open(engine_file, "w", encoding="utf-8") as f:
        f.write(engine_code)

      main_file = os.path.join(temp_dir, "main.sp")
      main_code = """import engine;
import std.math;

let love = engine.love;

func run_draw(x: float) {
  let floored = math.floor(x) as float;
  love.gfx.draw(floored, 0.0);
}
"""
      with open(main_file, "w", encoding="utf-8") as f:
        f.write(main_code)

      main_uri = from_fs_path(main_file)
      validate_source(self.ls, main_uri, main_code)

      # Hover on 'draw' in 'love.gfx.draw(floored, 0.0);' (line 7, character 11)
      res_draw = hover(self.ls, HoverParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=7, character=11)
      ))
      self.assertIsNotNone(res_draw)
      self.assertIn("(method)", res_draw.contents.value)
      self.assertIn("draw", res_draw.contents.value)
      self.assertIn("x: float", res_draw.contents.value)

      # Hover on 'floor' in 'math.floor(x)' (line 6, character 21)
      res_floor = hover(self.ls, HoverParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=6, character=21)
      ))
      self.assertIsNotNone(res_floor)
      self.assertIn("(function)", res_floor.contents.value)
      self.assertIn("floor", res_floor.contents.value)

  def test_diagnostics_for_default_parameter_ordering(self):
    from sapphire.lsp.server import validate_source
    doc_uri = "file:///graphics_test.sp"
    doc_text = """
    trait Graphics {
      func drawImage(image: int, quad: int = 0, x: float, y: float);
    }
    """
    validate_source(self.ls, doc_uri, doc_text)
    self.ls.text_document_publish_diagnostics.assert_called()
    call_args = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(call_args.uri, doc_uri)
    self.assertTrue(len(call_args.diagnostics) >= 1)
    diag_messages = [d.message for d in call_args.diagnostics]
    self.assertTrue(any("cannot follow a parameter with a default value" in msg for msg in diag_messages))

  def test_lsp_hover_enum_member_and_symbol_category(self):
    import os
    import tempfile

    from lsprotocol.types import HoverParams, Position, TextDocumentIdentifier
    from pygls.uris import from_fs_path

    from sapphire.lsp.server import _resolve_module_path, hover, validate_source

    with tempfile.TemporaryDirectory() as tmp_dir:
      self.ls.workspace.root_uri = from_fs_path(tmp_dir)
      mod_file = os.path.join(tmp_dir, "my_mod.sp")
      with open(mod_file, "w", encoding="utf-8") as f:
        f.write("export { GLOBAL_VAL }\nvar GLOBAL_VAL: int = 42;\n")

      main_file = os.path.join(tmp_dir, "main.sp")
      main_code = (
          "import my_mod;\n"
          "enum Color { Red, Blue }\n"
          "func my_helper() {}\n"
          "func main() {\n"
          "  let c = Color.Red;\n"
          "  let v = my_mod.GLOBAL_VAL;\n"
          "  let fn = my_helper;\n"
          "}\n"
      )
      with open(main_file, "w", encoding="utf-8") as f:
        f.write(main_code)

      main_uri = from_fs_path(main_file)
      resolved = _resolve_module_path(main_uri, "my_mod", tmp_dir)
      self.assertEqual(resolved, os.path.realpath(mod_file))

      validate_source(self.ls, main_uri, main_code)

      # Hover on 'Red' in 'Color.Red' (line 4, col 17)
      res_enum_mem = hover(self.ls, HoverParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=4, character=17)
      ))
      self.assertIsNotNone(res_enum_mem)
      self.assertIn("enum member", res_enum_mem.contents.value)

      # Hover on 'GLOBAL_VAL' in 'my_mod.GLOBAL_VAL' (line 5, col 18)
      res_mod_var = hover(self.ls, HoverParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=5, character=18)
      ))
      self.assertIsNotNone(res_mod_var)
      self.assertIn("variable", res_mod_var.contents.value)

      # Hover on 'my_helper' symbol identifier on RHS (line 6, col 14)
      res_fn_sym = hover(self.ls, HoverParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=6, character=14)
      ))
      self.assertIsNotNone(res_fn_sym)
      self.assertIn("function", res_fn_sym.contents.value)

      # 2. Test fallback workspace module resolution (line 144 in server.py)
      pkg_dir = os.path.join(tmp_dir, "pkg")
      os.makedirs(pkg_dir, exist_ok=True)
      pkg_mod_file = os.path.join(pkg_dir, "mod.sp")
      with open(pkg_mod_file, "w", encoding="utf-8") as f:
        f.write("let PKG_VAL = 1;\n")
      # Resolve 'pkg' where only 'pkg/mod.sp' exists
      resolved_mod = _resolve_module_path(main_uri, "pkg", tmp_dir)
      self.assertEqual(resolved_mod, os.path.realpath(pkg_mod_file))

      # 3. Test symbol category fallback for FunctionType (lines 586-587 in server.py)
      from sapphire.parser.ast import IdentifierNode
      from sapphire.semantics.symbol_table import FunctionType, PrimitiveType
      mock_fn_node = IdentifierNode("unregistered_fn")
      mock_fn_node.start_line = 6
      mock_fn_node.start_column = 0
      mock_fn_node.end_line = 6
      mock_fn_node.end_column = 20
      mock_fn_node.length = 15
      self.ls.ast_cache[main_uri] = mock_fn_node
      self.ls.node_types_cache[main_uri] = {mock_fn_node: FunctionType([], PrimitiveType("int"))}
      res_fallback_sym = hover(self.ls, HoverParams(
          text_document=TextDocumentIdentifier(uri=main_uri),
          position=Position(line=5, character=3)
      ))
      self.assertIsNotNone(res_fallback_sym)
      self.assertIn("function", res_fallback_sym.contents.value)

  def test_document_symbol_feature(self):
    doc_uri = "file:///outline_test.sp"
    doc_text = """
    struct Player {
      var hp: int;
    }
    func greet(): void {}
    """
    # 1. Test when uri is not in ast_cache but workspace provides doc
    mock_doc = MagicMock()
    mock_doc.source = doc_text
    self.ls.workspace.get_text_document = MagicMock(return_value=mock_doc)

    params = DocumentSymbolParams(text_document=TextDocumentIdentifier(uri=doc_uri))
    symbols = document_symbol(self.ls, params)
    self.assertEqual(len(symbols), 2)
    self.assertEqual(symbols[0].name, "Player")
    self.assertEqual(symbols[1].name, "greet")

    # 2. Test when uri is already in ast_cache
    symbols_cached = document_symbol(self.ls, params)
    self.assertEqual(len(symbols_cached), 2)

    # 3. Test when workspace doc has no source or ast is missing/invalid
    invalid_uri = "file:///empty.sp"
    self.ls.workspace.get_text_document = MagicMock(return_value=None)
    invalid_params = DocumentSymbolParams(text_document=TextDocumentIdentifier(uri=invalid_uri))
    self.assertEqual(document_symbol(self.ls, invalid_params), [])

    # 4. Test when ast_cache has a non-ProgramNode object
    self.ls.ast_cache[invalid_uri] = "not a ProgramNode"
    self.assertEqual(document_symbol(self.ls, invalid_params), [])

  def test_incremental_module_caching_and_invalidation(self):
    """Verifies DeclarationPass and LSP server cache imported modules and invalidate on file change."""
    import os
    import tempfile

    from pygls.uris import from_fs_path

    from sapphire.semantics.declaration_pass import DeclarationPass

    DeclarationPass.clear_cache()
    with tempfile.TemporaryDirectory() as tmp_dir:
      self.ls.workspace.root_uri = from_fs_path(tmp_dir)
      mod_file = os.path.join(tmp_dir, "cached_mod.sp")
      with open(mod_file, "w", encoding="utf-8") as f:
        f.write("export { get_val }\nfunc get_val(): int { return 10; }\n")

      main_file = os.path.join(tmp_dir, "main.sp")
      main_code = "import cached_mod;\nfunc main() { let x: int = cached_mod.get_val(); print(f\"{x}\"); }\n"
      with open(main_file, "w", encoding="utf-8") as f:
        f.write(main_code)

      main_uri = from_fs_path(main_file)
      real_mod = os.path.realpath(mod_file)
      mod_uri = from_fs_path(real_mod)

      # First validation populates both DeclarationPass._module_cache and ls.mtime_cache
      validate_source(self.ls, main_uri, main_code)
      self.assertIn(real_mod, DeclarationPass._module_cache)
      self.assertIn(mod_uri, self.ls.mtime_cache)
      call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
      self.assertEqual(call_arg.diagnostics, [])

      # Second validation hits cache without error
      self.ls.text_document_publish_diagnostics.reset_mock()
      validate_source(self.ls, main_uri, main_code)
      call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
      self.assertEqual(call_arg.diagnostics, [])

      # Modify imported module on disk (change return type to String and file size)
      with open(mod_file, "w", encoding="utf-8") as f:
        f.write('export { get_val }\nfunc get_val(): String { return "updated_value"; }\n')

      # Re-validate main.sp: cache should invalidate due to changed mtime/size and report type mismatch
      self.ls.text_document_publish_diagnostics.reset_mock()
      validate_source(self.ls, main_uri, main_code)
      call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
      self.assertTrue(len(call_arg.diagnostics) > 0)
      self.assertIn("Cannot assign expression of type 'String' to variable 'x' of type 'int'", call_arg.diagnostics[0].message)

  def test_lsp_publishes_semantic_warnings(self):
    from lsprotocol.types import DiagnosticSeverity

    from sapphire.lsp.semantic_tokens import SemanticTokensTypeChecker

    code = "func main() {}\n"
    doc_uri = "file:///tmp/warn_test.sp"

    orig_check = SemanticTokensTypeChecker.check

    def check_with_warning(checker_self, program):
      orig_check(checker_self, program)
      checker_self.warning("Sample semantic warning", node=program.declarations[0])

    with patch.object(SemanticTokensTypeChecker, "check", check_with_warning):
      self.ls.text_document_publish_diagnostics.reset_mock()
      validate_source(self.ls, doc_uri, code)
      call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
      self.assertEqual(len(call_arg.diagnostics), 1)
      self.assertEqual(call_arg.diagnostics[0].severity, DiagnosticSeverity.Warning)
      self.assertEqual(call_arg.diagnostics[0].message, "Sample semantic warning")

  def test_lsp_publishes_unused_import_and_variable_with_unnecessary_tag(self):
    from lsprotocol.types import DiagnosticSeverity, DiagnosticTag

    code = (
      "import std.math;\n"
      "func main() {\n"
      '  /* 🚀 */ let unused_x = 1;\n'
      "}\n"
    )
    doc_uri = "file:///tmp/unused_lsp_test.sp"
    self.ls.text_document_publish_diagnostics.reset_mock()
    validate_source(self.ls, doc_uri, code)
    call_arg = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(len(call_arg.diagnostics), 2)

    imp_diag, var_diag = call_arg.diagnostics
    self.assertEqual(imp_diag.severity, DiagnosticSeverity.Warning)
    self.assertEqual(imp_diag.code, "W_UNUSED_IMPORT")
    self.assertEqual(imp_diag.tags, [DiagnosticTag.Unnecessary])
    self.assertEqual(imp_diag.range.start.line, 0)

    self.assertEqual(var_diag.severity, DiagnosticSeverity.Warning)
    self.assertEqual(var_diag.code, "W_UNUSED_VARIABLE")
    self.assertEqual(var_diag.tags, [DiagnosticTag.Unnecessary])
    self.assertEqual(var_diag.range.start.line, 2)
    # UTF-16 column after surrogate-pair emoji `🚀` (2 UTF-16 code units).
    line2 = code.splitlines()[2]
    expected_u16 = (
      len(line2[: line2.index("unused_x")].encode("utf-16-le")) // 2
    )
    self.assertEqual(var_diag.range.start.character, expected_u16)
    self.assertEqual(
      var_diag.range.end.character, expected_u16 + len("unused_x")
    )

  def test_create_server_returns_isolated_instances(self):
    from sapphire.lsp.server import create_server
    from testing.test_utils import FakeWorkspace

    ws = FakeWorkspace({"file:///a.sp": "let x: int = 1;\n"})
    s1 = create_server(workspace=ws)
    s2 = create_server()
    self.assertIsNot(s1, s2)
    self.assertIs(s1.workspace, ws)
    self.assertEqual(
        s1.workspace.get_text_document("file:///a.sp").source,
        "let x: int = 1;\n",
    )

  def test_semantic_tokens_full_missing_uri_returns_empty(self):
    self.ls.workspace.get_text_document.side_effect = FileNotFoundError(
      "missing"
    )
    res = semantic_tokens_full(
      self.ls,
      SemanticTokensParams(
        text_document=TextDocumentIdentifier(uri="file:///missing_12345.sp")
      ),
    )
    self.assertEqual(res.data, [])

  def test_selective_dependent_revalidation_skips_unrelated_open_tabs(self):
    import tempfile
    from pathlib import Path

    from sapphire.lsp.server import _revalidate_open_dependents
    from testing.test_utils import FakeWorkspace

    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      dep_path = root / "dep.sp"
      caller_path = root / "caller.sp"
      unrelated_path = root / "unrelated.sp"

      dep_src = "export { val }\nlet val: int = 1;\n"
      caller_src = "import dep;\nfunc f(): int { return dep.val; }\n"
      unrelated_src = "func g(): int { return 42; }\n"

      dep_path.write_text(dep_src, encoding="utf-8")
      caller_path.write_text(caller_src, encoding="utf-8")
      unrelated_path.write_text(unrelated_src, encoding="utf-8")

      dep_uri = dep_path.as_uri()
      caller_uri = caller_path.as_uri()
      unrelated_uri = unrelated_path.as_uri()

      ws = FakeWorkspace(
        {dep_uri: dep_src, caller_uri: caller_src, unrelated_uri: unrelated_src}
      )
      ls = SapphireLanguageServer("test-lsp", "0.1.0", workspace=ws, debounce_ms=0)
      ls.text_document_publish_diagnostics = MagicMock()

      # Index all three open buffers.
      validate_source(ls, dep_uri, dep_src)
      validate_source(ls, caller_uri, caller_src)
      validate_source(ls, unrelated_uri, unrelated_src)
      ls.text_document_publish_diagnostics.reset_mock()

      # Changing dep.sp must revalidate caller.sp but NOT unrelated.sp.
      _revalidate_open_dependents(ls, [dep_uri])
      published_uris = [
        call[0][0].uri
        for call in ls.text_document_publish_diagnostics.call_args_list
      ]
      self.assertEqual(published_uris, [caller_uri])

      # Changing unrelated.sp must revalidate neither dep.sp nor caller.sp.
      ls.text_document_publish_diagnostics.reset_mock()
      _revalidate_open_dependents(ls, [unrelated_uri])
      ls.text_document_publish_diagnostics.assert_not_called()

  def test_debounced_did_change_coalesces_bursts_and_save_or_close_cancels(self):
    import asyncio
    import tempfile
    from pathlib import Path

    from sapphire.lsp.server import did_close
    from testing.test_utils import FakeWorkspace

    async def _exercise():
      with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dep_path = root / "dep.sp"
        caller_path = root / "caller.sp"
        dep_uri = dep_path.as_uri()
        caller_uri = caller_path.as_uri()

        dep_v1 = "export { n }\nlet n: int = 1;\n"
        caller_src = "import dep;\nfunc f(): int { return dep.n; }\n"
        dep_path.write_text(dep_v1, encoding="utf-8")
        caller_path.write_text(caller_src, encoding="utf-8")

        ws = FakeWorkspace({dep_uri: dep_v1, caller_uri: caller_src})
        ls = SapphireLanguageServer(
          "test-lsp",
          "0.1.0",
          workspace=ws,
          debounce_ms=25.0,
          dependent_debounce_ms=60.0,
        )
        ls.text_document_publish_diagnostics = MagicMock()

        validate_source(ls, dep_uri, dep_v1)
        validate_source(ls, caller_uri, caller_src)
        ls.text_document_publish_diagnostics.reset_mock()

        params = MagicMock()
        params.text_document.uri = dep_uri

        # Rapid burst of 5 did_change calls must coalesce into 1 dep validation
        # and 1 caller dependent validation.
        for i in range(5):
          ws.text_documents[dep_uri].source = f"export {{ n }}\nlet n: int = {i + 2};\n"
          did_change(ls, params)

        self.assertEqual(ls.text_document_publish_diagnostics.call_count, 0)
        await asyncio.sleep(0.04)
        # dep.sp validated once; caller.sp still waiting on dependent debounce.
        uris_mid = [
          call[0][0].uri
          for call in ls.text_document_publish_diagnostics.call_args_list
        ]
        self.assertEqual(uris_mid, [dep_uri])

        await asyncio.sleep(0.05)
        uris_after = [
          call[0][0].uri
          for call in ls.text_document_publish_diagnostics.call_args_list
        ]
        self.assertEqual(uris_after, [dep_uri, caller_uri])

        # did_save cancels a pending debounce timer and validates immediately.
        ls.text_document_publish_diagnostics.reset_mock()
        ws.text_documents[dep_uri].source = "export { n }\nlet n: int = 99;\n"
        did_change(ls, params)
        self.assertEqual(ls.text_document_publish_diagnostics.call_count, 0)
        did_save(ls, params)
        uris_save = [
          call[0][0].uri
          for call in ls.text_document_publish_diagnostics.call_args_list
        ]
        self.assertEqual(uris_save, [dep_uri, caller_uri])

        # Wait past debounce window to ensure cancelled timer does not double-fire.
        await asyncio.sleep(0.05)
        self.assertEqual(ls.text_document_publish_diagnostics.call_count, 2)

        # did_close cancels a pending debounce timer and emits only empty diags.
        ls.text_document_publish_diagnostics.reset_mock()
        did_change(ls, params)
        del ws.text_documents[dep_uri]
        did_close(ls, params)
        await asyncio.sleep(0.05)
        self.assertEqual(ls.text_document_publish_diagnostics.call_count, 1)
        self.assertEqual(
          ls.text_document_publish_diagnostics.call_args[0][0].diagnostics, []
        )
        ls.cancel_all_pending_timers()

    asyncio.run(_exercise())

  def test_validate_source_syntax_error_fast_path_publishes_early_and_skips_reencode(
    self,
  ):
    from sapphire.lsp.semantic_tokens import SemanticTokensTypeChecker

    doc_uri = "file:///fast_path_syntax.sp"
    valid_src = "struct Counter { var value: int; }\nfunc f(): int { return 1; }\n"
    broken_src = (
      "struct Counter { var value: int; }\n"
      "struct NewlyTyped { var n: int; }\n"
      "func f(): int { let x = ; }\n"
    )

    validate_source(self.ls, doc_uri, valid_src)
    cached_tokens = list(self.ls.tokens_cache[doc_uri])
    self.ls.text_document_publish_diagnostics.reset_mock()

    events: list[str] = []
    orig_check = SemanticTokensTypeChecker.check

    def _record_publish(params):
      events.append("publish")

    def _record_check(checker_self, ast):
      events.append("check")
      return orig_check(checker_self, ast)

    self.ls.text_document_publish_diagnostics.side_effect = _record_publish
    with (
      patch.object(SemanticTokensTypeChecker, "check", autospec=True, side_effect=_record_check),
      patch(
        "sapphire.lsp.server.encode_semantic_tokens",
        side_effect=AssertionError("should not re-encode cached tokens"),
      ),
    ):
      validate_source(self.ls, doc_uri, broken_src)

    # Syntax diagnostics must be published BEFORE partial semantic recovery.
    self.assertEqual(events, ["publish", "check"])
    self.ls.text_document_publish_diagnostics.assert_called_once()
    pub = self.ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertGreater(len(pub.diagnostics), 0)
    self.assertEqual(pub.diagnostics[0].source, "sapphire-parser")
    self.assertTrue(self.ls.store.has_syntax_errors(doc_uri))
    self.assertEqual(self.ls.tokens_cache[doc_uri], cached_tokens)
    # New declarations in the broken buffer are still indexed for completion/hints.
    self.assertIsNotNone(
      self.ls.symbol_table_cache[doc_uri].lookup_type("NewlyTyped")
    )

    # Fixing the syntax error clears the flag and refreshes diagnostics.
    self.ls.text_document_publish_diagnostics.reset_mock()
    self.ls.text_document_publish_diagnostics.side_effect = None
    validate_source(self.ls, doc_uri, valid_src)
    self.assertFalse(self.ls.store.has_syntax_errors(doc_uri))
    self.assertEqual(
      self.ls.text_document_publish_diagnostics.call_args[0][0].diagnostics, []
    )

  def test_preload_module_dependencies_reuses_imported_sessions(self):
    import tempfile
    from pathlib import Path

    from testing.test_utils import FakeWorkspace

    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      dep_path = root / "helper.sp"
      main_path = root / "main.sp"
      dep_src = "export { get_num }\nfunc get_num(): int { return 5; }\n"
      main_src = "import helper;\nfunc run(): int { return helper.get_num(); }\n"
      dep_path.write_text(dep_src, encoding="utf-8")
      main_path.write_text(main_src, encoding="utf-8")

      main_uri = main_path.as_uri()
      dep_uri = dep_path.as_uri()
      ws = FakeWorkspace({main_uri: main_src})
      ls = SapphireLanguageServer("test-lsp", "0.1.0", workspace=ws, debounce_ms=0)
      ls.text_document_publish_diagnostics = MagicMock()

      # On cold open, `_preload_module_dependencies` should reuse the session
      # already checked by `ImportLoaderMixin` without re-parsing `helper.sp`
      # via `sapphire.lsp.server.parse_source`.
      from sapphire.parser.parse_utils import parse_source as real_parse_source

      with patch(
        "sapphire.lsp.server.parse_source", side_effect=real_parse_source
      ) as mock_server_parse:
        validate_source(ls, main_uri, main_src)
        self.assertEqual(mock_server_parse.call_count, 1)
      self.assertIn(dep_uri, ls.ast_cache)
      self.assertIn(dep_uri, ls.symbol_table_cache)

  def test_ast_builder_syntax_error_and_debounce_edge_guards(self):
    from sapphire.lsp.server import (
      _run_debounced_validation,
      _schedule_dependent_revalidation,
      did_change_watched_files,
    )
    from testing.test_utils import FakeWorkspace

    # 1. F-string empty interpolation raises SapphireSyntaxError inside
    # ASTBuilder (exercising `_syntax_error_to_diagnostic` and late publish).
    uri = "file:///fstring_err.sp"
    self.ls.text_document_publish_diagnostics.reset_mock()
    validate_source(self.ls, uri, 'func f() { let s = f"bad {}"; }\n')
    self.ls.text_document_publish_diagnostics.assert_called_once()
    diag = self.ls.text_document_publish_diagnostics.call_args[0][0].diagnostics[0]
    self.assertEqual(diag.code, "E_SYNTAX")
    self.assertEqual(diag.source, "sapphire-parser")

    # 2. Debounce helper edge guards: empty uris, zero remaining delay, stale
    # generation, closed document, missing document, active timer cancel, and
    # did_change_watched_files flush.
    ws = FakeWorkspace({uri: "func ok() {}\n"})
    ls = SapphireLanguageServer(
      "test-lsp",
      "0.1.0",
      workspace=ws,
      debounce_ms=50.0,
      dependent_debounce_ms=50.0,
    )
    ls.text_document_publish_diagnostics = MagicMock()
    _schedule_dependent_revalidation(ls, [""])
    _schedule_dependent_revalidation(ls, [uri])

    # Stale generation no-op
    gen = ls.bump_generation(uri)
    _run_debounced_validation(ls, uri, gen - 1)
    ls.text_document_publish_diagnostics.assert_not_called()

    # Closed document no-op
    _run_debounced_validation(ls, "file:///closed.sp", 0)
    ls.text_document_publish_diagnostics.assert_not_called()

    # Missing document KeyError handled gracefully
    bad_ws = MagicMock()
    bad_ws.text_documents = {uri: MagicMock(uri=uri, source="")}
    bad_ws.get_text_document.side_effect = KeyError(uri)
    ls_err = SapphireLanguageServer("test-lsp", "0.1.0", workspace=bad_ws)
    ls_err.text_document_publish_diagnostics = MagicMock()
    _run_debounced_validation(ls_err, uri, 0)
    ls_err.text_document_publish_diagnostics.assert_not_called()

    # cancel_all_pending_timers cancels active handles cleanly
    fake_handle = MagicMock()
    ls._pending_validation_timers[uri] = fake_handle
    ls.cancel_all_pending_timers()
    fake_handle.cancel.assert_called_once()

    # did_change_watched_files flushes pending dependents
    change = MagicMock()
    change.uri = "file:///dep.sp"
    watched_params = MagicMock()
    watched_params.changes = [change]
    did_change_watched_files(ls, watched_params)


if __name__ == "__main__":
  unittest.main()
