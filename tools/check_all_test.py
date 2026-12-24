"""Unit tests for tools/check_all.py."""

import os
import tempfile
import unittest
from unittest.mock import patch

from tools import check_all


class CheckAllTest(unittest.TestCase):
  def test_build_steps_defaults_and_skips(self):
    with tempfile.TemporaryDirectory() as tmp:
      os.makedirs(os.path.join(tmp, "web", "node_modules"))
      os.makedirs(
        os.path.join(tmp, "tools", "vscode-extension", "node_modules")
      )
      with patch.object(check_all.shutil, "which", return_value="/usr/bin/npm"):
        steps = check_all.build_steps(repo_root=tmp)
        names = [s.name for s in steps]
        self.assertIn("Python lint (ruff)", names)
        ruff_step = next(s for s in steps if s.name == "Python lint (ruff)")
        self.assertEqual(
          ruff_step.cmd[1:], ["check", "sapphire/", "tools/", "testing/"]
        )
        self.assertIn("Python typecheck (pyright)", names)
        self.assertIn("Web unit tests (vitest)", names)
        self.assertIn("Web check & build (astro)", names)
        self.assertIn("VS Code extension build & tests", names)

        skipped = check_all.build_steps(
          skip_web=True, skip_vscode=True, repo_root=tmp
        )
        skipped_names = [s.name for s in skipped]
        self.assertNotIn("Web unit tests (vitest)", skipped_names)
        self.assertNotIn("VS Code extension build & tests", skipped_names)

        full_steps = check_all.build_steps(
          full=True, skip_web=True, skip_vscode=True, repo_root=tmp
        )
        full_names = [s.name for s in full_steps]
        self.assertIn(
          "Lua stdlib coverage (includes Sapphire native Lua tests)",
          full_names,
        )
        lua_step = next(
          s
          for s in full_steps
          if s.name
          == "Lua stdlib coverage (includes Sapphire native Lua tests)"
        )
        self.assertIn("--fail-under=95", lua_step.cmd)
        self.assertNotIn("Sapphire native tests (Lua)", full_names)

  def test_resolve_tool_falls_back_to_venv_sibling(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake_py = os.path.join(tmp, "python")
      fake_ruff = os.path.join(tmp, "ruff")
      with open(fake_ruff, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\n")
      os.chmod(fake_ruff, 0o755)
      with (
        patch.object(check_all.shutil, "which", return_value=None),
        patch.object(check_all.sys, "executable", fake_py),
      ):
        self.assertEqual(check_all._resolve_tool("ruff"), fake_ruff)

  def test_run_steps_stops_on_failure(self):
    class FakeProc:
      def __init__(self, rc: int) -> None:
        self.returncode = rc

    calls: list[list[str]] = []

    def fake_run(cmd, cwd=None):
      calls.append(cmd)
      return FakeProc(0 if len(calls) == 1 else 2)

    steps = [
      check_all.CheckStep("step1", ["cmd1"], "."),
      check_all.CheckStep("step2", ["cmd2"], "."),
      check_all.CheckStep("step3", ["cmd3"], "."),
    ]
    with patch.object(check_all.subprocess, "run", side_effect=fake_run):
      rc = check_all.run_steps(steps)
    self.assertEqual(rc, 2)
    self.assertEqual(len(calls), 2)

  def test_resolve_tool_returns_name_when_not_found(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake_py = os.path.join(tmp, "python")
      with (
        patch.object(check_all.shutil, "which", return_value=None),
        patch.object(check_all.sys, "executable", fake_py),
      ):
        self.assertEqual(check_all._resolve_tool("missing_tool"), "missing_tool")

  def test_build_steps_skips_js_when_npm_or_node_modules_missing(self):
    with tempfile.TemporaryDirectory() as tmp:
      with patch.object(check_all.shutil, "which", return_value="/usr/bin/npm"):
        steps = check_all.build_steps(repo_root=tmp)
      names = [s.name for s in steps]
      self.assertNotIn("Web unit tests (vitest)", names)
      self.assertNotIn("VS Code extension build & tests", names)

  def test_build_steps_includes_and_skips_rust_workspace(self):
    with tempfile.TemporaryDirectory() as tmp:
      compiler_dir = os.path.join(tmp, "compiler")
      os.makedirs(compiler_dir)
      with open(
        os.path.join(compiler_dir, "Cargo.toml"), "w", encoding="utf-8"
      ) as fh:
        fh.write("[workspace]\n")

      def fake_which(name: str) -> str | None:
        return "/usr/bin/cargo" if name == "cargo" else None

      with patch.object(check_all.shutil, "which", side_effect=fake_which):
        steps = check_all.build_steps(repo_root=tmp)
        names = [s.name for s in steps]
        self.assertIn("Rust format check (cargo fmt)", names)
        self.assertIn("Rust lint (cargo clippy)", names)
        self.assertIn(
          "Rust native toolchain (sapphire-runtime + sapphire-native)", names
        )
        self.assertIn("Rust unit tests (cargo test)", names)

        skipped = check_all.build_steps(skip_rust=True, repo_root=tmp)
        skipped_names = [s.name for s in skipped]
        self.assertNotIn("Rust format check (cargo fmt)", skipped_names)
        self.assertNotIn("Rust lint (cargo clippy)", skipped_names)
        self.assertNotIn(
          "Rust native toolchain (sapphire-runtime + sapphire-native)",
          skipped_names,
        )
        self.assertNotIn("Rust unit tests (cargo test)", skipped_names)

  def test_run_steps_success_and_main_cli(self):
    class OkProc:
      returncode = 0

    steps = [
      check_all.CheckStep("step1", ["cmd1"], "."),
      check_all.CheckStep("step2", ["cmd2"], "."),
    ]
    with patch.object(check_all.subprocess, "run", return_value=OkProc()):
      self.assertEqual(check_all.run_steps(steps), 0)

    with (
      patch.object(check_all, "build_steps", return_value=steps) as mock_build,
      patch.object(check_all, "run_steps", return_value=0) as mock_run,
    ):
      rc = check_all.main(["--full", "--skip-web", "--skip-vscode", "--skip-rust"])
    self.assertEqual(rc, 0)
    mock_build.assert_called_once_with(
      full=True, skip_web=True, skip_vscode=True, skip_rust=True
    )
    mock_run.assert_called_once_with(steps)


if __name__ == "__main__":
  unittest.main()
