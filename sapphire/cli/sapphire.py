"""Unified CLI entry point for the Sapphire programming language.

Provides commands to compile Sapphire code (`build`) and compile & run in one
step (`run`).
"""

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from antlr4 import FileStream

from sapphire.cli.diagnostics import Diagnostic, format_diagnostic
from sapphire.cli.native_target import (
  build_native_command,
  run_native_command,
  validate_native_lowering,
)
from sapphire.cli.native_target import (
  dump_mir_command as dump_mir_command,
)
from sapphire.code_gen.native_backend import is_native_target
from sapphire.code_gen.transpiler import (
  _instantiate_transpiler,
  is_stdlib_stub,
  transpile_file,
)
from sapphire.code_gen.transpiler_registry import TranspilerRegistry
from sapphire.common.errors import SapphireError, SapphireSyntaxError
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.error_listener import CustomErrorListener
from sapphire.parser.parse_utils import parse_source
from sapphire.semantics.module_resolver import (
  find_sapphire_lib_dir,
  resolve_module_path,
)
from sapphire.semantics.type_checker import SemanticError, TypeChecker

src_dir = str(Path(__file__).resolve().parent.parent)
root_dir = str(Path(src_dir).parent)

TARGET_CHOICES = ["python", "lua", "lua5.1", "love2d", "love", "native", "llvm"]


def _collect_sp_watch_files(root_path: str) -> dict[str, float]:
  """Collects modification times for all .sp files in the project and source
  directory.
  """
  watch_files = {}
  paths_to_check = {
    str(Path(root_path).resolve().parent) or ".",
    str(Path.cwd()),
  }
  from sapphire.cli.test_runner import IGNORED_WALK_DIRS

  for dir_path in paths_to_check:
    for root, dirs, files in os.walk(dir_path):
      dirs[:] = [d for d in dirs if d not in IGNORED_WALK_DIRS]
      for f in files:
        if f.endswith(".sp"):
          p = str(Path(root) / f)
          with contextlib.suppress(OSError):
            watch_files[p] = Path(p).stat().st_mtime
  return watch_files


def _prepare_exec_env() -> dict[str, str]:
  """Prepares execution environment with standard Sapphire library paths."""
  env = os.environ.copy()
  discovered_lib = find_sapphire_lib_dir()
  lib_dir = discovered_lib or str(Path(src_dir) / "lib")
  lib_parent = str(Path(lib_dir).parent)

  # Do NOT add `lib/std` directly to PYTHONPATH: `lib/std/math.py`,
  # `lib/std/os.py`, and `lib/std/time.py` would shadow Python's stdlib
  # modules whenever transpiled code or `@extern` bindings import them.
  py_paths = []
  for p in (root_dir, lib_parent, lib_dir):
    if p and p not in py_paths:
      py_paths.append(p)
  if env.get("PYTHONPATH"):
    py_paths.append(env["PYTHONPATH"])
  env["PYTHONPATH"] = os.pathsep.join(py_paths)

  lua_paths = [
    f"{lib_dir}/?.lua",
    f"{lib_dir}/?/init.lua",
    f"{lib_dir}/love2d/?.lua",
    f"{lib_parent}/?.lua",
  ]
  if env.get("LUA_PATH"):
    lua_paths.append(env["LUA_PATH"])
  else:
    lua_paths.append(";;")
  env["LUA_PATH"] = ";".join(lua_paths)
  return env


