"""Centralized ANTLR error listener and syntax diagnostic formatter for
Sapphire.
"""
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from antlr4.error.ErrorListener import ErrorListener
from antlr4.Token import Token

from sapphire.common.diagnostics import Diagnostic, format_diagnostic

type SyntaxRewriteResult = tuple[str, int, int, int | None]

_MATCH_EXPR_PREFIX_TOKENS = frozenset(
  {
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
  }
)
_DECL_START_PREV_TOKENS = (None, ";", "{", "}", "static", "var")
_EXPR_AFTER_TOKENS = frozenset(
  {"=", "return", "yield", "+=", "-=", "*=", "/=", "%="}
)


@dataclass(slots=True)
class _SyntaxErrorContext:
  """Normalized token-stream window around a raw ANTLR syntax error."""

  offending_symbol: Any
  line: int
  column: int
  msg: str
  tok_text: str
  stream: Any
  prev_tok: Any
  prev_idx: int
  prev_text: str | None
  next_tok: Any
  next_text: str | None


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


def _tokens_adjacent(first_tok: Any, second_tok: Any) -> bool:
  return (
    isinstance(first_tok, Token)
    and isinstance(second_tok, Token)
    and first_tok.stop is not None
    and second_tok.start is not None
    and first_tok.stop + 1 == second_tok.start
  )


def _rewrite_missing_match_semicolon(
  ctx: _SyntaxErrorContext,
) -> SyntaxRewriteResult | None:
  """Detects a missing `;` after the closing `}` of a `match` expression."""
  if (
    ctx.stream is None
    or not isinstance(ctx.offending_symbol, Token)
    or ctx.offending_symbol.tokenIndex is None
    or ctx.tok_text == ";"
    or ctx.prev_tok is None
    or ctx.prev_text != "}"
  ):
    return None
  try:
    depth = 1
    curr = ctx.prev_idx - 1
    while curr >= 0 and depth > 0:
      tok = ctx.stream.get(curr)
      if tok.channel == 0:
        if tok.text == "}":
          depth += 1
        elif tok.text == "{":
          depth -= 1
      curr -= 1
    if depth != 0:
      return None
    search_limit = max(0, curr - 30)
    while curr >= search_limit:
      tok = ctx.stream.get(curr)
      if tok.channel != 0:
        curr -= 1
        continue
      if tok.text in (";", "{", "}", "->"):
        return None
      if tok.text == "match":
        before_match = _find_prev_visible_token(ctx.stream, curr)
        before_text = before_match.text if before_match is not None else None
        if before_text in _MATCH_EXPR_PREFIX_TOKENS:
          return (
            "Missing semicolon ';' after closing brace '}' of match "
            "expression. "
            "Match expressions (e.g. in variable declarations or "
            "returns) must end with a semicolon ';' "
            "(e.g. 'let x = match ... };').",
            ctx.line,
            ctx.column,
            None,
          )
        return None
      curr -= 1
  except Exception:  # pragma: no cover
    return None
  return None


def _rewrite_prev_line_missing_semicolon(
  ctx: _SyntaxErrorContext,
) -> SyntaxRewriteResult | None:
  """Points `missing ';' at ...` back to the end of the previous line."""
  if (
    ctx.msg.startswith("missing ';' at ")
    and ctx.prev_tok is not None
    and isinstance(ctx.prev_tok.line, int)
    and ctx.prev_tok.line > 0
    and ctx.line > 0
    and ctx.prev_tok.line < ctx.line
  ):
    prev_len = len(ctx.prev_tok.text or "")
    new_col = ctx.prev_tok.column + prev_len
    return (
      f"Expected ';' at end of statement (before '{ctx.tok_text}' on line "
      f"{ctx.line}).",
      ctx.prev_tok.line,
      new_col,
      1,
    )
  return None


