"""Edge-case unit tests for LSP completion, scanner, and definition providers."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from lsprotocol.types import (
  CompletionParams,
  DefinitionParams,
  Position,
  TextDocumentIdentifier,
)

from sapphire.lsp.completion_provider import (
  CompletionProvider,
  _is_in_comment_or_string,
)
from sapphire.lsp.definition_provider import DefinitionProvider
from sapphire.lsp.server import SapphireLanguageServer, validate_source
from testing.test_utils import FakeWorkspace


def _make_ls(doc_uri: str, code: str) -> SapphireLanguageServer:
  ls = SapphireLanguageServer(
    "sapphire-test", "v0", workspace=FakeWorkspace({doc_uri: code})
  )
  ls.text_document_publish_diagnostics = MagicMock()
  validate_source(ls, doc_uri, code)
  return ls


class TestLspCommentStringScanner(unittest.TestCase):
  """Exercises _is_in_comment_or_string across escapes and nested f-strings."""

  def test_string_escapes_and_multiline_strings(self):
    src = 'let s = "hello \\"world\\"\\\nnext\nend";\nlet x = 1;\n'
    # Line numbers are 1-based; columns are 0-based.
    self.assertTrue(_is_in_comment_or_string(src, 1, 18))
    self.assertTrue(_is_in_comment_or_string(src, 2, 2))
    self.assertTrue(_is_in_comment_or_string(src, 3, 1))
    # After closing quote on line 3 and on line 4: back in code.
    self.assertFalse(_is_in_comment_or_string(src, 3, 5))
    self.assertFalse(_is_in_comment_or_string(src, 4, 4))

  def test_fstring_escapes_braces_and_nested_interpolations(self):
    src = (
      'let msg = f"val={{ok}} \\"q\\"\\\n'
      'line2 {match x { 1 -> "a", ... -> "b" }} tail\n'
      'more";\n'
      "/* block\ncomment */\nlet after = 2;\n"
    )
    # Escaped braces and escaped quote inside f-string remain in string state.
    self.assertTrue(_is_in_comment_or_string(src, 1, 17))
    self.assertTrue(_is_in_comment_or_string(src, 1, 26))
    # Inside f-string interpolation `{match x { ... }}`: in code state!
    self.assertFalse(_is_in_comment_or_string(src, 2, 13))
    # After inner `}}` closes interpolation: back inside f-string (`tail`).
    self.assertTrue(_is_in_comment_or_string(src, 2, 42))
    # Next line of f-string before closing quote.
    self.assertTrue(_is_in_comment_or_string(src, 3, 2))
    # Block comment across lines.
    self.assertTrue(_is_in_comment_or_string(src, 4, 4))
    self.assertTrue(_is_in_comment_or_string(src, 5, 3))
    # Code after block comment.
    self.assertFalse(_is_in_comment_or_string(src, 6, 4))


class TestLspDotCompletionsAndDefinitions(unittest.TestCase):
  """Exercises dot completions and nested-expression / inherited definitions."""

  def test_dot_completions_on_optional_smart_refs_and_diamond_structs(self):
    header = "\n".join(
      [
        "struct Base { static let shared_k: int = 1; var score: int; }",
        "struct Left : Base { var left_v: int; }",
        "struct Right : Base { var right_v: int; }",
        "struct Diamond : Left, Right { static let shared_k: int = 2; }",
        "impl Base { func double(): int { return self.score * 2; } }",
        "enum Color { Red = 1, Blue = 2 }",
      ]
    )

    def _dot_labels(stmt: str, col: int) -> set[str]:
      code = (
        f"{header}\n"
        "func demo(opt: Diamond?, sref: SharedRef<Diamond>, "
        "s_int: SharedRef<int>, txt: String, m: [String: int]) {\n"
        f"  {stmt}\n"
        "}\n"
      )
      uri = f"file:///dot_edge_{abs(hash(stmt))}.sp"
      ls = _make_ls(uri, code)
      res = CompletionProvider.provide_completion(
        ls,
        CompletionParams(
          text_document=TextDocumentIdentifier(uri=uri),
          position=Position(line=7, character=col),
        ),
      )
      return {item.label for item in res.items}

    opt_labels = _dot_labels("opt?.", 7)
    self.assertIn("score", opt_labels)
    self.assertIn("shared_k", opt_labels)
    self.assertIn("double", opt_labels)
    self.assertIn("share", _dot_labels("sref.", 7))
    self.assertIn("share", _dot_labels("s_int.", 8))
    self.assertIn("Red", _dot_labels("Color.", 8))
    self.assertIn("split", _dot_labels("txt.", 6))
    self.assertIn("demo", _dot_labels("m.", 4))

  def test_definition_in_match_arms_lambdas_and_grandparent_fields(self):
    code = "\n".join(
      [
        "struct Grand { var root_id: int; }",
        "struct Parent : Grand { var mid_id: int; }",
        "struct Child : Parent { var leaf_id: int; }",
        "enum Kind { First = 1, Second = 2 }",
        "trait Runner { func run(): int; }",
        "func demo(c: Child, opt: Child?, sel: int, r: Runner): int {",
        "  let g = c.root_id;",
        "  let o = opt?.root_id ?? 0;",
        "  let k = Kind.Second;",
        "  let m = r.run();",
        "  let f1 = (param_x: int) -> param_x + 1;",
        "  let f2 = (param_y: int) -> int {",
        "    let inner_v = param_y * 2;",
        "    return inner_v;",
        "  };",
        "  let mv = match sel {",
        "    1 -> (arm_p: int) -> arm_p + 2,",
        "    ... -> {",
        "      let blk_v = 10;",
        "      yield (z: int) -> blk_v + z;",
        "    },",
        "  };",
        "  return g + o + (k as int) + m + f1(1) + f2(2) + mv(3);",
        "}",
      ]
    )
    uri = "file:///def_edge.sp"
    ls = _make_ls(uri, code)

    def _def_line(line: int, col: int) -> int | None:
      res = DefinitionProvider.provide_definition(
        ls,
        DefinitionParams(
          text_document=TextDocumentIdentifier(uri=uri),
          position=Position(line=line, character=col),
        ),
      )
      if res is None:
        return None
      return res.range.start.line

    # Grandparent field via Child and Optional<Child>.
    self.assertEqual(_def_line(6, 13), 0)
    self.assertEqual(_def_line(7, 16), 0)
    # Enum member and trait method.
    self.assertEqual(_def_line(8, 16), 3)
    self.assertEqual(_def_line(9, 13), 4)
    # Single-expression lambda parameter.
    self.assertEqual(_def_line(10, 31), 10)
    # Block-body lambda parameter & local var.
    self.assertEqual(_def_line(12, 20), 11)
    self.assertEqual(_def_line(13, 13), 12)
    # Expression-arm match containing a lambda parameter.
    self.assertEqual(_def_line(16, 26), 16)
    # Block-arm match local variable captured by nested lambda.
    self.assertEqual(_def_line(19, 25), 18)


if __name__ == "__main__":
  unittest.main()
