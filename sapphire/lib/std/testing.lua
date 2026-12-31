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

local function _is_testing_frame(info)
  return info.short_src:find("testing%.lua") or info.short_src:find("std[/\\]testing")
end

function testing.TestContext:record_failure(message, fatal, kind, expected, actual, user_msg)
  local level = 3
  local info = debug.getinfo(level, "Sl")
  while info and _is_testing_frame(info) do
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
function testing.TestCase:assert_eq(a, b, msg) testing.assert_eq(a, b, msg) end
function testing.TestCase:assert_ne(a, b, msg) testing.assert_ne(a, b, msg) end
function testing.TestCase:assert_almost_eq(a, b, eps, msg) testing.assert_almost_eq(a, b, eps, msg) end
function testing.TestCase:assert_none(opt, msg) testing.assert_none(opt, msg) end
function testing.TestCase:assert_not_none(opt, msg) return testing.assert_not_none(opt, msg) end
function testing.TestCase:fail(msg) testing.fail(msg) end

function testing.TestCase:expect_true(cond, msg) testing.expect_true(cond, msg) end
function testing.TestCase:expect_false(cond, msg) testing.expect_false(cond, msg) end
function testing.TestCase:expect_eq(a, b, msg) testing.expect_eq(a, b, msg) end
function testing.TestCase:expect_ne(a, b, msg) testing.expect_ne(a, b, msg) end
function testing.TestCase:expect_almost_eq(a, b, eps, msg) testing.expect_almost_eq(a, b, eps, msg) end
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

local _PROTO_INTERNAL_KEYS = {
  __proto__ = true,
  __shadow__ = true,
  __arena__ = true,
  _sapphire_disposed_ = true,
}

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
    if type(k) == "string" and not _PROTO_INTERNAL_KEYS[k] then
      keys[k] = true
    end
  end
  local shadow = obj.__shadow__
  if type(shadow) == "table" then
    for k, _ in pairs(shadow) do
      if type(k) == "string" and not _PROTO_INTERNAL_KEYS[k] then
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
      if not deep_eq(a[k], b[k], seen) then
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

-- Normalizes both `testing.assert_*(...)` and Lua colon calls
-- `testing:assert_*(...)` by dropping a leading `testing` module receiver.
local function strip_module_receiver(first, ...)
  if first == testing then
    return ...
  end
  return first, ...
end

local function _check_bool(fatal, expected, cond, msg)
  local ctx = testing.get_active_context()
  cond = unwrap(cond)
  if (expected and not cond) or (not expected and cond) then
    local label = expected and "Expected condition to be true" or "Expected condition to be false"
    ctx:record_failure(format_msg(label, msg), fatal, "bool", expected, cond, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

local function _check_eq(fatal, want_eq, actual, expected, msg)
  local ctx = testing.get_active_context()
  actual = unwrap(actual)
  expected = unwrap(expected)
  local is_eq = deep_eq(actual, expected)
  if want_eq and not is_eq then
    local text = "Expected " .. repr(expected) .. ", got " .. repr(actual)
    ctx:record_failure(format_msg(text, msg), fatal, "eq", expected, actual, msg)
  elseif not want_eq and is_eq then
    local text = "Expected value to not equal " .. repr(expected)
    ctx:record_failure(format_msg(text, msg), fatal, "ne", "anything != " .. repr(expected), actual, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

local function _check_almost_eq(fatal, actual, expected, epsilon, msg)
  if epsilon == nil then epsilon = 1e-5 end
  actual = unwrap(actual)
  expected = unwrap(expected)
  local ctx = testing.get_active_context()
  if not (math.abs(actual - expected) <= epsilon) then
    local text = "Expected " .. tostring(actual) .. " to almost equal "
      .. tostring(expected) .. " (epsilon=" .. tostring(epsilon) .. ")"
    ctx:record_failure(format_msg(text, msg), fatal, "almost_eq", expected, actual, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
  end
end

local function _check_none(fatal, want_none, opt, msg)
  local ctx = testing.get_active_context()
  local empty = is_none(opt)
  if want_none and not empty then
    local val = unwrap(opt)
    local text = "Expected nil/None, got " .. tostring(val)
    ctx:record_failure(format_msg(text, msg), fatal, "none", nil, val, msg)
  elseif not want_none and empty then
    ctx:record_failure(format_msg("Expected non-nil value, got nil", msg), fatal, "not_none", "<non-nil>", nil, msg)
  else
    ctx.passed_assertions = ctx.passed_assertions + 1
    if not want_none and fatal then
      return unwrap(opt)
    end
  end
end

function testing.assert_true(...)
  local cond, msg = strip_module_receiver(...)
  _check_bool(true, true, cond, msg)
end

function testing.assert_false(...)
  local cond, msg = strip_module_receiver(...)
  _check_bool(true, false, cond, msg)
end

function testing.assert_eq(...)
  local actual, expected, msg = strip_module_receiver(...)
  _check_eq(true, true, actual, expected, msg)
end

function testing.assert_ne(...)
  local actual, expected, msg = strip_module_receiver(...)
  _check_eq(true, false, actual, expected, msg)
end

function testing.assert_almost_eq(...)
  local actual, expected, epsilon, msg = strip_module_receiver(...)
  _check_almost_eq(true, actual, expected, epsilon, msg)
end

function testing.assert_none(...)
  local opt, msg = strip_module_receiver(...)
  _check_none(true, true, opt, msg)
end

function testing.assert_not_none(...)
  local opt, msg = strip_module_receiver(...)
  return _check_none(true, false, opt, msg)
end

function testing.fail(msg, extra)
  if msg == testing or extra ~= nil then
    msg = extra
  end
  local ctx = testing.get_active_context()
  local message = (msg and msg ~= "") and tostring(msg) or "Test failed"
  ctx:record_failure(message, true, "fail", nil, nil, msg)
end

function testing.expect_true(...)
  local cond, msg = strip_module_receiver(...)
  _check_bool(false, true, cond, msg)
end

function testing.expect_false(...)
  local cond, msg = strip_module_receiver(...)
  _check_bool(false, false, cond, msg)
end

function testing.expect_eq(...)
  local actual, expected, msg = strip_module_receiver(...)
  _check_eq(false, true, actual, expected, msg)
end

function testing.expect_ne(...)
  local actual, expected, msg = strip_module_receiver(...)
  _check_eq(false, false, actual, expected, msg)
end

function testing.expect_almost_eq(...)
  local actual, expected, epsilon, msg = strip_module_receiver(...)
  _check_almost_eq(false, actual, expected, epsilon, msg)
end

function testing.expect_none(...)
  local opt, msg = strip_module_receiver(...)
  _check_none(false, true, opt, msg)
end

function testing.expect_not_none(...)
  local opt, msg = strip_module_receiver(...)
  _check_none(false, false, opt, msg)
end

return testing
