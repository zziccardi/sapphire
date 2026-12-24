"""Differential parity harness between Python and Rust Sapphire MIR pipelines.

Phase 0 verifies that Python (`sapphire.mir`) and Rust (`sapphire-native`)
agree identically on:

- `.smir.json` serialization and deserialization round-trips,
- canonical Sapphire-aligned textual MIR printing (byte-for-byte),
- structural MIR verification (both valid acceptance and invalid rejection),
- Phase 0 LLVM textual module header emission.

Later phases extend this harness to compare executed stdout, stderr, and exit
codes across Python, Lua, and native AOT binaries.
"""

from __future__ import annotations

import argparse
import difflib
import os
import subprocess
import sys
import tempfile
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
  sys.path.insert(0, _REPO_ROOT)

from sapphire.mir import (  # noqa: E402
  AggregateRvalue,
  AssignStmt,
  BasicBlock,
  BoolType,
  BorrowOperand,
  BorrowType,
  CallTerm,
  ConstOperand,
  CopyOperand,
  DirectCallee,
  DropStmt,
  EndLocalStmt,
  EnumDef,
  EnumVariantDef,
  FieldDef,
  IntConst,
  IntType,
  LocalDecl,
  Lvalue,
  MirFunction,
  MirProgram,
  MirTypeDef,
  MoveOperand,
  NormalFunc,
  ProtoDef,
  ReturnTerm,
  SetDropFlagStmt,
  StartLocalStmt,
  StringConst,
  StringType,
  StructAggregate,
  StructDef,
  StructType,
  SwitchTarget,
  SwitchTerm,
  UseRvalue,
  VoidType,
  dumps_mir_json,
  loads_mir_json,
  print_mir,
  verify_mir,
)
from sapphire.mir.serializer_test import (  # noqa: E402
  build_comprehensive_program,
)


@dataclass(frozen=True, slots=True)
class ParityFixture:
  """Named MIR fixture for Python-vs-Rust differential checks."""

  name: str
  program: MirProgram
  expect_valid: bool = True
  expect_llvm_emit: bool = True


def _build_worked_process_blocks() -> tuple[BasicBlock, ...]:
  """Builds the 6 CFG blocks for the worked `process()` drop-flag example."""
  return (
    BasicBlock(
      id=0,
      statements=(
        StartLocalStmt(3),
        SetDropFlagStmt(flag=6, active=False),
        StartLocalStmt(4),
        AssignStmt(
          Lvalue(4), UseRvalue(ConstOperand(StringConst("log.txt"), type_id=2))
        ),
      ),
      terminator=CallTerm(
        callee=DirectCallee(0),
        args=(BorrowOperand(Lvalue(4)),),
        dest=Lvalue(3),
        next_block=1,
      ),
    ),
    BasicBlock(
      id=1,
      statements=(
        SetDropFlagStmt(flag=6, active=True),
        DropStmt(Lvalue(4)),
        EndLocalStmt(4),
      ),
      terminator=SwitchTerm(
        value=CopyOperand(Lvalue(1)),
        targets=(SwitchTarget(value=1, target=3),),
        otherwise=2,
      ),
    ),
    BasicBlock(
      id=2,
      statements=(
        AssignStmt(Lvalue(0), UseRvalue(ConstOperand(IntConst(-1), type_id=0))),
        DropStmt(Lvalue(3)),
        EndLocalStmt(3),
      ),
      terminator=ReturnTerm(),
    ),
    BasicBlock(
      id=3,
      statements=(),
      terminator=SwitchTerm(
        value=CopyOperand(Lvalue(2)),
        targets=(SwitchTarget(value=1, target=4),),
        otherwise=5,
      ),
    ),
    BasicBlock(
      id=4,
      statements=(SetDropFlagStmt(flag=6, active=False), StartLocalStmt(5)),
      terminator=CallTerm(
        callee=DirectCallee(1),
        args=(MoveOperand(Lvalue(3)),),
        dest=Lvalue(5),
        next_block=5,
      ),
    ),
    BasicBlock(
      id=5,
      statements=(
        AssignStmt(Lvalue(0), UseRvalue(ConstOperand(IntConst(0), type_id=0))),
        DropStmt(Lvalue(3), flag=6),
        EndLocalStmt(3),
      ),
      terminator=ReturnTerm(),
    ),
  )


