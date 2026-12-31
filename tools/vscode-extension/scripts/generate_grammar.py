#!/usr/bin/env python3
"""Generates or updates the TextMate grammar for Sapphire in VS Code.

This script parses the ANTLR grammar specification (grammar/Sapphire.g4) to
extract lexer keywords, literals, and types, keeping the VS Code editor syntax
highlighting in sync with the official language grammar rules.
"""

import json
import re
from pathlib import Path

# Paths relative to the project root
ROOT_DIR = str(Path(__file__).resolve().parent.parent.parent.parent)
GRAMMAR_FILE = str(Path(ROOT_DIR) / "grammar" / "Sapphire.g4")
OUTPUT_DIR = str(Path(ROOT_DIR) / "tools" / "vscode-extension" / "syntaxes")
OUTPUT_FILE = str(Path(OUTPUT_DIR) / "sapphire.tmLanguage.json")


def parse_antlr_grammar():
  """Parses Sapphire.g4 to find keyword and literal mappings."""
  if not Path(GRAMMAR_FILE).exists():
    raise FileNotFoundError(f"ANTLR grammar file not found at: {GRAMMAR_FILE}")

  with Path(GRAMMAR_FILE).open(encoding="utf-8") as f:
    content = f.read()

  # Regular expressions to find keyword lexer rules
  # e.g., STRUCT : 'struct';
  rule_pattern = re.compile(r"^([A-Z_]+)\s*:\s*'([^']+)'\s*;", re.MULTILINE)
  matches = rule_pattern.findall(content)

  control_words = set()
  # Built-in types not declared as lexer keyword tokens
  types = {
    "void",
    "String",
    "Arena",
    "Array",
    "Map",
    "Ref",
    "SharedRef",
    "WeakRef",
    "Dynamic",
    "Coroutine",
    "Range",
  }
  constants = set()

  modifier_words = {
      "static", "proto", "struct", "enum", "impl", "trait", "func", "let", "var"
  }
  type_words = {"int", "float", "bool", "String", "void"}
  constant_words = {"true", "false", "none", "self"}

  for _, val in matches:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", val):
      continue
    if val in modifier_words:
      continue
    elif val in type_words:
      types.add(val)
    elif val in constant_words:
      constants.add(val)
    else:
      # Dynamically include any control/operator keyword defined in Sapphire.g4
      control_words.add(val)

  return {
      "control": sorted(control_words),
      "modifiers": sorted(modifier_words),
      "types": sorted(types),
      "constants": sorted(constants),
  }


def main(quiet: bool = False):
  if not quiet:
    print("Parsing ANTLR grammar specification...")
  data = parse_antlr_grammar()

  # Define TextMate JSON structure
  tm_grammar = {
      "$schema": "https://raw.githubusercontent.com/martinring/tmlanguage/master/tmlanguage.json",
      "name": "Sapphire",
      "patterns": [
          {"include": "#comments"},
          {"include": "#strings"},
          {"include": "#numbers"},
          {"include": "#annotations"},
          {"include": "#keywords"},
          {"include": "#types"},
          {"include": "#identifiers"}
      ],
      "repository": {
          "annotations": {
              "patterns": [
                  {
                      "name": "storage.type.annotation.sapphire",
                      "match": "@[a-zA-Z_][a-zA-Z0-9_]*\\b"
                  }
              ]
          },
          "comments": {
              "patterns": [
                  {
                      "name": "comment.line.double-slash.sapphire",
                      "match": "//.*$"
                  },
                  {
                      "name": "comment.block.sapphire",
                      "begin": "/\\*",
                      "end": "\\*/"
                  }
              ]
          },
          "strings": {
              "patterns": [
                  {
                      "name": "string.interpolated.sapphire",
                      "begin": "(?<![a-zA-Z0-9_])f\"",
                      "beginCaptures": {
                          "0": {
                              "name": (
                                  "punctuation.definition.string.begin.sapphire"
                              )
                          }
                      },
                      "end": "\"",
                      "endCaptures": {
                          "0": {
                              "name": (
                                  "punctuation.definition.string.end.sapphire"
                              )
                          }
                      },
                      "patterns": [
                          {
                              "name": "constant.character.escape.sapphire",
                              "match": "\\\\.|\\{\\{|\\}\\}"
                          },
                          {
                              "name": "meta.interpolation.sapphire",
                              "begin": "\\{",
                              "beginCaptures": {
                                  "0": {
                                      "name": (
                                          "punctuation.section.interpolation"
                                          ".begin.sapphire"
                                      )
                                  }
                              },
                              "end": "\\}",
                              "endCaptures": {
                                  "0": {
                                      "name": (
                                          "punctuation.section.interpolation"
                                          ".end.sapphire"
                                      )
                                  }
                              },
                              "patterns": [
                                  {"include": "#comments"},
                                  {"include": "#interpolation-braces"},
                                  {"include": "#strings"},
                                  {"include": "#numbers"},
                                  {"include": "#keywords"},
                                  {"include": "#types"},
                                  {"include": "#identifiers"}
                              ]
                          }
                      ]
                  },
                  {
                      "name": "string.quoted.double.sapphire",
                      "begin": "\"",
                      "end": "\"",
                      "patterns": [
                          {
                              "name": "constant.character.escape.sapphire",
                              "match": "\\\\."
                          }
                      ]
                  }
              ]
          },
          "interpolation-braces": {
              "begin": "\\{",
              "end": "\\}",
              "patterns": [
                  {"include": "#comments"},
                  {"include": "#interpolation-braces"},
                  {"include": "#strings"},
                  {"include": "#numbers"},
                  {"include": "#keywords"},
                  {"include": "#types"},
                  {"include": "#identifiers"}
              ]
          },
          "numbers": {
              "patterns": [
                  {
                      "name": "constant.numeric.float.sapphire",
                      "match": "\\b[0-9]+\\.[0-9]+\\b"
                  },
                  {
                      "name": "constant.numeric.integer.sapphire",
                      "match": "\\b[0-9]+\\b"
                  }
              ]
          },
          "keywords": {
              "patterns": [
                  {
                      "name": "keyword.control.sapphire",
                      "match": f"\\b({'|'.join(data['control'])})\\b"
                  },
                  {
                      "name": "storage.modifier.sapphire",
                      "match": f"\\b({'|'.join(data['modifiers'])})\\b"
                  },
                  {
                      "name": "constant.language.sapphire",
                      "match": f"\\b({'|'.join(data['constants'])})\\b"
                  }
              ]
          },
          "types": {
              "patterns": [
                  {
                      "name": "support.type.primitive.sapphire",
                      "match": f"\\b({'|'.join(data['types'])})\\b"
                  }
              ]
          },
          "identifiers": {
              "patterns": [
                  {
                      "name": "variable.other.sapphire",
                      "match": "\\b[a-zA-Z_][a-zA-Z0-9_]*\\b"
                  }
              ]
          }
      },
      "scopeName": "source.sp"
  }

  Path(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
  with Path(OUTPUT_FILE).open("w", encoding="utf-8") as f:
    json.dump(tm_grammar, f, indent=2)
    f.write("\n")

  if not quiet:
    print(f"TextMate grammar successfully written to: {OUTPUT_FILE}")


if __name__ == "__main__":  # pragma: no cover
  main()
