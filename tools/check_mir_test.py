"""Colocated unit tests for `tools/check_mir.py`."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import check_mir


class CheckMirTest(unittest.TestCase):
  def test_build_steps_includes_rust_and_forwards_fixture_flags(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      compiler_dir = Path(tmp) / "compiler"
      compiler_dir.mkdir()
      (compiler_dir / "Cargo.toml").write_text(
        "[workspace]\n", encoding="utf-8"
      )

      with patch.object(
        check_mir.shutil, "which", return_value="/usr/bin/cargo"
      ):
        steps = check_mir.build_steps(
          fixture="maps_test.sp",
          func="test_map_lookup",
          opt="both",
          jobs=4,
          asan=True,
          dump_ll=True,
          repo_root=tmp,
        )

      names = [s.name for s in steps]
      self.assertIn("Rust format check (cargo fmt)", names)
      self.assertIn("Rust lint (cargo clippy)", names)
      self.assertIn("Rust native/runtime build (cargo build)", names)
      self.assertIn("Rust workspace tests (cargo test)", names)
      self.assertIn("Differential parity (--fixture maps_test.sp)", names)
      # Fail-fast order: ruff and code_quality_test must precede pyright.
      self.assertLess(
        names.index("Python lint (ruff)"),
        names.index("Code quality guardrails"),
      )
      self.assertLess(
        names.index("Code quality guardrails"),
        names.index("Python typecheck (pyright)"),
      )
      parity_cmd = steps[-1].cmd
      self.assertIn("--fixture", parity_cmd)
      self.assertIn("maps_test.sp", parity_cmd)
      self.assertIn("--func", parity_cmd)
      self.assertIn("test_map_lookup", parity_cmd)
      self.assertIn("--opt", parity_cmd)
      self.assertIn("both", parity_cmd)
      self.assertIn("--jobs", parity_cmd)
      self.assertIn("4", parity_cmd)
      self.assertIn("--asan", parity_cmd)
      self.assertIn("--dump-ll", parity_cmd)

      skipped = check_mir.build_steps(
        phase="e2e", skip_rust=True, skip_pyright=True, repo_root=tmp
      )
      self.assertFalse(any(s.name.startswith("Rust ") for s in skipped))
      self.assertNotIn("Python typecheck (pyright)", [s.name for s in skipped])
      self.assertIn("--phase", skipped[-1].cmd)
      self.assertIn("e2e", skipped[-1].cmd)

  def test_discover_mir_test_modules_scans_repo(self) -> None:
    core = check_mir.discover_mir_test_modules(include_e2e=False)
    self.assertIn("sapphire.mir.schema_test", core)
    self.assertIn("tools.native_runner_test", core)
    self.assertIn("tools.diff_compiler_test", core)
    self.assertIn("tools.check_mir_test", core)
    self.assertNotIn("testing.e2e.native_e2e_test", core)

    with_e2e = check_mir.discover_mir_test_modules(include_e2e=True)
    self.assertIn("testing.e2e.native_e2e_test", with_e2e)
    self.assertIn("testing.e2e.native_msan_test", with_e2e)
    self.assertIn("testing.e2e.native_opt_ir_test", with_e2e)
    self.assertIn("testing.e2e.panic_parity_test", with_e2e)
    self.assertIn("testing.e2e.fuzz_diff_test", with_e2e)
    self.assertIn("testing.perf.bench_transpilers_test", with_e2e)

    scoped = check_mir.discover_mir_test_modules(include_e2e=True, phase="e2e")
    self.assertIn("testing.e2e.native_e2e_test", scoped)
    self.assertIn("testing.e2e.fuzz_diff_test", scoped)

    p7 = check_mir.discover_mir_test_modules(include_e2e=True, phase="7")
    self.assertIn("sapphire.cli.native_target_test", p7)
    self.assertIn("tools.diff_samples_test", p7)
    self.assertIn("sapphire.cli.sapphire_test", p7)
    self.assertIn("testing.e2e.native_e2e_test.NativeRunnerHelpersTest", p7)

  def test_run_steps_stops_on_first_failure(self) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, cwd=None):
      calls.append(cmd)
      return subprocess.CompletedProcess(cmd, 0 if len(calls) == 1 else 3)

    steps = [
      check_mir.MirStep("s1", ["cmd1"], "."),
      check_mir.MirStep("s2", ["cmd2"], "."),
      check_mir.MirStep("s3", ["cmd3"], "."),
    ]
    with patch.object(check_mir.subprocess, "run", side_effect=fake_run):
      rc = check_mir.run_steps(steps)
    self.assertEqual(rc, 3)
    self.assertEqual(len(calls), 2)

  def test_run_parallel_mir_tests_and_diff_coverage_isolated(self) -> None:
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, *, cwd=None, env=None, capture_output=False, text=False):
      seen_cmds.append(list(cmd))
      if env and "COVERAGE_FILE" in env:
        Path(env["COVERAGE_FILE"]).write_text("shard", encoding="utf-8")
      return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch.object(check_mir.subprocess, "run", side_effect=fake_run):
      self.assertEqual(
        check_mir.run_parallel_mir_tests(["m1", "m2"], jobs=2), 0
      )
      rc = check_mir.run_parallel_diff_coverage(
        ["m1", "m2"], base_ref="origin/main", jobs=2
      )
    self.assertEqual(rc, 0)
    self.assertTrue(any("combine" in cmd for cmd in seen_cmds))
    diff_cmds = [cmd for cmd in seen_cmds if "tools/diff_coverage.py" in cmd]
    self.assertEqual(len(diff_cmds), 1)
    self.assertIn("--coverage-file", diff_cmds[0])
    cov_idx = diff_cmds[0].index("--coverage-file") + 1
    # Temp coverage directory is cleaned up once run_parallel_diff_coverage exits.
    self.assertFalse(os.path.exists(diff_cmds[0][cov_idx]))

  def test_main_routes_coverage_diff_and_normal_modes(self) -> None:
    steps = [check_mir.MirStep("ok", ["true"], ".")]
    with (
      patch.object(check_mir, "build_steps", return_value=steps) as mock_build,
      patch.object(check_mir, "run_steps", return_value=0),
      patch.object(
        check_mir, "discover_mir_test_modules", return_value=["m1"]
      ) as mock_discover,
      patch.object(
        check_mir, "run_parallel_mir_tests", return_value=0
      ) as mock_par,
      patch.object(
        check_mir, "run_parallel_diff_coverage", return_value=0
      ) as mock_cov,
    ):
      self.assertEqual(
        check_mir.main(["--phase", "e2e", "--skip-pyright"]), 0
      )
      self.assertTrue(mock_build.call_args.kwargs["skip_pyright"])
      mock_discover.assert_called_with(include_e2e=False)
      mock_par.assert_called_once()
      mock_cov.assert_not_called()

      self.assertEqual(
        check_mir.main(
          ["--phase", "e2e", "--coverage-diff", "--base", "main"]
        ),
        0,
      )
      mock_discover.assert_called_with(include_e2e=True, phase="e2e")
      mock_cov.assert_called_once_with(["m1"], base_ref="main", jobs=None)

      self.assertEqual(
        check_mir.main(
          [
            "--phase",
            "e2e",
            "--coverage-diff",
            "--full-e2e-coverage",
            "--base",
            "main",
          ]
        ),
        0,
      )
      mock_discover.assert_called_with(include_e2e=True, phase=None)

    with (
      patch.object(check_mir, "build_steps", return_value=steps),
      patch.object(check_mir, "run_steps", return_value=2),
    ):
      self.assertEqual(check_mir.main(["--phase", "e2e"]), 2)

  def test_arg_parser_format_help_escapes_percent(self) -> None:
    help_text = " ".join(check_mir._build_arg_parser().format_help().split())
    self.assertIn("--coverage-diff", help_text)
    self.assertIn(">=95% diff coverage.", help_text)
    self.assertIn("--skip-pyright", help_text)
    self.assertIn("--full-e2e-coverage", help_text)

  def test_tool_resolution_and_error_paths(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      fake_py = Path(tmp) / "python"
      fake_ruff = Path(tmp) / "ruff"
      fake_ruff.write_text("#!/bin/sh\n", encoding="utf-8")
      fake_ruff.chmod(0o755)
      with (
        patch.object(check_mir.shutil, "which", return_value=None),
        patch.object(check_mir.sys, "executable", str(fake_py)),
      ):
        self.assertEqual(check_mir._resolve_tool("ruff"), str(fake_ruff))
        self.assertEqual(check_mir._resolve_tool("missing"), "missing")
        self.assertEqual(check_mir._build_rust_steps(tmp), [])

    self.assertEqual(check_mir.run_parallel_mir_tests([]), 0)
    self.assertEqual(check_mir.run_parallel_diff_coverage([]), 0)
    self.assertGreaterEqual(check_mir._resolve_workers(None, 2), 1)

    with patch.object(
      check_mir.subprocess,
      "run",
      return_value=subprocess.CompletedProcess(["ok"], 0),
    ):
      self.assertEqual(
        check_mir.run_steps([check_mir.MirStep("ok", ["ok"], ".")]), 0
      )

    with patch.object(
      check_mir.subprocess,
      "run",
      return_value=subprocess.CompletedProcess(["bad"], 1, "", "err"),
    ):
      self.assertEqual(check_mir.run_parallel_mir_tests(["m1"], jobs=1), 1)
      self.assertEqual(check_mir.run_parallel_diff_coverage(["m1"], jobs=1), 1)

    # Shard succeeds -> coverage combine fails -> returns combine exit code.
    def fake_combine_fail(
      cmd, *, cwd=None, env=None, capture_output=False, text=False
    ):
      if "combine" in cmd:
        return subprocess.CompletedProcess(cmd, 2, "", "combine err")
      if env and "COVERAGE_FILE" in env:
        Path(env["COVERAGE_FILE"]).write_text("shard", encoding="utf-8")
      return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch.object(
      check_mir.subprocess, "run", side_effect=fake_combine_fail
    ):
      self.assertEqual(check_mir.run_parallel_diff_coverage(["m1"], jobs=1), 2)

    # Shard + combine succeed -> diff_coverage fails -> returns exit code 1.
    def fake_diff_fail(
      cmd, *, cwd=None, env=None, capture_output=False, text=False
    ):
      if "tools/diff_coverage.py" in cmd:
        return subprocess.CompletedProcess(cmd, 1, "", "")
      if env and "COVERAGE_FILE" in env:
        Path(env["COVERAGE_FILE"]).write_text("shard", encoding="utf-8")
      return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch.object(check_mir.subprocess, "run", side_effect=fake_diff_fail):
      self.assertEqual(check_mir.run_parallel_diff_coverage(["m1"], jobs=1), 1)


if __name__ == "__main__":
  unittest.main()
