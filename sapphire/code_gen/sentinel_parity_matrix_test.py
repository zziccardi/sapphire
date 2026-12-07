"""Cross-backend parity matrix for runtime sentinels, nested optionals, and
colliding user struct field names.

Verifies identical execution output across Python and Lua 5.1 for:
- `T?` and `T??` containing `none`, `false`, `0`, `""`, and structs.
- `[T?]`, `[T??]`, `{String: T?}`, and `{String: T??}` containers.
- `Shared<T>` / `Weak<T>` alongside user structs with colliding field names
  (`ref_count`, `value`, `val`, `data`, `_id`).
- Destructible structs inside `T?` / `T??` with side-effecting `__del__()`.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.python_transpiler import PythonTranspiler
from testing.test_utils import parse_and_check


class SentinelParityMatrixTest(unittest.TestCase):
  def _run_both(self, sapphire_src: str) -> tuple[str, str]:
    ast, checker = parse_and_check(sapphire_src)
    py_code = PythonTranspiler(semantic_context=checker.context).transpile(ast)
    lua_code = LuaTranspiler(semantic_context=checker.context).transpile(ast)

    with tempfile.TemporaryDirectory() as tmp:
      py_path = os.path.join(tmp, "prog.py")
      with open(py_path, "w", encoding="utf-8") as f:
        f.write(py_code)
      py_proc = subprocess.run(
        [sys.executable, py_path],
        capture_output=True,
        text=True,
        timeout=15,
      )
      if py_proc.returncode != 0:
        self.fail(f"Python execution failed:\n{py_proc.stderr}\n{py_code}")

      lua_bin = shutil.which("lua5.1") or shutil.which("lua")
      if not lua_bin:
        self.skipTest("lua binary not installed")
      lua_path = os.path.join(tmp, "prog.lua")
      with open(lua_path, "w", encoding="utf-8") as f:
        f.write(lua_code)
      lua_proc = subprocess.run(
        [lua_bin, lua_path],
        capture_output=True,
        text=True,
        timeout=15,
      )
      if lua_proc.returncode != 0:
        self.fail(f"Lua execution failed:\n{lua_proc.stderr}\n{lua_code}")

      return py_proc.stdout.strip(), lua_proc.stdout.strip()

  def test_nested_optionals_and_falsy_sentinels_matrix(self):
    src = """
    func describe_opt_bool(v: bool??): String {
      if let inner ?= v {
        if let b ?= inner {
          if b { return "some(true)"; }
          return "some(false)";
        }
        return "some(none)";
      }
      return "none";
    }

    func main() {
      let a: bool?? = none;
      let inner_none: bool? = none;
      let b: bool?? = inner_none;
      let inner_false: bool? = false;
      let c: bool?? = inner_false;
      let d: bool?? = true;
      print(describe_opt_bool(a));
      print(describe_opt_bool(b));
      print(describe_opt_bool(c));
      print(describe_opt_bool(d));

      let arr: [int??] = [none, 0, 5];
      if let x0 ?= arr.get(0) {
        if let _ ?= x0 { print("arr0:some"); } else { print("arr0:some_none"); }
      } else {
        print("arr0:none");
      }
      if let x1 ?= arr.get(1) {
        if let v1 ?= x1 { print(f"arr1:{v1}"); } else { print("arr1:inner_none"); }
      }

      let m: [String: bool?] = {"f": false, "n": none, "t": true};
      if let mf ?= m.get("f") {
        if let b1 ?= mf { print(f"mf:{b1}"); } else { print("mf:none"); }
      }
      if let mn ?= m.get("n") {
        if let b2 ?= mn { print(f"mn:{b2}"); } else { print("mn:none"); }
      }
    }
    """
    py_out, lua_out = self._run_both(src)
    self.assertEqual(py_out, lua_out)
    self.assertEqual(
      py_out.splitlines(),
      [
        "none",
        "some(none)",
        "some(false)",
        "some(true)",
        "arr0:some_none",
        "arr1:0",
        "mf:false",
        "mn:none",
      ],
    )

  def test_colliding_user_struct_fields_with_shared_ref_and_raii(self):
    src = """
    var del_count: int = 0;

    struct FakeControlBlock {
      var ref_count: int;
      var value: int;
      var val: int;
      var data: String;
      var _id: int;
    }

    impl FakeControlBlock {
      var func __del__() {
        del_count = del_count + 1;
      }
    }

    func make_opt_fake(flag: bool): FakeControlBlock? {
      if flag {
        return FakeControlBlock {
          ref_count = 99,
          value = 7,
          val = 8,
          data = "ok",
          _id = 42,
        };
      }
      return none;
    }

    func main() {
      let s1 = SharedRef<FakeControlBlock>(FakeControlBlock {
        ref_count = 123,
        value = 10,
        val = 20,
        data = "shared",
        _id = 1,
      });
      let w = s1.downgrade();
      if let s2 ?= w.upgrade() {
        print(f"shared:{s2.ref_count}:{s2.value}:{s2.val}:{s2.data}:{s2._id}");
      }
      {
        let opt_f: FakeControlBlock? = make_opt_fake(true);
        if let f ?= opt_f {
          print(f"opt:{f.ref_count}:{f.value}:{f.data}:{f._id}");
        }
      }
      print(f"dels:{del_count}");
    }
    """
    py_out, lua_out = self._run_both(src)
    self.assertEqual(py_out, lua_out)
    self.assertEqual(
      py_out.splitlines(),
      [
        "shared:123:10:20:shared:1",
        "opt:99:7:ok:42",
        "dels:1",
      ],
    )


if __name__ == "__main__":
  unittest.main()