def _run_dev_watcher(
  source_file: str,
  output_file: str,
  target: str,
  sourcemap: bool,
  cmd: list[str],
  verbose: bool = False,
  exec_env: dict[str, str] | None = None,
):
  """Spawns process and watches source files for live hot-reloading."""
  print(
    "\n[Sapphire Dev Mode] Starting process with live hot-reloading: "
    f"{' '.join(cmd)}"
  )
  print(
    "[Sapphire Dev Mode] Watching for file changes... (Press Ctrl+C to stop)"
  )

  if exec_env is None:
    exec_env = _prepare_exec_env()
    if target in ("lua", "lua5.1", "love2d", "love"):
      out_dir = str(Path(output_file).resolve().parent) or "."
      out_lua = f"{out_dir}/?.lua;{out_dir}/?/init.lua"
      exec_env["LUA_PATH"] = f"{out_lua};{exec_env.get('LUA_PATH', ';;')}"
  proc = subprocess.Popen(cmd, env=exec_env)
  watch_files = _collect_sp_watch_files(source_file)

  try:
    while True:
      time.sleep(0.3)
      if proc.poll() is not None and target in ("love2d", "love"):
        sys.exit(proc.returncode)

      current_watch_files = _collect_sp_watch_files(source_file)
      changed = False
      for path, mtime in current_watch_files.items():
        if path not in watch_files or watch_files[path] != mtime:
          changed = True
          break

      if changed:
        watch_files = current_watch_files
        print("\n[Sapphire Dev Mode] File change detected, re-transpiling...")
        try:
          transpile_file(
            source_file,
            output_file,
            target=target,
            sourcemap=sourcemap,
            dev_mode=True,
            quiet=False,
            verbose=verbose,
          )
          if target in ("love2d", "love"):
            resolved_out = Path(output_file).resolve()
            marker_path = resolved_out.parent / ".sapphire_reload"
            marker_path.write_text(f"{resolved_out.name}\n", encoding="utf-8")
          print("[Sapphire Dev Mode] Re-compilation complete.")
          if target not in ("love2d", "love"):
            if proc.poll() is None:
              proc.terminate()
              try:
                proc.wait(timeout=1.0)
              except subprocess.TimeoutExpired:
                proc.kill()
            print("\n--- Re-executing Sapphire Program ---")
            proc = subprocess.Popen(cmd, env=exec_env)
        except Exception as err:
          print(
            f"[Sapphire Dev Mode Error] Compilation failed: {err}",
            file=sys.stderr,
          )

  except KeyboardInterrupt:
    print("\n[Sapphire Dev Mode] Shutting down...")
    if proc.poll() is None:
      proc.terminate()
      try:
        proc.wait(timeout=1.0)
      except subprocess.TimeoutExpired:
        proc.kill()
    sys.exit(0)


_SAPPHIRE_LUA_HEADER_PREFIX = "-- Sapphire Lua 5.1"


def _is_sapphire_generated_lua(path: Path) -> bool:
  """Returns True when *path* begins with a Sapphire Lua codegen header."""
  try:
    with path.open("r", encoding="utf-8") as fh:
      first_line = fh.readline(256)
  except OSError:
    return False
  return first_line.startswith(_SAPPHIRE_LUA_HEADER_PREFIX)


def _resolve_love2d_run_output(source_file: str) -> str:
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
    and not _is_sapphire_generated_lua(main_lua)
  ):
    print(
      f"Error: Refusing to overwrite existing non-Sapphire '{main_lua}'. "
      "Pass '-o main.lua' to overwrite explicitly or '-o <dir>/main.lua' to "
      "emit into a separate directory.",
      file=sys.stderr,
    )
    sys.exit(1)
  return str(main_lua)


def _love_binary_candidates() -> list[str]:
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


def _find_love_binary() -> str | None:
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

  for candidate in _love_binary_candidates():
    if Path(candidate).is_file() and (
      sys.platform == "win32" or os.access(candidate, os.X_OK)
    ):
      return candidate

  return None


def _find_lua_binary() -> str | None:
  """Locates a Lua 5.1-compatible interpreter across PATH and standard paths."""
  from sapphire.cli.test_runner import find_lua_binary

  return find_lua_binary()


