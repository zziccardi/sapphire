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
    for idx in range(7):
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
      },
    )

  def test_small_batch_achieves_exact_python_native_parity(self) -> None:
    results = run_fuzz_batch(
      cases=7,
      seed=2026,
      opt_levels=("2",),
      asan=False,
      jobs=2,
    )
    self.assertEqual(len(results), 7)
    for res in results:
      self.assertIsNone(res.error, msg=res.error)
      self.assertIsNotNone(res.python_value)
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


if __name__ == "__main__":
  unittest.main()
