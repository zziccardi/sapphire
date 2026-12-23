"""Unit tests for Phase 2B MIR lowering (optionals, guards & var params)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

from sapphire.mir import (
  MirProgram,
  dumps_mir_json,
  lower_source,
  print_mir,
  verify_mir,
)
from tools.diff_compiler import resolve_native_binary

_REPO_ROOT = os.path.abspath(
  os.path.join(os.path.dirname(__file__), "..", "..")
)


class MirLowererOptionalsVarTest(unittest.TestCase):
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

  def test_nested_optionals_coalesce_eq_and_casts(self) -> None:
    src = """
    let EMPTY_G: int? = none;

    func check_nested(a: int??, b: int?): int {
      let c = 5 as int?;
      let d: int? = none;
      let eq1 = d == none;
      let eq2 = c != none;
      let eq3 = c == b;
      let eq4 = none == none;
      var val = eq1 && eq2 && eq3 && eq4 ? 1 : 2;
      if let inner ?= a {
        val = inner ?? val;
      }
      return val + (EMPTY_G ?? 0);
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("global let EMPTY_G: int? = none;", text)
    self.assertIn("tag(", text)
    self.assertIn("optional(", text)

  def test_optional_chaining_fields_and_methods(self) -> None:
    src = """
    struct Leaf {
      var v: int = 10;
    }

    impl Leaf {
      var func bump(delta: int): int {
        self.v += delta;
        return self.v;
      }
    }

    struct Holder {
      var leaf: Leaf?;
    }

    func run_chain(var h: Holder): int {
      let a = h.leaf?.bump(5) ?? -1;
      let b = h.leaf?.v ?? -1;
      return a + b;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("tag(", text)
    self.assertIn("Leaf.bump", text)

  def test_if_let_if_var_guard_and_var_param_field_lvalues(self) -> None:
    src = """
    struct Counter {
      var n: int = 0;
    }

    var g_opt: Counter? = Counter { n = 3 };

    func inc(var x: int) {
      x += 1;
    }

    func fwd(var x: int) {
      inc(x = x);
    }

    func run_guard(var c: Counter, opt: int?): int {
      guard let v ?= opt; let doubled = v * 2; doubled > 4 else {
        return -1;
      }
      if var g ?= g_opt {
        fwd(x = g.n);
      }
      inc(x = c.n);
      return doubled + c.n + (g_opt?.n ?? 0);
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("borrow var", text)
    self.assertIn("func __sapphire_init_globals(): void", text)

  def test_if_let_else_if_wildcard_assert_not_none_and_none_eq(self) -> None:
    src = """
    import std.testing;

    func branch_chain(a: int?, b: int?): int {
      if let x ?= a {
        return x;
      } else if let y ?= b {
        return y;
      } else {
        return 0;
      }
    }

    func check_misc(opt: int?): int {
      var res = 0;
      let explicit_none = none as int?;
      if let _ ?= opt {
        let unwrapped = testing.assert_not_none(opt);
        res = unwrapped;
      } else {
        res = (none == opt && none == explicit_none) ? 1 : 2;
      }
      return res + branch_chain(opt, 5 as int?);
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("unreachable;", text)
    self.assertIn("assert_not_none failed", text)


if __name__ == "__main__":
  unittest.main()
