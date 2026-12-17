"""Behavioral semantic tests for match closures, arena deps, generics,
imports, testing assertions, and global reentrancy.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sapphire.common.errors import SemanticError
from sapphire.semantics.type_checker import TypeChecker
from testing.test_utils import check_source, parse_source


def _collect_semantic_errors(
  source: str,
  *,
  source_file_path: str | None = None,
  source_overrides: dict[str, str] | None = None,
) -> list[str]:
  """Parses and type-checks *source*, returning collected semantic errors."""
  ast = parse_source(source, file_path=source_file_path)
  checker = TypeChecker(
    source_file_path=source_file_path,
    source_content=source,
    source_overrides=source_overrides,
  )
  try:
    checker.check(ast)
  except SemanticError:
    return list(checker.errors)
  return list(checker.errors)


class TestMatchClosureAndArenaDeps(unittest.TestCase):
  """Exercises borrow/closure tracking and arena dep propagation in match."""

  def test_match_block_arms_yielding_closures_track_mut_captures(self):
    """Closures yielded through match block control flow keep outer borrows."""
    code = """
func call_with_arr(cb: () -> int, var arr: [int]): int {
  arr.push(99);
  return cb();
}

func run(sel: int, flag: bool, opt: int?): int {
  var items: [int] = [1];
  let fn = match sel {
    1 -> {
      var cb = () -> int {
        items.push(2);
        return items.size();
      };
      if flag {
        cb = () -> int {
          items.push(3);
          return items.size();
        };
      } else {
        let unused = 0;
      }
      yield cb;
    },
    2 -> {
      guard let v ?= opt else {
        return 0;
      }
      var i = 0;
      while i < 1 {
        i += 1;
      }
      for k in [1, 2] {
        let tmp = k + v;
      }
      let nested = match flag {
        true -> () -> int { items.push(4); return items.size(); },
        false -> () -> int { return 0; },
      };
      yield nested;
    },
    ... -> () -> int { return 0; },
  };
  return call_with_arr(fn, items);
}
"""
    errors = _collect_semantic_errors(code)
    self.assertTrue(
      any("items" in e and ("alias" in e.lower() or "borrow" in e.lower() or "captur" in e.lower()) for e in errors),
      f"Expected closure-capture aliasing error, got: {errors}",
    )

  def test_match_block_arms_propagate_arm_local_arena_escapes(self):
    """Arm-local arena protos escaping via arrays/maps/clones/lambdas error."""
    code = """
proto Item {
  var id: int;
}

struct Bag {
  var item: Item;
}

func make_escaping(sel: int, flag: bool, opt: int?): [Item] {
  var outer_arena = Arena();
  let outer_item = Item { id = 1 } in outer_arena;
  return match sel {
    1 -> {
      var local_a = Arena();
      let p = Item { id = 2 } in local_a;
      let c = clone p { self.id = 3; } in local_a;
      var arr: [Item] = [c];
      if let v ?= opt {
        let more = Item { id = v } in local_a;
        arr.push(more);
      }
      yield arr;
    },
    2 -> {
      var local_b = Arena();
      guard let v ?= opt else {
        return [outer_item];
      }
      var i = 0;
      while i < 1 {
        i += 1;
      }
      let m: [String: Item] = {"k": Item { id = v } in local_b};
      for k, val in m {
        let picked = flag ? val : outer_item;
        yield [picked];
      }
      yield [outer_item];
    },
    ... -> {
      var local_c = Arena();
      let bag = Bag { item = Item { id = 9 } in local_c };
      let maybe_p: Item? = bag.item;
      let chosen = maybe_p ?? outer_item;
      let copied = copy chosen;
      yield [copied];
    },
  };
}
"""
    errors = _collect_semantic_errors(code)
    self.assertTrue(
      any("arena" in e.lower() or "escape" in e.lower() for e in errors),
      f"Expected arena escape error from match block arms, got: {errors}",
    )

  def test_match_block_arm_lambda_and_self_owned_arena_move(self):
    """Self-owned arena struct moved out of a match arm is safe; local capture errors."""
    safe_code = """