def _rewrite_cross_language_keyword(
  ctx: _SyntaxErrorContext,
) -> SyntaxRewriteResult | None:
  """Suggests Sapphire keywords for common `fn`/`def`/`class`/`const`/etc."""
  prev2_tok = (
    _find_prev_visible_token(ctx.stream, ctx.prev_idx)
    if ctx.stream is not None and ctx.prev_idx >= 0
    else None
  )
  prev2_text = prev2_tok.text if prev2_tok is not None else None
  prev_line = (
    ctx.prev_tok.line if ctx.prev_tok and ctx.prev_tok.line > 0 else ctx.line
  )
  prev_col = ctx.prev_tok.column if ctx.prev_tok else ctx.column

  # Match `<kw> <ident>` whether the parser flagged `<kw>` or `<ident>`.
  candidates = (
    (ctx.prev_text, ctx.tok_text, ctx.next_text, ctx.line, ctx.column),
    (prev2_text, ctx.prev_text, ctx.tok_text, prev_line, prev_col),
  )
  for before, kw, name, line, col in candidates:
    if before not in _DECL_START_PREV_TOKENS:
      continue
    if not (name and name.isidentifier()):
      continue
    if kw in ("fn", "def", "function"):
      return (
        f"Unexpected '{kw}'. Use 'func' to declare functions in "
        f"Sapphire (e.g. 'func {name}(...)').",
        line,
        col,
        len(kw),
      )
    if kw == "class":
      return (
        f"Unexpected 'class'. Use 'struct' (or 'proto') to declare types in "
        f"Sapphire (e.g. 'struct {name} {{ ... }}').",
        line,
        col,
        len(kw),
      )
  return None


def _rewrite_cross_language_stmt_keyword(
  ctx: _SyntaxErrorContext,
) -> SyntaxRewriteResult | None:
  """Suggests Sapphire idioms for foreign `const`/`switch`/`new` keywords."""
  prev2_tok = (
    _find_prev_visible_token(ctx.stream, ctx.prev_idx)
    if ctx.stream is not None and ctx.prev_idx >= 0
    else None
  )
  prev2_text = prev2_tok.text if prev2_tok is not None else None
  line = (
    ctx.prev_tok.line if ctx.prev_tok and ctx.prev_tok.line > 0 else ctx.line
  )
  col = ctx.prev_tok.column if ctx.prev_tok else ctx.column

  if (
    prev2_text in _DECL_START_PREV_TOKENS
    and ctx.prev_text == "const"
    and ctx.tok_text
    and ctx.tok_text.isidentifier()
  ):
    return (
      f"Unexpected 'const'. Use 'let' to declare immutable bindings in "
      f"Sapphire (e.g. 'let {ctx.tok_text} = ...;').",
      line,
      col,
      len(ctx.prev_text),
    )

  if (
    prev2_text in _DECL_START_PREV_TOKENS
    and ctx.prev_text == "switch"
    and ctx.tok_text
  ):
    return (
      "Unexpected 'switch'. Use 'match' for pattern matching in Sapphire "
      "(e.g. 'match value { ... }').",
      line,
      col,
      len(ctx.prev_text),
    )

  if (
    ctx.prev_text == "new"
    and ctx.tok_text
    and ctx.tok_text.isidentifier()
    and prev2_text in _EXPR_AFTER_TOKENS | {"(", "[", ",", "->"}
  ):
    return (
      f"Unexpected 'new'. Sapphire does not use 'new'; construct "
      f"'{ctx.tok_text}' with '{ctx.tok_text} {{ ... }}' or "
      f"'{ctx.tok_text}(...)' (if '__init__' is defined).",
      line,
      col,
      len(ctx.prev_text),
    )
  return None


def _rewrite_strict_equality_typo(
  ctx: _SyntaxErrorContext,
) -> SyntaxRewriteResult | None:
  """Detects `===` or `!==` typos from JS/TS."""
  if (
    ctx.tok_text == "="
    and ctx.prev_text in ("==", "!=")
    and _tokens_adjacent(ctx.prev_tok, ctx.offending_symbol)
  ):
    bad = f"{ctx.prev_text}="
    good = ctx.prev_text
    return (
      f"Unexpected '{bad}'. Sapphire is statically typed; use '{good}' "
      "instead.",
      ctx.prev_tok.line if ctx.prev_tok and ctx.prev_tok.line > 0 else ctx.line,
      ctx.prev_tok.column if ctx.prev_tok else ctx.column,
      len(bad),
    )
  return None


_OPENER_TO_CLOSER = {"{": "}", "(": ")", "[": "]"}
_CLOSER_TO_OPENER = {"}": "{", ")": "(", "]": "["}


