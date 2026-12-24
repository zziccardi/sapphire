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
from tools.diff_compiler import resolve_native_binary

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


if __name__ == "__main__":
  unittest.main()
