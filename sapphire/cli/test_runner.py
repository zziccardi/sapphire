"""Test discovery and execution engine for Sapphire (`sapphire test`)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from sapphire.cli.test_discovery import IGNORED_WALK_DIRS as IGNORED_WALK_DIRS
from sapphire.cli.test_discovery import TestDiscoveryError as TestDiscoveryError
from sapphire.cli.test_discovery import (
  _file_may_contain_tests as _file_may_contain_tests,
)
from sapphire.cli.test_discovery import _mangle_lua_name as _mangle_lua_name
from sapphire.cli.test_discovery import (
  _mangle_python_name as _mangle_python_name,
)
from sapphire.cli.test_discovery import (
  _parse_test_output_lines as _parse_test_output_lines,
)
from sapphire.cli.test_discovery import discover_tests as discover_tests
from sapphire.cli.test_discovery import find_lua_binary as find_lua_binary
from sapphire.cli.test_discovery import find_sp_files as find_sp_files
from sapphire.cli.test_discovery import get_source_line as get_source_line
from sapphire.cli.test_discovery import parse_ast as parse_ast
from sapphire.cli.test_lua_harness import (
  _build_lua_test_harness as _build_lua_test_harness,
)
from sapphire.cli.test_lua_harness import (
  _emit_lua_standalone_tests as _emit_lua_standalone_tests,
)
from sapphire.cli.test_lua_harness import (
  _emit_lua_suite_tests as _emit_lua_suite_tests,
)
from sapphire.cli.test_lua_harness import (
  _escape_lua_string as _escape_lua_string,
)
from sapphire.code_gen.transpiler import transpile_file


def _resolve_sp_lineno(sp_line_map: dict, py_line: int) -> int:
  """Translates a Python output line number to the nearest Sapphire source line.
  """
  if py_line in sp_line_map:
    return sp_line_map[py_line]
  for offset in range(1, 50):
    if (py_line - offset) in sp_line_map:  # pragma: no cover
      return sp_line_map[py_line - offset]
  return 0


def _format_python_failure(f: dict, sp_file: str, sp_line_map: dict) -> str:
  """Formats a single Python test failure dict into human-readable lines."""
  import re

  lines_out = []
  kind = f.get("kind", "generic")
  expected = f.get("expected")
  actual = f.get("actual")
  user_msg = f.get("message", "")

  if kind in ("eq", "ne", "almost_eq", "bool", "none", "not_none"):
    lines_out.append(f"  Expected: {expected!r}")
    lines_out.append(f"  Actual:   {actual!r}")
    if "user_message" in f:
      if f["user_message"]:
        lines_out.append(f"  Message:  {f['user_message']}")
    elif user_msg:
      user_only = re.sub(r"^[^(]+ \((.+)\)$", r"\1", user_msg)
      if user_only != user_msg:
        lines_out.append(f"  Message:  {user_only}")
  else:  # pragma: no cover
    lines_out.append(f"  {user_msg}")

  sp_line = _resolve_sp_lineno(sp_line_map, f.get("lineno", 0))
  if sp_line > 0:
    src = get_source_line(sp_file, sp_line)
    if src:
      stripped = src.strip()
      lines_out.append(f"  Line {sp_line}:  {stripped}")
      pad = " " * (len(str(sp_line)) + 8)
      lines_out.append(f"  {pad}{'^' * len(stripped)}")

  return "\n".join(lines_out)


def _print_python_test_failures(
  label: str,
  sp_file: str,
  ctx_failures: list,
  err: str | None,
  sp_line_map: dict,
) -> None:
  """Prints the failure header and formatted assertion details for one test."""
  all_fails = ctx_failures.copy()
  if err and not any(f["fatal"] for f in all_fails):  # pragma: no cover
    all_fails.append(
      {
        "message": err,
        "lineno": 0,
        "filename": sp_file,
        "kind": "generic",
      }
    )
  header_line = 0
  for f in all_fails:
    ln = _resolve_sp_lineno(sp_line_map, f.get("lineno", 0))
    if ln > 0:
      header_line = ln
      break
  base_name = Path(sp_file).name
  if header_line > 0:
    print(f"[ FAIL ] {label} ({base_name}:{header_line})")
  else:
    print(f"[ FAIL ] {label} ({base_name})")
  for f in all_fails:
    print(_format_python_failure(f, sp_file, sp_line_map))


def _build_python_search_paths(sp_file: str, out_dir: str) -> list[str]:
  """Builds ordered sys.path entries for an isolated Python test subprocess."""
  workspace_root = str(Path(__file__).resolve().parent.parent.parent)
  from sapphire.semantics.module_resolver import find_sapphire_lib_dir

  discovered_lib = find_sapphire_lib_dir()
  lib_dir = str(
    Path(
      discovered_lib or (Path(workspace_root) / "sapphire" / "lib")
    ).resolve()
  )
  lib_parent = str(Path(lib_dir).parent)
  sp_dir = str(Path(sp_file).resolve().parent)
  cwd = str(Path.cwd())
  # Highest priority first: transpiled output dir, source dir, cwd, stdlib.
  raw_entries = [out_dir, sp_dir, cwd, lib_dir, lib_parent, workspace_root]
  deduped: list[str] = []
  for entry in raw_entries:
    if entry and entry not in deduped:
      deduped.append(entry)
  return deduped


_PYTHON_TEST_HARNESS_TEMPLATE = """import importlib.util
import json
import os
import sys

