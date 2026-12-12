/*
 * Immutable catalog tier backed by SharedRef<T> and observed via WeakRef<T>.
 */

import samples.dungeon_autobattler.types;

export {
  AbilityDef,
  AffixSpec,
  Catalog,
  TooltipCache,
}

// Immutable specification for an active combat skill shared across battles.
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
  // Formats a concise one-line summary for tooltips and combat diagnostics.
  func summary(): String {
    let elem_label = types.element_name(self.element);
    return f"{self.name} [{elem_label}] (pwr {self.base_power}, " +
           f"cost {self.energy_cost})";
  }
}

// Immutable stat-modifier blueprint applied when rolling affixed floor loot.
struct AffixSpec {
  let kind: types.AffixKind;
  let label: String;
  let element: types.Element;
  let atk_bonus: int;
  let def_bonus: int;
  let hp_bonus: int;
  let speed_bonus: int;
}

// Central read-mostly registry holding reference-counted abilities and affixes.
struct Catalog {
  var abilities: [String: SharedRef<AbilityDef>] = {};
  var affixes: [String: SharedRef<AffixSpec>] = {};
}

impl Catalog {
  // Builds the standard Dungeon Squad catalog with all starter skills/affixes.
  static func create_default(): Catalog {
    var instance = Catalog {};
    _register_default_abilities(instance);
    _register_default_affixes(instance);
    return instance;
  }

  // Inserts or replaces a shared ability definition keyed by its string ID.
  var func register_ability(ability: SharedRef<AbilityDef>) {
    let key = ability.id;
    self.abilities[key] = ability.share();
  }

  // Inserts or replaces a shared affix blueprint keyed by its display label.
  var func register_affix(spec: SharedRef<AffixSpec>) {
    let key = types.affix_kind_name(spec.kind);
    self.affixes[key] = spec.share();
  }

  // Returns a new SharedRef handle to a registered ability, or none if absent.
  func get_ability(id: String): SharedRef<AbilityDef>? {
    if let ability ?= self.abilities.get(id) {
      return ability.share();
    }
    return none;
  }

  // Returns a new SharedRef handle to a registered affix, or none if absent.
  func get_affix(label: String): SharedRef<AffixSpec>? {
    if let spec ?= self.affixes.get(label) {
      return spec.share();
    }
    return none;
  }

  // Returns the number of registered abilities.
  func ability_count(): int {
    return self.abilities.size();
  }

  // Returns the number of registered affixes.
  func affix_count(): int {
    return self.affixes.size();
  }
}

// Non-owning UI observer cache holding WeakRef handles to AbilityDef entries
// so tooltips never keep expired catalog definitions alive.
struct TooltipCache {
  var entries: [String: WeakRef<AbilityDef>] = {};
}

impl TooltipCache {
  // Records a weak observer handle for an ability without extending its life.
  var func track(id: String, ability: SharedRef<AbilityDef>) {
    self.entries[id] = ability.downgrade();
  }

  // Formats the ability tooltip if its underlying SharedRef is still alive.
  func format_tooltip(id: String): String? {
    if let weak_ref ?= self.entries.get(id); let ability ?= weak_ref.upgrade() {
      return f"{ability.summary()} - {ability.description}";
    }
    return none;
  }

  // Removes all entries whose observed SharedRef has already been dropped and
  // returns the number of pruned entries.
  var func prune_expired(): int {
    // Collect stale keys first because maps are frozen during key iteration.
    var stale_keys: [String] = [];
    for key in self.entries.keys() {
      if let weak_ref ?= self.entries.get(key) {
        if let _ ?= weak_ref.upgrade() {
          // Entry is still live.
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

  // Returns the number of currently tracked tooltip entries.
  func size(): int {
    return self.entries.size();
  }
}

// Registers the four core hero and boss combat abilities into the catalog.
func _register_default_abilities(var target: Catalog) {
  target.register_ability(SharedRef(AbilityDef {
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

  target.register_ability(SharedRef(AbilityDef {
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

  target.register_ability(SharedRef(AbilityDef {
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

  target.register_ability(SharedRef(AbilityDef {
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
}

// Registers the four equipment affix blueprints rolled in treasure rooms.
func _register_default_affixes(var target: Catalog) {
  target.register_affix(SharedRef(AffixSpec {
    kind = types.AffixKind.Fiery,
    label = "Fiery",
    element = types.Element.Fire,
    atk_bonus = 4,
    def_bonus = 0,
    hp_bonus = 0,
    speed_bonus = 0,
  }));

  target.register_affix(SharedRef(AffixSpec {
    kind = types.AffixKind.Vampiric,
    label = "Vampiric",
    element = types.Element.Shadow,
    atk_bonus = 2,
    def_bonus = 0,
    hp_bonus = 15,
    speed_bonus = 0,
  }));

  target.register_affix(SharedRef(AffixSpec {
    kind = types.AffixKind.Swift,
    label = "Swift",
    element = types.Element.Physical,
    atk_bonus = 1,
    def_bonus = 0,
    hp_bonus = 0,
    speed_bonus = 4,
  }));

  target.register_affix(SharedRef(AffixSpec {
    kind = types.AffixKind.Cursed,
    label = "Cursed",
    element = types.Element.Shadow,
    atk_bonus = 7,
    def_bonus = -2,
    hp_bonus = -10,
    speed_bonus = 1,
  }));
}