def _build_worked_process_fixture() -> MirProgram:
  """Builds the worked RAII + drop-flag example from `docs/mir_design.md`."""
  types = (
    IntType(),
    BoolType(),
    StringType(),
    VoidType(),
    StructType(def_id=0),
    BorrowType(inner=2, mutable=False),
  )
  type_defs = (
    MirTypeDef(
      id=0,
      name="Resource",
      kind=StructDef(fields=(FieldDef(name="fd", type_id=0),)),
    ),
  )
  open_fn = MirFunction(
    id=0,
    name="Resource.open",
    kind=NormalFunc(),
    params=(1,),
    return_type=4,
    locals=(
      LocalDecl(id=0, name=None, type_id=4, mutable=True),
      LocalDecl(id=1, name="path", type_id=5),
    ),
    blocks=(
      BasicBlock(
        id=0,
        statements=(
          AssignStmt(
            lvalue=Lvalue(local=0),
            rvalue=AggregateRvalue(
              aggregate_kind=StructAggregate(def_id=0),
              fields=(ConstOperand(IntConst(0), type_id=0),),
            ),
          ),
        ),
        terminator=ReturnTerm(),
      ),
    ),
  )
  consume_fn = MirFunction(
    id=1,
    name="consume",
    kind=NormalFunc(),
    params=(1,),
    return_type=3,
    locals=(
      LocalDecl(id=0, name=None, type_id=3, mutable=True),
      LocalDecl(id=1, name="r", type_id=4),
    ),
    blocks=(BasicBlock(id=0, statements=(), terminator=ReturnTerm()),),
  )
  process_fn = MirFunction(
    id=2,
    name="process",
    kind=NormalFunc(),
    params=(1, 2),
    return_type=0,
    locals=(
      LocalDecl(id=0, name=None, type_id=0, mutable=True),
      LocalDecl(id=1, name="flag", type_id=1),
      LocalDecl(id=2, name="send", type_id=1),
      LocalDecl(id=3, name="res", type_id=4, mutable=True, needs_drop=True),
      LocalDecl(id=4, name=None, type_id=2),
      LocalDecl(id=5, name=None, type_id=3),
      LocalDecl(id=6, name=None, type_id=1, mutable=True),
    ),
    blocks=_build_worked_process_blocks(),
  )
  return MirProgram(
    types=types,
    type_defs=type_defs,
    functions=(open_fn, consume_fn, process_fn),
  )


def _build_proto_and_string_enum_fixture() -> MirProgram:
  """Builds a fixture exercising proto inheritance and string-backed enums."""
  return MirProgram(
    types=(IntType(), StringType()),
    type_defs=(
      MirTypeDef(id=0, name="Base", kind=ProtoDef()),
      MirTypeDef(
        id=1,
        name="Child",
        kind=ProtoDef(parent=0, fields=(FieldDef("x", 0),)),
      ),
      MirTypeDef(
        id=2,
        name="Color",
        kind=EnumDef(
          is_string_backed=True,
          variants=(
            EnumVariantDef("RED", StringConst("red")),
            EnumVariantDef("BLUE", StringConst("blue")),
          ),
        ),
      ),
    ),
  )


def _build_uninitialized_return_fixture() -> MirProgram:
  """Builds an invalid MIR program missing definite assignment to `_0`."""
  return MirProgram(
    types=(IntType(),),
    functions=(
      MirFunction(
        id=0,
        name="missing_ret",
        kind=NormalFunc(),
        params=(),
        return_type=0,
        locals=(LocalDecl(id=0, name=None, type_id=0, mutable=True),),
        blocks=(BasicBlock(id=0, statements=(), terminator=ReturnTerm()),),
      ),
    ),
  )


