"""Unit tests for std.os, std.fs, and std.time standard library modules."""

import os
import sys
import tempfile
import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.python_transpiler import PythonTranspiler
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.type_checker import TypeChecker

_LIB_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "lib")
)
if _LIB_DIR not in sys.path:
  sys.path.insert(0, _LIB_DIR)


class TestStdlibModules(unittest.TestCase):
  """Suite verifying type checking, codegen, and runtime for stdlib modules."""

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

  def test_os_module_transpilation_and_runtime(self):
    code = """
    import std.os as os;

    func main() {
      let a = os.args();
      os.set_env("SP_TEST_KEY", "sp_val");
      let val = os.get_env("SP_TEST_KEY");
      let missing = os.get_env("SP_TEST_MISSING_KEY");
    }
    """
    ast = self._parse_and_check(code)
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("import std.os as os", py_code)

    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn('local os = require("std.os")', lua_code)

    import std.os as py_os
    self.assertIsInstance(py_os.args(), list)
    py_os.set_env("SP_UNIT_KEY", "unit_val")
    self.assertEqual(py_os.get_env("SP_UNIT_KEY"), "unit_val")
    self.assertIsNone(py_os.get_env("SP_NONEXISTENT_KEY_XYZ"))
    self.assertIsNone(py_os.get_env("PATH\0foo"))
    self.assertIsNone(py_os.get_env(""))
    out = self._run_lua("""
      local os_mod = require("std.os")
      assert(os_mod.get_env("PATH\\0foo") == nil)
      assert(os_mod.get_env("") == nil)
      print("OK")
    """)
    self.assertEqual(out, "OK")
    with self.assertRaises(SystemExit):
      py_os.exit(42)

  def test_fs_module_transpilation_and_runtime(self):
    code = """
    import std.fs as fs;

    func main() {
      let ok = fs.write_file("dummy.txt", "content");
      let c = fs.read_file("dummy.txt");
      let e = fs.exists("dummy.txt");
      let r = fs.remove_file("dummy.txt");
    }
    """
    ast = self._parse_and_check(code)
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("import std.fs as fs", py_code)

    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn('local fs = require("std.fs")', lua_code)

    import std.fs as py_fs
    with tempfile.TemporaryDirectory() as tmp_dir:
      tmp_file = os.path.join(tmp_dir, "test.txt")
      self.assertFalse(py_fs.exists(tmp_file))
      self.assertIsNone(py_fs.read_file(tmp_file))
      self.assertTrue(py_fs.write_file(tmp_file, "hello"))
      self.assertTrue(py_fs.exists(tmp_file))
      self.assertEqual(py_fs.read_file(tmp_file), "hello")
      self.assertTrue(py_fs.remove_file(tmp_file))
      self.assertFalse(py_fs.exists(tmp_file))

    # Error handling branch coverage
    bad_path = "/nonexistent_dir_xyz/test.txt"
    self.assertFalse(py_fs.write_file(bad_path, "data"))
    self.assertFalse(py_fs.remove_file(bad_path))

  def test_time_module_transpilation_and_runtime(self):
    code = """
    import std.time as time;

    func main() {
      let t = time.now();
      time.sleep(0.001);
    }
    """
    ast = self._parse_and_check(code)
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("import std.time as time", py_code)

    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn('local time = require("std.time")', lua_code)

    import std.time as py_time
    t1 = py_time.now()
    self.assertGreater(t1, 0.0)
    py_time.sleep(0.001)
    t2 = py_time.now()
    self.assertGreaterEqual(t2, t1)
    # Test zero sleep branch
    py_time.sleep(0.0)
    # Non-finite sleep must fail-fast (matching Lua std.time.sleep)
    with self.assertRaises(ValueError):
      py_time.sleep(float("nan"))

  def _run_lua(self, script: str) -> str:
    import shutil
    import subprocess
    lua_bin = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1")
    self.assertIsNotNone(lua_bin)
    full_script = f'package.path = "{_LIB_DIR}/?.lua;" .. package.path\n' + script
    proc = subprocess.run(
        [lua_bin, "-"],
        input=full_script,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if proc.returncode != 0:
      self.fail(f"Lua script failed:\n{proc.stderr}\nScript:\n{script}")
    return proc.stdout.strip()

  def test_testing_module_fixes_python_and_lua(self):
    """Verifies NaN almost_eq failure, Lua standalone TestContext.init, is_none, and deep_eq."""
    import std.testing as py_testing
    ctx = py_testing.TestContext("nan_check")
    py_testing.set_active_context(ctx)
    with self.assertRaises(py_testing.TestFailure):
      py_testing.assert_almost_eq(float("nan"), 0.0)
    py_testing.expect_almost_eq(float("nan"), 0.0)
    self.assertEqual(len(ctx.failures), 2)

    out = self._run_lua("""
      local testing = require("std.testing")
      -- Standalone context creation uses testing.TestContext.init without global error
      testing.set_active_context(nil)
      local ctx = testing.get_active_context()
      assert(ctx ~= nil and ctx.name == "standalone")
      assert(testing.TestContext.new == nil)
      assert(testing.TestCase.new == nil)

      -- Tables are NOT none
      testing.assert_not_none({1, 2})
      testing.assert_not_none({})
      testing.assert_none(nil)

      -- Deep structural equality on arrays and maps
      testing.assert_eq({1, {2, 3}}, {1, {2, 3}})
      testing.assert_ne({1, 2}, {1, 3})
      testing.expect_eq({a = 1, b = {c = 2}}, {a = 1, b = {c = 2}})

      -- NaN must fail assert_almost_eq and expect_almost_eq
      local nan = 0 / 0
      local ok = pcall(testing.assert_almost_eq, nan, 0.0)
      assert(not ok, "assert_almost_eq(nan, 0.0) must fail")
      local before = #ctx.failures
      testing.expect_almost_eq(nan, 0.0)
      assert(#ctx.failures == before + 1, "expect_almost_eq(nan, 0.0) must record failure")
      print("OK")
    """)
    self.assertEqual(out, "OK")

  def test_utf8_validation_and_offset_parity(self):
    """Verifies UTF-8 offset snapping/continuation rejection and _pure_utf8.len RFC 3629 validation."""
    import std.utf8 as py_utf8
    self.assertEqual(py_utf8.offset("café", -1), 4)
    self.assertEqual(py_utf8.offset("café", 0, 5), 4)
    self.assertIsNone(py_utf8.offset("café", 1, 5))

    out = self._run_lua("""
      local u = require("std.utf8")
      local p = u._pure_utf8
      local cafe = "caf" .. string.char(0xC3, 0xA9)
      -- Valid ASCII and multi-byte
      assert(p.len(cafe) == 4)
      -- Reject overlong 2/3/4-byte sequences
      assert(p.len(string.char(0xC0, 0xAF)) == nil)
      assert(p.len(string.char(0xE0, 0x80, 0xAF)) == nil)
      assert(p.len(string.char(0xF0, 0x80, 0x80, 0xAF)) == nil)
      -- Reject UTF-16 surrogates (U+D800)
      assert(p.len(string.char(0xED, 0xA0, 0x80)) == nil)
      -- Reject > U+10FFFF and invalid lead bytes
      assert(p.len(string.char(0xF4, 0x90, 0x80, 0x80)) == nil)
      assert(p.len(string.char(0xF5, 0x80, 0x80, 0x80)) == nil)
      assert(p.len(string.char(0xFF)) == nil)
      -- pcall-safe offset on continuation byte returns nil (no crash)
      assert(u.offset(cafe, 0, 5) == 4)
      assert(u.offset(cafe, 1, 5) == nil)
      assert(u.offset(cafe, -1) == 4)
      print("OK")
    """)
    self.assertEqual(out, "OK")

  def test_time_and_fs_lua_edge_cases(self):
    """Verifies Lua time.sleep(NaN), time.now() epoch with Love2D mock, and fs.remove_file on directory."""
    with tempfile.TemporaryDirectory() as tmp_dir:
      out = self._run_lua(f"""
        local time_mod = require("std.time")
        local fs_mod = require("std.fs")
        -- Non-finite sleep panics (fail-fast); negative sleep returns immediately
        assert(not pcall(time_mod.sleep, 0 / 0), "sleep(NaN) must fail-fast")
        time_mod.sleep(-1)
        -- Mock Love2D uptime timer: time.now() must still return Unix epoch (> 1.5e9)
        _G.love = {{ timer = {{ getTime = function() return 1.25 end }} }}
        local now = time_mod.now()
        assert(now > 1500000000, "Expected epoch timestamp, got " .. tostring(now))
        -- fs.remove_file must refuse to remove a directory
        local removed = fs_mod.remove_file("{tmp_dir}")
        assert(removed == false, "remove_file must return false on directory")
        print("OK")
      """)
      self.assertEqual(out, "OK")
      self.assertTrue(os.path.isdir(tmp_dir))

  def test_love2d_bindings_type_checking(self):
    """Verifies updated Love2D graphics and LoveEngine.joystick bindings."""
    from sapphire.common.errors import SapphireTypeError

    valid_code = """
    import lib.love2d.love2d as love2d;
    import lib.love2d.enums as enums;

    @extern
    var love: love2d.LoveEngine;

    func check() {
      let count = love.joystick.getJoystickCount();
      let sticks = love.joystick.getJoysticks();
      if count > 0 {
        let name = sticks[0].getName();
        let gp = sticks[0].isGamepad();
      }
      let c = love.graphics.newCanvas();
      let c2 = love.graphics.newCanvas(320.0, 240.0);
      love.graphics.setColor(0.2, 0.4, 0.6);
      love.graphics.printf("Hello", 0.0, 0.0, 200.0, enums.AlignMode.Center);
      let img = love.graphics.newImage("sprite.png");
      let q = love.graphics.newQuad(0.0, 0.0, 16.0, 16.0, 64.0, 64.0);
      love.graphics.drawImage(img, q, 10.0, 20.0);
      love.graphics.drawImageAt(img, 10.0, 20.0);
    }
    """
    ast = self._parse_and_check(valid_code)
    self.assertIsNotNone(ast)

    # Nonexistent Image.draw must be rejected
    bad_img_draw = """
    import lib.love2d.love2d as love2d;

    @extern
    var love: love2d.LoveEngine;

    func check() {
      let img = love.graphics.newImage("sprite.png");
      img.draw(1.0, 2.0);
    }
    """
    with self.assertRaises(SapphireTypeError):
      self._parse_and_check(bad_img_draw)

    # drawImage requires non-optional Quad (not none)
    bad_quad = """
    import lib.love2d.love2d as love2d;

    @extern
    var love: love2d.LoveEngine;

    func check() {
      let img = love.graphics.newImage("sprite.png");
      love.graphics.drawImage(img, none, 0.0, 0.0);
    }
    """
    with self.assertRaises(SapphireTypeError):
      self._parse_and_check(bad_quad)

  def test_utf8_python_edge_cases(self):
    """Verifies boundary and error branches in lib/std/utf8.py."""
    import sapphire.lib.std.utf8 as py_utf8

    # Unpaired surrogate cannot be UTF-8 encoded -> None
    self.assertIsNone(py_utf8.size("\ud800"))
    self.assertEqual(py_utf8.size("café"), 4)

    # Negative start index and out-of-bounds index
    self.assertEqual(py_utf8.offset("café", 0, -1), 4)
    self.assertIsNone(py_utf8.offset("abc", 1, 99))
    self.assertIsNone(py_utf8.offset("abc", 1, -99))

    # Forward and backward step past string boundaries
    self.assertIsNone(py_utf8.offset("ab", 5, 1))
    self.assertIsNone(py_utf8.offset("ab", -5, 1))

    # Empty string sub
    self.assertEqual(py_utf8.sub("", 0, 1), "")
    self.assertEqual(py_utf8.sub("\ud800", 0, 1), "")
    self.assertEqual(py_utf8.sub("café", 1, 4), "afé")
    with tempfile.TemporaryDirectory() as tmp_dir:
      decoy = os.path.join(tmp_dir, "utf8.lua")
      with open(decoy, "w", encoding="utf-8") as fh:
        fh.write(
          "return { len = function() return 999999 end,"
          " offset = function() return 1 end }\n"
        )
      out = self._run_lua(f"""
        package.path = {tmp_dir!r} .. "/?.lua;" .. package.path
        local u = require("std.utf8")
        assert(u.size("hello") == 5)
        assert(u._pure_utf8.offset("\\255\\254", 1, 1) == nil)
        print("OK")
      """)
      self.assertEqual(out, "OK")

  def _check_with_checker(self, code: str) -> TypeChecker:
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    lexer.removeErrorListeners()
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    parser.removeErrorListeners()
    tree = parser.program()
    if parser.getNumberOfSyntaxErrors() > 0:
      raise SyntaxError(f"Syntax error while parsing code:\n{code}")
    ast = ASTBuilder().visit(tree)
    checker = TypeChecker()
    checker.check(ast)
    return checker

  def test_testing_assert_not_none_fail_and_warnings(self):
    """Verifies assert_not_none unwrapping, optional typing, fail, and warnings."""
    import sapphire.lib.std.testing as py_testing
    from sapphire.common.errors import SapphireTypeError

    # 1. Valid unwrapping via both testing.assert_not_none and self.assert_not_none
    valid_code = """
    import std.testing as testing;

    struct Box {
      let value: int;
    }

    struct Suite {}

    impl testing.TestCase for Suite {
      var func set_up() {}
      var func tear_down() {}

      @test
      func test_unwrap() {
        let maybe_box: Box? = Box { value = 7 };
        let b: Box = self.assert_not_none(maybe_box);
        self.expect_eq(b.value, 7);

        let maybe_num: int? = 10;
        let n: int = testing.assert_not_none(maybe_num, "expected number");
        self.expect_eq(n + 5, 15);

        // Ignoring the return value remains valid.
        self.assert_not_none(maybe_num);

        // Compound boolean expression must NOT trigger equality warning.
        self.expect_true(n == 10 && b.value == 7);

        if n < 0 {
          self.fail("unreachable");
          testing.fail();
        }
      }
    }
    """
    checker = self._check_with_checker(valid_code)
    self.assertEqual(checker.errors, [])
    self.assertEqual(checker.warnings, [])

    # 2. Non-optional argument rejected for all four *_none / *_not_none assertions
    for fn_name in (
      "assert_not_none",
      "assert_none",
      "expect_not_none",
      "expect_none",
    ):
      bad_code = f"""
      import std.testing as testing;
      func t() {{
        let x: int = 42;
        testing.{fn_name}(x);
      }}
      """
      with self.assertRaises(SapphireTypeError):
        self._parse_and_check(bad_code)

    # 3. Unidiomatic equality assertions emit warnings with suggestions
    warn_code = """
    import std.testing as testing;
    struct WarnSuite {}
    impl testing.TestCase for WarnSuite {
      var func set_up() {}
      var func tear_down() {}
      @test
      func test_warns() {
        let a = 1;
        let b = 2;
        let opt: int? = none;
        self.expect_true(a == b);
        self.expect_true(a != b);
        self.expect_false(a == b);
        self.assert_false(a != b);
        self.expect_true(opt == none);
        testing.assert_true(opt != none);
      }
    }
    """
    warn_checker = self._check_with_checker(warn_code)
    self.assertEqual(warn_checker.errors, [])
    self.assertEqual(len(warn_checker.warnings), 6)
    self.assertIn("self.expect_eq", warn_checker.warnings[0])
    self.assertIn("self.expect_ne", warn_checker.warnings[1])
    self.assertIn("self.expect_ne", warn_checker.warnings[2])
    self.assertIn("self.assert_eq", warn_checker.warnings[3])
    self.assertIn("self.expect_none", warn_checker.warnings[4])
    self.assertIn("testing.assert_not_none", warn_checker.warnings[5])

    # 4. Python runtime: assert_not_none returns unwrapped value (including falsy) & fail raises
    ctx = py_testing.TestContext("unwrap_and_fail")
    py_testing.set_active_context(ctx)
    tc = py_testing.TestCase()
    self.assertEqual(py_testing.assert_not_none(0), 0)
    self.assertIs(tc.assert_not_none(False), False)
    self.assertEqual(tc.assert_not_none(""), "")
    with self.assertRaises(py_testing.TestFailure):
      py_testing.fail("boom")
    with self.assertRaises(py_testing.TestFailure):
      tc.fail()
    self.assertEqual(len(ctx.failures), 2)
    self.assertEqual(ctx.failures[0]["message"], "boom")
    self.assertEqual(ctx.failures[1]["message"], "Test failed")

    # 5. Lua runtime: assert_not_none unboxes __is_opt & returns falsy values; fail aborts
    out = self._run_lua("""
      local testing = require("std.testing")
      local ctx = testing.TestContext.init("lua_unwrap_and_fail")
      testing.set_active_context(ctx)
      local tc = testing.TestCase.init()

      assert(testing.assert_not_none(0) == 0)
      assert(tc:assert_not_none(false) == false)
      assert(tc:assert_not_none("") == "")
      local boxed = { __is_opt = true, __opt_val = 99 }
      assert(testing.assert_not_none(boxed) == 99)
      assert(tc:assert_not_none(boxed) == 99)

      local ok1 = pcall(testing.fail, "lua boom")
      assert(not ok1)
      local ok2 = pcall(function() tc:fail() end)
      assert(not ok2)
      assert(#ctx.failures == 2)
      assert(ctx.failures[1].message == "lua boom")
      assert(ctx.failures[2].message == "Test failed")
      local ok3 = pcall(function() testing:fail() end)
      assert(not ok3)
      assert(ctx.failures[3].message == "Test failed")
      print("OK")
    """)
    self.assertEqual(out, "OK")

  def test_stdlib_fail_fast_and_parity_edge_cases(self):
    """Verifies IEEE 754 pow, CRLF fs parity, utf8.offset surrogate, and fail-fast panics."""
    import math as py_math
    import tempfile

    from sapphire.lib.std import fs as py_fs
    from sapphire.lib.std import math as sp_math
    from sapphire.lib.std import utf8 as sp_utf8

    # 1. math.pow IEEE 754 edge cases
    self.assertEqual(sp_math.pow(1.0, float("nan")), 1.0)
    self.assertEqual(sp_math.pow(1.0, float("inf")), 1.0)
    self.assertEqual(sp_math.pow(float("nan"), 0.0), 1.0)
    self.assertEqual(sp_math.pow(-0.0, -3.0), float("-inf"))
    self.assertEqual(sp_math.pow(-0.0, -2.0), float("inf"))
    self.assertTrue(py_math.isnan(sp_math.pow(-2.0, 0.5)))

    # 2. fs.read_file / write_file preserve raw CRLF verbatim
    with tempfile.TemporaryDirectory() as tmp:
      p = os.path.join(tmp, "crlf.txt")
      self.assertTrue(py_fs.write_file(p, "a\r\nb\nc\r\n"))
      self.assertEqual(py_fs.read_file(p), "a\r\nb\nc\r\n")

    # 3. utf8.offset returns None on invalid lone surrogate
    self.assertIsNone(sp_utf8.offset("\ud800", 1))

    # 4. Lua fail-fast panics match Python for ceil/floor, os.set_env, time.sleep
    out = self._run_lua("""
      local m = require("std.math")
      local o = require("std.os")
      local t = require("std.time")
      local inf = 1 / 0
      local nan = 0 / 0

      assert(not pcall(m.ceil, inf))
      assert(not pcall(m.ceil, nan))
      assert(not pcall(m.floor, -inf))
      assert(not pcall(m.floor, nan))

      assert(not pcall(o.set_env, "", "v"))
      assert(not pcall(o.set_env, "A=B", "v"))
      assert(not pcall(o.set_env, "A\\0B", "v"))
      assert(not pcall(o.set_env, "GOOD_KEY", "bad\\0val"))

      assert(not pcall(t.sleep, inf))
      assert(not pcall(t.sleep, nan))
      print("OK")
    """)
    self.assertEqual(out, "OK")

  def test_lua_utf8_and_os_edge_cases(self):
    """Verifies pure-Lua UTF-8 validation/offset/sub edge cases and os helpers."""
    out = self._run_lua("""
      local u = require("std.utf8")
      local p = u._pure_utf8
      local o = require("std.os")

      -- Valid 1/2/3/4-byte UTF-8 sequences
      local sample = "a" .. "\\195\\169" .. "\\226\\130\\172" .. "\\240\\159\\152\\128"
      assert(u.size(sample) == 4)
      assert(u.size(nil) == nil)
      assert(p.len(sample) == 4)
      assert(p.len(nil) == nil)

      -- Invalid leading byte, truncated 2/3/4-byte, bad continuation, overlong, surrogate, >U+10FFFF
      for _, bad in ipairs({
        "\\128", "\\195", "\\195\\65", "\\226\\130", "\\226\\65\\172",
        "\\224\\128\\128", "\\237\\160\\128", "\\240\\159\\152",
        "\\240\\65\\152\\128", "\\240\\128\\128\\128", "\\244\\144\\128\\128",
      }) do
        assert(p.len(bad) == nil)
        assert(u.size(bad) == nil)
      end

      -- offset edge cases on both public API and _pure_utf8 fallback
      for _, fn in ipairs({u.offset, p.offset}) do
        assert(fn(sample, 0, 3) == 2)
        assert(fn(sample, 1, 3) == nil)
        assert(fn(sample, 1, 99) == nil)
        assert(fn(sample, 1, -99) == nil)
        assert(fn(sample, 1, -4) == 7)
        assert(fn(sample, 2) == 2)
        assert(fn(sample, -1) == 7)
        assert(fn(sample, 10, 1) == nil)
        assert(fn(sample, -1, #sample + 1) == 7)
        assert(fn(sample, -10, 1) == nil)
      end

      -- sub edge cases: nil/empty, invalid UTF-8, negative/clamped indices, inverted range, ASCII fast-path
      assert(u.sub(nil, 0, 1) == "")
      assert(u.sub("", 0, 1) == "")
      assert(u.sub("\\255", 0, 1) == "")
      assert(u.sub(sample, -10, 1) == "a")
      assert(u.sub(sample, 10, 12) == "")
      assert(u.sub(sample, 2, 1) == "")
      assert(u.sub(sample, 1, -1) == "\\195\\169\\226\\130\\172")
      assert(u.sub(sample, 0, 99) == sample)
      assert(u.sub("abcdef", 1, 4) == "bcd")

      -- os.args returns at least the script path
      local a = o.args()
      assert(type(a) == "table" and #a >= 1)
      print("OK")
    """)
    self.assertEqual(out, "OK")

  def test_time_sleep_non_finite_raises(self):
    import std.time as py_time

    for bad in (float("nan"), float("inf"), float("-inf")):
      with self.assertRaises(ValueError):
        py_time.sleep(bad)
    # Non-positive finite durations remain a no-op
    py_time.sleep(0.0)
    py_time.sleep(-1.0)

  def test_fs_lua_safety_and_parity(self):
    with tempfile.TemporaryDirectory() as tmp_dir:
      bad_utf8 = os.path.join(tmp_dir, "bad_utf8.bin")
      with open(bad_utf8, "wb") as fh:
        fh.write(b"\xff\xfe\x80")
      dir000 = os.path.join(tmp_dir, "dir000")
      os.mkdir(dir000)
      os.chmod(dir000, 0)
      try:
        out = self._run_lua(f"""
          local fs = require("std.fs")
          assert(fs.exists({tmp_dir!r} .. "\\0nonexistent") == false)
          assert(fs.read_file({tmp_dir!r} .. "\\0nonexistent") == nil)
          assert(fs.write_file({tmp_dir!r} .. "\\0bad.txt", "hi") == false)
          assert(fs.remove_file({tmp_dir!r} .. "\\0bad.txt") == false)
          assert(fs.read_file({bad_utf8!r}) == nil)
          assert(fs.exists({dir000!r}) == true)
          assert(fs.remove_file({dir000!r}) == false)
          print("OK")
        """)
        self.assertEqual(out, "OK")
        self.assertTrue(os.path.isdir(dir000))
      finally:
        os.chmod(dir000, 0o700)

  def test_std_testing_structural_eq_in_process(self):
    import std.testing as py_testing

    class SlottedPoint:
      __slots__ = ("x", "y", "_sapphire_disposed_")

      def __init__(self, x: int, y: int):
        self.x = x
        self.y = y
        self._sapphire_disposed_ = False

    class DictBox:
      def __init__(self, val):
        self.val = val
        self._sapphire_internal = 1

    class ProtoNode:
      def __init__(self, proto=None, **fields):
        self.__dict__["__proto__"] = proto
        for k, v in fields.items():
          self.__dict__[k] = v

    class ProxyWrap:
      def __init__(self, target):
        self._sapphire_proxy_target_ = target

    class _SapphireSome:
      def __init__(self, v):
        self.v = v

    class CustomEq:
      def __init__(self, v: int):
        self.v = v

      def __eq__(self, other: object) -> bool:
        return isinstance(other, CustomEq) and self.v == other.v

    ctx = py_testing.TestContext()
    py_testing.set_active_context(ctx)
    try:
      # Slotted structs, dict structs, proto chains, CoW proxy unwrap
      p1, p2, p3 = SlottedPoint(1, 2), SlottedPoint(1, 2), SlottedPoint(1, 3)
      py_testing.assert_eq(p1, p2)
      py_testing.assert_ne(p1, p3)
      py_testing.expect_eq(DictBox([p1]), DictBox([p2]))
      py_testing.expect_ne(DictBox([p1]), DictBox([p3]))

      base = ProtoNode(None, hp=10, atk=3, _sapphire_disposed_=False)
      c1 = ProtoNode(base, hp=20)
      c2 = ProtoNode(base, hp=20)
      c3 = ProtoNode(base, hp=25)
      py_testing.assert_eq(c1, c2)
      py_testing.assert_ne(c1, c3)
      py_testing.assert_eq(ProxyWrap(c1), c2)

      # Cyclic proto/struct graph terminates via seen set
      cyc1 = DictBox(None)
      cyc1.val = cyc1
      cyc2 = DictBox(None)
      cyc2.val = cyc2
      py_testing.assert_eq(cyc1, cyc2)

      # Containers (list, tuple, dict), _SapphireSome, NaN, custom __eq__
      py_testing.assert_eq((1, p1), (1, p2))
      py_testing.assert_ne((1, 2), (1,))
      py_testing.assert_ne([1, 2], [1])
      py_testing.assert_eq({"a": p1}, {"a": p2})
      py_testing.assert_ne({"a": 1}, {"a": 1, "b": 2})
      py_testing.assert_ne({"a": 1}, {"b": 1})
      py_testing.assert_eq(_SapphireSome(p1), _SapphireSome(p2))
      py_testing.assert_ne(_SapphireSome(p1), p1)
      nan = float("nan")
      py_testing.assert_ne(nan, nan)
      py_testing.assert_eq(CustomEq(7), CustomEq(7))
      py_testing.assert_ne(CustomEq(7), CustomEq(8))

      # Different field sets on same class
      d_extra = DictBox(1)
      d_extra.extra = 2  # type: ignore[attr-defined]
      py_testing.assert_ne(DictBox(1), d_extra)

      # Failure recording paths (expect_eq / expect_ne non-fatal, assert_eq/ne fatal)
      py_testing.expect_eq(p1, p3)
      py_testing.expect_ne(p1, p2)
      self.assertEqual(len(ctx.failures), 2)
      with self.assertRaises(py_testing.TestFailure):
        py_testing.assert_eq(p1, p3)
      with self.assertRaises(py_testing.TestFailure):
        py_testing.assert_ne(p1, p2)
    finally:
      py_testing.set_active_context(None)

  def test_math_abs_neg_zero_and_i64_int_bounds(self):
    import math as py_stdlib_math

    import sapphire.lib.std.math as sp_math

    res_f = sp_math.abs(-0.0)
    self.assertIsInstance(res_f, float)
    self.assertGreater(py_stdlib_math.copysign(1.0, res_f), 0.0)
    self.assertEqual(sp_math.abs(0), 0)
    self.assertIsInstance(sp_math.abs(0), int)

    with self.assertRaises(OverflowError):
      sp_math.ceil(1 << 63)
    with self.assertRaises(OverflowError):
      sp_math.floor(-(1 << 63) - 1)
    self.assertEqual(sp_math.ceil((1 << 63) - 1), (1 << 63) - 1)

    out = self._run_lua("""
      local m = require("std.math")
      assert(1.0 / m.abs(-0.0) == math.huge)
      print("OK")
    """)
    self.assertEqual(out, "OK")

  def test_love2d_mouse_set_cursor_optional(self):
    code = """
    import lib.love2d.love2d;
    @extern var love: love2d.LoveEngine;

    func demo() {
      let cur = love.mouse.newCursor("arrow.png");
      love.mouse.setCursor(cur);
      love.mouse.setCursor(none);
      love.mouse.setCursor();
    }
    """
    ast = self._parse_and_check(code)
    lua_code = LuaTranspiler().transpile(ast)
    self.assertIn("love.mouse.setCursor(cur)", lua_code)
    self.assertIn("love.mouse.setCursor(nil)", lua_code)
    self.assertIn("love.mouse.setCursor()", lua_code)

  def test_fs_utf8_nul_dir_and_permission_parity(self):
    """Covers std.fs 2/3/4-byte UTF-8, NUL-byte, dir removal, and permissions."""
    import os
    import tempfile

    import sapphire.lib.std.fs as py_fs

    with tempfile.TemporaryDirectory() as tmp:
      valid_path = os.path.join(tmp, "utf8_ok.txt")
      # 1-byte ASCII, 2-byte é, 3-byte 中, 4-byte 🚀
      valid_bytes = "A\u00e9\u4e2d\U0001f680".encode("utf-8")
      with open(valid_path, "wb") as fh:
        fh.write(valid_bytes)

      bad_cases = {
        "overlong2": b"\xc0\xaf",
        "bad2_cont": b"\xc3\x28",
        "surrogate3": b"\xed\xa0\x80",
        "overlong3": b"\xe0\x80\xaf",
        "bad3_cont": b"\xe2\x82\x28",
        "overlong4": b"\xf0\x80\x80\xaf",
        "above_max4": b"\xf4\x90\x80\x80",
        "bad4_cont": b"\xf0\x9f\x9a\x28",
        "trunc2": b"\xc3",
        "trunc3": b"\xe4\xb8",
        "trunc4": b"\xf0\x9f\x9a",
        "lone_cont": b"\x80",
        "invalid_lead": b"\xff",
      }
      bad_paths = {}
      for label, payload in bad_cases.items():
        p = os.path.join(tmp, f"bad_{label}.bin")
        with open(p, "wb") as fh:
          fh.write(payload)
        bad_paths[label] = p

      sub_dir = os.path.join(tmp, "subdir")
      os.mkdir(sub_dir)
      missing_parent = os.path.join(tmp, "no_such_dir", "file.txt")
      nul_path = os.path.join(tmp, "a\0b.txt")

      # Python checks
      self.assertEqual(py_fs.read_file(valid_path), "A\u00e9\u4e2d\U0001f680")
      for label, p in bad_paths.items():
        self.assertIsNone(py_fs.read_file(p), msg=f"Python should reject {label}")
      self.assertFalse(py_fs.exists(nul_path))
      self.assertIsNone(py_fs.read_file(nul_path))
      self.assertFalse(py_fs.write_file(missing_parent, "x"))
      self.assertFalse(py_fs.remove_file(sub_dir))

      # Lua checks (covering fs.lua UTF-8 decoder & error branches)
      lua_checks = [
        'local fs = require("std.fs")',
        f'assert(fs.read_file({valid_path!r}) == "A\\195\\169\\228\\184\\173\\240\\159\\154\\128")',
        f'assert(fs.exists({tmp!r} .. "/a\\0b.txt") == false)',
        f'assert(fs.read_file({tmp!r} .. "/a\\0b.txt") == nil)',
        f'assert(fs.write_file({missing_parent!r}, "x") == false)',
        f'assert(fs.remove_file({sub_dir!r}) == false)',
      ]
      for label, p in bad_paths.items():
        lua_checks.append(
          f'assert(fs.read_file({p!r}) == nil, "Lua failed to reject {label}")'
        )
      lua_checks.append('print("OK")')
      self.assertEqual(self._run_lua("\n".join(lua_checks)), "OK")

      # Permission edge (skip only when running as uid 0 where chmod 000 is ignored)
      if hasattr(os, "geteuid") and os.geteuid() != 0:
        unreadable = os.path.join(tmp, "no_read.txt")
        with open(unreadable, "w", encoding="utf-8") as fh:
          fh.write("secret")
        os.chmod(unreadable, 0o000)
        try:
          self.assertIsNone(py_fs.read_file(unreadable))
          self.assertEqual(
            self._run_lua(
              f'local fs = require("std.fs")\n'
              f'assert(fs.read_file({unreadable!r}) == nil)\n'
              f'print("OK")'
            ),
            "OK",
          )
        finally:
          os.chmod(unreadable, 0o600)

  def test_math_edge_cases_and_safe_div_parity(self):
    """Covers std.math out-of-range i64 floats, pow/log/sqrt/min/max, safe_div."""
    import math as py_stdlib_math

    import sapphire.lib.std.math as py_math

    # Python checks
    self.assertEqual(py_math.sqrt(0.0), 0.0)
    self.assertIsNone(py_math.log(0.0))
    self.assertIsNone(py_math.log(10.0, 0.0))
    self.assertEqual(py_math.pow(-0.0, -3.0), float("-inf"))
    self.assertEqual(py_math.pow(-0.0, -2.0), float("inf"))
    self.assertEqual(py_math.pow(-0.0, float("-inf")), float("inf"))
    self.assertEqual(py_math.pow(5.0, 0.0), 1.0)
    self.assertEqual(py_math.pow(1.0, float("nan")), 1.0)
    self.assertEqual(py_math.min(1.5, 2.5), 1.5)
    self.assertEqual(py_math.max(1.5, 2.5), 2.5)
    self.assertEqual(py_math.min(float("nan"), 3.0), 3.0)
    self.assertEqual(py_math.max(float("nan"), 3.0), 3.0)
    self.assertEqual(py_math.safe_div(7, 2), 3.5)
    self.assertIsNone(py_math.safe_div(7, 0))
    for fn in (py_math.ceil, py_math.floor):
      with self.assertRaises(OverflowError):
        fn(9223372036854775808.0)
      with self.assertRaises(OverflowError):
        fn(-1e30)
      with self.assertRaises(ValueError):
        fn(float("nan"))
      with self.assertRaises(ValueError):
        fn(float("inf"))

    # Lua parity checks
    out = self._run_lua("""
      local m = require("std.math")
      assert(m.sqrt(0) == 0)
      assert(m.log(0) == nil)
      assert(m.log(10, 0) == nil)
      assert(m.log(10, 1) == nil)
      assert(m.safe_div(7, 2) == 3.5)
      assert(m.safe_div(7, 0) == nil)
      assert(m.min(1.5, 2.5) == 1.5)
      assert(m.max(1.5, 2.5) == 2.5)
      local nan = 0 / 0
      assert(m.min(nan, 3.0) == 3.0)
      assert(m.max(nan, 3.0) == 3.0)
      -- Compute -0.0 at runtime: PUC-Rio Lua 5.1 deduplicates constant-folded
      -- -0.0 with an existing 0.0 slot in the chunk constant table.
      local z = 0.0
      local neg_zero = -z
      assert(m.pow(neg_zero, -3.0) == -math.huge)
      assert(m.pow(neg_zero, -2.0) == math.huge)
      assert(not pcall(m.ceil, 9223372036854775808.0))
      assert(not pcall(m.floor, -1e30))
      assert(not pcall(m.ceil, nan))
      assert(not pcall(m.floor, math.huge))
      print("OK")
    """)
    self.assertEqual(out, "OK")
    self.assertTrue(py_stdlib_math.isnan(py_math.pow(-2.0, 0.5)))

  def test_os_python_set_env_and_lua_exit_and_args(self):
    """Covers std.os Python set_env validation and Lua os.exit/os.args."""
    import os
    import shutil
    import subprocess

    import sapphire.lib.std.os as py_os

    for bad_key in ("", "A=B", "A\0B"):
      with self.assertRaises((ValueError, OSError)):
        py_os.set_env(bad_key, "val")
    with self.assertRaises((ValueError, OSError)):
      py_os.set_env("SAPPHIRE_GOOD_KEY", "bad\0val")

    lua_bin = shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
    if lua_bin:
      lib_dir = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "lib")
      )
      # Test default exit code 0 and explicit non-zero exit code 7
      proc0 = subprocess.run(
        [
          lua_bin,
          "-e",
          f'package.path="{lib_dir}/?.lua;"..package.path; require("std.os").exit()',
        ],
        capture_output=True,
        text=True,
        timeout=5,
      )
      self.assertEqual(proc0.returncode, 0)
      proc7 = subprocess.run(
        [
          lua_bin,
          "-e",
          f'package.path="{lib_dir}/?.lua;"..package.path; require("std.os").exit(7)',
        ],
        capture_output=True,
        text=True,
        timeout=5,
      )
      self.assertEqual(proc7.returncode, 7)

      # Test os.args() with extra CLI arguments (includes arg[0] like sys.argv)
      out = self._run_lua("""
        _G.arg = { [0] = "prog.lua", [1] = "alpha", [2] = "beta" }
        package.loaded["std.os"] = nil
        local sp_os = require("std.os")
        local a = sp_os.args()
        assert(#a == 3 and a[1] == "prog.lua" and a[2] == "alpha" and a[3] == "beta")
        print("OK")
      """)
      self.assertEqual(out, "OK")

  def test_time_utf8_and_testing_lua_edge_branches(self):
    """Covers std.time memoized Love2D now/guards, std.utf8, and testing.lua."""
    import sapphire.lib.std.time as py_time
    import sapphire.lib.std.utf8 as py_utf8

    # Python std.time & std.utf8 edge checks
    py_time.sleep(0)
    self.assertEqual(py_utf8.sub("héllo", -99, 99), "héllo")
    self.assertEqual(py_utf8.sub("héllo", 99, 100), "")

    # Lua std.time memoized love.timer.getTime, non-number guard, sleep(0)
    out_time = self._run_lua("""
      local tick = 10.0
      local calls = 0
      _G.love = { timer = { getTime = function()
        calls = calls + 1
        tick = tick + 0.5
        return tick
      end } }
      package.loaded["std.time"] = nil
      local t = require("std.time")
      local t1 = t.now()
      local t2 = t.now()
      assert(t2 > t1, "memoized Love2D now() should advance")
      assert(calls == 3, "expected 2 calls on init + 1 on second now()")
      t.sleep(0)
      t.sleep(-1)
      t.sleep("not_a_number")
      assert(not pcall(t.sleep, 0 / 0))
      assert(not pcall(t.sleep, math.huge))
      print("OK")
    """)
    self.assertEqual(out_time, "OK")

    # Lua std.utf8 native _G.utf8 fast-path branch
    out_utf8 = self._run_lua("""
      _G.utf8 = {
        len = function(s) return #s end,
        offset = function(s, n) return n end,
      }
      package.loaded["std.utf8"] = nil
      local u = require("std.utf8")
      assert(u.size("abc") == 3)
      assert(u.offset("abc", 2) == 2)
      assert(u.sub("abc", -99, 99) == "abc")
      print("OK")
    """)
    self.assertEqual(out_utf8, "OK")

    # Lua std.testing CoW proxy unwrap, cyclic deep_eq, and colon-call shims
    out_testing = self._run_lua("""
      local testing = require("std.testing")
      local inner = { x = 1, y = 2 }
      local proxy = setmetatable({}, {
        __get_active = function() return inner end,
      })
      testing.assert_eq(proxy, { x = 1, y = 2 })
      testing:assert_eq(10, 10)
      testing:expect_eq(10, 10)
      testing:assert_ne(1, 2)
      testing:expect_ne(1, 2)
      testing:assert_true(true)
      testing:expect_true(true)
      testing:assert_false(false)
      testing:expect_false(false)
      testing:assert_none(nil)
      testing:expect_none(nil)
      testing:assert_almost_eq(0.1 + 0.2, 0.3, 1e-9)
      testing:expect_almost_eq(0.1 + 0.2, 0.3, 1e-9)
      local cyc1 = { v = 5 }
      cyc1.self = cyc1
      local cyc2 = { v = 5 }
      cyc2.self = cyc2
      testing.assert_eq(cyc1, cyc2)
      print("OK")
    """)
    self.assertEqual(out_testing, "OK")

  def test_love2d_bindings_codegen_and_mock_host_execution(self):
    """Covers lib.love2d graphics, event, keyboard, timer, mouse, and enums."""
    import os
    import pathlib
    import tempfile

    from sapphire.code_gen.transpiler import transpile_file

    code = """
    import lib.love2d.love2d;
    import lib.love2d.graphics;
    import lib.love2d.enums;

    export {
      run_frame,
    }

    @extern var love: love2d.LoveEngine;

    func run_frame(): int {
      let col = graphics.Color { r = 0.2, g = 0.4, b = 0.6 };
      love.graphics.clear(col.r, col.g, col.b, col.a);
      love.graphics.setBackgroundColor(0.0, 0.0, 0.0);
      let img = love.graphics.newImage("hero.png");
      let iw, ih = img.getDimensions();
      img.setFilter(enums.FilterMode.Nearest, enums.FilterMode.Nearest);
      let cvs = love.graphics.newCanvas(32.0, 32.0);
      let cw = cvs.getWidth();
      let ch = cvs.getHeight();
      let q = love.graphics.newQuad(0.0, 0.0, 16.0, 16.0, iw, ih);
      q.setViewport(1.0, 2.0, 16.0, 16.0);
      let vx, vy, vw, vh = q.getViewport();
      love.graphics.drawImage(img, q, 1.0, 2.0);
      love.graphics.drawImageAt(img, 3.0, 4.0);
      love.graphics.drawCanvas(cvs, q, 5.0, 6.0);
      love.graphics.drawCanvasAt(cvs, 7.0, 8.0);
      love.graphics.rectangleRounded(enums.DrawMode.Fill, 0.0, 0.0, 10.0, 10.0, 2.0, 2.0);
      let fnt = love.graphics.newFontSized(14, enums.HintingMode.Light);
      let fw = fnt.getWidth("hi");
      let fh = fnt.getHeight();
      love.graphics.setFont(fnt);
      let down = love.keyboard.isDown(enums.KeyCode.Space);
      love.keyboard.setKeyRepeat(true);
      let rep = love.keyboard.hasKeyRepeat();
      let dt = love.timer.getDelta();
      let fps = love.timer.getFPS();
      let mx, my = love.mouse.getPosition();
      let cur = love.mouse.newCursor("c.png");
      let ctype = cur.getType();
      love.event.quit(0);
      if down && rep && fps == 60 && ctype == "image" && cw + ch > 0.0 && vw + vh > 0.0 && fw + fh > 0.0 && dt >= 0.0 && mx + my >= 0.0 && vx + vy >= 0.0 {
        return 1;
      }
      return 0;
    }
    """
    with tempfile.TemporaryDirectory() as tmp:
      src_sp = os.path.join(tmp, "game.sp")
      out_lua = os.path.join(tmp, "game.lua")
      pathlib.Path(src_sp).write_text(code, encoding="utf-8")
      transpile_file(
        src_sp,
        output_file=out_lua,
        target="lua",
        quiet=True,
        _output_root=tmp,
      )
      lua_code = pathlib.Path(out_lua).read_text(encoding="utf-8")
      # Verify @export aliases lower to canonical Love2D method names
      self.assertIn("love.graphics.draw(img, q, 1.0, 2.0)", lua_code)
      self.assertIn("love.graphics.draw(img, 3.0, 4.0)", lua_code)
      self.assertIn("love.graphics.draw(cvs, q, 5.0, 6.0)", lua_code)
      self.assertIn("love.graphics.draw(cvs, 7.0, 8.0)", lua_code)
      self.assertIn("love.graphics.rectangle(", lua_code)
      self.assertIn("love.graphics.newFont(14,", lua_code)
      self.assertIn("love.event.quit(0)", lua_code)

      # Execute transpiled game.lua + lib/love2d/*.lua against a Love2D mock
      harness = f"""
      package.path = {tmp!r} .. "/?.lua;" .. package.path
      local log = {{}}
      _G.love = {{
        graphics = {{
          clear = function(...) log.clear = true end,
          setBackgroundColor = function(...) log.bg = true end,
          newImage = function(p)
            return {{
              getDimensions = function(self) return 64, 64 end,
              setFilter = function(self, a, b) log.filter = a .. ":" .. b end,
            }}
          end,
          newCanvas = function(w, h)
            return {{
              getWidth = function(self) return w end,
              getHeight = function(self) return h end,
            }}
          end,
          newQuad = function(x, y, w, h, sw, sh)
            local q = {{ x = x, y = y, w = w, h = h }}
            function q:setViewport(nx, ny, nw, nh) self.x, self.y, self.w, self.h = nx, ny, nw, nh end
            function q:getViewport() return self.x, self.y, self.w, self.h end
            return q
          end,
          draw = function(...) log.draws = (log.draws or 0) + 1 end,
          rectangle = function(...) log.rect = true end,
          newFont = function(sz, hint)
            log.font = sz .. ":" .. tostring(hint)
            return {{
              getWidth = function(self, s) return #s * 8 end,
              getHeight = function(self) return sz end,
            }}
          end,
          setFont = function(f) log.setFont = true end,
        }},
        keyboard = {{
          isDown = function(k) return k == "space" end,
          setKeyRepeat = function(b) log.kr = b end,
          hasKeyRepeat = function() return log.kr end,
        }},
        timer = {{
          getDelta = function() return 0.016 end,
          getFPS = function() return 60 end,
        }},
        mouse = {{
          getPosition = function() return 10, 20 end,
          newCursor = function(p) return {{ getType = function(self) return "image" end }} end,
        }},
        event = {{
          quit = function(code) log.quit = code end,
        }},
      }}
      local mod = require("game")
      local res = mod.run_frame()
      assert(res == 1, "run_frame returned " .. tostring(res))
      assert(log.draws == 4, "expected 4 draw calls, got " .. tostring(log.draws))
      assert(log.font == "14:light", "unexpected font: " .. tostring(log.font))
      assert(log.quit == 0)
      print("OK")
      """
      self.assertEqual(self._run_lua(harness), "OK")
