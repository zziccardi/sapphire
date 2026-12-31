"""LSP Quick Fix (textDocument/codeAction) provider for Sapphire diagnostics."""

from __future__ import annotations

import re
from typing import Any

from lsprotocol.types import (
  CodeAction,
  CodeActionKind,
  CodeActionParams,
  Diagnostic,
  Position,
  Range,
  TextEdit,
  WorkspaceEdit,
)

from sapphire.common.diagnostics import (
  ArenaSafeTraitFix,
  DiagnosticData,
  ImmutableFieldFix,
  ImmutableMethodFix,
  ImmutableVarFix,
  MoveCopyFix,
  NoneTypoFix,
  ScopedBorrowFix,
  diagnostic_data_from_dict,
)
from sapphire.lsp.lexer_utils import (
  mask_comments_and_strings as _mask_comments_and_strings,
)
from sapphire.lsp.lexer_utils import (
  mask_document_lines as _mask_document_lines,
)
from sapphire.lsp.positions import (
  codepoint_to_utf16,
  utf16_to_codepoint,
)
from sapphire.lsp.positions import (
  cp_range as _cp_range,
)


def _make_edit_action(
  title: str,
  uri: str,
  edit_range: Range,
  new_text: str,
  diag: Diagnostic,
  *,
  is_preferred: bool = False,
) -> CodeAction:
  return CodeAction(
    title=title,
    kind=CodeActionKind.QuickFix,
    diagnostics=[diag],
    is_preferred=is_preferred,
    edit=WorkspaceEdit(
      changes={uri: [TextEdit(range=edit_range, new_text=new_text)]}
    ),
  )


def _find_enclosing_func_node(ast: Any, line_1based: int) -> Any | None:
  """Returns the enclosing FuncDeclNode (top-level or impl method) at line."""
  from sapphire.parser.ast import FuncDeclNode, ImplBlockNode, ProgramNode

  if not isinstance(ast, ProgramNode):
    return None
  for decl in ast.declarations:
    if isinstance(decl, FuncDeclNode):
      if (
        decl.start_line is not None
        and decl.start_line <= line_1based
        and (decl.end_line is None or line_1based <= decl.end_line)
      ):
        return decl
    elif isinstance(decl, ImplBlockNode):
      for member in decl.members:
        fn = member.func_decl
        if (
          fn is not None
          and fn.start_line is not None
          and fn.start_line <= line_1based
          and (fn.end_line is None or line_1based <= fn.end_line)
        ):
          return fn
  return None


def _find_let_decl_line(
  lines: list[str],
  var_name: str,
  before_line: int,
  *,
  min_line: int = 0,
  ast: Any | None = None,
) -> tuple[int, int] | None:
  """Finds `let ... <var_name>` for *var_name* in the enclosing scope and
  returns `(line_idx, let_start_cp)`.
  """
  from sapphire.lsp.definition_provider import find_local_decl
  from sapphire.parser.ast import ParameterNode, VarDeclNode

  masked_lines = _mask_document_lines(lines)
  if ast is not None:
    decl = find_local_decl(ast, var_name, before_line + 1)
    if isinstance(decl, ParameterNode):
      return None
    if isinstance(decl, VarDeclNode) and decl.start_line is not None:
      idx = decl.start_line - 1
      if 0 <= idx < len(masked_lines):
        start_col = decl.start_column if decl.start_column is not None else 0
        m = re.search(r"\blet\b", masked_lines[idx][start_col:])
        if m is not None:
          return idx, start_col + m.start()
      return None

  pattern = re.compile(
    rf"\blet\b(?=[ \t]+(?:[A-Za-z_][A-Za-z0-9_]*[ \t]*(?::[^=,;]+)?,[ \t]*)*"
    rf"{re.escape(var_name)}\b)"
  )
  lower = max(0, min_line)
  for idx in range(min(before_line, len(masked_lines) - 1), lower - 1, -1):
    m = pattern.search(masked_lines[idx])
    if m is not None:
      return idx, m.start()
  return None


