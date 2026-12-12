/*
 * Squad composition via vtable-free multi-parent static delegation
 * (Hero: CombatUnit, EquipmentSlots) and the behavioral Combatant trait.
 */

import std.math;

import samples.dungeon_autobattler.items;
import samples.dungeon_autobattler.types;

export {
  CombatUnit,
  Combatant,
  EquipmentSlots,
  Hero,
  create_default_squad,
  create_enemy_unit,
  unit_summary,
}

// Polymorphic combat interface shared by heroes and enemies without vtables.
trait Combatant {
  func get_hp(): int;
  func get_base_attack(): int;

  // Returns true while the combatant has positive health remaining.
  func is_alive(): bool {
    return self.get_hp() > 0;
  }

  // Returns total attack power; Hero overrides this to add equipped weapon ATK.
  func effective_attack(): int {
    return self.get_base_attack();
  }
}

// Base combat actor holding identity, board position, stats, and skill energy.
struct CombatUnit {
  var unit_id: int;
  var name: String;
  var team: int;
  var pos: types.Coord;
  var stats: types.Stats;
  var energy: int;
  var ability_id: String;
}

impl CombatUnit {
  // Initializes a combat unit with copied position and stats at zero energy.
  func __init__(unit_id: int, name: String, team: int, pos: types.Coord,
                stats: types.Stats, ability_id: String = "shield_bash") {
    self.unit_id = unit_id;
    self.name = name;
    self.team = team;
    self.pos = copy pos;
    self.stats = copy stats;
    self.energy = 0;
    self.ability_id = ability_id;
  }

  // Mitigates incoming damage by defense and elemental resistance, clamps HP at
  // zero, and returns the actual HP lost.
  var func take_damage(packet: types.DamagePacket): int {
    let mitigated = math.max(packet.amount - self.stats.defense, 1);
    let final_dmg = self.stats.effective_damage(mitigated, packet.element);
    let hp_before = self.stats.hp;
    self.stats.hp = math.max(self.stats.hp - final_dmg, 0);
    return hp_before - self.stats.hp;
  }

  // Restores HP on a living unit up to max_hp and returns the amount healed.
  var func heal(amount: int): int {
    if amount <= 0 || self.stats.hp <= 0 {
      return 0;
    }
    let hp_before = self.stats.hp;
    self.stats.hp = math.min(self.stats.hp + amount, self.stats.max_hp);
    return self.stats.hp - hp_before;
  }

  // Adds positive energy capped at the unit's max_energy ceiling.
  var func gain_energy(amount: int) {
    if amount <= 0 {
      return;
    }
    self.energy = math.min(self.energy + amount, self.stats.max_energy);
  }

  // Deducts `cost` energy when available and returns whether it succeeded.
  var func spend_energy(cost: int): bool {
    if self.energy < cost {
      return false;
    }
    self.energy -= cost;
    return true;
  }

  // Resets accumulated skill energy between room encounters.
  var func reset_energy() {
    self.energy = 0;
  }

  // Synchronizes persistent squad HP after an encounter within [0, max_hp].
  var func sync_hp(new_hp: int) {
    self.stats.hp = math.min(math.max(new_hp, 0), self.stats.max_hp);
  }

  // Updates the unit's current board coordinate.
  var func move_to(next_pos: types.Coord) {
    self.pos = copy next_pos;
  }
}

impl Combatant for CombatUnit {
  func get_hp(): int {
    return self.stats.hp;
  }

  func get_base_attack(): int {
    return self.stats.atk;
  }
}

// Equipped weapon and armor state composed statically into Hero.
struct EquipmentSlots {
  var weapon_name: String;
  var armor_name: String;
  var weapon_atk: int;
  var armor_def: int;
  var armor_hp: int;
  var gear_speed: int;
  var weapon_element: types.Element;
}

impl EquipmentSlots {
  // Initializes starter gear with zero bonuses and Physical weapon element.
  func __init__(weapon_name: String = "Fists",
                armor_name: String = "Tunic") {
    self.weapon_name = weapon_name;
    self.armor_name = armor_name;
    self.weapon_atk = 0;
    self.armor_def = 0;
    self.armor_hp = 0;
    self.gear_speed = 0;
    self.weapon_element = types.Element.Physical;
  }

  // Snapshots a floor-scoped ItemTemplate prototype's effective fields onto the
  // hero so equipped bonuses survive after the floor's Arena is torn down.
  var func equip_from_template(item: items.ItemTemplate) {
    if item.slot == "weapon" {
      self.weapon_name = f"{item.affix_label} {item.name}";
      self.weapon_atk = item.atk_bonus;
      self.weapon_element = item.element;
      self.gear_speed = item.speed_bonus;
    } else {
      self.armor_name = f"{item.affix_label} {item.name}";
      self.armor_def = item.def_bonus;
      self.armor_hp = item.hp_bonus;
    }
  }

