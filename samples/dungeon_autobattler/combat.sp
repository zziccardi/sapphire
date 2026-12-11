/*
 * Deterministic tactical auto-battle engine, Ref<BehaviorNode> AI decision
 * trees, and stackless Coroutine<CombatEvent> multi-phase skill generators.
 */

import std.math as math;
import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.rng as rng_mod;
import samples.dungeon_autobattler.catalog as catalog;
import samples.dungeon_autobattler.units as units;
import samples.dungeon_autobattler.grid as grid_mod;

export {
  ActionKind,
  NodeKind,
  BehaviorNode,
  EventKind,
  CombatEvent,
  BattleOutcome,
  BattleEngine,
  build_default_ai,
  evaluate_behavior,
  run_skill_sequence,
  event_kind_name,
}

enum ActionKind {
  Advance,
  BasicAttack,
  CastSkill,
}

enum NodeKind {
  CheckInRange,
  CheckEnergy,
  LeafAction,
}

struct BehaviorNode {
  var kind: NodeKind;
  var threshold: int = 0;
  var action: ActionKind = ActionKind.Advance;
  var on_true: Ref<BehaviorNode>? = none;
  var on_false: Ref<BehaviorNode>? = none;
}

func build_default_ai(skill_cost: int): Ref<BehaviorNode> {
  var cast_leaf = Ref(BehaviorNode {
    kind = NodeKind.LeafAction,
    action = ActionKind.CastSkill,
  });
  var attack_leaf = Ref(BehaviorNode {
    kind = NodeKind.LeafAction,
    action = ActionKind.BasicAttack,
  });
  var advance_leaf = Ref(BehaviorNode {
    kind = NodeKind.LeafAction,
    action = ActionKind.Advance,
  });
  var energy_check = Ref(BehaviorNode {
    kind = NodeKind.CheckEnergy,
    threshold = skill_cost,
    on_true = move cast_leaf,
    on_false = move attack_leaf,
  });
  return Ref(BehaviorNode {
    kind = NodeKind.CheckInRange,
    on_true = move energy_check,
    on_false = move advance_leaf,
  });
}

func evaluate_behavior(node: BehaviorNode, energy: int,
                       in_range: bool): ActionKind {
  return match node.kind {
    NodeKind.LeafAction   -> node.action,
    NodeKind.CheckInRange -> {
      if in_range {
        if let branch ?= node.on_true {
          yield evaluate_behavior(branch, energy, in_range);
        }
      } else {
        if let branch ?= node.on_false {
          yield evaluate_behavior(branch, energy, in_range);
        }
      }
      yield ActionKind.Advance;
    },
    NodeKind.CheckEnergy  -> {
      if energy >= node.threshold {
        if let branch ?= node.on_true {
          yield evaluate_behavior(branch, energy, in_range);
        }
      } else {
        if let branch ?= node.on_false {
          yield evaluate_behavior(branch, energy, in_range);
        }
      }
      yield ActionKind.BasicAttack;
    },
  };
}

enum EventKind {
  Move,
  BasicHit,
  SkillWindup,
  SkillStrike,
  Knockback,
  Defeated,
}

func event_kind_name(kind: EventKind): String {
  return match kind {
    EventKind.Move        -> "MOVE",
    EventKind.BasicHit    -> "HIT",
    EventKind.SkillWindup -> "WINDUP",
    EventKind.SkillStrike -> "STRIKE",
    EventKind.Knockback   -> "KNOCKBACK",
    EventKind.Defeated    -> "DEFEATED",
  };
}

struct CombatEvent {
  var tick: int = 0;
  var kind: EventKind = EventKind.BasicHit;
  var actor_id: int = 0;
  var target_id: int = 0;
  var value: int = 0;
  var summary: String = "";
}

// Stackless coroutine yielding Windup -> Strike -> optional Knockback events
// purely as value data (holding no borrows or RAII resources across yield).
func run_skill_sequence(actor_id: int, target_id: int, base_power: int,
                        windup_ticks: int,
                        knockback: int): Coroutine<CombatEvent> {
  var w = 0;
  while w < windup_ticks {
    yield CombatEvent {
      kind = EventKind.SkillWindup,
      actor_id = actor_id,
      target_id = target_id,
      value = w + 1,
      summary = f"channels skill ({w + 1}/{windup_ticks})",
    };
    w += 1;
  }

  yield CombatEvent {
    kind = EventKind.SkillStrike,
    actor_id = actor_id,
    target_id = target_id,
    value = base_power,
    summary = "unleashes skill",
  };

  if knockback > 0 {
    yield CombatEvent {
      kind = EventKind.Knockback,
      actor_id = actor_id,
      target_id = target_id,
      value = knockback,
      summary = f"knocks target back {knockback} tile",
    };
  }
}