def _find_param_decl(
  lines: list[str],
  param_name: str,
  before_line: int,
  *,
  ast: Any | None = None,
) -> tuple[int, int] | None:
  """Finds an immutable parameter `<param_name>: ...` in the enclosing func."""
  from sapphire.lsp.definition_provider import find_local_decl
  from sapphire.parser.ast import ParameterNode

  masked_lines = _mask_document_lines(lines)
  if ast is not None:
    decl = find_local_decl(ast, param_name, before_line + 1)
    if isinstance(decl, ParameterNode) and not decl.is_mutable:
      if decl.start_line is not None:
        idx = decl.start_line - 1
        if 0 <= idx < len(masked_lines):
          pat = re.compile(rf"\b({re.escape(param_name)})\b[ \t]*:")
          m = pat.search(masked_lines[idx])
          if m is not None:
            return idx, m.start(1)
      return None

  # Fallback: locate enclosing func header (supports multi-line params).
  func_pat = re.compile(r"\bfunc\b")
  func_line = None
  for idx in range(min(before_line, len(masked_lines) - 1), -1, -1):
    if func_pat.search(masked_lines[idx]):
      func_line = idx
      break
  if func_line is None:
    return None

  param_pat = re.compile(
    rf"(?:^|[(,])[ \t]*(var[ \t]+)?({re.escape(param_name)})\b[ \t]*:"
  )
  for idx in range(func_line, min(before_line + 1, len(masked_lines))):
    masked = masked_lines[idx]
    m = param_pat.search(masked)
    if m is not None:
      if not m.group(1):
        return idx, m.start(2)
      return None
    if "{" in masked:
      break
  return None


def _find_struct_field_let(
  lines: list[str], struct_name: str, field_name: str
) -> tuple[int, int] | None:
  """Finds `let <field_name>` inside a `struct`/`proto <struct_name>` block."""
  header_pat = re.compile(
    rf"\b(?:struct|proto)\b[ \t]+{re.escape(struct_name)}\b"
  )
  field_pat = re.compile(rf"\blet\b(?=[ \t]+{re.escape(field_name)}\b)")
  masked_lines = _mask_document_lines(lines)
  in_block = False
  brace_depth = 0
  for idx, masked in enumerate(masked_lines):
    if not in_block:
      hm = header_pat.search(masked)
      if hm is None:
        continue
      in_block = True
      brace_depth = masked.count("{") - masked.count("}")
      m = field_pat.search(masked, hm.end())
      if m is not None:
        return idx, m.start()
      if brace_depth <= 0 and "{" in masked:
        in_block = False
      continue
    m = field_pat.search(masked)
    if m is not None:
      return idx, m.start()
    brace_depth += masked.count("{") - masked.count("}")
    if brace_depth <= 0:
      in_block = False
  return None


def _find_enclosing_method_func(
  lines: list[str], before_line: int, *, ast: Any | None = None
) -> tuple[int, int] | None:
  """Finds the nearest enclosing immutable `func <name>[<T>](` above
  *before_line*.
  """
  masked_lines = _mask_document_lines(lines)
  if ast is not None:
    fn = _find_enclosing_func_node(ast, before_line + 1)
    if fn is not None and fn.start_line is not None:
      idx = fn.start_line - 1
      if 0 <= idx < len(masked_lines):
        masked = masked_lines[idx]
        if re.search(r"\bvar[ \t]+func\b", masked):
          return None
        m = re.search(r"\bfunc\b", masked)
        if m is not None:
          return idx, m.start()
      return None

  func_pat = re.compile(
    r"(?<!\bvar[ \t])\bfunc\b[ \t]+[A-Za-z_][A-Za-z0-9_]*"
    r"[ \t]*(?:<[^>]*>)?[ \t]*\("
  )
  for idx in range(min(before_line, len(masked_lines) - 1), -1, -1):
    masked = masked_lines[idx]
    if re.search(r"\bvar[ \t]+func\b", masked):
      return None
    m = func_pat.search(masked)
    if m is not None:
      return idx, m.start()
  return None


