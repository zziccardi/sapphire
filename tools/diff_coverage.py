"""PR diff-coverage checker for Sapphire Python modules.

Measures line coverage on added or modified executable Python lines relative to
a git base ref using an existing `.coverage` database produced by
`pipenv run coverage-ci`. Keeps PR-level coverage strict (default >=95%)
without forcing contrived mocks for legacy defensive branches.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
_TRACKED_ROOTS = ("sapphire/", "tools/", "testing/")
_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


@dataclass(slots=True)
class FileDiffCoverage:
  """Diff-coverage summary for a single tracked Python source file."""

  rel_path: str
  changed_exec_lines: list[int]
  missed_exec_lines: list[int]

  @property
  def total(self) -> int:
    return len(self.changed_exec_lines)

  @property
  def covered(self) -> int:
    return self.total - len(self.missed_exec_lines)


def is_tracked_python_file(rel_path: str) -> bool:
  """Returns True if *rel_path* falls inside `.coveragerc`'s measured scope."""
  norm = rel_path.replace("\\", "/")
  if not norm.endswith(".py"):
    return False
  if not norm.startswith(_TRACKED_ROOTS):
    return False
  if norm.startswith("sapphire/parser/gen/"):
    return False
  if norm == "sapphire/code_gen/runtime/python_runtime_body.py":
    return False
  name = Path(norm).name
  if name == "__init__.py" or name.endswith("_test.py"):
    return False
  return not (norm.startswith("sapphire/") and name.startswith("run_"))


def parse_changed_lines(diff_text: str) -> dict[str, set[int]]:
  """Parses `git diff -U0` output into `{rel_path: {1-based changed lines}}`."""
  changed: dict[str, set[int]] = {}
  current_file: str | None = None

  for line in diff_text.splitlines():
    if line.startswith("+++ "):
      target = line[4:].strip()
      if target == "/dev/null":
        current_file = None
      elif target.startswith("b/"):
        current_file = target[2:]
      else:
        current_file = target
      continue
    if current_file is None or not line.startswith("@@ "):
      continue
    match = _HUNK_HEADER_RE.match(line)
    if not match:
      continue
    start = int(match.group(1))
    count = int(match.group(2)) if match.group(2) is not None else 1
    # Pure deletions have count == 0 and introduce no executable lines to cover.
    if count <= 0:
      continue
    changed.setdefault(current_file, set()).update(range(start, start + count))

  return changed


def get_git_diff(base_ref: str, repo_root: Path = _REPO_ROOT) -> str:
  """Returns `git diff -U0 <base_ref>...HEAD` output from *repo_root*."""
  proc = subprocess.run(
    ["git", "diff", "-U0", f"{base_ref}...HEAD"],
    cwd=str(repo_root),
    capture_output=True,
    text=True,
  )
  if proc.returncode != 0:
    msg = proc.stderr.strip() or f"git diff against '{base_ref}' failed"
    raise RuntimeError(msg)
  return proc.stdout


def compute_diff_coverage(
  changed_by_file: dict[str, set[int]],
  cov: Any,
  repo_root: Path = _REPO_ROOT,
) -> list[FileDiffCoverage]:
  """Intersects changed lines with executable coverage statements per file."""
  results: list[FileDiffCoverage] = []
  for rel_path in sorted(changed_by_file):
    if not is_tracked_python_file(rel_path):
      continue
    abs_path = (repo_root / rel_path).resolve()
    if not abs_path.is_file():
      continue
    _, statements, _, missing, _ = cov.analysis2(str(abs_path))
    stmt_set = set(statements)
    miss_set = set(missing)
    changed_exec = sorted(changed_by_file[rel_path] & stmt_set)
    if not changed_exec:
      continue
    missed_exec = sorted(set(changed_exec) & miss_set)
    results.append(FileDiffCoverage(rel_path, changed_exec, missed_exec))
  return results


def _format_line_ranges(lines: list[int]) -> str:
  """Compresses sorted line numbers into compact `a-b, c` range notation."""
  if not lines:
    return ""
  ranges: list[str] = []
  start = prev = lines[0]
  for num in lines[1:]:
    if num == prev + 1:
      prev = num
      continue
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    start = prev = num
  ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
  return ", ".join(ranges)


def run_diff_coverage(
  *,
  base_ref: str = "origin/main",
  fail_under: float = 95.0,
  coverage_file: str | None = None,
  diff_text: str | None = None,
  repo_root: Path = _REPO_ROOT,
) -> int:
  """Evaluates diff coverage and returns 0 when meeting *fail_under*."""
  import coverage

  cov_path = (
    Path(coverage_file)
    if coverage_file is not None
    else repo_root / ".coverage"
  )
  if not cov_path.is_file():
    print(
      f"FAIL: Coverage database not found at '{cov_path}'. "
      "Run `pipenv run coverage-ci` first.",
      file=sys.stderr,
    )
    return 2

  raw_diff = (
    diff_text if diff_text is not None else get_git_diff(base_ref, repo_root)
  )
  changed_by_file = parse_changed_lines(raw_diff)

  cov = coverage.Coverage(data_file=str(cov_path))
  cov.load()
  file_results = compute_diff_coverage(changed_by_file, cov, repo_root)

  total_lines = sum(item.total for item in file_results)
  covered_lines = sum(item.covered for item in file_results)

  if total_lines == 0:
    print("Diff coverage: no executable Python lines changed (skipped).")
    return 0

  print(f"{'File':<55} {'Stmts':>6} {'Miss':>6} {'Cover':>8}  Missing")
  print("-" * 88)
  for item in file_results:
    pct = 100.0 * item.covered / item.total
    miss_str = _format_line_ranges(item.missed_exec_lines)
    print(
      f"{item.rel_path:<55} {item.total:>6} "
      f"{len(item.missed_exec_lines):>6} {pct:>7.2f}%  {miss_str}"
    )
  print("-" * 88)
  total_pct = 100.0 * covered_lines / total_lines
  total_missed = total_lines - covered_lines
  print(
    f"{'TOTAL':<55} {total_lines:>6} {total_missed:>6} {total_pct:>7.2f}%"
  )

  if fail_under > 0 and total_pct < fail_under:
    print(
      f"FAIL: Diff coverage {total_pct:.2f}% < required {fail_under:.1f}%",
      file=sys.stderr,
    )
    return 1
  return 0


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
    description="Verify line coverage on added/modified Python lines in a diff."
  )
  parser.add_argument(
    "--base",
    default="origin/main",
    help="Git base ref to diff against (default: origin/main).",
  )
  parser.add_argument(
    "--fail-under",
    type=float,
    default=95.0,
    help="Minimum required diff coverage percentage (default: 95.0).",
  )
  parser.add_argument(
    "--coverage-file",
    default=None,
    help="Path to `.coverage` database (default: <repo>/.coverage).",
  )
  args = parser.parse_args(argv)
  try:
    return run_diff_coverage(
      base_ref=args.base,
      fail_under=args.fail_under,
      coverage_file=args.coverage_file,
    )
  except RuntimeError as err:
    print(f"FAIL: {err}", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
  sys.exit(main())
