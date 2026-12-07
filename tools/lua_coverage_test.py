"""Unit tests for tools/lua_coverage.py."""

import os
import tempfile
import unittest

from tools.lua_coverage import _executable_lines


class TestLuaCoverage(unittest.TestCase):
  """Tests executable line detection in Lua 5.1 source files."""

  def test_executable_lines_skips_comments_and_multiline_strings(self):
    lua_src = """-- header comment
--[[
  block comment line 1
  block comment line 2
]]
local x = 1
local cdef = [[
  int setenv(const char *name, const char *value, int overwrite);
  int unsetenv(const char *name);
]]
local function helper(a)
  if a > 0 then
    return a
  else
    return 0
  end
end
return x
"""
    with tempfile.TemporaryDirectory() as tmp:
      path = os.path.join(tmp, "sample.lua")
      with open(path, "w", encoding="utf-8") as f:
        f.write(lua_src)
      lines = _executable_lines(path)

    # Line 6: local x = 1
    # Line 7: local cdef = [[
    # Line 12: if a > 0 then
    # Line 13: return a
    # Line 15: return 0
    # Line 18: return x
    self.assertIn(6, lines)
    self.assertIn(7, lines)
    self.assertNotIn(8, lines)
    self.assertNotIn(9, lines)
    self.assertNotIn(10, lines)
    self.assertNotIn(3, lines)
    self.assertIn(12, lines)
    self.assertIn(13, lines)
    self.assertIn(15, lines)
    self.assertIn(18, lines)


if __name__ == "__main__":
  unittest.main()
