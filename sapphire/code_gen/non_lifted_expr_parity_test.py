"""Cross-backend parity tests for multi-file and edge-case codegen paths.

Covers exported functions with optional defaults (Lua vararg unpacking),
cross-module struct/proto inheritance with custom `__init__` and non-const
field defaults, nested-optional reassignment, compound `/=`/`%=` on fields
and extern vars, and non-lifted expression forms across Python and Lua 5.1.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sapphire.code_gen.transpiler import transpile_file

_LUA_BIN = (
  shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
)


def _run_multifile_both(
  files: dict[str, str], entry: str
) -> tuple[str, str | None]:
  """Transpiles and executes a multi-file Sapphire project on Python and Lua."""
  with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for rel, content in files.items():
      target = root / rel
      target.parent.mkdir(parents=True, exist_ok=True)
      target.write_text(content, encoding="utf-8")

    entry_sp = str(root / entry)

    py_out_dir = root / "out_py"
    py_out_dir.mkdir()
    py_entry = str(py_out_dir / "main.py")
    transpile_file(
      entry_sp,
      output_file=py_entry,
      target="python",
      quiet=True,
    )
    py_proc = subprocess.run(
      [sys.executable, py_entry],
      cwd=str(py_out_dir),
      capture_output=True,
      text=True,
    )
    if py_proc.returncode != 0:
      raise AssertionError(
        f"Python failed ({py_proc.returncode}): {py_proc.stderr}"
      )

    lua_stdout: str | None = None
    if _LUA_BIN is not None:
      lua_out_dir = root / "out_lua"
      lua_out_dir.mkdir()
      lua_entry = str(lua_out_dir / "main.lua")
      transpile_file(
        entry_sp,
        output_file=lua_entry,
        target="lua",
        quiet=True,
      )
      lua_proc = subprocess.run(
        [_LUA_BIN, lua_entry],
        cwd=str(lua_out_dir),
        capture_output=True,
        text=True,
      )
      if lua_proc.returncode != 0:
        raise AssertionError(
          f"Lua failed ({lua_proc.returncode}): {lua_proc.stderr}"
        )
      lua_stdout = lua_proc.stdout

    return py_proc.stdout, lua_stdout


class TestCrossModuleAndEdgeCodegenParity(unittest.TestCase):
  """Verifies Python and Lua 5.1 parity for exported defaults and inheritance."""

  def _assert_parity(
    self, files: dict[str, str], entry: str, expected: str
  ) -> None:
    py_out, lua_out = _run_multifile_both(files, entry)
    self.assertEqual(py_out.strip(), expected)
    if lua_out is not None:
      self.assertEqual(lua_out.strip(), expected)

  def test_exported_optional_defaults_varargs_parity(self):
    """Exported functions with optional non-none defaults use Lua varargs."""
    files = {
      "libmod.sp": """
export { greet, compute, adjust }

func greet(a: int? = 7, b: int = 3): int {
  return (a ?? -1) * 10 + b;
}

func compute(x: int, y: int? = (true ? 4 : 9), z: int = 2): int {
  return x * 100 + (y ?? 0) * 10 + z;
}

func adjust(var v: int = 5, bonus: int? = 10): int {
  v += bonus ?? 0;
  return v;
}
""",
      "main.sp": """
import libmod;

func main() {
  let g1 = libmod.greet();
  let g2 = libmod.greet(none, 4);
  let g3 = libmod.greet(2, 5);
  let c1 = libmod.compute(1);
  let c2 = libmod.compute(1, none, 8);
  var n = 3;
  let a1 = libmod.adjust(n);
  let a2 = libmod.adjust();
  print(f"{g1}|{g2}|{g3}|{c1}|{c2}|{a1}|{n}|{a2}");
}
""",
    }
    self._assert_parity(files, "main.sp", "73|-6|25|142|108|13|13|15")

  def test_cross_module_struct_and_proto_inheritance_parity(self):
    """Cross-module subclasses with custom __init__, non-const defaults, RAII."""
    files = {
      "base_mod.sp": """
export { BaseBox, BaseProto, BaseRaii, add_dels, get_dels }

var DELS: int = 0;

func add_dels(delta: int) {
  DELS += delta;
}

func get_dels(): int {
  return DELS;
}

struct BaseBox {
  var base_val: int = 10;
  var items: [int] = [1, 2];
}

impl BaseBox {
  func __init__(v: int) {
    self.base_val = v;
  }
}

