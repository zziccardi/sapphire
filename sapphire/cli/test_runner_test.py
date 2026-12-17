"""Comprehensive unit tests for Sapphire test runner engine (src/cli/test_runner.py)."""

import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from sapphire.cli.test_runner import (
  discover_tests,
  find_lua_binary,
  find_sp_files,
  get_source_line,
  parse_ast,
  run_tests,
  run_tests_lua,
  run_tests_python,
)
from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.python_transpiler import PythonTranspiler
from sapphire.code_gen.transpiler import transpile_file
from sapphire.parser.ast import (
  AnnotationNode,
  BlockNode,
  FuncDeclNode,
  StructDeclNode,
)
from sapphire.semantics.type_checker import SemanticError
from testing.test_utils import suppress_output


class TestRunnerEngineTest(unittest.TestCase):

  def setUp(self):
    self.temp_dir = tempfile.mkdtemp()
    self.sample_sp = os.path.join(self.temp_dir, "test_sample.sp")
    with open(self.sample_sp, "w", encoding="utf-8") as f:
      f.write("""
import std.testing as t;

struct Parent {}

struct SuiteTest : Parent {
  var count: int;
}

impl t.TestCase for SuiteTest {
  var func set_up() {
    self.count = 5;
  }

  var func tear_down() {
    self.count = 0;
  }

  @test
  func test_suite_pass() {
    self.expect_eq(self.count, 5);
  }

  @test
  func test_suite_fail() {
    self.expect_eq(self.count, 999, "Expected 999");
    self.assert_eq(self.count, 999, "Fatal 999");
  }
}

@test
func test_standalone_pass() {
  t.assert_true(true);
}

@test
func test_standalone_fail() {
  t.expect_false(true, "Expected false");
  t.assert_false(true, "Fatal false");
}

func normal_function() {
  let x = 1;
}
""")

    self.fail_setup_sp = os.path.join(self.temp_dir, "test_fail_setup.sp")
    with open(self.fail_setup_sp, "w", encoding="utf-8") as f:
      f.write("""
import std.testing as t;

struct BadSetupTest {}

impl t.TestCase for BadSetupTest {
  func set_up() {
    t.assert_true(false, "Setup failed");
  }

  @test
  func test_dummy() {
    t.assert_true(true);
  }
}
""")

    self.syntax_error_sp = os.path.join(self.temp_dir, "bad_syntax.sp")
    with open(self.syntax_error_sp, "w", encoding="utf-8") as f:
      f.write("struct InvalidSyntax {")

    self.no_tests_sp = os.path.join(self.temp_dir, "no_tests.sp")
    with open(self.no_tests_sp, "w", encoding="utf-8") as f:
      f.write("func foo() { let x = 1; }")

  def tearDown(self):
    shutil.rmtree(self.temp_dir, ignore_errors=True)

  def test_find_sp_files(self):
    # File path
    files = find_sp_files(self.sample_sp)
    self.assertEqual(files, [self.sample_sp])

    # Directory path
    dir_files = find_sp_files(self.temp_dir)
    self.assertIn(self.sample_sp, dir_files)

    # Non-existent path
    with self.assertRaises(SystemExit):
      with suppress_output():
        find_sp_files(os.path.join(self.temp_dir, "non_existent"))

  def test_get_source_line(self):
    line1 = get_source_line(self.sample_sp, 2)
    self.assertEqual(line1, "import std.testing as t;")

    # Out of bounds
    line_out = get_source_line(self.sample_sp, 999)
    self.assertIsNone(line_out)

    # Invalid file
    line_inv = get_source_line(os.path.join(self.temp_dir, "invalid.sp"), 1)
    self.assertIsNone(line_inv)

  def test_discover_tests(self):
    ast = parse_ast(self.sample_sp)
    standalone, suites = discover_tests(ast)
    self.assertIn("test_standalone_pass", standalone)
    self.assertIn("test_standalone_fail", standalone)
    self.assertIn("SuiteTest", suites)
    self.assertIn("test_suite_pass", suites["SuiteTest"])
    self.assertIn("test_suite_fail", suites["SuiteTest"])

  def test_discover_tests_mandates_at_test_and_warns(self):
    warn_sp = os.path.join(self.temp_dir, "test_warnings.sp")
    with open(warn_sp, "w", encoding="utf-8") as f:
      f.write("""
import std.testing as t;

struct WarnSuite {}

impl t.TestCase for WarnSuite {
  @test
  func test_annotated() {}

  func test_unannotated_method() {}

  func helper_method() {}
}

@test
func test_annotated_standalone() {}

func test_unannotated_standalone() {}

func normal_helper() {}
""")
    ast = parse_ast(warn_sp)
    warnings: list[str] = []
    standalone, suites = discover_tests(ast, warnings=warnings)

    # Annotated tests are discovered
    self.assertEqual(standalone, ["test_annotated_standalone"])
    self.assertEqual(suites, {"WarnSuite": ["test_annotated"]})

    # Unannotated functions/methods prefixed with test_ trigger warnings
    self.assertEqual(len(warnings), 2)
    self.assertTrue(
        any("test_unannotated_standalone" in w for w in warnings)
    )
    self.assertTrue(
        any("WarnSuite.test_unannotated_method" in w for w in warnings)
    )
    # Non-test helpers do not trigger warnings
    self.assertFalse(any("helper_method" in w for w in warnings))
    self.assertFalse(any("normal_helper" in w for w in warnings))

  def test_at_test_conditional_compilation(self):
    # Normal transpile: @test function should be omitted
    out_normal = os.path.join(self.temp_dir, "normal.py")
    transpile_file(self.sample_sp, out_normal, target="python", test_mode=False, quiet=True)
    with open(out_normal, encoding="utf-8") as f:
      content = f.read()
    self.assertNotIn("def test_standalone_pass", content)
    self.assertNotIn("def test_suite_pass", content)
    self.assertIn("def normal_function", content)

    # Test transpile: @test function should be emitted
    out_test = os.path.join(self.temp_dir, "test_mode.py")
    transpile_file(self.sample_sp, out_test, target="python", test_mode=True, quiet=True)
    with open(out_test, encoding="utf-8") as f:
      content = f.read()
    self.assertIn("def test_standalone_pass", content)
    self.assertIn("def test_suite_pass", content)

  def test_run_tests_python_full(self):
    ast = parse_ast(self.sample_sp)
    standalone, suites = discover_tests(ast)

    with suppress_output():
      # Test passing filter
      passed, failed, _ = run_tests_python(
          self.sample_sp, standalone, suites, filter_pattern="pass"
      )
      self.assertGreater(passed, 0)
      self.assertEqual(failed, 0)

      # Test failing run
      passed, failed, _ = run_tests_python(self.sample_sp, standalone, suites)
      self.assertGreater(passed, 0)
      self.assertGreater(failed, 0)

  def test_run_tests_python_setup_failure(self):
    ast = parse_ast(self.fail_setup_sp)
    standalone, suites = discover_tests(ast)
    with suppress_output():
      passed, failed, _ = run_tests_python(self.fail_setup_sp, standalone, suites)
    self.assertEqual(passed, 0)
    self.assertGreater(failed, 0)

  def _make_lua_mock(self, returncode: int, stdout: str, passed: int, failed: int):
    import json

    def _side_effect(args, **_kwargs):
      runner_path = args[1]
      res_path = runner_path.replace(".runner.lua", ".result.json")
      with open(res_path, "w", encoding="utf-8") as fh:
        json.dump({"passed": passed, "failed": failed, "tests": []}, fh)
      return subprocess.CompletedProcess(
        args=args, returncode=returncode, stdout=stdout, stderr=""
      )

    return _side_effect

  def test_run_tests_lua_full(self):
    ast = parse_ast(self.sample_sp)
    standalone, suites = discover_tests(ast)

    mock_fn = self._make_lua_mock(0, "[ PASS ] test_pass", passed=1, failed=0)
    with patch("shutil.which", return_value="lua"), patch("subprocess.run", side_effect=mock_fn):
      with suppress_output():
        # Test passing filter (exercises line 407 filter skip)
        passed, failed, _ = run_tests_lua(
            self.sample_sp, standalone, suites, filter_pattern="nonexistent_filter"
        )
        self.assertEqual(failed, 0)
        self.assertEqual(passed, 1)

        # Test full run
        passed, failed, _ = run_tests_lua(self.sample_sp, standalone, suites)
        self.assertEqual(failed, 0)
        self.assertEqual(passed, 1)

  def test_run_tests_cli_facade(self):
    with suppress_output():
      # Test passing file run
      res_pass = run_tests(self.sample_sp, target="python", filter_pattern="pass")
      self.assertEqual(res_pass, 0)

      # Test file with no tests
      res_no_tests = run_tests(self.no_tests_sp, target="python")
      self.assertEqual(res_no_tests, 0)

      # Test syntax error file (should return 1)
      res_syntax = run_tests(self.syntax_error_sp, target="python")
      self.assertEqual(res_syntax, 1)

      # Test Lua target run with mocks
      mock_pass = self._make_lua_mock(0, "[ PASS ] test_pass", passed=1, failed=0)
      with patch("shutil.which", return_value="lua"), patch("subprocess.run", side_effect=mock_pass):
        res_lua_pass = run_tests(self.sample_sp, target="lua", filter_pattern="pass")
        self.assertEqual(res_lua_pass, 0)

        mock_fail = self._make_lua_mock(1, "[ FAIL ] test_fail", passed=0, failed=1)
        with patch("subprocess.run", side_effect=mock_fail):
          res_lua_fail = run_tests(self.sample_sp, target="lua")
          self.assertEqual(res_lua_fail, 1)

  def test_transpiler_edge_cases(self):
    # Test LuaTranspiler @test function filtering & declared_symbols
    lua_tr = LuaTranspiler(test_mode=False)
    fn_node = FuncDeclNode(
        name="my_test_fn",
        parameters=[],
        body=BlockNode([]),
        annotations=[AnnotationNode("test", None)],
    )
    lua_tr.visit_FuncDeclNode(fn_node)
    self.assertNotIn("function my_test_fn", lua_tr.get_output())

    lua_tr_test = LuaTranspiler(test_mode=True)
    lua_tr_test.visit_FuncDeclNode(fn_node)
    self.assertIn("my_test_fn", lua_tr_test.declared_symbols)

    # Test PythonTranspiler struct parent inheritance with test_base
    py_tr = PythonTranspiler(test_mode=True)
    py_tr.struct_traits["ChildStruct"] = {"TestCase"}
    struct_node = StructDeclNode(
        name="ChildStruct", fields=[], parent_names=["BaseStruct"]
    )
    py_tr.visit_StructDeclNode(struct_node)
    self.assertIn("class ChildStruct(BaseStruct, testing.TestCase):", py_tr.get_output())

  def test_unimported_testcase_trait_raises_error(self):
    unimported_sp = os.path.join(self.temp_dir, "unimported_testcase.txt")
    with open(unimported_sp, "w", encoding="utf-8") as f:
      f.write("""
struct UnimportedSuite {}

impl TestCase for UnimportedSuite {
  func test_something() {}
}
""")
    from sapphire.semantics.type_checker import TypeChecker
    with self.assertRaises(SemanticError):
      checker = TypeChecker(source_file_path=unimported_sp)
      ast = parse_ast(unimported_sp)
      checker.check(ast)

  def test_caret_alignment(self):
    """Verifies carets align exactly under the source code snippet.

    The header prefix is '  Line <N>:  ' (2 + 5 + len(N) + 3 = 10 + len(N) chars).
    The caret line prefix is '  ' + ' ' * (len(N) + 8) = 2 + len(N) + 8 = 10 + len(N) chars.
    So the first caret must land in the same column as the first character of the
    stripped source snippet.
    """
    import io
    import os as _os
    import sys
    from contextlib import redirect_stdout

    workspace_root = _os.path.abspath(
        _os.path.join(_os.path.dirname(__file__), "..", "..")
    )
    lib_dir = _os.path.join(workspace_root, "sapphire", "lib")
    if lib_dir not in sys.path:
      sys.path.insert(0, lib_dir)

    def _check_alignment(output: str):
      """Assert that every caret line is properly indented under its source line."""
      lines = output.splitlines()
      for i, line in enumerate(lines):
        # Identify source-line rows: '  Line <N>:  <code>'
        import re
        m = re.match(r"^  Line (\d+):  (.+)$", line)
        if m:
          lineno_str = m.group(1)
          code = m.group(2)
          expected_indent = 2 + len("Line ") + len(lineno_str) + len(":  ")
          if i + 1 < len(lines):
            caret_line = lines[i + 1]
            # Count leading spaces in caret line
            actual_indent = len(caret_line) - len(caret_line.lstrip(" "))
            self.assertEqual(
                actual_indent, expected_indent,
                f"Caret indent {actual_indent} != expected {expected_indent} "
                f"for line-number length {len(lineno_str)}.\n"
                f"  source line: {line!r}\n"
                f"  caret line:  {caret_line!r}"
            )
            # The caret line should consist only of spaces then carets
            stripped_carets = caret_line.lstrip()
            self.assertRegex(
                stripped_carets, r"^\^+$",
                f"Caret line contains unexpected characters: {caret_line!r}"
            )
            # Caret span should match the length of the code
            self.assertEqual(
                len(stripped_carets), len(code),
                f"Caret count {len(stripped_carets)} != code length {len(code)}"
            )

    # --- Python runner ---
    ast = parse_ast(self.sample_sp)
    standalone, suites = discover_tests(ast)
    buf = io.StringIO()
    with redirect_stdout(buf):
      run_tests_python(self.sample_sp, standalone, suites)
    _check_alignment(buf.getvalue())

    # --- Lua runner ---
    if find_lua_binary():
      buf_lua = io.StringIO()
      with redirect_stdout(buf_lua):
        run_tests_lua(self.sample_sp, standalone, suites)
      _check_alignment(buf_lua.getvalue())

  def test_failure_format_none_and_not_none_kinds(self):
    """Covers none/not_none failure kinds and generic kind via format_failure branches."""
    import io
    import os as _os
    import sys
    from contextlib import redirect_stdout
    from unittest.mock import patch

    workspace_root = _os.path.abspath(
        _os.path.join(_os.path.dirname(__file__), "..", "..")
    )
    lib_dir = _os.path.join(workspace_root, "sapphire", "lib")
    if lib_dir not in sys.path:
      sys.path.insert(0, lib_dir)

    from sapphire.code_gen.transpiler import transpile_file

    none_sp = _os.path.join(self.temp_dir, "test_none_kinds.sp")
    with open(none_sp, "w", encoding="utf-8") as f:
      f.write("""
import std.testing as t;
struct NoneKindTest {}
impl t.TestCase for NoneKindTest {
  @test
  func test_none_fail() {
    let x: int? = 42;
    self.expect_not_none(x);
  }
}
""")
    ast = parse_ast(none_sp)
    _standalone, _suites = discover_tests(ast)
    transpile_file(none_sp, target="python", test_mode=True, quiet=True)

    # Use a helper to test the formatting logic directly
    patched_py2 = _os.path.join(self.temp_dir, "none_direct.py")
    with open(patched_py2, "w") as f:
      f.write("""import std.testing as testing
class NoneKindTest(testing.TestCase):
  def __init__(self, *args, **kwargs):
    for k, v in kwargs.items():
      setattr(self, k, v)
  def test_none_fail(self):
    testing.expect_none(42)
    testing.expect_not_none(None)
_SP_LINE_MAP = {}
""")

    buf4 = io.StringIO()
    with redirect_stdout(buf4):
      with patch("sapphire.cli.test_runner.transpile_file", return_value=patched_py2):
        _passed4, failed4, _ = run_tests_python(
            none_sp, [], {"NoneKindTest": ["test_none_fail"]}
        )
    out4 = buf4.getvalue()

    self.assertIn("Expected:", out4)
    self.assertIn("Actual:", out4)
    self.assertGreater(failed4, 0)

  def test_failure_header_without_source_line(self):
    """Covers first_sp_line returning 0 (fallback walk fails) -> header without :LINE."""
    import io
    import os as _os
    import sys
    from contextlib import redirect_stdout
    from unittest.mock import patch

    workspace_root = _os.path.abspath(
        _os.path.join(_os.path.dirname(__file__), "..", "..")
    )
    lib_dir = _os.path.join(workspace_root, "sapphire", "lib")
    if lib_dir not in sys.path:
      sys.path.insert(0, lib_dir)

    from sapphire.code_gen.transpiler import transpile_file

    bare_sp = _os.path.join(self.temp_dir, "test_bare.sp")
    with open(bare_sp, "w", encoding="utf-8") as f:
      f.write("""
import std.testing as t;

@test
func test_bare_fail() {
  t.expect_eq(1, 2);
}
""")
    ast = parse_ast(bare_sp)
    standalone, suites = discover_tests(ast)

    out_py = transpile_file(bare_sp, target="python", test_mode=True, quiet=True)
    with open(out_py) as f:
      content = f.read()
    content_no_map = "\n".join(
        line for line in content.splitlines()
        if "_SP_LINE_MAP" not in line
    )
    patched_py = _os.path.join(self.temp_dir, "bare_no_map.py")
    with open(patched_py, "w") as f:
      f.write(content_no_map)

    buf = io.StringIO()
    with redirect_stdout(buf):
      with patch("sapphire.cli.test_runner.transpile_file", return_value=patched_py):
        _passed, failed, _ = run_tests_python(bare_sp, standalone, suites)
    out = buf.getvalue()

    self.assertIn("[ FAIL ] test_bare_fail (test_bare.sp)", out)
    self.assertNotIn("test_bare.sp:", out)
    self.assertGreater(failed, 0)

  def test_find_lua_binary_fallbacks(self):
    from sapphire.cli.test_runner import find_lua_binary
    with patch("shutil.which", return_value=None):
      with patch("pathlib.Path.is_file", return_value=True), patch("os.access", return_value=True):
        self.assertEqual(find_lua_binary(), "/opt/homebrew/bin/luajit")

      with patch("pathlib.Path.is_file", return_value=False):
        self.assertIsNone(find_lua_binary())

  def test_lua_runner_process_error_without_output(self):
    ast = parse_ast(self.sample_sp)
    standalone, suites = discover_tests(ast)
    mock_proc_crash = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="crash")
    with patch("shutil.which", return_value="lua"), patch("subprocess.run", return_value=mock_proc_crash):
      with suppress_output():
        passed, failed, _ = run_tests_lua(self.sample_sp, standalone, suites)
      self.assertEqual(passed, 0)
      self.assertEqual(failed, 1)

  def test_run_tests_directory_with_no_tests_across_files(self):
    empty_dir = tempfile.mkdtemp()
    try:
      f1 = os.path.join(empty_dir, "a.sp")
      f2 = os.path.join(empty_dir, "b.sp")
      with open(f1, "w") as f:
        f.write("let a = 1;")
      with open(f2, "w") as f:
        f.write("let b = 2;")
      with suppress_output():
        res = run_tests(empty_dir, target="python")
      self.assertEqual(res, 0)
    finally:
      shutil.rmtree(empty_dir, ignore_errors=True)

  def test_same_folder_module_import_lua(self):
    """Verifies that modules in subfolders importing sibling modules in the same folder run cleanly in Lua."""
    if not find_lua_binary():
      self.skipTest("Lua interpreter not found in PATH.")
    tmpdir = tempfile.mkdtemp()
    try:
      sp_dir = os.path.join(tmpdir, "sp")
      love_dir = os.path.join(sp_dir, "lib", "love2d")
      os.makedirs(love_dir)

      enums_sp = os.path.join(love_dir, "enums.sp")
      with open(enums_sp, "w") as f:
        f.write("export { DrawMode }\nenum DrawMode { Fill, Line }\n")

      graphics_sp = os.path.join(love_dir, "graphics.sp")
      with open(graphics_sp, "w") as f:
        f.write("import enums;\nexport { get_mode }\nfunc get_mode(): enums.DrawMode { return enums.DrawMode.Fill; }\n")

      util_test_sp = os.path.join(sp_dir, "util_test.sp")
      with open(util_test_sp, "w") as f:
        f.write("import lib.love2d.graphics;\nimport std.testing;\n@test\nfunc test_graphics() {\n  let m = graphics.get_mode();\n  testing.assert_eq(m as int, 0);\n}\n")

      with suppress_output():
        passed, failed, _logs = run_tests_lua(util_test_sp, ["test_graphics"], {})
      self.assertEqual(passed, 1)
      self.assertEqual(failed, 0)
    finally:
      shutil.rmtree(tmpdir, ignore_errors=True)

  def test_run_tests_python_with_local_lib_and_submodules(self):
    """Verifies run_tests_python isolates local lib/sub modules in a subprocess."""
    import sys
    tmpdir = tempfile.mkdtemp()
    try:
      lib_dir = os.path.join(tmpdir, "lib")
      sub_dir = os.path.join(tmpdir, "sub")
      os.makedirs(lib_dir)
      os.makedirs(sub_dir)

      sub_py = os.path.join(sub_dir, "helper.py")
      with open(sub_py, "w") as f:
        f.write("X = 1\n")

      test_sp = os.path.join(tmpdir, "my_test.sp")
      with open(test_sp, "w") as f:
        f.write("import std.testing;\n@test\nfunc test_simple() {\n  testing.assert_true(true);\n}\n")

      # Pre-populate parent sys.modules with sentinel entries; subprocess must
      # neither be affected by them nor mutate the parent process's sys.modules.
      sys.modules["lib.dummy"] = None
      sys.modules["sub.helper"] = None
      try:
        with suppress_output():
          passed, failed, _ = run_tests_python(test_sp, ["test_simple"], {})
        self.assertEqual(passed, 1)
        self.assertEqual(failed, 0)
        self.assertIn("lib.dummy", sys.modules)
        self.assertIn("sub.helper", sys.modules)
      finally:
        sys.modules.pop("lib.dummy", None)
        sys.modules.pop("sub.helper", None)
    finally:
      shutil.rmtree(tmpdir, ignore_errors=True)

  def test_std_testing_module_comprehensive(self):
    """Verifies std.testing TestCase methods, assertions, and soft/hard failures."""
    import sapphire.lib.std.testing as std_t
    from sapphire.lib.std.testing import TestContext, TestFailure

    ctx = TestContext("suite")
    std_t.set_active_context(ctx)

    tc = std_t.TestCase()
    tc.set_up()
    tc.func_set_up()

    # Successful assertions
    tc.assert_true(True)
    tc.assert_false(False)
    tc.assert_eq(10, 10)
    tc.assert_ne(10, 20)
    tc.assert_almost_eq(1.0, 1.000001)
    tc.assert_none(None)
    tc.assert_not_none(42)

    # Soft assertions (expect_*)
    tc.expect_true(True)
    tc.expect_false(False)
    tc.expect_eq("a", "a")
    tc.expect_ne("a", "b")
    tc.expect_almost_eq(2.0, 2.000001)
    tc.expect_none(None)
    tc.expect_not_none("val")

    self.assertEqual(len(ctx.failures), 0)

    # Soft failure recordings
    tc.expect_true(False, "msg")
    tc.expect_false(True, "msg")
    tc.expect_eq(1, 2, "msg")
    tc.expect_ne(1, 1, "msg")
    tc.expect_almost_eq(1.0, 2.0, msg="msg")
    tc.expect_none(42, "msg")
    tc.expect_not_none(None, "msg")
    self.assertEqual(len(ctx.failures), 7)

    # Hard failures (assert_* raise TestFailure)
    with self.assertRaises(TestFailure):
      tc.assert_true(False)
    with self.assertRaises(TestFailure):
      tc.assert_false(True)
    with self.assertRaises(TestFailure):
      tc.assert_eq(1, 2)
    with self.assertRaises(TestFailure):
      tc.assert_ne(1, 1)
    with self.assertRaises(TestFailure):
      tc.assert_almost_eq(1.0, 2.0)
    with self.assertRaises(TestFailure):
      tc.assert_none(100)
    with self.assertRaises(TestFailure):
      tc.assert_not_none(None)

    tc.tear_down()
    tc.func_tear_down()

  def test_artifact_cleanup_python(self):
    """Verifies that transpiled python files are cleaned up after runs."""
    sp_path = os.path.join(self.temp_dir, "cleanup_test.sp")
    with open(sp_path, "w", encoding="utf-8") as f:
      f.write("""import std.testing;
@test
func test_dummy() {
  testing.assert_true(true);
}
""")
    py_path = os.path.splitext(sp_path)[0] + ".py"
    with suppress_output():
      passed, failed, _ = run_tests_python(sp_path, ["test_dummy"], {})
    self.assertEqual(passed, 1)
    self.assertEqual(failed, 0)
    self.assertFalse(os.path.exists(py_path))

  def test_artifact_cleanup_lua(self):
    """Verifies that transpiled lua files and runners are cleaned up."""
    sp_path = os.path.join(self.temp_dir, "cleanup_lua_test.sp")
    with open(sp_path, "w", encoding="utf-8") as f:
      f.write("""import std.testing;
@test
func test_dummy() {
  testing.assert_true(true);
}
""")
    lua_path = os.path.splitext(sp_path)[0] + ".lua"
    map_path = lua_path + ".map"
    with suppress_output():
      passed, failed, _ = run_tests_lua(sp_path, ["test_dummy"], {})
    self.assertEqual(passed, 1)
    self.assertEqual(failed, 0)
    self.assertFalse(os.path.exists(lua_path))
    self.assertFalse(os.path.exists(map_path))

  def test_environment_restoration_python(self):
    """Verifies that sys.path and sys.modules are restored."""
    import sys
    orig_path = list(sys.path)
    sp_path = os.path.join(self.temp_dir, "env_test.sp")
    with open(sp_path, "w", encoding="utf-8") as f:
      f.write("""import std.testing;
@test
func test_env() {
  testing.assert_true(true);
}
""")
    with suppress_output():
      run_tests_python(sp_path, ["test_env"], {})
    self.assertEqual(sys.path, orig_path)
    test_mods = [m for m in sys.modules if m.startswith("sapphire_test_")]
    self.assertEqual(test_mods, [])

  def test_escape_lua_string(self):
    """Verifies _escape_lua_string normalizes backslashes and quotes."""
    from sapphire.cli.test_runner import _escape_lua_string
    self.assertEqual(
        _escape_lua_string(r"C:\Users\test\file.lua"),
        "C:/Users/test/file.lua",
    )
    self.assertEqual(
        _escape_lua_string('path"with"quotes'),
        'path\\"with\\"quotes',
    )

  def test_run_tests_json_output(self):
    """Verifies run_tests(..., json_output=True) emits valid JSON."""
    import io
    import json
    from contextlib import redirect_stdout

    from sapphire.cli.test_runner import run_tests

    sp_path = os.path.join(self.temp_dir, "json_sample_test.sp")
    with open(sp_path, "w", encoding="utf-8") as f:
      f.write("""import std.testing;
@test
func test_pass_case() {
  testing.expect_eq(2 + 2, 4);
}
@test
func test_fail_case() {
  testing.expect_eq(2 + 2, 5);
}
""")
    buf = io.StringIO()
    with redirect_stdout(buf):
      exit_code = run_tests(sp_path, target="python", json_output=True)
    self.assertEqual(exit_code, 1)
    payload = json.loads(buf.getvalue())
    self.assertFalse(payload["ok"])
    self.assertEqual(payload["target"], "python")
    self.assertEqual(payload["passed"], 1)
    self.assertEqual(payload["failed"], 1)
    self.assertEqual(len(payload["tests"]), 2)

  def test_build_python_search_paths_ordering_without_mutating_sys_path(self):
    """Verifies _build_python_search_paths prioritizes out_dir and leaves sys.path untouched."""
    import sys

    from sapphire.cli.test_runner import _build_python_search_paths

    orig_path = list(sys.path)
    out_dir = os.path.join(self.temp_dir, "out")
    paths = _build_python_search_paths(self.sample_sp, out_dir)
    self.assertEqual(sys.path, orig_path)
    self.assertEqual(paths[0], out_dir)
    self.assertIn(os.path.dirname(os.path.realpath(self.sample_sp)), paths)
    self.assertEqual(len(paths), len(set(paths)))

  def test_keyword_mangled_tests_execute_instead_of_false_pass(self):
    """Verifies Python-keyword-named @test methods and functions actually run."""
    kw_sp = os.path.join(self.temp_dir, "kw_test.sp")
    with open(kw_sp, "w", encoding="utf-8") as f:
      f.write("""import std.testing;
struct KwSuite {}
impl testing.TestCase for KwSuite {
  @test
  func assert() {
    self.assert_eq(1, 2);
  }
}
@test
func pass() {
  testing.assert_eq(1, 2);
}
""")
    ast = parse_ast(kw_sp)
    standalone, suites = discover_tests(ast)
    self.assertEqual(standalone, ["pass"])
    self.assertEqual(suites, {"KwSuite": ["assert"]})
    with suppress_output():
      passed, failed, _ = run_tests_python(kw_sp, standalone, suites)
    self.assertEqual(passed, 0)
    self.assertEqual(failed, 2)

  def test_discover_tests_merges_multiple_impl_blocks_and_matches_exact_testcase(self):
    multi_sp = os.path.join(self.temp_dir, "multi_impl_test.sp")
    with open(multi_sp, "w", encoding="utf-8") as f:
      f.write("""import std.testing;
trait NotATestCaseHelper { func helper(); }
struct MySuite {}
impl testing.TestCase for MySuite {
  @test func test_one() {}
}
impl testing.TestCase for MySuite {
  @test func test_two() {}
}
impl NotATestCaseHelper for MySuite {
  @test func helper() {}
}
""")
    ast = parse_ast(multi_sp)
    _, suites = discover_tests(ast)
    self.assertEqual(suites, {"MySuite": ["test_one", "test_two"]})

  def test_run_tests_love2d_routes_to_lua_backend(self):
    with patch("sapphire.cli.test_runner.run_tests_lua", return_value=(1, 0, [])) as mock_lua:
      with patch("sapphire.cli.test_runner.run_tests_python") as mock_py:
        with suppress_output():
          rc = run_tests(self.sample_sp, target="love2d")
        self.assertEqual(rc, 0)
        mock_lua.assert_called_once()
        mock_py.assert_not_called()

  def test_lua_mid_run_crash_after_pass_fails_and_preserves_stderr_in_json(self):
    import io
    import json
    from contextlib import redirect_stdout

    mock_proc = subprocess.CompletedProcess(
        args=[], returncode=1, stdout="[ PASS ] test_standalone_pass\n", stderr="lua fatal error\n"
    )
    buf = io.StringIO()
    with patch("shutil.which", return_value="lua"), patch("subprocess.run", return_value=mock_proc):
      with redirect_stdout(buf):
        rc = run_tests(self.sample_sp, target="lua", json_output=True)
    self.assertEqual(rc, 1)
    payload = json.loads(buf.getvalue())
    self.assertFalse(payload["ok"])
    self.assertEqual(payload["passed"], 1)
    self.assertEqual(payload["failed"], 1)
    self.assertTrue(any("lua fatal error" in e["message"] for e in payload["errors"]))

  def test_isolated_transpilation_preserves_existing_files_and_cleans_imports(self):
    helper_sp = os.path.join(self.temp_dir, "iso_helper.sp")
    with open(helper_sp, "w", encoding="utf-8") as f:
      f.write("export { val }\nlet val = 7;\n")
    test_sp = os.path.join(self.temp_dir, "iso_main_test.sp")
    with open(test_sp, "w", encoding="utf-8") as f:
      f.write(
          "import iso_helper;\n"
          "import std.testing;\n"
          "@test\n"
          "func test_val() {\n"
          "  testing.assert_eq(iso_helper.val, 7);\n"
          "}\n"
      )
    existing_py = os.path.join(self.temp_dir, "iso_main_test.py")
    with open(existing_py, "w", encoding="utf-8") as f:
      f.write("# pre-existing file\n")

    with suppress_output():
      passed, failed, _ = run_tests_python(test_sp, ["test_val"], {})
    self.assertEqual((passed, failed), (1, 0))
    # Pre-existing .py was untouched and helper.py was not leaked in source dir.
    with open(existing_py, encoding="utf-8") as f:
      self.assertEqual(f.read(), "# pre-existing file\n")
    self.assertFalse(os.path.exists(os.path.join(self.temp_dir, "iso_helper.py")))

  def test_teardown_failure_and_none_message_reported(self):
    import io
    from contextlib import redirect_stdout

    td_sp = os.path.join(self.temp_dir, "td_fail_test.sp")
    with open(td_sp, "w", encoding="utf-8") as f:
      f.write("""import std.testing as t;
struct TdSuite {}
impl t.TestCase for TdSuite {
  var func tear_down() {
    assert(false, "teardown boom");
  }
  @test
  func test_passing_body_but_broken_teardown() {
    self.assert_true(true);
  }
  @test
  func test_none_message() {
    let opt: int? = 5;
    self.expect_none(opt, "must be none");
  }
}
""")
    ast = parse_ast(td_sp)
    standalone, suites = discover_tests(ast)
    buf = io.StringIO()
    with redirect_stdout(buf):
      passed, failed, _ = run_tests_python(td_sp, standalone, suites)
    self.assertEqual(passed, 0)
    self.assertEqual(failed, 2)
    out = buf.getvalue()
    self.assertIn("Message:  must be none", out)
    self.assertIn("tear_down failed", out)

  def test_mangle_names_helpers(self):
    """Verifies _mangle_python_name and _mangle_lua_name."""
    from sapphire.cli.test_runner import (
      _mangle_lua_name,
      _mangle_python_name,
    )

    self.assertEqual(_mangle_python_name("main"), "main")
    self.assertEqual(_mangle_python_name("from"), "from_")
    self.assertEqual(_mangle_python_name("normal"), "normal")

    self.assertEqual(_mangle_lua_name("__init__"), "__init__")
    self.assertEqual(_mangle_lua_name("end"), "end_")
    self.assertEqual(_mangle_lua_name("normal"), "normal")

  def test_lua_test_harness_prioritizes_lib_and_lib_parent(self):
    """Verifies Lua test harness resolves sapphire/lib/* before workspace root."""
    from sapphire.cli.test_runner import _build_lua_test_harness
    from sapphire.semantics.module_resolver import find_sapphire_lib_dir

    harness = _build_lua_test_harness(
      self.sample_sp,
      os.path.join(self.temp_dir, "test_sample.lua"),
      [],
      {},
      None,
    )
    pkg_line = harness.splitlines()[0]
    lib_dir = os.path.abspath(find_sapphire_lib_dir())
    lib_parent = os.path.dirname(lib_dir)
    workspace_root = os.path.dirname(lib_parent)

    lib_idx = pkg_line.find(f"{lib_dir}/?.lua;")
    parent_idx = pkg_line.find(f"{lib_parent}/?.lua;")
    root_idx = pkg_line.find(f"{workspace_root}/?.lua;")

    self.assertGreaterEqual(lib_idx, 0)
    self.assertGreaterEqual(parent_idx, 0)
    self.assertGreaterEqual(root_idx, 0)
    self.assertLess(lib_idx, parent_idx)
    self.assertLess(parent_idx, root_idx)

  def test_structured_results_ignore_spoofed_stdout_and_preserve_parens_msg(
    self,
  ):
    """Verifies stdout '[ PASS ]' cannot spoof counts and user_message preserves parens."""
    import io
    import json
    from contextlib import redirect_stdout

    sp_file = os.path.join(self.temp_dir, "spoof_and_msg_test.sp")
    with open(sp_file, "w", encoding="utf-8") as f:
      f.write("""import std.testing as testing;

@test
func test_spoof_stdout() {
  print("[ PASS ] fake_test_1 (spoof_and_msg_test.sp)");
  print("[ FAIL ] fake_test_2 (spoof_and_msg_test.sp)");
  testing.expect_almost_eq(1.0, 2.0, 0.01, "delta (custom) note");
}
""")
    for target in ("python", "lua"):
      buf = io.StringIO()
      with redirect_stdout(buf):
        rc = run_tests(sp_file, target=target, json_output=True)
      self.assertEqual(rc, 1, f"target={target}")
      payload = json.loads(buf.getvalue())
      self.assertEqual(payload["passed"], 0, f"target={target}")
      self.assertEqual(payload["failed"], 1, f"target={target}")
      self.assertEqual(len(payload["tests"]), 1, f"target={target}")
      details = "\n".join(payload["tests"][0].get("details", []))
      self.assertIn("Message:  delta (custom) note", details, f"target={target}")

  def test_report_python_records_and_legacy_fallback(self):
    """Covers _report_python_test_results error kinds, legacy message parsing, and _parse_test_output_lines."""
    from sapphire.cli.test_runner import (
      _format_python_failure,
      _parse_test_output_lines,
      _report_python_test_results,
    )

    records: list[dict] = []
    payload = {
      "sp_line_map": {},
      "results": [
        {"label": "t_pass", "status": "pass"},
        {
          "label": "S.t_init",
          "status": "error",
          "error_kind": "instantiation",
          "message": "init boom",
        },
        {
          "label": "S.t_setup",
          "status": "error",
          "error_kind": "setup",
          "message": "setup boom",
        },
        {
          "label": "S.t_other",
          "status": "error",
          "error_kind": "other",
          "message": "other boom",
        },
        {
          "label": "t_err_only",
          "status": "fail",
          "failures": [],
          "err": "runtime crash",
        },
      ],
    }
    with suppress_output():
      passed, failed, logs = _report_python_test_results(
        self.sample_sp, payload, records_out=records
      )
    self.assertEqual((passed, failed), (1, 4))
    self.assertEqual(len(records), 5)
    self.assertTrue(any("init boom" in m for m in logs))

    legacy = _format_python_failure(
      {
        "kind": "eq",
        "expected": 1,
        "actual": 2,
        "message": "Expected 1, got 2 (custom msg)",
        "lineno": 0,
      },
      self.sample_sp,
      {},
    )
    self.assertIn("Message:  custom msg", legacy)

    parsed = _parse_test_output_lines(
      "[ PASS ] a (f.sp)\n[ FAIL ] b (f.sp)\n  Expected: 1\n  Actual: 2\n",
      "f.sp",
    )
    self.assertEqual(len(parsed), 2)
    self.assertEqual(parsed[1]["details"], ["Expected: 1", "Actual: 2"])

  def test_parallel_run_tests_and_prefilter(self):
    """Covers parallel multi-file execution (jobs=2) and non-test pre-filtering."""
    import io
    import json
    from contextlib import redirect_stdout

    from sapphire.cli.test_runner import (
      _file_may_contain_tests,
      _run_single_sp_file,
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
      sp_a = os.path.join(tmp_dir, "a_test.sp")
      sp_b = os.path.join(tmp_dir, "b_test.sp")
      sp_lib = os.path.join(tmp_dir, "helper.sp")
      for p, fn in ((sp_a, "test_a"), (sp_b, "test_b")):
        with open(p, "w", encoding="utf-8") as f:
          f.write(
            f"import std.testing as t;\n@test\nfunc {fn}() {{ t.assert_true(true); }}\n"
          )
      with open(sp_lib, "w", encoding="utf-8") as f:
        f.write("func add(a: int, b: int): int { return a + b; }\n")

      self.assertTrue(_file_may_contain_tests(sp_a))
      self.assertFalse(_file_may_contain_tests(sp_lib))

      # Direct worker helper check (ensures in-process coverage of helper paths)
      res = _run_single_sp_file((sp_a, "python", None, True, False, False))
      self.assertEqual(res[0], 1)
      self.assertEqual(res[1], 0)
      res_empty = _run_single_sp_file((sp_lib, "python", None, True, False, True))
      self.assertEqual(res_empty[0], 0)
      self.assertIn("No tests found", res_empty[5])

      # Parallel text mode
      out_buf = io.StringIO()
      with redirect_stdout(out_buf):
        rc = run_tests(tmp_dir, target="python", jobs=2)
      self.assertEqual(rc, 0)
      self.assertIn("2 passed, 0 failed", out_buf.getvalue())

      # Parallel JSON mode
      json_buf = io.StringIO()
      with redirect_stdout(json_buf):
        rc_json = run_tests(tmp_dir, target="python", json_output=True, jobs=2)
      self.assertEqual(rc_json, 0)
      payload = json.loads(json_buf.getvalue())
      self.assertTrue(payload["ok"])
      self.assertEqual(payload["passed"], 2)
      self.assertEqual(payload["failed"], 0)

  def test_lua_json_control_chars_and_premature_exit(self):
    import io
    import json
    from contextlib import redirect_stdout

    with tempfile.TemporaryDirectory() as tmp_dir:
      # TEST-1: control characters in failing assertion messages must escape cleanly
      ctrl_sp = os.path.join(tmp_dir, "ctrl_test.sp")
      with open(ctrl_sp, "w", encoding="utf-8") as f:
        f.write(
          "import std.testing as t;\n"
          "@test\n"
          'func test_ctrl() { t.assert_eq("a\\x07b", "ok"); }\n'
        )
      buf = io.StringIO()
      with redirect_stdout(buf):
        rc = run_tests(ctrl_sp, target="lua", json_output=True)
      self.assertEqual(rc, 1)
      payload = json.loads(buf.getvalue())
      self.assertFalse(payload["ok"])
      self.assertEqual(payload["failed"], 1)

      # TEST-2: os.exit(0) inside a Lua test must fail instead of silently passing
      exit_sp = os.path.join(tmp_dir, "exit_test.sp")
      with open(exit_sp, "w", encoding="utf-8") as f:
        f.write(
          "import std.os as os;\n"
          "@test\n"
          "func test_early_exit() { os.exit(0); }\n"
        )
      buf2 = io.StringIO()
      with redirect_stdout(buf2):
        rc2 = run_tests(exit_sp, target="lua", json_output=True)
      self.assertEqual(rc2, 1)
      payload2 = json.loads(buf2.getvalue())
      self.assertFalse(payload2["ok"])
      self.assertEqual(payload2["failed"], 1)

  def test_struct_and_proto_assert_eq_parity(self):
    import io
    from contextlib import redirect_stdout

    with tempfile.TemporaryDirectory() as tmp_dir:
      eq_sp = os.path.join(tmp_dir, "eq_parity_test.sp")
      with open(eq_sp, "w", encoding="utf-8") as f:
        f.write(
          "import std.testing as t;\n"
          "struct Point { let x: int; let y: int; }\n"
          "proto Unit { var hp: int; let atk: int; }\n"
          "@test\n"
          "func test_struct_and_proto_eq() {\n"
          "  t.assert_eq(Point { x = 1, y = 2 }, Point { x = 1, y = 2 });\n"
          "  t.assert_ne(Point { x = 1, y = 2 }, Point { x = 1, y = 3 });\n"
          "  t.expect_eq(Point { x = 4, y = 5 }, Point { x = 4, y = 5 });\n"
          "  var a = Arena();\n"
          "  let base = Unit { hp = 10, atk = 3 } in a;\n"
          "  let c1 = clone base { self.hp = 20; } in a;\n"
          "  let c2 = clone base { self.hp = 20; } in a;\n"
          "  let c3 = clone base { self.hp = 25; } in a;\n"
          "  t.assert_eq(c1, c2);\n"
          "  t.assert_ne(c1, c3);\n"
          "}\n"
        )
      for target in ("python", "lua"):
        buf = io.StringIO()
        with redirect_stdout(buf):
          rc = run_tests(eq_sp, target=target)
        self.assertEqual(rc, 0, f"Failed on {target}:\n{buf.getvalue()}")

  def test_find_sp_files_prunes_ignored_dirs(self):
    """Verifies find_sp_files skips .git, .venv, node_modules, build, dist."""
    from sapphire.cli.test_runner import find_sp_files

    with tempfile.TemporaryDirectory() as tmp_dir:
      good = os.path.join(tmp_dir, "src", "ok_test.sp")
      os.makedirs(os.path.dirname(good), exist_ok=True)
      with open(good, "w", encoding="utf-8") as fh:
        fh.write("func main() {}\n")
      for ignored in (".git", ".venv", "node_modules", "build", "dist"):
        bad = os.path.join(tmp_dir, ignored, "ignored_test.sp")
        os.makedirs(os.path.dirname(bad), exist_ok=True)
        with open(bad, "w", encoding="utf-8") as fh:
          fh.write("func main() {}\n")
      found = find_sp_files(tmp_dir)
      self.assertEqual(found, [good])

  def test_json_records_emitted_on_runner_crash_and_missing_lua(self):
    """Verifies --json emits failure records on Python crash and missing Lua."""
    import io
    import json
    from contextlib import redirect_stderr, redirect_stdout
    from unittest.mock import MagicMock, patch

    with tempfile.TemporaryDirectory() as tmp_dir:
      exit_sp = os.path.join(tmp_dir, "early_exit_test.sp")
      with open(exit_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "import std.os as os;\n"
          "@test\n"
          "func test_exit() { os.exit(0); }\n"
        )
      buf = io.StringIO()
      with redirect_stdout(buf):
        rc = run_tests(exit_sp, target="python", json_output=True)
      self.assertEqual(rc, 1)
      payload = json.loads(buf.getvalue())
      self.assertEqual(payload["failed"], 1)
      self.assertEqual(len(payload["tests"]), 1)
      self.assertEqual(payload["tests"][0]["status"], "fail")

      # Non-zero exit code after writing passing result_json
      ok_sp = os.path.join(tmp_dir, "ok_test.sp")
      with open(ok_sp, "w", encoding="utf-8") as fh:
        fh.write("@test\nfunc test_ok() {}\n")
      real_run = subprocess.run

      def _fake_nonzero_run(cmd, *args, **kwargs):
        res = real_run(cmd, *args, **kwargs)
        fake = MagicMock(
          returncode=2, stdout=res.stdout, stderr="boom after pass"
        )
        return fake

      buf2 = io.StringIO()
      err2 = io.StringIO()
      with (
        patch("sapphire.cli.test_runner.subprocess.run", _fake_nonzero_run),
        redirect_stdout(buf2),
        redirect_stderr(err2),
      ):
        rc2 = run_tests(ok_sp, target="python", json_output=True)
      self.assertEqual(rc2, 1)
      payload2 = json.loads(buf2.getvalue())
      self.assertEqual(payload2["failed"], 1)
      self.assertTrue(
        any(t["status"] == "fail" for t in payload2["tests"]),
        payload2["tests"],
      )

      # Missing Lua binary
      buf3 = io.StringIO()
      err3 = io.StringIO()
      with (
        patch("sapphire.cli.test_runner.find_lua_binary", return_value=None),
        redirect_stdout(buf3),
        redirect_stderr(err3),
      ):
        rc3 = run_tests(ok_sp, target="lua", json_output=True)
      self.assertEqual(rc3, 1)
      payload3 = json.loads(buf3.getvalue())
      self.assertEqual(payload3["failed"], 1)
      self.assertEqual(len(payload3["tests"]), 1)
      self.assertEqual(payload3["tests"][0]["status"], "fail")

  def test_phase4_lua_testcase_failures_keywords_parallel_and_panics(self):
    """Covers Lua TestCase hook failures, keyword @test, jobs=0/2, dedup, panics."""
    import io
    import json
    import shutil
    from contextlib import redirect_stderr, redirect_stdout

    with tempfile.TemporaryDirectory() as tmp:
      # 1. Empty dir (text & JSON) and missing path with json_output=True
      empty_dir = os.path.join(tmp, "empty")
      os.mkdir(empty_dir)
      buf_empty_txt = io.StringIO()
      with redirect_stdout(buf_empty_txt), redirect_stderr(io.StringIO()):
        self.assertEqual(run_tests(empty_dir, target="python"), 1)

      buf_empty_json = io.StringIO()
      with redirect_stdout(buf_empty_json), redirect_stderr(io.StringIO()):
        self.assertEqual(
          run_tests(empty_dir, target="python", json_output=True), 1
        )
      self.assertEqual(json.loads(buf_empty_json.getvalue())["tests"], [])

      buf_miss_json = io.StringIO()
      with redirect_stdout(buf_miss_json), redirect_stderr(io.StringIO()):
        rc_miss = run_tests(
          os.path.join(tmp, "does_not_exist.sp"),
          target="python",
          json_output=True,
        )
      self.assertEqual(rc_miss, 1)

      # 2. Multi-path deduplication + keyword-mangled @test + jobs=0
      kw_sp = os.path.join(tmp, "kw_test.sp")
      with open(kw_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "@test\nfunc end() {}\n"
          "@test\nfunc local() {}\n"
        )
      buf_dedup = io.StringIO()
      with redirect_stdout(buf_dedup):
        rc_d = run_tests(
          [kw_sp, kw_sp], target="python", json_output=True, jobs=0
        )
      self.assertEqual(rc_d, 0)
      dedup_payload = json.loads(buf_dedup.getvalue())
      self.assertEqual(dedup_payload["passed"], 2)

      # 3. Unhandled panic (assert(false)) source-mapped traceback (Python & Lua)
      panic_sp = os.path.join(tmp, "panic_test.sp")
      with open(panic_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "@test\n"
          "func test_boom() {\n"
          '  assert(false, "kaboom_msg");\n'
          "}\n"
        )
      buf_py_p = io.StringIO()
      with redirect_stdout(buf_py_p), redirect_stderr(io.StringIO()):
        rc_py_p = run_tests(panic_sp, target="python")
      self.assertEqual(rc_py_p, 1)
      self.assertIn("kaboom_msg", buf_py_p.getvalue())

      lua_bin = shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
      if lua_bin:
        buf_lua_kw = io.StringIO()
        with redirect_stdout(buf_lua_kw):
          rc_lk = run_tests(
            [kw_sp, kw_sp], target="lua", json_output=True, jobs=2
          )
        self.assertEqual(rc_lk, 0)
        self.assertEqual(json.loads(buf_lua_kw.getvalue())["passed"], 2)

        buf_lua_p = io.StringIO()
        with redirect_stdout(buf_lua_p), redirect_stderr(io.StringIO()):
          rc_lua_p = run_tests(panic_sp, target="lua")
        self.assertEqual(rc_lua_p, 1)
        self.assertIn("kaboom_msg", buf_lua_p.getvalue())

        # Lua TestCase set_up / tear_down failures
        hooks_sp = os.path.join(tmp, "hooks_fail_test.sp")
        with open(hooks_sp, "w", encoding="utf-8") as fh:
          fh.write(
            "import std.testing;\n"
            "struct BadSetup { var x: int = 0; }\n"
            "impl testing.TestCase for BadSetup {\n"
            '  var func set_up() { assert(false, "setup_boom"); }\n'
            "  @test\n"
            "  func test_a() {}\n"
            "}\n"
            "struct BadTeardown { var x: int = 0; }\n"
            "impl testing.TestCase for BadTeardown {\n"
            '  var func tear_down() { assert(false, "teardown_boom"); }\n'
            "  @test\n"
            "  func test_b() {}\n"
            "}\n"
          )
        buf_hooks = io.StringIO()
        with redirect_stdout(buf_hooks), redirect_stderr(io.StringIO()):
          rc_h = run_tests(hooks_sp, target="lua", json_output=True)
        self.assertEqual(rc_h, 1)
        hp = json.loads(buf_hooks.getvalue())
        self.assertEqual(hp["failed"], 2)

  def test_named_testing_assertion_args_cross_backend_parity(self):
    """Named/reordered/skipped-optional testing args work identically on Python & Lua."""
    import io
    import json
    from contextlib import redirect_stderr, redirect_stdout

    from sapphire.code_gen.transpiler import transpile_file

    with tempfile.TemporaryDirectory() as tmp:
      pass_sp = os.path.join(tmp, "named_pass_test.sp")
      with open(pass_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "import std.testing;\n"
          "struct S { var v: float; }\n"
          "impl testing.TestCase for S {\n"
          "  var func set_up() { self.v = 1.005; }\n"
          "  @test\n"
          "  func test_tc_named() {\n"
          '    self.assert_almost_eq(1.0, self.v, epsilon = 0.01, msg = "ok");\n'
          '    self.expect_almost_eq(1.0, 1.000001, msg = "default eps");\n'
          "  }\n"
          "}\n"
          "func push_get(var seq: [int], n: int): int {\n"
          "  seq.push(n);\n"
          "  return n;\n"
          "}\n"
          "@test\n"
          "func test_reordered_and_epsilon_zero() {\n"
          "  testing.assert_almost_eq(1.0, 1.0, epsilon = 0.0);\n"
          "  testing.assert_eq(expected = 2, actual = 2);\n"
          '  testing.assert_true(msg = "ok", cond = true);\n'
          "  var seq: [int] = [];\n"
          "  testing.assert_ne(expected = push_get(seq, 10), actual = push_get(seq, 20));\n"
          "  testing.assert_eq(seq[0], 10);\n"
          "  testing.assert_eq(seq[1], 20);\n"
          "}\n"
        )

      fail_sp = os.path.join(tmp, "named_fail_test.sp")
      with open(fail_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "import std.testing;\n"
          "@test\n"
          "func test_reordered_bool_fails() {\n"
          '  testing.assert_true(msg = "must fail", cond = false);\n'
          "}\n"
          "@test\n"
          "func test_skipped_epsilon_failure_message() {\n"
          '  testing.expect_almost_eq(1.0, 2.0, msg = "custom note");\n'
          "}\n"
          "@test\n"
          "func test_epsilon_zero_rejects_tiny_delta() {\n"
          "  testing.assert_almost_eq(1.0, 1.0000001, epsilon = 0.0);\n"
          "}\n"
        )

      # Verify Lua lowers reordered impure calls without FNEW IIFE closures.
      lua_out = os.path.join(tmp, "named_pass_test.lua")
      transpile_file(pass_sp, lua_out, target="lua", test_mode=True, quiet=True)
      with open(lua_out, encoding="utf-8") as fh:
        lua_code = fh.read()
      self.assertIn("expect_almost_eq(1.0, 1.000001, nil,", lua_code)
      self.assertNotIn("(function() local _f = testing.assert_ne", lua_code)

      for target in ("python", "lua"):
        buf_ok = io.StringIO()
        with redirect_stdout(buf_ok):
          rc_ok = run_tests(pass_sp, target=target)
        self.assertEqual(rc_ok, 0, f"{target} pass failed:\n{buf_ok.getvalue()}")

        buf_fail = io.StringIO()
        with redirect_stdout(buf_fail), redirect_stderr(io.StringIO()):
          rc_fail = run_tests(fail_sp, target=target, json_output=True)
        self.assertEqual(rc_fail, 1, f"{target} fail unexpectedly passed")
        payload = json.loads(buf_fail.getvalue())
        self.assertEqual(payload["failed"], 3)
        by_name = {t["name"].split(" ")[0]: t for t in payload["tests"]}
        self.assertEqual(by_name["test_reordered_bool_fails"]["status"], "fail")
        details_text = "\n".join(
          by_name["test_skipped_epsilon_failure_message"].get("details", [])
        )
        self.assertIn("custom note", details_text)
        self.assertEqual(
          by_name["test_epsilon_zero_rejects_tiny_delta"]["status"], "fail"
        )


if __name__ == "__main__":
  unittest.main()
