"""Builds and smoke-tests zero-Python standalone Sapphire CLI archives.

Packages Sapphire's CLI, static analyzer, Python/Lua transpilers, standard
library (`sapphire/lib/`), runtime templates (`sapphire/code_gen/runtime/`),
and LSP server into a PyInstaller `--onedir` archive so Love2D and Lua users
can run `sapphire` without installing Python 3.12+.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent

_HIDDEN_IMPORTS = (
  "sapphire.cli.native_target",
  "sapphire.cli.test_lua_harness",
  "sapphire.cli.test_runner",
  "sapphire.code_gen.lua_transpiler",
  "sapphire.code_gen.native_backend",
  "sapphire.code_gen.python_transpiler",
  "sapphire.common.error_codes",
  "sapphire.lsp.server",
)


def archive_filename(tag: str, target_label: str, archive_format: str) -> str:
  """Returns the canonical release archive filename for a target platform."""
  ext = "zip" if archive_format == "zip" else "tar.gz"
  return f"sapphire-cli-{tag}-{target_label}.{ext}"


def build_pyinstaller_command(
  *,
  repo_root: Path,
  dist_dir: Path,
  work_dir: Path,
  spec_dir: Path,
  data_sep: str = os.pathsep,
  python_executable: str = sys.executable,
) -> list[str]:
  """Constructs the deterministic PyInstaller `--onedir` invocation."""
  lib_src = repo_root / "sapphire" / "lib"
  rt_src = repo_root / "sapphire" / "code_gen" / "runtime"
  entry = repo_root / "sapphire" / "__main__.py"
  cmd = [
    python_executable,
    "-m",
    "PyInstaller",
    "--onedir",
    "--name",
    "sapphire",
    "--noconfirm",
    "--clean",
    "--distpath",
    str(dist_dir),
    "--workpath",
    str(work_dir),
    "--specpath",
    str(spec_dir),
    "--copy-metadata",
    "sapphire-lang",
    "--add-data",
    f"{lib_src}{data_sep}sapphire/lib",
    "--add-data",
    f"{rt_src}{data_sep}sapphire/code_gen/runtime",
  ]
  for mod in _HIDDEN_IMPORTS:
    cmd.extend(["--hidden-import", mod])
  cmd.append(str(entry))
  return cmd


def package_standalone_archive(
  *,
  bundle_dir: Path,
  license_path: Path,
  out_dir: Path,
  tag: str,
  target_label: str,
  archive_format: str,
) -> Path:
  """Packages the PyInstaller `--onedir` bundle and LICENSE into an archive."""
  if not bundle_dir.is_dir():
    raise FileNotFoundError(
      f"PyInstaller bundle directory not found: {bundle_dir}"
    )
  out_dir.mkdir(parents=True, exist_ok=True)
  if license_path.is_file():
    shutil.copy2(license_path, bundle_dir / "LICENSE")
  archive_path = out_dir / archive_filename(tag, target_label, archive_format)
  if archive_format == "zip":
    with zipfile.ZipFile(
      archive_path, "w", compression=zipfile.ZIP_DEFLATED
    ) as zf:
      for item in sorted(bundle_dir.rglob("*")):
        if item.is_file():
          arcname = Path("sapphire") / item.relative_to(bundle_dir)
          zf.write(item, arcname.as_posix())
  else:
    with tarfile.open(archive_path, "w:gz") as tf:
      tf.add(bundle_dir, arcname="sapphire")
  return archive_path


def extract_and_locate_binary(archive_path: Path, extract_dir: Path) -> Path:
  """Extracts a standalone CLI archive and returns the executable path."""
  extract_dir.mkdir(parents=True, exist_ok=True)
  if archive_path.suffix == ".zip":
    with zipfile.ZipFile(archive_path, "r") as zf:
      zf.extractall(extract_dir)
  else:
    with tarfile.open(archive_path, "r:gz") as tf:
      tf.extractall(extract_dir, filter="data")
  for candidate in (
    extract_dir / "sapphire" / "sapphire.exe",
    extract_dir / "sapphire" / "sapphire",
  ):
    if candidate.is_file():
      return candidate
  raise FileNotFoundError(
    f"Could not locate sapphire executable inside {archive_path}"
  )


def _run_checked(
  cmd: list[str], *, cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
  """Runs *cmd* and raises RuntimeError with captured output on failure."""
  proc = subprocess.run(
    cmd, cwd=str(cwd), env=env, capture_output=True, text=True, check=False
  )
  if proc.returncode != 0:
    raise RuntimeError(
      f"Command failed ({proc.returncode}): {' '.join(cmd)}\n"
      f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
  return proc


def _smoke_check_hello(
  binary_path: Path, work: Path, env: dict[str, str], *, require_lua: bool
) -> None:
  """Verifies `check --json` and optional Lua execution on a std.math file."""
  hello_sp = work / "hello.sp"
  hello_sp.write_text(
    'import std.math;\nfunc main() { print(f"{math.abs(-42)}"); }\n',
    encoding="utf-8",
  )
  chk_res = _run_checked(
    [str(binary_path), "check", str(hello_sp), "--json"], cwd=work, env=env
  )
  payload = json.loads(chk_res.stdout)
  if not payload.get("ok"):
    raise RuntimeError(f"sapphire check --json reported errors: {payload}")

  # Exercise Lua execution whenever a Lua 5.1/LuaJIT interpreter is present
  # (or fail fast on Linux CI where Lua 5.1 is explicitly installed).
  has_lua = bool(
    shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua")
  )
  if has_lua or require_lua:
    lua_res = _run_checked(
      [str(binary_path), "run", str(hello_sp), "-t", "lua"], cwd=work, env=env
    )
    if lua_res.stdout.strip() != "42":
      raise RuntimeError(f"Unexpected Lua run output: {lua_res.stdout!r}")


def _smoke_check_love2d_build(
  binary_path: Path, work: Path, env: dict[str, str]
) -> None:
  """Verifies bundled `lib.love2d.*` and runtime templates emit cleanly."""
  love_sp = work / "game.sp"
  love_sp.write_text(
    "import lib.love2d.enums;\n"
    "import lib.love2d.love2d;\n"
    "import lib.love2d.thread;\n"
    "@extern var love: love2d.Love;\n"
    '@export("love.load")\n'
    "func load() {\n"
    '  let ch: thread.Channel = love.thread.getChannel("jobs");\n'
    "  let _ = ch.getCount();\n"
    "}\n",
    encoding="utf-8",
  )
  love_out = work / "love_out"
  love_out.mkdir()
  _run_checked(
    [
      str(binary_path),
      "build",
      str(love_sp),
      "-t",
      "love2d",
      "-o",
      str(love_out / "main.lua"),
      "--dev",
    ],
    cwd=work,
    env=env,
  )
  required_outputs = (
    love_out / "main.lua",
    love_out / "main.lua.map",
    love_out / "_sapphire_runtime.lua",
    love_out / "lib" / "love2d" / "enums.lua",
    love_out / "lib" / "love2d" / "thread.lua",
  )
  for expected in required_outputs:
    if not expected.is_file():
      raise RuntimeError(f"Expected build artifact missing: {expected}")


def smoke_test_binary(
  binary_path: Path, *, require_lua: bool = False
) -> None:
  """Verifies an unpacked standalone CLI binary in a clean temp directory."""
  # Strip dev/repo path env vars so the frozen binary must resolve its own
  # bundled `sapphire/lib/` and `sapphire/code_gen/runtime/` assets.
  env = {
    k: v
    for k, v in os.environ.items()
    if k not in ("PYTHONPATH", "SAPPHIRE_LIB_DIR", "LUA_PATH")
  }
  with tempfile.TemporaryDirectory(prefix="sapphire_cli_smoke_") as tmp:
    work = Path(tmp)
    ver_res = _run_checked([str(binary_path), "--version"], cwd=work, env=env)
    if "sapphire" not in ver_res.stdout.lower():
      raise RuntimeError(f"Unexpected --version output: {ver_res.stdout!r}")
    _smoke_check_hello(binary_path, work, env, require_lua=require_lua)
    _smoke_check_love2d_build(binary_path, work, env)
    _run_checked([str(binary_path), "lsp", "--help"], cwd=work, env=env)


def build_and_package(
  *,
  tag: str,
  target_label: str,
  out_dir: Path,
  archive_format: str,
  repo_root: Path = _REPO_ROOT,
) -> Path:
  """Runs PyInstaller and packages the resulting standalone CLI archive."""
  with tempfile.TemporaryDirectory(prefix="sapphire_pyinstaller_") as tmp:
    tmp_path = Path(tmp)
    dist_dir = tmp_path / "dist"
    work_dir = tmp_path / "work"
    spec_dir = tmp_path / "spec"
    cmd = build_pyinstaller_command(
      repo_root=repo_root,
      dist_dir=dist_dir,
      work_dir=work_dir,
      spec_dir=spec_dir,
    )
    subprocess.run(cmd, cwd=str(repo_root), check=True)
    return package_standalone_archive(
      bundle_dir=dist_dir / "sapphire",
      license_path=repo_root / "LICENSE",
      out_dir=out_dir,
      tag=tag,
      target_label=target_label,
      archive_format=archive_format,
    )


def main(argv: list[str] | None = None) -> int:
  """CLI entrypoint for building and smoke-testing standalone CLI archives."""
  parser = argparse.ArgumentParser(
    description="Build or smoke-test standalone Sapphire CLI archives."
  )
  sub = parser.add_subparsers(dest="command", required=True)

  build_p = sub.add_parser("build", help="Build and package standalone CLI")
  build_p.add_argument("--tag", required=True, help="Release tag (e.g. v0.2.1)")
  build_p.add_argument(
    "--target-label",
    required=True,
    help="Target label (e.g. linux-x86_64, macos-arm64, windows-x86_64)",
  )
  build_p.add_argument(
    "--out-dir", default="standalone-dist", help="Output directory for archive"
  )
  build_p.add_argument(
    "--format",
    choices=("tar.gz", "zip"),
    default="zip" if sys.platform == "win32" else "tar.gz",
    help="Archive format",
  )

  smoke_p = sub.add_parser(
    "smoke-test", help="Extract and smoke-test a standalone CLI archive"
  )
  smoke_p.add_argument("--archive", required=True, help="Path to archive")
  smoke_p.add_argument(
    "--require-lua",
    action="store_true",
    help="Fail if no Lua interpreter is found on PATH",
  )

  args = parser.parse_args(argv)
  if args.command == "build":
    archive = build_and_package(
      tag=args.tag,
      target_label=args.target_label,
      out_dir=Path(args.out_dir),
      archive_format=args.format,
    )
    print(f"Packaged standalone CLI archive: {archive}")
    return 0

  with tempfile.TemporaryDirectory(prefix="sapphire_extract_") as tmp:
    binary = extract_and_locate_binary(Path(args.archive), Path(tmp))
    smoke_test_binary(binary, require_lua=args.require_lua)
    print(f"Standalone CLI smoke test passed: {binary.name}")
  return 0


if __name__ == "__main__":  # pragma: no cover
  raise SystemExit(main())
