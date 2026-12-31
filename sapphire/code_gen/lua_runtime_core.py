"""Core Lua 5.1 runtime preamble loader: loader, sentinels, CoW, proto, Arena.

Key invariants preserved by this externalized Lua runtime:
- `_G._SP_RT` singleton: shared across all modules so LuaJIT sees identical
  function prototypes and never re-allocates closures per `require`.
- `_SP_RT._SP_NONE` sentinel: represents Sapphire `none` inside Lua arrays,
  maps, and proto overrides because raw `nil` creates Lua table holes (`#t`).
- Lua 5.1 compatibility: avoids Lua 5.3+ `math.type`/`//`, normalizes `-0.0`
  with `+ 0` in integer helpers, and uses `rawget`/`rawset` for own-table
  lifecycle flags (`_sapphire_disposed_`, `_arena_owners`).
"""

from __future__ import annotations

from sapphire.code_gen.runtime import load_runtime_asset

_LUA_RUNTIME_HEADER = """-- Sapphire Lua 5.1 Runtime Header
-- Reuse a VM-wide _G._SP_RT singleton when already initialized so separate
-- modules (including standalone leaf builds) share identical function
-- prototypes for LuaJIT trace sharing and never allocate duplicate closures.
local _SP_RT = _G._SP_RT
if not _SP_RT then
  _SP_RT = {}
  _G._SP_RT = _SP_RT
"""

LUA_RELATIVE_LOADER = load_runtime_asset("lua_runtime_loader.lua")


def _indent_lua_block(source: str) -> str:
  return (
    "\n".join(("  " + line) if line else "" for line in source.splitlines())
    + "\n"
  )


_LUA_RUNTIME_CORE = (
  _LUA_RUNTIME_HEADER
  + _indent_lua_block(LUA_RELATIVE_LOADER)
  + "\n"
  + load_runtime_asset("lua_runtime_core.lua")
)
