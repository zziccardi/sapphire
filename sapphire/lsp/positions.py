"""Shared UTF-16 / Unicode code-point coordinate utilities for the Sapphire LSP.

Coordinate invariant:
- ANTLR4 and Sapphire AST spans store 1-based line numbers and 0-based Unicode
  code-point columns (`len(str)` indices).
- LSP positions (`lsprotocol.types.Position`) use 0-based line numbers and
  0-based UTF-16 code-unit offsets (BMP characters count as 1 unit; non-BMP
  characters such as emoji above U+FFFF count as 2 surrogate units).
- Columns beyond EOL are preserved by adding the excess past `len(line_text)`
  (past-EOL padding) so caret/diagnostic columns at EOF or trailing newlines
  never collapse onto the last character of the line.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from lsprotocol.types import Position, Range


def codepoint_to_utf16(line_text: str, cp_col: int) -> int:
  """Converts a 0-based Unicode code-point column to an LSP UTF-16 offset."""
  if not line_text or cp_col <= 0:
    return max(0, cp_col)
  prefix = line_text[:cp_col]
  # Preserve past-EOL offsets by padding any columns past `len(line_text)`.
  extra = max(0, cp_col - len(line_text))
  return (len(prefix.encode("utf-16-le")) // 2) + extra


def utf16_to_codepoint(line_text: str, utf16_col: int) -> int:
  """Converts an LSP 0-based UTF-16 offset to a Unicode code-point column."""
  if not line_text or utf16_col <= 0:
    return max(0, utf16_col)
  units = 0
  for idx, ch in enumerate(line_text):
    if units >= utf16_col:
      return idx
    units += 2 if ord(ch) > 0xFFFF else 1
  return len(line_text) + max(0, utf16_col - units)


def codepoint_span_to_utf16(
  line_text: str, start_cp: int, length_cp: int
) -> tuple[int, int]:
  """Converts a `(start_cp, length_cp)` span to UTF-16 `(start_u16, len_u16)`.
  """
  start_u16 = codepoint_to_utf16(line_text, start_cp)
  end_u16 = codepoint_to_utf16(line_text, start_cp + max(0, length_cp))
  return start_u16, max(0, end_u16 - start_u16)


def to_utf16_col(
  doc_lines: Sequence[str] | None, line_0: int, cp_col: int
) -> int:
  """Converts *cp_col* on 0-based *line_0* to UTF-16 if *doc_lines* has it."""
  if doc_lines is not None and 0 <= line_0 < len(doc_lines):
    return codepoint_to_utf16(doc_lines[line_0], cp_col)
  return max(0, cp_col)


def cp_range(
  line_0: int, line_text: str, start_cp: int, length_cp: int
) -> Range:
  """Builds an LSP UTF-16 `Range` for a single-line code-point span."""
  start_u16, len_u16 = codepoint_span_to_utf16(line_text, start_cp, length_cp)
  return Range(
    start=Position(line=line_0, character=start_u16),
    end=Position(line=line_0, character=start_u16 + len_u16),
  )


def get_doc_line(ls: Any, uri: str, line_1based: int) -> str | None:
  """Returns the 1-based line text for *uri* from the workspace if available."""
  try:
    workspace = getattr(ls, "workspace", None)
    if workspace is None:
      return None
    doc = workspace.get_text_document(uri)
    source = getattr(doc, "source", None)
    if isinstance(source, str):
      lines = source.splitlines()
      if 0 <= line_1based - 1 < len(lines):
        return lines[line_1based - 1]
  except Exception:  # pragma: no cover
    return None
  return None