def _rewrite_unclosed_delimiter_eof(
  ctx: _SyntaxErrorContext,
) -> SyntaxRewriteResult | None:
  """Detects unclosed `{`, `(`, or `[` when the parser hits `<EOF>`."""
  if ctx.tok_text != "<EOF>":
    return None
  for closer, opener in _CLOSER_TO_OPENER.items():
    if f"missing '{closer}' at '<EOF>'" in ctx.msg:
      return (
        f"Unclosed '{opener}': reached end of file before finding matching "
        f"'{closer}'.",
        ctx.line,
        ctx.column,
        1,
      )
  if ctx.stream is None or not isinstance(ctx.offending_symbol, Token):
    return None
  end_idx = ctx.offending_symbol.tokenIndex
  if end_idx is None:
    return None
  stack: list[str] = []
  for idx in range(end_idx):
    tok = ctx.stream.get(idx)
    if tok.channel != 0:
      continue
    if tok.text in _OPENER_TO_CLOSER:
      stack.append(tok.text)
    elif (
      tok.text in _CLOSER_TO_OPENER
      and stack
      and stack[-1] == _CLOSER_TO_OPENER[tok.text]
    ):
      stack.pop()
  if stack:
    opener = stack[-1]
    closer = _OPENER_TO_CLOSER[opener]
    return (
      f"Unclosed '{opener}': reached end of file before finding matching "
      f"'{closer}'.",
      ctx.line,
      ctx.column,
      1,
    )
  return None


def _rewrite_fat_arrow_typo(
  ctx: _SyntaxErrorContext,
) -> SyntaxRewriteResult | None:
  """Detects `=>` typos where Sapphire expects `->`."""
  if (
    ctx.tok_text == "=>"
    or (
      ctx.prev_text == "="
      and ctx.tok_text == ">"
      and _tokens_adjacent(ctx.prev_tok, ctx.offending_symbol)
    )
    or (
      ctx.tok_text == "="
      and ctx.next_text == ">"
      and _tokens_adjacent(ctx.offending_symbol, ctx.next_tok)
    )
  ):
    return (
      "Unexpected '=>'. Use '->' in Sapphire match arms and function/lambda "
      "signatures.",
      ctx.line,
      ctx.column,
      None,
    )
  return None


def _rewrite_missing_return_colon(
  ctx: _SyntaxErrorContext,
) -> SyntaxRewriteResult | None:
  """Detects `func foo() int {` missing `:` before the return type."""
  if (
    ctx.prev_text == ")"
    and ctx.next_text == "{"
    and ctx.tok_text
    and ctx.tok_text.isidentifier()
    and "expecting" in ctx.msg
    and "':'" in ctx.msg
  ):
    return (
      f"Missing ':' before return type '{ctx.tok_text}' "
      f"(e.g. 'func name(): {ctx.tok_text} {{').",
      ctx.line,
      ctx.column,
      len(ctx.tok_text),
    )
  return None


def _rewrite_expected_expression(
  ctx: _SyntaxErrorContext,
) -> SyntaxRewriteResult | None:
  """Replaces noisy ANTLR expression-starter token dumps with concise text."""
  if (
    "expecting {" in ctx.msg
    and "'clone'" in ctx.msg
    and "'move'" in ctx.msg
    and "IDENTIFIER" in ctx.msg
  ):
    if ctx.prev_text in _EXPR_AFTER_TOKENS:
      return (
        f"Expected an expression after '{ctx.prev_text}' "
        f"(found '{ctx.tok_text}').",
        ctx.line,
        ctx.column,
        None,
      )
    return (
      f"Expected an expression before '{ctx.tok_text}'.",
      ctx.line,
      ctx.column,
      None,
    )
  return None


_SYNTAX_ERROR_REWRITE_RULES: tuple[
  Callable[[_SyntaxErrorContext], SyntaxRewriteResult | None], ...
] = (
  _rewrite_missing_match_semicolon,
  _rewrite_prev_line_missing_semicolon,
  _rewrite_cross_language_keyword,
  _rewrite_cross_language_stmt_keyword,
  _rewrite_strict_equality_typo,
  _rewrite_unclosed_delimiter_eof,
  _rewrite_fat_arrow_typo,
  _rewrite_missing_return_colon,
  _rewrite_expected_expression,
)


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
) -> SyntaxRewriteResult:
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

  ctx = _SyntaxErrorContext(
    offending_symbol=offendingSymbol,
    line=line,
    column=column,
    msg=msg,
    tok_text=tok_text,
    stream=stream,
    prev_tok=prev_tok_obj,
    prev_idx=prev_idx,
    prev_text=prev_tok_obj.text if prev_tok_obj is not None else None,
    next_tok=next_tok_obj,
    next_text=next_tok_obj.text if next_tok_obj is not None else None,
  )
  for rule in _SYNTAX_ERROR_REWRITE_RULES:
    rewritten = rule(ctx)
    if rewritten is not None:
      return rewritten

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
