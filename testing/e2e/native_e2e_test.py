"""Native AOT end-to-end tests validated against `_expectations.py`.

Compiles every Sapphire E2E fixture in `EXPECTATIONS` through the Stage 1
native pipeline:

    .sp -> Python AST/semantics -> MIR (.smir.json) -> Rust sapphire-native
    (MIR verify + LLVM 18 IR + clang -O0/-O2) -> native binary execution

and compares every `@test` return value against `EXPECTATIONS`.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from sapphire.mir import dumps_mir_json, lower_file
from testing.e2e._expectations import EXPECTATIONS
from tools.native_runner import (
  build_and_run_mir_json,
  compile_and_run_native_tests,
  resolve_e2e_opt_levels,
  resolve_native_binary,
  resolve_native_jobs,
)

_E2E_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_E2E_DIR, "..", ".."))

# Explicit, empty-by-default skip list so new EXPECTATIONS fixtures are never
# silently omitted from native AOT or ASan/UBSan coverage.
_NATIVE_E2E_SKIP: frozenset[str] = frozenset()


def get_native_e2e_fixtures() -> list[tuple[str, set[str] | None]]:
  """Returns the canonical, deduplicated list of native E2E fixtures."""
  return [
    (filename, None)
    for filename in sorted(EXPECTATIONS)
    if filename not in _NATIVE_E2E_SKIP
  ]


NATIVE_E2E_FIXTURES: list[tuple[str, set[str] | None]] = (
  get_native_e2e_fixtures()
)


def _assert_fixtures_match(
  test_case: unittest.TestCase,
  native_bin: str,
  fixtures: list[tuple[str, set[str] | None]],
) -> None:
  # Lower each `.sp` file once on the main thread (ImportLoaderMixin caches are
  # shared), then parallelize Clang `-O0`/`-O2` builds and binary runs.
  prepared: list[tuple[str, list[str], dict[str, Any], str]] = []
  for filename, only_funcs in fixtures:
    expected_map = EXPECTATIONS[filename]
    target_names = (
      sorted(only_funcs)
      if only_funcs is not None
      else sorted(expected_map.keys())
    )
    sp_path = os.path.join(_E2E_DIR, filename)
    mir_json = dumps_mir_json(lower_file(sp_path, only_functions=only_funcs))
    prepared.append((filename, target_names, expected_map, mir_json))

  opt_levels = resolve_e2e_opt_levels()
  tasks: list[
    tuple[str, str, list[str], dict[str, Any], Future[dict[str, Any]]]
  ] = []
  max_workers = min(
    resolve_native_jobs(), max(1, len(prepared) * len(opt_levels))
  )
  with ThreadPoolExecutor(max_workers=max_workers) as pool:
    for filename, target_names, expected_map, mir_json in prepared:
      for opt in opt_levels:
        fut = pool.submit(
          build_and_run_mir_json,
          native_bin,
          mir_json,
          opt_level=opt,
        )
        tasks.append((filename, opt, target_names, expected_map, fut))

    # Assert in deterministic fixture/opt order on the main unittest thread.
    for filename, opt, target_names, expected_map, fut in tasks:
      with test_case.subTest(file=filename, opt=f"-O{opt}"):
        actual = fut.result()
        # Standalone `@test` functions must match `EXPECTATIONS` 1:1; dotted
        # `TestCase` suite methods (e.g. `Suite.test_foo`) also execute here
        # for native/ASan coverage without requiring top-level EXPECTATIONS.
        standalone_actual = sorted(k for k in actual if "." not in k)
        test_case.assertEqual(standalone_actual, target_names)
        for fn_name in target_names:
          test_case.assertEqual(
            actual[fn_name],
            expected_map[fn_name],
            msg=f"{filename}::{fn_name} (-O{opt}) mismatch",
          )


class NativeE2ETest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def test_all_e2e_fixtures_match_expectations_at_o0_and_o2(self) -> None:
    _assert_fixtures_match(self, self.native_bin, NATIVE_E2E_FIXTURES)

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

  def test_constructors_copy_hooks_inherited_methods_and_cross_module(
    self,
  ) -> None:
    with tempfile.TemporaryDirectory(prefix="sapphire_xmod_") as tmpdir:
      base_path = os.path.join(tmpdir, "base_mod.sp")
      app_path = os.path.join(tmpdir, "app_test.sp")
      with open(base_path, "w", encoding="utf-8") as fh:
        fh.write(
          """
          export { Scale, BasePoint, BASE_OFFSET }

          enum Scale { One = 1, Ten = 10 }
          let BASE_OFFSET: int = 5;

          struct BasePoint {
            var x: int = BASE_OFFSET;
          }

          impl BasePoint {
            var func add_x(dx: int) {
              self.x += dx;
            }

            func get_x(): int {
              return self.x;
            }
          }
          """
        )
      with open(app_path, "w", encoding="utf-8") as fh:
        fh.write(
          """
          import base_mod;
          import std.math;

          struct Empty {}

          struct Point2D: base_mod.BasePoint {
            var y: int = 2;
          }

          impl Point2D {
            func __init__(x: int, y: int) {
              self.x = x;
              self.y = y;
            }

            func __copy__(): Point2D {
              return Point2D(self.x + 100, self.y + 100);
            }
          }

          @test
          func test_ctor_copy_and_xmod_inheritance(): int {
            let _e = Empty {};
            var p = Point2D(3, 4);
            p.add_x(math.abs(-7));
            let c = copy p;
            let f_abs = math.abs(-2.5);
            // p.get_x() = 10, p.y = 4, c.x = 110, c.y = 104,
            // (f_abs * 2.0) as int = 5, Scale.Ten = 10 -> 243
            return p.get_x() + p.y + c.x + c.y + ((f_abs * 2.0) as int) +
                   (base_mod.Scale.Ten as int);
          }
          """
        )
      actual = compile_and_run_native_tests(
        self.native_bin, source_path=app_path, opt_level="2"
      )
      self.assertEqual(actual, {"test_ctor_copy_and_xmod_inheritance": 243})

  def test_nested_optionals_short_circuit_optional_methods_and_var_field(
    self,
  ) -> None:
    src = """
    var rhs_calls: int = 0;

    func fallback_val(): int {
      rhs_calls += 1;
      return 99;
    }

    struct Counter {
      var value: int = 0;
    }

    impl Counter {
      var func bump(delta: int): int {
        self.value += delta;
        return self.value;
      }
    }

    func bump_int(var n: int) {
      n += 1;
    }

    @test
    func test_nested_opt_and_eq(): int {
      let a: int?? = 12;
      let b: int?? = none;
      var sum = 0;
      if let inner_a ?= a {
        sum += inner_a ?? 0;
      }
      if let inner_b ?= b {
        sum += inner_b ?? 1000;
      }
      let c = 7 as int?;
      let d: int? = 12;
      let eq_ok = (d == (12 as int?)) && (c != none);
      return sum + (c ?? 0) + (eq_ok ? 100 : 0);
    }

    @test
    func test_coalesce_short_circuit_and_opt_method(): int {
      rhs_calls = 0;
      let present: int? = 5;
      let v1 = present ?? fallback_val();
      let absent: int? = none;
      let v2 = absent ?? fallback_val();
      var opt_c: Counter? = Counter { value = 10 };
      let m1 = opt_c?.bump(4) ?? -1;
      var c = Counter { value = 20 };
      bump_int(n = c.value);
      // v1=5, v2=99, rhs_calls=1, m1=14, opt_c.value=14, c.value=21 -> 154
      return v1 + v2 + rhs_calls + m1 + (opt_c?.value ?? 0) + c.value;
    }
    """
    actual = compile_and_run_native_tests(
      self.native_bin, source_text=src, opt_level="2"
    )
    self.assertEqual(actual["test_nested_opt_and_eq"], 119)
    self.assertEqual(actual["test_coalesce_short_circuit_and_opt_method"], 154)


class NativeRunnerHelpersTest(unittest.TestCase):
  def test_assert_fixtures_lowers_once_and_runs_isolated_cwd(self) -> None:
    from unittest.mock import patch

    lower_calls: list[str] = []
    build_opts: list[str] = []

    def fake_lower(path: str, only_functions=None):
      lower_calls.append(os.path.basename(path))
      return object()

    def fake_build(native_bin, mir_json, *, opt_level="2", **kwargs):
      build_opts.append(opt_level)
      return dict(EXPECTATIONS["arithmetic_test.sp"])

    with (
      patch.dict(os.environ, {"SAPPHIRE_NATIVE_E2E_OPT": ""}, clear=False),
      patch("testing.e2e.native_e2e_test.lower_file", side_effect=fake_lower),
      patch(
        "testing.e2e.native_e2e_test.dumps_mir_json", return_value="{}"
      ),
      patch(
        "testing.e2e.native_e2e_test.build_and_run_mir_json",
        side_effect=fake_build,
      ),
    ):
      _assert_fixtures_match(self, "fake-bin", [("arithmetic_test.sp", None)])

    self.assertEqual(lower_calls, ["arithmetic_test.sp"])
    self.assertEqual(sorted(build_opts), ["0", "2"])


if __name__ == "__main__":
  unittest.main()
