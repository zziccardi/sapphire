"""Lua 5.1 runtime preamble for Sapphire.

Provides the embedded runtime header emitted into transpiled Lua modules:
- Relative module loader (`_sp_install_loader`) for nested `.sapphire` imports.
- Coroutine wrapper (`_SapphireCoroutine`), `Arena`, and RAII `_sapphire_del`.
- `SapphireObject` prototype delegation (`__proto__`) using `rawget`/`rawset`
  for per-instance lifecycle flags (`_sapphire_disposed_`) and CoW isolation.
- 1-based array/string/map helpers (`_sapphire_array_*`, `_sapphire_map_*`).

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

# ==========================================
# Sapphire Lua 5.1 Runtime Preamble
# ==========================================

from sapphire.code_gen.lua_runtime_collections import (
  _LUA_RUNTIME_COLLECTIONS,
)
from sapphire.code_gen.lua_runtime_core import _LUA_RUNTIME_CORE

_LUA_RUNTIME_REFS_AND_CORO = """  local function _sapphire_del_proto_val(v, seen)
    if _type(v) ~= "table" or v == _SP_NONE then return end
    if seen[v] then return end
    seen[v] = true
    local vmt = _getmetatable(v)
    if vmt then
      -- Use structural metatable flags (__is_arena/__is_proto/__is_cow) rather
      -- than module-local table identity so cross-module objects always match.
      if vmt.__is_arena or vmt.__is_proto or vmt.__is_cow then return end
      _sapphire_del(v)
      return
    end
    for _, elem in _pairs(v) do
      if _type(elem) == "table" then
        _sapphire_del_proto_val(elem, seen)
      end
    end
  end

  _sapphire_del = function(obj)
    if obj == nil or obj == _SP_NONE or obj == _SP_UNSET then return end
    local t = _type(obj)
    if t == "table" then
      local mt = _getmetatable(obj)
      -- Use structural flags (__is_some, __is_cow, __is_arena) rather than
      -- module-local table identity so disposal works across module boundaries.
      if mt and mt.__is_some then
        _sapphire_del(obj.v)
        return
      end
      if mt and mt.__is_cow then
        return
      end
      if mt and mt.__is_arena then
        obj:destroy()
      elseif mt and mt.__is_proto then
        if _rawget(obj, "_sapphire_disposed_") then return end
        _rawset(obj, "_sapphire_disposed_", true)
        local seen = {}
        if _rawget(obj, _K_PROTO) ~= nil then
          local shadow = _rawget(obj, _K_SHADOW)
          if shadow then
            for _, v in _pairs(shadow) do
              if _type(v) == "table" then
                _sapphire_del_proto_val(v, seen)
              end
            end
          end
        else
          for k, v in _pairs(obj) do
            if k ~= _K_CLASS and k ~= _K_PROTO and k ~= _K_SHADOW and _type(v) == "table" then
              _sapphire_del_proto_val(v, seen)
            end
          end
        end
      elseif mt and mt.__is_ref then
        if _rawget(obj, "_sapphire_disposed_") then return end
        _rawset(obj, "_sapphire_disposed_", true)
        local val = _rawget(obj, "_val")
        _rawset(obj, "_val", nil)
        _sapphire_del(val)
      elseif mt and mt.__is_shared_ref then
        if _rawget(obj, "_sapphire_disposed_") then return end
        _rawset(obj, "_sapphire_disposed_", true)
        local cb = _rawget(obj, "_cb")
        if cb ~= nil then
          cb.strong = cb.strong - 1
          if cb.strong == 0 then
            local val = cb.val
            cb.val = nil
            _sapphire_del(val)
          end
        end
      elseif mt and mt.__is_coroutine then
        if _rawget(obj, "_sapphire_disposed_") then return end
        _rawset(obj, "_sapphire_disposed_", true)
        local retained = _rawget(obj, "_retained")
        if retained ~= nil then
          _rawset(obj, "_retained", nil)
          for i = #retained, 1, -1 do
            _sapphire_del(retained[i])
          end
        end
      elseif mt ~= nil and _type(obj.__del__) == "function" then
        if _rawget(obj, "_sapphire_disposed_") then return end
        _rawset(obj, "_sapphire_disposed_", true)
        obj:__del__()
      elseif mt == nil then
        -- Plain array or map container: snapshot and clear ALL slots before
        -- invoking any element destructor so re-entrant destructors see an
        -- empty container and arrays tear down in LIFO order.
        local items = {}
        local count = 0
        local n = #obj
        for i = 1, n do
          local v = obj[i]
          obj[i] = nil
          if v ~= nil and v ~= _SP_NONE then
            count = count + 1
            items[count] = v
          end
        end
        if _next(obj) ~= nil then
          local keys = {}
          for k in _pairs(obj) do
            keys[#keys + 1] = k
          end
          for i = 1, #keys do
            local k = keys[i]
            local v = obj[k]
            obj[k] = nil
            if v ~= nil and v ~= _SP_NONE then
              count = count + 1
              items[count] = v
            end
          end
        end
        for i = count, 1, -1 do
          _sapphire_del(items[i])
        end
      end
    elseif t == "userdata" then
      local meta = _getmetatable(obj)
      if meta and _type(meta.__del__) == "function" then
        obj:__del__()
      end
    end
  end
  _SP_RT._sapphire_del = _sapphire_del

  local _REF_MT = {
    __is_ref = true,
    __index = function(t, k)
      local inner = _rawget(t, "_val")
      if _type(inner) == "table" then
        local v = inner[k]
        if _type(v) == "function" then
          return function(recv, ...)
            if recv == t then
              return v(inner, ...)
            end
            return v(recv, ...)
          end
        end
        return v
      end
      return nil
    end,
    __newindex = function(t, k, v)
      local inner = _rawget(t, "_val")
      if _type(inner) == "table" then
        inner[k] = v
      end
    end,
  }

  local _Ref = {}
  function _Ref.create(val)
    return _setmetatable({ _val = val }, _REF_MT)
  end
  _SP_RT._Ref = _Ref
  _SP_RT.Ref = _Ref.create

  local _SharedRef = {}
  local _WeakRef = {}

  local function _weak_ref_upgrade(self)
    local cb = _rawget(self, "_cb")
    if cb and cb.strong > 0 then
      cb.strong = cb.strong + 1
      return _SharedRef.create(cb)
    end
    return nil
  end

  local _WEAK_REF_MT = {
    __is_weak_ref = true,
    __eq = function(a, b)
      return _rawget(a, "_cb") == _rawget(b, "_cb")
    end,
    __index = { upgrade = _weak_ref_upgrade },
  }

  function _WeakRef.create(cb)
    return _setmetatable({ _cb = cb }, _WEAK_REF_MT)
  end

  local function _shared_ref_share(self)
    local cb = _rawget(self, "_cb")
    cb.strong = cb.strong + 1
    return _SharedRef.create(cb)
  end

  local function _shared_ref_downgrade(self)
    local cb = _rawget(self, "_cb")
    cb.weak = cb.weak + 1
    return _WeakRef.create(cb)
  end

  local _SHARED_REF_MT = {
    __is_shared_ref = true,
    __eq = function(a, b)
      return _rawget(a, "_cb") == _rawget(b, "_cb")
    end,
    __index = function(t, k)
      if k == "share" then return _shared_ref_share end
      if k == "downgrade" then return _shared_ref_downgrade end
      local cb = _rawget(t, "_cb")
      local inner = cb and cb.val or nil
      if _type(inner) == "table" then
        local v = inner[k]
        if _type(v) == "function" then
          return function(recv, ...)
            if recv == t then
              return v(inner, ...)
            end
            return v(recv, ...)
          end
        end
        return v
      end
      return nil
    end,
    __newindex = function(t, k, v)
      local cb = _rawget(t, "_cb")
      local inner = cb and cb.val or nil
      if _type(inner) == "table" then
        inner[k] = v
      end
    end,
  }

  function _SharedRef.create(target)
    local cb
    local is_tbl = _type(target) == "table"
    local t_mt = is_tbl and _getmetatable(target) or nil
    if t_mt and t_mt.__is_shared_ref then
      cb = _rawget(target, "_cb")
      if cb then cb.strong = cb.strong + 1 end
    elseif is_tbl and _rawget(target, "_sp_cb") == true then
      cb = target
    elseif t_mt and t_mt.__is_ref then
      local val = _rawget(target, "_val")
      _rawset(target, "_sapphire_disposed_", true)
      _rawset(target, "_val", nil)
      cb = { val = val, strong = 1, weak = 0, _sp_cb = true }
    else
      cb = { val = target, strong = 1, weak = 0, _sp_cb = true }
    end
    return _setmetatable({ _cb = cb }, _SHARED_REF_MT)
  end
  _SP_RT._SharedRef = _SharedRef
  _SP_RT._WeakRef = _WeakRef
  _SP_RT.SharedRef = _SharedRef.create
  _SP_RT.WeakRef = _WeakRef.create

  function _SP_RT._sapphire_require_local(mod_path)
    local cache_key = "_sp_mod_" .. mod_path
    if package and package.loaded and package.loaded[cache_key] ~= nil then
      return package.loaded[cache_key]
    end
    local rel_path = mod_path:gsub("%.", "/")
    local chunk, load_err = nil, nil
    if love and love.filesystem and love.filesystem.load then
      local candidate = rel_path .. ".lua"
      if love.filesystem.getInfo and love.filesystem.getInfo(candidate) then
        chunk, load_err = love.filesystem.load(candidate)
      end
    end
    if not chunk and package and package.path then
      for tmpl in package.path:gmatch("[^;]+") do
        local cand = tmpl:gsub("%?", rel_path)
        local f = io and io.open and io.open(cand, "r")
        if f then
          f:close()
          chunk, load_err = loadfile(cand)
          break
        end
      end
    end
    if not chunk then
      if load_err then
        _error(load_err, 2)
      end
      return require(mod_path)
    end
    local res = chunk(mod_path)
    if res == nil then res = true end
    if package and package.loaded then
      package.loaded[cache_key] = res
    end
    return res
  end

  local function _sapphire_string_from(v)
    v = _unwrap_read(v)
    -- Check structural __is_some flag rather than module-local _SOME_MT so
    -- Some wrappers remain recognizable across chunks with separate runtimes.
    while _type(v) == "table" do
      local vmt = _getmetatable(v)
      if not (vmt and vmt.__is_some) then break end
      v = _unwrap_read(v.v)
    end
    if v == nil or v == _SP_NONE then return "None" end
    return _tostring(v)
  end
  _SP_RT._sapphire_string_from = _sapphire_string_from
  _SP_RT._tostring = _sapphire_string_from

  local function _sp_format_scalar(v)
    v = _unwrap_read(v)
    -- Check structural __is_some flag rather than module-local _SOME_MT so
    -- Some wrappers remain recognizable across chunks with separate runtimes.
    while _type(v) == "table" do
      local vmt = _getmetatable(v)
      if not (vmt and vmt.__is_some) then break end
      v = _unwrap_read(v.v)
    end
    if v == nil or v == _SP_NONE then return "None" end
    if _type(v) == "string" then
      return "'" .. v:gsub("\\\\", "\\\\\\\\"):gsub("'", "\\\\'") .. "'"
    end
    return _tostring(v)
  end

  local function _sp_format_collection(val, spec, pos)
    pos = pos or 1
    val = _unwrap_read(val)
    while _type(val) == "table" do
      local vmt = _getmetatable(val)
      if not (vmt and vmt.__is_some) then break end
      val = _unwrap_read(val.v)
    end
    if val == nil or val == _SP_NONE then return "None" end
    if _type(val) ~= "table" then return _tostring(val) end
    local kind = spec:sub(pos, pos)
    local next_pos = pos + 1
    local has_nested = next_pos <= #spec
    local parts = {}
    if kind == "a" then
      for i = 1, #val do
        local elem = val[i]
        if elem == nil or elem == _SP_NONE then
          parts[i] = "None"
        elseif has_nested and _type(elem) == "table" then
          parts[i] = _sp_format_collection(elem, spec, next_pos)
        else
          parts[i] = _sp_format_scalar(elem)
        end
      end
      return "[" .. _tbl_concat(parts, ", ") .. "]"
    elseif kind == "m" then
      local idx = 1
      for k, v in _pairs(val) do
        local kf = _sp_format_scalar(k)
        local vf
        if v == nil or v == _SP_NONE then
          vf = "None"
        elseif has_nested and _type(v) == "table" then
          vf = _sp_format_collection(v, spec, next_pos)
        else
          vf = _sp_format_scalar(v)
        end
        parts[idx] = kf .. ": " .. vf
        idx = idx + 1
      end
      return "{" .. _tbl_concat(parts, ", ") .. "}"
    end
    return _tostring(val)
  end
  _SP_RT._sapphire_format_collection = _sp_format_collection
end
local Arena, Ref, SharedRef, WeakRef = _SP_RT.Arena, _SP_RT.Ref, _SP_RT.SharedRef, _SP_RT.WeakRef
"""

LUA_RUNTIME_PREAMBLE = (
  _LUA_RUNTIME_CORE + _LUA_RUNTIME_COLLECTIONS + _LUA_RUNTIME_REFS_AND_CORO
)


LUA_SOURCEMAP_DEMANGLER = """-- Sapphire Lua Runtime Source Map Demangler & Love2D Error Handler Hook
local _sp_rt = _SP_RT
local _sp_tostring = (_sp_rt and _sp_rt._tostring) or tostring
local _sp_tonumber = (_sp_rt and _sp_rt._tonumber) or tonumber
local _sp_debug = (_sp_rt and _sp_rt._debug) or debug
local _sp_debug_getinfo = (_sp_rt and _sp_rt._debug_getinfo) or (_sp_debug and _sp_debug.getinfo)
local _sp_string = (_sp_rt and _sp_rt._string) or string
local _sp_table = (_sp_rt and _sp_rt._table) or table
local _sp_print = (_sp_rt and _sp_rt._print) or print
local _sp_maps = _G._SP_LINE_MAPS
if not _sp_maps then
  _sp_maps = {}
  _G._SP_LINE_MAPS = _sp_maps
end
-- Strip Lua's leading '@' chunk marker and normalize path separators so
-- Love2D's '@main.lua' registers under 'main.lua' and hot-reloads overwrite
-- the active map in place.
local _sp_chunk_src = nil
if _SP_LINE_MAP then
  local _info = _sp_debug_getinfo and _sp_debug_getinfo(1, "S")
  local _raw_src = _info and _info.source and _info.source:gsub("^@", ""):gsub("\\\\", "/")
  local _src = _raw_src and _raw_src:match("([^/]+%.lua)$")
  if _src then
    _sp_chunk_src = _src
    _sp_maps[_src] = _SP_LINE_MAP
    if _raw_src ~= _src then
      _sp_maps[_raw_src] = _SP_LINE_MAP
    end
  end
end
local function _sapphire_lookup_line(lua_file, line_num)
  local n = _sp_tonumber(line_num)
  if not n or not lua_file then return nil end
  local norm_file = lua_file:gsub("^@", ""):gsub("\\\\", "/")
  local base_file = norm_file:match("([^/]+%.lua)$") or norm_file
  if base_file == "_sapphire_runtime.lua" then return nil end
  local lmap = _sp_maps[norm_file] or _sp_maps[base_file]
  if not lmap and not _sp_chunk_src then
    lmap = _SP_LINE_MAP
  end
  if lmap and lmap[n] then
    return lmap[n], n
  end
  return nil
end

local function _sapphire_demangle_traceback(msg, level)
  local err_msg = _sp_tostring(msg or "Runtime Error")
  local traceback = _sp_debug and _sp_debug.traceback("", level or 2) or ""
  local demangled_lines = {}
  local full_text = err_msg .. "\\n" .. traceback

  for line in full_text:gmatch("[^\\r\\n]+") do
    local cur_line = line
    -- Only match real .lua file frames; skip [love "..."], [C], [string "..."]
    -- and Sapphire's own _sapphire_runtime.lua frames so they are never
    -- mis-attributed to user .sp lines.
    local lua_file, line_num = cur_line:match('([^:%s"%[%]%(%)]+%.lua):(%d+):')
    if line_num and lua_file then
      local info, n = _sapphire_lookup_line(lua_file, line_num)
      if info then
        local sp_info = _sp_string.format("%s:%d: (at %s:%d)", info.file, info.line, lua_file, n)
        if info.text and info.text ~= "" then
          sp_info = sp_info .. " -> `" .. info.text .. "`"
        end
        local safe_sp_info = sp_info:gsub("%%", "%%%%")
        local escaped_file = lua_file:gsub("([%(%)%.%%%+%-%*%?%[%]%^%$])", "%%%1")
        cur_line = cur_line:gsub(escaped_file .. ":" .. line_num .. ":", safe_sp_info, 1)
      end
    end
    _sp_table.insert(demangled_lines, cur_line)
  end
  return _sp_table.concat(demangled_lines, "\\n")
end

-- Formats a concise Sapphire error block for Love2D's crash screen so it does
-- not duplicate Love2D's own raw Lua Traceback section or engine boot frames.
local function _sapphire_format_love_error(msg, level)
  local err_msg = _sp_tostring(msg or "Runtime Error")
  local traceback = _sp_debug and _sp_debug.traceback("", level or 2) or ""
  local msg_file, msg_line, msg_rest = err_msg:match('^([^:%s"%[%]%(%)]+%.lua):(%d+):%s*(.*)$')
  local clean_msg = msg_rest or err_msg
  local top_info, top_lua_file, top_lua_line
  if msg_file and msg_line then
    local info, n = _sapphire_lookup_line(msg_file, msg_line)
    if info then
      top_info, top_lua_file, top_lua_line = info, msg_file, n
    end
  end

  local sp_frames = {}
  for line in traceback:gmatch("[^\\r\\n]+") do
    local lua_file, line_num, rest = line:match('^%s*([^:%s"%[%]%(%)]+%.lua):(%d+):(.*)$')
    if lua_file and line_num then
      local info, n = _sapphire_lookup_line(lua_file, line_num)
      if info then
        local fn_part = (rest or ""):match("^%s*(.-)%s*$")
        _sp_table.insert(sp_frames, {
          info = info,
          lua_file = lua_file,
          lua_line = n,
          fn_part = fn_part,
        })
      end
    end
  end

  if not top_info and #sp_frames > 0 then
    top_info = sp_frames[1].info
    top_lua_file = sp_frames[1].lua_file
    top_lua_line = sp_frames[1].lua_line
  end
  if not top_info then
    return err_msg
  end

  local out = {}
  _sp_table.insert(out, _sp_string.format("%s:%d: %s", top_info.file, top_info.line, clean_msg))
  if #sp_frames <= 1 then
    local fn_part = (#sp_frames == 1 and sp_frames[1].fn_part ~= "") and (sp_frames[1].fn_part .. " ") or ""
    _sp_table.insert(out, _sp_string.format("  %s(at %s:%d)", fn_part, top_lua_file, top_lua_line))
    if top_info.text and top_info.text ~= "" then
      _sp_table.insert(out, "  -> `" .. top_info.text .. "`")
    end
  else
    if top_info.text and top_info.text ~= "" then
      _sp_table.insert(out, "  -> `" .. top_info.text .. "`")
    end
    _sp_table.insert(out, "")
    _sp_table.insert(out, "Sapphire Traceback")
    for i = 1, #sp_frames do
      local fr = sp_frames[i]
      local fn_part = (fr.fn_part ~= "") and (fr.fn_part .. " ") or ""
      _sp_table.insert(out, _sp_string.format("  %s:%d: %s(at %s:%d)", fr.info.file, fr.info.line, fn_part, fr.lua_file, fr.lua_line))
    end
  end
  return _sp_table.concat(out, "\\n")
end

-- In Love2D 11.x love.errorhandler is nil by default (built-in default is
-- love.errhand); in Love2D 12.x love.errorhandler is defined directly.
local _orig_errorhandler = love and (love.errorhandler or love.errhand)
if _orig_errorhandler and not _G._SP_ERRORHANDLER_INSTALLED then
  _G._SP_ERRORHANDLER_INSTALLED = true
  love.errorhandler = function(msg)
    local formatted = _sapphire_format_love_error(msg, 3)
    _sp_print("========================================")
    _sp_print("SAPPHIRE RUNTIME ERROR (Love2D)")
    _sp_print(formatted)
    _sp_print("========================================")
    return _orig_errorhandler(formatted)
  end
end
"""

LUA_DEV_RELOAD_WATCHER = """-- Sapphire Dev Mode: High-Performance Live Hot-Reloading Hook
-- Persist watcher state on _G so reloading main.lua retains last_modified
-- timestamps and registered dependency paths across reloads.
local _SP_DEV_WATCHER = _G._SP_DEV_WATCHER
if not _SP_DEV_WATCHER then
  _SP_DEV_WATCHER = {
    last_modified = {},
    tracked_files = { "main.lua", ".sapphire_reload" },
    poll_interval = 0.1,
    elapsed = 0
  }
  _G._SP_DEV_WATCHER = _SP_DEV_WATCHER
end

function _SP_DEV_WATCHER.register_file(path)
  if not path then return end
  for _, f in ipairs(_SP_DEV_WATCHER.tracked_files) do
    if f == path then return end
  end
  table.insert(_SP_DEV_WATCHER.tracked_files, path)
end

local function _sp_reload_file(file)
  local modname = file:gsub("%.lua$", ""):gsub("/", ".")
  local sp_key = "_sp_mod_" .. modname
  local old_mod = (package and package.loaded)
    and (package.loaded[sp_key] or package.loaded[modname])
  if package and package.loaded then
    package.loaded[modname] = nil
    package.loaded[sp_key] = nil
  end
  local chunk, err = love.filesystem.load(file)
  if chunk then
    local ok, res = pcall(chunk)
    if not ok then
      print("[Sapphire Hot-Reload Error] " .. tostring(res))
    else
      -- Patch existing module export table in place so all importers holding
      -- a local alias immediately observe updated constants and functions.
      if type(old_mod) == "table" and type(res) == "table" and old_mod ~= res then
        for k in pairs(old_mod) do
          if res[k] == nil then old_mod[k] = nil end
        end
        for k, v in pairs(res) do
          old_mod[k] = v
        end
        if package and package.loaded then
          package.loaded[sp_key] = old_mod
          package.loaded[modname] = old_mod
        end
      elseif res ~= nil and file ~= "main.lua" and package and package.loaded then
        package.loaded[sp_key] = res
      end
      print("[Sapphire Hot-Reload] Successfully reloaded " .. file)
    end
  else
    print("[Sapphire Hot-Reload Compile Error] " .. tostring(err))
  end
end

function _SP_DEV_WATCHER.check(dt)
  if not love or not love.filesystem then return end
  _SP_DEV_WATCHER.elapsed = _SP_DEV_WATCHER.elapsed + (dt or 0)
  if _SP_DEV_WATCHER.elapsed < _SP_DEV_WATCHER.poll_interval then return end
  _SP_DEV_WATCHER.elapsed = 0

  -- Track files reloaded in this tick so mtime polling and .sapphire_reload
  -- never trigger a duplicate reload on the same save.
  local reloaded = {}

  -- 1. Reload modified dependency modules first so their export tables are
  -- patched in place before main.lua reloads and runs @on_reload hooks.
  for _, file in ipairs(_SP_DEV_WATCHER.tracked_files) do
    if file ~= ".sapphire_reload" and file ~= "main.lua" and not reloaded[file] then
      local info = love.filesystem.getInfo(file)
      if info and info.modtime then
        if _SP_DEV_WATCHER.last_modified[file] and _SP_DEV_WATCHER.last_modified[file] ~= info.modtime then
          _SP_DEV_WATCHER.last_modified[file] = info.modtime
          reloaded[file] = true
          _sp_reload_file(file)
        else
          _SP_DEV_WATCHER.last_modified[file] = info.modtime
        end
      end
    end
  end

  -- 2. Check direct signal trigger file (.sapphire_reload)
  local sig_info = love.filesystem.getInfo(".sapphire_reload")
  if sig_info and sig_info.modtime then
    if _SP_DEV_WATCHER.last_modified[".sapphire_reload"] and _SP_DEV_WATCHER.last_modified[".sapphire_reload"] ~= sig_info.modtime then
      _SP_DEV_WATCHER.last_modified[".sapphire_reload"] = sig_info.modtime
      local content, _ = love.filesystem.read(".sapphire_reload")
      if content then
        for target_file in content:gmatch("[^\\r\\n]+") do
          local clean_file = target_file:match("^%s*(.-)%s*$")
          if clean_file and clean_file ~= "" and not reloaded[clean_file] then
            reloaded[clean_file] = true
            local f_info = love.filesystem.getInfo(clean_file)
            if f_info and f_info.modtime then
              _SP_DEV_WATCHER.last_modified[clean_file] = f_info.modtime
            end
            _sp_reload_file(clean_file)
          end
        end
      end
    else
      _SP_DEV_WATCHER.last_modified[".sapphire_reload"] = sig_info.modtime
    end
  end

  -- 3. Check main.lua directly if it was not already reloaded via .sapphire_reload
  if not reloaded["main.lua"] then
    local info = love.filesystem.getInfo("main.lua")
    if info and info.modtime then
      if _SP_DEV_WATCHER.last_modified["main.lua"] and _SP_DEV_WATCHER.last_modified["main.lua"] ~= info.modtime then
        _SP_DEV_WATCHER.last_modified["main.lua"] = info.modtime
        _sp_reload_file("main.lua")
      else
        _SP_DEV_WATCHER.last_modified["main.lua"] = info.modtime
      end
    end
  end
end
"""
