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

  def test_sem7_static_let_imported_const_and_non_lvalue_mutations_rejected(
    self,
  ):
    self._expect_error(
      """
      struct Box { var x: int = 1; }
      impl Box { var func bump() { self.x += 1; } }
      struct Holder { static let SHARED: Box = Box { x = 1 }; }
      func bad() { Holder.SHARED.bump(); }
      """,
      "constant field 'SHARED' of 'Holder'",
    )

    self._expect_error(
      """
      struct Box { var x: int = 1; }
      func mutate(var b: Box) { b.x = 99; }
      struct Holder { static let SHARED: Box = Box { x = 1 }; }
      func bad() { mutate(Holder.SHARED); }
      """,
      "constant field 'SHARED' of 'Holder'",
    )

    self._expect_error(
      """
      struct Box { var x: int = 1; }
      impl Box { var func bump() { self.x += 1; } }
      func bad(flag: bool) {
        let a = Box { x = 1 };
        let b = Box { x = 2 };
        (flag ? a : b).bump();
      }
      """,
      "non-lvalue",
    )

    self._expect_error(
      """
      struct Box { var x: int = 1; }
      func mutate(var b: Box) { b.x = 99; }
      func bad(flag: bool) {
        let a = Box { x = 1 };
        let b = Box { x = 2 };
        mutate(flag ? a : b);
      }
      """,
      "non-lvalue",
    )

    # Imported module `let` export cannot be mutated via method, push, or var
    import os
    import tempfile

    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.type_checker import SemanticError, TypeChecker

    with tempfile.TemporaryDirectory() as tmp:
      mod_path = os.path.join(tmp, "const_mod.sp")
      with open(mod_path, "w") as f:
        f.write(
          """
          export { Box, CONST_BOX, CONST_ARR }
          struct Box { var x: int = 1; }
          impl Box { var func bump() { self.x += 1; } }
          let CONST_BOX: Box = Box { x = 1 };
          let CONST_ARR: [int] = [1, 2];
          """
        )
      main_path = os.path.join(tmp, "main.sp")
      for bad_stmt, expected in (
        ("const_mod.CONST_BOX.bump();", "constant variable"),
        ("const_mod.CONST_ARR.push(99);", "constant variable"),
        ("mutate(const_mod.CONST_BOX);", "constant variable"),
      ):
        src = f"""
        import const_mod;
        func mutate(var b: const_mod.Box) {{ b.x = 99; }}
        func main() {{ {bad_stmt} }}
        """
        stream = CommonTokenStream(SapphireLexer(InputStream(src)))
        parser = SapphireParser(stream)
        tree = parser.program()
        self.assertEqual(parser.getNumberOfSyntaxErrors(), 0)
        ast = ASTBuilder().visit(tree)
        checker = TypeChecker(source_file_path=main_path)
        with self.assertRaises(SemanticError) as ctx:
          checker.check(ast)
        self.assertIn(expected, str(ctx.exception).lower())

  def test_sem26_coroutine_step_and_reset_mutability_checks(self):
    coro_def = """
    func gen(): Coroutine<int> { yield 1; }
    """
    self._expect_error(
      coro_def + "func bad() { let c = gen(); let _ = c.step(); }",
      "constant variable 'c'",
    )
    self._expect_error(
      coro_def + "func bad() { let c = gen(); c.reset(); }",
      "constant variable 'c'",
    )
    self._expect_error(
      coro_def
      + """
      struct Wrap { let co: Coroutine<int>; }
      func bad() { var w = Wrap { co = gen() }; let _ = w.co.step(); }
      """,
      "constant field 'co' of 'Wrap'",
    )
    self._expect_error(
      coro_def
      + """
      func bad() {
        var c = gen();
        let sr = SharedRef(move c);
        let _ = sr.step();
      }
      """,
      "SharedRef",
    )
    self._expect_error(
      coro_def
      + """
      func bad() {
        var c = gen();
        let sr = SharedRef(move c);
        sr.reset();
      }
      """,
      "SharedRef",
    )
    # Mutable var coroutine + read-only is_done() on let remain valid
    self._check(
      coro_def
      + """
      func ok() {
        var c = gen();
        let _ = c.step();
        c.reset();
        let c2 = gen();
        let _ = c2.is_done();
      }
      """
    )

  def test_sem9_match_block_arm_closure_stack_borrow_escape(self):
    self._expect_error(
      """
      struct Box { var v: int; }
      func escape(flag: bool): () -> int {
        let b = Box { v = 42 };
        return match flag {
          true -> { let f = () -> b.v; yield f; },
          false -> () -> 0,
        };
      }
      """,
      "capturing local variable 'b'",
    )

    self._expect_error(
      """
      struct Box { var v: int; }
      func escape_while(flag: bool): () -> int {
        let b = Box { v = 42 };
        return match flag {
          true -> { while true { let f = () -> b.v; yield f; } yield () -> 0; },
          false -> () -> 0,
        };
      }
      """,
      "capturing local variable 'b'",
    )

  def test_sem10_closure_factory_callee_and_var_param_sink_escape(self):
    self._expect_error(
      """
      func escape(): () -> int {
        var x = 42;
        let make = () -> () -> int { return () -> x; };
        return make();
      }
      """,
      "capturing local variable 'x'",
    )

    self._expect_error(
      """
      struct Box { var v: int; }
      func leak(b: Box, var out: [() -> int]) {
        out.push(() -> b.v);
      }
      """,
      "cannot escape",
    )

  def test_sem13_stored_closure_and_proto_clone_aliasing(self):
    self._expect_error(
      """
      struct Box { var v: int; }
      struct Holder { var cb: (Box) -> void; }
      func bad() {
        var b = Box { v = 1 };
        let h = Holder { cb = (x: Box) -> void { b.v = 99; } };
        h.cb(b);
      }
      """,
      "aliasing",
    )

    self._expect_error(
      """
      struct Box { var v: int; }
      func bad() {
        var b = Box { v = 1 };
        let cbs = [(x: Box) -> void { b.v = 99; }];
        cbs[0](b);
      }
      """,
      "aliasing",
    )

    self._expect_error(
      """
      proto Goblin { var hp: int = 10; }
      struct Holder { var g: Goblin; }
      func collide(var a: Goblin, h: Holder) { a.hp = 1; }
      func bad() {
        var a = Arena();
        var base = Goblin { hp = 10 } in a;
        let child = clone base in a;
        let holder = Holder { g = child };
        collide(base, holder);
      }
      """,
      "aliasing",
    )

    self._expect_error(
      """
      proto Goblin { var hp: int = 10; }
      func collide(var a: Goblin, b: Goblin) { a.hp = 1; }
      func bad() {
        var a = Arena();
        var base = Goblin { hp = 10 } in a;
        let child = clone base in a;
        let clones = [child];
        collide(base, clones[0]);
      }
      """,
      "aliasing",
    )

    self._expect_error(
      """
      proto Goblin { var hp: int = 10; }
      struct Holder { var g: Goblin; }
      func collide(var a: Goblin, h: Holder) { a.hp = 1; }
      func bad() {
        var a = Arena();
        var base = Goblin { hp = 10 } in a;
        let child = clone base in a;
        collide(base, Holder { g = child });
      }
      """,
      "aliasing",
    )

  def test_projected_self_field_receiver_borrows_disjoint_vs_overlapping(self):
    # Disjoint self-field mutation while passing a `guard let` borrow from
    # another field of `self` is allowed.
    self._check(
      """
      struct Scene { var title: String; }
      struct Engine {
        var scenes: [String: Scene];
        var count: int = 0;
      }
      impl Engine {
        var func _record(s: Scene) {
          self.count += 1;
        }
        var func run(id: String) {
          guard let scene ?= self.scenes.get(id) else { return; }
          self._record(scene);
        }
      }
      """
    )

    # Overlapping self-field mutation while passing a `guard let` borrow from
    # the same field is rejected.
    self._expect_error(
      """
      struct Scene { var title: String; }
      struct Engine {
        var scenes: [String: Scene];
        var count: int = 0;
      }
      impl Engine {
        var func _clear_scenes(s: Scene) {
          self.scenes.clear();
          self.count += 1;
        }
        var func run(id: String) {
          guard let scene ?= self.scenes.get(id) else { return; }
          self._clear_scenes(scene);
        }
      }
      """,
      "aliasing",
    )

    # Direct field-vs-method overlap still emits field aliasing conflict.
    self._expect_error(
      """
      struct Box { var v: int; }
      struct Pair { var a: Box; var b: Box; }
      impl Pair {
        var func touch_both(other: Box) {
          self.a.v += other.v;
          self.b.v += 1;
        }
        var func bad() {
          self.touch_both(self.a);
        }
      }
      """,
      "aliasing",
    )


if __name__ == "__main__":
  unittest.main()
