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
    src = 'func main() {\n  /* 🚀 */ let count = 1;\n  count = 2;\n  print(f"{count}");\n}\n'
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
      "  print(f\"{s2}\");\n"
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

  def test_code_action_helper_edge_cases_and_multiline_struct(self):
    from sapphire.lsp.code_action_provider import (
      _find_enclosing_method_func,
      _find_expr_ident_on_line,
      _find_param_decl,
      _find_struct_field_let,
      _find_trait_decl_line,
    )

    # Multi-line struct field `let` -> `var` quick fix.
    src_multi = (
      "struct Box {\n"
      "  var ok: int;\n"
      "  let val: int;\n"
      "}\n"
      "func main() {\n"
      "  var b = Box { ok = 1, val = 2 };\n"
      "  b.val = 3;\n"
      "}\n"
    )
    fixed = self._assert_fix_compiles_cleanly(
      src_multi, "Change field 'let val' to 'var val'"
    )
    self.assertIn("  var val: int;", fixed)

    # Direct helper fallback branches (not-found, already var, etc.).
    self.assertIsNone(_find_param_decl(["func f(var x: int) {", "  x = 1;"], "x", 1))
    self.assertIsNone(_find_param_decl(["let a = 1;"], "x", 0))
    self.assertIsNone(_find_struct_field_let(["struct A { var x: int; }", "let y = 1;"], "A", "y"))
    self.assertIsNone(_find_struct_field_let(["struct A {\n", "  var x: int;\n", "}\n"], "A", "y"))
    self.assertIsNone(_find_enclosing_method_func(["  var func f() {", "    self.x = 1;"], 1))
    self.assertIsNone(_find_enclosing_method_func(["let x = 1;"], 0))
    self.assertIsNone(_find_trait_decl_line(["struct A {}"], "Missing"))
    self.assertIsNone(_find_expr_ident_on_line("let a = 1;", "missing", 0))
    self.assertEqual(_find_expr_ident_on_line("foo = 1;", "foo", 0), (0, 3))
    self.assertEqual(_find_expr_ident_on_line("foo(1);", "foo", 5), (0, 3))

    # Duplicate diagnostics on the same line deduplicate quick fixes.
    uri = "file:///dup.sp"
    src = "func main() {\n  let x = 1;\n  x = 2;\n}\n"
    ls, diags = self._validate(src, uri)
    actions = self._quick_fixes(ls, uri, diags + diags)
    self.assertEqual(len(actions), 1)

    # Unmatched diagnostic code / missing target yields empty action list.
    unknown_diag = Diagnostic(
      range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
      message="Cannot assign to constant variable 'missing_var'.",
      code="E_IMMUTABLE_ASSIGN",
    )
    self.assertEqual(self._quick_fixes(ls, uri, [unknown_diag]), [])

    # External trait missing from file yields no @arena_safe action.
    ext_trait_diag = Diagnostic(
      range=Range(start=Position(line=0, character=0), end=Position(line=0, character=1)),
      message="Arena-backed type 'G' cannot implement non-@arena_safe trait 'External'.",
      code="E_ARENA_ESCAPE",
    )
    self.assertEqual(self._quick_fixes(ls, uri, [ext_trait_diag]), [])

  def test_quick_fix_scoping_generics_comments_and_multiline_params(self):
    # 1. Cross-function `let x` must NOT be edited when diagnosing param `x`
    src_param = (
      "func other() {\n"
      "  let x = 1;\n"
      "  print(String.from(x));\n"
      "}\n"
      "func bump(x: int) {\n"
      "  x = 2;\n"
      "}\n"
    )
    fixed_param = self._assert_fix_compiles_cleanly(
      src_param, "Make parameter 'x' mutable"
    )
    self.assertIn("  let x = 1;\n", fixed_param)
    self.assertIn("func bump(var x: int)", fixed_param)

    # 2. Generic method `func set<T>` must be edited, not preceding `func helper()`
    src_gen = (
      "struct Box { var v: int; }\n"
      "impl Box {\n"
      "  func helper(): int { return self.v; }\n"
      "  func set<T>(x: int) {\n"
      "    self.v = x;\n"
      "  }\n"
      "}\n"
    )
    fixed_gen = self._assert_fix_compiles_cleanly(
      src_gen, "Make method mutable"
    )
    self.assertIn("  func helper(): int", fixed_gen)
    self.assertIn("  var func set<T>(x: int)", fixed_gen)

    # 3. Comment containing `= b` must NOT receive `move ` insertion
    src_comment = (
      "struct Res { var id: int; }\n"
      "impl Res { func __del__() {} }\n"
      "func main() {\n"
      "  var arr: [Res] = [];\n"
      "  let b = Res { id = 1 };\n"
      "  arr.push(b); // x = b\n"
      "}\n"
    )
    fixed_comment = self._assert_fix_compiles_cleanly(
      src_comment, "Insert 'move ' before 'b'"
    )
    self.assertIn("arr.push(move b); // x = b", fixed_comment)

    # 4. Multi-line parameters and multi-var `let a, b` declarations
    src_multi = (
      "func pair(): int, int { return 1, 2; }\n"
      "func f(\n"
      "  a: int,\n"
      "  b: int\n"
      ") {\n"
      "  b = 5;\n"
      "}\n"
    )
    fixed_multi = self._assert_fix_compiles_cleanly(
      src_multi, "Make parameter 'b' mutable"
    )
    self.assertIn("  var b: int\n", fixed_multi)

    src_mvar = (
      "func pair(): int, int { return 1, 2; }\n"
      "func main() {\n"
      "  let a, b = pair();\n"
      "  b = 3;\n"
      "  print(String.from(a + b));\n"
      "}\n"
    )
    fixed_mvar = self._assert_fix_compiles_cleanly(
      src_mvar, "Change 'let b' to 'var b'"
    )
    self.assertIn("  var a, b = pair();", fixed_mvar)

  def test_mask_comments_strings_and_fallback_finders(self):
    from sapphire.lsp.code_action_provider import (
      _find_enclosing_method_func,
      _find_let_decl_line,
      _find_param_decl,
      _mask_comments_and_strings,
    )

    masked = _mask_comments_and_strings('let s = "a \\"x\\""; /* x = 1 */ x = 2; // x')
    self.assertEqual(len(masked), len('let s = "a \\"x\\""; /* x = 1 */ x = 2; // x'))
    self.assertIn("x = 2;", masked)
    self.assertNotIn("/* x = 1 */", masked)
    self.assertNotIn("// x", masked)

    # AST-less fallback for multi-line params, multi-var let, and generic method
    lines_ml = ["func f(", "  a: int,", "  b: int", ") {", "  b = 1;", "}"]
    self.assertEqual(_find_param_decl(lines_ml, "b", 4), (2, 2))
    self.assertEqual(_find_let_decl_line(["  let a, b = pair();", "  b = 1;"], "b", 1), (0, 2))
    self.assertEqual(
      _find_enclosing_method_func(["  func set<T>(x: int) {", "    self.v = x;"], 1),
      (0, 2),
    )

  def test_phase5_multiline_block_comment_masking_and_non_bmp_utf16_fixes(self):
    """Covers multi-line /* ... */ comment safety, constant Arena fix, and emoji UTF-16."""
    from sapphire.lsp.code_action_provider import (
      _find_let_decl_line,
      _find_struct_field_let,
      _find_trait_decl_line,
      _mask_document_lines,
    )

    lines = [
      "/* commented block",
      "let x = 1;",
      "struct S { let f: int; }",
      "trait T { func m(); }",
      "*/",
      "let x = 2;",
    ]
    masked = _mask_document_lines(lines)
    self.assertEqual(masked[1].strip(), "")
    self.assertEqual(masked[2].strip(), "")
    self.assertEqual(masked[3].strip(), "")
    self.assertIn("let x = 2;", masked[5])
    # Fallback line scanners must skip the commented-out declarations above
    self.assertEqual(_find_let_decl_line(lines, "x", 5), (5, 0))
    self.assertIsNone(_find_struct_field_let(lines, "S", "f"))
    self.assertIsNone(_find_trait_decl_line(lines, "T"))

    # Constant Arena fix: `let a = Arena();` -> `var a = Arena();`
    src_arena = (
      "proto Node { var v: int = 1; }\n"
      "func main() {\n"
      "  let a = Arena();\n"
      "  let _ = Node {} in a;\n"
      "}\n"
    )
    fixed_arena = self._assert_fix_compiles_cleanly(
      src_arena, "Change 'let a' to 'var a'"
    )
    self.assertIn("  var a = Arena();", fixed_arena)

    # Non-BMP UTF-16 quick-fix edit preserves surrogate-pair column offsets
    src_emoji = (
      'func main() {\n'
      '  let prefix = "🚀"; let x = 1;\n'
      '  x = 2;\n'
      '  print(prefix + String.from(x));\n'
      '}\n'
    )
    fixed_emoji = self._assert_fix_compiles_cleanly(
      src_emoji, "Change 'let x' to 'var x'"
    )
    self.assertIn('let prefix = "🚀"; var x = 1;', fixed_emoji)

  def test_quick_fix_unused_import_and_unused_variable(self):
    src_imp = "import std.math;\nfunc main() {}\n"
    fixed_imp = self._assert_fix_compiles_cleanly(
      src_imp, "Remove unused import 'std.math'"
    )
    self.assertEqual(fixed_imp, "func main() {}\n")

    src_imp_last = "import std.math;"
    fixed_imp_last = self._assert_fix_compiles_cleanly(
      src_imp_last, "Remove unused import 'std.math'"
    )
    self.assertEqual(fixed_imp_last, "")

    src_var = 'func main() {\n  /* 🚀 */ let temp = 1;\n}\n'
    fixed_var = self._assert_fix_compiles_cleanly(
      src_var, "Prefix 'temp' with '_'"
    )
    self.assertIn("/* 🚀 */ let _temp = 1;", fixed_var)

  def test_quick_fixes_survive_reworded_diagnostic_messages(self):
    """Structured Diagnostic.data drives Quick Fixes independent of prose."""
    cases = [
      (
        "func main() {\n  let x = 1;\n  x = 2;\n  print(x);\n}\n",
        "Change 'let x' to 'var x'",
      ),
      (
        "struct Pt { let x: int = 0; }\n"
        "func main() {\n  var p = Pt {};\n  p.x = 1;\n  print(p.x);\n}\n",
        "Change field 'let x' to 'var x'",
      ),
      (
        "struct Counter { var n: int = 0; }\n"
        "impl Counter { func inc() { self.n = 1; } }\n",
        "Make method mutable ('var func')",
      ),
      (
        "struct Pos { var x: int; }\n"
        "func add_to(var dst: [Pos], p: Pos) {\n  dst.push(p);\n}\n",
        "Insert 'copy ' before 'p'",
      ),
      (
        "struct Handle { var id: int; }\n"
        "impl Handle { func __del__() {} }\n"
        "func main() {\n  let h = Handle { id = 1 };\n  let h2 = h;\n}\n",
        "Insert 'move ' before 'h'",
      ),
      (
        "func main() {\n  let s = SharedRef(42);\n  let s2 = s;\n"
        "  print(f\"{s2}\");\n}\n",
        "Append '.share()' to 's'",
      ),
      (
        "trait Drawable { func draw(); }\n"
        "proto Sprite { var id: int = 0; }\n"
        "impl Drawable for Sprite { func draw() {} }\n",
        "Add '@arena_safe' to trait 'Drawable'",
      ),
      (
        "func main() {\n  let x: int? = null;\n  print(x);\n}\n",
        "Replace with 'none'",
      ),
      (
        "struct Pos { var x: int; }\n"
        "func main() {\n  var a = Pos { x = 1 };\n  let b = a;\n"
        "  a.x = 2;\n  print(String.from(b.x));\n}\n",
        "Use 'copy a' in borrow declaration",
      ),
    ]
    for src, expected_title in cases:
      uri = "file:///reword.sp"
      ls, diags = self._validate(src, uri)
      self.assertTrue(diags, f"Expected diagnostics for:\n{src}")
      # Replace every English diagnostic message with opaque prose while
      # preserving structured `code`, `data`, and `related_information`.
      reworded = [
        Diagnostic(
          range=d.range,
          message="Opaque reworded error message without keywords.",
          severity=d.severity,
          code=d.code,
          source=d.source,
          related_information=d.related_information,
          tags=d.tags,
          data=d.data,
        )
        for d in diags
      ]
      self.assertTrue(
        any(d.data is not None for d in reworded),
        f"Expected structured Diagnostic.data for:\n{src}",
      )
      actions = self._quick_fixes(ls, uri, reworded)
      titles = [a.title for a in actions]
      self.assertTrue(
        any(expected_title in t for t in titles),
        f"Expected {expected_title!r} in {titles} for reworded diag on:\n{src}",
      )

  def test_legacy_fix_data_fallback_without_structured_data(self):
    """Legacy prose fallback classifies synthetic Diagnostics lacking .data."""
    from sapphire.common.diagnostics import (
      ArenaSafeTraitFix,
      ImmutableFieldFix,
      ImmutableMethodFix,
      ImmutableVarFix,
      MoveCopyFix,
      NoneTypoFix,
      ScopedBorrowFix,
    )
    from sapphire.lsp.code_action_provider import CodeActionProvider

    infer = CodeActionProvider._infer_legacy_fix_data
    self.assertEqual(
      infer("E_UNDEFINED_SYMBOL", "Did you mean 'none'?", "Did you mean 'none'?"),
      NoneTypoFix(),
    )
    self.assertEqual(
      infer("E_ARENA_ESCAPE", "Cannot impl non-@arena_safe trait 'Draw'.", "Cannot impl non-@arena_safe trait 'Draw'."),
      ArenaSafeTraitFix(trait_name="Draw"),
    )
    self.assertEqual(
      infer("E_FROZEN_LVALUE", "Frozen; try 'copy a.x' instead.", "Frozen."),
      ScopedBorrowFix(root_name="a"),
    )
    self.assertEqual(
      infer("E_OWNERSHIP_TRANSFER", "Use 'move h' or 'copy h'.", "Use 'move h' or 'copy h'."),
      MoveCopyFix(var_name="h", allow_move=True, allow_copy=True, allow_share=False),
    )
    self.assertEqual(
      infer("E_OWNERSHIP_TRANSFER", "Use 's.share()'.", "Use 's.share()'."),
      MoveCopyFix(var_name="s", allow_move=False, allow_copy=False, allow_share=True),
    )
    self.assertEqual(
      infer("E_IMMUTABLE_ASSIGN", "Cannot mutate inside immutable method.", "Cannot mutate inside immutable method."),
      ImmutableMethodFix(),
    )
    self.assertEqual(
      infer("E_IMMUTABLE_ASSIGN", "Cannot assign to constant field 'x' of 'Pt'.", "Cannot assign to constant field 'x' of 'Pt'."),
      ImmutableFieldFix(struct_name="Pt", field_name="x"),
    )
    self.assertEqual(
      infer("E_IMMUTABLE_ASSIGN", "Cannot assign to constant variable 'n'.", "Cannot assign to constant variable 'n'."),
      ImmutableVarFix(var_name="n"),
    )
    self.assertIsNone(infer("E_OTHER", "Unrelated error.", "Unrelated error."))


if __name__ == "__main__":
  unittest.main()
