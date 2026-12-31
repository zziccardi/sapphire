"""Grammar-guided differential fuzzer comparing Python and Native AOT backends.

Generates deterministic, well-typed Sapphire programs combining:
- nested `match` expressions and int-backed enums,
- `guard let` / `if let` optional unwrapping and `??` coalescing,
- RAII structs with `__del__` destructors across branches, loops, and moves,
- copy-on-write arrays and maps,
- closures capturing outer values,
- closed-world traits with polymorphic dispatch and `match` narrowing,
- stackless coroutines with `yield`, `.step()`, `.is_done()`, and `.reset()`.

Each generated case executes on both the Python transpiler and the native LLVM
pipeline (with optional ASan/UBSan via `--asan`), asserting exact result parity.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
  sys.path.insert(0, _REPO_ROOT)

from sapphire.code_gen.transpiler import transpile_file  # noqa: E402
from sapphire.mir import dumps_mir_json, lower_source  # noqa: E402
from testing.e2e._fuzz_generators import (  # noqa: E402
  EXTENDED_FEATURE_GENERATORS,
  EXTENDED_PREAMBLE,
)
from tools.native_runner import (  # noqa: E402
  build_and_run_mir_json,
  resolve_native_binary,
  resolve_native_jobs,
)

_PREAMBLE = """
enum Mode {
  Low = 1,
  Mid = 2,
  High = 3,
}

var drop_acc: int = 0;

struct Token {
  let id: int;
  let weight: int;
}

impl Token {
  func __del__() {
    drop_acc = drop_acc + self.id * self.weight;
  }
}

func consume_token(t: Token): int {
  return t.id + t.weight;
}

trait Evaluator {
  func eval(x: int): int;
  func tag(): int;
}

struct LinearEval {
  let slope: int;
  let bias: int;
}

impl Evaluator for LinearEval {
  func eval(x: int): int {
    return self.slope * x + self.bias;
  }

  func tag(): int {
    return self.bias;
  }
}

struct QuadEval {
  let scale: int;
}

impl Evaluator for QuadEval {
  func eval(x: int): int {
    return self.scale * x * x;
  }

  func tag(): int {
    return self.scale;
  }
}

func apply_fn(f: (int) -> int, value: int): int {
  return f(value);
}

func eval_trait(e: Evaluator, x: int): int {
  return e.eval(x) + e.tag();
}

