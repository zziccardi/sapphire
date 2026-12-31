"""Transpiler runtime benchmark and LuaJIT trace-abort harness.

Compiles representative Sapphire microbenchmarks through the real Python and
Lua 5.1 / LuaJIT transpiler pipelines, verifies cross-backend output parity,
measures steady-state execution time (excluding process startup), records
generated code sizes, and collects `luajit -jv` trace compilation aborts.

Usage:
  pipenv run python testing/perf/bench_transpilers.py
  pipenv run python testing/perf/bench_transpilers.py --save-baseline base.json
  pipenv run python testing/perf/bench_transpilers.py --compare base.json
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if REPO_ROOT not in sys.path:
  sys.path.insert(0, REPO_ROOT)

from sapphire.code_gen.transpiler import transpile_file  # noqa: E402
from testing.perf.benchmarks import BENCHMARKS, BenchmarkSpec  # noqa: E402


@dataclass(slots=True)
class TargetResult:
  """Measured metrics for a single benchmark on one target backend."""

  median_ms: float
  min_ms: float
  checksum: str
  code_bytes: int
  code_lines: int
  jit_traces: int = 0
  jit_aborts: int = 0
  jit_abort_reasons: dict[str, int] | None = None


def _run_python_bench(
  mod_dir: str, mod_name: str, runs: int
) -> tuple[list[float], str]:
  driver = (
    "import json, sys, time\n"
    f"sys.path.insert(0, {mod_dir!r})\n"
    f"sys.path.insert(0, {str(Path(REPO_ROOT) / 'sapphire' / 'lib')!r})\n"
    f"import {mod_name} as m\n"
    "chk = m.run_bench()\n"
    "times = []\n"
    f"for _ in range({runs}):\n"
    "  t0 = time.perf_counter()\n"
    "  chk = m.run_bench()\n"
    "  times.append((time.perf_counter() - t0) * 1000.0)\n"
    "print(json.dumps({'times': times, 'checksum': str(chk)}))\n"
  )
  proc = subprocess.run(
    [sys.executable, "-c", driver],
    capture_output=True,
    text=True,
    check=True,
  )
  data = json.loads(proc.stdout.strip().splitlines()[-1])
  return [float(t) for t in data["times"]], str(data["checksum"])


def _run_lua_bench(
  luajit_bin: str, mod_dir: str, mod_name: str, runs: int
) -> tuple[list[float], str]:
  std_lib_dir = str(Path(REPO_ROOT) / "sapphire" / "lib")
  driver = (
    f"package.path = {mod_dir + '/?.lua;' + std_lib_dir + '/?.lua;'!r}"
    " .. package.path\n"
    "local ok_ffi, ffi = pcall(require, 'ffi')\n"
    "local now\n"
    "if ok_ffi then\n"
    "  ffi.cdef[[\n"
    "    typedef long time_t;\n"
    "    typedef struct { time_t tv_sec; long tv_nsec; } sp_timespec;\n"
    "    int clock_gettime(int clk_id, sp_timespec *tp);\n"
    "  ]]\n"
    "  local ts = ffi.new('sp_timespec')\n"
    "  now = function()\n"
    "    ffi.C.clock_gettime(1, ts)\n"
    "    return tonumber(ts.tv_sec) * 1000.0 + tonumber(ts.tv_nsec) * 1e-6\n"
    "  end\n"
    "else\n"
    "  now = function() return os.clock() * 1000.0 end\n"
    "end\n"
    f"local m = require({mod_name!r})\n"
    "local chk = m.run_bench()\n"
    "local times = {}\n"
    f"for i = 1, {runs} do\n"
    "  local t0 = now()\n"
    "  chk = m.run_bench()\n"
    "  times[i] = now() - t0\n"
    "end\n"
    "io.write('CHECKSUM:' .. string.format('%.0f', chk) .. '\\n')\n"
    "io.write('TIMES:' .. table.concat(times, ',') .. '\\n')\n"
  )
  proc = subprocess.run(
    [luajit_bin, "-e", driver],
    capture_output=True,
    text=True,
    check=True,
  )
  checksum = ""
  times: list[float] = []
  for line in proc.stdout.splitlines():
    if line.startswith("CHECKSUM:"):
      checksum = line.split(":", 1)[1].strip()
    elif line.startswith("TIMES:"):
      times = [float(x) for x in line.split(":", 1)[1].split(",") if x]
  return times, checksum


def _collect_luajit_traces(
  luajit_bin: str, mod_dir: str, mod_name: str
) -> tuple[int, int, dict[str, int]]:
  std_lib_dir = str(Path(REPO_ROOT) / "sapphire" / "lib")
  driver = (
    f"package.path = {mod_dir + '/?.lua;' + std_lib_dir + '/?.lua;'!r}"
    " .. package.path\n"
    f"local m = require({mod_name!r})\n"
    "m.run_bench()\n"
    "m.run_bench()\n"
  )
  proc = subprocess.run(
    [luajit_bin, "-jv", "-e", driver],
    capture_output=True,
    text=True,
    check=True,
  )
  traces = 0
  aborts = 0
  reasons: dict[str, int] = {}
  abort_re = re.compile(r"\[TRACE --- .*? -- (.*?)(?:\s+at\s+.*)?\]")
  trace_re = re.compile(r"\[TRACE\s+\d+\s+")
  for line in (proc.stderr + "\n" + proc.stdout).splitlines():
    if trace_re.search(line):
      traces += 1
      continue
    match = abort_re.search(line)
    if match:
      aborts += 1
      reason = match.group(1).strip()
      reasons[reason] = reasons.get(reason, 0) + 1
  return traces, aborts, reasons


def _check_cross_target_parity(
  bench_name: str, bench_results: dict[str, TargetResult]
) -> None:
  """Asserts every executed target produced the identical benchmark checksum."""
  items = list(bench_results.items())
  if len(items) < 2:
    return
  ref_target, ref_res = items[0]
  for tgt, res in items[1:]:
    if res.checksum != ref_res.checksum:
      raise AssertionError(
        f"Parity mismatch in '{bench_name}': "
        f"{ref_target}={ref_res.checksum} vs {tgt}={res.checksum}"
      )


def _run_single_bench(
  spec: BenchmarkSpec,
  targets: list[str],
  runs: int,
  tmp_dir: str,
  luajit_bin: str | None,
  native_bin: str | None,
  collect_traces: bool,
) -> dict[str, TargetResult]:
  """Compiles and executes one benchmark across all requested targets."""
  sp_path = str(Path(tmp_dir) / f"{spec.name}.sp")
  with Path(sp_path).open("w", encoding="utf-8") as f:
    f.write(spec.source)

  bench_results: dict[str, TargetResult] = {}

  # Run each requested backend independently into the same scratch directory so
  # generated artifacts share module naming and checksums can be compared below.
  if "python" in targets:
    py_path = str(Path(tmp_dir) / f"{spec.name}.py")
    transpile_file(sp_path, py_path, target="python", quiet=True)
    with Path(py_path).open(encoding="utf-8") as f:
      py_src = f.read()
    times, chk = _run_python_bench(tmp_dir, spec.name, runs)
    bench_results["python"] = TargetResult(
      median_ms=statistics.median(times),
      min_ms=min(times),
      checksum=chk,
      code_bytes=len(py_src.encode("utf-8")),
      code_lines=py_src.count("\n"),
    )

  if "lua" in targets and luajit_bin:
    lua_path = str(Path(tmp_dir) / f"{spec.name}.lua")
    transpile_file(sp_path, lua_path, target="lua", quiet=True)
    with Path(lua_path).open(encoding="utf-8") as f:
      lua_src = f.read()
    times, chk = _run_lua_bench(luajit_bin, tmp_dir, spec.name, runs)
    traces, aborts, reasons = (0, 0, {})
    if collect_traces and "luajit" in Path(luajit_bin).name:
      traces, aborts, reasons = _collect_luajit_traces(
        luajit_bin, tmp_dir, spec.name
      )
    bench_results["lua"] = TargetResult(
      median_ms=statistics.median(times),
      min_ms=min(times),
      checksum=chk,
      code_bytes=len(lua_src.encode("utf-8")),
      code_lines=lua_src.count("\n"),
      jit_traces=traces,
      jit_aborts=aborts,
      jit_abort_reasons=reasons,
    )

  if "native" in targets and native_bin:
    from testing.perf.native_bench import run_native_bench

    # Native MIR lowering returns None for benchmarks using constructs from
    # later MIR phases (strings, arrays, protos, etc.), allowing graceful skip.
    native_out = run_native_bench(native_bin, sp_path, tmp_dir, spec.name, runs)
    if native_out is not None:
      n_times, n_chk, ll_src = native_out
      bench_results["native"] = TargetResult(
        median_ms=statistics.median(n_times),
        min_ms=min(n_times),
        checksum=n_chk,
        code_bytes=len(ll_src.encode("utf-8")),
        code_lines=ll_src.count("\n"),
      )

  _check_cross_target_parity(spec.name, bench_results)
  return bench_results


def run_suite(
  targets: list[str],
  runs: int,
  name_filter: str | None,
  collect_traces: bool,
  *,
  native_profile: Literal["debug", "release"] = "release",
) -> dict[str, dict[str, TargetResult]]:
  """Compiles and executes selected benchmarks, returning measured results."""
  luajit_bin = (
    shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua")
  )
  if "lua" in targets and not luajit_bin:
    raise RuntimeError(
      "Neither 'luajit', 'lua5.1', nor 'lua' was found on PATH."
    )
  native_bin: str | None = None
  if "native" in targets:
    from tools.native_runner import resolve_native_binary

    native_bin = resolve_native_binary(
      repo_root=REPO_ROOT, profile=native_profile
    )

  results: dict[str, dict[str, TargetResult]] = {}
  with tempfile.TemporaryDirectory(prefix="sapphire_perf_") as tmp_dir:
    for spec in BENCHMARKS:
      if name_filter and name_filter not in spec.name:
        continue
      bench_results = _run_single_bench(
        spec, targets, runs, tmp_dir, luajit_bin, native_bin, collect_traces
      )
      if bench_results:
        results[spec.name] = bench_results
  return results


def _format_delta(cur_ms: float, base_ms: float | None) -> str:
  if base_ms is None or cur_ms <= 0:
    return ""
  ratio = base_ms / cur_ms
  return f" ({ratio:.2f}x)"


def _format_ms_with_delta(
  res: TargetResult | None,
  base_entry: dict[str, dict[str, object]],
  target: str,
  *,
  decimals: int = 2,
) -> str:
  if res is None:
    return "-"
  base_val = base_entry.get(target, {}).get("median_ms")
  base_f = float(base_val) if isinstance(base_val, (int, float)) else None
  return f"{res.median_ms:.{decimals}f}{_format_delta(res.median_ms, base_f)}"


def _format_speedup(
  other_res: TargetResult | None, nat_res: TargetResult | None
) -> str:
  if other_res and nat_res and nat_res.median_ms > 0:
    return f"{other_res.median_ms / nat_res.median_ms:.1f}x"
  return "-"


def _print_native_report(
  results: dict[str, dict[str, TargetResult]],
  baseline: dict[str, dict[str, dict[str, object]]] | None,
  *,
  native_profile: str = "release",
) -> None:
  nat_col = f"Native ({native_profile}, ms)"
  header = (
    f"{'Benchmark':<25} | {'Py (ms)':>12} | {'LuaJIT (ms)':>12} | "
    f"{nat_col:>20} | {'vs Py':>9} | {'vs Lua':>9}"
  )
  print(header)
  print("-" * len(header))
  for name, per_target in results.items():
    base_entry = baseline.get(name, {}) if baseline else {}
    py_res = per_target.get("python")
    lua_res = per_target.get("lua")
    nat_res = per_target.get("native")
    py_s = _format_ms_with_delta(py_res, base_entry, "python")
    lua_s = _format_ms_with_delta(lua_res, base_entry, "lua")
    nat_s = _format_ms_with_delta(nat_res, base_entry, "native", decimals=3)
    vs_py = _format_speedup(py_res, nat_res)
    vs_lua = _format_speedup(lua_res, nat_res)
    print(
      f"{name:<25} | {py_s:>12} | {lua_s:>12} | "
      f"{nat_s:>20} | {vs_py:>9} | {vs_lua:>9}"
    )


def _print_report(
  results: dict[str, dict[str, TargetResult]],
  baseline: dict[str, dict[str, dict[str, object]]] | None,
  *,
  native_profile: str = "release",
) -> None:
  if any("native" in per for per in results.values()):
    _print_native_report(results, baseline, native_profile=native_profile)
    return

  header = (
    f"{'Benchmark':<21} | {'Py (ms)':>14} | {'LuaJIT (ms)':>14} | "
    f"{'Traces/Aborts':>13} | {'Top Abort Reason'}"
  )
  print(header)
  print("-" * len(header))
  for name, per_target in results.items():
    base_entry = baseline.get(name, {}) if baseline else {}
    py_res = per_target.get("python")
    lua_res = per_target.get("lua")

    py_str = _format_ms_with_delta(py_res, base_entry, "python")
    lua_str = _format_ms_with_delta(lua_res, base_entry, "lua")
    trace_str = "-"
    top_reason = "-"
    if lua_res:
      trace_str = f"{lua_res.jit_traces}/{lua_res.jit_aborts}"
      if lua_res.jit_abort_reasons:
        reason, count = max(
          lua_res.jit_abort_reasons.items(), key=lambda kv: kv[1]
        )
        top_reason = f"{reason} ({count})"
    print(
      f"{name:<21} | {py_str:>14} | {lua_str:>14} | "
      f"{trace_str:>13} | {top_reason}"
    )


def _format_native_markdown_report(
  results: dict[str, dict[str, TargetResult]],
  baseline: dict[str, dict[str, dict[str, object]]] | None = None,
  *,
  native_profile: str = "release",
) -> str:
  lines = [
    f"| Benchmark | CPython (ms) | LuaJIT (ms) | "
    f"Native -O2 ({native_profile}, ms) | "
    "Native vs Py | Native vs LuaJIT |",
    "| :--- | ---: | ---: | ---: | ---: | ---: |",
  ]
  for name, per_target in results.items():
    base_entry = baseline.get(name, {}) if baseline else {}
    py_res = per_target.get("python")
    lua_res = per_target.get("lua")
    nat_res = per_target.get("native")
    py_str = _format_ms_with_delta(py_res, base_entry, "python")
    lua_str = _format_ms_with_delta(lua_res, base_entry, "lua")
    nat_str = _format_ms_with_delta(nat_res, base_entry, "native", decimals=3)
    vs_py = _format_speedup(py_res, nat_res)
    vs_lua = _format_speedup(lua_res, nat_res)
    lines.append(
      f"| `{name}` | {py_str} | {lua_str} | {nat_str} | {vs_py} | {vs_lua} |"
    )
  return "\n".join(lines)


def _format_markdown_report(
  results: dict[str, dict[str, TargetResult]],
  baseline: dict[str, dict[str, dict[str, object]]] | None = None,
  *,
  native_profile: str = "release",
) -> str:
  """Render benchmark results as a GitHub-flavored Markdown table."""
  if any("native" in per for per in results.values()):
    return _format_native_markdown_report(
      results, baseline, native_profile=native_profile
    )

  lines = [
    "| Benchmark | CPython (ms) | LuaJIT (ms) | Speedup | "
    "LuaJIT Traces / Aborts |",
    "| :--- | ---: | ---: | ---: | ---: |",
  ]
  for name, per_target in results.items():
    base_entry = baseline.get(name, {}) if baseline else {}
    py_res = per_target.get("python")
    lua_res = per_target.get("lua")

    py_str = _format_ms_with_delta(py_res, base_entry, "python")
    lua_str = _format_ms_with_delta(lua_res, base_entry, "lua")
    trace_str = (
      f"{lua_res.jit_traces} / {lua_res.jit_aborts}" if lua_res else "-"
    )
    speedup_str = _format_speedup(py_res, lua_res)

    lines.append(
      f"| `{name}` | {py_str} | {lua_str} | {speedup_str} | {trace_str} |"
    )
  return "\n".join(lines)


def _serialize_results(
  results: dict[str, dict[str, TargetResult]],
) -> dict[str, dict[str, dict[str, object]]]:
  return {
    name: {tgt: asdict(res) for tgt, res in per_target.items()}
    for name, per_target in results.items()
  }


def _build_arg_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
    description="Benchmark Sapphire Python, LuaJIT & Native LLVM output."
  )
  parser.add_argument(
    "--target",
    choices=("all", "python", "lua", "native"),
    default="all",
    help="Target backend(s) to benchmark (default: all -> python,lua).",
  )
  parser.add_argument(
    "--targets",
    default=None,
    help=(
      "Comma-separated list of targets (e.g. python,lua,native); "
      "overrides --target."
    ),
  )
  parser.add_argument(
    "--runs",
    type=int,
    default=5,
    help="Timed iterations per benchmark after 1 warmup run (default: 5).",
  )
  parser.add_argument(
    "--filter",
    dest="name_filter",
    default=None,
    help="Only run benchmarks whose name contains this substring.",
  )
  parser.add_argument(
    "--no-trace",
    action="store_true",
    help="Skip luajit -jv trace abort collection.",
  )
  parser.add_argument(
    "--native-profile",
    choices=("release", "debug"),
    default="release",
    help=(
      "Cargo build profile for sapphire-native and libsapphire_runtime.a "
      "(default: release)."
    ),
  )
  parser.add_argument(
    "--save-baseline",
    default=None,
    help="Write JSON results to this file path.",
  )
  parser.add_argument(
    "--compare",
    default=None,
    help="Compare timings against a previously saved JSON baseline.",
  )
  parser.add_argument(
    "--json",
    action="store_true",
    help="Print machine-readable JSON instead of a summary table.",
  )
  parser.add_argument(
    "--markdown",
    action="store_true",
    help="Print a GitHub-flavored Markdown results table.",
  )
  return parser


def main(argv: list[str] | None = None) -> int:
  args = _build_arg_parser().parse_args(argv)
  if args.targets:
    targets = [t.strip() for t in args.targets.split(",") if t.strip()]
    invalid = [t for t in targets if t not in ("python", "lua", "native")]
    if invalid:
      raise SystemExit(f"Unsupported target(s): {', '.join(invalid)}")
  else:
    targets = ["python", "lua"] if args.target == "all" else [args.target]

  baseline = None
  if args.compare:
    with Path(args.compare).open(encoding="utf-8") as f:
      baseline = json.load(f)

  results = run_suite(
    targets=targets,
    runs=args.runs,
    name_filter=args.name_filter,
    collect_traces=not args.no_trace,
    native_profile=args.native_profile,
  )
  payload = _serialize_results(results)

  if args.save_baseline:
    with Path(args.save_baseline).open("w", encoding="utf-8") as f:
      json.dump(payload, f, indent=2)

  if args.json:
    print(json.dumps(payload, indent=2))
  elif args.markdown:
    print(
      _format_markdown_report(
        results, baseline, native_profile=args.native_profile
      )
    )
  else:
    _print_report(results, baseline, native_profile=args.native_profile)
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
