"""Unified local pre-push verification across Python, Web, and VS Code."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)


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
  sibling = Path(sys.executable).parent / name
  if sibling.is_file() and os.access(sibling, os.X_OK):
    return str(sibling)
  return name


def _build_rust_steps(root_path: Path, repo_root: str) -> list[CheckStep]:
  """Returns Rust format, Clippy, and workspace test steps when available."""
  cargo = shutil.which("cargo")
  cargo_manifest = root_path / "compiler" / "Cargo.toml"
  if not cargo or not cargo_manifest.is_file():
    return []
  manifest_arg = str(cargo_manifest)
  return [
    CheckStep(
      "Rust format check (cargo fmt)",
      [cargo, "fmt", "--manifest-path", manifest_arg, "--check"],
      repo_root,
    ),
    CheckStep(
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
    CheckStep(
      "Rust native toolchain (sapphire-runtime + sapphire-native)",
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
    CheckStep(
      "Rust unit tests (cargo test)",
      [cargo, "test", "--manifest-path", manifest_arg, "--workspace"],
      repo_root,
    ),
  ]


def build_steps(
  *,
  full: bool = False,
  skip_web: bool = False,
  skip_vscode: bool = False,
  skip_rust: bool = False,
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
          [py, "tools/lua_coverage.py", "--fail-under=95"],
          repo_root,
        ),
      ]
    )

  root_path = Path(repo_root)
  if not skip_rust:
    steps.extend(_build_rust_steps(root_path, repo_root))

  npm = shutil.which("npm")
  web_dir = root_path / "web"
  if not skip_web and npm and (web_dir / "node_modules").is_dir():
    steps.append(
      CheckStep("Web unit tests (vitest)", [npm, "test"], str(web_dir))
    )
    steps.append(
      CheckStep(
        "Web check & build (astro)", [npm, "run", "build"], str(web_dir)
      )
    )

  vsc_dir = root_path / "tools" / "vscode-extension"
  if not skip_vscode and npm and (vsc_dir / "node_modules").is_dir():
    steps.append(
      CheckStep("VS Code extension build & tests", [npm, "test"], str(vsc_dir))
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
    description="Run unified Python, Rust, Web, and VS Code checks."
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
  parser.add_argument(
    "--skip-rust",
    action="store_true",
    help="Skip compiler/ cargo fmt, clippy, and workspace tests.",
  )
  args = parser.parse_args(argv)
  steps = build_steps(
    full=args.full,
    skip_web=args.skip_web,
    skip_vscode=args.skip_vscode,
    skip_rust=args.skip_rust,
  )
  return run_steps(steps)


if __name__ == "__main__":
  sys.exit(main())
