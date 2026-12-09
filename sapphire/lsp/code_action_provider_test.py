"""Unit tests for LSP diagnostic parity and Quick Fix CodeActionProvider."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from lsprotocol.types import (
  CodeActionContext,
  CodeActionKind,
  CodeActionParams,
  Diagnostic,
  Position,
  Range,
  TextDocumentIdentifier,
)

from sapphire.lsp.semantic_tokens import utf16_to_codepoint
from sapphire.lsp.server import code_action, create_server, validate_source
from testing.test_utils import FakeWorkspace


def _apply_workspace_edit(source: str, edits: list) -> str:
  """Applies UTF-16 LSP TextEdits to *source* and returns updated text."""
  lines = source.splitlines(keepends=True)
  if not lines:
    lines = [""]
  # Sort edits in reverse order so earlier offsets stay valid.
  sorted_edits = sorted(
    edits,
    key=lambda e: (e.range.start.line, e.range.start.character),
    reverse=True,
  )
  for edit in sorted_edits:
    s_line = edit.range.start.line
    e_line = edit.range.end.line
    s_cp = utf16_to_codepoint(lines[s_line], edit.range.start.character)
    e_cp = utf16_to_codepoint(lines[e_line], edit.range.end.character)
    prefix = lines[s_line][:s_cp]
    suffix = lines[e_line][e_cp:]
    replaced = prefix + edit.new_text + suffix
    lines[s_line : e_line + 1] = replaced.splitlines(keepends=True) or [""]
  return "".join(lines)


class TestLSPDiagnosticsAndCodeActions(unittest.TestCase):
  """Verifies LSP diagnostic codes/hints/related info and Quick Fix edits."""

  def _validate(self, source: str, uri: str = "file:///test.sp") -> tuple:
    ws = FakeWorkspace({uri: source})
    ls = create_server(workspace=ws)
    ls.text_document_publish_diagnostics = MagicMock()
    validate_source(ls, uri, source)
    params = ls.text_document_publish_diagnostics.call_args[0][0]
    return ls, params.diagnostics

  def _quick_fixes(
    self, ls, uri: str, diagnostics: list[Diagnostic]
  ) -> list:
    req = CodeActionParams(
      text_document=TextDocumentIdentifier(uri=uri),
      range=Range(
        start=Position(line=0, character=0),
        end=Position(line=999, character=0),
      ),
      context=CodeActionContext(diagnostics=diagnostics),
    )
    return code_action(ls, req)

  def _assert_fix_compiles_cleanly(
    self, source: str, expected_title_substr: str
  ) -> str:
    uri = "file:///fix.sp"
    ls, diags = self._validate(source, uri)
    self.assertGreater(len(diags), 0, f"Expected diagnostics for:\n{source}")
    actions = self._quick_fixes(ls, uri, diags)
    matching = [a for a in actions if expected_title_substr in a.title]
    self.assertTrue(
      matching,
      f"No QuickFix matching {expected_title_substr!r} in "
      f"{[a.title for a in actions]} (diags: {[d.message for d in diags]})",
    )
    act = matching[0]
    self.assertEqual(act.kind, CodeActionKind.QuickFix)
    assert act.edit is not None and act.edit.changes is not None
    fixed = _apply_workspace_edit(source, act.edit.changes[uri])
    _, post_diags = self._validate(fixed, uri)
    self.assertEqual(
      post_diags,
      [],
      f"Fixed code still has diagnostics:\n{fixed}\nDiags: "
      f"{[d.message for d in post_diags]}",
    )
    return fixed

  def test_lsp_diagnostics_include_code_hint_and_related_information(self):
    src = (
      "struct Pos { var x: int; }\n"
      "func main() {\n"
      "  var a = Pos { x = 1 };\n"
      "  let b = a;\n"
      "  a.x = 2;\n"
      "  print(String.from(b.x));\n"
      "}\n"
    )
    _, diags = self._validate(src)
    self.assertEqual(len(diags), 1)
    d = diags[0]
    self.assertEqual(d.code, "E_FROZEN_LVALUE")
    self.assertIn("Hint:", d.message)
    self.assertIn("copy a", d.message)
    self.assertIsNotNone(d.related_information)
    assert d.related_information is not None
    self.assertEqual(len(d.related_information), 2)
    self.assertIn("borrow 'b' created here", d.related_information[0].message)
    self.assertEqual(d.related_information[0].location.uri, "file:///test.sp")
    self.assertEqual(d.related_information[0].location.range.start.line, 3)
    self.assertIn("borrow 'b' last used here", d.related_information[1].message)
    self.assertEqual(d.related_information[1].location.range.start.line, 5)

  def test_lsp_syntax_diagnostics_use_rewrites_and_code(self):
    _, diags = self._validate("fn foo() {}\n")
    self.assertGreater(len(diags), 0)
    self.assertEqual(diags[0].code, "E_SYNTAX")
    self.assertIn("Use 'func'", diags[0].message)

    _, diags_semi = self._validate("func main() {\n  let x = 1\n  let y = 2;\n}\n")
    self.assertTrue(
      any(
        d.code == "E_SYNTAX"
        and d.range.start.line == 1
        and "Expected ';' at end of statement" in d.message
        for d in diags_semi
      ),
      [(d.range.start.line, d.message) for d in diags_semi],
    )

  def test_quick_fix_let_to_var_variable_and_utf16_emoji(self):
    src = 'func main() {\n  /* 🚀 */ let count = 1;\n  count = 2;\n}\n'
    fixed = self._assert_fix_compiles_cleanly(src, "Change 'let count' to 'var count'")
    self.assertIn("/* 🚀 */ var count = 1;", fixed)

  def test_quick_fix_immutable_parameter_and_struct_field(self):
    src_param = (
      "struct Point { var x: int; }\n"
      "func bump(p: Point) {\n"
      "  p.x = 2;\n"
      "}\n"
    )
    fixed_param = self._assert_fix_compiles_cleanly(
      src_param, "Make parameter 'p' mutable ('var')"
    )
    self.assertIn("func bump(var p: Point)", fixed_param)

    src_field = (
      "struct Point { let x: int; }\n"
      "func main() {\n"
      "  var p = Point { x = 1 };\n"
      "  p.x = 2;\n"
      "}\n"
    )
    fixed_field = self._assert_fix_compiles_cleanly(
      src_field, "Change field 'let x' to 'var x'"
    )
    self.assertIn("var x: int;", fixed_field)

  def test_quick_fix_var_func_method(self):
    src = (
      "struct Counter { var n: int = 0; }\n"
      "impl Counter {\n"
      "  func inc() {\n"
      "    self.n = self.n + 1;\n"
      "  }\n"
      "}\n"
    )
    fixed = self._assert_fix_compiles_cleanly(src, "Make method mutable ('var func')")
    self.assertIn("  var func inc()", fixed)

  def test_quick_fix_ownership_move_copy_and_share(self):
    src_move = (
      "struct Handle { var id: int; }\n"
      "impl Handle { func __del__() {} }\n"
      "func main() {\n"
      "  let h = Handle { id = 1 };\n"
      "  let h2 = h;\n"
      "}\n"
    )
    fixed_move = self._assert_fix_compiles_cleanly(src_move, "Insert 'move ' before 'h'")
    self.assertIn("let h2 = move h;", fixed_move)

    src_copy = (
      "struct Pos { var x: int; }\n"
      "func add_to(var dst: [Pos], p: Pos) {\n"
      "  dst.push(p);\n"
      "}\n"
    )
    fixed_copy = self._assert_fix_compiles_cleanly(src_copy, "Insert 'copy ' before 'p'")
    self.assertIn("dst.push(copy p);", fixed_copy)

    src_share = (
      "func main() {\n"
      "  let s = SharedRef(42);\n"
      "  let s2 = s;\n"
      "}\n"
    )
    fixed_share = self._assert_fix_compiles_cleanly(src_share, "Append '.share()' to 's'")
    self.assertIn("let s2 = s.share();", fixed_share)

  def test_quick_fix_arena_safe_and_none_typo_and_frozen_copy(self):
    src_arena = (
      "trait Entity {\n"
      "  func hp(): int;\n"
      "}\n"
      "proto Goblin { var health: int = 10; }\n"
      "impl Entity for Goblin {\n"
      "  func hp(): int { return self.health; }\n"
      "}\n"
    )
    fixed_arena = self._assert_fix_compiles_cleanly(
      src_arena, "Add '@arena_safe' to trait 'Entity'"
    )
    self.assertIn("@arena_safe\ntrait Entity", fixed_arena)

    src_null = "func find(): int? {\n  return null;\n}\n"
    fixed_null = self._assert_fix_compiles_cleanly(src_null, "Replace with 'none'")
    self.assertIn("return none;", fixed_null)

    src_frozen = (
      "struct Pos { var x: int; }\n"
      "func main() {\n"
      "  var a = Pos { x = 1 };\n"
      "  let b = a;\n"
      "  a.x = 2;\n"
      "  print(String.from(b.x));\n"
      "}\n"
    )
    fixed_frozen = self._assert_fix_compiles_cleanly(
      src_frozen, "Use 'copy a' in borrow declaration"
    )
    self.assertIn("let b = copy a;", fixed_frozen)


if __name__ == "__main__":
  unittest.main()
