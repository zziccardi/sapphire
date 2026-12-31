"""Core compiler diagnostic model and source-line formatting utilities.

Provides the structured `Diagnostic` dataclass, typed quick-fix payloads, and
plain-text snippet formatting shared across the parser, semantic analyzer, LSP,
and CLI. Terminal styling and CLI-specific presentation live in
`sapphire.cli.diagnostics`.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class ImmutableVarFix:
  """Quick-fix metadata for converting an immutable binding/param to `var`."""

  var_name: str

  def to_dict(self) -> dict[str, Any]:
    return {"kind": "immutable_var", "var_name": self.var_name}


@dataclass(frozen=True, slots=True)
class ImmutableFieldFix:
  """Quick-fix metadata for converting an immutable struct/proto field."""

  struct_name: str
  field_name: str

  def to_dict(self) -> dict[str, Any]:
    return {
      "kind": "immutable_field",
      "struct_name": self.struct_name,
      "field_name": self.field_name,
    }


@dataclass(frozen=True, slots=True)
class ImmutableMethodFix:
  """Quick-fix metadata for marking an enclosing method `var func`."""

  def to_dict(self) -> dict[str, Any]:
    return {"kind": "immutable_method"}


@dataclass(frozen=True, slots=True)
class MoveCopyFix:
  """Quick-fix metadata for inserting `move`, `copy`, or `.share()`."""

  var_name: str
  allow_move: bool = False
  allow_copy: bool = False
  allow_share: bool = False

  def to_dict(self) -> dict[str, Any]:
    return {
      "kind": "move_copy",
      "var_name": self.var_name,
      "allow_move": self.allow_move,
      "allow_copy": self.allow_copy,
      "allow_share": self.allow_share,
    }


@dataclass(frozen=True, slots=True)
class ArenaSafeTraitFix:
  """Quick-fix metadata for adding `@arena_safe` to a trait declaration."""

  trait_name: str

  def to_dict(self) -> dict[str, Any]:
    return {"kind": "arena_safe_trait", "trait_name": self.trait_name}


@dataclass(frozen=True, slots=True)
class NoneTypoFix:
  """Quick-fix metadata for replacing `null`/`nil`/`None` with `none`."""

  def to_dict(self) -> dict[str, Any]:
    return {"kind": "none_typo"}


@dataclass(frozen=True, slots=True)
class ScopedBorrowFix:
  """Quick-fix metadata for inserting `copy ` in a frozen borrow binding."""

  root_name: str

  def to_dict(self) -> dict[str, Any]:
    return {"kind": "scoped_borrow", "root_name": self.root_name}


type DiagnosticData = (
  ImmutableVarFix
  | ImmutableFieldFix
  | ImmutableMethodFix
  | MoveCopyFix
  | ArenaSafeTraitFix
  | NoneTypoFix
  | ScopedBorrowFix
)


def diagnostic_data_from_dict(raw: Any) -> DiagnosticData | None:
  """Deserializes a JSON-RPC `Diagnostic.data` dict back to `DiagnosticData`."""
  if isinstance(
    raw,
    (
      ImmutableVarFix,
      ImmutableFieldFix,
      ImmutableMethodFix,
      MoveCopyFix,
      ArenaSafeTraitFix,
      NoneTypoFix,
      ScopedBorrowFix,
    ),
  ):
    return raw
  if not isinstance(raw, dict):
    return None
  kind = raw.get("kind")
  if kind == "immutable_var" and isinstance(raw.get("var_name"), str):
    return ImmutableVarFix(var_name=raw["var_name"])
  if (
    kind == "immutable_field"
    and isinstance(raw.get("struct_name"), str)
    and isinstance(raw.get("field_name"), str)
  ):
    return ImmutableFieldFix(
      struct_name=raw["struct_name"], field_name=raw["field_name"]
    )
  if kind == "immutable_method":
    return ImmutableMethodFix()
  if kind == "move_copy" and isinstance(raw.get("var_name"), str):
    return MoveCopyFix(
      var_name=raw["var_name"],
      allow_move=bool(raw.get("allow_move", False)),
      allow_copy=bool(raw.get("allow_copy", False)),
      allow_share=bool(raw.get("allow_share", False)),
    )
  if kind == "arena_safe_trait" and isinstance(raw.get("trait_name"), str):
    return ArenaSafeTraitFix(trait_name=raw["trait_name"])
  if kind == "none_typo":
    return NoneTypoFix()
  if kind == "scoped_borrow" and isinstance(raw.get("root_name"), str):
    return ScopedBorrowFix(root_name=raw["root_name"])
  return None


@dataclass(slots=True)
class RelatedSpan:
  """Secondary source location providing context for a diagnostic."""

  message: str
  file_path: str | None = None
  line: int | None = None
  column: int | None = None
  length: int | None = None

  def to_dict(self) -> dict[str, Any]:
    """Serializes the secondary span to a JSON-compatible dictionary."""
    return {
      "message": self.message,
      "file": self.file_path,
      "line": self.line,
      "column": self.column,
      "length": self.length,
    }


@dataclass(slots=True)
class Diagnostic:
  """Structured compiler or tooling diagnostic."""

  severity: str
  message: str
  file_path: str | None = None
  line: int | None = None
  column: int | None = None
  length: int | None = None
  hint: str | None = None
  code: str | None = None
  related: list[RelatedSpan] = field(default_factory=list)
  tags: list[str] = field(default_factory=list)
  data: DiagnosticData | None = None

  def to_dict(self) -> dict[str, Any]:
    """Serializes the diagnostic to a JSON-compatible dictionary."""
    out: dict[str, Any] = {
      "severity": self.severity,
      "code": self.code,
      "message": self.message,
      "hint": self.hint,
      "file": self.file_path,
      "line": self.line,
      "column": self.column,
      "length": self.length,
    }
    if self.related:
      out["related"] = [r.to_dict() for r in self.related]
    if self.tags:
      out["tags"] = list(self.tags)
    if self.data is not None:
      out["data"] = self.data.to_dict()
    return out


@lru_cache(maxsize=64)
def _read_file_lines_cached(
  path_str: str, mtime_ns: int, size: int
) -> tuple[str, ...]:
  """Reads and caches all lines of a source file keyed by (path, mtime, size).
  """
  del mtime_ns, size
  with Path(path_str).open(encoding="utf-8", errors="replace") as f:
    return tuple(f.readlines())


def get_source_line(
  lineno: int,
  *,
  file_path: str | Path | None = None,
  source_text: str | None = None,
  source_lines: Sequence[str] | None = None,
) -> str | None:
  """Reads a 1-indexed line from explicit source lines, text, or a file path.

  Args:
    lineno: 1-indexed line number to retrieve.
    file_path: Optional path to a source file on disk.
    source_text: Optional raw multi-line source string.
    source_lines: Optional pre-split sequence of source lines.

  Returns:
    The requested line, or None if out of bounds or unreadable.
  """
  if lineno < 1:
    return None

  if source_lines is not None:
    if 1 <= lineno <= len(source_lines):
      return source_lines[lineno - 1]
    return None

  if source_text is not None:
    lines = re.split(r"\r\n|\n|\r", source_text)
    if 1 <= lineno <= len(lines):
      return lines[lineno - 1]
    return None

  if file_path is not None:
    path = Path(file_path)
    try:
      stat = path.stat()
      if not path.is_file():
        return None
      cached_lines = _read_file_lines_cached(
        str(path), stat.st_mtime_ns, stat.st_size
      )
      if 1 <= lineno <= len(cached_lines):
        return cached_lines[lineno - 1]
    except (OSError, UnicodeDecodeError):
      return None

  return None


def _render_source_snippet(
  line: int,
  column: int | None,
  length: int | None,
  file_path: str | None,
  source_content: str | Sequence[str] | None,
  indent: str = "  ",
) -> list[str]:
  """Renders a source line and caret underline for a diagnostic span."""
  if isinstance(source_content, str):
    raw_line = get_source_line(line, source_text=source_content)
  elif source_content is not None:
    raw_line = get_source_line(line, source_lines=source_content)
  elif file_path:
    raw_line = get_source_line(line, file_path=file_path)
  else:
    raw_line = None

  if raw_line is None:
    return []

  # Strip line endings before column slicing so past-EOL columns do not
  # shift carets past the end of the displayed line.
  clean_line = raw_line.rstrip("\r\n")
  # Expand tabs to 4 spaces to maintain column alignment in terminal
  expanded_line = clean_line.expandtabs(4)
  line_str = str(line)
  out = [f"{indent}Line {line_str}:  {expanded_line}"]

  indent_pad = " " * (len(line_str) + 8)
  if column is not None and column >= 0:
    prefix_before_col = clean_line[:column].expandtabs(4)
    col_offset = len(prefix_before_col)

    caret_span = length if (length is not None and length > 0) else 1
    available_chars = max(1, len(expanded_line) - col_offset)
    caret_span = min(caret_span, available_chars)

    out.append(f"{indent}{indent_pad}{' ' * col_offset}{'^' * caret_span}")
  else:
    indent_len = len(expanded_line) - len(expanded_line.lstrip())
    stripped_len = max(1, len(expanded_line.strip()))
    out.append(f"{indent}{indent_pad}{' ' * indent_len}{'^' * stripped_len}")
  return out


def format_diagnostic(
  error_type: str,
  message: str,
  file_path: str | None = None,
  line: int | None = None,
  column: int | None = None,
  length: int | None = None,
  source_content: str | Sequence[str] | None = None,
  hint: str | None = None,
  code: str | None = None,
  related: Sequence[RelatedSpan] | None = None,
) -> str:
  """Formats a diagnostic with source snippet, line numbers, and carets (^).

  Args:
    error_type: Diagnostic prefix (e.g. 'Syntax Error', 'Semantic Error').
    message: Main diagnostic message text.
    file_path: Optional filename or file path.
    line: Optional 1-indexed line number.
    column: Optional 0-indexed column offset within the line.
    length: Optional token/expression character length for caret span.
    source_content: Optional raw multi-line source string or sequence of lines.
    hint: Optional actionable fix-it hint displayed after the caret underline.
    code: Optional stable error code displayed as `[CODE]` in the header.
    related: Optional secondary spans displayed as `Note:` entries.

  Returns:
    Formatted multi-line diagnostic string.
  """
  lines_out = []

  loc_parts = []
  if file_path:
    loc_parts.append(Path(file_path).name)
  if line and line > 0:
    if column is not None and column >= 0:
      loc_parts.append(f"{line}:{column}")
    else:
      loc_parts.append(str(line))

  prefix = f"{error_type} [{code}]" if code else error_type
  if loc_parts:
    loc_str = ":".join(loc_parts)
    header = f"{prefix}: {loc_str} - {message}"
  else:
    header = f"{prefix}: {message}"

  lines_out.append(header)

  if line and line > 0:
    lines_out.extend(
      _render_source_snippet(line, column, length, file_path, source_content)
    )

  if related:
    for rel in related:
      rel_loc_parts = []
      if rel.file_path:
        rel_loc_parts.append(Path(rel.file_path).name)
      if rel.line and rel.line > 0:
        if rel.column is not None and rel.column >= 0:
          rel_loc_parts.append(f"{rel.line}:{rel.column}")
        else:
          rel_loc_parts.append(str(rel.line))
      if rel_loc_parts:
        lines_out.append(f"  Note: {rel.message} ({':'.join(rel_loc_parts)})")
      else:
        lines_out.append(f"  Note: {rel.message}")
      if rel.line and rel.line > 0:
        rel_src = (
          source_content
          if (rel.file_path is None or rel.file_path == file_path)
          else None
        )
        lines_out.extend(
          _render_source_snippet(
            rel.line,
            rel.column,
            rel.length,
            rel.file_path or file_path,
            rel_src,
            indent="    ",
          )
        )

  if hint:
    lines_out.append(f"  Hint: {hint}")

  return "\n".join(lines_out)


def suggest_close_match(
  name: str, candidates: Iterable[str], *, cutoff: float = 0.65
) -> str | None:
  """Returns the closest matching candidate name for a typo, or None."""
  if not name:
    return None
  include_dunder = name.startswith("__")
  pool = sorted(
    {
      cand
      for cand in candidates
      if cand and cand != name and (include_dunder or not cand.startswith("__"))
    }
  )
  if not pool:
    return None
  matches = difflib.get_close_matches(name, pool, n=1, cutoff=cutoff)
  return matches[0] if matches else None


def format_did_you_mean_hint(
  name: str, candidates: Iterable[str], *, cutoff: float = 0.65
) -> str | None:
  """Returns a `'Did you mean ...?'` hint string when a close match exists."""
  suggestion = suggest_close_match(name, candidates, cutoff=cutoff)
  return f"Did you mean '{suggestion}'?" if suggestion else None


# Curated cross-language synonym hints for built-in types whose idiomatic
# Sapphire method names are too far in edit distance for difflib matching
# (e.g. `.len()` -> `.size()`, `.get_mut()` -> `if var ?=`).
_SHARED_COLLECTION_SYNONYMS: dict[str, str] = {
  "len": "Sapphire uses '.size()' to get the length.",
  "length": "Sapphire uses '.size()' to get the length.",
  "count": "Sapphire uses '.size()' to get the length.",
  "is_empty": "Sapphire uses '.empty()' to check if a value is empty.",
  "isEmpty": "Sapphire uses '.empty()' to check if a value is empty.",
}

_BUILTIN_MEMBER_SYNONYMS: dict[str, dict[str, str]] = {
  "Array": {
    **_SHARED_COLLECTION_SYNONYMS,
    "append": "Sapphire uses '.push(value)' to append to an array.",
    "push_back": "Sapphire uses '.push(value)' to append to an array.",
    "add": "Sapphire uses '.push(value)' to append to an array.",
    "includes": "Sapphire uses '.contains(value)' to check membership.",
    "has": "Sapphire uses '.contains(value)' to check membership.",
    "get_mut": (
      "Sapphire has no '.get_mut()'; mutate in place with "
      "'arr[i].method()' or 'if var v ?= arr.get(i) { ... }'."
    ),
    "extend": "Append elements in a loop with '.push(item)'.",
  },
  "Map": {
    **_SHARED_COLLECTION_SYNONYMS,
    "get_mut": (
      "Sapphire has no '.get_mut()'; mutate entries in place with "
      "'if var v ?= map.get(k) { ... }'."
    ),
    "contains_key": "Sapphire uses '.contains(key)' to check map membership.",
    "has_key": "Sapphire uses '.contains(key)' to check map membership.",
    "hasKey": "Sapphire uses '.contains(key)' to check map membership.",
    "has": "Sapphire uses '.contains(key)' to check map membership.",
    "delete": "Sapphire uses '.remove(key)' to delete a map entry.",
    "erase": "Sapphire uses '.remove(key)' to delete a map entry.",
    "pop": "Sapphire uses '.remove(key)' to delete a map entry.",
    "set": "Assign directly with 'map[key] = value;' or call '.insert(k, v)'.",
    "put": "Assign directly with 'map[key] = value;' or call '.insert(k, v)'.",
    "setdefault": (
      "Sapphire uses '.get_or_insert(key, default)' or "
      "'if var v ?= map.get(k) { ... } else { map[k] = ...; }'."
    ),
    "entry": (
      "Sapphire uses '.get_or_insert(key, default)' or "
      "'if var v ?= map.get(k) { ... } else { map[k] = ...; }'."
    ),
  },
  "String": {
    **_SHARED_COLLECTION_SYNONYMS,
    "substr": "Sapphire uses '.slice(start, end)' for UTF-8 character slicing.",
    "substring": (
      "Sapphire uses '.slice(start, end)' for UTF-8 character slicing."
    ),
    "trim": "Sapphire uses '.strip()' to remove surrounding whitespace.",
    "to_lowercase": "Sapphire uses '.lower()'.",
    "toLowerCase": "Sapphire uses '.lower()'.",
    "to_uppercase": "Sapphire uses '.upper()'.",
    "toUpperCase": "Sapphire uses '.upper()'.",
    "startswith": "Sapphire uses '.starts_with(prefix)'.",
    "startsWith": "Sapphire uses '.starts_with(prefix)'.",
    "endswith": "Sapphire uses '.ends_with(suffix)'.",
    "endsWith": "Sapphire uses '.ends_with(suffix)'.",
    "includes": "Sapphire uses '.contains(sub)'.",
    "indexOf": "Sapphire uses '.find(sub)' (returns 'int?').",
    "index": "Sapphire uses '.find(sub)' (returns 'int?').",
    "parse": (
      "Sapphire uses '.to_int()', '.to_float()', or '.to_bool()' "
      "(returning optionals)."
    ),
  },
  "Coroutine": {
    "next": "Sapphire uses '.step()' to advance a coroutine.",
    "resume": "Sapphire uses '.step()' to advance a coroutine.",
    "done": "Sapphire uses '.is_done()' to check coroutine completion.",
    "is_finished": "Sapphire uses '.is_done()' to check coroutine completion.",
  },
}

_CROSS_LANGUAGE_IDENT_HINTS: dict[str, str] = {
  "len": (
    "Sapphire has no global 'len()'; call '.size()' on arrays, maps, "
    "or strings."
  ),
  "str": (
    "Sapphire has no global 'str()'; use an f-string like 'f\"{value}\"' "
    "or 'String.from(...)'."
  ),
  "True": "Sapphire uses lowercase boolean literals 'true' and 'false'.",
  "False": "Sapphire uses lowercase boolean literals 'true' and 'false'.",
}


def format_builtin_member_hint(
  owner: str, member: str, candidates: Iterable[str]
) -> str | None:
  """Returns a cross-language synonym hint or typo hint for a missing member."""
  synonym_table = _BUILTIN_MEMBER_SYNONYMS.get(owner)
  if synonym_table is not None:
    synonym_hint = synonym_table.get(member)
    if synonym_hint is not None:
      return synonym_hint
  return format_did_you_mean_hint(member, candidates)


def format_cross_language_ident_hint(name: str) -> str | None:
  """Returns a recovery hint for common foreign-language bare identifiers."""
  return _CROSS_LANGUAGE_IDENT_HINTS.get(name)
