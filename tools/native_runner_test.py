"""Colocated unit tests for `tools.native_runner`."""

from __future__ import annotations

import os
import subprocess
import unittest
from unittest.mock import patch

from tools import native_runner


class NativeRunnerTest(unittest.TestCase):
  def test_resolve_native_binary_overrides_and_cargo_build(self) -> None:
    self.assertEqual(
      native_runner.resolve_native_binary(binary_override="/override/bin"),
      "/override/bin",
    )
    with patch.dict(
      os.environ, {"SAPPHIRE_NATIVE_BIN": "/custom/sapphire-native"}
    ):
      self.assertEqual(
        native_runner.resolve_native_binary(), "/custom/sapphire-native"
      )

    seen_cmd: list[str] = []

    def fake_run(cmd, *, cwd, capture_output, text):
      seen_cmd.extend(cmd)
      return subprocess.CompletedProcess(cmd, 0, "", "")

    with (
      patch.dict(os.environ, {"SAPPHIRE_NATIVE_BIN": ""}, clear=False),
      patch.object(native_runner.subprocess, "run", side_effect=fake_run),
    ):
      path = native_runner.resolve_native_binary(profile="release")
    self.assertIn("--release", seen_cmd)
    self.assertTrue(path.endswith("/compiler/target/release/sapphire-native"))

    with (
      patch.dict(os.environ, {"SAPPHIRE_NATIVE_BIN": ""}, clear=False),
      patch.object(
        native_runner.subprocess,
        "run",
        return_value=subprocess.CompletedProcess(["cargo"], 1, "", "err"),
      ),
    ):
      with self.assertRaises(RuntimeError):
        native_runner.resolve_native_binary()

  def test_resolve_native_jobs_and_opt_levels(self) -> None:
    self.assertEqual(native_runner.resolve_native_jobs(3), 3)
    with patch.dict(os.environ, {"SAPPHIRE_NATIVE_JOBS": "5"}, clear=False):
      self.assertEqual(native_runner.resolve_native_jobs(), 5)
    with patch.dict(os.environ, {"SAPPHIRE_NATIVE_JOBS": ""}, clear=False):
      self.assertGreaterEqual(native_runner.resolve_native_jobs(), 1)

    with patch.dict(os.environ, {"SAPPHIRE_NATIVE_E2E_OPT": ""}, clear=False):
      self.assertEqual(native_runner.resolve_e2e_opt_levels(), ("0", "2"))
    with patch.dict(os.environ, {"SAPPHIRE_NATIVE_E2E_OPT": "0"}, clear=False):
      self.assertEqual(native_runner.resolve_e2e_opt_levels(), ("0",))
    with patch.dict(os.environ, {"SAPPHIRE_NATIVE_E2E_OPT": "2"}, clear=False):
      self.assertEqual(native_runner.resolve_e2e_opt_levels(), ("2",))
    with patch.dict(os.environ, {"SAPPHIRE_NATIVE_E2E_OPT": "3"}, clear=False):
      with self.assertRaises(ValueError):
        native_runner.resolve_e2e_opt_levels()

  def test_build_and_run_mir_json_passes_cwd_env_and_dump_ll(self) -> None:
    seen_calls: list[tuple[list[str], str | None, dict[str, str] | None]] = []

    def fake_run(cmd, *, capture_output, text, env=None, cwd=None):
      seen_calls.append((list(cmd), cwd, env))
      if "--emit-ll" in cmd:
        ll_idx = cmd.index("--emit-ll") + 1
        with open(cmd[ll_idx], "w", encoding="utf-8") as fh:
          fh.write("; fake llvm ir\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")
      return subprocess.CompletedProcess(cmd, 0, '{"t": 1}', "")

    dumped: list[str] = []
    with patch.object(native_runner.subprocess, "run", side_effect=fake_run):
      res = native_runner.build_and_run_mir_json(
        "fake-native",
        "{}",
        opt_level="2",
        filter_test="t",
        env_overrides={"SAPPHIRE_NATIVE_SANITIZERS": "address,undefined"},
        dump_ll_out=dumped,
      )
    self.assertEqual(res, {"t": 1})
    self.assertEqual(dumped, ["; fake llvm ir\n"])
    self.assertEqual(len(seen_calls), 2)
    build_env = seen_calls[0][2]
    assert build_env is not None
    self.assertEqual(
      build_env["SAPPHIRE_NATIVE_SANITIZERS"], "address,undefined"
    )
    self.assertIn("halt_on_error=1", build_env["UBSAN_OPTIONS"])
    self.assertIsNotNone(seen_calls[1][1])
    self.assertEqual(seen_calls[1][0][-1], "t")

  def test_build_and_run_mir_json_flags_build_run_and_sanitizer_errors(
    self,
  ) -> None:
    with patch.object(
      native_runner.subprocess,
      "run",
      return_value=subprocess.CompletedProcess(["b"], 1, "", "build boom"),
    ):
      with self.assertRaisesRegex(AssertionError, "build failed"):
        native_runner.build_and_run_mir_json("fake-native", "{}")

    def fake_nonzero_run(cmd, *, capture_output, text, env=None, cwd=None):
      if "build" in cmd:
        return subprocess.CompletedProcess(cmd, 0, "", "")
      return subprocess.CompletedProcess(cmd, 2, "", "panic!")

    with patch.object(
      native_runner.subprocess, "run", side_effect=fake_nonzero_run
    ):
      with self.assertRaisesRegex(AssertionError, "exited with 2"):
        native_runner.build_and_run_mir_json("fake-native", "{}")

    def fake_sanitizer_err(cmd, *, capture_output, text, env=None, cwd=None):
      if "build" in cmd:
        return subprocess.CompletedProcess(cmd, 0, "", "")
      return subprocess.CompletedProcess(
        cmd, 0, '{"t": 1}', "ERROR: LeakSanitizer: detected memory leaks"
      )

    with (
      patch.dict(
        os.environ, {"SAPPHIRE_NATIVE_SANITIZERS": "address"}, clear=False
      ),
      patch.object(
        native_runner.subprocess, "run", side_effect=fake_sanitizer_err
      ),
    ):
      with self.assertRaisesRegex(AssertionError, "Sanitizer reported errors"):
        native_runner.build_and_run_mir_json("fake-native", "{}")

  def test_compile_and_run_native_tests_validates_inputs(self) -> None:
    with self.assertRaises(ValueError):
      native_runner.compile_and_run_native_tests("fake-native")


if __name__ == "__main__":
  unittest.main()
