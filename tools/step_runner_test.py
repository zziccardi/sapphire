"""Colocated unit tests for `tools.step_runner`."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import step_runner


class StepRunnerTest(unittest.TestCase):
  def test_resolve_tool_prefers_path_then_venv_sibling_then_name(self) -> None:
    with patch.object(step_runner.shutil, "which", return_value="/usr/bin/x"):
      self.assertEqual(step_runner.resolve_tool("x"), "/usr/bin/x")

    with tempfile.TemporaryDirectory() as tmp:
      fake_py = Path(tmp) / "python"
      fake_ruff = Path(tmp) / "ruff"
      fake_ruff.write_text("#!/bin/sh\n", encoding="utf-8")
      fake_ruff.chmod(0o755)
      with (
        patch.object(step_runner.shutil, "which", return_value=None),
        patch.object(step_runner.sys, "executable", str(fake_py)),
      ):
        self.assertEqual(step_runner.resolve_tool("ruff"), str(fake_ruff))
        self.assertEqual(step_runner.resolve_tool("missing"), "missing")

  def test_build_rust_workspace_steps_detects_manifest_and_cargo(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      with patch.object(step_runner.shutil, "which", return_value="/usr/bin/c"):
        self.assertEqual(step_runner.build_rust_workspace_steps(tmp), [])

      compiler_dir = Path(tmp) / "compiler"
      compiler_dir.mkdir()
      (compiler_dir / "Cargo.toml").write_text("[workspace]\n", encoding="utf-8")

      with patch.object(step_runner.shutil, "which", return_value=None):
        self.assertEqual(step_runner.build_rust_workspace_steps(tmp), [])

      with patch.object(step_runner.shutil, "which", return_value="/usr/bin/c"):
        steps = step_runner.build_rust_workspace_steps(tmp)
      names = [s.name for s in steps]
      self.assertEqual(
        names,
        [
          "Rust format check (cargo fmt)",
          "Rust lint (cargo clippy)",
          "Rust native toolchain (sapphire-runtime + sapphire-native)",
          "Rust workspace tests (cargo test)",
        ],
      )

  def test_run_steps_executes_all_or_stops_on_first_failure(self) -> None:
    calls: list[list[str]] = []

    def fake_run_fail(cmd, cwd=None):
      calls.append(cmd)
      return subprocess.CompletedProcess(cmd, 0 if len(calls) == 1 else 2)

    steps = [
      step_runner.VerificationStep("s1", ["c1"], "."),
      step_runner.VerificationStep("s2", ["c2"], "."),
      step_runner.VerificationStep("s3", ["c3"], "."),
    ]
    with patch.object(step_runner.subprocess, "run", side_effect=fake_run_fail):
      self.assertEqual(step_runner.run_steps(steps), 2)
    self.assertEqual(len(calls), 2)

    with patch.object(
      step_runner.subprocess,
      "run",
      return_value=subprocess.CompletedProcess(["ok"], 0),
    ):
      self.assertEqual(
        step_runner.run_steps(steps[:1], summary_label="MIR checks"), 0
      )


if __name__ == "__main__":
  unittest.main()
