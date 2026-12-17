-- Standard library testing module for Sapphire (Lua target)

local testing = {}

local active_context = nil

testing.TestContext = {}
testing.TestContext.__index = testing.TestContext

function testing.TestContext.init(name)
  local self = setmetatable({}, testing.TestContext)
  self.name = name or ""
  self.passed_assertions = 0
  self.failures = {}
  return self
end
testing.TestContext._new = testing.TestContext.init

function testing.TestContext:record_failure(message, fatal, kind, expected, actual, user_msg)
  local level = 3
  local info = debug.getinfo(level, "Sl")
  while info and (info.short_src:find("testing%.lua") or info.short_src:find("std[/\\]testing")) do
    level = level + 1
    info = debug.getinfo(level, "Sl")
  end
  local filename = info and info.short_src or "unknown"
  local lineno = info and info.currentline or 0
  table.insert(self.failures, {
    message = message,
    user_message = (user_msg and user_msg ~= "") and tostring(user_msg) or "",
    filename = filename,
    lineno = lineno,
    fatal = fatal,
    kind = kind or "generic",
    expected = expected,
    actual = actual,
  })
  if fatal then
    error(message, 0)
  end
end

function testing.set_active_context(ctx)
  active_context = ctx
end

function testing.get_active_context()
  if not active_context then
    active_context = testing.TestContext.init("standalone")
  end
  return active_context
end

local function format_msg(default_msg, user_msg)
  if user_msg and user_msg ~= "" then
    return default_msg .. " (" .. tostring(user_msg) .. ")"
  end
  return default_msg
end

local function repr(v)
  if type(v) == "string" then
    return '"' .. v .. '"'
  elseif v == nil then
    return "nil"
  else
    return tostring(v)
  end
end

-- TestCase table
testing.TestCase = {}
testing.TestCase.__index = testing.TestCase

function testing.TestCase.init()
  return setmetatable({}, testing.TestCase)
end
testing.TestCase._new = testing.TestCase.init

function testing.TestCase:set_up() end
function testing.TestCase:tear_down() end

function testing.TestCase:assert_true(cond, msg) testing.assert_true(cond, msg) end
function testing.TestCase:assert_false(cond, msg) testing.assert_false(cond, msg) end
function testing.TestCase:assert_eq(actual, expected, msg) testing.assert_eq(actual, expected, msg) end
function testing.TestCase:assert_ne(actual, expected, msg) testing.assert_ne(actual, expected, msg) end
function testing.TestCase:assert_almost_eq(actual, expected, epsilon, msg) testing.assert_almost_eq(actual, expected, epsilon, msg) end
function testing.TestCase:assert_none(opt, msg) testing.assert_none(opt, msg) end
function testing.TestCase:assert_not_none(opt, msg) return testing.assert_not_none(opt, msg) end
function testing.TestCase:fail(msg) testing.fail(msg) end

function testing.TestCase:expect_true(cond, msg) testing.expect_true(cond, msg) end
function testing.TestCase:expect_false(cond, msg) testing.expect_false(cond, msg) end
function testing.TestCase:expect_eq(actual, expected, msg) testing.expect_eq(actual, expected, msg) end
function testing.TestCase:expect_ne(actual, expected, msg) testing.expect_ne(actual, expected, msg) end
function testing.TestCase:expect_almost_eq(actual, expected, epsilon, msg) testing.expect_almost_eq(actual, expected, epsilon, msg) end
function testing.TestCase:expect_none(opt, msg) testing.expect_none(opt, msg) end
function testing.TestCase:expect_not_none(opt, msg) testing.expect_not_none(opt, msg) end

-- Free-function assertions
local function unwrap(val)
  if type(val) == "table" and rawget(val, "__is_opt") == true then
    return rawget(val, "__opt_val")
  end
  return val
end

local function is_none(val)
  if val == nil then
    return true
  end
  if type(val) == "table" and rawget(val, "__is_opt") == true then
    return rawget(val, "__opt_val") == nil
  end
  return false
end

