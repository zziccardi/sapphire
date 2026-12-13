"""Zero-dependency parallel unittest runner for Sapphire (`pipenv run test-fast`).

Discovers `*_test.py` modules under `sapphire/`, `testing/`, and `tools/`
(including `tools/vscode-extension/scripts/`) and executes each test module in
an isolated worker process via `concurrent.futures.ProcessPoolExecutor`.

Supports optional parallel coverage collection via `--coverage` using
`coverage run --parallel-mode`, followed by `coverage combine` and
`coverage report -m`.
"""

import argparse
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_SEARCH_ROOTS = ("sapphire", "testing", "tools")

# Known long-running integration/matrix test modules scheduled first (LPT) so
# fast unit tests backfill remaining worker cores without creating a long tail.
_HEAVY_TEST_MODULES = (
  "sapphire/code_gen/samples_compilation_test.py",
  "sapphire/lsp/semantic_tokens_test.py",
  "sapphire/lsp/lsp_fuzz_test.py",
  "sapphire/code_gen/lua_transpiler_test.py",
  "sapphire/code_gen/python_transpiler_test.py",
  "sapphire/code_gen/transpiler_parity_test.py",
  "sapphire/code_gen/differential_parity_test.py",
  "sapphire/lsp/server_test.py",
  "sapphire/cli/sapphire_test.py",
  "sapphire/cli/test_runner_test.py",
  "sapphire/semantics/type_checker_ownership_test.py",
  "sapphire/semantics/soundness_matrix_test.py",
  "sapphire/semantics/stdlib_test.py",
)
_HEAVY_RANK = {path: idx for idx, path in enumerate(_HEAVY_TEST_MODULES)}


def _discover_test_files() -> list[str]:
  files: list[str] = []
  for rel_root in _SEARCH_ROOTS:
    abs_root = os.path.join(_REPO_ROOT, rel_root)
    if not os.path.isdir(abs_root):
      continue
    for root, dirs, names in os.walk(abs_root):
      dirs[:] = [
        d for d in dirs if d not in ("__pycache__", "gen", "node_modules")
      ]
      for name in sorted(names):
        if name.endswith("_test.py"):
          full_path = os.path.abspath(os.path.join(root, name))
          if full_path == os.path.abspath(__file__):
            continue
          files.append(os.path.relpath(full_path, _REPO_ROOT))
  files.sort()
  return files


def _order_test_files(files: list[str]) -> list[str]:
  """Orders test files with known heavy modules first for better core packing."""
  fallback_rank = len(_HEAVY_RANK)
  return sorted(
    files,
    key=lambda path: (
      _HEAVY_RANK.get(path.replace(os.sep, "/"), fallback_rank),
      path,
    ),
  )


def _run_test_file(
  rel_path: str, cov_data_file: str | None = None
) -> tuple[str, int, str, float]:
  t0 = time.monotonic()
  env = os.environ.copy()
  env["PYTHONPATH"] = _REPO_ROOT + (
    os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
  )
  if cov_data_file is not None:
    env["COVERAGE_FILE"] = cov_data_file
    cmd = [
      sys.executable,
      "-m",
      "coverage",
      "run",
      "--parallel-mode",
      "-m",
      "unittest",
      rel_path,
    ]
  else:
    cmd = [sys.executable, "-m", "unittest", rel_path]
  proc = subprocess.run(
    cmd,
    cwd=_REPO_ROOT,
    env=env,
    capture_output=True,
    text=True,
  )
  elapsed = time.monotonic() - t0
  output = (proc.stdout + proc.stderr).strip()
  return rel_path, proc.returncode, output, elapsed


def _finalize_coverage(
  cov_dir: str,
  fail_under: float = 0.0,
  generate_html: bool = False,
) -> int:
  """Combines parallel coverage shards and emits the summary report."""
  root_cov = os.path.join(_REPO_ROOT, ".coverage")
  if os.path.exists(root_cov):
    os.remove(root_cov)

  combine = subprocess.run(
    [sys.executable, "-m", "coverage", "combine", cov_dir],
    cwd=_REPO_ROOT,
  )
  if combine.returncode != 0:
    return combine.returncode

  report_cmd = [sys.executable, "-m", "coverage", "report", "-m"]
  if fail_under > 0:
    report_cmd.append(f"--fail-under={fail_under:g}")
  report = subprocess.run(report_cmd, cwd=_REPO_ROOT)
  if report.returncode != 0:
    return report.returncode

  if generate_html:
    html_proc = subprocess.run(
      [sys.executable, "-m", "coverage", "html"],
      cwd=_REPO_ROOT,
    )
    if html_proc.returncode != 0:
      return html_proc.returncode

  return 0


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
    description="Run Sapphire Python unit test modules in parallel."
  )
  parser.add_argument(
    "-j",
    "--jobs",
    type=int,
    default=max(1, min(os.cpu_count() or 2, 8)),
    help="Maximum number of parallel worker processes.",
  )
  parser.add_argument(
    "--coverage",
    action="store_true",
    help="Collect combined statement + branch coverage across worker processes.",
  )
  parser.add_argument(
    "--fail-under",
    type=float,
    default=0.0,
    help="Fail if combined coverage percentage is below this threshold.",
  )
  parser.add_argument(
    "--html",
    action="store_true",
    help="Generate HTML coverage report in htmlcov/ (requires --coverage).",
  )
  args = parser.parse_args(argv)

  test_files = _order_test_files(_discover_test_files())
  t_start = time.monotonic()
  failures: list[tuple[str, str]] = []
  passed_modules = 0

  cov_tmp: tempfile.TemporaryDirectory[str] | None = None
  cov_data_file: str | None = None
  if args.coverage:
    cov_tmp = tempfile.TemporaryDirectory(prefix="sapphire_cov_")
    cov_data_file = os.path.join(cov_tmp.name, ".coverage")

  workers = (os.cpu_count() or 1) if args.jobs <= 0 else args.jobs

  try:
    with ProcessPoolExecutor(max_workers=workers) as pool:
      futures = {
        pool.submit(_run_test_file, tf, cov_data_file): tf for tf in test_files
      }
      for fut in as_completed(futures):
        rel_path, rc, output, elapsed = fut.result()
        if rc == 0:
          passed_modules += 1
          print(f"[ PASS ] {rel_path} ({elapsed:.2f}s)", flush=True)
        else:
          failures.append((rel_path, output))
          print(f"[ FAIL ] {rel_path} ({elapsed:.2f}s)", flush=True)

    total_elapsed = time.monotonic() - t_start
    if failures:
      print("\n" + "=" * 70)
      for rel_path, output in sorted(failures):
        print(f"\n--- FAILURE: {rel_path} ---\n{output}")
      print("=" * 70)
      print(
        f"\nParallel test result: {passed_modules} passed, {len(failures)} "
        f"failed ({len(test_files)} modules in {total_elapsed:.2f}s)"
      )
      return 1

    print(
      f"\nParallel test result: {passed_modules} passed, 0 failed"
      f" ({len(test_files)} modules in {total_elapsed:.2f}s)"
    )

    if args.coverage and cov_tmp is not None:
      return _finalize_coverage(
        cov_tmp.name,
        fail_under=args.fail_under,
        generate_html=args.html,
      )
    return 0
  finally:
    if cov_tmp is not None:
      cov_tmp.cleanup()


if __name__ == "__main__":
  sys.exit(main())
