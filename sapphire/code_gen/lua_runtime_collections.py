"""Lua 5.1 runtime preamble loader: UTF-8, strings, arrays, maps, iterators.

Key invariants preserved by this externalized Lua runtime:
- ASCII fast-path in UTF-8 helpers avoids offset-table allocation for pure
  ASCII strings while preserving exact code-point indexing for multibyte UTF-8.
- Array/map helpers store `_SP_NONE` for Sapphire `none` elements so `#arr`
  length stays dense and `ipairs`/slices never truncate on `none` values.
- `array.sort` uses an insertion-sort fast path for <= 16 elements and a stable
  bottom-up merge sort for larger arrays, avoiding LuaJIT `table.sort` NYI
  aborts and guaranteeing cross-backend stability with CPython's Timsort.
"""

from __future__ import annotations

from sapphire.code_gen.runtime import load_runtime_asset

_LUA_RUNTIME_COLLECTIONS = load_runtime_asset("lua_runtime_collections.lua")
