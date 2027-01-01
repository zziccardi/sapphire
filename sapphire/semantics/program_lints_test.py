"""Unit tests for post-typecheck semantic lints in program_lints and recursion_lints."""

from __future__ import annotations

import unittest

from sapphire.common.error_codes import WarningCode
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.parse_utils import parse_source
from sapphire.semantics.type_checker import TypeChecker


def _check_warnings(source: str) -> list[tuple[str | None, str, str | None]]:
  """Type-checks *source* and returns `(code, message, hint)` for warnings."""
  ast = ASTBuilder().visit(parse_source(source).tree)
  checker = TypeChecker(source_content=source)
  checker.check(ast)
  return [
    (d.code, d.message, d.hint)
    for d in checker.diagnostics
    if d.severity == "warning"
  ]


class UnconditionalRecursionLintTest(unittest.TestCase):
  """Tests for W_UNCONDITIONAL_RECURSION."""

  def test_top_level_unconditional_recursion_warns(self) -> None:
    src = """
    func loop_forever(n: int): int {
      return loop_forever(n + 1);
    }
    """
    warns = _check_warnings(src)
    self.assertEqual([w[0] for w in warns], [WarningCode.W_UNCONDITIONAL_RECURSION])
    self.assertIn("base case", warns[0][2] or "")

  def test_child_trait_impl_self_recursion_suggests_parent_dispatch(self) -> None:
    src = """
    struct Character {
      var height: float = 1.0;
    }
    impl Character {
      func get_height_offset(): float {
        return self.height;
      }
    }
    trait CameraTarget {
      func get_height_offset(): float;
    }
    struct Player: Character {}
    impl CameraTarget for Player {
      func get_height_offset(): float {
        return self.get_height_offset();
      }
    }
    """
    warns = _check_warnings(src)
    self.assertEqual([w[0] for w in warns], [WarningCode.W_UNCONDITIONAL_RECURSION])
    self.assertIn("Character.get_height_offset(self, ...)", warns[0][2] or "")

  def test_static_and_method_without_parent_recursion_warns(self) -> None:
    src = """
    struct Counter { var n: int = 0; }
    impl Counter {
      func spin(): int {
        return self.spin();
      }
      static func make(): int {
        return Counter.make();
      }
    }
    """
    warns = _check_warnings(src)
    self.assertEqual(
      [w[0] for w in warns],
      [WarningCode.W_UNCONDITIONAL_RECURSION, WarningCode.W_UNCONDITIONAL_RECURSION],
    )

  def test_control_flow_and_expression_variants(self) -> None:
    # Both branches of if/else, ternary, and all match arms recurse -> warns.
    src = """
    enum Mode { A, B }
    func f_if(x: int): int {
      if x > 0 { return f_if(x - 1); } else { return f_if(x + 1); }
    }
    func f_tern(x: int): int {
      return x > 0 ? f_tern(x - 1) : f_tern(x + 1);
    }
    func f_match(m: Mode): int {
      return match m {
        Mode.A -> { yield f_match(Mode.B); },
        Mode.B -> f_match(Mode.A),
      };
    }
    func f_exprs(x: int): int {
      let arr = [f_exprs(x)];
      return arr[0];
    }
    """
    warns = _check_warnings(src)
    rec = [w for w in warns if w[0] == WarningCode.W_UNCONDITIONAL_RECURSION]
    self.assertEqual(len(rec), 4)

  def test_valid_recursion_with_base_cases_does_not_warn(self) -> None:
    src = """
    func fact(n: int): int {
      if n <= 1 {
        return 1;
      }
      return n * fact(n - 1);
    }
    func guarded(opt: int?): int {
      guard let x ?= opt else {
        return 0;
      }
      if x <= 0 { return 0; }
      return guarded(x - 1);
    }
    func short_circuit(b: bool): bool {
      return b && short_circuit(false);
    }
    func deferred(): () -> int {
      return () -> deferred_helper();
    }
    func deferred_helper(): int { return 1; }
    func in_loop(items: [int]): int {
      for x in items {
        return in_loop([]);
      }
      return 0;
    }
    """
    warns = _check_warnings(src)
    rec = [w for w in warns if w[0] == WarningCode.W_UNCONDITIONAL_RECURSION]
    self.assertEqual(rec, [])


