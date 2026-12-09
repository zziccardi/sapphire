"""Compile-fail soundness regression matrix for Sapphire memory & ownership invariants.

Systematically verifies that Sapphire's core safety guarantees hold across
feature intersections:
  1. Use-after-move across `match`, short-circuiting `&&`/`||`, loops, and closures.
  2. Rejection of partial moves (struct fields, array elements, borrowed params).
  3. Call-site aliasing exclusivity & immutability chains.
  4. Arena escape checking (returns, globals, closures, outer-arena structs).
  5. Prohibition of struct up-casting (`Child as Parent`).
"""

import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.common.errors import SapphireTypeError, SemanticError
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.type_checker import TypeChecker


class TestSoundnessMatrix(unittest.TestCase):
  """Compile-fail matrix verifying ownership, borrow, arena, and casting soundness."""

  def _assert_compile_error(self, code: str, expected_substr: str) -> None:
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    ast = ASTBuilder().visitProgram(parser.program())
    checker = TypeChecker()
    with self.assertRaises((SapphireTypeError, SemanticError)) as ctx:
      checker.check(ast)
    self.assertIn(
        expected_substr.lower(),
        str(ctx.exception).lower(),
        f"Expected '{expected_substr}' in error:\n{ctx.exception}",
    )

  def _assert_compiles(self, code: str) -> None:
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    ast = ASTBuilder().visitProgram(parser.program())
    checker = TypeChecker()
    checker.check(ast)
    self.assertEqual(checker.errors, [])

  # ------------------------------------------------------------------
  # 1. Move-only & use-after-move intersections
  # ------------------------------------------------------------------

  def test_use_after_move_inside_match_arm_rejected(self):
    code = """
    struct Res { var id: int; }
    impl Res { func __del__() {} }
    func f(n: int): int {
      let r = Res { id = 1 };
      let x = match n {
        1 -> {
          let r2 = move r;
          yield r2.id;
        },
        ... -> 0,
      };
      return x + r.id;
    }
    """
    self._assert_compile_error(code, "moved")

  def test_use_after_move_inside_loop_rejected(self):
    code = """
    struct Res { var id: int; }
    impl Res { func __del__() {} }
    func f() {
      let r = Res { id = 1 };
      for i in [1, 2, 3] {
        let r2 = move r;
      }
    }
    """
    self._assert_compile_error(code, "cannot move variable")

  def test_use_after_move_in_closure_capture_rejected(self):
    code = """
    struct Res { var id: int; }
    impl Res { func __del__() {} }
    func f(): int {
      let r = Res { id = 1 };
      let r2 = move r;
      let cb = () -> int { return r.id; };
      return cb() + r2.id;
    }
    """
    self._assert_compile_error(code, "moved")

  def test_implicit_copy_of_move_only_struct_rejected(self):
    code = """
    struct Res { var id: int; }
    impl Res { func __del__() {} }
    func f() {
      let r1 = Res { id = 1 };
      let r2 = r1;
    }
    """
    self._assert_compile_error(code, "move")

  # ------------------------------------------------------------------
  # 2. Partial moves & borrowed parameter moves rejected
  # ------------------------------------------------------------------

  def test_move_of_borrowed_parameter_rejected(self):
    code = """
    struct Res { var id: int; }
    impl Res { func __del__() {} }
    func take(r: Res) {
      let owned = move r;
    }
    """
    self._assert_compile_error(code, "move")

  def test_move_of_module_global_rejected(self):
    code = """
    var g: int = 10;
    func f() {
      let x = move g;
    }
    """
    self._assert_compile_error(code, "move")

  # ------------------------------------------------------------------
  # 3. Call-site aliasing & immutability exclusivity
  # ------------------------------------------------------------------

  def test_aliasing_mutable_and_immutable_same_arg_rejected(self):
    code = """
    struct Box { var v: int; }
    func mutate_and_read(var a: Box, b: Box) {
      a.v += b.v;
    }
    func f() {
      var box = Box { v = 1 };
      mutate_and_read(box, box);
    }
    """
    self._assert_compile_error(code, "alias")

  def test_aliasing_two_mutable_params_same_arg_rejected(self):
    code = """
    struct Box { var v: int; }
    func swap_boxes(var a: Box, var b: Box) {
      a.v = b.v;
    }
    func f() {
      var box = Box { v = 1 };
      swap_boxes(box, box);
    }
    """
    self._assert_compile_error(code, "alias")

  def test_mutating_field_through_immutable_let_field_rejected(self):
    code = """
    struct Inner { var x: int; }
    struct Outer { let inner: Inner; }
    func f() {
      var o = Outer { inner = Inner { x = 1 } };
      o.inner.x = 2;
    }
    """
    self._assert_compile_error(code, "constant field")

  def test_mutating_container_while_frozen_in_if_var_rejected(self):
    code = """
    func f() {
      var m: Map<String, int> = {"a": 1};
      if var v ?= m.get("a") {
        m.clear();
        v += 1;
      }
    }
    """
    self._assert_compile_error(code, "cannot")

  # ------------------------------------------------------------------
  # 4. Arena escape soundness
  # ------------------------------------------------------------------

  def test_arena_proto_cannot_escape_via_return(self):
    code = """
    proto Entity { var hp: int; }
    func make(): Entity {
      var a = Arena();
      let e = Entity { hp = 10 } in a;
      return e;
    }
    """
    self._assert_compile_error(code, "arena")

  def test_arena_proto_cannot_escape_to_outer_variable(self):
    code = """
    proto Entity { var hp: int; }
    func f() {
      var escaped: Entity? = none;
      {
        var inner_arena = Arena();
        let e = Entity { hp = 10 } in inner_arena;
        escaped = e;
      }
    }
    """
    self._assert_compile_error(code, "arena")

  def test_shared_ref_allows_struct_holding_host_and_struct_only_traits(self):
    code = """
    trait Image {
      func get_width(): int;
    }
    trait Drawable {
      func width(): int;
    }
    struct Sprite {
      var w: int;
    }
    impl Drawable for Sprite {
      func width(): int { return self.w; }
    }
    struct Asset {
      var img: Image?;
      var drawable: Drawable;
    }
    func f(): int {
      let s = SharedRef(Asset { img = none, drawable = Sprite { w = 32 } });
      let s2 = s.share();
      let r = Ref(Asset { img = none, drawable = Sprite { w = 16 } });
      return s2.drawable.width() + r.drawable.width();
    }
    """
    self._assert_compiles(code)

  def test_shared_ref_rejects_trait_implemented_by_proto(self):
    code = """
    trait Combatant {
      func get_hp(): int;
    }
    proto Goblin {
      var hp: int;
    }
    impl Combatant for Goblin {
      func get_hp(): int { return self.hp; }
    }
    struct Holder {
      var c: Combatant?;
    }
    func f() {
      let s = SharedRef(Holder { c = none });
    }
    """
    self._assert_compile_error(code, "cannot implement heap-safe trait")

    code_arena_safe = code.replace("trait Combatant", "@arena_safe\n    trait Combatant")
    self._assert_compile_error(
        code_arena_safe, "Cannot store arena-referencing type"
    )

  def test_ref_rejects_trait_implemented_by_struct_holding_proto(self):
    code = """
    trait Wrapper {
      func id(): int;
    }
    proto Node {
      var x: int;
    }
    struct ArenaHolder {
      var n: Node;
    }
    impl Wrapper for ArenaHolder {
      func id(): int { return 1; }
    }
    struct Boxed {
      var w: Wrapper?;
    }
    func f() {
      let r = Ref(Boxed { w = none });
    }
    """
    self._assert_compile_error(code, "cannot implement heap-safe trait")

    code_arena_safe = code.replace("trait Wrapper", "@arena_safe\n    trait Wrapper")
    self._assert_compile_error(
        code_arena_safe, "Cannot store arena-referencing type"
    )

  def test_shared_ref_rejects_trait_inherited_by_child_holding_proto(self):
    code = """
    trait BaseTrait {
      func id(): int;
    }
    proto Node {
      var x: int;
    }
    struct Parent {
      var id_val: int;
    }
    impl BaseTrait for Parent {
      func id(): int { return self.id_val; }
    }
    struct Child: Parent {
      var n: Node;
    }
    struct Holder {
      var b: BaseTrait?;
    }
    func f() {
      let s = SharedRef(Holder { b = none });
    }
    """
    self._assert_compile_error(code, "cannot implement heap-safe trait")

    code_arena_safe = code.replace("trait BaseTrait", "@arena_safe\n    trait BaseTrait")
    self._assert_compile_error(
        code_arena_safe, "Cannot store arena-referencing type"
    )

  def test_move_and_return_self_arena_owning_struct_allowed(self):
    code = """
    proto Tag { var val: int; }
    struct Holder {
      var arena: Arena;
      var tag: Tag? = none;
    }
    func make(): Holder {
      var h = Holder { arena = Arena() };
      h.tag = Tag { val = 42 } in h.arena;
      var h2 = move h;
      return move h2;
    }
    """
    self._assert_compiles(code)

  def test_returning_field_of_self_arena_struct_still_rejected(self):
    code = """
    proto Tag { var val: int; }
    struct Holder {
      var arena: Arena;
      var tag: Tag? = none;
    }
    func bad(): Tag? {
      var h = Holder { arena = Arena() };
      h.tag = Tag { val = 42 } in h.arena;
      return h.tag;
    }
    """
    self._assert_compile_error(code, "arena")

  def test_dangling_alias_after_moving_self_arena_struct_still_rejected(self):
    code = """
    proto Tag { var val: int; }
    struct Holder {
      var arena: Arena;
      var tag: Tag? = none;
    }
    func bad(): int {
      var h = Holder { arena = Arena() };
      h.tag = Tag { val = 42 } in h.arena;
      let alias = h.tag;
      let h2 = move h;
      return alias?.val ?? 0;
    }
    """
    self._assert_compile_error(code, "moved")

  def test_moving_struct_with_external_local_arena_ref_still_rejected(self):
    code = """
    proto Tag { var val: int; }
    struct Holder {
      var arena: Arena;
      var tag: Tag? = none;
    }
    func bad(): Holder {
      var external = Arena();
      var h = Holder { arena = Arena() };
      h.tag = Tag { val = 42 } in external;
      return move h;
    }
    """
    self._assert_compile_error(code, "external")

  def test_uaf1_spawn_into_var_sink_from_inner_arena_rejected(self):
    code = """
    proto Goblin { var hp: int; }
    func spawn_into(var out: [Goblin], var a: Arena) {
      out.push(Goblin { hp = 10 } in a);
    }
    func bad(): int {
      var out: [Goblin] = [];
      {
        var inner_a = Arena();
        spawn_into(out, inner_a);
      }
      return out[0].hp;
    }
    """
    self._assert_compile_error(code, "nested arena 'inner_a'")

  def test_uaf1_return_value_from_inner_arena_arg_rejected(self):
    code = """
    proto Goblin { var hp: int; }
    func make_goblin(var a: Arena): Goblin {
      return Goblin { hp = 10 } in a;
    }
    func bad(): int {
      var g: Goblin? = none;
      {
        var inner_a = Arena();
        g = make_goblin(inner_a);
      }
      if let x ?= g { return x.hp; }
      return 0;
    }
    """
    self._assert_compile_error(code, "nested arena 'inner_a'")

  def test_uaf1_clone_between_arenas_direction_checked(self):
    base = """
    proto Goblin { var hp: int; }
    func clone_between(var dst: Arena, var src: Arena) {
      let g = Goblin { hp = 1 } in src;
      let c = clone g in dst;
    }
    func clone_into(var dst: Arena, base: Goblin) {
      let c = clone base in dst;
    }
    """
    bad = base + """
    func bad() {
      var outer_a = Arena();
      {
        var inner_a = Arena();
        clone_between(outer_a, inner_a);
      }
    }
    """
    self._assert_compile_error(bad, "shorter-lived Arena 'inner_a'")

    bad_proto = base + """
    func bad_proto() {
      var outer_a = Arena();
      {
        var inner_a = Arena();
        let g = Goblin { hp = 1 } in inner_a;
        clone_into(outer_a, g);
      }
    }
    """
    self._assert_compile_error(bad_proto, "shorter-lived Arena 'inner_a'")

    good = base + """
    func good() {
      var a1 = Arena();
      var a2 = Arena();
      clone_between(a2, a1);
      let g = Goblin { hp = 1 } in a1;
      {
        var inner_a = Arena();
        clone_into(inner_a, g);
      }
    }
    """
    self._assert_compiles(good)

  def test_fp1_stack_containers_hold_refs_from_multiple_arenas(self):
    code = """
    proto Goblin { var hp: int; var target: Goblin? = none; }
    struct Bag { var first: Goblin? = none; var second: Goblin? = none; }
    func good(): int {
      var a1 = Arena();
      let g1 = Goblin { hp = 10 } in a1;
      {
        var a2 = Arena();
        let g2 = Goblin { hp = 20 } in a2;
        var visible: [Goblin] = [];
        visible.push(g1);
        visible.push(g2);
        var bag = Bag { first = g1, second = none };
        bag.second = g2;
        return visible[0].hp + visible[1].hp;
      }
    }
    """
    self._assert_compiles(code)

    bad_proto_mutation = """
    proto Goblin { var hp: int; var target: Goblin? = none; }
    struct Bag { var first: Goblin? = none; }
    func bad() {
      var a1 = Arena();
      var g1 = Goblin { hp = 10 } in a1;
      {
        var a2 = Arena();
        let g2 = Goblin { hp = 20 } in a2;
        g1.target = g2;
      }
    }
    """
    self._assert_compile_error(bad_proto_mutation, "shorter-lived Arena 'a2'")

  def test_fp3_capturing_closure_alongside_non_closure_var_sink(self):
    code = """
    struct Stats { var total: int; }
    func apply_int(var total: int, f: () -> int) {
      total = total + f();
    }
    func apply_stats(var s: Stats, f: () -> int) {
      s.total = s.total + f();
    }
    func good(): int {
      var total = 0;
      var stats = Stats { total = 0 };
      {
        var delta = 5;
        apply_int(total, () -> delta);
        apply_stats(stats, () -> delta);
      }
      return total + stats.total;
    }
    """
    self._assert_compiles(code)

    bad_holder = """
    struct Holder { var cb: (() -> int)?; }
    func store_cb(var h: Holder, f: () -> int) {
      h.cb = f;
    }
    func bad() {
      var h = Holder { cb = none };
      {
        var delta = 5;
        store_cb(h, () -> delta);
      }
    }
    """
    self._assert_compile_error(bad_holder, "cannot escape")

  def test_fp4_destructible_var_param_before_arena_param(self):
    base = """
    proto Goblin { var hp: int; }
    struct Bag { var g: Goblin? = none; }
    impl Bag {
      func __del__() {}
    }
    func spawn_into(var out: Bag, var a: Arena) {
      out.g = Goblin { hp = 7 } in a;
    }
    """
    good = base + """
    func good() {
      var a = Arena();
      var b = Bag { g = none };
      spawn_into(b, a);
    }
    """
    self._assert_compiles(good)

    bad_order = base + """
    func bad() {
      var b = Bag { g = none };
      var a = Arena();
      spawn_into(b, a);
    }
    """
    self._assert_compile_error(bad_order, "later-declared arena 'a'")

  def test_fp5_frame_arena_reset_loop_and_branch_rebind(self):
    good = """
    proto Goblin { var hp: int; }
    func game_loop(): int {
      var frame = Arena();
      var active = Goblin { hp = 1 } in frame;
      var i = 0;
      while i < 3 {
        let prev = active.hp;
        frame = Arena();
        active = Goblin { hp = prev + 1 } in frame;
        i = i + 1;
      }
      if i > 1 {
        frame = Arena();
        active = Goblin { hp = 99 } in frame;
      }
      return active.hp;
    }
    """
    self._assert_compiles(good)

    bad_in_loop = """
    proto Goblin { var hp: int; }
    func bad_loop(): int {
      var frame = Arena();
      var active = Goblin { hp = 1 } in frame;
      var i = 0;
      while i < 3 {
        let prev = active.hp;
        frame = Arena();
        i = i + 1;
      }
      return 0;
    }
    """
    self._assert_compile_error(bad_in_loop, "Cannot reset Arena 'frame'")

    bad_continue = """
    proto Goblin { var hp: int; }
    func bad_continue(flag: bool): int {
      var frame = Arena();
      var active = Goblin { hp = 1 } in frame;
      var i = 0;
      while i < 3 {
        let prev = active.hp;
        if flag {
          frame = Arena();
          continue;
        }
        i = i + 1;
      }
      return 0;
    }
    """
    self._assert_compile_error(bad_continue, "Cannot reset Arena 'frame'")

    bad_after_loop = """
    proto Goblin { var hp: int; }
    func bad_after(): int {
      var frame = Arena();
      var active = Goblin { hp = 1 } in frame;
      for i in range(0, 3) {
        frame = Arena();
      }
      return active.hp;
    }
    """
    self._assert_compile_error(bad_after_loop, "reassigned or reset")

  def test_fp6_terminating_branch_arena_move_does_not_poison_siblings(self):
    code = """
    proto Goblin { var hp: int; }
    func good(cond: bool, flag: int): int {
      var a = Arena();
      let g = Goblin { hp = 10 } in a;
      if cond {
        let moved_a = move a;
        return 1;
      }
      guard !cond else {
        a = Arena();
        return 2;
      }
      match flag {
        0 -> {
          let moved_a = move a;
          return 3;
        },
        1 -> {
          return g.hp;
        },
        ... -> {
          a = Arena();
          return 4;
        }
      };
    }
    """
    self._assert_compiles(code)

  def test_fp9_shadowed_arena_name_uses_symbol_identity(self):
    good = """
    proto Goblin { var hp: int; }
    func good(): int {
      var a = Arena();
      let outer_g = Goblin { hp = 42 } in a;
      {
        var a = Arena();
        let inner_g = Goblin { hp = 7 } in a;
        a = Arena();
      }
      return outer_g.hp;
    }
    """
    self._assert_compiles(good)

    bad_inner = """
    proto Goblin { var hp: int; }
    func bad(): int {
      var a = Arena();
      let outer_g = Goblin { hp = 42 } in a;
      {
        var a = Arena();
        let inner_g = Goblin { hp = 7 } in a;
        a = Arena();
        return inner_g.hp;
      }
    }
    """
    self._assert_compile_error(bad_inner, "reassigned or reset")

  # ------------------------------------------------------------------
  # 5. No struct up-casting (`Child as Parent`)
  # ------------------------------------------------------------------

  def test_struct_upcasting_prohibited(self):
    code = """
    struct Parent { var x: int; }
    struct Child: Parent { var y: int; }
    func f() {
      let c = Child { x = 1, y = 2 };
      let p = c as Parent;
    }
    """
    self._assert_compile_error(code, "cast")


if __name__ == "__main__":
  unittest.main()
