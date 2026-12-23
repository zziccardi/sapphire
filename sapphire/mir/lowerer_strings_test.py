"""Colocated unit tests for Phase 4A String and string-backed enum lowering."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sapphire.mir import (
  MirProgram,
  dumps_mir_json,
  lower_source,
  print_mir,
  verify_mir,
)
from tools.diff_compiler import resolve_native_binary


class MirStringsLowererTest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary()

  def _assert_python_and_rust_parity(self, program: MirProgram) -> str:
    import subprocess

    errors = verify_mir(program)
    self.assertEqual(errors, [], msg=f"Python MIR verifier failed: {errors}")
    py_text = print_mir(program)
    with tempfile.TemporaryDirectory() as tmpdir:
      smir_path = Path(tmpdir) / "strings.smir.json"
      smir_path.write_text(dumps_mir_json(program), encoding="utf-8")
      proc = subprocess.run(
        [self.native_bin, "print", str(smir_path)],
        capture_output=True,
        text=True,
      )
      self.assertEqual(proc.returncode, 0, msg=proc.stderr)
      self.assertEqual(proc.stdout, py_text)
    return py_text

  def test_strings_fstrings_methods_and_compound_concat(self) -> None:
    src = """
    let GREETING: String = "hi" + "!";

    struct Note {
      var text: String;
    }

    func demo(name: String): String {
      var buf = Note { text = f"Hello, {name} ({42}, {true}, {1.5})" };
      buf.text += "!";
      let same = buf.text == GREETING;
      let ordered = name < "z";
      let sz = name.size();
      let empty = name.empty();
      let has = name.contains("a");
      let sw = name.starts_with("A") && name.ends_with("z");
      let up = name.upper().lower().strip().strip("!");
      let sl = up.slice(0, 2);
      let pos = up.find("a", start = 0, reverse = true) ?? -1;
      let parsed_i = "0x1f".to_int(radix = 16) ?? 0;
      let parsed_f = "3.5".to_float() ?? 0.0;
      let parsed_b = "true".to_bool() ?? false;
      print(String.from(sz + pos + parsed_i));
      if same || ordered || empty || has || sw || parsed_b || parsed_f > 0.0 {
        return sl + buf.text;
      }
      return GREETING;
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("func demo(_1: borrow String): String", text)
    self.assertIn("@intrinsic(StringConcat)", text)
    self.assertIn("@intrinsic(FormatValue)", text)
    self.assertIn("@intrinsic(String.eq)", text)
    self.assertIn("@intrinsic(String.cmp)", text)
    self.assertIn("@intrinsic(String.starts_with)", text)
    self.assertIn("@intrinsic(String.ends_with)", text)
    self.assertIn("@intrinsic(String.find)", text)
    self.assertIn("@intrinsic(String.to_int)", text)
    self.assertIn("@intrinsic(Print)", text)

  def test_string_backed_enums_enum_from_and_string_match(self) -> None:
    src = """
    enum Color {
      Red = "red",
      Green = "green",
      Auto,
    }

    enum Level {
      Low = 10,
      High = 20,
    }

    func classify(c: Color, raw: String): int {
      let s = c as String;
      let from_v = Color.from("red");
      let from_l = Level.from(10);
      let from_n = Level.from("High");
      let ok = from_v == Color.Red && from_l == Level.Low
        && from_n == Level.High;
      let code = match raw {
        "a", "b" -> 1,
        ... -> 2,
      };
      let ccode = match c {
        Color.Red -> 10,
        Color.Green -> 20,
        Color.Auto -> 30,
      };
      return (ok ? code : 0) + ccode + s.size();
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn('enum Color: String', text)
    self.assertIn('Auto = "Auto"', text)
    self.assertIn("@intrinsic(String.eq)", text)


if __name__ == "__main__":
  unittest.main()
