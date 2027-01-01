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


if __name__ == "__main__":
  unittest.main()