class DuplicateExportAliasLintTest(unittest.TestCase):
  """Tests for W_DUPLICATE_EXPORT_ALIAS."""

  def test_duplicate_top_level_and_struct_export_aliases_warn(self) -> None:
    src = """
    @export("hook")
    func first_hook() {}

    @export("hook")
    func second_hook() {}

    struct MockGfx {}
    impl MockGfx {
      @export("draw")
      static func draw_img(x: int) { let _ = x; }

      @export("draw")
      static func draw_quad(x: int, y: int) { let _ = x + y; }
    }
    """
    warns = _check_warnings(src)
    dup = [w for w in warns if w[0] == WarningCode.W_DUPLICATE_EXPORT_ALIAS]
    self.assertEqual(len(dup), 2)
    self.assertIn("second_hook", dup[0][1])
    self.assertIn("MockGfx.draw_quad", dup[1][1])

  def test_trait_ffi_overloads_and_distinct_exports_do_not_warn(self) -> None:
    src = """
    trait HostGfx {
      @export("draw")
      static func draw_a(x: int);

      @export("draw")
      static func draw_b(x: int, y: int);
    }

    @export("one")
    func f_one() {}

    @export("two")
    func f_two() {}
    """
    warns = _check_warnings(src)
    dup = [w for w in warns if w[0] == WarningCode.W_DUPLICATE_EXPORT_ALIAS]
    self.assertEqual(dup, [])


