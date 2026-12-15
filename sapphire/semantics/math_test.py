"""Unit tests for the std.math standard library module in Sapphire."""

import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.python_transpiler import PythonTranspiler
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.type_checker import TypeChecker


class TestMathModule(unittest.TestCase):
  """Suite verifying type checking, code generation, and execution parity for std.math."""

  def _parse_and_check(self, code: str):
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    lexer.removeErrorListeners()
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    parser.removeErrorListeners()
    tree = parser.program()
    if parser.getNumberOfSyntaxErrors() > 0:
      raise SyntaxError(f"Syntax error while parsing code:\n{code}")
    builder = ASTBuilder()
    ast = builder.visit(tree)
    checker = TypeChecker()
    checker.check(ast)
    return ast

  def test_math_imports_and_type_checking(self):
    code = """
    import std.math as math;

    func main() {
      let a = math.abs(-10);
      let b = math.abs(-5.5);
      let c = math.sqrt(25.0);
      let d = math.min(3, 7);
      let e = math.max(3.5, 7.2);
      let f = math.safe_div(10, 2);
      let g = math.safe_div(10, 0);
      let h = math.log(100.0, 10.0);
      let i = math.pow(2.0, 3.0);
      let j = math.ceil(4.2);
      let k = math.floor(4.8);
    }
    """
    ast = self._parse_and_check(code)
    self.assertIsNotNone(ast)

  def test_python_transpilation(self):
    code = """
    import std.math as math;

    func main() {
      let val = math.abs(-42);
      let div = math.safe_div(20, 4);
    }
    """
    ast = self._parse_and_check(code)
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("import std.math as math", py_code)

  def test_lua_transpilation(self):
    code = """
    import std.math as math;

    func main() {
      let val = math.abs(-42);
      let div = math.safe_div(20, 4);
    }
    """
    ast = self._parse_and_check(code)
    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn("local math = require(\"std.math\")", lua_code)

  def test_python_execution_parity(self):
    code = """
    import std.math as math;

    func calc(): int {
      let a = math.abs(-10);
      let b = math.min(5, 15);
      let c = math.max(5, 15);
      let d = math.ceil(2.3);
      let e = math.floor(2.8);
      return a + b + c + d + e;
    }
    """
    ast = self._parse_and_check(code)
    import os
    import sys
    lib_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "lib"))
    if lib_dir not in sys.path:
      sys.path.insert(0, lib_dir)
    py_code = PythonTranspiler().transpile(ast)
    namespace = {}
    exec(py_code, namespace)
    res = namespace["calc"]()
    self.assertEqual(res, 10 + 5 + 15 + 3 + 2)

  def test_math_boundary_values_python(self):
    """Verifies boundary and float/int branch behavior in std.math."""
    import sapphire.lib.std.math as std_math

    self.assertIsNone(std_math.sqrt(-4.0))
    self.assertEqual(std_math.sqrt(9.0), 3.0)
    self.assertEqual(std_math.safe_div(5.0, 2.0), 2.5)
    self.assertIsNone(std_math.safe_div(5.0, 0.0))
    self.assertIsNone(std_math.log(0.0))
    self.assertIsNone(std_math.log(10.0, 1.0))
    self.assertIsNone(std_math.log(10.0, -2.0))
    self.assertAlmostEqual(std_math.log(100.0, 10.0), 2.0)
    self.assertEqual(std_math.pow(2, 8), 256.0)
    self.assertIsInstance(std_math.pow(2, 8), float)
    self.assertEqual(std_math.pow(2.0, -1.0), 0.5)
    import math as _pymath
    self.assertTrue(_pymath.isnan(std_math.pow(-2.0, 0.5)))
    self.assertTrue(_pymath.isinf(std_math.pow(0.0, -1.0)))
    self.assertEqual(std_math.safe_div__int(-7, 2), -3)
    self.assertEqual(std_math.safe_div__int(7, -2), -3)
    self.assertEqual(std_math.safe_div__int(-7, -2), 3)
    self.assertEqual(std_math.safe_div__int(7, 2), 3)
    self.assertEqual(std_math.safe_div(7, 2), 3.5)
    self.assertEqual(std_math.safe_div__float(5.0, 2.0), 2.5)
    self.assertIsNone(std_math.safe_div__float(5.0, 0.0))
    self.assertTrue(_pymath.isnan(std_math.pow(float("nan"), 2.0)))
    self.assertTrue(_pymath.isnan(std_math.pow(2.0, float("nan"))))
    self.assertEqual(std_math.pow(1e200, 2.0), float("inf"))
    self.assertEqual(std_math.pow(-1e200, 3.0), float("-inf"))

  def test_math_numeric_generic_constraints(self):
    """Verifies pow, ceil, and floor reject non-numeric type instantiations."""
    from sapphire.common.errors import SapphireTypeError

    for bad_call in (
        'let x = math.pow("a", "b");',
        'let x = math.ceil("a");',
        'let x = math.floor("a");',
    ):
      code = f"""
      import std.math as math;
      func main() {{
        {bad_call}
      }}
      """
      with self.assertRaises(SapphireTypeError, msg=bad_call):
        self._parse_and_check(code)

  def test_math_safe_div_int_lua_parity(self):
    """Verifies safe_div__int truncates toward zero in Lua 5.1/LuaJIT."""
    import os
    import shutil
    import subprocess
    lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1")
    self.assertIsNotNone(lua_bin)
    lib_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "lib"))
    script = (
        f'package.path = "{lib_dir}/?.lua;" .. package.path\n'
        'local m = require("std.math")\n'
        'print(m.safe_div__int(-7, 2), m.safe_div__int(7, -2), m.safe_div__int(7, 2), tostring(m.safe_div__int(7, 0)))\n'
    )
    proc = subprocess.run(
        [lua_bin, "-"], input=script, capture_output=True, text=True, check=True
    )
    self.assertEqual(proc.stdout.strip().split(), ["-3", "-3", "3", "nil"])


if __name__ == "__main__":
  unittest.main()