def run_command(args):
  """Handles `run` subcommand: compiles and executes a Sapphire file."""
  target = getattr(args, "target", "python").lower()
  if is_native_target(target):
    run_native_command(args)
    return

  source_file = args.source
  if not Path(source_file).exists():
    print(f"Error: File '{source_file}' not found.", file=sys.stderr)
    sys.exit(1)

  dev_mode = getattr(args, "dev", False)
  verbose = getattr(args, "verbose", False)
  ext = ".lua" if target in ("lua", "lua5.1", "love2d", "love") else ".py"
  sourcemap = not getattr(args, "no_sourcemap", False)

  # Default to a temp dir for Python/Lua runs so `sapphire run` never pollutes
  # the source tree; `love2d` emits `main.lua` alongside `conf.lua` and assets.
  tmp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
  if args.output:
    output_file = args.output
  elif target in ("love2d", "love"):
    output_file = _resolve_love2d_run_output(source_file)
  else:
    tmp_dir_obj = tempfile.TemporaryDirectory(prefix="sapphire_run_")
    base_stem = Path(source_file).stem
    output_file = str(Path(tmp_dir_obj.name) / f"_sp_run_{base_stem}{ext}")

  try:
    try:
      out_path = transpile_file(
        source_file,
        output_file,
        target=target,
        sourcemap=sourcemap,
        dev_mode=dev_mode,
        verbose=verbose,
      )
    except SapphireError as e:
      print(f"Error: {e}", file=sys.stderr)
      sys.exit(1)

    exec_env = _prepare_exec_env()
    if target in ("lua", "lua5.1", "love2d", "love"):
      out_dir = str(Path(out_path).resolve().parent) or "."
      out_lua = f"{out_dir}/?.lua;{out_dir}/?/init.lua"
      exec_env["LUA_PATH"] = f"{out_lua};{exec_env.get('LUA_PATH', ';;')}"

    if target in ("love2d", "love"):
      love_bin = _find_love_binary()
      if not love_bin:
        print(
          "Error: Love2D executable ('love') not found in LOVE_BIN, PATH, or "
          "standard installation directories (/Applications/love.app on macOS, "
          "C:\\Program Files\\LOVE\\love.exe on Windows). Set LOVE_BIN to "
          "specify a custom path.",
          file=sys.stderr,
        )
        sys.exit(1)
      run_dir = str(Path(output_file).resolve().parent) or "."
      cmd = [love_bin, run_dir]
      if dev_mode:
        _run_dev_watcher(
          source_file,
          output_file,
          target,
          sourcemap,
          cmd,
          verbose=verbose,
          exec_env=exec_env,
        )
        return
      if verbose:
        print("\n--- Executing Love2D Engine ---")
      result = subprocess.run(cmd, env=exec_env)
      sys.exit(result.returncode)

    if verbose:
      print("\n--- Executing Sapphire Program ---")
    if target in ("lua", "lua5.1"):
      lua_bin = _find_lua_binary()
      if not lua_bin:
        print(
          "Error: Lua interpreter ('lua', 'luajit', or 'lua5.1')"
          " not found in PATH.",
          file=sys.stderr,
        )
        sys.exit(1)
      cmd = [lua_bin, out_path]
    else:
      cmd = [sys.executable, out_path]

    if dev_mode:
      _run_dev_watcher(
        source_file,
        output_file,
        target,
        sourcemap,
        cmd,
        verbose=verbose,
        exec_env=exec_env,
      )
    else:
      result = subprocess.run(cmd, env=exec_env)
      sys.exit(result.returncode)
  finally:
    if tmp_dir_obj is not None:
      tmp_dir_obj.cleanup()


def build_command(args):
  """Handles `build` subcommand: compiles a Sapphire file without executing."""
  target = getattr(args, "target", "python").lower()
  if is_native_target(target):
    build_native_command(args)
    return
  emit_rt_only = getattr(args, "emit_runtime_only", None)
  if emit_rt_only:
    from sapphire.code_gen.transpiler import emit_runtime_module

    out_dir = str(Path(emit_rt_only).resolve().parent) or "."
    rt_path = emit_runtime_module(out_dir, target=target)
    if str(Path(rt_path).resolve()) != str(Path(emit_rt_only).resolve()):
      Path(rt_path).replace(emit_rt_only)
      rt_path = emit_rt_only
    print(f"Built {rt_path}")
    return

  source_file = args.source
  if not source_file:
    print(
      "Error: Source file is required unless --emit-runtime-only is used.",
      file=sys.stderr,
    )
    sys.exit(1)
  if not Path(source_file).exists():
    print(f"Error: File '{source_file}' not found.", file=sys.stderr)
    sys.exit(1)

  dev_mode = getattr(args, "dev", False)
  verbose = getattr(args, "verbose", False)
  ext = ".lua" if target in ("lua", "lua5.1", "love2d", "love") else ".py"
  output_file = args.output or (str(Path(source_file).with_suffix("")) + ext)
  sourcemap = not getattr(args, "no_sourcemap", False)
  use_runtime_module = True if getattr(args, "runtime_module", False) else None
  try:
    out_path = transpile_file(
      source_file,
      output_file,
      target=target,
      sourcemap=sourcemap,
      dev_mode=dev_mode,
      use_runtime_module=use_runtime_module,
      verbose=verbose,
    )
  except SapphireError as e:
    print(f"Error: {e}", file=sys.stderr)
    sys.exit(1)
  if not verbose:
    print(f"Built {out_path}")


