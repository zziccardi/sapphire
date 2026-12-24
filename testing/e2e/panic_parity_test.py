"""Phase 1 fail-fast panic parity tests across Python, Lua 5.1, and Native AOT.

Verifies that unrecoverable runtime invariant violations exit with a non-zero
status code across all backends:
- integer division by zero
- integer modulo by zero
- non-finite `float as int` (`NaN`, `+inf`, `-inf`)
- failed `assert(cond, msg)`
- `range(...)` with `step == 0`
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from sapphire.code_gen.transpiler import transpile_file
from sapphire.mir import dumps_mir_json, lower_source
from tools.diff_compiler import resolve_native_binary

_REPO_ROOT = os.path.abspath(
  os.path.join(os.path.dirname(__file__), "..", "..")
)


def _find_lua() -> str | None:
  return shutil.which("lua5.1") or shutil.which("lua") or shutil.which("luajit")


class ScalarPanicParityTest(unittest.TestCase):
  native_bin: str = ""
  lua_bin: str | None = None

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)
    cls.lua_bin = _find_lua()

  def _run_python_source(self, source: str) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory(prefix="sapphire_panic_py_") as tmpdir:
      sp_path = os.path.join(tmpdir, "case.sp")
      py_path = os.path.join(tmpdir, "case.py")
      with open(sp_path, "w", encoding="utf-8") as fh:
        fh.write(source)
      transpile_file(sp_path, py_path, target="python")
      return subprocess.run(
        [sys.executable, py_path], capture_output=True, text=True
      )

  def _run_lua_source(self, source: str) -> subprocess.CompletedProcess[str]:
    assert self.lua_bin is not None
    with tempfile.TemporaryDirectory(prefix="sapphire_panic_lua_") as tmpdir:
      sp_path = os.path.join(tmpdir, "case.sp")
      lua_path = os.path.join(tmpdir, "case.lua")
      with open(sp_path, "w", encoding="utf-8") as fh:
        fh.write(source)
      transpile_file(sp_path, lua_path, target="lua", sourcemap=False)
      return subprocess.run(
        [self.lua_bin, lua_path], capture_output=True, text=True
      )

  def _run_native_source(
    self, source: str, *, opt_level: str
  ) -> subprocess.CompletedProcess[str]:
    program = lower_source(source)
    with tempfile.TemporaryDirectory(prefix="sapphire_panic_nat_") as tmpdir:
      mir_path = os.path.join(tmpdir, "case.smir.json")
      bin_path = os.path.join(tmpdir, "case_bin")
      with open(mir_path, "w", encoding="utf-8") as fh:
        fh.write(dumps_mir_json(program))
      build = subprocess.run(
        [
          self.native_bin,
          "build",
          mir_path,
          "-o",
          bin_path,
          "--opt",
          opt_level,
        ],
        capture_output=True,
        text=True,
      )
      self.assertEqual(
        build.returncode,
        0,
        f"Native build failed (-O{opt_level}): {build.stderr}",
      )
      return subprocess.run([bin_path], capture_output=True, text=True)

  def _assert_all_backends_panic(
    self,
    name: str,
    source: str,
    expected_native_substr: str,
    *,
    check_lua: bool = True,
  ) -> None:
    py_res = self._run_python_source(source)
    self.assertNotEqual(
      py_res.returncode,
      0,
      f"{name}: Python backend unexpectedly succeeded (stdout={py_res.stdout!r})",
    )

    if check_lua and self.lua_bin is not None:
      lua_res = self._run_lua_source(source)
      self.assertNotEqual(
        lua_res.returncode,
        0,
        f"{name}: Lua backend unexpectedly succeeded "
        f"(stdout={lua_res.stdout!r})",
      )

    for opt in ("0", "2"):
      nat_res = self._run_native_source(source, opt_level=opt)
      self.assertNotEqual(
        nat_res.returncode,
        0,
        f"{name}: Native -O{opt} unexpectedly succeeded",
      )
      self.assertIn(
        "Sapphire panic:",
        nat_res.stderr,
        f"{name}: Native -O{opt} missing panic banner on stderr",
      )
      self.assertIn(
        expected_native_substr,
        nat_res.stderr,
        f"{name}: Native -O{opt} stderr missing {expected_native_substr!r}",
      )

  def test_integer_div_and_mod_by_zero_panic(self) -> None:
    div_src = """
    func divide(a: int, b: int): int { return a / b; }
    func main() { let _ = divide(10, 0); }
    """
    self._assert_all_backends_panic(
      "int_div_zero", div_src, "integer division by zero"
    )

    mod_src = """
    func modulo(a: int, b: int): int { return a % b; }
    func main() { let _ = modulo(10, 0); }
    """
    self._assert_all_backends_panic(
      "int_mod_zero", mod_src, "integer modulo by zero"
    )

  def test_non_finite_float_to_int_casts_panic(self) -> None:
    cases = [
      ("nan_to_int", "0.0 / 0.0"),
      ("pos_inf_to_int", "1.0 / 0.0"),
      ("neg_inf_to_int", "-1.0 / 0.0"),
    ]
    for label, expr in cases:
      with self.subTest(case=label):
        src = f"""
        func cast_it(x: float): int {{ return x as int; }}
        func main() {{ let _ = cast_it({expr}); }}
        """
        self._assert_all_backends_panic(
          label, src, "non-finite or out-of-range float to int"
        )

  def test_failed_assert_and_zero_range_step_panic(self) -> None:
    assert_src = """
    func require_pos(x: int): int {
      assert(x > 0, "x must be positive");
      return x;
    }
    func main() { let _ = require_pos(-3); }
    """
    self._assert_all_backends_panic(
      "assert_false", assert_src, "x must be positive"
    )

    # All three backends (Python, Lua, Native) fail fast on step == 0.
    range_src = """
    func bad_range(step: int): int {
      var s = 0;
      for i in range(0, 5, step) {
        s += i;
      }
      return s;
    }
    func main() { let _ = bad_range(0); }
    """
    self._assert_all_backends_panic(
      "range_zero_step",
      range_src,
      "range() step argument must not be zero",
    )

  def test_phase_4_stdlib_and_collection_panics(self) -> None:
    cases = [
      (
        "math_ceil_nan",
        """
        import std.math as math;
        func main() { let _ = math.ceil(0.0 / 0.0); }
        """,
        "math.ceil: cannot convert non-finite float",
      ),
      (
        "math_floor_inf",
        """
        import std.math as math;
        func main() { let _ = math.floor(1.0 / 0.0); }
        """,
        "math.floor: cannot convert non-finite float",
      ),
      (
        "os_set_env_invalid_key",
        """
        import std.os as os;
        func main() { os.set_env("BAD=KEY", "1"); }
        """,
        "os.set_env: invalid environment variable name",
      ),
      (
        "time_sleep_non_finite",
        """
        import std.time as time;
        func main() { time.sleep(0.0 / 0.0); }
        """,
        "time.sleep: duration must be a finite number",
      ),
      (
        "testing_fail",
        """
        import std.testing as testing;
        func main() { testing.fail("boom from testing"); }
        """,
        "boom from testing",
      ),
      (
        "array_oob_index",
        """
        func main() {
          let xs: [int] = [1, 2];
          var idx = 5;
          let _ = xs[idx];
        }
        """,
        "out of bounds",
      ),
      (
        "map_missing_key",
        """
        func main() {
          let m: [String: int] = {"a": 1};
          let _ = m["missing"];
        }
        """,
        "not found in map",
      ),
    ]
    for label, src, expected_substr in cases:
      with self.subTest(case=label):
        self._assert_all_backends_panic(label, src, expected_substr)

  def test_expect_accumulator_nonfatal_native(self) -> None:
    """Verifies `std.testing.expect_*` accumulates failures without aborting early."""
    src = """
    import std.testing as testing;

    @test
    func test_two_expects() {
      testing.expect_eq(1, 2, "first_expect_failure");
      testing.expect_true(false, "second_expect_failure");
    }
    """
    program = lower_source(src)
    with tempfile.TemporaryDirectory(prefix="sapphire_expect_") as tmpdir:
      mir_path = os.path.join(tmpdir, "expect.smir.json")
      bin_path = os.path.join(tmpdir, "expect_bin")
      with open(mir_path, "w", encoding="utf-8") as fh:
        fh.write(dumps_mir_json(program))
      build = subprocess.run(
        [
          self.native_bin,
          "build",
          mir_path,
          "-o",
          bin_path,
          "--opt",
          "0",
          "--test",
        ],
        capture_output=True,
        text=True,
      )
      self.assertEqual(build.returncode, 0, build.stderr)
      run = subprocess.run(
        [bin_path],
        capture_output=True,
        text=True,
      )
      self.assertNotEqual(run.returncode, 0)
      combined = run.stdout + run.stderr
      self.assertIn("first_expect_failure", combined)
      self.assertIn("second_expect_failure", combined)


if __name__ == "__main__":
  unittest.main()