proto Node {
  var val: int;
}

struct World {
  var arena: Arena;
  var root: Node?;
}

func build_world(flag: bool): World {
  return match flag {
    true -> {
      var w = World { arena = Arena(), root = none };
      w.root = Node { val = 2 } in w.arena;
      yield move w;
    },
    false -> {
      var w = World { arena = Arena(), root = none };
      yield move w;
    },
  };
}
"""
    self.assertEqual(check_source(safe_code).errors, [])

    bad_lambda_code = """
proto Node {
  var val: int;
}

func leak_closure(sel: int): () -> int {
  return match sel {
    1 -> {
      var local_a = Arena();
      let n = Node { val = 5 } in local_a;
      let nested = match sel {
        1 -> () -> int { return n.val; },
        ... -> () -> int { return 0; },
      };
      yield nested;
    },
    ... -> () -> int { return 0; },
  };
}
"""
    errors = _collect_semantic_errors(bad_lambda_code)
    self.assertTrue(
      any("arena" in e.lower() or "escape" in e.lower() for e in errors),
      f"Expected arena escape error for lambda in match arm, got: {errors}",
    )


class TestGenericTypeResolverAndConstArrays(unittest.TestCase):
  """Exercises _substitute_type_params, _trait_arg_cache_key, and array consts."""

  def test_generic_substitution_across_smart_refs_coroutines_and_traits(self):
    """Generic structs/traits over Ref, SharedRef, WeakRef, Coroutine, nested."""
    code = """
trait Mapper<T> {
  func peek(x: T): int;
}

struct Inner<T> {
  var value: T;
}

struct Wrapper<T> {
  var inner: Inner<T>;
  var opt_arr: [T]?;
  var lookup: [String: T];
}

impl Wrapper<T> {
  func make_co(item: T): Coroutine<T> {
    yield item;
  }

  func take_refs(r: Ref<T>, s: SharedRef<T>, w: WeakRef<T>): int {
    return 1;
  }
}

struct HandleRef<T> {
  var tag: int;
}

struct HandleShared<T> {
  var tag: int;
}

struct HandleWeak<T> {
  var tag: int;
}

struct HandleCo<T> {
  var tag: int;
}

impl Mapper<Ref<T>> for HandleRef<T> {
  func peek(x: Ref<T>): int {
    return self.tag;
  }
}

impl Mapper<SharedRef<T>> for HandleShared<T> {
  func peek(x: SharedRef<T>): int {
    return self.tag + 1;
  }
}

impl Mapper<WeakRef<T>> for HandleWeak<T> {
  func peek(x: WeakRef<T>): int {
    return self.tag + 2;
  }
}

impl Mapper<Coroutine<T>> for HandleCo<T> {
  func peek(x: Coroutine<T>): int {
    return self.tag + 3;
  }
}

func use_all(): int {
  let w = Wrapper<int> {
    inner = Inner<int> { value = 7 },
    opt_arr = [1, 2],
    lookup = {"a": 3},
  };
  var co = w.make_co(4);
  let v = co.step() ?? 0;
  let r = Ref(5);
  let s = SharedRef(6);
  let wk = s.downgrade();
  let hr = HandleRef<int> { tag = 10 };
  let hs = HandleShared<int> { tag = 10 };
  let hw = HandleWeak<int> { tag = 10 };
  let hc = HandleCo<int> { tag = 10 };
  let m1 = hr.peek(move r);
  let m2 = hs.peek(s.share());
  let m3 = hw.peek(wk);
  let m4 = hc.peek(move co);
  let r2 = Ref(8);
  let n = w.take_refs(move r2, s.share(), s.downgrade());
  return w.inner.value + v + m1 + m2 + m3 + m4 + n;
}
"""
    self.assertEqual(check_source(code).errors, [])

  def test_fixed_array_const_size_error_diagnostics(self):
    """Exercises invalid module-qualified, mutable, non-const, and negative sizes."""
    code = """
