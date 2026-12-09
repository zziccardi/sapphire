"""Unit tests for the transpiler benchmark Markdown reporting."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from testing.perf import bench_transpilers as bt


class TestBenchTranspilersMarkdown(unittest.TestCase):
  """Verifies Markdown table formatting and CLI --markdown output."""

  def _sample_results(self) -> dict[str, dict[str, bt.TargetResult]]:
    return {
      "struct_literal_init": {
        "python": bt.TargetResult(
          median_ms=20.0,
          min_ms=19.5,
          checksum=42,
          code_bytes=512,
          code_lines=20,
        ),
        "lua": bt.TargetResult(
          median_ms=1.25,
          min_ms=1.20,
          checksum=42,
          code_bytes=480,
          code_lines=18,
          jit_traces=2,
          jit_aborts=0,
        ),
      },
      "python_only_case": {
        "python": bt.TargetResult(
          median_ms=5.5,
          min_ms=5.2,
          checksum=7,
          code_bytes=120,
          code_lines=8,
        ),
      },
    }

  def test_format_markdown_report_renders_speedup_and_fallbacks(self):
    md = bt._format_markdown_report(self._sample_results())
    lines = md.splitlines()
    self.assertEqual(len(lines), 4)
    self.assertIn("Benchmark", lines[0])
    self.assertIn("Speedup", lines[0])
    self.assertEqual(
      lines[2],
      "| `struct_literal_init` | 20.00 | 1.25 | 16.0x | 2 / 0 |",
    )
    self.assertEqual(
      lines[3],
      "| `python_only_case` | 5.50 | - | - | - |",
    )

  def test_format_markdown_report_includes_baseline_deltas(self):
    baseline = {
      "struct_literal_init": {
        "python": {"median_ms": 40.0},
        "lua": {"median_ms": 2.5},
      },
    }
    md = bt._format_markdown_report(self._sample_results(), baseline)
    self.assertIn("20.00 (2.00x)", md)
    self.assertIn("1.25 (2.00x)", md)

  def test_cli_markdown_flag_prints_table(self):
    buf = io.StringIO()
    with patch.object(bt, "run_suite", return_value=self._sample_results()):
      with redirect_stdout(buf):
        rc = bt.main(["--markdown", "--runs", "1"])
    self.assertEqual(rc, 0)
    output = buf.getvalue()
    self.assertIn("| `struct_literal_init` | 20.00 | 1.25 | 16.0x | 2 / 0 |", output)


if __name__ == "__main__":
  unittest.main()
