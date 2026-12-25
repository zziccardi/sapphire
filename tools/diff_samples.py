"""Phase 7 executable sample parity harness (Python vs Lua 5.1 vs Native AOT).

Compiles and executes every portable non-Love2D/non-host-interop `func main()`
sample under `samples/` on Python, Lua 5.1 (where map iteration order is not
relied upon), and Native LLVM AOT (with optional ASan + UBSan) and verifies
identical normalized stdout and expected exit status.
"""

from __future__ import annotations

import difflib
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sapphire.mir import dumps_mir_json, lower_file

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)

# Samples requiring external host engines/runtimes (Love2D, Python @extern).
EXCLUDED_HOST_SAMPLES: frozenset[str] = frozenset(
  {
    "samples/python_interop.sp",
    "samples/web_api_client.sp",
  }
)

_ELAPSED_RE = re.compile(r"Elapsed: [0-9.eE+-]+s")
_WHOLE_FLOAT_RE = re.compile(r"(?<![A-Za-z0-9_.])(-?\d+)\.0(?![0-9])")


@dataclass(frozen=True, slots=True)
class SampleParitySpec:
  """Expected cross-backend parity contract for one executable `.sp` sample."""

  rel_path: str
  # `func main(): int` returns its int as process exit status in Native AOT
  # (modulo 256) whereas Python/Lua ignore the return value and exit 0.
  expected_native_rc: int = 0
  # Lua 5.1 `pairs()` order is unspecified; skip Lua comparison for samples
  # whose stdout prints map entries in insertion order.
  check_lua: bool = True


PHASE_7_SAMPLES: tuple[SampleParitySpec, ...] = (
  SampleParitySpec("samples/algorithms/binary_search.sp"),
  SampleParitySpec("samples/algorithms/bubble_sort.sp"),
  SampleParitySpec("samples/algorithms/merge_sort.sp"),
  SampleParitySpec("samples/algorithms/quick_sort.sp"),
  SampleParitySpec("samples/arena_demo.sp", expected_native_rc=225),
  SampleParitySpec("samples/array_demo.sp"),
  SampleParitySpec("samples/casting_demo.sp"),
  SampleParitySpec("samples/coroutine_demo.sp"),
  SampleParitySpec("samples/data_structures/binary_search_tree.sp"),
  SampleParitySpec("samples/data_structures/linked_list.sp"),
  SampleParitySpec("samples/destructors.sp"),
  SampleParitySpec("samples/dungeon_autobattler/main.sp"),
  SampleParitySpec("samples/enum_demo.sp", expected_native_rc=201),
  SampleParitySpec("samples/game_loop.sp"),
  SampleParitySpec("samples/generics_demo.sp"),
  SampleParitySpec("samples/gui.sp"),
  SampleParitySpec("samples/loop_control_demo.sp", check_lua=False),
  SampleParitySpec("samples/map_demo.sp"),
  SampleParitySpec("samples/match_demo.sp"),
  SampleParitySpec("samples/multi_parent_delegation_demo.sp"),
  SampleParitySpec("samples/narrative_engine/cli.sp"),
  SampleParitySpec("samples/overview.sp"),
  SampleParitySpec("samples/producer_consumer.sp"),
  SampleParitySpec("samples/raii_resource_demo.sp"),
  SampleParitySpec("samples/ray_tracer/main.sp"),
  SampleParitySpec("samples/rust_comparison_ergonomics.sp"),
  SampleParitySpec("samples/rust_comparison_graphs.sp", check_lua=False),
  SampleParitySpec("samples/script_demo.sp"),
  SampleParitySpec("samples/simulation.sp"),
  SampleParitySpec("samples/string_demo.sp"),
  SampleParitySpec("samples/trait_subtyping_demo.sp"),
)


def normalize_sample_stdout(text: str) -> str:
  """Normalizes wall-clock timings and whole-float `.0` formatting diffs."""
  out = _ELAPSED_RE.sub("Elapsed: <T>s", text.replace("\r\n", "\n"))
  return _WHOLE_FLOAT_RE.sub(r"\1", out)


def discover_portable_samples(repo_root: str = _REPO_ROOT) -> list[str]:
  """Finds all portable `func main(` samples under `samples/`."""
  root = Path(repo_root)
  samples_dir = root / "samples"
  found: list[str] = []
  for path in sorted(samples_dir.rglob("*.sp")):
    if path.name.endswith("_test.sp"):
      continue
    rel = path.relative_to(root).as_posix()
    if rel in EXCLUDED_HOST_SAMPLES:
      continue
    if "func main(" in path.read_text(encoding="utf-8"):
      found.append(rel)
  return found