def build_phase_0_fixtures() -> list[ParityFixture]:
  """Returns the ordered suite of Phase 0 valid and invalid MIR fixtures."""
  return [
    ParityFixture("empty_program", MirProgram(), expect_valid=True),
    ParityFixture(
      "worked_process_example",
      _build_worked_process_fixture(),
      expect_valid=True,
      expect_llvm_emit=False,
    ),
    ParityFixture(
      "proto_and_string_enum",
      _build_proto_and_string_enum_fixture(),
      expect_valid=True,
    ),
    ParityFixture(
      "comprehensive_all_nodes",
      build_comprehensive_program(),
      expect_valid=True,
      expect_llvm_emit=False,
    ),
    ParityFixture(
      "invalid_semver",
      MirProgram(schema_version="v1"),
      expect_valid=False,
    ),
    ParityFixture(
      "major_version_mismatch",
      MirProgram(schema_version="2.0.0"),
      expect_valid=False,
    ),
    ParityFixture(
      "uninitialized_return_local",
      _build_uninitialized_return_fixture(),
      expect_valid=False,
    ),
  ]


def resolve_native_binary(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
) -> str:
  """Builds (if needed) and returns the path to the `sapphire-native` binary."""
  if binary_override:
    return binary_override
  env_override = os.environ.get("SAPPHIRE_NATIVE_BIN", "").strip()
  if env_override:
    return env_override
  root_path = Path(repo_root)
  manifest = str(root_path / "compiler" / "Cargo.toml")
  cmd = [
    "cargo",
    "build",
    "--manifest-path",
    manifest,
    "-p",
    "sapphire-native",
    "-p",
    "sapphire-runtime",
  ]
  if profile == "release":
    cmd.append("--release")
  proc = subprocess.run(
    cmd,
    cwd=repo_root,
    capture_output=True,
    text=True,
  )
  if proc.returncode != 0:
    raise RuntimeError(
      f"Failed to build sapphire-native ({profile}):\n"
      f"{proc.stdout}\n{proc.stderr}"
    )
  exe_name = "sapphire-native.exe" if os.name == "nt" else "sapphire-native"
  return str(root_path / "compiler" / "target" / profile / exe_name)


def _run_native(
  native_bin: str, *args: str
) -> subprocess.CompletedProcess[str]:
  return subprocess.run(
    [native_bin, *args],
    capture_output=True,
    text=True,
  )


def _check_print_parity(
  fixture: ParityFixture, native_bin: str, smir_path: str
) -> list[str]:
  py_text = print_mir(fixture.program)
  print_proc = _run_native(native_bin, "print", smir_path)
  if print_proc.returncode != 0:
    return [
      f"{fixture.name}: sapphire-native print failed: "
      f"{print_proc.stderr.strip()}"
    ]
  if print_proc.stdout != py_text:
    diff = "".join(
      difflib.unified_diff(
        py_text.splitlines(keepends=True),
        print_proc.stdout.splitlines(keepends=True),
        fromfile=f"python/{fixture.name}.smir",
        tofile=f"rust/{fixture.name}.smir",
      )
    )
    return [f"{fixture.name}: Python vs Rust MIR text mismatch:\n{diff}"]
  return []


def _check_roundtrip_parity(
  fixture: ParityFixture, native_bin: str, smir_path: str
) -> list[str]:
  rt_proc = _run_native(native_bin, "roundtrip", smir_path)
  if rt_proc.returncode != 0:
    return [
      f"{fixture.name}: sapphire-native roundtrip failed: "
      f"{rt_proc.stderr.strip()}"
    ]
  try:
    reloaded = loads_mir_json(rt_proc.stdout)
  except Exception as exc:
    return [
      f"{fixture.name}: Python failed to parse Rust roundtrip JSON: {exc}"
    ]
  if reloaded != fixture.program:
    return [
      f"{fixture.name}: Python -> Rust -> Python MIR roundtrip "
      "altered MirProgram equality"
    ]
  return []


def _check_emit_ll_parity(
  fixture: ParityFixture, native_bin: str, smir_path: str
) -> list[str]:
  ll_proc = _run_native(native_bin, "emit-ll", smir_path)
  if ll_proc.returncode != 0:
    return [
      f"{fixture.name}: sapphire-native emit-ll failed: "
      f"{ll_proc.stderr.strip()}"
    ]
  expected_header = f'sapphire_mir_version = "{fixture.program.schema_version}"'
  if expected_header not in ll_proc.stdout:
    return [
      f"{fixture.name}: emit-ll output missing sapphire_mir_version header"
    ]
  return []