def parse_command(args):
  """Handles `parse` subcommand: parses source and prints parse tree preview."""
  source_file = args.source
  if not Path(source_file).exists():
    print(f"Error: File '{source_file}' not found.", file=sys.stderr)
    sys.exit(1)

  print(f"Reading source file: {source_file}...")
  try:
    input_stream = FileStream(source_file, encoding="utf-8")
  except Exception as e:  # pragma: no cover
    print(f"Failed to read file: {e}", file=sys.stderr)
    sys.exit(1)

  error_listener = CustomErrorListener(
    file_path=source_file, source_content=input_stream
  )
  print("Parsing program...")
  parse_res = parse_source(input_stream, error_listener=error_listener)
  parser = parse_res.parser
  tree = parse_res.tree

  if error_listener.errors > 0:
    print(
      f"\nParsing completed with {error_listener.errors} error(s).",
      file=sys.stderr,
    )
    sys.exit(1)
  else:
    print("\nParsing completed successfully with 0 errors!")
    print("\nParse Tree Preview:")
    tree_str = tree.toStringTree(recog=parser)
    if len(tree_str) > 500:
      print(tree_str[:500] + " ... [TRUNCATED]")
    else:
      print(tree_str)


def dump_ast_command(args):
  """Handles `dump-ast` subcommand: parses source and outputs formatted JSON
  AST.
  """
  import json

  source_file = args.source
  if not Path(source_file).exists():
    print(f"Error: File '{source_file}' not found.", file=sys.stderr)
    sys.exit(1)

  print(f"Reading source file: {source_file}...")
  try:
    input_stream = FileStream(source_file, encoding="utf-8")
  except Exception as e:  # pragma: no cover
    print(f"Failed to read file: {e}", file=sys.stderr)
    sys.exit(1)

  error_listener = CustomErrorListener(
    file_path=source_file, source_content=input_stream
  )
  print("Parsing program to Parse Tree...")
  tree = parse_source(input_stream, error_listener=error_listener).tree

  if error_listener.errors > 0:
    print(
      f"\nParsing completed with {error_listener.errors} error(s). AST build "
      "aborted.",
      file=sys.stderr,
    )
    sys.exit(1)

  print("Parse Tree generated successfully.")
  print("Building AST...")
  builder = ASTBuilder()
  try:
    ast = builder.visit(tree)
  except SapphireError as e:
    print(f"Error: {e}", file=sys.stderr)
    sys.exit(1)

  print("AST built successfully!")
  print("\nAST JSON Representation (Preview):")
  ast_dict = ast.to_dict()
  ast_json = json.dumps(ast_dict, indent=2)
  if len(ast_json) > 1000:
    print(ast_json[:1000] + "\n\n... [TRUNCATED] ...")
  else:
    print(ast_json)


def _validate_target_lowering(
  ast: Any,
  file_path: str,
  target: str,
  error_diags: list[Diagnostic],
  formatted_errors: list[str],
) -> None:
  """Runs in-memory target lowering (e.g. `-t lua`/`-t native`) for `check`."""
  if is_native_target(target):
    try:
      validate_native_lowering(file_path)
    except Exception as e:
      msg = f"Target '{target}' lowering failed: {e}"
      error_diags.append(
        Diagnostic(
          severity="error",
          code="E_TRANSPILE",
          message=msg,
          file_path=file_path,
        )
      )
      formatted_errors.append(msg)
    return

  target_info = TranspilerRegistry.get(target)
  src_filename = Path(file_path).name
  transpiler = _instantiate_transpiler(
    target_info,
    src_filename=src_filename,
    sm_builder=None,
    test_mode=False,
    dev_mode=False,
    use_runtime_module=False,
  )

  try:
    transpiler.transpile(ast)
  except Exception as e:
    msg = f"Target '{target}' lowering failed: {e}"
    error_diags.append(
      Diagnostic(
        severity="error",
        code="E_TRANSPILE",
        message=msg,
        file_path=file_path,
      )
    )
    formatted_errors.append(msg)


