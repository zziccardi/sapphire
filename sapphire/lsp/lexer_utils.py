"""Unified lexical scanner for Sapphire comments, strings, and f-strings.

Provides exact character-index masking (preserving line and column offsets for
Quick Fix edits) and cursor-context classification (`is_in_comment_or_string`)
using a single state machine that handles `//` line comments, multi-line
`/* ... */` block comments, `"..."` strings with backslash escapes, and
`f"..."` f-strings with `{{`/`}}` escapes and arbitrarily nested `{ ... }`
interpolation expressions.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field


@dataclass(slots=True)
class _LexState:
  """Mutable state carried across characters and lines by the LSP scanner."""

  mode: str = "code"
  interp_brace_stack: list[int] = field(default_factory=list)


def _advance_code_state(
  text: str, idx: int, ch: str, nxt: str, state: _LexState
) -> tuple[int, bool]:
  """Advances *state* from `code` mode by 1 or 2 characters."""
  if ch == "/" and nxt == "/":
    state.mode = "line_comment"
    return 2, True
  if ch == "/" and nxt == "*":
    state.mode = "block_comment"
    return 2, True
  if ch == "f" and nxt == '"' and (
    idx == 0 or not (text[idx - 1].isalnum() or text[idx - 1] == "_")
  ):
    state.mode = "fstring"
    return 2, True
  if ch == '"':
    state.mode = "string"
    return 1, True
  if ch == "{" and state.interp_brace_stack:
    state.interp_brace_stack[-1] += 1
    return 1, False
  if ch == "}" and state.interp_brace_stack:
    state.interp_brace_stack[-1] -= 1
    if state.interp_brace_stack[-1] == 0:
      state.interp_brace_stack.pop()
      state.mode = "fstring"
      return 1, True
    return 1, False
  return 1, False


def _advance_string_state(
  ch: str, nxt: str, has_next: bool, state: _LexState
) -> tuple[int, bool]:
  """Advances *state* inside a regular `"..."` or `f"..."` string."""
  if ch == "\\" and has_next:
    return (1, True) if nxt == "\n" else (2, True)
  if state.mode == "fstring":
    if (ch == "{" and nxt == "{") or (ch == "}" and nxt == "}"):
      return 2, True
    if ch == "{":
      state.interp_brace_stack.append(1)
      state.mode = "code"
      return 1, True
  if ch == '"':
    state.mode = "code"
    return 1, True
  return (1, False) if ch == "\n" else (1, True)


def _advance_lex_state(
  text: str, idx: int, state: _LexState
) -> tuple[int, bool]:
  """Advances *state* by 1 or 2 characters at *idx*.

  Returns `(step, is_masked)` where `is_masked` is True when the consumed
  character(s) belong to a comment or non-interpolation string text (so code
  searches should mask them with spaces).
  """
  has_next = idx + 1 < len(text)
  ch = text[idx]
  nxt = text[idx + 1] if has_next else ""

  if state.mode == "line_comment":
    if ch == "\n":
      state.mode = "code"
      return 1, False
    return 1, True
  if state.mode == "block_comment":
    if ch == "*" and nxt == "/":
      state.mode = "code"
      return 2, True
    return (1, False) if ch == "\n" else (1, True)
  if state.mode in ("string", "fstring"):
    return _advance_string_state(ch, nxt, has_next, state)
  return _advance_code_state(text, idx, ch, nxt, state)


def mask_document_lines(lines: Sequence[str]) -> list[str]:
  """Masks comments and non-interpolation string text with spaces across
  *lines*, preserving exact character indices on every line and keeping
  `f"..."` interpolation expressions visible as code.
  """
  masked_lines: list[str] = []
  state = _LexState()
  for line_text in lines:
    chars = list(line_text)
    idx = 0
    n = len(chars)
    while idx < n:
      step, masked = _advance_lex_state(line_text, idx, state)
      if masked:
        for offset in range(step):
          if idx + offset < n:
            chars[idx + offset] = " "
      idx += step
    # A line comment always ends at the line boundary.
    if state.mode == "line_comment":
      state.mode = "code"
    masked_lines.append("".join(chars))
  return masked_lines


def mask_comments_and_strings(line_text: str) -> str:
  """Masks comments and string/f-string literals on a single line."""
  return mask_document_lines([line_text])[0]


def is_in_comment_or_string(
  source: str, target_line: int, target_col: int
) -> bool:
  """Returns True if `(1-based target_line, 0-based codepoint target_col)`
  falls inside a comment or non-interpolation string/f-string literal.
  """
  cur_line = 1
  cur_col = 0
  idx = 0
  n = len(source)
  state = _LexState()

  while idx < n:
    if cur_line > target_line or (
      cur_line == target_line and cur_col >= target_col
    ):
      break
    ch = source[idx]
    step, _ = _advance_lex_state(source, idx, state)
    if step == 1 and ch == "\n":
      cur_line += 1
      cur_col = 0
    else:
      cur_col += step
    idx += step

  return state.mode != "code"
