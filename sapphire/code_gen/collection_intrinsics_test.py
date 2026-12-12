"""Unit & execution tests for Phase 4 shared/Python codegen & collection intrinsics."""

import unittest

from sapphire.code_gen.python_transpiler import PythonTranspiler
from sapphire.code_gen.source_map import SourceMapBuilder
from sapphire.semantics.type_checker import TypeChecker
from testing.test_utils import parse_source


class TestPhase4CodegenAndCollectionIntrinsics(unittest.TestCase):
  """Verifies Python codegen fixes and collection intrinsic lowering."""

  def _run_py(self, source: str) -> dict:
    ast = parse_source(source)
    checker = TypeChecker(source_content=source)
    checker.check(ast)
    py_code = PythonTranspiler(
      semantic_context=checker.context
    ).transpile(ast)
    ns: dict = {}
    exec(compile(py_code, "<test>", "exec"), ns)
    ns["main"]()
    return ns

  def test_nested_optional_raii_destructor_runs_on_scope_exit(self):
    self._run_py("""
    var destroyed = 0;
    struct Res { var id: int; }
    impl Res { func __del__() { destroyed += 1; } }
    func main() {
      if true { var r: Res?? = Res { id = 1 }; }
      assert(destroyed == 1);
    }
    """)

  def test_nested_optional_wrapping_across_return_call_struct_array_assign(
    self,
  ):
    self._run_py("""
    struct Box { var v: int??; }
    func make(): int?? { return 42; }
    func take(x: int??): int {
      if let inner ?= x { return inner ?? -1; }
      return -2;
    }
    func main() {
      if let inner ?= make() { assert((inner ?? 0) == 42); }
      assert(take(7) == 7);
      let b = Box { v = 9 };
      if let inner ?= b.v { assert((inner ?? 0) == 9); }
      let arr: [int??] = [11];
      if let inner ?= arr[0] { assert((inner ?? 0) == 11); }
    }
    """)

  def test_multi_clause_guard_shadowed_binding_in_else(self):
    self._run_py("""
    func f(x: int, a: int?, b: int?): int {
      guard let x ?= a; let y ?= b else { return x; }
      return x + y;
    }
    func g(x: int, a: int?): int {
      guard let x ?= a; x > 10 else { return x; }
      return x;
    }
    func main() {
      assert(f(99, none, 2) == 99);
      assert(f(99, 3, none) == 99);
      assert(f(99, 3, 4) == 7);
      assert(g(99, 5) == 99);
      assert(g(99, 20) == 20);
    }
    """)

  def test_for_var_over_proto_clone_preserves_cow(self):
    self._run_py("""
    struct Item { var x: int; }
    proto Box { var items: [Item]; }
    func main() {
      var a = Arena();
      let b = Box { items = [Item { x = 1 }] } in a;
      var c = clone b;
      for var it in c.items { it.x = 42; }
      assert(b.items[0].x == 1);
      assert(c.items[0].x == 42);
    }
    """)

  def test_inner_block_shadowed_container_does_not_bypass_cow(self):
    self._run_py("""
    proto Holder { var arr: [int]; }
    func mutate_arr(var arr: [int]) {
      if true { var arr = [1, 2]; let _ = arr; }
      arr.push(99);
    }
    func main() {
      var a = Arena();
      let h = Holder { arr = [10] } in a;
      var c = clone h;
      mutate_arr(c.arr);
      assert(h.arr.size() == 1);
      assert(c.arr.size() == 2);
    }
    """)

  def test_coroutine_lambda_steps_properly(self):
    self._run_py("""
    func main() {
      let make = () -> Coroutine<int> { yield 10; yield 20; };
      var c = make();
      assert((c.step() ?? 0) == 10);
      assert((c.step() ?? 0) == 20);
    }
    """)

  def test_nested_optional_struct_value_copy_isolation(self):
    self._run_py("""
    struct Pt { var x: int; }
    func main() {
      var a: Pt?? = Pt { x = 1 };
      var b: Pt?? = copy a;
      if var inner ?= b { if var pt ?= inner { pt.x = 99; } }
      if let inner ?= a { if let pt ?= inner { assert(pt.x == 1); } }
    }
    """)

  def test_string_and_map_contains_left_to_right_eval_order(self):
    self._run_py("""
    var key = "a";
    func get_str(): String { key = "b"; return "b"; }
    var mkey = "a";
    func get_map(): [String: int] { mkey = "b"; return {"b": 1}; }
    func main() {
      assert(get_str().contains(key));
      assert(get_map().contains(mkey));
    }
    """)

  def test_ref_string_conversions_and_interpolation(self):
    self._run_py("""
    func main() {
      var s = Ref("42");
      assert((s.to_int() ?? 0) == 42);
      var f = Ref("3.5");
      assert((f.to_float() ?? 0.0) == 3.5);
      var b = Ref("true");
      assert((b.to_bool() ?? false) == true);
      var r = Ref(42);
      assert(f"{r}" == "42");
    }
    """)

  def test_source_map_filters_non_positive_gen_lines(self):
    builder = SourceMapBuilder("main.sp")
    builder.add_mapping(0, 0, "main.sp", 1, 0)
    builder.add_mapping(-1, 0, "main.sp", 1, 0)
    builder.add_mapping(2, 0, "main.sp", 3, 0)
    tbl = builder.to_lua_line_map_table()
    self.assertNotIn("[0]", tbl)
    self.assertNotIn("[-1]", tbl)
    self.assertIn("[2]", tbl)


if __name__ == "__main__":
  unittest.main()
