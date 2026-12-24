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

  def test_smart_ref_borrow_auto_deref_and_optional_view(self) -> None:
    """Verifies Ref/SharedRef auto-deref for borrow T, borrow var T, T?."""
    src = """
    struct Node {
      var val: int;
    }

    func read_node(n: Node): int {
      return n.val;
    }

    func bump_node(var n: Node) {
      n.val += 1;
    }

    func read_opt(n: Node?): int {
      if let inner ?= n {
        return inner.val;
      }
      return 0;
    }

    func make_node(): Ref<Node> {
      return Ref(Node { val = 9 });
    }

    func exercise(): int {
      var r = Ref(Node { val = 5 });
      bump_node(r);
      let a = read_node(r);
      let b = read_opt(r);
      let c = read_node(make_node()) + read_opt(make_node());
      let s = SharedRef(move r);
      return a + b + c + read_node(s) + read_opt(s);
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)
    fn = next(f for f in program.functions if f.name == "exercise")
    # Ensure no temporary Optional local created for borrow view owns a drop.
    from sapphire.mir.schema import OptionalType

    opt_locals = [
      loc
      for loc in fn.locals
      if isinstance(program.types[loc.type_id], OptionalType)
    ]
    self.assertTrue(opt_locals)
    self.assertTrue(all(not loc.needs_drop for loc in opt_locals))

  def test_for_loop_borrows_unique_owned_elements(self) -> None:
    """Verifies immutable loops over structs holding Ref<T> borrow in place."""
    src = """
    struct Box {
      var val: int;
    }

    struct Holder {
      var item: Ref<Box>?;
    }

    func sum_holders(arr: [Holder], by_key: Map<String, Holder>): int {
      var total = 0;
      for h in arr {
        if let v ?= h.item {
          total += v.val;
        }
      }
      for _, h in by_key {
        if let v ?= h.item {
          total += v.val;
        }
      }
      return total;
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)
    fn = next(f for f in program.functions if f.name == "sum_holders")
    intrinsics = {
      bb.terminator.callee.name
      for bb in fn.blocks
      if isinstance(bb.terminator, CallTerm)
      and isinstance(bb.terminator.callee, IntrinsicCallee)
    }
    self.assertIn("Array.elem_ptr", intrinsics)
    self.assertIn("Map.entry_val_ptr", intrinsics)

  def test_smart_ref_coercion_rvalue_borrows_methods_and_moves(self) -> None:
    """Covers Ref<T> RAII coercion, rvalue borrow coercion, and method dispatch."""
    src = """
    trait Greeter {
      func greet(): int;
    }
    struct Bot {
      var code: int = 7;
    }
    impl Greeter for Bot {
      func greet(): int { return self.code; }
    }
    func gen(): Coroutine<int> {
      yield 3;
    }
    func take_opt_str(s: String?): int {
      if let v ?= s { return v.size(); }
      return 0;
    }
    func take_mut_opt(var x: int?): int {
      return x ?? 0;
    }
    func make_str(): String { return "hi"; }
    func exercise(): int {
      let sr = Ref<String>("hello");
      let a = take_opt_str(sr);
      let b = take_opt_str(make_str());
      let b2 = take_opt_str(Ref<String>("rval"));
      let c = take_mut_opt(42);
      let s_len = sr.size();
      let tr: Ref<Greeter> = Ref<Greeter>(Bot { code = 5 });
      let g = tr.greet();
      var cr = Ref(gen());
      let y = cr.step() ?? 0;
      return a + b + b2 + c + s_len + g + y;
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)


if __name__ == "__main__":
  unittest.main()
