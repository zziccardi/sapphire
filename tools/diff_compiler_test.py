"""Colocated unit tests for `tools.diff_compiler`."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout

from sapphire.mir import MirProgram
from tools import diff_compiler


class DiffCompilerPhase0Test(unittest.TestCase):
  def test_phase_0_parity_succeeds_across_all_fixtures(self) -> None:
    failures = diff_compiler.run_phase_0_parity()
    self.assertEqual(failures, [])

  def test_cli_main_returns_zero_on_phase_0(self) -> None:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = diff_compiler.main(["--phase", "0"])
    self.assertEqual(code, 0, msg=err.getvalue())
    self.assertIn("Phase 0 Python <-> Rust MIR parity passed", out.getvalue())

  def test_cli_main_returns_zero_on_phase_1(self) -> None:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = diff_compiler.main(["--phase", "1"])
    self.assertEqual(code, 0, msg=err.getvalue())
    self.assertIn("Phase 1 Python <-> Rust MIR parity passed", out.getvalue())

  def test_cli_main_returns_zero_on_phase_2(self) -> None:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = diff_compiler.main(["--phase", "2"])
    self.assertEqual(code, 0, msg=err.getvalue())
    self.assertIn("Phase 2 Python <-> Rust MIR parity passed", out.getvalue())

  def test_cli_main_returns_zero_on_phase_3(self) -> None:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = diff_compiler.main(["--phase", "3"])
    self.assertEqual(code, 0, msg=err.getvalue())
    self.assertIn("Phase 3 Python <-> Rust MIR parity passed", out.getvalue())

  def test_cli_main_returns_zero_on_phase_4(self) -> None:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = diff_compiler.main(["--phase", "4"])
    self.assertEqual(code, 0, msg=err.getvalue())
    self.assertIn("Phase 4 Python <-> Rust MIR parity passed", out.getvalue())

  def test_invalid_fixture_flagged_when_expected_valid(self) -> None:
    native_bin = diff_compiler.resolve_native_binary()
    bad_as_valid = diff_compiler.ParityFixture(
      name="unexpected_bad",
      program=MirProgram(schema_version="not-semver"),
      expect_valid=True,
    )
    failures = diff_compiler.check_fixture(bad_as_valid, native_bin)
    self.assertTrue(any("Python verifier rejected" in f for f in failures))
    self.assertTrue(any("Rust verifier rejected" in f for f in failures))


if __name__ == "__main__":
  unittest.main()
