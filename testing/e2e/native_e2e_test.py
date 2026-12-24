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
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor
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

# Phase 2 unlocked E2E fixtures: structs, delegation, generics, modules,
# constants (2A), plus optionals/guards/var-params (2B).
PHASE_2_E2E_FIXTURES: list[tuple[str, set[str] | None]] = [
  (
    "structs_and_methods_test.sp",
    {
      "test_default_fields",
      "test_method_call",
      "test_static_method",
      "test_struct_alias_static_method",
      "test_static_let_struct_constants",
    },
  ),
  (
    "inheritance_test.sp",
    {
      "test_qualified_ancestor_static_dispatch",
    },
  ),
  (
    "generics_test.sp",
    {
      "test_generic_struct_int",
      "test_generic_function_specialization",
      "test_generic_function_type_param_and_inference",
      "test_generic_struct_passed_across_functions",
    },
  ),
  ("stdlib_collision_test.sp", None),
  (
    "module_constants_test.sp",
    {
      "test_integer_constant_expr",
      "test_float_constant_expr",
      "test_struct_constant_expr",
      "test_module_var_state",
      "test_const_in_func_default",
    },
  ),
  (
    "expressions_and_casting_test.sp",
    {
      "test_float_to_int_cast",
      "test_enum_to_int_cast",
      "test_ternary_expression",
      "test_optional_chaining",
      "test_optional_chaining_none",
    },
  ),
  ("guards_and_traits_test.sp", None),
  (
    "var_params_test.sp",
    {
      "test_var_primitive_and_forwarding",
      "test_var_in_expr_and_multi_return",
    },
  ),
  (
    "optionals_test.sp",
    {
      "test_coalesce_none",
      "test_coalesce_value",
      "test_optional_unwrap_taken",
      "test_optional_unwrap_missed",
      "test_multi_optional_unwrap",
      "test_multi_optional_unwrap_failure",
      "test_if_var_module_global",
      "test_if_var_optional_param",
      "test_assert_not_none_unwraps_value",
    },
  ),
]

# Phase 3 unlocked E2E fixtures: ownership moves, `var` RAII overwrites, and
# full scalar/struct RAII destructors, drop flags, and diamond hierarchies.
PHASE_3_E2E_FIXTURES: list[tuple[str, set[str] | None]] = [
  (
    "ownership_and_move_test.sp",
    {
      "test_move_assignment",
      "test_move_into_function",
      "test_move_reinitialization",
    },
  ),
  (
    "var_params_test.sp",
    {
      "test_var_raii_overwrite_destroys_old",
    },
  ),
  ("raii_ownership_scalar_test.sp", None),
]

# Phase 4 unlocked E2E fixtures: runtime SpString, string-backed enums,
# Enum.from, f-strings (4A), CoW collections, fixed arrays, maps, and scoped
# `.get()` borrows (4B), followed by native std.* modules (4C).
PHASE_4_E2E_FIXTURES: list[tuple[str, set[str] | None]] = [
  ("enums_test.sp", None),
  ("expressions_and_casting_test.sp", None),
  ("strings_test.sp", None),
  (
    "strings_parsing_and_escapes_test.sp",
    {
      "test_string_find_utf8_and_patterns",
      "test_string_parsing_float_bool_and_radix",
      "test_enum_from_int_and_string",
    },
  ),
  ("arrays_test.sp", None),
  ("fixed_arrays_test.sp", None),
  ("maps_test.sp", None),
  ("generics_test.sp", None),
  ("module_constants_test.sp", None),
  ("optionals_test.sp", None),
  ("control_flow_test.sp", None),
  ("ownership_get_borrow_test.sp", None),
  (
    "var_params_test.sp",
    {
      "test_var_primitive_and_forwarding",
      "test_var_whole_collection_rebind",
      "test_var_field_and_index_lvalues",
      "test_var_in_expr_and_multi_return",
      "test_var_raii_overwrite_destroys_old",
    },
  ),
  (
    "collections_hof_and_methods_test.sp",
    {
      "test_array_pop_and_join",
      "test_map_keys_values_clear_and_for_var",
    },
  ),
  ("math_test.sp", None),
  ("std_fs_test.sp", None),
  ("std_os_test.sp", None),
  ("std_time_test.sp", None),
  ("std_utf8_test.sp", None),
  (
    "std_testing_assertions_test.sp",
    {
      "test_standalone_none_and_almost_eq",
    },
  ),
]

