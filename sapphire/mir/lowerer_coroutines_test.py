"""Colocated unit tests for Phase 6B coroutine, Range, and match MIR lowering."""

from __future__ import annotations

import unittest

from sapphire.mir.lowerer import lower_source
from sapphire.mir.printer import print_mir
from sapphire.mir.schema import CoroutineFunc
from sapphire.mir.verifier import assert_valid_mir


class MirCoroutinesLoweringTest(unittest.TestCase):
  """Tests AST-to-MIR lowering for coroutines, Range values, and structural match."""

  def test_yielding_coroutine_step_is_done_reset_and_optional_chain(
    self,
  ) -> None:
    src = """
    func counter(start: int, label: String): Coroutine<int> {
      var idx = start;
      let prefix = label;
      if prefix.size() > 0 {
        yield idx;
      }
      idx += 1;
      yield idx;
    }

    func main(): int {
      var co = counter(10, "ok");
      let a = co.step() ?? 0;
      let done = co.is_done();
      co.reset();
      var opt_co: Coroutine<int>? = counter(5, "hi");
      let b = opt_co?.step() ?? 0;
      return done ? a : a + b;
    }
    """
    prog = lower_source(src)
    assert_valid_mir(prog)
    text = print_mir(prog)
    coro_fns = [f for f in prog.functions if isinstance(f.kind, CoroutineFunc)]
    self.assertEqual(len(coro_fns), 1)
    self.assertEqual(coro_fns[0].name, "counter")
    self.assertIn("yield ", text)
    self.assertIn("@intrinsic(Coroutine.step)", text)
    self.assertIn("@intrinsic(Coroutine.is_done)", text)
    self.assertIn("@intrinsic(Coroutine.reset)", text)

  def test_void_coroutine_and_coroutine_lambda(self) -> None:
    src = """
    func stepper(): Coroutine<void> {
      yield;
      yield;
    }

    func main(): int {
      var s = stepper();
      s.step();
      let make_gen = (base: int) -> Coroutine<int> {
        yield base;
        yield base + 1;
      };
      var g = make_gen(7);
      return g.step() ?? -1;
    }
    """
    prog = lower_source(src)
    assert_valid_mir(prog)
    coro_names = [
      f.name for f in prog.functions if isinstance(f.kind, CoroutineFunc)
    ]
    self.assertIn("stepper", coro_names)
    self.assertTrue(any(n.startswith("__closure_") for n in coro_names))

  def test_first_class_range_and_structural_match(self) -> None:
    src = """
    enum Mode {
      Idle = 1,
      Run = 2,
    }

    func main(): int {
      let r: Range = range(start = 6, stop = 0, step = -2);
      var total = 0;
      for idx in r {
        total += idx;
      }
      let pair = [1, 2];
      let hit = match pair {
        [1, 2] -> 10,
        ... -> 0
      };
      let m = match Mode.Run {
        Idle -> 1,
        Run -> 2
      };
      return total + hit + m;
    }
    """
    prog = lower_source(src)
    assert_valid_mir(prog)
    text = print_mir(prog)
    self.assertIn("@intrinsic(Range.init)", text)
    self.assertIn("@intrinsic(Range.start)", text)
    self.assertIn("@intrinsic(Array.eq)", text)

  def test_capturing_coroutine_lambda_struct_param_and_rvalue_receiver(
    self,
  ) -> None:
    src = """
    struct Box { var n: int; }

    func oneshot(val: int): Coroutine<int> {
      yield val;
    }

    func main(): int {
      let scale = 3;
      let label = "tag";
      let make_gen = (b: Box) -> Coroutine<int> {
        yield b.n + scale + label.size();
      };
      let bx = Box { n = 4 };
      var co = make_gen(bx);
      let v = co.step() ?? 0;
      let done = oneshot(1).is_done();
      return done ? 0 : v + bx.n;
    }
    """
    prog = lower_source(src)
    assert_valid_mir(prog)
    text = print_mir(prog)
    self.assertIn("@intrinsic(Coroutine.is_done)", text)


if __name__ == "__main__":
  unittest.main()