struct ActiveCast {
  var actor_id: int;
  var target_id: int;
  var actor_team: int;
  var skill_name: String;
  var element: types.Element;
  var stream: Coroutine<CombatEvent>;
}

struct BattleOutcome {
  var heroes_won: bool;
  var ticks: int;
  var total_damage: int;
  var surviving_heroes: int;
  var event_count: int;
}

struct TurnSlot {
  var team: int;
  var idx: int;
  var speed: int;
  var unit_id: int;
}

struct BattleEngine {
  var heroes: [units.Hero];
  var enemies: [units.CombatUnit];
  var board: grid_mod.BattleBoard;
  var active_casts: [ActiveCast];
  var events: [CombatEvent];
  var ai_tree: Ref<BehaviorNode>;
  var tick: int;
  var total_damage: int;
}

impl BattleEngine {
  static func create(heroes_in: [units.Hero],
                     enemies_in: [units.CombatUnit]): BattleEngine {
    var board = grid_mod.BattleBoard();
    var copied_heroes: [units.Hero] = [];
    for i in range(0, heroes_in.size()) {
      let h = copy heroes_in[i];
      board.set_at(
        h.pos.x, h.pos.y, grid_mod.UnitRef { unit_id = h.unit_id, team = 0 }
      );
      copied_heroes.push(h);
    }

    var copied_enemies: [units.CombatUnit] = [];
    for i in range(0, enemies_in.size()) {
      let e = copy enemies_in[i];
      board.set_at(
        e.pos.x, e.pos.y, grid_mod.UnitRef { unit_id = e.unit_id, team = 1 }
      );
      copied_enemies.push(e);
    }

    return BattleEngine {
      heroes = copied_heroes,
      enemies = copied_enemies,
      board = board,
      active_casts = [],
      events = [],
      ai_tree = build_default_ai(40),
      tick = 0,
      total_damage = 0,
    };
  }

  func alive_hero_count(): int {
    var n = 0;
    for i in range(0, self.heroes.size()) {
      if self.heroes[i].is_alive() {
        n += 1;
      }
    }
    return n;
  }

  func alive_enemy_count(): int {
    var n = 0;
    for i in range(0, self.enemies.size()) {
      if self.enemies[i].is_alive() {
        n += 1;
      }
    }
    return n;
  }

  func is_finished(): bool {
    return self.alive_hero_count() == 0 || self.alive_enemy_count() == 0;
  }

  func _is_casting(actor_id: int): bool {
    for i in range(0, self.active_casts.size()) {
      if self.active_casts[i].actor_id == actor_id &&
         !self.active_casts[i].stream.is_done() {
        return true;
      }
    }
    return false;
  }

  func _find_nearest_enemy_idx(origin: types.Coord): int {
    var best_idx = -1;
    var best_dist = 999999;
    for i in range(0, self.enemies.size()) {
      if !self.enemies[i].is_alive() {
        continue;
      }
      let d = origin.manhattan_distance(self.enemies[i].pos);
      if d < best_dist {
        best_dist = d;
        best_idx = i;
      }
    }
    return best_idx;
  }

  func _find_nearest_hero_idx(origin: types.Coord): int {
    var best_idx = -1;
    var best_dist = 999999;
    for i in range(0, self.heroes.size()) {
      if !self.heroes[i].is_alive() {
        continue;
      }
      let d = origin.manhattan_distance(self.heroes[i].pos);
      if d < best_dist {
        best_dist = d;
        best_idx = i;
      }
    }
    return best_idx;
  }

  func _find_enemy_idx_by_id(uid: int): int {
    for i in range(0, self.enemies.size()) {
      if self.enemies[i].unit_id == uid {
        return i;
      }
    }
    return -1;
  }

  func _find_hero_idx_by_id(uid: int): int {
    for i in range(0, self.heroes.size()) {
      if self.heroes[i].unit_id == uid {
        return i;
      }
    }
    return -1;
  }

  var func _record_event(kind: EventKind, actor_id: int, target_id: int,
                         value: int, summary: String) {
    self.events.push(CombatEvent {
      tick = self.tick,
      kind = kind,
      actor_id = actor_id,
      target_id = target_id,
      value = value,
      summary = summary,
    });
  }

