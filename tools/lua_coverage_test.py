"""Unit tests for tools/lua_coverage.py."""

import os
import tempfile
import unittest
from unittest.mock import patch

from tools import lua_coverage


class LuaCoverageTest(unittest.TestCase):
  def _write_temp_lua(self, content: str) -> str:
    fd, path = tempfile.mkstemp(suffix=".lua")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
      f.write(content)
    self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
    return path

  def test_executable_lines_handles_comments_and_long_strings(self):
    src = """-- header comment
--[[
  block comment
  line 4
]]
local x = 1
local s = [[
  long string body
]]
local function helper()
  return x + 1
end
"""
    path = self._write_temp_lua(src)
    lines = lua_coverage._executable_lines(path)
    self.assertIn(6, lines)
    self.assertIn(7, lines)
    self.assertNotIn(8, lines)
    self.assertNotIn(3, lines)
    self.assertNotIn(10, lines)
    self.assertIn(11, lines)
    self.assertNotIn(12, lines)

  def test_executable_lines_respects_ignore_pragmas(self):
    src = """local a = 1
local b = 2 -- cov: ignore
-- cov: ignore-start
local c = 3
local d = 4
-- cov: ignore-end
local e = 5
"""
    path = self._write_temp_lua(src)
    lines = lua_coverage._executable_lines(path)
    self.assertEqual(lines, {1, 7})

  def test_fail_under_enforced(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      lua_path = os.path.join(tmp_dir, "sample.lua")
      with open(lua_path, "w", encoding="utf-8") as f:
        f.write("local a = 1\nlocal b = 2\n")

      class FakeProc:
        returncode = 0
        stdout = ""
        stderr = ""

      def fake_run(cmd, cwd=None, env=None, capture_output=True, text=True):
        log_path = env["SAPPHIRE_LUA_COV_LOG"]
        with open(log_path, "a", encoding="utf-8") as log_f:
          log_f.write(f"{lua_path}:1\n")
        return FakeProc()

      with (
          patch.object(lua_coverage, "_STD_DIR", tmp_dir),
          patch.object(lua_coverage, "_LUA_COVERAGE_COMMANDS", [["true"]]),
          patch.object(lua_coverage.subprocess, "run", side_effect=fake_run),
      ):
        self.assertEqual(lua_coverage.run_lua_coverage(fail_under=50.0), 0)
        self.assertEqual(lua_coverage.run_lua_coverage(fail_under=80.0), 1)

  def test_collect_hits_merges_per_worker_logs(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      with open(
        os.path.join(tmp_dir, "cov_hits_a_1.log"), "w", encoding="utf-8"
      ) as fh:
        fh.write("/repo/sapphire/lib/std/math.lua:10\n")
      with open(
        os.path.join(tmp_dir, "cov_hits_b_2.log"), "w", encoding="utf-8"
      ) as fh:
        fh.write("/repo/sapphire/lib/std/math.lua:20\n")
        fh.write("/repo/sapphire/lib/std/os.lua:5\n")
      merged = lua_coverage._collect_hits_from_dir(tmp_dir)
      self.assertEqual(merged["math.lua"], {10, 20})
      self.assertEqual(merged["os.lua"], {5})

  def test_executable_lines_handles_leveled_and_single_line_brackets(self):
    src = """--[[ single line block comment ]]
--[=[
  leveled block comment with ]] inside
  still commented
]=]
local a = [[single line long string]]
local b = [=[
  leveled string with ]] inside
]=]
local c = 42
"""
    path = self._write_temp_lua(src)
    lines = lua_coverage._executable_lines(path)
    self.assertEqual(lines, {6, 7, 10})

  def test_collect_hits_ignores_non_matching_subdirs_and_malformed_lines(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      os.makedirs(os.path.join(tmp_dir, "cov_hits_dir.log"))
      with open(os.path.join(tmp_dir, "other.txt"), "w", encoding="utf-8") as f:
        f.write("/repo/sapphire/lib/std/math.lua:1\n")
      with open(
        os.path.join(tmp_dir, "cov_hits_mix.log"), "w", encoding="utf-8"
      ) as f:
        f.write("no_colon_line\n")
        f.write("/repo/sapphire/lib/std/math.lua:notanint\n")
        f.write("/repo/sapphire/lib/std/math.lua:7\n")
      merged = lua_coverage._collect_hits_from_dir(tmp_dir)
      self.assertEqual(merged, {"math.lua": {7}})

  def test_run_lua_coverage_propagates_subprocess_failure_and_main_cli(self):
    class FailProc:
      returncode = 3
      stdout = "out msg\n"
      stderr = "err msg\n"

    with (
      patch.object(lua_coverage, "_LUA_COVERAGE_COMMANDS", [["false"]]),
      patch.object(lua_coverage.subprocess, "run", return_value=FailProc()),
      patch.object(lua_coverage.sys, "argv", ["lua_coverage.py", "--fail-under", "50"]),
    ):
      self.assertEqual(lua_coverage.main(), 3)

  def test_real_lua_hook_records_std_hits_via_cov_dir(self):
    import shutil
    import subprocess

    lua_bin = (
      shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found on PATH")

    with tempfile.TemporaryDirectory() as tmp_dir:
      hook_path = os.path.join(tmp_dir, "cov_hook.lua")
      std_dir = os.path.join(tmp_dir, "std")
      os.makedirs(std_dir)
      mod_path = os.path.join(std_dir, "demo.lua")
      with open(hook_path, "w", encoding="utf-8") as f:
        f.write(lua_coverage._LUA_HOOK_TEMPLATE)
      with open(mod_path, "w", encoding="utf-8") as f:
        f.write("local M = {}\nfunction M.add(a, b)\n  return a + b\nend\nreturn M\n")

      env = os.environ.copy()
      env["LUA_INIT"] = f"@{hook_path}"
      env["SAPPHIRE_LUA_COV_DIR"] = tmp_dir
      proc = subprocess.run(
        [
          lua_bin,
          "-e",
          f"package.path = {tmp_dir + '/?.lua;'!r} .. package.path; "
          "local m = require('std.demo'); assert(m.add(2, 3) == 5)",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
      )
      self.assertEqual(proc.returncode, 0, f"Lua hook failed:\n{proc.stderr}")
      hits = lua_coverage._collect_hits_from_dir(tmp_dir)
      self.assertIn("demo.lua", hits)
      self.assertIn(3, hits["demo.lua"])


if __name__ == "__main__":
  unittest.main()