def _run_sapphire_cli(
  rel_path: str,
  target: str,
  *,
  repo_root: str,
  timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
  """Runs `python -m sapphire.cli.sapphire run <rel_path> -t <target>`."""
  cmd = [sys.executable, "-m", "sapphire.cli.sapphire", "run", rel_path]
  if target != "python":
    cmd.extend(["-t", target])
  return subprocess.run(
    cmd, cwd=repo_root, capture_output=True, text=True, timeout=timeout
  )


def _compile_and_run_native_sample(
  spec: SampleParitySpec,
  native_bin: Path,
  *,
  repo_root: str,
  opt_level: str,
  asan: bool,
  dump_ll: bool,
) -> tuple[subprocess.CompletedProcess[str] | None, str | None]:
  """Lowers, compiles, and runs one sample via `sapphire-native build`."""
  source_path = str(Path(repo_root) / spec.rel_path)
  with tempfile.TemporaryDirectory(prefix="sp_sample_p7_") as tmp:
    tmp_path = Path(tmp)
    mir_path = tmp_path / "prog.smir.json"
    out_bin = tmp_path / "sample_bin"
    ll_path = tmp_path / "prog.ll"
    try:
      program = lower_file(source_path)
      mir_path.write_text(dumps_mir_json(program), encoding="utf-8")
    except Exception as exc:
      return (
        None,
        f"{spec.rel_path} (-O{opt_level}): MIR lowering failed: {exc}",
      )

    env = os.environ.copy()
    if asan:
      env["SAPPHIRE_NATIVE_SANITIZERS"] = "address,undefined"
      env.setdefault("UBSAN_OPTIONS", "halt_on_error=1:print_stacktrace=1")
    cmd = [
      str(native_bin),
      "build",
      str(mir_path),
      "--opt",
      opt_level,
      "-o",
      str(out_bin),
    ]
    if dump_ll:
      cmd.extend(["--emit-ll", str(ll_path)])
    build = subprocess.run(
      cmd, cwd=repo_root, env=env, capture_output=True, text=True, timeout=120
    )
    if build.returncode != 0:
      extra = ""
      if dump_ll and ll_path.is_file():
        ir_preview = ll_path.read_text(encoding="utf-8")[:2000]
        extra = f"\n--- LLVM IR ---\n{ir_preview}"
      return (
        None,
        f"{spec.rel_path} (-O{opt_level}): build failed: "
        f"{build.stderr.strip()}{extra}",
      )

    # Match Python and Lua sample execution CWD so samples reading repo-relative
    # fixtures (e.g. narrative_engine/cli.sp) resolve identically.
    run = subprocess.run(
      [str(out_bin)],
      cwd=repo_root,
      env=env,
      capture_output=True,
      text=True,
      timeout=60,
    )
    return run, None


def _has_sanitizer_error(stderr: str) -> bool:
  """Returns True if sanitizer diagnostics appear on *stderr*."""
  return any(
    marker in stderr
    for marker in (
      "runtime error:",
      "ERROR: AddressSanitizer",
      "ERROR: LeakSanitizer",
      "UndefinedBehaviorSanitizer",
    )
  )


def _check_one_sample(
  spec: SampleParitySpec,
  native_bin: Path,
  *,
  repo_root: str,
  opt_levels: tuple[str, ...],
  asan: bool,
  dump_ll: bool,
) -> list[str]:
  """Checks Python, optional Lua, and Native outputs for one sample."""
  failures: list[str] = []
  py = _run_sapphire_cli(spec.rel_path, "python", repo_root=repo_root)
  if py.returncode != 0:
    return [
      f"{spec.rel_path}: python run failed (rc={py.returncode}): {py.stderr}"
    ]
  py_norm = normalize_sample_stdout(py.stdout)

  if spec.check_lua:
    lua = _run_sapphire_cli(spec.rel_path, "lua", repo_root=repo_root)
    if lua.returncode != 0:
      failures.append(
        f"{spec.rel_path}: lua run failed (rc={lua.returncode}): {lua.stderr}"
      )
    elif normalize_sample_stdout(lua.stdout) != py_norm:
      diff = "\n".join(
        difflib.unified_diff(
          py_norm.splitlines(),
          normalize_sample_stdout(lua.stdout).splitlines(),
          fromfile="python",
          tofile="lua",
          lineterm="",
        )
      )
      failures.append(f"{spec.rel_path}: python vs lua stdout diff:\n{diff}")

  for opt in opt_levels:
    run, err = _compile_and_run_native_sample(
      spec,
      native_bin,
      repo_root=repo_root,
      opt_level=opt,
      asan=asan,
      dump_ll=dump_ll,
    )
    if err is not None or run is None:
      failures.append(err or f"{spec.rel_path} (-O{opt}): unknown error")
      continue
    if run.returncode != spec.expected_native_rc:
      failures.append(
        f"{spec.rel_path} (-O{opt}): expected native rc="
        f"{spec.expected_native_rc}, got {run.returncode}: {run.stderr}"
      )
      continue
    # Fail even on exit-0 runs if UBSan/ASan/LSan emitted diagnostics.
    if asan and _has_sanitizer_error(run.stderr):
      failures.append(
        f"{spec.rel_path} (-O{opt}): sanitizer error: {run.stderr.strip()}"
      )
      continue
    nat_norm = normalize_sample_stdout(run.stdout)
    if nat_norm != py_norm:
      diff = "\n".join(
        difflib.unified_diff(
          py_norm.splitlines(),
          nat_norm.splitlines(),
          fromfile="python",
          tofile=f"native(-O{opt})",
          lineterm="",
        )
      )
      failures.append(
        f"{spec.rel_path} (-O{opt}): python vs native stdout diff:\n{diff}"
      )
  return failures


def run_phase_7_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
  opt_levels: tuple[str, ...] = ("2",),
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
  samples: tuple[SampleParitySpec, ...] = PHASE_7_SAMPLES,
) -> tuple[list[str], int]:
  """Executes portable executable samples across Python, Lua, and Native AOT."""
  from tools.diff_compiler import resolve_native_binary

  native_bin = Path(
    resolve_native_binary(
      repo_root=repo_root, binary_override=binary_override, profile=profile
    )
  )
  workers = max(1, jobs if jobs is not None else min(os.cpu_count() or 4, 8))
  failures: list[str] = []
  with ThreadPoolExecutor(max_workers=workers) as pool:
    futures = [
      pool.submit(
        _check_one_sample,
        spec,
        native_bin,
        repo_root=repo_root,
        opt_levels=opt_levels,
        asan=asan,
        dump_ll=dump_ll,
      )
      for spec in samples
    ]
    for fut in futures:
      failures.extend(fut.result())
  return failures, len(samples) * len(opt_levels)