# Phase 5 unlocked E2E fixtures: closures/HOFs (5A), smart refs (5B), and
# arenas/protos/deep explicit_copy (5C).
PHASE_5_E2E_FIXTURES: list[tuple[str, set[str] | None]] = [
  ("closures_test.sp", None),
  ("collections_hof_and_methods_test.sp", None),
  (
    "ergonomics_safety_test.sp",
    {
      "test_constant_index_pairwise_mut",
      "test_escaping_closure_copyable_captures",
      "test_readonly_global_and_method_with_hof",
      "test_same_scope_destructorless_arena_order",
    },
  ),
  ("ownership_and_move_test.sp", None),
  (
    "heap_smart_refs_test.sp",
    {
      "test_unique_ref",
      "test_shared_ref_cycle_breaking",
      "test_shared_from_move",
    },
  ),
  ("soundness_interactions_test.sp", None),
  ("prototypes_inheritance_and_cow_test.sp", None),
  ("explicit_copy_test.sp", None),
  ("raii_and_cleanup_test.sp", None),
  (
    "prototypes_test.sp",
    {
      "test_proto_delegation",
      "test_proto_shadowing",
      "test_live_proto_mutation",
      "test_nested_struct_cow_isolation",
      "test_proto_static_factory_and_clone",
    },
  ),
]

# Phase 6 unlocked E2E fixtures: closed-world traits (6A) and stackless
# coroutines + remaining full-suite parity (6B).
PHASE_6_E2E_FIXTURES: list[tuple[str, set[str] | None]] = [
  ("traits_polymorphism_test.sp", None),
  ("generics_traits_and_modules_test.sp", None),
  ("inheritance_test.sp", None),
  ("cross_module_test.sp", None),
  ("prototypes_test.sp", None),
  ("heap_smart_refs_test.sp", None),
  ("feature_interactions_test.sp", None),
  ("functions_and_returns_test.sp", None),
  ("match_expressions_test.sp", None),
  ("recursion_test.sp", None),
  ("structs_and_methods_test.sp", None),
  ("var_params_test.sp", None),
  ("export_var_struct_test.sp", None),
  # Phase 6B: stackless coroutine state machines & remaining parity fixtures
  ("coroutines_test.sp", None),
  ("coroutines_advanced_test.sp", None),
  ("real_world_patterns_test.sp", None),
  ("ergonomics_safety_test.sp", None),
  ("negative_runtime_test.sp", None),
  ("raii_inheritance_and_control_flow_test.sp", None),
  ("strings_parsing_and_escapes_test.sp", None),
  ("cross_module_generics_test.sp", None),
  ("codegen_parity_test.sp", None),
  # Excludes `test_indexed_and_multi_raii_reassignment` where native runs
  # `[GuardedRes]` element `__del__` on scope exit (7, matching test comment)
  # while legacy Python/Lua skip array-element teardown (5).
  (
    "non_lifted_expr_parity_test.sp",
    {
      "test_lambda_ternary_and_coalesce",
      "test_lambda_optional_member_and_calls",
      "test_lambda_casts_and_nested_opt_eq",
      "test_lambda_reordered_ctors_inits_and_refs",
      "test_lambda_clone_with_initializer_and_arena",
      "test_liftable_defaults_and_reordered_base_init",
      "test_impl_instance_and_static_coroutines",
    },
  ),
  # Excludes `test_structural_eq_short_circuit_ternary_and_multivar` where
  # native uses structural equality on value structs (`Pair { 3, 4 } == Pair { 3, 4 }`)
  # while legacy Python/Lua compare plain structs by host object identity.
  (
    "numerics_operators_and_casts_test.sp",
    {
      "test_negative_div_mod_float_compound_and_casts",
      "test_match_lifting_guards_writebacks_and_nested_optionals",
    },
  ),
]


