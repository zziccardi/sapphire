/*
 * Squad composition via vtable-free multi-parent static delegation
 * (Hero: CombatUnit, EquipmentSlots) and the behavioral Combatant trait.
 */

import std.math as math;
import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.items as items;

export {
  Combatant,
  CombatUnit,
  EquipmentSlots,
  Hero,
  create_default_squad,
  create_enemy_unit,
  unit_summary,
}

trait Combatant {
  func get_hp(): int;
  func get_base_attack(): int;

  func is_alive(): bool {
    return self.get_hp() > 0;
  }

  func effective_attack(): int {
    return self.get_base_attack();
  }
}

struct CombatUnit {
  var unit_id: int;
  var name: String;
  var team: int;
  var pos: types.Coord;
  var stats: types.Stats;
  var energy: int;
  var ability_id: String;
}

impl Combatant for CombatUnit {
  func get_hp(): int {
    return self.stats.hp;
  }

  func get_base_attack(): int {
    return self.stats.atk;
  }
}

impl CombatUnit {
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

  var func take_damage(pkt: types.DamagePacket): int {
    let mitigated = math.max(pkt.amount - self.stats.defense, 1);
    let final_dmg = self.stats.effective_damage(mitigated, pkt.element);
    let before = self.stats.hp;
    self.stats.hp = math.max(self.stats.hp - final_dmg, 0);
    return before - self.stats.hp;
  }

  var func heal(amount: int): int {
    if amount <= 0 || self.stats.hp <= 0 {
      return 0;
    }
    let before = self.stats.hp;
    self.stats.hp = math.min(self.stats.hp + amount, self.stats.max_hp);
    return self.stats.hp - before;
  }

  var func gain_energy(amount: int) {
    if amount <= 0 {
      return;
    }
    self.energy = math.min(self.energy + amount, self.stats.max_energy);
  }

  var func spend_energy(cost: int): bool {
    if self.energy < cost {
      return false;
    }
    self.energy -= cost;
    return true;
  }

  var func reset_energy() {
    self.energy = 0;
  }

  var func sync_hp(new_hp: int) {
    self.stats.hp = math.min(math.max(new_hp, 0), self.stats.max_hp);
  }

  var func move_to(next_pos: types.Coord) {
    self.pos = copy next_pos;
  }
}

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

  func total_atk_bonus(): int {
    return self.weapon_atk;
  }

  func total_def_bonus(): int {
    return self.armor_def;
  }

  func equipment_summary(): String {
    return f"W:{self.weapon_name}(+{self.weapon_atk}) " +
           f"A:{self.armor_name}(+{self.armor_def})";
  }
}

struct Hero: CombatUnit, EquipmentSlots {
  var unit_class: types.UnitClass;
  var attack_range: int;
}

impl Combatant for Hero {
  func effective_attack(): int {
    return CombatUnit.effective_attack(self) + self.total_atk_bonus();
  }
}

impl Hero {
  func __init__(unit_id: int, name: String, unit_class: types.UnitClass,
                pos: types.Coord, stats: types.Stats, ability_id: String,
                attack_range: int = 1):
      CombatUnit(unit_id, name, 0, pos, stats, ability_id),
      EquipmentSlots("Training Blade", "Cloth Vest") {
    self.unit_class = unit_class;
    self.attack_range = attack_range;
  }

  // Qualified ancestor static dispatch into CombatUnit.take_damage after
  // factoring in equipped armor defense.
  var func take_damage(pkt: types.DamagePacket): int {
    let reduced = math.max(pkt.amount - self.total_def_bonus(), 1);
    let adjusted = types.DamagePacket {
      amount = reduced,
      element = pkt.element,
      source_id = pkt.source_id,
      is_crit = pkt.is_crit,
      lifesteal_pct = pkt.lifesteal_pct,
    };
    return CombatUnit.take_damage(self, adjusted);
  }

  var func apply_armor_hp_bonus() {
    if self.armor_hp > 0 {
      self.stats.max_hp += self.armor_hp;
      self.stats.hp = math.min(self.stats.hp + self.armor_hp,
                               self.stats.max_hp);
    }
  }
}

func unit_summary(c: Combatant): String {
  let state = "ALIVE";
  if !c.is_alive() {
    return f"DEAD(atk={c.effective_attack()})";
  }
  return f"{state}(hp={c.get_hp()}, atk={c.effective_attack()})";
}

func create_default_squad(): [Hero] {
  var squad: [Hero] = [];

  var vanguard_stats = types.Stats {
    hp = 110, max_hp = 110, atk = 12, defense = 6, speed = 9,
  };
  vanguard_stats.set_resistance(types.Element.Physical, 15);
  squad.push(Hero(
    unit_id = 1,
    name = "Alden",
    unit_class = types.UnitClass.Vanguard,
    pos = types.Coord { x = 1, y = 1 },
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
    pos = types.Coord { x = 0, y = 0 },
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
    name = "Soren",
    unit_class = types.UnitClass.Arcanist,
    pos = types.Coord { x = 0, y = 3 },
    stats = arcanist_stats,
    ability_id = "frost_nova",
    attack_range = 3
  ));

  return squad;
}

func create_enemy_unit(unit_id: int, tpl: items.EnemyTemplate,
                       pos: types.Coord): CombatUnit {
  var st = types.Stats {
    hp = tpl.hp,
    max_hp = tpl.hp,
    atk = tpl.atk,
    defense = tpl.defense,
    speed = tpl.speed,
  };
  st.set_resistance(tpl.element, 15);
  return CombatUnit(
    unit_id = unit_id,
    name = tpl.name,
    team = 1,
    pos = pos,
    stats = st,
    ability_id = tpl.ability_id
  );
}
