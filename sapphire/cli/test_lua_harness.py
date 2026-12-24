"""Lua 5.1 / LuaJIT test harness generation for `sapphire test -t lua`.

Extracted from `sapphire/cli/test_runner.py`.
"""

from __future__ import annotations

from pathlib import Path

from sapphire.cli.test_discovery import _mangle_lua_name


def _escape_lua_string(s: str) -> str:
  """Normalizes path separators and escapes Lua string literal special chars."""
  return (
    s.replace("\\", "/")
    .replace('"', '\\"')
    .replace("\n", "\\n")
    .replace("\r", "\\r")
    .replace("\0", "\\0")
  )


_LUA_RELATIVE_LOADER = """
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
            if chunk then
              return chunk, cand1
            else
              error(
                "error loading module '" .. modname .. "' from file '"
                .. cand1 .. "':\\n\\t" .. tostring(err), 3
              )
            end
          end
          f = io.open(cand2, "r")
          if f then
            f:close()
            local chunk, err = loadfile(cand2)
            if chunk then
              return chunk, cand2
            else
              error(
                "error loading module '" .. modname .. "' from file '"
                .. cand2 .. "':\\n\\t" .. tostring(err), 3
              )
            end
          end
          local parent = curr_dir:match("^(.*[/\\\\])[^/\\\\]+[/\\\\]$")
          if not parent or parent == curr_dir then
            if curr_dir ~= "./" and curr_dir ~= "/"
                and not curr_dir:match("^[A-Za-z]:[\\\\/]$") then
              local dot1 = "./" .. rel_path .. ".lua"
              local f_dot1 = io.open(dot1, "r")
              if f_dot1 then
                f_dot1:close()
                local chunk, err = loadfile(dot1)
                if chunk then
                  return chunk, dot1
                else
                  error(
                    "error loading module '" .. modname .. "' from file '"
                    .. dot1 .. "':\\n\\t" .. tostring(err), 3
                  )
                end
              end
              local dot2 = "./" .. rel_path .. "/init.lua"
              local f_dot2 = io.open(dot2, "r")
              if f_dot2 then
                f_dot2:close()
                local chunk, err = loadfile(dot2)
                if chunk then
                  return chunk, dot2
                else
                  error(
                    "error loading module '" .. modname .. "' from file '"
                    .. dot2 .. "':\\n\\t" .. tostring(err), 3
                  )
                end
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
"""