def _check_file_recursive(
  file_path: str,
  visited: set[str],
  files_checked: list[str],
  error_diags: list[Diagnostic],
  warning_diags: list[Diagnostic],
  formatted_errors: list[str],
  formatted_warnings: list[str],
  target: str | None,
  quiet: bool,
  check_transitive: bool,
  is_root: bool = False,
) -> None:
  """Checks a Sapphire file and optionally its transitive non-stdlib imports."""
  # Guard against cyclic imports using canonicalized absolute paths.
  abs_path = str(Path(file_path).resolve())
  if abs_path in visited:
    return
  visited.add(abs_path)
  files_checked.append(file_path)

  if is_root and not quiet:
    print(f"Reading source file: {file_path}...")

  try:
    input_stream = FileStream(file_path, encoding="utf-8")
  except Exception as e:  # pragma: no cover
    msg = f"Failed to read file: {e}"
    error_diags.append(
      Diagnostic(
        severity="error", code="E_IO", message=msg, file_path=file_path
      )
    )
    formatted_errors.append(msg)
    return

  # Always collect syntax errors quietly; `check_command` prints
  # `formatted_errors`
  # once so root-file syntax errors are never duplicated on stderr.
  error_listener = CustomErrorListener(
    file_path=file_path, source_content=input_stream, quiet=True
  )
  if is_root and not quiet:
    print("Parsing program to Parse Tree...")
  tree = parse_source(input_stream, error_listener=error_listener).tree

  if error_listener.errors > 0:
    error_diags.extend(error_listener.diagnostics)
    formatted_errors.extend(error_listener.error_messages)
    return

  if is_root and not quiet:
    print("Building AST...")
  try:
    ast = ASTBuilder().visit(tree)
  except SapphireSyntaxError as e:
    diag = Diagnostic(
      severity="error",
      code="E_SYNTAX",
      message=e.message,
      file_path=file_path,
      line=e.line,
      column=e.column,
    )
    error_diags.append(diag)
    formatted_errors.append(
      format_diagnostic(
        error_type="Syntax Error",
        message=e.message,
        file_path=file_path,
        line=e.line,
        column=e.column,
        source_content=str(input_stream),
        code="E_SYNTAX",
      )
    )
    return

  if check_transitive:
    for imp in ast.imports:
      sub_source = resolve_module_path(imp.path, source_file_path=file_path)
      if is_stdlib_stub(imp.path, sub_source) or not sub_source:
        continue
      _check_file_recursive(
        sub_source,
        visited,
        files_checked,
        error_diags,
        warning_diags,
        formatted_errors,
        formatted_warnings,
        target=target,
        quiet=True,
        check_transitive=True,
        is_root=False,
      )

  if is_root and not quiet:
    print("Running Semantic Analysis & Type Checker...")
  checker = TypeChecker(
    source_file_path=file_path, source_content=str(input_stream)
  )
  has_semantic_errors = False
  try:
    checker.check(ast)
  except SemanticError:
    has_semantic_errors = True

  for d in checker.diagnostics:
    if d.severity == "warning":
      warning_diags.append(d)
    else:
      error_diags.append(d)
  formatted_warnings.extend(checker.warnings)
  formatted_errors.extend(checker.errors)

  if not has_semantic_errors and target:
    _validate_target_lowering(
      ast, file_path, target, error_diags, formatted_errors
    )


