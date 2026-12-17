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

from sapphire.lsp.semantic_tokens import (
  codepoint_span_to_utf16,
  codepoint_to_utf16,
  utf16_to_codepoint,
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


def _cp_range(
  line_idx: int, line_text: str, start_cp: int, length_cp: int
) -> Range:
  start_u16, len_u16 = codepoint_span_to_utf16(line_text, start_cp, length_cp)
  return Range(
    start=Position(line=line_idx, character=start_u16),
    end=Position(line=line_idx, character=start_u16 + len_u16),
  )


def _mask_document_lines(lines: list[str]) -> list[str]:
  """Masks string literals, `//` line comments, and multi-line `/* ... */`
  block comments with spaces across *lines*, preserving exact character indices
  on every line for safe Quick Fix range calculations.
  """
  masked_lines: list[str] = []
  in_block_comment = False
  for line_text in lines:
    chars = list(line_text)
    n = len(chars)
    i = 0
    in_str = False
    while i < n:
      ch = chars[i]
      if in_block_comment:
        if ch == "*" and i + 1 < n and chars[i + 1] == "/":
          chars[i] = " "
          chars[i + 1] = " "
          i += 2
          in_block_comment = False
          continue
        chars[i] = " "
        i += 1
        continue
      if in_str:
        if ch == "\\" and i + 1 < n:
          chars[i] = " "
          chars[i + 1] = " "
          i += 2
          continue
        if ch == '"':
          in_str = False
        chars[i] = " "
        i += 1
        continue
      if ch == '"':
        in_str = True
        chars[i] = " "
        i += 1
        continue
      if ch == "/" and i + 1 < n and chars[i + 1] == "/":
        for j in range(i, n):
          chars[j] = " "
        break
      if ch == "/" and i + 1 < n and chars[i + 1] == "*":
        chars[i] = " "
        chars[i + 1] = " "
        i += 2
        in_block_comment = True
        continue
      i += 1
    masked_lines.append("".join(chars))
  return masked_lines


def _mask_comments_and_strings(line_text: str) -> str:
  """Masks string literals and single-line // or /* */ comments with spaces."""
  return _mask_document_lines([line_text])[0]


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
      for act in cls._actions_for_diagnostic(uri, lines, diag, ast=ast):
        key = (act.title, diag.range.start.line)
        if key not in seen_titles:
          seen_titles.add(key)
          actions.append(act)
    return actions

  @classmethod
  def _actions_for_diagnostic(  # noqa: C901
    cls,
    uri: str,
    lines: list[str],
    diag: Diagnostic,
    *,
    ast: Any | None = None,
  ) -> list[CodeAction]:
    actions: list[CodeAction] = []
    msg = diag.message or ""
    first_line_msg = msg.splitlines()[0] if msg else ""
    code = str(diag.code) if diag.code is not None else ""
    diag_line = diag.range.start.line

    # 1. Immutable variable / param / Arena -> `let` to `var` (or add `var`).
    var_match = re.search(
      r"(?:Cannot (?:assign to|mutate|re-?assign) constant variable "
      r"|Cannot mutate field '[^']+' of constant struct variable "
      r"|Cannot mutate element of constant [a-z]+ variable "
      r"|Cannot (?:call|invoke) mutating method '[^']+' on constant variable "
      r"|Cannot pass constant variable "
      r"|Cannot allocate into constant Arena "
      r"|Arena )'([A-Za-z_][A-Za-z0-9_]*)'",
      first_line_msg,
    )
    if var_match and (
      code in ("E_IMMUTABLE_ASSIGN", "E_ARENA_ESCAPE", "")
      or "constant" in first_line_msg
      or "immutable" in first_line_msg
      or "mutable ('var')" in first_line_msg
    ):
      var_name = var_match.group(1)
      enclosing_fn = (
        _find_enclosing_func_node(ast, diag_line + 1)
        if ast is not None
        else None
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
        actions.append(
          _make_edit_action(
            f"Change 'let {var_name}' to 'var {var_name}'",
            uri,
            _cp_range(l_idx, lines[l_idx], cp_start, 3),
            "var",
            diag,
            is_preferred=True,
          )
        )
      else:
        param_loc = _find_param_decl(lines, var_name, diag_line, ast=ast)
        if param_loc is not None:
          l_idx, cp_start = param_loc
          u16 = codepoint_to_utf16(lines[l_idx], cp_start)
          pos = Position(line=l_idx, character=u16)
          actions.append(
            _make_edit_action(
              f"Make parameter '{var_name}' mutable ('var')",
              uri,
              Range(start=pos, end=pos),
              "var ",
              diag,
              is_preferred=True,
            )
          )

    # 2. Immutable struct/proto field -> change `let <field>` to `var <field>`.
    field_match = re.search(
      r"constant field '([A-Za-z_][A-Za-z0-9_]*)' "
      r"of '([A-Za-z_][A-Za-z0-9_]*)'",
      first_line_msg,
    )
    if field_match:
      field_name, struct_name = field_match.group(1), field_match.group(2)
      field_loc = _find_struct_field_let(lines, struct_name, field_name)
      if field_loc is not None:
        l_idx, cp_start = field_loc
        actions.append(
          _make_edit_action(
            f"Change field 'let {field_name}' to 'var {field_name}'",
            uri,
            _cp_range(l_idx, lines[l_idx], cp_start, 3),
            "var",
            diag,
            is_preferred=True,
          )
        )

    # 3. Mutating `self` inside immutable method -> `func` -> `var func`.
    if (
      "immutable method" in first_line_msg
      or ("mutating method" in first_line_msg
      and "'self'" in first_line_msg)
      or "Cannot assign to field of immutable 'self'" in first_line_msg
      or "Cannot mutate 'self' in non-'var' method" in first_line_msg
    ):
      meth_loc = _find_enclosing_method_func(lines, diag_line, ast=ast)
      if meth_loc is not None:
        l_idx, cp_start = meth_loc
        u16 = codepoint_to_utf16(lines[l_idx], cp_start)
        pos = Position(line=l_idx, character=u16)
        actions.append(
          _make_edit_action(
            "Make method mutable ('var func')",
            uri,
            Range(start=pos, end=pos),
            "var ",
            diag,
            is_preferred=True,
          )
        )

    # 4. Explicit ownership transfer: `move <x>`, `copy <x>`, `<x>.share()`.
    if (
      code == "E_OWNERSHIP_TRANSFER"
      or "Cannot implicitly copy" in first_line_msg
      or "Cannot copy move-only" in first_line_msg
      or "into an owning context" in first_line_msg
    ) and 0 <= diag_line < len(lines):
      line_text = lines[diag_line]
      start_cp = utf16_to_codepoint(line_text, diag.range.start.character)

      move_m = re.search(r"'move ([A-Za-z_][A-Za-z0-9_]*)'", first_line_msg)
      if move_m:
        ident = move_m.group(1)
        loc = _find_expr_ident_on_line(line_text, ident, start_cp)
        if loc is not None:
          u16 = codepoint_to_utf16(line_text, loc[0])
          pos = Position(line=diag_line, character=u16)
          actions.append(
            _make_edit_action(
              f"Insert 'move ' before '{ident}'",
              uri,
              Range(start=pos, end=pos),
              "move ",
              diag,
            )
          )

      copy_m = re.search(r"'copy ([A-Za-z_][A-Za-z0-9_]*)'", first_line_msg)
      if copy_m:
        ident = copy_m.group(1)
        loc = _find_expr_ident_on_line(line_text, ident, start_cp)
        if loc is not None:
          u16 = codepoint_to_utf16(line_text, loc[0])
          pos = Position(line=diag_line, character=u16)
          actions.append(
            _make_edit_action(
              f"Insert 'copy ' before '{ident}'",
              uri,
              Range(start=pos, end=pos),
              "copy ",
              diag,
              is_preferred=not bool(move_m),
            )
          )

      share_m = re.search(
        r"'([A-Za-z_][A-Za-z0-9_]*)\.share\(\)'", first_line_msg
      )
      if share_m:
        ident = share_m.group(1)
        loc = _find_expr_ident_on_line(line_text, ident, start_cp)
        if loc is not None:
          end_u16 = codepoint_to_utf16(line_text, loc[0] + loc[1])
          pos = Position(line=diag_line, character=end_u16)
          actions.append(
            _make_edit_action(
              f"Append '.share()' to '{ident}'",
              uri,
              Range(start=pos, end=pos),
              ".share()",
              diag,
              is_preferred=True,
            )
          )

    # 5. Missing `@arena_safe` on local trait declaration.
    if "@arena_safe" in first_line_msg:
      trait_m = re.search(r"trait '([A-Za-z_][A-Za-z0-9_]*)'", first_line_msg)
      if trait_m:
        trait_name = trait_m.group(1)
        trait_loc = _find_trait_decl_line(lines, trait_name)
        if trait_loc is not None:
          l_idx, indent = trait_loc
          pos = Position(line=l_idx, character=0)
          actions.append(
            _make_edit_action(
              f"Add '@arena_safe' to trait '{trait_name}'",
              uri,
              Range(start=pos, end=pos),
              f"{indent}@arena_safe\n",
              diag,
              is_preferred=True,
            )
          )

    # 6. `null` / `nil` / `None` typo -> replace with `none`.
    if "Did you mean 'none'?" in first_line_msg and 0 <= diag_line < len(lines):
      actions.append(
        _make_edit_action(
          "Replace with 'none'",
          uri,
          diag.range,
          "none",
          diag,
          is_preferred=True,
        )
      )

    # 7. Scoped local borrow freeze -> insert `copy ` in the borrow declaration.
    if code == "E_FROZEN_LVALUE" and diag.related_information:
      copy_hint = re.search(r"'copy ([A-Za-z_][A-Za-z0-9_]*)'", msg)
      if copy_hint:
        root_name = copy_hint.group(1)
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
                u16 = codepoint_to_utf16(b_text, loc[0])
                pos = Position(line=b_line, character=u16)
                actions.append(
                  _make_edit_action(
                    f"Use 'copy {root_name}' in borrow declaration",
                    uri,
                    Range(start=pos, end=pos),
                    "copy ",
                    diag,
                  )
                )
            break

    return actions
