"""Centralized ANTLR error listener and syntax diagnostic formatter for
Sapphire.
"""
import sys
from typing import Any, override

from antlr4.error.ErrorListener import ErrorListener
from antlr4.Token import Token

from sapphire.common.diagnostics import Diagnostic, format_diagnostic


def _find_prev_visible_token_with_index(
  stream: Any, idx: int
) -> tuple[Any | None, int]:
  """Returns `(token, index)` for the nearest non-hidden token before *idx*."""
  prev_idx = idx - 1
  while prev_idx >= 0 and stream.get(prev_idx).channel != 0:
    prev_idx -= 1
  return (stream.get(prev_idx), prev_idx) if prev_idx >= 0 else (None, -1)


def _find_prev_visible_token(stream: Any, idx: int) -> Any | None:
  """Returns the nearest non-hidden token strictly before *idx*, or None."""
  tok, _ = _find_prev_visible_token_with_index(stream, idx)
  return tok


def _find_next_visible_token(stream: Any, idx: int) -> Any | None:
  """Returns the nearest non-hidden token strictly after *idx*, or None."""
  next_idx = idx + 1
  size = len(stream.tokens) if hasattr(stream, "tokens") else 0
  while next_idx < size and stream.get(next_idx).channel != 0:
    next_idx += 1
  return stream.get(next_idx) if next_idx < size else None


def format_syntax_error_message(
  recognizer: Any, offendingSymbol: Any, msg: str
) -> str:
  """Customizes ANTLR syntax error messages for better developer ergonomics."""
  rewritten, _, _, _ = rewrite_syntax_error(
    recognizer, offendingSymbol, 0, 0, msg
  )
  return rewritten