proto BaseProto {
  var score: int = 5;
  var tags: [int] = [9];
}

struct BaseRaii {
  var tag: int = 1;
}

impl BaseRaii {
  func __del__() {
    DELS += 1;
  }
}
""",
      "main.sp": """
import base_mod;

struct ChildWithInit : base_mod.BaseBox {
  var extra: int = 3;
  var buf: [int] = [4, 5];
}

impl ChildWithInit {
  func __init__(v: int, e: int) : base_mod.BaseBox(v) {
    self.extra = e;
  }
}

proto ChildProto : base_mod.BaseProto {
  var note: int?;
  var nums: [int] = [7, 8];
}

struct ChildRaii : base_mod.BaseRaii {
  var opt_id: int?;
  var extra_list: [int] = [6];
}

impl ChildRaii {
  func __del__() {
    base_mod.add_dels(10);
  }
}

func main() {
  let c = ChildWithInit(20, 6);
  var arena = Arena();
  let p = ChildProto { score = 11 } in arena;
  let p2 = clone p { self.score = 12; };
  {
    let r = ChildRaii { tag = 2, opt_id = 9 };
    let keep = r.tag + (r.opt_id ?? 0) + r.extra_list[0];
    if keep != 17 {
      print("bad");
    }
  }
  let res = (
    f"{c.base_val}|{c.extra}|{c.buf.size()}|"
    + f"{p.score}|{p2.score}|{p.nums.size()}|{base_mod.get_dels()}"
  );
  print(res);
}
""",
    }
    self._assert_parity(files, "main.sp", "20|6|2|11|12|2|11")

  def test_compound_divmod_and_nested_opt_reassignment_parity(self):
    """Compound /= and %= on fields/arrays plus nested optional reassignment."""
    files = {
      "main.sp": """
var DESTR_HITS: int = 0;

struct Holder {
  var num: int;
  var rem: int;
}

struct Destr {
  var id: int;
}

impl Destr {
  func __del__() {
    DESTR_HITS += 1;
  }
}

func main() {
  var h = Holder { num = -19, rem = -11 };
  h.num /= 4;
  h.rem %= 4;
  var arr = [-17, -13];
  arr[0] /= 5;
  arr[1] %= 5;
  var opt_box: int?? = none;
  let inner: int? = 42;
  opt_box = inner;
  let unwrapped = (opt_box ?? none) ?? -1;
  {
    var d_opt: Destr?? = none;
    let d1: Destr? = Destr { id = 1 };
    d_opt = move d1;
    let d2: Destr? = Destr { id = 2 };
    d_opt = move d2;
  }
  let f_cast = (x: int) -> (x + 1) as bool;
  let b1 = f_cast(0) ? 1 : 0;
  let b2 = f_cast(-1) ? 1 : 0;
  let opt_h: Holder? = Holder { num = 7, rem = 0 };
  let none_h: Holder? = none;
  let cast_opt_expr = (hp: Holder?) -> hp?.num as float?;
  let cf1 = ((cast_opt_expr(opt_h) ?? 0.0) == 7.0) ? 1 : 0;
  let cf2 = (cast_opt_expr(none_h) == none) ? 1 : 0;
  print(
    f"{h.num}|{h.rem}|{arr[0]}|{arr[1]}|{unwrapped}|{DESTR_HITS}|"
    + f"{b1}|{b2}|{cf1}|{cf2}"
  );
}
""",
    }
    self._assert_parity(files, "main.sp", "-4|-3|-3|-3|42|2|1|0|1|1")

  def test_trait_default_coroutine_method_parity(self):
    """Default coroutine methods on traits work identically in Python and Lua."""
    files = {
      "main.sp": """
trait Streamable {
  func values(start: int = 2): Coroutine<int> {
    yield start;
    yield start + 3;
  }

  static func fixed_pair(): Coroutine<int> {
    yield 10;
    yield 20;
  }
}

struct Source {
  var id: int;
}

impl Streamable for Source {}

func main() {
  let src = Source { id = 1 };
  var c1 = src.values();
  var c2 = src.values(5);
  var sum = 0;
  while true {
    guard let v ?= c1.step() else {
      break;
    }
    sum += v;
  }
  while true {
    guard let v ?= c2.step() else {
      break;
    }
    sum += v;
  }
  var c3 = Source.fixed_pair();
  while true {
    guard let v ?= c3.step() else {
      break;
    }
    sum += v;
  }
  print(f"{sum}|{src.id}");
}
""",
    }
    self._assert_parity(files, "main.sp", "50|1")

  def test_multireturn_reordered_calls_export_varargs_and_nested_closures(self):
    """Covers multi-return reordered args, @export opt defaults, nested closures."""
    files = {
      "main.sp": """