def _find_trait_decl_line(
  lines: list[str], trait_name: str
) -> tuple[int, str] | None:
  """Finds `trait <trait_name>` and returns `(line_idx, leading_indent)`."""
  pat = re.compile(rf"^([ \t]*)trait[ \t]+{re.escape(trait_name)}\b")
  for idx, masked in enumerate(_mask_document_lines(lines)):
    m = pat.match(masked)
    if m is not None:
      return idx, m.group(1)
  return None


def _find_expr_ident_on_line(
  line_text: str, ident: str, start_cp_hint: int
) -> tuple[int, int] | None:
  """Finds *ident* in code (ignoring comments/strings) on *line_text* closest
  to or after *start_cp_hint*.
  """
  masked = _mask_comments_and_strings(line_text)
  pat = re.compile(rf"\b{re.escape(ident)}\b")
  matches = list(pat.finditer(masked))
  if not matches:
    return None
  # Prefer matches on the RHS of '=' or at/after start_cp_hint.
  eq_pos = masked.find("=", max(0, start_cp_hint))
  search_after = eq_pos + 1 if eq_pos != -1 else max(0, start_cp_hint)
  for m in matches:
    if m.start() >= search_after:
      return m.start(), m.end() - m.start()
  for m in matches:
    if m.start() >= max(0, start_cp_hint):
      return m.start(), m.end() - m.start()
  return matches[-1].start(), matches[-1].end() - matches[-1].start()


def _unused_diagnostic_actions(
  uri: str,
  lines: list[str],
  diag: Diagnostic,
  first_line_msg: str,
  code: str,
) -> list[CodeAction]:
  """Builds Quick Fixes for W_UNUSED_IMPORT and W_UNUSED_VARIABLE warnings."""
  actions: list[CodeAction] = []
  diag_line = diag.range.start.line
  if not (0 <= diag_line < len(lines)):
    return actions

  if code == "W_UNUSED_IMPORT":
    imp_match = re.search(r"Unused import '([^']+)'", first_line_msg)
    title = (
      f"Remove unused import '{imp_match.group(1)}'"
      if imp_match
      else "Remove unused import"
    )
    if diag_line + 1 < len(lines):
      del_range = Range(
        start=Position(line=diag_line, character=0),
        end=Position(line=diag_line + 1, character=0),
      )
    else:
      line_len = codepoint_to_utf16(lines[diag_line], len(lines[diag_line]))
      del_range = Range(
        start=Position(line=diag_line, character=0),
        end=Position(line=diag_line, character=line_len),
      )
    actions.append(
      _make_edit_action(title, uri, del_range, "", diag, is_preferred=True)
    )
  elif code == "W_UNUSED_VARIABLE":
    var_match = re.search(
      r"Unused variable '([A-Za-z_][A-Za-z0-9_]*)'", first_line_msg
    )
    if var_match:
      var_name = var_match.group(1)
      pos = diag.range.start
      actions.append(
        _make_edit_action(
          f"Prefix '{var_name}' with '_'",
          uri,
          Range(start=pos, end=pos),
          "_",
          diag,
          is_preferred=True,
        )
      )
  return actions


