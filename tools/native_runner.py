"""Shared native AOT build and test-runner helpers for tools and E2E suites.

Centralizes `sapphire-native` binary resolution, parallel worker sizing,
optimization-level selection, and MIR-JSON-to-binary execution so `tools/` and
`testing/e2e/` never form circular imports.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from sapphire.mir import dumps_mir_json, lower_file, lower_source

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
_SANITIZER_MARKERS = (
  "runtime error:",
  "ERROR: AddressSanitizer",
  "ERROR: LeakSanitizer",
  "MemorySanitizer",
  "UndefinedBehaviorSanitizer",
)


def resolve_native_binary(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
) -> str:
  """Builds (if needed) and returns the path to the `sapphire-native` binary."""
  if binary_override:
    return binary_override
  env_override = os.environ.get("SAPPHIRE_NATIVE_BIN", "").strip()
  if env_override:
    return env_override
  root_path = Path(repo_root)
  manifest = str(root_path / "compiler" / "Cargo.toml")
  cmd = [
    "cargo",
    "build",
    "--manifest-path",
    manifest,
    "-p",
    "sapphire-native",
    "-p",
    "sapphire-runtime",
  ]
  if profile == "release":
    cmd.append("--release")
  proc = subprocess.run(
    cmd,
    cwd=repo_root,
    capture_output=True,
    text=True,
  )
  if proc.returncode != 0:
    raise RuntimeError(
      f"Failed to build sapphire-native ({profile}):\n"
      f"{proc.stdout}\n{proc.stderr}"
    )
  exe_name = "sapphire-native.exe" if os.name == "nt" else "sapphire-native"
  return str(root_path / "compiler" / "target" / profile / exe_name)


def resolve_native_jobs(jobs: int | None = None) -> int:
  """Resolves parallel worker count for native E2E Clang builds."""
  if jobs is not None and jobs > 0:
    return jobs
  raw = os.environ.get("SAPPHIRE_NATIVE_JOBS", "").strip()
  if raw.isdigit() and int(raw) > 0:
    return int(raw)
  return min(os.cpu_count() or 4, 8)


def resolve_e2e_opt_levels() -> tuple[str, ...]:
  """Resolves Clang opt levels for E2E matrices (`SAPPHIRE_NATIVE_E2E_OPT`)."""
  raw = os.environ.get("SAPPHIRE_NATIVE_E2E_OPT", "").strip()
  if not raw:
    return ("0", "2")
  if raw in ("0", "2"):
    return (raw,)
  raise ValueError(
    f"Unsupported SAPPHIRE_NATIVE_E2E_OPT={raw!r}; expected '0', '2', or unset"
  )


def _prepare_runner_env(
  env_overrides: Mapping[str, str] | None,
) -> tuple[dict[str, str] | None, bool]:
  """Builds subprocess env and reports whether any sanitizer is active."""
  env: dict[str, str] | None = None
  sanitizers_active = bool(os.environ.get("SAPPHIRE_NATIVE_SANITIZERS"))
  if env_overrides:
    env = os.environ.copy()
    env.update(env_overrides)
    if env.get("SAPPHIRE_NATIVE_SANITIZERS"):
      sanitizers_active = True
  if sanitizers_active:
    if env is None:
      env = os.environ.copy()
    env.setdefault("UBSAN_OPTIONS", "halt_on_error=1:print_stacktrace=1")
  return env, sanitizers_active


def build_and_run_mir_json(
  native_bin: str,
  mir_json: str,
  *,
  opt_level: str = "2",
  filter_test: str | None = None,
  env_overrides: Mapping[str, str] | None = None,
  dump_ll_out: list[str] | None = None,
) -> dict[str, Any]:
  """Compiles serialized MIR JSON to a native test binary and runs it."""
  with tempfile.TemporaryDirectory(prefix="sapphire_native_e2e_") as tmpdir:
    tmp_path = Path(tmpdir)
    mir_path = tmp_path / "module.smir.json"
    bin_path = tmp_path / "test_runner"
    ll_path = tmp_path / "module.ll"
    mir_path.write_text(mir_json, encoding="utf-8")

    build_cmd = [
      native_bin,
      "build",
      str(mir_path),
      "-o",
      str(bin_path),
      "--test",
      "--opt",
      opt_level,
    ]
    if dump_ll_out is not None:
      build_cmd.extend(["--emit-ll", str(ll_path)])

    env, sanitizers_active = _prepare_runner_env(env_overrides)
    build_proc = subprocess.run(
      build_cmd,
      capture_output=True,
      text=True,
      env=env,
    )
    if dump_ll_out is not None and ll_path.is_file():
      dump_ll_out.append(ll_path.read_text(encoding="utf-8"))
    if build_proc.returncode != 0:
      raise AssertionError(
        f"sapphire-native build failed (opt={opt_level}):\n"
        f"{build_proc.stdout}\n{build_proc.stderr}"
      )

    cmd = [str(bin_path)]
    if filter_test is not None:
      cmd.append(filter_test)
    # Run inside tmpdir so parallel std_fs tests do not collide on paths.
    run_proc = subprocess.run(
      cmd,
      capture_output=True,
      text=True,
      cwd=tmpdir,
      env=env,
    )
    if run_proc.returncode != 0:
      raise AssertionError(
        f"Native test binary exited with {run_proc.returncode}:\n"
        f"{run_proc.stdout}\n{run_proc.stderr}"
      )
    if sanitizers_active and any(
      marker in run_proc.stderr for marker in _SANITIZER_MARKERS
    ):
      raise AssertionError(
        f"Sanitizer reported errors during native execution:\n{run_proc.stderr}"
      )
    return json.loads(run_proc.stdout)


def compile_and_run_native_tests(
  native_bin: str,
  *,
  source_path: str | None = None,
  source_text: str | None = None,
  only_functions: set[str] | None = None,
  opt_level: str = "2",
  filter_test: str | None = None,
  env_overrides: Mapping[str, str] | None = None,
  dump_ll_out: list[str] | None = None,
) -> dict[str, Any]:
  """Compiles a `.sp` file or snippet into a native test binary and runs it."""
  if source_path is not None:
    program = lower_file(source_path, only_functions=only_functions)
  elif source_text is not None:
    program = lower_source(source_text, only_functions=only_functions)
  else:
    raise ValueError("Provide either source_path or source_text")
  return build_and_run_mir_json(
    native_bin,
    dumps_mir_json(program),
    opt_level=opt_level,
    filter_test=filter_test,
    env_overrides=env_overrides,
    dump_ll_out=dump_ll_out,
  )
