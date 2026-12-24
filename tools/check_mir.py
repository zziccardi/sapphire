"""Fast inner-loop verification gate for Sapphire MIR and native compiler work.

Runs focused Rust workspace checks, Python MIR/tooling checks, differential
parity (`--phase` or single `--fixture` with optional `--asan`), and optional
parallel targeted diff coverage (`--coverage-diff`) using an isolated temporary
coverage directory so `.coverage*` files never clutter the repository root.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
_LATEST_PHASE = 7
_MAX_E2E_PHASE = 6


@dataclass(slots=True)
class MirStep:
  """Single sequential verification command executed by `check_mir`."""

  name: str
  cmd: list[str]
  cwd: str


def _resolve_tool(name: str) -> str:
  """Resolves a CLI tool from PATH or alongside `sys.executable`."""
  found = shutil.which(name)
  if found:
    return found
  sibling = Path(sys.executable).parent / name
  if sibling.is_file() and os.access(sibling, os.X_OK):
    return str(sibling)
  return name


def discover_mir_test_modules(
  repo_root: str = _REPO_ROOT,
  *,
  include_e2e: bool = False,
  phase: int | None = None,
) -> list[str]:
  """Discovers focused MIR/tooling Python unittest module or class targets."""
  root = Path(repo_root)
  modules: list[str] = []
  mir_dir = root / "sapphire" / "mir"
  if mir_dir.is_dir():
    modules.extend(
      f"sapphire.mir.{path.stem}" for path in sorted(mir_dir.glob("*_test.py"))
    )
  for extra in (
    "sapphire.cli.native_target_test",
    "sapphire.code_gen.transpiler_registry_test",
    "tools.diff_compiler_test",
    "tools.diff_samples_test",
    "tools.check_mir_test",
  ):
    rel = Path(*extra.split(".")).with_suffix(".py")
    if (root / rel).is_file():
      modules.append(extra)
  if include_e2e:
    native_e2e = root / "testing" / "e2e" / "native_e2e_test.py"
    if native_e2e.is_file():
      # Scope to the requested phase's TestCase so `--coverage-diff` does not
      # re-compile all 6 phases (~361 binaries) inside a single coverage shard.
      if phase is not None and 1 <= phase <= _MAX_E2E_PHASE:
        modules.append(f"testing.e2e.native_e2e_test.NativePhase{phase}E2ETest")
        modules.append("testing.e2e.native_e2e_test.NativeRunnerHelpersTest")
      elif phase == 7:
        modules.append("testing.e2e.native_e2e_test.NativeRunnerHelpersTest")
        for cli_mod in (
          "sapphire.cli.sapphire_test",
          "sapphire.cli.test_runner_test",
        ):
          rel = Path(*cli_mod.split(".")).with_suffix(".py")
          if (root / rel).is_file():
            modules.append(cli_mod)
      else:
        modules.append("testing.e2e.native_e2e_test")
    for extra in (
      "testing.e2e.panic_parity_test",
      "testing.e2e.fuzz_diff_test",
      "testing.perf.bench_transpilers_test",
    ):
      rel = Path(*extra.split(".")).with_suffix(".py")
      if (root / rel).is_file():
        modules.append(extra)
  return modules


def _build_rust_steps(repo_root: str) -> list[MirStep]:
  """Returns Rust fmt, clippy, native/runtime build, and workspace tests."""
  cargo = shutil.which("cargo")
  manifest = Path(repo_root) / "compiler" / "Cargo.toml"
  if not cargo or not manifest.is_file():
    return []
  manifest_arg = str(manifest)
  return [
    MirStep(
      "Rust format check (cargo fmt)",
      [cargo, "fmt", "--manifest-path", manifest_arg, "--check"],
      repo_root,
    ),
    MirStep(
      "Rust lint (cargo clippy)",
      [
        cargo,
        "clippy",
        "--manifest-path",
        manifest_arg,
        "--all-targets",
        "--",
        "-D",
        "warnings",
      ],
      repo_root,
    ),
    MirStep(
      "Rust native/runtime build (cargo build)",
      [
        cargo,
        "build",
        "--manifest-path",
        manifest_arg,
        "-p",
        "sapphire-runtime",
        "-p",
        "sapphire-native",
      ],
      repo_root,
    ),
    MirStep(
      "Rust workspace tests (cargo test)",
      [cargo, "test", "--manifest-path", manifest_arg, "--workspace"],
      repo_root,
    ),
  ]


def _build_parity_step(
  repo_root: str,
  *,
  phase: int,
  fixture: str | None,
  func: str | None,
  opt: str | None,
  jobs: int | None,
  asan: bool,
  dump_ll: bool,
) -> MirStep:
  """Builds the `tools/diff_compiler.py` parity verification step."""
  cmd = [sys.executable, "tools/diff_compiler.py"]
  if fixture:
    cmd.extend(["--fixture", fixture])
    if func:
      cmd.extend(["--func", func])
    label = f"Differential parity (--fixture {fixture})"
  else:
    cmd.extend(["--phase", str(phase)])
    label = f"Differential parity (--phase {phase})"
  if opt:
    cmd.extend(["--opt", opt])
  if jobs is not None:
    cmd.extend(["--jobs", str(jobs)])
  if asan:
    cmd.append("--asan")
  if dump_ll:
    cmd.append("--dump-ll")
  return MirStep(label, cmd, repo_root)


def build_steps(
  *,
  phase: int = _LATEST_PHASE,
  fixture: str | None = None,
  func: str | None = None,
  opt: str | None = None,
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
  skip_rust: bool = False,
  skip_pyright: bool = False,
  repo_root: str = _REPO_ROOT,
) -> list[MirStep]:
  """Builds the ordered MIR/native inner-loop verification steps."""
  steps: list[MirStep] = []
  if not skip_rust:
    steps.extend(_build_rust_steps(repo_root))
  # Run fast Python static/LOC checks before pyright (~35-60s) so formatting
  # or function-length violations fail in seconds rather than after typecheck.
  steps.extend(
    [
      MirStep(
        "Python lint (ruff)",
        [_resolve_tool("ruff"), "check", "sapphire/", "tools/", "testing/"],
        repo_root,
      ),
      MirStep(
        "Code quality guardrails",
        [sys.executable, "-m", "unittest", "tools.code_quality_test"],
        repo_root,
      ),
    ]
  )
  if not skip_pyright:
    steps.append(
      MirStep(
        "Python typecheck (pyright)",
        [_resolve_tool("pyright")],
        repo_root,
      )
    )
  steps.append(
    _build_parity_step(
      repo_root,
      phase=phase,
      fixture=fixture,
      func=func,
      opt=opt,
      jobs=jobs,
      asan=asan,
      dump_ll=dump_ll,
    )
  )
  return steps


def run_steps(steps: list[MirStep]) -> int:
  """Executes *steps* sequentially, stopping on the first non-zero exit."""
  total_start = time.monotonic()
  for step in steps:
    print(f"==> {step.name}", flush=True)
    step_start = time.monotonic()
    proc = subprocess.run(step.cmd, cwd=step.cwd)
    elapsed = time.monotonic() - step_start
    if proc.returncode != 0:
      print(
        f"FAIL: {step.name} exited with code {proc.returncode} "
        f"({elapsed:.1f}s)",
        file=sys.stderr,
      )
      return proc.returncode
    print(f"OK: {step.name} ({elapsed:.1f}s)", flush=True)
  total_elapsed = time.monotonic() - total_start
  print(f"All {len(steps)} MIR checks passed in {total_elapsed:.1f}s.")
  return 0


def _resolve_workers(jobs: int | None, count: int) -> int:
  """Returns bounded worker count for parallel Python subprocess tasks."""
  if jobs and jobs > 0:
    return jobs
  return min(os.cpu_count() or 4, count)


def run_parallel_mir_tests(
  modules: list[str],
  *,
  repo_root: str = _REPO_ROOT,
  jobs: int | None = None,
) -> int:
  """Runs focused MIR/tooling unittest modules concurrently."""
  if not modules:
    return 0
  workers = _resolve_workers(jobs, len(modules))
  print(
    f"==> Parallel MIR unit tests ({len(modules)} modules, {workers} workers)",
    flush=True,
  )
  start = time.monotonic()

  def _run_one(mod: str) -> tuple[str, subprocess.CompletedProcess[str]]:
    proc = subprocess.run(
      [sys.executable, "-m", "unittest", mod],
      cwd=repo_root,
      capture_output=True,
      text=True,
    )
    return mod, proc

  with ThreadPoolExecutor(max_workers=workers) as pool:
    results = list(pool.map(_run_one, modules))

  failed = False
  for mod, proc in results:
    if proc.returncode != 0:
      failed = True
      print(f"FAIL: {mod}\n{proc.stdout}\n{proc.stderr}", file=sys.stderr)
  elapsed = time.monotonic() - start
  if failed:
    return 1
  print(f"OK: Parallel MIR unit tests ({elapsed:.1f}s)", flush=True)
  return 0


def _run_coverage_shard(
  tmpdir: Path,
  repo_root: str,
  idx: int,
  mod: str,
) -> tuple[str, Path, subprocess.CompletedProcess[str]]:
  """Runs one unittest module under `coverage run` into an isolated shard."""
  shard_path = tmpdir / f"cov.{idx}"
  env = os.environ.copy()
  env["COVERAGE_FILE"] = str(shard_path)
  proc = subprocess.run(
    [
      sys.executable,
      "-m",
      "coverage",
      "run",
      "--source=sapphire,tools,testing",
      "-m",
      "unittest",
      mod,
    ],
    cwd=repo_root,
    env=env,
    capture_output=True,
    text=True,
  )
  return mod, shard_path, proc


def run_parallel_diff_coverage(
  modules: list[str],
  *,
  base_ref: str = "origin/main",
  fail_under: float = 95.0,
  repo_root: str = _REPO_ROOT,
  jobs: int | None = None,
) -> int:
  """Runs targeted test modules under parallel coverage and checks diff gate."""
  if not modules:
    return 0
  workers = _resolve_workers(jobs, len(modules))
  print(
    f"==> Parallel diff coverage ({len(modules)} modules vs {base_ref})",
    flush=True,
  )
  start = time.monotonic()

  # Isolate shard files inside a TemporaryDirectory so repo root stays clean.
  with tempfile.TemporaryDirectory(prefix="sapphire_mir_cov_") as tmp:
    tmp_path = Path(tmp)
    with ThreadPoolExecutor(max_workers=workers) as pool:
      results = list(
        pool.map(
          lambda item: _run_coverage_shard(tmp_path, repo_root, *item),
          enumerate(modules),
        )
      )

    shard_files: list[str] = []
    for mod, shard_path, proc in results:
      if proc.returncode != 0:
        print(f"FAIL: {mod}\n{proc.stdout}\n{proc.stderr}", file=sys.stderr)
        return proc.returncode
      if shard_path.is_file():
        shard_files.append(str(shard_path))

    combined = tmp_path / "combined.coverage"
    combine_proc = subprocess.run(
      [
        sys.executable,
        "-m",
        "coverage",
        "combine",
        f"--data-file={combined}",
        *shard_files,
      ],
      cwd=repo_root,
      capture_output=True,
      text=True,
    )
    if combine_proc.returncode != 0:
      print(
        f"FAIL: coverage combine failed:\n"
        f"{combine_proc.stdout}\n{combine_proc.stderr}",
        file=sys.stderr,
      )
      return combine_proc.returncode

    diff_proc = subprocess.run(
      [
        sys.executable,
        "tools/diff_coverage.py",
        "--base",
        base_ref,
        "--fail-under",
        str(fail_under),
        "--coverage-file",
        str(combined),
      ],
      cwd=repo_root,
    )
    elapsed = time.monotonic() - start
    if diff_proc.returncode != 0:
      return diff_proc.returncode
    print(f"OK: Parallel diff coverage ({elapsed:.1f}s)", flush=True)
    return 0


def _build_arg_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
    description="Fast MIR and native compiler inner-loop verification gate."
  )
  parser.add_argument(
    "--phase",
    type=int,
    default=_LATEST_PHASE,
    choices=list(range(_LATEST_PHASE + 1)),
    help=f"Differential parity phase to run (default: {_LATEST_PHASE}).",
  )
  parser.add_argument(
    "--fixture",
    default=None,
    help="Run one E2E `.sp` fixture instead of the full phase.",
  )
  parser.add_argument(
    "--func",
    default=None,
    help="Filter a single `@test` function when using `--fixture`.",
  )
  parser.add_argument(
    "--opt",
    choices=["0", "2", "both"],
    default=None,
    help="Optimization level(s) forwarded to `diff_compiler.py`.",
  )
  parser.add_argument(
    "-j",
    "--jobs",
    type=int,
    default=None,
    help="Parallel worker count for tests, builds, and diff coverage.",
  )
  parser.add_argument(
    "--asan",
    action="store_true",
    help="Enable ASan + LSan + UBSan during differential parity checks.",
  )
  parser.add_argument(
    "--dump-ll",
    action="store_true",
    help="Include emitted LLVM IR in parity failure diagnostics.",
  )
  parser.add_argument(
    "--skip-rust",
    action="store_true",
    help="Skip Rust fmt/clippy/build/test steps.",
  )
  parser.add_argument(
    "--skip-pyright",
    action="store_true",
    help="Skip pyright for rapid inner-loop retries (run full check pre-PR).",
  )
  parser.add_argument(
    "--coverage-diff",
    action="store_true",
    help="Run targeted parallel coverage and enforce >=95%% diff coverage.",
  )
  parser.add_argument(
    "--full-e2e-coverage",
    action="store_true",
    help="Run all native_e2e_test phases during `--coverage-diff`.",
  )
  parser.add_argument(
    "--base",
    default="origin/main",
    help="Git base ref for `--coverage-diff` (default: origin/main).",
  )
  return parser


def main(argv: list[str] | None = None) -> int:
  args = _build_arg_parser().parse_args(argv)
  steps = build_steps(
    phase=args.phase,
    fixture=args.fixture,
    func=args.func,
    opt=args.opt,
    jobs=args.jobs,
    asan=args.asan,
    dump_ll=args.dump_ll,
    skip_rust=args.skip_rust,
    skip_pyright=args.skip_pyright,
  )
  rc = run_steps(steps)
  if rc != 0:
    return rc
  if args.coverage_diff:
    cov_phase = None if args.full_e2e_coverage else args.phase
    modules = discover_mir_test_modules(include_e2e=True, phase=cov_phase)
    return run_parallel_diff_coverage(
      modules, base_ref=args.base, jobs=args.jobs
    )
  modules = discover_mir_test_modules(include_e2e=False)
  return run_parallel_mir_tests(modules, jobs=args.jobs)


if __name__ == "__main__":  # pragma: no cover
  raise SystemExit(main())
