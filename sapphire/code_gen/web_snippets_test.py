"""Regression tests validating Sapphire & Lua snippets on the website.

Ensures hardcoded Sapphire snippets in `web/src/pages/index.astro` parse and
type-check cleanly, and that generated Lua previews in `index.astro` and
`web/src/data/examples.ts` stay synchronized with the Lua transpiler output.
"""

import os
import re
import tempfile
import unittest

from sapphire.code_gen.transpiler import transpile_file
from sapphire.semantics.type_checker import TypeChecker
from testing.test_utils import parse_source

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..")
)


def _strip_lua_runtime_preamble(lua_code: str) -> str:
  """Strips Sapphire's emitted Lua runtime header down to user module code."""
  marker = "-- Generated from:"
  if marker in lua_code:
    lua_code = lua_code.split(marker, 1)[1]
    lua_code = lua_code.split("\n", 1)[1] if "\n" in lua_code else ""
  lines = [
      line.rstrip()
      for line in lua_code.splitlines()
      if line.strip() and not line.strip().startswith("--")
  ]
  return "\n".join(lines)


def _normalize_preview_lua(preview_code: str) -> str:
  """Normalizes a website Lua preview snippet for structural comparison."""
  lines = [
      line.rstrip()
      for line in preview_code.splitlines()
      if line.strip() and not line.strip().startswith("--")
  ]
  return "\n".join(lines)


class WebSnippetsTest(unittest.TestCase):
  """Verifies website Sapphire code snippets compile and Lua previews match."""

  def _read_repo_file(self, *parts: str) -> str:
    path = os.path.join(_REPO_ROOT, *parts)
    with open(path, encoding="utf-8") as f:
      return f.read()

  def test_index_astro_showcase_tabs_compile(self):
    src = self._read_repo_file("web", "src", "pages", "index.astro")
    matches = re.findall(
        r"id:\s*'([^']+)'[\s\S]*?code:\s*`([\s\S]*?)`", src
    )
    self.assertGreaterEqual(
        len(matches), 5, "Expected at least 5 showcaseTabs in index.astro"
    )
    for tab_id, code in matches:
      with self.subTest(tab=tab_id):
        ast = parse_source(code)
        checker = TypeChecker()
        checker.check(ast)
        self.assertEqual(
            checker.errors,
            [],
            f"Showcase tab '{tab_id}' failed type-check: {checker.errors}",
        )

  def test_index_astro_host_interop_snippet_and_lua_preview(self):
    src = self._read_repo_file("web", "src", "pages", "index.astro")
    sp_match = re.search(
        r"const hostSapphireCode = `([\s\S]*?)`;", src
    )
    lua_match = re.search(
        r"const hostLuaCode = `([\s\S]*?)`;", src
    )
    self.assertIsNotNone(sp_match, "Missing hostSapphireCode in index.astro")
    self.assertIsNotNone(lua_match, "Missing hostLuaCode in index.astro")
    assert sp_match is not None and lua_match is not None

    sp_code = sp_match.group(1)
    preview_lua = lua_match.group(1)

    with tempfile.TemporaryDirectory() as tmp_dir:
      sp_path = os.path.join(tmp_dir, "game.sp")
      out_lua = os.path.join(tmp_dir, "main.lua")
      with open(sp_path, "w", encoding="utf-8") as f:
        f.write(sp_code)
      transpile_file(
          sp_path,
          out_lua,
          target="lua",
          quiet=True,
          raise_on_error=True,
          use_runtime_module=True,
      )
      with open(out_lua, encoding="utf-8") as f:
        emitted_lua = f.read()

    # Check key emitted functions and statements remain aligned with preview.
    emitted_norm = _strip_lua_runtime_preamble(emitted_lua)
    for expected_line in _normalize_preview_lua(preview_lua).splitlines():
      self.assertIn(
          expected_line,
          emitted_norm,
          f"hostLuaCode drifted from emitted Lua; missing: {expected_line!r}",
      )

  def test_examples_love2d_generated_lua_matches_compiler(self):
    src = self._read_repo_file("web", "src", "data", "examples.ts")
    lua_match = re.search(
        r"const LOVE2D_GENERATED_LUA = `([\s\S]*?)`;", src
    )
    self.assertIsNotNone(
        lua_match, "Missing LOVE2D_GENERATED_LUA in web/src/data/examples.ts"
    )
    assert lua_match is not None
    preview_lua = lua_match.group(1)

    love2d_sp = os.path.join(_REPO_ROOT, "samples", "love2d_demo.sp")
    with tempfile.TemporaryDirectory() as tmp_dir:
      out_lua = os.path.join(tmp_dir, "main.lua")
      transpile_file(
          love2d_sp,
          out_lua,
          target="lua",
          quiet=True,
          raise_on_error=True,
          use_runtime_module=True,
      )
      with open(out_lua, encoding="utf-8") as f:
        emitted_lua = f.read()

    emitted_norm = _strip_lua_runtime_preamble(emitted_lua)
    for expected_line in _normalize_preview_lua(preview_lua).splitlines():
      self.assertIn(
          expected_line,
          emitted_norm,
          "LOVE2D_GENERATED_LUA drifted from samples/love2d_demo.sp Lua "
          f"output; missing line: {expected_line!r}",
      )


if __name__ == "__main__":
  unittest.main()