var MUT_LEN: int = 4;
let NEG_LEN: int = -2;
let STR_LEN: String = "abc";

func bad_sizes() {
  var a: [int; missing_mod.N] = [];
  var b: [int; MISSING_CONST] = [];
  var c: [int; MUT_LEN] = [];
  var d: [int; NEG_LEN] = [];
  var e: [int; STR_LEN] = [];
}
"""
    errors = _collect_semantic_errors(code)
    joined = "\n".join(errors)
    self.assertIn("missing_mod.N", joined)
    self.assertIn("MISSING_CONST", joined)
    self.assertIn("MUT_LEN", joined)
    self.assertIn("cannot be negative", joined)
    self.assertIn("STR_LEN", joined)


class TestImportLoaderEdgeCases(unittest.TestCase):
  """Exercises multi-file export extraction, error caching, and overrides."""

  def test_exports_traits_enums_reexports_duplicates_and_invalid_exports(self):
    """Checks trait/enum exports, re-exports, duplicate specs, and module export."""
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      (root / "leaf.sp").write_text(
        """
export { Color, Greet, Box, VAL, VAL }

enum Color {
  Red = 1,
  Blue = 2,
}

trait Greet {
  func hi(): int;
}

struct Box {
  var n: int;
}

let VAL: int = 42;
""",
        encoding="utf-8",
      )
      (root / "mid.sp").write_text(
        """
import leaf;
export { leaf.Color, leaf.Greet, leaf.Box, leaf }
""",
        encoding="utf-8",
      )
      main_path = root / "main.sp"
      main_src = """
import mid;
import leaf;

struct Greeter {
  var x: int;
}

impl mid.Greet for Greeter {
  func hi(): int {
    return self.x;
  }
}

func run(): int {
  let c = mid.Color.Red;
  let b = mid.Box { n = leaf.VAL };
  let g = Greeter { x = 1 };
  return (c as int) + b.n + g.hi();
}
"""
      main_path.write_text(main_src, encoding="utf-8")
      errors = _collect_semantic_errors(main_src, source_file_path=str(main_path))
      # Exporting module alias `leaf` from `mid.sp` should be rejected cleanly.
      self.assertTrue(
        any("module" in e.lower() or "leaf" in e for e in errors),
        f"Expected error exporting module alias, got: {errors}",
      )

  def test_cached_syntax_error_and_source_override_invalidation(self):
    """Importing a broken module twice hits same-session cache; override fixes it."""
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      bad_path = root / "broken.sp"
      bad_path.write_text("export { ok }\nfunc ok(: int { }\n", encoding="utf-8")
      helper_path = root / "helper.sp"
      helper_path.write_text(
        "import broken;\nexport { h }\nfunc h(): int { return 1; }\n",
        encoding="utf-8",
      )
      main_path = root / "main.sp"
      main_src = """
import broken;
import helper;

func main(): int {
  return helper.h();
}
"""
      main_path.write_text(main_src, encoding="utf-8")
      errs_broken = _collect_semantic_errors(
        main_src, source_file_path=str(main_path)
      )
      self.assertTrue(
        any("Syntax Error" in e or "E_SYNTAX" in e for e in errs_broken),
        f"Expected syntax error propagation, got: {errs_broken}",
      )

      # Providing an in-memory LSP override must bypass disk error cleanly.
      fixed_broken = "export { ok }\nfunc ok(): int { return 5; }\n"
      errs_fixed = _collect_semantic_errors(
        main_src,
        source_file_path=str(main_path),
        source_overrides={str(bad_path.resolve()): fixed_broken},
      )
      self.assertEqual(errs_fixed, [])

  def test_missing_const_export_in_fixed_array_length(self):
    """Qualified `[int; mod.MISSING]` reports missing exported constant."""
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      (root / "consts.sp").write_text(
        "export { GOOD }\nlet GOOD: int = 3;\n",
        encoding="utf-8",
      )
      main_path = root / "main.sp"
      main_src = """
import consts;