  // Returns total attack bonus contributed by equipped gear.
  func total_atk_bonus(): int {
    return self.weapon_atk;
  }

  // Returns total flat defense bonus contributed by equipped armor.
  func total_def_bonus(): int {
    return self.armor_def;
  }

  // Formats equipped weapon and armor bonuses for status displays.
  func equipment_summary(): String {
    return f"W:{self.weapon_name}(+{self.weapon_atk}) " +
           f"A:{self.armor_name}(+{self.armor_def})";
  }
}

// Player party member combining CombatUnit and EquipmentSlots via static
// multi-parent delegation with zero vtable overhead.
struct Hero: CombatUnit, EquipmentSlots {
  var unit_class: types.UnitClass;
  var attack_range: int;
}

impl Hero {
  // Constructs a hero on team 0 with starter training gear.
  func __init__(unit_id: int, name: String, unit_class: types.UnitClass,
                pos: types.Coord, stats: types.Stats, ability_id: String,
                attack_range: int = 1):
      CombatUnit(unit_id, name, 0, pos, stats, ability_id),
      EquipmentSlots("Training Blade", "Cloth Vest") {
    self.unit_class = unit_class;
    self.attack_range = attack_range;
  }

  // Applies equipped armor defense before forwarding via qualified ancestor
  // static dispatch into CombatUnit.take_damage.
  var func take_damage(packet: types.DamagePacket): int {
    let reduced = math.max(packet.amount - self.total_def_bonus(), 1);
    let adjusted = types.DamagePacket {
      amount = reduced,
      element = packet.element,
      source_id = packet.source_id,
      is_crit = packet.is_crit,
      lifesteal_pct = packet.lifesteal_pct,
    };
    return CombatUnit.take_damage(self, adjusted);
  }

  // Adds equipped armor's max HP bonus to the hero's health pool.
  var func apply_armor_hp_bonus() {
    if self.armor_hp > 0 {
      self.stats.max_hp += self.armor_hp;
      self.stats.hp = math.min(self.stats.hp + self.armor_hp,
                               self.stats.max_hp);
    }
  }
}

impl Combatant for Hero {
  // Uses qualified ancestor dispatch to avoid infinite self-recursion on the
  // overridden trait method.
  func effective_attack(): int {
    return CombatUnit.effective_attack(self) + self.total_atk_bonus();
  }
}

// Formats a concise status tag for any Combatant implementation.
func unit_summary(combatant: Combatant): String {
  if !combatant.is_alive() {
    return f"DEAD(atk={combatant.effective_attack()})";
  }
  return f"ALIVE(hp={combatant.get_hp()}, atk={combatant.effective_attack()})";
}

// Creates the starter three-hero expedition squad (Vanguard, Archer, Arcanist).
func create_default_squad(): [Hero] {
  var squad: [Hero] = [];

  var vanguard_stats = types.Stats {
    hp = 110, max_hp = 110, atk = 12, defense = 6, speed = 9,
  };
  vanguard_stats.set_resistance(types.Element.Physical, 15);
  squad.push(Hero(
    unit_id = 1,
    name = "Gavin",
    unit_class = types.UnitClass.Vanguard,
    pos = types.Coord { col = 1, row = 1 },
    stats = vanguard_stats,
    ability_id = "shield_bash",
    attack_range = 1
  ));

  var archer_stats = types.Stats {
    hp = 78, max_hp = 78, atk = 14, defense = 3, speed = 13,
  };
  archer_stats.set_resistance(types.Element.Fire, 10);
  squad.push(Hero(
    unit_id = 2,
    name = "Lyra",
    unit_class = types.UnitClass.Archer,
    pos = types.Coord { col = 0, row = 0 },
    stats = archer_stats,
    ability_id = "flame_volley",
    attack_range = 3
  ));

  var arcanist_stats = types.Stats {
    hp = 72, max_hp = 72, atk = 15, defense = 2, speed = 11,
  };
  arcanist_stats.set_resistance(types.Element.Frost, 20);
  squad.push(Hero(
    unit_id = 3,
    name = "Devon",
    unit_class = types.UnitClass.Arcanist,
    pos = types.Coord { col = 0, row = 3 },
    stats = arcanist_stats,
    ability_id = "frost_nova",
    attack_range = 3
  ));

  return squad;
}

// Materializes a stack-owned enemy CombatUnit (team 1) from a floor prototype.
func create_enemy_unit(unit_id: int, template: items.EnemyTemplate,
                       pos: types.Coord): CombatUnit {
  var stats = types.Stats {
    hp = template.hp,
    max_hp = template.hp,
    atk = template.atk,
    defense = template.defense,
    speed = template.speed,
  };
  stats.set_resistance(template.element, 15);
  return CombatUnit(
    unit_id = unit_id,
    name = template.name,
    team = 1,
    pos = pos,
    stats = stats,
    ability_id = template.ability_id
  );
}
