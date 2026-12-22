"""Colocated unit tests for Phase 1A AST-to-MIR scalar & control-flow lowering.

Verifies every lowered fixture against BOTH Python `verify_mir` and Rust
`sapphire-native verify` / `print` (byte-identical canonical MIR parity).
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

from sapphire.mir import (
  MirLoweringError,
  MirProgram,
  dumps_mir_json,
  lower_file,
  lower_source,
  print_mir,
  verify_mir,
)
from sapphire.semantics.type_checker import SemanticError
from tools.diff_compiler import resolve_native_binary

_REPO_ROOT = os.path.abspath(
  os.path.join(os.path.dirname(__file__), "..", "..")
)


class MirLowererScalarsTest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def _assert_python_and_rust_parity(self, program: MirProgram) -> str:
    py_errors = verify_mir(program)
    self.assertEqual(py_errors, [], f"Python verifier failed: {py_errors}")
    py_text = print_mir(program)
    json_text = dumps_mir_json(program)

    with tempfile.TemporaryDirectory() as tmpdir:
      path = os.path.join(tmpdir, "lowered.smir.json")
      with open(path, "w", encoding="utf-8") as fh:
        fh.write(json_text)

      verify_proc = subprocess.run(
        [self.native_bin, "verify", path],
        capture_output=True,
        text=True,
      )
      self.assertEqual(
        verify_proc.returncode,
        0,
        f"Rust verifier failed: {verify_proc.stderr}",
      )

      print_proc = subprocess.run(
        [self.native_bin, "print", path],
        capture_output=True,
        text=True,
      )
      self.assertEqual(
        print_proc.returncode,
        0,
        f"Rust printer failed: {print_proc.stderr}",
      )
      self.assertEqual(print_proc.stdout, py_text)

    return py_text

  def test_arithmetic_floats_casts_and_unary_ops(self) -> None:
    src = """
    let FACTOR: int = 2;
    let BIAS: float = 1.5;

    func compute(x: int, y: float): float {
      let neg = -x;
      let widened: float = neg + y;
      let trunc: int = widened as int;
      let flag = !(trunc == 0);
      return flag ? (trunc * FACTOR + BIAS) : 0.0;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("global let FACTOR: int = 2;", text)
    self.assertIn("global let BIAS: float = 1.5;", text)
    self.assertIn("as float", text)
    self.assertIn("as int", text)
    self.assertIn("@FACTOR", text)
    self.assertIn("@BIAS", text)

  def test_short_circuit_boolean_and_control_flow(self) -> None:
    src = """
    func loop_mix(n: int): int {
      var total = 0;
      var i = 0;
      while i < n {
        i += 1;
        if i % 2 == 0 && i > 2 {
          continue;
        }
        if i == 9 || i > 20 {
          break;
        }
        total += i;
      }
      for k in range(0, 5, step = 2) {
        total += k;
      }
      return total;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn('panic "range() step argument must not be zero";', text)
    self.assertIn("switch", text)

  def test_int_enum_match_multi_pattern_and_multi_yield(self) -> None:
    src = """
    enum Dir {
      North = 0,
      East = 1,
      South = 2,
      West = 3,
    }

    func delta(d: Dir): int, int {
      return match d {
        Dir.North -> {
          yield 0, -1;
        },
        Dir.East, Dir.West -> {
          yield 1, 0;
        },
        ... -> {
          yield 0, 1;
        },
      };
    }

    @test
    func test_dir(): int {
      let dx, dy = delta(Dir.East);
      return dx * 10 + dy + (Dir.South as int);
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn(
      "enum Dir: int { North = 0, East = 1, South = 2, West = 3 };", text
    )
    self.assertIn("func delta(_1: Dir): int, int {", text)
    self.assertIn("test func test_dir(): int {", text)

  def test_named_args_defaults_globals_and_parallel_swap(self) -> None:
    src = """
    var trace: int = 0;

    func bump(tag: int, val: int): int {
      trace = trace * 10 + tag;
      return val;
    }

    func combine(a: int, b: int = 2, c: int = 3): int, int {
      return a * 100 + b * 10 + c, trace;
    }

    @test
    func test_order_and_swap(): int {
      trace = 0;
      var x = 1;
      var y = 2;
      x, y = y, x;
      let res, tr = combine(c = bump(9, 4), a = bump(1, x + y));
      return res + tr;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("global var trace: int = 0;", text)
    self.assertIn("@trace =", text)

  def test_diverging_assert_and_mutual_recursion(self) -> None:
    src = """
    func is_even(n: int): int {
      if n == 0 { return 1; }
      return is_odd(n - 1);
    }

    func is_odd(n: int): int {
      if n == 0 { return 0; }
      return is_even(n - 1);
    }

    func check_pos(x: int): int {
      if x > 0 { return x; }
      assert(false, "must be positive");
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn('panic "must be positive";', text)
    self.assertIn("call is_odd(", text)
    self.assertIn("call is_even(", text)

  def test_phase_1_e2e_sp_files_lower_and_verify_with_rust_parity(self) -> None:
    e2e_dir = os.path.join(_REPO_ROOT, "testing", "e2e")
    # arithmetic_test.sp lowers 100% strictly with no filter.
    arith = lower_file(os.path.join(e2e_dir, "arithmetic_test.sp"))
    self._assert_python_and_rust_parity(arith)

    filtered_cases: list[tuple[str, set[str]]] = [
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
        {"test_int_enum_value", "test_int_enum_comparison"},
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
    for filename, funcs in filtered_cases:
      with self.subTest(file=filename):
        prog = lower_file(os.path.join(e2e_dir, filename), only_functions=funcs)
        self._assert_python_and_rust_parity(prog)

  def test_range_forms_else_if_globals_and_dynamic_assert(self) -> None:
    src = """
    enum Flag {
      Off = 0,
      On = 1,
    }

    let NEG_I: int = -5;
    let NEG_F: float = -2.5;
    let INV_B: bool = !false;
    let INIT_FLAG: Flag = Flag.On;
    var acc: int = 0;

    func bump_acc(x: int) {
      acc += x;
      return;
    }

    func pair(a: int): int, int {
      return a, a + 1;
    }

    func forward_pair(a: int): int, int {
      return pair(a);
    }

    func main() {
      let _ = +NEG_I;
      assert(true);
      assert(INV_B, "must hold");
      if acc == 0 {
        bump_acc(1);
      } else if acc == 1 {
        bump_acc(2);
      } else {
        bump_acc(3);
      }
      {
        let shadow = 10;
        bump_acc(shadow);
      }
      for _ in range(3) {
        bump_acc(1);
      }
      for j in range(1, 4) {
        bump_acc(j);
      }
      for k in range(start = 2, stop = 5) {
        bump_acc(k);
      }
      for m in range(1, stop = 4, step = 1) {
        bump_acc(m);
      }
      var p1 = 0;
      var p2 = 0;
      p1, p2 = forward_pair(2);
      let q1, q2 = match INIT_FLAG {
        Flag.Off -> { yield 0, 0; },
        Flag.On -> { yield p1, p2; },
      };
      match true {
        true -> { bump_acc(q1 + q2); },
        false -> { bump_acc(-1); },
      };
      let sign = match -1 {
        -1 -> 10,
        ... -> 20,
      };
      let _ = sign + (NEG_F as int);
    }
    """
    prog = lower_source(src)
    self.assertIsNotNone(prog.entry_point)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("global let NEG_I: int = -5;", text)
    self.assertIn("global let NEG_F: float = -2.5;", text)
    self.assertIn("global let INV_B: bool = true;", text)
    self.assertIn("global let INIT_FLAG: Flag = Flag.On;", text)
    self.assertIn('panic "must hold";', text)

  def test_match_edge_cases_identity_cast_and_parallel_bindings(self) -> None:
    src = """
    let WIDE_F: float = 5;

    func pair(n: int): int, int {
      return n, n + 1;
    }

    func sink(v: int) {
      let _ = v as int;
    }

    func all_return(x: int): int {
      match x {
        1 -> { return 10; },
        ... -> { return 20; },
      };
    }

    func main() {
      let a, b = 1, 2;
      let c, d = match a {
        1 -> pair(b),
        ... -> pair(0),
      };
      let single = match c {
        1 -> { yield 100; },
        ... -> { yield 200; },
      };
      match d {
        1 -> sink(single),
        ... -> sink(0),
      };
      let _ = all_return(a) + (WIDE_F as int);
      return;
      sink(99);
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("global let WIDE_F: float = 5.0;", text)
    self.assertIn("unreachable;", text)

  def test_unsupported_construct_raises_lowering_error(self) -> None:
    unsupported_cases = [
      "struct Point { let x: int; }\n",
      'enum Color { Red = "red" }\n',
      "import std.math;\nfunc f() {}\n",
      "let g = 1 + 2;\nfunc f() {}\n",
      "func id<T>(x: T): T { return x; }\n",
      'func f() { let s = "hi"; }\n',
      "func f() { let a: [int] = [1, 2]; }\n",
      "func f(x: float): int { return match x { ... -> 1, }; }\n",
      "func f() { let xs: [int] = [1]; for x in xs { let _ = x; } }\n",
      "func f(x: int?) { if let v ?= x { let _ = v; } }\n",
      "func f(cb: (int) -> int): int { return cb(1); }\n",
      "func f(x: int) { guard x > 0 else { return; } }\n",
    ]
    for src in unsupported_cases:
      with self.subTest(src=src.strip()):
        with self.assertRaises(MirLoweringError):
          lower_source(src)

    with self.assertRaises(MirLoweringError):
      lower_source("func f() { return; }\n", only_functions={"nonexistent"})
    with self.assertRaises(SemanticError):
      lower_source("func f(): int { return true; }\n")


if __name__ == "__main__":
  unittest.main()
