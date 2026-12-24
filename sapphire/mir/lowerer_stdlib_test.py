"""Colocated unit tests for Phase 4C native `std.*` MIR lowering."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from sapphire.mir import (
  MirProgram,
  dumps_mir_json,
  lower_source,
  print_mir,
  verify_mir,
)
from tools.diff_compiler import resolve_native_binary


class MirStdlibLowererTest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary()

  def _assert_python_and_rust_parity(self, program: MirProgram) -> str:
    errors = verify_mir(program)
    self.assertEqual(errors, [], msg=f"Python MIR verifier failed: {errors}")
    py_text = print_mir(program)
    with tempfile.TemporaryDirectory() as tmpdir:
      smir_path = Path(tmpdir) / "stdlib.smir.json"
      smir_path.write_text(dumps_mir_json(program), encoding="utf-8")
      proc = subprocess.run(
        [self.native_bin, "print", str(smir_path)],
        capture_output=True,
        text=True,
      )
      self.assertEqual(proc.returncode, 0, msg=proc.stderr)
      self.assertEqual(proc.stdout, py_text)
    return py_text

  def test_std_math_fs_os_time_utf8_and_testing_parity(self) -> None:
    src = """
    import std.math as math;
    import std.fs as fs;
    import std.os as os;
    import std.time as time;
    import std.utf8 as utf8;
    import std.testing as testing;

    func demo(): int {
      let m = math.min(1, 2) + math.max(3, 4);
      let sd = math.safe_div(7, 2) ?? 0;
      let sq = math.sqrt(9.0) ?? 0.0;
      let lg = math.log(100.0, 10.0) ?? 0.0;
      let pw = math.pow(2.0, 3.0);
      let c = math.ceil(1.2) + math.floor(2.8) + math.ceil(5);
      let ok_w = fs.write_file("tmp.txt", "abc");
      let ok_e = fs.exists("tmp.txt");
      let rd = fs.read_file("tmp.txt") ?? "";
      let ok_r = fs.remove_file("tmp.txt");
      let argv = os.args();
      os.set_env("SP_TEST", "ok");
      let env_v = os.get_env("SP_TEST") ?? "";
      let t = time.now();
      time.sleep(0.0);
      let u_sz = utf8.size("a💡b") ?? 0;
      let u_off = utf8.offset("a💡b", 2) ?? 0;
      let u_sub = utf8.sub("a💡b", 1, 2);
      testing.assert_true(ok_w || ok_e || ok_r || t >= 0.0);
      testing.assert_false(false);
      testing.expect_eq(actual = m, expected = 5);
      testing.expect_ne(expected = "x", actual = u_sub);
      testing.assert_almost_eq(sq + lg + pw, 13.0, epsilon = 0.01);
      let missing: int? = none;
      testing.assert_none(missing);
      let present: int? = 7;
      let unwrapped = testing.assert_not_none(present);
      if unwrapped < 0 {
        testing.fail("unreachable");
        os.exit(1);
      }
      return sd + c + argv.size() + rd.size() + env_v.size() + u_sz + u_off;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    for intr in (
      "StdMath.min",
      "StdMath.max",
      "StdMath.safe_div",
      "StdMath.sqrt",
      "StdMath.log",
      "StdMath.pow",
      "StdMath.ceil",
      "StdMath.floor",
      "StdFs.write_file",
      "StdFs.exists",
      "StdFs.read_file",
      "StdFs.remove",
      "StdOs.args",
      "StdOs.set_env",
      "StdOs.get_env",
      "StdOs.exit",
      "StdTime.now",
      "StdTime.sleep",
      "StdUtf8.size",
      "StdUtf8.offset",
      "StdUtf8.sub",
      "StdTesting.fail",
    ):
      self.assertIn(f"@intrinsic({intr})", text)

  def test_testcase_suite_lowering_and_rust_parity(self) -> None:
    """Verifies `TestCase` suite wrappers, `set_up`/`tear_down`, and assertions."""
    src = """
    import std.testing;

    struct MathSuite {
      var base: int;
    }

    impl testing.TestCase for MathSuite {
      var func set_up() {
        self.base = 10;
      }

      var func tear_down() {
        self.base = 0;
      }

      @test
      func test_add() {
        self.assert_eq(self.base + 5, 15);
        self.expect_true(self.base > 0);
      }

      @test
      var func test_mut() {
        self.base += 2;
        self.assert_eq(self.base, 12);
      }
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("test func MathSuite.test_add(): void", text)
    self.assertIn("test func MathSuite.test_mut(): void", text)
    self.assertIn("MathSuite.set_up(", text)
    self.assertIn("MathSuite.tear_down(", text)
    self.assertIn("@intrinsic(StdTesting.fail)", text)

  def test_testing_assert_eq_propagates_empty_collection_types(self) -> None:
    """Verifies untyped `[]`/`{}` inherit sibling types in `assert_eq`."""
    src = """
    import std.testing;

    @test
    func test_empty_collections() {
      let nums: [int] = [];
      let counts: Map<String, int> = {};
      testing.assert_eq(nums, []);
      testing.assert_eq([], nums);
      testing.assert_eq(counts, {});
      testing.assert_ne(nums, [1]);
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("@intrinsic(Array.eq)", text)
    self.assertIn("@intrinsic(Map.eq)", text)

  def test_testing_optional_eq_and_dynamic_expect_message(self) -> None:
    """Covers optional promotion in expect_eq/assert_eq and dynamic messages."""
    src = """
    import std.testing;

    @test
    func test_optional_and_dynamic_msg() {
      let a: int? = 42;
      let b: int? = 42;
      let n: int? = none;
      let tag = "case1";
      testing.expect_eq(a, 42);
      testing.expect_eq(42, a);
      testing.expect_eq(none, n);
      testing.expect_eq(a, b);
      testing.expect_true(a == b, f"mismatch {tag}");
      testing.assert_true(a == b, f"fatal {tag}");
      assert(a == b, f"builtin {tag}");
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("@intrinsic(StdTesting.expect_fail)", text)
    self.assertIn("@intrinsic(StdTesting.fail)", text)


if __name__ == "__main__":
  unittest.main()