def check_command(args):
  """Handles `check` subcommand: runs semantic analysis and type checking."""
  from sapphire.cli.diagnostics import emit_check_report

  source_file = args.source
  json_output = getattr(args, "json", False)
  target = getattr(args, "target", None)
  check_transitive = not getattr(args, "no_transitive", False)
  deny_warnings = getattr(args, "deny_warnings", False)

  if not Path(source_file).exists():
    msg = f"Error: File '{source_file}' not found."
    if json_output:
      diag = Diagnostic(
        severity="error",
        code="E_FILE_NOT_FOUND",
        message=msg,
        file_path=source_file,
      )
      print(
        json.dumps(
          {
            "ok": False,
            "files_checked": [],
            "errors": [diag.to_dict()],
            "warnings": [],
          },
          indent=2,
        )
      )
    else:
      print(msg, file=sys.stderr)
    sys.exit(1)

  visited: set[str] = set()
  files_checked: list[str] = []
  error_diags: list[Diagnostic] = []
  warning_diags: list[Diagnostic] = []
  formatted_errors: list[str] = []
  formatted_warnings: list[str] = []

  _check_file_recursive(
    source_file,
    visited=visited,
    files_checked=files_checked,
    error_diags=error_diags,
    warning_diags=warning_diags,
    formatted_errors=formatted_errors,
    formatted_warnings=formatted_warnings,
    target=target,
    quiet=json_output,
    check_transitive=check_transitive,
    is_root=True,
  )

  def _dedupe_diags(diags: list[Diagnostic]) -> list[Diagnostic]:
    seen: set[tuple[str | None, int | None, int | None, str | None, str]] = (
      set()
    )
    unique: list[Diagnostic] = []
    for d in diags:
      norm_path = str(Path(d.file_path).resolve()) if d.file_path else None
      key = (norm_path, d.line, d.column, d.code, d.message)
      if key not in seen:
        seen.add(key)
        unique.append(d)
    return unique

  emit_check_report(
    json_output=json_output,
    deny_warnings=deny_warnings,
    files_checked=files_checked,
    error_diags=_dedupe_diags(error_diags),
    warning_diags=_dedupe_diags(warning_diags),
    formatted_errors=list(dict.fromkeys(formatted_errors)),
    formatted_warnings=list(dict.fromkeys(formatted_warnings)),
  )


def test_command(args):
  """Handles `test` subcommand: discovers and executes Sapphire tests."""
  from sapphire.cli.test_runner import run_tests

  target = getattr(args, "target", "python").lower()
  source_paths = getattr(args, "source", ["."]) or ["."]
  filter_pattern = getattr(args, "filter", None)
  sourcemap = not getattr(args, "no_sourcemap", False)
  json_output = getattr(args, "json", False)
  jobs = getattr(args, "jobs", 1)
  release = getattr(args, "release", False)
  exit_code = run_tests(
    source_paths,
    target=target,
    filter_pattern=filter_pattern,
    sourcemap=sourcemap,
    json_output=json_output,
    jobs=jobs,
    release=release,
  )
  sys.exit(exit_code)


def lsp_command(args):
  """Handles `lsp` subcommand: starts the Sapphire LSP server over stdio."""
  from sapphire.lsp.server import main as lsp_main

  debounce_ms = getattr(args, "debounce_ms", None)
  if debounce_ms is not None:
    lsp_main(debounce_ms=debounce_ms)
  else:
    lsp_main()


def explain_command(args):
  """Handles `explain` subcommand for ErrorCode and WarningCode entries."""
  from sapphire.common.error_codes import (
    ERROR_EXPLANATIONS,
    WARNING_EXPLANATIONS,
    ErrorCode,
    WarningCode,
    format_error_explanation,
  )

  if getattr(args, "list", False) or not getattr(args, "code", None):
    all_codes = [c.value for c in ErrorCode] + [c.value for c in WarningCode]
    width = max(len(c) for c in all_codes)
    for err_code in ErrorCode:
      exp = ERROR_EXPLANATIONS[err_code]
      print(f"{err_code.value:<{width}}  {exp.title}")
    for warn_code in WarningCode:
      exp = WARNING_EXPLANATIONS[warn_code]
      print(f"{warn_code.value:<{width}}  {exp.title}")
    sys.exit(0)

  rendered = format_error_explanation(args.code)
  if rendered is None:
    print(
      f"Unknown diagnostic code '{args.code}'. "
      "Run 'sapphire explain --list' to see all codes.",
      file=sys.stderr,
    )
    sys.exit(1)
  print(rendered)
  sys.exit(0)


def _get_cli_version() -> str:
  """Returns the installed sapphire-lang package version."""
  from importlib.metadata import PackageNotFoundError, version

  try:
    return version("sapphire-lang")
  except PackageNotFoundError:  # pragma: no cover
    return "0.2.1"


