"""Unit tests for BorrowChecker and Phase 2 ownership/soundness invariants."""

import unittest

from sapphire.semantics.type_checker import SemanticError
from testing.test_utils import TypeCheckerTestBase


class TestBorrowCheckerSoundness(TypeCheckerTestBase, unittest.TestCase):
  """Verifies borrow, freeze, arena, move, and lambda ownership soundness."""

  def _expect_error(self, source: str, needle: str) -> None:
    with self.assertRaises(SemanticError) as ctx:
      self._check(source)
    self.assertIn(needle.lower(), str(ctx.exception).lower())

  def test_double_mutable_local_borrow_rejected(self):
    self._expect_error(
      """
      struct S { var x: int = 0; }
      func swap_both(var a: S, var b: S) { a.x = 1; b.x = 2; }
      func main() {
        var s = S { x = 0 };
        var r1 = s;
        var r2 = s;
        swap_both(r1, r2);
      }
      """,
      "frozen",
    )

  def test_double_if_var_unwrap_rejected(self):
    self._expect_error(
      """
      struct S { var x: int = 0; }
      func main() {
        var opt: S? = S { x = 1 };
        if var a ?= opt {
          if var b ?= opt {
            a.x = 2;
            b.x = 3;
          }
        }
      }
      """,
      "frozen",
    )

  def test_arena_escape_via_if_var_and_local_borrow_rejected(self):
    self._expect_error(
      """
      proto Node { var v: int = 0; }
      func main() {
        var outer: [Node]? = [];
        if true {
          var a = Arena();
          let n = Node { v = 1 } in a;
          if var arr ?= outer {
            arr.push(n);
          }
        }
      }
      """,
      "arena",
    )

  def test_move_then_break_in_loop_marks_moved_after_loop(self):
    self._expect_error(
      """
      func consume(r: Ref<int>) {}
      func main() {
        var r = Ref(1);
        while true {
          if true {
            consume(move r);
            break;
          }
        }
        consume(move r);
      }
      """,
      "moved",
    )

  def test_stack_borrow_escape_through_call_copy_for_if_let_yield(self):
    cases = [
      """
      func id(f: () -> int): () -> int { return f; }
      func bad(): () -> int {
        var x = 1;
        let f = () -> x;
        return id(f);
      }
      """,
      """
      func bad(): () -> int {
        var x = 1;
        let fns = [() -> x];
        for f in fns { return f; }
        return () -> 0;
      }
      """,
      """
      func bad(): () -> int {
        var x = 1;
        let opt: (() -> int)? = () -> x;
        if let f ?= opt { return f; }
        return () -> 0;
      }
      """,
      """
      struct H { let f: () -> int; }
      func bad(): H {
        var x = 1;
        let h = H { f = () -> x };
        return copy h;
      }
      """,
      """
      func gen(): Coroutine<() -> int> {
        var x = 1;
        let f = () -> x;
        yield f;
      }
      """,
    ]
    for src in cases:
      with self.subTest(src=src.strip().splitlines()[0]):
        self._expect_error(src, "local variable 'x'")

  def test_lambda_returning_outer_ref_and_expr_lambda_checks(self):
    self._expect_error(
      """
      func main() {
        let r = Ref(1);
        let f: () -> Ref<int> = () -> { return r; };
        let _ = f();
      }
      """,
      "move-only",
    )
    self._expect_error(
      """
      func main() {
        let f = (r: Ref<int>) -> r;
        let _ = f;
      }
      """,
      "move-only",
    )
    self._expect_error(
      """
      func main() {
        let f: (int) -> int = (x: int) -> {
          if x > 0 { return 1; }
        };
        let _ = f(1);
      }
      """,
      "return",
    )

  def test_var_parameter_invariance_enforced(self):
    self._expect_error(
      """
      func f(var x: float) { x = 1.5; }
      func main() {
        var n: int = 1;
        f(n);
      }
      """,
      "invariant",
    )
    self._expect_error(
      """
      func grow(var a: [int]) { a.push(4); }
      func main() {
        var a: [int; 3] = [1, 2, 3];
        grow(a);
      }
      """,
      "fixed-size",
    )

  def test_stored_closure_mutating_collection_in_map_rejected(self):
    self._expect_error(
      """
      func main() {
        var arr = [1, 2, 3];
        let f: (int) -> int = (x: int) -> { arr.push(x); return x; };
        let _ = arr.map(f);
      }
      """,
      "aliasing",
    )

  def test_non_in_place_collection_methods_reject_move_only_elements(self):
    self._expect_error(
      """
      func main() {
        let a: [Ref<int>] = [Ref(1)];
        let _ = a.slice(0);
      }
      """,
      "move-only",
    )
    self._expect_error(
      """
      func main() {
        let a: [Ref<int>] = [Ref(1)];
        let _ = a.reverse();
      }
      """,
      "move-only",
    )

  def test_circular_struct_inheritance_reports_error_without_recursion_crash(
    self,
  ):
    self._expect_error(
      """
      struct A : B {}
      struct B : A {}
      func main() {
        let a = A {};
        a.foo();
      }
      """,
      "circular inheritance",
    )

  def test_receiver_expression_not_double_visited_on_move(self):
    self._check(
      """
      struct Box { var v: int = 0; }
      impl Box { func get(): int { return self.v; } }
      func make_box(r: Ref<int>): Box { return Box { v = 1 }; }
      func main() {
        let r = Ref(1);
        let x = make_box(move r).get();
        let _ = x;
      }
      """
    )

  def test_guard_var_inside_closure_detected_for_aliasing(self):
    self._expect_error(
      """
      struct S { var x: int = 0; }
      func run(f: () -> void, s: S?) { f(); }
      func main() {
        var opt: S? = S { x = 1 };
        let f: () -> void = () -> {
          guard var inner ?= opt else { return; }
          inner.x = 2;
        };
        run(f, opt);
      }
      """,
      "aliasing",
    )

  def test_local_borrow_aliased_with_source_in_call_rejected(self):
    self._expect_error(
      """
      struct Box { var v: int = 1; }
      func mutate_and_read(var a: Box, b: Box) { a.v += b.v; }
      func main() {
        var s = Box { v = 1 };
        var r = s;
        mutate_and_read(r, s);
      }
      """,
      "aliasing",
    )

  def test_let_borrow_while_var_local_borrow_live_rejected(self):
    self._expect_error(
      """
      struct Box { var v: int = 1; }
      func mutate_and_read(var a: Box, b: Box) { a.v += b.v; }
      func main() {
        var s = Box { v = 1 };
        var r1 = s;
        let r2 = s;
        mutate_and_read(r1, r2);
      }
      """,
      "frozen",
    )

  def test_for_in_while_var_local_borrow_live_rejected(self):
    self._expect_error(
      """
      func main() {
        var arr = [1, 2, 3];
        var r = arr;
        for x in arr {
          r.push(x);
        }
      }
      """,
      "frozen",
    )

  def test_if_var_unwrap_aliased_with_source_in_call_rejected(self):
    self._expect_error(
      """
      struct Box { var v: int = 1; }
      func mutate_and_read(var a: Box, b: Box?) { a.v += 1; }
      func main() {
        var opt: Box? = Box { v = 1 };
        if var inner ?= opt {
          mutate_and_read(inner, opt);
        }
      }
      """,
      "aliasing",
    )

  def test_const_index_local_borrow_aliased_with_same_index_rejected(self):
    self._expect_error(
      """
      struct Box { var v: int = 1; }
      func read_and_mut(b: Box, var a: Box) { a.v += b.v; }
      func main() {
        var arr = [Box { v = 1 }, Box { v = 2 }];
        var b0 = arr[0];
        read_and_mut(arr[0], b0);
      }
      """,
      "aliasing",
    )

  def test_const_index_local_borrow_disjoint_index_and_multiple_let_allowed(
    self,
  ):
    self._check(
      """
      struct Box { var v: int = 1; }
      func read_both(a: Box, b: Box): int { return a.v + b.v; }
      func main() {
        var arr = [Box { v = 1 }, Box { v = 2 }];
        var b0 = arr[0];
        arr[1].v = 99;
        b0.v = 10;
        let r1 = arr[0];
        let r2 = arr[0];
        let _ = read_both(r1, r2);
      }
      """
    )


if __name__ == "__main__":
  unittest.main()
