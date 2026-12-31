  local function _sapphire_del_proto_val(v, seen)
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

  function _SP_RT._sapphire_require_extern(mod_path, fallback_name)
    local ok, mod_or_err = _pcall(require, mod_path)
    if ok then
      return mod_or_err
    end
    local msg = _tostring(mod_or_err)
    -- Only fall back to an ambient global on Lua's standard module-not-found
    -- error (matching Python's `except ImportError: pass`); propagate syntax
    -- or runtime errors inside an existing host Lua module immediately.
    if _str_find(msg, "module '" .. mod_path .. "' not found:", 1, true) then
      if fallback_name ~= nil then
        return _G[fallback_name]
      end
      return nil
    end
    _error(mod_or_err, 2)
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
      return "'" .. v:gsub("\\", "\\\\"):gsub("'", "\\'") .. "'"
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