func f() {
  var ok: [int; consts.GOOD] = [1, 2, 3];
  var bad: [int; consts.MISSING] = [];
}
"""
      main_path.write_text(main_src, encoding="utf-8")
      errors = _collect_semantic_errors(main_src, source_file_path=str(main_path))
      self.assertTrue(
        any("does not export constant 'MISSING'" in e for e in errors),
        f"Expected missing constant error, got: {errors}",
      )


class TestTestingAssertionsAndReentrancy(unittest.TestCase):
  """Exercises testing_assertions.py error paths and reentrancy_checker.py."""

  def test_std_testing_assertion_error_diagnostics(self):
    """Covers arity, missing required args, type errors, void/type args."""
    code = """
import std.testing;

struct S {
  var x: int;
}

func noop() {}

func bad_assertions(opt: int?) {
  testing.assert_none(opt, "m", "extra");
  testing.assert_none(msg = "only msg");
  testing.assert_none(42);
  testing.assert_true(true, "m", "extra");
  testing.assert_true(msg = "only msg");
  testing.assert_true(123);
  testing.fail("a", "b");
  testing.assert_eq(S, 1);
  testing.assert_eq(noop(), 1);
  testing.assert_none(opt, bogus = "x");
}
"""
    errors = _collect_semantic_errors(code)
    joined = "\n".join(errors)
    self.assertIn("takes at most 2 arguments", joined)
    self.assertIn("Missing required argument 'opt' for 'assert_none'", joined)
    self.assertIn("expects an optional argument", joined)
    self.assertIn("Missing required argument 'cond' for 'assert_true'", joined)
    self.assertIn("expects 'bool'", joined)
    self.assertIn("'fail' takes at most 1 argument", joined)
    self.assertIn("Cannot pass type", joined)
    self.assertIn("Cannot pass 'void'", joined)
    self.assertIn("bogus", joined)

  def test_global_receiver_reentrancy_hazards(self):
    """Exercises mutating/non-mutating method reentrancy on mutable globals."""
    code = """
struct Counter {
  var n: int;
}

var G_COUNTER: Counter = Counter { n = 0 };
var G_OPT: Counter? = Counter { n = 1 };
var G_ARR: [int] = [1, 2];

impl Counter {
  var func bump_and_read(): int {
    self.n += G_COUNTER.n;
    return self.n;
  }

  func read_and_mutate(): int {
    G_COUNTER.n += 1;
    return self.n;
  }

  var func opt_touch(): int {
    let x = G_OPT?.n ?? 0;
    self.n += x;
    return self.n;
  }
}

func trigger(): int {
  let a = G_COUNTER.bump_and_read();
  let b = G_COUNTER.read_and_mutate();
  let c = G_OPT?.opt_touch() ?? 0;
  let d = G_ARR.map((x: int) -> int {
    G_ARR.push(x);
    return x;
  }).size();
  return a + b + c + d;
}
"""
    errors = _collect_semantic_errors(code)
    self.assertTrue(
      any("reentrant global aliasing hazard" in e for e in errors),
      f"Expected reentrant global aliasing errors, got: {errors}",
    )
    self.assertGreaterEqual(
      sum("reentrant global aliasing hazard" in e for e in errors),
      3,
      f"Expected multiple reentrancy errors, got: {errors}",
    )


class TestConstEvalGenericTraitsAndArenaTypes(unittest.TestCase):
  """Exercises const_eval, generic trait cache keys, and @arena_safe types."""

  def test_generic_trait_compound_type_args_and_partial_substitution(self):
    """Covers _contains_generic_type_param, _trait_arg_cache_key, _substitute."""
    code = """
trait Tag<T> {
  func tag_id(): int;
}

trait Sink<T> {
  func accept(v: T): int;
}

struct Box<T> {
  var item: T;
}

struct Outer<T> {
  var boxed: Box<T>;
  var opt_v: T?;
  var arr_v: [T];
  var map_v: [String: T];
  var fn_v: (T) -> int;
  var ref_v: Ref<T>?;
  var sref_v: SharedRef<T>?;
  var wref_v: WeakRef<T>?;
  var co_v: Coroutine<T>?;
}

