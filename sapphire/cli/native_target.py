"""Native LLVM AOT compilation, execution, and test runner support for the CLI.

Bridges Sapphire's Stage 1 Python frontend (`sapphire.mir.lower_file`) with
the Rust `sapphire-native` compiler binary and `libsapphire_runtime.a`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from sapphire.common.errors import SapphireError, SapphireTranspileError

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def default_native_output_path(
  source_file: str, *, emit_ll_only: bool = False
) -> str:
  """Returns the default output path for `-t native` or `-t llvm` builds."""
  stem = Path(source_file).with_suffix("")
  if emit_ll_only:
    return f"{stem}.ll"
  ext = ".exe" if sys.platform == "win32" else ""
  return f"{stem}{ext}"


def _find_prebuilt_toolchain(
  profile: str, repo_root: Path
) -> tuple[str | None, str | None]:
  """Locates prebuilt `sapphire-native` and `libsapphire_runtime.a` paths."""
  exe_ext = ".exe" if sys.platform == "win32" else ""
  env_bin = os.environ.get("SAPPHIRE_NATIVE_BIN", "").strip()
  env_rt = os.environ.get("SAPPHIRE_RUNTIME_LIB", "").strip()
  target_dir = repo_root / "compiler" / "target" / profile

  native_bin: str | None = None
  if env_bin and Path(env_bin).is_file():
    native_bin = env_bin
  elif (target_dir / f"sapphire-native{exe_ext}").is_file():
    native_bin = str(target_dir / f"sapphire-native{exe_ext}")
  else:
    path_bin = shutil.which("sapphire-native")
    if path_bin:
      native_bin = path_bin

  runtime_lib: str | None = None
  if env_rt and Path(env_rt).is_file():
    runtime_lib = env_rt
  elif (target_dir / "libsapphire_runtime.a").is_file():
    runtime_lib = str(target_dir / "libsapphire_runtime.a")

  return native_bin, runtime_lib


def resolve_native_toolchain(
  *,
  release: bool = False,
  repo_root: Path | None = None,
  verbose: bool = False,
) -> tuple[str, str | None]:
  """Returns `(sapphire_native_bin, runtime_staticlib)`, building if needed."""
  root = repo_root or _REPO_ROOT
  profile = "release" if release else "debug"
  native_bin, runtime_lib = _find_prebuilt_toolchain(profile, root)

  # When running from a source checkout, build missing Rust artifacts so
  # `sapphire build -t native [--release]` works out of the box.
  manifest = root / "compiler" / "Cargo.toml"
  needs_build = native_bin is None or (
    manifest.is_file() and runtime_lib is None
  )
  if needs_build and manifest.is_file():
    cargo_bin = shutil.which("cargo")
    if not cargo_bin:
      raise SapphireTranspileError(
        "Rust toolchain ('cargo') not found in PATH; install Rust or set "
        "SAPPHIRE_NATIVE_BIN and SAPPHIRE_RUNTIME_LIB."
      )
    cmd = [cargo_bin, "build", "--manifest-path", str(manifest)]
    if release:
      cmd.append("--release")
    cmd.extend(["-p", "sapphire-runtime", "-p", "sapphire-native"])
    if verbose:
      print(f"[Sapphire Native] Building Rust toolchain ({profile})...")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
      err_detail = (res.stderr or res.stdout).strip()
      raise SapphireTranspileError(
        f"Failed to build sapphire-native ({profile}):\n{err_detail}"
      )
    native_bin, runtime_lib = _find_prebuilt_toolchain(profile, root)

  if not native_bin:
    raise SapphireTranspileError(
      "Native compiler binary 'sapphire-native' not found. Build it with "
      "`cargo build --manifest-path compiler/Cargo.toml -p sapphire-runtime "
      "-p sapphire-native` or set SAPPHIRE_NATIVE_BIN."
    )
  return native_bin, runtime_lib


def prebuild_native_toolchain_for_tests(
  *,
  target: str,
  release: bool,
  json_output: bool,
  start_time: float,
) -> int | None:
  """Pre-builds the native toolchain for `sapphire test`."""
  import json

  try:
    resolve_native_toolchain(release=release)
  except SapphireError as err:
    if json_output:
      print(
        json.dumps(
          {
            "ok": False,
            "target": target,
            "passed": 0,
            "failed": 1,
            "duration_sec": round(time.time() - start_time, 4),
            "tests": [],
            "errors": [{"file": "<toolchain>", "message": str(err)}],
          },
          indent=2,
        )
      )
    else:
      print(f"Error: {err}", file=sys.stderr)
    return 1
  return None


def compile_native_file(
  source_file: str,
  output_file: str | None = None,
  *,
  release: bool = False,
  emit_ll_only: bool = False,
  emit_test: bool = False,
  verbose: bool = False,
) -> str:
  """Lowers *source_file* to MIR and compiles an executable or `.ll` file."""
  from sapphire.mir.lowerer import MirLoweringError, lower_file
  from sapphire.mir.serializer import dumps_mir_json
  from sapphire.mir.verifier import MirVerificationError, assert_valid_mir

  out_path = output_file or default_native_output_path(
    source_file, emit_ll_only=emit_ll_only
  )
  Path(out_path).resolve().parent.mkdir(parents=True, exist_ok=True)

  try:
    program = lower_file(source_file)
    assert_valid_mir(program)
  except (MirLoweringError, MirVerificationError, OSError) as err:
    raise SapphireTranspileError(str(err)) from err

  native_bin, runtime_lib = resolve_native_toolchain(
    release=release, verbose=verbose
  )
  env = os.environ.copy()
  if runtime_lib:
    env["SAPPHIRE_RUNTIME_LIB"] = runtime_lib

  with tempfile.TemporaryDirectory(prefix="sapphire_native_mir_") as tmp_dir:
    mir_path = Path(tmp_dir) / f"{Path(source_file).stem}.smir.json"
    mir_path.write_text(dumps_mir_json(program), encoding="utf-8")

    # Emit textual LLVM 18 IR directly for `-t llvm` builds; otherwise invoke
    # `sapphire-native build` at `-O0` (fast debug) or `-O2` (`--release`).
    if emit_ll_only:
      cmd = [native_bin, "emit-ll"]
      if emit_test:
        cmd.append("--test")
      cmd.append(str(mir_path))
      res = subprocess.run(cmd, capture_output=True, text=True, env=env)
      if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise SapphireTranspileError(f"LLVM IR emission failed:\n{detail}")
      Path(out_path).write_text(res.stdout, encoding="utf-8")
      return out_path

    opt_level = "2" if release else "0"
    cmd = [
      native_bin,
      "build",
      str(mir_path),
      "-o",
      out_path,
      "--opt",
      opt_level,
    ]
    if emit_test:
      cmd.append("--test")
    if verbose:
      print(
        f"[Sapphire Native] Compiling {source_file} -> {out_path} "
        f"(-O{opt_level})"
      )
    res = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if res.returncode != 0:
      detail = (res.stderr or res.stdout).strip()
      raise SapphireTranspileError(f"Native compilation failed:\n{detail}")
    return out_path


def validate_native_lowering(file_path: str) -> None:
  """Lowers and verifies MIR for `sapphire check -t native` / `-t llvm`."""
  from sapphire.mir.lowerer import lower_file
  from sapphire.mir.verifier import assert_valid_mir

  program = lower_file(file_path)
  assert_valid_mir(program)


def build_native_command(args: Any) -> None:
  """Handles `sapphire build -t native` and `sapphire build -t llvm`."""
  if getattr(args, "emit_runtime_only", None):
    print(
      "Error: --emit-runtime-only is only supported for Python and Lua "
      "targets (native binaries link libsapphire_runtime.a statically).",
      file=sys.stderr,
    )
    sys.exit(1)

  source_file = args.source
  if not source_file:
    print(
      "Error: Source file is required unless --emit-runtime-only is used.",
      file=sys.stderr,
    )
    sys.exit(1)
  if not Path(source_file).exists():
    print(f"Error: File '{source_file}' not found.", file=sys.stderr)
    sys.exit(1)

  target = getattr(args, "target", "native").lower()
  emit_ll_only = target in ("llvm", "llvmir", "llvm-ir")
  release = bool(getattr(args, "release", False))
  verbose = bool(getattr(args, "verbose", False))

  try:
    out_path = compile_native_file(
      source_file,
      output_file=args.output,
      release=release,
      emit_ll_only=emit_ll_only,
      verbose=verbose,
    )
  except SapphireError as err:
    print(f"Error: {err}", file=sys.stderr)
    sys.exit(1)
  if not verbose:
    print(f"Built {out_path}")


def _run_native_dev_watcher(
  source_file: str,
  out_path: str,
  *,
  release: bool,
  verbose: bool,
) -> None:
  """Watches `.sp` files and recompiles/re-executes a native binary on edit."""
  from sapphire.cli.sapphire import _collect_sp_watch_files

  resolved_out = str(Path(out_path).resolve())
  staged_out = f"{resolved_out}.next"
  print(f"\n[Sapphire Dev Mode] Starting native binary: {resolved_out}")
  print(
    "[Sapphire Dev Mode] Watching for file changes... (Press Ctrl+C to stop)"
  )
  proc = subprocess.Popen([resolved_out])
  watch_files = _collect_sp_watch_files(source_file)

  try:
    while True:
      time.sleep(0.3)
      current = _collect_sp_watch_files(source_file)
      if current == watch_files:
        continue
      watch_files = current
      print("\n[Sapphire Dev Mode] File change detected, recompiling...")
      try:
        # Compile to a sibling path first so a compile error leaves the active
        # binary intact and replacing it never fails with ETXTBSY.
        compile_native_file(
          source_file,
          output_file=staged_out,
          release=release,
          verbose=verbose,
        )
        if proc.poll() is None:
          proc.terminate()
          try:
            proc.wait(timeout=1.0)
          except subprocess.TimeoutExpired:
            proc.kill()
        if Path(staged_out).exists():
          Path(staged_out).replace(resolved_out)
        print("\n--- Re-executing Native Sapphire Program ---")
        proc = subprocess.Popen([resolved_out])
      except Exception as err:
        if Path(staged_out).exists():
          Path(staged_out).unlink(missing_ok=True)
        print(
          f"[Sapphire Dev Mode Error] Compilation failed: {err}",
          file=sys.stderr,
        )
  except KeyboardInterrupt:
    print("\n[Sapphire Dev Mode] Shutting down...")
    if proc.poll() is None:
      proc.terminate()
      try:
        proc.wait(timeout=1.0)
      except subprocess.TimeoutExpired:
        proc.kill()
    sys.exit(0)


def run_native_command(args: Any) -> None:
  """Handles `sapphire run -t native` and `sapphire run -t llvm`."""
  source_file = args.source
  if not Path(source_file).exists():
    print(f"Error: File '{source_file}' not found.", file=sys.stderr)
    sys.exit(1)

  release = bool(getattr(args, "release", False))
  dev_mode = bool(getattr(args, "dev", False))
  verbose = bool(getattr(args, "verbose", False))
  exe_ext = ".exe" if sys.platform == "win32" else ""
  tmp_dir_obj: tempfile.TemporaryDirectory[str] | None = None

  if args.output:
    output_file = args.output
  else:
    tmp_dir_obj = tempfile.TemporaryDirectory(prefix="sapphire_native_run_")
    output_file = str(
      Path(tmp_dir_obj.name) / f"_sp_run_{Path(source_file).stem}{exe_ext}"
    )

  try:
    try:
      out_path = compile_native_file(
        source_file,
        output_file=output_file,
        release=release,
        emit_ll_only=False,
        verbose=verbose,
      )
    except SapphireError as err:
      print(f"Error: {err}", file=sys.stderr)
      sys.exit(1)

    resolved_exe = str(Path(out_path).resolve())
    if verbose:
      print("\n--- Executing Native Sapphire Program ---")
    if dev_mode:
      _run_native_dev_watcher(
        source_file, resolved_exe, release=release, verbose=verbose
      )
      return
    result = subprocess.run([resolved_exe])
    sys.exit(result.returncode)
  finally:
    if tmp_dir_obj is not None:
      tmp_dir_obj.cleanup()


def dump_mir_command(args: Any) -> None:
  """Handles `dump-mir` subcommand: lowers, verifies, and prints MIR."""
  from sapphire.mir.lowerer import MirLoweringError, lower_file
  from sapphire.mir.printer import print_mir
  from sapphire.mir.serializer import dumps_mir_json, loads_mir_json
  from sapphire.mir.verifier import MirVerificationError, assert_valid_mir

  source_file = args.source
  source_path = Path(source_file)
  if not source_path.exists():
    print(f"Error: File '{source_file}' not found.", file=sys.stderr)
    sys.exit(1)

  try:
    if source_file.endswith(".smir.json"):
      program = loads_mir_json(source_path.read_text(encoding="utf-8"))
    else:
      program = lower_file(source_file)
    assert_valid_mir(program)
  except (
    OSError,
    ValueError,
    KeyError,
    SapphireError,
    MirLoweringError,
    MirVerificationError,
  ) as err:
    print(f"Error: {err}", file=sys.stderr)
    sys.exit(1)

  if args.json:
    print(dumps_mir_json(program), end="")
  else:
    print(print_mir(program), end="")


def _collect_filtered_native_tests(
  standalone_tests: list[str],
  suite_tests: dict[str, list[str]],
  filter_pattern: str | None,
) -> list[str]:
  """Returns ordered test labels matching *filter_pattern*."""
  labels: list[str] = [
    fn_name
    for fn_name in standalone_tests
    if not filter_pattern or filter_pattern in fn_name
  ]
  for struct_name, methods in suite_tests.items():
    for method_name in methods:
      full_name = f"{struct_name}.{method_name}"
      if (
        not filter_pattern
        or filter_pattern in full_name
        or filter_pattern in method_name
      ):
        labels.append(full_name)
  return labels


def _verify_native_test_stdout(stdout: str, label: str) -> str | None:
  """Returns an error string if the test binary did not execute *label*."""
  import json

  text = stdout.strip()
  # A test may print lines before the final JSON harness object; check the last
  # non-empty line first, then fall back to the full stdout.
  candidates = [text.splitlines()[-1]] if text else []
  if text and text not in candidates:
    candidates.append(text)
  for candidate in candidates:
    try:
      parsed = json.loads(candidate)
    except ValueError:
      continue
    if isinstance(parsed, dict) and label in parsed:
      return None
  return f"Native test harness did not execute '{label}' (stdout={text!r})"


def _run_native_test_cases(
  bin_path: str,
  labels: list[str],
  sp_file: str,
  tmp_dir: str,
  records_out: list[dict[str, Any]] | None,
) -> tuple[int, int, list[str]]:
  """Runs each filtered native test in isolation via `argv[1] = label`."""
  base_name = Path(sp_file).name
  passed = 0
  failed = 0
  errs: list[str] = []
  # Execute each test in its own process so a failing `std.testing` panic does
  # not abort sibling tests in the same file, keeping the caller's working
  # directory so relative fixture paths resolve identically to Python and Lua.
  _ = tmp_dir
  for label in labels:
    res = subprocess.run([bin_path, label], capture_output=True, text=True)
    missing_err = (
      _verify_native_test_stdout(res.stdout, label)
      if res.returncode == 0
      else None
    )
    if res.returncode == 0 and missing_err is None:
      passed += 1
      print(f"[ PASS ] {label} ({base_name})")
      if records_out is not None:
        records_out.append(
          {
            "status": "pass",
            "name": f"{label} ({base_name})",
            "file": sp_file,
          }
        )
      continue
    failed += 1
    stderr_lines = [
      ln.strip() for ln in (res.stderr or "").splitlines() if ln.strip()
    ]
    if missing_err is not None:
      stderr_lines.append(missing_err)
    elif not stderr_lines:
      stderr_lines = [f"Native test exited with code {res.returncode}"]
    print(f"[ FAIL ] {label} ({base_name})")
    for ln in stderr_lines:
      print(f"  {ln}")
    errs.append(f"{label}: {' | '.join(stderr_lines)}")
    if records_out is not None:
      records_out.append(
        {
          "status": "fail",
          "name": f"{label} ({base_name})",
          "file": sp_file,
          "details": stderr_lines,
        }
      )
  return passed, failed, errs


def run_tests_native(
  sp_file: str,
  standalone_tests: list[str],
  suite_tests: dict[str, list[str]],
  filter_pattern: str | None = None,
  *,
  release: bool = False,
  records_out: list[dict[str, Any]] | None = None,
) -> tuple[int, int, list[str]]:
  """Compiles *sp_file* natively with `--test` and runs each matched test."""
  labels = _collect_filtered_native_tests(
    standalone_tests, suite_tests, filter_pattern
  )
  if not labels:
    return 0, 0, []

  base_name = Path(sp_file).name
  exe_ext = ".exe" if sys.platform == "win32" else ""
  with tempfile.TemporaryDirectory(prefix="sapphire_test_native_") as tmp_dir:
    bin_path = str(Path(tmp_dir) / f"{Path(sp_file).stem}_tests{exe_ext}")
    try:
      compile_native_file(
        sp_file, output_file=bin_path, release=release, emit_test=True
      )
    except SapphireError as err:
      print(f"[ FAIL ] {base_name} (native compilation failed)")
      for line in str(err).splitlines():
        print(f"  {line}")
      if records_out is not None:
        details = [ln.strip() for ln in str(err).splitlines() if ln.strip()]
        records_out.append(
          {
            "status": "fail",
            "name": f"{base_name} (native compilation failed)",
            "file": sp_file,
            "details": details,
          }
        )
      return 0, 1, [f"Native compilation failed: {err}"]
    return _run_native_test_cases(
      bin_path, labels, sp_file, tmp_dir, records_out
    )