def check_fixture(fixture: ParityFixture, native_bin: str) -> list[str]:
  """Runs all Phase 0 parity checks for a single *fixture*.

  Returns a list of human-readable failure messages (empty on full parity).
  """
  failures: list[str] = []
  py_errors = verify_mir(fixture.program)
  json_text = dumps_mir_json(fixture.program)

  with tempfile.TemporaryDirectory() as tmpdir:
    smir_file = Path(tmpdir) / f"{fixture.name}.smir.json"
    smir_file.write_text(json_text, encoding="utf-8")
    smir_path = str(smir_file)

    verify_proc = _run_native(native_bin, "verify", smir_path)

    if not fixture.expect_valid:
      if not py_errors:
        failures.append(
          f"{fixture.name}: Python verifier unexpectedly accepted invalid MIR"
        )
      if verify_proc.returncode == 0:
        failures.append(
          f"{fixture.name}: Rust verifier unexpectedly accepted invalid MIR"
        )
      return failures

    if py_errors:
      failures.append(
        f"{fixture.name}: Python verifier rejected valid MIR: {py_errors}"
      )
    if verify_proc.returncode != 0:
      failures.append(
        f"{fixture.name}: Rust verifier rejected valid MIR: "
        f"{verify_proc.stderr.strip()}"
      )

    failures.extend(_check_print_parity(fixture, native_bin, smir_path))
    failures.extend(_check_roundtrip_parity(fixture, native_bin, smir_path))
    if fixture.expect_llvm_emit:
      failures.extend(_check_emit_ll_parity(fixture, native_bin, smir_path))

  return failures


def run_phase_0_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
) -> list[str]:
  """Executes all Phase 0 Python-vs-Rust parity fixtures."""
  native_bin = resolve_native_binary(
    repo_root=repo_root,
    binary_override=binary_override,
  )
  all_failures: list[str] = []
  for fixture in build_phase_0_fixtures():
    all_failures.extend(check_fixture(fixture, native_bin))
  return all_failures


def _expand_opt_levels(opt: str) -> tuple[str, ...]:
  """Expands `--opt` CLI value into concrete Clang optimization levels."""
  return ("0", "2") if opt == "both" else (opt,)


def _check_fixture_result(
  filename: str,
  opt_level: str,
  target_names: list[str],
  expected_map: dict[str, Any] | None,
  actual: dict[str, Any],
) -> tuple[list[str], int]:
  """Validates native test output against EXPECTATIONS for one (file, opt)."""
  failures: list[str] = []
  if expected_map is None:
    return failures, len(actual)
  total = 0
  for fn_name in target_names:
    total += 1
    if fn_name not in actual:
      failures.append(
        f"{filename}::{fn_name} (-O{opt_level}): missing from native output"
      )
    elif actual[fn_name] != expected_map[fn_name]:
      failures.append(
        f"{filename}::{fn_name} (-O{opt_level}): "
        f"expected {expected_map[fn_name]!r}, got {actual[fn_name]!r}"
      )
  return failures, total


def _run_python_fixture_oracle(
  sp_path: Path, test_names: list[str]
) -> dict[str, Any]:
  """Executes `@test` functions via the Python backend as a live oracle."""
  import json

  from sapphire.cli.sapphire import transpile_file

  with tempfile.TemporaryDirectory(prefix="sapphire_diff_oracle_") as tmpdir:
    py_path = Path(tmpdir) / f"{sp_path.stem}.py"
    transpile_file(
      str(sp_path), str(py_path), target="python", test_mode=True, quiet=True
    )
    runner = (
      "import importlib.util, json, sys; "
      "spec = importlib.util.spec_from_file_location('diff_mod', sys.argv[1]); "
      "mod = importlib.util.module_from_spec(spec); "
      "spec.loader.exec_module(mod); "
      "names = json.loads(sys.argv[2]); "
      "print(json.dumps({n: getattr(mod, n)() for n in names}))"
    )
    proc = subprocess.run(
      [sys.executable, "-c", runner, str(py_path), json.dumps(test_names)],
      capture_output=True,
      text=True,
      cwd=tmpdir,
      timeout=60,
    )
    if proc.returncode != 0:
      raise RuntimeError(
        f"Python oracle failed for {sp_path.name}: {proc.stderr.strip()}"
      )
    return json.loads(proc.stdout)


