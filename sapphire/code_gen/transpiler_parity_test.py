"""Structural parity tests for Sapphire transpiler backends.

Verifies that all concrete transpiler backends (Python and Lua) remain
structurally symmetric with each other and fully cover every visitable AST
node class. These tests act as a compile-time-style tripwire: adding a new
AST node or visitor to one backend without updating the other will cause an
immediate failure here, long before any semantic regression appears in
production.
"""

import inspect
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

from antlr4 import CommonTokenStream, InputStream

import sapphire.parser.ast as ast_module
from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.python_transpiler import PythonTranspiler
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.type_checker import TypeChecker

# AST node classes that are never dispatched to via the visit_* protocol.
# These are either abstract base nodes, purely structural container nodes,
# or internal nodes whose parent visitor handles them directly.
_EXCLUDED_NODES = {
    # Abstract / marker bases
    "ASTNode",
    "TypeNode",
    "DeclNode",
    "StmtNode",
    "ExprNode",
    # Type annotation nodes (handled inline, never visited standalone)
    "BasicTypeNode",
    "OptionalTypeNode",
    "ArrayTypeNode",
    "MapTypeNode",
    "FunctionTypeNode",
    # Annotation node (processed as an attribute of other nodes)
    "AnnotationNode",
    # Sub-nodes consumed by their parent visitor
    "ParameterNode",
    "ArgumentNode",
    "LambdaParamNode",
    "LambdaCaptureNode",
    "ExportSpecifierNode",
    "HeaderBindingNode",
    "EnumMemberNode",
    "TraitMemberNode",
    "ImplBlockNode",
    "MatchCaseNode",
    "MapEntryNode",
    # Program root (entry-point; handled by transpile(), not visit())
    "ProgramNode",
}


class VisitorParityTest(unittest.TestCase):
  """Ensures both transpiler backends expose an identical set of AST visitors.

  Two invariants are enforced:

  1. **Parity** — the set of `visit_*` methods on `PythonTranspiler` and
     `LuaTranspiler` must be exactly equal. Any method present in one but
     absent from the other indicates a feature that has drifted out of sync.

  2. **Coverage** — every concrete, visitable `*Node` class defined in
     `parser.ast` must have a corresponding `visit_*` method on *both*
     transpilers. This catches the case where a brand-new AST node is added
     to the grammar but neither backend is updated.
  """

  def test_visitor_method_parity(self):
    """Both transpilers must expose exactly the same set of visit_* methods."""
    py_visitors = {m for m in dir(PythonTranspiler) if m.startswith("visit_")}
    lua_visitors = {m for m in dir(LuaTranspiler) if m.startswith("visit_")}

    self.assertEqual(
        py_visitors,
        lua_visitors,
        "\nVisitor parity mismatch between PythonTranspiler and LuaTranspiler!"
        f"\n  Python-only : {sorted(py_visitors - lua_visitors)}"
        f"\n  Lua-only    : {sorted(lua_visitors - py_visitors)}",
    )

  def test_all_ast_nodes_have_visitors(self):
    """Every visitable *Node class must have a visitor on both transpilers."""
    all_node_names = {
        name
        for name, obj in inspect.getmembers(ast_module, inspect.isclass)
        if (name.endswith("Node") and
            issubclass(obj, ast_module.ASTNode) and
            name not in _EXCLUDED_NODES)
    }

    missing_py = []
    missing_lua = []
    for node_name in sorted(all_node_names):
      visitor = f"visit_{node_name}"
      if not hasattr(PythonTranspiler, visitor):
        missing_py.append(visitor)
      if not hasattr(LuaTranspiler, visitor):
        missing_lua.append(visitor)

    self.assertFalse(
        missing_py,
        f"PythonTranspiler is missing visitors for: {missing_py}",
    )
    self.assertFalse(
        missing_lua,
        f"LuaTranspiler is missing visitors for: {missing_lua}",
    )


