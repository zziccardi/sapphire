"""Centralized ANTLR error listener and syntax diagnostic formatter for
Sapphire.
"""

import sys
from typing import Any

from antlr4.error.ErrorListener import ErrorListener
from antlr4.Token import Token

from sapphire.common.diagnostics import Diagnostic, format_diagnostic


def format_syntax_error_message(
  recognizer: Any, offendingSymbol: Any, msg: str
) -> str:
  """Customizes ANTLR syntax error messages for better developer ergonomics."""
  if recognizer and isinstance(offendingSymbol, Token):
    try:
      stream = recognizer.getTokenStream()
      if stream:
        idx = offendingSymbol.tokenIndex
        if idx is None:
          return msg
        prev_idx = idx - 1
        while prev_idx >= 0 and stream.get(prev_idx).channel != 0:
          prev_idx -= 1  # pragma: no cover

        if (
          offendingSymbol.text != ";"
          and prev_idx >= 0
          and stream.get(prev_idx).text == "}"
        ):
          depth = 1
          curr = prev_idx - 1
          while curr >= 0 and depth > 0:
            tok = stream.get(curr)
            if tok.channel == 0:
              tok_text = tok.text
              if tok_text == "}":
                depth += 1
              elif tok_text == "{":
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
                # Only suggest a missing semicolon when `match` is in an
                # expression context (not a standalone `match` statement).
                before_match = curr - 1
                while (
                  before_match >= 0 and stream.get(before_match).channel != 0
                ):
                  before_match -= 1
                prev_tok = (
                  stream.get(before_match).text if before_match >= 0 else None
                )
                if prev_tok in (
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
                    "(e.g. 'let x = match ... };')."
                  )
                break
              curr -= 1
    except Exception:  # pragma: no cover
      pass
  return msg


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

  def syntaxError(self, recognizer, offendingSymbol, line, column, msg, e):
    self.errors += 1
    custom_msg = format_syntax_error_message(recognizer, offendingSymbol, msg)
    tok_text = (
      offendingSymbol.text
      if isinstance(offendingSymbol, Token) and offendingSymbol.text
      else ""
    )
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
        line=line,
        column=column,
        length=length,
      )
    )
    diag = format_diagnostic(
      error_type="Syntax Error",
      message=custom_msg,
      file_path=self.file_path,
      line=line,
      column=column,
      length=length,
      source_content=source_content,
      code="E_SYNTAX",
    )
    self.error_messages.append(diag)
    if not self.quiet:
      print(diag, file=sys.stderr)