def _prepare_e2e_fixtures(
  fixtures: list[tuple[str, set[str] | None]],
  e2e_dir: Path,
) -> tuple[list[tuple[str, list[str], dict[str, Any] | None, str]], list[str]]:
  """Lowers each `.sp` fixture once on the main thread (shared import cache)."""
  from sapphire.mir import lower_file
  from sapphire.mir.schema import TestFunc
  from testing.e2e._expectations import EXPECTATIONS

  prepared: list[tuple[str, list[str], dict[str, Any] | None, str]] = []
  failures: list[str] = []
  for filename, only_funcs in fixtures:
    sp_path = Path(filename)
    if not sp_path.is_file():
      sp_path = e2e_dir / filename
    base_name = sp_path.name
    expected_map = EXPECTATIONS.get(base_name)
    if expected_map is not None:
      target_names = (
        sorted(only_funcs)
        if only_funcs is not None
        else sorted(expected_map.keys())
      )
    else:
      target_names = sorted(only_funcs) if only_funcs is not None else []
    try:
      program = lower_file(str(sp_path), only_functions=only_funcs)
      if expected_map is None:
        discovered = [
          fn.name
          for fn in program.functions
          if isinstance(fn.kind, TestFunc) and not fn.params
        ]
        target_names = (
          [n for n in discovered if only_funcs is None or n in only_funcs]
          if discovered
          else target_names
        )
        if target_names:
          expected_map = _run_python_fixture_oracle(sp_path, target_names)
      prepared.append(
        (base_name, target_names, expected_map, dumps_mir_json(program))
      )
    except Exception as exc:
      failures.append(f"{base_name}: {exc}")
  return prepared, failures


def _collect_parallel_results(
  tasks: list[
    tuple[
      str,
      str,
      list[str],
      dict[str, Any] | None,
      list[str] | None,
      Future[dict[str, Any]],
    ]
  ],
) -> tuple[list[str], int]:
  """Collects parallel native build/run futures in deterministic order."""
  failures: list[str] = []
  total_tests = 0
  for base_name, opt, target_names, expected_map, dumped_ll, fut in tasks:
    try:
      actual = fut.result()
    except Exception as exc:
      msg = f"{base_name} (-O{opt}): {exc}"
      if dumped_ll:
        msg += f"\n--- LLVM IR ({base_name} -O{opt}) ---\n{dumped_ll[-1]}"
      failures.append(msg)
      continue
    case_failures, case_total = _check_fixture_result(
      base_name, opt, target_names, expected_map, actual
    )
    total_tests += case_total
    if case_failures and dumped_ll:
      case_failures[-1] += (
        f"\n--- LLVM IR ({base_name} -O{opt}) ---\n{dumped_ll[-1]}"
      )
    failures.extend(case_failures)
  return failures, total_tests


def _run_native_e2e_parity(
  fixtures: list[tuple[str, set[str] | None]],
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
  opt_levels: tuple[str, ...] = ("2",),
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
) -> tuple[list[str], int]:
  """Runs native E2E `.sp` fixtures in parallel against EXPECTATIONS."""
  from testing.e2e.native_e2e_test import (
    build_and_run_mir_json,
    resolve_native_jobs,
  )

  native_bin = resolve_native_binary(
    repo_root=repo_root,
    binary_override=binary_override,
    profile=profile,
  )
  env_overrides = (
    {"SAPPHIRE_NATIVE_SANITIZERS": "address,undefined"} if asan else None
  )
  prepared, failures = _prepare_e2e_fixtures(
    fixtures, Path(repo_root) / "testing" / "e2e"
  )
  if not prepared:
    return failures, 0

  worker_count = min(
    resolve_native_jobs(jobs), max(1, len(prepared) * len(opt_levels))
  )
  tasks: list[
    tuple[
      str,
      str,
      list[str],
      dict[str, Any] | None,
      list[str] | None,
      Future[dict[str, Any]],
    ]
  ] = []
  with ThreadPoolExecutor(max_workers=worker_count) as pool:
    for base_name, target_names, expected_map, mir_json in prepared:
      for opt in opt_levels:
        dumped_ll: list[str] | None = [] if dump_ll else None
        fut = pool.submit(
          build_and_run_mir_json,
          native_bin,
          mir_json,
          opt_level=opt,
          env_overrides=env_overrides,
          dump_ll_out=dumped_ll,
        )
        tasks.append(
          (base_name, opt, target_names, expected_map, dumped_ll, fut)
        )
    run_failures, total_tests = _collect_parallel_results(tasks)

  failures.extend(run_failures)
  return failures, total_tests


