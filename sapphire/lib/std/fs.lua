-- Standard library filesystem module for Sapphire (Lua target)

local fs_mod = {}
local _io = io
local _os = os
local _string = string
local _type = type
local _utf8 = require("std.utf8")

-- POSIX errno values returned by Lua 5.1/LuaJIT `io.open`/`file:read` on Linux
-- and macOS (matched alongside error strings for portable fallback).
local _EACCES = 13
local _ENOTDIR = 20
local _EISDIR = 21

local function _is_valid_path(path)
  if _type(path) ~= "string" then
    return false
  end
  if _string.find(path, "\0", 1, true) ~= nil then
    return false
  end
  return true
end

local function _has_err(err, msg)
  return err ~= nil and _string.find(err, msg, 1, true) ~= nil
end

function fs_mod.read_file(path)
  if not _is_valid_path(path) then
    return nil
  end
  local f = _io.open(path, "rb")
  if not f then
    return nil
  end
  local content = f:read("*a")
  f:close()
  if content == nil or _utf8.size(content) == nil then
    return nil
  end
  return content
end

function fs_mod.write_file(path, content)
  if not _is_valid_path(path) or _type(content) ~= "string" then
    return false
  end
  local f = _io.open(path, "wb")
  if not f then
    return false
  end
  local ok = f:write(content)
  local closed = f:close()
  return ok ~= nil and ok ~= false and closed ~= nil and closed ~= false
end

-- Pure Lua 5.1 lacks `stat()`, so probe directory status via `io.open`:
-- opening a directory succeeds on Linux (`f:read(0)` then fails with EISDIR)
-- or fails directly with EISDIR/EACCES; on EACCES, probing `<path>/.` yields
-- ENOTDIR for a regular file vs EACCES/EISDIR/handle for a directory.
local function _is_directory(path)
  local f, err, code = _io.open(path, "rb")
  if f ~= nil then
    local ok, rerr, rcode = f:read(0)
    f:close()
    return ok == nil and (rcode == _EISDIR or _has_err(rerr, "Is a directory"))
  end
  if code == _EISDIR or _has_err(err, "Is a directory") then
    return true
  end
  if code == _EACCES or _has_err(err, "Permission denied") then
    local df, derr, dcode = _io.open(path .. "/.", "rb")
    if df ~= nil then
      df:close()
      return true
    end
    if dcode == _ENOTDIR or _has_err(derr, "Not a directory") then
      return false
    end
    local perm_or_dir = dcode == _EACCES or dcode == _EISDIR
    return perm_or_dir or _has_err(derr, "Permission denied") or _has_err(derr, "Is a directory")
  end
  return false
end

function fs_mod.remove_file(path)
  if not _is_valid_path(path) then
    return false
  end
  if _is_directory(path) then
    return false
  end
  if _os and _os.remove then
    local ok = _os.remove(path)
    return ok ~= nil and ok ~= false
  end
  return false
end

function fs_mod.exists(path)
  if not _is_valid_path(path) then
    return false
  end
  local f, err, code = _io.open(path, "rb")
  if f ~= nil then
    f:close()
    return true
  end
  local known_err = code == _EACCES or code == _EISDIR
  return known_err or _has_err(err, "Permission denied") or _has_err(err, "Is a directory")
end

return fs_mod
