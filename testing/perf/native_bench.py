"""Native LLVM -O2 steady-state benchmark runner for Sapphire microbenchmarks.

Compiles a Phase 2-compatible `.sp` benchmark via:

    .sp -> Python MIR (.smir.json) -> sapphire-native emit-ll (.ll)
    -> clang -O2 (linked with a tiny C clock_gettime timing driver)

and returns per-run steady-state milliseconds (after 1 warmup call), checksum,
and emitted LLVM IR size metrics. Returns `None` when a benchmark requires
language features from a later MIR phase (`MirLoweringError`).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from sapphire.mir import MirLoweringError, dumps_mir_json, lower_file

_BENCH_DRIVER_C = """
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

extern void sapphire_bench_init(void);
extern int64_t sapphire_bench_entry(void);

static double now_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec * 1e-6;
}

int main(int argc, char **argv) {
  int runs = argc > 1 ? atoi(argv[1]) : 5;
  sapphire_bench_init();
  /* Warmup call excluded from timed iterations, matching Python/Lua drivers. */
  volatile int64_t chk = sapphire_bench_entry();
  printf("TIMES:");
  for (int i = 0; i < runs; i++) {
    double t0 = now_ms();
    chk = sapphire_bench_entry();
    double dt = now_ms() - t0;
    if (i > 0) {
      putchar(',');
    }
    printf("%.6f", dt);
  }
  putchar('\\n');
  printf("CHECKSUM:%lld\\n", (long long)chk);
  return 0;
}
"""

_RUN_BENCH_RE = re.compile(r"define internal i64 (@sp_f_\d+_run_bench)\(\)")
_INIT_GLOBALS_RE = re.compile(
  r"define internal void (@sp_f_\d+___sapphire_init_globals)\(\)"
)


def _append_bench_exports(ll_src: str) -> str:
  """Appends `noinline` C-callable bench wrapper exports onto emitted LLVM IR.

  Marking `@sapphire_bench_entry` `noinline` stops `clang -O2` from hoisting
  the benchmark body out of the C timing loop while preserving full `-O2`
  inlining, SROA, and `mem2reg` inside `run_bench` itself.
  """
  match = _RUN_BENCH_RE.search(ll_src)
  if match is None:
    raise RuntimeError(
      "Emitted LLVM IR is missing `define internal i64 @sp_f_*_run_bench()`"
    )
  bench_sym = match.group(1)
  init_match = _INIT_GLOBALS_RE.search(ll_src)
  init_call = (
    f"  call void {init_match.group(1)}()\n" if init_match is not None else ""
  )
  wrapper = (
    "\ndefine dso_local void @sapphire_bench_init() noinline {\n"
    "entry:\n"
    f"{init_call}"
    "  ret void\n"
    "}\n\n"
    "define dso_local i64 @sapphire_bench_entry() noinline {\n"
    "entry:\n"
    f"  %res = call i64 {bench_sym}()\n"
    "  ret i64 %res\n"
    "}\n"
  )
  return ll_src + wrapper


def run_native_bench(
  native_bin: str,
  sp_path: str,
  work_dir: str,
  mod_name: str,
  runs: int,
  *,
  opt_level: str = "2",
) -> tuple[list[float], str, str] | None:
  """Lowers, compiles with `clang -O<opt_level>`, and times one `.sp` bench.

  Returns `(times_ms, checksum, ll_src)` or `None` if the benchmark uses
  constructs not yet supported by the current MIR phase.
  """
  try:
    program = lower_file(sp_path)
  except MirLoweringError:
    return None

  work_path = Path(work_dir)
  smir_path = work_path / f"{mod_name}.smir.json"
  ll_path = work_path / f"{mod_name}.ll"
  driver_path = work_path / f"{mod_name}_driver.c"
  exe_path = work_path / f"{mod_name}_native"

  smir_path.write_text(dumps_mir_json(program), encoding="utf-8")
  emit_proc = subprocess.run(
    [native_bin, "emit-ll", str(smir_path)],
    capture_output=True,
    text=True,
    check=True,
  )
  ll_src = emit_proc.stdout
  ll_path.write_text(_append_bench_exports(ll_src), encoding="utf-8")
  driver_path.write_text(_BENCH_DRIVER_C, encoding="utf-8")

  clang_cmd = [
    "clang",
    f"-O{opt_level}",
    "-Wno-override-module",
    str(ll_path),
    str(driver_path),
  ]
  import os

  env_rt = os.environ.get("SAPPHIRE_RUNTIME_LIB", "").strip()
  runtime_lib = (
    Path(env_rt)
    if env_rt
    else Path(native_bin).parent / "libsapphire_runtime.a"
  )
  if runtime_lib.is_file():
    clang_cmd.append(str(runtime_lib))
  clang_cmd.extend(["-lm", "-lpthread", "-ldl", "-o", str(exe_path)])

  clang_proc = subprocess.run(
    clang_cmd,
    capture_output=True,
    text=True,
  )
  if clang_proc.returncode != 0:
    raise RuntimeError(
      f"clang -O{opt_level} failed for {mod_name}:\n"
      f"{clang_proc.stdout}\n{clang_proc.stderr}"
    )

  run_proc = subprocess.run(
    [str(exe_path), str(runs)],
    capture_output=True,
    text=True,
    check=True,
  )
  checksum = ""
  times: list[float] = []
  for line in run_proc.stdout.splitlines():
    if line.startswith("CHECKSUM:"):
      checksum = line.split(":", 1)[1].strip()
    elif line.startswith("TIMES:"):
      times = [float(x) for x in line.split(":", 1)[1].split(",") if x]
  return times, checksum, ll_src