func gen_series(limit: int, stride: int, use_token: bool): Coroutine<int> {
  var cur = 1;
  var acc: [int] = [stride];
  var i = 0;
  while i < limit {
    var bonus = 0;
    {
      let tok = Token { id = i + 1, weight = stride };
      bonus = tok.id;
    }
    acc.push(cur);
    if use_token && i % 2 == 0 {
      yield cur + bonus + acc.size();
    } else {
      yield cur * stride + acc[0];
    }
    cur = cur + stride + i;
    i = i + 1;
  }
}
""".strip()


@dataclass(frozen=True, slots=True)
class FuzzCase:
  """One deterministic differential-fuzzing test case."""

  index: int
  seed: int
  features: tuple[str, ...]
  source: str


@dataclass(frozen=True, slots=True)
class FuzzResult:
  """Outcome of running one `FuzzCase` across Python, Lua, and Native."""

  case: FuzzCase
  python_value: int | None
  native_values: dict[str, int]
  error: str | None = None
  lua_value: int | None = None


def _gen_match_block(rng: random.Random, idx: int) -> tuple[str, str]:
  """Emits nested `match` expressions over an enum and integer scrutinee."""
  mode_var = f"m_{idx}"
  val_var = f"mv_{idx}"
  out_var = f"res_match_{idx}"
  mode_choice = rng.choice(("Mode.Low", "Mode.Mid", "Mode.High"))
  seed_val = rng.randint(-4, 8)
  a_val = rng.randint(1, 9)
  b_val = rng.randint(1, 9)
  code = (
    f"  let {mode_var} = {mode_choice};\n"
    f"  let {val_var} = {seed_val};\n"
    f"  let {out_var} = match {mode_var} {{\n"
    f"    Low -> match {val_var} {{\n"
    f"      0, 1 -> {a_val} * 3,\n"
    f"      2 -> {b_val} + 5,\n"
    f"      ... -> {val_var} + {a_val},\n"
    f"    }},\n"
    f"    Mid -> {val_var} * {a_val} - {b_val},\n"
    f"    High -> ({val_var} > 2 ? {a_val} + {b_val} : {b_val} - {a_val}),\n"
    f"  }};"
  )
  return code, out_var


def _gen_guard_opt_block(rng: random.Random, idx: int) -> tuple[str, str]:
  """Emits optional unwrapping (`if let`, `guard let`, `??`) in a helper."""
  fn_name = f"guard_helper_{idx}"
  out_var = f"res_opt_{idx}"
  a_lit = "none" if rng.random() < 0.35 else str(rng.randint(1, 20))
  b_lit = "none" if rng.random() < 0.35 else str(rng.randint(1, 20))
  thresh = rng.randint(2, 12)
  fallback = rng.randint(5, 30)
  helper = (
    f"func {fn_name}(opt_a: int?, opt_b: int?): int {{\n"
    f"  let base = opt_b ?? {fallback};\n"
    f"  guard let a ?= opt_a; a > {thresh} else {{\n"
    f"    return base + {thresh};\n"
    f"  }}\n"
    f"  if let b ?= opt_b {{\n"
    f"    return a * 2 + b;\n"
    f"  }}\n"
    f"  return a + base;\n"
    f"}}"
  )
  call_stmt = f"  let {out_var} = {fn_name}({a_lit}, {b_lit});"
  return helper + "\n__BODY__\n" + call_stmt, out_var


def _gen_raii_block(rng: random.Random, idx: int) -> tuple[str, str]:
  """Emits RAII `Token` locals with conditional moves and loop drops."""
  out_var = f"res_raii_{idx}"
  flag = "true" if rng.random() < 0.5 else "false"
  iters = rng.randint(1, 4)
  w1 = rng.randint(2, 7)
  w2 = rng.randint(2, 7)
  code = (
    f"  var {out_var} = 0;\n"
    f"  {{\n"
    f"    var t_main = Token {{ id = {idx + 1}, weight = {w1} }};\n"
    f"    if {flag} {{\n"
    f"      {out_var} = {out_var} + consume_token(move t_main);\n"
    f"    }} else {{\n"
    f"      t_main = Token {{ id = {idx + 2}, weight = {w2} }};\n"
    f"      {out_var} = {out_var} + t_main.id;\n"
    f"    }}\n"
    f"    for k in range(0, {iters}) {{\n"
    f"      let tmp_t = Token {{ id = k + 1, weight = {w2} }};\n"
    f"      if k == {iters - 1} {{\n"
    f"        {out_var} = {out_var} + tmp_t.weight;\n"
    f"        break;\n"
    f"      }}\n"
    f"    }}\n"
    f"  }}"
  )
  return code, out_var


def _gen_cow_collections_block(rng: random.Random, idx: int) -> tuple[str, str]:
  """Emits CoW array and map copies, isolated mutations, and iteration."""
  arr_a = f"arr_a_{idx}"
  arr_b = f"arr_b_{idx}"
  map_a = f"map_a_{idx}"
  map_b = f"map_b_{idx}"
  out_var = f"res_cow_{idx}"
  v0, v1, v2 = rng.randint(1, 9), rng.randint(1, 9), rng.randint(1, 9)
  extra = rng.randint(10, 25)
  code = (
    f"  var {arr_a} = [{v0}, {v1}, {v2}];\n"
    f"  var {arr_b} = copy {arr_a};\n"
    f"  {arr_b}.push({extra});\n"
    f"  {arr_b}[0] = {extra} + 1;\n"
    f"  var {map_a}: [int: int] = {{1: {v0}, 2: {v1}}};\n"
    f"  var {map_b} = copy {map_a};\n"
    f"  {map_b}[2] = {extra};\n"
    f"  {map_b}[3] = {v2};\n"
    f"  var {out_var} = {arr_a}.size() * 10 + {arr_b}.size();\n"
    f"  for item in {arr_a} {{\n"
    f"    {out_var} = {out_var} + item;\n"
    f"  }}\n"
    f"  for item in {arr_b} {{\n"
    f"    {out_var} = {out_var} + item;\n"
    f"  }}\n"
    f"  {out_var} = {out_var} + ({map_a}.get(2) ?? 0) + ({map_b}.get(2) ?? 0)\n"
    f"    + ({map_a}.get(3) ?? 0) + ({map_b}.get(3) ?? 0);"
  )
  return code, out_var


def _gen_closure_block(rng: random.Random, idx: int) -> tuple[str, str]:
  """Emits value-capturing closures passed to a higher-order function."""
  out_var = f"res_clo_{idx}"
  bias = rng.randint(1, 15)
  factor = rng.randint(2, 6)
  arg = rng.randint(1, 10)
  code = (
    f"  let bias_{idx} = {bias};\n"
    f"  let fac_{idx} = {factor};\n"
    f"  let fn_{idx} = (x: int) -> int {{\n"
    f"    return x * fac_{idx} + bias_{idx};\n"
    f"  }};\n"
    f"  let {out_var} = apply_fn(fn_{idx}, {arg})\n"
    f"    + apply_fn(fn_{idx}, {arg + 2});"
  )
  return code, out_var


def _gen_trait_block(rng: random.Random, idx: int) -> tuple[str, str]:
  """Emits closed-world `Evaluator` trait dispatch across mixed implementors."""
  out_var = f"res_trait_{idx}"
  slope = rng.randint(1, 5)
  bias = rng.randint(-3, 7)
  scale = rng.randint(1, 4)
  x_val = rng.randint(2, 6)
  use_lin = "true" if rng.random() < 0.5 else "false"
  code = (
    f"  let lin_{idx} = LinearEval {{ slope = {slope}, bias = {bias} }};\n"
    f"  let quad_{idx} = QuadEval {{ scale = {scale} }};\n"
    f"  let ev1_{idx}: Evaluator = copy lin_{idx};\n"
    f"  let ev2_{idx}: Evaluator = copy quad_{idx};\n"
    f"  var picked_{idx}: Evaluator = QuadEval {{ scale = 1 }};\n"
    f"  if {use_lin} {{\n"
    f"    picked_{idx} = move lin_{idx};\n"
    f"  }} else {{\n"
    f"    picked_{idx} = move quad_{idx};\n"
    f"  }}\n"
    f"  let {out_var} = eval_trait(ev1_{idx}, {x_val})\n"
    f"    + eval_trait(ev2_{idx}, {x_val})\n"
    f"    + eval_trait(picked_{idx}, {x_val + 1});"
  )
  return code, out_var


def _gen_coroutine_block(rng: random.Random, idx: int) -> tuple[str, str]:
  """Emits stackless coroutine stepping, `is_done`, and `.reset()` replay."""
  co_var = f"co_{idx}"
  out_var = f"res_coro_{idx}"
  limit = rng.randint(2, 5)
  stride = rng.randint(1, 4)
  use_tok = "true" if rng.random() < 0.5 else "false"
  first_steps = rng.randint(1, limit + 1)
  code = (
    f"  var {co_var} = gen_series({limit}, {stride}, {use_tok});\n"
    f"  var {out_var} = 0;\n"
    f"  for s in range(0, {first_steps}) {{\n"
    f"    if let v ?= {co_var}.step() {{\n"
    f"      {out_var} = {out_var} + v;\n"
    f"    }}\n"
    f"  }}\n"
    f"  if {co_var}.is_done() {{\n"
    f"    {out_var} = {out_var} + 7;\n"
    f"  }}\n"
    f"  {co_var}.reset();\n"
    f"  while !{co_var}.is_done() {{\n"
    f"    if let v ?= {co_var}.step() {{\n"
    f"      {out_var} = {out_var} + v;\n"
    f"    }}\n"
    f"  }}"
  )
  return code, out_var


_FEATURE_GENERATORS: tuple[
  tuple[str, Callable[[random.Random, int], tuple[str, str]]], ...
] = (
  ("match", _gen_match_block),
  ("guard_opt", _gen_guard_opt_block),
  ("raii", _gen_raii_block),
  ("cow_collections", _gen_cow_collections_block),
  ("closures", _gen_closure_block),
  ("traits", _gen_trait_block),
  ("coroutines", _gen_coroutine_block),
  *EXTENDED_FEATURE_GENERATORS,
)


def _find_lua_binary() -> str | None:
  """Returns the Lua 5.1/LuaJIT interpreter on PATH, if available."""
  return shutil.which("lua5.1") or shutil.which("lua") or shutil.which("luajit")


def generate_fuzz_case(index: int, seed: int) -> FuzzCase:
  """Generates one deterministic Sapphire program combining random features."""
  rng = random.Random(seed)
  # Always include at least 4 distinct features and rotate guaranteed coverage
  # across every feature family so even small batches hit all subsystems.
  forced = _FEATURE_GENERATORS[index % len(_FEATURE_GENERATORS)]
  others = [g for g in _FEATURE_GENERATORS if g[0] != forced[0]]
  k_extra = rng.randint(3, min(6, len(others)))
  picked = [forced, *rng.sample(others, k_extra)]
  rng.shuffle(picked)

  helpers: list[str] = []
  body_lines: list[str] = ["  drop_acc = 0;"]
  result_vars: list[str] = []
  feature_names: list[str] = []

  for block_idx, (name, gen_fn) in enumerate(picked):
    feature_names.append(name)
    snippet, var_name = gen_fn(rng, block_idx)
    if "\n__BODY__\n" in snippet:
      helper_part, body_part = snippet.split("\n__BODY__\n", 1)
      helpers.append(helper_part)
      body_lines.append(body_part)
    else:
      body_lines.append(snippet)
    result_vars.append(var_name)

  # Fold every block's checksum plus RAII `drop_acc` into one deterministic int.
  body_lines.append("  var checksum = drop_acc;")
  for idx, var_name in enumerate(result_vars):
    weight = (idx % 5) + 1
    body_lines.append(f"  checksum = checksum + {var_name} * {weight};")
  body_lines.append("  return checksum;")

  sections = [_PREAMBLE, EXTENDED_PREAMBLE, *helpers]
  test_fn = (
    f"@test\nfunc test_fuzz_{index}(): int {{\n" + "\n".join(body_lines) + "\n}"
  )
  sections.append(test_fn)
  return FuzzCase(
    index=index,
    seed=seed,
    features=tuple(feature_names),
    source="\n\n".join(sections) + "\n",
  )


def run_python_case(case: FuzzCase) -> int:
  """Transpiles *case* to Python and executes `@test test_fuzz_<index>`."""
  fn_name = f"test_fuzz_{case.index}"
  with tempfile.TemporaryDirectory(prefix="sapphire_fuzz_py_") as tmpdir:
    tmp_path = Path(tmpdir)
    sp_path = tmp_path / "fuzz_case.sp"
    py_path = tmp_path / "fuzz_case.py"
    sp_path.write_text(case.source, encoding="utf-8")
    transpile_file(
      str(sp_path), str(py_path), target="python", test_mode=True, quiet=True
    )
    # Load the transpiled module in an isolated Python process so module-level
    # globals (like `drop_acc`) never leak across parallel fuzz cases.
    runner = (
      "import importlib.util, json, sys; "
      "spec = importlib.util.spec_from_file_location('fuzz_mod', sys.argv[1]); "
      "mod = importlib.util.module_from_spec(spec); "
      "spec.loader.exec_module(mod); "
      "print(json.dumps(getattr(mod, sys.argv[2])()))"
    )
    proc = subprocess.run(
      [sys.executable, "-c", runner, str(py_path), fn_name],
      capture_output=True,
      text=True,
    )
    if proc.returncode != 0:
      raise RuntimeError(
        f"Python execution failed (rc={proc.returncode}): {proc.stderr}"
      )
    val = json.loads(proc.stdout.strip())
    if not isinstance(val, int) or isinstance(val, bool):
      raise RuntimeError(f"Expected int from Python, got {val!r}")
    return val


def run_lua_case(case: FuzzCase, lua_bin: str) -> int:
  """Transpiles *case* to Lua and executes `@test test_fuzz_<index>`."""
  fn_name = f"test_fuzz_{case.index}"
  with tempfile.TemporaryDirectory(prefix="sapphire_fuzz_lua_") as tmpdir:
    tmp_path = Path(tmpdir)
    sp_path = tmp_path / "fuzz_case.sp"
    lua_path = tmp_path / "fuzz_case.lua"
    sp_path.write_text(case.source, encoding="utf-8")
    transpile_file(
      str(sp_path),
      str(lua_path),
      target="lua",
      test_mode=True,
      quiet=True,
      sourcemap=False,
    )
    driver = (
      f"local m = dofile({json.dumps(str(lua_path))})\n"
      f"local fn = (type(m) == 'table' and m[{json.dumps(fn_name)}]) "
      f"or _G[{json.dumps(fn_name)}]\n"
      "print(string.format('%.0f', fn()))\n"
    )
    driver_path = tmp_path / "driver.lua"
    driver_path.write_text(driver, encoding="utf-8")
    proc = subprocess.run(
      [lua_bin, str(driver_path)], capture_output=True, text=True
    )
    if proc.returncode != 0:
      raise RuntimeError(
        f"Lua execution failed (rc={proc.returncode}): {proc.stderr}"
      )
    text = proc.stdout.strip()
    try:
      return int(text)
    except ValueError as exc:
      raise RuntimeError(f"Expected int from Lua, got {text!r}") from exc


def run_fuzz_case(
  case: FuzzCase,
  native_bin: str,
  *,
  opt_levels: tuple[str, ...],
  asan: bool,
  lua_bin: str | None = None,
) -> FuzzResult:
  """Executes *case* on Python, optional Lua, and Native and checks parity."""
  fn_name = f"test_fuzz_{case.index}"
  env_overrides = (
    {"SAPPHIRE_NATIVE_SANITIZERS": "address,undefined"} if asan else None
  )
  try:
    py_val = run_python_case(case)
    lua_val: int | None = None
    if lua_bin is not None:
      lua_val = run_lua_case(case, lua_bin)
      if lua_val != py_val:
        return FuzzResult(
          case=case,
          python_value=py_val,
          native_values={},
          lua_value=lua_val,
          error=(
            f"Mismatch on case {case.index} (seed={case.seed}, lua): "
            f"Python={py_val} vs Lua={lua_val}"
          ),
        )
    mir_json = dumps_mir_json(lower_source(case.source))
    native_vals: dict[str, int] = {}
    for opt in opt_levels:
      results = build_and_run_mir_json(
        native_bin, mir_json, opt_level=opt, env_overrides=env_overrides
      )
      nat_val = results.get(fn_name)
      if not isinstance(nat_val, int) or isinstance(nat_val, bool):
        return FuzzResult(
          case=case,
          python_value=py_val,
          native_values=native_vals,
          lua_value=lua_val,
          error=f"Native -O{opt} missing int result for {fn_name}: {results!r}",
        )
      native_vals[opt] = nat_val
      if nat_val != py_val:
        return FuzzResult(
          case=case,
          python_value=py_val,
          native_values=native_vals,
          lua_value=lua_val,
          error=(
            f"Mismatch on case {case.index} (seed={case.seed}, -O{opt}): "
            f"Python={py_val} vs Native={nat_val}"
          ),
        )
    return FuzzResult(
      case=case,
      python_value=py_val,
      native_values=native_vals,
      lua_value=lua_val,
    )
  except Exception as exc:
    return FuzzResult(
      case=case,
      python_value=None,
      native_values={},
      error=f"Case {case.index} (seed={case.seed}) error: {exc}",
    )


def run_fuzz_batch(
  *,
  cases: int,
  seed: int,
  opt_levels: tuple[str, ...],
  asan: bool,
  jobs: int,
  native_bin: str | None = None,
  check_lua: bool = True,
) -> list[FuzzResult]:
  """Runs *cases* deterministic differential-fuzz cases in parallel."""
  resolved_bin = native_bin or resolve_native_binary(repo_root=_REPO_ROOT)
  lua_bin = _find_lua_binary() if check_lua else None
  fuzz_cases = [generate_fuzz_case(i, seed + i * 7919) for i in range(cases)]
  workers = max(1, min(jobs, len(fuzz_cases)))
  if workers == 1:
    return [
      run_fuzz_case(
        c, resolved_bin, opt_levels=opt_levels, asan=asan, lua_bin=lua_bin
      )
      for c in fuzz_cases
    ]
  with ThreadPoolExecutor(max_workers=workers) as pool:
    futs: list[Future[FuzzResult]] = [
      pool.submit(
        run_fuzz_case,
        c,
        resolved_bin,
        opt_levels=opt_levels,
        asan=asan,
        lua_bin=lua_bin,
      )
      for c in fuzz_cases
    ]
    return [f.result() for f in futs]


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
  parser = argparse.ArgumentParser(
    description="Grammar-guided Python vs. Lua vs. Native differential fuzzer."
  )
  parser.add_argument(
    "--cases", type=int, default=50, help="Number of fuzz cases to execute."
  )
  parser.add_argument(
    "--seed", type=int, default=2026, help="Base PRNG seed for reproducibility."
  )
  parser.add_argument(
    "--opt",
    choices=("0", "2", "3", "both", "all"),
    default="2",
    help="Native optimization level(s) to verify ('both'=0,2; 'all'=0,2,3).",
  )
  parser.add_argument(
    "--asan",
    action="store_true",
    help="Enable AddressSanitizer + UBSan on native binaries.",
  )
  parser.add_argument(
    "--no-lua",
    action="store_true",
    help="Skip Lua 5.1 differential verification.",
  )
  parser.add_argument(
    "--jobs",
    type=int,
    default=None,
    help="Parallel worker count (defaults to resolve_native_jobs()).",
  )
  return parser.parse_args(argv)


def _expand_opt_levels(opt: str) -> tuple[str, ...]:
  """Expands CLI `--opt` value into concrete Clang optimization levels."""
  if opt == "both":
    return ("0", "2")
  if opt == "all":
    return ("0", "2", "3")
  return (opt,)


def main(argv: list[str] | None = None) -> int:
  """CLI entry point for `testing/e2e/fuzz_diff.py`."""
  args = _parse_args(argv)
  opt_levels = _expand_opt_levels(args.opt)
  jobs = resolve_native_jobs(args.jobs)
  results = run_fuzz_batch(
    cases=args.cases,
    seed=args.seed,
    opt_levels=opt_levels,
    asan=args.asan,
    jobs=jobs,
    check_lua=not args.no_lua,
  )
  failures = [r for r in results if r.error is not None]
  if failures:
    for fail in failures:
      print(f"FAIL: {fail.error}", file=sys.stderr)
      print(f"Features: {', '.join(fail.case.features)}", file=sys.stderr)
      print("--- Failing Sapphire Source ---", file=sys.stderr)
      print(fail.case.source, file=sys.stderr)
    print(
      f"Differential fuzzer FAILED: "
      f"{len(failures)}/{len(results)} cases failed.",
      file=sys.stderr,
    )
    return 1
  asan_tag = " + ASan/UBSan" if args.asan else ""
  lua_tag = " + Lua" if not args.no_lua and _find_lua_binary() else ""
  opts_tag = ",".join(f"-O{o}" for o in opt_levels)
  print(
    f"OK: Differential fuzzer passed {len(results)}/{len(results)} cases "
    f"(seed={args.seed}, {opts_tag}{lua_tag}{asan_tag})."
  )
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