class CodeActionProvider:
  """Produces Quick Fix CodeActions from Sapphire LSP diagnostics."""

  @classmethod
  def provide_code_actions(
    cls, ls: Any, params: CodeActionParams
  ) -> list[CodeAction]:
    uri = params.text_document.uri
    try:
      doc = ls.workspace.get_text_document(uri)
      source = getattr(doc, "source", "") or ""
    except Exception:  # pragma: no cover
      return []
    lines = source.splitlines()
    ast_cache = getattr(ls, "ast_cache", None)
    ast = ast_cache.get(uri) if isinstance(ast_cache, dict) else None
    actions: list[CodeAction] = []
    seen_titles: set[tuple[str, int]] = set()

    for diag in params.context.diagnostics:
      code = str(diag.code) if diag.code is not None else ""
      msg = diag.message or ""
      first_line_msg = msg.splitlines()[0] if msg else ""
      diag_actions = (
        _unused_diagnostic_actions(uri, lines, diag, first_line_msg, code)
        if code in ("W_UNUSED_IMPORT", "W_UNUSED_VARIABLE")
        else cls._actions_for_diagnostic(uri, lines, diag, ast=ast)
      )
      for act in diag_actions:
        key = (act.title, diag.range.start.line)
        if key not in seen_titles:
          seen_titles.add(key)
          actions.append(act)
    return actions

  @staticmethod
  def _actions_for_immutable_var(
    uri: str,
    lines: list[str],
    diag: Diagnostic,
    var_name: str,
    *,
    ast: Any | None = None,
  ) -> list[CodeAction]:
    diag_line = diag.range.start.line
    enclosing_fn = (
      _find_enclosing_func_node(ast, diag_line + 1) if ast is not None else None
    )
    min_line = (
      max(0, enclosing_fn.start_line - 1)
      if enclosing_fn is not None and enclosing_fn.start_line is not None
      else 0
    )
    let_loc = _find_let_decl_line(
      lines, var_name, diag_line, min_line=min_line, ast=ast
    )
    if let_loc is not None:
      l_idx, cp_start = let_loc
      return [
        _make_edit_action(
          f"Change 'let {var_name}' to 'var {var_name}'",
          uri,
          _cp_range(l_idx, lines[l_idx], cp_start, 3),
          "var",
          diag,
          is_preferred=True,
        )
      ]
    param_loc = _find_param_decl(lines, var_name, diag_line, ast=ast)
    if param_loc is not None:
      l_idx, cp_start = param_loc
      pos = Position(
        line=l_idx, character=codepoint_to_utf16(lines[l_idx], cp_start)
      )
      return [
        _make_edit_action(
          f"Make parameter '{var_name}' mutable ('var')",
          uri,
          Range(start=pos, end=pos),
          "var ",
          diag,
          is_preferred=True,
        )
      ]
    return []

  @staticmethod
  def _actions_for_immutable_field(
    uri: str,
    lines: list[str],
    diag: Diagnostic,
    struct_name: str,
    field_name: str,
  ) -> list[CodeAction]:
    field_loc = _find_struct_field_let(lines, struct_name, field_name)
    if field_loc is None:
      return []
    l_idx, cp_start = field_loc
    return [
      _make_edit_action(
        f"Change field 'let {field_name}' to 'var {field_name}'",
        uri,
        _cp_range(l_idx, lines[l_idx], cp_start, 3),
        "var",
        diag,
        is_preferred=True,
      )
    ]

  @staticmethod
  def _actions_for_immutable_method(
    uri: str,
    lines: list[str],
    diag: Diagnostic,
    *,
    ast: Any | None = None,
  ) -> list[CodeAction]:
    meth_loc = _find_enclosing_method_func(
      lines, diag.range.start.line, ast=ast
    )
    if meth_loc is None:
      return []
    l_idx, cp_start = meth_loc
    pos = Position(
      line=l_idx, character=codepoint_to_utf16(lines[l_idx], cp_start)
    )
    return [
      _make_edit_action(
        "Make method mutable ('var func')",
        uri,
        Range(start=pos, end=pos),
        "var ",
        diag,
        is_preferred=True,
      )
    ]

  @staticmethod
  def _actions_for_move_copy(
    uri: str,
    lines: list[str],
    diag: Diagnostic,
    fix: MoveCopyFix,
  ) -> list[CodeAction]:
    diag_line = diag.range.start.line
    if not (0 <= diag_line < len(lines)):
      return []
    line_text = lines[diag_line]
    start_cp = utf16_to_codepoint(line_text, diag.range.start.character)
    loc = _find_expr_ident_on_line(line_text, fix.var_name, start_cp)
    if loc is None:
      return []
    actions: list[CodeAction] = []
    start_pos = Position(
      line=diag_line, character=codepoint_to_utf16(line_text, loc[0])
    )
    if fix.allow_move:
      actions.append(
        _make_edit_action(
          f"Insert 'move ' before '{fix.var_name}'",
          uri,
          Range(start=start_pos, end=start_pos),
          "move ",
          diag,
        )
      )
    if fix.allow_copy:
      actions.append(
        _make_edit_action(
          f"Insert 'copy ' before '{fix.var_name}'",
          uri,
          Range(start=start_pos, end=start_pos),
          "copy ",
          diag,
          is_preferred=not fix.allow_move,
        )
      )
    if fix.allow_share:
      end_pos = Position(
        line=diag_line,
        character=codepoint_to_utf16(line_text, loc[0] + loc[1]),
      )
      actions.append(
        _make_edit_action(
          f"Append '.share()' to '{fix.var_name}'",
          uri,
          Range(start=end_pos, end=end_pos),
          ".share()",
          diag,
          is_preferred=True,
        )
      )
    return actions

  @staticmethod
  def _actions_for_arena_safe_trait(
    uri: str, lines: list[str], diag: Diagnostic, trait_name: str
  ) -> list[CodeAction]:
    trait_loc = _find_trait_decl_line(lines, trait_name)
    if trait_loc is None:
      return []
    l_idx, indent = trait_loc
    pos = Position(line=l_idx, character=0)
    return [
      _make_edit_action(
        f"Add '@arena_safe' to trait '{trait_name}'",
        uri,
        Range(start=pos, end=pos),
        f"{indent}@arena_safe\n",
        diag,
        is_preferred=True,
      )
    ]

  @staticmethod
  def _actions_for_none_typo(
    uri: str, lines: list[str], diag: Diagnostic
  ) -> list[CodeAction]:
    if not (0 <= diag.range.start.line < len(lines)):
      return []
    return [
      _make_edit_action(
        "Replace with 'none'",
        uri,
        diag.range,
        "none",
        diag,
        is_preferred=True,
      )
    ]

  @staticmethod
  def _actions_for_scoped_borrow(
    uri: str, lines: list[str], diag: Diagnostic, root_name: str
  ) -> list[CodeAction]:
    if not diag.related_information:
      return []
    for info in diag.related_information:
      if (
        info.location.uri == uri
        and "scoped borrow" in info.message
        and "created here" in info.message
      ):
        b_line = info.location.range.start.line
        if 0 <= b_line < len(lines):
          b_text = lines[b_line]
          loc = _find_expr_ident_on_line(b_text, root_name, 0)
          if loc is not None:
            pos = Position(
              line=b_line, character=codepoint_to_utf16(b_text, loc[0])
            )
            return [
              _make_edit_action(
                f"Use 'copy {root_name}' in borrow declaration",
                uri,
                Range(start=pos, end=pos),
                "copy ",
                diag,
              )
            ]
        break
    return []

  @staticmethod
  def _infer_legacy_fix_data(
    code: str, msg: str, first_line_msg: str
  ) -> DiagnosticData | None:
    """Fallback classifier for synthetic `Diagnostic` instances without `.data`.
    """
    # Real compiler diagnostics carry structured `Diagnostic.data`; keep this
    # prose matcher strictly for hand-built synthetic `Diagnostic(...)` inputs
    # or older LSP clients that drop `Diagnostic.data` across round-trips.
    if "Did you mean 'none'?" in first_line_msg:
      return NoneTypoFix()
    if "@arena_safe" in first_line_msg:
      trait_m = re.search(r"trait '([A-Za-z_][A-Za-z0-9_]*)'", first_line_msg)
      if trait_m:
        return ArenaSafeTraitFix(trait_name=trait_m.group(1))
    if code == "E_FROZEN_LVALUE":
      copy_hint = re.search(r"'copy ([A-Za-z_][A-Za-z0-9_]*)(?:\.[^']*)?'", msg)
      if copy_hint:
        return ScopedBorrowFix(root_name=copy_hint.group(1))
    if code == "E_OWNERSHIP_TRANSFER":
      move_m = re.search(r"'move ([A-Za-z_][A-Za-z0-9_]*)'", first_line_msg)
      copy_m = re.search(r"'copy ([A-Za-z_][A-Za-z0-9_]*)'", first_line_msg)
      share_m = re.search(
        r"'([A-Za-z_][A-Za-z0-9_]*)\.share\(\)'", first_line_msg
      )
      ident = (
        move_m.group(1)
        if move_m
        else copy_m.group(1)
        if copy_m
        else share_m.group(1)
        if share_m
        else None
      )
      if ident:
        return MoveCopyFix(
          var_name=ident,
          allow_move=bool(move_m),
          allow_copy=bool(copy_m),
          allow_share=bool(share_m),
        )
    if (
      "immutable method" in first_line_msg
      or "immutable 'self'" in first_line_msg
      or "non-'var' method" in first_line_msg
    ):
      return ImmutableMethodFix()
    field_m = re.search(
      r"constant field '([A-Za-z_][A-Za-z0-9_]*)' "
      r"of '([A-Za-z_][A-Za-z0-9_]*)'",
      first_line_msg,
    )
    if field_m:
      return ImmutableFieldFix(
        struct_name=field_m.group(2), field_name=field_m.group(1)
      )
    if code in ("E_IMMUTABLE_ASSIGN", "E_ARENA_ESCAPE", ""):
      var_m = re.search(
        r"(?:constant variable |immutable Arena |Arena )"
        r"'([A-Za-z_][A-Za-z0-9_]*)'",
        first_line_msg,
      )
      if var_m:
        return ImmutableVarFix(var_name=var_m.group(1))
    return None

  @classmethod
  def _actions_for_diagnostic(
    cls,
    uri: str,
    lines: list[str],
    diag: Diagnostic,
    *,
    ast: Any | None = None,
  ) -> list[CodeAction]:
    # Prefer structured `Diagnostic.data` emitted by the semantic analyzer so
    # Quick Fixes stay decoupled from English message phrasing.
    fix = diagnostic_data_from_dict(diag.data)
    if fix is None:
      msg = diag.message or ""
      first_line_msg = msg.splitlines()[0] if msg else ""
      code = str(diag.code) if diag.code is not None else ""
      fix = cls._infer_legacy_fix_data(code, msg, first_line_msg)
    match fix:
      case ImmutableVarFix(var_name=var_name):
        return cls._actions_for_immutable_var(
          uri, lines, diag, var_name, ast=ast
        )
      case ImmutableFieldFix(struct_name=struct_name, field_name=field_name):
        return cls._actions_for_immutable_field(
          uri, lines, diag, struct_name, field_name
        )
      case ImmutableMethodFix():
        return cls._actions_for_immutable_method(uri, lines, diag, ast=ast)
      case MoveCopyFix():
        return cls._actions_for_move_copy(uri, lines, diag, fix)
      case ArenaSafeTraitFix(trait_name=trait_name):
        return cls._actions_for_arena_safe_trait(uri, lines, diag, trait_name)
      case NoneTypoFix():
        return cls._actions_for_none_typo(uri, lines, diag)
      case ScopedBorrowFix(root_name=root_name):
        return cls._actions_for_scoped_borrow(uri, lines, diag, root_name)
      case _:
        return []