_CONFIG = {config_json}


def _load_testing_module():
  try:
    import std.testing as testing
    return testing
  except ImportError:
    from sapphire.lib.std import testing
    return testing


def _lookup_attr(obj, primary, fallback):
  val = getattr(obj, primary, None)
  if val is None and primary != fallback:
    val = getattr(obj, fallback, None)
  return val


def _run_standalone(mod, testing, entries):
  results = []
  for entry in entries:
    fn_name = entry["name"]
    test_func = _lookup_attr(mod, entry["mangled"], fn_name)
    if not callable(test_func):
      results.append({{
        "label": fn_name,
        "status": "error",
        "error_kind": "not_found",
        "message": f"Test function '{{fn_name}}' not found or not callable",
        "failures": [],
        "err": None,
      }})
      continue

    ctx = testing.TestContext(fn_name)
    testing.set_active_context(ctx)
    err = None
    try:
      test_func()
    except testing.TestFailure as tf:
      err = str(tf)
    except Exception as ex:
      err = f"Unhandled Exception: {{ex}}"

    results.append({{
      "label": fn_name,
      "status": "pass" if (not ctx.failures and err is None) else "fail",
      "error_kind": None,
      "message": None,
      "failures": list(ctx.failures),
      "err": err,
    }})
  return results


def _run_suites(mod, testing, suites, sp_file):
  results = []
  for suite in suites:
    struct_name = suite["struct"]
    struct_cls = _lookup_attr(mod, suite["mangled"], struct_name)
    for method in suite["methods"]:
      m_name = method["name"]
      full_name = f"{{struct_name}}.{{m_name}}"
      if struct_cls is None:
        results.append({{
          "label": full_name,
          "status": "error",
          "error_kind": "not_found",
          "message": f"Test suite struct '{{struct_name}}' not found",
          "failures": [],
          "err": None,
        }})
        continue

      try:
        instance = struct_cls()
      except Exception as ex:
        results.append({{
          "label": full_name,
          "status": "error",
          "error_kind": "instantiation",
          "message": f"instantiation failed: {{ex}}",
          "failures": [],
          "err": None,
        }})
        continue

      ctx = testing.TestContext(full_name)
      testing.set_active_context(ctx)
      setup_fn = getattr(instance, "set_up", None) or getattr(
        instance, "func_set_up", None
      )
      if setup_fn:
        try:
          setup_fn()
        except Exception as ex:
          results.append({{
            "label": full_name,
            "status": "error",
            "error_kind": "setup",
            "message": f"set_up failed: {{ex}}",
            "failures": [],
            "err": None,
          }})
          continue

      err = None
      test_method = _lookup_attr(instance, method["mangled"], m_name)
      if not callable(test_method):
        err = f"Test method '{{m_name}}' not found on struct '{{struct_name}}'"
      else:
        try:
          test_method()
        except testing.TestFailure as tf:
          err = str(tf)
        except Exception as ex:
          err = f"Unhandled Exception: {{ex}}"

      teardown_fn = getattr(instance, "tear_down", None) or getattr(
        instance, "func_tear_down", None
      )
      if teardown_fn:
        try:
          teardown_fn()
        except Exception as ex:
          td_msg = f"tear_down failed: {{ex}}"
          if err is None:
            err = td_msg
          else:
            ctx.failures.append({{
              "message": td_msg,
              "lineno": 0,
              "filename": sp_file,
              "fatal": False,
              "kind": "generic",
            }})

      results.append({{
        "label": full_name,
        "status": "pass" if (not ctx.failures and err is None) else "fail",
        "error_kind": None,
        "message": None,
        "failures": list(ctx.failures),
        "err": err,
      }})
  return results


