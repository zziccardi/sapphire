"""Tests for transpiler driver hygiene (stdlib stub protection and -o isolation)."""

import os
import tempfile
import unittest
from unittest.mock import patch

from sapphire.code_gen.transpiler import (
    _is_prebuilt_lib_module,
    is_stdlib_stub,
    transpile_file,
)
from sapphire.semantics.module_resolver import find_sapphire_lib_dir


class TranspilerHygieneTest(unittest.TestCase):
  """Tests stdlib stub protection and isolated output builds."""

  def test_is_stdlib_stub_detects_std_and_lib_std_paths(self):
    """Verifies is_stdlib_stub matches std.* and lib/std/*.sp stubs."""
    self.assertTrue(is_stdlib_stub("std.utf8"))
    self.assertTrue(is_stdlib_stub("std.math"))

    lib_dir = find_sapphire_lib_dir()
    self.assertIsNotNone(lib_dir)
    utf8_sp = os.path.join(lib_dir, "std", "utf8.sp")
    graphics_sp = os.path.join(lib_dir, "love2d", "graphics.sp")
    self.assertTrue(is_stdlib_stub("lib.std.utf8", utf8_sp))
    self.assertFalse(is_stdlib_stub("lib.love2d.graphics", graphics_sp))
    self.assertFalse(is_stdlib_stub("my_pkg.helper", "/tmp/helper.sp"))

  def test_lib_std_stub_not_overwritten_on_transpile(self):
    """Verifies importing lib.std.utf8 never overwrites lib/std/utf8.lua."""
    lib_dir = find_sapphire_lib_dir()
    self.assertIsNotNone(lib_dir)
    utf8_lua = os.path.join(lib_dir, "std", "utf8.lua")
    with open(utf8_lua, encoding="utf-8") as f:
      before = f.read()

    with tempfile.TemporaryDirectory() as tmpdir:
      main_sp = os.path.join(tmpdir, "main.sp")
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(
            "import lib.std.utf8;\n"
            "func main(): int? {\n"
            '  return utf8.size("hi");\n'
            "}\n"
        )
      out_lua = os.path.join(tmpdir, "main.lua")
      transpile_file(main_sp, output_file=out_lua, target="lua", quiet=True)
      self.assertTrue(os.path.exists(out_lua))

    with open(utf8_lua, encoding="utf-8") as f:
      after = f.read()
    self.assertEqual(before, after)

  def test_isolated_output_does_not_write_in_place_or_touch_prebuilt_lib(self):
    """Verifies -o outside source dir isolates transitive outputs."""
    lib_dir = find_sapphire_lib_dir()
    self.assertIsNotNone(lib_dir)
    enums_lua = os.path.join(lib_dir, "love2d", "enums.lua")
    had_enums_lua = os.path.exists(enums_lua)
    mtime_before = os.path.getmtime(enums_lua) if had_enums_lua else None

    with tempfile.TemporaryDirectory() as root:
      src_dir = os.path.join(root, "src")
      out_dir = os.path.join(root, "out")
      os.makedirs(src_dir)
      os.makedirs(out_dir)

      helper_sp = os.path.join(src_dir, "helper.sp")
      with open(helper_sp, "w", encoding="utf-8") as f:
        f.write("export { val } let val = 7;\n")

      main_sp = os.path.join(src_dir, "main.sp")
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(
            "import helper;\n"
            "import lib.love2d.enums;\n"
            "func main(): int {\n"
            "  let k = enums.KeyCode.Escape;\n"
            "  return helper.val;\n"
            "}\n"
        )

      out_lua = os.path.join(out_dir, "main.lua")
      transpile_file(main_sp, output_file=out_lua, target="lua", quiet=True)

      self.assertTrue(os.path.exists(out_lua))
      self.assertTrue(os.path.exists(os.path.join(out_dir, "helper.lua")))
      self.assertFalse(os.path.exists(os.path.join(src_dir, "helper.lua")))
      if had_enums_lua:
        self.assertEqual(mtime_before, os.path.getmtime(enums_lua))
      else:
        self.assertFalse(os.path.exists(enums_lua))
        self.assertTrue(
            os.path.exists(os.path.join(out_dir, "lib", "love2d", "enums.lua"))
        )

  def test_transpile_file_visited_returns_default_output_path(self):
    with tempfile.TemporaryDirectory() as tmpdir:
      src = os.path.join(tmpdir, "dup.sp")
      with open(src, "w", encoding="utf-8") as f:
        f.write("let x = 1;\n")
      visited = {os.path.abspath(src)}
      out = transpile_file(src, output_file=None, target="python", visited=visited, quiet=True)
      self.assertEqual(out, os.path.join(tmpdir, "dup.py"))

  def test_transpile_file_llvm_target_instantiation(self):
    import sapphire.code_gen.native_backend  # noqa: F401 — registers LLVM target

    with tempfile.TemporaryDirectory() as tmpdir:
      src = os.path.join(tmpdir, "add.sp")
      out_ll = os.path.join(tmpdir, "add.ll")
      with open(src, "w", encoding="utf-8") as f:
        f.write("func add(a: int, b: int): int { return a + b; }\n")
      res = transpile_file(src, output_file=out_ll, target="llvm", quiet=True)
      self.assertEqual(res, out_ll)
      self.assertTrue(os.path.exists(out_ll))
      with open(out_ll, encoding="utf-8") as f:
        self.assertIn("func add(", f.read())

  def test_is_prebuilt_lib_module_checks_mtime_freshness(self):
    """Verifies stale prebuilt lib/ outputs are not treated as reusable."""
    with tempfile.TemporaryDirectory() as fake_lib:
      pkg_dir = os.path.join(fake_lib, "love2d")
      os.makedirs(pkg_dir)
      src_sp = os.path.join(pkg_dir, "sample.sp")
      out_lua = os.path.join(pkg_dir, "sample.lua")
      with open(src_sp, "w", encoding="utf-8") as f:
        f.write("export { x } let x = 1;\n")

      with patch(
          "sapphire.semantics.module_resolver.find_sapphire_lib_dir",
          return_value=fake_lib,
      ):
        self.assertFalse(_is_prebuilt_lib_module(src_sp, ".lua"))

        with open(out_lua, "w", encoding="utf-8") as f:
          f.write("return { x = 1 }\n")
        os.utime(src_sp, (100, 100))
        os.utime(out_lua, (200, 200))
        self.assertTrue(_is_prebuilt_lib_module(src_sp, ".lua"))

        # Mark source newer than prebuilt output -> stale.
        os.utime(src_sp, (300, 300))
        self.assertFalse(_is_prebuilt_lib_module(src_sp, ".lua"))

  def test_isolated_output_retranspiles_stale_prebuilt_lib_module(self):
    """Verifies isolated builds transpile stale lib/ modules into out_dir."""
    with tempfile.TemporaryDirectory() as root:
      fake_lib = os.path.join(root, "lib")
      pkg_dir = os.path.join(fake_lib, "love2d")
      src_dir = os.path.join(root, "src")
      out_dir = os.path.join(root, "out")
      os.makedirs(pkg_dir)
      os.makedirs(src_dir)
      os.makedirs(out_dir)

      mod_sp = os.path.join(pkg_dir, "freshmod.sp")
      stale_lua = os.path.join(pkg_dir, "freshmod.lua")
      with open(mod_sp, "w", encoding="utf-8") as f:
        f.write("export { ANSWER } let ANSWER = 42;\n")
      with open(stale_lua, "w", encoding="utf-8") as f:
        f.write("-- stale output\nreturn {}\n")
      os.utime(stale_lua, (100, 100))
      os.utime(mod_sp, (200, 200))

      main_sp = os.path.join(src_dir, "main.sp")
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(
            "import lib.love2d.freshmod;\n"
            "func main(): int { return freshmod.ANSWER; }\n"
        )

      with patch(
          "sapphire.semantics.module_resolver.find_sapphire_lib_dir",
          return_value=fake_lib,
      ):
        out_lua = os.path.join(out_dir, "main.lua")
        transpile_file(main_sp, output_file=out_lua, target="lua", quiet=True)

      isolated_mod = os.path.join(out_dir, "lib", "love2d", "freshmod.lua")
      self.assertTrue(os.path.exists(isolated_mod))
      with open(isolated_mod, encoding="utf-8") as f:
        self.assertIn("42", f.read())
      # Original stale file under lib/ is left untouched.
      with open(stale_lua, encoding="utf-8") as f:
        self.assertIn("-- stale output", f.read())

  def test_isolated_python_lib_extend_path_shadows_stale_regular_package(self):
    """Verifies isolated Python lib/ writes extend_path __init__.py markers."""
    import importlib.util
    import sys

    with tempfile.TemporaryDirectory() as root:
      fake_lib = os.path.join(root, "lib")
      pkg_dir = os.path.join(fake_lib, "love2d")
      std_dir = os.path.join(fake_lib, "std")
      src_dir = os.path.join(root, "src")
      out_dir = os.path.join(root, "out")
      os.makedirs(pkg_dir)
      os.makedirs(std_dir)
      os.makedirs(src_dir)
      os.makedirs(out_dir)

      # Regular package markers in fake_lib mimicking Sapphire's lib/.
      with open(os.path.join(fake_lib, "__init__.py"), "w", encoding="utf-8") as f:
        f.write("# pkg\n")
      with open(os.path.join(pkg_dir, "__init__.py"), "w", encoding="utf-8") as f:
        f.write("# love2d pkg\n")
      with open(os.path.join(std_dir, "__init__.py"), "w", encoding="utf-8") as f:
        f.write("# std pkg\n")
      with open(os.path.join(std_dir, "stubmod.py"), "w", encoding="utf-8") as f:
        f.write("STD_MARKER = 99\n")

      mod_sp = os.path.join(pkg_dir, "pyfresh.sp")
      stale_py = os.path.join(pkg_dir, "pyfresh.py")
      with open(mod_sp, "w", encoding="utf-8") as f:
        f.write("export { ANSWER } let ANSWER = 123;\n")
      with open(stale_py, "w", encoding="utf-8") as f:
        f.write("ANSWER = 0\n")
      os.utime(stale_py, (100, 100))
      os.utime(mod_sp, (200, 200))

      main_sp = os.path.join(src_dir, "main.sp")
      with open(main_sp, "w", encoding="utf-8") as f:
        f.write(
            "import lib.love2d.pyfresh;\n"
            "func main(): int { return pyfresh.ANSWER; }\n"
        )

      with patch(
          "sapphire.semantics.module_resolver.find_sapphire_lib_dir",
          return_value=fake_lib,
      ):
        out_py = os.path.join(out_dir, "main.py")
        transpile_file(main_sp, output_file=out_py, target="python", quiet=True)

      self.assertTrue(os.path.exists(os.path.join(out_dir, "lib", "__init__.py")))
      self.assertTrue(
          os.path.exists(os.path.join(out_dir, "lib", "love2d", "__init__.py"))
      )

      orig_path = list(sys.path)
      saved_lib = {
          k: sys.modules.pop(k)
          for k in list(sys.modules.keys())
          if k == "lib" or k.startswith("lib.")
      }
      sys.path.insert(0, root)
      sys.path.insert(0, out_dir)
      try:
        spec = importlib.util.spec_from_file_location("isolated_main_test", out_py)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Fresh transpiled module wins over stale regular package.
        self.assertEqual(mod.main(), 123)
        # Hand-written stdlib submodule still resolves via pkgutil.extend_path.
        import lib.std.stubmod as stubmod
        self.assertEqual(stubmod.STD_MARKER, 99)
      finally:
        sys.path[:] = orig_path
        for k in [
            k for k in list(sys.modules.keys()) if k == "lib" or k.startswith("lib.")
        ]:
          sys.modules.pop(k, None)
        sys.modules.update(saved_lib)

  def test_transpile_file_verbose_controls_stdout(self):
    """Verifies transpile_file only emits phase logs when verbose=True and not quiet."""
    import io
    from contextlib import redirect_stdout

    with tempfile.TemporaryDirectory() as tmpdir:
      src = os.path.join(tmpdir, "sample.sp")
      with open(src, "w", encoding="utf-8") as f:
        f.write("let x: int = 1;\n")

      # Default (verbose=False) produces no stdout.
      buf_default = io.StringIO()
      with redirect_stdout(buf_default):
        transpile_file(src, os.path.join(tmpdir, "default.py"), target="python")
      self.assertEqual(buf_default.getvalue(), "")

      # verbose=True emits detailed progress to stdout.
      buf_verbose = io.StringIO()
      with redirect_stdout(buf_verbose):
        transpile_file(
            src, os.path.join(tmpdir, "verbose.py"), target="python", verbose=True
        )
      self.assertIn("Reading source file:", buf_verbose.getvalue())
      self.assertIn("Compilation successful!", buf_verbose.getvalue())

      # quiet=True overrides verbose=True.
      buf_quiet = io.StringIO()
      with redirect_stdout(buf_quiet):
        transpile_file(
            src,
            os.path.join(tmpdir, "quiet.py"),
            target="python",
            quiet=True,
            verbose=True,
        )
      self.assertEqual(buf_quiet.getvalue(), "")

  def _make_readonly_lib_copy(self, dest_lib: str) -> None:
    """Copies Sapphire's bundled `lib/` to `dest_lib` and marks it read-only."""
    import shutil

    real_lib = find_sapphire_lib_dir()
    self.assertIsNotNone(real_lib)
    shutil.copytree(
        real_lib,
        dest_lib,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    # Match wheel layout: `lib/love2d/` ships only `.sp` bindings and `__init__.py`.
    love2d_copy = os.path.join(dest_lib, "love2d")
    if os.path.isdir(love2d_copy):
      for fname in os.listdir(love2d_copy):
        if fname.endswith((".lua", ".map")) or (
            fname.endswith(".py") and fname != "__init__.py"
        ):
          os.remove(os.path.join(love2d_copy, fname))
    for walk_root, dirs, files in os.walk(dest_lib, topdown=False):
      for fname in files:
        os.chmod(os.path.join(walk_root, fname), 0o444)
      for dname in dirs:
        os.chmod(os.path.join(walk_root, dname), 0o555)
    os.chmod(dest_lib, 0o555)

  def _restore_writable_tree(self, root_dir: str) -> None:
    """Restores write permissions on a tree so TemporaryDirectory can clean up."""
    if not os.path.exists(root_dir):
      return
    for walk_root, dirs, files in os.walk(root_dir):
      os.chmod(walk_root, 0o755)
      for dname in dirs:
        os.chmod(os.path.join(walk_root, dname), 0o755)
      for fname in files:
        os.chmod(os.path.join(walk_root, fname), 0o644)

  def test_readonly_lib_in_place_love2d_build_emits_under_out_dir(self):
    """Verifies in-place Love2D builds never write into read-only sapphire/lib/."""
    import shutil
    import subprocess

    with tempfile.TemporaryDirectory() as root:
      ro_lib = os.path.join(root, "ro_lib")
      project_dir = os.path.join(root, "project")
      sub_dir = os.path.join(project_dir, "sub")
      os.makedirs(sub_dir)
      self._make_readonly_lib_copy(ro_lib)
      try:
        helper_sp = os.path.join(project_dir, "helper.sp")
        with open(helper_sp, "w", encoding="utf-8") as f:
          f.write("export { OFFSET }\nlet OFFSET: int = 10;\n")

        # Nested user module importing lib.love2d.graphics should still emit
        # lib/love2d/* at the top-level build output root (`project_dir/lib/`).
        render_sp = os.path.join(sub_dir, "render.sp")
        with open(render_sp, "w", encoding="utf-8") as f:
          f.write(
              "import lib.love2d.graphics;\n"
              "export { make_color }\n"
              "func make_color(): graphics.Color {\n"
              "  return graphics.Color { r = 1.0, g = 0.5, b = 0.25 };\n"
              "}\n"
          )

        game_sp = os.path.join(project_dir, "game.sp")
        with open(game_sp, "w", encoding="utf-8") as f:
          f.write(
              "import helper;\n"
              "import lib.love2d.enums;\n"
              "import lib.love2d.love2d;\n"
              "import sub.render;\n"
              "@extern\n"
              "var love: love2d.Love;\n"
              "export { compute }\n"
              "func compute(): int {\n"
              "  let mode = enums.DrawMode.Fill;\n"
              "  let c = render.make_color();\n"
              "  if mode == enums.DrawMode.Fill {\n"
              "    return helper.OFFSET + (c.r * 100.0) as int;\n"
              "  }\n"
              "  return 0;\n"
              "}\n"
          )

        main_lua = os.path.join(project_dir, "main.lua")
        with patch(
            "sapphire.semantics.module_resolver.find_sapphire_lib_dir",
            return_value=ro_lib,
        ):
          transpile_file(game_sp, output_file=main_lua, target="love2d", quiet=True)

        self.assertTrue(os.path.isfile(main_lua))
        self.assertTrue(
            os.path.isfile(os.path.join(project_dir, "_sapphire_runtime.lua"))
        )
        self.assertTrue(os.path.isfile(os.path.join(project_dir, "helper.lua")))
        self.assertTrue(os.path.isfile(os.path.join(sub_dir, "render.lua")))
        self.assertFalse(os.path.exists(os.path.join(sub_dir, "lib")))

        for mod_name in (
            "love2d",
            "audio",
            "data",
            "enums",
            "event",
            "filesystem",
            "graphics",
            "image",
            "joystick",
            "keyboard",
            "math",
            "mouse",
            "physics",
            "sound",
            "system",
            "timer",
            "touch",
            "window",
        ):
          self.assertTrue(
              os.path.isfile(
                  os.path.join(project_dir, "lib", "love2d", f"{mod_name}.lua")
              ),
              f"Expected {mod_name}.lua under output lib/love2d/",
          )
        self.assertTrue(
            os.path.isfile(
                os.path.join(
                    project_dir, "lib", "love2d", "_sapphire_runtime.lua"
                )
            )
        )

        # Read-only lib/love2d must contain zero generated artifacts.
        ro_love2d = os.path.join(ro_lib, "love2d")
        self.assertEqual(
            [f for f in os.listdir(ro_love2d) if f.endswith((".lua", ".map"))],
            [],
        )

        # Verify standalone Lua resolves everything solely from project_dir.
        lua_bin = (
            shutil.which("luajit")
            or shutil.which("lua5.1")
            or shutil.which("lua")
        )
        if lua_bin:
          driver = (
              f'package.path = "{project_dir}/?.lua;{project_dir}/?/init.lua"\n'
              'local m = require("main")\n'
              "print(tostring(m.compute()))\n"
          )
          driver_lua = os.path.join(project_dir, "driver.lua")
          with open(driver_lua, "w", encoding="utf-8") as f:
            f.write(driver)
          proc = subprocess.run(
              [lua_bin, driver_lua], capture_output=True, text=True, timeout=10
          )
          self.assertEqual(proc.returncode, 0, proc.stderr)
          self.assertEqual(int(float(proc.stdout.strip())), 110)
      finally:
        self._restore_writable_tree(ro_lib)

  def test_subdirectory_output_isolates_user_and_readonly_lib_modules(self):
    """Verifies `-o out/main.lua` under input dir isolates all outputs into `out/`."""
    with tempfile.TemporaryDirectory() as root:
      ro_lib = os.path.join(root, "ro_lib")
      project_dir = os.path.join(root, "project")
      out_dir = os.path.join(project_dir, "out")
      os.makedirs(out_dir)
      self._make_readonly_lib_copy(ro_lib)
      try:
        helper_sp = os.path.join(project_dir, "helper.sp")
        with open(helper_sp, "w", encoding="utf-8") as f:
          f.write("export { VAL }\nlet VAL: int = 7;\n")

        game_sp = os.path.join(project_dir, "game.sp")
        with open(game_sp, "w", encoding="utf-8") as f:
          f.write(
              "import helper;\n"
              "import lib.love2d.enums;\n"
              "func main(): int {\n"
              "  let _k = enums.KeyCode.Escape;\n"
              "  return helper.VAL;\n"
              "}\n"
          )

        out_lua = os.path.join(out_dir, "main.lua")
        with patch(
            "sapphire.semantics.module_resolver.find_sapphire_lib_dir",
            return_value=ro_lib,
        ):
          transpile_file(game_sp, output_file=out_lua, target="love2d", quiet=True)

        self.assertTrue(os.path.isfile(out_lua))
        self.assertTrue(os.path.isfile(os.path.join(out_dir, "helper.lua")))
        self.assertTrue(
            os.path.isfile(os.path.join(out_dir, "lib", "love2d", "enums.lua"))
        )
        # Source directory and read-only lib directory stay completely clean.
        self.assertFalse(os.path.exists(os.path.join(project_dir, "helper.lua")))
        self.assertFalse(os.path.exists(os.path.join(project_dir, "lib")))
        ro_love2d = os.path.join(ro_lib, "love2d")
        self.assertEqual(
            [f for f in os.listdir(ro_love2d) if f.endswith((".lua", ".map"))],
            [],
        )
      finally:
        self._restore_writable_tree(ro_lib)

  def test_readonly_lib_in_place_python_build_emits_under_out_dir(self):
    """Verifies in-place Python builds emit lib.love2d.* under out_dir without touching lib/."""
    import subprocess
    import sys

    with tempfile.TemporaryDirectory() as root:
      ro_lib = os.path.join(root, "ro_lib")
      project_dir = os.path.join(root, "project")
      os.makedirs(project_dir)
      self._make_readonly_lib_copy(ro_lib)
      try:
        main_sp = os.path.join(project_dir, "main.sp")
        with open(main_sp, "w", encoding="utf-8") as f:
          f.write(
              "import lib.love2d.enums;\n"
              "func main() {\n"
              "  if enums.DrawMode.Fill == enums.DrawMode.Fill {\n"
              '    print("ok");\n'
              "  }\n"
              "}\n"
          )
        main_py = os.path.join(project_dir, "main.py")
        with patch(
            "sapphire.semantics.module_resolver.find_sapphire_lib_dir",
            return_value=ro_lib,
        ):
          transpile_file(main_sp, output_file=main_py, target="python", quiet=True)

        self.assertTrue(os.path.isfile(main_py))
        self.assertTrue(
            os.path.isfile(os.path.join(project_dir, "lib", "__init__.py"))
        )
        self.assertTrue(
            os.path.isfile(
                os.path.join(project_dir, "lib", "love2d", "__init__.py")
            )
        )
        self.assertTrue(
            os.path.isfile(os.path.join(project_dir, "lib", "love2d", "enums.py"))
        )
        ro_love2d = os.path.join(ro_lib, "love2d")
        self.assertEqual(
            [
                f
                for f in os.listdir(ro_love2d)
                if f.endswith(".py") and f != "__init__.py"
            ],
            [],
        )

        # Standalone Python execution works without touching ro_lib.
        proc = subprocess.run(
            [sys.executable, main_py], capture_output=True, text=True, timeout=10
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "ok")
      finally:
        self._restore_writable_tree(ro_lib)

  def test_parse_and_check_exit_and_write_error_and_custom_factory(self):
    """Covers raise_on_error=False sys.exit(1), write errors, and custom factories."""
    from sapphire.code_gen.transpiler import (
      _instantiate_transpiler,
      _parse_and_check,
    )
    from sapphire.code_gen.transpiler_registry import TranspilerRegistry

    with tempfile.TemporaryDirectory() as tmp:
      bad_syntax = os.path.join(tmp, "bad_syn.sp")
      with open(bad_syntax, "w", encoding="utf-8") as fh:
        fh.write("func main( { }\n")
      with self.assertRaises(SystemExit) as ctx1:
        _parse_and_check(bad_syntax, quiet=True, raise_on_error=False)
      self.assertEqual(ctx1.exception.code, 1)

      bad_sem = os.path.join(tmp, "bad_sem.sp")
      with open(bad_sem, "w", encoding="utf-8") as fh:
        fh.write("func main() { let x: int = \"bad\"; }\n")
      with self.assertRaises(SystemExit) as ctx2:
        _parse_and_check(bad_sem, quiet=True, raise_on_error=False)
      self.assertEqual(ctx2.exception.code, 1)

      good_sp = os.path.join(tmp, "good.sp")
      with open(good_sp, "w", encoding="utf-8") as fh:
        fh.write("func main(): int { return 1; }\n")
      from sapphire.common.errors import SapphireTranspileError

      # Output path pointing to an existing directory triggers write error.
      out_dir_as_file = os.path.join(tmp, "is_a_dir")
      os.makedirs(out_dir_as_file)
      with self.assertRaises(SapphireTranspileError):
        transpile_file(
          good_sp,
          output_file=out_dir_as_file,
          target="python",
          quiet=True,
          raise_on_error=True,
        )

    # Custom factories exercising both inspect.signature branches.
    class _MinimalTarget:
      def __init__(self):
        self.semantic_context = None

    class _TestModeTarget:
      def __init__(self, test_mode: bool = False):
        self.test_mode = test_mode
        self.semantic_context = None

    with TranspilerRegistry.scoped():
      TranspilerRegistry.register(
        aliases=["minimal_test_target"],
        display_name="Minimal",
        default_extension=".txt",
      )(_MinimalTarget)
      TranspilerRegistry.register(
        aliases=["testmode_test_target"],
        display_name="TestMode",
        default_extension=".txt",
      )(_TestModeTarget)
      info1 = TranspilerRegistry.get("minimal_test_target")
      inst1 = _instantiate_transpiler(
        info1, "a.sp", None, True, False, False, semantic_context=None
      )
      self.assertIsInstance(inst1, _MinimalTarget)
      info2 = TranspilerRegistry.get("testmode_test_target")
      inst2 = _instantiate_transpiler(
        info2, "a.sp", None, True, False, False, semantic_context=None
      )
      self.assertIsInstance(inst2, _TestModeTarget)
      self.assertTrue(inst2.test_mode)

  def test_sequential_multifile_cross_module_generics_python_and_lua(
    self,
  ) -> None:
    """Verifies sequential transpile_file runs keep cross-module generics intact.

    Reproduces a multi-file test runner executing consecutive entrypoints in
    one process without clearing `ImportLoaderMixin` caches, across both Python
    and Lua targets.
    """
    import shutil
    import subprocess
    import sys

    from sapphire.semantics.import_loader import ImportLoaderMixin

    ImportLoaderMixin.clear_cache()
    with tempfile.TemporaryDirectory() as tmp:
      with open(os.path.join(tmp, "gen_lib.sp"), "w", encoding="utf-8") as fh:
        fh.write(
          "export { put }\n"
          "func put<T>(k: int, v: T, var m: [int: T]) {\n"
          "  m[k] = copy v;\n"
          "}\n"
        )
      with open(os.path.join(tmp, "wrap_int.sp"), "w", encoding="utf-8") as fh:
        fh.write(
          "import gen_lib;\n"
          "export { put_int }\n"
          "func put_int(var m: [int: int]): int {\n"
          "  gen_lib.put(1, 42, m);\n"
          "  return m.get(1) ?? 0;\n"
          "}\n"
        )
      with open(os.path.join(tmp, "wrap_str.sp"), "w", encoding="utf-8") as fh:
        fh.write(
          "import gen_lib;\n"
          "export { put_str }\n"
          "func put_str(var m: [int: String]): String {\n"
          '  gen_lib.put(1, "ok", m);\n'
          '  return m.get(1) ?? "";\n'
          "}\n"
        )

      t1_sp = os.path.join(tmp, "entry1.sp")
      with open(t1_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "import wrap_int;\n"
          "func main() {\n"
          "  var m: [int: int] = {};\n"
          '  print(f"{wrap_int.put_int(m)}");\n'
          "}\n"
        )
      t2_sp = os.path.join(tmp, "entry2.sp")
      with open(t2_sp, "w", encoding="utf-8") as fh:
        fh.write(
          "import gen_lib;\n"
          "import wrap_int;\n"
          "import wrap_str;\n"
          "func main() {\n"
          "  var mi: [int: int] = {};\n"
          "  var ms: [int: String] = {};\n"
          '  print(f"{wrap_int.put_int(mi)}:{wrap_str.put_str(ms)}");\n'
          "}\n"
        )

      # Run entry1 -> entry2 consecutively on Python without clearing caches.
      py_out1 = os.path.join(tmp, "py_out1", "entry1.py")
      py_out2 = os.path.join(tmp, "py_out2", "entry2.py")
      os.makedirs(os.path.dirname(py_out1), exist_ok=True)
      os.makedirs(os.path.dirname(py_out2), exist_ok=True)
      transpile_file(
        t1_sp, output_file=py_out1, target="python", quiet=True,
        raise_on_error=True,
      )
      transpile_file(
        t2_sp, output_file=py_out2, target="python", quiet=True,
        raise_on_error=True,
      )
      res_py = subprocess.run(
        [sys.executable, py_out2], capture_output=True, text=True, check=False
      )
      self.assertEqual(res_py.returncode, 0, res_py.stderr)
      self.assertEqual(res_py.stdout.strip(), "42:ok")

      # Run entry1 -> entry2 consecutively on Lua without clearing caches.
      lua_bin = shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua")
      if lua_bin is not None:
        lua_out1 = os.path.join(tmp, "lua_out1", "entry1.lua")
        lua_out2 = os.path.join(tmp, "lua_out2", "entry2.lua")
        os.makedirs(os.path.dirname(lua_out1), exist_ok=True)
        os.makedirs(os.path.dirname(lua_out2), exist_ok=True)
        transpile_file(
          t1_sp, output_file=lua_out1, target="lua", quiet=True,
          raise_on_error=True,
        )
        transpile_file(
          t2_sp, output_file=lua_out2, target="lua", quiet=True,
          raise_on_error=True,
        )
        env = dict(os.environ)
        env["LUA_PATH"] = f"{os.path.dirname(lua_out2)}/?.lua;;"
        res_lua = subprocess.run(
          [lua_bin, lua_out2],
          capture_output=True,
          text=True,
          env=env,
          check=False,
        )
        self.assertEqual(res_lua.returncode, 0, res_lua.stderr)
        self.assertEqual(res_lua.stdout.strip(), "42:ok")

    ImportLoaderMixin.clear_cache()


if __name__ == "__main__":
  unittest.main()
