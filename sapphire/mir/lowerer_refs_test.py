"""Colocated unit tests for Phase 5B heap smart references MIR lowering."""

from __future__ import annotations

import unittest

from sapphire.mir import assert_valid_mir, lower_source
from sapphire.mir.schema import CallTerm, IntrinsicCallee


class LowererRefsTest(unittest.TestCase):
  def test_ref_shared_weak_intrinsics_and_auto_deref(self) -> None:
    src = """
    struct Boxed {
      var val: int;
    }

    impl Boxed {
      func doubled(): int {
        return self.val * 2;
      }
    }

    func make_box(): Ref<Boxed> {
      return Ref(Boxed { val = 6 });
    }

    func exercise(): int {
      var r = Ref(Boxed { val = 10 });
      let r2 = copy r;
      let d = r2.doubled() + make_box().doubled();
      let s1 = SharedRef(move r);
      let s2 = s1.share();
      let w = s1.downgrade();
      var extra = 0;
      if let up ?= w.upgrade() {
        extra = up.val;
      }
      var ref_arr = Ref([1, 2]);
      ref_arr.push(3);
      var ref_map = Ref({"a": 4});
      ref_map.insert("b", 5);
      return d + s2.val + extra + ref_arr[2] + ref_map["b"];
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)
    fn = next(f for f in program.functions if f.name == "exercise")
    intrinsics = {
      bb.terminator.callee.name
      for bb in fn.blocks
      if isinstance(bb.terminator, CallTerm)
      and isinstance(bb.terminator.callee, IntrinsicCallee)
    }
    self.assertTrue(
      {
        "RefInit",
        "SharedRefInit",
        "SharedRefShare",
        "SharedRefDowngrade",
        "WeakRefUpgrade",
        "Array.push",
        "Map.insert",
      }.issubset(intrinsics)
    )


if __name__ == "__main__":
  unittest.main()