  var func _apply_damage_to_enemy(enemy_idx: int, pkt: types.DamagePacket,
                                  actor_name: String, label: String) {
    if enemy_idx < 0 || enemy_idx >= self.enemies.size() {
      return;
    }
    if !self.enemies[enemy_idx].is_alive() {
      return;
    }
    let target_id = self.enemies[enemy_idx].unit_id;
    let target_name = self.enemies[enemy_idx].name;
    let dealt = self.enemies[enemy_idx].take_damage(pkt);
    self.total_damage += dealt;
    self._record_event(
      EventKind.BasicHit, pkt.source_id, target_id, dealt,
      f"{actor_name} {label} {target_name} for {dealt}"
    );
    if !self.enemies[enemy_idx].is_alive() {
      let pos = copy self.enemies[enemy_idx].pos;
      self.board.clear_at(pos.x, pos.y);
      self._record_event(
        EventKind.Defeated, pkt.source_id, target_id, 0,
        f"{target_name} defeated"
      );
    }
  }

  var func _apply_damage_to_hero(hero_idx: int, pkt: types.DamagePacket,
                                 actor_name: String, label: String) {
    if hero_idx < 0 || hero_idx >= self.heroes.size() {
      return;
    }
    if !self.heroes[hero_idx].is_alive() {
      return;
    }
    let target_id = self.heroes[hero_idx].unit_id;
    let target_name = self.heroes[hero_idx].name;
    let dealt = self.heroes[hero_idx].take_damage(pkt);
    self.total_damage += dealt;
    self._record_event(
      EventKind.BasicHit, pkt.source_id, target_id, dealt,
      f"{actor_name} {label} {target_name} for {dealt}"
    );
    if !self.heroes[hero_idx].is_alive() {
      let pos = copy self.heroes[hero_idx].pos;
      self.board.clear_at(pos.x, pos.y);
      self._record_event(
        EventKind.Defeated, pkt.source_id, target_id, 0,
        f"{target_name} defeated"
      );
    }
  }

  var func _try_knockback_enemy(enemy_idx: int, push_dist: int) {
    if enemy_idx < 0 || !self.enemies[enemy_idx].is_alive() {
      return;
    }
    let cur = copy self.enemies[enemy_idx].pos;
    let nx = cur.x + push_dist;
    if self.board.move_entry(cur.x, cur.y, nx, cur.y) {
      self.enemies[enemy_idx].move_to(types.Coord { x = nx, y = cur.y });
    }
  }

  var func _try_knockback_hero(hero_idx: int, push_dist: int) {
    if hero_idx < 0 || !self.heroes[hero_idx].is_alive() {
      return;
    }
    let cur = copy self.heroes[hero_idx].pos;
    let nx = cur.x - push_dist;
    if self.board.move_entry(cur.x, cur.y, nx, cur.y) {
      self.heroes[hero_idx].move_to(types.Coord { x = nx, y = cur.y });
    }
  }

  var func _step_active_casts() {
    var i = 0;
    while i < self.active_casts.size() {
      let actor_team = self.active_casts[i].actor_team;
      let skill_name = self.active_casts[i].skill_name;
      let element = self.active_casts[i].element;
      if let ev ?= self.active_casts[i].stream.step() {
        let kind = ev.kind;
        let actor_id = ev.actor_id;
        let target_id = ev.target_id;
        let val = ev.value;
        let summary = ev.summary;
        if kind == EventKind.SkillStrike {
          let pkt = types.DamagePacket {
            amount = val,
            element = element,
            source_id = actor_id,
          };
          let label = f"casts {skill_name} on";
          if actor_team == 0 {
            let tidx = self._find_enemy_idx_by_id(target_id);
            self._apply_damage_to_enemy(tidx, pkt, f"Unit#{actor_id}", label);
          } else {
            let tidx = self._find_hero_idx_by_id(target_id);
            self._apply_damage_to_hero(tidx, pkt, f"Unit#{actor_id}", label);
          }
        } else if kind == EventKind.Knockback {
          if actor_team == 0 {
            let tidx = self._find_enemy_idx_by_id(target_id);
            self._try_knockback_enemy(tidx, val);
          } else {
            let tidx = self._find_hero_idx_by_id(target_id);
            self._try_knockback_hero(tidx, val);
          }
          self._record_event(kind, actor_id, target_id, val,
                             f"{skill_name}: {summary}");
        } else {
          self._record_event(kind, actor_id, target_id, val,
                             f"{skill_name}: {summary}");
        }
      }
      if self.active_casts[i].stream.is_done() {
        self.active_casts.remove(i);
      } else {
        i += 1;
      }
    }
  }

