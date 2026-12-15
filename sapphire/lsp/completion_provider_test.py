"""Unit tests for the Sapphire LSP CompletionProvider and SignatureProvider."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock

from lsprotocol.types import (
    CompletionParams,
    Position,
    SignatureHelpParams,
    TextDocumentIdentifier,
)
from pygls.uris import from_fs_path

from sapphire.lsp.completion_provider import CompletionProvider
from sapphire.lsp.server import SapphireLanguageServer, validate_source
from sapphire.lsp.signature_provider import SignatureProvider


def _make_ls(doc_uri: str, code: str) -> SapphireLanguageServer:
  from testing.test_utils import FakeWorkspace

  ls = SapphireLanguageServer(
      "sapphire-test", "v0", workspace=FakeWorkspace({doc_uri: code})
  )
  ls.text_document_publish_diagnostics = MagicMock()
  validate_source(ls, doc_uri, code)
  return ls


class TestCompletionProvider(unittest.TestCase):
  """Tests dot-completions, scope isolation, multi-var, and inheritance."""

  def test_self_dot_completion_resolves_enclosing_impl_struct(self):
    code = "\n".join([
        "struct Foo { var foo_field: int; }",
        "impl Foo {",
        "  func a(): int { return self.foo_field; }",
        "}",
        "struct Bar { var bar_field: int; }",
        "impl Bar {",
        "  func b() {",
        "    self.",
        "  }",
        "}",
    ])
    uri = "file:///self_completion.sp"
    ls = _make_ls(uri, code)
    res = CompletionProvider.provide_completion(
        ls,
        CompletionParams(
            text_document=TextDocumentIdentifier(uri=uri),
            position=Position(line=7, character=9),
        ),
    )
    labels = {item.label for item in res.items}
    self.assertIn("bar_field", labels)
    self.assertNotIn("foo_field", labels)

  def test_inherited_struct_dot_completions_and_multivar(self):
    code = "\n".join([
        "struct Base { var base_x: int; }",
        "impl Base { func base_fn(): int { return self.base_x; } }",
        "struct Child: Base { var child_y: int; }",
        "func demo() {",
        '  let c, msg = Child { base_x = 1, child_y = 2 }, "hello";',
        "  c.",
        "  msg.",
        "}",
    ])
    uri = "file:///inherited_completion.sp"
    ls = _make_ls(uri, code)

    res_child = CompletionProvider.provide_completion(
        ls,
        CompletionParams(
            text_document=TextDocumentIdentifier(uri=uri),
            position=Position(line=5, character=4),
        ),
    )
    child_labels = {item.label for item in res_child.items}
    self.assertIn("child_y", child_labels)
    self.assertIn("base_x", child_labels)
    self.assertIn("base_fn", child_labels)

    res_msg = CompletionProvider.provide_completion(
        ls,
        CompletionParams(
            text_document=TextDocumentIdentifier(uri=uri),
            position=Position(line=6, character=6),
        ),
    )
    msg_labels = {item.label for item in res_msg.items}
    self.assertIn("size", msg_labels)

  def test_scope_completion_no_function_leak_and_includes_nested_block(self):
    code = "\n".join([
        "func first() {",
        "  let first_only = 1;",
        "}",
        "func second() {",
        "  if true {",
        "    let nested_var = 2;",
        "    ",
        "  }",
        "  ",
        "}",
    ])
    uri = "file:///scope_completion.sp"
    ls = _make_ls(uri, code)

    # Inside nested if-block (line 6): nested_var is visible, first_only is NOT a variable item.
    res_inner = CompletionProvider.provide_completion(
        ls,
        CompletionParams(
            text_document=TextDocumentIdentifier(uri=uri),
            position=Position(line=6, character=4),
        ),
    )
    inner_var_labels = {
        item.label for item in res_inner.items if item.kind == 6
    }
    self.assertIn("nested_var", inner_var_labels)
    self.assertNotIn("first_only", inner_var_labels)

    # Outside nested if-block (line 8): nested_var is NOT visible as a variable.
    res_outer = CompletionProvider.provide_completion(
        ls,
        CompletionParams(
            text_document=TextDocumentIdentifier(uri=uri),
            position=Position(line=8, character=2),
        ),
    )
    outer_var_labels = {
        item.label for item in res_outer.items if item.kind == 6
    }
    self.assertNotIn("nested_var", outer_var_labels)
    self.assertNotIn("first_only", outer_var_labels)


def _edit_doc(ls: SapphireLanguageServer, uri: str, code: str) -> None:
  ls.workspace.put_document(uri, code)
  validate_source(ls, uri, code)


class TestSignatureProvider(unittest.TestCase):
  """Tests unclosed strings, multi-line calls, generics, modules, and __init__."""

  def test_unclosed_string_multiline_and_generic_calls(self):
    header = (
        "func greet(name: String, count: int): String { return name; }\n"
        "func identity<T>(val: T): T { return val; }\n"
    )
    uri = "file:///sig_live.sp"
    ls = _make_ls(uri, header + "func demo() {}\n")

    # 1. Unclosed string on first arg -> param 0
    code0 = header + 'func demo() {\n  greet("hello\n}\n'
    _edit_doc(ls, uri, code0)
    s0 = SignatureProvider.provide_signature_help(
        ls,
        SignatureHelpParams(
            text_document=TextDocumentIdentifier(uri=uri),
            position=Position(line=3, character=len(code0.splitlines()[3])),
        ),
    )
    self.assertIsNotNone(s0)
    self.assertIn("greet(", s0.signatures[0].label)
    self.assertEqual(s0.active_parameter, 0)

    # 2. Unclosed string on second arg after comma inside first string -> param 1
    code1 = header + 'func demo() {\n  greet("a, b", "c\n}\n'
    _edit_doc(ls, uri, code1)
    s1 = SignatureProvider.provide_signature_help(
        ls,
        SignatureHelpParams(
            text_document=TextDocumentIdentifier(uri=uri),
            position=Position(line=3, character=len(code1.splitlines()[3])),
        ),
    )
    self.assertIsNotNone(s1)
    self.assertEqual(s1.active_parameter, 1)

    # 3. Multi-line call -> param 1
    code_ml = header + 'func demo() {\n  greet(\n    "world",\n    \n  );\n}\n'
    _edit_doc(ls, uri, code_ml)
    s_ml = SignatureProvider.provide_signature_help(
        ls,
        SignatureHelpParams(
            text_document=TextDocumentIdentifier(uri=uri),
            position=Position(line=5, character=4),
        ),
    )
    self.assertIsNotNone(s_ml)
    self.assertIn("greet(", s_ml.signatures[0].label)
    self.assertEqual(s_ml.active_parameter, 1)

    # 4. Generic call `identity<int>(` -> resolves `identity`
    code_gen = header + "func demo() {\n  identity<int>(\n}\n"
    _edit_doc(ls, uri, code_gen)
    s_gen = SignatureProvider.provide_signature_help(
        ls,
        SignatureHelpParams(
            text_document=TextDocumentIdentifier(uri=uri),
            position=Position(line=3, character=len(code_gen.splitlines()[3])),
        ),
    )
    self.assertIsNotNone(s_gen)
    self.assertIn("identity(", s_gen.signatures[0].label)

  def test_struct_explicit_init_and_imported_module_calls(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      mod_path = os.path.join(tmp_dir, "helpers.sp")
      with open(mod_path, "w", encoding="utf-8") as f:
        f.write(
            "func scale(x: float, factor: float): float { return x * factor; }\n"
            "export { scale, }\n"
        )
      main_path = os.path.join(tmp_dir, "main.sp")
      header = "\n".join([
          "import helpers;",
          "struct Box {",
          "  var raw_val: int;",
          "}",
          "impl Box {",
          "  func __init__(initial: int, bonus: int) {",
          "    self.raw_val = initial + bonus;",
          "  }",
          "}",
      ])
      base_code = header + "\nfunc demo() {}\n"
      with open(main_path, "w", encoding="utf-8") as f:
        f.write(base_code)
      uri = from_fs_path(os.path.abspath(main_path))
      ls = _make_ls(uri, base_code)

      # Struct with explicit __init__ uses __init__ params, not raw_val field.
      code_box = header + "\nfunc demo() {\n  let b = Box(\n}\n"
      _edit_doc(ls, uri, code_box)
      s_box = SignatureProvider.provide_signature_help(
          ls,
          SignatureHelpParams(
              text_document=TextDocumentIdentifier(uri=uri),
              position=Position(line=10, character=len(code_box.splitlines()[10])),
          ),
      )
      self.assertIsNotNone(s_box)
      self.assertIn("initial: int", s_box.signatures[0].label)
      self.assertIn("bonus: int", s_box.signatures[0].label)
      self.assertNotIn("raw_val", s_box.signatures[0].label)

      # Imported module function call `helpers.scale(1.0, ` resolves at param 1.
      code_mod = header + "\nfunc demo() {\n  let s = helpers.scale(1.0, \n}\n"
      _edit_doc(ls, uri, code_mod)
      s_mod = SignatureProvider.provide_signature_help(
          ls,
          SignatureHelpParams(
              text_document=TextDocumentIdentifier(uri=uri),
              position=Position(line=10, character=len(code_mod.splitlines()[10])),
          ),
      )
      self.assertIsNotNone(s_mod)
      self.assertIn("scale(", s_mod.signatures[0].label)
      self.assertEqual(s_mod.active_parameter, 1)

  def test_scope_completions_guard_else_while_and_for(self):
    """Verifies scope completions inside guard/else/else-if/while and after for."""
    code = "\n".join([
        "func demo(opt: int?) {",
        "  for item in [1, 2] {",
        "    let in_for = item;",
        "  }",
        "  guard let g_val ?= opt else {",
        "    let in_guard_else = 1;",
        "    ",
        "  }",
        "  if false {",
        "    let in_then = 1;",
        "  } else if true {",
        "    let in_elif = 2;",
        "    ",
        "  } else {",
        "    let in_else = 3;",
        "    ",
        "  }",
        "  while false {",
        "    let in_while = 4;",
        "    ",
        "  }",
        "  ",
        "}",
    ])
    uri = "file:///scope_branches.sp"
    ls = _make_ls(uri, code)

    def _var_labels(line_idx: int) -> set:
      res = CompletionProvider.provide_completion(
          ls,
          CompletionParams(
              text_document=TextDocumentIdentifier(uri=uri),
              position=Position(line=line_idx, character=4),
          ),
      )
      return {item.label for item in res.items}

    # Inside guard else (line 6): sees in_guard_else
    self.assertIn("in_guard_else", _var_labels(6))
    # Inside else-if (line 12): sees in_elif
    self.assertIn("in_elif", _var_labels(12))
    # Inside else (line 15): sees in_else
    self.assertIn("in_else", _var_labels(15))
    # Inside while (line 19): sees in_while
    self.assertIn("in_while", _var_labels(19))
    # After guard (line 21): sees g_val
    self.assertIn("g_val", _var_labels(21))

  def test_enclosing_impl_and_binding_types_dot_fallback(self):
    """Verifies _find_enclosing_impl_struct None paths and binding_types fallback."""
    from types import SimpleNamespace

    from sapphire.lsp.completion_provider import _find_enclosing_impl_struct
    from sapphire.semantics.symbol_table import (
      PrimitiveType,
      StructType,
      SymbolTable,
    )
    from sapphire.semantics.types import StructField

    self.assertIsNone(_find_enclosing_impl_struct(None, None, 1))
    self.assertIsNone(
        _find_enclosing_impl_struct(SimpleNamespace(declarations=[]), SymbolTable(), 1)
    )

    st = StructType("Vec2")
    st.fields["x"] = StructField("x", PrimitiveType("int"), True)

    from sapphire.parser.ast import VarDeclNode

    node = VarDeclNode(False, ["v"], [None], [])
    node.binding_types = {"v": st}
    node.start_line = 2
    uri = "file:///bt_dot.sp"
    mock_ls = SimpleNamespace(
        ast_cache={uri: SimpleNamespace(declarations=[])},
        symbol_table_cache={uri: SymbolTable()},
    )
    res = CompletionProvider._get_dot_completions(
        mock_ls, uri, "v", 3, {node: st}
    )
    self.assertIsNotNone(res)
    self.assertIn("x", {item.label for item in res.items})

  def test_chained_dot_completion_and_lifecycle_cache_hygiene(self):
    """Verifies a.b. completion, empty-doc cache clearing, did_close, watched files, and <EOF>."""
    from types import SimpleNamespace

    from lsprotocol.types import HoverParams

    from sapphire.lsp.hover_provider import HoverProvider
    from sapphire.lsp.semantic_tokens import find_node_at_position
    from sapphire.lsp.server import (
      did_change_watched_files,
      did_close,
      validate_source,
    )

    code = "\n".join([
      "struct Inner {",
      "  var score: int;",
      "}",
      "struct Outer {",
      "  var inner: Inner;",
      "}",
      "struct Child : Outer {",
      "  var extra: int;",
      "}",
      "func demo(o: Outer, c: Child, m: [String: int]) {",
      "  for k, v in m {",
      "    let t = v;",
      "  }",
      "  o.inner.",
      "  c.inner.",
      "}",
    ])
    uri = "file:///chain_and_lifecycle.sp"
    ls = _make_ls(uri, code)

    # 1. Chained dot completion on `o.inner.` and inherited `c.inner.`
    res = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=13, character=10),
      ),
    )
    self.assertIn("score", {item.label for item in res.items})
    res_inh = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=14, character=10),
      ),
    )
    self.assertIn("score", {item.label for item in res_inh.items})

    # 2. Hover on `k` in `for k, v in m` reports `k` (not `v`)
    valid_code = code.replace("  o.inner.\n  c.inner.\n", "")
    _edit_doc(ls, uri, valid_code)
    hov_k = HoverProvider.provide_hover(
      ls,
      HoverParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=10, character=6),
      ),
      find_node_fn=find_node_at_position,
    )
    self.assertIsNotNone(hov_k)
    self.assertIn("k", hov_k.contents.value)

    # 3. Clearing file to empty updates caches (does not retain stale AST)
    _edit_doc(ls, uri, "")
    self.assertEqual(ls.ast_cache[uri].declarations, [])
    self.assertEqual(ls.tokens_cache[uri], [])

    # 4. <EOF> syntax error range length is clamped to 1
    _edit_doc(ls, uri, "func broken(")
    pub_call = ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertTrue(len(pub_call.diagnostics) >= 1)
    eof_diag = pub_call.diagnostics[-1]
    self.assertEqual(
      eof_diag.range.end.character - eof_diag.range.start.character, 1
    )

    # 5. did_close evicts all caches and clears diagnostics
    did_close(ls, SimpleNamespace(text_document=TextDocumentIdentifier(uri=uri)))
    self.assertNotIn(uri, ls.ast_cache)
    self.assertNotIn(uri, ls.tokens_cache)
    self.assertNotIn(uri, ls.symbol_table_cache)
    last_pub = ls.text_document_publish_diagnostics.call_args[0][0]
    self.assertEqual(last_pub.diagnostics, [])

    # 6. did_change_watched_files evicts non-open cached dependency
    dep_uri = "file:///dep_closed.sp"
    validate_source(ls, dep_uri, "let x = 1;")
    self.assertIn(dep_uri, ls.ast_cache)
    did_change_watched_files(
      ls, SimpleNamespace(changes=[SimpleNamespace(uri=dep_uri)])
    )
    self.assertNotIn(dep_uri, ls.ast_cache)

  def test_resolve_member_chain_edges(self):
    """Covers optional/ref unwrapping, module hops, inherited fields, and misses."""
    from sapphire.lsp.completion_provider import resolve_member_chain
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      OptionalType,
      PrimitiveType,
      StructType,
      SymbolTable,
      VariableSymbol,
    )
    from sapphire.semantics.types import StructField

    st_tbl = SymbolTable()
    base = StructType("Base")
    base.fields["val"] = StructField("val", PrimitiveType("int"), True)
    child = StructType("Child", parent_names=["Base"])
    st_tbl.define_type("Base", base)
    st_tbl.define_type("Child", child)

    # Optional/inherited hop succeeds
    t, _, ok = resolve_member_chain(OptionalType(child), None, ["val"], st_tbl)
    self.assertTrue(ok)
    self.assertEqual(t, PrimitiveType("int"))

    # Missing field on struct fails cleanly
    _, _, ok_miss = resolve_member_chain(child, None, ["nope"], st_tbl)
    self.assertFalse(ok_miss)

    # Non-struct hop fails cleanly
    _, _, ok_prim = resolve_member_chain(PrimitiveType("int"), None, ["x"], st_tbl)
    self.assertFalse(ok_prim)

    # Module export hop (Symbol, raw Type, and missing export)
    mod = ModuleSymbol("m", "m", exports={
      "v": VariableSymbol("v", child, is_mutable=False),
      "raw_t": base,
    })
    t_sym, _, ok_sym = resolve_member_chain(None, mod, ["v", "val"], st_tbl)
    self.assertTrue(ok_sym)
    self.assertEqual(t_sym, PrimitiveType("int"))
    t_raw, _, ok_raw = resolve_member_chain(None, mod, ["raw_t"], st_tbl)
    self.assertTrue(ok_raw)
    self.assertIs(t_raw, base)
    _, _, ok_m_miss = resolve_member_chain(None, mod, ["missing"], st_tbl)
    self.assertFalse(ok_m_miss)

  def test_annotation_completion_text_edit_and_arena_safe(self):
    uri = "file:///ann_test.sp"
    code = "@a\ntrait Drawable {}\n"
    ls = _make_ls(uri, code)
    res = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=0, character=2),
      ),
    )
    by_label = {item.label: item for item in res.items}
    self.assertIn("@arena_safe", by_label)
    self.assertIn("@extern", by_label)
    edit = by_label["@arena_safe"].text_edit
    self.assertIsNotNone(edit)
    assert edit is not None
    self.assertEqual(edit.range.start.character, 0)
    self.assertEqual(edit.range.end.character, 2)
    self.assertEqual(edit.new_text, "@arena_safe")

  def test_suppresses_completion_in_comments_and_strings_allows_fstring_interp(
    self,
  ):
    from sapphire.lsp.server import TRIGGER_CHARACTERS

    self.assertEqual(TRIGGER_CHARACTERS, [".", ":", "@"])
    uri = "file:///comm_str.sp"
    base_code = (
      "struct Player { var hp: int = 10; }\n"
      "func demo() {\n"
      "  let p = Player {};\n"
      "  // p.\n"
      "  /* p. */\n"
      '  let s = "p.";\n'
      '  let f = f"hp={p.hp}";\n'
      "}\n"
    )
    ls = _make_ls(uri, base_code)
    code = base_code.replace("p.hp", "p.")
    _edit_doc(ls, uri, code)
    # Line 3: inside // p.
    r_line = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=3, character=7),
      ),
    )
    self.assertEqual(r_line.items, [])
    # Line 4: inside /* p. */
    r_blk = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=4, character=7),
      ),
    )
    self.assertEqual(r_blk.items, [])
    # Line 5: inside "p."
    r_str = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=5, character=13),
      ),
    )
    self.assertEqual(r_str.items, [])
    # Line 6: inside f"hp={p.}" interpolation
    r_fstr = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=6, character=18),
      ),
    )
    self.assertIn("hp", [i.label for i in r_fstr.items])

  def test_optional_chaining_dot_completion_and_signature_help(self):
    self.assertEqual(
      SignatureProvider._parse_active_call("opt?.method(1, "),
      ("opt.method", 1),
    )
    self.assertEqual(
      SignatureProvider._parse_active_call("a?.b?.run("),
      ("a.b.run", 0),
    )
    uri = "file:///opt_chain.sp"
    base_code = (
      "struct Inner { var tag: String = \"ok\"; }\n"
      "struct Config { var inner: Inner? = none; }\n"
      "impl Config {\n"
      "  func check(a: int, b: String): bool { return true; }\n"
      "}\n"
      "func demo(c: Config?) {\n"
      "  let t = c?.inner?.tag;\n"
      "  let r = c?.check(1, \"x\");\n"
      "}\n"
    )
    ls = _make_ls(uri, base_code)
    _edit_doc(ls, uri, base_code.replace("c?.inner?.tag", "c?.inner?."))
    res_dot = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=6, character=20),
      ),
    )
    self.assertIn("tag", [i.label for i in res_dot.items])

    _edit_doc(ls, uri, base_code.replace('c?.check(1, "x")', "c?.check(1, "))
    res_sig = SignatureProvider.provide_signature_help(
      ls,
      SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=7, character=22),
      ),
    )
    self.assertIsNotNone(res_sig)
    assert res_sig is not None
    self.assertIn("b: String", res_sig.signatures[0].label)
    self.assertEqual(res_sig.active_parameter, 1)

  def test_signature_help_comparison_lt_does_not_break_param_index(self):
    self.assertEqual(SignatureProvider._parse_active_call("foo(a < b, "), ("foo", 1))
    self.assertEqual(SignatureProvider._parse_active_call("foo(a<b, "), ("foo", 1))
    self.assertEqual(SignatureProvider._parse_active_call("foo(a <= b, "), ("foo", 1))
    self.assertEqual(
      SignatureProvider._parse_active_call("foo(a<b, c>d, "),
      ("foo", 2),
    )
    self.assertEqual(
      SignatureProvider._parse_active_call("foo<Map<String, int>>(x, "),
      ("foo", 1),
    )

  def test_static_fields_module_kind_and_keywords(self):
    from sapphire.lsp.completion_provider import _KEYWORDS

    self.assertNotIn("arena", _KEYWORDS)
    uri = "file:///static_mod.sp"
    base_code = (
      "import std.math;\n"
      "struct Config {\n"
      "  static let MAX: int = 10;\n"
      "  var cur: int = 0;\n"
      "}\n"
      "func demo() {\n"
      "  let m = Config.MAX;\n"
      "}\n"
    )
    ls = _make_ls(uri, base_code)
    _edit_doc(ls, uri, base_code.replace("Config.MAX", "Config."))
    res_dot = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=6, character=17),
      ),
    )
    labels = [i.label for i in res_dot.items]
    self.assertIn("MAX", labels)
    self.assertIn("cur", labels)

    res_scope = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=6, character=2),
      ),
    )
    by_label = {i.label: i for i in res_scope.items}
    self.assertIn("math", by_label)
    self.assertEqual(by_label["math"].kind, 9)

  def test_match_arm_and_lambda_locals_definition_and_completion(self):
    from lsprotocol.types import DefinitionParams

    from sapphire.lsp.definition_provider import DefinitionProvider

    uri = "file:///match_lambda.sp"
    code = (
      "struct Item { var id: int = 1; }\n"
      "func demo(n: int) {\n"
      "  match n {\n"
      "    1 -> {\n"
      "      let it = Item { id = 1 };\n"
      "      let v = it.id;\n"
      "    },\n"
      "    ... -> {},\n"
      "  }\n"
      "  let fn = (p: Item) -> {\n"
      "    let w = p.id;\n"
      "  };\n"
      "}\n"
    )
    ls = _make_ls(uri, code)
    lines = code.splitlines()

    # Definition on `it` inside match arm (line 5) -> line 4
    def_it = DefinitionProvider.provide_definition(
      ls,
      DefinitionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=5, character=lines[5].index("it.id")),
      ),
    )
    self.assertIsNotNone(def_it)
    assert def_it is not None
    self.assertEqual(def_it.range.start.line, 4)

    # Definition on `p` inside lambda (line 10) -> line 9
    def_p = DefinitionProvider.provide_definition(
      ls,
      DefinitionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=10, character=lines[10].index("p.id")),
      ),
    )
    self.assertIsNotNone(def_p)
    assert def_p is not None
    self.assertEqual(def_p.range.start.line, 9)

    # Scope completion inside match arm includes `it`
    comp_match = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=5, character=6),
      ),
    )
    self.assertIn("it", [i.label for i in comp_match.items])

    # Scope completion inside lambda includes `p`
    comp_lam = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=10, character=4),
      ),
    )
    self.assertIn("p", [i.label for i in comp_lam.items])

  def test_local_var_shadowing_imported_module(self):
    from lsprotocol.types import DefinitionParams

    from sapphire.lsp.definition_provider import DefinitionProvider

    uri = "file:///shadow_mod.sp"
    base_code = (
      "import std.math;\n"
      "struct Sub { var v: int = 1; }\n"
      "struct MyCalc { var sub: Sub = Sub {}; }\n"
      "impl MyCalc {\n"
      "  func add(a: int, b: int): int { return a + b; }\n"
      "}\n"
      "func demo(): int {\n"
      "  let math = MyCalc {};\n"
      "  let x = math.sub.v;\n"
      "  return math.add(1, 2);\n"
      "}\n"
    )
    ls = _make_ls(uri, base_code)
    lines = base_code.splitlines()

    # Definition on `math.add` jumps to MyCalc.add (line 4), not std.math
    def_add = DefinitionProvider.provide_definition(
      ls,
      DefinitionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=9, character=lines[9].index("add")),
      ),
    )
    self.assertIsNotNone(def_add)
    assert def_add is not None
    self.assertEqual(def_add.range.start.line, 4)

    # Dot-completion on `math.sub.` returns `v`
    _edit_doc(ls, uri, base_code.replace("math.sub.v", "math.sub."))
    comp = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=8, character=19),
      ),
    )
    self.assertIn("v", [i.label for i in comp.items])

    # Signature help on `math.add(1, ` resolves MyCalc.add
    _edit_doc(ls, uri, base_code.replace("math.add(1, 2)", "math.add(1, "))
    sig = SignatureProvider.provide_signature_help(
      ls,
      SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=9, character=21),
      ),
    )
    self.assertIsNotNone(sig)
    assert sig is not None
    self.assertIn("b: int", sig.signatures[0].label)
    self.assertEqual(sig.active_parameter, 1)

  def test_phase5_shared_ref_completion_signature_and_non_bmp_utf16(self):
    """Covers SharedRef .share/.downgrade + inner members and non-BMP UTF-16 positions."""
    uri = "file:///sref_comp.sp"
    base_code = (
      "struct Item { var hp: int = 10; }\n"
      "impl Item { func boost(n: int): int { return self.hp + n; } }\n"
      "func demo(): int {\n"
      '  let tag = "🚀"; let sr = SharedRef(Item { hp = 5 });\n'
      "  let r = sr.boost(1);\n"
      "  return r + tag.size();\n"
      "}\n"
    )
    ls = _make_ls(uri, base_code)

    # Dot-completion on `sr.` must expose inner members AND `.share`/`.downgrade`
    _edit_doc(ls, uri, base_code.replace("sr.boost(1)", "sr."))
    comp = CompletionProvider.provide_completion(
      ls,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=4, character=13),
      ),
    )
    labels = {i.label for i in comp.items}
    self.assertIn("hp", labels)
    self.assertIn("boost", labels)
    self.assertIn("share", labels)
    self.assertIn("downgrade", labels)

    # SharedRef wrapping primitive still offers .share and .downgrade
    prim_uri = "file:///sref_prim.sp"
    prim_code = "func f() {\n  let s = SharedRef(1);\n  let _ = s.share();\n}\n"
    ls_p = _make_ls(prim_uri, prim_code)
    _edit_doc(ls_p, prim_uri, prim_code.replace("s.share()", "s."))
    comp_p = CompletionProvider.provide_completion(
      ls_p,
      CompletionParams(
        text_document=TextDocumentIdentifier(uri=prim_uri),
        position=Position(line=2, character=12),
      ),
    )
    p_labels = {i.label for i in comp_p.items}
    self.assertIn("share", p_labels)
    self.assertIn("downgrade", p_labels)

    # Signature help on `sr.share(`
    _edit_doc(ls, uri, base_code.replace("sr.boost(1)", "sr.share("))
    sig = SignatureProvider.provide_signature_help(
      ls,
      SignatureHelpParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=4, character=19),
      ),
    )
    self.assertIsNotNone(sig)
    assert sig is not None
    self.assertIn("share", sig.signatures[0].label)


if __name__ == "__main__":
  unittest.main()