local function unwrap_active(v)
  while type(v) == "table" do
    local mt = getmetatable(v)
    if mt and mt.__get_active then
      v = mt.__get_active()
    elseif mt and mt.__is_cow_proxy and mt.__unwrap_read then
      v = mt.__unwrap_read(v)
    else
      break
    end
  end
  return v
end

local function _collect_proto_keys(obj, keys, visited)
  if type(obj) ~= "table" or visited[obj] then
    return
  end
  visited[obj] = true
  local proto = obj.__proto__
  if proto ~= nil then
    _collect_proto_keys(proto, keys, visited)
  end
  for k, _ in pairs(obj) do
    if type(k) == "string" and k ~= "__proto__" and k ~= "__shadow__" and k ~= "__arena__" and k ~= "_sapphire_disposed_" then
      keys[k] = true
    end
  end
  local shadow = obj.__shadow__
  if type(shadow) == "table" then
    for k, _ in pairs(shadow) do
      if type(k) == "string" and k ~= "__proto__" and k ~= "__shadow__" and k ~= "__arena__" and k ~= "_sapphire_disposed_" then
        keys[k] = true
      end
    end
  end
end

local function deep_eq(a, b, seen)
  a = unwrap_active(a)
  b = unwrap_active(b)
  if a == b then
    return true
  end
  if type(a) ~= "table" or type(b) ~= "table" then
    return false
  end
  local mta = getmetatable(a)
  local mtb = getmetatable(b)
  if mta ~= mtb then
    return false
  end
  seen = seen or {}
  if seen[a] == b then
    return true
  end
  seen[a] = b
  if mta and mta.__is_proto then
    local keys = {}
    _collect_proto_keys(a, keys, {})
    _collect_proto_keys(b, keys, {})
    for k, _ in pairs(keys) do
      local va = a[k]
      local vb = b[k]
      if not deep_eq(va, vb, seen) then
        return false
      end
    end
    return true
  end
  local count_a = 0
  for k, va in pairs(a) do
    count_a = count_a + 1
    local vb = b[k]
    if vb == nil or not deep_eq(va, vb, seen) then
      return false
    end
  end
  local count_b = 0
  for _ in pairs(b) do
    count_b = count_b + 1
  end
  return count_a == count_b
end

local function normalize_args(a, b, c)
  if a == testing then
    return b, c
  end
  return a, b
end