_LUA_HARNESS_HELPERS = """
local function get_sp_info(line_num)
  local map = (type(target_mod) == "table" and target_mod._SP_LINE_MAP)
    or _G._SP_LINE_MAP or _SP_LINE_MAP
  if map and line_num then
    local entry = map[line_num]
    if entry then return entry.line, entry.file, entry.text end
    for offset = 1, 50 do
      entry = map[line_num - offset]
      if entry then return entry.line, entry.file, entry.text end
    end
  end
  return 0, nil, nil
end

local function format_val(v)
  if type(v) == "string" then
    return '"' .. v .. '"'
  end
  return tostring(v)
end

local function _json_esc(s)
  s = tostring(s or "")
  s = s:gsub("\\\\", "\\\\\\\\")
  s = s:gsub('"', '\\\\"')
  s = s:gsub("\\n", "\\\\n")
  s = s:gsub("\\r", "\\\\r")
  s = s:gsub("\\t", "\\\\t")
  s = s:gsub("[%z\\1-\\31]", function(c)
    return string.format("\\\\u%04x", string.byte(c))
  end)
  return '"' .. s .. '"'
end

local _sp_test_records = {}

local function _record_test(status, name, details)
  table.insert(_sp_test_records, {
    status = status,
    name = name,
    details = details or {},
  })
end

local function _write_results(path)
  if not path or path == "" then return end
  local fh = io.open(path, "w")
  if not fh then return end
  fh:write('{"passed":' .. tostring(total_passed)
    .. ',"failed":' .. tostring(total_failed) .. ',"tests":[')
  for i, rec in ipairs(_sp_test_records) do
    if i > 1 then fh:write(",") end
    fh:write('{"status":' .. _json_esc(rec.status)
      .. ',"name":' .. _json_esc(rec.name) .. ',"details":[')
    for j, d in ipairs(rec.details) do
      if j > 1 then fh:write(",") end
      fh:write(_json_esc(d))
    end
    fh:write("]}")
  end
  fh:write("]}")
  fh:close()
end

local function print_failure(f, out_details)
  local kind = f.kind or "generic"
  local user_msg = f.message or ""
  local function emit_detail(line)
    print(line)
    if out_details then
      local stripped = line:match("^%s*(.-)%s*$")
      if stripped and stripped ~= "" then
        table.insert(out_details, stripped)
      end
    end
  end
  if kind == "eq" or kind == "ne" or kind == "almost_eq"
      or kind == "bool" or kind == "none" or kind == "not_none" then
    emit_detail("  Expected: " .. format_val(f.expected))
    emit_detail("  Actual:   " .. format_val(f.actual))
    if f.user_message ~= nil then
      if f.user_message ~= "" then
        emit_detail("  Message:  " .. tostring(f.user_message))
      end
    elseif user_msg ~= "" then
      local user_only = user_msg:match("%((.+)%)$")
      if user_only and user_only ~= user_msg then
        emit_detail("  Message:  " .. tostring(user_only))
      end
    end
  else
    emit_detail("  " .. user_msg)
  end

  local sp_line, _, sp_text = get_sp_info(f.lineno)
  if sp_line and sp_line > 0 and sp_text then
    local stripped = sp_text:match("^%s*(.-)%s*$")
    local line_str = tostring(sp_line)
    emit_detail("  Line " .. line_str .. ":  " .. stripped)
    local indent = string.rep(" ", #line_str + 8)
    emit_detail("  " .. indent .. string.rep("^", #stripped))
  end
end

local function get_first_sp_line(failures)
  for _, f in ipairs(failures) do
    local sp_line = get_sp_info(f.lineno)
    if sp_line and sp_line > 0 then return sp_line end
  end
  return 0
end
"""


def _emit_lua_standalone_tests(
  standalone_tests: list[str],
  esc_sp_basename: str,
  filter_pattern: str | None,
) -> list[str]:
  """Emits Lua runner blocks for standalone `@test` functions."""
  blocks: list[str] = []
  for fn_name in standalone_tests:
    if filter_pattern and filter_pattern not in fn_name:
      continue
    esc_fn = _escape_lua_string(fn_name)
    esc_lua_fn = _escape_lua_string(_mangle_lua_name(fn_name))
    blocks.append(f'''
  do
    local ctx = testing.TestContext.init("{esc_fn}")
    testing.set_active_context(ctx)
    local fn = (
        target_mod
        and (target_mod["{esc_lua_fn}"] or target_mod["{esc_fn}"])
      )
      or _G["{esc_lua_fn}"] or _G["{esc_fn}"]
    if type(fn) ~= "function" then
      total_failed = total_failed + 1
      local hdr = "{esc_fn} ({esc_sp_basename})"
      local msg = "Test function '{esc_fn}' not found or not callable"
      print("[ FAIL ] " .. hdr)
      print("  " .. msg)
      _record_test("fail", hdr, {{ msg }})
    else
      local ok, err = pcall(fn)
      if ok and #ctx.failures == 0 then
        total_passed = total_passed + 1
        local hdr = "{esc_fn} ({esc_sp_basename})"
        print("[ PASS ] " .. hdr)
        _record_test("pass", hdr)
      else
        total_failed = total_failed + 1
        local header_line = get_first_sp_line(ctx.failures)
        local hdr = (header_line > 0)
          and ("{esc_fn} ({esc_sp_basename}:" .. header_line .. ")")
          or "{esc_fn} ({esc_sp_basename})"
        print("[ FAIL ] " .. hdr)
        local details = {{}}
        for _, f in ipairs(ctx.failures) do
          print_failure(f, details)
        end
        if not ok then
          local has_fatal = false
          for _, f in ipairs(ctx.failures) do
            if f.fatal then has_fatal = true break end
          end
          if not has_fatal then
            local em = "Unhandled Error: " .. tostring(err)
            print("  " .. em)
            table.insert(details, em)
          end
        end
        _record_test("fail", hdr, details)
      end
    end
  end
  ''')

  return blocks


