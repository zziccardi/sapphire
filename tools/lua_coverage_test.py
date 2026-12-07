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


if __name__ == "__main__":
  unittest.main()
