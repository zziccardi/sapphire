"""Host runtime executable discovery and Love2D run-output helpers for the CLI.

Centralizes Love2D, Python, and Lua binary resolution across Unix, macOS,
Windows, and frozen PyInstaller bundles so `sapphire/cli/sapphire.py` and
`sapphire/cli/test_runner.py` stay focused and compact.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

_SAPPHIRE_LUA_HEADER_PREFIX = "-- Sapphire Lua 5.1"


def is_sapphire_generated_lua(path: Path) -> bool:
  """Returns True when *path* begins with a Sapphire Lua codegen header."""
  try:
    with path.open("r", encoding="utf-8") as fh:
      first_line = fh.readline(256)
  except OSError:
    return False
  return first_line.startswith(_SAPPHIRE_LUA_HEADER_PREFIX)


def resolve_love2d_run_output(source_file: str) -> str:
  """Resolves default `main.lua` output for `sapphire run -t love2d`.

  Love2D only boots `main.lua` in the target directory, so `sapphire run
  game.sp -t love2d` emits `main.lua` alongside `game.sp`. To avoid clobbering
  a hand-written `main.lua` in mixed Lua/Sapphire repositories, refuse implicit
  renames when an existing `main.lua` lacks Sapphire's generated header.
  """
  src_path = Path(source_file)
  main_lua = src_path.parent / "main.lua"
  if (
    src_path.stem != "main"
    and main_lua.exists()
    and not is_sapphire_generated_lua(main_lua)
  ):
    print(
      f"Error: Refusing to overwrite existing non-Sapphire '{main_lua}'. "
      "Pass '-o main.lua' to overwrite explicitly or '-o <dir>/main.lua' to "
      "emit into a separate directory.",
      file=sys.stderr,
    )
    sys.exit(1)
  return str(main_lua)


def love_binary_candidates() -> list[str]:
  """Returns standard macOS and Windows Love2D executable candidates."""
  candidates = [
    "/Applications/love.app/Contents/MacOS/love",
    str(Path("~/Applications/love.app/Contents/MacOS/love").expanduser()),
    "/opt/homebrew/bin/love",
    "/usr/local/bin/love",
  ]
  win_roots = [
    os.environ.get("ProgramFiles"),
    os.environ.get("ProgramFiles(x86)"),
  ]
  local_app_data = os.environ.get("LOCALAPPDATA")
  if local_app_data:
    win_roots.append(str(Path(local_app_data) / "Programs"))
  candidates.extend(
    str(Path(root) / "LOVE" / "love.exe") for root in win_roots if root
  )
  if sys.platform == "win32":
    for fallback in (
      r"C:\Program Files\LOVE\love.exe",
      r"C:\Program Files (x86)\LOVE\love.exe",
    ):
      if fallback not in candidates:
        candidates.append(fallback)
  return candidates


def find_love_binary() -> str | None:
  """Locates Love2D executable across LOVE_BIN, PATH, and standard OS paths."""
  env_bin = os.environ.get("LOVE_BIN")
  if env_bin:
    if Path(env_bin).is_file():
      return env_bin
    resolved = shutil.which(env_bin)
    if resolved:
      return resolved

  for name in ("love", "love2d", "lovec"):
    binary = shutil.which(name)
    if binary:
      return binary

  for candidate in love_binary_candidates():
    if Path(candidate).is_file() and (
      sys.platform == "win32" or os.access(candidate, os.X_OK)
    ):
      return candidate

  return None


def find_python_binary() -> str | None:
  """Locates a Python interpreter for executing transpiled `-t python` output.

  When running inside a frozen standalone bundle (PyInstaller), `sys.executable`
  points to the `sapphire` binary itself rather than a Python interpreter, so
  discover `python3` / `python` on PATH instead.
  """
  if not getattr(sys, "frozen", False):
    return sys.executable
  return shutil.which("python3") or shutil.which("python")


def resolve_script_exec_cmd(
  target: str, out_path: str, lua_finder
) -> list[str]:
  """Resolves `[interpreter, out_path]` for Lua or Python script execution."""
  if target in ("lua", "lua5.1"):
    lua_bin = lua_finder()
    if not lua_bin:
      print(
        "Error: Lua interpreter ('lua', 'luajit', or 'lua5.1')"
        " not found in PATH.",
        file=sys.stderr,
      )
      sys.exit(1)
    return [lua_bin, out_path]

  python_bin = find_python_binary()
  if not python_bin:
    print(
      "Error: Python interpreter ('python3' or 'python') not found in PATH. "
      "Install Python 3.12+ to run '-t python', or use '-t lua', '-t love2d', "
      "'build', 'check', or 'lsp' without Python.",
      file=sys.stderr,
    )
    sys.exit(1)
  return [python_bin, out_path]


def run_python_script(script_path: str):
  """Runs *script_path* under the discovered Python interpreter.

  When running in a frozen standalone build without Python on PATH, returns a
  synthetic non-zero `CompletedProcess` with actionable stderr guidance so
  callers reuse their standard subprocess failure handling.
  """
  import subprocess

  python_bin = find_python_binary()
  if not python_bin:
    return subprocess.CompletedProcess(
      args=[script_path],
      returncode=1,
      stdout="",
      stderr=(
        "Error: Python interpreter not found in PATH. "
        "Run 'sapphire test -t lua' instead.\n"
      ),
    )
  return subprocess.run(
    [python_bin, script_path], capture_output=True, text=True
  )