  func _compute_step_toward(from_pos: types.Coord,
                            target_pos: types.Coord): types.Coord {
    var nx = from_pos.x;
    var ny = from_pos.y;
    let dx = target_pos.x - from_pos.x;
    let dy = target_pos.y - from_pos.y;
    if math.abs(dx) >= math.abs(dy) {
      if dx > 0 {
        nx += 1;
      } else if dx < 0 {
        nx -= 1;
      }
    } else {
      if dy > 0 {
        ny += 1;
      } else if dy < 0 {
        ny -= 1;
      }
    }
    return types.Coord { x = nx, y = ny };
  }

  var func _act_hero(h_idx: int, cat: catalog.Catalog, var rng: rng_mod.Rng) {
    if !self.heroes[h_idx].is_alive() {
      return;
    }
    let actor_id = self.heroes[h_idx].unit_id;
    if self._is_casting(actor_id) {
      return;
    }
    let pos = copy self.heroes[h_idx].pos;
    let target_idx = self._find_nearest_enemy_idx(pos);
    if target_idx < 0 {
      return;
    }

    let target_pos = copy self.enemies[target_idx].pos;
    let target_id = self.enemies[target_idx].unit_id;
    let dist = pos.manhattan_distance(target_pos);
    let in_range = dist <= self.heroes[h_idx].attack_range;
    let energy = self.heroes[h_idx].energy;
    let decision = evaluate_behavior(self.ai_tree, energy, in_range);

    if decision == ActionKind.Advance {
      let next_pos = self._compute_step_toward(pos, target_pos);
      if self.board.move_entry(pos.x, pos.y, next_pos.x, next_pos.y) {
        self.heroes[h_idx].move_to(next_pos);
        let h_name = self.heroes[h_idx].name;
        self._record_event(
          EventKind.Move, actor_id, target_id, 1,
          f"{h_name} steps to ({next_pos.x},{next_pos.y})"
        );
      }
      self.heroes[h_idx].gain_energy(15);
      return;
    }

    if decision == ActionKind.CastSkill {
      let skill_id = self.heroes[h_idx].ability_id;
      var skill_name = "";
      var skill_power = 0;
      var skill_windup = 0;
      var skill_kb = 0;
      var skill_elem = types.Element.Physical;
      var can_cast = false;
      if let def ?= cat.get_ability(skill_id) {
        if self.heroes[h_idx].spend_energy(def.energy_cost) {
          skill_name = f"{def.name}";
          skill_power = def.base_power + self.heroes[h_idx].effective_attack();
          skill_windup = def.windup_ticks;
          skill_kb = def.knockback;
          skill_elem = def.element;
          can_cast = true;
        }
      }
      if can_cast {
        let stream = run_skill_sequence(
          actor_id, target_id, skill_power, skill_windup, skill_kb
        );
        self.active_casts.push(ActiveCast {
          actor_id = actor_id,
          target_id = target_id,
          actor_team = 0,
          skill_name = skill_name,
          element = skill_elem,
          stream = move stream,
        });
        return;
      }
    }

    // Default / fallback: BasicAttack.
    let is_crit = rng.chance(15);
    var raw = self.heroes[h_idx].effective_attack();
    if is_crit {
      raw = raw + math.floor(raw / 2) as int;
    }
    let elem = self.heroes[h_idx].weapon_element;
    let h_name = self.heroes[h_idx].name;
    let pkt = types.DamagePacket {
      amount = raw,
      element = elem,
      source_id = actor_id,
      is_crit = is_crit,
    };
    self._apply_damage_to_enemy(target_idx, pkt, h_name, "strikes");
    self.heroes[h_idx].gain_energy(25);
  }

