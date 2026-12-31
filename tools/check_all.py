"""Unified local pre-push verification across Python, Rust, Web, and VS Code."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from tools.step_runner import (
  VerificationStep,
  build_rust_workspace_steps,
  resolve_tool,
  run_steps,
)

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)

# Backwards-compatible aliases for existing tests and scripts.
CheckStep = VerificationStep
_resolve_tool = resolve_tool


def _append_js_steps(
  steps: list[VerificationStep],
  *,
  root_path: Path,
  skip_web: bool,
  skip_vscode: bool,
) -> None:
  """Appends Web and VS Code npm steps, printing explicit skip notices."""
  npm = shutil.which("npm")
  web_dir = root_path / "web"
  if not skip_web:
    if npm and (web_dir / "node_modules").is_dir():
      steps.append(
        VerificationStep("Web lint (biome)", [npm, "run", "lint"], str(web_dir))
      )
      steps.append(
        VerificationStep("Web unit tests (vitest)", [npm, "test"], str(web_dir))
      )
      steps.append(
        VerificationStep(
          "Web check & build (astro)", [npm, "run", "build"], str(web_dir)
        )
      )
    else:
      reason = "npm not found" if not npm else "web/node_modules missing"
      print(f"SKIP: Web checks ({reason})", file=sys.stderr)

  vsc_dir = root_path / "tools" / "vscode-extension"
  if not skip_vscode:
    if npm and (vsc_dir / "node_modules").is_dir():
      steps.append(
        VerificationStep(
          "VS Code extension lint (biome)", [npm, "run", "lint"], str(vsc_dir)
        )
      )
      steps.append(
        VerificationStep(
          "VS Code extension build & tests", [npm, "test"], str(vsc_dir)
        )
      )
    else:
      reason = (
        "npm not found"
        if not npm
        else "tools/vscode-extension/node_modules missing"
      )
      print(f"SKIP: VS Code extension checks ({reason})", file=sys.stderr)


def build_steps(
  *,
  full: bool = False,
  skip_web: bool = False,
  skip_vscode: bool = False,
  skip_rust: bool = False,
  repo_root: str = _REPO_ROOT,
) -> list[VerificationStep]:
  """Builds the ordered list of verification steps."""
  py = sys.executable
  ruff_bin = resolve_tool("ruff")
  pyright_bin = resolve_tool("pyright")
  steps: list[VerificationStep] = [
    VerificationStep(
      "Python lint (ruff)",
      [ruff_bin, "check", "sapphire/", "tools/", "testing/"],
      repo_root,
    ),
    VerificationStep("Python typecheck (pyright)", [pyright_bin], repo_root),
    VerificationStep(
      "Python unit tests (parallel)",
      [py, "tools/parallel_test.py"],
      repo_root,
    ),
  ]

  if full:
    steps.extend(
      [
        VerificationStep(
          "Sapphire native tests (Python)",
          [py, "-m", "sapphire.cli.sapphire", "test", "-j", "0"],
          repo_root,
        ),
        VerificationStep(
          "Lua stdlib coverage (includes Sapphire native Lua tests)",
          [py, "tools/lua_coverage.py", "--fail-under=95"],
          repo_root,
        ),
      ]
    )

  root_path = Path(repo_root)
  if not skip_rust:
    rust_steps = build_rust_workspace_steps(repo_root)
    steps.extend(rust_steps)
    if full and rust_steps:
      steps.append(
        VerificationStep(
          "Sapphire native tests (Native LLVM AOT)",
          [
            py,
            "-m",
            "sapphire.cli.sapphire",
            "test",
            "-t",
            "native",
            "-j",
            "0",
          ],
          repo_root,
        )
      )

  _append_js_steps(
    steps, root_path=root_path, skip_web=skip_web, skip_vscode=skip_vscode
  )
  return steps


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
    description="Run unified Python, Rust, Web, and VS Code checks."
  )
  parser.add_argument(
    "--full",
    action="store_true",
    help=(
      "Also run Sapphire test suites (Python, Lua, Native AOT) and Lua "
      "coverage."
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
