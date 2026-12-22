"""Colocated unit tests for `sapphire.mir.schema`."""

import unittest

from sapphire.mir import (
  KNOWN_INTRINSICS,
  MIR_SCHEMA_VERSION,
  BinOp,
  IntType,
  LocalDecl,
  Lvalue,
  MirProgram,
  MirSpan,
  ReceiverKind,
  UnOp,
)


class MirSchemaTest(unittest.TestCase):
  def test_schema_version_is_semver(self) -> None:
    parts = MIR_SCHEMA_VERSION.split(".")
    self.assertEqual(len(parts), 3)
    for part in parts:
      self.assertTrue(part.isdigit())

  def test_known_intrinsics_use_init_naming(self) -> None:
    for name in (
      "Array.init",
      "Array.from_fixed",
      "Map.init",
      "ArenaInit",
      "RefInit",
      "SharedRefInit",
      "ProtoGetParent",
      "String.eq",
      "StdMath.sqrt",
    ):
      self.assertIn(name, KNOWN_INTRINSICS)
    self.assertNotIn("RefNew", KNOWN_INTRINSICS)
    self.assertNotIn("SharedRefNew", KNOWN_INTRINSICS)
    self.assertNotIn("ArenaNew", KNOWN_INTRINSICS)

  def test_enums_and_defaults(self) -> None:
    self.assertEqual(ReceiverKind.MUTABLE.value, "Mutable")
    self.assertEqual(BinOp.ADD.value, "Add")
    self.assertEqual(UnOp.NOT.value, "Not")
    prog = MirProgram()
    self.assertEqual(prog.schema_version, MIR_SCHEMA_VERSION)
    self.assertEqual(prog.types, ())
    self.assertIsNone(prog.entry_point)
    span = MirSpan()
    self.assertEqual(span.file, "")
    loc = LocalDecl(id=0, name=None, type_id=0)
    self.assertFalse(loc.mutable)
    self.assertEqual(Lvalue(local=0).projections, ())
    self.assertEqual(IntType(), IntType())


if __name__ == "__main__":
  unittest.main()
