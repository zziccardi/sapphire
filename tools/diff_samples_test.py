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

  def test_compile_and_run_and_cli_error_branches(self) -> None:
    from tools.diff_compiler import run_phase_7_parity as dc_phase_7
    from tools.diff_samples import (
      _compile_and_run_native_sample,
      _run_sapphire_cli,
    )

    spec = SampleParitySpec("samples/array_demo.sp")

    # 1. `_run_sapphire_cli` passes `-t lua` only for non-python targets.
    ok_proc = subprocess.CompletedProcess([], 0, stdout="ok\n", stderr="")
    with mock.patch(
      "tools.diff_samples.subprocess.run", return_value=ok_proc
    ) as m:
      _run_sapphire_cli("samples/array_demo.sp", "python", repo_root=".")
      _run_sapphire_cli("samples/array_demo.sp", "lua", repo_root=".")
    self.assertNotIn("-t", m.call_args_list[0].args[0])
    self.assertIn("lua", m.call_args_list[1].args[0])

    # 2. `_compile_and_run_native_sample` handles lowering errors, build errors
    # (with `--dump-ll` preview), and clean ASan runs.
    with mock.patch(
      "tools.diff_samples.lower_file", side_effect=RuntimeError("bad")
    ):
      run_res, err = _compile_and_run_native_sample(
        spec,
        Path("/fake/bin"),
        repo_root=".",
        opt_level="2",
        asan=True,
        dump_ll=False,
      )
    self.assertIsNone(run_res)
    self.assertIn("MIR lowering failed", err or "")

    def fake_build_fail(
      cmd: list[str], **_kw: object
    ) -> subprocess.CompletedProcess[str]:
      if "--emit-ll" in cmd:
        Path(cmd[cmd.index("--emit-ll") + 1]).write_text(
          "; fake ir", encoding="utf-8"
        )
      return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="clang err")

    with (
      mock.patch(
        "tools.diff_samples.lower_file", return_value=mock.MagicMock()
      ),
      mock.patch("tools.diff_samples.dumps_mir_json", return_value="{}"),
      mock.patch(
        "tools.diff_samples.subprocess.run", side_effect=fake_build_fail
      ),
    ):
      run_res, err = _compile_and_run_native_sample(
        spec,
        Path("/fake/bin"),
        repo_root=".",
        opt_level="2",
        asan=True,
        dump_ll=True,
      )
    self.assertIsNone(run_res)
    self.assertIn("fake ir", err or "")

    with (
      mock.patch(
        "tools.diff_samples.lower_file", return_value=mock.MagicMock()
      ),
      mock.patch("tools.diff_samples.dumps_mir_json", return_value="{}"),
      mock.patch(
        "tools.diff_samples.subprocess.run",
        side_effect=[ok_proc, ok_proc],
      ),
    ):
      run_res, err = _compile_and_run_native_sample(
        spec,
        Path("/fake/bin"),
        repo_root=".",
        opt_level="2",
        asan=False,
        dump_ll=False,
      )
    self.assertIsNone(err)
    self.assertIsNotNone(run_res)

    # 3. `_check_one_sample` reports python fail, lua fail, lua diff, build err.
    fail_py = subprocess.CompletedProcess([], 1, stdout="", stderr="py err")
    with mock.patch(
      "tools.diff_samples._run_sapphire_cli", return_value=fail_py
    ):
      errs = _check_one_sample(
        spec,
        Path("/b"),
        repo_root=".",
        opt_levels=("2",),
        asan=False,
        dump_ll=False,
      )
    self.assertIn("python run failed", errs[0])

    fail_lua = subprocess.CompletedProcess([], 1, stdout="", stderr="lua err")
    diff_lua = subprocess.CompletedProcess([], 0, stdout="other\n", stderr="")
    with (
      mock.patch(
        "tools.diff_samples._run_sapphire_cli", side_effect=[ok_proc, fail_lua]
      ),
      mock.patch(
        "tools.diff_samples._compile_and_run_native_sample",
        return_value=(None, "build boom"),
      ),
    ):
      errs = _check_one_sample(
        spec,
        Path("/b"),
        repo_root=".",
        opt_levels=("2",),
        asan=False,
        dump_ll=False,
      )
    self.assertEqual(len(errs), 2)

    with (
      mock.patch(
        "tools.diff_samples._run_sapphire_cli", side_effect=[ok_proc, diff_lua]
      ),
      mock.patch(
        "tools.diff_samples._compile_and_run_native_sample",
        return_value=(ok_proc, None),
      ),
    ):
      errs = _check_one_sample(
        spec,
        Path("/b"),
        repo_root=".",
        opt_levels=("2",),
        asan=False,
        dump_ll=False,
      )
    self.assertIn("python vs lua stdout diff", errs[0])

    # 4. `diff_compiler.run_phase_7_parity` forwards to `diff_samples`.
    with mock.patch(
      "tools.diff_samples.run_phase_7_parity", return_value=([], 30)
    ) as fwd:
      res = dc_phase_7(binary_override="/fake/bin")
    self.assertEqual(res, ([], 30))
    fwd.assert_called_once()

    # 5. Exit-0 native run with UBSan/ASan stderr diagnostics fails under asan.
    ubsan_proc = subprocess.CompletedProcess(
      ["native"], 0, "hello\n", "runtime error: signed integer overflow\n"
    )
    with (
      mock.patch("tools.diff_samples._run_sapphire_cli", return_value=ok_proc),
      mock.patch(
        "tools.diff_samples._compile_and_run_native_sample",
        return_value=(ubsan_proc, None),
      ),
    ):
      san_errs = _check_one_sample(
        spec,
        Path("/b"),
        repo_root=".",
        opt_levels=("2",),
        asan=True,
        dump_ll=False,
      )
    self.assertEqual(len(san_errs), 1)
    self.assertIn("sanitizer error", san_errs[0])


if __name__ == "__main__":
  unittest.main()
