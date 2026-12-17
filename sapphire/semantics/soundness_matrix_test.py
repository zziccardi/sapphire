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

    code_arena_safe = code.replace(
      "trait Combatant", "@arena_safe\n    trait Combatant"
    )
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

    code_arena_safe = code.replace(
      "trait Wrapper", "@arena_safe\n    trait Wrapper"
    )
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

    code_arena_safe = code.replace(
      "trait BaseTrait", "@arena_safe\n    trait BaseTrait"
    )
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
    bad = (
      base
      + """
    func bad() {
      var outer_a = Arena();
      {
        var inner_a = Arena();
        clone_between(outer_a, inner_a);
      }
    }
    """
    )
    self._assert_compile_error(bad, "shorter-lived Arena 'inner_a'")

    bad_proto = (
      base
      + """
    func bad_proto() {
      var outer_a = Arena();
      {
        var inner_a = Arena();
        let g = Goblin { hp = 1 } in inner_a;
        clone_into(outer_a, g);
      }
    }
    """
    )
    self._assert_compile_error(bad_proto, "shorter-lived Arena 'inner_a'")

    good = (
      base
      + """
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
    )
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
    good = (
      base
      + """
    func good() {
      var a = Arena();
      var b = Bag { g = none };
      spawn_into(b, a);
    }
    """
    )
    self._assert_compiles(good)

    bad_order = (
      base
      + """
    func bad() {
      var b = Bag { g = none };
      var a = Arena();
      spawn_into(b, a);
    }
    """
    )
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

  def test_fp2_type_reachability_for_var_sinks_and_mutating_methods(self):
    good = """
    proto Goblin { var hp: int; }
    struct Stats { var total: int; }
    impl Stats {
      var func record(g: Goblin) {
        self.total = self.total + g.hp;
      }
    }
    func add_hp(var s: Stats, g: Goblin) {
      s.total = s.total + g.hp;
    }
    func good(): int {
      var stats = Stats { total = 0 };
      {
        var a = Arena();
        let g = Goblin { hp = 15 } in a;
        stats.record(g);
        add_hp(stats, g);
      }
      return stats.total;
    }
    """
    self._assert_compiles(good)

    good_plain_pos = """
    struct Pos { var x: int; }
    proto Goblin { var pos: Pos; }
    func steal(var out: Pos, g: Goblin) {
      out = copy g.pos;
    }
    func good(): int {
      var p = Pos { x = 0 };
      {
        var a = Arena();
        let g = Goblin { pos = Pos { x = 5 } } in a;
        steal(p, g);
      }
      return p.x;
    }
    """
    self._assert_compiles(good_plain_pos)

    bad = """
    proto Tag { var x: int; }
    proto Goblin { var tag: Tag; }
    func steal(var out: Tag?, g: Goblin) {
      out = g.tag;
    }
    func bad(): int {
      var t: Tag? = none;
      {
        var a = Arena();
        let g = Goblin { tag = Tag { x = 5 } in a } in a;
        steal(t, g);
      }
      return 0;
    }
    """
    self._assert_compile_error(bad, "nested arena 'a'")

  def test_fp7_conditional_init_arena_field_assignment(self):
    good = """
    proto Tag { var val: int; }
    struct World {
      var arena: Arena;
      var tag: Tag? = none;
    }
    impl World {
      func __init__(flag: bool) {
        if flag {
          self.arena = Arena();
          self.tag = Tag { val = 1 } in self.arena;
        } else {
          self.arena = Arena();
          self.tag = Tag { val = 2 } in self.arena;
        }
      }
    }
    func good(): World {
      return World(true);
    }
    """
    self._assert_compiles(good)

    bad = """
    struct World { var arena: Arena; }
    impl World {
      func __init__(flag: bool) {
        if flag {
          self.arena = Arena();
        }
        self.arena = Arena();
      }
    }
    """
    self._assert_compile_error(bad, "Cannot reassign Arena field 'self.arena'")

  def test_fp8_clear_collection_releases_arena_deps(self):
    good = """
    proto Goblin { var hp: int; }
    func good(): int {
      var a = Arena();
      var items: [Goblin] = [Goblin { hp = 1 } in a];
      var table: [String: Goblin] = {"a": Goblin { hp = 2 } in a};
      items.clear();
      table.clear();
      a = Arena();
      return items.size() + table.size();
    }
    """
    self._assert_compiles(good)

    bad = """
    proto Goblin { var hp: int; }
    func bad(): int {
      var a = Arena();
      var items: [Goblin] = [Goblin { hp = 1 } in a];
      a = Arena();
      return items.size();
    }
    """
    self._assert_compile_error(bad, "reassigned or reset")

  def test_fp10_borrowed_unwrap_and_for_in_arena_owner_propagation(self):
    good = """
    proto Goblin { var hp: int; }
    struct Holder { var arena: Arena; }
    func good(): int {
      var opt_a: Arena? = Arena();
      var out: [Goblin] = [];
      if var a ?= opt_a {
        out.push(Goblin { hp = 10 } in a);
      }
      var holders: [Holder] = [Holder { arena = Arena() }];
      var from_holders: [Goblin] = [];
      for var h in holders {
        from_holders.push(Goblin { hp = 20 } in h.arena);
      }
      guard var a2 ?= opt_a else { return 0; }
      let g2 = Goblin { hp = 30 } in a2;
      return out[0].hp + from_holders[0].hp + g2.hp;
    }
    """
    self._assert_compiles(good)

    bad_reset = """
    proto Goblin { var hp: int; }
    func bad(): int {
      var opt_a: Arena? = Arena();
      var out: [Goblin] = [];
      if var a ?= opt_a {
        out.push(Goblin { hp = 10 } in a);
      }
      opt_a = none;
      return out[0].hp;
    }
    """
    self._assert_compile_error(bad_reset, "reassigned or reset")

  def test_fp11_generalized_self_arena_moves_and_global_transfer(self):
    good = """
    proto Tag { var val: int; }
    struct Holder { var arena: Arena; var tag: Tag? = none; }
    struct Wrapper { var h: Holder; }
    var G_HOLDER: Holder? = none;

    func make_rvo(): Holder {
      var h = Holder { arena = Arena() };
      h.tag = Tag { val = 1 } in h.arena;
      return h;
    }
    func make_wrapped(): Wrapper {
      var h = Holder { arena = Arena() };
      h.tag = Tag { val = 2 } in h.arena;
      return Wrapper { h = move h };
    }
    func make_list(): [Holder] {
      var h = Holder { arena = Arena() };
      h.tag = Tag { val = 3 } in h.arena;
      return [move h];
    }
    func store_global() {
      var h = Holder { arena = Arena() };
      h.tag = Tag { val = 4 } in h.arena;
      G_HOLDER = move h;
    }
    """
    self._assert_compiles(good)

    bad_global_external = """
    proto Tag { var val: int; }
    struct Holder { var arena: Arena; var tag: Tag? = none; }
    var G_HOLDER: Holder? = none;
    func bad() {
      var ext = Arena();
      var h = Holder { arena = Arena() };
      h.tag = Tag { val = 4 } in ext;
      G_HOLDER = move h;
    }
    """
    self._assert_compile_error(bad_global_external, "ext")

  def test_fp12_call_return_type_reachability_and_closure_captures(self):
    good = """
    proto Goblin { var hp: int; }
    struct Vec2 { var x: int; var y: int; }
    struct Report { var total: int; }
    impl Report {
      func __init__(g: Goblin) {
        self.total = g.hp;
      }
    }
    impl Goblin {
      func get_pos(): Vec2 {
        return Vec2 { x = self.hp, y = 0 };
      }
    }
    func good(): [Vec2] {
      var a = Arena();
      let g = Goblin { hp = 10 } in a;
      let v = g.get_pos();
      let r = Report(g);
      let fn = () -> Vec2 { return Vec2 { x = g.hp, y = r.total }; };
      let v2 = fn();
      let list: [Goblin] = [g];
      let mapped = list.map((x: Goblin) -> Vec2 { return Vec2 { x = x.hp, y = v.x + v2.x }; });
      return mapped;
    }
    """
    self._assert_compiles(good)

    bad_closure_point = """
    proto Vec2 { var x: int; }
    func bad(): Vec2 {
      var a = Arena();
      let p = Vec2 { x = 1 } in a;
      let fn = () -> Vec2 { return p; };
      return fn();
    }
    """
    self._assert_compile_error(bad_closure_point, "local arena 'a'")

  def test_fp13_per_field_struct_arena_tracking(self):
    good = """
    proto Tag { var id: int; }
    struct Pos { var x: int; }
    struct Entity { var pos: Pos; var tag: Tag?; }
    struct World { var arena: Arena; var pos: Pos; var tag: Tag? = none; }
    func get_entity_pos(): Pos {
      var a = Arena();
      let e = Entity { pos = Pos { x = 5 }, tag = Tag { id = 1 } in a };
      return copy e.pos;
    }
    func get_world_pos(): Pos {
      var w = World { arena = Arena(), pos = Pos { x = 9 } };
      w.tag = Tag { id = 2 } in w.arena;
      return copy w.pos;
    }
    """
    self._assert_compiles(good)

    bad_tag = """
    proto Tag { var id: int; }
    struct Pos { var x: int; }
    struct Entity { var pos: Pos; var tag: Tag?; }
    func bad(): Tag? {
      var a = Arena();
      let e = Entity { pos = Pos { x = 5 }, tag = Tag { id = 1 } in a };
      return e.tag;
    }
    """
    self._assert_compile_error(bad_tag, "local arena 'a'")

  def test_fp14_discarded_expr_stmt_in_match_block_arm(self):
    code = """
    proto Goblin { var hp: int; }
    func touch(g: Goblin) {}
    func good(flag: int): int {
      var res = 0;
      {
        var a = Arena();
        let g = Goblin { hp = 5 } in a;
        var delta = 3;
        let cb = () -> delta;
        res = match flag {
          0 -> {
            touch(g);
            let _ = cb();
            yield 10;
          },
          ... -> {
            yield 20;
          }
        };
      }
      return res;
    }
    """
    self._assert_compiles(code)

  def test_fp15_clone_init_scratch_var_and_readonly_call(self):
    good = """
    proto Goblin { var hp: int; var target: Goblin? = none; }
    func read_hp(g: Goblin): int { return g.hp; }
    func good(): int {
      var outer_a = Arena();
      let base = Goblin { hp = 10 } in outer_a;
      var out: Goblin? = none;
      {
        var inner_a = Arena();
        let tmp = Goblin { hp = 5 } in inner_a;
        out = clone base {
          let bonus = read_hp(tmp);
          self.hp = self.hp + bonus;
        } in outer_a;
      }
      if let g ?= out { return g.hp; }
      return 0;
    }
    """
    self._assert_compiles(good)

    bad = """
    proto Goblin { var hp: int; var target: Goblin? = none; }
    func bad() {
      var outer_a = Arena();
      let base = Goblin { hp = 10 } in outer_a;
      var out: Goblin? = none;
      {
        var inner_a = Arena();
        let tmp = Goblin { hp = 5 } in inner_a;
        out = clone base {
          self.target = tmp;
        } in outer_a;
      }
    }
    """
    self._assert_compile_error(bad, "inner_a")

  def test_fp16_guard_binding_inside_lambda_shadows_outer_arena_var(self):
    code = """
    proto Goblin { var hp: int; }
    func good(): () -> int {
      var a = Arena();
      let g = Goblin { hp = 1 } in a;
      let _ = g.hp;
      return () -> int {
        let opt: int? = 42;
        guard let g ?= opt else { return 0; }
        return g;
      };
    }
    """
    self._assert_compiles(code)

  def test_fp17_indexed_arena_allocation_and_invalidation(self):
    good = """
    proto Goblin { var hp: int; }
    func good(): int {
      var arenas: [Arena] = [Arena()];
      var pools: [String: Arena] = {"main": Arena()};
      let g1 = Goblin { hp = 10 } in arenas[0];
      let g2 = Goblin { hp = 20 } in pools["main"];
      return g1.hp + g2.hp;
    }
    """
    self._assert_compiles(good)

    bad_pop = """
    proto Goblin { var hp: int; }
    func bad(): int {
      var arenas: [Arena] = [Arena()];
      let g = Goblin { hp = 10 } in arenas[0];
      let _ = arenas.pop();
      return g.hp;
    }
    """
    self._assert_compile_error(bad_pop, "reassigned or reset")

    bad_overwrite = """
    proto Goblin { var hp: int; }
    func bad(): int {
      var arenas: [Arena] = [Arena()];
      let g = Goblin { hp = 10 } in arenas[0];
      arenas[0] = Arena();
      return g.hp;
    }
    """
    self._assert_compile_error(bad_overwrite, "reassigned or reset")

  def test_fp18_empty_literal_and_none_slot_assigned_to_global(self):
    good = """
    proto Goblin { var hp: int; }
    struct Slot { var g: Goblin?; }
    var G_ARR: [Goblin] = [];
    var G_SLOT: Slot = Slot { g = none };
    func reset_globals() {
      G_ARR = [];
      G_SLOT = Slot { g = none };
    }
    """
    self._assert_compiles(good)

    bad = """
    proto Goblin { var hp: int; }
    struct Slot { var g: Goblin?; }
    var G_SLOT: Slot = Slot { g = none };
    func bad() {
      var a = Arena();
      let g = Goblin { hp = 1 } in a;
      G_SLOT = Slot { g = g };
    }
    """
    self._assert_compile_error(bad, "module-level global 'G_SLOT'")

  def test_fp20_boxing_stateless_function_returning_optional_proto(self):
    good = """
    proto Goblin { var hp: int; }
    func make_none(): Goblin? { return none; }
    func good() {
      let r1 = Ref(make_none);
      let r2 = SharedRef(make_none);
      let r3 = Ref(() -> Goblin? { return none; });
    }
    """
    self._assert_compiles(good)

    bad_param = """
    proto Goblin { var hp: int; }
    func bad(cb: () -> Goblin?) {
      let r = Ref(cb);
    }
    """
    self._assert_compile_error(bad_param, "Cannot store arena-referencing type")

  def test_fp21_immutable_arena_owner_field_after_proto_field(self):
    good = """
    proto Tag { var val: int; }
    struct Owner { var arena: Arena; }
    struct Cache {
      var cached: Tag? = none;
      let owner: Owner;
    }
    func good(): Cache {
      return Cache { owner = Owner { arena = Arena() } };
    }
    """
    self._assert_compiles(good)

    bad_mut = """
    proto Tag { var val: int; }
    struct Owner { var arena: Arena; }
    struct BadCache {
      var cached: Tag? = none;
      var owner: Owner;
    }
    """
    self._assert_compile_error(bad_mut, "must be declared before")

  def test_fp22_non_proto_in_arena_rejected_and_squad_copy_preserves_deps(self):
    bad_non_proto = """
    struct Point { var x: int; }
    func bad(): Point {
      var a = Arena();
      let p = Point { x = 42 } in a;
      return copy p;
    }
    """
    self._assert_compile_error(
      bad_non_proto, "cannot be allocated with 'in <arena>'"
    )

    bad_squad_copy = """
    proto Target { var hp: int; }
    struct Squad { var leader: Target; }
    func bad(): Squad {
      var a = Arena();
      let s = Squad { leader = Target { hp = 10 } in a };
      return copy s;
    }
    """
    self._assert_compile_error(bad_squad_copy, "local arena 'a'")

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

  # ------------------------------------------------------------------
  # 6. TraitType ownership, RAII implementors & escape soundness
  # ------------------------------------------------------------------

  def test_move_only_struct_cannot_implement_trait(self):
    code = """
    trait Res { func id(): int; }
    struct Handle { var fd: int = 1; }
    impl Handle { func __del__() {} }
    impl Res for Handle { func id(): int { return self.fd; } }
    func main() {
      let h = Handle { fd = 1 };
      let _ = h.id();
    }
    """
    self._assert_compile_error(code, "cannot implement trait")

    inherited_code = """
    trait Named { func label(): String; }
    struct Base { var name: String; }
    impl Named for Base { func label(): String { return self.name; } }
    struct Child: Base { var r: Ref<int>; }
    func main() {
      let c = Child { name = "x", r = Ref(1) };
      let _ = c.label();
    }
    """
    self._assert_compile_error(inherited_code, "cannot implement trait")

    generic_code = """
    trait Ping { func ping(): int; }
    struct Box<T> { var inner: T; }
    impl Ping for Box<T> { func ping(): int { return 1; } }
    func f(b: Box<Ref<int>>): int { return b.ping(); }
    """
    self._assert_compile_error(generic_code, "cannot implement trait")

  def test_trait_local_binding_creates_scoped_borrow_not_alias(self):
    code = """
    trait T { var func bump(); func get(): int; }
    struct S { var x: int = 0; }
    impl T for S {
      var func bump() { self.x += 1; }
      func get(): int { return self.x; }
    }
    func f(var a: T, b: T) { a.bump(); let _ = b.get(); }
    func main() {
      var s: T = S { x = 1 };
      var s2: T = s;
      f(s, s2);
    }
    """
    self._assert_compile_error(code, "frozen")

  def test_trait_coroutine_and_closure_cannot_escape_stack_struct(self):
    coro_code = """
    trait Greeter { func hi(): int; }
    struct S { var x: int = 1; }
    impl Greeter for S { func hi(): int { return self.x; } }
    func watch(g: Greeter): Coroutine<int> { yield g.hi(); }
    func main() {
      var escaped: Coroutine<int>? = none;
      {
        let s = S { x = 42 };
        escaped = watch(s);
      }
    }
    """
    self._assert_compile_error(coro_code, "cannot escape")

    closure_code = """
    trait Greeter { func hi(): int; }
    struct S { var x: int = 1; }
    impl Greeter for S { func hi(): int { return self.x; } }
    func make(): () -> int {
      let g: Greeter = S { x = 42 };
      return () -> g.hi();
    }
    """
    self._assert_compile_error(closure_code, "cannot return closure")

  # ------------------------------------------------------------------
  # 7. Constructor (__init__) definite initialization safety
  # ------------------------------------------------------------------

  def test_init_cannot_read_or_compound_assign_uninitialized_field(self):
    read_code = """
    struct Bad {
      var x: int;
      var y: int;
    }
    impl Bad {
      func __init__() {
        self.x = self.y;
        self.y = 1;
      }
    }
    """
    self._assert_compile_error(read_code, "before it is initialized")

    self_read_code = """
    struct BadSelf {
      var x: int;
    }
    impl BadSelf {
      func __init__() {
        self.x = self.x + 1;
      }
    }
    """
    self._assert_compile_error(self_read_code, "before it is initialized")

    compound_code = """
    struct BadCompound {
      var x: int;
    }
    impl BadCompound {
      func __init__() {
        self.x += 1;
      }
    }
    """
    self._assert_compile_error(compound_code, "before it is initialized")

    nested_code = """
    struct Inner { var v: int; }
    struct Outer { var inner: Inner; }
    impl Outer {
      func __init__() {
        self.inner.v = 1;
        self.inner = Inner { v = 2 };
      }
    }
    """
    self._assert_compile_error(nested_code, "before it is initialized")

  def test_init_cannot_call_method_or_pass_self_before_full_init(self):
    method_code = """
    struct BadMethod {
      var x: int;
      var y: int;
    }
    impl BadMethod {
      func __init__() {
        self.x = 1;
        let _ = self.sum();
        self.y = 2;
      }
      func sum(): int {
        return self.x + self.y;
      }
    }
    """
    self._assert_compile_error(method_code, "cannot call method 'sum'")

    pass_self_code = """
    struct BadPass {
      var x: int;
      var y: int;
    }
    func inspect(b: BadPass): int { return b.x + b.y; }
    impl BadPass {
      func __init__() {
        self.x = 1;
        let _ = inspect(self);
        self.y = 2;
      }
    }
    """
    self._assert_compile_error(pass_self_code, "cannot use 'self'")

  def test_init_cannot_return_early_before_initializing_fields(self):
    code = """
    struct Early {
      var x: int;
    }
    impl Early {
      func __init__(skip: bool) {
        if skip {
          return;
        }
        self.x = 42;
      }
    }
    """
    self._assert_compile_error(code, "cannot return early from '__init__'")

  def test_init_allows_post_init_reads_method_calls_and_initialized_returns(
    self,
  ):
    code = """
    struct Good {
      var x: int;
      var y: int;
      var opt: int?;
      var def_val: int = 10;
    }
    func inspect(g: Good): int { return g.x + g.y + g.def_val; }
    impl Good {
      func __init__(early: bool) {
        self.x = 5;
        let doubled = self.x * 2;
        if early {
          self.y = doubled;
          return;
        }
        self.y = doubled + self.def_val;
        let _ = self.sum();
        let _ = inspect(self);
      }
      func sum(): int {
        return self.x + self.y;
      }
    }
    """
    self._assert_compiles(code)

  # ------------------------------------------------------------------
  # 8. Coroutine/arena escapes, proto.__del__, move-only proto fields & SharedRef
  # ------------------------------------------------------------------

  def test_coroutine_capturing_proto_cannot_escape_arena_or_be_boxed(self):
    inner_arena_escape = """
    proto Enemy { var hp: int; }
    func watch(e: Enemy): Coroutine<int> { yield e.hp; }
    func main() {
      var escaped: Coroutine<int>? = none;
      {
        var a = Arena();
        let e = Enemy { hp = 10 } in a;
        escaped = watch(e);
      }
    }
    """
    self._assert_compile_error(inner_arena_escape, "arena")

    return_arena_escape = """
    proto Enemy { var hp: int; }
    struct Holder { var co: Coroutine<int>; }
    func watch(e: Enemy): Coroutine<int> { yield e.hp; }
    func make(): Holder {
      var a = Arena();
      let e = Enemy { hp = 10 } in a;
      return Holder { co = watch(e) };
    }
    """
    self._assert_compile_error(return_arena_escape, "arena")

    ref_box_local = """
    proto Enemy { var hp: int; }
    func watch(e: Enemy): Coroutine<int> { yield e.hp; }
    func make(): Ref<Coroutine<int>> {
      var a = Arena();
      let e = Enemy { hp = 10 } in a;
      return Ref(watch(e));
    }
    """
    self._assert_compile_error(ref_box_local, "cannot")

    ref_box_param_indirect = """
    proto Enemy { var hp: int; }
    func id_enemy(e: Enemy): Enemy { return e; }
    func watch(e: Enemy): Coroutine<int> { yield e.hp; }
    func make(e: Enemy): Ref<Coroutine<int>> {
      return Ref(watch(id_enemy(e)));
    }
    """
    self._assert_compile_error(ref_box_param_indirect, "cannot")

    pure_coro_box_ok = """
    func count_up(n: int): Coroutine<int> { yield n; }
    func make(n: int): Ref<Coroutine<int>> {
      return Ref(count_up(n));
    }
    """
    self._assert_compiles(pure_coro_box_ok)

  def test_proto_cannot_define_del_or_hold_move_only_fields(self):
    proto_del = """
    proto Node { var id: int; }
    impl Node {
      func __del__() {}
    }
    """
    self._assert_compile_error(
      proto_del, "destructor '__del__' cannot be defined on 'proto'"
    )

    generic_proto_del = """
    proto Node<T> { var val: T; }
    impl<T> Node<T> {
      func __del__() {}
    }
    """
    self._assert_compile_error(
      generic_proto_del, "destructor '__del__' cannot be defined on 'proto'"
    )

    proto_with_ref = """
    proto BadRef { var h: Ref<int>; }
    """
    self._assert_compile_error(proto_with_ref, "cannot contain move-only field")

    proto_with_raii_struct = """
    struct Guard { var id: int; }
    impl Guard { func __del__() {} }
    proto BadRaii { var g: Guard; }
    """
    self._assert_compile_error(
      proto_with_raii_struct, "cannot contain move-only field"
    )

    proto_with_generic_move_only = """
    proto Slot<T> { var item: T; }
    func main() {
      var a = Arena();
      let _ = Slot<Ref<int>> { item = Ref(1) } in a;
    }
    """
    self._assert_compile_error(
      proto_with_generic_move_only, "cannot contain move-only field"
    )

  def test_shared_ref_and_optional_shared_ref_escape_in_closures_and_coros(
    self,
  ):
    code = """
    struct Config { let limit: int; }
    struct Holder { var co: Coroutine<int>; }
    func stream_req(c: SharedRef<Config>): Coroutine<int> {
      yield c.limit;
    }
    func stream_opt(c: SharedRef<Config>?): Coroutine<int> {
      if let cfg ?= c {
        yield cfg.limit;
      }
      yield 0;
    }
    func make_coro_req(): Holder {
      let c = SharedRef(Config { limit = 5 });
      return Holder { co = stream_req(c) };
    }
    func make_coro_opt(): Holder {
      let c: SharedRef<Config>? = SharedRef(Config { limit = 7 });
      return Holder { co = stream_opt(c) };
    }
    func make_closure_opt(): () -> int {
      let c: SharedRef<Config>? = SharedRef(Config { limit = 9 });
      return () -> int {
        if let cfg ?= c {
          return cfg.limit;
        }
        return 0;
      };
    }
    """
    self._assert_compiles(code)

  # ------------------------------------------------------------------
  # 8. Wave 3B (Part 2): Stmt, Expr, Call & Member-Access Soundness
  # ------------------------------------------------------------------

  def test_sem1_var_param_invariance_and_trait_reassignment(self):
    # T -> var T? must be rejected
    self._assert_compile_error(
      """
      func set_none(var x: int?) { x = none; }
      func main() {
        var y: int = 5;
        set_none(y);
      }
      """,
      "exact optional type",
    )
    # Concrete -> var Trait? must be rejected
    self._assert_compile_error(
      """
      trait Shape { func area(): int; }
      struct Rect { var w: int; }
      impl Shape for Rect { func area(): int { return self.w; } }
      func set_none(var s: Shape?) { s = none; }
      func main() {
        var r = Rect { w = 4 };
        set_none(r);
      }
      """,
      "exact optional type",
    )
    # Direct reassignment of var Trait parameter must be rejected
    self._assert_compile_error(
      """
      trait Shape { func area(): int; }
      struct Rect { var w: int; }
      struct Circle { var r: int; }
      impl Shape for Rect { func area(): int { return self.w; } }
      impl Shape for Circle { func area(): int { return self.r; } }
      func swap(var s: Shape) {
        s = Circle { r = 9 };
      }
      """,
      "Cannot reassign 'var' trait parameter 's'",
    )
    # Mutating trait methods via var Trait param remain valid
    self._assert_compiles("""
    trait Counter { var func bump(); }
    struct Tally { var n: int; }
    impl Counter for Tally { var func bump() { self.n += 1; } }
    func tick(var c: Counter) { c.bump(); }
    func main() {
      var t = Tally { n = 0 };
      tick(t);
    }
    """)
    # Fresh optional rvalues (none / struct literal) to var T? remain valid
    self._assert_compiles("""
    struct Box { var x: int; }
    func touch(var b: Box?) {
      if var inner ?= b { inner.x += 1; }
    }
    func main() {
      touch(Box { x = 1 });
      touch(none);
    }
    """)

  def test_sem2_void_values_rejected_across_value_positions(self):
    base = """
    struct S { var x: int; }
    impl S { func noop() {} }
    func noop() {}
    func take_int(v: int) {}
    """
    cases = [
      ("func main() { let x = noop(); }", "void"),
      ("func main() { let x: void = noop(); }", "void"),
      ("func main() { var x: void; }", "void"),
      ("func main() { let x = true ? noop() : noop(); }", "void"),
      ("func main() { let s: S? = S { x = 1 }; let v = s?.noop(); }", "void"),
      ("func main() { let a = [noop()]; }", "void"),
      ('func main() { let m = {"a": noop()}; }', "void"),
      ("func main() { let r = Ref(noop()); }", "void"),
      ("func main() { let r = SharedRef(noop()); }", "void"),
      ("func main() { let r = Ref(none); }", "none"),
      ("func main() { take_int(noop()); }", "void"),
      ("func main() { let o: int? = none; let v = o ?? noop(); }", "void"),
      ("func main() { let b = noop() == noop(); }", "void"),
      ('func main() { let s = f"{noop()}"; }', "void"),
      ("func ret_opt(): int? { return noop(); }", "void"),
    ]
    for snippet, expected in cases:
      self._assert_compile_error(base + snippet, expected)

    # Statement-level s?.noop() and explicit Ref<int?>(none) remain valid
    self._assert_compiles(
      base
      + """
      func main() {
        let s: S? = S { x = 1 };
        s?.noop();
        let r = Ref<int?>(none);
        let _ = move r;
      }
      """
    )

  def test_sem3_module_level_multi_var_arity_mismatch_reports_clean_error(self):
    self._assert_compile_error(
      "let a, b, c = 1, 2; func main() {}",
      "Cannot unpack 2 value(s) into 3 variable(s)",
    )
    self._assert_compile_error(
      "let a, b = 1, 2, 3; func main() {}",
      "Cannot unpack 3 value(s) into 2 variable(s)",
    )

  def test_sem7_non_lvalue_static_let_and_imported_const_mutation_blocked(self):
    self._assert_compile_error(
      """
      struct Box { var x: int; }
      func main() {
        let a = Box { x = 1 };
        let b = Box { x = 2 };
        (true ? a : b).x = 99;
      }
      """,
      "temporary value",
    )
    self._assert_compile_error(
      """
      struct Box { var x: int; }
      func main() {
        let opt: Box? = Box { x = 1 };
        let b = Box { x = 2 };
        (opt ?? b).x = 99;
      }
      """,
      "temporary value",
    )
    self._assert_compile_error(
      """
      struct Box { var x: int; }
      func make(): Box { return Box { x = 1 }; }
      func main() { make().x = 99; }
      """,
      "temporary value",
    )
    self._assert_compile_error(
      """
      func main() {
        let a = [1, 2];
        let b = [3, 4];
        (true ? a : b)[0] = 99;
      }
      """,
      "temporary value",
    )
    self._assert_compile_error(
      """
      struct Box { var x: int; }
      struct Holder { static let SHARED: Box = Box { x = 1 }; }
      func main() { Holder.SHARED.x = 88; }
      """,
      "constant field 'SHARED'",
    )
    # Imported module `let` constants cannot be mutated via field/index/method/var
    from sapphire.semantics.symbol_table import (
      ArrayType,
      FunctionType,
      ModuleSymbol,
      PrimitiveType,
      StructField,
      StructMethod,
      StructType,
      VariableSymbol,
    )

    box_t = StructType("Box")
    box_t.fields["x"] = StructField("x", PrimitiveType("int"), is_mutable=True)
    box_t.methods["bump"] = StructMethod(
      "bump",
      FunctionType(
        [box_t], PrimitiveType("none"), param_names=["self"], has_self=True
      ),
      modifier="var",
    )
    const_mod = ModuleSymbol("const_mod", "const_mod.sp")
    const_mod.exports["CONST_BOX"] = VariableSymbol(
      "CONST_BOX", box_t, is_mutable=False
    )
    const_mod.exports["CONST_ARR"] = VariableSymbol(
      "CONST_ARR", ArrayType(PrimitiveType("int")), is_mutable=False
    )
    for stmt in (
      "const_mod.CONST_BOX.x = 99;",
      "const_mod.CONST_ARR[0] = 99;",
      "const_mod.CONST_BOX.bump();",
      "var b = const_mod.CONST_BOX;",
    ):
      code = f"func main() {{ {stmt} }}"
      ast = ASTBuilder().visitProgram(
        SapphireParser(
          CommonTokenStream(SapphireLexer(InputStream(code)))
        ).program()
      )
      checker = TypeChecker()
      checker.symbol_table.define("const_mod", const_mod)
      with self.assertRaises(SemanticError):
        checker.check(ast)

  def test_sem8_optional_chaining_assignment_and_proto_mutation_blocked(self):
    self._assert_compile_error(
      """
      struct Box { var x: int; }
      func main() {
        var opt: Box? = Box { x = 1 };
        opt?.x = 42;
      }
      """,
      "optional chaining",
    )
    self._assert_compile_error(
      """
      struct Inner { var x: int; }
      struct Outer { var inner: Inner; }
      func main() {
        var opt: Outer? = Outer { inner = Inner { x = 1 } };
        opt?.inner.x = 42;
      }
      """,
      "optional chaining",
    )
    self._assert_compile_error(
      """
      struct Holder { var arr: [int]; }
      func main() {
        var opt: Holder? = Holder { arr = [1] };
        opt?.arr[0] = 42;
      }
      """,
      "optional chaining",
    )
    proto_base = """
    proto Mob { var hp: int = 10; }
    impl Mob { var func dmg(n: int) { self.hp -= n; } }
    """
    self._assert_compile_error(
      proto_base
      + """
      func main() {
        var a = Arena();
        let base = Mob { hp = 10 } in a;
        var c = clone base;
        c.__proto__?.hp = 1;
      }
      """,
      "optional chaining",
    )
    self._assert_compile_error(
      proto_base
      + """
      func main() {
        var a = Arena();
        let base = Mob { hp = 10 } in a;
        var c = clone base;
        c.__proto__?.dmg(5);
      }
      """,
      "__proto__",
    )
    self._assert_compile_error(
      proto_base
      + """
      func main() {
        var a = Arena();
        let base = Mob { hp = 10 } in a;
        var c = clone base;
        if var p ?= c.__proto__ { p.hp = 1; }
      }
      """,
      "__proto__",
    )

  def test_sem9_match_yield_active_scope_arena_and_borrow_escape(self):
    self._assert_compile_error(
      """
      proto Goblin { var hp: int = 10; }
      func escape(flag: bool): Goblin {
        var a = Arena();
        return match flag {
          true -> { let g = Goblin { hp = 1 } in a; yield g; },
          false -> { let g = Goblin { hp = 2 } in a; yield g; },
        };
      }
      """,
      "local arena 'a'",
    )
    self._assert_compile_error(
      """
      struct Box { var v: int; }
      func escape(flag: bool): () -> int {
        let b = Box { v = 7 };
        return match flag {
          true -> { let f = () -> b.v; yield f; },
          false -> { let f = () -> b.v; yield f; },
        };
      }
      """,
      "cannot return closure",
    )

  def test_sem14_mutable_local_var_borrow_invariance(self):
    base = """
    trait Animal { func speak(): int; }
    struct Dog { var bark: int; }
    struct Cat { var purr: int; }
    impl Animal for Dog { func speak(): int { return self.bark; } }
    impl Animal for Cat { func speak(): int { return self.purr; } }
    """
    self._assert_compile_error(
      base
      + """
      func main() {
        var dogs: [Dog] = [Dog { bark = 10 }];
        var animals: [Animal] = dogs;
        animals.push(Cat { purr = 5 });
      }
      """,
      "exact same element type",
    )
    self._assert_compile_error(
      """
      func main() {
        var nums: [int] = [1, 2];
        var opts: [int?] = nums;
        opts.push(none);
      }
      """,
      "exact same element type",
    )
    self._assert_compile_error(
      base
      + """
      func main() {
        var m: [String: Dog] = {"a": Dog { bark = 1 }};
        var m2: [String: Animal] = m;
        let _ = m2.size();
      }
      """,
      "exact same key and value types",
    )
    self._assert_compile_error(
      base
      + """
      func main() {
        var fixed: [Dog; 1] = [Dog { bark = 1 }];
        var dyn: [Dog] = fixed;
        dyn.push(Dog { bark = 2 });
      }
      """,
      "fixed-size",
    )
    # Read-only `let` covariance and explicit `copy` remain valid
    self._assert_compiles(
      base
      + """
      func main() {
        var dogs: [Dog] = [Dog { bark = 10 }];
        let animals_ro: [Animal] = dogs;
        var animals_cp: [Animal] = copy dogs;
        animals_cp.push(Cat { purr = 5 });
        let _ = animals_ro.size();
      }
      """
    )

  def test_sem18_cross_module_init_encapsulation_all_vectors(self):
    from sapphire.semantics.symbol_table import (
      ArrayType,
      CoroutineType,
      FunctionType,
      ModuleSymbol,
      PrimitiveType,
      StructField,
      StructMethod,
      StructSymbol,
      StructType,
    )

    inner_t = StructType("Inner", defining_module="/tmp/encap_lib.sp")
    inner_t.is_imported = True
    inner_t.fields["v"] = StructField(
      "v", PrimitiveType("int"), is_mutable=True
    )
    inner_t.methods["bump"] = StructMethod(
      "bump",
      FunctionType(
        [inner_t], PrimitiveType("none"), param_names=["self"], has_self=True
      ),
      modifier="var",
    )

    secret_t = StructType("Secret", defining_module="/tmp/encap_lib.sp")
    secret_t.is_imported = True
    secret_t.fields["x"] = StructField(
      "x", PrimitiveType("int"), is_mutable=True
    )
    secret_t.fields["inner"] = StructField("inner", inner_t, is_mutable=True)
    secret_t.fields["items"] = StructField(
      "items", ArrayType(PrimitiveType("int")), is_mutable=True
    )
    secret_t.fields["co"] = StructField(
      "co", CoroutineType(PrimitiveType("int")), is_mutable=True
    )
    secret_t.methods["__init__"] = StructMethod(
      "__init__",
      FunctionType(
        [secret_t], PrimitiveType("none"), param_names=["self"], has_self=True
      ),
      modifier=None,
    )
    secret_t.methods["bump_self"] = StructMethod(
      "bump_self",
      FunctionType(
        [secret_t], PrimitiveType("none"), param_names=["self"], has_self=True
      ),
      modifier="var",
    )

    # Private parent with __init__, exported ChildNoInit without own __init__
    private_parent = StructType(
      "PrivateParent", defining_module="/tmp/encap_lib.sp"
    )
    private_parent.is_imported = True
    private_parent.fields["x"] = StructField(
      "x", PrimitiveType("int"), is_mutable=True
    )
    private_parent.methods["__init__"] = StructMethod(
      "__init__",
      FunctionType(
        [private_parent],
        PrimitiveType("none"),
        param_names=["self"],
        has_self=True,
      ),
      modifier=None,
    )
    child_no_init = StructType(
      "ChildNoInit",
      parent_names=["PrivateParent"],
      defining_module="/tmp/encap_lib.sp",
    )
    child_no_init.is_imported = True
    child_no_init.parent_types = [private_parent]
    child_no_init.fields["x"] = StructField(
      "x", PrimitiveType("int"), is_mutable=True
    )
    child_no_init.fields["y"] = StructField(
      "y", PrimitiveType("int"), is_mutable=True
    )

    mod_sym = ModuleSymbol("encap_lib", "encap_lib.sp")
    mod_sym.exports["Secret"] = StructSymbol("Secret", secret_t)
    mod_sym.exports["ChildNoInit"] = StructSymbol("ChildNoInit", child_no_init)

    def check_with_mod(src: str) -> None:
      ast = ASTBuilder().visitProgram(
        SapphireParser(
          CommonTokenStream(SapphireLexer(InputStream(src)))
        ).program()
      )
      checker = TypeChecker(source_file_path="/tmp/caller.sp")
      checker.symbol_table.define("encap_lib", mod_sym)
      checker.check(ast)

    bad_cases = [
      "func f(var s: encap_lib.Secret) { s.x = 99; }",
      "func f(var s: encap_lib.Secret) { s.inner.v = 99; }",
      "func f(var s: encap_lib.Secret) { s.items[0] = 99; }",
      "func f(var s: encap_lib.Secret) { s.items.push(42); }",
      "func f(var s: encap_lib.Secret) { s.inner.bump(); }",
      "func f(var s: encap_lib.Secret) { let _ = s.co.step(); }",
      "func f(var s: encap_lib.Secret) { var b = s.inner; b.v = 100; }",
      "func inc(var n: int) { n += 1; } func f(var s: encap_lib.Secret) { inc(s.x); }",
      "func f() { let c = encap_lib.ChildNoInit { x = 1, y = 2 }; let _ = c.x; }",
    ]
    for src in bad_cases:
      with self.assertRaises(SemanticError, msg=f"Expected failure for: {src}"):
        check_with_mod(src)

    # Calling Secret's own mutator method & read-only field reads remain valid
    check_with_mod("""
    func ok(var s: encap_lib.Secret): int {
      s.bump_self();
      let b = s.inner;
      return b.v + s.x;
    }
    """)

  def test_sem19_lambda_isolates_init_clone_loop_and_match_context(self):
    # `break` inside lambda inside loop must fail
    self._assert_compile_error(
      """
      func main() {
        while true {
          let f = () -> { break; };
          let _ = f;
          break;
        }
      }
      """,
      "outside of loop",
    )
    # `return` inside lambda inside `__init__` must succeed
    self._assert_compiles("""
    struct Box {
      let x: int;
    }
    impl Box {
      func __init__() {
        let f = () -> int { return 42; };
        self.x = f();
      }
    }
    """)
    # Mutating `let` field via lambda inside `__init__` must fail
    self._assert_compile_error(
      """
      struct Box {
        let x: int;
      }
      impl Box {
        func __init__() {
          self.x = 1;
          let f = () -> { self.x = 99; };
          f();
        }
      }
      """,
      "constant field 'x'",
    )
    # `yield` inside lambda inside `match` arm must fail
    self._assert_compile_error(
      """
      func main() {
        let _ = match true {
          true -> {
            let f = () -> int { yield 42; };
            let _ = f;
            yield 1;
          },
          false -> 0,
        };
      }
      """,
      "expected Coroutine",
    )

  def test_sem25_type_names_rejected_as_runtime_values(self):
    self._assert_compile_error(
      """
      struct Point { var x: int; var y: int; }
      impl Point { func __init__(x: int, y: int) { self.x = x; self.y = y; } }
      func main() {
        let p = Point(1, 2);
        let q = p(3, 4);
      }
      """,
      "not callable",
    )
    self._assert_compile_error(
      """
      enum Color { Red, Blue }
      func main() { let c: Color = Color; }
      """,
      "runtime value",
    )
    self._assert_compile_error(
      """
      enum Color { Red, Blue }
      func main() { var c = Color; }
      """,
      "runtime value",
    )
    self._assert_compile_error(
      """
      enum Color { Red, Blue }
      func main() {
        let c = Color.Red;
        let d = c.Blue;
      }
      """,
      "enum member 'Blue'",
    )
    self._assert_compile_error(
      """
      enum Color { Red, Blue }
      func main() {
        let c = Color.Red;
        let e = c.from(0);
      }
      """,
      "enum member 'from'",
    )
    self._assert_compile_error(
      """
      proto Mob { var hp: int = 10; }
      func main() {
        var a = Arena();
        let _ = clone Mob in a;
      }
      """,
      "Cannot clone type",
    )
    self._assert_compile_error(
      """
      proto Mob { var hp: int = 10; }
      func main() { let _ = Mob.__proto__; }
      """,
      "__proto__",
    )
    self._assert_compile_error(
      """
      func main() { let _ = "hello".from(123); }
      """,
      "String.from",
    )
    self._assert_compile_error(
      """
      func main() { let _ = String.upper(); }
      """,
      "instance method 'upper' on type 'String'",
    )
    self._assert_compile_error(
      """
      trait Greeter { func hi(): int; static func kind(): int; }
      func main() { let _ = Greeter.hi(); }
      """,
      "instance method 'hi' on trait type 'Greeter'",
    )
    self._assert_compile_error(
      """
      trait Greeter { func hi(): int; static func kind(): int; }
      func f(g: Greeter) { let _ = g.kind(); }
      """,
      "static method 'kind' on an instance of trait 'Greeter'",
    )
    # Valid type alias, String.from, and @extern host namespace static func
    self._assert_compiles("""
    enum Color { Red, Blue }
    let MyColor = Color;
    trait Graphics { static func clear(); }
    struct Engine { var graphics: Graphics; }
    @extern
    var love: Engine;
    func main() {
      let c = MyColor.Red;
      let s = String.from(123);
      love.graphics.clear();
      let _ = (c == Color.Red) && (s.size() > 0);
    }
    """)

  def test_sem26_coroutine_step_and_reset_require_mutable_receiver(self):
    base = """
    func gen(): Coroutine<int> { yield 1; }
    """
    self._assert_compile_error(
      base + "func main() { let c = gen(); let _ = c.step(); }",
      "constant variable 'c'",
    )
    self._assert_compile_error(
      base + "func main() { let c = gen(); c.reset(); }",
      "constant variable 'c'",
    )
    self._assert_compile_error(
      base
      + """
      struct Holder { let co: Coroutine<int>; }
      func main() {
        var h = Holder { co = gen() };
        let _ = h.co.step();
      }
      """,
      "constant field 'co'",
    )
    self._assert_compile_error(
      base
      + """
      func main() {
        var c = gen();
        let sr = SharedRef(move c);
        let _ = sr.step();
      }
      """,
      "SharedRef",
    )
    self._assert_compile_error(
      base
      + """
      func main() {
        var c = gen();
        let sr = SharedRef(move c);
        sr.reset();
      }
      """,
      "SharedRef",
    )
    # Valid: var coroutine can step/reset; let coroutine can query is_done()
    self._assert_compiles(
      base
      + """
      func main() {
        var c = gen();
        let _ = c.step();
        c.reset();
        let ro = gen();
        let _ = ro.is_done();
      }
      """
    )

  def test_sem27_string_enum_cast_multi_compound_assign_and_uninit_module_decl(
    self,
  ):
    self._assert_compile_error(
      """
      enum Color { Red = "red", Green = "green" }
      func main() { let n = Color.Red as int; let _ = n; }
      """,
      "string-backed enum 'Color'",
    )
    self._assert_compile_error(
      """
      func main() {
        var a = 1;
        var b = 2;
        a, b += 10, 20;
      }
      """,
      "Compound assignment operator '+=' cannot be used with multiple targets",
    )
    self._assert_compile_error(
      """
      struct S { var x: int; }
      let s: S;
      func main() { let _ = s.x; }
      """,
      "must be initialized",
    )
    self._assert_compile_error(
      """
      struct S { var x: int; }
      var s: S;
      func main() { let _ = s.x; }
      """,
      "requires an explicit initializer",
    )
    # Valid: int-backed enum as int, optional module-level var
    self._assert_compiles("""
    enum Code { Ok = 1, Err = 2 }
    struct S { var x: int; }
    var opt_s: S?;
    func main(): int {
      let _ = opt_s;
      return Code.Ok as int;
    }
    """)

  # ------------------------------------------------------------------
  # 7. Move-only collection access, aliasing, and temporary var borrows
  # ------------------------------------------------------------------

  def test_move_only_get_cannot_be_stored_or_copied(self):
    """Storing or taking ownership of a move-only `.get()` result fails."""
    self._assert_compile_error(
      """
      struct Handle { var id: int; }
      impl Handle { func __del__() {} }
      func main() {
        var source = {"first": Handle { id = 1 }};
        var dest: [Handle?] = [];
        dest.push(source.get("first"));
      }
      """,
      "Cannot store move-only element of type 'Handle' from '.get()'",
    )
    self._assert_compile_error(
      """
      struct Handle { var id: int; }
      impl Handle { func __del__() {} }
      func main() {
        var source = {"first": Handle { id = 1 }};
        let taken = source.get("first");
        let _ = taken;
      }
      """,
      "Cannot copy or take ownership of move-only element of type 'Handle' "
      "from '.get()'",
    )
    # Valid: borrowing via `if let` or transferring ownership via `.remove()`.
    self._assert_compiles(
      """
      struct Handle { var id: int; }
      impl Handle { func __del__() {} }
      func main() {
        var source = {"first": Handle { id = 1 }};
        if let item ?= source.get("first") {
          let _ = item.id;
        }
        var dest: [Handle?] = [];
        dest.push(source.remove("first"));
      }
      """
    )

  def test_move_only_array_first_and_last_rejected(self):
    """Calling `.first()` or `.last()` on a move-only array is rejected."""
    for method in ("first", "last"):
      with self.subTest(method=method):
        self._assert_compile_error(
          f"""
          struct Handle {{ var id: int; }}
          impl Handle {{ func __del__() {{}} }}
          func main() {{
            var items = [Handle {{ id = 1 }}];
            let entry = items.{method}();
            let _ = entry;
          }}
          """,
          f"Cannot call '.{method}()' on array of move-only type 'Handle'",
        )
    # Valid: `.first()`/`.last()` on copyable array, `.pop()` on move-only.
    self._assert_compiles(
      """
      struct Handle { var id: int; }
      impl Handle { func __del__() {} }
      func main() {
        var numbers = [1, 2, 3];
        let head = numbers.first();
        let tail = numbers.last();
        let _ = head;
        let _ = tail;
        var items = [Handle { id = 1 }];
        if let popped ?= items.pop() {
          let _ = popped.id;
        }
      }
      """
    )

  def test_non_lvalue_temporary_passed_to_var_param_rejected(self):
    """Temporary expressions cannot bind to mutable `var` parameters."""
    self._assert_compile_error(
      """
      struct Counter { var count: int; }
      func make_counter(): Counter { return Counter { count = 0 }; }
      func bump(var target: Counter) { target.count += 1; }
      func main() {
        bump(make_counter());
      }
      """,
      "Cannot pass a temporary value to mutable 'var' parameter.",
    )
    # Valid: passing a mutable lvalue variable.
    self._assert_compiles(
      """
      struct Counter { var count: int; }
      func bump(var target: Counter) { target.count += 1; }
      func main() {
        var counter = Counter { count = 0 };
        bump(counter);
      }
      """
    )

  def test_prototype_mut_borrow_while_cloned_descendant_expr_borrowed(self):
    """Mutably borrowing a prototype alongside a non-lvalue clone expr fails."""
    self._assert_compile_error(
      """
      proto Enemy { var hp: int = 10; }
      func clash(var base_enemy: Enemy, observer: Enemy) {
        base_enemy.hp -= 1;
        let _ = observer.hp;
      }
      func main() {
        var pool = Arena();
        var root = Enemy { hp = 20 } in pool;
        let child = clone root in pool;
        let flag = true;
        clash(root, flag ? child : child);
      }
      """,
      "Aliasing conflict: prototype 'root' is mutably borrowed while its "
      "cloned descendant is borrowed in the same call.",
    )
    # Valid: immutable borrow of prototype alongside cloned descendant.
    self._assert_compiles(
      """
      proto Enemy { var hp: int = 10; }
      func inspect(base_enemy: Enemy, observer: Enemy) {
        let _ = base_enemy.hp + observer.hp;
      }
      func main() {
        var pool = Arena();
        var root = Enemy { hp = 20 } in pool;
        let child = clone root in pool;
        let flag = true;
        inspect(root, flag ? child : child);
      }
      """
    )

  def test_collection_mutating_method_self_borrow_and_inline_closure(self):
    """Container methods reject self-aliasing arguments and mutating lambdas."""
    self._assert_compile_error(
      """
      struct Entry { var value: int; }
      func main() {
        var items = [Entry { value = 1 }, Entry { value = 2 }];
        items.push(items[0]);
      }
      """,
      "Aliasing conflict: cannot pass",
    )
    self._assert_compile_error(
      """
      func main() {
        var items = [1, 2, 3];
        let doubled = items.map((val: int) -> int {
          items.push(val);
          return val * 2;
        });
        let _ = doubled;
      }
      """,
      "while it is frozen (.map() callback)",
    )
    self._assert_compile_error(
      """
      func main() {
        var items = [1, 2, 3];
        let mutator = (val: int) -> int {
          items.push(val);
          return val * 2;
        };
        let flag = true;
        let doubled = items.map(flag ? mutator : mutator);
        let _ = doubled;
      }
      """,
      "Cannot pass closure that mutates 'items' into",
    )
    # Valid: pushing from a separate container and read-only closure in `.map`.
    self._assert_compiles(
      """
      struct Entry { var value: int; }
      func main() {
        var items = [Entry { value = 1 }];
        let other = [Entry { value = 2 }];
        items.push(copy other[0]);
        var nums = [1, 2, 3];
        let doubled = nums.map((val: int) -> val * 2);
        let _ = doubled;
      }
      """
    )

  # ------------------------------------------------------------------
  # 8. Mutable `for var`, `if var` / `guard var`, and assignment chains
  # ------------------------------------------------------------------

  def test_for_var_rejects_shared_ref_temporary_proto_and_const_field(self):
    """`for var` requires a mutable lvalue chain with no SharedRef/let/proto."""
    self._assert_compile_error(
      """
      struct Holder { var items: [int]; }
      func main() {
        let shared = SharedRef(Holder { items = [1, 2, 3] });
        for var item in shared.items {
          item += 1;
        }
      }
      """,
      "Mutable 'for var' loop cannot borrow through deeply immutable "
      "'SharedRef'.",
    )
    self._assert_compile_error(
      """
      func make_list(): [int] { return [1, 2]; }
      func main() {
        for var item in make_list() {
          item += 1;
        }
      }
      """,
      "Mutable 'for var' loop requires a mutable collection variable or "
      "field, not a temporary value.",
    )
    self._assert_compile_error(
      """
      proto Bag { var items: [int] = [1, 2]; }
      func main() {
        var pool = Arena();
        var base_bag = Bag {} in pool;
        var child_bag = clone base_bag in pool;
        if var parent ?= child_bag.__proto__ {
          let _ = parent;
        }
        for var item in child_bag.__proto__?.items ?? [1] {
          item += 1;
        }
      }
      """,
      "Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
      "through read-only '__proto__'.",
    )
    self._assert_compile_error(
      """
      struct Holder { let items: [int]; }
      func main() {
        var holder = Holder { items = [1, 2] };
        for var item in holder.items {
          item += 1;
        }
      }
      """,
      "Mutable 'for var' loop cannot borrow through constant field 'items' "
      "of 'Holder'.",
    )
    self._assert_compile_error(
      """
      struct Holder { let items: [int]; }
      func make_holder(): Holder { return Holder { items = [1, 2] }; }
      func main() {
        for var item in make_holder().items {
          item += 1;
        }
      }
      """,
      "Mutable 'for var' loop cannot borrow through constant field 'items' "
      "of 'Holder'.",
    )
    # Valid: `for var` over a mutable `var` field and read-only `for` over
    # `SharedRef` and `let` field.
    self._assert_compiles(
      """
      struct Holder { var items: [int]; let ro_items: [int]; }
      func main() {
        var holder = Holder { items = [1, 2], ro_items = [3, 4] };
        for var item in holder.items {
          item += 1;
        }
        for item in holder.ro_items {
          let _ = item;
        }
        let shared = SharedRef(Holder { items = [1, 2], ro_items = [3] });
        for item in shared.items {
          let _ = item;
        }
      }
      """
    )

  def test_if_var_and_guard_var_reject_const_field_and_proto(self):
    """`if var` / `guard var` reject constant fields and `__proto__`."""
    self._assert_compile_error(
      """
      struct Boxed { let maybe_val: int?; }
      func main() {
        var boxed = Boxed { maybe_val = 10 };
        if var unwrapped ?= boxed.maybe_val {
          unwrapped += 1;
        }
      }
      """,
      "Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
      "through constant field 'maybe_val' of 'Boxed'.",
    )
    self._assert_compile_error(
      """
      struct Boxed { let maybe_val: int?; }
      func make_boxed(): Boxed { return Boxed { maybe_val = 10 }; }
      func main() {
        guard var unwrapped ?= make_boxed().maybe_val else { return; }
        unwrapped += 1;
      }
      """,
      "Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
      "through constant field 'maybe_val' of 'Boxed'.",
    )
    # Valid: `if var` / `guard var` on a mutable `var` field, `if let` on `let`.
    self._assert_compiles(
      """
      struct Boxed { var maybe_val: int?; let ro_val: int?; }
      func main() {
        var boxed = Boxed { maybe_val = 10, ro_val = 20 };
        if var unwrapped ?= boxed.maybe_val {
          unwrapped += 1;
        }
        if let ro_unwrapped ?= boxed.ro_val {
          let _ = ro_unwrapped;
        }
        guard var kept ?= boxed.maybe_val else { return; }
        kept += 1;
      }
      """
    )

  def test_assignment_soundness_optional_chain_proto_temp_and_immut_method(
    self,
  ):
    """Assignments reject `?.`, `__proto__`, non-lvalues, and immut methods."""
    self._assert_compile_error(
      """
      struct Node { var value: int; }
      func main() {
        var maybe_node: Node? = Node { value = 1 };
        maybe_node?.value = 2;
      }
      """,
      "Cannot assign through optional chaining '?.'",
    )
    self._assert_compile_error(
      """
      proto Unit { var hp: int = 10; }
      func main() {
        var pool = Arena();
        var base_unit = Unit {} in pool;
        var child_unit = clone base_unit in pool;
        child_unit.__proto__ = none;
      }
      """,
      "Cannot assign to read-only '__proto__' property.",
    )
    self._assert_compile_error(
      """
      struct Node { var value: int; }
      func make_node(): Node { return Node { value = 1 }; }
      func main() {
        make_node().value = 5;
      }
      """,
      "Cannot assign to field 'value' on a temporary value.",
    )
    self._assert_compile_error(
      """
      struct Bag { var items: [int]; }
      impl Bag {
        func tamper() {
          self.items[0] = 99;
        }
      }
      func main() {
        let bag = Bag { items = [1] };
        bag.tamper();
      }
      """,
      "Cannot mutate collection element within an immutable method.",
    )
    # Valid: unwrap with `if var` before mutating, and use `var func` for
    # mutating methods.
    self._assert_compiles(
      """
      struct Node { var value: int; }
      struct Bag { var items: [int]; }
      impl Bag {
        var func update_first(next_val: int) {
          self.items[0] = next_val;
        }
      }
      func main() {
        var maybe_node: Node? = Node { value = 1 };
        if var node ?= maybe_node {
          node.value = 2;
        }
        var bag = Bag { items = [1] };
        bag.update_first(99);
      }
      """
    )

  # ------------------------------------------------------------------
  # 9. Type-as-value, `void` misuse, member access, and type aliases
  # ------------------------------------------------------------------

  def test_mutable_type_alias_and_void_variable_decl_rejected(self):
    """Mutable type aliases and `void` variable declarations are rejected."""
    self._assert_compile_error(
      """
      struct Widget { var size: int; }
      var AliasWidget = Widget;
      func main() {}
      """,
      "Type alias 'AliasWidget' cannot be declared mutable with 'var'; use "
      "'let' instead.",
    )
    self._assert_compile_error(
      """
      func main() {
        let nothing: void = 1;
        let _ = nothing;
      }
      """,
      "Cannot declare variable 'nothing' with type 'void'.",
    )
    self._assert_compile_error(
      """
      let bad_global: void = 1;
      func main() {}
      """,
      "Cannot declare variable 'bad_global' with type 'void'.",
    )
    # Valid: immutable `let` type alias for a struct.
    self._assert_compiles(
      """
      struct Widget { var size: int; }
      let AliasWidget = Widget;
      func main() {
        let item = AliasWidget { size = 42 };
        let _ = item.size;
      }
      """
    )

  def test_member_access_on_types_and_enum_instances_rejected(self):
    """Static/instance member confusion on String, enums, and proto types."""
    self._assert_compile_error(
      """
      func main() {
        let text = "hi";
        let _ = text.from(1);
      }
      """,
      "Cannot call static method 'from' on a 'String' instance",
    )
    self._assert_compile_error(
      """
      enum Color { Red, Blue }
      func main() {
        let chosen = Color.Red;
        let _ = chosen.Blue;
      }
      """,
      "Cannot access enum member 'Blue' on an instance of 'Color'",
    )
    self._assert_compile_error(
      """
      proto Unit { var hp: int = 10; }
      func main() {
        let _ = Unit.__proto__;
      }
      """,
      "Cannot access '__proto__' on type 'Unit'",
    )
    # Valid: static `String.from`, `Color.Blue`, and instance `.__proto__`.
    self._assert_compiles(
      """
      enum Color { Red, Blue }
      proto Unit { var hp: int = 10; }
      func main() {
        let label = String.from(1);
        let chosen = Color.Blue;
        var pool = Arena();
        let unit = Unit {} in pool;
        let _ = label;
        let _ = chosen;
        let _ = unit.__proto__;
      }
      """
    )

  def test_type_as_value_and_void_in_literals_calls_and_interpolation(self):
    """Types and `void` expressions cannot be used as runtime values."""
    prelude = """
    struct Widget { var size: int; }
    func noop() {}
    func take_int(value: int) { let _ = value; }
    """
    error_cases = [
      ('let msg = f"{Widget}";', "Cannot interpolate type 'Widget'"),
      ('let msg = f"{noop()}";', "Cannot interpolate 'void' expression"),
      ("let eq = noop() == noop();", "Cannot compare 'void' expressions"),
      ("let list = [Widget];", "Cannot store type 'Widget'"),
      ("let list = [noop()];", "Cannot store 'void' expression"),
      ('let tbl = {"key": Widget};', "Cannot store type 'Widget'"),
      ('let tbl = {"key": noop()};', "Cannot store 'void' expression"),
      ("let tbl = {Widget: 1};", "Cannot use type 'Widget' as a map key."),
      (
        "let item = Widget { size = Widget };",
        "Cannot initialize field 'size' with type 'Widget'",
      ),
      ("take_int(Widget);", "Cannot pass type 'Widget' as a runtime value"),
      ("take_int(noop());", "Cannot pass 'void' expression as argument"),
      (
        "let fn_val = () -> Widget; let _ = fn_val;",
        "Cannot return type 'Widget' as a runtime value from lambda.",
      ),
    ]
    for stmt, expected in error_cases:
      with self.subTest(stmt=stmt):
        self._assert_compile_error(
          f"{prelude}\nfunc main() {{ {stmt} }}",
          expected,
        )
    # Valid: runtime values in all of those positions.
    self._assert_compiles(
      f"""
      {prelude}
      func main() {{
        let item = Widget {{ size = 3 }};
        let msg = f"{{item.size}}";
        let list = [item.size];
        let tbl = {{"key": item.size}};
        take_int(item.size);
        let fn_val = (delta: int) -> item.size + delta;
        let _ = msg;
        let _ = list;
        let _ = tbl;
        let _ = fn_val(1);
      }}
      """
    )

  def test_enum_type_used_as_match_pattern_rejected(self):
    """Using an enum type name as a `match` pattern is rejected."""
    self._assert_compile_error(
      """
      enum Color { Red, Blue }
      func main() {
        let chosen = Color.Red;
        let _ = match chosen {
          Color -> 1,
          ... -> 0,
        };
      }
      """,
      "is an enum type, not a valid variant of enum 'Color'.",
    )
    self._assert_compile_error(
      """
      enum Color { Red, Blue }
      func main() {
        let maybe_color: Color? = Color.Red;
        let _ = match maybe_color {
          Color -> 1,
          none -> 0,
          ... -> 2,
        };
      }
      """,
      "is an enum type, not a valid variant of enum 'Color'.",
    )
    # Valid: qualified `Color.Red` pattern.
    self._assert_compiles(
      """
      enum Color { Red, Blue }
      func main() {
        let chosen = Color.Red;
        let _ = match chosen {
          Color.Red -> 1,
          Color.Blue -> 2,
        };
      }
      """
    )

  # ------------------------------------------------------------------
  # 10. Arena mutability, ownership, and frozen-target soundness
  # ------------------------------------------------------------------

  def test_arena_mutability_and_target_soundness(self):
    """Arena allocation rejects SharedRef, moved, temp, const, and frozen."""
    self._assert_compile_error(
      """
      proto Goblin { var hp: int = 10; }
      struct Holder { var pool: Arena; }
      func main() {
        let shared = SharedRef(Holder { pool = Arena() });
        let goblin = Goblin { hp = 5 } in shared.pool;
        let _ = goblin.hp;
      }
      """,
      "Cannot allocate into Arena through deeply immutable 'SharedRef'.",
    )
    self._assert_compile_error(
      """
      proto Goblin { var hp: int = 10; }
      struct Holder { var pool: Arena; }
      func consume(var holder: Holder) { let _ = holder; }
      func main() {
        var holder = Holder { pool = Arena() };
        consume(move holder);
        let goblin = Goblin { hp = 5 } in holder.pool;
        let _ = goblin.hp;
      }
      """,
      "Cannot allocate into moved Arena owner 'holder'.",
    )
    self._assert_compile_error(
      """
      proto Goblin { var hp: int = 10; }
      struct Holder { var pool: Arena; }
      func make_holder(): Holder { return Holder { pool = Arena() }; }
      func main() {
        let goblin = Goblin { hp = 5 } in make_holder().pool;
        let _ = goblin.hp;
      }
      """,
      "not a temporary expression",
    )
    self._assert_compile_error(
      """
      proto Goblin { var hp: int = 10; }
      struct Holder { let pool: Arena; }
      func main() {
        var holder = Holder { pool = Arena() };
        let goblin = Goblin { hp = 5 } in holder.pool;
        let _ = goblin.hp;
      }
      """,
      "Cannot allocate into immutable Arena field 'pool'; declare it with "
      "'var'.",
    )
    self._assert_compile_error(
      """
      proto Goblin { var hp: int = 10; }
      func main() {
        var pools: [Arena] = [Arena()];
        for pool in pools {
          let goblin = Goblin { hp = 5 } in pools[0];
          let _ = goblin.hp;
        }
      }
      """,
      "while it is frozen",
    )
    # Valid: allocating into a mutable `var` arena field of a live holder.
    self._assert_compiles(
      """
      proto Goblin { var hp: int = 10; }
      struct Holder { var pool: Arena; }
      func main() {
        var holder = Holder { pool = Arena() };
        let goblin = Goblin { hp = 5 } in holder.pool;
        let _ = goblin.hp;
      }
      """
    )

  def test_testing_assertion_positional_after_named_arg_rejected(self):
    """`std.testing` assertion helpers reject positional args after named."""
    self._assert_compile_error(
      """
      import std.testing;
      func main() {
        testing.assert_eq(expected = 1, 1);
      }
      """,
      "Positional argument cannot follow a named argument.",
    )
    self._assert_compiles(
      """
      import std.testing;
      func main() {
        testing.assert_eq(1, 1);
      }
      """
    )

  def test_sem33_ternary_for_iterable_and_terminating_while_moves(self):
    """SEM-33: mutually exclusive ternary moves, for-iterable moves, and terminating while-loop moves compile."""
    self._assert_compiles(
      """
      struct Res { var v: int; }
      impl Res { func __del__() {} }
      func to_arr(r: Res): [int] { return [r.v]; }
      func consume(r: Res) {}
      func main(flag: bool) {
        let a = [1, 2];
        let b: [int] = flag ? move a : move a;
        let r1 = Res { v = 1 };
        for x in to_arr(move r1) {
          let _ = x;
        }
        let r2 = Res { v = 2 };
        while true {
          consume(move r2);
          break;
        }
      }
      """
    )
    # Negative: non-terminating while loop must still reject move-in-loop
    self._assert_compile_error(
      """
      struct Res { var v: int; }
      impl Res { func __del__() {} }
      func consume(r: Res) {}
      func main(cond: bool) {
        let r = Res { v = 1 };
        while true {
          if cond { break; }
          consume(move r);
        }
      }
      """,
      "Cannot move variable 'r' inside a loop",
    )

  def test_sem35_var_ref_param_inout_borrow(self):
    """SEM-35: var Ref<T> param accepts mutable lvalue without move and rejects move."""
    self._assert_compiles(
      """
      func rebind(var r: Ref<int>) { r = Ref(20); }
      func main() {
        var x = Ref(10);
        rebind(x);
      }
      """
    )
    self._assert_compile_error(
      """
      func rebind(var r: Ref<int>) { r = Ref(20); }
      func main() {
        var x = Ref(10);
        rebind(move x);
      }
      """,
      "Cannot pass a temporary value",
    )

  def test_sem40_fstring_interpolation_type_validation(self):
    """SEM-40: f-strings reject wrapped structs, Arena, Coroutine, WeakRef, Function, void."""
    for bad in (
      'struct Pt { var x: int = 1; }\nfunc main() { let s = f"{Ref(Pt {})}"; }',
      'struct Pt { var x: int = 1; }\nfunc main() { let p: Pt? = Pt {}; let s = f"{p}"; }',
      'func noop() {}\nfunc main() { let s = f"{noop()}"; }',
      'func main() { var a = Arena(); let s = f"{a}"; }',
      'func gen(): Coroutine<int> { yield 1; }\nfunc main() { let c = gen(); let s = f"{c}"; }',
      'func main() { let sr = SharedRef(1); let w = sr.downgrade(); let s = f"{w}"; }',
      'func f(): int { return 1; }\nfunc main() { let s = f"{f}"; }',
    ):
      self._assert_compile_error(bad, "Cannot interpolate")

    # Positive: Ref<int>, SharedRef<int>, int?, [int] remain valid
    self._assert_compiles(
      """
      func main() {
        let r = Ref(42);
        let sr = SharedRef(99);
        let opt: int? = none;
        let arr = [1, 2];
        let s = f"{r} {sr} {opt} {arr}";
      }
      """
    )

  def test_sem34_lambda_void_multi_return_and_param_inference(self):
    """SEM-34: void block lambdas, multi-return lambdas, x -> !x, and x -> x + '!' compile."""
    self._assert_compiles(
      """
      func main() {
        let f1 = () -> void { return; };
        let f2: () -> (int, String) = () -> { return 1, "a"; };
        let f3 = x -> !x;
        let f4 = x -> x + "!";
        f1();
        let a, b = f2();
        let c: bool = f3(true);
        let d: String = f4("hi");
      }
      """
    )

  def test_sem38_testing_assertions_and_clone_control_flow(self):
    """SEM-38: std.testing assertions validate arity/types; clone blocks reject return/break/continue/yield."""
    self._assert_compile_error(
      'import std.testing;\n@test func bad() { testing.assert_eq(1, "hi"); }',
      "cannot compare incompatible types",
    )
    self._assert_compile_error(
      "import std.testing;\n@test func bad() { testing.assert_eq(); }",
      "expects 2 to 3 arguments",
    )
    self._assert_compile_error(
      "import std.testing;\n@test func bad() { testing.assert_true(123); }",
      "expects 'bool'",
    )
    self._assert_compile_error(
      "import std.testing;\n@test func bad() { testing.fail(999); }",
      "message argument expects 'String?'",
    )
    self._assert_compile_error(
      """
      proto P { var x: int = 1; }
      func f(): int {
        var a = Arena();
        let b = P {} in a;
        let c = clone b { return 99; };
        return c.x;
      }
      """,
      "Cannot use 'return' inside a 'clone' initializer block.",
    )
    self._assert_compile_error(
      """
      proto P { var x: int = 1; }
      func f() {
        var a = Arena();
        let b = P {} in a;
        for i in range(2) {
          let c = clone b { break; };
        }
      }
      """,
      "outside of loop",
    )

  def test_sem37_collection_method_args_and_dynamic_map_keys(self):
    """SEM-37: .join(none) and dynamic-key map indexing work; unknown named args fail."""
    self._assert_compiles(
      """
      func main() {
        let a = [1, 2];
        let s = a.join(none);
        let k = "foo";
        let v = { k: 42 }["foo"];
      }
      """
    )
    for bad in (
      "func main() { var a = [1, 2]; a.push(bogus = 3); }",
      'func main() { let a = [1, 2]; let s = a.join(bogus = ","); }',
      "func main() { var a = [1, 2]; let _ = a.remove(bogus = 0); }",
      "func main() { let a = [1, 2]; let _ = a.contains(bogus = 1); }",
      'func main() { let m = {"a": 1}; let _ = m.contains(bogus = "a"); }',
      'func main() { var m = {"a": 1}; let _ = m.remove(bogus = "a"); }',
    ):
      self._assert_compile_error(bad, "Unknown named argument")

  def test_sem31_type_arg_arity_and_generic_unification(self):
    """SEM-31: Type-arg arity, bare generics, id(none), and Box<T> unification."""
    self._assert_compiles(
      """
      struct Box<T> { var v: T; }
      func unwrap<T>(b: Box<T>): T { return b.v; }
      func main() {
        let b: Box<int> = Box<int> { v = 42 };
        let x: int = unwrap(b);
      }
      """
    )
    cases = [
      (
        "struct Point { var x: int = 0; }\n"
        "func main() { let p: Point<int, String> = Point {}; }",
        "does not accept type arguments",
      ),
      (
        "struct Point { var x: int = 0; }\n"
        "func main() { let p = Point<int> {}; }",
        "does not accept type arguments",
      ),
      (
        "struct Plain { var x: int; }\n"
        "impl Plain { func __init__(x: int) { self.x = x; } }\n"
        "func main() { let p = Plain<int>(1); }",
        "does not accept type arguments",
      ),
      (
        "func plain(x: int): int { return x; }\n"
        "func main() { let y = plain<int>(1); }",
        "does not accept type arguments",
      ),
      (
        "func main() { let r: Ref<int, String> = Ref(1); }",
        "'Ref' expects 1 type argument",
      ),
      (
        "func main() { let r = Ref<int, String>(1); }",
        "'Ref' expects 1 type argument",
      ),
      (
        "func main() { let a: Array<int, String> = [1]; }",
        "'Array' expects 1 type argument",
      ),
      (
        'func main() { let m: Map<String, int, bool> = {"a": 1}; }',
        "'Map' expects 2 type arguments",
      ),
      (
        "struct Box<T> { var v: T; }\n"
        "func main() { let b: Box? = none; }",
        "requires 1 type argument",
      ),
      (
        "func id<T>(x: T): T { return x; }\n"
        "func main() { let n = id(none); }",
        "Cannot infer generic type parameter 'T'",
      ),
    ]
    for src, expected_err in cases:
      self._assert_compile_error(src, expected_err)

  def test_sem41_minor_semantic_edge_cases(self):
    """SEM-41: Covers all minor semantic edge cases."""
    # 1. Ref<Box?> optional chaining and Ref<Ref<Box>> multi-level auto-deref
    self._assert_compiles(
      """
      struct Box { var x: int = 1; }
      func main() {
        let opt_b: Box? = Box { x = 7 };
        let r: Ref<Box?> = Ref(opt_b);
        let v: int? = r?.x;
        let r2: Ref<Ref<Box>> = Ref(Ref(Box { x = 9 }));
        let w: int = r2.x;
      }
      """
    )
    # 4. Uninitialized RAII binding before coroutine yield is allowed
    self._assert_compiles(
      """
      func g(): Coroutine<int> {
        var r: Ref<int>;
        yield 1;
        r = Ref(42);
      }
      """
    )
    # 2. Unknown named args in String.from / Enum.from
    self._assert_compile_error(
      "func main() { let s = String.from(bogus = 123); }",
      "Unknown named argument 'bogus' in String.from()",
    )
    self._assert_compile_error(
      "enum Color { Red, Blue }\n"
      "func main() { let c = Color.from(bogus = 1); }",
      "Unknown named argument 'bogus' in Color.from()",
    )
    # 3. Discard binding '_' cannot be read
    self._assert_compile_error(
      "func main() { let _ = 42; let s = String.from(_); }",
      "Undefined identifier '_'",
    )
    # 5. _expr_references_self catches f-strings, collections, and index exprs
    self._assert_compile_error(
      """
      struct Base { var msg: String; }
      impl Base { func __init__(msg: String) { self.msg = msg; } }
      struct Child : Base {}
      impl Child {
        func __init__() : Base(f"{self}") {}
      }
      """,
      "self",
    )
    # 6. Unconstrained lambda parameter is diagnosed instead of back-filled
    self._assert_compile_error(
      "func main() { let f = x -> 42; }",
      "Cannot infer type for lambda parameter 'x'",
    )

  def test_phase1_soundness_audit_regressions(self):
    """Regresses the 9 frontend/semantic soundness gaps from the coverage audit."""
    # 1. Prototype aliasing via match expression (expression & block arms)
    self._assert_compile_error(
      """
      proto Enemy { var hp: int = 10; }
      func fight(var e1: Enemy, e2: Enemy) { e1.hp = 1; let _ = e2.hp; }
      func main(flag: bool) {
        var a = Arena();
        var base = Enemy {} in a;
        let c = match flag { true -> clone base, false -> clone base };
        fight(base, c);
      }
      """,
      "aliasing",
    )
    self._assert_compile_error(
      """
      proto Enemy { var hp: int = 10; }
      func fight(var e1: Enemy, e2: Enemy) { e1.hp = 1; let _ = e2.hp; }
      func main(flag: bool) {
        var a = Arena();
        var base = Enemy {} in a;
        let c = match flag {
          true -> { let tmp = clone base; yield tmp; },
          false -> { yield clone base; }
        };
        fight(base, c);
      }
      """,
      "aliasing",
    )

    # 2. Closure-capture aliasing via match expression
    self._assert_compile_error(
      """
      struct Box { var v: int = 1; }
      func run(cb: () -> void, b: Box) { cb(); let _ = b.v; }
      func main(flag: bool) {
        var b = Box {};
        let cb = match flag {
          true -> () -> { b.v = 10; },
          false -> () -> { b.v = 20; }
        };
        run(cb, b);
      }
      """,
      "aliasing",
    )

    # 3. Escaped map key aliasing (`m["a"]` vs `m["\x61"]`)
    self._assert_compile_error(
      """
      struct Box { var v: int = 1; }
      func touch(var a: Box, var b: Box) { a.v = 1; b.v = 2; }
      func main() {
        var m: [String: Box] = {"a": Box {}};
        touch(m["a"], m["\\x61"]);
      }
      """,
      "aliasing",
    )

    # 4. Ref<[T]>.first() / .last() unwrap must freeze the Ref container
    self._assert_compile_error(
      """
      struct Box { var v: int = 1; }
      func main() {
        var r = Ref([Box {}]);
        if let b ?= r.first() {
          r.clear();
          let _ = b.v;
        }
      }
      """,
      "frozen",
    )
    self._assert_compile_error(
      """
      struct Box { var v: int = 1; }
      func main() {
        var r = Ref([Box {}]);
        if let b ?= r.last() {
          r.clear();
          let _ = b.v;
        }
      }
      """,
      "frozen",
    )

    # 5. Outer-scope coroutine assigned inside inner `if` stays frozen past `if`
    self._assert_compile_error(
      """
      struct Box { var v: int = 1; }
      func gen(b: Box): Coroutine<int> { yield b.v; }
      func main(flag: bool) {
        var b = Box {};
        var c: Coroutine<int>? = none;
        if flag {
          c = gen(b);
        }
        b.v = 99;
        if var cc ?= c {
          let _ = cc.step();
        }
      }
      """,
      "frozen",
    )
    # Valid NLL: mutating `b` AFTER `c`'s last use is still permitted.
    self._assert_compiles(
      """
      struct Box { var v: int = 1; }
      func gen(b: Box): Coroutine<int> { yield b.v; }
      func main(flag: bool) {
        var b = Box {};
        var c: Coroutine<int>? = none;
        if flag {
          c = gen(b);
        }
        if var cc ?= c {
          let _ = cc.step();
        }
        b.v = 99;
      }
      """
    )

    # 6. Lambda mutation scan detects positional in_place on map/filter
    self._assert_compile_error(
      """
      func apply(xs: [int], cb: () -> void) { cb(); let _ = xs.size(); }
      func main() {
        var xs = [1, 2, 3];
        let cb = () -> { xs.filter((x) -> x > 1, true); };
        apply(xs, cb);
      }
      """,
      "aliasing",
    )
    # Non-mutating positional `false` does not falsely alias.
    self._assert_compiles(
      """
      func apply(xs: [int], cb: () -> void) { cb(); let _ = xs.size(); }
      func main() {
        var xs = [1, 2, 3];
        let cb = () -> { let _ = xs.filter((x) -> x > 1, false); };
        apply(xs, cb);
      }
      """
    )

    # 7. Lambda mutation scan detects Coroutine.step() and .reset()
    self._assert_compile_error(
      """
      func gen(): Coroutine<int> { yield 1; }
      func apply(c: Coroutine<int>, cb: () -> void) {
        cb();
        let _ = c.is_done();
      }
      func main() {
        var c = gen();
        let cb = () -> { let _ = c.step(); };
        apply(c, cb);
      }
      """,
      "aliasing",
    )

    # 8. Bare generic trait without type arguments is rejected
    self._assert_compile_error(
      """
      trait Container<T> { func get(): T; }
      func use_it(c: Container) {}
      """,
      "Generic trait 'Container' requires 1 type argument(s).",
    )

    # 9. @export var param rejects indirect rebind via callee var param
    self._assert_compile_error(
      """
      struct Cfg { var w: int = 0; }
      func rebind(var c: Cfg) { c = Cfg { w = 1 }; }
      @export
      func on_conf(var t: Cfg) { rebind(t); }
      """,
      "Cannot reassign 'var' parameter 't' in '@export'",
    )
    # Unknown param type on @export var param does not leak duplicate diagnostics
    from sapphire.semantics.type_checker import SemanticError, TypeChecker
    from testing.test_utils import parse_source

    src = "@export\nfunc bad_exp(var t: MissingType) {}"
    ast = parse_source(src)
    checker = TypeChecker(source_content=src)
    with self.assertRaises(SemanticError):
      checker.check(ast)
    self.assertEqual(len(checker.diagnostics), len(checker.errors))

    # 10. Regular string and f-string escape decoding parity
    from sapphire.parser.ast import InterpolatedStringNode

    ast_esc = parse_source(
      'func main() {\n'
      '  let a = "\\\'";\n'
      '  let b = f"\\\'";\n'
      '  let c = "\\x+1";\n'
      '  let d = f"\\x+1";\n'
      '}\n'
    )
    stmts = ast_esc.declarations[0].body.statements
    self.assertEqual(stmts[0].exprs[0].value, r"\'")
    self.assertIsInstance(stmts[1].exprs[0], InterpolatedStringNode)
    self.assertEqual(stmts[1].exprs[0].parts[0].value, "'")
    self.assertEqual(stmts[2].exprs[0].value, r"\x+1")
    self.assertEqual(stmts[3].exprs[0].parts[0].value, r"\x+1")


if __name__ == "__main__":
  unittest.main()
