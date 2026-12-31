"""Colocated unit tests for `sapphire.mir.serializer`."""

import unittest

from sapphire.mir import dumps_mir_json, loads_mir_json, program_from_dict
from sapphire.mir.test_fixtures import build_comprehensive_program


class MirSerializerTest(unittest.TestCase):
  def test_full_round_trip(self) -> None:
    prog = build_comprehensive_program()
    raw = dumps_mir_json(prog)
    restored = loads_mir_json(raw)
    self.assertEqual(restored, prog)
    self.assertEqual(dumps_mir_json(restored), raw)

  def test_rejects_non_object_root(self) -> None:
    with self.assertRaises(ValueError):
      loads_mir_json("[]")

  def test_rejects_unknown_discriminants(self) -> None:
    base = {
      "schema_version": "0.1.0",
      "types": [{"kind": "Bogus"}],
      "type_defs": [],
      "globals": [],
      "init_globals": None,
      "functions": [],
      "entry_point": None,
    }
    with self.assertRaises(ValueError):
      program_from_dict(base)

    for field, bad_obj in (
      ("type_defs", [{"id": 0, "name": "X", "kind": {"kind": "Bogus"}}]),
      (
        "globals",
        [
          {
            "id": 0,
            "name": "G",
            "type_id": 0,
            "mutable": False,
            "initializer": {"kind": "Bogus"},
            "span": {},
          }
        ],
      ),
    ):
      bad = dict(base)
      bad["types"] = [{"kind": "Int"}]
      bad[field] = bad_obj
      with self.assertRaises(ValueError):
        program_from_dict(bad)

  def test_rejects_unknown_nested_kinds(self) -> None:
    def _wrap_fn(
      *,
      kind: object = None,
      stmts: object = None,
      term: object = None,
    ) -> dict[str, object]:
      return {
        "schema_version": "0.1.0",
        "types": [{"kind": "Void"}],
        "type_defs": [],
        "globals": [],
        "init_globals": None,
        "functions": [
          {
            "id": 0,
            "name": "f",
            "kind": kind or {"kind": "Normal"},
            "params": [],
            "return_type": 0,
            "locals": [],
            "blocks": [
              {
                "id": 0,
                "statements": stmts or [],
                "terminator": term or {"kind": "Return"},
              }
            ],
            "span": {},
          }
        ],
        "entry_point": None,
      }

    with self.assertRaises(ValueError):
      program_from_dict(_wrap_fn(kind={"kind": "Bogus"}))
    with self.assertRaises(ValueError):
      program_from_dict(_wrap_fn(stmts=[{"kind": "Bogus"}]))
    with self.assertRaises(ValueError):
      program_from_dict(_wrap_fn(term={"kind": "Bogus"}))
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          stmts=[
            {
              "kind": "Assign",
              "lvalue": {"local": 0, "projections": [{"kind": "Bogus"}]},
              "rvalue": {"kind": "NoSuch"},
              "span": {},
            }
          ]
        )
      )
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          stmts=[
            {
              "kind": "Assign",
              "lvalue": {"local": 0, "projections": []},
              "rvalue": {"kind": "Bogus"},
              "span": {},
            }
          ]
        )
      )
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          stmts=[
            {
              "kind": "Assign",
              "lvalue": {"local": 0, "projections": []},
              "rvalue": {"kind": "Use", "operand": {"kind": "Bogus"}},
              "span": {},
            }
          ]
        )
      )
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          stmts=[
            {
              "kind": "Assign",
              "lvalue": {"local": 0, "projections": []},
              "rvalue": {
                "kind": "Aggregate",
                "aggregate_kind": {"kind": "Bogus"},
                "fields": [],
              },
              "span": {},
            }
          ]
        )
      )
    with self.assertRaises(ValueError):
      program_from_dict(
        _wrap_fn(
          term={
            "kind": "Call",
            "callee": {"kind": "Bogus"},
            "args": [],
            "dest": {"local": 0, "projections": []},
            "next_block": 0,
            "span": {},
          }
        )
      )


if __name__ == "__main__":
  unittest.main()