def run_single_fixture_parity(
  fixture_arg: str,
  *,
  func: str | None = None,
  opt: str = "both",
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
) -> tuple[list[str], int]:
  """Runs a single `.sp` fixture for rapid native/ASan inner-loop debugging."""
  from testing.e2e._expectations import EXPECTATIONS

  candidate = Path(fixture_arg)
  if not candidate.is_file():
    candidate = Path(repo_root) / "testing" / "e2e" / fixture_arg
  if not candidate.is_file():
    raise RuntimeError(f"Fixture file not found: '{fixture_arg}'")

  only_funcs: set[str] | None = {func} if func else None
  if func and candidate.name in EXPECTATIONS:
    expected_funcs = EXPECTATIONS[candidate.name]
    if func not in expected_funcs:
      raise RuntimeError(
        f"Test function '{func}' not found in EXPECTATIONS for "
        f"'{candidate.name}'"
      )

  return _run_native_e2e_parity(
    [(str(candidate), only_funcs)],
    repo_root=repo_root,
    binary_override=binary_override,
    profile=profile,
    opt_levels=_expand_opt_levels(opt),
    jobs=jobs,
    asan=asan,
    dump_ll=dump_ll,
  )


def run_phase_1_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
  opt_levels: tuple[str, ...] = ("2",),
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
) -> tuple[list[str], int]:
  """Executes all Phase 1 E2E `.sp` fixtures on Native vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_1_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_1_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
    profile=profile,
    opt_levels=opt_levels,
    jobs=jobs,
    asan=asan,
    dump_ll=dump_ll,
  )


def run_phase_2_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
  opt_levels: tuple[str, ...] = ("2",),
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
) -> tuple[list[str], int]:
  """Executes all Phase 2 E2E `.sp` fixtures on Native vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_2_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_2_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
    profile=profile,
    opt_levels=opt_levels,
    jobs=jobs,
    asan=asan,
    dump_ll=dump_ll,
  )


def run_phase_3_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
  opt_levels: tuple[str, ...] = ("2",),
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
) -> tuple[list[str], int]:
  """Executes all Phase 3 E2E `.sp` fixtures on Native vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_3_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_3_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
    profile=profile,
    opt_levels=opt_levels,
    jobs=jobs,
    asan=asan,
    dump_ll=dump_ll,
  )


def run_phase_4_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
  opt_levels: tuple[str, ...] = ("2",),
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
) -> tuple[list[str], int]:
  """Executes all Phase 4 E2E `.sp` fixtures on Native vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_4_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_4_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
    profile=profile,
    opt_levels=opt_levels,
    jobs=jobs,
    asan=asan,
    dump_ll=dump_ll,
  )


def run_phase_5_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
  opt_levels: tuple[str, ...] = ("2",),
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
) -> tuple[list[str], int]:
  """Executes all Phase 5 E2E `.sp` fixtures on Native vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_5_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_5_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
    profile=profile,
    opt_levels=opt_levels,
    jobs=jobs,
    asan=asan,
    dump_ll=dump_ll,
  )


def run_phase_6_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
  opt_levels: tuple[str, ...] = ("2",),
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
) -> tuple[list[str], int]:
  """Executes all Phase 6 E2E `.sp` fixtures on Native vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_6_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_6_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
    profile=profile,
    opt_levels=opt_levels,
    jobs=jobs,
    asan=asan,
    dump_ll=dump_ll,
  )


