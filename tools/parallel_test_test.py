"""Unit tests for tools/parallel_test.py."""

import unittest

from tools.parallel_test import _discover_test_files


class TestParallelTestRunner(unittest.TestCase):
  """Tests test-module discovery across sapphire/, testing/, and tools/."""

  def test_discover_includes_sapphire_testing_and_tools(self):
    files = _discover_test_files()
    self.assertTrue(any(f.startswith("sapphire/") for f in files))
    self.assertTrue(any(f.startswith("testing/") for f in files))
    self.assertTrue(any(f.startswith("tools/") for f in files))
    self.assertTrue(all(f.endswith("_test.py") for f in files))
    self.assertFalse(any("node_modules" in f for f in files))
    self.assertEqual(files, sorted(files))


if __name__ == "__main__":
  unittest.main()
