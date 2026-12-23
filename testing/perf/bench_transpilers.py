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


@dataclass(frozen=True, slots=True)
class BenchmarkSpec:
  """Definition of a single Sapphire microbenchmark."""

  name: str
  description: str
  source: str


BENCHMARKS: tuple[BenchmarkSpec, ...] = (
  BenchmarkSpec(
    name="struct_literal_init",
    description="Plain struct literal construction & field reads",
    source="""struct Vector2D {
  var x: float;
  var y: float;
}

func run_bench(): int {
  var acc = 0.0;
  for i in range(40000) {
    let v = Vector2D { x = i as float, y = 2.5 };
    acc += v.x + v.y;
  }
  return acc as int;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="struct_ctor_init",
    description="Struct with __init__ + default args construction",
    source="""struct Entity {
  var id: int;
  var x: float;
  var y: float;
  var hp: int;
}

impl Entity {
  func __init__(id: int, x: float, y: float, hp: int = 100) {
    self.id = id;
    self.x = x;
    self.y = y;
    self.hp = hp;
  }
}

func run_bench(): int {
  var acc = 0;
  for i in range(30000) {
    let e = Entity(id = i, x = 1.0, y = 2.0);
    acc += e.id + e.hp;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="proto_clone_read",
    description="Proto creation, cloning, override reads & nested CoW",
    source="""struct Stats {
  var atk: int;
  var def: int;
}

proto Unit {
  var id: int;
  var hp: int;
  var stats: Stats;
}

func run_bench(): int {
  var arena = Arena();
  var base = Unit {
    id = 0,
    hp = 50,
    stats = Stats { atk = 12, def = 4 },
  } in arena;
  var acc = 0;
  for i in range(10000) {
    var c = clone base {
      self.id = i;
    };
    acc += c.id + c.hp + c.stats.atk;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="arena_register",
    description="Arena.register + LIFO destroy at N = 2000",
    source="""proto Item {
  var id: int;
}

func run_bench(): int {
  var arena = Arena();
  var acc = 0;
  for i in range(2000) {
    let item = Item { id = i } in arena;
    acc += item.id;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="array_index_loop",
    description="Array<int> indexing, compound assign, for-in, push & sort",
    source="""func run_bench(): int {
  var arr: [int] = [];
  for i in range(2000) {
    arr.push((i * 37) % 1000);
  }
  var acc = 0;
  for r in range(15) {
    for i in range(arr.size()) {
      arr[i] += 1;
      acc += arr[i];
    }
    for v in arr {
      acc += v;
    }
  }
  arr.sort(in_place = true);
  acc += arr[0] + (arr.last() ?? 0);
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="array_value_copy",
    description="Array<int> & flat value struct copies on assignment",
    source="""struct Point {
  var x: float;
  var y: float;
}

func run_bench(): int {
  var nums: [int] = [];
  for i in range(400) {
    nums.push(i);
  }
  var pt = Point { x = 3.0, y = 4.0 };
  var acc = 0;
  for i in range(300) {
    let copied_arr = nums;
    let copied_pt = pt;
    acc += copied_arr[0] + copied_arr[399] + (copied_pt.x as int);
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="string_ops",
    description="String + chains, f-strings, size, slice, find & contains",
    source="""func run_bench(): int {
  var acc = 0;
  let hay = "alpha-beta-gamma-delta-epsilon";
  for i in range(4000) {
    let s = "p:" + "a" + "b" + "c";
    let f = f"id={i},s={s}";
    let sub = hay.slice(6, 16);
    if hay.contains("gamma") {
      acc += f.size() + sub.size();
    }
    if let pos ?= hay.find("delta") {
      acc += pos;
    }
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="std_utf8_ops",
    description="std.utf8 size, offset, and sub calls",
    source="""import std.utf8;

func run_bench(): int {
  var acc = 0;
  let text = "Hello, world! Sapphire UTF-8 test";
  for i in range(2000) {
    let n = utf8.size(text) ?? 0;
    let off = utf8.offset(text, 8) ?? 0;
    let sub = utf8.sub(text, 0, 12);
    acc += n + off + sub.size();
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="optionals_casts_div",
    description="Optional chaining ?., ??, as T?, int as float, int / & Map",
    source="""struct Inner {
  var value: int;
}

struct Outer {
  var child: Inner?;
}

func run_bench(): int {
  var m: [String: int] = {"a": 1, "b": 2, "c": 3};
  let box: Outer? = Outer { child = Inner { value = 42 } };
  var acc = 0;
  for i in range(20000) {
    let v = box?.child?.value ?? 0;
    let f = (i as float) + 1.5;
    let q = (i + 100) / 7;
    let opt_q = q as int?;
    if m.contains("b") {
      acc += v + (f as int) + (opt_q ?? 0) + m.size();
    }
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="raii_multi_return",
    description="RAII __del__ lifecycle, multi-return RVO & coroutine step",
    source="""struct Handle {
  var id: int;
}

impl Handle {
  func __del__() {
    self.id = -1;
  }
}

func make_pair(x: int): int, int {
  let h = Handle { id = x };
  return x + 1, x + 2;
}

func counter(n: int): Coroutine<int> {
  for i in range(n) {
    yield i;
  }
}

func run_bench(): int {
  var acc = 0;
  for i in range(10000) {
    let a, b = make_pair(i);
    acc += a + b;
  }
  var c = counter(5000);
  while !c.is_done() {
    if let v ?= c.step() {
      acc += v;
    }
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="composite_struct_copy",
    description="Specialized field-wise composite Struct._copy loop",
    source="""struct Stats {
  var hp: int = 20;
  var atk: int = 8;
}

struct Unit {
  var id: int = 0;
  var stats: Stats = Stats {};
  var tags: [int] = [];
}

func run_bench(): int {
  let base = Unit {
    id = 1,
    stats = Stats { hp = 30, atk = 12 },
    tags = [1, 2, 3],
  };
  var acc = 0;
  for i in range(10000) {
    var c = copy base;
    c.stats.hp += i % 5;
    acc += c.stats.hp + c.tags[0];
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="var_param_struct_mutate",
    description="Unboxed non-reassigned table/struct var parameter mutation",
    source="""struct Counter {
  var x: int = 0;
  var y: int = 0;
}

func step(var c: Counter, dx: int) {
  c.x += dx;
  c.y += 1;
}

func run_bench(): int {
  var c = Counter { x = 0, y = 0 };
  for i in range(40000) {
    step(c, i % 7);
  }
  return c.x + c.y;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="array_sort_lambda",
    description=(
      "Hoisted non-capturing lambda + closure-free array.sort(by=...)"
    ),
    source="""struct Entry {
  var y: int = 0;
  var x: int = 0;
}

func run_bench(): int {
  var acc = 0;
  for r in range(500) {
    var entries: [Entry] = [];
    for i in range(16) {
      entries.push(Entry { y = (16 - i + r) % 7, x = i });
    }
    entries.sort(
      by = (a: Entry, b: Entry) ->
        a.y != b.y
          ? (a.y < b.y ? -1 : 1)
          : (a.x < b.x ? -1 : (a.x > b.x ? 1 : 0)),
      in_place = true);
    acc += entries[0].y + entries[15].x;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="named_arg_reordered_init",
    description="Lifted out-of-order named-field struct literal (no FNEW IIFE)",
    source="""struct Rect {
  var x: int = 0;
  var y: int = 0;
  var w: int = 0;
  var h: int = 0;
}

func next_v(i: int): int {
  return i + 1;
}

func run_bench(): int {
  var acc = 0;
  for i in range(30000) {
    let r = Rect { h = next_v(i), w = 16, y = i, x = 0 };
    acc += r.h + r.w;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="map_iter_stateless",
    description="Stateless map iteration (for k, v in m) without keys() alloc",
    source="""func run_bench(): int {
  var m: [int: int] = {};
  for i in range(32) {
    m[i] = i * 3;
  }
  var acc = 0;
  for r in range(2000) {
    for k, v in m {
      acc += k + v;
    }
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="optionals_struct_chain",
    description=(
      "Data-dependent optional struct chaining ?., ??, and guard let"
    ),
    source="""struct Payload {
  var value: int;
  var bonus: int;
}

impl Payload {
  func score(mult: int): int {
    return self.value * mult + self.bonus;
  }
}

struct Node {
  var payload: Payload?;
  var fallback: int;
}

func eval_node(n: Node, mult: int): int {
  let direct = n.payload?.score(mult) ?? n.fallback;
  guard let p ?= n.payload; p.value > 25 else {
    return direct;
  }
  return direct + p.bonus;
}

func run_bench(): int {
  var state = 1234567;
  var acc = 0;
  for i in range(40000) {
    state = (state * 1103515 + 12345) % 65521;
    let payload: Payload? = (state % 3 != 0)
      ? Payload { value = state % 100, bonus = (i % 7) + 1 }
      : none;
    let node = Node { payload = payload, fallback = state % 13 };
    let s = eval_node(node, (state % 4) + 1);
    acc = (acc + s) % 1000000007;
    state = (state + s) % 65521;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="struct_physics_step",
    description=(
      "Stateful 2D struct physics integration with var param mutation"
    ),
    source="""struct Vec2 {
  var x: float;
  var y: float;
}

struct Body {
  var pos: Vec2;
  var vel: Vec2;
  var drag: float;
}

func integrate_step(var body: Body, dt: float) {
  body.vel.y = body.vel.y - 9.81 * dt;
  body.vel.x = body.vel.x * body.drag;
  body.vel.y = body.vel.y * body.drag;
  body.pos.x = body.pos.x + body.vel.x * dt;
  body.pos.y = body.pos.y + body.vel.y * dt;
  if body.pos.y < 0.0 {
    body.pos.y = -body.pos.y;
    body.vel.y = -body.vel.y * 0.85 + 4.0;
  }
  if body.pos.x > 100.0 || body.pos.x < -100.0 {
    body.vel.x = -body.vel.x * 0.9;
  }
}

func run_bench(): int {
  var body = Body {
    pos = Vec2 { x = 0.0, y = 25.0 },
    vel = Vec2 { x = 12.5, y = 3.2 },
    drag = 0.9995,
  };
  for i in range(60000) {
    integrate_step(body, 0.016);
    if i % 500 == 0 {
      body.vel.x = body.vel.x + 1.25;
    }
  }
  let sx = (body.pos.x * 100.0) as int;
  let sy = (body.pos.y * 100.0) as int;
  let vx = (body.vel.x * 100.0) as int;
  let vy = (body.vel.y * 100.0) as int;
  return sx + sy + vx + vy;
}

export { run_bench }
""",
  ),
)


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
    from tools.diff_compiler import resolve_native_binary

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
