"""Regression tests ensuring the transpiler works in the Pyodide playground.

The browser playground runs the Sapphire compiler in Pyodide WebAssembly where
`pygls` and `llvmlite` are not installed and all compiler/stdlib files are
mounted under `/sapphire` by `web/public/playground-worker.js`.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

_BUNDLE_EXCLUDED_DIRS = frozenset({"__pycache__", "lsp", ".pytest_cache"})
_BUNDLE_EXCLUDED_FILES = frozenset(
    {"llvm_transpiler.py", "llvm_transpiler_test.py"}
)
_BUNDLE_EXTENSIONS = (".py", ".sp", ".lua")


def _mount_compiler_bundle(repo_root: str, mount_dir: str) -> set[str]:
  """Mounts compiler and stdlib files mirroring web/scripts/bundle-compiler.mjs."""
  sapphire_root = os.path.join(repo_root, "sapphire")
  mounted: set[str] = set()
  for dirpath, dirnames, filenames in os.walk(sapphire_root):
    dirnames[:] = [d for d in dirnames if d not in _BUNDLE_EXCLUDED_DIRS]
    for filename in filenames:
      if filename in _BUNDLE_EXCLUDED_FILES or filename.endswith("_test.py"):
        continue
      if not filename.endswith(_BUNDLE_EXTENSIONS):
        continue
      src = os.path.join(dirpath, filename)
      rel = os.path.relpath(src, repo_root).replace(os.sep, "/")
      dst = os.path.join(mount_dir, *rel.split("/"))
      os.makedirs(os.path.dirname(dst), exist_ok=True)
      shutil.copyfile(src, dst)
      mounted.add(rel)
  return mounted


def _extract_worker_python_blocks(worker_path: str) -> list[str]:
  """Extracts pyodide.runPythonAsync(`...`) blocks from playground-worker.js."""
  with open(worker_path, encoding="utf-8") as f:
    js_src = f.read()
  raw_blocks = re.findall(r"pyodide\.runPythonAsync\(`([\s\S]*?)`\)", js_src)
  blocks: list[str] = []
  for raw in raw_blocks:
    unescaped = (
        raw.replace("\\\\", "\\").replace("\\`", "`").replace("\\${", "${")
    )
    blocks.append(unescaped)
  return blocks


class TranspilerPyodideCompatTest(unittest.TestCase):
  """Verifies Pyodide playground compatibility and stdlib/lib imports."""

  def test_transpile_without_pygls_or_llvmlite(self):
    repo_root = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..")
    )
    with tempfile.TemporaryDirectory() as tmp_dir:
      out_py = os.path.join(tmp_dir, "out.py")
      out_lua = os.path.join(tmp_dir, "out.lua")
      script = (
          "import sys\n"
          "sys.modules['pygls'] = None\n"
          "sys.modules['pygls.uris'] = None\n"
          "sys.modules['llvmlite'] = None\n"
          "from sapphire.code_gen.transpiler import transpile_file\n"
          f"transpile_file('samples/overview.sp', {out_py!r}, target='python', "
          "quiet=True, raise_on_error=True, use_runtime_module=False)\n"
          f"transpile_file('samples/overview.sp', {out_lua!r}, target='lua', "
          "quiet=True, raise_on_error=True, use_runtime_module=False)\n"
      )
      proc = subprocess.run(
          [sys.executable, "-c", script],
          cwd=repo_root,
          capture_output=True,
          text=True,
          check=False,
      )
      self.assertEqual(
          proc.returncode,
          0,
          f"Transpiler failed without pygls/llvmlite:\n{proc.stderr}",
      )
      self.assertTrue(os.path.exists(out_py))
      self.assertTrue(os.path.exists(out_lua))

  def test_playground_worker_std_and_lib_imports(self):
    """Simulates playground-worker.js mounting and executes std.*/lib.* code."""
    repo_root = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..")
    )
    worker_path = os.path.join(
        repo_root, "web", "public", "playground-worker.js"
    )
    blocks = _extract_worker_python_blocks(worker_path)
    self.assertEqual(
        len(blocks),
        2,
        "Expected init and run pyodide.runPythonAsync blocks in "
        "playground-worker.js",
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
      mount_dir = os.path.join(tmp_dir, "sapphire")
      mounted = _mount_compiler_bundle(repo_root, mount_dir)

      for mod in ("fs", "math", "os", "testing", "time", "utf8"):
        self.assertIn(f"sapphire/lib/std/{mod}.py", mounted)
        self.assertIn(f"sapphire/lib/std/{mod}.sp", mounted)
      self.assertIn("sapphire/lib/love2d/enums.sp", mounted)

      mount_posix = mount_dir.replace(os.sep, "/")
      init_code = blocks[0].replace("'/sapphire", f"'{mount_posix}")
      run_code = blocks[1].replace("'/sapphire", f"'{mount_posix}")
      self.assertIn("\njson.dumps({", run_code)
      run_code = run_code.replace(
          "\njson.dumps({", "\n_run_result = json.dumps({", 1
      )

      run1_source = """