impl Outer<T> {
  func pair(x: T): T, int {
    return x, 1;
  }
}

struct OptSink<T> { var k: int; }
struct ArrSink<T> { var k: int; }
struct MapSink<T> { var k: int; }
struct FnSink<T> { var k: int; }

impl Sink<T?> for OptSink<T> {
  func accept(v: T?): int { return self.k; }
}

impl Sink<[T]> for ArrSink<T> {
  func accept(v: [T]): int { return self.k; }
}

impl Sink<[String: T]> for MapSink<T> {
  func accept(v: [String: T]): int { return self.k; }
}

impl Sink<(T) -> int> for FnSink<T> {
  func accept(v: (T) -> int): int { return self.k; }
}

func use_compound(): int {
  let o = Outer<int> {
    boxed = Box<int> { item = 1 },
    opt_v = 2,
    arr_v = [3],
    map_v = {"a": 4},
    fn_v = (x: int) -> x + 1,
    ref_v = none,
    sref_v = none,
    wref_v = none,
    co_v = none,
  };
  let p1, p2 = o.pair(5);
  let s1 = OptSink<int> { k = 1 };
  let s2 = ArrSink<int> { k = 2 };
  let s3 = MapSink<int> { k = 3 };
  let s4 = FnSink<int> { k = 4 };
  let a = s1.accept(1);
  let b = s2.accept([2]);
  let c = s3.accept({"x": 3});
  let d = s4.accept((x: int) -> x);
  return o.boxed.item + p1 + p2 + a + b + c + d;
}
"""
    self.assertEqual(check_source(code).errors, [])

  def test_const_eval_numeric_expressions_and_errors(self):
    """Covers eval_const_int/number arithmetic, casts, unary ops, and errors."""
    code = """
let A, B = 2, 3;
let SUM: int = +A + -(-B) * 2;
let DIV_I: int = (10 / 3) + (10 % 3);
let FLT_A: float = (3 as float) + (7.5 % 2.0);
let CAST_I: int = 4.9 as int;
let INF_POS: float = 1.0 / 0.0;
let INF_NEG: float = -1.0 / 0.0;
let NAN_VAL: float = 0.0 / 0.0;

struct Cfg {
  static let LIMIT: int = 4;
  var dynamic_v: int;
}

let FROM_STATIC: int = Cfg.LIMIT;
var BAD_MUT: int = 1;
let BAD_USE: int = BAD_MUT;
let BAD_FIELD: int = Cfg.dynamic_v;

func ok_arr(): int {
  var fixed: [int; SUM] = [1, 2, 3, 4, 5, 6, 7, 8];
  return fixed[0] + DIV_I + CAST_I + FROM_STATIC + (FLT_A as int);
}
"""
    errors = _collect_semantic_errors(code)
    joined = "\n".join(errors)
    self.assertIn("BAD_MUT", joined)
    self.assertIn("Cfg.dynamic_v", joined)

  def test_arena_safe_trait_and_compound_arena_transfer_checks(self):
    """Exercises @arena_safe reachability across functions, coroutines, maps."""
    code = """
@arena_safe
trait SafeBox {
  func id(): int;
}

proto SafeProto {
  var tag: int;
}

impl SafeBox for SafeProto {
  func id(): int {
    return self.tag;
  }
}

struct SafeWrap {
  var item: SafeBox;
}

func make_safe(flag: bool): [String: SafeBox] {
  var local_a = Arena();
  let sp = SafeProto { tag = 7 } in local_a;
  let m: [String: SafeBox] = {"k": sp};
  return m;
}

func make_safe_coro(): Coroutine<SafeBox> {
  var local_a = Arena();
  let sp = SafeProto { tag = 9 } in local_a;
  yield sp;
}
"""
    errors = _collect_semantic_errors(code)
    self.assertTrue(
      any("arena" in e.lower() or "escape" in e.lower() for e in errors),
      f"Expected arena escape errors for @arena_safe trait, got: {errors}",
    )


if __name__ == "__main__":
  unittest.main()
