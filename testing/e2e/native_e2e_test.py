"""Phase 1 native AOT end-to-end tests validated against `_expectations.py`.

Compiles Sapphire `.sp` files through the full Stage 1 native pipeline:

    .sp -> Python AST/semantics -> MIR (.smir.json) -> Rust sapphire-native
    (MIR verify + LLVM 18 IR + clang -O0/-O2) -> native binary execution

and compares every `@test` return value against `EXPECTATIONS`.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from typing import Any

from sapphire.mir import dumps_mir_json, lower_file, lower_source
from testing.e2e._expectations import EXPECTATIONS
from tools.diff_compiler import resolve_native_binary

_E2E_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_E2E_DIR, "..", ".."))

# Phase 1 unlocked E2E fixtures: (filename, only_functions or None for full).
PHASE_1_E2E_FIXTURES: list[tuple[str, set[str] | None]] = [
  ("arithmetic_test.sp", None),
  (
    "control_flow_test.sp",
    {
      "test_if_else",
      "test_while_loop",
      "test_break",
      "test_continue",
      "test_range",
      "test_diverging_assert_false",
    },
  ),
  (
    "recursion_test.sp",
    {
      "test_direct_recursion",
      "test_branching_recursion",
      "test_accumulator_recursion",
      "test_mutual_recursion",
    },
  ),
  (
    "enums_test.sp",
    {
      "test_int_enum_value",
      "test_int_enum_comparison",
    },
  ),
  (
    "match_expressions_test.sp",
    {
      "test_match_statement",
      "test_match_expression",
      "test_match_wildcard",
      "test_match_first_arm",
      "test_match_multi_pattern_arm",
      "test_match_block_arm_multi_yield",
      "test_nested_match",
    },
  ),
  (
    "functions_and_returns_test.sp",
    {
      "test_default_parameter",
      "test_override_default_parameter",
      "test_named_parameters",
      "test_multiple_returns_destructuring",
      "test_skipped_middle_default_named_args",
      "test_reordered_named_args_eval_order_and_destructuring",
    },
  ),
]


def compile_and_run_native_tests(
  native_bin: str,
  *,
  source_path: str | None = None,
  source_text: str | None = None,
  only_functions: set[str] | None = None,
  opt_level: str = "2",
  filter_test: str | None = None,
) -> dict[str, Any]:
  """Compiles a `.sp` file or snippet into a native test binary and runs it."""
  if source_path is not None:
    program = lower_file(source_path, only_functions=only_functions)
  elif source_text is not None:
    program = lower_source(source_text, only_functions=only_functions)
  else:
    raise ValueError("Provide either source_path or source_text")

  with tempfile.TemporaryDirectory(prefix="sapphire_native_e2e_") as tmpdir:
    mir_path = os.path.join(tmpdir, "module.smir.json")
    bin_path = os.path.join(tmpdir, "test_runner")
    with open(mir_path, "w", encoding="utf-8") as fh:
      fh.write(dumps_mir_json(program))

    build_proc = subprocess.run(
      [
        native_bin,
        "build",
        mir_path,
        "-o",
        bin_path,
        "--test",
        "--opt",
        opt_level,
      ],
      capture_output=True,
      text=True,
    )
    if build_proc.returncode != 0:
      raise AssertionError(
        f"sapphire-native build failed (opt={opt_level}):\n"
        f"{build_proc.stdout}\n{build_proc.stderr}"
      )

    cmd = [bin_path]
    if filter_test is not None:
      cmd.append(filter_test)
    run_proc = subprocess.run(cmd, capture_output=True, text=True)
    if run_proc.returncode != 0:
      raise AssertionError(
        f"Native test binary exited with {run_proc.returncode}:\n"
        f"{run_proc.stdout}\n{run_proc.stderr}"
      )
    return json.loads(run_proc.stdout)


class NativePhase1E2ETest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def test_phase_1_e2e_fixtures_match_expectations_at_o0_and_o2(self) -> None:
    for filename, only_funcs in PHASE_1_E2E_FIXTURES:
      expected_map = EXPECTATIONS[filename]
      target_names = (
        sorted(only_funcs)
        if only_funcs is not None
        else sorted(expected_map.keys())
      )
      sp_path = os.path.join(_E2E_DIR, filename)

      for opt in ("0", "2"):
        with self.subTest(file=filename, opt=f"-O{opt}"):
          actual = compile_and_run_native_tests(
            self.native_bin,
            source_path=sp_path,
            only_functions=only_funcs,
            opt_level=opt,
          )
          self.assertEqual(sorted(actual.keys()), target_names)
          for fn_name in target_names:
            self.assertEqual(
              actual[fn_name],
              expected_map[fn_name],
              msg=f"{filename}::{fn_name} (-O{opt}) mismatch",
            )

  def test_truncating_neg_div_mod_floats_short_circuit_and_neg_range(
    self,
  ) -> None:
    src = """
    var side_effects: int = 0;

    func bump(): bool {
      side_effects += 1;
      return true;
    }

    @test
    func test_neg_div_mod(): int {
      let q = -7 / 2;
      let r = -7 % 2;
      return q * 10 + r;
    }

    @test
    func test_float_widening_and_cast(): int {
      let a: float = 1 + 2.5;
      let b: float = -7.9;
      return (a * 2.0) as int * 100 + (b as int);
    }

    @test
    func test_short_circuit_skips_rhs(): int {
      side_effects = 0;
      let a = false && bump();
      let b = true || bump();
      let c = true && bump();
      return (a ? 1000 : 0) + (b ? 100 : 0) + (c ? 10 : 0) + side_effects;
    }

    @test
    func test_negative_range_step(): int {
      var acc = 0;
      for i in range(10, 0, -3) {
        acc = acc * 10 + i;
      }
      return acc;
    }
    """
    actual = compile_and_run_native_tests(
      self.native_bin, source_text=src, opt_level="2"
    )
    self.assertEqual(actual["test_neg_div_mod"], -31)
    # 3.5 * 2.0 = 7 -> 700 + (-7) = 693
    self.assertEqual(actual["test_float_widening_and_cast"], 693)
    # a=false (0), b=true (100), c=true (10), side_effects=1 -> 111
    self.assertEqual(actual["test_short_circuit_skips_rhs"], 111)
    # range(10, 0, -3) -> 10, 7, 4, 1 -> ((10*10+7)*10+4)*10+1 = 10741
    self.assertEqual(actual["test_negative_range_step"], 10741)

    # Verify single-test CLI filtering runs only the requested test.
    filtered = compile_and_run_native_tests(
      self.native_bin,
      source_text=src,
      opt_level="2",
      filter_test="test_neg_div_mod",
    )
    self.assertEqual(filtered, {"test_neg_div_mod": -31})


if __name__ == "__main__":
  unittest.main()
