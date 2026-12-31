"""Unit tests for Phase 2A AST-to-MIR lowering (structs, modules & generics)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

from sapphire.mir import (
  MirProgram,
  dumps_mir_json,
  lower_file,
  lower_source,
  print_mir,
  verify_mir,
)
from tools.native_runner import resolve_native_binary

_REPO_ROOT = os.path.abspath(
  os.path.join(os.path.dirname(__file__), "..", "..")
)


class MirLowererStructsTest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def _assert_python_and_rust_parity(self, prog: MirProgram) -> str:
    py_errors = verify_mir(prog)
    self.assertEqual(py_errors, [], msg=f"Python MIR errors: {py_errors}")
    py_text = print_mir(prog)
    with tempfile.TemporaryDirectory() as tmpdir:
      smir_path = os.path.join(tmpdir, "prog.smir.json")
      with open(smir_path, "w", encoding="utf-8") as fh:
        fh.write(dumps_mir_json(prog))
      verify_proc = subprocess.run(
        [self.native_bin, "verify", smir_path],
        capture_output=True,
        text=True,
      )
      self.assertEqual(
        verify_proc.returncode,
        0,
        msg=f"Rust verify failed:\n{verify_proc.stderr}",
      )
      print_proc = subprocess.run(
        [self.native_bin, "print", smir_path],
        capture_output=True,
        text=True,
      )
      self.assertEqual(print_proc.returncode, 0, msg=print_proc.stderr)
      self.assertEqual(print_proc.stdout, py_text)
    return py_text

  def test_struct_fields_methods_ctor_copy_and_empty_struct(self) -> None:
    src = """
    struct Empty {}

    struct Point {
      var x: int = 1;
      var y: int = 2;
    }

    impl Point {
      func __init__(x: int, y: int) {
        self.x = x;
        self.y = y;
      }

      func __copy__(): Point {
        return Point(self.x * 10, self.y * 10);
      }

      var func shift(dx: int) {
        self.x += dx;
      }

      func sum(): int {
        return self.x + self.y;
      }

      static func origin(): Point {
        return Point(0, 0);
      }
    }

    func use_all(): int {
      let _e = Empty {};
      var p = Point(3, 4);
      p.shift(2);
      let c = copy p;
      let ox = Point.origin().x;
      return p.sum() + c.sum() + ox;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("struct Empty {};", text)
    self.assertIn("[copy: Point.__copy__]", text)
    self.assertIn("func Point.__init__(", text)
    self.assertIn("explicit_copy ", text)

  def test_inheritance_ancestor_dispatch_and_inherited_method(self) -> None:
    src = """
    struct Base {
      var a: int = 10;
    }

    impl Base {
      var func bump(delta: int = 5) {
        self.a += delta;
      }

      func read_a(): int {
        return self.a;
      }
    }

    struct Mixin {
      var b: int = 2;
    }

    impl Mixin {
      var func scale(k: int) {
        self.b *= k;
      }
    }

    struct Child: Base, Mixin {
      var c: int = 3;
    }

    impl Child {
      var func step(d: int) {
        Base.bump(self, delta = d);
        Mixin.scale(self, self.c);
      }
    }

    func run(): int {
      var ch = Child {};
      ch.step(4);
      return ch.read_a() + ch.b;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("Child.__ancestor__Base.bump", text)
    self.assertIn("Child.__ancestor__Mixin.scale", text)
    self.assertIn("Child.read_a", text)

  def test_generics_static_consts_aliases_and_runtime_globals(self) -> None:
    src = """
    struct Consts {
      static let BASE = 10;
    }

    struct ChildConsts: Consts {
      static let EXTRA = 5;
    }

    struct Box<T> {
      var val: T;
    }

    impl Box<T> {
      func get(): T {
        return copy self.val;
      }
    }

    let FOLDED = (Consts.BASE * 2 + 4) / 2 - 1;
    let FLAG = true && (FOLDED > 5);
    let PICK = FLAG ? ChildConsts.EXTRA : 0;
    let GLOBAL_BOX = Box<int> { val = PICK };
    let ConstAlias = Consts;

    func check(): int {
      let LocalAlias = ConstAlias;
      let b = copy GLOBAL_BOX;
      return b.get() + LocalAlias.BASE + FOLDED;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIsNotNone(prog.init_globals)
    self.assertIn("global let FOLDED: int = 11;", text)
    self.assertIn("global let FLAG: bool = true;", text)
    self.assertIn("global let PICK: int = 5;", text)
    self.assertIn("func __sapphire_init_globals(): void", text)

  def test_cross_module_struct_inheritance_enum_and_std_math(self) -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
      base_path = os.path.join(tmpdir, "geom.sp")
      main_path = os.path.join(tmpdir, "app.sp")
      with open(base_path, "w", encoding="utf-8") as fh:
        fh.write(
          """
          export { Axis, BaseVec, BASE_BIAS, helper_mul }

          enum Axis { X = 1, Y = 2 }

          let BASE_BIAS: int = 7;

          struct BaseVec {
            var x: int = BASE_BIAS;
          }

          impl BaseVec {
            var func add_x(dx: int) {
              self.x += dx;
            }
          }

          func helper_mul(a: int, b: int): int {
            return a * b;
          }
          """
        )
      with open(main_path, "w", encoding="utf-8") as fh:
        fh.write(
          """
          import geom;
          import std.math;

          struct Vec2: geom.BaseVec {
            var y: int = 3;
          }

          func main(): int {
            var v = Vec2 {};
            v.add_x(math.abs(-4));
            let axis_val = match geom.Axis.Y {
              geom.Axis.X -> 10,
              geom.Axis.Y -> 20,
              ... -> 0,
            };
            return geom.helper_mul(v.x, v.y) + axis_val + geom.BASE_BIAS;
          }
          """
        )
      prog = lower_file(main_path)
      text = self._assert_python_and_rust_parity(prog)
      self.assertIn("enum geom.Axis", text)
      self.assertIn("struct geom.BaseVec", text)
      self.assertIn("@intrinsic(StdMath.abs)", text)

  def test_std_math_min_lowers_to_intrinsic(self) -> None:
    src = """
    import std.math;
    func f(): int {
      return math.min(1, 2);
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("@intrinsic(StdMath.min)", text)

  def test_struct_init_zero_defaults_rvalue_copy_and_const_folding(
    self,
  ) -> None:
    src = """
    enum Mode { A = 1, B = 2 }

    let MOD_CONST: int = (+17 % 5) + (true ? 10 : 20);
    let FLAG_CONST: bool = (true && !false) || false;

    struct Inner {
      var n: int;
    }

    struct Full {
      var a: int;
      var b: float;
      var c: bool;
      var d: int?;
      var e: Mode;
      var sub: Inner;
    }

    impl Full {
      func __init__(a: int) {
        self.a = a;
        self.b = 1.5;
        self.c = true;
        self.e = Mode.A;
        self.sub = Inner { n = a };
      }
    }

    struct Base {
      var v: int = 2;
    }

    impl Base {
      func get(): int {
        return self.v;
      }
    }

    struct Child: Base {
      var opt: int?;
    }

    impl Child {
      func double_base(): int {
        return Base.get(self) + Base.get(self);
      }
    }

    func make_child(): Child {
      return Child { v = 4 };
    }

    func main(): int {
      let full = Full(MOD_CONST);
      let cpy = copy make_child();
      return full.a + cpy.double_base() + (FLAG_CONST ? 1 : 0);
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("Full.__init__", text)
    self.assertIn("copy ", text)

  def test_empty_trait_and_imported_static_struct_const(self) -> None:
    trait_prog = lower_source(
      "trait T { func f(): int; }\nfunc run(t: T): int { return t.f(); }\n"
    )
    self._assert_python_and_rust_parity(trait_prog)

    with tempfile.TemporaryDirectory() as tmp:
      mod_path = os.path.join(tmp, "cfg.sp")
      main_path = os.path.join(tmp, "main.sp")
      with open(mod_path, "w", encoding="utf-8") as handle:
        handle.write(
          """
          export { Limits }
          struct Limits {
            static let MAX: int = 64;
            var cur: int = 0;
          }
          """
        )
      with open(main_path, "w", encoding="utf-8") as handle:
        handle.write(
          """
          import cfg;
          func main(): int {
            let lim = cfg.Limits {};
            return lim.cur + cfg.Limits.MAX;
          }
          """
        )
      prog = lower_file(main_path)
      text = self._assert_python_and_rust_parity(prog)
      self.assertIn("struct cfg.Limits", text)

      # Two imported modules sharing the same filename stem get unique keys.
      dir_a = os.path.join(tmp, "a")
      dir_b = os.path.join(tmp, "b")
      os.makedirs(dir_a)
      os.makedirs(dir_b)
      with open(os.path.join(dir_a, "util.sp"), "w", encoding="utf-8") as h:
        h.write("export { val }\nfunc val(): int { return 1; }\n")
      with open(os.path.join(dir_b, "util.sp"), "w", encoding="utf-8") as h:
        h.write("export { val }\nfunc val(): int { return 2; }\n")
      dup_main = os.path.join(tmp, "dup_main.sp")
      with open(dup_main, "w", encoding="utf-8") as h:
        h.write(
          "import a.util as ua;\n"
          "import b.util as ub;\n"
          "func main(): int { return ua.val() + ub.val(); }\n"
        )
      dup_prog = lower_file(dup_main)
      dup_text = self._assert_python_and_rust_parity(dup_prog)
      self.assertIn("util_1.val", dup_text)

  def test_static_float_const_folding_and_non_finite_fallback(self) -> None:
    """Covers float +/-// const folding, int widening, and non-finite guards."""
    half = "1" + "0" * 200 + ".0"
    src = f"""
    let SUM: float = 1.5 + 2.5;
    let DIFF: float = 5.0 - 1.25;
    let QUOT: float = 9.0 / 2.0;
    let WIDENED: float = 4;
    let INF_VAL: float = {half} * {half};
    func read_consts(): float {{
      let ok = SUM + DIFF + QUOT + WIDENED;
      if ok > 0.0 {{
        return ok;
      }}
      return INF_VAL;
    }}
    """
    prog = lower_source(src)
    self.assertEqual(verify_mir(prog), [])
    text = print_mir(prog)
    self.assertIn("global let SUM: float = 4.0;", text)
    self.assertIn("global let DIFF: float = 3.75;", text)
    self.assertIn("global let QUOT: float = 4.5;", text)
    self.assertIn("global let WIDENED: float = 4.0;", text)
    self.assertIn("global let INF_VAL: float;", text)


class MirCrossModuleExternAndCacheTest(unittest.TestCase):
  """Python-only MIR tests for `@extern` dedup and multi-file session cache."""

  def test_cross_module_extern_globals_deduplicate_and_upgrade_mut(
    self,
  ) -> None:
    """Verifies shared `@extern` globals deduplicate across modules."""
    from sapphire.mir.lowerer_state import MirLoweringError

    with tempfile.TemporaryDirectory() as tmp:
      with open(os.path.join(tmp, "api.sp"), "w", encoding="utf-8") as fh:
        fh.write(
          """
          export { Service, Engine }
          trait Service { static func mul(x: int): int; }
          struct Engine { var service: Service; }
          """
        )
      with open(os.path.join(tmp, "consumer.sp"), "w", encoding="utf-8") as fh:
        fh.write(
          """
          import api;
          export { run_service }
          @extern
          let host: api.Engine;
          @extern("shared_alias")
          let aliased_flag: int;
          func run_service(v: int): int {
            return host.service.mul(v) + aliased_flag;
          }
          """
        )
      main_path = os.path.join(tmp, "main.sp")
      with open(main_path, "w", encoding="utf-8") as fh:
        fh.write(
          """
          import api;
          import consumer;
          @extern
          var host: api.Engine;
          @extern("shared_alias")
          var flag_writer: int;
          struct DoubleService {}
          impl api.Service for DoubleService {
            static func mul(x: int): int { return x * 2; }
          }
          @test
          func test_shared_extern(): int {
            host = api.Engine { service = DoubleService {} };
            flag_writer = 3;
            return consumer.run_service(5);
          }
          """
        )
      prog = lower_file(main_path)
      self.assertEqual(verify_mir(prog), [])
      host_globals = [g for g in prog.globals if g.name == "host"]
      self.assertEqual(len(host_globals), 1)
      self.assertTrue(host_globals[0].mutable)
      alias_globals = [g for g in prog.globals if g.name == "shared_alias"]
      self.assertEqual(len(alias_globals), 1)
      self.assertTrue(alias_globals[0].mutable)

      # Conflicting `@extern` types across modules fail fast.
      bad_path = os.path.join(tmp, "bad_conflict.sp")
      with open(bad_path, "w", encoding="utf-8") as fh:
        fh.write(
          """
          import consumer;
          @extern
          var host: int;
          func main(): int { return host + consumer.run_service(1); }
          """
        )
      with self.assertRaises(MirLoweringError) as ctx:
        lower_file(bad_path)
      self.assertIn("Conflicting '@extern' global 'host'", str(ctx.exception))

  def test_sequential_lower_file_preserves_cached_inherited_ast(self) -> None:
    """Sequential `lower_file()` calls preserve cached base-module sessions."""
    from sapphire.semantics.import_loader import ImportLoaderMixin

    ImportLoaderMixin.clear_cache()
    with tempfile.TemporaryDirectory() as tmp:
      with open(os.path.join(tmp, "consts.sp"), "w", encoding="utf-8") as fh:
        fh.write("export { OFFSET }\nlet OFFSET = 8;\n")
      with open(os.path.join(tmp, "base.sp"), "w", encoding="utf-8") as fh:
        fh.write(
          """
          import consts;
          export { Base }
          struct Base { var h: int = consts.OFFSET; }
          impl Base {
            func get_offset(): int { return consts.OFFSET; }
          }
          """
        )
      with open(os.path.join(tmp, "child.sp"), "w", encoding="utf-8") as fh:
        fh.write(
          """
          import base;
          export { Child }
          struct Child: base.Base {}
          """
        )
      first_path = os.path.join(tmp, "first_test.sp")
      with open(first_path, "w", encoding="utf-8") as fh:
        fh.write(
          """
          import base;
          @test
          func test_base(): int {
            let b = base.Base {};
            return b.get_offset();
          }
          """
        )
      second_path = os.path.join(tmp, "second_test.sp")
      with open(second_path, "w", encoding="utf-8") as fh:
        fh.write(
          """
          import child;
          @test
          func test_child(): int {
            let c = child.Child {};
            return c.get_offset();
          }
          """
        )
      prog1 = lower_file(first_path)
      self.assertEqual(verify_mir(prog1), [])
      prog2 = lower_file(second_path)
      self.assertEqual(verify_mir(prog2), [])

  def test_only_functions_reachability_and_optional_empty_literals(
    self,
  ) -> None:
    """Covers `_collect_sema_type_names`, optional `{}`/`[]`, and init_globals."""
    src = """
    struct Item { var x: int = 1; }
    struct Child: Item {}
    struct Box { var grid: [int: [int: Item]]?; var list: [Item]?; }
    let SEED: [int] = [1, 2];
    func gen(): Coroutine<Item> { yield Item { x = 1 }; }
    func pair(a: Item): Item, Item { return copy a, Item { x = 2 }; }
    func helper(
      r: Ref<Item>,
      arr: [Child],
      mp: [int: Item],
      cb: (Item) -> Item
    ): int {
      let b = Box { grid = {}, list = [] };
      var c = gen();
      let _step = c.step();
      let x, y = pair(cb(Item { x = r.x }));
      var n = SEED.size() + arr.size() + mp.size() + x.x + y.x;
      if let g ?= b.grid { n += g.size(); }
      if let l ?= b.list { n += l.size(); }
      return n;
    }
    func unused(): int { return 0; }
    """
    prog = lower_source(src, only_functions={"helper"})
    self.assertEqual(verify_mir(prog), [])
    self.assertNotIn("unused", [fn.name for fn in prog.functions])
    self.assertIsNotNone(prog.init_globals)


if __name__ == "__main__":
  unittest.main()
