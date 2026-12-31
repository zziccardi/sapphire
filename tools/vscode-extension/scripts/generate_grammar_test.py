import os
import sys
import unittest
from unittest.mock import mock_open, patch

# Ensure local directory is in path for imports
local_dir = os.path.dirname(__file__)
if local_dir not in sys.path:
  sys.path.insert(0, local_dir)

repo_root = os.path.abspath(os.path.join(local_dir, "../../.."))
if repo_root not in sys.path:
  sys.path.insert(0, repo_root)

from generate_grammar import main, parse_antlr_grammar  # noqa: E402

from testing.test_utils import suppress_output  # noqa: E402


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

    with open(OUTPUT_FILE, encoding="utf-8") as f:
      tm = json.load(f)
    self.assertIn("annotations", tm["repository"])
    str_patterns = tm["repository"]["strings"]["patterns"]
    self.assertEqual(str_patterns[0]["name"], "string.interpolated.sapphire")
    self.assertEqual(str_patterns[0]["begin"], '(?<![a-zA-Z0-9_])f"')
    self.assertIn("interpolation-braces", tm["repository"])

  def test_parse_antlr_grammar_missing_file(self):
    """Verifies FileNotFoundError is raised if grammar file is missing."""
    with patch("pathlib.Path.exists", return_value=False):
      with self.assertRaises(FileNotFoundError):
        parse_antlr_grammar()

  @patch("pathlib.Path.open", new_callable=mock_open)
  @patch("pathlib.Path.mkdir")
  @patch("generate_grammar.parse_antlr_grammar")
  def test_main_execution(self, mock_parse, mock_mkdir, mock_file):
    """Verifies main executes, creates output directory and writes JSON file."""
    mock_parse.return_value = {
        "control": ["if", "else"],
        "modifiers": ["let", "var"],
        "types": ["int", "float"],
        "constants": ["true", "false"],
    }
    with suppress_output():
      main()
    mock_mkdir.assert_called_once()
    mock_file.assert_called_once()

  def test_committed_tm_language_matches_antlr_grammar(self):
    """Verifies syntaxes/sapphire.tmLanguage.json has not drifted from Sapphire.g4."""
    import json
    import tempfile

    import generate_grammar

    with open(generate_grammar.OUTPUT_FILE, encoding="utf-8") as f:
      committed = json.load(f)

    with tempfile.TemporaryDirectory() as tmp_dir:
      tmp_out = os.path.join(tmp_dir, "sapphire.tmLanguage.json")
      with (
        patch.object(generate_grammar, "OUTPUT_DIR", tmp_dir),
        patch.object(generate_grammar, "OUTPUT_FILE", tmp_out),
      ):
        main(quiet=True)
      with open(tmp_out, encoding="utf-8") as f:
        regenerated = json.load(f)

    self.assertEqual(
      committed,
      regenerated,
      "syntaxes/sapphire.tmLanguage.json is out of sync with grammar/Sapphire.g4; "
      "run `python3 tools/vscode-extension/scripts/generate_grammar.py`.",
    )

  def test_textmate_regex_patterns_and_web_highlighter_sync(self):
    """Tests compiled TextMate regex match/reject behavior and web highlighter sync."""
    import json
    import re

    import generate_grammar

    with open(generate_grammar.OUTPUT_FILE, encoding="utf-8") as f:
      tm = json.load(f)

    # 1. Interpolated f-string begin regex matches f"..." but rejects foo_f"..."
    fstr_begin = re.compile(tm["repository"]["strings"]["patterns"][0]["begin"])
    self.assertIsNotNone(fstr_begin.search('let s = f"hello"'))
    self.assertIsNone(fstr_begin.search('let s = foo_f"hello"'))

    # 2. Annotation pattern matches @arena_safe, @test, @extern
    ann_re = re.compile(tm["repository"]["annotations"]["patterns"][0]["match"])
    for sample in ("@arena_safe", "@test", "@extern", "@export"):
      self.assertIsNotNone(ann_re.search(sample), sample)

    # 3. Float pattern matches 1.0 and rejects range `0..10`; int pattern matches `0`
    num_pats = tm["repository"]["numbers"]["patterns"]
    flt_re = re.compile(num_pats[0]["match"])
    int_re = re.compile(num_pats[1]["match"])
    m_flt = flt_re.search("1.0")
    self.assertIsNotNone(m_flt)
    assert m_flt is not None
    self.assertEqual(m_flt.group(0), "1.0")
    self.assertIsNone(flt_re.search("0..10"))
    m_rng = int_re.search("0..10")
    self.assertIsNotNone(m_rng)
    assert m_rng is not None
    self.assertEqual(m_rng.group(0), "0")

    # 4. Cross-surface sync: exact set equality between Sapphire.g4/TextMate
    #    categories and web/src/lib/sapphire_highlight.ts sets.
    hl_path = os.path.join(repo_root, "web", "src", "lib", "sapphire_highlight.ts")
    with open(hl_path, encoding="utf-8") as f:
      hl_src = f.read()
    grammar_data = parse_antlr_grammar()

    def _extract_ts_set(const_name: str) -> set[str]:
      m = re.search(
        rf"const\s+{const_name}\s*=\s*new\s+Set\(\[([\s\S]*?)\]\)", hl_src
      )
      self.assertIsNotNone(m, f"Missing {const_name} in sapphire_highlight.ts")
      assert m is not None
      return set(re.findall(r"'([^']+)'", m.group(1)))

    self.assertEqual(
      _extract_ts_set("BUILTIN_TYPES"),
      set(grammar_data["types"]),
      "BUILTIN_TYPES in sapphire_highlight.ts drifted from generate_grammar.py",
    )
    self.assertEqual(
      _extract_ts_set("CONTROL_KEYWORDS"),
      set(grammar_data["control"]),
      "CONTROL_KEYWORDS in sapphire_highlight.ts drifted from Sapphire.g4",
    )
    self.assertEqual(
      _extract_ts_set("MODIFIER_KEYWORDS"),
      set(grammar_data["modifiers"]),
      "MODIFIER_KEYWORDS in sapphire_highlight.ts drifted from Sapphire.g4",
    )
    self.assertEqual(
      _extract_ts_set("CONSTANTS"),
      set(grammar_data["constants"]),
      "CONSTANTS in sapphire_highlight.ts drifted from Sapphire.g4",
    )


if __name__ == "__main__":
  unittest.main()
