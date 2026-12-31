"""Unit tests for tools/verify_release_version.py."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.verify_release_version import (
  extract_cli_fallback_version,
  main,
  validate_release_metadata,
)


def _write_fake_repo(
  root: Path,
  *,
  py_ver: str = "0.2.1",
  cargo_ver: str = "0.2.1",
  vscode_ver: str = "0.1.0",
  cli_ver: str = "0.2.1",
) -> None:
  (root / "pyproject.toml").write_text(
    f'[project]\nname = "sapphire-lang"\nversion = "{py_ver}"\n',
    encoding="utf-8",
  )
  (root / "compiler").mkdir(parents=True, exist_ok=True)
  (root / "compiler" / "Cargo.toml").write_text(
    f'[workspace.package]\nversion = "{cargo_ver}"\n',
    encoding="utf-8",
  )
  vsc_dir = root / "tools" / "vscode-extension"
  vsc_dir.mkdir(parents=True, exist_ok=True)
  (vsc_dir / "package.json").write_text(
    json.dumps({"name": "sapphire", "version": vscode_ver}),
    encoding="utf-8",
  )
  cli_dir = root / "sapphire" / "cli"
  cli_dir.mkdir(parents=True, exist_ok=True)
  (cli_dir / "sapphire.py").write_text(
    "def _get_cli_version():\n"
    "  try:\n"
    "    return 'x'\n"
    "  except Exception:\n"
    f'    return "{cli_ver}"\n',
    encoding="utf-8",
  )


class VerifyReleaseVersionTest(unittest.TestCase):
  def test_real_repo_manifests_are_consistent(self) -> None:
    import tomllib

    repo_root = Path(__file__).resolve().parent.parent
    with (repo_root / "pyproject.toml").open("rb") as fh:
      ver = tomllib.load(fh)["project"]["version"]
    res = validate_release_metadata(
      event_name="push", ref_name=f"v{ver}", repo_root=repo_root
    )
    self.assertEqual(res.tag, f"v{ver}")
    self.assertFalse(res.is_dry_run)

  def test_validates_push_and_workflow_dispatch_and_vsix_flag(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      _write_fake_repo(root, vscode_ver="0.2.1")
      res = validate_release_metadata(
        event_name="workflow_dispatch",
        input_tag="v0.2.1",
        input_dry_run="true",
        repo_root=root,
      )
      self.assertEqual(res.tag, "v0.2.1")
      self.assertTrue(res.attach_vsix)
      self.assertTrue(res.is_dry_run)

      res_live = validate_release_metadata(
        event_name="workflow_dispatch",
        input_tag="v0.2.1",
        input_dry_run="false",
        repo_root=root,
      )
      self.assertFalse(res_live.is_dry_run)

  def test_rejects_mismatched_and_invalid_inputs(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      _write_fake_repo(root)

      with self.assertRaisesRegex(ValueError, "non-empty 'tag'"):
        validate_release_metadata(
          event_name="workflow_dispatch", input_tag="", repo_root=root
        )
      with self.assertRaisesRegex(ValueError, "must start with 'v'"):
        validate_release_metadata(
          event_name="push", ref_name="0.2.1", repo_root=root
        )
      with self.assertRaisesRegex(ValueError, "does not match pyproject.toml"):
        validate_release_metadata(
          event_name="push", ref_name="v0.9.9", repo_root=root
        )

      _write_fake_repo(root, cargo_ver="0.1.0")
      with self.assertRaisesRegex(ValueError, "Cargo.toml"):
        validate_release_metadata(
          event_name="push", ref_name="v0.2.1", repo_root=root
        )

      _write_fake_repo(root, vscode_ver="bad")
      with self.assertRaisesRegex(ValueError, "invalid version"):
        validate_release_metadata(
          event_name="push", ref_name="v0.2.1", repo_root=root
        )

      _write_fake_repo(root, cli_ver="0.0.0")
      with self.assertRaisesRegex(ValueError, "fallback version"):
        validate_release_metadata(
          event_name="push", ref_name="v0.2.1", repo_root=root
        )

  def test_extract_cli_fallback_version_missing_returns_none(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      p = Path(tmp) / "sapphire.py"
      p.write_text("x = 1\n", encoding="utf-8")
      self.assertIsNone(extract_cli_fallback_version(p))

  def test_main_writes_github_output_and_handles_errors(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      _write_fake_repo(root)
      gh_out = root / "gh_output.txt"
      env = {
        "EVENT_NAME": "push",
        "REF_NAME": "v0.2.1",
        "GITHUB_OUTPUT": str(gh_out),
      }
      with patch.dict(os.environ, env, clear=True):
        self.assertEqual(main(repo_root=root), 0)
      text = gh_out.read_text(encoding="utf-8")
      self.assertIn("tag=v0.2.1\n", text)
      self.assertIn("attach_vsix=false\n", text)
      self.assertIn("is_dry_run=false\n", text)

      with patch.dict(os.environ, {"EVENT_NAME": "push", "REF_NAME": "bad"}, clear=True):
        self.assertEqual(main(repo_root=root), 1)


if __name__ == "__main__":
  unittest.main()
