-- Standard library filesystem module for Sapphire (Lua target)

local fs_mod = {}
local _io = io
local _os = os
local _string = string
local _type = type

local function _is_valid_path(path)
  if _type(path) ~= "string" then
    return false
  end
  if _string.find(path, "\0", 1, true) ~= nil then
    return false
  end
  return true
end

local function _is_valid_utf8(s)
  local i = 1
  local len = #s
  while i <= len do
    local b1 = _string.byte(s, i)
    if b1 <= 0x7F then
      i = i + 1
    elseif b1 >= 0xC2 and b1 <= 0xDF then
      if i + 1 > len then return false end
      local b2 = _string.byte(s, i + 1)
      if b2 < 0x80 or b2 > 0xBF then return false end
      i = i + 2
    elseif b1 >= 0xE0 and b1 <= 0xEF then
      if i + 2 > len then return false end
      local b2, b3 = _string.byte(s, i + 1, i + 2)
      if b2 < 0x80 or b2 > 0xBF or b3 < 0x80 or b3 > 0xBF then
        return false
      end
      if b1 == 0xE0 and b2 < 0xA0 then return false end
      if b1 == 0xED and b2 > 0x9F then return false end
      i = i + 3
    elseif b1 >= 0xF0 and b1 <= 0xF4 then
      if i + 3 > len then return false end
      local b2, b3, b4 = _string.byte(s, i + 1, i + 3)
      if b2 < 0x80 or b2 > 0xBF or b3 < 0x80 or b3 > 0xBF or b4 < 0x80 or b4 > 0xBF then
        return false
      end
      if b1 == 0xF0 and b2 < 0x90 then return false end
      if b1 == 0xF4 and b2 > 0x8F then return false end
      i = i + 4
    else
      return false
    end
  end
  return true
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
  if content == nil or not _is_valid_utf8(content) then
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

local function _is_directory(path)
  local f, err, code = _io.open(path, "rb")
  if f ~= nil then
    local ok, rerr, rcode = f:read(0)
    f:close()
    if ok == nil and (rcode == 21 or (rerr and _string.find(rerr, "Is a directory", 1, true))) then
      return true
    end
    return false
  end
  if code == 21 or (err and _string.find(err, "Is a directory", 1, true)) then
    return true
  end
  if code == 13 or (err and _string.find(err, "Permission denied", 1, true)) then
    local df, derr, dcode = _io.open(path .. "/.", "rb")
    if df ~= nil then
      df:close()
      return true
    end
    if dcode == 20 or (derr and _string.find(derr, "Not a directory", 1, true)) then
      return false
    end
    if dcode == 13 or dcode == 21 or (derr and (
      _string.find(derr, "Permission denied", 1, true) or
      _string.find(derr, "Is a directory", 1, true)
    )) then
      return true
    end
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
  if err and (_string.find(err, "Permission denied", 1, true) or
              _string.find(err, "Is a directory", 1, true) or
              code == 13 or code == 21) then
    return true
  end
  return false
end

return fs_mod