def _add_build_subparser(subparsers: Any) -> None:
  build_parser = subparsers.add_parser(
    "build",
    help="Compile Sapphire source (.sp) to Python, Lua, LLVM IR, or Native",
  )
  build_parser.add_argument(
    "source", nargs="?", help="Path to Sapphire source file (.sp)"
  )
  build_parser.add_argument(
    "-o", "--output", help="Optional output path for generated target file"
  )
  build_parser.add_argument(
    "-t", "--target", choices=TARGET_CHOICES, default="python",
    help="Code generation target (default: python)",
  )
  build_parser.add_argument(
    "--release", action="store_true",
    help="Optimize native builds with -O2 and the release runtime",
  )
  build_parser.add_argument(
    "--dev", action="store_true",
    help="Enable development mode with in-place hot-reloading",
  )
  build_parser.add_argument(
    "--no-sourcemap", "--no_sourcemap", dest="no_sourcemap",
    action="store_true",
    help="Disable source map generation (.lua.map) for Lua targets",
  )
  build_parser.add_argument(
    "--runtime-module", dest="runtime_module", action="store_true",
    help=(
      "Always import shared _sapphire_runtime instead of embedding the "
      "runtime preamble inline (ideal for Bazel / multi-target builds)"
    ),
  )
  build_parser.add_argument(
    "--emit-runtime-only", dest="emit_runtime_only", metavar="OUTPUT",
    help="Emit only the shared _sapphire_runtime module to OUTPUT and exit",
  )
  build_parser.add_argument(
    "-v", "--verbose", action="store_true",
    help="Print detailed compilation progress for each file",
  )
  build_parser.set_defaults(func=build_command)


def _add_run_subparser(subparsers: Any) -> None:
  run_parser = subparsers.add_parser(
    "run", help="Compile and immediately execute Sapphire source (.sp)"
  )
  run_parser.add_argument("source", help="Path to Sapphire source file (.sp)")
  run_parser.add_argument(
    "-o", "--output", help="Optional output path for generated target file"
  )
  run_parser.add_argument(
    "-t", "--target", choices=TARGET_CHOICES, default="python",
    help="Code generation target (default: python)",
  )
  run_parser.add_argument(
    "--release", action="store_true",
    help="Optimize native builds with -O2 and the release runtime",
  )
  run_parser.add_argument(
    "--dev", action="store_true",
    help="Enable development mode with file watching and live hot-reloading",
  )
  run_parser.add_argument(
    "--no-sourcemap", "--no_sourcemap", dest="no_sourcemap",
    action="store_true",
    help="Disable source map generation (.lua.map) for Lua targets",
  )
  run_parser.add_argument(
    "-v", "--verbose", action="store_true",
    help="Print detailed compilation progress and execution banner",
  )
  run_parser.set_defaults(func=run_command)


def _add_test_subparser(subparsers: Any) -> None:
  test_parser = subparsers.add_parser(
    "test", help="Discover and execute Sapphire tests"
  )
  test_parser.add_argument(
    "source", nargs="*", default=["."],
    help="Path(s) to Sapphire source file(s) (.sp) or directories (default: .)",
  )
  test_parser.add_argument(
    "-t", "--target", choices=TARGET_CHOICES, default="python",
    help="Code generation target (default: python)",
  )
  test_parser.add_argument(
    "--release", action="store_true",
    help="Compile native tests with -O2 and the release runtime",
  )
  test_parser.add_argument(
    "--filter", help="Filter tests by substring matching test name"
  )
  test_parser.add_argument(
    "--no-sourcemap", "--no_sourcemap", dest="no_sourcemap",
    action="store_true",
    help="Disable source map generation (.lua.map) for Lua targets",
  )
  test_parser.add_argument(
    "--json", action="store_true",
    help="Emit machine-readable JSON test summary",
  )
  test_parser.add_argument(
    "-j", "--jobs", type=int, default=1,
    help="Parallel worker processes (default: 1; pass 0 for auto)",
  )
  test_parser.set_defaults(func=test_command)


