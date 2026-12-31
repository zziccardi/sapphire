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

  def test_cli_main_returns_zero_on_phase_5(self) -> None:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = diff_compiler.main(["--phase", "5"])
    self.assertEqual(code, 0, msg=err.getvalue())
    self.assertIn("Phase 5 Python <-> Rust MIR parity passed", out.getvalue())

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

  def test_cli_single_fixture_with_func_opt_and_asan(self) -> None:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
      code = diff_compiler.main(
        [
          "--fixture",
          "maps_test.sp",
          "--func",
          "test_map_lookup",
          "--opt",
          "both",
          "--asan",
          "-j",
          "2",
        ]
      )
    self.assertEqual(code, 0, msg=err.getvalue())
    self.assertIn("Fixture 'maps_test.sp'", out.getvalue())
    self.assertIn("2 native E2E tests", out.getvalue())

  def test_single_fixture_rejects_missing_file_or_unknown_func(self) -> None:
    err = io.StringIO()
    with redirect_stderr(err):
      code = diff_compiler.main(["--fixture", "does_not_exist_test.sp"])
    self.assertEqual(code, 1)
    self.assertIn("Fixture file not found", err.getvalue())

    err = io.StringIO()
    with redirect_stderr(err):
      code = diff_compiler.main(
        ["--fixture", "maps_test.sp", "--func", "nonexistent_fn"]
      )
    self.assertEqual(code, 1)
    self.assertIn("not found in EXPECTATIONS", err.getvalue())

  def test_parallel_failures_are_deterministic_and_include_dump_ll(
    self,
  ) -> None:
    from unittest.mock import patch

    def fake_build(
      native_bin,
      mir_json,
      *,
      opt_level="2",
      env_overrides=None,
      dump_ll_out=None,
    ):
      if dump_ll_out is not None:
        dump_ll_out.append(f"; ir opt={opt_level}\n")
      if opt_level == "0":
        return {"test_integer_arithmetic": -999}
      raise AssertionError("boom at -O2")

    with (
      patch.object(
        diff_compiler, "resolve_native_binary", return_value="fake-bin"
      ),
      patch.object(
        diff_compiler,
        "build_and_run_mir_json",
        side_effect=fake_build,
      ),
    ):
      failures, total = diff_compiler.run_single_fixture_parity(
        "arithmetic_test.sp",
        func="test_integer_arithmetic",
        opt="both",
        jobs=2,
        dump_ll=True,
      )
    self.assertEqual(total, 1)
    self.assertEqual(len(failures), 2)
    self.assertIn("(-O0)", failures[0])
    self.assertIn("; ir opt=0", failures[0])
    self.assertIn("(-O2): boom at -O2", failures[1])
    self.assertIn("; ir opt=2", failures[1])

  def test_check_fixture_result_and_lowering_error_paths(self) -> None:
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    # Standalone fixture outside EXPECTATIONS returns count of actual outputs.
    failures, total = diff_compiler._check_fixture_result(
      "custom.sp", "2", [], None, {"t1": 1, "t2": 2}
    )
    self.assertEqual(failures, [])
    self.assertEqual(total, 2)

    # Missing expected function reports a clear mismatch.
    miss_failures, miss_total = diff_compiler._check_fixture_result(
      "arithmetic_test.sp", "2", ["test_a"], {"test_a": 1}, {}
    )
    self.assertEqual(miss_total, 1)
    self.assertIn("missing from native output", miss_failures[0])

    # Standalone file that fails lowering returns failure without crashing.
    with tempfile.TemporaryDirectory() as tmp:
      bad_sp = Path(tmp) / "bad_syntax.sp"
      bad_sp.write_text("func broken( {", encoding="utf-8")
      with patch.object(
        diff_compiler, "resolve_native_binary", return_value="fake-bin"
      ):
        err_failures, err_total = diff_compiler.run_single_fixture_parity(
          str(bad_sp), opt="2"
        )
    self.assertEqual(err_total, 0)
    self.assertEqual(len(err_failures), 1)
    self.assertIn("bad_syntax.sp", err_failures[0])

    # Custom fixture outside EXPECTATIONS discovers `@test` functions and runs
    # the live Python oracle (`_run_python_fixture_oracle`).
    with tempfile.TemporaryDirectory() as tmp:
      custom_sp = Path(tmp) / "custom_oracle_test.sp"
      custom_sp.write_text(
        "@test\nfunc test_add(): int { return 2 + 3; }\n",
        encoding="utf-8",
      )
      oracle_res = diff_compiler._run_python_fixture_oracle(
        custom_sp, ["test_add"]
      )
      self.assertEqual(oracle_res, {"test_add": 5})

      with patch.object(
        diff_compiler.subprocess,
        "run",
        return_value=diff_compiler.subprocess.CompletedProcess(
          ["py"], 1, "", "boom"
        ),
      ):
        with self.assertRaises(RuntimeError):
          diff_compiler._run_python_fixture_oracle(custom_sp, ["test_add"])

      prepared, prep_failures = diff_compiler._prepare_e2e_fixtures(
        [(str(custom_sp), None)], Path(tmp)
      )
      self.assertEqual(prep_failures, [])
      self.assertEqual(len(prepared), 1)
      self.assertEqual(prepared[0][1], ["test_add"])
      self.assertEqual(prepared[0][2], {"test_add": 5})

  def test_verify_ir_failure_and_opt_all_expansion(self) -> None:
    from unittest.mock import patch

    self.assertEqual(diff_compiler._expand_opt_levels("both"), ("0", "2"))
    self.assertEqual(diff_compiler._expand_opt_levels("all"), ("0", "2", "3"))
    self.assertEqual(diff_compiler._expand_opt_levels("3"), ("3",))

    fixture = diff_compiler.ParityFixture(
      name="bad_ll",
      program=MirProgram(),
      expect_valid=True,
    )

    def fake_run_native(native_bin: str, command: str, smir_path: str):
      if command == "emit-ll":
        return diff_compiler.subprocess.CompletedProcess(
          [native_bin, command, smir_path],
          0,
          '; sapphire_mir_version = "0.1.0"\n',
          "",
        )
      return diff_compiler.subprocess.CompletedProcess(
        [native_bin, command, smir_path],
        1,
        "",
        "Instruction does not dominate all uses!",
      )

    with patch.object(diff_compiler, "_run_native", side_effect=fake_run_native):
      failures = diff_compiler._check_emit_ll_parity(
        fixture, "fake-bin", "demo.smir.json"
      )
    self.assertEqual(len(failures), 1)
    self.assertIn("verify-ir failed", failures[0])
    self.assertIn("dominate", failures[0])


if __name__ == "__main__":
  unittest.main()
