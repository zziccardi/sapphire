"""Unit tests for the shared BaseTranspilerLoweringMixin analyses."""

import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.code_gen.base_transpiler_lowering import FieldCopyStrategy
from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.parser.ast import LambdaNode
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.type_checker import TypeChecker
from sapphire.semantics.types import StructType


def _parse_and_check(code: str):
  lexer = SapphireLexer(InputStream(code))
  parser = SapphireParser(CommonTokenStream(lexer))
  ast = ASTBuilder().visit(parser.program())
  checker = TypeChecker()
  checker.check(ast)
  assert not checker.errors, f"Unexpected semantic errors: {checker.errors}"
  return ast, checker


class TestBaseTranspilerLoweringMixin(unittest.TestCase):
  """Tests backend-agnostic unboxed var, copy classification, and hoisting."""

  def test_collect_unboxed_var_params_and_methods(self):
    code = """
    struct Box { var n: int = 0; }
    struct Host { var count: int = 0; }
    impl Host {
      var func bump(var b: Box) {
        b.n += 1;
        self.count += b.n;
      }
      var func rebind(var b: Box) {
        b = Box { n = 9 };
      }
    }

    func mutate_box(var b: Box) {
      b.n += 2;
    }

    func mutate_int(var x: int) {
      x += 1;
    }

    func main() {
      var b = Box {};
      var h = Host {};
      mutate_box(b);
      h.bump(b);
      h.rebind(b);
      var x = 0;
      mutate_int(x);
    }
    """
    ast, checker = _parse_and_check(code)
    transpiler = LuaTranspiler(semantic_context=checker.context)
    transpiler._collect_unboxed_var_params(ast)

    self.assertEqual(transpiler._local_unboxed_func_slots.get("mutate_box"), {0})
    self.assertNotIn("mutate_int", transpiler._local_unboxed_func_slots)

    host_t = checker.symbol_table.lookup_type("Host")
    self.assertIsInstance(host_t, StructType)
    assert isinstance(host_t, StructType)
    self.assertEqual(
      transpiler._compute_unboxed_slots_for_method(host_t.methods["bump"]), {0}
    )
    self.assertEqual(
      transpiler._compute_unboxed_slots_for_method(host_t.methods["rebind"]),
      set(),
    )

  def test_classify_struct_copy_field_all_strategies(self):
    code = """
    struct Inner { var v: int = 0; }
    struct Outer {
      var x: int = 0;
      var inner: Inner = Inner {};
      var opt_inner: Inner? = none;
      var nums: [int] = [];
      var scores: [String: int] = {};
      var nested: [Inner] = [];
    }
    """
    ast, checker = _parse_and_check(code)
    transpiler = LuaTranspiler(semantic_context=checker.context)
    transpiler._collect_struct_metadata(ast)
    transpiler._collect_copyable_structs(ast)

    self.assertIn("Inner", transpiler._copyable_structs)
    self.assertIn("Outer", transpiler._copyable_structs)

    outer_t = checker.symbol_table.lookup_type("Outer")
    assert isinstance(outer_t, StructType)

    s, st, opt = transpiler._classify_struct_copy_field(
      outer_t.fields["x"].field_type
    )
    self.assertEqual((s, st, opt), (FieldCopyStrategy.DIRECT, None, False))

    s, st, opt = transpiler._classify_struct_copy_field(
      outer_t.fields["inner"].field_type
    )
    self.assertEqual(s, FieldCopyStrategy.NESTED_STRUCT_COPY)
    self.assertIsNotNone(st)
    self.assertFalse(opt)

    s, st, opt = transpiler._classify_struct_copy_field(
      outer_t.fields["opt_inner"].field_type
    )
    self.assertEqual(s, FieldCopyStrategy.NESTED_STRUCT_COPY)
    self.assertIsNotNone(st)
    self.assertTrue(opt)

    s, st, opt = transpiler._classify_struct_copy_field(
      outer_t.fields["nums"].field_type
    )
    self.assertEqual((s, st, opt), (FieldCopyStrategy.FLAT_ARRAY, None, False))

    s, st, opt = transpiler._classify_struct_copy_field(
      outer_t.fields["scores"].field_type
    )
    self.assertEqual((s, st, opt), (FieldCopyStrategy.FLAT_MAP, None, False))

    s, st, opt = transpiler._classify_struct_copy_field(
      outer_t.fields["nested"].field_type
    )
    self.assertEqual((s, st, opt), (FieldCopyStrategy.DEEP_COPY, None, False))

  def test_can_hoist_lambda(self):
    code = """
    let GLOBAL_K: int = 5;
    func f(): int {
      let local_k: int = 3;
      let a = (x: int) -> x + GLOBAL_K;
      let b = (x: int) -> x + local_k;
      return a(1) + b(2);
    }
    """
    _ast, checker = _parse_and_check(code)
    transpiler = LuaTranspiler(semantic_context=checker.context)
    transpiler._in_function_depth = 1

    lambdas = list(checker.context.closure_captures.keys())
    self.assertEqual(len(lambdas), 2)
    hoistable = [
      transpiler._can_hoist_lambda(lam, is_coro=False)
      for lam in lambdas
      if isinstance(lam, LambdaNode)
    ]
    self.assertEqual(hoistable, [True, False])


if __name__ == "__main__":
  unittest.main()