def _main():
  for entry in reversed(_CONFIG["search_paths"]):
    if entry in sys.path:
      sys.path.remove(entry)
    sys.path.insert(0, entry)

  testing = _load_testing_module()
  out_py = _CONFIG["out_py"]
  mod_name = "sapphire_test_" + os.path.basename(out_py).replace(".", "_")
  spec = importlib.util.spec_from_file_location(mod_name, out_py)
  mod = importlib.util.module_from_spec(spec)
  sys.modules[mod_name] = mod
  spec.loader.exec_module(mod)

  raw_map = getattr(mod, "_SP_LINE_MAP", {{}})
  sp_line_map = {{str(k): v for k, v in raw_map.items()}}
  results = _run_standalone(mod, testing, _CONFIG["standalone"])
  results.extend(
    _run_suites(mod, testing, _CONFIG["suites"], _CONFIG["sp_file"])
  )

  with open(_CONFIG["result_json"], "w", encoding="utf-8") as f:
    json.dump(
      {{"sp_line_map": sp_line_map, "results": results}},
      f,
      default=repr,
    )


if __name__ == "__main__":
  _main()
"""


def _build_python_test_harness(
  sp_file: str,
  out_py: str,
  result_json: str,
  standalone_tests: list[str],
  suite_tests: dict[str, list[str]],
  filter_pattern: str | None,
) -> str:
  """Constructs a self-contained Python test harness script for subprocess run.
  """
  out_dir = str(Path(out_py).resolve().parent)
  filtered_standalone = [
    {"name": fn_name, "mangled": _mangle_python_name(fn_name)}
    for fn_name in standalone_tests
    if not filter_pattern or filter_pattern in fn_name
  ]
  filtered_suites = []
  for struct_name, methods in suite_tests.items():
    suite_methods = [
      {"name": m_name, "mangled": _mangle_python_name(m_name)}
      for m_name in methods
      if not filter_pattern
      or filter_pattern in f"{struct_name}.{m_name}"
      or filter_pattern in m_name
    ]
    if suite_methods:
      filtered_suites.append(
        {
          "struct": struct_name,
          "mangled": _mangle_python_name(struct_name),
          "methods": suite_methods,
        }
      )

  config = {
    "sp_file": str(Path(sp_file).resolve()),
    "out_py": str(Path(out_py).resolve()),
    "result_json": str(Path(result_json).resolve()),
    "search_paths": _build_python_search_paths(sp_file, out_dir),
    "standalone": filtered_standalone,
    "suites": filtered_suites,
  }
  return _PYTHON_TEST_HARNESS_TEMPLATE.format(config_json=json.dumps(config))


def _report_python_test_results(
  sp_file: str,
  payload: dict[str, Any],
  records_out: list[dict[str, Any]] | None = None,
) -> tuple[int, int, list[str]]:
  """Prints formatted pass/fail output for results returned by the subprocess.
  """
  base_name = Path(sp_file).name
  sp_line_map = {int(k): v for k, v in payload.get("sp_line_map", {}).items()}
  passed = 0
  failed = 0
  logs: list[str] = []

  for item in payload.get("results", []):
    label = item["label"]
    status = item["status"]
    if status == "pass":
      passed += 1
      print(f"[ PASS ] {label} ({base_name})")
      if records_out is not None:
        records_out.append(
          {
            "status": "pass",
            "name": f"{label} ({base_name})",
            "file": sp_file,
          }
        )
    elif status == "error":
      failed += 1
      msg = item.get("message") or "Unknown error"
      kind = item.get("error_kind")
      if kind == "instantiation":
        name_hdr = f"{label} ({msg})"
        print(f"[ FAIL ] {name_hdr}")
        logs.append(f"{label}: {msg}")
        details: list[str] = []
      elif kind == "setup":
        name_hdr = f"{label} ({msg})"
        print(f"[ FAIL ] {name_hdr}")
        details = []
      else:
        name_hdr = f"{label} ({base_name})"
        print(f"[ FAIL ] {name_hdr}")
        print(f"  {msg}")
        logs.append(msg)
        details = [msg]
      if records_out is not None:
        records_out.append(
          {
            "status": "fail",
            "name": name_hdr,
            "file": sp_file,
            "details": details,
          }
        )
    else:
      failed += 1
      failures = item.get("failures", [])
      err = item.get("err")
      _print_python_test_failures(label, sp_file, failures, err, sp_line_map)
      if records_out is not None:
        all_fails = list(failures)
        if err and not any(f.get("fatal") for f in all_fails):
          all_fails.append(
            {
              "message": err,
              "lineno": 0,
              "filename": sp_file,
              "kind": "generic",
            }
          )
        header_line = 0
        for f in all_fails:
          ln = _resolve_sp_lineno(sp_line_map, f.get("lineno", 0))
          if ln > 0:
            header_line = ln
            break
        name_hdr = (
          f"{label} ({base_name}:{header_line})"
          if header_line > 0
          else f"{label} ({base_name})"
        )
        detail_lines: list[str] = []
        for f in all_fails:
          for ln_txt in _format_python_failure(
            f, sp_file, sp_line_map
          ).splitlines():
            stripped = ln_txt.strip()
            if stripped:
              detail_lines.append(stripped)
        records_out.append(
          {
            "status": "fail",
            "name": name_hdr,
            "file": sp_file,
            "details": detail_lines,
          }
        )

  return passed, failed, logs


def run_tests_python(
  sp_file: str,
  standalone_tests: list[str],
  suite_tests: dict[str, list[str]],
  filter_pattern: str | None = None,
  records_out: list[dict[str, Any]] | None = None,
) -> tuple[int, int, list[str]]:
  """Executes discovered tests in an isolated Python subprocess."""
  stem = Path(sp_file).stem
  with tempfile.TemporaryDirectory(prefix="sapphire_test_py_") as tmp_dir:
    target_out_py = str(Path(tmp_dir) / f"{stem}.py")
    try:
      out_py = transpile_file(
        sp_file,
        output_file=target_out_py,
        target="python",
        test_mode=True,
        quiet=True,
        raise_on_error=True,
      )
    except Exception as e:  # pragma: no cover
      print(f"[ FAIL ] {Path(sp_file).name} (transpilation failed)")
      for line in str(e).splitlines():
        print(f"  {line}")
      if records_out is not None:
        records_out.append(
          {
            "status": "fail",
            "name": f"{Path(sp_file).name} (transpilation failed)",
            "file": sp_file,
            "details": [ln.strip() for ln in str(e).splitlines() if ln.strip()],
          }
        )
      return 0, 1, [f"Transpilation failed: {e}"]

    result_json = str(Path(tmp_dir) / f"{stem}.result.json")
    runner_tmp = str(Path(tmp_dir) / f"{stem}.runner.py")
    harness_src = _build_python_test_harness(
      sp_file,
      out_py,
      result_json,
      standalone_tests,
      suite_tests,
      filter_pattern,
    )
    with Path(runner_tmp).open( "w", encoding="utf-8") as f:
      f.write(harness_src)

    from sapphire.cli.runtime_discovery import run_python_script

    res = run_python_script(runner_tmp)
    if res.stdout:
      print(res.stdout.rstrip("\n"))
    stderr_text = res.stderr.strip() if res.stderr else ""
    if stderr_text:  # pragma: no cover
      print(stderr_text, file=sys.stderr)

    if not Path(result_json).is_file():
      msg = (
        stderr_text or f"Python test runner exited with code {res.returncode}"
      )
      print(f"[ FAIL ] {Path(sp_file).name} (failed to load module)")
      for line in msg.splitlines():
        print(f"  {line}")
      if records_out is not None:
        records_out.append(
          {
            "status": "fail",
            "name": f"{Path(sp_file).name} (failed to load module)",
            "file": sp_file,
            "details": [ln.strip() for ln in msg.splitlines() if ln.strip()],
          }
        )
      return 0, 1, [f"Failed to execute transpiled test module: {msg}"]

    with Path(result_json).open( encoding="utf-8") as f:
      payload = json.load(f)

    passed, failed, logs = _report_python_test_results(
      sp_file, payload, records_out=records_out
    )
    if res.returncode != 0 and failed == 0:
      failed = 1
      crash_msg = (
        f"Python test runner exited unexpectedly with code {res.returncode}"
        + (f": {stderr_text}" if stderr_text else "")
      )
      print(f"[ FAIL ] {Path(sp_file).name} ({crash_msg})")
      if records_out is not None:
        records_out.append(
          {
            "status": "fail",
            "name": f"{Path(sp_file).name} (runner crashed)",
            "file": sp_file,
            "details": [crash_msg],
          }
        )
      logs.append(crash_msg)
    return passed, failed, logs


def run_tests_lua(
  sp_file: str,
  standalone_tests: list[str],
  suite_tests: dict[str, list[str]],
  filter_pattern: str | None = None,
  sourcemap: bool = True,
  records_out: list[dict[str, Any]] | None = None,
) -> tuple[int, int, list[str]]:
  """Executes discovered tests in Lua 5.1 target backend."""
  stem = Path(sp_file).stem
  with tempfile.TemporaryDirectory(prefix="sapphire_test_lua_") as tmp_dir:
    target_out_lua = str(Path(tmp_dir) / f"{stem}.lua")
    try:
      out_lua = transpile_file(
        sp_file,
        output_file=target_out_lua,
        target="lua",
        test_mode=True,
        sourcemap=sourcemap,
        quiet=True,
        raise_on_error=True,
      )
    except Exception as e:  # pragma: no cover
      print(f"[ FAIL ] {Path(sp_file).name} (transpilation failed)")
      for line in str(e).splitlines():
        print(f"  {line}")
      if records_out is not None:
        records_out.append(
          {
            "status": "fail",
            "name": f"{Path(sp_file).name} (transpilation failed)",
            "file": sp_file,
            "details": [ln.strip() for ln in str(e).splitlines() if ln.strip()],
          }
        )
      return 0, 1, [f"Transpilation failed: {e}"]

    lua_bin = find_lua_binary()
    if not lua_bin:
      print(
        "Error: Lua interpreter ('lua', 'luajit', or 'lua5.1') not found in"
        " PATH.",
        file=sys.stderr,
      )
      print(
        f"[ FAIL ] {Path(sp_file).name} (Lua interpreter not found in"
        f" PATH)"
      )
      if records_out is not None:
        records_out.append(
          {
            "status": "fail",
            "name": (
              f"{Path(sp_file).name} (Lua interpreter not found)"
            ),
            "file": sp_file,
            "details": [
              "Lua interpreter ('lua', 'luajit', or 'lua5.1') not found in"
              " PATH."
            ],
          }
        )
      return 0, 1, ["Lua interpreter not found"]

    result_json = str(Path(tmp_dir) / f"{stem}.result.json")
    harness_src = _build_lua_test_harness(
      sp_file,
      out_lua,
      standalone_tests,
      suite_tests,
      filter_pattern,
      result_json=result_json,
    )
    runner_tmp = str(Path(tmp_dir) / f"{stem}.runner.lua")
    with Path(runner_tmp).open( "w", encoding="utf-8") as f:
      f.write(harness_src)

    res = subprocess.run([lua_bin, runner_tmp], capture_output=True, text=True)
    if res.stdout:
      print(res.stdout.strip())
    stderr_text = res.stderr.strip() if res.stderr else ""
    if stderr_text:  # pragma: no cover
      print(stderr_text, file=sys.stderr)

    passed = 0
    failed = 0
    has_result_json = Path(result_json).is_file()
    if has_result_json:
      with Path(result_json).open( encoding="utf-8") as f:
        payload = json.load(f)
      passed = int(payload.get("passed", 0))
      failed = int(payload.get("failed", 0))
      if records_out is not None:
        for rec in payload.get("tests", []):
          entry: dict[str, Any] = {
            "status": rec.get("status", "fail"),
            "name": rec.get("name", ""),
            "file": sp_file,
          }
          if entry["status"] == "fail":
            entry["details"] = list(rec.get("details", []))
          records_out.append(entry)
    else:
      stdout_lines = [
        line.strip() for line in res.stdout.splitlines() if line.strip()
      ]
      passed = sum(1 for line in stdout_lines if line.startswith("[ PASS ]"))
      failed = sum(1 for line in stdout_lines if line.startswith("[ FAIL ]"))
      if records_out is not None:
        records_out.extend(_parse_test_output_lines(res.stdout, sp_file))

    errs: list[str] = []
    if stderr_text:
      errs.append(stderr_text)
    if (res.returncode != 0 or not has_result_json) and failed == 0:
      failed = 1
      if res.returncode != 0:
        crash_msg = (
          f"Lua test runner exited unexpectedly with code {res.returncode}"
          + (f": {stderr_text}" if stderr_text else "")
        )
      else:
        crash_msg = (
          "Lua test runner exited prematurely without writing test results "
          "(exit code 0)" + (f": {stderr_text}" if stderr_text else "")
        )
      print(f"[ FAIL ] {Path(sp_file).name} ({crash_msg})")
      if records_out is not None:
        records_out.append(
          {
            "status": "fail",
            "name": f"{Path(sp_file).name} ({crash_msg})",
            "file": sp_file,
            "details": [],
          }
        )
      if not errs:
        errs.append(crash_msg)

    return passed, failed, errs


def _run_file_tests_for_target(
  sp_file: str,
  target: str,
  standalone_tests: list[str],
  suite_tests: dict[str, list[str]],
  filter_pattern: str | None,
  sourcemap: bool,
  release: bool,
  records_out: list[dict[str, Any]] | None,
) -> tuple[int, int, list[str]]:
  """Dispatches discovered tests for *sp_file* to Python, Lua, or Native."""
  lowered = target.lower()
  if lowered in ("native", "llvm"):
    from sapphire.cli.native_target import run_tests_native

    return run_tests_native(
      sp_file, standalone_tests, suite_tests, filter_pattern,
      release=release, records_out=records_out,
    )
  if lowered in ("lua", "lua5.1", "love2d", "love"):
    return run_tests_lua(
      sp_file, standalone_tests, suite_tests, filter_pattern,
      sourcemap, records_out=records_out,
    )
  return run_tests_python(
    sp_file, standalone_tests, suite_tests, filter_pattern,
    records_out=records_out,
  )


def _run_single_sp_file(
  args: tuple[Any, ...],
) -> tuple[int, int, int, list[dict[str, Any]], list[dict[str, Any]], str, str]:
  """Executes discovery and tests for one .sp file in an isolated worker."""
  sp_file, target, filter_pattern, sourcemap, json_output, single_file = args[
    :6
  ]
  release = bool(args[6]) if len(args) > 6 else False
  out_buf = io.StringIO()
  err_buf = io.StringIO()
  file_records: list[dict[str, Any]] = []
  file_errors: list[dict[str, Any]] = []

  with (
    contextlib.redirect_stdout(out_buf),
    contextlib.redirect_stderr(err_buf),
  ):
    try:
      ast = parse_ast(sp_file)
      disc_warnings: list[str] = []
      standalone_tests, suite_tests = discover_tests(
        ast, warnings=disc_warnings
      )
      if not json_output:
        for w in disc_warnings:
          print(f"[ WARNING ] {Path(sp_file).name}: {w}")
    except Exception as e:  # pragma: no cover
      if json_output:
        file_errors.append({"file": sp_file, "message": str(e)})
      else:
        print(f"[ FAIL ] {Path(sp_file).name} (parsing failed)")
        for line in str(e).splitlines():
          print(f"  {line}")
      return (
        0,
        1,
        0,
        file_records,
        file_errors,
        out_buf.getvalue(),
        err_buf.getvalue(),
      )

    if not standalone_tests and not suite_tests:
      if single_file and not json_output:
        print(f"No tests found in '{sp_file}'.")
      return (
        0,
        0,
        0,
        file_records,
        file_errors,
        out_buf.getvalue(),
        err_buf.getvalue(),
      )

    found = len(standalone_tests) + sum(len(m) for m in suite_tests.values())
    passed, failed, errs = _run_file_tests_for_target(
      sp_file,
      target,
      standalone_tests,
      suite_tests,
      filter_pattern,
      sourcemap,
      release,
      file_records if json_output else None,
    )
    if json_output:
      file_errors.extend(
        {"file": sp_file, "message": err_msg} for err_msg in errs
      )
      extra_err = err_buf.getvalue().strip()
      if extra_err and extra_err not in errs:
        file_errors.append({"file": sp_file, "message": extra_err})

  return (
    passed,
    failed,
    found,
    file_records,
    file_errors,
    out_buf.getvalue(),
    err_buf.getvalue(),
  )


def _emit_json_test_result(
  *,
  ok: bool,
  target: str,
  passed: int,
  failed: int,
  duration_sec: float,
  tests: list[dict[str, Any]],
  errors: list[dict[str, Any]],
) -> None:
  """Prints the canonical JSON test-runner envelope to stdout."""
  payload = {
    "ok": ok, "target": target, "passed": passed, "failed": failed,
    "duration_sec": duration_sec, "tests": tests, "errors": errors,
  }
  print(json.dumps(payload, indent=2))


def _discover_sp_files(
  paths: list[str], *, target: str, json_output: bool
) -> list[str] | None:
  """Expands *paths* into deduplicated `.sp` files, reporting errors if empty.
  """
  sp_files: list[str] = []
  seen_files: set[str] = set()
  for p in paths:
    if json_output and not Path(p).exists():
      _emit_json_test_result(
        ok=False, target=target, passed=0, failed=1, duration_sec=0.0,
        tests=[], errors=[{"file": p, "message": f"Path '{p}' not found."}],
      )
      return None
    for f in find_sp_files(p):
      norm = str(Path(f).resolve())
      if norm not in seen_files:
        seen_files.add(norm)
        sp_files.append(f)
  if not sp_files:  # pragma: no cover
    joined = ", ".join(paths)
    msg = f"No Sapphire (.sp) source files found in '{joined}'."
    if json_output:
      _emit_json_test_result(
        ok=False, target=target, passed=0, failed=1, duration_sec=0.0,
        tests=[], errors=[{"file": joined, "message": msg}],
      )
    else:
      print(msg, file=sys.stderr)
    return None
  return sp_files


def _run_sequential_test_file(
  sp_file: str,
  *,
  target: str,
  filter_pattern: str | None,
  sourcemap: bool,
  json_output: bool,
  single_file: bool,
  release: bool,
  test_records: list[dict[str, Any]],
  file_errors: list[dict[str, Any]],
) -> tuple[int, int, int]:
  """Runs all tests in *sp_file* sequentially and returns
  `(passed, failed, found)`.
  """
  try:
    ast = parse_ast(sp_file)
    disc_warnings: list[str] = []
    standalone_tests, suite_tests = discover_tests(ast, warnings=disc_warnings)
    if not json_output:
      for w in disc_warnings:
        print(f"[ WARNING ] {Path(sp_file).name}: {w}")
  except Exception as e:  # pragma: no cover
    if json_output:
      file_errors.append({"file": sp_file, "message": str(e)})
    else:
      print(f"[ FAIL ] {Path(sp_file).name} (parsing failed)")
      for line in str(e).splitlines():
        print(f"  {line}")
    return 0, 1, 0

  if not standalone_tests and not suite_tests:
    if single_file and not json_output:
      print(f"No tests found in '{sp_file}'.")
    return 0, 0, 0

  found = len(standalone_tests) + sum(len(m) for m in suite_tests.values())
  if not json_output:
    passed, failed, _ = _run_file_tests_for_target(
      sp_file, target, standalone_tests, suite_tests, filter_pattern,
      sourcemap, release, None,
    )
    return passed, failed, found

  # Capture stdout/stderr in JSON mode so compiler diagnostics and runtime
  # prints are folded into the structured error list instead of corrupting JSON.
  out_buf = io.StringIO()
  err_buf = io.StringIO()
  file_records: list[dict[str, Any]] = []
  with (
    contextlib.redirect_stdout(out_buf),
    contextlib.redirect_stderr(err_buf),
  ):
    passed, failed, errs = _run_file_tests_for_target(
      sp_file, target, standalone_tests, suite_tests, filter_pattern,
      sourcemap, release, file_records,
    )
  test_records.extend(file_records)
  file_errors.extend({"file": sp_file, "message": msg} for msg in errs)
  extra_err = err_buf.getvalue().strip()
  if extra_err and extra_err not in errs:
    file_errors.append({"file": sp_file, "message": extra_err})
  return passed, failed, found


def run_tests(
  path: Any,
  target: str = "python",
  filter_pattern: str | None = None,
  sourcemap: bool = True,
  json_output: bool = False,
  jobs: int = 1,
  release: bool = False,
) -> int:
  """Main entry point for `sapphire test` command.

  Args:
    path: File path, directory path, or list of paths to search.
    target: Target backend (`python`, `lua`, `native`, or `llvm`).
    filter_pattern: Optional substring filter for test names.
    sourcemap: Whether to emit Lua source maps.
    json_output: Emit structured JSON summary instead of human-readable text.
    jobs: Parallel worker process count (`1` for sequential in-process, `0` for
      auto-detected CPU parallelism, or `> 1` for an explicit worker count).
    release: Compile native tests with `-O2` and the release runtime.

  Returns:
    Exit code (0 for success, 1 for failure).
  """
  paths = [path] if isinstance(path, str) else list(path or ["."])
  sp_files = _discover_sp_files(paths, target=target, json_output=json_output)
  if sp_files is None:
    return 1

  total_passed = 0
  total_failed = 0
  tests_found = 0
  test_records: list[dict[str, Any]] = []
  file_errors: list[dict[str, Any]] = []
  start_time = time.time()

  if not json_output:
    print(f"Running Sapphire tests in target '{target}'...\n")

  candidate_files = (
    [f for f in sp_files if _file_may_contain_tests(f)]
    if len(sp_files) > 1
    else sp_files
  )
  worker_count = (
    max(1, min(os.cpu_count() or 2, 4)) if jobs == 0 else max(1, jobs)
  )

  # Pre-build the native Rust toolchain once before spawning worker processes
  # so parallel workers never race on `cargo build` lockfiles.
  if target.lower() in ("native", "llvm") and len(candidate_files) > 1:
    from sapphire.cli.native_target import prebuild_native_toolchain_for_tests

    prebuild_rc = prebuild_native_toolchain_for_tests(
      target=target,
      release=release,
      json_output=json_output,
      start_time=start_time,
    )
    if prebuild_rc is not None:
      return prebuild_rc

  if worker_count > 1 and len(candidate_files) > 1:
    tasks = [
      (
        sp_file,
        target,
        filter_pattern,
        sourcemap,
        json_output,
        len(sp_files) == 1,
        release,
      )
      for sp_file in candidate_files
    ]
    with ProcessPoolExecutor(
      max_workers=min(worker_count, len(candidate_files))
    ) as pool:
      for (
        passed,
        failed,
        found,
        file_records,
        errs,
        out_txt,
        err_txt,
      ) in pool.map(_run_single_sp_file, tasks):
        total_passed += passed
        total_failed += failed
        tests_found += found
        test_records.extend(file_records)
        file_errors.extend(errs)
        if not json_output:
          if out_txt:
            sys.stdout.write(out_txt)
          if err_txt:
            sys.stderr.write(err_txt)
  else:
    for sp_file in candidate_files:
      passed, failed, found = _run_sequential_test_file(
        sp_file,
        target=target,
        filter_pattern=filter_pattern,
        sourcemap=sourcemap,
        json_output=json_output,
        single_file=len(sp_files) == 1,
        release=release,
        test_records=test_records,
        file_errors=file_errors,
      )
      total_passed += passed
      total_failed += failed
      tests_found += found

  if (
    len(sp_files) > 1
    and tests_found == 0
    and total_failed == 0
    and not json_output
  ):
    joined = ", ".join(paths)
    print(f"No tests found in '{joined}'.")

  duration = time.time() - start_time
  if json_output:
    _emit_json_test_result(
      ok=total_failed == 0,
      target=target,
      passed=total_passed,
      failed=total_failed,
      duration_sec=round(duration, 3),
      tests=test_records,
      errors=file_errors,
    )
  else:
    print(
      f"\nTest Result: {total_passed} passed, {total_failed} failed in "
      f"{duration:.2f}s"
    )
  return 1 if total_failed > 0 else 0
