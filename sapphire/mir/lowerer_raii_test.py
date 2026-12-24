"""Colocated unit tests for Phase 3A RAII scope markers, destructors, and moves."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest

from sapphire.mir import (
  DestructorFunc,
  MirProgram,
  StructDef,
  assert_valid_mir,
  dumps_mir_json,
  lower_source,
  print_mir,
)
from tools.diff_compiler import resolve_native_binary

_REPO_ROOT = os.path.abspath(
  os.path.join(os.path.dirname(__file__), "..", "..")
)


class MirLowererRaiiTest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def _assert_python_and_rust_parity(self, prog: MirProgram) -> str:
    assert_valid_mir(prog)
    py_text = print_mir(prog)
    py_json = dumps_mir_json(prog)
    with tempfile.TemporaryDirectory(prefix="sapphire_mir_3a_") as tmp:
      smir_path = os.path.join(tmp, "mod.smir.json")
      with open(smir_path, "w", encoding="utf-8") as handle:
        handle.write(py_json)
      verify_proc = subprocess.run(
        [self.native_bin, "verify", smir_path],
        capture_output=True,
        text=True,
        check=False,
      )
      self.assertEqual(
        verify_proc.returncode,
        0,
        msg=f"Rust verify failed:\n{verify_proc.stderr}\nMIR:\n{py_text}",
      )
      print_proc = subprocess.run(
        [self.native_bin, "print", smir_path],
        capture_output=True,
        text=True,
        check=True,
      )
      self.assertEqual(print_proc.stdout, py_text)
      rt_proc = subprocess.run(
        [self.native_bin, "roundtrip", smir_path],
        capture_output=True,
        text=True,
        check=True,
      )
      self.assertEqual(json.loads(rt_proc.stdout), json.loads(py_json))
    return py_text

  def test_lifo_scope_markers_early_return_and_loop_unwinding(self) -> None:
    src = """
    var LOG: int = 0;

    struct Res {
      var id: int;
    }

    impl Res {
      func __del__() {
        LOG = LOG * 10 + self.id;
      }
    }

    func run_scopes(flag: bool): int {
      let outer = Res { id = 1 };
      if flag {
        let inner = Res { id = 2 };
        return outer.id + inner.id;
      }
      for i in range(3) {
        let iter_res = Res { id = i + 3 };
        if i == 1 {
          continue;
        }
        if i == 2 {
          break;
        }
      }
      return outer.id;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("dtor func Res.__del__(", text)
    self.assertIn("[dtor: Res.__del__]", text)
    self.assertIn("// needs_drop", text)
    self.assertIn("start _", text)
    self.assertIn("end _", text)
    dtor_fns = [
      fn for fn in prog.functions if isinstance(fn.kind, DestructorFunc)
    ]
    self.assertEqual(len(dtor_fns), 1)
    self.assertEqual(dtor_fns[0].name, "Res.__del__")

  def test_inherited_and_diamond_destructor_metadata(self) -> None:
    src = """
    var LOG: int = 0;

    struct DiamondBase {}
    impl DiamondBase {
      func __del__() {
        LOG = LOG * 10 + 4;
      }
    }

    struct LeftBranch: DiamondBase {
      var left_tag: int;
    }
    impl LeftBranch {
      func __del__() {
        LOG = LOG * 10 + self.left_tag;
      }
    }

    struct RightBranch: DiamondBase {
      var right_tag: int;
    }
    impl RightBranch {
      func __del__() {
        LOG = LOG * 10 + self.right_tag;
      }
    }

    struct DiamondRes: LeftBranch, RightBranch {
      var top_tag: int;
    }
    impl DiamondRes {
      func __del__() {
        LOG = LOG * 10 + self.top_tag;
      }
    }

    struct SilentChild: DiamondBase {
      var extra: int;
    }

    func main(): int {
      let d = DiamondRes { left_tag = 5, right_tag = 6, top_tag = 7 };
      let s = SilentChild { extra = 1 };
      return d.top_tag + s.extra;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("diamond_dtor", text)

    fn_by_id = {fn.id: fn for fn in prog.functions}
    diamond_td = next(td for td in prog.type_defs if td.name == "DiamondRes")
    assert isinstance(diamond_td.kind, StructDef)
    self.assertTrue(diamond_td.kind.has_diamond_destructor)
    self.assertIsNotNone(diamond_td.kind.destructor)
    parent_names = [
      fn_by_id[fid].name for fid in diamond_td.kind.parent_destructors
    ]
    # Reverse parent DFS with deduplication: Right -> Base -> Left.
    self.assertEqual(
      parent_names,
      [
        "DiamondRes.__ancestor__RightBranch.__del__",
        "DiamondRes.__ancestor__DiamondBase.__del__",
        "DiamondRes.__ancestor__LeftBranch.__del__",
      ],
    )

    silent_td = next(td for td in prog.type_defs if td.name == "SilentChild")
    assert isinstance(silent_td.kind, StructDef)
    self.assertIsNone(silent_td.kind.destructor)
    self.assertEqual(len(silent_td.kind.parent_destructors), 1)

  def test_moves_borrowed_call_temp_borrowed_unwrap_and_multireturn_rvo(
    self,
  ) -> None:
    src = """
    var LOG: int = 0;

    struct Tracer {
      var id: int;
    }

    impl Tracer {
      func __del__() {
        LOG = LOG * 10 + self.id;
      }

      func __copy__(): Tracer {
        return Tracer { id = self.id * 10 };
      }
    }

    func inspect(t: Tracer): int {
      return t.id;
    }

    func make_pair(): Tracer, Tracer {
      let a = Tracer { id = 1 };
      let b = Tracer { id = 2 };
      return move a, move b;
    }

    func run_all(code: int): int {
      var t = Tracer { id = 3 };
      let v = inspect(move t);
      t = Tracer { id = 4 };
      let c = copy t;
      let chosen = match code {
        1 -> move t,
        ... -> Tracer { id = 9 },
      };
      let opt: Tracer?? = Tracer { id = 6 };
      var seen = 0;
      if let outer ?= opt {
        if let inner ?= outer {
          seen = inner.id;
        }
      }
      let p1, p2 = make_pair();
      return v + c.id + chosen.id + seen + p1.id + p2.id;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("func inspect(_1: borrow Tracer): int", text)
    self.assertIn("move _", text)
    self.assertIn("// borrowed", text)
    self.assertIn("explicit_copy ", text)

  def test_raii_temporaries_defaults_ctors_and_optional_rvalues(self) -> None:
    src = """
    var LOG: int = 0;

    struct Plain {
      var x: int;
    }

    struct CtorTracer {
      var id: int = 0;
    }

    impl CtorTracer {
      func __init__(id: int) {
        self.id = id;
      }

      func __copy__(): CtorTracer {
        return CtorTracer(self.id + 1);
      }

      func __del__() {
        LOG = LOG * 10 + self.id;
      }
    }

    func with_default(p: Plain = Plain { x = 5 }): int {
      return p.x;
    }

    func make_tracer(id: int): CtorTracer {
      return CtorTracer(id);
    }

    func make_opt_tracer(present: bool): CtorTracer? {
      if present {
        return CtorTracer(7);
      }
      return none;
    }

    func run_temps(): int {
      let d = with_default();
      let copied = copy make_tracer(2);
      let chained = make_opt_tracer(true)?.id ?? 0;
      var bound = 0;
      if let borrowed ?= make_opt_tracer(true) {
        bound = borrowed.id;
      }
      if true {
        return d + copied.id + chained + bound + CtorTracer(3).id;
      }
      return 0;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("start _", text)
    self.assertIn("end _", text)
    self.assertIn("explicit_copy ", text)

  def test_rvo_return_emits_move_operand(self) -> None:
    """Verifies returning an owned RAII local emits `move` for RVO elision."""
    src = """
    struct Token {
      var id: int;
    }

    impl Token {
      func __del__() {
        let _ = self.id;
      }
    }

    func acquire(id: int): Token {
      let tok = Token { id = id };
      return tok;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("_0 = move _", text)


if __name__ == "__main__":
  unittest.main()
