"""Automated compilation test suite for all sample programs in samples/.

This module dynamically discovers all Sapphire (.sp) source files in the
samples/ directory and verifies that each compiles cleanly across both primary
target backends (Python and Lua 5.1).

Compilation executes the complete pipeline:
  1. Lexical analysis & parsing (syntax checking)
  2. AST construction
  3. Semantic analysis & type checking
  4. Module import resolution
  5. Target code generation (Python / Lua 5.1)

All output is generated into isolated temporary directories so that the
repository workspace remains clean.
"""

import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from sapphire.cli.sapphire import _find_lua_binary, _prepare_exec_env
from sapphire.code_gen.transpiler import transpile_file
from sapphire.code_gen.transpiler_registry import TranspilerRegistry

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent.resolve()
_SAMPLES_DIR = _REPO_ROOT / "samples"
_TARGETS = ["python", "lua"]
_MAIN_FUNC_RE = re.compile(r"\bfunc\s+main\s*\(")


class TestSamplesCompilation(unittest.TestCase):
  """Ensures every .sp program in samples/ compiles cleanly across backends."""

  _tmp_dir: tempfile.TemporaryDirectory[str]
  _target_roots: dict[str, str]
  _visited: dict[str, set[str]]
  _parsed_cache: dict[str, tuple[object, str, object]]

  @classmethod
  def setUpClass(cls) -> None:
    cls._tmp_dir = tempfile.TemporaryDirectory(prefix="sapphire_samples_")
    cls._target_roots = {}
    cls._visited = {}
    cls._parsed_cache = {}
    for target in _TARGETS:
      root = os.path.join(cls._tmp_dir.name, target)
      os.makedirs(root, exist_ok=True)
      cls._target_roots[target] = root
      cls._visited[target] = set()

  @classmethod
  def tearDownClass(cls) -> None:
    cls._tmp_dir.cleanup()

  @classmethod
  def _sample_output_path(cls, sample_path: pathlib.Path, target: str) -> str:
    """Computes the deterministic output path inside the shared target root."""
    ext = TranspilerRegistry.get(target).default_extension
    rel = sample_path.resolve().relative_to(_REPO_ROOT)
    parts = list(rel.with_suffix("").parts)
    if (
      ext == ".py"
      and parts[0] not in ("std", "lib")
      and parts[-1] in sys.stdlib_module_names
    ):
      parts[-1] = f"_sp_mod_{parts[-1]}"
    return os.path.join(cls._target_roots[target], *parts) + ext

  def _compile_sample(self, sample_path: pathlib.Path, target: str) -> str:
    """Compiles a sample into the shared per-target workspace (caching imports)."""
    self.assertTrue(
      sample_path.exists(), f"Sample file not found: {sample_path}"
    )
    resolved = sample_path.resolve()
    try:
      resolved.relative_to(_SAMPLES_DIR)
      in_samples = True
    except ValueError:
      in_samples = False

    if not in_samples:
      ext = TranspilerRegistry.get(target).default_extension
      with tempfile.TemporaryDirectory() as tmp_dir:
        out_file = os.path.join(tmp_dir, f"{sample_path.stem}{ext}")
        transpile_file(
          str(sample_path),
          output_file=out_file,
          target=target,
          sourcemap=False,
          quiet=True,
          raise_on_error=True,
        )
        self.assertTrue(
          os.path.exists(out_file), f"Output file was not generated: {out_file}"
        )
        self.assertGreater(
          os.path.getsize(out_file),
          0,
          f"Generated empty output file: {out_file}",
        )
        return out_file

    out_file = self._sample_output_path(sample_path, target)
    os.makedirs(os.path.dirname(out_file), exist_ok=True)
    transpile_file(
      str(sample_path),
      output_file=out_file,
      target=target,
      visited=self._visited[target],
      sourcemap=False,
      quiet=True,
      raise_on_error=True,
      _output_root=self._target_roots[target],
      _parsed_cache=self._parsed_cache,
    )
    self.assertTrue(
      os.path.exists(out_file), f"Output file was not generated: {out_file}"
    )
    self.assertGreater(
      os.path.getsize(out_file), 0, f"Generated empty output file: {out_file}"
    )
    return out_file

  def _assert_compiles(self, sample_path: pathlib.Path, target: str):
    """Compiles a single sample file into an isolated output file."""
    self._compile_sample(sample_path, target)

  def test_missing_sample_path_raises(self):
    """Verifies that attempting to compile a nonexistent file fails."""
    nonexistent = _SAMPLES_DIR / "nonexistent_sample_xyz.sp"
    with self.assertRaises(AssertionError):
      self._assert_compiles(nonexistent, "python")

  def test_syntax_error_in_sample_fails(self):
    """Verifies that syntax errors prevent compilation."""
    from sapphire.common.errors import SapphireSyntaxError

    with tempfile.TemporaryDirectory() as tmp_dir:
      bad_sp = pathlib.Path(tmp_dir) / "broken.sp"
      bad_sp.write_text("let x: int = ;\n", encoding="utf-8")
      with self.assertRaises(SapphireSyntaxError):
        self._assert_compiles(bad_sp, "python")

  def test_semantic_error_in_sample_fails(self):
    """Verifies that semantic type errors prevent compilation."""
    from sapphire.common.errors import SemanticError

    with tempfile.TemporaryDirectory() as tmp_dir:
      bad_sp = pathlib.Path(tmp_dir) / "type_mismatch.sp"
      bad_sp.write_text('let x: int = "hello";\n', encoding="utf-8")
      with self.assertRaises(SemanticError):
        self._assert_compiles(bad_sp, "python")

  def test_standalone_sample_execution(self):
    """Verifies runnable sample programs execute cleanly on Python and Lua."""
    runnable_samples = [
      s
      for s in sorted(_SAMPLES_DIR.glob("**/*.sp"))
      if not s.name.startswith(("love2d_", "love_"))
      and not s.name.endswith("_test.sp")
      and _MAIN_FUNC_RE.search(s.read_text(encoding="utf-8"))
    ]
    lua_bin = _find_lua_binary()
    targets = ["python"]
    if lua_bin:
      targets.append("lua")

    # Ensure every runnable sample is compiled (reusing cached artifacts when
    # the compilation tests already ran in the same suite).
    jobs: list[tuple[pathlib.Path, str, list[str], dict[str, str]]] = []
    base_env = _prepare_exec_env()
    for target in targets:
      target_root = self._target_roots[target]
      for sample_file in runnable_samples:
        if target == "lua" and sample_file.name == "python_interop.sp":
          continue
        out_file = self._compile_sample(sample_file, target)
        out_dir = os.path.dirname(os.path.abspath(out_file)) or "."
        env = base_env.copy()
        if target == "lua":
          assert lua_bin is not None
          lua_paths = (
            f"{out_dir}/?.lua;{out_dir}/?/init.lua;"
            f"{target_root}/?.lua;{target_root}/?/init.lua"
          )
          env["LUA_PATH"] = f"{lua_paths};{env.get('LUA_PATH', ';;')}"
          cmd = [lua_bin, out_file]
        else:
          py_parts = [out_dir, target_root]
          if env.get("PYTHONPATH"):
            py_parts.append(env["PYTHONPATH"])
          env["PYTHONPATH"] = os.pathsep.join(py_parts)
          cmd = [sys.executable, out_file]
        jobs.append((sample_file, target, cmd, env))

    def _exec_sample(
      job: tuple[pathlib.Path, str, list[str], dict[str, str]],
    ) -> tuple[pathlib.Path, str, int, str]:
      sample_file, target, cmd, env = job
      proc = subprocess.run(
        cmd,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
      )
      return sample_file, target, proc.returncode, proc.stderr.strip()

    max_workers = max(1, min(os.cpu_count() or 2, 4))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
      results = list(pool.map(_exec_sample, jobs))

    for sample_file, target, returncode, stderr_out in results:
      with self.subTest(sample=sample_file.name, target=target):
        self.assertEqual(
          returncode,
          0,
          f"Sample {sample_file.name} ({target}) exited with code {returncode}"
          + (f": {stderr_out}" if stderr_out else ""),
        )


def _register_sample_tests():
  """Dynamically attach individual test methods for every sample and target."""
  if not _SAMPLES_DIR.exists():
    return

  sample_files = sorted(_SAMPLES_DIR.glob("**/*.sp"))
  for sample in sample_files:
    rel_stem = (
      sample.relative_to(_SAMPLES_DIR)
      .with_suffix("")
      .as_posix()
      .replace("/", "_")
      .replace(".", "_")
    )
    for target in _TARGETS:
      method_name = f"test_compile_{rel_stem}_{target}"

      def make_test(s=sample, t=target):
        def test_method(self):
          self._assert_compiles(s, t)

        return test_method

      test_fn = make_test()
      test_fn.__name__ = method_name
      test_fn.__doc__ = f"Verifies samples/{sample.name} compiles to {target}"
      setattr(TestSamplesCompilation, method_name, test_fn)


_register_sample_tests()


if __name__ == "__main__":
  unittest.main()
