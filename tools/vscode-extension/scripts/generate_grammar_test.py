import unittest
import os
import sys
from unittest.mock import patch, mock_open

# Ensure local directory is in path for imports
local_dir = os.path.dirname(__file__)
if local_dir not in sys.path:
  sys.path.insert(0, local_dir)

repo_root = os.path.abspath(os.path.join(local_dir, "../../.."))
if repo_root not in sys.path:
  sys.path.insert(0, repo_root)

from generate_grammar import parse_antlr_grammar, main
from testing.test_utils import suppress_output


class TestGenerateGrammar(unittest.TestCase):

  def test_parse_antlr_grammar_real(self):
    """Verifies parsing of the actual grammar/Sapphire.g4 file."""
    import json
    from generate_grammar import OUTPUT_FILE

    data = parse_antlr_grammar()
    self.assertIn("let", data["modifiers"])
    self.assertIn("struct", data["modifiers"])
    self.assertIn("match", data["control"])
    self.assertIn("yield", data["control"])
    self.assertIn("__init__", data["control"])
    self.assertIn("__proto__", data["control"])
    for builtin_t in (
      "int",
      "String",
      "Arena",
      "Ref",
      "SharedRef",
      "WeakRef",
      "Dynamic",
      "Coroutine",
      "Range",
    ):
      self.assertIn(builtin_t, data["types"])
    self.assertIn("none", data["constants"])

    with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
      tm = json.load(f)
    self.assertIn("annotations", tm["repository"])
    str_patterns = tm["repository"]["strings"]["patterns"]
    self.assertEqual(str_patterns[0]["name"], "string.interpolated.sapphire")
    self.assertEqual(str_patterns[0]["begin"], '(?<![a-zA-Z0-9_])f"')
    self.assertIn("interpolation-braces", tm["repository"])

  def test_parse_antlr_grammar_missing_file(self):
    """Verifies FileNotFoundError is raised if grammar file is missing."""
    with patch("os.path.exists", return_value=False):
      with self.assertRaises(FileNotFoundError):
        parse_antlr_grammar()

  @patch("builtins.open", new_callable=mock_open)
  @patch("os.makedirs")
  @patch("generate_grammar.parse_antlr_grammar")
  def test_main_execution(self, mock_parse, mock_makedirs, mock_file):
    """Verifies main executes, creates output directory and writes JSON file."""
    mock_parse.return_value = {
        "control": ["if", "else"],
        "modifiers": ["let", "var"],
        "types": ["int", "float"],
        "constants": ["true", "false"],
    }
    with suppress_output():
      main()
    mock_makedirs.assert_called_once()
    mock_file.assert_called_once()

  def test_committed_tm_language_matches_antlr_grammar(self):
    """Verifies syntaxes/sapphire.tmLanguage.json has not drifted from Sapphire.g4."""
    import json
    import tempfile
    import generate_grammar

    with open(generate_grammar.OUTPUT_FILE, "r", encoding="utf-8") as f:
      committed = json.load(f)

    with tempfile.TemporaryDirectory() as tmp_dir:
      tmp_out = os.path.join(tmp_dir, "sapphire.tmLanguage.json")
      with (
        patch.object(generate_grammar, "OUTPUT_DIR", tmp_dir),
        patch.object(generate_grammar, "OUTPUT_FILE", tmp_out),
      ):
        main(quiet=True)
      with open(tmp_out, "r", encoding="utf-8") as f:
        regenerated = json.load(f)

    self.assertEqual(
      committed,
      regenerated,
      "syntaxes/sapphire.tmLanguage.json is out of sync with grammar/Sapphire.g4; "
      "run `python3 tools/vscode-extension/scripts/generate_grammar.py`.",
    )


if __name__ == "__main__":
  unittest.main()
