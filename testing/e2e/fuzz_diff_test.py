"""Tests for the Phase 6C grammar-guided differential fuzzer (`fuzz_diff.py`)."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from testing.e2e.fuzz_diff import (
  FuzzCase,
  FuzzResult,
  generate_fuzz_case,
  main,
  run_fuzz_batch,
)


class DifferentialFuzzerTest(unittest.TestCase):
  def test_generator_is_deterministic_and_covers_all_feature_families(
    self,
  ) -> None:
    first = generate_fuzz_case(0, 1337)
    again = generate_fuzz_case(0, 1337)
    different = generate_fuzz_case(1, 9256)
    self.assertEqual(first, again)
    self.assertNotEqual(first.source, different.source)

    seen_features: set[str] = set()
    for idx in range(15):
      case = generate_fuzz_case(idx, 2026 + idx * 7919)
      seen_features.update(case.features)
      self.assertIn(f"func test_fuzz_{idx}(): int", case.source)
    self.assertEqual(
      seen_features,
      {
        "match",
        "guard_opt",
        "raii",
        "cow_collections",
        "closures",
        "traits",
        "coroutines",
        "strings_utf8",
        "float_i64",
        "smart_refs",
        "arena_proto",
        "fixed_array_var",
        "raii_collections",
        "non_int_closures",
        "coro_enum_opt",
      },
    )

  def test_small_batch_achieves_exact_python_native_parity(self) -> None:
    results = run_fuzz_batch(
      cases=15,
      seed=2026,
      opt_levels=("2",),
      asan=False,
      jobs=4,
    )
    self.assertEqual(len(results), 15)
    for res in results:
      self.assertIsNone(res.error, msg=res.error)
      self.assertIsNotNone(res.python_value)
      if res.lua_value is not None:
        self.assertEqual(res.lua_value, res.python_value)
      self.assertEqual(res.native_values["2"], res.python_value)

  def test_cli_reports_success_and_failure_exit_codes(self) -> None:
    ok_case = FuzzCase(
      0, 1, ("match",), "@test\nfunc test_fuzz_0(): int { return 1; }"
    )
    ok_res = [FuzzResult(ok_case, 1, {"2": 1}, None)]
    out_buf = io.StringIO()
    with (
      patch("testing.e2e.fuzz_diff.run_fuzz_batch", return_value=ok_res),
      redirect_stdout(out_buf),
    ):
      rc = main(["--cases", "1", "--seed", "1", "--opt", "2"])
    self.assertEqual(rc, 0)
    self.assertIn("passed 1/1 cases", out_buf.getvalue())

    bad_res = [FuzzResult(ok_case, 1, {"2": 2}, "Mismatch on case 0")]
    err_buf = io.StringIO()
    with (
      patch("testing.e2e.fuzz_diff.run_fuzz_batch", return_value=bad_res),
      redirect_stderr(err_buf),
    ):
      rc_bad = main(["--cases", "1", "--seed", "1", "--opt", "both", "--asan"])
    self.assertEqual(rc_bad, 1)
    self.assertIn("Mismatch on case 0", err_buf.getvalue())
    self.assertIn("Failing Sapphire Source", err_buf.getvalue())

  def test_error_paths_and_serial_batch(self) -> None:
    import subprocess

    from testing.e2e.fuzz_diff import run_fuzz_case, run_python_case

    case = generate_fuzz_case(0, 2026)

    # Mismatch between Python and Native results.
    with (
      patch("testing.e2e.fuzz_diff.run_python_case", return_value=42),
      patch("testing.e2e.fuzz_diff.lower_source", return_value=object()),
      patch("testing.e2e.fuzz_diff.dumps_mir_json", return_value="{}"),
      patch(
        "testing.e2e.fuzz_diff.build_and_run_mir_json",
        return_value={"test_fuzz_0": 99},
      ),
    ):
      res = run_fuzz_case(case, "fake-bin", opt_levels=("2",), asan=True)
    self.assertIsNotNone(res.error)
    assert res.error is not None
    self.assertIn("Mismatch", res.error)

    # Non-integer native output.
    with (
      patch("testing.e2e.fuzz_diff.run_python_case", return_value=42),
      patch("testing.e2e.fuzz_diff.lower_source", return_value=object()),
      patch("testing.e2e.fuzz_diff.dumps_mir_json", return_value="{}"),
      patch(
        "testing.e2e.fuzz_diff.build_and_run_mir_json",
        return_value={"test_fuzz_0": True},
      ),
    ):
      res_bad_t = run_fuzz_case(case, "fake-bin", opt_levels=("2",), asan=False)
    self.assertIsNotNone(res_bad_t.error)
    assert res_bad_t.error is not None
    self.assertIn("missing int result", res_bad_t.error)

    # Exception during lowering/execution.
    with patch(
      "testing.e2e.fuzz_diff.run_python_case", side_effect=RuntimeError("boom")
    ):
      res_exc = run_fuzz_case(case, "fake-bin", opt_levels=("2",), asan=False)
    self.assertIsNotNone(res_exc.error)
    assert res_exc.error is not None
    self.assertIn("boom", res_exc.error)

    # Python runner non-zero exit & non-int JSON output.
    with (
      patch("testing.e2e.fuzz_diff.transpile_file"),
      patch(
        "testing.e2e.fuzz_diff.subprocess.run",
        return_value=subprocess.CompletedProcess(["py"], 1, "", "err"),
      ),
    ):
      with self.assertRaises(RuntimeError):
        run_python_case(case)

    with (
      patch("testing.e2e.fuzz_diff.transpile_file"),
      patch(
        "testing.e2e.fuzz_diff.subprocess.run",
        return_value=subprocess.CompletedProcess(["py"], 0, "true\n", ""),
      ),
    ):
      with self.assertRaises(RuntimeError):
        run_python_case(case)

    # Single-worker serial path in run_fuzz_batch.
    with patch(
      "testing.e2e.fuzz_diff.run_fuzz_case",
      return_value=FuzzResult(case, 1, {"2": 1}, None),
    ) as mock_run:
      serial = run_fuzz_batch(
        cases=2,
        seed=1,
        opt_levels=("2",),
        asan=False,
        jobs=1,
        native_bin="fake-bin",
      )
    self.assertEqual(len(serial), 2)
    self.assertEqual(mock_run.call_count, 2)

    # Lua runner failure & non-integer output error handling.
    from testing.e2e.fuzz_diff import run_fuzz_case, run_lua_case

    with (
      patch("testing.e2e.fuzz_diff.transpile_file"),
      patch(
        "testing.e2e.fuzz_diff.subprocess.run",
        return_value=subprocess.CompletedProcess(["lua"], 1, "", "syntax err"),
      ),
    ):
      with self.assertRaises(RuntimeError):
        run_lua_case(case, "lua5.1")

    with (
      patch("testing.e2e.fuzz_diff.transpile_file"),
      patch(
        "testing.e2e.fuzz_diff.subprocess.run",
        return_value=subprocess.CompletedProcess(["lua"], 0, "not_an_int\n", ""),
      ),
    ):
      with self.assertRaises(RuntimeError):
        run_lua_case(case, "lua5.1")

    # Python vs Lua mismatch short-circuits with descriptive error.
    with (
      patch("testing.e2e.fuzz_diff.run_python_case", return_value=7),
      patch("testing.e2e.fuzz_diff.run_lua_case", return_value=99),
    ):
      lua_diff = run_fuzz_case(
        case,
        opt_levels=("2",),
        asan=False,
        native_bin="fake-bin",
        lua_bin="lua5.1",
      )
    self.assertIsNotNone(lua_diff.error)
    assert lua_diff.error is not None
    self.assertIn("Python=7 vs Lua=99", lua_diff.error)


if __name__ == "__main__":
  unittest.main()
