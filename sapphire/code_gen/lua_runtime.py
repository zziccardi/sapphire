"""Lua 5.1 runtime preamble loader for Sapphire.

Assembles the Lua runtime preamble from externalized `.lua` package resources
under `sapphire/code_gen/runtime/`:
- Relative module loader (`lua_runtime_loader.lua`) for nested `.sp` imports.
- Core sentinels, prototypes, CoW, and Arena (`lua_runtime_core.lua`).
- 1-based UTF-8 string, array, map, and iterator helpers
  (`lua_runtime_collections.lua`).
- Smart references, coroutines, and `_sapphire_del` (`lua_runtime_objects.lua`).
- Source-map demangler (`lua_sourcemap_demangler.lua`) and dev hot-reload
  watcher (`lua_dev_reload_watcher.lua`).

Runtime Sentinel Registry (never duck-type user-visible field names):
- `_G._SP_NONE` (`_SP_RT._SP_NONE`): table-identity sentinel for Sapphire `none`
  stored inside Lua arrays/maps/shadow tables (where raw `nil` deletes keys).
- `_G._SP_UNSET` (`_SP_RT._SP_UNSET`): omitted optional-default argument marker.
- `_G._SP_SOME_MT` (`__is_some = true`): metatable tagging `_SP_RT._some(v)`
  nested-optional (`T??`) boxes.
- `_sp_cb = true`: private table key identifying `_SharedRef` control blocks.
- `_G._SP_K_{PROTO,SHADOW,CLASS,PARENT,KEY,TARGET}`: unique table-identity keys
  for prototype/CoW internal slots.
"""

from __future__ import annotations

from sapphire.code_gen.lua_runtime_collections import (
  _LUA_RUNTIME_COLLECTIONS,
)
from sapphire.code_gen.lua_runtime_core import _LUA_RUNTIME_CORE
from sapphire.code_gen.runtime import load_runtime_asset

_LUA_RUNTIME_REFS_AND_CORO = load_runtime_asset("lua_runtime_objects.lua")

LUA_RUNTIME_PREAMBLE = (
  _LUA_RUNTIME_CORE + _LUA_RUNTIME_COLLECTIONS + _LUA_RUNTIME_REFS_AND_CORO
)

LUA_SOURCEMAP_DEMANGLER = load_runtime_asset("lua_sourcemap_demangler.lua")

LUA_DEV_RELOAD_WATCHER = load_runtime_asset("lua_dev_reload_watcher.lua")
