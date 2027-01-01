"""Unit and Lua execution tests for Lua 5.1 / LuaJIT lowering optimizations."""

from __future__ import annotations

import shutil
import subprocess
import unittest

from sapphire.code_gen.lua_lowering_helpers import (
  classify_smart_ref_unwrap,
  smart_ref_unwrap_prefix,
)
from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.python_transpiler import PythonTranspiler
from sapphire.semantics.symbol_table import (
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StructType,
  TraitType,
)
from testing.test_utils import parse_and_check


def _lua_bin() -> str | None:
  return shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")


class TestLuaLoweringOptimizations(unittest.TestCase):
  """Verifies Lua lowering helpers, emitted fast paths, and runtime parity."""

  def _transpile_lua(self, source: str) -> str:
    ast, checker = parse_and_check(source)
    return LuaTranspiler(semantic_context=checker.context).transpile(ast)

  def _run_both(self, source: str) -> tuple[str, str, str]:
    ast, checker = parse_and_check(source)
    py_code = PythonTranspiler(semantic_context=checker.context).transpile(ast)
    lua_code = LuaTranspiler(semantic_context=checker.context).transpile(ast)
    py_proc = subprocess.run(
      ["python3", "-c", py_code], capture_output=True, text=True, check=True
    )
    lua = _lua_bin()
    if lua is None:
      self.skipTest("No lua5.1/luajit/lua runtime available")
    lua_proc = subprocess.run(
      [lua, "-e", lua_code], capture_output=True, text=True, check=True
    )
    self.assertEqual(py_proc.stdout, lua_proc.stdout)
    return py_proc.stdout, lua_proc.stdout, lua_code

  def test_classify_smart_ref_unwrap_unit(self) -> None:
    plain_struct = StructType("Vec2")
    proto_struct = StructType("ProtoObj", is_prototype=True)
    arena_trait = TraitType("ArenaTrait", is_arena_safe=True)
    plain_trait = TraitType("PlainTrait", is_arena_safe=False)

    self.assertIsNone(classify_smart_ref_unwrap(PrimitiveType("int")))
    self.assertEqual(
      classify_smart_ref_unwrap(SharedRefType(plain_struct)), "shared_ref"
    )
    self.assertEqual(
      classify_smart_ref_unwrap(OptionalType(SharedRefType(plain_struct))),
      "shared_ref",
    )
    self.assertEqual(classify_smart_ref_unwrap(RefType(plain_struct)), "ref")
    self.assertEqual(
      classify_smart_ref_unwrap(RefType(plain_trait)), "ref"
    )
    self.assertEqual(
      classify_smart_ref_unwrap(RefType(SharedRefType(plain_struct))),
      "generic",
    )
    self.assertEqual(
      classify_smart_ref_unwrap(SharedRefType(OptionalType(RefType(plain_struct)))),
      "generic",
    )
    self.assertEqual(
      classify_smart_ref_unwrap(RefType(proto_struct)), "generic"
    )
    self.assertEqual(
      classify_smart_ref_unwrap(RefType(arena_trait)), "generic"
    )
    self.assertEqual(
      smart_ref_unwrap_prefix("shared_ref"), "_SP_RT._unwrap_shared_ref("
    )
    self.assertEqual(smart_ref_unwrap_prefix("ref"), "_SP_RT._unwrap_ref(")
    self.assertEqual(
      smart_ref_unwrap_prefix("generic"), "_SP_RT._unwrap_read("
    )

  def test_smart_ref_direct_method_and_field_fast_paths(self) -> None:
    source = """
struct Counter {
  var value: int;
  var step: int;
}

impl Counter {
  func scaled(mult: int, bias: int = 0): int {
    return self.value * mult + bias;
  }

  var func bump(delta: int) {
    self.value += delta;
  }
}

func main() {
  let shared = SharedRef(Counter { value = 7, step = 3 });
  var unique = Ref(Counter { value = 10, step = 2 });
  let opt_shared: SharedRef<Counter>? = shared.share();
  let opt_none: SharedRef<Counter>? = none;

  unique.bump(5);
  unique.step = 4;
  let a = shared.value + shared.step;
  let b = shared.scaled(2, bias = 1);
  let c = opt_shared?.scaled(bias = 3, mult = 2) ?? 0;
  let d = opt_shared?.value ?? 0;
  let e = opt_none?.value ?? -1;
  let f = unique.value + unique.step;
  print(f"{a},{b},{c},{d},{e},{f}");
}
"""
    out, _, lua_code = self._run_both(source)
    self.assertEqual(out.strip(), "10,15,17,7,-1,19")
    self.assertIn("_unwrap_shared_ref", lua_code)
    self.assertIn("_unwrap_ref", lua_code)
    # Reordered optional call `opt_shared?.scaled(bias = 3, mult = 2)` must lift
    # without an inline `(function() ... end)()` IIFE closure.
    user_body = lua_code.split("function main()", 1)[1]
    self.assertNotIn("(function(", user_body)

  def test_nested_smart_ref_falls_back_to_unwrap_read(self) -> None:
    source = """
struct Boxed {
  var x: int;
}

impl Boxed {
  func get_x(): int {
    return self.x;
  }
}

func main() {
  let inner = SharedRef(Boxed { x = 42 });
  let outer = Ref(inner.share());
  print(f"{outer.get_x()},{outer.x}");
}
"""
    out, _, lua_code = self._run_both(source)
    self.assertEqual(out.strip(), "42,42")
    user_body = lua_code.split("function main()", 1)[1]
    self.assertTrue(
      "_unwrap_read" in user_body or "_sp_unw_r" in user_body, user_body
    )

  def test_plain_local_for_var_and_get_or_insert_elide_proxies(self) -> None:
    source = """
func main() {
  var nums = [1, 2, 3, 4];
  for var n in nums {
    n += 10;
  }
  var grid: [int: [int: int]] = {};
  for y in range(3) {
    var row = grid.get_or_insert(y, {});
    row[y] = nums[y];
  }
  var total = 0;
  for _, row in grid {
    for _, v in row {
      total += v;
    }
  }
  print(f"{total}");
}
"""
    out, _, lua_code = self._run_both(source)
    self.assertEqual(out.strip(), "36")
    user_body = lua_code.split("function main()", 1)[1]
    self.assertIn("local _for_arr_1 = nums", user_body)
    self.assertIn("local _goi_m_1 = grid", user_body)
    self.assertNotIn("_wrap_opt", user_body)
    self.assertNotIn("_unwrap_opt", user_body)
    self.assertNotIn("_unwrap_cow", user_body)

  def test_proto_cow_and_optional_map_preserve_runtime_wrappers(self) -> None:
    source = """
proto Bag {
  var items: [int];
  var counts: [String: int];
}

func sum_param(xs: [int]): int {
  var acc = 0;
  for x in xs {
    acc += x;
  }
  return acc;
}

func main() {
  var arena = Arena();
  let base = Bag { items = [1, 2, 3], counts = {"a": 1} } in arena;
  var cloned = clone base {};
  for var x in cloned.items {
    x += 10;
  }
  let _ = cloned.counts.get_or_insert("b", 5);
  var opt_map: [String: int?] = {};
  let first = opt_map.get_or_insert("k", none);
  let second = opt_map.get_or_insert("k", 99);
  print(
    f"{sum_param(base.items)},{sum_param(cloned.items)},"
    + f"{base.counts.contains("b")},{cloned.counts["b"]},"
    + f"{first == none},{second == none}"
  );
}
"""
    out, _, lua_code = self._run_both(source)
    self.assertEqual(out.strip(), "6,36,false,5,true,true")
    self.assertIn("_unwrap_write", lua_code.split("function main()", 1)[1])
    self.assertIn("_wrap_opt", lua_code.split("function main()", 1)[1])

  def test_proto_static_dispatch_and_ro_chained_reads(self) -> None:
    source = """
struct Stats {
  var hp: int;
  var atk: int;
}

proto BaseUnit {
  var name: String;
  var stats: Stats;
}

impl BaseUnit {
  func power(bonus: int = 0): int {
    return self.stats.atk + bonus;
  }

  var func damage(amount: int) {
    self.stats.hp -= amount;
  }
}

proto EliteUnit: BaseUnit {
  var tier: int;
}

func main() {
  var arena = Arena();
  var base = BaseUnit {
    name = "Goblin",
    stats = Stats { hp = 20, atk = 5 },
  } in arena;
  var cloned = clone base {};
  var elite = EliteUnit {
    name = "Boss",
    stats = Stats { hp = 50, atk = 12 },
    tier = 2,
  } in arena;

  // Read-only chained reads should use `_proto_get_ro` without CoW proxies.
  let before = cloned.stats.hp + cloned.power(3) + elite.power();
  // Mutating through method and direct assignment must still trigger CoW.
  cloned.damage(7);
  cloned.stats.atk = 9;
  let after = base.stats.hp + cloned.stats.hp + base.stats.atk + cloned.stats.atk;
  // Bound `let` nested struct still observes CoW semantics safely.
  let base_stats = base.stats;
  print(f"{before},{after},{base_stats.hp}");
}
"""
    out, _, lua_code = self._run_both(source)
    self.assertEqual(out.strip(), "40,47,20")
    user_body = lua_code.split("function main()", 1)[1]
    self.assertIn("BaseUnit.power(cloned, 3)", user_body)
    self.assertIn("BaseUnit.damage(cloned, 7)", user_body)
    self.assertIn("EliteUnit.power(elite)", user_body)
    self.assertTrue(
      "_proto_get_ro" in user_body or "_sp_pget_ro" in user_body, user_body
    )

  def test_coroutine_hoisting_and_multi_reset_with_optional_args(self) -> None:
    source = """
struct Seed {
  var base: int;
}

func emit_seq(a: int, mid: int?, b: int): Coroutine<int?> {
  yield a;
  yield mid;
  yield b;
}

func emit_shared(s: SharedRef<Seed>): Coroutine<int> {
  yield s.base;
  yield s.base + 1;
}

func main() {
  var seq = emit_seq(10, none, 30);
  let r1 = seq.step() ?? -1;
  let r2 = seq.step();
  let r3 = seq.step() ?? -1;
  let r4 = seq.step();
  seq.reset();
  let r5 = seq.step() ?? -1;
  let r6 = seq.step();
  let r7 = seq.step() ?? -1;

  let seed = SharedRef(Seed { base = 5 });
  var co = emit_shared(seed.share());
  let s1 = co.step() ?? 0;
  co.reset();
  let s2 = co.step() ?? 0;
  let s3 = co.step() ?? 0;
  print(
    f"{r1},{r2 == none},{r3},{r4 == none},"
    + f"{r5},{r6 == none},{r7},{s1},{s2},{s3}"
  );
}
"""
    out, _, lua_code = self._run_both(source)
    self.assertEqual(out.strip(), "10,false,30,true,10,false,30,5,5,6")
    self.assertIn("_sp_coro_1 = function(a, mid, b)", lua_code)
    self.assertIn("return _SP_RT._Coroutine.create(_sp_coro_1, a, mid, b)", lua_code)
    self.assertIn("_sp_coro_2 = function(s)", lua_code)

  def test_init_elides_overwritten_default_table_allocations(self) -> None:
    source = """
struct Bucket {
  var items: [int] = [];
  var counts: [String: int] = {};
  var keep_default: [int] = [7];
  var read_before_write: int = 10;
  var bonus: int = 0;
}

impl Bucket {
  func __init__(seed: int) {
    assert(seed >= 0);
    let base = self.read_before_write;
    self.items = [seed, base];
    self.counts = {"seed": seed};
    self.read_before_write = base + seed;
    self.bonus += 5;
  }
}

func main() {
  let b = Bucket(3);
  print(
    f"{b.items[0]},{b.items[1]},{b.counts["seed"]},"
    + f"{b.keep_default[0]},{b.read_before_write},{b.bonus}"
  );
}
"""
    out, _, lua_code = self._run_both(source)
    self.assertEqual(out.strip(), "3,10,3,7,13,5")
    new_fn = lua_code.split("function Bucket._new(", 1)[1].split("end\n", 1)[0]
    self.assertNotIn("items = {}", new_fn)
    self.assertNotIn("counts = {}", new_fn)
    self.assertIn("keep_default = {7}", new_fn)
    self.assertIn("read_before_write = 10", new_fn)
    self.assertIn("bonus = 0", new_fn)

  def test_hoist_immutable_const_literals_and_block_escaping_ones(self) -> None:
    source = """
struct Offset {
  var dx: int;
  var dy: int;
}

func make_returned(): [int] {
  let fresh = [1, 2, 3];
  return fresh;
}

func sum_neighbors(cx: int, cy: int): int {
  let dirs = [
    Offset { dx = 0, dy = -1 },
    Offset { dx = 0, dy = 1 },
    Offset { dx = -1, dy = 0 },
    Offset { dx = 1, dy = 0 },
  ];
  var acc = 0;
  for d in dirs {
    acc += (cx + d.dx) + (cy + d.dy);
  }
  for sign in [1, -1] {
    acc += sign;
  }
  return acc;
}

func main() {
  var first = make_returned();
  first.push(99);
  let second = make_returned();
  let total = sum_neighbors(5, 7);
  print(f"{first.size()},{second.size()},{total}");
}
"""
    out, _, lua_code = self._run_both(source)
    self.assertEqual(out.strip(), "4,3,48")
    self.assertIn("_sp_const_1 =", lua_code)
    self.assertIn("_sp_const_2 =", lua_code)
    # `make_returned` returns `fresh` so it must stay allocated per call.
    ret_fn = lua_code.split("function make_returned()", 1)[1].split("end\n", 1)[0]
    self.assertIn("local fresh = {1, 2, 3}", ret_fn)


if __name__ == "__main__":
  unittest.main()