def rewrite_syntax_error(
  recognizer: Any,
  offendingSymbol: Any,
  line: int,
  column: int,
  msg: str,
) -> tuple[str, int, int, int | None]:
  """Rewrites raw ANTLR syntax errors into clearer messages and caret spans.

  Returns `(message, line, column, length_override)`.
  """
  tok_text = (
    offendingSymbol.text
    if isinstance(offendingSymbol, Token) and offendingSymbol.text
    else ""
  )
  prev_tok_obj = None
  prev_idx = -1
  next_tok_obj = None
  stream = None
  if recognizer and isinstance(offendingSymbol, Token):
    try:
      stream = recognizer.getTokenStream()
      if stream and offendingSymbol.tokenIndex is not None:
        prev_tok_obj, prev_idx = _find_prev_visible_token_with_index(
          stream, offendingSymbol.tokenIndex
        )
        next_tok_obj = _find_next_visible_token(
          stream, offendingSymbol.tokenIndex
        )
    except Exception:  # pragma: no cover
      stream = None

  prev_text = prev_tok_obj.text if prev_tok_obj is not None else None
  next_text = next_tok_obj.text if next_tok_obj is not None else None

  # 1. Missing semicolon after closing brace '}' of a `match` expression.
  if (
    stream is not None
    and isinstance(offendingSymbol, Token)
    and offendingSymbol.tokenIndex is not None
    and tok_text != ";"
    and prev_tok_obj is not None
    and prev_text == "}"
  ):
    try:
      depth = 1
      curr = prev_idx - 1
      while curr >= 0 and depth > 0:
        tok = stream.get(curr)
        if tok.channel == 0:
          if tok.text == "}":
            depth += 1
          elif tok.text == "{":
            depth -= 1
        curr -= 1
      if depth == 0:
        search_limit = max(0, curr - 30)
        while curr >= search_limit:
          tok = stream.get(curr)
          if tok.channel != 0:
            curr -= 1
            continue
          if tok.text in (";", "{", "}", "->"):
            break
          if tok.text == "match":
            before_match = _find_prev_visible_token(stream, curr)
            before_text = (
              before_match.text if before_match is not None else None
            )
            if before_text in (
              "=",
              "return",
              "yield",
              "(",
              "[",
              ",",
              "->",
              "?",
              ":",
              "??",
              "&&",
              "||",
              "==",
              "!=",
              "+",
              "-",
              "*",
              "/",
              "%",
              "+=",
              "-=",
              "*=",
              "/=",
              "%=",
            ):
              return (
                "Missing semicolon ';' after closing brace '}' of match "
                "expression. "
                "Match expressions (e.g. in variable declarations or "
                "returns) must end with a semicolon ';' "
                "(e.g. 'let x = match ... };').",
                line,
                column,
                None,
              )
            break
          curr -= 1
    except Exception:  # pragma: no cover
      pass

  # 2. Missing semicolon at end of previous line (`missing ';' at '...'`).
  if (
    msg.startswith("missing ';' at ")
    and prev_tok_obj is not None
    and isinstance(prev_tok_obj.line, int)
    and prev_tok_obj.line > 0
    and line > 0
    and prev_tok_obj.line < line
  ):
    prev_len = len(prev_tok_obj.text or "")
    new_col = prev_tok_obj.column + prev_len
    return (
      f"Expected ';' at end of statement (before '{tok_text}' on line {line}).",
      prev_tok_obj.line,
      new_col,
      1,
    )

  # 3. Cross-language keyword mistakes (`fn`/`def` -> `func`, `class`).
  _decl_start_prev = (None, ";", "{", "}", "static", "var")
  prev2_tok = (
    _find_prev_visible_token(stream, prev_idx)
    if stream is not None and prev_idx >= 0
    else None
  )
  prev2_text = prev2_tok.text if prev2_tok is not None else None
  if (
    prev_text in _decl_start_prev
    and tok_text in ("fn", "def")
    and next_text
    and next_text.isidentifier()
  ):
    return (
      f"Unexpected '{tok_text}'. Use 'func' to declare functions in Sapphire "
      f"(e.g. 'func {next_text}(...)').",
      line,
      column,
      len(tok_text),
    )
  if (
    prev2_text in _decl_start_prev
    and prev_text in ("fn", "def")
    and tok_text
    and tok_text.isidentifier()
  ):
    return (
      f"Unexpected '{prev_text}'. Use 'func' to declare functions in Sapphire "
      f"(e.g. 'func {tok_text}(...)').",
      prev_tok_obj.line if prev_tok_obj and prev_tok_obj.line > 0 else line,
      prev_tok_obj.column if prev_tok_obj else column,
      len(prev_text),
    )
  if (
    prev_text in _decl_start_prev
    and tok_text == "class"
    and next_text
    and next_text.isidentifier()
  ):
    return (
      f"Unexpected 'class'. Use 'struct' (or 'proto') to declare types in "
      f"Sapphire (e.g. 'struct {next_text} {{ ... }}').",
      line,
      column,
      len(tok_text),
    )
  if (
    prev2_text in _decl_start_prev
    and prev_text == "class"
    and tok_text
    and tok_text.isidentifier()
  ):
    return (
      f"Unexpected 'class'. Use 'struct' (or 'proto') to declare types in "
      f"Sapphire (e.g. 'struct {tok_text} {{ ... }}').",
      prev_tok_obj.line if prev_tok_obj and prev_tok_obj.line > 0 else line,
      prev_tok_obj.column if prev_tok_obj else column,
      len(prev_text),
    )

  # 4. Arrow typo `=>` instead of `->` (require adjacent tokens when split).
  def _adjacent(first_tok: Any, second_tok: Any) -> bool:
    return (
      isinstance(first_tok, Token)
      and isinstance(second_tok, Token)
      and first_tok.stop is not None
      and second_tok.start is not None
      and first_tok.stop + 1 == second_tok.start
    )

  if (
    tok_text == "=>"
    or (
      prev_text == "="
      and tok_text == ">"
      and _adjacent(prev_tok_obj, offendingSymbol)
    )
    or (
      tok_text == "="
      and next_text == ">"
      and _adjacent(offendingSymbol, next_tok_obj)
    )
  ):
    return (
      "Unexpected '=>'. Use '->' in Sapphire match arms and function/lambda "
      "signatures.",
      line,
      column,
      None,
    )

  # 5. Missing ':' before function return type (`func foo() int {`).
  if (
    prev_text == ")"
    and next_text == "{"
    and tok_text
    and tok_text.isidentifier()
    and "expecting" in msg
    and "':'" in msg
  ):
    return (
      f"Missing ':' before return type '{tok_text}' "
      f"(e.g. 'func name(): {tok_text} {{').",
      line,
      column,
      len(tok_text),
    )

  # 6. Raw ANTLR expression-starter token dump (`expecting {'clone', ...}`).
  if (
    "expecting {" in msg
    and "'clone'" in msg
    and "'move'" in msg
    and "IDENTIFIER" in msg
  ):
    if prev_text in ("=", "return", "yield", "+=", "-=", "*=", "/=", "%="):
      return (
        f"Expected an expression after '{prev_text}' (found '{tok_text}').",
        line,
        column,
        None,
      )
    return (
      f"Expected an expression before '{tok_text}'.",
      line,
      column,
      None,
    )

  return msg, line, column, None


class CustomErrorListener(ErrorListener):
  """Custom ANTLR error listener to track and report syntax errors."""

  def __init__(
    self,
    file_path: str | None = None,
    source_content: Any | None = None,
    quiet: bool = False,
  ):
    super().__init__()
    self.errors = 0
    self.file_path = file_path
    self.source_content = source_content
    self.quiet = quiet
    self.error_messages = []
    self.diagnostics: list[Diagnostic] = []

  @override
  def syntaxError(self, recognizer, offendingSymbol, line, column, msg, e):
    self.errors += 1
    custom_msg, err_line, err_col, len_override = rewrite_syntax_error(
      recognizer, offendingSymbol, line, column, msg
    )
    tok_text = (
      offendingSymbol.text
      if isinstance(offendingSymbol, Token) and offendingSymbol.text
      else ""
    )
    if len_override is not None:
      length = len_override
    else:
      length = 1 if (not tok_text or tok_text == "<EOF>") else len(tok_text)
    source_content = (
      str(self.source_content) if self.source_content is not None else None
    )
    self.diagnostics.append(
      Diagnostic(
        severity="error",
        code="E_SYNTAX",
        message=custom_msg,
        file_path=self.file_path,
        line=err_line,
        column=err_col,
        length=length,
      )
    )
    diag = format_diagnostic(
      error_type="Syntax Error",
      message=custom_msg,
      file_path=self.file_path,
      line=err_line,
      column=err_col,
      length=length,
      source_content=source_content,
      code="E_SYNTAX",
    )
    self.error_messages.append(diag)
    if not self.quiet:
      print(diag, file=sys.stderr)