def _emit_lua_suite_tests(
  suite_tests: dict[str, list[str]],
  esc_sp_basename: str,
  filter_pattern: str | None,
) -> list[str]:
  """Emits Lua runner blocks for struct `@test` suite methods."""
  blocks: list[str] = []
  for struct_name, methods in suite_tests.items():
    for m_name in methods:
      full_name = f"{struct_name}.{m_name}"
      if (
        filter_pattern
        and filter_pattern not in full_name
        and filter_pattern not in m_name
      ):
        continue
      esc_struct = _escape_lua_string(struct_name)
      esc_lua_struct = _escape_lua_string(_mangle_lua_name(struct_name))
      esc_m = _escape_lua_string(m_name)
      esc_lua_m = _escape_lua_string(_mangle_lua_name(m_name))
      esc_full = _escape_lua_string(full_name)
      blocks.append(f'''
  do
    local ctx = testing.TestContext.init("{esc_full}")
    testing.set_active_context(ctx)
    local struct_cls = (
        target_mod
        and (target_mod["{esc_lua_struct}"] or target_mod["{esc_struct}"])
      )
      or _G["{esc_lua_struct}"] or _G["{esc_struct}"]
    local inst = nil
    local init_ok, init_err = true, nil
    if struct_cls then
      for k, v in pairs(testing.TestCase) do
        if k ~= "__index" and struct_cls[k] == nil then
          struct_cls[k] = v
        end
      end
      if struct_cls.init then
        init_ok, inst = pcall(function() return struct_cls.init() end)
        if not init_ok then
          init_err = inst
          inst = nil
        end
      else
        inst = setmetatable({{}}, struct_cls)
      end
    end

    if not init_ok then
      total_failed = total_failed + 1
      local hdr = "{esc_full} (instantiation failed: "
        .. tostring(init_err) .. ")"
      print("[ FAIL ] " .. hdr)
      _record_test("fail", hdr, {{}})
    elseif not inst then
      total_failed = total_failed + 1
      local hdr = "{esc_full} ({esc_sp_basename})"
      local msg = "Test suite struct '{esc_struct}' could not be instantiated"
      print("[ FAIL ] " .. hdr)
      print("  " .. msg)
      _record_test("fail", hdr, {{ msg }})
    else
      local setup_ok, setup_err = true, nil
      if inst.set_up then
        setup_ok, setup_err = pcall(function() inst:set_up() end)
      end
      if not setup_ok then
        total_failed = total_failed + 1
        local hdr = "{esc_full} (set_up failed: " .. tostring(setup_err) .. ")"
        print("[ FAIL ] " .. hdr)
        _record_test("fail", hdr, {{}})
      else
        local test_fn = inst["{esc_lua_m}"] or inst["{esc_m}"]
        if type(test_fn) ~= "function" then
          total_failed = total_failed + 1
          local hdr = "{esc_full} ({esc_sp_basename})"
          local msg = "Test method '{esc_m}' not found on struct '{esc_struct}'"
          print("[ FAIL ] " .. hdr)
          print("  " .. msg)
          _record_test("fail", hdr, {{ msg }})
        else
          local ok, err = pcall(function() test_fn(inst) end)
          local td_ok, td_err = true, nil
          if inst.tear_down then
            td_ok, td_err = pcall(function() inst:tear_down() end)
          end
          if not td_ok then
            if ok then
              ok = false
              err = "tear_down failed: " .. tostring(td_err)
            else
              table.insert(ctx.failures, {{
                message = "tear_down failed: " .. tostring(td_err),
                lineno = 0,
                fatal = false,
                kind = "generic",
              }})
            end
          end

          if ok and #ctx.failures == 0 then
            total_passed = total_passed + 1
            local hdr = "{esc_full} ({esc_sp_basename})"
            print("[ PASS ] " .. hdr)
            _record_test("pass", hdr)
          else
            total_failed = total_failed + 1
            local header_line = get_first_sp_line(ctx.failures)
            local hdr = (header_line > 0)
              and ("{esc_full} ({esc_sp_basename}:" .. header_line .. ")")
              or "{esc_full} ({esc_sp_basename})"
            print("[ FAIL ] " .. hdr)
            local details = {{}}
            for _, f in ipairs(ctx.failures) do
              print_failure(f, details)
            end
            if not ok then
              local has_fatal = false
              for _, f in ipairs(ctx.failures) do
                if f.fatal then has_fatal = true break end
              end
              if not has_fatal then
                local em = "Unhandled Error: " .. tostring(err)
                print("  " .. em)
                table.insert(details, em)
              end
            end
            _record_test("fail", hdr, details)
          end
        end
      end
    end
  end
  ''')

  return blocks