def resolve_native_jobs(jobs: int | None = None) -> int:
  """Resolves parallel worker count for native E2E Clang builds."""
  if jobs is not None and jobs > 0:
    return jobs
  raw = os.environ.get("SAPPHIRE_NATIVE_JOBS", "").strip()
  if raw.isdigit() and int(raw) > 0:
    return int(raw)
  return min(os.cpu_count() or 4, 8)


def build_and_run_mir_json(
  native_bin: str,
  mir_json: str,
  *,
  opt_level: str = "2",
  filter_test: str | None = None,
  env_overrides: Mapping[str, str] | None = None,
  dump_ll_out: list[str] | None = None,
) -> dict[str, Any]:
  """Compiles serialized MIR JSON to a native test binary and runs it."""
  with tempfile.TemporaryDirectory(prefix="sapphire_native_e2e_") as tmpdir:
    mir_path = os.path.join(tmpdir, "module.smir.json")
    bin_path = os.path.join(tmpdir, "test_runner")
    ll_path = os.path.join(tmpdir, "module.ll")
    with open(mir_path, "w", encoding="utf-8") as fh:
      fh.write(mir_json)

    build_cmd = [
      native_bin,
      "build",
      mir_path,
      "-o",
      bin_path,
      "--test",
      "--opt",
      opt_level,
    ]
    if dump_ll_out is not None:
      build_cmd.extend(["--emit-ll", ll_path])

    env = None
    if env_overrides:
      env = os.environ.copy()
      env.update(env_overrides)

    build_proc = subprocess.run(
      build_cmd,
      capture_output=True,
      text=True,
      env=env,
    )
    if dump_ll_out is not None and os.path.isfile(ll_path):
      with open(ll_path, encoding="utf-8") as ll_fh:
        dump_ll_out.append(ll_fh.read())
    if build_proc.returncode != 0:
      raise AssertionError(
        f"sapphire-native build failed (opt={opt_level}):\n"
        f"{build_proc.stdout}\n{build_proc.stderr}"
      )

    cmd = [bin_path]
    if filter_test is not None:
      cmd.append(filter_test)
    # Run inside tmpdir so parallel std_fs tests never collide on relative files.
    run_proc = subprocess.run(
      cmd,
      capture_output=True,
      text=True,
      cwd=tmpdir,
    )
    if run_proc.returncode != 0:
      raise AssertionError(
        f"Native test binary exited with {run_proc.returncode}:\n"
        f"{run_proc.stdout}\n{run_proc.stderr}"
      )
    return json.loads(run_proc.stdout)