class SemanticParityTest(unittest.TestCase):
  """Ensures runtime execution parity across Python and Lua backends."""

  def _execute_both(self, source: str, fn_name: str):
    """Executes fn_name in both Python and Lua backends and returns (py_result, lua_result)."""
    from sapphire.parser.parse_utils import parse_source as parse_sll_ll

    # 1. Python execution
    ast_py = ASTBuilder().visit(parse_sll_ll(source).tree)
    TypeChecker().check(ast_py)
    py_code = PythonTranspiler(test_mode=True).transpile(ast_py)
    lib_path = str(pathlib.Path(__file__).parent.parent / "lib")
    added_lib = lib_path not in sys.path
    if added_lib:
      sys.path.insert(0, lib_path)
    try:
      ctx = {}
      exec(py_code, ctx)  # pylint: disable=exec-used
      py_result = ctx[fn_name]()
    finally:
      if added_lib and lib_path in sys.path:
        sys.path.remove(lib_path)

    # 2. Lua execution
    lua_bin = (
        shutil.which("lua")
        or shutil.which("luajit")
        or shutil.which("lua5.1")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found in PATH.")

    ast_lua = ASTBuilder().visit(parse_sll_ll(source).tree)
    TypeChecker().check(ast_lua)
    lua_code = LuaTranspiler(test_mode=True).transpile(ast_lua)
    lib_path = str(pathlib.Path(__file__).parent.parent / "lib")

    driver = (
        f"package.path = \"{lib_path}/?.lua;{lib_path}/?/init.lua;\" .. package.path\n"
        "local __mod = (function()\n"
        f"{lua_code}\n"
        "end)()\n"
        f"local fn = (__mod and __mod.{fn_name}) or {fn_name}\n"
        "print(tostring(fn()))\n"
    )

    with tempfile.NamedTemporaryFile(
        suffix=".lua", mode="w", delete=False, encoding="utf-8"
    ) as tmp:
      tmp.write(driver)
      tmp_path = tmp.name

    try:
      proc = subprocess.run(
          [lua_bin, tmp_path],
          capture_output=True, text=True, timeout=10,
      )
      if proc.returncode != 0:
        self.fail(f"Lua execution failed for {fn_name}: {proc.stderr.strip()}")
      raw = proc.stdout.strip()
      if raw == "true":
        lua_result = True
      elif raw == "false":
        lua_result = False
      elif raw == "nil":
        lua_result = None
      else:
        try:
          lua_result = int(raw)
        except ValueError:
          try:
            lua_result = float(raw)
          except ValueError:
            lua_result = raw
    finally:
      os.unlink(tmp_path)

    return py_result, lua_result

  def test_global_var_mutation_parity(self):
    """Verifies functions mutating global variables execute identically without UnboundLocalError."""
    code = """
    var count: int = 10;
    @test
    func test_inc(): int {
      count = count + 5;
      return count;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_inc")
    self.assertEqual(py_val, 15)
    self.assertEqual(lua_val, 15)

  def test_optional_boolean_false_preservation(self):
    """Verifies accessing an optional boolean field that is false preserves false across backends."""
    code = """
    struct Toggle {
      let is_enabled: bool;
    }
    @test
    func test_false(): bool {
      let t: Toggle? = Toggle { is_enabled = false };
      let res = t?.is_enabled;
      return res == false;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_false")
    self.assertEqual(py_val, True)
    self.assertEqual(lua_val, True)

  def test_optional_chaining_single_evaluation(self):
    """Verifies that optional property access evaluates side-effecting receivers exactly once."""
    code = """
    struct Holder {
      var value: int;
    }
    var eval_count: int = 0;
    func get_holder(): Holder? {
      eval_count = eval_count + 1;
      return Holder { value = 42 };
    }
    @test
    func test_single_eval(): int {
      let v = get_holder()?.value;
      return eval_count;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_single_eval")
    self.assertEqual(py_val, 1)
    self.assertEqual(lua_val, 1)

  def test_arena_return_expression_order(self):
    """Verifies that arena fields can be returned without premature arena teardown."""
    code = """
    proto Item {
      var value: int;
    }
    @test
    func test_arena_return(): int {
      var arena = Arena();
      let item = Item { value = 99 } in arena;
      return item.value;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_arena_return")
    self.assertEqual(py_val, 99)
    self.assertEqual(lua_val, 99)

  def test_inherited_struct_destructor_and_positional_super_init(self):
    """Verifies Child.__del__ runs auto-teardown on Parent.__del__ and positional Parent.__init__."""
    code = """
    var teardown_order: int = 0;
    struct Parent {
      var p_val: int;
    }
    impl Parent {
      func __init__(v: int) {
        self.p_val = v;
      }
      func __del__() {
        teardown_order = teardown_order * 10 + 1;
      }
    }
    struct Child: Parent {
      var c_val: int;
    }
    impl Child {
      func __init__(v: int): Parent(v) {
        self.c_val = v + 1;
      }
      func __del__() {
        teardown_order = teardown_order * 10 + 2;
      }
    }
    @test
    func test_inherited_del(): int {
      {
        let c = Child(10);
      }
      return teardown_order;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_inherited_del")
    self.assertEqual(py_val, 21)
    self.assertEqual(lua_val, 21)

  def test_global_mutation_with_map_loop_if_let_and_guard(self):
    """Verifies global var tracking with map loops, if-let, and guard-let."""
    code = """
    var g_sum: int = 0;
    @test
    func test_globals(): int {
      let m: [String: int] = {"a": 1, "b": 2};
      for k, v in m {
        g_sum = g_sum + v;
      }
      let opt: int? = 10;
      if let x ?= opt {
        g_sum = g_sum + x;
      }
      guard let y ?= opt else {
        return -1;
      }
      g_sum = g_sum + y;
      return g_sum;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_globals")
    self.assertEqual(py_val, 23)
    self.assertEqual(lua_val, 23)

  def test_guard_var_in_place_mutation_and_nll_unfreeze(self):
    """Verifies guard var mutates in-place and unfreezes after last use."""
    code = """
    struct Enemy {
      var x: int = 0;
    }
    impl Enemy {
      var func step(nx: int) {
        self.x = nx;
      }
    }
    struct Controller {
      var active_enemy: Enemy? = none;
      var turn_cleared: bool = false;
    }
    impl Controller {
      var func clear_turn() {
        self.turn_cleared = true;
      }
      var func set_enemy(target: Enemy?) {
        self.active_enemy = copy target;
      }
      var func advance_and_read(): int {
        guard var e ?= self.active_enemy else {
          return -1;
        }
        e.step(7);
        self.clear_turn();
        if let updated ?= self.active_enemy {
          let res = updated.x;
          self.set_enemy(none);
          return res;
        }
        return -2;
      }
    }
    @test
    func test_guard_var_nll(): int {
      var ctrl = Controller { active_enemy = Enemy { x = 1 } };
      let res = ctrl.advance_and_read();
      if ctrl.turn_cleared && ctrl.active_enemy == none {
        return res;
      }
      return -3;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_guard_var_nll")
    self.assertEqual(py_val, 7)
    self.assertEqual(lua_val, 7)

  def test_container_get_mutable_unwrap_writeback_parity(self):
    """Verifies if var / guard var on map.get() and arr.get() mutate in-place."""
    code = """
    @test
    func test_container_get_unwrap(): int {
      var counts: [String: int] = {"hits": 4};
      if var count ?= counts.get("hits") {
        count += 3;
      }

      var grid: [int: [int: bool]] = {2: {3: true, 4: true}};
      guard var row ?= grid.get(2) else {
        return -1;
      }
      row.remove(3);

      var nums: [int] = [10, 20];
      if var n ?= nums.get(1) {
        n = 25;
      }

      let has_3 = grid[2].contains(3);
      if !has_3 {
        return counts["hits"] + nums[1];
      }
      return -2;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_container_get_unwrap")
    self.assertEqual(py_val, 32)
    self.assertEqual(lua_val, 32)

  def test_all_e2e_tests_have_expectations(self):
    """Ensures every @test function in testing/e2e/*_test.sp is in EXPECTATIONS."""
    import re

    from testing.e2e._expectations import EXPECTATIONS

    e2e_dir = pathlib.Path(__file__).resolve().parent.parent.parent / "testing" / "e2e"
    missing = {}
    for path in sorted(e2e_dir.glob("*_test.sp")):
      text = path.read_text(encoding="utf-8")
      fns = re.findall(r"^@test\s+func\s+(\w+)\s*\(", text, flags=re.MULTILINE)
      registered = set(EXPECTATIONS.get(path.name, {}).keys())
      unregistered = [fn for fn in fns if fn not in registered]
      if unregistered:
        missing[path.name] = unregistered
    self.assertEqual(
        missing, {},
        f"Unregistered @test functions in testing/e2e/: {missing}",
    )

  def test_optional_array_and_map_none_elements_parity(self):
    """Verifies [T?] arrays and [K: V?] maps preserve none elements identically in Python and Lua."""
    code = """
    @test
    func test_opt_collections(): int {
      var arr: [int?] = [10, none, 30, none];
      arr.push(none);
      arr.push(50);
      let popped = arr.pop();
      var sum = 0;
      var nones = 0;
      for item in arr {
        if let v ?= item {
          sum += v;
        } else {
          nones += 1;
        }
      }
      let has_none = arr.contains(none);
      let s0 = arr.size();

      var m: [String: int?] = {"a": 1, "b": none};
      m["c"] = none;
      let ms = m.size();
      let has_b = m.contains("b");
      let bv = m["b"] ?? 7;

      if has_none && has_b && popped == 50 {
        return sum + nones * 100 + s0 * 1000 + ms * 10000 + bv;
      }
      return -1;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_opt_collections")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, 40 + 300 + 5000 + 30000 + 7)

  def test_optional_defaults_and_struct_proto_none_overrides_parity(self):
    """Verifies explicit none overrides defaults in functions, constructors, structs, and protos."""
    code = """
    func greet(name: String? = "World", title: String? = "Dr"): String {
      let n = name ?? "NONE";
      let t = title ?? "NOTITLE";
      return t + ":" + n;
    }

    struct OptBox {
      var a: int?;
      var b: int;
    }
    impl OptBox {
      func __init__(a: int? = 99, b: int = 1) {
        self.a = a;
        self.b = b;
      }
    }

    struct Config {
      var name: String? = "default";
    }

    proto Node {
      var tag: String? = "base";
    }

    @test
    func test_none_overrides(): String {
      let g1 = greet();
      let g2 = greet(none);
      let g3 = greet(title = "Ms");
      let g4 = greet(none, none);

      let b1 = OptBox(none, 42);
      let b2 = OptBox(b = 7);
      let cfg = Config { name = none };

      var arena = Arena();
      let p = Node {} in arena;
      var c = clone p in arena;
      c.tag = none;

      let s_b1 = String.from(b1.a ?? -1) + "," + String.from(b1.b);
      let s_b2 = String.from(b2.a ?? -1) + "," + String.from(b2.b);
      let s_cfg = cfg.name ?? "NIL";
      let s_p = p.tag ?? "NIL";
      let s_c = c.tag ?? "NIL";
      return g1 + "|" + g2 + "|" + g3 + "|" + g4 + "|" + s_b1 + "|" + s_b2 + "|" + s_cfg + "|" + s_p + "|" + s_c;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_none_overrides")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
        py_val,
        "Dr:World|Dr:NONE|Ms:World|NOTITLE:NONE|-1,42|99,7|NIL|base|NIL",
    )

  def test_cow_proxy_and_smart_ref_collections_and_raii_parity(self):
    """Verifies CoW proxy collections, Ref/SharedRef collections, SharedRef(Ref(false)), and WeakRef expiry."""
    code = """
    var destroyed: int = 0;

    struct Tracked {
      var id: int;
    }
    impl Tracked {
      func __del__() {
        destroyed += self.id;
      }
    }

    proto Bag {
      var items: [int] = [1, 2];
      var scores: [String: int] = {"a": 10};
    }

    @test
    func test_cow_and_refs(): int {
      var arena = Arena();
      let p = Bag {} in arena;
      var c = clone p in arena;
      c.items.push(3);
      c.scores.insert("b", 20);
      c.scores.remove("a");

      let p_sz = p.items.size();
      let c_sz = c.items.size();
      let p_has_a = p.scores.get("a") ?? 0;
      let c_has_a = c.scores.get("a") ?? 0;
      let c_b = c.scores.get("b") ?? 0;

      let r_arr = Ref([10, 20, 30]);
      let r_map = Ref({"k": 5});
      let r_bool = Ref(false);
      let s_bool = SharedRef(move r_bool);

      var weak: WeakRef<Tracked>? = none;
      var alive_before = 0;
      {
        let sr1 = SharedRef(Tracked { id = 7 });
        let sr2 = sr1.share();
        weak = sr1.downgrade();
        if let up ?= weak?.upgrade() {
          alive_before = up.id;
        }
      }
      var alive_after = 0;
      if let up2 ?= weak?.upgrade() {
        alive_after = up2.id;
      }

      if p_sz == 2 && c_sz == 3 && p_has_a == 10 && c_has_a == 0 && c_b == 20 && alive_after == 0 {
        return r_arr.size() + r_map.size() + r_arr[1] + alive_before + destroyed * 100;
      }
      return -1;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_cow_and_refs")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, 3 + 1 + 20 + 7 + 700)

  def test_structural_equality_and_value_copy_semantics_parity(self):
    """Verifies structural ==/!= on arrays/maps and shallow value copy on assignment."""
    code = """
    struct Point {
      var x: int = 0;
      var y: int = 0;
    }

    @test
    func test_val_semantics(): int {
      var a1 = [1, 2, 3];
      var a2 = copy a1;
      let eq1 = (a1 == a2);
      a2[0] = 99;
      let neq1 = (a1 != a2);

      var m1 = {"k": 10};
      var m2 = copy m1;
      let eq2 = (m1 == m2);
      m2["k"] = 20;
      let neq2 = (m1 != m2);

      var p1 = Point { x = 5, y = 6 };
      var p2 = copy p1;
      p2.x = 50;

      if eq1 && neq1 && eq2 && neq2 {
        return a1[0] + m1["k"] + p1.x + p2.x;
      }
      return -1;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_val_semantics")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, 1 + 10 + 5 + 50)

  def test_casts_utf8_strings_and_enum_from_parity(self):
    """Verifies casts, UTF-8 String helpers, strict to_int/to_float, and Enum.from order."""
    code = """
    enum Mix {
      First = "Second",
      Second = "Other"
    }

    enum AutoStr {
      Alpha,
      Beta = "B"
    }

    @test
    func test_casts_and_strings(): int {
      let b0 = 0 as bool;
      let b1 = 1 as bool;
      let i_neg = -3.9 as int;
      let f_true = true as float;
      let i_false = false as int;
      let opt_i: int? = 5 as int?;

      let u = "café";
      let u_sz = u.size();
      let u_sl = u.slice(-1);
      let f_neg = "abc".find("b", -2) ?? -1;
      let f_emp_rev = "abc".find("", reverse = true) ?? -1;
      let stripped = "abc".strip("");
      let bad_i = "3.14".to_int() ?? -9;
      let bad_f = "0x10".to_float() ?? -9.0;

      let m_val = Mix.from("Second");
      let auto_a = AutoStr.Alpha;

      if !b0 && b1 && i_neg == -3 && f_true == 1.0 && i_false == 0
         && opt_i == 5 && u_sz == 4 && u_sl == "é" && f_neg == 1
         && f_emp_rev == 3 && stripped == "abc" && bad_i == -9
         && bad_f == -9.0 && m_val == Mix.First && auto_a == AutoStr.from("Alpha") {
        return 1;
      }
      return 0;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_casts_and_strings")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, 1)

  def test_dead_code_after_terminators_and_multi_return_raii_parity(self):
    """Verifies dead code after return/break/continue, multi-return with RAII, and bounded multi-yield match."""
    code = """
    var del_count: int = 0;

    struct Guard {
      var id: int;
    }
    impl Guard {
      func __del__() {
        del_count += 1;
      }
    }

    func pair_vals(): int, int? {
      return 11, none;
    }

    func with_raii_multi(): int, int? {
      let g = Guard { id = 1 };
      return pair_vals();
      let dead = 99;
    }

    @test
    func test_terminators_and_multi(): int {
      var acc = 0;
      for i in range(5) {
        if i == 1 {
          continue;
          acc += 100;
        }
        if i == 3 {
          break;
          acc += 200;
        }
        acc += i;
      }
      let a, b = with_raii_multi();
      let no_int: int? = none;
      let opt_one: int? = 1;
      let x, y = match a {
        11 -> { yield 20, no_int; },
        ... -> { yield 0, opt_one; }
      };
      return acc + a + (b ?? 5) + x + (y ?? 3) + del_count * 100;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_terminators_and_multi")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, 2 + 11 + 5 + 20 + 3 + 100)

  def test_lambda_clone_guard_and_diamond_raii_parity(self):
    """Verifies lambda return RAII isolation, clone RAII cleanup, guard/if-cond RAII, and diamond __del__."""
    code = """
    var log: [String] = [];

    struct Base {}
    impl Base {
      func __del__() {
        log.push("Base");
      }
    }
    struct Left: Base {}
    struct Right: Base {}
    struct Diamond: Left, Right {}

    struct Res {
      var tag: String;
    }
    impl Res {
      func __del__() {
        log.push(self.tag);
      }
    }

    proto P {
      var x: int = 1;
    }

    func make_opt_res(tag: String): Res? {
      return Res { tag = tag };
    }

    func test_guard_raii(): int {
      guard let r ?= make_opt_res("G") else {
        return 0;
      }
      return 1;
    }

    @test
    func test_raii_edge_cases(): String {
      {
        let outer = Res { tag = "Outer" };
        let fn = (x: int) -> int {
          return x + 1;
        };
        let v = fn(10);
        log.push("AfterLam:" + String.from(v));
      }
      {
        var arena = Arena();
        let p = P {} in arena;
        let c = clone p {
          let tmp = Res { tag = "CloneTmp" };
          self.x = 2;
        } in arena;
        log.push("AfterClone:" + String.from(c.x));
      }
      {
        let d = Diamond {};
      }
      if let r ?= make_opt_res("IfFail"); false {
        log.push("Unreachable");
      }
      test_guard_raii();
      return log.join(",");
    }
    """
    py_val, lua_val = self._execute_both(code, "test_raii_edge_cases")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
        py_val,
        "AfterLam:11,Outer,CloneTmp,AfterClone:2,Base,IfFail,G",
    )

  def test_match_lifting_gauntlet_parity(self):
    """Verifies match lifting in subjects, arms, while, guard, if-let, short-circuits, early yield, and lambdas."""
    code = """
    @test
    func test_match_gauntlet(): int {
      // Match in match subject + nested match in arm
      let a = match (match 1 { 1 -> 2, ... -> 0 }) {
        2 -> match 3 { 3 -> 30, ... -> 0 },
        ... -> 0
      };

      // Early yield in block arm with if and for loop
      let b = match 1 {
        1 -> {
          var s = 0;
          for i in range(5) {
            if i == 2 {
              yield s + 100;
            }
            s += i;
          }
          yield 999;
        },
        ... -> { yield 0; }
      };

      // Match in while condition
      var n = 3;
      var w_sum = 0;
      while (match n { 0 -> false, ... -> true }) {
        w_sum += n;
        n -= 1;
      }

      // Match in short-circuit ?? and ternary (skipped branch must not run side-effect)
      var side = 0;
      let opt_v: int? = 5;
      let c = opt_v ?? (match 1 { 1 -> { side += 1; yield 99; }, ... -> { yield 0; } });
      let d = true ? 7 : (match 1 { 1 -> { side += 1; yield 88; }, ... -> { yield 0; } });

      // Match in shorthand lambda
      let f = (x: int) -> match x { 1 -> 10, ... -> 20 };

      // Match in if-let condition
      var if_res = 0;
      let m_opt: int? = 4;
      if let v ?= m_opt; (match v { 4 -> true, ... -> false }) {
        if_res = v;
      }

      return a + b + w_sum + c + d + f(1) + if_res + side * 1000;
    }
    """
    py_val, lua_val = self._execute_both(code, "test_match_gauntlet")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, 30 + 101 + 6 + 5 + 7 + 10 + 4)

  def test_string_ops_fn_fields_coro_fields_single_eval_and_writebacks_parity(self):
    """Verifies string +=/+, fn-typed struct fields, coro struct/opt fields, single-eval, and if/for var writebacks."""
    code = """
    func gen(start: int): Coroutine<int> {
      yield start;
      yield start + 1;
    }

    struct Holder {
      var cb: (int) -> int;
      var co: Coroutine<int>;
      var opt_val: int?;
    }

    var eval_count: int = 0;
    func bump_idx(): int {
      eval_count += 1;
      return 0;
    }

    @test
    func test_misc_parity(): String {
      var s = "hi";
      s += " ";
      s += "there";
      let s2 = f"sum={1 + 2}:{false}";

      var h = Holder {
        cb = (x: int) -> x * 3,
        co = gen(10),
        opt_val = 5
      };
      let cb_res = h.cb(4);
      let co1 = h.co.step() ?? 0;
      var opt_co: Coroutine<int>? = gen(20);
      let co2 = opt_co?.step() ?? 0;

      // Non-call expression statements
      42;
      cb_res + co1;

      // Single-evaluation compound assignment on indexed array
      var arr = [10, 20];
      arr[bump_idx()] += 5;

      // Plain var, struct field, multi-binding if var, and for var writebacks
      var opt_num: int? = 3;
      if var n ?= opt_num {
        n += 7;
      }
      var mh = Holder { cb = (x: int) -> x, co = gen(0), opt_val = 8 };
      if var fv ?= mh.opt_val {
        fv += 2;
      }
      var a_opt: int? = 1;
      var b_opt: int? = 2;
      if var x ?= a_opt; var y ?= b_opt {
        x += 10;
        y += 20;
      }
      for var elem in arr {
        elem += 1;
      }
      var mp = {"a": 1, "b": 2};
      for var k, v in mp {
        v += 10;
      }

      return s + "|" + s2 + "|" + String.from(cb_res) + "|" + String.from(co1)
        + "|" + String.from(co2) + "|" + String.from(eval_count)
        + "|" + String.from(arr[0]) + "," + String.from(arr[1])
        + "|" + String.from(opt_num ?? 0) + "|" + String.from(mh.opt_val ?? 0)
        + "|" + String.from(a_opt ?? 0) + "," + String.from(b_opt ?? 0)
        + "|" + String.from(mp["a"]) + "," + String.from(mp["b"]);
    }
    """
    py_val, lua_val = self._execute_both(code, "test_misc_parity")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
        py_val,
        "hi there|sum=3:false|12|10|20|1|16,21|10|10|11,22|11,12",
    )

  def test_numeric_div_mod_and_nan_sort_parity(self):
    code = """
    func test_numeric_parity(): String {
      // Truncating integer / and % satisfying (a / b) * b + (a % b) == a
      let q1 = -7 / 3;
      let r1 = -7 % 3;
      let q2 = 7 / -3;
      let r2 = 7 % -3;
      let q3 = -7 / -3;
      let r3 = -7 % -3;
      let id1 = q1 * 3 + r1 == -7;
      let id2 = q2 * -3 + r2 == 7;
      let id3 = q3 * -3 + r3 == -7;

      // Compound /= and %= on int and float
      var ci = -7;
      ci %= 3;
      var cf = -7.5;
      cf %= 2.0;
      var fd = 1.0;
      fd /= 0.0;

      // IEEE-754 float / 0.0 and % 0.0
      let pos_inf = 1.0 / 0.0;
      let neg_inf = -1.0 / 0.0;
      let nan_div = 0.0 / 0.0;
      let nan_mod = 1.0 % 0.0;
      let fmod_neg = -7.5 % 2.0;

      let nan_checks = (nan_div != nan_div) && (nan_mod != nan_mod)
        && (pos_inf > 1000000.0) && (neg_inf < -1000000.0)
        && (fd == pos_inf) && (fmod_neg == -1.5) && (cf == -1.5);

      // NaN canonical total-order sorting (ascending: NaN last; descending: NaN first)
      var asc = [3.0, nan_div, 1.0, neg_inf, pos_inf, 2.0];
      asc.sort(in_place = true);
      let asc_ok = (asc[0] == neg_inf) && (asc[1] == 1.0) && (asc[2] == 2.0)
        && (asc[3] == 3.0) && (asc[4] == pos_inf) && (asc[5] != asc[5]);

      let desc = asc.sort(reverse = true);
      let desc_ok = (desc[0] != desc[0]) && (desc[1] == pos_inf)
        && (desc[2] == 3.0) && (desc[3] == 2.0) && (desc[4] == 1.0)
        && (desc[5] == neg_inf);

      return f"{q1},{r1},{q2},{r2},{q3},{r3}|{ci}|{id1},{id2},{id3}|{nan_checks}|{asc_ok},{desc_ok}";
    }

    export { test_numeric_parity }
    """
    py_val, lua_val = self._execute_both(code, "test_numeric_parity")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
        py_val,
        "-2,-1,-2,1,2,-1|-1|true,true,true|true|true,true",
    )

  def test_string_implicit_default_parity(self):
    code = """
    struct Label {
      var text: String;
      var count: int;
    }

    func test_string_default(): String {
      var local_s: String;
      let lbl = Label {};
      let ok = (local_s == "") && (lbl.text == "") && (lbl.count == 0);
      local_s += "ok";
      return f"{ok}|{local_s}|{lbl.text.size()}";
    }

    export { test_string_default }
    """
    py_val, lua_val = self._execute_both(code, "test_string_default")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "true|ok|0")

  def test_nested_optionals_parity(self):
    code = """
    func gen_opt(): Coroutine<int?> {
      yield 10;
      yield none;
      yield 30;
    }

    func check_guard(m: [String: int?], k: String): String {
      guard let inner ?= m.get(k) else {
        return "missing";
      }
      if let v ?= inner {
        return f"val:{v}";
      }
      return "present_none";
    }

    func test_nested_optionals(): String {
      // 1. Map<String, int?>.get distinguishes absent key vs present none vs value
      var m: [String: int?] = {"a": 1, "b": none};
      let r_a = check_guard(m, "a");
      let r_b = check_guard(m, "b");
      let r_c = check_guard(m, "c");

      // Map.remove on [String: int?]
      let rem_b = m.remove("b");
      let rem_b_present = rem_b != none;
      let rem_missing = m.remove("missing");
      let rem_missing_absent = rem_missing == none;

      // 2. Array<int?>.get, .pop, .remove distinguish present none vs out-of-bounds/empty
      var arr: [int?] = [5, none];
      let a_present_none = arr.get(1) != none;
      let a_oob = arr.get(9) == none;
      var popped_is_present_none = false;
      if let inner ?= arr.pop() {
        popped_is_present_none = inner == none;
      }
      let arr_after_pop = arr.remove(0) ?? -1;
      let arr_empty_pop = arr.pop() == none;

      // 3. Coroutine<int?>.step distinguishes yielded none vs exhaustion
      var co = gen_opt();
      var steps: [String] = [];
      while true {
        if let yielded ?= co.step() {
          if let n ?= yielded {
            steps.push(f"{n}");
          } else {
            steps.push("none");
          }
        } else {
          steps.push("done");
          break;
        }
      }

      // 4. Direct T?? variable coercion, ??, and ==/!=
      let inner_none: int? = none;
      var nested: int?? = inner_none;
      let nested_is_present = nested != none;
      let unwrapped_via_coalesce = nested ?? 99;
      let coalesce_preserved_none = unwrapped_via_coalesce == none;
      nested = none;
      let nested_now_absent = nested == none;
      let fallback_used = (nested ?? 99) == 99;

      return f"{r_a},{r_b},{r_c}|{rem_b_present},{rem_missing_absent}|{a_present_none},{a_oob},{popped_is_present_none},{arr_after_pop ?? -2},{arr_empty_pop}|{steps.join(",")}|{nested_is_present},{coalesce_preserved_none},{nested_now_absent},{fallback_used}";
    }

    export { test_nested_optionals }
    """
    py_val, lua_val = self._execute_both(code, "test_nested_optionals")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
        py_val,
        "val:1,present_none,missing|true,true|true,true,true,5,true|10,none,30,done|true,true,true,true",
    )

  def _assert_both_panic(
      self,
      source: str,
      fn_name: str,
      expected_py_exc: type[BaseException] | tuple[type[BaseException], ...],
  ):
    """Asserts that fn_name raises a runtime error in BOTH Python and Lua."""
    ast_py = ASTBuilder().visit(
        SapphireParser(
            CommonTokenStream(SapphireLexer(InputStream(source)))
        ).program()
    )
    TypeChecker().check(ast_py)
    py_code = PythonTranspiler(test_mode=True).transpile(ast_py)
    lib_path = str(pathlib.Path(__file__).parent.parent / "lib")
    added_lib = lib_path not in sys.path
    if added_lib:
      sys.path.insert(0, lib_path)
    try:
      ctx = {}
      exec(py_code, ctx)  # pylint: disable=exec-used
      with self.assertRaises(
          expected_py_exc, msg=f"Python did not panic for {fn_name}"
      ):
        ctx[fn_name]()
    finally:
      if added_lib and lib_path in sys.path:
        sys.path.remove(lib_path)

    lua_bin = (
        shutil.which("lua")
        or shutil.which("luajit")
        or shutil.which("lua5.1")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found in PATH.")

    ast_lua = ASTBuilder().visit(
        SapphireParser(
            CommonTokenStream(SapphireLexer(InputStream(source)))
        ).program()
    )
    TypeChecker().check(ast_lua)
    lua_code = LuaTranspiler(test_mode=True).transpile(ast_lua)
    driver = (
        f"package.path = \"{lib_path}/?.lua;{lib_path}/?/init.lua;\" .. package.path\n"
        "local __mod = (function()\n"
        f"{lua_code}\n"
        "end)()\n"
        f"local fn = (__mod and __mod.{fn_name}) or {fn_name}\n"
        "print(tostring(fn()))\n"
    )
    with tempfile.NamedTemporaryFile(
        suffix=".lua", mode="w", delete=False, encoding="utf-8"
    ) as tmp:
      tmp.write(driver)
      tmp_path = tmp.name
    try:
      proc = subprocess.run(
          [lua_bin, tmp_path],
          capture_output=True, text=True, timeout=10,
      )
      self.assertNotEqual(
          proc.returncode,
          0,
          f"Lua did not panic for {fn_name}; stdout={proc.stdout!r}",
      )
    finally:
      os.unlink(tmp_path)

  def test_float_as_int_non_finite_panics(self):
    for label, expr in [
        ("nan", "(0.0 / 0.0) as int"),
        ("pos_inf", "(1.0 / 0.0) as int"),
        ("neg_inf", "(-1.0 / 0.0) as int"),
        ("pos_huge", "(1000000000000000.0 * 1000000000000000.0) as int"),
        ("neg_huge", "(-1000000000000000.0 * 1000000000000000.0) as int"),
        ("i64_max_plus_one", "9223372036854775808.0 as int"),
        ("below_i64_min", "-9223372036854777856.0 as int"),
    ]:
      code = f"""
      func run(): int {{
        return {expr};
      }}
      export {{ run }}
      """
      with self.subTest(case=label):
        self._assert_both_panic(code, "run", (ValueError, OverflowError))

    for label, expr in [
        ("ceil_pos_huge", "math.ceil(1000000000000000.0 * 1000000000000000.0)"),
        ("ceil_i64_max_plus_one", "math.ceil(9223372036854775808.0)"),
        ("ceil_below_i64_min", "math.ceil(-9223372036854777856.0)"),
        ("floor_neg_huge", "math.floor(-1000000000000000.0 * 1000000000000000.0)"),
        ("floor_i64_max_plus_one", "math.floor(9223372036854775808.0)"),
        ("floor_below_i64_min", "math.floor(-9223372036854777856.0)"),
    ]:
      code = f"""
      import std.math;
      func run(): int {{
        return {expr};
      }}
      export {{ run }}
      """
      with self.subTest(case=label):
        self._assert_both_panic(code, "run", (ValueError, OverflowError))

    opt_code = """
    func run(): int {
      let x: float = 1000000000000000.0 * 1000000000000000.0;
      let y: int? = (x as int) as int?;
      return y ?? 0;
    }
    export { run }
    """
    self._assert_both_panic(opt_code, "run", (ValueError, OverflowError))

    boundary_code = """
    import std.math;
    func run(): bool {
      let a = -9223372036854775808.0 as int;
      let b = 9223372036854774784.0 as int;
      let c = math.ceil(-9223372036854775808.0);
      let d = math.floor(9223372036854774784.0);
      return a == c && b == d && a < 0 && b > 0;
    }
    export { run }
    """
    py_val, lua_val = self._execute_both(boundary_code, "run")
    self.assertEqual(py_val, True)
    self.assertEqual(lua_val, True)

  def test_deep_nested_proto_cow_isolation(self):
    code = """
    struct Slot {
      var count: int;
    }

    struct Inventory {
      var slots: [Slot];
      var tags: [String: [int]];
    }

    proto Unit {
      var inv: Inventory;
    }

    func test_deep_cow(): String {
      var a = Arena();
      let base = Unit {
        inv = Inventory {
          slots = [Slot { count = 1 }, Slot { count = 2 }],
          tags = {"hp": [10, 20]},
        },
      } in a;
      var c = clone base {};
      c.inv.slots[0].count += 5;
      c.inv.tags["hp"][1] = 99;
      return f"{base.inv.slots[0].count},{c.inv.slots[0].count}|{base.inv.tags["hp"][1]},{c.inv.tags["hp"][1]}";
    }

    export { test_deep_cow }
    """
    py_val, lua_val = self._execute_both(code, "test_deep_cow")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "1,6|20,99")

  def test_dynamic_negative_array_index_panics_both_backends(self):
    read_code = """
    func run(): int {
      let arr = [10, 20, 30];
      var i = -1;
      return arr[i];
    }
    export { run }
    """
    write_code = """
    func run(): int {
      var arr = [10, 20, 30];
      var i = -1;
      arr[i] = 99;
      return arr[0];
    }
    export { run }
    """
    self._assert_both_panic(read_code, "run", IndexError)
    self._assert_both_panic(write_code, "run", IndexError)

  def test_array_first_last_and_negative_get_parity(self):
    code = """
    func test_first_last(): String {
      let nums = [10, 20, 30];
      let empty: [int] = [];
      let f_val = nums.first() ?? -1;
      let l_val = nums.last() ?? -1;
      let e_f = empty.first() == none;
      let e_l = empty.last() == none;
      let neg_g = nums.get(-1) == none;

      // Nested optional [int?] preserves T?? on .first() and .last()
      let opt_arr: [int?] = [none, 42];
      let opt_empty: [int?] = [];
      let first_present_none = opt_arr.first() != none;
      var first_inner_is_none = false;
      if let inner ?= opt_arr.first() {
        first_inner_is_none = inner == none;
      }
      var last_inner_val = -1;
      if let inner ?= opt_arr.last() {
        last_inner_val = inner ?? -2;
      }
      let opt_empty_first = opt_empty.first() == none;
      let opt_empty_last = opt_empty.last() == none;

      return f"{f_val},{l_val}|{e_f},{e_l},{neg_g}|{first_present_none},{first_inner_is_none},{last_inner_val},{opt_empty_first},{opt_empty_last}";
    }

    export { test_first_last }
    """
    py_val, lua_val = self._execute_both(code, "test_first_last")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "10,30|true,true,true|true,true,42,true,true")

  def test_string_starts_with_ends_with_parity(self):
    """Verifies String.starts_with and ends_with across edge cases and lambdas."""
    code = """
    func test_prefix_suffix(): String {
      let s = "Café—%d[x].story";
      let a = s.starts_with(prefix = "Café");
      let b = s.ends_with(suffix = ".story");
      let c = s.starts_with("nope");
      let d = s.ends_with("nope");
      let e = "".starts_with("") && "".ends_with("");
      let f = "ab".starts_with("abc") || "ab".ends_with("abc");
      let opt_s: String? = "hello";
      let opt_none: String? = none;
      let g = opt_s?.starts_with("he") ?? false;
      let h = opt_none?.ends_with("lo") ?? false;
      let fn_check = (x: String) -> x.starts_with("p_") && x.ends_with("_s");
      let i = fn_check("p_mid_s");
      let j = ("ab" + "cd").starts_with("ab") && ("ab" + "cd").ends_with("cd");
      return f"{a},{b},{c},{d},{e},{f},{g},{h},{i},{j}";
    }

    export { test_prefix_suffix }
    """
    py_val, lua_val = self._execute_both(code, "test_prefix_suffix")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
      py_val, "true,true,false,false,true,false,true,false,true,true"
    )

  def test_imported_composite_raii_destructor_parity(self):
    """Verifies composite structs holding or inheriting imported RAII structs run __del__."""
    import os
    import subprocess
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as td:
      res_sp = os.path.join(td, "raii_dep.sp")
      main_sp = os.path.join(td, "raii_main.sp")
      with open(res_sp, "w", encoding="utf-8") as f:
        f.write(
          """
struct Resource {
  var tag: String;
}
impl Resource {
  func __init__(tag: String) {
    self.tag = tag;
  }
  func __del__() {
    print("DEL:" + self.tag);
  }
}
export { Resource }
"""
        )
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(
          """
import raii_dep;

struct Wrapper {
  var res: raii_dep.Resource;
}
impl Wrapper {
  func __init__(tag: String) {
    self.res = raii_dep.Resource(tag);
  }
}

struct Child: raii_dep.Resource {}
impl Child {
  func __init__(tag: String): raii_dep.Resource(tag) {}
}

func main() {
  {
    let w = Wrapper("wrapped");
    let c = Child("child");
    print("INSIDE");
  }
  print("AFTER");
}
"""
        )
      outputs: dict[str, str] = {}
      for target in ("python", "lua"):
        proc = subprocess.run(
          [
            sys.executable,
            "-m",
            "sapphire.cli.sapphire",
            "run",
            main_sp,
            "-t",
            target,
          ],
          capture_output=True,
          text=True,
          check=True,
        )
        outputs[target] = proc.stdout.strip()
      expected = "INSIDE\nDEL:child\nDEL:wrapped\nAFTER"
      self.assertEqual(outputs["python"], expected)
      self.assertEqual(outputs["lua"], expected)

  def test_base_init_var_lvalue_forms_parity(self):
    code = """
    var g_count: int = 10;

    struct Holder {
      var v: int;
    }

    struct Base {
      var snapped: int;
    }
    impl Base {
      func __init__(var target: int, delta: int = 5) {
        target = target + delta;
        self.snapped = target;
      }
    }

    struct ChildGlobal: Base {
      var tag: int;
    }
    impl ChildGlobal {
      func __init__() : Base(g_count) {
        self.tag = 1;
      }
    }

    struct ChildMember: Base {
      var tag: int;
    }
    impl ChildMember {
      func __init__(var h: Holder) : Base(delta = 7, target = h.v) {
        self.tag = 2;
      }
    }

    struct ChildIndex: Base {
      var tag: int;
    }
    impl ChildIndex {
      func __init__(var arr: [int], idx: int) : Base(arr[idx], 3) {
        self.tag = 3;
      }
    }

    struct ChildMap: Base {
      var tag: int;
    }
    impl ChildMap {
      func __init__(var m: [String: int], k: String) : Base(m[k], 4) {
        self.tag = 4;
      }
    }

    struct OptBase {
      var had: bool;
    }
    impl OptBase {
      func __init__(var opt: int?) {
        self.had = opt != none;
        opt = 99;
      }
    }

    struct ChildOptRval: OptBase {
      var ok: bool;
    }
    impl ChildOptRval {
      func __init__() : OptBase(none) {
        self.ok = true;
      }
    }

    func run_test(): String {
      let cg = ChildGlobal();
      var h = Holder { v = 20 };
      let cm = ChildMember(h);
      var arr = [100, 200];
      let ci = ChildIndex(arr, 1);
      var m: [String: int] = {"k": 50};
      let cmap = ChildMap(m, "k");
      let co = ChildOptRval();
      return f"{g_count},{cg.snapped}|{h.v},{cm.snapped}|{arr[1]},{ci.snapped}|{m[\"k\"]},{cmap.snapped}|{co.had},{co.ok}";
    }

    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "15,15|27,27|203,203|54,54|false,true")

  def test_coroutine_methods_and_early_return_del_parity(self):
    code = """
    var del_log: [String] = [];

    struct Inner {
      var label: String;
    }
    impl Inner {
      func __del__() {
        del_log.push(self.label);
      }
    }

    struct Outer {
      var skip: bool;
      var inner: Inner;
    }
    impl Outer {
      func __del__() {
        if self.skip {
          del_log.push("early");
          return;
        }
        del_log.push("full");
      }

      static func gen_nums(n: int = 2): Coroutine<int> {
        var i = 0;
        while i < n {
          yield i + 1;
          i += 1;
        }
      }

      func gen_empty(): Coroutine<int> {
        if false {
          return;
        }
      }
    }

    func run_test(): String {
      var c1 = Outer.gen_nums();
      let a = c1.step() ?? -1;
      let b = c1.step() ?? -1;
      {
        let o1 = Outer { skip = true, inner = Inner { label = "i1" } };
        var c2 = o1.gen_empty();
        let e = c2.step() ?? -9;
        del_log.push(f"e:{e}");
      }
      {
        let o2 = Outer { skip = false, inner = Inner { label = "i2" } };
        del_log.push(f"o2:{o2.skip}");
      }
      return f"{a},{b}|" + del_log.join(",");
    }

    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "1,2|e:-9,early,i1,o2:false,full,i2")

  def test_fstring_join_clone_opt_chain_and_lifting_parity(self):
    code = """
    proto Item {
      var name: String;
      var score: int;
    }

    struct Service {
      var mult: int;
    }
    impl Service {
      func combine(a: int, b: int): int {
        return a * self.mult + b;
      }
    }

    var order: [String] = [];

    func side(tag: String, val: int): int {
      order.push(tag);
      return val;
    }

    func run_test(): String {
      var arena = Arena();
      let base = Item { name = "raw", score = 10 } in arena;
      let cloned = clone base { self.score = 42; } in arena;

      // f-string with backslash / nested quotes forces "".join([...]) path in Python
      let opt_v: int? = 7;
      let q = f"val=\\"{cloned.name}\\"|{cloned.score}|{opt_v}";

      // Optional chaining with reordered named args & field access
      let svc: Service? = Service { mult = 10 };
      let nil_svc: Service? = none;
      let r1 = svc?.combine(b = side("b", 3), a = side("a", 2)) ?? -1;
      let r2 = nil_svc?.combine(b = 1, a = 2) ?? -1;
      let m1 = svc?.mult ?? -1;
      let m2 = nil_svc?.mult ?? -1;

      // Eval-order hoisting with lifted match + non-trivial sibling
      let sum_ord = side("lhs", 10) + match 1 { 1 -> side("rhs", 5), ... -> 0 };

      // Loop-local var mutated by closures across iterations
      var results: [int] = [];
      for i in range(3) {
        var acc = i * 10;
        let bump = () -> int {
          acc += 1;
          return acc;
        };
        acc += 2;
        results.push(bump());
      }
      let c_out = f"{results[0]},{results[1]},{results[2]}";

      return f"{q}|{r1},{r2},{m1},{m2}|{sum_ord}|{order.join(\",\")}|{c_out}";
    }

    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
      py_val,
      'val="raw"|42|7|23,-1,10,-1|15|b,a,lhs,rhs|3,13,23',
    )

  def test_loop_closure_control_flow_boxing_and_copy_forms_parity(self):
    code = """
    struct FlatPt {
      var x: int;
      var y: int;
    }

    struct Calc {
      var base: int;
    }
    impl Calc {
      func add_pair(a: int, b: int): int {
        return self.base + a * 10 + b;
      }
    }

    func inc_var(var v: int) {
      v += 5;
    }

    func run_test(): String {
      var out: [int] = [];
      let m: [String: int] = {"a": 1, "b": 2};
      for i in range(2) {
        var opt: int? = i + 1;
        var cnt: int = i * 10;
        let run_iter = () -> int {
          if var v ?= opt {
            v += 10;
          } else {
            return -1;
          }
          guard var g ?= opt; g > 0 else {
            return -2;
          }
          var sum = 0;
          for k, val in m {
            sum += val;
          }
          inc_var(cnt);
          return g + cnt + sum;
        };
        out.push(run_iter());
      }

      // Simple inline optional-chaining call (not lifted) with reordered named args
      let c_opt: Calc? = Calc { base = 1 };
      let c_nil: Calc? = none;
      let r_ok = c_opt?.add_pair(b = 3, a = 2) ?? -1;
      let r_nil = c_nil?.add_pair(b = 3, a = 2) ?? -1;

      // Backslash inside f-string interpolation forces Python "".join([...]) fallback
      let multiline = "a\\nb\\nc";
      let joined = f"lines={multiline.split(\"\\n\").size()}|s={\"ok\"}|o={c_opt?.base ?? 0}";

      // Explicit copy forms (flat array, flat map, flat struct, optional array)
      let arr = [1, 2];
      var arr_cp = copy arr;
      arr_cp.push(3);
      let mp: [String: int] = {"x": 9};
      var mp_cp = copy mp;
      mp_cp["y"] = 8;
      let pt = FlatPt { x = 4, y = 5 };
      var pt_cp = copy pt;
      pt_cp.x = 99;
      let opt_arr: [int]? = [7];
      let opt_cp = copy opt_arr;
      let opt_sz = opt_cp?.size() ?? 0;

      return f"{out[0]},{out[1]}|{r_ok},{r_nil}|{joined}|{arr.size()},{arr_cp.size()}|{mp.size()},{mp_cp.size()}|{pt.x},{pt_cp.x}|{opt_sz}";
    }

    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
      py_val,
      "19,30|24,-1|lines=3|s=ok|o=1|2,3|1,2|4,99|1",
    )

  def test_optional_cast_move_lift_and_cross_module_init_parity(self):
    code = """
    struct Token {
      var id: int;
    }
    impl Token {
      func __del__() {}
    }

    func consume_and_add(t: Token, bonus: int): int {
      return t.id + bonus;
    }

    func run_test(): String {
      let i_none: int? = none as int?;
      let i_nested_none: int?? = none as int??;
      let i_from_int: int? = 7 as int?;
      let f_from_int: float? = 7 as float?;
      let trunc_pos: int = 3.9 as int;
      let trunc_neg: int = -2.7 as int;
      let nested_is_none = i_nested_none == none;

      let tok = Token { id = 10 };
      let total = consume_and_add(
        move tok,
        match 2 { 2 -> 5, ... -> 0 }
      );
      let f_val = (f_from_int ?? 0.0) + 0.5;
      let out = (
        f"{i_none ?? -99},{i_from_int ?? -99},{f_val},"
        + f"{trunc_pos},{trunc_neg}"
      );
      return f"{out}|{nested_is_none}|{total}";
    }

    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "-99,7,7.5,3,-2|true|15")

    # Cross-module struct inheritance with custom __init__
    with tempfile.TemporaryDirectory() as tmp:
      base_sp = os.path.join(tmp, "base_mod.sp")
      child_sp = os.path.join(tmp, "child_main.sp")
      with open(base_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "export { Base }\n"
          "struct Base {\n"
          "  var x: int = 10;\n"
          "}\n"
          "impl Base {\n"
          "  func __init__(start: int = 10) {\n"
          "    self.x = start;\n"
          "  }\n"
          "}\n"
        )
      with open(child_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "import base_mod;\n"
          "struct Child: base_mod.Base {\n"
          "  var y: int = 20;\n"
          "}\n"
          "impl Child {\n"
          "  func __init__(a: int, b: int) : base_mod.Base(a) {\n"
          "    self.y = b;\n"
          "  }\n"
          "}\n"
          "func main() {\n"
          "  let c = Child(7, 8);\n"
          '  print(f"{c.x},{c.y}");\n'
          "}\n"
        )
      from sapphire.code_gen.transpiler import transpile_file

      outputs: dict[str, str] = {}
      for target in ("python", "lua"):
        transpile_file(child_sp, target=target)
        proc = subprocess.run(
          [
            sys.executable,
            "-m",
            "sapphire.cli.sapphire",
            "run",
            child_sp,
            "-t",
            target,
          ],
          capture_output=True,
          text=True,
          check=True,
        )
        outputs[target] = proc.stdout.strip()
      self.assertEqual(outputs["python"], "7,8")
      self.assertEqual(outputs["lua"], "7,8")

  def test_emitter_value_copy_lambda_expr_and_static_coro_parity(self):
    """Covers f-string join fallback, lambdas with ??/ternary/optional-chain,
    reordered constructor eval order, ?? value-copy semantics, uninitialized
    module var, and static coroutine methods across Python and Lua.
    """
    code = r"""
    var SEQ: int = 0;
    var MOD_UNINIT: int;

    func next_seq(): int {
      SEQ += 1;
      return SEQ;
    }

    func tag(label: String, n: int): String {
      return f"{label}:{n}";
    }

    struct Pair {
      var a: int = 0;
      var b: int = 0;
    }

    impl Pair {
      func __init__(a: int, b: int) {
        self.a = a;
        self.b = b;
      }

      func combine(first: int, second: int): int {
        return self.a * 100 + self.b * 10 + first * 2 + second;
      }

      static func ticks(start: int): Coroutine<int> {
        SEQ += start;
        yield SEQ;
        SEQ += 1;
        yield SEQ;
      }

      static func empty_coro(): Coroutine<int> {
        if false {
          yield 0;
        }
      }
    }

    struct Outer {
      var arr: [int] = [1, 2];
    }

    func run_test(): String {
      // 1. Reordered named constructor args preserve LTR eval order
      let p = Pair(b = next_seq(), a = next_seq());

      // 2. Lambdas with ??, ternary, and optional chaining
      let l_coal = (v: int?) -> int { return v ?? 99; };
      let l_coal2 = (v: int??) -> int? { return v ?? 55; };
      let l_tern = (c: bool) -> int { return c ? 11 : 22; };
      let l_opt = (bp: Pair?) -> int? {
        return bp?.combine(second = next_seq(), first = next_seq());
      };
      let l_opt_simple = (bp: Pair?) -> int? {
        return bp?.combine(1, 2);
      };

      let opt_p: Pair? = Pair(1, 2);
      let nil_p: Pair? = none;
      let r_opt1 = l_opt(opt_p) ?? -1;
      let r_opt2 = l_opt(nil_p) ?? -1;
      let r_opt3 = l_opt_simple(opt_p) ?? -1;
      let r_c1 = l_coal(none);
      let r_c2 = l_coal2(none) ?? -1;
      let r_t1 = l_tern(true);
      let r_t2 = l_tern(false);

      // 3. ?? value-copy semantics for arrays, maps, flat & nested structs
      var base_arr: [int] = [1, 2];
      var base_nested: [[int]] = [[3]];
      var base_map: Map<String, int> = {"k": 5};
      var base_nested_map: Map<String, [int]> = {"m": [6]};
      var base_pair = Pair(4, 5);
      var base_outer = Outer { arr = [8] };

      let opt_arr: [int]? = none;
      let opt_nested: [[int]]? = none;
      let opt_map: Map<String, int>? = none;
      let opt_nested_map: Map<String, [int]>? = none;
      let opt_pair: Pair? = none;
      let opt_outer: Outer? = none;

      var c_arr = opt_arr ?? copy base_arr;
      c_arr.push(9);
      var c_nested = opt_nested ?? copy base_nested;
      c_nested[0].push(9);
      var c_map = opt_map ?? copy base_map;
      c_map["k"] = 99;
      var c_nmap = opt_nested_map ?? copy base_nested_map;
      c_nmap["m"].push(9);
      var c_pair = opt_pair ?? copy base_pair;
      c_pair.a = 99;
      var c_outer = opt_outer ?? copy base_outer;
      c_outer.arr.push(9);

      // 4. f-string with double-quoted call inside interpolation (join path)
      let opt_num: int? = 7;
      let plain_str: String = "ok";
      let joined = f"hdr {tag("x", 1)} {plain_str} {123} {opt_num}";

      // 5. Static coroutines (with args + global mutation, and empty coro)
      var t_coro = Pair.ticks(10);
      let t1 = t_coro.step() ?? -1;
      let t2 = t_coro.step() ?? -1;
      var e_coro = Pair.empty_coro();
      let e1 = e_coro.step() ?? -1;

      let part1 = f"{p.a},{p.b}|{MOD_UNINIT}";
      let part2 = f"{r_opt1},{r_opt2},{r_opt3}|{r_c1},{r_c2},{r_t1},{r_t2}";
      let part3 = (
        f"{base_arr.size()},{base_nested[0].size()},{base_map["k"]},"
        + f"{base_nested_map["m"].size()},{base_pair.a},"
        + f"{base_outer.arr.size()}"
      );
      return f"{part1}|{part2}|{part3}|{joined}|{t1},{t2},{e1}";
    }

    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
      py_val,
      "2,1|0|131,-1,124|99,55,11,22|2,1,5,1,4,1|hdr x:1 ok 123 7|14,15,-1",
    )

  def test_string_enum_escapes_parity(self):
    """String enum values decode escapes cleanly without double-escaping (PYG-15)."""
    code = r'''
    enum Msg {
      Lines = "a\nb\rc\td",
      Quotes = "say \"hi\" \\ end",
      Implicit
    }
    func run_test(): String {
      let s = f"{Msg.Lines}";
      return f"{s.size()}|{Msg.Quotes}|{Msg.Implicit}";
    }
    export { run_test }
    '''
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, '7|say "hi" \\ end|Implicit')

  def test_string_literal_escapes_parity(self):
    r"""String escapes (\uXXXX, \xNN, \010) match across backends (LUA-20)."""
    code = r'''
    func run_test(): String {
      let nul_digits = "\010";
      let hex_a = "\x41";
      let uni_a = "\u0041";
      let uni_e = "\u00e9";
      let unknown_esc = "\q";
      let is_nl = nul_digits == "\n";
      return f"{nul_digits.size()}|{is_nl}|{hex_a}|{uni_a}|{uni_e}|{unknown_esc}";
    }
    export { run_test }
    '''
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "3|false|A|A|é|\\q")

  def test_nontrivial_struct_field_defaults_parity(self):
    """Struct field defaults with match and block lambdas compile cleanly in Python & Lua (PYG-16)."""
    code = """
    func apply(f: (int) -> int, v: int): int {
      return f(v);
    }
    struct Weird {
      var x: int = match 1 { 1 -> 10, ... -> 20 };
      var y: int = apply((n: int) -> {
        let t = n + 5;
        return t;
      }, 10);
    }
    struct WithInit {
      var z: int = match 2 { 1 -> 1, 2 -> 42, ... -> 0 };
    }
    impl WithInit {
      func __init__(extra: int) {
        self.z += extra;
      }
    }
    func run_test(): String {
      let w1 = Weird {};
      let w2 = Weird { x = 99 };
      let wi = WithInit(8);
      return f"{w1.x},{w1.y}|{w2.x},{w2.y}|{wi.z}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "10,15|99,15|50")

  def test_range_zero_step_panics_parity(self):
    """range(..., 0) panics on both Python and Lua for constant and dynamic step (LUA-17)."""
    lua_bin = (
      shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found in PATH.")

    for code in (
      """
      func run_test(): int {
        var c = 0;
        for i in range(0, 10, 0) { c += 1; }
        return c;
      }
      export { run_test }
      """,
      """
      func run_test(): int {
        let r = range(0, 10, 0);
        var c = 0;
        for i in r { c += 1; }
        return c;
      }
      export { run_test }
      """,
    ):
      ast_py = ASTBuilder().visit(
        SapphireParser(
          CommonTokenStream(SapphireLexer(InputStream(code)))
        ).program()
      )
      TypeChecker().check(ast_py)
      py_code = PythonTranspiler(test_mode=True).transpile(ast_py)
      ctx: dict = {}
      exec(py_code, ctx)  # pylint: disable=exec-used
      with self.assertRaises(ValueError):
        ctx["run_test"]()

      ast_lua = ASTBuilder().visit(
        SapphireParser(
          CommonTokenStream(SapphireLexer(InputStream(code)))
        ).program()
      )
      TypeChecker().check(ast_lua)
      lua_code = LuaTranspiler(test_mode=True).transpile(ast_lua)
      driver = (
        f"local __mod = (function()\n{lua_code}\nend)()\n"
        "local fn = (__mod and __mod.run_test) or run_test\n"
        "fn()\n"
      )
      res = subprocess.run(
        [lua_bin, "-e", driver],
        capture_output=True,
        text=True,
        check=False,
      )
      self.assertNotEqual(res.returncode, 0)
      self.assertIn("must not be zero", res.stderr)

  def test_compound_map_index_eval_order_parity(self):
    """Compound map index assignment evaluates base -> key -> rhs left-to-right (LUA-21)."""
    code = """
    var log: [String] = [];
    var arr: [[String: int]] = [{"a": 10}];
    func get_idx(): int { log.push("arr"); return 0; }
    func get_key(): String { log.push("key"); return "a"; }
    func get_val(): int { log.push("val"); return 5; }
    func run_test(): String {
      arr[get_idx()][get_key()] += get_val();
      return f"{arr[0]["a"]}|{log.join(",")}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "15|arr,key,val")

  def test_lazy_assert_message_parity(self):
    """assert(true, side_eff()) does not evaluate msg on Python or Lua (LUA-18)."""
    code = """
    var ran = false;
    func side_eff(): String {
      ran = true;
      return "boom";
    }
    func run_test(): String {
      assert(true, side_eff());
      return f"ran={ran}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "ran=false")

  def test_cow_proxy_struct_equality_parity(self):
    """Unmutated CoW proxy struct equals original; mutated copy does not (LUA-19)."""
    code = """
    struct Pos { var x: int; var y: int; }
    proto Entity { var pos: Pos = Pos { x = 1, y = 2 }; }
    func run_test(): String {
      var a = Arena();
      var orig = Entity {} in a;
      var c = clone orig in a;
      let before_eq = c.pos == orig.pos;
      let before_ne = c.pos != orig.pos;
      c.pos.x = 9;
      let after_eq = c.pos == orig.pos;
      let after_ne = c.pos != orig.pos;
      return f"{before_eq},{before_ne}|{after_eq},{after_ne}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "true,false|false,true")

  def test_array_bool_sort_and_stability_parity(self):
    """Array<bool>.sort() works and sort(by=...) is stable across Python and Lua (LUA-16)."""
    code = """
    struct Pair { var k: int; var id: int; }
    func run_test(): String {
      var b = [true, false, true, false];
      b.sort(in_place = true);
      let b_asc = f"{b[0]},{b[1]},{b[2]},{b[3]}";
      b.sort(reverse = true, in_place = true);
      let b_desc = f"{b[0]},{b[1]},{b[2]},{b[3]}";

      var items: [Pair] = [];
      for i in range(1, 21) {
        items.push(Pair { k = i % 3, id = i });
      }
      items.sort(by = (x, y) -> x.k - y.k, in_place = true);
      var out_asc: [String] = [];
      for p in items {
        out_asc.push(f"{p.k}:{p.id}");
      }

      var items2: [Pair] = [];
      for i in range(1, 9) {
        items2.push(Pair { k = i % 2, id = i });
      }
      items2.sort(by = (x, y) -> x.k - y.k, reverse = true, in_place = true);
      var out_desc: [String] = [];
      for p in items2 {
        out_desc.push(f"{p.k}:{p.id}");
      }

      return f"{b_asc}|{b_desc}|{out_asc.join(",")}|{out_desc.join(",")}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertTrue(py_val.startswith("false,false,true,true|true,true,false,false|"))

  def test_string_formatting_parity(self):
    """f\"{opt}\", f\"{ref}\", Array.join, and f\"{[bool]}\" match across backends (LUA-15)."""
    code = """
    func run_test(): String {
      let opt_none: int? = none;
      let r = Ref(42);
      let sr = SharedRef(99);
      let arr: [int?] = [1, none, 3];
      let bools = [true, false];
      return f"{opt_none}|{r}|{sr}|{arr.join(",")}|{bools}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "None|42|99|1,None,3|[true, false]")

  def test_string_to_int_float_parity(self):
    """to_int/to_float reject underscores and support inf/nan across backends (LUA-22)."""
    code = """
    func run_test(): String {
      let i_under = "1_000".to_int();
      let f_under = "1_000.5".to_float();
      let pos_inf = "inf".to_float() ?? 0.0;
      let neg_inf = "-Infinity".to_float() ?? 0.0;
      let nan_val = "NaN".to_float() ?? 0.0;
      let ok = (
        i_under == none
        && f_under == none
        && pos_inf > 1000.0
        && pos_inf == pos_inf + 1.0
        && neg_inf < -1000.0
        && neg_inf == neg_inf - 1.0
        && nan_val != nan_val
      );
      return f"ok={ok}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "ok=true")

  def test_get_scoped_borrow_coalesce_isolation_and_opt_array_mut_parity(self):
    """Verifies zero-copy `.get()` borrow, `??` isolation parity, and `arr[i]?.update()`."""
    code = """
    struct Unit {
      var hp: int;
    }
    impl Unit {
      var func heal(amount: int) {
        self.hp += amount;
      }
    }

    func run_test(): String {
      var units: [String: Unit] = {"a": Unit { hp = 10 }};
      var u_borrow = units.get("a");
      if var u ?= u_borrow {
        u.heal(5);
      }
      let after_borrow = units["a"].hp;

      var grid: [int: [int: int]] = {1: {2: 30}};
      var row = (copy grid.get(1)) ?? {};
      row[2] = 99;
      let orig_cell = grid.get(1)?.get(2) ?? -1;

      var opt_arr: [Unit?] = [Unit { hp = 20 }, none];
      opt_arr[0]?.heal(7);
      opt_arr[1]?.heal(7);
      let opt_hp = opt_arr[0]?.hp ?? -1;

      return f"{after_borrow}|{orig_cell}|{row[2]}|{opt_hp}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "15|30|99|27")

    # Verify zero-copy codegen for `var u_borrow = units.get("a");` on both targets.
    stream = CommonTokenStream(SapphireLexer(InputStream(code)))
    tree = SapphireParser(stream).program()
    ast = ASTBuilder().visit(tree)
    checker = TypeChecker()
    checker.check(ast)
    py_code = PythonTranspiler(semantic_context=checker.context).transpile(ast)
    lua_code = LuaTranspiler(semantic_context=checker.context).transpile(ast)
    self.assertNotIn("_sapphire_copy(_sapphire_map_get(units", py_code)
    self.assertNotIn("_sapphire_copy(_SP_RT._sapphire_map_get(units", lua_code)

  def test_container_raii_teardown_and_move_parity(self):
    """Verifies RAII teardown on arrays, maps, structs, and moves."""
    code = """
    var LOG: [int] = [];
    struct Res { var id: int; }
    impl Res { func __del__() { LOG.push(self.id); } }
    struct Holder { var items: [Res]; }

    func run_test(): String {
      LOG = [];
      {
        var arr: [Res] = [Res { id = 1 }, Res { id = 2 }];
        arr = [Res { id = 3 }, Res { id = 4 }];
      }
      let arr_part = f"{LOG.size()}:{LOG[0]},{LOG[1]},{LOG[2]},{LOG[3]}";

      LOG = [];
      {
        var fixed: [Res; 2] = [Res { id = 5 }, Res { id = 6 }];
        var tbl: [String: Res] = {"a": Res { id = 7 }};
        tbl["a"] = Res { id = 8 };
      }
      let map_fixed_count = LOG.size();

      LOG = [];
      var shared: SharedRef<Holder>? = none;
      {
        var moved_arr: [Res] = [Res { id = 9 }, Res { id = 10 }];
        var h = Holder { items = move moved_arr };
        shared = SharedRef(move h);
      }
      let before_drop = LOG.size();
      shared = none;
      let after_drop = LOG.size();

      return f"{arr_part}|{map_fixed_count}|{before_drop}|{after_drop}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    # arr overwrite drops [2, 1], scope exit drops [4, 3]; fixed+map drops 4;
    # SharedRef keeps Holder alive past inner scope (0), then drops 2 on none.
    self.assertEqual(py_val, "4:2,1,4,3|4|0|2")

  def test_value_struct_structural_equality_parity(self):
    """Verifies structural == / != on value structs vs proto/ref identity."""
    code = """
    struct Empty {}
    struct Pos { var x: int; var y: int; }
    struct Base { var id: int; }
    struct Child: Base { var tag: String; }
    struct Bundle {
      var pos: Pos;
      var nums: [int];
      var meta: [String: int];
      var opt: int?;
      var nested_opt: int??;
    }
    struct Flt { var v: float; }
    struct Res { var n: int; }
    impl Res { func __del__() {} }
    proto Unit {
      var name: String;
      var pos: Pos;
    }

    func run_test(): String {
      // Empty and flat value structs
      let empty_eq = Empty {} == Empty {};
      let p1 = Pos { x = 3, y = 4 };
      let p2 = Pos { x = 3, y = 4 };
      let p3 = Pos { x = 3, y = 5 };
      let flat_ok = (p1 == p2) && !(p1 != p2) && (p1 != p3) && !(p1 == p3);

      // Inherited structs
      let c1 = Child { id = 7, tag = "ok" };
      let c2 = Child { id = 7, tag = "ok" };
      let c3 = Child { id = 8, tag = "ok" };
      let inh_ok = (c1 == c2) && (c1 != c3);

      // Nested structs, arrays, maps, single & nested optionals
      let inner_none: int? = none;
      let b1 = Bundle {
        pos = Pos { x = 1, y = 2 },
        nums = [10, 20],
        meta = {"k": 5},
        opt = 9,
        nested_opt = inner_none,
      };
      let b2 = Bundle {
        pos = Pos { x = 1, y = 2 },
        nums = [10, 20],
        meta = {"k": 5},
        opt = 9,
        nested_opt = inner_none,
      };
      let b3 = Bundle {
        pos = Pos { x = 1, y = 2 },
        nums = [10, 20],
        meta = {"k": 5},
        opt = 9,
        nested_opt = none,
      };
      let nested_ok = (b1 == b2) && (b1 != b3);

      // NaN inside value structs follows IEEE-754 even on self-equality
      let nf = Flt { v = 0.0 / 0.0 };
      let nf2 = Flt { v = 0.0 / 0.0 };
      let nan_ok = !(nf == nf) && (nf != nf) && !(nf == nf2);

      // Optional<Struct> and [Struct] arrays
      let oa: Pos? = Pos { x = 1, y = 2 };
      let ob: Pos? = Pos { x = 1, y = 2 };
      let on: Pos? = none;
      let opt_arr_ok = (oa == ob) && (oa != on) && (on != oa)
        && ([Pos { x = 1, y = 2 }] == [Pos { x = 1, y = 2 }])
        && ([Pos { x = 1, y = 2 }] != [Pos { x = 1, y = 9 }]);

      // RAII structs compare user fields (ignoring internal disposal flags)
      let r1 = Res { n = 42 };
      let r2 = Res { n = 42 };
      let r3 = Res { n = 99 };
      let raii_ok = (r1 == r2) && (r1 != r3);

      // Proto keeps reference identity, while its CoW-proxied struct field
      // compares structurally from both sides.
      var cow_ok = false;
      var proto_id_ok = false;
      {
        var arena = Arena();
        let u1 = Unit { name = "hero", pos = Pos { x = 5, y = 6 } } in arena;
        let u2 = Unit { name = "hero", pos = Pos { x = 5, y = 6 } } in arena;
        let cl = clone u1 in arena;
        proto_id_ok = (u1 == u1) && (u1 != u2) && (u1 != cl);
        cow_ok = (cl.pos == Pos { x = 5, y = 6 })
          && (Pos { x = 5, y = 6 } == cl.pos)
          && (cl.pos != Pos { x = 5, y = 7 });
      }

      // Smart refs keep handle identity even when wrapping equal structs
      let rf1 = Ref(Pos { x = 1, y = 2 });
      let rf2 = Ref(Pos { x = 1, y = 2 });
      let sr1 = SharedRef(Pos { x = 1, y = 2 });
      let sr1_s = sr1.share();
      let sr2 = SharedRef(Pos { x = 1, y = 2 });
      let wr1 = sr1.downgrade();
      let wr1_b = sr1_s.downgrade();
      let wr2 = sr2.downgrade();
      let ref_id_ok = (rf1 == rf1) && (rf1 != rf2)
        && (sr1 == sr1_s) && (sr1 != sr2)
        && (wr1 == wr1_b) && (wr1 != wr2);

      return f"{empty_eq}|{flat_ok}|{inh_ok}|{nested_ok}|{nan_ok}"
        + f"|{opt_arr_ok}|{raii_ok}|{proto_id_ok}|{cow_ok}|{ref_id_ok}";
    }
    export { run_test }
    """
    py_val, lua_val = self._execute_both(code, "run_test")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(
        py_val,
        "true|true|true|true|true|true|true|true|true|true",
    )

  def test_cross_module_inherited_struct_equality_parity(self):
    """Exercises cross-module inherited struct equality."""
    from sapphire.code_gen.transpiler import transpile_file

    with tempfile.TemporaryDirectory() as tmpdir:
      root = pathlib.Path(tmpdir)
      (root / "base_mod.sp").write_text(
          "struct Base {\n"
          "  var x: int;\n"
          "}\n"
          "export { Base }\n",
          encoding="utf-8",
      )
      main_sp = root / "main.sp"
      main_sp.write_text(
          "import base_mod;\n"
          "struct Child: base_mod.Base {\n"
          "  var y: int;\n"
          "}\n"
          "func main() {\n"
          "  let a = Child { x = 1, y = 2 };\n"
          "  let b = Child { x = 1, y = 2 };\n"
          "  let c = Child { x = 9, y = 2 };\n"
          "  let d = Child { x = 1, y = 9 };\n"
          '  print(f"{a == b}|{a != c}|{a != d}");\n'
          "}\n",
          encoding="utf-8",
      )
      py_out = root / "main.py"
      lua_out = root / "main.lua"
      transpile_file(str(main_sp), str(py_out), target="python", quiet=True)
      transpile_file(str(main_sp), str(lua_out), target="lua", quiet=True)
      py_res = subprocess.run(
          [sys.executable, str(py_out)],
          capture_output=True,
          text=True,
          check=True,
      )
      lua_bin = shutil.which("luajit") or shutil.which("lua")
      self.assertIsNotNone(lua_bin)
      assert lua_bin is not None
      lua_env = dict(os.environ)
      lua_env["LUA_PATH"] = f"{root}/?.lua;;"
      lua_res = subprocess.run(
          [lua_bin, str(lua_out)],
          capture_output=True,
          text=True,
          env=lua_env,
          check=True,
      )
      self.assertEqual(py_res.stdout.strip(), "true|true|true")
      self.assertEqual(lua_res.stdout.strip(), "true|true|true")

  def test_explicit_copy_optional_raii_custom_copy_and_ref_parity(self):
    """Explicit copy on Optional<__copy__>, Optional<Ref>, and Ref-holder."""
    code = """
    struct Cell { var v: int; }
    struct Store { var item: SharedRef<Cell>; }
    impl Store {
      func __copy__(): Store {
        return Store { item = self.item.share() };
      }
    }
    struct RefHolder { var inner: Ref<Cell>; }
    func clone_opt(s: Store?): Store? { return copy s; }
    func run_explicit_copy_checks(): String {
      var saved: Store? = none;
      {
        let local_store = Store { item = SharedRef(Cell { v = 42 }) };
        saved = clone_opt(local_store);
      }
      let empty = clone_opt(none);

      var nested: Store?? = none;
      {
        let inner: Store?? = Store { item = SharedRef(Cell { v = 55 }) };
        nested = copy inner;
      }

      var r1: Ref<Cell>? = Ref(Cell { v = 10 });
      var r2: Ref<Cell>? = copy r1;
      if var v ?= r2 { v.v = 99; }

      var h1 = RefHolder { inner = Ref(Cell { v = 7 }) };
      var h2 = copy h1;
      h2.inner.v = 88;

      let opt_num: int? = 3;
      let copied_num = copy opt_num;

      var s_val = -1;
      if let s ?= saved { s_val = s.item.v; }
      var n_val = -1;
      if let o ?= nested { if let b ?= o { n_val = b.item.v; } }
      var r_pair = -1;
      if let a ?= r1 { if let b ?= r2 { r_pair = a.v * 100 + b.v; } }
      let h_pair = h1.inner.v * 100 + h2.inner.v;
      let c_val = copied_num ?? 0;
      return f"{s_val}|{empty == none}|{n_val}|{r_pair}|{h_pair}|{c_val}";
    }
    export { run_explicit_copy_checks }
    """
    py_val, lua_val = self._execute_both(code, "run_explicit_copy_checks")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "42|true|55|1099|788|3")

  def test_no_shadowing_and_sibling_scopes_parity(self):
    """Verifies sibling scopes run identically on Python/Lua and shadowing fails compile."""
    code = """
    func run_sibling_scopes(opt: int?): int {
      var total = 0;
      {
        let tmp = 10;
        total += tmp;
      }
      {
        let tmp = 20;
        total += tmp;
      }
      for i in range(3) {
        total += i;
      }
      for i in range(4) {
        total += i;
      }
      if let v ?= opt {
        total += v;
      }
      if let v ?= opt {
        total += v * 2;
      }
      return total;
    }
    @test
    func test_siblings(): int {
      return run_sibling_scopes(5);
    }
    """
    py_val, lua_val = self._execute_both(code, "test_siblings")
    self.assertEqual(py_val, lua_val)
    # 10 + 20 + (0+1+2) + (0+1+2+3) + 5 + 10 = 54
    self.assertEqual(py_val, 54)

    from sapphire.semantics.type_checker import SemanticError

    for bad_src in (
      "func f() { let a = 1; { let a = 2; } }",
      "func f(x: int?) { if let x ?= x { let _ = x; } }",
      "func f(opt: int?) { let x = 1; guard let x ?= opt else { return; } }",
      "func f() { var i = 0; for i in range(2) { let _ = i; } }",
    ):
      with self.subTest(bad_src=bad_src):
        with self.assertRaises(SemanticError):
          self._execute_both(bad_src, "f")

  def test_raii_discard_and_preserved_bindings_parity(self):
    """Verifies repeated `_` RAII discards destroy all handles in LIFO order
    and preserved remappings (`clone` `self`, explicit `[move/copy]` captures,
    multi-clause `guard`) match between Python and Lua.
    """
    code = """
    var drop_log: [String] = [];

    struct GuardRes {
      let tag: String;
    }
    impl GuardRes {
      func __del__() {
        drop_log.push(self.tag);
      }
    }

    proto Node {
      var label: String;
      var value: int;
    }
    impl Node {
      func make_derived(var arena: Arena, delta: int): Node {
        return clone self {
          self.value = self.value + delta;
        } in arena;
      }
    }

    func check_guard(outer_fallback: int, a: int?, b: int?): int {
      guard let av ?= a; let bv ?= b; av + bv > 5 else {
        return outer_fallback;
      }
      return av * 10 + bv;
    }

    func check_explicit_capture(var acc: int): int {
      let snap = [copy acc]() -> int { return acc; };
      acc = 99;
      return snap() + acc;
    }

    func run_raii_discards() {
      let _ = GuardRes { tag = "first" };
      let _ = GuardRes { tag = "second" };
      let _ = 42;
      if true {
        let _ = 7;
      }
    }

    @test
    func run_checks(): String {
      drop_log.clear();
      run_raii_discards();
      var arena = Arena();
      var base = Node { label = "n", value = 10 } in arena;
      let derived = base.make_derived(arena, 5);
      var counter = 12;
      let cap_sum = check_explicit_capture(counter);
      let g_fail = check_guard(77, 1, 2);
      let g_ok = check_guard(77, 3, 4);
      let drops = drop_log.join(",");
      return f"{drops}|{derived.value}|{cap_sum}|{counter}|{g_fail}|{g_ok}";
    }
    """
    py_val, lua_val = self._execute_both(code, "run_checks")
    self.assertEqual(py_val, lua_val)
    self.assertEqual(py_val, "second,first|15|111|99|77|34")


if __name__ == "__main__":
  unittest.main()
