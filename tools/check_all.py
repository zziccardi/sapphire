"""Unified local pre-push verification across Python, Web, and VS Code."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


@dataclass(slots=True)
class CheckStep:
  name: str
  cmd: list[str]
  cwd: str


def _resolve_tool(name: str) -> str:
  """Resolves a CLI tool from PATH or alongside sys.executable."""
  found = shutil.which(name)
  if found:
    return found
  sibling = os.path.join(os.path.dirname(sys.executable), name)
  if os.path.isfile(sibling) and os.access(sibling, os.X_OK):
    return sibling
  return name


def build_steps(
  *,
  full: bool = False,
  skip_web: bool = False,
  skip_vscode: bool = False,
  repo_root: str = _REPO_ROOT,
) -> list[CheckStep]:
  """Builds the ordered list of verification steps."""
  py = sys.executable
  ruff_bin = _resolve_tool("ruff")
  pyright_bin = _resolve_tool("pyright")
  steps: list[CheckStep] = [
    CheckStep(
      "Python lint (ruff)",
      [ruff_bin, "check", "sapphire/", "tools/", "testing/"],
      repo_root,
    ),
    CheckStep("Python typecheck (pyright)", [pyright_bin], repo_root),
    CheckStep(
      "Python unit tests (parallel)",
      [py, "tools/parallel_test.py"],
      repo_root,
    ),
  ]

  if full:
    steps.extend(
      [
        CheckStep(
          "Sapphire native tests (Python)",
          [py, "-m", "sapphire.cli.sapphire", "test", "-j", "0"],
          repo_root,
        ),
        CheckStep(
          "Lua stdlib coverage (includes Sapphire native Lua tests)",
          [py, "tools/lua_coverage.py", "--fail-under=85"],
          repo_root,
        ),
      ]
    )

  npm = shutil.which("npm")
  web_dir = os.path.join(repo_root, "web")
  if (
    not skip_web
    and npm
    and os.path.isdir(os.path.join(web_dir, "node_modules"))
  ):
    steps.append(CheckStep("Web unit tests (vitest)", [npm, "test"], web_dir))
    steps.append(
      CheckStep("Web check & build (astro)", [npm, "run", "build"], web_dir)
    )

  vsc_dir = os.path.join(repo_root, "tools", "vscode-extension")
  if (
    not skip_vscode
    and npm
    and os.path.isdir(os.path.join(vsc_dir, "node_modules"))
  ):
    steps.append(
      CheckStep("VS Code extension build & tests", [npm, "test"], vsc_dir)
    )

  return steps


def run_steps(steps: list[CheckStep]) -> int:
  """Executes *steps* sequentially, returning 0 iff all succeed."""
  total_start = time.monotonic()
  for step in steps:
    print(f"==> {step.name}")
    t0 = time.monotonic()
    proc = subprocess.run(step.cmd, cwd=step.cwd)
    elapsed = time.monotonic() - t0
    if proc.returncode != 0:
      print(
        f"FAIL: {step.name} exited with code {proc.returncode} "
        f"({elapsed:.1f}s)",
        file=sys.stderr,
      )
      return proc.returncode
    print(f"OK: {step.name} ({elapsed:.1f}s)")
  elapsed_total = time.monotonic() - total_start
  print(f"All {len(steps)} checks passed in {elapsed_total:.1f}s.")
  return 0


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
    description="Run unified Python, Web, and VS Code verification checks."
  )
  parser.add_argument(
    "--full",
    action="store_true",
    help=(
      "Also run native Sapphire test suites (Python & Lua) and Lua coverage."
    ),
  )
  parser.add_argument(
    "--skip-web",
    action="store_true",
    help="Skip web/ vitest and astro build checks.",
  )
  parser.add_argument(
    "--skip-vscode",
    action="store_true",
    help="Skip tools/vscode-extension/ compile and test checks.",
  )
  args = parser.parse_args(argv)
  steps = build_steps(
    full=args.full,
    skip_web=args.skip_web,
    skip_vscode=args.skip_vscode,
  )
  return run_steps(steps)


if __name__ == "__main__":
  sys.exit(main())
