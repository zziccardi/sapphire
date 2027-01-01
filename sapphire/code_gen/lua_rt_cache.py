"""Lexical Lua `_SP_RT` module-local alias caching pass.

Rewrites hot `_SP_RT._<helper>` references (>= 3 code-position uses in a Lua
module) into module-level `local` aliases so inner loops execute fast upvalue
loads (`UGET`) instead of repeated `_SP_RT` hash-table lookups (`TGETS`).

Uses a target-language lexical scanner rather than regex replacement so
occurrences inside string literals (`"..."`, `'...'`, `[=[...]=]`) or comments
(`--...`, `--[=[...]=]`) are never counted or corrupted.
"""

from __future__ import annotations

HOT_RT_ALIASES: tuple[tuple[str, str], ...] = (
  ("_SP_RT._setmetatable", "_sp_setmt"),
  ("_SP_RT._unwrap_read", "_sp_unw_r"),
  ("_SP_RT._unwrap_shared_ref", "_sp_unw_sr"),
  ("_SP_RT._unwrap_ref", "_sp_unw_ref"),
  ("_SP_RT._proto_get_ro", "_sp_pget_ro"),
  ("_SP_RT._unwrap_opt", "_sp_unw_o"),
  ("_SP_RT._sapphire_array_at_val", "_sp_arr_at"),
  ("_SP_RT._sapphire_array_size", "_sp_arr_sz"),
  ("_SP_RT._sapphire_array_push_val", "_sp_arr_push"),
  ("_SP_RT._sapphire_array_set_val", "_sp_arr_set"),
  ("_SP_RT._sapphire_map_get", "_sp_map_get"),
  ("_SP_RT._sapphire_map_set", "_sp_map_set"),
)


def _is_lua_ident_char(ch: str) -> bool:
  """Returns True if *ch* can appear inside a Lua identifier."""
  return ch.isalnum() or ch == "_"


def _skip_lua_long_bracket(text: str, pos: int) -> int | None:
  """If `text[pos:]` starts a Lua `[=[...]=]` long bracket, returns the index
  immediately after the closing bracket (or `len(text)` if unterminated).
  """
  n = len(text)
  if pos >= n or text[pos] != "[":
    return None
  eq_end = pos + 1
  while eq_end < n and text[eq_end] == "=":
    eq_end += 1
  if eq_end >= n or text[eq_end] != "[":
    return None
  closer = "]" + ("=" * (eq_end - pos - 1)) + "]"
  close_idx = text.find(closer, eq_end + 1)
  return n if close_idx == -1 else close_idx + len(closer)


def scan_lua_rt_refs(
  text: str, alias_map: dict[str, str]
) -> tuple[list[tuple[int, int, str]], dict[str, int]]:
  """Scans *text* skipping Lua strings and comments, returning code-position
  `(start, end, ref)` spans and per-helper counts for *alias_map* keys.
  """
  occurrences: list[tuple[int, int, str]] = []
  counts: dict[str, int] = {}
  n = len(text)
  i = 0
  while i < n:
    ch = text[i]
    if ch in ('"', "'"):
      quote = ch
      i += 1
      while i < n:
        c = text[i]
        if c == "\\":
          i += 2
          continue
        i += 1
        if c == quote:
          break
      continue
    if ch == "-" and i + 1 < n and text[i + 1] == "-":
      long_end = _skip_lua_long_bracket(text, i + 2)
      if long_end is not None:
        i = long_end
      else:
        nl = text.find("\n", i + 2)
        i = n if nl == -1 else nl + 1
      continue
    if ch == "[":
      long_end = _skip_lua_long_bracket(text, i)
      if long_end is not None:
        i = long_end
        continue
    if (
      ch == "_"
      and text.startswith("_SP_RT._", i)
      and (
        i == 0
        or (not _is_lua_ident_char(text[i - 1]) and text[i - 1] != ".")
      )
    ):
      end = i + 8
      while end < n and _is_lua_ident_char(text[end]):
        end += 1
      ref = text[i:end]
      if ref in alias_map:
        occurrences.append((i, end, ref))
        counts[ref] = counts.get(ref, 0) + 1
      i = end
      continue
    i += 1
  return occurrences, counts


def apply_module_local_rt_cache(
  chunks: list[str],
  cache_slot_idx: int,
  *,
  hot_aliases: tuple[tuple[str, str], ...] = HOT_RT_ALIASES,
  min_uses: int = 3,
) -> None:
  """Caches hot `_SP_RT` helpers (>= *min_uses* in user code) as module-level
  locals in *chunks* at *cache_slot_idx*.
  """
  body_text = "".join(chunks[cache_slot_idx + 1 :])
  if "_SP_RT._" not in body_text:
    return
  alias_map = dict(hot_aliases)
  occurrences, counts = scan_lua_rt_refs(body_text, alias_map)
  active_aliases = [
    (full_ref, local_alias)
    for full_ref, local_alias in hot_aliases
    if counts.get(full_ref, 0) >= min_uses
  ]
  if not active_aliases:
    return
  active_map = dict(active_aliases)
  rewritten_parts: list[str] = []
  cursor = 0
  for start, end, full_ref in occurrences:
    local_alias = active_map.get(full_ref)
    if local_alias is None:
      continue
    rewritten_parts.append(body_text[cursor:start])
    rewritten_parts.append(local_alias)
    cursor = end
  rewritten_parts.append(body_text[cursor:])
  chunks[cache_slot_idx + 1 :] = ["".join(rewritten_parts)]
  decls = [
    f"local {local_alias} = {full_ref}"
    for full_ref, local_alias in active_aliases
  ]
  chunks[cache_slot_idx] = "\n".join(decls) + "\n"
