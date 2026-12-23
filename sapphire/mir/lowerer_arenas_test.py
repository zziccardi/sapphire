"""Colocated unit tests for Phase 5C arenas, protos, clone, and struct `==`."""

from __future__ import annotations

import unittest

from sapphire.mir import assert_valid_mir, lower_source
from sapphire.mir.schema import (
  AssignStmt,
  CallTerm,
  CloneProtoRvalue,
  IntrinsicCallee,
  ProtoDef,
)


class LowererArenasTest(unittest.TestCase):
  def test_arena_proto_clone_optional_chaining_and_struct_eq(self) -> None:
    src = """
    struct Vec2 {
      var x: int;
      var y: int;
    }

    struct Bag {
      var tag: String;
      var nums: [int];
      var pos: Vec2;
    }

    proto Unit {
      var hp: int = 10;
      var pos: Vec2 = Vec2 { x = 1, y = 2 };
    }

    proto Hero : Unit {
      var bag: Bag = Bag { tag = "ok", nums = [1, 2], pos = Vec2 { x = 3, y = 4 } };
    }

    impl Hero {
      func read_hp(): int {
        return self.hp;
      }
    }

    func make_hero(var arena: Arena): Hero {
      return Hero { hp = 25 } in arena;
    }

    func exercise(): int {
      var a = Arena();
      var base = Hero { hp = 50 } in a;
      var child = clone base {
        self.hp = 60;
      } in a;
      let same_pos = child.pos == base.pos;
      let diff_bag = child.bag != base.bag;
      let opt_v1: Vec2? = Vec2 { x = 1, y = 2 };
      let opt_v2: Vec2? = Vec2 { x = 1, y = 2 };
      let opt_eq = opt_v1 == opt_v2;
      let par_hp = child.__proto__?.hp ?? 0;
      let grand = child.__proto__?.__proto__;
      let opt_h: Hero? = child;
      let m_hp = opt_h?.read_hp() ?? 0;
      let rval_hp = make_hero(a).hp;
      let rval_par = make_hero(a).__proto__;
      child.pos.x = 99;
      if same_pos && !diff_bag && opt_eq && grand == none && rval_par == none {
        return par_hp + m_hp + rval_hp;
      }
      return 0;
    }
    """
    program = lower_source(src)
    assert_valid_mir(program)

    proto_defs = [
      td for td in program.type_defs if isinstance(td.kind, ProtoDef)
    ]
    self.assertGreaterEqual(len(proto_defs), 2)
    hero_def = next(td for td in proto_defs if td.name == "Hero")
    assert isinstance(hero_def.kind, ProtoDef)
    self.assertIsNotNone(hero_def.kind.parent)

    fn = next(f for f in program.functions if f.name == "exercise")
    intrinsics = {
      bb.terminator.callee.name
      for bb in fn.blocks
      if isinstance(bb.terminator, CallTerm)
      and isinstance(bb.terminator.callee, IntrinsicCallee)
    }
    self.assertTrue(
      {
        "ArenaInit",
        "ProtoAlloc",
        "ProtoFieldPtr",
        "ProtoFieldPtrMut",
        "ProtoSetField",
        "ProtoGetParent",
      }.issubset(intrinsics)
    )
    has_clone = any(
      isinstance(st, AssignStmt) and isinstance(st.rvalue, CloneProtoRvalue)
      for bb in fn.blocks
      for st in bb.statements
    )
    self.assertTrue(has_clone)


if __name__ == "__main__":
  unittest.main()