def compile_and_run_native_tests(
  native_bin: str,
  *,
  source_path: str | None = None,
  source_text: str | None = None,
  only_functions: set[str] | None = None,
  opt_level: str = "2",
  filter_test: str | None = None,
  env_overrides: Mapping[str, str] | None = None,
  dump_ll_out: list[str] | None = None,
) -> dict[str, Any]:
  """Compiles a `.sp` file or snippet into a native test binary and runs it."""
  if source_path is not None:
    program = lower_file(source_path, only_functions=only_functions)
  elif source_text is not None:
    program = lower_source(source_text, only_functions=only_functions)
  else:
    raise ValueError("Provide either source_path or source_text")
  return build_and_run_mir_json(
    native_bin,
    dumps_mir_json(program),
    opt_level=opt_level,
    filter_test=filter_test,
    env_overrides=env_overrides,
    dump_ll_out=dump_ll_out,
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

  tasks: list[
    tuple[str, str, list[str], dict[str, Any], Future[dict[str, Any]]]
  ] = []
  max_workers = min(resolve_native_jobs(), max(1, len(prepared) * 2))
  with ThreadPoolExecutor(max_workers=max_workers) as pool:
    for filename, target_names, expected_map, mir_json in prepared:
      for opt in ("0", "2"):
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
        test_case.assertEqual(sorted(actual.keys()), target_names)
        for fn_name in target_names:
          test_case.assertEqual(
            actual[fn_name],
            expected_map[fn_name],
            msg=f"{filename}::{fn_name} (-O{opt}) mismatch",
          )


class NativePhase1E2ETest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def test_phase_1_e2e_fixtures_match_expectations_at_o0_and_o2(self) -> None:
    _assert_fixtures_match(self, self.native_bin, PHASE_1_E2E_FIXTURES)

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


class NativePhase2E2ETest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def test_phase_2_e2e_fixtures_match_expectations_at_o0_and_o2(self) -> None:
    _assert_fixtures_match(self, self.native_bin, PHASE_2_E2E_FIXTURES)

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


class NativePhase3E2ETest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def test_phase_3_e2e_fixtures_match_expectations_at_o0_and_o2(self) -> None:
    _assert_fixtures_match(self, self.native_bin, PHASE_3_E2E_FIXTURES)


class NativePhase4E2ETest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def test_phase_4_e2e_fixtures_match_expectations_at_o0_and_o2(self) -> None:
    _assert_fixtures_match(self, self.native_bin, PHASE_4_E2E_FIXTURES)


class NativePhase5E2ETest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def test_phase_5_e2e_fixtures_match_expectations_at_o0_and_o2(self) -> None:
    _assert_fixtures_match(self, self.native_bin, PHASE_5_E2E_FIXTURES)


class NativePhase6E2ETest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def test_phase_6_e2e_fixtures_match_expectations_at_o0_and_o2(self) -> None:
    _assert_fixtures_match(self, self.native_bin, PHASE_6_E2E_FIXTURES)


class NativeRunnerHelpersTest(unittest.TestCase):
  def test_resolve_native_jobs_respects_arg_and_env(self) -> None:
    from unittest.mock import patch

    self.assertEqual(resolve_native_jobs(3), 3)
    with patch.dict(os.environ, {"SAPPHIRE_NATIVE_JOBS": "5"}, clear=False):
      self.assertEqual(resolve_native_jobs(), 5)
    with patch.dict(os.environ, {"SAPPHIRE_NATIVE_JOBS": ""}, clear=False):
      self.assertGreaterEqual(resolve_native_jobs(), 1)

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

  def test_build_and_run_mir_json_passes_cwd_env_and_dump_ll(self) -> None:
    from unittest.mock import patch

    seen_calls: list[tuple[list[str], str | None, dict[str, str] | None]] = []

    def fake_run(cmd, *, capture_output, text, env=None, cwd=None):
      seen_calls.append((list(cmd), cwd, env))
      if "--emit-ll" in cmd:
        ll_idx = cmd.index("--emit-ll") + 1
        with open(cmd[ll_idx], "w", encoding="utf-8") as fh:
          fh.write("; fake llvm ir\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")
      return subprocess.CompletedProcess(cmd, 0, '{"t": 1}', "")

    dumped: list[str] = []
    with patch("testing.e2e.native_e2e_test.subprocess.run", side_effect=fake_run):
      res = build_and_run_mir_json(
        "fake-native",
        "{}",
        opt_level="2",
        env_overrides={"SAPPHIRE_NATIVE_SANITIZERS": "address,undefined"},
        dump_ll_out=dumped,
      )
    self.assertEqual(res, {"t": 1})
    self.assertEqual(dumped, ["; fake llvm ir\n"])
    self.assertEqual(len(seen_calls), 2)
    build_env = seen_calls[0][2]
    assert build_env is not None
    self.assertEqual(
      build_env["SAPPHIRE_NATIVE_SANITIZERS"], "address,undefined"
    )
    self.assertIsNotNone(seen_calls[1][1])


if __name__ == "__main__":
  unittest.main()
