"""Shared sequential verification-step runner for Sapphire CLI tooling.

Deduplicates tool resolution, Rust workspace step assembly, and timed
subprocess execution between `tools/check_all.py` and `tools/check_mir.py`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class VerificationStep:
  """Single sequential verification command executed by a check harness."""

  name: str
  cmd: list[str]
  cwd: str


def resolve_tool(name: str) -> str:
  """Resolves a CLI tool from PATH or alongside `sys.executable`."""
  found = shutil.which(name)
  if found:
    return found
  sibling = Path(sys.executable).parent / name
  if sibling.is_file() and os.access(sibling, os.X_OK):
    return str(sibling)
  return name


def build_rust_workspace_steps(repo_root: str) -> list[VerificationStep]:
  """Returns Rust fmt, clippy, native/runtime build, and workspace tests."""
  cargo = shutil.which("cargo")
  manifest = Path(repo_root) / "compiler" / "Cargo.toml"
  if not cargo or not manifest.is_file():
    return []
  manifest_arg = str(manifest)
  return [
    VerificationStep(
      "Rust format check (cargo fmt)",
      [cargo, "fmt", "--manifest-path", manifest_arg, "--check"],
      repo_root,
    ),
    VerificationStep(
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
    VerificationStep(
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
    VerificationStep(
      "Rust workspace tests (cargo test)",
      [cargo, "test", "--manifest-path", manifest_arg, "--workspace"],
      repo_root,
    ),
  ]


def run_steps(
  steps: Sequence[VerificationStep], *, summary_label: str = "checks"
) -> int:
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
  print(f"All {len(steps)} {summary_label} passed in {total_elapsed:.1f}s.")
  return 0
