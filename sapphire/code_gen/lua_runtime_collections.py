"""Lua 5.1 runtime preamble: UTF-8, strings, arrays, maps, iterators.

Key invariants preserved by this embedded Lua runtime:
- ASCII fast-path in UTF-8 helpers avoids offset-table allocation for pure
  ASCII strings while preserving exact code-point indexing for multibyte UTF-8.
- Array/map helpers store `_SP_NONE` for Sapphire `none` elements so `#arr`
  length stays dense and `ipairs`/slices never truncate on `none` values.
- `array.sort` uses an insertion-sort fast path for <= 16 elements and a stable
  bottom-up merge sort for larger arrays, avoiding LuaJIT `table.sort` NYI
  aborts and guaranteeing cross-backend stability with CPython's Timsort.
"""

_LUA_RUNTIME_COLLECTIONS = """  -- UTF-8 code-point utilities (Lua 5.1/LuaJIT safe)
  local function _is_ascii(s)
    for i = 1, #s do
      if _str_byte(s, i) >= 128 then
        return false
      end
    end
    return true
  end

  local function _utf8_offsets(s)
    local offsets = {}
    local n = 0
    local i = 1
    local len = #s
    while i <= len do
      n = n + 1
      offsets[n] = i
      local b = _str_byte(s, i)
      if b < 128 then
        i = i + 1
      elseif b >= 240 then
        i = i + 4
      elseif b >= 224 then
        i = i + 3
      elseif b >= 192 then
        i = i + 2
      else
        i = i + 1
      end
    end
    n = n + 1
    offsets[n] = len + 1
    return offsets, n - 1
  end

  local function _byte_to_cp(offsets, cp_len, b_idx)
    local lo, hi = 1, cp_len
    while lo <= hi do
      local mid = _math_floor((lo + hi) * 0.5)
      local ov = offsets[mid]
      if ov == b_idx then return mid - 1 end
      if ov < b_idx then lo = mid + 1 else hi = mid - 1 end
    end
    return lo - 2
  end

  _SP_RT._sapphire_string_size = function(s)
    if s == nil then return 0 end
    local count = 0
    for i = 1, #s do
      local b = _str_byte(s, i)
      if b < 128 or b >= 192 then
        count = count + 1
      end
    end
    return count
  end

  _SP_RT._sapphire_string_strip = function(s, chars)
    if s == nil then return "" end
    if chars == nil then
      return s:match("^%s*(.-)%s*$") or ""
    end
    if chars == "" then
      return s
    end
    if _is_ascii(chars) then
      local escaped = chars:gsub("(%W)", "%%%1")
      local pattern = "^[" .. escaped .. "]*(.-)[" .. escaped .. "]*$"
      return s:match(pattern) or ""
    end
    local c_off, c_len = _utf8_offsets(chars)
    local char_set = {}
    for i = 1, c_len do
      char_set[_str_sub(chars, c_off[i], c_off[i + 1] - 1)] = true
    end
    local s_off, s_len = _utf8_offsets(s)
    local lo = 1
    while lo <= s_len and char_set[_str_sub(s, s_off[lo], s_off[lo + 1] - 1)] do
      lo = lo + 1
    end
    local hi = s_len
    while hi >= lo and char_set[_str_sub(s, s_off[hi], s_off[hi + 1] - 1)] do
      hi = hi - 1
    end
    if lo > hi then return "" end
    return _str_sub(s, s_off[lo], s_off[hi + 1] - 1)
  end

  _SP_RT._sapphire_string_slice = function(s, start_idx, end_idx)
    if s == nil then return "" end
    if _is_ascii(s) then
      local len = #s
      local i = start_idx or 0
      if i < 0 then i = len + i end
      if i < 0 then i = 0 end
      if i > len then return "" end
      local j = end_idx
      if j == nil then
        j = len
      else
        if j < 0 then j = len + j end
        if j < 0 then j = 0 end
        if j > len then j = len end
      end
      if j <= i then return "" end
      return _str_sub(s, i + 1, j)
    end
    local offsets, len = _utf8_offsets(s)
    local i = start_idx or 0
    if i < 0 then i = len + i end
    if i < 0 then i = 0 end
    if i > len then return "" end
    local j = end_idx
    if j == nil then
      j = len
    else
      if j < 0 then j = len + j end
      if j < 0 then j = 0 end
      if j > len then j = len end
    end
    if j <= i then return "" end
    return _str_sub(s, offsets[i + 1], offsets[j + 1] - 1)
  end

  _SP_RT._sapphire_string_starts_with = function(s, prefix)
    if s == nil or prefix == nil then return false end
    local plen = #prefix
    if plen == 0 then return true end
    if plen > #s then return false end
    return _str_sub(s, 1, plen) == prefix
  end

  _SP_RT._sapphire_string_ends_with = function(s, suffix)
    if s == nil or suffix == nil then return false end
    local slen = #suffix
    if slen == 0 then return true end
    local len = #s
    if slen > len then return false end
    return _str_sub(s, len - slen + 1) == suffix
  end

  _SP_RT._sapphire_string_split = function(s, sep)
    if s == nil then return {} end
    local res = {}
    local n = 0
    if sep == "" then
      if _is_ascii(s) then
        for i = 1, #s do
          res[i] = _str_sub(s, i, i)
        end
        return res
      end
      local offsets, len = _utf8_offsets(s)
      for i = 1, len do
        res[i] = _str_sub(s, offsets[i], offsets[i + 1] - 1)
      end
      return res
    end
    if sep == nil then
      for w in s:gmatch("%S+") do
        n = n + 1
        res[n] = w
      end
      return res
    end
    local start = 1
    while true do
      local p_start, p_end = _str_find(s, sep, start, true)
      if not p_start then
        n = n + 1
        res[n] = _str_sub(s, start)
        break
      end
      n = n + 1
      res[n] = _str_sub(s, start, p_start - 1)
      start = p_end + 1
    end
    return res
  end

  _SP_RT._sapphire_string_find = function(s, sub, start_idx, reverse)
    if s == nil or sub == nil then return nil end
    if _is_ascii(s) then
      local cp_len = #s
      local start_0 = start_idx or 0
      if start_0 < 0 then start_0 = cp_len + start_0 end
      if start_0 < 0 then start_0 = 0 end
      if sub == "" then
        if start_0 > cp_len then return nil end
        if reverse then return cp_len end
        return start_0
      end
      if start_0 >= cp_len then return nil end
      local start_byte = start_0 + 1
      if reverse then
        local last_byte = nil
        local curr = start_byte
        while curr <= cp_len do
          local p_start = _str_find(s, sub, curr, true)
          if not p_start then break end
          last_byte = p_start
          curr = p_start + 1
        end
        if last_byte == nil then return nil end
        return last_byte - 1
      end
      local p_start = _str_find(s, sub, start_byte, true)
      if p_start then
        return p_start - 1
      end
      return nil
    end
    local offsets, cp_len = _utf8_offsets(s)
    local start_0 = start_idx or 0
    if start_0 < 0 then start_0 = cp_len + start_0 end
    if start_0 < 0 then start_0 = 0 end
    if sub == "" then
      if start_0 > cp_len then return nil end
      if reverse then return cp_len end
      return start_0
    end
    if start_0 >= cp_len then return nil end
    local start_byte = offsets[start_0 + 1]
    if reverse then
      local last_byte = nil
      local curr = start_byte
      local s_len = #s
      while curr <= s_len do
        local p_start = _str_find(s, sub, curr, true)
        if not p_start then break end
        last_byte = p_start
        curr = p_start + 1
      end
      if last_byte == nil then return nil end
      return _byte_to_cp(offsets, cp_len, last_byte)
    else
      local p_start = _str_find(s, sub, start_byte, true)
      if p_start then
        return _byte_to_cp(offsets, cp_len, p_start)
      end
      return nil
    end
  end

  _SP_RT._sapphire_string_to_int = function(s, radix)
    s = _unwrap_read(s)
    if _type(s) ~= "string" then return nil end
    local r = radix or 10
    if r < 2 or r > 36 then return nil end
    local clean = s:match("^%s*(.-)%s*$")
    if clean == "" then return nil end
    local sign = 1
    local body = clean
    local first = _str_sub(body, 1, 1)
    if first == "-" then
      sign = -1
      body = _str_sub(body, 2)
    elseif first == "+" then
      body = _str_sub(body, 2)
    end
    if r == 16 and body:match("^0[xX]") then
      body = _str_sub(body, 3)
    elseif r == 2 and body:match("^0[bB]") then
      body = _str_sub(body, 3)
    elseif r == 8 and body:match("^0[oO]") then
      body = _str_sub(body, 3)
    end
    if body == "" or not body:match("^[0-9a-zA-Z]+$") then return nil end
    for i = 1, #body do
      local c = _str_byte(body, i)
      local d
      if c >= 48 and c <= 57 then d = c - 48
      elseif c >= 65 and c <= 90 then d = c - 55
      elseif c >= 97 and c <= 122 then d = c - 87
      else return nil end
      if d >= r then return nil end
    end
    local num = _tonumber(body, r)
    if num == nil then return nil end
    return (sign * num) + 0
  end

  _SP_RT._sapphire_string_to_float = function(s)
    s = _unwrap_read(s)
    if _type(s) ~= "string" then return nil end
    local clean = s:match("^%s*(.-)%s*$")
    if clean == "" then return nil end
    if clean:match("^[+-]?0[xX]") then return nil end
    local low = _str_lower(clean)
    if low == "inf" or low == "+inf" or low == "infinity" or low == "+infinity" then
      return _math_huge
    elseif low == "-inf" or low == "-infinity" then
      return -_math_huge
    elseif low == "nan" or low == "+nan" or low == "-nan" then
      return 0.0 / 0.0
    end
    return _tonumber(clean)
  end

  _SP_RT._sapphire_string_to_bool = function(s)
    s = _unwrap_read(s)
    if _type(s) ~= "string" then return nil end
    local clean = s:match("^%s*(.-)%s*$"):lower()
    if clean == "true" then return true end
    if clean == "false" then return false end
    return nil
  end

  _SP_RT._sapphire_cast_int = function(v)
    if _type(v) == "boolean" then return v and 1 or 0 end
    local n = _tonumber(v)
    if not n then return 0 end
    if n ~= n or n == _math_huge or n == -_math_huge then
      _error("Cannot convert non-finite float (NaN or Inf) to int")
    end
    if n < -9223372036854775808.0 or n >= 9223372036854775808.0 then
      _error("Cannot convert out-of-range float to 64-bit int")
    end
    if n >= 0 then return _math_floor(n) + 0 else return _math_ceil(n) + 0 end
  end

  _SP_RT._sapphire_trunc = function(n)
    if n ~= n or n == _math_huge or n == -_math_huge then
      _error("Cannot convert non-finite float (NaN or Inf) to int")
    end
    if n < -9223372036854775808.0 or n >= 9223372036854775808.0 then
      _error("Cannot convert out-of-range float to 64-bit int")
    end
    if n >= 0 then return _math_floor(n) + 0 else return _math_ceil(n) + 0 end
  end

  _SP_RT._sapphire_cast_float = function(v)
    if _type(v) == "boolean" then return v and 1.0 or 0.0 end
    return _tonumber(v) or 0.0
  end

  _SP_RT._sapphire_cast_bool = function(v)
    return v ~= false and v ~= nil and v ~= 0
  end

  _SP_RT._sapphire_div = function(a, b)
    if b == 0 then _error("division by zero") end
    local q = a / b
    if q >= 0 then return _math_floor(q) + 0 else return _math_ceil(q) + 0 end
  end

  _SP_RT._sapphire_mod = function(a, b)
    if b == 0 then _error("modulo by zero") end
    local q = a / b
    local t = q >= 0 and _math_floor(q) or _math_ceil(q)
    return a - t * b
  end

  _SP_RT._sapphire_fmod = _math_fmod

  local _enum_rev_cache = _setmetatable({}, { __mode = "k" })
  _SP_RT._sapphire_enum_from = function(enum_tbl, val)
    if val == nil or enum_tbl == nil then return nil end
    local rev = _enum_rev_cache[enum_tbl]
    if not rev then
      rev = {}
      for _, value in _pairs(enum_tbl) do
        rev[value] = true
      end
      _enum_rev_cache[enum_tbl] = rev
    end
    if rev[val] then
      return val
    end
    if _type(val) == "string" and enum_tbl[val] ~= nil then
      return enum_tbl[val]
    end
    return nil
  end

  _SP_RT._sapphire_array_size = function(arr)
    arr = _unwrap_read(arr)
    if arr == nil then return 0 end
    return #arr
  end

  _SP_RT._sapphire_array_empty = function(arr)
    arr = _unwrap_read(arr)
    if arr == nil then return true end
    return #arr == 0
  end

  local function _maybe_cow_wrap(orig, key, val)
    if _type(val) == "table" and _type(orig) == "table" then
      -- Check structural __is_cow flag rather than module-local _COW_MT
      -- identity so CoW proxies created in one module wrap safely in another.
      local mt = _getmetatable(orig)
      if mt and mt.__is_cow then
        return _create_cow_proxy(orig, key, val)
      end
    end
    return val
  end

  _SP_RT._sapphire_array_at = function(arr, index)
    local orig = arr
    arr = _unwrap_read(arr)
    local len = #arr
    local idx_1 = index + 1
    if idx_1 < 1 or idx_1 > len then
      _error("Array index out of bounds: " .. _tostring(index) .. " (size " .. _tostring(len) .. ")")
    end
    return _maybe_cow_wrap(orig, idx_1, _unwrap_opt(arr[idx_1]))
  end

  _SP_RT._sapphire_array_at_val = function(arr, index)
    local orig = arr
    arr = _unwrap_read(arr)
    local len = #arr
    local idx_1 = index + 1
    if idx_1 < 1 or idx_1 > len then
      _error("Array index out of bounds: " .. _tostring(index) .. " (size " .. _tostring(len) .. ")")
    end
    return _maybe_cow_wrap(orig, idx_1, arr[idx_1])
  end

  _SP_RT._sapphire_array_set = function(arr, index, val)
    arr = _unwrap_write(arr)
    val = _unwrap_cow(val)
    local len = #arr
    local idx_1 = index + 1
    if idx_1 < 1 or idx_1 > len then
      _error("Array index out of bounds: " .. _tostring(index) .. " (size " .. _tostring(len) .. ")")
    end
    arr[idx_1] = _wrap_opt(val)
    return val
  end

  _SP_RT._sapphire_array_set_val = function(arr, index, val)
    arr = _unwrap_write(arr)
    val = _unwrap_cow(val)
    local len = #arr
    local idx_1 = index + 1
    if idx_1 < 1 or idx_1 > len then
      _error("Array index out of bounds: " .. _tostring(index) .. " (size " .. _tostring(len) .. ")")
    end
    arr[idx_1] = val
    return val
  end

  _SP_RT._sapphire_array_ref = function(arr, index)
    arr = _unwrap_write(arr)
    local len = #arr
    local idx_1 = index + 1
    if idx_1 < 1 or idx_1 > len then
      _error("Array index out of bounds: " .. _tostring(index) .. " (size " .. _tostring(len) .. ")")
    end
    return arr, idx_1
  end

  _SP_RT._sapphire_array_push_val = function(arr, element)
    arr = _unwrap_write(arr)
    element = _unwrap_cow(element)
    arr[#arr + 1] = element
    return element
  end

  _SP_RT._sapphire_array_get_val = function(arr, index)
    local orig = arr
    arr = _unwrap_read(arr)
    if arr == nil then return nil end
    local len = #arr
    local idx_1 = index + 1
    if idx_1 >= 1 and idx_1 <= len then
      return _maybe_cow_wrap(orig, idx_1, arr[idx_1])
    end
    return nil
  end

  _SP_RT._sapphire_map_ref = function(m, k)
    m = _unwrap_write(m)
    local v = m[k]
    if v == nil then
      _error("KeyError: key '" .. _tostring(k) .. "' not found in map")
    end
    return m, _unwrap_opt(v)
  end

  _SP_RT._sapphire_array_map = function(arr, fn, in_place)
    arr = in_place and _unwrap_write(arr) or _unwrap_read(arr)
    local len = #arr
    if in_place then
      for i = 1, len do
        arr[i] = _wrap_opt(fn(_unwrap_opt(arr[i])))
      end
      return arr
    end
    local res = {}
    for i = 1, len do
      res[i] = _wrap_opt(fn(_unwrap_opt(arr[i])))
    end
    return res
  end

  _SP_RT._sapphire_array_filter = function(arr, fn, in_place)
    arr = in_place and _unwrap_write(arr) or _unwrap_read(arr)
    local len = #arr
    if in_place then
      local w = 0
      for i = 1, len do
        local raw = arr[i]
        if fn(_unwrap_opt(raw)) then
          w = w + 1
          arr[w] = raw
        end
      end
      for i = w + 1, len do
        arr[i] = nil
      end
      return arr
    end
    local res = {}
    local n = 0
    for i = 1, len do
      local raw = arr[i]
      if fn(_unwrap_opt(raw)) then
        n = n + 1
        res[n] = raw
      end
    end
    return res
  end

  _SP_RT._sapphire_array_reduce = function(arr, initial, fn, reverse)
    arr = _unwrap_read(arr)
    local acc = initial
    local len = #arr
    if reverse then
      for i = len, 1, -1 do
        acc = fn(acc, _unwrap_opt(arr[i]))
      end
    else
      for i = 1, len do
        acc = fn(acc, _unwrap_opt(arr[i]))
      end
    end
    return acc
  end

  _SP_RT._sapphire_array_contains = function(arr, element)
    arr = _unwrap_read(arr)
    for i = 1, #arr do
      if _sapphire_eq(_unwrap_opt(arr[i]), element) then
        return true
      end
    end
    return false
  end

  _SP_RT._sapphire_array_reverse = function(arr, in_place)
    arr = in_place and _unwrap_write(arr) or _unwrap_read(arr)
    local len = #arr
    if in_place then
      for i = 1, _math_floor(len * 0.5) do
        local tmp = arr[i]
        arr[i] = arr[len - i + 1]
        arr[len - i + 1] = tmp
      end
      return arr
    end
    local res = {}
    for i = 1, len do
      res[i] = arr[len - i + 1]
    end
    return res
  end

  _SP_RT._sapphire_array_slice = function(arr, start_idx, end_idx)
    arr = _unwrap_read(arr)
    local len = #arr
    local s = start_idx
    if s < 0 then s = len + s end
    if s < 0 then s = 0 end
    local e = end_idx
    if e == nil then
      e = len
    else
      if e < 0 then e = len + e end
    end
    if e > len then e = len end
    local res = {}
    if s >= e or s >= len then
      return res
    end
    local out_i = 1
    for i = s + 1, e do
      res[out_i] = arr[i]
      out_i = out_i + 1
    end
    return res
  end

  local function _sort_desc(a, b)
    return _unwrap_opt(a) > _unwrap_opt(b)
  end

  local function _sort_bool_asc(a, b)
    return (not a) and (b == true)
  end

  local function _sort_bool_desc(a, b)
    return (a == true) and (not b)
  end

  local function _stable_sort(t, less)
    local n = #t
    if n <= 1 then return end
    local RUN = 16
    for left = 1, n, RUN do
      local right = left + RUN - 1
      if right > n then right = n end
      for i = left + 1, right do
        local key = t[i]
        local j = i - 1
        while j >= left and less(key, t[j]) do
          t[j + 1] = t[j]
          j = j - 1
        end
        t[j + 1] = key
      end
    end
    if n <= RUN then return end
    local aux = {}
    local width = RUN
    while width < n do
      local i = 1
      while i <= n do
        local mid = i + width - 1
        if mid >= n then break end
        local right = i + 2 * width - 1
        if right > n then right = n end
        local l, r, k = i, mid + 1, i
        while l <= mid and r <= right do
          if less(t[r], t[l]) then
            aux[k] = t[r]
            r = r + 1
          else
            aux[k] = t[l]
            l = l + 1
          end
          k = k + 1
        end
        while l <= mid do
          aux[k] = t[l]
          l = l + 1
          k = k + 1
        end
        while r <= right do
          aux[k] = t[r]
          r = r + 1
          k = k + 1
        end
        for m = i, right do
          t[m] = aux[m]
        end
        i = i + 2 * width
      end
      width = width * 2
    end
  end

  -- Comparator-based stable merge/insertion sort (mirrors _stable_sort) that
  -- invokes `by(a, b)` directly instead of allocating a per-call wrapper
  -- closure. Allocating a closure (`FNEW`) is NYI in LuaJIT 2.1 and aborts
  -- trace compilation on every `array.sort(by = ...)` call.
  local function _stable_sort_cmp(t, by, reverse)
    local n = #t
    if n <= 1 then return end
    local RUN = 16
    for left = 1, n, RUN do
      local right = left + RUN - 1
      if right > n then right = n end
      for i = left + 1, right do
        local key = t[i]
        local key_u = _unwrap_opt(key)
        local j = i - 1
        while j >= left do
          local cmp = by(key_u, _unwrap_opt(t[j]))
          if (reverse and cmp > 0) or ((not reverse) and cmp < 0) then
            t[j + 1] = t[j]
            j = j - 1
          else
            break
          end
        end
        t[j + 1] = key
      end
    end
    if n <= RUN then return end
    local aux = {}
    local width = RUN
    while width < n do
      local i = 1
      while i <= n do
        local mid = i + width - 1
        if mid >= n then break end
        local right = i + 2 * width - 1
        if right > n then right = n end
        local l, r, k = i, mid + 1, i
        while l <= mid and r <= right do
          local cmp = by(_unwrap_opt(t[r]), _unwrap_opt(t[l]))
          if (reverse and cmp > 0) or ((not reverse) and cmp < 0) then
            aux[k] = t[r]
            r = r + 1
          else
            aux[k] = t[l]
            l = l + 1
          end
          k = k + 1
        end
        while l <= mid do
          aux[k] = t[l]
          l = l + 1
          k = k + 1
        end
        while r <= right do
          aux[k] = t[r]
          r = r + 1
          k = k + 1
        end
        for m = i, right do
          t[m] = aux[m]
        end
        i = i + 2 * width
      end
      width = width * 2
    end
  end

  _SP_RT._sapphire_array_sort = function(arr, by, reverse, in_place)
    arr = in_place and _unwrap_write(arr) or _unwrap_read(arr)
    local target = arr
    if not in_place then
      target = {}
      for i = 1, #arr do
        target[i] = arr[i]
      end
    end
    if by == nil then
      if #target > 0 and _type(_unwrap_opt(target[1])) == "boolean" then
        _stable_sort(target, reverse and _sort_bool_desc or _sort_bool_asc)
        return target
      end
      local has_nan = false
      for i = 1, #target do
        local v = target[i]
        if v ~= v then
          has_nan = true
          break
        end
      end
      if not has_nan then
        if reverse then
          _tbl_sort(target, _sort_desc)
        else
          _tbl_sort(target)
        end
      else
        local nums, nans = {}, {}
        local ni, ki = 1, 1
        for i = 1, #target do
          local v = target[i]
          if v ~= v then
            nans[ki] = v
            ki = ki + 1
          else
            nums[ni] = v
            ni = ni + 1
          end
        end
        if reverse then
          _tbl_sort(nums, _sort_desc)
          local oi = 1
          for i = 1, ki - 1 do target[oi] = nans[i]; oi = oi + 1 end
          for i = 1, ni - 1 do target[oi] = nums[i]; oi = oi + 1 end
        else
          _tbl_sort(nums)
          local oi = 1
          for i = 1, ni - 1 do target[oi] = nums[i]; oi = oi + 1 end
          for i = 1, ki - 1 do target[oi] = nans[i]; oi = oi + 1 end
        end
      end
    else
      -- Invoke comparator directly without allocating a wrapper closure (FNEW).
      _stable_sort_cmp(target, by, reverse)
    end
    return target
  end

  _SP_RT._sapphire_array_join = function(arr, sep)
    arr = _unwrap_read(arr)
    local delimiter = sep
    if delimiter == nil then delimiter = ", " end
    local str_arr = {}
    for i = 1, #arr do
      local v = _unwrap_opt(arr[i])
      str_arr[i] = _type(v) == "string" and v or _SP_RT._sapphire_string_from(v)
    end
    return _tbl_concat(str_arr, delimiter)
  end

  _SP_RT._sapphire_array_push = function(arr, element)
    arr = _unwrap_write(arr)
    element = _unwrap_cow(element)
    arr[#arr + 1] = _wrap_opt(element)
    return element
  end

  _SP_RT._sapphire_array_pop = function(arr)
    arr = _unwrap_write(arr)
    local len = #arr
    if len == 0 then return nil end
    local v = arr[len]
    arr[len] = nil
    return _unwrap_opt(v)
  end

  _SP_RT._sapphire_array_insert = function(arr, index, element)
    arr = _unwrap_write(arr)
    element = _unwrap_cow(element)
    local len = #arr
    local idx_1 = index < 0 and (len + index + 1) or (index + 1)
    if idx_1 < 1 then idx_1 = 1 end
    if idx_1 > len + 1 then idx_1 = len + 1 end
    _tbl_insert(arr, idx_1, _wrap_opt(element))
    return element
  end

  _SP_RT._sapphire_array_remove = function(arr, index)
    arr = _unwrap_write(arr)
    local len = #arr
    local idx_1 = index < 0 and (len + index + 1) or (index + 1)
    if idx_1 >= 1 and idx_1 <= len then
      return _unwrap_opt(_tbl_remove(arr, idx_1))
    end
    return nil
  end

  _SP_RT._sapphire_array_clear = function(arr)
    arr = _unwrap_write(arr)
    local items = {}
    local n = #arr
    for i = 1, n do
      items[i] = arr[i]
      arr[i] = nil
    end
    for i = n, 1, -1 do
      local v = items[i]
      if v ~= nil and v ~= _SP_NONE then
        _sapphire_del(v)
      end
    end
  end

  _SP_RT._sapphire_array_swap = function(arr, i, j)
    arr = _unwrap_write(arr)
    local len = #arr
    local idx_i = i < 0 and (len + i + 1) or (i + 1)
    local idx_j = j < 0 and (len + j + 1) or (j + 1)
    if idx_i >= 1 and idx_i <= len and idx_j >= 1 and idx_j <= len then
      local tmp = arr[idx_i]
      arr[idx_i] = arr[idx_j]
      arr[idx_j] = tmp
    end
  end

  _SP_RT._sapphire_array_get = function(arr, index)
    local orig = arr
    arr = _unwrap_read(arr)
    if arr == nil then return nil end
    local len = #arr
    local idx_1 = index + 1
    if idx_1 >= 1 and idx_1 <= len then
      return _maybe_cow_wrap(orig, idx_1, _unwrap_opt(arr[idx_1]))
    end
    return nil
  end

  _SP_RT._sapphire_array_get_opt = function(arr, index)
    local orig = arr
    arr = _unwrap_read(arr)
    if arr == nil then return nil end
    local len = #arr
    local idx_1 = index + 1
    if idx_1 >= 1 and idx_1 <= len then
      return _some(_maybe_cow_wrap(orig, idx_1, _unwrap_opt(arr[idx_1])))
    end
    return nil
  end

  _SP_RT._sapphire_array_first = function(arr)
    local orig = arr
    arr = _unwrap_read(arr)
    if arr == nil or #arr == 0 then return nil end
    return _maybe_cow_wrap(orig, 1, _unwrap_opt(arr[1]))
  end

  _SP_RT._sapphire_array_first_val = function(arr)
    local orig = arr
    arr = _unwrap_read(arr)
    if arr == nil or #arr == 0 then return nil end
    return _maybe_cow_wrap(orig, 1, arr[1])
  end

  _SP_RT._sapphire_array_first_opt = function(arr)
    local orig = arr
    arr = _unwrap_read(arr)
    if arr == nil or #arr == 0 then return nil end
    return _some(_maybe_cow_wrap(orig, 1, _unwrap_opt(arr[1])))
  end

  _SP_RT._sapphire_array_last = function(arr)
    local orig = arr
    arr = _unwrap_read(arr)
    if arr == nil then return nil end
    local len = #arr
    if len == 0 then return nil end
    return _maybe_cow_wrap(orig, len, _unwrap_opt(arr[len]))
  end

  _SP_RT._sapphire_array_last_val = function(arr)
    local orig = arr
    arr = _unwrap_read(arr)
    if arr == nil then return nil end
    local len = #arr
    if len == 0 then return nil end
    return _maybe_cow_wrap(orig, len, arr[len])
  end

  _SP_RT._sapphire_array_last_opt = function(arr)
    local orig = arr
    arr = _unwrap_read(arr)
    if arr == nil then return nil end
    local len = #arr
    if len == 0 then return nil end
    return _some(_maybe_cow_wrap(orig, len, _unwrap_opt(arr[len])))
  end

  _SP_RT._sapphire_array_pop_opt = function(arr)
    arr = _unwrap_write(arr)
    local len = #arr
    if len == 0 then return nil end
    local v = arr[len]
    arr[len] = nil
    return _some(_unwrap_opt(v))
  end

  _SP_RT._sapphire_array_remove_opt = function(arr, index)
    arr = _unwrap_write(arr)
    local len = #arr
    local idx_1 = index < 0 and (len + index + 1) or (index + 1)
    if idx_1 >= 1 and idx_1 <= len then
      return _some(_unwrap_opt(_tbl_remove(arr, idx_1)))
    end
    return nil
  end

  _SP_RT._sapphire_map_size = function(m)
    m = _unwrap_read(m)
    local count = 0
    for _ in _pairs(m) do
      count = count + 1
    end
    return count
  end

  _SP_RT._sapphire_map_empty = function(m)
    m = _unwrap_read(m)
    return _next(m) == nil
  end

  _SP_RT._sapphire_map_contains = function(m, k)
    m = _unwrap_read(m)
    return m[k] ~= nil
  end

  _SP_RT._sapphire_map_at = function(m, k)
    local orig = m
    m = _unwrap_read(m)
    local v = m[k]
    if v == nil then
      _error("KeyError: key '" .. _tostring(k) .. "' not found in map")
    end
    return _maybe_cow_wrap(orig, k, _unwrap_opt(v))
  end

  _SP_RT._sapphire_map_set = function(m, k, v)
    m = _unwrap_write(m)
    v = _unwrap_cow(v)
    local old = m[k]
    m[k] = _wrap_opt(v)
    if old ~= nil and old ~= _SP_NONE then
      local old_u = _unwrap_opt(old)
      if old_u ~= v then
        _sapphire_del(old_u)
      end
    end
    return v
  end

  _SP_RT._sapphire_map_get = function(m, k)
    local orig = m
    m = _unwrap_read(m)
    if m == nil then return nil end
    return _maybe_cow_wrap(orig, k, _unwrap_opt(m[k]))
  end

  _SP_RT._sapphire_map_get_opt = function(m, k)
    local orig = m
    m = _unwrap_read(m)
    if m == nil then return nil end
    local v = m[k]
    if v == nil then return nil end
    return _some(_maybe_cow_wrap(orig, k, _unwrap_opt(v)))
  end

  _SP_RT._sapphire_map_keys = function(m)
    m = _unwrap_read(m)
    local res = {}
    local n = 0
    for k in _pairs(m) do
      n = n + 1
      res[n] = k
    end
    return res
  end

  _SP_RT._sapphire_map_values = function(m)
    m = _unwrap_read(m)
    local res = {}
    local n = 0
    for _, v in _pairs(m) do
      n = n + 1
      res[n] = v
    end
    return res
  end

  _SP_RT._sapphire_map_insert = function(m, k, v)
    m = _unwrap_write(m)
    v = _unwrap_cow(v)
    local old = m[k]
    m[k] = _wrap_opt(v)
    if old ~= nil and old ~= _SP_NONE then
      local old_u = _unwrap_opt(old)
      if old_u ~= v then
        _sapphire_del(old_u)
      end
    end
    return v
  end

  _SP_RT._sapphire_map_get_or_insert = function(m, k, default_val)
    m = _unwrap_write(m)
    local existing = m[k]
    if existing ~= nil then
      return _unwrap_opt(existing)
    end
    default_val = _unwrap_cow(default_val)
    m[k] = _wrap_opt(default_val)
    return default_val
  end

  _SP_RT._sapphire_map_remove = function(m, k)
    m = _unwrap_write(m)
    local val = m[k]
    m[k] = nil
    return _unwrap_opt(val)
  end

  _SP_RT._sapphire_map_remove_opt = function(m, k)
    m = _unwrap_write(m)
    local val = m[k]
    if val == nil then return nil end
    m[k] = nil
    return _some(_unwrap_opt(val))
  end

  _SP_RT._sapphire_map_clear = function(m)
    m = _unwrap_write(m)
    local vals = {}
    local count = 0
    local keys = {}
    for k in _pairs(m) do
      keys[#keys + 1] = k
    end
    for i = 1, #keys do
      local k = keys[i]
      local v = m[k]
      m[k] = nil
      if v ~= nil and v ~= _SP_NONE then
        count = count + 1
        vals[count] = v
      end
    end
    for i = count, 1, -1 do
      _sapphire_del(vals[i])
    end
  end

  local _EMPTY_TBL = {}

  local function _iter_array_next(arr, i)
    i = i + 1
    local v = arr[i]
    if v ~= nil then
      return i, _unwrap_opt(v)
    end
    return nil
  end

  _SP_RT._sapphire_iter_array = function(arr)
    arr = _unwrap_read(arr)
    if _type(arr) ~= "table" then return _iter_array_next, _EMPTY_TBL, 0 end
    return _iter_array_next, arr, 0
  end

  local function _iter_map_next(m, k)
    local nk, v = _next(m, k)
    if nk == nil then return nil end
    return nk, _unwrap_opt(v)
  end

  _SP_RT._sapphire_iter_map = function(m)
    m = _unwrap_read(m)
    if _type(m) ~= "table" then return _iter_map_next, _EMPTY_TBL, nil end
    return _iter_map_next, m, nil
  end

  _SP_RT._sapphire_range = function(a, b, c)
    local start, stop, step
    if b == nil then
      start = 0
      stop = a
      step = 1
    elseif c == nil then
      start = a
      stop = b
      step = 1
    else
      start = a
      stop = b
      step = c
    end
    if step == 0 then
      _error("range() step argument must not be zero")
    end
    local curr = start - step
    return function()
      curr = curr + step
      if (step > 0 and curr < stop) or (step < 0 and curr > stop) then
        return curr
      end
      return nil
    end
  end

"""
