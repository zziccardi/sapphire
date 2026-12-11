/*
 * Core domain enums and plain value structs for Dungeon Squad.
 */

import std.math as math;

export {
  Element,
  UnitClass,
  RoomKind,
  AffixKind,
  Coord,
  Stats,
  DamagePacket,
  element_index,
  element_name,
  unit_class_name,
  room_kind_name,
  affix_kind_name,
}

enum Element {
  Physical,
  Fire,
  Frost,
  Shadow,
}

enum UnitClass {
  Vanguard,
  Archer,
  Arcanist,
  Cleric,
}

enum RoomKind {
  Combat,
  Treasure,
  Shrine,
  Boss,
}

enum AffixKind {
  Fiery,
  Vampiric,
  Swift,
  Cursed,
}

func element_index(elem: Element): int {
  return match elem {
    Element.Physical -> 0,
    Element.Fire     -> 1,
    Element.Frost    -> 2,
    Element.Shadow   -> 3,
  };
}

func element_name(elem: Element): String {
  return match elem {
    Element.Physical -> "Physical",
    Element.Fire     -> "Fire",
    Element.Frost    -> "Frost",
    Element.Shadow   -> "Shadow",
  };
}

func unit_class_name(cls: UnitClass): String {
  return match cls {
    UnitClass.Vanguard -> "Vanguard",
    UnitClass.Archer   -> "Archer",
    UnitClass.Arcanist -> "Arcanist",
    UnitClass.Cleric   -> "Cleric",
  };
}

func room_kind_name(kind: RoomKind): String {
  return match kind {
    RoomKind.Combat   -> "Combat",
    RoomKind.Treasure -> "Treasure",
    RoomKind.Shrine   -> "Shrine",
    RoomKind.Boss     -> "Boss",
  };
}

func affix_kind_name(kind: AffixKind): String {
  return match kind {
    AffixKind.Fiery    -> "Fiery",
    AffixKind.Vampiric -> "Vampiric",
    AffixKind.Swift    -> "Swift",
    AffixKind.Cursed   -> "Cursed",
  };
}

struct Coord {
  var x: int = 0;
  var y: int = 0;
}

impl Coord {
  func manhattan_distance(other: Coord): int {
    return math.abs(self.x - other.x) + math.abs(self.y - other.y);
  }

  func equals(other: Coord): bool {
    return self.x == other.x && self.y == other.y;
  }
}

struct Stats {
  static let MIN_STAT: int = 0;
  static let MIN_RES: int = -50;
  static let MAX_RES: int = 75;
  static let DEFAULT_MAX_ENERGY: int = 100;

  var hp: int = 100;
  var max_hp: int = 100;
  var atk: int = 10;
  var defense: int = 5;
  var speed: int = 10;
  var max_energy: int = Stats.DEFAULT_MAX_ENERGY;
  // Indexed by element_index(Element): [Physical, Fire, Frost, Shadow].
  var resistances: [int; 4] = [0, 0, 0, 0];
}

impl Stats {
  static func clamp_resistance(value: int): int {
    return math.min(math.max(value, Stats.MIN_RES), Stats.MAX_RES);
  }

  func resistance_for(elem: Element): int {
    return self.resistances[element_index(elem)];
  }

  var func set_resistance(elem: Element, value: int) {
    let idx = element_index(elem);
    self.resistances[idx] = Stats.clamp_resistance(value);
  }

  func effective_damage(raw_amount: int, elem: Element): int {
    if raw_amount <= 0 {
      return 0;
    }
    let res = self.resistance_for(elem);
    let scaled = (raw_amount * (100 - res)) / 100;
    let floored = math.floor(scaled) as int;
    return math.max(floored, 1);
  }
}

struct DamagePacket {
  var amount: int;
  var element: Element = Element.Physical;
  var source_id: int = 0;
  var is_crit: bool = false;
  var lifesteal_pct: int = 0;
}