import std.math;
import std.utf8;
import std.time;
import std.os;
import std.fs;
import std.testing;
import lib.love2d.enums;

func main() {
  let root = math.sqrt(16.0) ?? 0.0;
  let ulen = utf8.size("hi") ?? -1;
  let now = time.now();
  os.set_env("SAPPHIRE_PYODIDE_TEST", "ok");
  let env_val = os.get_env("SAPPHIRE_PYODIDE_TEST") ?? "missing";
  let wrote = fs.write_file("pyodide_tmp.txt", "abc");
  let content = fs.read_file("pyodide_tmp.txt") ?? "";
  fs.remove_file("pyodide_tmp.txt");
  testing.expect_eq(1, 2);
  let mode = enums.DrawMode.Fill;
  print(f"root={root} ulen={ulen} now_pos={now > 0.0} env={env_val} fs={wrote}:{content} mode={mode}");
}
"""
      run2_source = """
import std.math;
import std.testing;

func main() {
  let val = math.abs(-7);
  testing.assert_eq(val, 7);
  print(f"second={val}");
}
"""
      driver = (
          "import json, os, sys\n"
          "sys.modules['pygls'] = None\n"
          "sys.modules['pygls.uris'] = None\n"
          "sys.modules['llvmlite'] = None\n"
          "ns = {}\n"
          f"exec({init_code!r}, ns)\n"
          "import math as _py_math, os as _py_os, time as _py_time\n"
          "assert hasattr(_py_math, 'isfinite'), 'Python math shadowed'\n"
          "assert hasattr(_py_os, 'path'), 'Python os shadowed'\n"
          "assert hasattr(_py_time, 'monotonic'), 'Python time shadowed'\n"
          f"ns['_sapphire_source'] = {run1_source!r}\n"
          f"exec({run_code!r}, ns)\n"
          "res1 = json.loads(ns['_run_result'])\n"
          f"ns['_sapphire_source'] = {run2_source!r}\n"
          f"exec({run_code!r}, ns)\n"
          "res2 = json.loads(ns['_run_result'])\n"
          "import std.testing as _st\n"
          "failures_after_run2 = len(_st.get_active_context().failures)\n"
          "print(json.dumps({'res1': res1, 'res2': res2, "
          "'failures_after_run2': failures_after_run2}))\n"
      )
      proc = subprocess.run(
          [sys.executable, "-I", "-c", driver],
          cwd=tmp_dir,
          capture_output=True,
          text=True,
          check=False,
      )
      self.assertEqual(
          proc.returncode,
          0,
          f"Simulated playground worker failed:\n{proc.stderr}",
      )
      payload = json.loads(proc.stdout)
      res1 = payload["res1"]
      res2 = payload["res2"]

      self.assertTrue(res1["ok"], f"Run 1 failed: {res1['stderr']}")
      self.assertEqual(res1["stderr"], "")
      self.assertEqual(
          res1["stdout"].strip(),
          "root=4.0 ulen=2 now_pos=true env=ok fs=true:abc mode=fill",
      )
      self.assertTrue(res1["pythonCode"])
      self.assertTrue(res1["luaCode"])

      self.assertTrue(res2["ok"], f"Run 2 failed: {res2['stderr']}")
      self.assertEqual(res2["stderr"], "")
      self.assertEqual(res2["stdout"].strip(), "second=7")
      self.assertEqual(payload["failures_after_run2"], 0)


if __name__ == "__main__":
  unittest.main()