var ORDER_LOG: [int] = [];

func tag(id: int, val: int): int {
  ORDER_LOG.push(id);
  return val;
}

struct MultiCalc {
  var offset: int;
}

impl MultiCalc {
  func split(a: int, b: int, bonus: int? = 4): int, int {
    return self.offset + a, b + (bonus ?? 0);
  }

  static func static_split(a: int, b: int, bonus: int? = 2): int, int {
    return a * 10, b + (bonus ?? 0);
  }
}

@export
func host_opt_default(a: int? = 7, b: int = 3): int {
  return (a ?? -1) * 10 + b;
}

func run_nested_mutator(flag: bool, opt: int?): int {
  var acc = 1;
  let outer = () -> int {
    let inner = () -> int {
      if flag {
        acc += 2;
      }
      var i = 0;
      while i < 2 {
        acc += 1;
        i += 1;
      }
      for k in [1, 2] {
        acc += k;
      }
      guard let v ?= opt else {
        return acc;
      }
      let extra = match v {
        5 -> {
          acc += v;
          yield acc;
        },
        ... -> 0,
      };
      return extra;
    };
    return inner();
  };
  return outer();
}

func main() {
  let mc = MultiCalc { offset = 10 };
  let x1, y1 = mc.split(b = tag(1, 5), a = tag(2, 3));
  let s_ref = SharedRef(MultiCalc { offset = 20 });
  let x2, y2 = s_ref.split(b = tag(3, 6), a = tag(4, 2));
  let x3, y3 = MultiCalc.static_split(b = tag(5, 8), a = tag(6, 4));
  let e1 = host_opt_default();
  let e2 = host_opt_default(none, 4);
  let m_res = run_nested_mutator(true, 5);
  let ok_order = (
    ORDER_LOG.size() == 6
    && ORDER_LOG[0] == 1
    && ORDER_LOG[5] == 6
  ) ? 1 : 0;
  print(
    f"{x1}|{y1}|{x2}|{y2}|{x3}|{y3}|{e1}|{e2}|{m_res}|{ok_order}"
  );
}
""",
    }
    self._assert_parity(files, "main.sp", "13|9|22|10|40|10|73|-6|13|1")

  def test_transpiler_driver_helpers_and_error_paths(self):
    """Covers is_stdlib_stub, _is_prebuilt_lib_module, and raise_on_error=False."""
    from sapphire.code_gen.transpiler import (
      _is_prebuilt_lib_module,
      is_stdlib_stub,
    )
    from testing.test_utils import suppress_output

    self.assertFalse(is_stdlib_stub("my_local_mod", None))
    self.assertFalse(is_stdlib_stub("my_local_mod", "/nonexistent/mod.sp"))
    self.assertFalse(_is_prebuilt_lib_module("/nonexistent/mod.sp", ".py"))

    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      # AST-builder SapphireSyntaxError (invalid escape in f-string).
      bad_escape = root / "bad_esc.sp"
      bad_escape.write_text(
        'func main() { let s = f"bad {1"; }\n', encoding="utf-8"
      )
      with (
        suppress_output(),
        self.assertRaises(SystemExit) as cm_syn,
      ):
        transpile_file(
          str(bad_escape),
          output_file=str(root / "bad_esc.py"),
          quiet=False,
          raise_on_error=False,
        )
      self.assertEqual(cm_syn.exception.code, 1)

      # Semantic error with a warning emitted before failure.
      warn_err = root / "warn_err.sp"
      warn_err.write_text(
        "import std.testing;\n"
        "func main() {\n"
        "  testing.assert_true(1 == 1);\n"
        '  let bad: int = "oops";\n'
        "}\n",
        encoding="utf-8",
      )
      with (
        suppress_output(),
        self.assertRaises(SystemExit) as cm_sem,
      ):
        transpile_file(
          str(warn_err),
          output_file=str(root / "warn_err.py"),
          quiet=False,
          raise_on_error=False,
        )
      self.assertEqual(cm_sem.exception.code, 1)


if __name__ == "__main__":
  unittest.main()
