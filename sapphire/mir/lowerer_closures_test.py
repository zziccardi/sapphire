"""Colocated unit tests for Phase 5A closures, indirect calls, and array HOFs."""

from __future__ import annotations

import unittest

from sapphire.mir import assert_valid_mir, lower_source
from sapphire.mir.schema import (
  AssignStmt,
  CallTerm,
  ClosureFunc,
  IndirectCallee,
  IntrinsicCallee,
  MakeClosureRvalue,
)


class LowererClosuresTest(unittest.TestCase):
  def test_lambda_and_captures_emit_env_struct_and_make_closure(self) -> None:
    src = """
    func demo(offset: int): int {
      let shift = (x: int) -> x + offset;
      return shift(5);
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)

    closure_fns = [
      fn for fn in program.functions if isinstance(fn.kind, ClosureFunc)
    ]
    self.assertEqual(len(closure_fns), 1)
    env_def = program.type_defs[closure_fns[0].kind.env_def]
    self.assertTrue(env_def.name.startswith("__Env_"))

    demo = next(fn for fn in program.functions if fn.name == "demo")
    has_make = any(
      isinstance(stmt, AssignStmt)
      and isinstance(stmt.rvalue, MakeClosureRvalue)
      for bb in demo.blocks
      for stmt in bb.statements
    )
    has_indirect = any(
      isinstance(bb.terminator, CallTerm)
      and isinstance(bb.terminator.callee, IndirectCallee)
      for bb in demo.blocks
    )
    self.assertTrue(has_make)
    self.assertTrue(has_indirect)

  def test_first_class_function_ref_and_struct_field_callback(self) -> None:
    src = """
    func triple(x: int): int {
      return x * 3;
    }

    struct Runner {
      var cb: (int) -> int;
    }

    func run_it(): int {
      let runner = Runner { cb = triple };
      return runner.cb(7);
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)
    fnref_fns = [
      fn
      for fn in program.functions
      if isinstance(fn.kind, ClosureFunc) and fn.name.startswith("__fnref_")
    ]
    self.assertEqual(len(fnref_fns), 1)

  def test_nested_transitive_capture_and_var_param_capture(self) -> None:
    src = """
    func add_via_closure(var x: int, delta: int) {
      let inner = () -> void {
        let bump = () -> void {
          x += delta;
        };
        bump();
      };
      inner();
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)
    closure_fns = [
      fn for fn in program.functions if isinstance(fn.kind, ClosureFunc)
    ]
    self.assertEqual(len(closure_fns), 2)

  def test_array_hof_map_filter_reduce_and_sort_by(self) -> None:
    src = """
    func hofs(): int {
      var nums = [3, 1, 2];
      let doubled = nums.map(x -> x * 2);
      let evens = doubled.filter(x -> x > 2);
      let total = evens.reduce(0, (a: int, b: int) -> a + b, reverse = true);
      let sorted = nums.sort(by = (a: int, b: int) -> a - b);
      var fixed: [int; 2] = [1, 2];
      fixed.map(x -> x + 1, in_place = true);
      fixed.reverse(in_place = true);
      return total + sorted[0] + fixed[0];
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)
    hofs = next(fn for fn in program.functions if fn.name == "hofs")
    intrinsics = {
      bb.terminator.callee.name
      for bb in hofs.blocks
      if isinstance(bb.terminator, CallTerm)
      and isinstance(bb.terminator.callee, IntrinsicCallee)
    }
    self.assertIn("Array.sort_by", intrinsics)
    self.assertIn("Array.reverse", intrinsics)

  def test_mutable_local_capture_and_drop_type_hofs(self) -> None:
    src = """
    func exercise(): int {
      var acc = 1;
      let bump = (d: int) -> void {
        acc += d;
      };
      bump(4);
      var nums = [1, 2, 3, 4];
      nums.filter(x -> x > 2, in_place = true);
      let words = ["a", "hi", "world"];
      let long_words = words.filter(s -> s.size() > 1);
      let joined = long_words.reduce("", (a: String, b: String) -> a + b);
      return acc + nums.size() + joined.size();
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)


if __name__ == "__main__":
  unittest.main()
