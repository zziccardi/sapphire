"""Test discovery, AST parsing, and name mangling for `sapphire test`.

Extracted from `sapphire/cli/test_runner.py`.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

from antlr4 import CommonTokenStream, FileStream

from sapphire.common.errors import SapphireError, SapphireSyntaxError
from sapphire.parser.ast import FuncDeclNode, ImplBlockNode
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.error_listener import CustomErrorListener
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser


class TestDiscoveryError(SapphireError):
  """Raised when test discovery or test suite parsing encounters invalid states.
  """

  pass


IGNORED_WALK_DIRS = frozenset(
  {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "build",
    "dist",
    ".pytest_cache",
  }
)


def find_sp_files(path: str) -> list[str]:
  """Finds all .sp files in a path (file or directory)."""
  if Path(path).is_file():
    return [path]
  elif Path(path).is_dir():
    results = []
    for root, dirs, files in os.walk(path):
      dirs[:] = [d for d in dirs if d not in IGNORED_WALK_DIRS]
      results.extend(str(Path(root) / f) for f in files if f.endswith(".sp"))
    results.sort()
    return results
  else:
    print(f"Error: Path '{path}' not found.", file=sys.stderr)
    sys.exit(1)


def parse_ast(sp_file: str):
  """Parses a Sapphire file and returns its AST root node."""
  input_stream = FileStream(sp_file, encoding="utf-8")
  error_listener = CustomErrorListener(
    file_path=sp_file, source_content=input_stream, quiet=True
  )
  lexer = SapphireLexer(input_stream)
  lexer.removeErrorListeners()
  lexer.addErrorListener(error_listener)
  stream = CommonTokenStream(lexer)
  parser = SapphireParser(stream)
  parser.removeErrorListeners()
  parser.addErrorListener(error_listener)
  tree = parser.program()
  if error_listener.errors > 0:
    err_text = (
      "\n".join(error_listener.error_messages)
      if error_listener.error_messages
      else f"Parsing failed with {error_listener.errors} syntax error(s)."
    )
    raise SapphireSyntaxError(err_text, file_path=sp_file)
  builder = ASTBuilder()
  return builder.visit(tree)


def discover_tests(
  ast, warnings: list[str] | None = None
) -> tuple[list[str], dict[str, list[str]]]:
  """Discovers standalone @test functions and struct-based TestCase methods.

  Args:
    ast: The parsed AST node.
    warnings: Optional list to collect discovery warnings (e.g. methods named
      with 'test_' prefix but missing '@test' annotation).

  Returns:
    (standalone_test_funcs, {struct_name: [test_methods]})
  """
  standalone_tests = []
  suite_tests = {}

  # Check imports to ensure std.testing is referenced
  for imp in getattr(ast, "imports", []):
    if imp.path == "std.testing" or imp.path.startswith("std.testing"):
      break

  # Discover standalone @test functions
  for stmt in getattr(ast, "declarations", []):
    if isinstance(stmt, FuncDeclNode):
      has_test_ann = any(
        getattr(ann, "name", "") == "test"
        for ann in getattr(stmt, "annotations", [])
      )
      if has_test_ann:
        standalone_tests.append(stmt.name)
      elif stmt.name.startswith("test_") and warnings is not None:
        warnings.append(
          f"Function '{stmt.name}' begins with 'test_' but is missing "
          "'@test' annotation; it will not be executed as a test."
        )

    # Discover impl blocks for structs implementing TestCase
    elif isinstance(stmt, ImplBlockNode):
      trait_name = stmt.trait_name
      if trait_name and (
        trait_name == "TestCase" or trait_name.endswith(".TestCase")
      ):
        struct_name = stmt.struct_name
        test_methods = []
        for member in stmt.members:
          func_decl = getattr(member, "func_decl", member)
          if isinstance(func_decl, FuncDeclNode):
            has_test_ann = any(
              getattr(a, "name", "") == "test"
              for a in getattr(func_decl, "annotations", [])
            )
            if has_test_ann:
              test_methods.append(func_decl.name)
            elif func_decl.name.startswith("test_") and warnings is not None:
              warnings.append(
                f"Method '{struct_name}.{func_decl.name}' begins with "
                "'test_' but is missing '@test' annotation; it will not be "
                "executed as a test."
              )
        if test_methods:
          suite_tests.setdefault(struct_name, []).extend(test_methods)

  return standalone_tests, suite_tests


def get_source_line(sp_file: str, lineno: int) -> str | None:
  """Reads a specific 1-indexed line from a source file."""
  try:
    with Path(sp_file).open(encoding="utf-8") as f:
      lines = f.readlines()
      if 1 <= lineno <= len(lines):
        return lines[lineno - 1].rstrip("\r\n")
  except Exception:
    pass
  return None


def find_lua_binary() -> str | None:
  """Locates a Lua 5.1-compatible interpreter across PATH and standard paths."""
  binary = (
    shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua")
  )
  if binary:
    return binary

  candidates = [
    "/opt/homebrew/bin/luajit",
    "/opt/homebrew/bin/lua5.1",
    "/usr/local/bin/luajit",
    "/usr/local/bin/lua5.1",
    "/usr/bin/luajit",
    "/usr/bin/lua5.1",
    "/opt/homebrew/bin/lua",
    "/usr/local/bin/lua",
    "/usr/bin/lua",
  ]
  for candidate in candidates:
    if Path(candidate).is_file() and os.access(candidate, os.X_OK):
      return candidate

  return None


def _mangle_python_name(name: str) -> str:
  """Mirrors PythonTranspiler._mangle_name for looking up generated symbols."""
  from sapphire.code_gen.python_runtime import PYTHON_RESERVED_WORDS

  if not name or name in ("self", "__init__", "__del__", "main"):
    return name
  if name in PYTHON_RESERVED_WORDS:
    return f"{name}_"
  return name


def _mangle_lua_name(name: str) -> str:
  """Mirrors LuaTranspiler._mangle_name for looking up generated symbols."""
  from sapphire.code_gen.lua_transpiler import LUA_RESERVED_WORDS

  if not name or name in ("self", "__init__", "__del__", "_init_sapphire"):
    return name
  if name in LUA_RESERVED_WORDS:
    return f"{name}_"
  return name


def _parse_test_output_lines(output: str, sp_file: str) -> list[dict[str, Any]]:
  """Parses [ PASS ] / [ FAIL ] lines from captured test runner output."""
  records: list[dict[str, Any]] = []
  current: dict[str, Any] | None = None
  for raw_line in output.splitlines():
    stripped = raw_line.strip()
    if stripped.startswith("[ PASS ] "):
      name = stripped[len("[ PASS ] ") :]
      current = {"status": "pass", "name": name, "file": sp_file}
      records.append(current)
    elif stripped.startswith("[ FAIL ] "):
      name = stripped[len("[ FAIL ] ") :]
      current = {
        "status": "fail",
        "name": name,
        "file": sp_file,
        "details": [],
      }
      records.append(current)
    elif current is not None and current["status"] == "fail" and stripped:
      current["details"].append(stripped)
  return records


def _file_may_contain_tests(sp_file: str) -> bool:
  """Fast text pre-check to skip ANTLR parsing of non-test .sp files."""
  try:
    with Path(sp_file).open(encoding="utf-8") as f:
      content = f.read()
  except OSError:  # pragma: no cover
    return True
  return "@test" in content or "test_" in content
