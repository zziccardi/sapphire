"""Unit tests for tools/parallel_test.py."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tools import parallel_test
from tools.parallel_test import _discover_test_files, _order_test_files


class TestParallelTestRunner(unittest.TestCase):
  """Tests test-module discovery, scheduling, and parallel coverage helpers."""

  def test_discover_includes_sapphire_testing_and_tools(self):
    files = _discover_test_files()
    self.assertTrue(any(f.startswith("sapphire/") for f in files))
    self.assertTrue(any(f.startswith("testing/") for f in files))
    self.assertTrue(any(f.startswith("tools/") for f in files))
    self.assertTrue(all(f.endswith("_test.py") for f in files))
    self.assertFalse(any("node_modules" in f for f in files))
    self.assertEqual(files, sorted(files))

  def test_order_test_files_schedules_heavy_modules_first(self):
    sample = [
      "sapphire/common/errors_test.py",
      "sapphire/code_gen/samples_compilation_test.py",
      "sapphire/lsp/semantic_tokens_test.py",
      "testing/test_utils_test.py",
    ]
    ordered = _order_test_files(sample)
    self.assertEqual(
      ordered[:2],
      [
        "sapphire/code_gen/samples_compilation_test.py",
        "sapphire/lsp/semantic_tokens_test.py",
      ],
    )
    self.assertEqual(
      ordered[2:],
      [
        "sapphire/common/errors_test.py",
        "testing/test_utils_test.py",
      ],
    )

  def test_run_test_file_with_coverage_passes_parallel_mode(self):
    fake_proc = MagicMock(returncode=0, stdout="OK\n", stderr="")
    with patch.object(
      parallel_test.subprocess, "run", return_value=fake_proc
    ) as mock_run:
      rel, rc, out, _ = parallel_test._run_test_file(
        "testing/test_utils_test.py",
        cov_data_file="/tmp/fake/.coverage",
      )
    self.assertEqual(rel, "testing/test_utils_test.py")
    self.assertEqual(rc, 0)
    self.assertEqual(out, "OK")
    called_cmd = mock_run.call_args.args[0]
    called_env = mock_run.call_args.kwargs["env"]
    self.assertIn("coverage", called_cmd)
    self.assertIn("--parallel-mode", called_cmd)
    self.assertEqual(called_env["COVERAGE_FILE"], "/tmp/fake/.coverage")

  def test_finalize_coverage_invokes_combine_report_and_optional_html(self):
    cmds: list[list[str]] = []

    def fake_run(cmd, cwd=None):
      cmds.append(cmd)
      return MagicMock(returncode=0)

    with tempfile.TemporaryDirectory() as tmp_dir:
      with (
        patch.object(parallel_test, "_REPO_ROOT", tmp_dir),
        patch.object(parallel_test.subprocess, "run", side_effect=fake_run),
      ):
        rc = parallel_test._finalize_coverage(
          tmp_dir, fail_under=93.0, generate_html=True
        )
    self.assertEqual(rc, 0)
    self.assertEqual(len(cmds), 3)
    self.assertEqual(cmds[0][1:4], ["-m", "coverage", "combine"])
    self.assertIn("--fail-under=93", cmds[1])
    self.assertEqual(cmds[2][1:4], ["-m", "coverage", "html"])

  def test_finalize_coverage_skips_html_when_disabled(self):
    cmds: list[list[str]] = []

    def fake_run(cmd, cwd=None):
      cmds.append(cmd)
      return MagicMock(returncode=0)

    with tempfile.TemporaryDirectory() as tmp_dir:
      stale = os.path.join(tmp_dir, ".coverage")
      with open(stale, "w", encoding="utf-8") as f:
        f.write("stale")
      with (
        patch.object(parallel_test, "_REPO_ROOT", tmp_dir),
        patch.object(parallel_test.subprocess, "run", side_effect=fake_run),
      ):
        rc = parallel_test._finalize_coverage(
          tmp_dir, fail_under=93.0, generate_html=False
        )
      self.assertFalse(os.path.exists(stale))
    self.assertEqual(rc, 0)
    self.assertEqual(len(cmds), 2)

  def test_main_jobs_zero_auto_detects_workers(self):
    seen_workers: list[int] = []

    class FakePool:
      def __init__(self, max_workers=None):
        seen_workers.append(max_workers)

      def __enter__(self):
        return self

      def __exit__(self, *args):
        return False

      def submit(self, fn, *args):
        fut = MagicMock()
        fut.result.return_value = ("testing/test_utils_test.py", 0, "OK", 0.01)
        return fut

    with (
      patch.object(
        parallel_test,
        "_discover_test_files",
        return_value=["testing/test_utils_test.py"],
      ),
      patch.object(parallel_test, "ProcessPoolExecutor", FakePool),
      patch.object(
        parallel_test, "as_completed", side_effect=lambda d: list(d)
      ),
      patch.object(parallel_test.os, "cpu_count", return_value=4),
    ):
      rc = parallel_test.main(["-j", "0"])
    self.assertEqual(rc, 0)
    self.assertEqual(seen_workers, [4])

  def test_run_test_file_without_coverage_preserves_pythonpath(self):
    fake_proc = MagicMock(returncode=0, stdout="", stderr="Ran 1 test\n")
    with (
      patch.dict(os.environ, {"PYTHONPATH": "/existing/path"}, clear=False),
      patch.object(
        parallel_test.subprocess, "run", return_value=fake_proc
      ) as mock_run,
    ):
      rel, rc, out, _ = parallel_test._run_test_file("testing/test_utils_test.py")
    self.assertEqual(rel, "testing/test_utils_test.py")
    self.assertEqual(rc, 0)
    self.assertEqual(out, "Ran 1 test")
    called_cmd = mock_run.call_args.args[0]
    self.assertNotIn("coverage", called_cmd)
    self.assertIn(
      f"{os.pathsep}/existing/path", mock_run.call_args.kwargs["env"]["PYTHONPATH"]
    )

  def test_finalize_coverage_propagates_combine_report_and_html_errors(self):
    for failing_idx, expected_rc in ((0, 2), (1, 3), (2, 4)):
      call_count = 0

      def fake_run(
        cmd,
        cwd=None,
        _failing_idx: int = failing_idx,
        _expected_rc: int = expected_rc,
      ):
        nonlocal call_count
        rc = _expected_rc if call_count == _failing_idx else 0
        call_count += 1
        return MagicMock(returncode=rc)

      with tempfile.TemporaryDirectory() as tmp_dir:
        with (
          patch.object(parallel_test, "_REPO_ROOT", tmp_dir),
          patch.object(parallel_test.subprocess, "run", side_effect=fake_run),
        ):
          rc = parallel_test._finalize_coverage(
            tmp_dir, fail_under=90.0, generate_html=True
          )
      self.assertEqual(rc, expected_rc)

  def test_main_reports_failures_and_runs_coverage_finalize(self):
    class FailingPool:
      def __init__(self, max_workers=None):
        pass

      def __enter__(self):
        return self

      def __exit__(self, *args):
        return False

      def submit(self, fn, rel, cov_file):
        fut = MagicMock()
        if "bad" in rel:
          fut.result.return_value = (rel, 1, "AssertionError: boom", 0.02)
        else:
          fut.result.return_value = (rel, 0, "OK", 0.01)
        return fut

    with (
      patch.object(
        parallel_test,
        "_discover_test_files",
        return_value=["a_ok_test.py", "b_bad_test.py"],
      ),
      patch.object(parallel_test, "ProcessPoolExecutor", FailingPool),
      patch.object(
        parallel_test, "as_completed", side_effect=lambda d: list(d)
      ),
    ):
      rc_fail = parallel_test.main(["-j", "2"])
    self.assertEqual(rc_fail, 1)

    with (
      patch.object(
        parallel_test,
        "_discover_test_files",
        return_value=["a_ok_test.py"],
      ),
      patch.object(parallel_test, "ProcessPoolExecutor", FailingPool),
      patch.object(
        parallel_test, "as_completed", side_effect=lambda d: list(d)
      ),
      patch.object(
        parallel_test, "_finalize_coverage", return_value=0
      ) as mock_fin,
    ):
      rc_cov = parallel_test.main(
        ["-j", "1", "--coverage", "--fail-under", "93", "--html"]
      )
    self.assertEqual(rc_cov, 0)
    mock_fin.assert_called_once()
    self.assertEqual(mock_fin.call_args.kwargs["fail_under"], 93.0)
    self.assertTrue(mock_fin.call_args.kwargs["generate_html"])


if __name__ == "__main__":
  unittest.main()
