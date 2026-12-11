/*
 * Immutable catalog tier backed by SharedRef<T> and observed via WeakRef<T>.
 */

import samples.dungeon_autobattler.types as types;

export {
  AbilityDef,
  AffixSpec,
  Catalog,
  TooltipCache,
}

struct AbilityDef {
  let id: String;
  let name: String;
  let element: types.Element;
  let energy_cost: int;
  let base_power: int;
  let range: int;
  let windup_ticks: int;
  let knockback: int;
  let description: String;
}

impl AbilityDef {
  func summary(): String {
    let elem = types.element_name(self.element);
    return f"{self.name} [{elem}] (pwr {self.base_power}, " +
           f"cost {self.energy_cost})";
  }
}

struct AffixSpec {
  let kind: types.AffixKind;
  let label: String;
  let element: types.Element;
  let atk_bonus: int;
  let def_bonus: int;
  let hp_bonus: int;
  let speed_bonus: int;
}

struct Catalog {
  var abilities: [String: SharedRef<AbilityDef>] = {};
  var affixes: [String: SharedRef<AffixSpec>] = {};
}

impl Catalog {
  static func create_default(): Catalog {
    var cat = Catalog {};

    cat.register_ability(SharedRef(AbilityDef {
      id = "shield_bash",
      name = "Shield Bash",
      element = types.Element.Physical,
      energy_cost = 40,
      base_power = 18,
      range = 1,
      windup_ticks = 1,
      knockback = 1,
      description = "Slams an adjacent foe and pushes them back.",
    }));

    cat.register_ability(SharedRef(AbilityDef {
      id = "flame_volley",
      name = "Flame Volley",
      element = types.Element.Fire,
      energy_cost = 50,
      base_power = 24,
      range = 4,
      windup_ticks = 2,
      knockback = 0,
      description = "Launches searing arrows across the board.",
    }));

    cat.register_ability(SharedRef(AbilityDef {
      id = "frost_nova",
      name = "Frost Nova",
      element = types.Element.Frost,
      energy_cost = 55,
      base_power = 22,
      range = 3,
      windup_ticks = 1,
      knockback = 1,
      description = "Shatters nearby foes with chilling force.",
    }));

    cat.register_ability(SharedRef(AbilityDef {
      id = "shadow_bolt",
      name = "Shadow Bolt",
      element = types.Element.Shadow,
      energy_cost = 45,
      base_power = 26,
      range = 4,
      windup_ticks = 1,
      knockback = 0,
      description = "Fires a piercing lance of shadow energy.",
    }));

    cat.register_affix(SharedRef(AffixSpec {
      kind = types.AffixKind.Fiery,
      label = "Fiery",
      element = types.Element.Fire,
      atk_bonus = 4,
      def_bonus = 0,
      hp_bonus = 0,
      speed_bonus = 0,
    }));

    cat.register_affix(SharedRef(AffixSpec {
      kind = types.AffixKind.Vampiric,
      label = "Vampiric",
      element = types.Element.Shadow,
      atk_bonus = 2,
      def_bonus = 0,
      hp_bonus = 15,
      speed_bonus = 0,
    }));

    cat.register_affix(SharedRef(AffixSpec {
      kind = types.AffixKind.Swift,
      label = "Swift",
      element = types.Element.Physical,
      atk_bonus = 1,
      def_bonus = 0,
      hp_bonus = 0,
      speed_bonus = 4,
    }));

    cat.register_affix(SharedRef(AffixSpec {
      kind = types.AffixKind.Cursed,
      label = "Cursed",
      element = types.Element.Shadow,
      atk_bonus = 7,
      def_bonus = -2,
      hp_bonus = -10,
      speed_bonus = 1,
    }));

    return cat;
  }

  var func register_ability(def: SharedRef<AbilityDef>) {
    let key = def.id;
    self.abilities[key] = def.share();
  }

  var func register_affix(spec: SharedRef<AffixSpec>) {
    let key = types.affix_kind_name(spec.kind);
    self.affixes[key] = spec.share();
  }

  func get_ability(id: String): SharedRef<AbilityDef>? {
    if let def ?= self.abilities.get(id) {
      return def.share();
    }
    return none;
  }

  func get_affix(label: String): SharedRef<AffixSpec>? {
    if let spec ?= self.affixes.get(label) {
      return spec.share();
    }
    return none;
  }

  func ability_count(): int {
    return self.abilities.size();
  }

  func affix_count(): int {
    return self.affixes.size();
  }
}

struct TooltipCache {
  var entries: [String: WeakRef<AbilityDef>] = {};
}

impl TooltipCache {
  var func track(id: String, def: SharedRef<AbilityDef>) {
    self.entries[id] = def.downgrade();
  }

  func format_tooltip(id: String): String? {
    if let weak ?= self.entries.get(id) {
      if let def ?= weak.upgrade() {
        return f"{def.summary()} - {def.description}";
      }
    }
    return none;
  }

  var func prune_expired(): int {
    var stale_keys: [String] = [];
    for key in self.entries.keys() {
      if let weak ?= self.entries.get(key) {
        if let _ ?= weak.upgrade() {
          // Still alive.
        } else {
          stale_keys.push(key);
        }
      }
    }
    for key in stale_keys {
      self.entries.remove(key);
    }
    return stale_keys.size();
  }

  func size(): int {
    return self.entries.size();
  }
}