def _add_lsp_subparser(subparsers: Any) -> None:
  lsp_parser = subparsers.add_parser(
    "lsp", help="Start the Sapphire Language Server over stdio"
  )
  lsp_parser.add_argument(
    "--debounce-ms",
    dest="debounce_ms",
    type=float,
    default=None,
    help=(
      "Debounce delay in milliseconds for didChange validation (default: 150)"
    ),
  )
  lsp_parser.set_defaults(func=lsp_command)


def _add_misc_subparsers(subparsers: Any) -> None:
  _add_lsp_subparser(subparsers)

  parse_parser = subparsers.add_parser(
    "parse", help="Parse Sapphire source (.sp) and print concrete parse tree"
  )
  parse_parser.add_argument("source", help="Path to Sapphire source file (.sp)")
  parse_parser.set_defaults(func=parse_command)

  dump_ast_parser = subparsers.add_parser(
    "dump-ast", help="Parse Sapphire source (.sp) and dump AST in JSON format"
  )
  dump_ast_parser.add_argument(
    "source", help="Path to Sapphire source file (.sp)"
  )
  dump_ast_parser.set_defaults(func=dump_ast_command)

  # `dump-mir` subcommand
  dump_mir_parser = subparsers.add_parser(
    "dump-mir",
    help="Verify and dump Sapphire MIR in canonical text or JSON format",
  )
  dump_mir_parser.add_argument(
    "source", help="Path to MIR (.smir.json) or Sapphire source (.sp) file"
  )
  dump_mir_parser.add_argument(
    "--json",
    action="store_true",
    help="Emit canonical .smir.json instead of textual MIR",
  )
  dump_mir_parser.set_defaults(func=dump_mir_command)

  # `check` subcommand
  check_parser = subparsers.add_parser(
    "check",
    help="Run semantic analysis and type checking without generating code",
  )
  check_parser.add_argument("source", help="Path to Sapphire source file (.sp)")
  check_parser.add_argument(
    "-t",
    "--target",
    choices=TARGET_CHOICES,
    default=None,
    help="Optional target backend to validate in-memory lowering",
  )
  check_parser.add_argument(
    "--no-transitive",
    action="store_true",
    help="Skip checking transitive non-stdlib imported modules",
  )
  check_parser.add_argument(
    "--json",
    action="store_true",
    help="Emit machine-readable JSON diagnostic report",
  )
  check_parser.add_argument(
    "--deny-warnings",
    dest="deny_warnings",
    action="store_true",
    help="Treat compiler warnings as check failures (exit non-zero)",
  )
  check_parser.set_defaults(func=check_command)

  explain_parser = subparsers.add_parser(
    "explain",
    help="Explain a Sapphire compiler diagnostic code (e.g. E_FROZEN_LVALUE)",
  )
  explain_parser.add_argument(
    "code",
    nargs="?",
    default=None,
    help="Diagnostic code to explain (omit or pass --list to list all codes)",
  )
  explain_parser.add_argument(
    "--list",
    action="store_true",
    help="List all Sapphire diagnostic codes with one-line summaries",
  )
  explain_parser.set_defaults(func=explain_command)


def _build_arg_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
    prog="sapphire", description="Sapphire compiler & runner CLI"
  )
  parser.add_argument(
    "-V",
    "--version",
    action="version",
    version=f"%(prog)s {_get_cli_version()}",
  )
  subparsers = parser.add_subparsers(dest="command", help="Available commands")
  _add_build_subparser(subparsers)
  _add_run_subparser(subparsers)
  _add_test_subparser(subparsers)
  _add_misc_subparsers(subparsers)
  return parser


def main() -> None:
  parser = _build_arg_parser()
  # Handle shortcut invocation (e.g. `sapphire samples/overview.sp` or
  # `sapphire -t lua samples/overview.sp`) without mutating sys.argv.
  known_commands = {
    "build",
    "run",
    "test",
    "lsp",
    "parse",
    "dump-ast",
    "dump-mir",
    "check",
    "explain",
  }
  argv = list(sys.argv[1:])
  if (
    argv
    and argv[0] not in known_commands
    and "-h" not in argv
    and "--help" not in argv
    and "-V" not in argv
    and "--version" not in argv
  ):
    argv = ["run", *argv]

  args = parser.parse_args(argv)
  if hasattr(args, "func"):
    args.func(args)
  else:
    parser.print_help()


if __name__ == "__main__":  # pragma: no cover
  main()