  var func _act_enemy(e_idx: int, cat: catalog.Catalog, var rng: rng_mod.Rng) {
    if !self.enemies[e_idx].is_alive() {
      return;
    }
    let actor_id = self.enemies[e_idx].unit_id;
    if self._is_casting(actor_id) {
      return;
    }
    let pos = copy self.enemies[e_idx].pos;
    let target_idx = self._find_nearest_hero_idx(pos);
    if target_idx < 0 {
      return;
    }

    let target_pos = copy self.heroes[target_idx].pos;
    let target_id = self.heroes[target_idx].unit_id;
    let dist = pos.manhattan_distance(target_pos);
    let in_range = dist <= 1;
    let energy = self.enemies[e_idx].energy;
    let decision = evaluate_behavior(self.ai_tree, energy, in_range);

    if decision == ActionKind.Advance {
      let next_pos = self._compute_step_toward(pos, target_pos);
      if self.board.move_entry(pos.x, pos.y, next_pos.x, next_pos.y) {
        self.enemies[e_idx].move_to(next_pos);
        let e_name = self.enemies[e_idx].name;
        self._record_event(
          EventKind.Move, actor_id, target_id, 1,
          f"{e_name} advances to ({next_pos.x},{next_pos.y})"
        );
      }
      self.enemies[e_idx].gain_energy(15);
      return;
    }

    if decision == ActionKind.CastSkill {
      let skill_id = self.enemies[e_idx].ability_id;
      var skill_name = "";
      var skill_power = 0;
      var skill_windup = 0;
      var skill_kb = 0;
      var skill_elem = types.Element.Physical;
      var can_cast = false;
      if let def ?= cat.get_ability(skill_id) {
        if self.enemies[e_idx].spend_energy(def.energy_cost) {
          skill_name = f"{def.name}";
          skill_power = def.base_power + self.enemies[e_idx].effective_attack();
          skill_windup = def.windup_ticks;
          skill_kb = def.knockback;
          skill_elem = def.element;
          can_cast = true;
        }
      }
      if can_cast {
        let stream = run_skill_sequence(
          actor_id, target_id, skill_power, skill_windup, skill_kb
        );
        self.active_casts.push(ActiveCast {
          actor_id = actor_id,
          target_id = target_id,
          actor_team = 1,
          skill_name = skill_name,
          element = skill_elem,
          stream = move stream,
        });
        return;
      }
    }

    let is_crit = rng.chance(10);
    var raw = self.enemies[e_idx].effective_attack();
    if is_crit {
      raw = raw + math.floor(raw / 2) as int;
    }
    let e_name = self.enemies[e_idx].name;
    let pkt = types.DamagePacket {
      amount = raw,
      element = types.Element.Physical,
      source_id = actor_id,
      is_crit = is_crit,
    };
    self._apply_damage_to_hero(target_idx, pkt, e_name, "hits");
    self.enemies[e_idx].gain_energy(25);
  }

  var func step_tick(cat: catalog.Catalog, var rng: rng_mod.Rng): bool {
    if self.is_finished() {
      return false;
    }
    self.tick += 1;
    self._step_active_casts();
    if self.is_finished() {
      return false;
    }

    var order: [TurnSlot] = [];
    for i in range(0, self.heroes.size()) {
      if self.heroes[i].is_alive() {
        order.push(TurnSlot {
          team = 0,
          idx = i,
          speed = self.heroes[i].stats.speed + self.heroes[i].gear_speed,
          unit_id = self.heroes[i].unit_id,
        });
      }
    }
    for i in range(0, self.enemies.size()) {
      if self.enemies[i].is_alive() {
        order.push(TurnSlot {
          team = 1,
          idx = i,
          speed = self.enemies[i].stats.speed,
          unit_id = self.enemies[i].unit_id,
        });
      }
    }

    // Deterministic speed-descending order with unit_id tie-breaker.
    order.sort(by = (a: TurnSlot, b: TurnSlot) -> int {
      if a.speed != b.speed {
        return b.speed - a.speed;
      }
      return a.unit_id - b.unit_id;
    }, in_place = true);

    for i in range(0, order.size()) {
      if self.is_finished() {
        break;
      }
      if order[i].team == 0 {
        self._act_hero(order[i].idx, cat, rng);
      } else {
        self._act_enemy(order[i].idx, cat, rng);
      }
    }

    return !self.is_finished();
  }

  var func run_to_completion(cat: catalog.Catalog, var rng: rng_mod.Rng,
                             max_ticks: int = 80): BattleOutcome {
    while self.tick < max_ticks && !self.is_finished() {
      self.step_tick(cat, rng);
    }
    return BattleOutcome {
      heroes_won = self.alive_enemy_count() == 0 && self.alive_hero_count() > 0,
      ticks = self.tick,
      total_damage = self.total_damage,
      surviving_heroes = self.alive_hero_count(),
      event_count = self.events.size(),
    };
  }
}
