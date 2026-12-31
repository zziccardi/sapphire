local function _sp_install_loader()
  if _G._SP_RELATIVE_LOADER_INSTALLED then return end
  _G._SP_RELATIVE_LOADER_INSTALLED = true
  local loaders = package.searchers or package.loaders
  if not loaders then return end

  local function try_load(modname, cand)
    local f = io.open(cand, "r")
    if not f then return nil end
    f:close()
    local chunk, err = loadfile(cand)
    if chunk then return chunk, cand end
    error(
      "error loading module '" .. modname .. "' from file '"
      .. cand .. "':\n\t" .. tostring(err),
      3
    )
  end

  local function try_dir(modname, dir_prefix, rel_path)
    local chunk, path = try_load(modname, dir_prefix .. rel_path .. ".lua")
    if chunk then return chunk, path end
    return try_load(modname, dir_prefix .. rel_path .. "/init.lua")
  end

  local function relative_loader(modname)
    local rel_path = modname:gsub("%.", "/")
    for level = 2, 20 do
      local info = debug.getinfo(level, "S")
      if info and info.source and info.source:sub(1, 1) == "@" then
        local caller_file = info.source:sub(2)
        local curr_dir = caller_file:match("^(.*[/\\])") or "./"
        while curr_dir and curr_dir ~= "" do
          local chunk, path = try_dir(modname, curr_dir, rel_path)
          if chunk then return chunk, path end
          local parent = curr_dir:match("^(.*[/\\])[^/\\]+[/\\]$")
          if not parent or parent == curr_dir then
            if curr_dir ~= "./" and curr_dir ~= "/"
                and not curr_dir:match("^[A-Za-z]:[\\/]$") then
              local dot_chunk, dot_path = try_dir(modname, "./", rel_path)
              if dot_chunk then return dot_chunk, dot_path end
            end
            break
          end
          curr_dir = parent
        end
      end
    end
    return "\n\tno relative sapphire module found for '" .. modname .. "'"
  end

  table.insert(loaders, 2, relative_loader)
end
_sp_install_loader()
