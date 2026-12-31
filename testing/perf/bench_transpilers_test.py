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
    self.assertIn(
      "| `struct_literal_init` | 20.00 | 1.25 | 16.0x | 2 / 0 |", output
    )

  def test_print_report_and_cli_flags(self):
    import json
    import os
    import tempfile

    results = self._sample_results()
    results["struct_literal_init"]["lua"] = bt.TargetResult(
      median_ms=1.25,
      min_ms=1.20,
      checksum="42",
      code_bytes=480,
      code_lines=18,
      jit_traces=3,
      jit_aborts=2,
      jit_abort_reasons={"NYI: bytecode": 2},
    )
    baseline = {
      "struct_literal_init": {
        "python": {"median_ms": 40.0},
        "lua": {"median_ms": 2.5},
      }
    }
    buf = io.StringIO()
    with redirect_stdout(buf):
      bt._print_report(results, baseline)
    table = buf.getvalue()
    self.assertIn("NYI: bytecode (2)", table)
    self.assertIn("20.00 (2.00x)", table)

    self.assertEqual(bt._format_delta(0.0, 10.0), "")

    with tempfile.TemporaryDirectory() as tmp_dir:
      base_path = os.path.join(tmp_dir, "base.json")
      with patch.object(bt, "run_suite", return_value=results) as mock_suite:
        buf_json = io.StringIO()
        with redirect_stdout(buf_json):
          rc = bt.main(
            [
              "--target",
              "python",
              "--runs",
              "1",
              "--filter",
              "struct",
              "--no-trace",
              "--save-baseline",
              base_path,
              "--json",
            ]
          )
      self.assertEqual(rc, 0)
      mock_suite.assert_called_once_with(
        targets=["python"],
        runs=1,
        name_filter="struct",
        collect_traces=False,
        native_profile="release",
      )
      parsed = json.loads(buf_json.getvalue())
      self.assertIn("struct_literal_init", parsed)
      self.assertTrue(os.path.exists(base_path))

      # Compare against saved baseline in default table mode
      with patch.object(bt, "run_suite", return_value=results):
        buf_cmp = io.StringIO()
        with redirect_stdout(buf_cmp):
          rc2 = bt.main(["--compare", base_path])
      self.assertEqual(rc2, 0)
      self.assertIn("(1.00x)", buf_cmp.getvalue())

  def test_collect_luajit_traces_and_run_suite_error_paths(self):
    from unittest.mock import MagicMock

    fake_jv = MagicMock(
      stdout="[TRACE 1 foo.lua:10 loop]\n",
      stderr=(
        "[TRACE 2 foo.lua:20 -> 1]\n"
        "[TRACE --- foo.lua:30 -- NYI: C function at foo.lua:32]\n"
        "[TRACE --- foo.lua:40 -- NYI: C function]\n"
      ),
    )
    with patch.object(bt.subprocess, "run", return_value=fake_jv):
      traces, aborts, reasons = bt._collect_luajit_traces(
        "luajit", "/tmp", "mod"
      )
    self.assertEqual(traces, 2)
    self.assertEqual(aborts, 2)
    self.assertEqual(reasons, {"NYI: C function": 2})

    # Missing Lua interpreter raises RuntimeError
    with patch.object(bt.shutil, "which", return_value=None):
      with self.assertRaises(RuntimeError):
        bt.run_suite(
          ["lua"], runs=1, name_filter="arena_register", collect_traces=False
        )

    # Checksum mismatch raises AssertionError
    with (
      patch.object(bt.shutil, "which", return_value="/usr/bin/lua"),
      patch.object(bt, "transpile_file"),
      patch.object(bt, "_run_python_bench", return_value=([1.0], "100")),
      patch.object(bt, "_run_lua_bench", return_value=([0.5], "999")),
      patch("pathlib.Path.open", unittest.mock.mock_open(read_data="code\n")),
    ):
      with self.assertRaises(AssertionError):
        bt.run_suite(
          ["python", "lua"],
          runs=1,
          name_filter="arena_register",
          collect_traces=False,
        )

  def test_all_embedded_benchmarks_compile_and_match_parity(self):
    """Smoke-tests all embedded benchmarks on Python and Lua (1 run each)."""
    import shutil

    has_lua = bool(
      shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua")
    )
    targets = ["python", "lua"] if has_lua else ["python"]
    results = bt.run_suite(
      targets=targets,
      runs=1,
      name_filter=None,
      collect_traces=False,
    )
    self.assertEqual(len(results), len(bt.BENCHMARKS))
    for spec in bt.BENCHMARKS:
      with self.subTest(benchmark=spec.name):
        self.assertIn("python", results[spec.name])
        self.assertTrue(results[spec.name]["python"].checksum)
        if has_lua:
          self.assertIn("lua", results[spec.name])
          self.assertEqual(
            results[spec.name]["python"].checksum,
            results[spec.name]["lua"].checksum,
          )

  def test_native_markdown_table_and_phase2_native_parity(self):
    sample = self._sample_results()
    sample["struct_literal_init"]["native"] = bt.TargetResult(
      median_ms=0.100,
      min_ms=0.095,
      checksum="42",
      code_bytes=1200,
      code_lines=40,
    )
    md = bt._format_markdown_report(sample)
    self.assertIn("Native -O2 (release, ms)", md)
    self.assertIn("200.0x", md)
    self.assertIn("12.5x", md)

    buf = io.StringIO()
    with redirect_stdout(buf):
      bt._print_report(sample, baseline=None, native_profile="debug")
    self.assertIn("Native (debug, ms)", buf.getvalue())

    with patch.object(bt, "run_suite", return_value=sample) as mock_suite:
      buf_cli = io.StringIO()
      with redirect_stdout(buf_cli):
        rc = bt.main(
          ["--targets", "python,lua,native", "--runs", "1", "--markdown"]
        )
    self.assertEqual(rc, 0)
    mock_suite.assert_called_once_with(
      targets=["python", "lua", "native"],
      runs=1,
      name_filter=None,
      collect_traces=True,
      native_profile="release",
    )

    # Real end-to-end Python vs Lua vs Native parity on Phase 2 workloads
    # (uses debug profile in unit tests so CI avoids a release Rust build).
    for bench_name in ("optionals_struct_chain", "struct_physics_step"):
      res = bt.run_suite(
        targets=["python", "lua", "native"],
        runs=1,
        name_filter=bench_name,
        collect_traces=False,
        native_profile="debug",
      )
      self.assertIn("native", res[bench_name])
      self.assertEqual(
        res[bench_name]["python"].checksum,
        res[bench_name]["native"].checksum,
      )

  def test_native_profile_forwarding_to_resolve_native_binary(self):
    from tools import native_runner

    with (
      patch.object(
        native_runner, "resolve_native_binary", return_value="/fake/native"
      ) as mock_resolve,
      patch(
        "testing.perf.native_bench.run_native_bench",
        return_value=([0.05], "123", "define i64 @f() { ret i64 0 }\n"),
      ),
    ):
      res = bt.run_suite(
        targets=["native"],
        runs=1,
        name_filter="struct_literal_init",
        collect_traces=False,
        native_profile="release",
      )
    mock_resolve.assert_called_once_with(
      repo_root=bt.REPO_ROOT, profile="release"
    )
    self.assertIn("struct_literal_init", res)

  def test_native_bench_skips_unsupported_and_validates_ir_exports(self):
    import tempfile
    from pathlib import Path

    from sapphire.mir import MirProgram
    from testing.perf.native_bench import (
      _append_bench_exports,
      _resolve_bench_symbols,
      run_native_bench,
    )

    with self.assertRaises(RuntimeError):
      _resolve_bench_symbols(MirProgram())
    with self.assertRaises(RuntimeError):
      _append_bench_exports(
        "define internal i64 @other() { ret i64 0 }\n", "@sp_f_0_run_bench"
      )
    with self.assertRaises(RuntimeError):
      _append_bench_exports(
        "define internal i64 @sp_f_0_run_bench() { ret i64 0 }\n",
        "@sp_f_0_run_bench",
        "@sp_f_1___sapphire_init_globals",
      )

    from unittest.mock import patch

    from sapphire.mir.lowerer_state import MirLoweringError

    with tempfile.TemporaryDirectory() as tmp:
      sp_path = Path(tmp) / "unsupported.sp"
      sp_path.write_text(
        "func run_bench(): int { return 0; }\n",
        encoding="utf-8",
      )
      with patch(
        "testing.perf.native_bench.lower_file",
        side_effect=MirLoweringError("unsupported construct"),
      ):
        out = run_native_bench(
          "unused-bin", str(sp_path), tmp, "unsupported", runs=1
        )
      self.assertIsNone(out)


if __name__ == "__main__":
  unittest.main()