def _build_lua_test_harness(
  sp_file: str,
  out_lua: str,
  standalone_tests: list[str],
  suite_tests: dict[str, list[str]],
  filter_pattern: str | None,
  result_json: str | None = None,
) -> str:
  """Constructs a self-contained Lua 5.1 script that executes discovered tests.
  """
  workspace_root = str(Path(__file__).resolve().parent.parent.parent)
  from sapphire.semantics.module_resolver import find_sapphire_lib_dir

  lib_dir = str(
    Path(
      find_sapphire_lib_dir() or (Path(workspace_root) / "sapphire" / "lib")
    ).resolve()
  )
  lib_parent = str(Path(lib_dir).parent)
  sp_dir = str(Path(sp_file).resolve().parent)
  out_dir = str(Path(out_lua).resolve().parent)
  esc_workspace_root = _escape_lua_string(workspace_root)
  esc_lib_dir = _escape_lua_string(lib_dir)
  esc_lib_parent = _escape_lua_string(lib_parent)
  esc_sp_dir = _escape_lua_string(sp_dir)
  esc_out_dir = _escape_lua_string(out_dir)
  esc_out_lua = _escape_lua_string(out_lua)
  esc_sp_basename = _escape_lua_string(Path(sp_file).name)
  esc_result_json = _escape_lua_string(result_json or "")

  pkg_path = (
    f'package.path = "{esc_out_dir}/?.lua;{esc_out_dir}/?/init.lua;'
    f"{esc_lib_dir}/?.lua;"
    f"{esc_lib_dir}/?/init.lua;"
    f"{esc_lib_parent}/?.lua;"
    f"{esc_lib_parent}/?/init.lua;"
    f"{esc_workspace_root}/?.lua;"
    f"{esc_workspace_root}/?/init.lua;"
    f'{esc_sp_dir}/?.lua;{esc_sp_dir}/?/init.lua;" .. package.path'
  )
  dofile_stmt = (
    f"local target_mod_ok, target_mod = pcall(function() "
    f'return dofile("{esc_out_lua}") end)'
  )
  lua_script_lines = [
    pkg_path,
    _LUA_RELATIVE_LOADER,
    'local testing = require("std.testing")',
    "local total_passed = 0",
    "local total_failed = 0",
    _LUA_HARNESS_HELPERS,
    dofile_stmt,
    "if not target_mod_ok then",
    "  total_failed = 1",
    f'  local hdr = "{esc_sp_basename} (module load error)"',
    "  local em = tostring(target_mod)",
    '  print("[ FAIL ] " .. hdr)',
    '  print("  " .. em)',
    '  _record_test("fail", hdr, { em })',
    f'  _write_results("{esc_result_json}")',
    "  os.exit(1)",
    "end",
  ]
  lua_script_lines.extend(
    _emit_lua_standalone_tests(
      standalone_tests, esc_sp_basename, filter_pattern
    )
  )
  lua_script_lines.extend(
    _emit_lua_suite_tests(suite_tests, esc_sp_basename, filter_pattern)
  )
  lua_script_lines.append(f'_write_results("{esc_result_json}")')
  lua_script_lines.append("os.exit((total_failed > 0) and 1 or 0)")
  return "\n".join(lua_script_lines)
