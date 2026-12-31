-- Sapphire Lua Runtime Source Map Demangler & Love2D Error Handler Hook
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
  local _raw_src = _info and _info.source and _info.source:gsub("^@", ""):gsub("\\", "/")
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
  local norm_file = lua_file:gsub("^@", ""):gsub("\\", "/")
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
  local full_text = err_msg .. "\n" .. traceback

  for line in full_text:gmatch("[^\r\n]+") do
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
  return _sp_table.concat(demangled_lines, "\n")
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
  for line in traceback:gmatch("[^\r\n]+") do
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
  return _sp_table.concat(out, "\n")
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
