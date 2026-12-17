"""Unit tests for centralized CustomErrorListener in src/parser/error_listener.py."""

import unittest
from unittest.mock import MagicMock

from antlr4.Token import Token

from sapphire.parser.error_listener import (
  CustomErrorListener,
  format_syntax_error_message,
)


class TestErrorListener(unittest.TestCase):
  """Unit tests for ANTLR error listener and syntax error formatting."""

  def test_format_syntax_error_message_match_expression(self):
    tokens = [
      MagicMock(spec=Token, text="=", channel=0),
      MagicMock(spec=Token, text="match", channel=0),
      MagicMock(spec=Token, text="x", channel=0),
      MagicMock(spec=Token, text="{", channel=0),
      MagicMock(spec=Token, text="}", channel=0),
      MagicMock(spec=Token, text="let", channel=0, tokenIndex=5),
    ]
    mock_stream = MagicMock()
    mock_stream.get.side_effect = lambda i: tokens[i]

    mock_recognizer = MagicMock()
    mock_recognizer.getTokenStream.return_value = mock_stream

    msg = format_syntax_error_message(
      mock_recognizer, tokens[5], "mismatched input"
    )
    self.assertIn("Missing semicolon ';'", msg)

  def test_format_syntax_error_message_token_index_none(self):
    tok = MagicMock(spec=Token, text="let", channel=0, tokenIndex=None)
    mock_recognizer = MagicMock()
    mock_recognizer.getTokenStream.return_value = MagicMock()
    self.assertEqual(
      format_syntax_error_message(mock_recognizer, tok, "raw error"),
      "raw error",
    )

  def test_standalone_match_statement_followed_by_invalid_token(self):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser

    code = """
    func test(v: int) {
      match v {
        1 -> print("a"),
      }
      )
    }
    """
    listener = CustomErrorListener(
      file_path="test.sp", source_content=code, quiet=True
    )
    lexer = SapphireLexer(InputStream(code))
    lexer.removeErrorListeners()
    lexer.addErrorListener(listener)
    parser = SapphireParser(CommonTokenStream(lexer))
    parser.removeErrorListeners()
    parser.addErrorListener(listener)
    parser.program()

    self.assertGreater(listener.errors, 0)
    self.assertFalse(
      any("Missing semicolon ';'" in d.message for d in listener.diagnostics),
      f"Unexpected match semicolon hint after match statement: "
      f"{[d.message for d in listener.diagnostics]}",
    )

  def test_match_expression_missing_semicolon_real_parser(self):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser

    code = """
    func test(v: int) {
      let x = match v {
        1 -> { let a = 1; yield a; },
        ... -> 0
      }
      let y = 2;
    }
    """
    listener = CustomErrorListener(
      file_path="test.sp", source_content=code, quiet=True
    )
    lexer = SapphireLexer(InputStream(code))
    lexer.removeErrorListeners()
    lexer.addErrorListener(listener)
    parser = SapphireParser(CommonTokenStream(lexer))
    parser.removeErrorListeners()
    parser.addErrorListener(listener)
    parser.program()

    self.assertGreater(listener.errors, 0)
    self.assertTrue(
      any("Missing semicolon ';'" in d.message for d in listener.diagnostics),
      f"Expected match semicolon hint, got: "
      f"{[d.message for d in listener.diagnostics]}",
    )

  def test_missing_comma_after_match_arm_block_not_misreported(self):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser

    code = """
    func test(v: int): int {
      let x = match v {
        1 -> { let a = 1; yield a; }
        2 -> 3
      };
      return x;
    }
    """
    listener = CustomErrorListener(
      file_path="test.sp", source_content=code, quiet=True
    )
    lexer = SapphireLexer(InputStream(code))
    lexer.removeErrorListeners()
    lexer.addErrorListener(listener)
    parser = SapphireParser(CommonTokenStream(lexer))
    parser.removeErrorListeners()
    parser.addErrorListener(listener)
    parser.program()

    self.assertGreater(listener.errors, 0)
    self.assertFalse(
      any("Missing semicolon ';'" in d.message for d in listener.diagnostics),
      f"Unexpected match semicolon hint on missing arm comma: "
      f"{[d.message for d in listener.diagnostics]}",
    )

  def test_struct_initializer_missing_semicolon_after_match_not_misreported(
    self,
  ):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser

    code = """
    func test(v: int) {
      match v {
        1 -> print("a"),
        ... -> print("b")
      }
      let p = Point { x = 1 }
      let q = 2;
    }
    """
    listener = CustomErrorListener(
      file_path="test.sp", source_content=code, quiet=True
    )
    lexer = SapphireLexer(InputStream(code))
    lexer.removeErrorListeners()
    lexer.addErrorListener(listener)
    parser = SapphireParser(CommonTokenStream(lexer))
    parser.removeErrorListeners()
    parser.addErrorListener(listener)
    parser.program()

    self.assertGreater(listener.errors, 0)
    self.assertFalse(
      any("Missing semicolon ';'" in d.message for d in listener.diagnostics),
      f"Unexpected match semicolon hint on struct init: "
      f"{[d.message for d in listener.diagnostics]}",
    )

  def test_custom_error_listener_quiet_and_verbose(self):
    import io
    from contextlib import redirect_stderr

    listener = CustomErrorListener(
      file_path="sample.sp", source_content="let foo = 5;", quiet=True
    )
    mock_symbol = MagicMock(spec=Token)
    mock_symbol.text = "foo"

    listener.syntaxError(None, mock_symbol, 1, 4, "unexpected token", None)
    self.assertEqual(listener.errors, 1)
    self.assertEqual(listener.diagnostics[0].length, 3)
    self.assertIn("Syntax Error", listener.error_messages[0])

    buf = io.StringIO()
    verbose_listener = CustomErrorListener(
      file_path="sample.sp", source_content="let foo = 5;", quiet=False
    )
    with redirect_stderr(buf):
      verbose_listener.syntaxError(
        None, mock_symbol, 1, 4, "unexpected token", None
      )
    self.assertIn("Syntax Error", buf.getvalue())

  def test_eof_token_length_is_one(self):
    listener = CustomErrorListener(
      file_path="eof.sp", source_content="let x = 1", quiet=True
    )
    mock_eof = MagicMock(spec=Token)
    mock_eof.text = "<EOF>"

    listener.syntaxError(None, mock_eof, 1, 9, "missing ';'", None)
    self.assertEqual(len(listener.diagnostics), 1)
    self.assertEqual(listener.diagnostics[0].length, 1)

  def _parse_diagnostics(self, code: str):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser

    listener = CustomErrorListener(
      file_path="test.sp", source_content=code, quiet=True
    )
    lexer = SapphireLexer(InputStream(code))
    lexer.removeErrorListeners()
    lexer.addErrorListener(listener)
    parser = SapphireParser(CommonTokenStream(lexer))
    parser.removeErrorListeners()
    parser.addErrorListener(listener)
    parser.program()
    return listener.diagnostics

  def test_syntax_error_rewrites_common_learner_mistakes(self):
    # Missing semicolon anchors to end of previous line.
    d_semi = self._parse_diagnostics("func main() {\n  let x = 1\n  let y = 2;\n}\n")
    self.assertTrue(
      any(
        d.line == 2 and "Expected ';' at end of statement" in d.message
        for d in d_semi
      ),
      [f"{d.line}: {d.message}" for d in d_semi],
    )

    # Raw ANTLR expression-starter token dump rewritten cleanly.
    d_expr = self._parse_diagnostics("func main() {\n  let x = ;\n}\n")
    self.assertTrue(
      any(
        "Expected an expression after '='" in d.message
        and "'clone'" not in d.message
        for d in d_expr
      ),
      [d.message for d in d_expr],
    )

    # Cross-language keywords: fn, def, class.
    for kw, expected in (
      ("fn foo() {}", "Use 'func'"),
      ("def bar() {}", "Use 'func'"),
      ("class Point { var x: int; }", "Use 'struct'"),
    ):
      diags = self._parse_diagnostics(kw + "\n")
      self.assertTrue(
        any(expected in d.message for d in diags),
        f"{kw!r} -> {[d.message for d in diags]}",
      )

    # Arrow typo `=>` instead of `->`.
    d_arrow = self._parse_diagnostics(
      "func main() {\n  let x = match 1 { 1 => 2, ... -> 3 };\n}\n"
    )
    self.assertTrue(
      any("Use '->'" in d.message for d in d_arrow),
      [d.message for d in d_arrow],
    )

    # Missing ':' before return type.
    d_ret = self._parse_diagnostics("func foo() int {\n  return 1;\n}\n")
    self.assertTrue(
      any("Missing ':' before return type 'int'" in d.message for d in d_ret),
      [d.message for d in d_ret],
    )

  def test_pg23_no_false_positive_rewrites_and_imported_syntax_code(self):
    """PG-23: fn in exprs and spaced '= >' are not rewritten; imported AST errors carry E_SYNTAX."""
    import os
    import tempfile

    from sapphire.semantics.type_checker import SemanticError, TypeChecker
    from testing.test_utils import parse_source

    d_fn = self._parse_diagnostics("func main() { let fn = 1; let y = fn x; }\n")
    self.assertTrue(len(d_fn) > 0)
    self.assertFalse(any("Use 'func'" in d.message for d in d_fn))

    d_eq = self._parse_diagnostics("func main() { let x = > 1; }\n")
    self.assertTrue(len(d_eq) > 0)
    self.assertFalse(any("Unexpected '=>'" in d.message for d in d_eq))

    with tempfile.TemporaryDirectory() as tmpdir:
      bad_mod = os.path.join(tmpdir, "bad_mod.sp")
      with open(bad_mod, "w", encoding="utf-8") as f:
        f.write('export { S }\nlet S = f"lone }";\n')
      main_p = os.path.join(tmpdir, "main.sp")
      main_src = "import bad_mod;\nfunc main() {}\n"
      with open(main_p, "w", encoding="utf-8") as f:
        f.write(main_src)
      checker = TypeChecker(source_file_path=main_p, source_content=main_src)
      with self.assertRaises(SemanticError) as ctx:
        checker.check(parse_source(main_src))
      self.assertIn("[E_SYNTAX]", str(ctx.exception))
      self.assertTrue(any(d.code == "E_SYNTAX" for d in checker.diagnostics))

  def test_phase4_foreign_keyword_suggestions_fn_def_class(self):
    """Verifies top-level fn, def, and class trigger Sapphire keyword suggestions."""
    for src, expected in (
      ("fn greet() {}\n", "func"),
      ("def greet() {}\n", "func"),
      ("class Hero { var hp: int; }\n", "struct"),
    ):
      diags = self._parse_diagnostics(src)
      self.assertTrue(len(diags) > 0, msg=src)
      self.assertTrue(
        any(expected in d.message for d in diags),
        msg=f"{src!r} -> {[d.message for d in diags]}",
      )

  def test_audited_syntax_rewrites_const_function_switch_new_eq_and_eof(self):
    """Covers rewrites for function/const/switch/new, ===/!==, and EOF."""
    cases = [
      ("function greet() {}\n", "Use 'func'"),
      ("func main() { const x = 1; }\n", "Use 'let'"),
      ("func main() { switch 1 { case 1: break; } }\n", "Use 'match'"),
      (
        "struct P { var x: int = 0; }\nfunc main() { let p = new P(); }\n",
        "Sapphire does not use 'new'",
      ),
      ("func main() { let b = 1 === 1; }\n", "Unexpected '==='"),
      ("func main() { let b = 1 !== 1; }\n", "Unexpected '!=='"),
      ("func main() {\n  let x = 1;\n", "Unclosed '{'"),
      ("func main() {\n  print(1\n", "Unclosed '('"),
    ]
    for src, expected in cases:
      with self.subTest(src=src):
        diags = self._parse_diagnostics(src)
        self.assertTrue(len(diags) > 0, msg=src)
        self.assertTrue(
          any(expected in d.message for d in diags),
          msg=f"{src!r} -> {[d.message for d in diags]}",
        )