def run_phase_7_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
  profile: Literal["debug", "release"] = "debug",
  opt_levels: tuple[str, ...] = ("2",),
  jobs: int | None = None,
  asan: bool = False,
  dump_ll: bool = False,
) -> tuple[list[str], int]:
  """Executes portable executable `.sp` samples on Python, Lua, and Native."""
  from tools.diff_samples import run_phase_7_parity as _run_samples

  return _run_samples(
    repo_root=repo_root,
    binary_override=binary_override,
    profile=profile,
    opt_levels=opt_levels,
    jobs=jobs,
    asan=asan,
    dump_ll=dump_ll,
  )


def _build_arg_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
    description="Differential parity harness for Python vs Rust Sapphire MIR."
  )
  parser.add_argument(
    "--phase",
    type=int,
    default=0,
    choices=[0, 1, 2, 3, 4, 5, 6, 7],
    help="Migration phase parity suite to run (default: 0).",
  )
  parser.add_argument(
    "--fixture",
    default=None,
    help="Run one E2E `.sp` fixture (filename under testing/e2e/ or path).",
  )
  parser.add_argument(
    "--func",
    default=None,
    help="Filter a single `@test` function when using `--fixture`.",
  )
  parser.add_argument(
    "--opt",
    choices=["0", "2", "both"],
    default=None,
    help=(
      "Clang optimization level(s) (default: 'both' for --fixture, "
      "'2' for --phase)."
    ),
  )
  parser.add_argument(
    "-j",
    "--jobs",
    type=int,
    default=None,
    help="Parallel worker count for native compilation and execution.",
  )
  parser.add_argument(
    "--asan",
    action="store_true",
    help="Enable ASan + LSan + UBSan on child native builds.",
  )
  parser.add_argument(
    "--dump-ll",
    action="store_true",
    help="Include emitted LLVM IR in failure diagnostics.",
  )
  parser.add_argument(
    "--profile",
    choices=["debug", "release"],
    default="debug",
    help="Cargo build profile for sapphire-native/runtime (default: debug).",
  )
  parser.add_argument(
    "--bin",
    dest="binary",
    default=None,
    help="Optional path to a prebuilt sapphire-native executable.",
  )
  return parser


def main(argv: list[str] | None = None) -> int:
  args = _build_arg_parser().parse_args(argv)
  phase_runners = {
    1: run_phase_1_parity,
    2: run_phase_2_parity,
    3: run_phase_3_parity,
    4: run_phase_4_parity,
    5: run_phase_5_parity,
    6: run_phase_6_parity,
    7: run_phase_7_parity,
  }

  try:
    if args.fixture:
      opt = args.opt or "both"
      failures, total_tests = run_single_fixture_parity(
        args.fixture,
        func=args.func,
        opt=opt,
        jobs=args.jobs,
        asan=args.asan,
        dump_ll=args.dump_ll,
        binary_override=args.binary,
        profile=args.profile,
      )
      label = f"Fixture '{args.fixture}'"
      count_label = f"{total_tests} native E2E tests"
    elif args.phase == 0:
      failures = run_phase_0_parity(binary_override=args.binary)
      label = "Phase 0"
      count_label = f"{len(build_phase_0_fixtures())} fixtures"
    else:
      opt_levels = _expand_opt_levels(args.opt or "2")
      failures, total_tests = phase_runners[args.phase](
        binary_override=args.binary,
        profile=args.profile,
        opt_levels=opt_levels,
        jobs=args.jobs,
        asan=args.asan,
        dump_ll=args.dump_ll,
      )
      label = f"Phase {args.phase}"
      unit = "sample runs" if args.phase == 7 else "native E2E tests"
      count_label = f"{total_tests} {unit}"
  except RuntimeError as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    return 1

  if failures:
    for msg in failures:
      print(f"FAIL: {msg}", file=sys.stderr)
    return 1

  print(
    f"OK: {label} Python <-> Rust MIR parity passed ({count_label})."
  )
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
