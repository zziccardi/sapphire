"""Focused Lua 5.1 execution tests for Lua statement emitter edge cases."""

import shutil
import subprocess
import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.type_checker import TypeChecker


class TestLuaStmtEmitter(unittest.TestCase):
  """Tests statement lowering, lifting, writebacks, and RAII in Lua 5.1 codegen."""

  def _transpile_and_run_lua(self, code: str, lua_tail: str) -> str:
    lua_bin = (
        shutil.which("lua") or shutil.which("lua5.1") or shutil.which("luajit")
    )
    if not lua_bin:
      self.skipTest("Lua runtime not found on PATH")
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    ast = ASTBuilder().visitProgram(parser.program())
    checker = TypeChecker()
    checker.check(ast)
    self.assertEqual(checker.errors, [], f"Unexpected errors: {checker.errors}")
    lua_code = LuaTranspiler().transpile(ast) + "\n" + lua_tail + "\n"
    proc = subprocess.run(
        [lua_bin, "-"],
        input=lua_code,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
      self.fail(f"Lua execution failed:\n{proc.stderr}\n--- CODE ---\n{lua_code}")
    return proc.stdout.strip()

  def test_optional_chain_call_with_liftable_match_arg_short_circuits(self):
    """Exercises Lua optional-chain call lifting with match arg and short-circuiting."""
    code = """
    var side_effects: int = 0;

    struct Sink {
      var total: int;
    }
    impl Sink {
      var func add(v: int): int {
        self.total += v;
        return self.total;
      }
    }

    func bump(x: int): int {
      side_effects += 1;
      return x * 10;
    }

    func run(present: bool): int {
      side_effects = 0;
      var s: Sink? = present ? Sink { total = 5 } : none;
      let res = s?.add(match 2 {
        1 -> bump(1),
        2 -> bump(2),
        ... -> bump(3),
      });
      return (res ?? -1) * 10 + side_effects;
    }
    """
    out = self._transpile_and_run_lua(code, "print(run(true), run(false))")
    # present=true -> 25*10+1=251; present=false -> (-1)*10+0=-10
    self.assertEqual(out, "251\t-10")

  def test_if_var_unwrap_array_and_map_index_writeback(self):
    """Exercises copy-out/write-back for `if var x ?= arr[0]` and `if var y ?= m["k"]`."""
    code = """
    func run(): int {
      var arr: [int?] = [10, none];
      if var x ?= arr[0] {
        x += 5;
      }
      if var miss ?= arr[1] {
        miss += 99;
      }
      var m: Map<String, int?> = {"k": 20};
      if var y ?= m["k"] {
        y += 7;
      }
      return (arr[0] ?? 0) + (arr[1] ?? 0) + (m["k"] ?? 0);
    }
    """
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "42")

  def test_multi_assign_with_destructible_and_index_targets(self):
    """Exercises live destructible teardown + index setter in multi-assignment."""
    code = """
    var drops: int = 0;

    struct Res {
      var id: int;
    }
    impl Res {
      func __del__() {
        drops += self.id;
      }
    }

    func make_pair(id: int, val: int): Res, int {
      return Res { id = id }, val;
    }

    func run(): int {
      drops = 0;
      var arr = [0, 0];
      var m: Map<String, int> = {"a": 0};
      var r = Res { id = 1 };
      r, arr[0] = make_pair(2, 10);
      r, m["a"] = make_pair(4, 20);
      return arr[0] + m["a"] + drops;
    }
    """
    # Before return: old Res(1) dropped on 1st reassign (+1), old Res(2) dropped on 2nd (+2) -> drops=3
    # Result before scope exit: 10 + 20 + 3 = 33
    out = self._transpile_and_run_lua(code, "print(run(), drops)")
    # After run() exits, Res(4) is also dropped -> total drops = 1+2+4 = 7
    self.assertEqual(out, "33\t7")

  def test_match_block_arm_with_while_and_liftable_while_yield(self):
    """Exercises Lua done-flag break for plain and liftable while loops in match arms."""
    code = """
    func run_while(target: int): int {
      return match target {
        1 -> {
          var i = 0;
          while i < 5 {
            if i == 3 {
              yield i * 10;
            }
            i += 1;
          }
          yield -1;
        },
        ... -> {
          var k = 4;
          while match k { 0 -> false, ... -> true } {
            if k == 2 {
              yield k * 100;
            }
            k -= 1;
          }
          yield -2;
        },
      };
    }
    """
    out = self._transpile_and_run_lua(code, "print(run_while(1), run_while(2))")
    self.assertEqual(out, "30\t200")

  def _transpile_lua(self, code: str) -> str:
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    ast = ASTBuilder().visitProgram(parser.program())
    checker = TypeChecker()
    checker.check(ast)
    self.assertEqual(checker.errors, [], f"Unexpected errors: {checker.errors}")
    return LuaTranspiler().transpile(ast)

  def test_direct_range_for_lowers_to_numeric_for(self):
    """Verifies direct for-in-range lowers to native Lua numeric for loops."""
    code = """
    func sum_ranges(dyn_pos: int, dyn_neg: int): int {
      var total = 0;
      for a in range(5) {
        total += a;
      }
      for b in range(2, 6) {
        total += b;
      }
      for c in range(0, 10, 3) {
        total += c;
      }
      for d in range(10, 0, -3) {
        total += d;
      }
      for e in range(0, 6, dyn_pos) {
        total += e;
      }
      for f in range(6, 0, dyn_neg) {
        total += f;
      }
      let stored = range(1, 5);
      for s in stored {
        total += s;
      }
      return total;
    }
    """
    lua_code = self._transpile_lua(code)
    user_code = lua_code.split("local sum_ranges", 1)[1]
    self.assertIn("for a = 0, (5) - 1 do", user_code)
    self.assertIn("for b = (2), (6) - 1 do", user_code)
    self.assertIn("for c = (0), (10) - 1, 3 do", user_code)
    self.assertIn("for d = (10), (0) + 1, -3 do", user_code)
    self.assertIn(
      '== 0 then _SP_RT._error("range() step argument must not be zero") end',
      user_code,
    )
    self.assertIn("local stored = _SP_RT._sapphire_range(1, 5)", user_code)
    self.assertIn("for s in stored do", user_code)
    # 0+1+2+3+4=10, 2+3+4+5=14, 0+3+6+9=18, 10+7+4+1=22,
    # 0+2+4=6, 6+4+2=12, 1+2+3+4=10 => 92
    out = self._transpile_and_run_lua(code, "print(sum_ranges(2, -2))")
    self.assertEqual(out, "92")

  def test_range_zero_step_panics_in_lua(self):
    """Verifies Lua fails fast on step == 0 for direct and stored ranges."""
    code = """
    func dyn_zero(step: int): int {
      var total = 0;
      for i in range(0, 5, step) {
        total += i;
      }
      return total;
    }

    func const_zero(): int {
      var total = 0;
      for i in range(0, 5, 0) {
        total += i;
      }
      return total;
    }

    func stored_zero(): int {
      let r = range(0, 5, 0);
      var total = 0;
      for i in r {
        total += i;
      }
      return total;
    }
    """
    out = self._transpile_and_run_lua(
      code,
      "local ok1, e1 = pcall(dyn_zero, 0)\n"
      "local ok2, e2 = pcall(const_zero)\n"
      "local ok3, e3 = pcall(stored_zero)\n"
      "print(tostring(ok1), tostring(ok2), tostring(ok3), "
      "tostring(e1):find('step argument must not be zero') ~= nil, "
      "tostring(e2):find('step argument must not be zero') ~= nil, "
      "tostring(e3):find('step argument must not be zero') ~= nil)",
    )
    self.assertEqual(out, "false\tfalse\tfalse\ttrue\ttrue\ttrue")

  def test_lifted_expressions_emit_zero_iifes_and_preserve_short_circuit(self):
    """Verifies ??, ?:, ?., optional cast, and chained map.get emit zero IIFEs."""
    code = """
    var calls: int = 0;

    struct Box {
      var val: int;
    }
    impl Box {
      func add(x: int): int {
        return self.val + x;
      }
    }

    func bump(x: int): int {
      calls += 1;
      return x;
    }

    func run(present: bool): int {
      calls = 0;
      let b: Box? = present ? Box { val = 10 } : none;
      let field_v = b?.val ?? bump(100);
      let call_v = b?.add(bump(5)) ?? 0;
      let cast_opt: int? = present ? (7 as int?) : none;
      let cast_v = cast_opt ?? 0;
      let grid: [int: [int: int]] = { 0: { 1: 42 } };
      let hit = grid.get(0)?.get(1) ?? -1;
      let miss = grid.get(9)?.get(1) ?? bump(3);
      let flag = present && ((b?.val ?? 0) > 0);
      let flag_v = flag ? 1 : 0;
      return field_v + call_v + cast_v + hit + miss + flag_v + calls * 1000;
    }
    """
    lua_code = self._transpile_lua(code)
    user_code = lua_code.split("local calls = 0", 1)[1]
    self.assertNotIn("(function(", user_code)
    # present=true:
    #   field_v=10 (no bump), call_v=15 (bump #1), cast_v=7,
    #   hit=42, miss=3 (bump #2), flag_v=1, calls=2 => 2078
    # present=false:
    #   field_v=100 (bump #1), call_v=0 (no bump!), cast_v=0,
    #   hit=42, miss=3 (bump #2), flag_v=0, calls=2 => 2145
    out = self._transpile_and_run_lua(code, "print(run(true), run(false))")
    self.assertEqual(out, "2078\t2145")

  def test_luajit_trace_friendly_nested_range_map_coalesce(self):
    """Verifies nested range + map.get + ?? compiles without LuaJIT trace aborts."""
    luajit_bin = shutil.which("luajit")
    if not luajit_bin:
      self.skipTest("luajit not found on PATH")
    code = """
    func bench_grid(): int {
      var grid: [int: [int: int]] = {};
      for y in range(0, 40) {
        var row: [int: int] = {};
        for x in range(0, 40) {
          row[x] = (x + y) % 3;
        }
        grid[y] = move row;
      }
      var total = 0;
      for rep in range(0, 20) {
        for y in range(0, 40) {
          for x in range(0, 40) {
            let v = grid.get(y)?.get(x) ?? 0;
            total += v;
          }
        }
      }
      return total;
    }
    """
    lua_code = self._transpile_lua(code) + "\nprint(bench_grid())\n"
    proc = subprocess.run(
        [luajit_bin, "-jv", "-"],
        input=lua_code,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
      self.fail(f"LuaJIT execution failed:\n{proc.stderr}")
    self.assertEqual(proc.stdout.strip(), "31980")
    self.assertNotIn("NYI: bytecode FNEW", proc.stderr)
    self.assertNotIn("NYI: bytecode UCLO", proc.stderr)
    self.assertNotIn("inner loop in root trace", proc.stderr)

  def test_array_and_map_for_loops_native_and_stateless(self):
    """Verifies array loops lower to FORL and handle [int?], for var, and continue."""
    code = """
    func run(): int {
      var opts: [int?] = [10, none, 20, 30];
      var sum = 0;
      for v in opts {
        if let n ?= v {
          if n == 20 {
            continue;
          }
          sum += n;
        }
      }
      var nums = [1, 2, 3];
      for var x in nums {
        x = x * 10;
      }
      for x in nums {
        sum += x;
      }
      var m: [String: int?] = {"a": 5, "b": none, "c": 7};
      for k, v in m {
        if let n ?= v {
          sum += n;
        }
      }
      return sum;
    }
    """
    lua_code = self._transpile_lua(code)
    user_code = lua_code.split("local run", 1)[1]
    self.assertNotIn("_sapphire_iter_array", user_code)
    self.assertIn("for _for_idx_", user_code)
    # 10+30=40, 10+20+30=60, 5+7=12 => 112
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "112")

  def test_luajit_zero_fnew_nested_array_and_map_iteration(self):
    """Verifies nested array + map iteration produces zero FNEW/UCLO/inner-loop aborts."""
    luajit_bin = shutil.which("luajit")
    if not luajit_bin:
      self.skipTest("luajit not found on PATH")
    code = """
    func run(): int {
      var rows: [[int]] = [];
      for y in range(0, 20) {
        var row: [int] = [];
        for x in range(0, 20) {
          row.push(x + y);
        }
        rows.push(move row);
      }
      var m: [int: int] = {};
      for i in range(0, 20) {
        m[i] = i * 2;
      }
      var total = 0;
      for rep in range(0, 10) {
        for row in rows {
          for v in row {
            total += v;
          }
        }
        for k, v in m {
          total += k + v;
        }
      }
      return total;
    }
    """
    lua_code = self._transpile_lua(code) + "\nprint(run())\n"
    proc = subprocess.run(
        [luajit_bin, "-jv", "-"],
        input=lua_code,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
      self.fail(f"LuaJIT execution failed:\n{proc.stderr}")
    # sum(x+y for 0..19 x 0..19) = 20*20*19 = 7600; sum(3*i for 0..19) = 570
    # 10 * (7600 + 570) = 81700
    self.assertEqual(proc.stdout.strip(), "81700")
    self.assertNotIn("NYI: bytecode FNEW", proc.stderr)
    self.assertNotIn("NYI: bytecode UCLO", proc.stderr)
    self.assertNotIn("inner loop in root trace", proc.stderr)

  def test_block_lambda_upvalue_mutation_and_loop_capture(self):
    """Verifies block-lambda mutable capture and per-iteration loop capture in Lua 5.1."""
    code = """
    func apply_twice(fn: (int) -> int, v: int): int {
      return fn(v) + fn(v);
    }

    func run(): int {
      var total = 0;
      let bump: (int) -> int = (x: int) -> {
        total += x;
        return total;
      };
      let first = apply_twice(bump, 5);
      // first = 5 + 10 = 15, total = 10

      var funcs: [(int) -> int] = [];
      for i in range(1, 4) {
        let k = i;
        funcs.push((x: int) -> x + k);
      }
      var sum = 0;
      for f in funcs {
        sum += f(10);
      }
      // sum = 11 + 12 + 13 = 36
      return first * 1000 + total * 100 + sum;
    }
    """
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "16036")

  def test_shared_ref_bool_false_and_equality(self):
    """Verifies SharedRef(false) unwraps and SharedRef uses handle identity."""
    code = """
    func run(): String {
      let a: SharedRef<[bool]> = SharedRef<[bool]>([false, true]);
      let a_shared: SharedRef<[bool]> = a.share();
      let b: SharedRef<[bool]> = SharedRef<[bool]>([false, true]);
      let c: SharedRef<[bool]> = SharedRef<[bool]>([true, true]);
      let eq_alias = a == a_shared;
      let eq_distinct = a == b;
      let eq_diff = a == c;
      return f"{eq_alias},{eq_distinct},{eq_diff}";
    }
    """
    out = self._transpile_and_run_lua(
      code,
      "print(run(), tostring(_SP_RT._unwrap_read(SharedRef(false))),"
      " tostring(_SP_RT._unwrap_write(SharedRef(false))))",
    )
    self.assertEqual(out, "true,false,false\tfalse\tfalse")

  def test_shared_ref_struct_with_strong_weak_fields(self):
    """Verifies SharedRef does not confuse user structs having strong/weak fields."""
    code = """
    struct Stats {
      var strong: int;
      var weak: int;
    }
    func run(): int {
      let s: SharedRef<Stats> = SharedRef<Stats>(Stats { strong = 7, weak = 3 });
      return s.strong * 10 + s.weak;
    }
    """
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "73")

  def test_neg_zero_normalization_lua(self):
    """Verifies int cast and string-to-int normalize -0.0 to 0 in Lua."""
    code = """
    func run(): String {
      let a = (-0.0) as int;
      let b = "-0".to_int() ?? -1;
      let c = (-0.0) / 1.0;
      return f"{a},{b},{c as int}";
    }
    """
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "0,0,0")

  def test_return_identifier_evaluated_before_raii_teardown(self):
    """Verifies `return g` evaluates before local RAII destructors run."""
    code = """
    var g: int = 10;
    struct Hook {
      var id: int;
    }
    impl Hook {
      func __del__() {
        g = 99;
      }
    }
    func run(): int {
      let h = Hook { id = 1 };
      return g;
    }
    """
    out = self._transpile_and_run_lua(code, "print(run(), g)")
    self.assertEqual(out, "10\t99")

  def test_guard_multi_clause_else_with_short_circuit_expr(self):
    """Verifies multi-clause guard else block isolates lifted short-circuit temps."""
    code = """
    func check(a: int?, b: int?, fallback: int?): int {
      guard let x ?= a; let y ?= b else {
        return fallback ?? -1;
      }
      return x + y;
    }
    """
    out = self._transpile_and_run_lua(
      code,
      "print(check(nil, 5, 42), check(10, nil, 7), check(3, 4, nil))",
    )
    self.assertEqual(out, "42\t7\t7")

  def test_nested_optional_literals_and_raii_lua(self):
    """Verifies T?? in array/map literals and RAII teardown of Res?? in Lua."""
    code = """
    var drops: int = 0;
    struct Res {
      var id: int;
    }
    impl Res {
      func __del__() {
        drops += self.id;
      }
    }
    func run(): String {
      let arr: [int??] = [none, 5];
      let a0 = arr[0] == none;
      let a1 = arr[1] != none;
      let m: [String: int??] = {"k": none, "v": 9};
      let m0 = m["k"] == none;
      let m1 = m["v"] != none;
      {
        let r: Res?? = Res { id = 11 };
      }
      return f"{a0},{a1},{m0},{m1},{drops}";
    }
    """
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "true,true,true,true,11")

  def test_lambda_return_inside_del_lua(self):
    """Verifies a lambda with `return` inside `__del__` does not emit `break`."""
    code = """
    var log_val: int = 0;
    struct Item {
      var v: int;
    }
    impl Item {
      func __del__() {
        let f: (int) -> int = (x: int) -> {
          return x + 1;
        };
        log_val = f(self.v);
      }
    }
    func run(): int {
      {
        let it = Item { v = 41 };
      }
      return log_val;
    }
    """
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "42")

  def test_dev_mode_love_update_uses_declared_param_name(self):
    """Verifies dev_mode @export('love.update') uses the function's param name."""
    code = """
    @export("love.update")
    func tick(delta: float) {
      let x = delta;
    }
    """
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    ast = ASTBuilder().visitProgram(parser.program())
    checker = TypeChecker()
    checker.check(ast)
    self.assertEqual(checker.errors, [])
    lua_code = LuaTranspiler(dev_mode=True).transpile(ast)
    user_code = lua_code.split("function love.update", 1)[1]
    self.assertIn("_SP_DEV_WATCHER.check(delta)", user_code)
    self.assertNotIn("_SP_DEV_WATCHER.check(dt)", user_code)

  def test_module_spill_does_not_shadow_for_if_let_guard_locals(self):
    """Verifies >120 top-level decls do not shadow for / if-let / guard locals."""
    decls = "\n".join(f"let g_{i}: int = {i};" for i in range(125))
    code = (
      decls
      + """
    let item: int = 999;
    let found: int = 888;
    let kept: int = 777;

    func run(opt: int?): int {
      var total = 0;
      for item in range(1, 4) {
        total += item;
      }
      if let found ?= opt {
        total += found;
      }
      guard let kept ?= opt else {
        return -1;
      }
      return total + kept;
    }
    """
    )
    out = self._transpile_and_run_lua(code, "print(_MOD.run(10))")
    # 1+2+3 + 10 + 10 = 26 (not 999/888/777)
    self.assertEqual(out, "26")

  def test_inline_lambda_exprs_and_reordered_struct_literal_lua(self):
    """Covers inline ??, ?., optional float->int cast, and reordered struct literal eval order."""
    code = """
    var order: int = 0;

    struct Box {
      var v: int;
    }
    impl Box {
      func get_v(): int { return self.v; }
    }

    struct Pair {
      var a: int;
      var b: int;
      var c: int? = 9;
    }

    func step(n: int): int {
      order = order * 10 + n;
      return order;
    }

    func run(): String {
      order = 0;
      let f_coal: (int?) -> int = (x: int?) -> x ?? 7;
      let f_cast: (int) -> int? = (x: int) -> x as int?;
      let f_chain: (Box?) -> int = (b: Box?) -> b?.get_v() ?? -1;
      let p = Pair { b = step(1), a = step(2) };
      let r1 = f_coal(none);
      let r2 = f_cast(3) ?? -1;
      let r3 = f_chain(Box { v = 5 });
      let r4 = f_chain(none);
      return f"{r1},{r2},{r3},{r4},{p.a},{p.b},{p.c ?? 0}";
    }
    """
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "7,3,5,-1,12,1,9")

  def test_codegen_edge_paths_lua_and_python(self):
    """Covers inline ?.field, inline clone init, reordered static/SharedRef calls, static coroutine, f-string join fallback, and named base init."""
    from sapphire.code_gen.python_transpiler import PythonTranspiler

    code = """
    var trace: int = 0;

    func bump(n: int): int {
      trace = trace * 10 + n;
      return trace;
    }

    struct Base {
      var a: int;
      var b: int;
      var opt: int? = 4;
    }
    impl Base {
      func __init__(a: int, b: int, opt: int? = 4) {
        self.a = a;
        self.b = b;
        self.opt = opt;
      }
      static func pair_sum(x: int, y: int): int {
        return x * 100 + y;
      }
      func method_sum(x: int, y: int): int {
        return self.a + x * 10 + y;
      }
      static func counter(start: int): Coroutine<int> {
        yield start;
        yield start + 1;
      }
    }

    struct Derived : Base {
      var extra: int;
    }
    impl Derived {
      func __init__(e: int) : Base(b = 2, a = 1) {
        self.extra = e;
      }
    }

    proto Unit {
      var hp: int = 10;
    }

    func run(): String {
      trace = 0;
      let f_fld: (Base?) -> int = (b: Base?) -> b?.a ?? -1;
      let d = Derived(7);
      let s1 = Base.pair_sum(y = bump(1), x = bump(2));
      let sr: SharedRef<Base> = SharedRef<Base>(Base(3, 4));
      let s2 = sr.method_sum(y = bump(3), x = bump(4));
      var co = Base.counter(5);
      let c1 = co.step() ?? -1;
      var a = Arena();
      let u = Unit { hp = 10 } in a;
      let f_clone: (Unit) -> Unit = (src: Unit) -> clone src { self.hp = 99; } in a;
      let u2 = f_clone(u);
      let name = "bob";
      let opt: int? = 8;
      let escaped = f"a=\\"x\\" {name} {c1} {opt}";
      let f1 = f_fld(Base(6, 7));
      return f"{f1},{d.a},{d.b},{d.extra},{s1},{s2},{u2.hp},{escaped.size()}";
    }
    """
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    ast = ASTBuilder().visitProgram(parser.program())
    checker = TypeChecker()
    checker.check(ast)
    self.assertEqual(checker.errors, [], f"Unexpected errors: {checker.errors}")
    py_code = PythonTranspiler().transpile(ast)
    self.assertIn("def counter", py_code)
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "6,1,2,7,1201,12466,99,13")

  def test_eval_order_lifted_call_tracks_moved_raii_arg(self):
    """Lifted out-of-order named calls destroy moved RAII args deterministically."""
    code = """
    var log: [int] = [];
    struct Res { var id: int; }
    impl Res {
      func __del__() { log.push(self.id); }
    }
    func side(): int { log.push(100); return 7; }
    func consume(a: Res, b: int): int { return a.id + b; }
    func run(): String {
      log.clear();
      var r = Res { id = 5 };
      let sum = consume(b = side(), a = move r);
      log.push(999);
      return f"{sum}:{log[0]},{log[1]},{log[2]}";
    }
    """
    out = self._transpile_and_run_lua(code, "print(run())")
    # Evaluation order: side() -> 100, consume(a, b) destroys moved r -> 5,
    # then log.push(999) -> 999 (must NOT double-drop at scope exit!).
    self.assertEqual(out, "12:100,5,999")

  def test_lua_rt_cache_preserves_string_literals_and_dev_watcher_runs(self):
    """Module-local RT cache doesn't corrupt strings; _SP_DEV_WATCHER executes."""
    import os
    import shutil
    import subprocess
    import tempfile

    from sapphire.code_gen.lua_runtime import (
      LUA_DEV_RELOAD_WATCHER,
      LUA_RUNTIME_PREAMBLE,
    )

    code = """
    func run(): String {
      let s = "_SP_RT._setmetatable";
      return f"{s}:{s.size()}";
    }
    """
    out = self._transpile_and_run_lua(code, "print(run())")
    self.assertEqual(out, "_SP_RT._setmetatable:20")

    lua_bin = (
      shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found")
    with tempfile.TemporaryDirectory() as tmp:
      driver_path = os.path.join(tmp, "driver.lua")
      with open(driver_path, "w", encoding="utf-8") as fh:
        fh.write(
          LUA_RUNTIME_PREAMBLE
          + "\n"
          + LUA_DEV_RELOAD_WATCHER
          + """
local reloads = 0
local mtimes = { ["hotmod.lua"] = 1, [".sapphire_reload"] = 1 }
love = {
  filesystem = {
    getInfo = function(p)
      if mtimes[p] then return { modtime = mtimes[p] } end
      return nil
    end,
    read = function(p)
      if p == ".sapphire_reload" then return "hotmod.lua\\n" end
      return nil
    end,
    load = function(p)
      if p == "hotmod.lua" then
        return function() reloads = reloads + 1 end
      end
      return nil, "syntax fail"
    end,
  }
}
_SP_DEV_WATCHER.register_file("hotmod.lua")
_SP_DEV_WATCHER.register_file("hotmod.lua")
_SP_DEV_WATCHER.check(0.2)
mtimes["hotmod.lua"] = 2
_SP_DEV_WATCHER.check(0.2)
mtimes[".sapphire_reload"] = 2
_SP_DEV_WATCHER.check(0.2)
-- Simultaneous .sapphire_reload + hotmod.lua update on one tick reloads once.
mtimes["hotmod.lua"] = 3
mtimes[".sapphire_reload"] = 3
_SP_DEV_WATCHER.check(0.2)
-- Re-running LUA_DEV_RELOAD_WATCHER preserves watcher state across reloads.
assert((loadstring or load)("""
          + repr(LUA_DEV_RELOAD_WATCHER)
          + """))()
assert(_G._SP_DEV_WATCHER.last_modified["hotmod.lua"] == 3, "lost mtime state")
print("RELOADS=" .. tostring(reloads))
"""
        )
      proc = subprocess.run(
        [lua_bin, driver_path], capture_output=True, text=True, timeout=10
      )
      self.assertEqual(proc.returncode, 0, proc.stderr)
      self.assertIn("RELOADS=3", proc.stdout)

  def test_dev_watcher_reloads_dependencies_before_main_and_patches_in_place(self):
    """Verifies dependencies reload & patch _sp_mod_ tables in place before main.lua."""
    import os
    import shutil
    import subprocess
    import tempfile

    from sapphire.code_gen.lua_runtime import (
      LUA_DEV_RELOAD_WATCHER,
      LUA_RUNTIME_PREAMBLE,
    )

    lua_bin = (
      shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
    )
    if not lua_bin:
      self.skipTest("Lua interpreter not found")

    with tempfile.TemporaryDirectory() as tmp:
      driver_path = os.path.join(tmp, "driver.lua")
      with open(driver_path, "w", encoding="utf-8") as fh:
        fh.write(
          LUA_RUNTIME_PREAMBLE
          + "\n"
          + LUA_DEV_RELOAD_WATCHER
          + """
local order = {}
local mtimes = {
  ["sub/mod.lua"] = 1,
  ["main.lua"] = 1,
  [".sapphire_reload"] = 1,
}
local dep_table = { BONUS = 10, LEGACY = 99 }
package.loaded["_sp_mod_sub.mod"] = dep_table
local caller_ref = dep_table
local observed_bonus = nil

love = {
  filesystem = {
    getInfo = function(p)
      if mtimes[p] then return { modtime = mtimes[p] } end
      return nil
    end,
    read = function(p)
      if p == ".sapphire_reload" then return "main.lua\\n" end
      return nil
    end,
    load = function(p)
      if p == "sub/mod.lua" then
        return function()
          table.insert(order, "dep")
          return { BONUS = 42 }
        end
      elseif p == "main.lua" then
        return function()
          table.insert(order, "main")
          observed_bonus = package.loaded["_sp_mod_sub.mod"].BONUS
        end
      end
      return nil, "missing"
    end,
  }
}

_SP_DEV_WATCHER.register_file("sub/mod.lua")
_SP_DEV_WATCHER.check(0.2)
mtimes["sub/mod.lua"] = 2
mtimes["main.lua"] = 2
mtimes[".sapphire_reload"] = 2
_SP_DEV_WATCHER.check(0.2)
assert(caller_ref == package.loaded["_sp_mod_sub.mod"], "table identity changed")
assert(caller_ref.BONUS == 42, "caller_ref did not see updated BONUS")
assert(caller_ref.LEGACY == nil, "stale key was not removed")
assert(observed_bonus == 42, "main did not see updated BONUS")
print("ORDER=" .. table.concat(order, ","))
"""
        )
      proc = subprocess.run(
        [lua_bin, driver_path], capture_output=True, text=True, timeout=10
      )
      self.assertEqual(proc.returncode, 0, proc.stderr)
      self.assertIn("ORDER=dep,main", proc.stdout)


if __name__ == "__main__":
  unittest.main()
