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
      "must match the exact type",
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
      "temporary value",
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
      "temporary value",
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

  def test_match_arm_block_statement_walkers_track_closure_escape(self):
    """Closure borrows flow through every statement kind in a match arm."""
    prelude = "struct Box { var v: int; }\n"
    arm_bodies = [
      # Assignment to a tracked local.
      "var g = () -> 0; g = () -> b.v; yield g;",
      # If/else statement.
      "let f = () -> b.v; if flag { yield f; } else { yield () -> 0; }",
      # Guard binding.
      "let o: (() -> int)? = () -> b.v;"
      " guard let f ?= o else { return () -> 0; } yield f;",
      # Collection element + for loop.
      "var fs: [() -> int] = []; fs.push(() -> b.v);"
      " for f in fs { yield f; } yield () -> 0;",
      # If-let binding.
      "let o: (() -> int)? = () -> b.v;"
      " if let f ?= o { yield f; } yield () -> 0;",
      # Nested match expression.
      "yield match flag { true -> () -> b.v, false -> () -> 0 };",
    ]
    for body in arm_bodies:
      code = (
        prelude
        + "func esc(flag: bool): () -> int {\n"
        + "  let b = Box { v = 42 };\n"
        + "  return match flag {\n"
        + f"    true -> {{ {body} }},\n"
        + "    false -> () -> 0,\n"
        + "  };\n"
        + "}\n"
      )
      with self.subTest(body=body):
        self._expect_error(code, "capturing local variable 'b'")

  def test_boxing_escape_and_arena_lifetime_errors(self):
    """Rejects arena/stack-borrow escapes through boxes, sinks, and returns."""
    cases = [
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          let r = Ref(n);
        }
        """,
        "Cannot box arena-dependent value from 'a' inside 'Ref'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          let r = SharedRef(n);
        }
        """,
        "Cannot box arena-dependent value from 'a' inside 'SharedRef'",
      ),
      (
        """
        struct Box { var v: int; }
        func f() {
          var x = Box { v = 1 };
          let g = () -> x.v;
          let r = Ref(g);
        }
        """,
        "capturing local stack borrow 'x' inside 'Ref'",
      ),
      (
        """
        func f() {
          var x = 1;
          let g = () -> x;
          let r = SharedRef(g);
        }
        """,
        "capturing local stack borrow 'x' inside 'SharedRef'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        struct Holder { var n: Node; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          let h = Holder { n = n };
          let r = Ref(h);
        }
        """,
        "Cannot box arena-dependent value from 'a' inside 'Ref'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var outer: [Node] = [];
          if true {
            var a = Arena();
            outer.push(Node { v = 1 } in a);
          }
        }
        """,
        "cannot hold a reference to an object allocated in nested arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var outer = Arena();
          var inner = Arena();
          let n = Node { v = 1 } in inner;
          let m = clone n in outer;
        }
        """,
        "Cannot clone prototype from shorter-lived Arena 'inner'",
      ),
      (
        """
        proto Node { var v: int = 0; var next: Node?; }
        func f() {
          var a = Arena();
          var n = Node { v = 1 } in a;
          if true {
            var b = Arena();
            let m = Node { v = 2 } in b;
            n.next = m;
          }
        }
        """,
        "cannot hold a reference to an object allocated in nested arena 'b'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func make(var a: Arena): Node { return Node { v = 1 } in a; }
        func f(): Node {
          var a = Arena();
          return make(a);
        }
        """,
        "Cannot return a reference to an object allocated in local arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f(): Node {
          var a = Arena();
          let n = Node { v = 1 } in a;
          return n;
        }
        """,
        "Cannot return a reference to an object allocated in local arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f(): [Node] {
          var a = Arena();
          let n = Node { v = 1 } in a;
          return [n];
        }
        """,
        "Cannot return a reference to an object allocated in local arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f(): Node? {
          var a = Arena();
          let n = Node { v = 1 } in a;
          return match true { true -> n, false -> n };
        }
        """,
        "Cannot return a reference to an object allocated in local arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f(var out: [Node]) {
          var a = Arena();
          out.push(Node { v = 1 } in a);
        }
        """,
        "cannot hold a reference to an object allocated in nested arena 'a'",
      ),
    ]
    for code, message in cases:
      with self.subTest(message=message, code=code.strip().splitlines()[1]):
        self._expect_error(code, message)

  def test_valid_arena_stores_are_accepted(self):
    """Accepts outer-arena map stores and param-backed pushes."""
    cases = [
      """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          var outer: [int: Node] = {};
          if true {
            let n = Node { v = 1 } in a;
            outer[1] = n;
          }
        }
      """,
      """
        proto Node { var v: int = 0; }
        func f(var out: [Node], n: Node) {
          out.push(n);
        }
      """,
      """
        proto Node { var v: int = 0; }
        func f(var out: [Node], var a: Arena) {
          out.push(Node { v = 1 } in a);
        }
      """,
    ]
    for code in cases:
      with self.subTest(code=code.strip().splitlines()[1]):
        self._check(code)

  def test_mutating_method_and_prototype_alias_conflicts(self):
    """Rejects non-lvalue mutators and proto/clone aliasing in one call."""
    cases = [
      (
        """
        struct Counter { var n: int; }
        impl Counter { var func bump() { self.n += 1; } }
        func mk(): Counter { return Counter { n = 1 }; }
        func f() {
          mk().bump();
        }
        """,
        "on a temporary value",
      ),
      (
        """
        proto Base { var v: int = 0; }
        func both(var a: Base, b: Base) {}
        func f() {
          var a = Arena();
          var p = Base { v = 1 } in a;
          var c = clone p in a;
          both(a = p, b = c);
        }
        """,
        "prototype 'p' is mutably borrowed while its cloned descendant 'c'",
      ),
      (
        """
        proto Base { var v: int = 0; }
        func both(a: Base, var b: Base) {}
        func f() {
          var a = Arena();
          var p = Base { v = 1 } in a;
          var c = clone p in a;
          both(a = c, b = p);
        }
        """,
        "prototype 'p' is mutably borrowed while its cloned descendant 'c'",
      ),
      (
        """
        proto Base { var v: int = 0; }
        func both(var a: Base, b: Base) {}
        func f(flag: bool) {
          var a = Arena();
          var p = Base { v = 1 } in a;
          let c = flag ? clone p in a : clone p in a;
          both(a = p, b = c);
        }
        """,
        "prototype 'p' is mutably borrowed while its cloned descendant 'c'",
      ),
      (
        """
        func two(var a: [[int]], b: [int]) {}
        func f() {
          var xs: [[int]] = [[1], [2]];
          two(a = xs, b = xs[1]);
        }
        """,
        "Aliasing conflict: variable 'xs' (or a sub-field)",
      ),
    ]
    for code, message in cases:
      with self.subTest(message=message, code=code.strip().splitlines()[1]):
        self._expect_error(code, message)
    valid = [
      """
      struct Counter { var n: int; }
      impl Counter { var func bump() { self.n += 1; } }
      struct W { var c: Counter?; }
      func f(var w: W) {
        w.c?.bump();
      }
      """,
      """
      proto Node { var v: int = 0; var kids: [Node] = []; }
      func f() {
        var a = Arena();
        var p = Node { v = 1 } in a;
        var c = clone p in a;
        var holder: [Node] = [clone c in a];
        var g = [c, p];
        var m: [int: Node] = { 1: c };
        var o = true ? c : p;
      }
      """,
      """
      func use(var cb: () -> void) {}
      func f() {
        var n = 0;
        var fs: [() -> void] = [];
        fs.push(() -> { n += 1; });
        let t = (true ? () -> n : () -> n);
      }
      """,
    ]
    for code in valid:
      with self.subTest(code=code.strip().splitlines()[1]):
        self._check(code)

  def test_arena_moves_clone_blocks_and_nested_allocations(self):
    """Rejects stale/moved/shorter-lived arena references across clones and calls."""
    cases = [
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          var b = Arena();
          b = move a;
          let m = clone n in b;
        }
        """,
        "Cannot use 'n' because its Arena 'a' has been moved.",
      ),
      (
        """
        proto Node { var v: int = 0; }
        struct Plain { var count: int; var n: Node; }
        func f() {
          var a = Arena();
          var p = Plain { count = 1, n = Node { v = 1 } in a };
          if true {
            var b = Arena();
            p = Plain { count = 2, n = Node { v = 2 } in b };
          }
        }
        """,
        "cannot hold a reference to an object allocated in nested arena 'b'",
      ),
      (
        """
        proto Node { var v: int = 0; var kids: [Node] = []; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          if true {
            var b = Arena();
            let m = clone n {
              var x = Node { v = 3 } in b;
              self.kids.push(x);
              if true { self.kids.push(x); }
              for k in self.kids { self.kids.push(x); }
            } in a;
          }
        }
        """,
        "Cannot store reference from shorter-lived Arena 'b' inside object tied to Arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func mk(var a: Arena): Node { return Node { v = 1 } in a; }
        func f() {
          var a = Arena();
          var outer: [Node] = [];
          if true {
            var b = Arena();
            outer.push(mk(b));
          }
        }
        """,
        "nested arena 'b'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          let h = (() -> Node { return Node { v = 1 } in a; })();
          var b = Arena();
          var outer: [Node] = [];
          if true {
            var c = Arena();
            outer.push((() -> Node { return Node { v = 1 } in c; })());
          }
        }
        """,
        "nested arena 'c'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        struct Wrap { var n: Node; }
        func f() {
          var outer: [Wrap] = [];
          if true {
            var c = Arena();
            let w = Wrap { n = Node { v = 1 } in c };
            outer.push(w);
          }
        }
        """,
        "nested arena 'c'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          var x = Node { v = 1 } in a;
          var b = move a;
          var y = x;
          a = Arena();
          y = x;
        }
        """,
        "Cannot use 'x' because its Arena 'a' has been moved.",
      ),
    ]
    for code, message in cases:
      with self.subTest(message=message, code=code.strip().splitlines()[1]):
        self._expect_error(code, message)
    valid = [
      """
      proto Node { var v: int = 0; var other: Node?; }
      func f() {
        var a = Arena();
        var b = Arena();
        let n = Node { v = 1 } in a;
        b = Arena();
        let m = clone n in b;
      }
      """,
      """
      proto Node { var v: int = 0; var other: Node?; }
      func f() {
        var a = Arena();
        let n = Node { v = 1 } in a;
        let m = clone n { self.other = n; } in a;
      }
      """,
    ]
    for code in valid:
      with self.subTest(code=code.strip().splitlines()[1]):
        self._check(code)

  def test_local_constant_index_disjointness(self):
    """Local immutable constant indices (int arithmetic, strings, enums) prove disjointness."""
    valid = [
      """
      struct Box { var v: int; }
      func swap_boxes(var a: Box, var b: Box) { let t = a.v; a.v = b.v; b.v = t; }
      func main() {
        var arr = [Box { v = 1 }, Box { v = 2 }, Box { v = 3 }];
        let i = 0;
        let j = 1;
        let k = j + 1;
        swap_boxes(arr[i], arr[j]);
        swap_boxes(arr[j], arr[k]);
        swap_boxes(arr[i], arr[i + 2]);
        var b0 = arr[i];
        var b1 = arr[j];
        b0.v += b1.v;
      }
      """,
      """
      struct Box { var v: int; }
      enum Slot { Left, Right }
      func swap_boxes(var a: Box, var b: Box) { let t = a.v; a.v = b.v; b.v = t; }
      func main() {
        var by_name: [String: Box] = {"a": Box { v = 1 }, "b": Box { v = 2 }};
        let k1 = "a";
        let k2 = "b";
        swap_boxes(by_name[k1], by_name[k2]);
        var by_slot: [Slot: Box] = {Slot.Left: Box { v = 3 }, Slot.Right: Box { v = 4 }};
        let e1 = Slot.Left;
        let e2 = Slot.Right;
        swap_boxes(by_slot[e1], by_slot[e2]);
      }
      """,
    ]
    for code in valid:
      self._check(code)

    invalid = [
      # Same constant value via arithmetic
      """
      struct Box { var v: int; }
      func swap_boxes(var a: Box, var b: Box) {}
      func main() {
        var arr = [Box { v = 1 }, Box { v = 2 }];
        let i = 1;
        let j = 2 - 1;
        swap_boxes(arr[i], arr[j]);
      }
      """,
      # Negative constant array index is invalid and treated as dynamic
      """
      struct Box { var v: int; }
      func swap_boxes(var a: Box, var b: Box) {}
      func main() {
        var arr = [Box { v = 1 }];
        let i = -1;
        let j = 0;
        swap_boxes(arr[i], arr[j]);
      }
      """,
      # Mutable var index is dynamic
      """
      struct Box { var v: int; }
      func swap_boxes(var a: Box, var b: Box) {}
      func main() {
        var arr = [Box { v = 1 }, Box { v = 2 }];
        var i = 0;
        let j = 1;
        swap_boxes(arr[i], arr[j]);
      }
      """,
      # Parameter index is dynamic
      """
      struct Box { var v: int; }
      func swap_boxes(var a: Box, var b: Box) {}
      func main(i: int) {
        var arr = [Box { v = 1 }, Box { v = 2 }];
        let j = 1;
        swap_boxes(arr[i], arr[j]);
      }
      """,
      # Uninitialized let assigned in branches is dynamic
      """
      struct Box { var v: int; }
      func swap_boxes(var a: Box, var b: Box) {}
      func main(cond: bool) {
        var arr = [Box { v = 1 }, Box { v = 2 }];
        let i: int;
        if cond { i = 0; } else { i = 1; }
        let j = 1;
        swap_boxes(arr[i], arr[j]);
      }
      """,
      # Declaration-site evaluation prevents inner-scope shadowing aliasing hole
      """
      struct Box { var v: int; }
      func swap_boxes(var a: Box, var b: Box) {}
      func main() {
        var arr = [Box { v = 1 }, Box { v = 2 }];
        let a = 1;
        {
          let b = a;
          let a = 0;
          let c = 1;
          swap_boxes(arr[b], arr[c]);
        }
      }
      """,
    ]
    for code in invalid:
      self._expect_error(code, "aliasing")

  def test_field_path_closure_capture_aliasing(self):
    """Closures check call-site aliasing at field and constant-index granularity."""
    valid = [
      # Disjoint field read + mutable arg, disjoint field write + mutable arg
      """
      struct Pair { var a: int; var b: int; }
      func apply_int(var dst: int, f: () -> int): int { dst += f(); return dst; }
      func run_both(var dst: int, f: () -> void) { dst += 1; f(); }
      func main() {
        var p = Pair { a = 10, b = 20 };
        let _ = apply_int(p.b, () -> p.a);
        run_both(p.b, () -> void { p.a += 5; });
        let reader = () -> p.a;
        let _ = apply_int(p.b, reader);
        let nested = () -> int {
          let inner = () -> p.a;
          return inner();
        };
        let _ = apply_int(p.b, nested);
      }
      """,
      # Constant-index array capture, local borrow capture, struct method capture,
      # single closure touching overlapping indices internally, and pre-bound
      # collection callback mutating sibling field.
      """
      struct Cell { var v: int; }
      struct State {
        var items: [int];
        var count: int;
        var left: Cell;
        var right: Cell;
      }
      impl State {
        var func bump_count() { self.count += 1; }
      }
      func apply_cell(var c: Cell, f: () -> int): int { c.v += f(); return c.v; }
      func run_void(f: () -> void) { f(); }
      func main(dyn_idx: int) {
        var s = State {
          items = [1, 2, 3],
          count = 0,
          left = Cell { v = 4 },
          right = Cell { v = 5 },
        };
        let sub = s.left;
        let _ = apply_cell(s.right, () -> sub.v);
        let _ = apply_cell(s.right, () -> int { s.bump_count(); return s.count; });
        let cb = (x: int) -> int { s.count += 1; return x * 2; };
        let _ = s.items.map(cb);
        let i = 0;
        let j = 1;
        var cells = [Cell { v = 1 }, Cell { v = 2 }];
        let _ = apply_cell(cells[j], () -> cells[i].v);
        // Single closure touching overlapping indices internally must not self-conflict.
        run_void(() -> void { cells[0].v = 1; cells[dyn_idx].v = 2; });
      }
      """,
    ]
    for code in valid:
      self._check(code)

    invalid = [
      # Same field read + mutable arg
      """
      struct Pair { var a: int; var b: int; }
      func apply_int(var dst: int, f: () -> int): int { dst += f(); return dst; }
      func main() {
        var p = Pair { a = 1, b = 2 };
        let _ = apply_int(p.a, () -> p.a);
      }
      """,
      # Parent struct mutable arg + child field read in closure
      """
      struct Pair { var a: int; var b: int; }
      func apply_pair(var dst: Pair, f: () -> int): int { dst.a += f(); return dst.a; }
      func main() {
        var p = Pair { a = 1, b = 2 };
        let _ = apply_pair(p, () -> p.a);
      }
      """,
      # Whole root read in closure + field mutable arg
      """
      struct Pair { var a: int; var b: int; }
      func read_pair(x: Pair): int { return x.a; }
      func apply_int(var dst: int, f: () -> int): int { dst += f(); return dst; }
      func main() {
        var p = Pair { a = 1, b = 2 };
        let _ = apply_int(p.b, () -> read_pair(p));
      }
      """,
      # Stored closure in struct capturing overlapping field
      """
      struct Pair { var a: int; var b: int; }
      struct CbBox { var f: () -> int; }
      func run(var dst: int, box: CbBox): int { dst += box.f(); return dst; }
      func main() {
        var p = Pair { a = 1, b = 2 };
        let box = CbBox { f = () -> p.a };
        let _ = run(p.a, box);
      }
      """,
      # Pre-bound collection callback mutating the SAME field being iterated
      """
      struct State { var items: [int]; var count: int; }
      func main() {
        var s = State { items = [1, 2], count = 0 };
        let cb = (x: int) -> int { s.items.push(x); return x; };
        let _ = s.items.map(cb);
      }
      """,
      # Prototype ancestor conflict still caught when closure reads descendant field
      """
      proto Node { var a: int = 1; var b: int = 2; }
      func apply_int(var dst: int, f: () -> int): int { dst += f(); return dst; }
      func main() {
        var arena = Arena();
        var base = Node { a = 1, b = 2 } in arena;
        let child = clone base in arena;
        let _ = apply_int(base.b, () -> child.a);
      }
      """,
    ]
    for code in invalid:
      self._expect_error(code, "aliasing")

  def test_nested_holder_capture_freezes_and_guard_else_scope(self):
    """Outer closure holders updated inside nested blocks freeze captured RAII
    values against moves, and `guard` else blocks still cannot see newly
    introduced guard bindings.
    """
    cases = [
      # Outer closure array populated inside nested if/for blocks must freeze
      # captured RAII `r` against `move` until `cbs` is last used.
      (
        """
        struct Res { let id: int; }
        impl Res { func __del__() {} }
        func consume(r: Res) {}
        func main() {
          let r = Res { id = 1 };
          var cbs: [() -> int] = [];
          if true {
            for i in range(2) {
              let k = i;
              cbs.push(() -> r.id + k);
            }
          }
          consume(move r);
          let _ = cbs[0]();
        }
        """,
        "live closure 'cbs'",
      ),
      # Outer closure reassigned inside a `while` loop freezes its RAII capture.
      (
        """
        struct Res { let id: int; }
        impl Res { func __del__() {} }
        func consume(r: Res) {}
        func main(flag: bool) {
          let r = Res { id = 1 };
          var cb: () -> int = () -> 0;
          while flag {
            cb = () -> r.id;
            break;
          }
          consume(move r);
          let _ = cb();
        }
        """,
        "live closure 'cb'",
      ),
      # `guard` else block must still reject referencing the newly bound `val`.
      (
        """
        func main(opt: int?): int {
          guard let val ?= opt else {
            return val;
          }
          return val;
        }
        """,
        "Undefined identifier 'val'",
      ),
    ]
    for code, expected in cases:
      self._expect_error(code, expected)


if __name__ == "__main__":
  unittest.main()
