"""Colocated unit tests for Phase 7 executable sample parity harness."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from unittest import mock

from tools.diff_samples import (
  PHASE_7_SAMPLES,
  SampleParitySpec,
  _check_one_sample,
  discover_portable_samples,
  normalize_sample_stdout,
  run_phase_7_parity,
)


class DiffSamplesTest(unittest.TestCase):
  def test_phase_7_samples_cover_all_portable_executables(self) -> None:
    discovered = discover_portable_samples()
    registered = [spec.rel_path for spec in PHASE_7_SAMPLES]
    self.assertEqual(registered, discovered)

  def test_normalize_sample_stdout_handles_elapsed_and_whole_floats(
    self,
  ) -> None:
    raw = "Pos: (10.0, 20.5)\r\nmixed=20.0\r\nElapsed: 0.0123s\r\n"
    expected = "Pos: (10, 20.5)\nmixed=20\nElapsed: <T>s\n"
    self.assertEqual(normalize_sample_stdout(raw), expected)

  def test_check_one_sample_detects_rc_and_stdout_mismatch(self) -> None:
    spec = SampleParitySpec("samples/array_demo.sp", expected_native_rc=0)
    ok_py = subprocess.CompletedProcess([], 0, stdout="hello 1.0\n", stderr="")
    ok_lua = subprocess.CompletedProcess([], 0, stdout="hello 1\n", stderr="")
    bad_nat = subprocess.CompletedProcess([], 0, stdout="goodbye\n", stderr="")
    with (
      mock.patch(
        "tools.diff_samples._run_sapphire_cli", side_effect=[ok_py, ok_lua]
      ),
      mock.patch(
        "tools.diff_samples._compile_and_run_native_sample",
        return_value=(bad_nat, None),
      ),
    ):
      failures = _check_one_sample(
        spec,
        Path("/fake/sapphire-native"),
        repo_root=".",
        opt_levels=("2",),
        asan=False,
        dump_ll=False,
      )
    self.assertEqual(len(failures), 1)
    self.assertIn("python vs native stdout diff", failures[0])

    bad_rc = subprocess.CompletedProcess([], 9, stdout="", stderr="boom")
    with (
      mock.patch(
        "tools.diff_samples._run_sapphire_cli", side_effect=[ok_py, ok_lua]
      ),
      mock.patch(
        "tools.diff_samples._compile_and_run_native_sample",
        return_value=(bad_rc, None),
      ),
    ):
      failures = _check_one_sample(
        spec,
        Path("/fake/sapphire-native"),
        repo_root=".",
        opt_levels=("2",),
        asan=False,
        dump_ll=False,
      )
    self.assertEqual(len(failures), 1)
    self.assertIn("expected native rc=0, got 9", failures[0])

  def test_run_phase_7_parity_dispatches_in_parallel(self) -> None:
    specs = (SampleParitySpec("samples/array_demo.sp"),)
    with (
      mock.patch(
        "tools.diff_compiler.resolve_native_binary",
        return_value="/fake/sapphire-native",
      ),
      mock.patch("tools.diff_samples._check_one_sample", return_value=[]),
    ):
      failures, total = run_phase_7_parity(
        binary_override="/fake/sapphire-native",
        opt_levels=("0", "2"),
        jobs=1,
        samples=specs,
      )
    self.assertEqual(failures, [])
    self.assertEqual(total, 2)


if __name__ == "__main__":
  unittest.main()
