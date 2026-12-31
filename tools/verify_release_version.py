"""Validates release tag and version metadata across Sapphire packages.

Used by `.github/workflows/release.yml` to verify that a release tag matches
`pyproject.toml`, `compiler/Cargo.toml`, and the CLI fallback version in
`sapphire/cli/sapphire.py`, and determines whether the VS Code extension
`.vsix` should be attached to the GitHub Release.
"""

from __future__ import annotations

import ast
import json
import os
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(slots=True)
class ReleaseValidationResult:
  """Validated release metadata written to `GITHUB_OUTPUT`."""

  tag: str
  attach_vsix: bool
  is_dry_run: bool
  vscode_version: str


def extract_cli_fallback_version(cli_path: Path) -> str | None:
  """Extracts the fallback string returned by `_get_cli_version()` via AST."""
  cli_tree = ast.parse(cli_path.read_text(encoding="utf-8"))
  for node in cli_tree.body:
    if isinstance(node, ast.FunctionDef) and node.name == "_get_cli_version":
      for sub in ast.walk(node):
        if isinstance(sub, ast.ExceptHandler):
          for stmt in sub.body:
            if (
              isinstance(stmt, ast.Return)
              and isinstance(stmt.value, ast.Constant)
              and isinstance(stmt.value.value, str)
            ):
              return stmt.value.value
  return None


def validate_release_metadata(
  *,
  event_name: str,
  input_tag: str = "",
  input_dry_run: str = "true",
  ref_name: str = "",
  repo_root: Path = _REPO_ROOT,
) -> ReleaseValidationResult:
  """Validates release tag/version consistency across all repo manifests.

  Raises `ValueError` with an actionable error message on any mismatch.
  """
  tag_input = input_tag.strip()
  dry_run_flag = input_dry_run.strip().lower()
  ref = ref_name.strip()

  if event_name == "workflow_dispatch":
    if not tag_input:
      raise ValueError(
        "Error: workflow_dispatch requires a non-empty 'tag' input "
        "(e.g. v0.2.0)."
      )
    tag = tag_input
    is_dry_run = dry_run_flag != "false"
  else:
    tag = ref
    is_dry_run = False

  if not tag.startswith("v"):
    raise ValueError(
      f"Error: release tag '{tag}' must start with 'v' (e.g. v0.2.0)."
    )

  with (repo_root / "pyproject.toml").open("rb") as fh:
    pyproject_version = str(tomllib.load(fh)["project"]["version"])
  expected_tag = f"v{pyproject_version}"
  if tag != expected_tag:
    raise ValueError(
      f"Error: release tag '{tag}' does not match pyproject.toml "
      f"version '{pyproject_version}' (expected '{expected_tag}')."
    )

  with (repo_root / "compiler" / "Cargo.toml").open("rb") as fh:
    cargo_version = str(tomllib.load(fh)["workspace"]["package"]["version"])
  if cargo_version != pyproject_version:
    raise ValueError(
      f"Error: compiler/Cargo.toml workspace version '{cargo_version}' "
      f"does not match pyproject.toml version '{pyproject_version}'."
    )

  vscode_pkg = json.loads(
    (repo_root / "tools" / "vscode-extension" / "package.json").read_text(
      encoding="utf-8"
    )
  )
  vscode_version = str(vscode_pkg.get("version", "")).strip()
  if not vscode_version or len(vscode_version.split(".")) < 3:
    raise ValueError(
      "Error: tools/vscode-extension/package.json has invalid version "
      f"'{vscode_version}'."
    )
  attach_vsix = vscode_version == pyproject_version

  cli_fallback = extract_cli_fallback_version(
    repo_root / "sapphire" / "cli" / "sapphire.py"
  )
  if cli_fallback != pyproject_version:
    raise ValueError(
      f"Error: sapphire/cli/sapphire.py fallback version '{cli_fallback}' "
      f"does not match pyproject.toml version '{pyproject_version}'."
    )

  return ReleaseValidationResult(
    tag=tag,
    attach_vsix=attach_vsix,
    is_dry_run=is_dry_run,
    vscode_version=vscode_version,
  )


def main(repo_root: Path = _REPO_ROOT) -> int:
  """Reads GitHub Actions env vars, validates versions, and writes output."""
  try:
    result = validate_release_metadata(
      event_name=os.environ["EVENT_NAME"],
      input_tag=os.environ.get("INPUT_TAG", ""),
      input_dry_run=os.environ.get("INPUT_DRY_RUN", "true"),
      ref_name=os.environ.get("REF_NAME", ""),
      repo_root=repo_root,
    )
  except (KeyError, ValueError) as exc:
    print(str(exc), file=sys.stderr)
    return 1

  attach_str = "true" if result.attach_vsix else "false"
  dry_run_str = "true" if result.is_dry_run else "false"
  github_output = os.environ.get("GITHUB_OUTPUT")
  if github_output:
    with Path(github_output).open("a", encoding="utf-8") as out:
      out.write(f"tag={result.tag}\n")
      out.write(f"attach_vsix={attach_str}\n")
      out.write(f"is_dry_run={dry_run_str}\n")
  print(
    f"Validated release tag {result.tag} against pyproject.toml, "
    f"compiler/Cargo.toml, and CLI fallback "
    f"(VS Code extension version={result.vscode_version}, "
    f"attach_vsix={attach_str}, dry_run={dry_run_str})."
  )
  return 0


if __name__ == "__main__":
  sys.exit(main())
