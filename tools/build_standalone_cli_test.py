"""Unit tests for tools/build_standalone_cli.py."""

from __future__ import annotations

import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from tools.build_standalone_cli import (
  archive_filename,
  build_and_package,
  build_pyinstaller_command,
  extract_and_locate_binary,
  main,
  package_standalone_archive,
  smoke_test_binary,
)


class BuildStandaloneCliTest(unittest.TestCase):
  """Verifies PyInstaller command construction, archiving, and smoke checks."""

  def test_archive_filename(self):
    self.assertEqual(
      archive_filename("v0.2.1", "linux-x86_64", "tar.gz"),
      "sapphire-cli-v0.2.1-linux-x86_64.tar.gz",
    )
    self.assertEqual(
      archive_filename("v0.2.1", "windows-x86_64", "zip"),
      "sapphire-cli-v0.2.1-windows-x86_64.zip",
    )

  def test_build_pyinstaller_command_includes_data_and_hidden_imports(self):
    repo = Path("/repo")
    cmd = build_pyinstaller_command(
      repo_root=repo,
      dist_dir=Path("/tmp/dist"),
      work_dir=Path("/tmp/work"),
      spec_dir=Path("/tmp/spec"),
      data_sep=";",
      python_executable="python3",
    )
    self.assertEqual(cmd[:5], ["python3", "-m", "PyInstaller", "--onedir", "--name"])
    self.assertIn(f"{repo / 'sapphire' / 'lib'};sapphire/lib", cmd)
    self.assertIn(
      f"{repo / 'sapphire' / 'code_gen' / 'runtime'};sapphire/code_gen/runtime",
      cmd,
    )
    self.assertIn("sapphire.lsp.server", cmd)
    self.assertEqual(cmd[-1], str(repo / "sapphire" / "__main__.py"))

  def test_package_and_extract_tar_and_zip(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      bundle = root / "bundle"
      (bundle / "_internal").mkdir(parents=True)
      (bundle / "sapphire").write_text("#!/bin/sh\n", encoding="utf-8")
      (bundle / "_internal" / "data.txt").write_text("ok", encoding="utf-8")
      lic = root / "LICENSE"
      lic.write_text("Apache-2.0\n", encoding="utf-8")

      # tar.gz round-trip
      tar_arch = package_standalone_archive(
        bundle_dir=bundle,
        license_path=lic,
        out_dir=root / "out",
        tag="v0.2.1",
        target_label="linux-x86_64",
        archive_format="tar.gz",
      )
      self.assertTrue(tar_arch.is_file())
      with tarfile.open(tar_arch, "r:gz") as tf:
        names = tf.getnames()
      self.assertIn("sapphire/sapphire", names)
      self.assertIn("sapphire/LICENSE", names)
      extracted_bin = extract_and_locate_binary(tar_arch, root / "ext_tar")
      self.assertEqual(extracted_bin.name, "sapphire")

      # zip round-trip (Windows layout)
      (bundle / "sapphire").unlink()
      (bundle / "sapphire.exe").write_text("MZ", encoding="utf-8")
      zip_arch = package_standalone_archive(
        bundle_dir=bundle,
        license_path=lic,
        out_dir=root / "out",
        tag="v0.2.1",
        target_label="windows-x86_64",
        archive_format="zip",
      )
      self.assertTrue(zip_arch.is_file())
      with zipfile.ZipFile(zip_arch, "r") as zf:
        znames = zf.namelist()
      self.assertIn("sapphire/sapphire.exe", znames)
      self.assertIn("sapphire/LICENSE", znames)
      extracted_exe = extract_and_locate_binary(zip_arch, root / "ext_zip")
      self.assertEqual(extracted_exe.name, "sapphire.exe")

      # Missing bundle dir raises FileNotFoundError
      with self.assertRaises(FileNotFoundError):
        package_standalone_archive(
          bundle_dir=root / "missing",
          license_path=lic,
          out_dir=root / "out",
          tag="v0.2.1",
          target_label="linux-x86_64",
          archive_format="tar.gz",
        )

      # Archive without binary raises FileNotFoundError
      empty_zip = root / "empty.zip"
      with zipfile.ZipFile(empty_zip, "w") as zf:
        zf.writestr("sapphire/README.txt", "none")
      with self.assertRaises(FileNotFoundError):
        extract_and_locate_binary(empty_zip, root / "ext_empty")

  def test_smoke_test_binary_success_and_error_paths(self):
    def fake_run(cmd, cwd, env, capture_output, text, check):
      self.assertNotIn("PYTHONPATH", env)
      self.assertNotIn("SAPPHIRE_LIB_DIR", env)
      if cmd[1] == "--version":
        return subprocess.CompletedProcess(cmd, 0, stdout="sapphire 0.2.1\n", stderr="")
      if cmd[1] == "check":
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}\n', stderr="")
      if cmd[1] == "build":
        out_main = Path(cmd[cmd.index("-o") + 1])
        out_dir = out_main.parent
        out_main.write_text("-- main", encoding="utf-8")
        (out_dir / "main.lua.map").write_text("{}", encoding="utf-8")
        (out_dir / "_sapphire_runtime.lua").write_text("", encoding="utf-8")
        love_lib = out_dir / "lib" / "love2d"
        love_lib.mkdir(parents=True, exist_ok=True)
        (love_lib / "enums.lua").write_text("", encoding="utf-8")
        (love_lib / "thread.lua").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="Built\n", stderr="")
      if cmd[1] == "lsp":
        return subprocess.CompletedProcess(cmd, 0, stdout="usage\n", stderr="")
      if cmd[1] == "run":
        return subprocess.CompletedProcess(cmd, 0, stdout="42\n", stderr="")
      raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
      patch("subprocess.run", side_effect=fake_run),
      patch("shutil.which", return_value="/usr/bin/lua5.1"),
    ):
      smoke_test_binary(Path("/fake/sapphire"), require_lua=True)

    # Error path: non-zero exit
    with patch(
      "subprocess.run",
      return_value=subprocess.CompletedProcess(["x"], 1, stdout="", stderr="boom"),
    ):
      with self.assertRaises(RuntimeError):
        smoke_test_binary(Path("/fake/sapphire"))

    # Error path: unexpected --version output
    with patch(
      "subprocess.run",
      return_value=subprocess.CompletedProcess(["x"], 0, stdout="unknown\n", stderr=""),
    ):
      with self.assertRaises(RuntimeError):
        smoke_test_binary(Path("/fake/sapphire"))

    # Error path: check --json returns ok=false
    def bad_check(cmd, **kwargs):
      if cmd[1] == "--version":
        return subprocess.CompletedProcess(cmd, 0, stdout="sapphire 0.2.1\n", stderr="")
      return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": false}\n', stderr="")

    with patch("subprocess.run", side_effect=bad_check):
      with self.assertRaises(RuntimeError):
        smoke_test_binary(Path("/fake/sapphire"))

    # Error path: missing build artifact
    def missing_artifact(cmd, **kwargs):
      if cmd[1] == "--version":
        return subprocess.CompletedProcess(cmd, 0, stdout="sapphire 0.2.1\n", stderr="")
      if cmd[1] == "check":
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}\n', stderr="")
      return subprocess.CompletedProcess(cmd, 0, stdout="Built\n", stderr="")

    with patch("subprocess.run", side_effect=missing_artifact):
      with self.assertRaises(RuntimeError):
        smoke_test_binary(Path("/fake/sapphire"))

    # Error path: wrong Lua run output
    def bad_lua_out(cmd, cwd, env, capture_output, text, check):
      res = fake_run(cmd, cwd, env, capture_output, text, check)
      if cmd[1] == "run":
        return subprocess.CompletedProcess(cmd, 0, stdout="99\n", stderr="")
      return res

    with (
      patch("subprocess.run", side_effect=bad_lua_out),
      patch("shutil.which", return_value="/usr/bin/lua5.1"),
    ):
      with self.assertRaises(RuntimeError):
        smoke_test_binary(Path("/fake/sapphire"), require_lua=True)

  def test_build_and_package_and_main_cli(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      (root / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")

      def fake_pyinstaller(cmd, cwd, check):
        dist_dir = Path(cmd[cmd.index("--distpath") + 1])
        bundle = dist_dir / "sapphire"
        bundle.mkdir(parents=True)
        (bundle / "sapphire").write_text("#!/bin/sh\n", encoding="utf-8")
        return MagicMock(returncode=0)

      with patch("subprocess.run", side_effect=fake_pyinstaller):
        arch = build_and_package(
          tag="v0.2.1",
          target_label="linux-x86_64",
          out_dir=root / "dist",
          archive_format="tar.gz",
          repo_root=root,
        )
      self.assertTrue(arch.is_file())

      with (
        patch("tools.build_standalone_cli.build_and_package", return_value=arch),
        patch("builtins.print"),
      ):
        self.assertEqual(
          main(["build", "--tag", "v0.2.1", "--target-label", "linux-x86_64"]),
          0,
        )

      with (
        patch("tools.build_standalone_cli.smoke_test_binary") as mock_smoke,
        patch("builtins.print"),
      ):
        self.assertEqual(main(["smoke-test", "--archive", str(arch)]), 0)
        mock_smoke.assert_called_once()


if __name__ == "__main__":
  unittest.main()