class PerformanceAndIdiomLintsTest(unittest.TestCase):
  """Tests for W_PREFER_IN_PLACE, W_STRING_CONCAT_IN_LOOP, W_REDUNDANT_COPY,
  W_PREFER_OPTIONAL_CHAIN, and W_UNNECESSARY_VAR.
  """

  def test_prefer_in_place_warns_and_respects_opt_out(self) -> None:
    src = """
    func f(): [int] {
      var a = [3, 1, 2];
      a = a.sort();
      a = a.reverse();
      a = a.filter(x -> x > 0);
      a = a.map(x -> x + 1);
      // Explicit opt-out and different target must not warn:
      a = a.reverse(in_place = false);
      let b = a.sort();
      return b;
    }
    """
    warns = _check_warnings(src)
    in_place = [w for w in warns if w[0] == WarningCode.W_PREFER_IN_PLACE]
    self.assertEqual(len(in_place), 4)
    self.assertIn("in_place = true", in_place[0][2] or "")

  def test_string_concat_in_loop_warns_once_and_skips_loop_locals(self) -> None:
    src = """
    func build(items: [String]): String {
      var out = "";
      for item in items {
        out += item;
        out = out + ",";
      }
      var acc = "";
      var idx = 0;
      while idx < items.size() {
        var per_iter = "";
        per_iter += items[idx];
        guard idx < 10 else {
          acc += per_iter;
          break;
        }
        acc = items[idx] + acc;
        idx += 1;
      }
      return out + acc;
    }
    """
    warns = _check_warnings(src)
    concats = [w for w in warns if w[0] == WarningCode.W_STRING_CONCAT_IN_LOOP]
    # Once for `out` in `for`, once for `acc` in `while` (skipping `per_iter`
    # and the one-shot `guard ... else` branch).
    self.assertEqual(len(concats), 2)
    self.assertIn("parts.join", concats[0][2] or "")

  def test_redundant_copy_warns_on_copy_types_only(self) -> None:
    src = """
    struct Box { var n: int; }
    func make_box(): Box { return Box { n = 1 }; }
    func f(b: Box, opt: Box?, opt2: Box?, m: [String: Box]): int {
      let x = copy 42;
      let s = copy "hi";
      let b2 = copy b;
      let c1 = copy (opt ?? Box { n = 0 });
      let c2 = copy (opt ?? make_box());
      let c3 = copy (opt ?? opt2);
      let c4 = copy (opt ?? m.get("a"));
      let c5 = (copy opt) ?? Box { n = 0 };
      let _ = c3?.n ?? 0;
      let _ = c4?.n ?? 0;
      return x + s.size() + b2.n + c1.n + c2.n + c5.n;
    }
    func generic_id<T>(v: T): T {
      return copy v;
    }
    """
    warns = _check_warnings(src)
    red = [w for w in warns if w[0] == WarningCode.W_REDUNDANT_COPY]
    # `copy 42`, `copy "hi"`, `copy (opt ?? Box { ... })`, `copy (opt ?? make_box())`.
    self.assertEqual(len(red), 4, red)
    self.assertIn("(copy <lhs>) ?? <rhs>", red[2][2] or "")

  def test_redundant_move_positive_and_negative_cases(self) -> None:
    src = """
    struct Box { var n: int = 0; }
    struct Holder { var item: Box; }
    struct Res { var id: int = 0; }
    impl Res { func __del__() {} }

    func consume_box(move b: Box): int {
      return b.n;
    }

    func positive_cases(move p: Box): Box {
      let num = 5;
      let num_copy = move num;

      var slot = Box { n = 1 };
      let replacement = Box { n = 2 };
      slot = move replacement;

      var arr: [Box] = [];
      let elem = Box { n = 3 };
      arr.push(move elem);
      let elem2 = Box { n = 4 };
      arr.insert(0, move elem2);

      var m: [String: Box] = {};
      let mv = Box { n = 5 };
      m.insert("k", move mv);

      let f_box = Box { n = 6 };
      let h = Holder { item = move f_box };

      let lit_elem = Box { n = 7 };
      let arr_lit = [move lit_elem];

      let mv_param = move p;
      let _ = num_copy + slot.n + h.item.n + arr.size() + m.size()
              + arr_lit.size();
      return move mv_param;
    }

    func negative_cases(cond: bool): Res {
      // 1. Local borrow-vs-move declaration (`let b = move a`) must NOT warn.
      let a = Box { n = 1 };
      let b = move a;

      // 2. Consuming `move` parameter call site must NOT warn.
      let c = Box { n = 2 };
      let _ = consume_box(move c);

      // 3. Consuming optional unwrap (`if let v ?= move opt`) must NOT warn.
      let opt: Box? = Box { n = 3 };
      if let v ?= move opt {
        let _ = v.n;
      }

      // 4. Explicit closure capture (`[move cap]`) must NOT warn.
      let cap = Box { n = 4 };
      let fn = [move cap] () -> cap.n;
      let _ = fn();

      // 5. Outer-loop local moved inside loop must NOT warn.
      var outer = Box { n = 5 };
      var sink: [Box] = [];
      var i = 0;
      while i < 1 {
        sink.push(move outer);
        outer = Box { n = 6 };
        i += 1;
      }

      // 6. SharedRef explicit move must NOT warn.
      let sr = SharedRef(Box { n = 7 });
      var refs: [SharedRef<Box>] = [];
      refs.push(move sr);

      // 7. Tier 3 move-only resources (including `return move res`) must NOT warn.
      let r1 = Res { id = 1 };
      var r_arr: [Res] = [];
      r_arr.push(move r1);
      let r2 = Res { id = 2 };
      let _ = b.n + sink.size() + refs.size() + r_arr.size()
              + (cond ? 1 : 0);
      return move r2;
    }

    func generic_move<T>(move v: T): T {
      return move v;
    }
    """
    warns = _check_warnings(src)
    red_moves = [w for w in warns if w[0] == WarningCode.W_REDUNDANT_MOVE]
    # Positive cases: num, replacement, elem, elem2, mv, f_box, lit_elem, mv_param.
    self.assertEqual(len(red_moves), 8, red_moves)
    self.assertIn("implicitly-copyable type 'int'", red_moves[0][1])
    self.assertIn("owned local 'replacement'", red_moves[1][1])
    self.assertIn("owned local 'mv_param'", red_moves[-1][1])

  def test_prefer_optional_chain_positive_and_negative_cases(self) -> None:
    src = """
    struct Engine { var ticks: int = 0; }
    impl Engine {
      func ping() {}
      func read_ticks(): int { return self.ticks; }
      var func step(dt: int) { self.ticks += dt; }
      func combine(other: Engine) { let _ = other.ticks; }
    }
    func f(
      opt_ro: Engine?,
      var opt_mut: Engine?,
      var roster: [String: Engine]
    ) {
      if let e ?= opt_ro {
        e.ping();
      }
      if let e ?= opt_ro {
        e.read_ticks();
      }
      if var e ?= opt_mut {
        e.step(1);
      }
      // Must NOT warn: mutating `.get(k)` cannot use `?.`, `else` branch,
      // binding used in argument, or multi-statement body.
      if var e ?= roster.get("a") {
        e.step(1);
      }
      if let e ?= opt_ro {
        e.ping();
      } else {
        print("none");
      }
      if let e ?= opt_ro {
        e.combine(e);
      }
      if let e ?= opt_ro {
        e.ping();
        e.ping();
      }
    }
    """
    warns = _check_warnings(src)
    opt = [w for w in warns if w[0] == WarningCode.W_PREFER_OPTIONAL_CHAIN]
    self.assertEqual(len(opt), 3)
    self.assertIn("<opt>?.ping(...);", opt[0][2] or "")
    self.assertIn("let _ = <opt>?.read_ticks(...);", opt[1][2] or "")
    self.assertIn("<opt>?.step(...);", opt[2][2] or "")

  def test_unnecessary_var_positive_and_negative_cases(self) -> None:
    src = """
    struct Box { var n: int; }
    impl Box {
      var func inc() { self.n += 1; }
      func get(): int { return self.n; }
    }
    trait Mutator {
      func touch(var b: Box);
    }
    struct ImplMut {}
    impl Mutator for ImplMut {
      func touch(var b: Box) {
        let _ = b.get();
      }
    }
    func mutate_named(prefix: int, var target: Box) {
      target.n += prefix;
    }
    func test_cases(var unused_mut_param: int, var used_mut_param: Box): int {
      var never_mut = 10;
      var actually_mut = 1;
      actually_mut += 2;

      var named_target = Box { n = 0 };
      mutate_named(target = named_target, prefix = 3);

      var arr = [Box { n = 1 }];
      for var item in arr {
        let _ = item.get();
      }

      var opt: Box? = Box { n = 5 };
      if var unwrapped ?= opt {
        let _ = unwrapped.get();
      }

      // Multi-binding where one var is mutated must not warn.
      var a, b = 1, 2;
      a += 1;

      // Unused var emits W_UNUSED_VARIABLE only, not W_UNNECESSARY_VAR.
      var dead_var = 99;

      used_mut_param.inc();
      return unused_mut_param + never_mut + actually_mut + named_target.n + a + b;
    }
    """
    warns = _check_warnings(src)
    unnec = [w for w in warns if w[0] == WarningCode.W_UNNECESSARY_VAR]
    messages = [w[1] for w in unnec]
    self.assertTrue(any("unused_mut_param" in m for m in messages), messages)
    self.assertTrue(any("never_mut" in m for m in messages), messages)
    self.assertTrue(any("for var item" in m for m in messages), messages)
    self.assertTrue(any("var unwrapped" in m for m in messages), messages)
    # `used_mut_param`, `named_target` (reordered named arg!), `actually_mut`,
    # `a`/`b`, `dead_var`, and trait impl `b` must NOT warn W_UNNECESSARY_VAR.
    for forbidden in (
      "'var used_mut_param'",
      "'var named_target'",
      "'var actually_mut'",
      "'var a'",
      "'var b'",
      "'var dead_var'",
    ):
      self.assertFalse(
        any(forbidden in m for m in messages),
        f"Unexpected W_UNNECESSARY_VAR for {forbidden}: {messages}",
      )

  def test_recursion_and_program_lint_edge_branches(self) -> None:
    src = """
    var MOD_UNMUTATED = 1;
    var MOD_MUTATED = 1;
    var _mod_ignored = 1;

    proto Node { var x: int = 0; }
    struct Base { var h: float = 1.0; }
    impl Base { func height(): float { return self.h; } }
    struct Mid: Base {}
    struct Leaf: Mid {}
    trait HasHeight { func height(): float; }
    impl HasHeight for Leaf {
      func height(): float { return self.height(); }
    }

    func rec_elif(x: int): int {
      if x < 0 { return rec_elif(x + 1); }
      else if x == 0 { return rec_elif(1); }
      else { return rec_elif(x - 1); }
    }
    func rec_while(x: int): int {
      while rec_while(x) > 0 { break; }
      return 0;
    }
    func rec_for(x: int): int {
      for _ in [rec_for(x)] { continue; }
      return 0;
    }
    func rec_guard(x: int): int {
      guard rec_guard(x) > 0 else { return 0; }
      return 1;
    }
    func rec_yield(x: int): Coroutine<int> {
      yield rec_yield(x).is_done() ? 1 : 0;
    }
    func rec_misc(x: int): int {
      var a = 0;
      a = rec_misc(x);
      let _ = {"k": a};
      let _ = f"{a}";
      return a;
    }
    func check_arena_and_fixed(var opt: Base?, var arr: [int; 3]): int {
      MOD_MUTATED += 1;
      var arena = Arena();
      var base_n = Node { x = 1 } in arena;
      let c_n = clone base_n { self.x = 2; } in arena;

      var nums = [3, 1, 2];
      nums.sort(in_place = true);
      arr = arr.reverse();

      var boxed = [Base { h = 1.0 }];
      var first = boxed[0];
      first.h = 2.0;

      guard var g_val ?= opt else { return 0; }
      let _ = g_val.height();

      let fn_block: (int) -> int = n -> { return n + 1; };
      let _ = fn_block(MOD_UNMUTATED + c_n.x + nums[0] + (arr[0] as int));
      return 0;
    }
    """
    warns = _check_warnings(src)
    codes = [w[0] for w in warns]
    # Multi-level inheritance hint resolves Base.height(self, ...)
    leaf_rec = [
      w for w in warns if w[0] == WarningCode.W_UNCONDITIONAL_RECURSION
      and "Base.height(self, ...)" in (w[2] or "")
    ]
    self.assertEqual(len(leaf_rec), 1)
    # Fixed-size array reassignment must NOT warn W_PREFER_IN_PLACE.
    self.assertNotIn(WarningCode.W_PREFER_IN_PLACE, codes)
    # Module var MOD_UNMUTATED and guard var g_val warn; MOD_MUTATED, arena,
    # nums, boxed, first do not.
    unnec_msgs = [w[1] for w in warns if w[0] == WarningCode.W_UNNECESSARY_VAR]
    self.assertTrue(any("MOD_UNMUTATED" in m for m in unnec_msgs), unnec_msgs)
    self.assertTrue(any("g_val" in m for m in unnec_msgs), unnec_msgs)
    for ok_var in ("MOD_MUTATED", "'var arena'", "'var nums'", "'var boxed'"):
      self.assertFalse(any(ok_var in m for m in unnec_msgs), unnec_msgs)

  def test_additional_coverage_branches(self) -> None:
    src = """
    struct S { var v: int; }
    impl S {
      func __init__(v: int) { self.v = v; }
      func take_int(n: int) { let _ = n; }
    }
    func id_int(n: int): int { return n; }
    func rec_match_subj(x: int): int {
      return match rec_match_subj(x) {
        0 -> 0,
        ... -> 1,
      };
    }
    func rec_arg(x: int): int { return id_int(rec_arg(x)); }
    func rec_if_bind(x: int): int? {
      if let v ?= rec_if_bind(x) { return v; }
      return none;
    }
    func rec_if_cond(x: int): int {
      if rec_if_cond(x) > 0 { return 1; }
      return 0;
    }
    func cover_misc(_ignored: int, opt: S?, xs: [String]): String {
      if let _ ?= opt {
        print("ignored");
      }
      if let s ?= opt {
        s.take_int(s.v + 1);
      }
      var out = "";
      for _ in xs {
        out = "reset";
      }
      let _ = S(v = 1);
      return out;
    }
    """
    warns = _check_warnings(src)
    rec = [w for w in warns if w[0] == WarningCode.W_UNCONDITIONAL_RECURSION]
    self.assertEqual(len(rec), 4)
    self.assertNotIn(WarningCode.W_STRING_CONCAT_IN_LOOP, [w[0] for w in warns])
    self.assertNotIn(WarningCode.W_PREFER_OPTIONAL_CHAIN, [w[0] for w in warns])

  def test_extract_and_in_place_mutations_do_not_warn_unnecessary_var(
    self,
  ) -> None:
    src = """
    struct Holder { var item: int?; }

    func take_field(var holder: Holder): int? {
      return holder.item.extract();
    }

    func gen(): Coroutine<int> {
      yield 1;
    }

    func check_extract_and_collection_in_place(
      flag: bool,
      var opt_param: int?,
      var read_only_opt: int?
    ): int {
      var local_opt: int? = 10;
      let a = local_opt.extract() ?? 0;

      var slots: [int?] = [1, 2];
      let b = slots[0].extract() ?? 0;

      let c = opt_param.extract() ?? 0;

      var pos_rev = [3, 1, 2];
      let _ = pos_rev.reverse(true);

      var dyn_sort = [3, 1, 2];
      let _ = dyn_sort.sort(in_place = flag);

      var co = gen();
      let e = co.step() ?? 0;

      var holder = Holder { item = 7 };
      let d = take_field(holder) ?? 0;

      return a + b + c + d + e + (read_only_opt ?? 0) + pos_rev[0] + dyn_sort[0];
    }
    """
    warns = _check_warnings(src)
    unnec_msgs = [
      w[1] for w in warns if w[0] == WarningCode.W_UNNECESSARY_VAR
    ]
    self.assertTrue(
      any("read_only_opt" in m for m in unnec_msgs), unnec_msgs
    )
    for mutated_binding in (
      "'var holder'",
      "'var opt_param'",
      "'var local_opt'",
      "'var slots'",
      "'var pos_rev'",
      "'var dyn_sort'",
      "'var co'",
    ):
      self.assertFalse(
        any(mutated_binding in m for m in unnec_msgs),
        f"Unexpected W_UNNECESSARY_VAR for {mutated_binding}: {unnec_msgs}",
      )


if __name__ == "__main__":
  unittest.main()
