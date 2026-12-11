/*
 * Floor-tier Arena-backed prototypes (ItemTemplate, EnemyTemplate) with
 * Copy-on-Write affix cloning and shrine mutation helpers.
 */

import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.catalog as catalog;
import samples.dungeon_autobattler.rng as rng_mod;

export {
  Inspectable,
  ItemTemplate,
  EnemyTemplate,
  inspect_summary,
  apply_shrine_blessing,
  apply_shrine_armor_temper,
  apply_shrine_curse,
  roll_affix_item,
}

@arena_safe
trait Inspectable {
  func label(): String;
  func summary(): String {
    return f"[{self.label()}]";
  }
}

proto ItemTemplate {
  var name: String = "Iron Blade";
  var slot: String = "weapon";
  var atk_bonus: int = 4;
  var def_bonus: int = 0;
  var hp_bonus: int = 0;
  var speed_bonus: int = 0;
  var element: types.Element = types.Element.Physical;
  var affix_label: String = "Plain";
}

impl Inspectable for ItemTemplate {
  func label(): String {
    let elem = types.element_name(self.element);
    return f"{self.affix_label} {self.name} ({elem})";
  }
}

impl ItemTemplate {
  static func create_weapon(name: String, atk: int,
                            var arena: Arena): ItemTemplate {
    return ItemTemplate {
      name = name,
      slot = "weapon",
      atk_bonus = atk,
      def_bonus = 0,
      hp_bonus = 0,
      speed_bonus = 0,
      element = types.Element.Physical,
      affix_label = "Plain",
    } in arena;
  }

  static func create_armor(name: String, defense: int, hp: int,
                           var arena: Arena): ItemTemplate {
    return ItemTemplate {
      name = name,
      slot = "armor",
      atk_bonus = 0,
      def_bonus = defense,
      hp_bonus = hp,
      speed_bonus = 0,
      element = types.Element.Physical,
      affix_label = "Plain",
    } in arena;
  }

  // Clones a base item and overrides only the fields modified by the affix so
  // untouched fields continue delegating live updates from the base prototype.
  static func clone_with_affix(base: ItemTemplate,
                               spec: SharedRef<catalog.AffixSpec>,
                               var arena: Arena): ItemTemplate {
    var item = clone base {
      self.affix_label = spec.label;
      self.element = spec.element;
    } in arena;

    if spec.atk_bonus != 0 {
      item.atk_bonus = base.atk_bonus + spec.atk_bonus;
    }
    if spec.def_bonus != 0 {
      item.def_bonus = base.def_bonus + spec.def_bonus;
    }
    if spec.hp_bonus != 0 {
      item.hp_bonus = base.hp_bonus + spec.hp_bonus;
    }
    if spec.speed_bonus != 0 {
      item.speed_bonus = base.speed_bonus + spec.speed_bonus;
    }
    return item;
  }
}

proto EnemyTemplate {
  var name: String = "Goblin";
  var hp: int = 45;
  var atk: int = 9;
  var defense: int = 3;
  var speed: int = 10;
  var element: types.Element = types.Element.Physical;
  var ability_id: String = "shield_bash";
}

impl Inspectable for EnemyTemplate {
  func label(): String {
    let elem = types.element_name(self.element);
    return f"{self.name} [{elem}] HP:{self.hp} ATK:{self.atk}";
  }
}

impl EnemyTemplate {
  static func create_archetype(floor_level: int, is_boss: bool,
                               var arena: Arena): EnemyTemplate {
    if is_boss {
      return EnemyTemplate {
        name = f"Floor {floor_level} Warden",
        hp = 90 + floor_level * 25,
        atk = 14 + floor_level * 3,
        defense = 6 + floor_level,
        speed = 11 + floor_level,
        element = types.Element.Shadow,
        ability_id = "shadow_bolt",
      } in arena;
    }
    return EnemyTemplate {
      name = f"Crypt Raider L{floor_level}",
      hp = 42 + floor_level * 12,
      atk = 9 + floor_level * 2,
      defense = 3 + floor_level,
      speed = 9 + floor_level,
      element = types.Element.Physical,
      ability_id = "shield_bash",
    } in arena;
  }

  static func spawn_variant(base: EnemyTemplate, name: String,
                            hp_delta: int, var arena: Arena): EnemyTemplate {
    var spawned = clone base {
      self.name = name;
    } in arena;
    if hp_delta != 0 {
      spawned.hp = base.hp + hp_delta;
    }
    return spawned;
  }
}

func inspect_summary(item: Inspectable): String {
  return item.summary();
}

func apply_shrine_blessing(var base: ItemTemplate, atk_delta: int,
                           new_elem: types.Element) {
  base.atk_bonus += atk_delta;
  base.element = new_elem;
}

func apply_shrine_armor_temper(var base: ItemTemplate, def_delta: int) {
  base.def_bonus += def_delta;
}

func apply_shrine_curse(var base: EnemyTemplate, atk_delta: int,
                        def_delta: int) {
  base.atk += atk_delta;
  base.defense += def_delta;
}

func roll_affix_item(base: ItemTemplate, cat: catalog.Catalog,
                     var rng: rng_mod.Rng, var arena: Arena): ItemTemplate {
  let roll = rng.range_int(0, 3);
  let affix_key = match roll {
    0   -> "Fiery",
    1   -> "Vampiric",
    2   -> "Swift",
    ... -> "Cursed",
  };
  if let spec ?= cat.get_affix(affix_key) {
    return ItemTemplate.clone_with_affix(base, spec, arena);
  }
  return clone base {} in arena;
}
