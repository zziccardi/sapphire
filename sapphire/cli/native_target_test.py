"""Unit and integration tests for `sapphire/cli/native_target.py`."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from sapphire.cli.native_target import (
  build_native_command,
  compile_native_file,
  default_native_output_path,
  resolve_native_toolchain,
  run_native_command,
  run_tests_native,
  validate_native_lowering,
)
from sapphire.cli.sapphire import (
  build_command,
  check_command,
  run_command,
  test_command,
)
from sapphire.cli.test_runner import run_tests
from sapphire.common.errors import SapphireTranspileError


class NativeTargetCliTest(unittest.TestCase):
  """Tests `-t native`/`-t llvm`, `--release`, and `sapphire test -t native`."""

  def test_default_native_output_path(self) -> None:
    self.assertEqual(
      default_native_output_path("/tmp/app.sp", emit_ll_only=True),
      "/tmp/app.ll",
    )
    out = default_native_output_path("/tmp/app.sp", emit_ll_only=False)
    self.assertTrue(out.startswith("/tmp/app"))
    self.assertFalse(out.endswith(".sp"))

  def test_resolve_native_toolchain_env_and_missing_errors(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      fake_bin = root / "sapphire-native"
      fake_rt = root / "libsapphire_runtime.a"
      fake_bin.write_text("", encoding="utf-8")
      fake_rt.write_text("", encoding="utf-8")

      with mock.patch.dict(
        os.environ,
        {
          "SAPPHIRE_NATIVE_BIN": str(fake_bin),
          "SAPPHIRE_RUNTIME_LIB": str(fake_rt),
        },
        clear=False,
      ):
        got_bin, got_rt = resolve_native_toolchain(repo_root=root)
        self.assertEqual(got_bin, str(fake_bin))
        self.assertEqual(got_rt, str(fake_rt))

      # Missing manifest + missing PATH binary raises actionable error.
      with (
        mock.patch.dict(
          os.environ,
          {"SAPPHIRE_NATIVE_BIN": "", "SAPPHIRE_RUNTIME_LIB": ""},
          clear=False,
        ),
        mock.patch("shutil.which", return_value=None),
        self.assertRaises(SapphireTranspileError) as ctx,
      ):
        resolve_native_toolchain(repo_root=root)
      self.assertIn("sapphire-native", str(ctx.exception))

      # Manifest present but cargo missing raises actionable error.
      (root / "compiler").mkdir()
      (root / "compiler" / "Cargo.toml").write_text("", encoding="utf-8")
      with (
        mock.patch.dict(
          os.environ,
          {"SAPPHIRE_NATIVE_BIN": "", "SAPPHIRE_RUNTIME_LIB": ""},
          clear=False,
        ),
        mock.patch("shutil.which", return_value=None),
        self.assertRaises(SapphireTranspileError) as cargo_ctx,
      ):
        resolve_native_toolchain(repo_root=root)
      self.assertIn("cargo", str(cargo_ctx.exception))

      # Cargo build failure surfaces stderr.
      fail_res = subprocess.CompletedProcess(
        args=["cargo"], returncode=1, stdout="", stderr="boom build error"
      )
      with (
        mock.patch.dict(
          os.environ,
          {"SAPPHIRE_NATIVE_BIN": "", "SAPPHIRE_RUNTIME_LIB": ""},
          clear=False,
        ),
        mock.patch(
          "shutil.which",
          side_effect=lambda name: (
            "/usr/bin/cargo" if name == "cargo" else None
          ),
        ),
        mock.patch("subprocess.run", return_value=fail_res),
        self.assertRaises(SapphireTranspileError) as build_ctx,
      ):
        resolve_native_toolchain(release=True, repo_root=root, verbose=True)
      self.assertIn("boom build error", str(build_ctx.exception))

  def test_build_run_and_llvm_ir_emission(self) -> None:
    src = """
    func add(a: int, b: int): int {
      return a + b;
    }
    func main() {
      print(f"sum={add(19, 23)}");
    }
    """
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      sp_file = root / "hello.sp"
      sp_file.write_text(src, encoding="utf-8")

      # 1. `sapphire build -t llvm` emits LLVM 18 textual IR.
      ll_path = root / "hello.ll"
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        build_command(
          SimpleNamespace(
            source=str(sp_file),
            output=str(ll_path),
            target="llvm",
            release=False,
            verbose=False,
            emit_runtime_only=None,
          )
        )
      self.assertTrue(ll_path.is_file())
      ll_text = ll_path.read_text(encoding="utf-8")
      self.assertIn("define i32 @main(", ll_text)
      self.assertIn(f"Built {ll_path}", buf.getvalue())

      # 2. `sapphire build -t native --release` builds an executable binary.
      bin_path = root / "hello_bin"
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        build_command(
          SimpleNamespace(
            source=str(sp_file),
            output=str(bin_path),
            target="native",
            release=True,
            verbose=True,
            emit_runtime_only=None,
          )
        )
      self.assertTrue(bin_path.is_file())
      exec_res = subprocess.run(
        [str(bin_path)], capture_output=True, text=True, check=True
      )
      self.assertEqual(exec_res.stdout.strip(), "sum=42")

      # 3. `sapphire run -t native` compiles to temp dir and runs cleanly.
      with self.assertRaises(SystemExit) as exit_ctx:
        run_command(
          SimpleNamespace(
            source=str(sp_file),
            output=None,
            target="native",
            release=False,
            dev=False,
            verbose=True,
          )
        )
      self.assertEqual(exit_ctx.exception.code, 0)

  def test_build_and_run_native_error_paths(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      missing = str(root / "nope.sp")

      # --emit-runtime-only rejected for native target.
      err_buf = io.StringIO()
      with (
        contextlib.redirect_stderr(err_buf),
        self.assertRaises(SystemExit) as ctx,
      ):
        build_native_command(
          SimpleNamespace(
            source=missing,
            output=None,
            target="native",
            emit_runtime_only="rt.out",
          )
        )
      self.assertEqual(ctx.exception.code, 1)
      self.assertIn("--emit-runtime-only", err_buf.getvalue())

      # Missing source arg rejected.
      with (
        contextlib.redirect_stderr(io.StringIO()),
        self.assertRaises(SystemExit) as ctx2,
      ):
        build_native_command(
          SimpleNamespace(
            source=None, output=None, target="native", emit_runtime_only=None
          )
        )
      self.assertEqual(ctx2.exception.code, 1)

      # Nonexistent file rejected in both build and run.
      with (
        contextlib.redirect_stderr(io.StringIO()),
        self.assertRaises(SystemExit) as ctx3,
      ):
        build_native_command(
          SimpleNamespace(
            source=missing, output=None, target="native", emit_runtime_only=None
          )
        )
      self.assertEqual(ctx3.exception.code, 1)

      with (
        contextlib.redirect_stderr(io.StringIO()),
        self.assertRaises(SystemExit) as ctx4,
      ):
        run_native_command(
          SimpleNamespace(
            source=missing,
            output=None,
            target="native",
            release=False,
            dev=False,
            verbose=False,
          )
        )
      self.assertEqual(ctx4.exception.code, 1)

      # Invalid Sapphire source fails cleanly during compile_native_file.
      from sapphire.common.errors import SapphireError

      bad_sp = root / "bad.sp"
      bad_sp.write_text(
        'func main() { let x: int = "oops"; }\n', encoding="utf-8"
      )
      with self.assertRaises(SapphireError):
        compile_native_file(str(bad_sp), str(root / "bad_bin"))

  def test_check_command_with_native_target(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      sp_file = Path(tmp) / "ok.sp"
      sp_file.write_text("func main() { let x = 1 + 2; }\n", encoding="utf-8")
      validate_native_lowering(str(sp_file))

      out_buf = io.StringIO()
      with contextlib.redirect_stdout(out_buf):
        check_command(
          SimpleNamespace(
            source=str(sp_file),
            target="native",
            json=True,
            no_transitive=False,
          )
        )
      report = json.loads(out_buf.getvalue())
      self.assertTrue(report["ok"])

  def test_sapphire_test_native_standalone_suites_filter_json_and_failure(
    self,
  ) -> None:
    src = """
    import std.testing;

    struct CalcSuite {
      var seed: int;
    }

    impl testing.TestCase for CalcSuite {
      var func set_up() {
        self.seed = 10;
      }

      var func tear_down() {
        self.seed = 0;
      }

      @test
      func test_suite_pass() {
        self.assert_eq(self.seed + 5, 15);
      }

      @test
      func test_suite_fail() {
        self.assert_eq(self.seed, 999, "intentional mismatch");
      }
    }

    @test
    func test_standalone_ok(): int {
      testing.assert_true(2 + 2 == 4);
      return 4;
    }
    """
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      sp_file = root / "calc_test.sp"
      sp_file.write_text(src, encoding="utf-8")

      # 1. Filtered passing subset via `sapphire test -t native --json`.
      out_buf = io.StringIO()
      with contextlib.redirect_stdout(out_buf):
        rc_ok = run_tests(
          str(sp_file),
          target="native",
          filter_pattern="test_standalone_ok",
          json_output=True,
        )
      self.assertEqual(rc_ok, 0)
      payload_ok = json.loads(out_buf.getvalue())
      self.assertTrue(payload_ok["ok"])
      self.assertEqual(payload_ok["passed"], 1)
      self.assertEqual(payload_ok["failed"], 0)

      # 2. Full file: failing suite test does not prevent passing tests.
      out_buf = io.StringIO()
      with contextlib.redirect_stdout(out_buf):
        rc_mix = run_tests(str(sp_file), target="native", json_output=True)
      self.assertEqual(rc_mix, 1)
      payload = json.loads(out_buf.getvalue())
      self.assertFalse(payload["ok"])
      self.assertEqual(payload["passed"], 2)
      self.assertEqual(payload["failed"], 1)
      fail_recs = [t for t in payload["tests"] if t["status"] == "fail"]
      self.assertEqual(len(fail_recs), 1)
      self.assertIn("CalcSuite.test_suite_fail", fail_recs[0]["name"])
      self.assertTrue(
        any("intentional mismatch" in d for d in fail_recs[0]["details"])
      )

      # 3. Non-matching filter short-circuits cleanly without error.
      p, f, errs = run_tests_native(
        str(sp_file), ["test_standalone_ok"], {}, filter_pattern="nomatch"
      )
      self.assertEqual((p, f, errs), (0, 0, []))

      # 4. `test_command` forwards `--release` and parallel `-j 2` across files.
      ok_sp1 = root / "a_test.sp"
      ok_sp2 = root / "b_test.sp"
      ok_sp1.write_text(
        "@test func test_a(): int { return 1; }\n", encoding="utf-8"
      )
      ok_sp2.write_text(
        "@test func test_b(): int { return 2; }\n", encoding="utf-8"
      )
      out_buf = io.StringIO()
      with (
        contextlib.redirect_stdout(out_buf),
        self.assertRaises(SystemExit) as tc_exit,
      ):
        test_command(
          SimpleNamespace(
            source=[str(ok_sp1), str(ok_sp2)],
            target="native",
            filter=None,
            no_sourcemap=False,
            json=True,
            jobs=2,
            release=False,
          )
        )
      self.assertEqual(tc_exit.exception.code, 0)
      par_payload = json.loads(out_buf.getvalue())
      self.assertEqual(par_payload["passed"], 2)
      self.assertEqual(par_payload["failed"], 0)

  def test_dev_watcher_and_error_paths(self) -> None:
    from sapphire.cli.native_target import _run_native_dev_watcher
    from sapphire.cli.sapphire import run_command
    from sapphire.common.errors import SapphireTranspileError

    # 1. `build_native_command` and `run_native_command` handle compile errors.
    with tempfile.TemporaryDirectory() as tmp:
      sp_file = Path(tmp) / "err.sp"
      sp_file.write_text("func main() {}\n", encoding="utf-8")
      out_path = str(Path(tmp) / "out_bin")

      with (
        mock.patch(
          "sapphire.cli.native_target.compile_native_file",
          side_effect=SapphireTranspileError("boom"),
        ),
        contextlib.redirect_stderr(io.StringIO()),
        self.assertRaises(SystemExit) as b_exit,
      ):
        build_native_command(
          SimpleNamespace(
            source=str(sp_file),
            output=out_path,
            target="native",
            release=False,
            verbose=False,
          )
        )
      self.assertEqual(b_exit.exception.code, 1)

      with (
        mock.patch(
          "sapphire.cli.native_target.compile_native_file",
          side_effect=SapphireTranspileError("boom"),
        ),
        contextlib.redirect_stderr(io.StringIO()),
        self.assertRaises(SystemExit) as r_exit,
      ):
        run_native_command(
          SimpleNamespace(
            source=str(sp_file),
            output=out_path,
            target="native",
            release=False,
            dev=False,
            verbose=False,
          )
        )
      self.assertEqual(r_exit.exception.code, 1)

      # 2. `run_tests_native` records compilation failure cleanly.
      recs: list[dict[str, object]] = []
      with (
        mock.patch(
          "sapphire.cli.native_target.compile_native_file",
          side_effect=SapphireTranspileError("bad mir\nline 2"),
        ),
        contextlib.redirect_stdout(io.StringIO()),
      ):
        passed, failed, errs = run_tests_native(
          str(sp_file), ["test_one"], {}, records_out=recs
        )
      self.assertEqual((passed, failed), (0, 1))
      self.assertEqual(len(errs), 1)
      self.assertEqual(recs[0]["status"], "fail")

      # 3. `run_command` routes `-t native` to `run_native_command`, and
      # `check_command` reports MIR lowering errors in JSON mode.
      with mock.patch(
        "sapphire.cli.sapphire.run_native_command"
      ) as run_mock:
        run_command(
          SimpleNamespace(
            source=str(sp_file),
            target="native",
            output=None,
            dev=False,
            verbose=False,
            release=False,
          )
        )
      run_mock.assert_called_once()

      out_buf = io.StringIO()
      with (
        mock.patch(
          "sapphire.cli.sapphire.validate_native_lowering",
          side_effect=SapphireTranspileError("unsupported mir"),
        ),
        contextlib.redirect_stdout(out_buf),
        self.assertRaises(SystemExit) as chk_exit,
      ):
        check_command(
          SimpleNamespace(
            source=str(sp_file),
            target="native",
            json=True,
            no_transitive=False,
          )
        )
      self.assertEqual(chk_exit.exception.code, 1)
      self.assertFalse(json.loads(out_buf.getvalue())["ok"])

      # 4. `_run_native_dev_watcher` handles unchanged poll, rebuild + timeout
      # kill, compile error, and clean Ctrl+C shutdown.
      proc1 = mock.MagicMock()
      proc1.poll.return_value = None
      proc1.wait.side_effect = subprocess.TimeoutExpired(["bin"], 1.0)
      proc2 = mock.MagicMock()
      proc2.poll.return_value = None
      proc2.wait.side_effect = subprocess.TimeoutExpired(["bin"], 1.0)
      watch_seq = [
        {"a.sp": 1.0},
        {"a.sp": 1.0},
        {"a.sp": 2.0},
        {"a.sp": 3.0},
      ]
      sleep_calls = 0

      def fake_sleep(_sec: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls >= 4:
          raise KeyboardInterrupt()

      with (
        mock.patch(
          "sapphire.cli.sapphire._collect_sp_watch_files",
          side_effect=watch_seq,
        ),
        mock.patch(
          "sapphire.cli.native_target.subprocess.Popen",
          side_effect=[proc1, proc2],
        ),
        mock.patch(
          "sapphire.cli.native_target.compile_native_file",
          side_effect=[out_path, SapphireTranspileError("edit error")],
        ),
        mock.patch(
          "sapphire.cli.native_target.time.sleep", side_effect=fake_sleep
        ),
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(io.StringIO()),
        self.assertRaises(SystemExit) as dev_exit,
      ):
        _run_native_dev_watcher(
          str(sp_file), out_path, release=False, verbose=False
        )
      self.assertEqual(dev_exit.exception.code, 0)
      proc1.kill.assert_called_once()
      proc2.kill.assert_called_once()

      # 5. `run_native_command --dev` delegates to `_run_native_dev_watcher`.
      with (
        mock.patch(
          "sapphire.cli.native_target.compile_native_file",
          return_value=out_path,
        ),
        mock.patch(
          "sapphire.cli.native_target._run_native_dev_watcher"
        ) as dev_mock,
      ):
        run_native_command(
          SimpleNamespace(
            source=str(sp_file),
            output=out_path,
            target="native",
            release=False,
            dev=True,
            verbose=False,
          )
        )
      dev_mock.assert_called_once()

  def test_phase1_cli_security_and_harness_guards(self) -> None:
    from sapphire.cli.native_target import _verify_native_test_stdout
    from sapphire.cli.test_lua_harness import _escape_lua_string
    from sapphire.common.errors import SapphireTranspileError

    # 1. `_escape_lua_string` escapes newlines, CR, and NUL bytes.
    escaped = _escape_lua_string('a\\b"c\nd\re\0f')
    self.assertEqual(escaped, 'a/b\\"c\\nd\\re\\0f')

    # 2. `_verify_native_test_stdout` rejects empty/unmatched JSON output.
    self.assertIsNone(_verify_native_test_stdout('{"t1": 1}\n', "t1"))
    self.assertIsNotNone(_verify_native_test_stdout("{}\n", "t1"))
    self.assertIsNotNone(_verify_native_test_stdout("not json\n", "t1"))

    # 3. `run_native_command` resolves bare relative `-o` before execution.
    with tempfile.TemporaryDirectory() as tmp:
      sp_file = Path(tmp) / "rel.sp"
      sp_file.write_text("func main() {}\n", encoding="utf-8")
      seen_cmds: list[list[str]] = []

      def fake_run(cmd: list[str]) -> SimpleNamespace:
        seen_cmds.append(cmd)
        return SimpleNamespace(returncode=0)

      with (
        mock.patch(
          "sapphire.cli.native_target.compile_native_file",
          return_value="bare_bin_name",
        ),
        mock.patch(
          "sapphire.cli.native_target.subprocess.run", side_effect=fake_run
        ),
        self.assertRaises(SystemExit) as exit_ctx,
      ):
        run_native_command(
          SimpleNamespace(
            source=str(sp_file),
            output="bare_bin_name",
            target="native",
            release=False,
            dev=False,
            verbose=False,
          )
        )
      self.assertEqual(exit_ctx.exception.code, 0)
      self.assertEqual(seen_cmds, [[str(Path("bare_bin_name").resolve())]])

      # 4. `run_tests --json` handles native toolchain failure cleanly.
      sp1 = Path(tmp) / "f1_test.sp"
      sp2 = Path(tmp) / "f2_test.sp"
      sp1.write_text("@test func test_a(): int { return 1; }\n", encoding="utf-8")
      sp2.write_text("@test func test_b(): int { return 2; }\n", encoding="utf-8")
      out_buf = io.StringIO()
      with (
        mock.patch(
          "sapphire.cli.native_target.resolve_native_toolchain",
          side_effect=SapphireTranspileError("missing cargo"),
        ),
        contextlib.redirect_stdout(out_buf),
      ):
        rc = run_tests([str(sp1), str(sp2)], target="native", json_output=True)
      self.assertEqual(rc, 1)
      payload = json.loads(out_buf.getvalue())
      self.assertFalse(payload["ok"])
      self.assertIn("missing cargo", payload["errors"][0]["message"])

      # 5. Non-JSON native toolchain failure writes to stderr and returns 1.
      err_buf = io.StringIO()
      with (
        mock.patch(
          "sapphire.cli.native_target.resolve_native_toolchain",
          side_effect=SapphireTranspileError("missing clang"),
        ),
        contextlib.redirect_stderr(err_buf),
      ):
        rc_err = run_tests(
          [str(sp1), str(sp2)], target="native", json_output=False
        )
      self.assertEqual(rc_err, 1)
      self.assertIn("missing clang", err_buf.getvalue())

      # 6. Multiline JSON parsing fallback and empty-stderr / missing-test fail.
      from sapphire.cli.native_target import (
        _run_native_test_cases,
        _verify_native_test_stdout,
      )

      self.assertIsNone(
        _verify_native_test_stdout('{\n  "test_a": 1\n}', "test_a")
      )

      records: list[dict[str, object]] = []
      with (
        mock.patch(
          "sapphire.cli.native_target.subprocess.run",
          side_effect=[
            subprocess.CompletedProcess(["bin"], 1, "", ""),
            subprocess.CompletedProcess(["bin"], 0, "{}", ""),
          ],
        ),
        contextlib.redirect_stdout(io.StringIO()),
      ):
        passed_n, failed_n, errs = _run_native_test_cases(
          str(Path(tmp) / "fake_bin"),
          ["test_a", "test_b"],
          str(sp1),
          tmp,
          records,
        )
      self.assertEqual((passed_n, failed_n), (0, 2))
      self.assertEqual(len(records), 2)
      self.assertIn("exited with code 1", errs[0])
      self.assertIn("did not execute 'test_b'", errs[1])


if __name__ == "__main__":
  unittest.main()
