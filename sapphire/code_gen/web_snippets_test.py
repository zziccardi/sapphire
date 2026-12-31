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


_BLOG_EXCLUDED_FILES = frozenset({"readme.md", "agents.md"})
_SKIP_FENCE_FLAGS = frozenset({"fragment", "no-check"})


def _extract_checkable_sapphire_blocks(markdown_text: str) -> list[str]:
  """Extracts complete Sapphire fenced code blocks from a Markdown document.

  Skips partial excerpts annotated with `fragment` or `no-check` (for example,
  ```` ```sapphire fragment ````) and ignores inner fences inside other code
  blocks.
  """
  blocks: list[str] = []
  in_fence = False
  collecting = False
  current: list[str] = []

  for line in markdown_text.splitlines():
    stripped = line.strip()
    if stripped.startswith("```"):
      if not in_fence:
        in_fence = True
        tokens = stripped[3:].strip().lower().split()
        lang = tokens[0] if tokens else ""
        flags = set(tokens[1:])
        collecting = lang in {"sapphire", "sp"} and not (
            flags & _SKIP_FENCE_FLAGS
        )
        current = []
      else:
        if collecting:
          blocks.append("\n".join(current))
        in_fence = False
        collecting = False
        current = []
      continue
    if in_fence and collecting:
      current.append(line)

  return blocks


class WebSnippetsTest(unittest.TestCase):
  """Verifies website Sapphire code snippets compile and Lua previews match."""

  def _read_repo_file(self, *parts: str) -> str:
    path = os.path.join(_REPO_ROOT, *parts)
    with open(path, encoding="utf-8") as f:
      return f.read()

  def _assert_sapphire_compiles_cleanly(self, code: str, label: str) -> None:
    ast = parse_source(code)
    checker = TypeChecker()
    checker.check(ast)
    self.assertEqual(
        checker.errors,
        [],
        f"{label} failed type-check: {checker.errors}",
    )
    self.assertEqual(
        checker.warnings,
        [],
        f"{label} emitted warnings: {checker.warnings}",
    )

  def test_index_astro_showcase_tabs_compile(self):
    src = self._read_repo_file("web", "src", "data", "homepage_snippets.ts")
    matches = re.findall(
        r"id:\s*'([^']+)'[\s\S]*?code:\s*`([\s\S]*?)`", src
    )
    self.assertGreaterEqual(
        len(matches),
        5,
        "Expected at least 5 SHOWCASE_TABS in homepage_snippets.ts",
    )
    for tab_id, code in matches:
      with self.subTest(tab=tab_id):
        self._assert_sapphire_compiles_cleanly(code, f"Showcase tab '{tab_id}'")

  def test_readme_at_a_glance_snippet_compiles_without_warnings(self):
    readme = self._read_repo_file("README.md")
    blocks = re.findall(r"```sapphire\n([\s\S]*?)\n```", readme)
    self.assertGreaterEqual(len(blocks), 1, "Expected Sapphire snippet in README.md")
    for idx, code in enumerate(blocks):
      with self.subTest(block=idx):
        self._assert_sapphire_compiles_cleanly(code, f"README.md block #{idx}")

  def _check_blog_dir_snippets(self, blog_dir: str) -> int:
    if not os.path.isdir(blog_dir):
      return 0
    checked_blocks = 0
    post_files = sorted(
        name
        for name in os.listdir(blog_dir)
        if name.endswith(".md") and name.lower() not in _BLOG_EXCLUDED_FILES
    )
    for name in post_files:
      with open(os.path.join(blog_dir, name), encoding="utf-8") as f:
        raw = f.read()
      blocks = _extract_checkable_sapphire_blocks(raw)
      for idx, code in enumerate(blocks):
        with self.subTest(post=name, block=idx):
          self._assert_sapphire_compiles_cleanly(
              code, f"docs/blog/{name} block #{idx}"
          )
          checked_blocks += 1
    return checked_blocks

  def test_extract_checkable_sapphire_blocks_filters_fragments(self):
    sample_post = "\n".join([
        "---",
        "title: Sample",
        "---",
        "",
        "```sapphire",
        "func greet(name: String): String {",
        '  return f"Hi, {name}!";',
        "}",
        "```",
        "",
        "```sapphire fragment",
        "incomplete_syntax_example(",
        "```",
        "",
        "```sp no-check",
        "also_skipped(",
        "```",
        "",
        "```python",
        "print('ignored')",
        "```",
    ])
    with tempfile.TemporaryDirectory() as tmp_dir:
      with open(os.path.join(tmp_dir, "README.md"), "w", encoding="utf-8") as f:
        f.write("```sapphire\ninvalid_readme_ignored(\n```\n")
      with open(os.path.join(tmp_dir, "sample.md"), "w", encoding="utf-8") as f:
        f.write(sample_post)
      self.assertEqual(self._check_blog_dir_snippets(tmp_dir), 1)
    self.assertEqual(
        self._check_blog_dir_snippets(os.path.join(_REPO_ROOT, "nonexistent")),
        0,
    )

  def test_blog_posts_sapphire_snippets_compile(self):
    self._check_blog_dir_snippets(os.path.join(_REPO_ROOT, "docs", "blog"))

  def test_index_astro_host_interop_snippet_and_lua_preview(self):
    src = self._read_repo_file("web", "src", "data", "homepage_snippets.ts")
    sp_match = re.search(
        r"export const HOST_SAPPHIRE_CODE = `([\s\S]*?)`;", src
    )
    lua_match = re.search(
        r"export const HOST_LUA_CODE = `([\s\S]*?)`;", src
    )
    self.assertIsNotNone(
        sp_match, "Missing HOST_SAPPHIRE_CODE in homepage_snippets.ts"
    )
    self.assertIsNotNone(
        lua_match, "Missing HOST_LUA_CODE in homepage_snippets.ts"
    )
    assert sp_match is not None and lua_match is not None

    sp_code = sp_match.group(1)
    preview_lua = lua_match.group(1)

    with tempfile.TemporaryDirectory() as tmp_dir:
      sp_path = os.path.join(tmp_dir, "game.sp")
      out_lua = os.path.join(tmp_dir, "main.lua")
      with open(sp_path, "w", encoding="utf-8") as f:
        f.write(sp_code)
      checker = TypeChecker(source_file_path=sp_path, source_content=sp_code)
      checker.check(parse_source(sp_code))
      self.assertEqual(
          checker.errors,
          [],
          f"hostSapphireCode failed type-check: {checker.errors}",
      )
      self.assertEqual(
          checker.warnings,
          [],
          f"hostSapphireCode emitted warnings: {checker.warnings}",
      )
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
