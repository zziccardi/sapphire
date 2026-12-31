-- Sapphire Dev Mode: High-Performance Live Hot-Reloading Hook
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
        for target_file in content:gmatch("[^\r\n]+") do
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
