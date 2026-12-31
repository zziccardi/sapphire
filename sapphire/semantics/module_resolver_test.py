"""Unit tests for bounded module path resolution in module_resolver.py."""

import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from sapphire.semantics.module_resolver import (
  find_sapphire_lib_dir,
  resolve_module_path,
)


class ModuleResolverTest(unittest.TestCase):
  """Verifies bounded module resolution and library path discovery."""

  def setUp(self):
    self.temp_dir = tempfile.TemporaryDirectory()
    self.base_dir = os.path.realpath(self.temp_dir.name)
    # Create parent and nested child directories:
    # <base_dir>/
    #   parent_mod.sp
    #   child/
    #     main.sp
    #     child_mod.sp
    self.child_dir = os.path.join(self.base_dir, "child")
    os.makedirs(self.child_dir, exist_ok=True)

    self.parent_mod = os.path.join(self.base_dir, "parent_mod.sp")
    with open(self.parent_mod, "w", encoding="utf-8") as f:
      f.write("let parent_val: int = 100;\n")

    self.main_file = os.path.join(self.child_dir, "main.sp")
    with open(self.main_file, "w", encoding="utf-8") as f:
      f.write("let main_val: int = 1;\n")

    self.child_mod = os.path.join(self.child_dir, "child_mod.sp")
    with open(self.child_mod, "w", encoding="utf-8") as f:
      f.write("let child_val: int = 2;\n")

  def tearDown(self):
    self.temp_dir.cleanup()

  def test_resolves_in_source_directory(self):
    """Verifies sibling modules in source directory resolve successfully."""
    resolved = resolve_module_path(
        "child_mod", source_file_path=self.main_file
    )
    self.assertIsNotNone(resolved)
    self.assertEqual(os.path.abspath(resolved), os.path.abspath(self.child_mod))

  def test_does_not_traverse_to_parent_directory(self):
    """Verifies module resolution does not climb to parent directories."""
    resolved = resolve_module_path(
        "parent_mod", source_file_path=self.main_file
    )
    # parent_mod is only in the parent directory, so it should not be found
    self.assertIsNone(resolved)

  def test_resolves_built_in_standard_library(self):
    """Verifies stdlib modules require qualified 'std.*' paths and bare names do not leak."""
    resolved = resolve_module_path("std.testing", source_file_path=self.main_file)
    self.assertIsNotNone(resolved)
    self.assertTrue(resolved.endswith("testing.sp"))
    self.assertIsNone(
        resolve_module_path("testing", source_file_path=self.main_file)
    )

  def test_resolves_package_qualified_import_from_subdirectory(self):
    """Verifies package-qualified imports resolve from subdirectories."""
    sub_dir = os.path.join(self.child_dir, "systems")
    os.makedirs(sub_dir, exist_ok=True)
    nested_file = os.path.join(sub_dir, "combat.sp")
    with open(nested_file, "w", encoding="utf-8") as f:
      f.write("import child.child_mod;\n")

    resolved = resolve_module_path(
        "child.child_mod", source_file_path=nested_file
    )
    self.assertIsNotNone(resolved)
    self.assertEqual(os.path.abspath(resolved), os.path.abspath(self.child_mod))

  def test_find_sapphire_lib_dir_default(self):
    """Verifies that default lib directory is discovered in workspace."""
    lib_dir = find_sapphire_lib_dir()
    self.assertIsNotNone(lib_dir)
    self.assertTrue(os.path.isdir(lib_dir))
    self.assertTrue(os.path.exists(os.path.join(lib_dir, "std", "testing.sp")))

  def test_find_sapphire_lib_dir_env_override(self):
    """Verifies SAPPHIRE_LIB_DIR environment variable takes precedence."""
    custom_lib = os.path.join(self.base_dir, "custom_lib")
    os.makedirs(custom_lib, exist_ok=True)
    with patch.dict(os.environ, {"SAPPHIRE_LIB_DIR": custom_lib}):
      lib_dir = find_sapphire_lib_dir()
      self.assertEqual(lib_dir, os.path.abspath(custom_lib))

  def test_find_sapphire_lib_dir_fallback_prefix(self):
    """Verifies fallback to sys.prefix paths when local repo lib is absent."""
    prefix_lib = os.path.join(self.base_dir, "prefix_lib")
    os.makedirs(prefix_lib, exist_ok=True)
    with patch("pathlib.Path.is_dir", autospec=True) as mock_isdir:
      def isdir_side_effect(path):
        return str(path) == os.path.join(sys.prefix, "lib", "sapphire")
      mock_isdir.side_effect = isdir_side_effect
      with patch.dict(os.environ, {}, clear=True):
        with patch("importlib.util.find_spec", return_value=None):
          lib_dir = find_sapphire_lib_dir()
          self.assertEqual(
              lib_dir,
              os.path.abspath(os.path.join(sys.prefix, "lib", "sapphire")),
          )

  def test_resolves_std_qualified_imports(self):
    """Verifies imports qualified with 'std.' resolve correctly."""
    resolved = resolve_module_path(
        "std.testing", source_file_path=self.main_file
    )
    self.assertIsNotNone(resolved)
    self.assertTrue(resolved.endswith(os.path.join("std", "testing.sp")))

  def test_resolves_lib_prefixed_imports(self):
    """Verifies imports qualified with 'lib.' resolve correctly."""
    resolved = resolve_module_path(
        "lib.love2d.enums", source_file_path=self.main_file
    )
    self.assertIsNotNone(resolved)
    self.assertTrue(resolved.endswith(os.path.join("love2d", "enums.sp")))

  def test_find_sapphire_lib_dir_importlib_origin(self):
    """Verifies importlib spec.origin discovery when repo lib is absent."""
    fake_lib = os.path.join(self.base_dir, "site", "lib")
    fake_std_init = os.path.join(fake_lib, "std", "__init__.py")
    os.makedirs(os.path.dirname(fake_std_init), exist_ok=True)
    mock_spec = MagicMock()
    mock_spec.origin = fake_std_init

    def isdir_side_effect(path):
      return str(path) == fake_lib

    with patch("pathlib.Path.is_dir", autospec=True, side_effect=isdir_side_effect):
      with patch.dict(os.environ, {}, clear=True):
        with patch("importlib.util.find_spec", return_value=mock_spec):
          self.assertEqual(find_sapphire_lib_dir(), os.path.abspath(fake_lib))

  def test_find_sapphire_lib_dir_importlib_namespace(self):
    """Verifies importlib submodule_search_locations discovery."""
    fake_lib = os.path.join(self.base_dir, "ns", "lib")
    fake_std_dir = os.path.join(fake_lib, "std")
    os.makedirs(fake_std_dir, exist_ok=True)
    mock_spec = MagicMock()
    mock_spec.origin = None
    mock_spec.submodule_search_locations = [fake_std_dir]

    def isdir_side_effect(path):
      return str(path) == fake_lib

    with patch("pathlib.Path.is_dir", autospec=True, side_effect=isdir_side_effect):
      with patch.dict(os.environ, {}, clear=True):
        with patch("importlib.util.find_spec", return_value=mock_spec):
          self.assertEqual(find_sapphire_lib_dir(), os.path.abspath(fake_lib))

  def test_find_sapphire_lib_dir_none_when_unavailable(self):
    """Verifies None is returned when no library directory exists."""
    with patch("pathlib.Path.is_dir", return_value=False):
      with patch.dict(os.environ, {}, clear=True):
        with patch(
            "importlib.util.find_spec", side_effect=ImportError("no mod")
        ):
          self.assertIsNone(find_sapphire_lib_dir())

  def test_resolve_module_path_adds_lib_parent_from_different_cwd(self):
    """Verifies explicit lib.* imports resolve from a different cwd without leaking lib_parent."""
    from pathlib import Path

    with patch("pathlib.Path.cwd", return_value=Path(self.base_dir)):
      resolved = resolve_module_path(
          "lib.std.math", source_file_path=self.main_file
      )
      self.assertIsNotNone(resolved)
      self.assertTrue(resolved.endswith(os.path.join("std", "math.sp")))

      # Unrelated repo directories like samples/ must NOT leak via lib_parent
      self.assertIsNone(
          resolve_module_path("samples.overview", source_file_path=self.main_file)
      )
      # Bare std/love2d module names must NOT resolve without their package prefix
      self.assertIsNone(
          resolve_module_path("math", source_file_path=self.main_file)
      )
      self.assertIsNone(
          resolve_module_path("enums", source_file_path=self.main_file)
      )

  def test_pg17_local_std_does_not_shadow_builtin_and_testing_boundary(self):
    """PG-17: Local std/ does not shadow std.math, and std.testing_custom gets no TestCase."""
    from sapphire.semantics.type_checker import TypeChecker
    from testing.test_utils import parse_source

    local_std = os.path.join(os.path.dirname(self.main_file), "std")
    os.makedirs(local_std, exist_ok=True)
    local_math = os.path.join(local_std, "math.sp")
    with open(local_math, "w", encoding="utf-8") as f:
      f.write("export { secret_local }\nfunc secret_local(): int { return 1; }\n")
    resolved = resolve_module_path("std.math", source_file_path=self.main_file)
    self.assertIsNotNone(resolved)
    self.assertNotEqual(os.path.abspath(resolved), os.path.abspath(local_math))

    custom_test = os.path.join(local_std, "testing_custom.sp")
    with open(custom_test, "w", encoding="utf-8") as f:
      f.write("export { ok }\nfunc ok(): int { return 1; }\n")
    src = "import std.testing_custom;\nfunc main() { let x = testing_custom.ok(); }\n"
    checker = TypeChecker(source_file_path=self.main_file, source_content=src)
    checker.check(parse_source(src))
    mod_sym = checker.symbol_table.lookup("testing_custom")
    self.assertIsNotNone(mod_sym)
    self.assertIsNone(mod_sym.lookup_export("TestCase"))

  def test_find_sapphire_lib_dir_frozen_meipass_and_executable(self):
    """Verifies frozen PyInstaller bundle discovery via _MEIPASS and sys.executable."""
    meipass_dir = os.path.join(self.base_dir, "meipass")
    bundled_lib = os.path.join(meipass_dir, "sapphire", "lib")
    os.makedirs(bundled_lib, exist_ok=True)
    with (
      patch.dict(os.environ, {}, clear=True),
      patch.object(sys, "_MEIPASS", meipass_dir, create=True),
    ):
      self.assertEqual(find_sapphire_lib_dir(), os.path.realpath(bundled_lib))

    exe_root = os.path.join(self.base_dir, "exe_dir")
    exe_lib = os.path.join(exe_root, "sapphire", "lib")
    os.makedirs(exe_lib, exist_ok=True)
    fake_exe = os.path.join(exe_root, "sapphire")
    with (
      patch.dict(os.environ, {}, clear=True),
      patch.object(sys, "_MEIPASS", os.path.join(self.base_dir, "empty_mei"), create=True),
      patch.object(sys, "frozen", True, create=True),
      patch.object(sys, "executable", fake_exe),
    ):
      self.assertEqual(find_sapphire_lib_dir(), os.path.realpath(exe_lib))


if __name__ == "__main__":
  unittest.main()
