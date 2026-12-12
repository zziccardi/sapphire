/*
 * Core domain enums and plain value structs for Dungeon Squad.
 */

import std.math;

export {
  AffixKind,
  Coord,
  DamagePacket,
  Element,
  RoomKind,
  Stats,
  UnitClass,
  affix_kind_name,
  element_index,
  element_name,
  room_kind_name,
  unit_class_name,
}

// Damage and resistance affinities shared across abilities, items, and units.
enum Element {
  Physical,
  Fire,
  Frost,
  Shadow,
}

// Playable hero archetypes that determine starting roles and ranges.
enum UnitClass {
  Vanguard,
  Archer,
  Arcanist,
  Cleric,
}

// Encounter categories placed along each floor's branching room DAG.
enum RoomKind {
  Combat,
  Treasure,
  Shrine,
  Boss,
}

// Equipment modifier categories rolled onto floor prototypes in treasure rooms.
enum AffixKind {
  Fiery,
  Vampiric,
  Swift,
  Cursed,
}

// Zero-based grid coordinate on the 6x4 tactical combat board.
struct Coord {
  var col: int = 0;
  var row: int = 0;
}

impl Coord {
  // Returns the Manhattan distance in grid tiles between two board coordinates.
  func manhattan_distance(other: Coord): int {
    return math.abs(self.col - other.col) + math.abs(self.row - other.row);
  }

  // Returns true when both coordinates point to the exact same tile.
  func equals(other: Coord): bool {
    return self.col == other.col && self.row == other.row;
  }
}

// Core combat attributes and clamped elemental resistances for a unit.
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
  // Clamps a resistance percentage into [MIN_RES, MAX_RES] so units cannot
  // become completely immune or take unbounded amplified damage.
  static func clamp_resistance(value: int): int {
    return math.min(math.max(value, Stats.MIN_RES), Stats.MAX_RES);
  }

  // Returns the unit's resistance percentage for a given elemental affinity.
  func resistance_for(element: Element): int {
    return self.resistances[element_index(element)];
  }

  // Updates an elemental resistance while enforcing the global clamp bounds.
  var func set_resistance(element: Element, value: int) {
    let idx = element_index(element);
    self.resistances[idx] = Stats.clamp_resistance(value);
  }

  // Applies elemental resistance scaling to a positive raw damage value,
  // flooring deterministically and guaranteeing at least 1 damage on a hit.
  func effective_damage(raw_amount: int, element: Element): int {
    if raw_amount <= 0 {
      return 0;
    }
    let resistance = self.resistance_for(element);
    let scaled = (raw_amount * (100 - resistance)) / 100;
    let floored = math.floor(scaled) as int;
    return math.max(floored, 1);
  }
}

// Immutable-style payload describing a single incoming damage instance.
struct DamagePacket {
  var amount: int;
  var element: Element = Element.Physical;
  var source_id: int = 0;
  var is_crit: bool = false;
  var lifesteal_pct: int = 0;
}

// Maps an Element enum variant to its fixed [int; 4] resistance slot index.
func element_index(element: Element): int {
  return match element {
    Element.Physical -> 0,
    Element.Fire     -> 1,
    Element.Frost    -> 2,
    Element.Shadow   -> 3,
  };
}

// Returns the human-readable display label for an Element.
func element_name(element: Element): String {
  return match element {
    Element.Physical -> "Physical",
    Element.Fire     -> "Fire",
    Element.Frost    -> "Frost",
    Element.Shadow   -> "Shadow",
  };
}

// Returns the human-readable display label for a UnitClass.
func unit_class_name(unit_class: UnitClass): String {
  return match unit_class {
    UnitClass.Vanguard -> "Vanguard",
    UnitClass.Archer   -> "Archer",
    UnitClass.Arcanist -> "Arcanist",
    UnitClass.Cleric   -> "Cleric",
  };
}

// Returns the human-readable display label for a RoomKind.
func room_kind_name(kind: RoomKind): String {
  return match kind {
    RoomKind.Combat   -> "Combat",
    RoomKind.Treasure -> "Treasure",
    RoomKind.Shrine   -> "Shrine",
    RoomKind.Boss     -> "Boss",
  };
}

// Returns the human-readable display label for an AffixKind.
func affix_kind_name(kind: AffixKind): String {
  return match kind {
    AffixKind.Fiery    -> "Fiery",
    AffixKind.Vampiric -> "Vampiric",
    AffixKind.Swift    -> "Swift",
    AffixKind.Cursed   -> "Cursed",
  };
}