function testing.assert_true(cond, msg, extra)
  cond, msg = normalize_args(cond, msg, extra)
  local ctx = testing.get_active_context()
  cond = unwrap(cond)
  if not cond then
    ctx:record_failure(format_msg("Expected condition to be true", msg), true, "bool", true, cond, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.assert_false(cond, msg, extra)
  cond, msg = normalize_args(cond, msg, extra)
  local ctx = testing.get_active_context()
  cond = unwrap(cond)
  if cond then
    ctx:record_failure(format_msg("Expected condition to be false", msg), true, "bool", false, cond, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.assert_eq(actual, expected, msg, extra)
  if actual == testing then actual = expected; expected = msg; msg = extra end
  local ctx = testing.get_active_context()
  actual = unwrap(actual)
  expected = unwrap(expected)
  if not deep_eq(actual, expected) then
    ctx:record_failure(format_msg("Expected " .. repr(expected) .. ", got " .. repr(actual), msg), true, "eq", expected, actual, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.assert_ne(actual, expected, msg, extra)
  if actual == testing then actual = expected; expected = msg; msg = extra end
  local ctx = testing.get_active_context()
  actual = unwrap(actual)
  expected = unwrap(expected)
  if deep_eq(actual, expected) then
    ctx:record_failure(format_msg("Expected value to not equal " .. repr(expected), msg), true, "ne", "anything != " .. repr(expected), actual, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.assert_almost_eq(actual, expected, epsilon, msg, extra)
  if actual == testing then actual = expected; expected = epsilon; epsilon = msg; msg = extra end
  if epsilon == nil then epsilon = 1e-5 end
  actual = unwrap(actual)
  expected = unwrap(expected)
  local ctx = testing.get_active_context()
  if not (math.abs(actual - expected) <= epsilon) then
    ctx:record_failure(format_msg("Expected " .. tostring(actual) .. " to almost equal " .. tostring(expected) .. " (epsilon=" .. tostring(epsilon) .. ")", msg), true, "almost_eq", expected, actual, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.assert_none(opt, msg, extra)
  opt, msg = normalize_args(opt, msg, extra)
  local ctx = testing.get_active_context()
  if not is_none(opt) then
    ctx:record_failure(format_msg("Expected nil/None, got " .. tostring(unwrap(opt)), msg), true, "none", nil, unwrap(opt), msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.assert_not_none(opt, msg, extra)
  opt, msg = normalize_args(opt, msg, extra)
  local ctx = testing.get_active_context()
  if is_none(opt) then
    ctx:record_failure(format_msg("Expected non-nil value, got nil", msg), true, "not_none", "<non-nil>", nil, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
    return unwrap(opt)
  end
end

function testing.fail(msg, extra)
  if msg == testing then
    msg = extra
  elseif extra ~= nil then
    msg = extra
  end
  local ctx = testing.get_active_context()
  local message = (msg and msg ~= "") and tostring(msg) or "Test failed"
  ctx:record_failure(message, true, "fail", nil, nil, msg)
end

function testing.expect_true(cond, msg, extra)
  cond, msg = normalize_args(cond, msg, extra)
  local ctx = testing.get_active_context()
  cond = unwrap(cond)
  if not cond then
    ctx:record_failure(format_msg("Expected condition to be true", msg), false, "bool", true, cond, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.expect_false(cond, msg, extra)
  cond, msg = normalize_args(cond, msg, extra)
  local ctx = testing.get_active_context()
  cond = unwrap(cond)
  if cond then
    ctx:record_failure(format_msg("Expected condition to be false", msg), false, "bool", false, cond, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.expect_eq(actual, expected, msg, extra)
  if actual == testing then actual = expected; expected = msg; msg = extra end
  local ctx = testing.get_active_context()
  actual = unwrap(actual)
  expected = unwrap(expected)
  if not deep_eq(actual, expected) then
    ctx:record_failure(format_msg("Expected " .. repr(expected) .. ", got " .. repr(actual), msg), false, "eq", expected, actual, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.expect_ne(actual, expected, msg, extra)
  if actual == testing then actual = expected; expected = msg; msg = extra end
  local ctx = testing.get_active_context()
  actual = unwrap(actual)
  expected = unwrap(expected)
  if deep_eq(actual, expected) then
    ctx:record_failure(format_msg("Expected value to not equal " .. repr(expected), msg), false, "ne", "anything != " .. repr(expected), actual, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.expect_almost_eq(actual, expected, epsilon, msg, extra)
  if actual == testing then actual = expected; expected = epsilon; epsilon = msg; msg = extra end
  if epsilon == nil then epsilon = 1e-5 end
  actual = unwrap(actual)
  expected = unwrap(expected)
  local ctx = testing.get_active_context()
  if not (math.abs(actual - expected) <= epsilon) then
    ctx:record_failure(format_msg("Expected " .. tostring(actual) .. " to almost equal " .. tostring(expected) .. " (epsilon=" .. tostring(epsilon) .. ")", msg), false, "almost_eq", expected, actual, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.expect_none(opt, msg, extra)
  opt, msg = normalize_args(opt, msg, extra)
  local ctx = testing.get_active_context()
  if not is_none(opt) then
    ctx:record_failure(format_msg("Expected nil/None, got " .. tostring(unwrap(opt)), msg), false, "none", nil, unwrap(opt), msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

function testing.expect_not_none(opt, msg, extra)
  opt, msg = normalize_args(opt, msg, extra)
  local ctx = testing.get_active_context()
  if is_none(opt) then
    ctx:record_failure(format_msg("Expected non-nil value, got nil", msg), false, "not_none", "<non-nil>", nil, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

return testing
