"""Core Lua 5.1 runtime preamble: loader, sentinels, CoW, proto, Arena.

Key invariants preserved by this embedded Lua runtime:
- `_G._SP_RT` singleton: shared across all modules so LuaJIT sees identical
  function prototypes and never re-allocates closures per `require`.
- `_SP_RT._SP_NONE` sentinel: represents Sapphire `none` inside Lua arrays,
  maps, and proto overrides because raw `nil` creates Lua table holes (`#t`).
- Lua 5.1 compatibility: avoids Lua 5.3+ `math.type`/`//`, normalizes `-0.0`
  with `+ 0` in integer helpers, and uses `rawget`/`rawset` for own-table
  lifecycle flags (`_sapphire_disposed_`, `_arena_owners`).
"""

_LUA_RUNTIME_CORE = """-- Sapphire Lua 5.1 Runtime Header
-- Reuse a VM-wide _G._SP_RT singleton when already initialized so separate
-- modules (including standalone leaf builds) share identical function
-- prototypes for LuaJIT trace sharing and never allocate duplicate closures.
local _SP_RT = _G._SP_RT
if not _SP_RT then
  _SP_RT = {}
  _G._SP_RT = _SP_RT
  local function _sp_install_loader()
    if _G._SP_RELATIVE_LOADER_INSTALLED then return end
    _G._SP_RELATIVE_LOADER_INSTALLED = true
    local loaders = package.searchers or package.loaders
    if not loaders then return end

    local function relative_loader(modname)
      local rel_path = modname:gsub("%.", "/")
      for level = 2, 20 do
        local info = debug.getinfo(level, "S")
        if info and info.source and info.source:sub(1, 1) == "@" then
          local caller_file = info.source:sub(2)
          local curr_dir = caller_file:match("^(.*[/\\\\])") or "./"
          while curr_dir and curr_dir ~= "" do
            local cand1 = curr_dir .. rel_path .. ".lua"
            local cand2 = curr_dir .. rel_path .. "/init.lua"
            local f = io.open(cand1, "r")
            if f then
              f:close()
              local chunk, err = loadfile(cand1)
              if chunk then return chunk, cand1 else error("error loading module '" .. modname .. "' from file '" .. cand1 .. "':\\n\\t" .. tostring(err), 3) end
            end
            f = io.open(cand2, "r")
            if f then
              f:close()
              local chunk, err = loadfile(cand2)
              if chunk then return chunk, cand2 else error("error loading module '" .. modname .. "' from file '" .. cand2 .. "':\\n\\t" .. tostring(err), 3) end
            end
            local parent = curr_dir:match("^(.*[/\\\\])[^/\\\\]+[/\\\\]$")
            if not parent or parent == curr_dir then
              if curr_dir ~= "./" and curr_dir ~= "/" and not curr_dir:match("^[A-Za-z]:[\\\\/]$") then
                local f_dot1 = io.open("./" .. rel_path .. ".lua", "r")
                if f_dot1 then
                  f_dot1:close()
                  local chunk, err = loadfile("./" .. rel_path .. ".lua")
                  if chunk then return chunk, "./" .. rel_path .. ".lua" else error("error loading module '" .. modname .. "' from file './" .. rel_path .. ".lua':\\n\\t" .. tostring(err), 3) end
                end
                local f_dot2 = io.open("./" .. rel_path .. "/init.lua", "r")
                if f_dot2 then
                  f_dot2:close()
                  local chunk, err = loadfile("./" .. rel_path .. "/init.lua")
                  if chunk then return chunk, "./" .. rel_path .. "/init.lua" else error("error loading module '" .. modname .. "' from file './" .. rel_path .. "/init.lua':\\n\\t" .. tostring(err), 3) end
                end
              end
              break
            end
            curr_dir = parent
          end
        end
      end
      return "\\n\\tno relative sapphire module found for '" .. modname .. "'"
    end

    table.insert(loaders, 2, relative_loader)
  end
  _sp_install_loader()

  local _type = type
  local _getmetatable = getmetatable
  local _setmetatable = setmetatable
  local _rawget = rawget
  local _rawset = rawset
  local _pairs = pairs
  local _ipairs = ipairs
  local _next = next
  local _select = select
  local _tostring = tostring
  local _tonumber = tonumber
  local _error = error
  local _pcall = pcall
  local _assert = assert
  local _print = print
  local _math = math
  local _math_floor = math.floor
  local _math_ceil = math.ceil
  local _math_fmod = math.fmod
  local _math_huge = math.huge
  local _string = string
  local _str_byte = string.byte
  local _str_find = string.find
  local _str_sub = string.sub
  local _str_lower = string.lower
  local _str_upper = string.upper
  local _table = table
  local _tbl_concat = table.concat
  local _tbl_sort = table.sort
  local _tbl_remove = table.remove
  local _tbl_insert = table.insert
  local _unpack = table.unpack or unpack
  local _coroutine = coroutine
  local _co_create = coroutine.create
  local _co_resume = coroutine.resume
  local _co_status = coroutine.status
  local _co_yield = coroutine.yield
  local _debug = debug
  local _debug_getinfo = debug and debug.getinfo or nil
  _SP_RT._type = _type
  _SP_RT._getmetatable = _getmetatable
  _SP_RT._setmetatable = _setmetatable
  _SP_RT._rawget = _rawget
  _SP_RT._rawset = _rawset
  _SP_RT._pairs = _pairs
  _SP_RT._ipairs = _ipairs
  _SP_RT._next = _next
  _SP_RT._select = _select
  _SP_RT._tostring = _tostring
  _SP_RT._tonumber = _tonumber
  _SP_RT._error = _error
  _SP_RT._pcall = _pcall
  _SP_RT._assert = _assert
  _SP_RT._print = _print
  _SP_RT._math = _math
  _SP_RT._string = _string
  _SP_RT._str_lower = _str_lower
  _SP_RT._str_upper = _str_upper
  _SP_RT._str_find = _str_find
  _SP_RT._table = _table
  _SP_RT._unpack = _unpack
  _SP_RT._coroutine = _coroutine
  _SP_RT._co_yield = _co_yield
  _SP_RT._debug = _debug
  _SP_RT._debug_getinfo = _debug_getinfo

  _G._SP_NONE = _G._SP_NONE or {}
  _G._SP_UNSET = _G._SP_UNSET or {}
  _G._SP_K_PROTO = _G._SP_K_PROTO or {}
  _G._SP_K_SHADOW = _G._SP_K_SHADOW or {}
  _G._SP_K_CLASS = _G._SP_K_CLASS or {}
  _G._SP_K_PARENT = _G._SP_K_PARENT or {}
  _G._SP_K_KEY = _G._SP_K_KEY or {}
  _G._SP_K_TARGET = _G._SP_K_TARGET or {}
  local _SP_NONE = _G._SP_NONE
  local _SP_UNSET = _G._SP_UNSET
  local _K_PROTO = _G._SP_K_PROTO
  local _K_SHADOW = _G._SP_K_SHADOW
  local _K_CLASS = _G._SP_K_CLASS
  local _K_PARENT = _G._SP_K_PARENT
  local _K_KEY = _G._SP_K_KEY
  local _K_TARGET = _G._SP_K_TARGET
  _SP_RT._SP_NONE = _SP_NONE
  _SP_RT._SP_UNSET = _SP_UNSET

  local function _wrap_opt(v)
    if v == nil then return _SP_NONE end
    return v
  end
  local function _unwrap_opt(v)
    if v == _SP_NONE then return nil end
    return v
  end
  _SP_RT._wrap_opt = _wrap_opt
  _SP_RT._unwrap_opt = _unwrap_opt

  local function _unwrap_cow_slow(obj)
    while _type(obj) == "table" do
      local mt = _getmetatable(obj)
      if mt and mt.__get_active then
        obj = mt.__get_active(obj)
      else
        return obj
      end
    end
    return obj
  end

  local function _unwrap_cow(obj)
    if _type(obj) ~= "table" then return obj end
    local mt = _getmetatable(obj)
    if not mt or not mt.__get_active then return obj end
    return _unwrap_cow_slow(obj)
  end
  _SP_RT._unwrap_cow = _unwrap_cow

  local function _unwrap_read_slow(obj)
    while _type(obj) == "table" do
      local mt = _getmetatable(obj)
      if mt and mt.__get_active then
        obj = mt.__get_active(obj)
      elseif mt and mt.__is_ref then
        obj = _rawget(obj, "_val")
      elseif mt and mt.__is_shared_ref then
        local cb = _rawget(obj, "_cb")
        if cb then obj = cb.val else obj = nil end
      else
        return obj
      end
    end
    return obj
  end

  local function _unwrap_read(obj)
    if _type(obj) ~= "table" or _getmetatable(obj) == nil then
      return obj
    end
    return _unwrap_read_slow(obj)
  end

  local function _unwrap_write_slow(obj)
    while _type(obj) == "table" do
      local mt = _getmetatable(obj)
      if mt and mt.__ensure_cow then
        obj = mt.__ensure_cow(obj)
      elseif mt and mt.__is_ref then
        obj = _rawget(obj, "_val")
      elseif mt and mt.__is_shared_ref then
        local cb = _rawget(obj, "_cb")
        if cb then obj = cb.val else obj = nil end
      else
        return obj
      end
    end
    return obj
  end

  local function _unwrap_write(obj)
    if _type(obj) ~= "table" or _getmetatable(obj) == nil then
      return obj
    end
    return _unwrap_write_slow(obj)
  end
  _SP_RT._unwrap_read = _unwrap_read
  _SP_RT._unwrap_write = _unwrap_write

  _G._SP_SOME_MT = _G._SP_SOME_MT or { __is_some = true }
  local _SOME_MT = _G._SP_SOME_MT
  local function _some(v)
    return _setmetatable({ v = v }, _SOME_MT)
  end
  _SP_RT._some = _some

  local function _retain_shared_ref(v)
    if _type(v) ~= "table" then return v end
    local mt = _getmetatable(v)
    if mt then
      if mt.__is_shared_ref then return v:share() end
      if mt.__is_some then return _some(_retain_shared_ref(v.v)) end
    end
    return v
  end
  _SP_RT._retain_shared_ref = _retain_shared_ref

  local _Coroutine = { __is_coroutine = true }
  _Coroutine.__index = _Coroutine

  function _Coroutine.create(fn, ...)
    local args = { ... }
    local n = _select("#", ...)
    local retained = nil
    for i = 1, n do
      local a = args[i]
      local ra = _retain_shared_ref(a)
      if ra ~= a then
        args[i] = ra
        if not retained then retained = {} end
        retained[#retained + 1] = ra
      end
    end
    local self = _setmetatable({}, _Coroutine)
    self._fn = fn
    self._args = args
    self._n = n
    self._retained = retained
    self._done = false
    self:reset()
    return self
  end

  function _Coroutine:step(...)
    if self._done then
      return nil
    end
    local co = self._co
    if not co or _co_status(co) == "dead" then
      self._done = true
      return nil
    end
    local ok, val = _co_resume(co, ...)
    if not ok then
      _error(val)
    end
    if _co_status(co) == "dead" then
      self._done = true
    end
    return val
  end

  function _Coroutine:step_opt(...)
    if self._done then
      return nil
    end
    local co = self._co
    if not co or _co_status(co) == "dead" then
      self._done = true
      return nil
    end
    local ok, val = _co_resume(co, ...)
    if not ok then
      _error(val)
    end
    if _co_status(co) == "dead" then
      self._done = true
      return nil
    end
    return _some(val)
  end

  function _Coroutine:is_done()
    if self._done then
      return true
    end
    local co = self._co
    if co and _co_status(co) == "dead" then
      self._done = true
      return true
    end
    return false
  end

  function _Coroutine:reset()
    local fn = self._fn
    local args = self._args
    local n = self._n or #args
    self._co = _co_create(function()
      return fn(_unpack(args, 1, n))
    end)
    self._done = false
  end
  _SP_RT._Coroutine = _Coroutine

  local _sapphire_del
  local _arena_owners = _setmetatable({}, { __mode = "k" })
  local Arena = { __is_arena = true }
  Arena.__index = Arena

  function Arena.init()
    local self = _setmetatable({}, Arena)
    self.objects = {}
    return self
  end

  function Arena:register(obj)
    if _type(obj) == "table" then
      local prev = _arena_owners[obj]
      if prev and prev ~= self then
        local prev_objs = prev.objects
        for i = 1, #prev_objs do
          if prev_objs[i] == obj then
            _tbl_remove(prev_objs, i)
            break
          end
        end
      end
      if prev ~= self then
        local objs = self.objects
        objs[#objs + 1] = obj
        _arena_owners[obj] = self
      end
    end
    return obj
  end

  function Arena:destroy()
    if _rawget(self, "_sapphire_disposed_") then
      return
    end
    _rawset(self, "_sapphire_disposed_", true)
    local objs = self.objects
    for i = #objs, 1, -1 do
      local obj = objs[i]
      _sapphire_del(obj)
      _arena_owners[obj] = nil
      local shadow = _rawget(obj, _K_SHADOW)
      if shadow then
        for k in _pairs(shadow) do
          shadow[k] = nil
        end
      end
    end
    self.objects = {}
  end

  function Arena:__del__()
    self:destroy()
  end
  _SP_RT.Arena = Arena

  local _clone_helper
  local _create_cow_proxy

  local function _cow_get_active(proxy)
    local parent_obj = _rawget(proxy, _K_PARENT)
    local key = _rawget(proxy, _K_KEY)
    local target_tbl = _rawget(proxy, _K_TARGET)
    local p_meta = _type(parent_obj) == "table" and _getmetatable(parent_obj) or nil
    local parent_active
    if p_meta and p_meta.__get_active then
      parent_active = p_meta.__get_active(parent_obj)
    else
      parent_active = parent_obj
    end
    if _type(parent_active) == "table" then
      local shadow = _rawget(parent_active, _K_SHADOW)
      if shadow then
        local sv = shadow[key]
        if sv ~= nil then
          return _unwrap_opt(sv)
        end
      else
        local v = _rawget(parent_active, key)
        if v ~= nil then
          return _unwrap_opt(v)
        end
      end
    end
    return target_tbl
  end

  local function _cow_ensure_cow(proxy)
    local parent_obj = _rawget(proxy, _K_PARENT)
    local key = _rawget(proxy, _K_KEY)
    local target_tbl = _rawget(proxy, _K_TARGET)
    local p_meta = _type(parent_obj) == "table" and _getmetatable(parent_obj) or nil
    local parent_mat
    if p_meta and p_meta.__ensure_cow then
      parent_mat = p_meta.__ensure_cow(parent_obj)
    else
      parent_mat = parent_obj
    end
    local shadow = _type(parent_mat) == "table" and _rawget(parent_mat, _K_SHADOW) or nil
    if shadow then
      if shadow[key] == nil then
        shadow[key] = _clone_helper(target_tbl, nil, nil)
      end
      return _unwrap_opt(shadow[key])
    else
      local curr = _rawget(parent_mat, key)
      if curr == nil or curr == target_tbl then
        local cloned = _clone_helper(target_tbl, nil, nil)
        _rawset(parent_mat, key, cloned)
        return cloned
      end
      return _unwrap_opt(curr)
    end
  end

  local _COW_MT = {
    __is_cow = true,
    __get_active = _cow_get_active,
    __ensure_cow = _cow_ensure_cow,
    __index = function(tbl, sub_key)
      local active = _cow_get_active(tbl)
      if active ~= nil then
        local val = active[sub_key]
        if val == _SP_NONE then return nil end
        if _type(val) == "table" then
          return _create_cow_proxy(tbl, sub_key, val)
        end
        return val
      end
      return nil
    end,
    __newindex = function(tbl, sub_key, value)
      local mat = _cow_ensure_cow(tbl)
      mat[sub_key] = _unwrap_cow(value)
    end,
  }

  _create_cow_proxy = function(parent_obj, key, target_tbl)
    if _type(target_tbl) == "table" then
      local t_meta = _getmetatable(target_tbl)
      if t_meta and t_meta.__get_active then
        target_tbl = t_meta.__get_active(target_tbl)
      end
    end
    return _setmetatable({
      [_K_PARENT] = parent_obj,
      [_K_KEY] = key,
      [_K_TARGET] = target_tbl,
    }, _COW_MT)
  end
  _SP_RT._create_cow_proxy = _create_cow_proxy

  local _PROTO_MT = {
    __is_proto = true,
    __index = function(tbl, key)
      if key == "__proto__" then return _rawget(tbl, _K_PROTO) end
      if key == "__shadow__" then
        local sh = _rawget(tbl, _K_SHADOW)
        if not sh then
          sh = {}
          _rawset(tbl, _K_SHADOW, sh)
        end
        return sh
      end
      local shadow = _rawget(tbl, _K_SHADOW)
      if shadow then
        local sv = shadow[key]
        if sv ~= nil then
          if sv == _SP_NONE then return nil end
          return sv
        end
      end
      local proto = _rawget(tbl, _K_PROTO)
      if proto ~= nil then
        local val = proto[key]
        if val ~= nil then
          if val == _SP_NONE then return nil end
          if _type(val) == "table" then
            return _create_cow_proxy(tbl, key, val)
          end
          return val
        end
      end
      local class_tbl = _rawget(tbl, _K_CLASS)
      if class_tbl and class_tbl[key] ~= nil then
        return class_tbl[key]
      end
      return nil
    end,
    __newindex = function(tbl, key, val)
      if key == "__proto__" or key == "__shadow__" then return end
      val = _unwrap_cow(val)
      if _rawget(tbl, _K_PROTO) ~= nil then
        local shadow = _rawget(tbl, _K_SHADOW)
        if not shadow then
          shadow = {}
          _rawset(tbl, _K_SHADOW, shadow)
        end
        shadow[key] = (val == nil) and _SP_NONE or val
      else
        _rawset(tbl, key, val)
      end
    end,
  }

  local function _create_proto_object(proto, class_tbl, fields)
    if proto ~= nil then
      return _setmetatable({
        [_K_PROTO] = proto,
        [_K_SHADOW] = {},
        [_K_CLASS] = class_tbl,
      }, _PROTO_MT)
    end
    if fields ~= nil then
      fields[_K_CLASS] = class_tbl
      return _setmetatable(fields, _PROTO_MT)
    end
    return _setmetatable({
      [_K_CLASS] = class_tbl,
    }, _PROTO_MT)
  end
  _SP_RT._create_proto_object = _create_proto_object

  local _INHERIT_SKIP = {
    __index = true,
    init = true,
    _new = true,
    _init_fields = true,
    _init_sapphire = true,
  }
  _SP_RT._inherit_multi = function(cls, ...)
    local n = _select("#", ...)
    for i = 1, n do
      local cur = _select(i, ...)
      while _type(cur) == "table" do
        for k, v in _pairs(cur) do
          if not _INHERIT_SKIP[k] and _rawget(cls, k) == nil then
            _rawset(cls, k, v)
          end
        end
        local mt = _getmetatable(cur)
        local idx = mt and mt.__index
        if _type(idx) == "table" and idx ~= cur then
          cur = idx
        else
          break
        end
      end
    end
  end

  local function _copy_plain_table(obj, seen)
    if _type(obj) ~= "table" then return obj end
    if obj == _SP_NONE or obj == _SP_UNSET then return obj end
    local meta = _getmetatable(obj)
    if meta and meta.__get_active then
      obj = meta.__get_active(obj)
      if _type(obj) ~= "table" then return obj end
      meta = _getmetatable(obj)
    end
    if seen and seen[obj] then return seen[obj] end
    if meta then
      if meta.__is_proto then
        return _create_proto_object(obj, _rawget(obj, _K_CLASS))
      elseif meta.__is_shared_ref then
        return obj:share()
      elseif meta.__is_weak_ref then
        local cb = _rawget(obj, "_cb")
        if cb then cb.weak = cb.weak + 1 end
        return _SP_RT._WeakRef.create(cb)
      elseif meta.__is_arena or meta.__is_coroutine or meta.__is_ref then
        return obj
      elseif meta.__is_some then
        return _some(_copy_plain_table(obj.v, seen))
      end
    end
    if _type(obj.__copy__) == "function" then
      return obj:__copy__()
    end
    seen = seen or {}
    local copy = {}
    seen[obj] = copy
    for k, v in _pairs(obj) do
      if _type(v) == "table" and v ~= _SP_NONE then
        copy[k] = _copy_plain_table(v, seen)
      else
        copy[k] = v
      end
    end
    if meta then
      _setmetatable(copy, meta)
    end
    return copy
  end

  _clone_helper = function(obj, init_fn, arena)
    if obj == nil then return nil end
    local clone_obj
    if _type(obj) == "table" then
      local meta = _getmetatable(obj)
      if meta and meta.__get_active then
        obj = meta.__get_active(obj)
        meta = _getmetatable(obj)
      end
      if meta and meta.__is_proto then
        clone_obj = _create_proto_object(obj, _rawget(obj, _K_CLASS))
      else
        clone_obj = _copy_plain_table(obj, nil)
      end
    else
      clone_obj = obj
    end
    if arena == nil and _type(obj) == "table" then
      arena = _arena_owners[obj]
    end
    if arena ~= nil and _type(clone_obj) == "table" then
      arena:register(clone_obj)
    end
    if init_fn then
      init_fn(clone_obj)
    end
    return clone_obj
  end
  _SP_RT._clone_helper = _clone_helper

  _SP_RT._sapphire_copy = function(val, seen, copy_refs)
    if _type(val) ~= "table" then return val end
    if val == _SP_NONE or val == _SP_UNSET then return val end
    local mt = _getmetatable(val)
    if mt and mt.__get_active then
      val = mt.__get_active(val)
      if _type(val) ~= "table" then return val end
      mt = _getmetatable(val)
    end
    if mt and mt.__is_ref then
      if copy_refs then
        return _SP_RT.Ref(
          _SP_RT._sapphire_copy(_rawget(val, "_val"), seen, true)
        )
      end
      return val
    end
    if mt and (mt.__is_proto or mt.__is_arena or mt.__is_shared_ref or mt.__is_weak_ref or mt.__is_coroutine) then
      return val
    end
    if _type(val.__copy__) == "function" then
      return val:__copy__()
    end
    if _type(val.__del__) == "function" then
      return val
    end
    seen = seen or {}
    if seen[val] then
      return seen[val]
    end
    local copy = {}
    seen[val] = copy
    for k, v in _pairs(val) do
      copy[k] = _SP_RT._sapphire_copy(v, seen, copy_refs)
    end
    if mt then
      _setmetatable(copy, mt)
    end
    return copy
  end

  _SP_RT._sapphire_copy_array_flat = function(arr)
    arr = _unwrap_read(arr)
    if arr == nil then return nil end
    local len = #arr
    local res = {}
    for i = 1, len do
      res[i] = arr[i]
    end
    return res
  end

  _SP_RT._sapphire_copy_map_flat = function(m)
    m = _unwrap_read(m)
    if m == nil then return nil end
    local res = {}
    for k, v in _pairs(m) do
      res[k] = v
    end
    return res
  end

  local function _sapphire_eq(a, b)
    a = _unwrap_cow(a)
    b = _unwrap_cow(b)
    if a == _SP_NONE then a = nil end
    if b == _SP_NONE then b = nil end
    if a == b then
      if _type(a) ~= "table" then return true end
      local mt = _getmetatable(a)
      if mt ~= nil and not mt.__is_some and not _rawget(mt, "__sp_value_struct") then
        return true
      end
    end
    if _type(a) ~= "table" or _type(b) ~= "table" then return false end
    local mta, mtb = _getmetatable(a), _getmetatable(b)
    -- Check structural __is_some flag rather than module-local _SOME_MT
    -- identity so nested optionals remain compatible across sandboxes/reloads.
    local a_some = mta and mta.__is_some
    local b_some = mtb and mtb.__is_some
    if a_some or b_some then
      if a_some and b_some then
        return _sapphire_eq(a.v, b.v)
      end
      return false
    end
    if mta ~= nil or mtb ~= nil then
      -- Plain value structs compare structurally field-by-field (matching
      -- Native AOT and Python `__eq__`), while protos/refs keep identity.
      if mta ~= nil and mta == mtb and _rawget(mta, "__sp_value_struct") then
        local count_a = 0
        for k, va in _pairs(a) do
          if k ~= "_sapphire_disposed_" and k ~= "_sapphire_destroyed_classes_" and va ~= _SP_NONE then
            count_a = count_a + 1
            local vb = b[k]
            if vb == nil or vb == _SP_NONE then return false end
            if not _sapphire_eq(va, vb) then return false end
          end
        end
        local count_b = 0
        for k, vb in _pairs(b) do
          if k ~= "_sapphire_disposed_" and k ~= "_sapphire_destroyed_classes_" and vb ~= _SP_NONE then
            count_b = count_b + 1
          end
        end
        return count_a == count_b
      end
      return false
    end
    local count_a = 0
    for k, va in _pairs(a) do
      count_a = count_a + 1
      local vb = b[k]
      if vb == nil then return false end
      if not _sapphire_eq(va, vb) then return false end
    end
    local count_b = 0
    for _ in _pairs(b) do
      count_b = count_b + 1
    end
    return count_a == count_b
  end
  _SP_RT._sapphire_eq = _sapphire_eq

  _SP_RT._sapphire_array_eq = function(a, b)
    a = _unwrap_cow(a)
    b = _unwrap_cow(b)
    if _type(a) ~= "table" or _type(b) ~= "table" then return false end
    if _getmetatable(a) ~= nil or _getmetatable(b) ~= nil then
      return _sapphire_eq(a, b)
    end
    local len = #a
    if len ~= #b then return false end
    for i = 1, len do
      local va, vb = a[i], b[i]
      if (va ~= vb or _type(va) == "table") and not _sapphire_eq(va, vb) then
        return false
      end
    end
    return true
  end

"""
