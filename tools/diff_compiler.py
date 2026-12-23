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
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
  sys.path.insert(0, _REPO_ROOT)

from sapphire.mir import (  # noqa: E402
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
            rvalue=UseRvalue(ConstOperand(IntConst(0), type_id=0)),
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
) -> str:
  """Builds (if needed) and returns the path to the `sapphire-native` binary."""
  if binary_override:
    return binary_override
  root_path = Path(repo_root)
  manifest = str(root_path / "compiler" / "Cargo.toml")
  proc = subprocess.run(
    [
      "cargo",
      "build",
      "--manifest-path",
      manifest,
      "-p",
      "sapphire-native",
      "-p",
      "sapphire-runtime",
    ],
    cwd=repo_root,
    capture_output=True,
    text=True,
  )
  if proc.returncode != 0:
    raise RuntimeError(
      f"Failed to build sapphire-native:\n{proc.stdout}\n{proc.stderr}"
    )
  exe_name = "sapphire-native.exe" if os.name == "nt" else "sapphire-native"
  return str(root_path / "compiler" / "target" / "debug" / exe_name)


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


def _run_native_e2e_parity(
  fixtures: list[tuple[str, set[str] | None]],
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
) -> tuple[list[str], int]:
  """Runs a list of native E2E `.sp` fixtures at `-O2` against EXPECTATIONS."""
  from testing.e2e._expectations import EXPECTATIONS
  from testing.e2e.native_e2e_test import compile_and_run_native_tests

  native_bin = resolve_native_binary(
    repo_root=repo_root,
    binary_override=binary_override,
  )
  e2e_dir = Path(repo_root) / "testing" / "e2e"
  failures: list[str] = []
  total_tests = 0
  for filename, only_funcs in fixtures:
    sp_path = str(e2e_dir / filename)
    expected_map = EXPECTATIONS[filename]
    target_names = (
      sorted(only_funcs)
      if only_funcs is not None
      else sorted(expected_map.keys())
    )
    try:
      actual = compile_and_run_native_tests(
        native_bin,
        source_path=sp_path,
        only_functions=only_funcs,
        opt_level="2",
      )
    except Exception as exc:
      failures.append(f"{filename}: {exc}")
      continue
    for fn_name in target_names:
      total_tests += 1
      if fn_name not in actual:
        failures.append(f"{filename}::{fn_name}: missing from native output")
      elif actual[fn_name] != expected_map[fn_name]:
        failures.append(
          f"{filename}::{fn_name}: expected {expected_map[fn_name]!r}, "
          f"got {actual[fn_name]!r}"
        )
  return failures, total_tests


def run_phase_1_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
) -> tuple[list[str], int]:
  """Executes all Phase 1 E2E `.sp` fixtures on Native -O2 vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_1_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_1_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
  )


def run_phase_2_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
) -> tuple[list[str], int]:
  """Executes all Phase 2 E2E `.sp` fixtures on Native -O2 vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_2_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_2_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
  )


def run_phase_3_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
) -> tuple[list[str], int]:
  """Executes all Phase 3 E2E `.sp` fixtures on Native -O2 vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_3_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_3_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
  )


def run_phase_4_parity(
  *,
  repo_root: str = _REPO_ROOT,
  binary_override: str | None = None,
) -> tuple[list[str], int]:
  """Executes all Phase 4 E2E `.sp` fixtures on Native -O2 vs EXPECTATIONS."""
  from testing.e2e.native_e2e_test import PHASE_4_E2E_FIXTURES

  return _run_native_e2e_parity(
    PHASE_4_E2E_FIXTURES,
    repo_root=repo_root,
    binary_override=binary_override,
  )


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
    description="Differential parity harness for Python vs Rust Sapphire MIR."
  )
  parser.add_argument(
    "--phase",
    type=int,
    default=0,
    choices=[0, 1, 2, 3, 4],
    help="Migration phase parity suite to run (default: 0).",
  )
  parser.add_argument(
    "--bin",
    dest="binary",
    default=None,
    help="Optional path to a prebuilt sapphire-native executable.",
  )
  args = parser.parse_args(argv)

  try:
    if args.phase == 0:
      failures = run_phase_0_parity(binary_override=args.binary)
      count_label = f"{len(build_phase_0_fixtures())} fixtures"
    elif args.phase == 1:
      failures, total_tests = run_phase_1_parity(binary_override=args.binary)
      count_label = f"{total_tests} native E2E tests"
    elif args.phase == 2:
      failures, total_tests = run_phase_2_parity(binary_override=args.binary)
      count_label = f"{total_tests} native E2E tests"
    elif args.phase == 3:
      failures, total_tests = run_phase_3_parity(binary_override=args.binary)
      count_label = f"{total_tests} native E2E tests"
    else:
      failures, total_tests = run_phase_4_parity(binary_override=args.binary)
      count_label = f"{total_tests} native E2E tests"
  except RuntimeError as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    return 1

  if failures:
    for msg in failures:
      print(f"FAIL: {msg}", file=sys.stderr)
    return 1

  print(
    f"OK: Phase {args.phase} Python <-> Rust MIR parity passed ({count_label})."
  )
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
