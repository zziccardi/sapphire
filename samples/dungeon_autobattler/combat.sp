/*
 * Deterministic tactical auto-battle engine, Ref<BehaviorNode> AI decision
 * trees, and stackless Coroutine<CombatEvent> multi-phase skill generators.
 */

import std.math;

import samples.dungeon_autobattler.catalog;
import samples.dungeon_autobattler.grid;
import samples.dungeon_autobattler.rng as rng_lib;
import samples.dungeon_autobattler.types;
import samples.dungeon_autobattler.units;

export {
  ActionKind,
  BattleEngine,
  BattleOutcome,
  BehaviorNode,
  CombatEvent,
  EventKind,
  NodeKind,
  build_default_ai,
  evaluate_behavior,
  event_kind_name,
  run_skill_sequence,
}

// High-level tactical decision selected by a unit's AI behavior tree each tick.
enum ActionKind {
  Advance,
  BasicAttack,
  CastSkill,
}

// Node discriminator for the recursive Ref<BehaviorNode> decision tree.
enum NodeKind {
  CheckInRange,
  CheckEnergy,
  LeafAction,
}

// Recursive heap-allocated AI decision node; Ref<BehaviorNode> breaks the
// otherwise infinite inline struct cycle.
struct BehaviorNode {
  var kind: NodeKind;
  var threshold: int = 0;
  var action: ActionKind = ActionKind.Advance;
  var on_true: Ref<BehaviorNode>?;
  var on_false: Ref<BehaviorNode>?;
}

// Categorizes discrete events emitted into the battle log and visualizer feed.
enum EventKind {
  Move,
  BasicHit,
  SkillWindup,
  SkillStrike,
  Knockback,
  Defeated,
}

// Plain value record capturing a single combat event emitted during a tick.
struct CombatEvent {
  var tick: int = 0;
  var kind: EventKind = EventKind.BasicHit;
  var actor_id: int = 0;
  var target_id: int = 0;
  var value: int = 0;
  var summary: String = "";
}

// Tracks an in-flight multi-tick skill coroutine for one casting unit.
struct ActiveCast {
  var actor_id: int;
  var target_id: int;
  var actor_team: int;
  var skill_name: String;
  var element: types.Element;
  var stream: Coroutine<CombatEvent>;
}

// Aggregate summary returned once a battle reaches victory, defeat, or cap.
struct BattleOutcome {
  var heroes_won: bool;
  var ticks: int;
  var total_damage: int;
  var surviving_heroes: int;
  var event_count: int;
}

// Sortable initiative entry used to order unit turns deterministically.
struct TurnSlot {
  var team: int;
  var idx: int;
  var speed: int;
  var unit_id: int;
}

// Stateful 6x4 tactical auto-battle simulator managing unit placement,
// speed-ordered turns, AI evaluation, and active skill coroutines.
struct BattleEngine {
  var heroes: [units.Hero];
  var enemies: [units.CombatUnit];
  var board: grid.SpatialGrid<grid.UnitRef>;
  var active_casts: [ActiveCast];
  var events: [CombatEvent];
  var ai_tree: Ref<BehaviorNode>;
  var tick: int;
  var total_damage: int;
}

impl BattleEngine {
  // Initializes a fresh encounter by placing copies of the squad and enemies
  // onto a 6x4 SpatialGrid so persistent expedition rosters stay isolated.
  static func create(heroes_in: [units.Hero],
                     enemies_in: [units.CombatUnit]): BattleEngine {
    var board = grid.SpatialGrid<grid.UnitRef>();
    var copied_heroes: [units.Hero] = [];
    for idx in range(heroes_in.size()) {
      let hero = copy heroes_in[idx];
      board.set_at(
        hero.pos.col,
        hero.pos.row,
        grid.UnitRef { unit_id = hero.unit_id, team = 0 }
      );
      copied_heroes.push(hero);
    }

    var copied_enemies: [units.CombatUnit] = [];
    for idx in range(enemies_in.size()) {
      let enemy = copy enemies_in[idx];
      board.set_at(
        enemy.pos.col,
        enemy.pos.row,
        grid.UnitRef { unit_id = enemy.unit_id, team = 1 }
      );
      copied_enemies.push(enemy);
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

  // Returns the number of living heroes remaining on team 0.
  func alive_hero_count(): int {
    var count = 0;
    for hero in self.heroes {
      if hero.is_alive() {
        count += 1;
      }
    }
    return count;
  }

  // Returns the number of living enemies remaining on team 1.
  func alive_enemy_count(): int {
    var count = 0;
    for enemy in self.enemies {
      if enemy.is_alive() {
        count += 1;
      }
    }
    return count;
  }

  // Reports whether either side has been completely eliminated.
  func is_finished(): bool {
    return self.alive_hero_count() == 0 || self.alive_enemy_count() == 0;
  }

  // Advances the battle by one tick: resolves in-flight skill coroutines first,
  // then lets every living unit act in deterministic speed-descending order.
  var func step_tick(item_catalog: catalog.Catalog,
                     var rng: rng_lib.Rng): bool {
    if self.is_finished() {
      return false;
    }
    self.tick += 1;
    self._step_active_casts();
    if self.is_finished() {
      return false;
    }

    let order = self._build_turn_order();
    for slot in order {
      if self.is_finished() {
        break;
      }
      if slot.team == 0 {
        self._act_hero(slot.idx, item_catalog, rng);
      } else {
        self._act_enemy(slot.idx, item_catalog, rng);
      }
    }

    return !self.is_finished();
  }

  // Runs combat ticks until one side falls or `max_ticks` is reached.
  var func run_to_completion(item_catalog: catalog.Catalog,
                             var rng: rng_lib.Rng,
                             max_ticks: int = 80): BattleOutcome {
    while self.tick < max_ticks && !self.is_finished() {
      self.step_tick(item_catalog, rng);
    }
    return BattleOutcome {
      heroes_won = self.alive_enemy_count() == 0 && self.alive_hero_count() > 0,
      ticks = self.tick,
      total_damage = self.total_damage,
      surviving_heroes = self.alive_hero_count(),
      event_count = self.events.size(),
    };
  }

  // Builds a deterministic initiative list sorted by effective speed descending
  // with unit_id ascending as a tie-breaker for cross-backend stability.
  func _build_turn_order(): [TurnSlot] {
    var order: [TurnSlot] = [];
    for idx in range(self.heroes.size()) {
      if self.heroes[idx].is_alive() {
        order.push(TurnSlot {
          team = 0,
          idx = idx,
          speed = self.heroes[idx].stats.speed + self.heroes[idx].gear_speed,
          unit_id = self.heroes[idx].unit_id,
        });
      }
    }
    for idx in range(self.enemies.size()) {
      if self.enemies[idx].is_alive() {
        order.push(TurnSlot {
          team = 1,
          idx = idx,
          speed = self.enemies[idx].stats.speed,
          unit_id = self.enemies[idx].unit_id,
        });
      }
    }

    order.sort(by = (left: TurnSlot, right: TurnSlot) -> int {
      if left.speed != right.speed {
        return right.speed - left.speed;
      }
      return left.unit_id - right.unit_id;
    }, in_place = true);
    return order;
  }

  // Reports whether the given unit currently owns an unfinished skill cast.
  func _is_casting(actor_id: int): bool {
    for cast_idx in range(self.active_casts.size()) {
      if self.active_casts[cast_idx].actor_id == actor_id &&
         !self.active_casts[cast_idx].stream.is_done() {
        return true;
      }
    }
    return false;
  }

  // Finds the index of the closest living enemy by Manhattan distance, or -1.
  func _find_nearest_enemy_idx(origin: types.Coord): int {
    var best_idx = -1;
    var best_dist = 999999;
    for idx in range(self.enemies.size()) {
      if !self.enemies[idx].is_alive() {
        continue;
      }
      let dist = origin.manhattan_distance(self.enemies[idx].pos);
      if dist < best_dist {
        best_dist = dist;
        best_idx = idx;
      }
    }
    return best_idx;
  }

  // Finds the index of the closest living hero by Manhattan distance, or -1.
  func _find_nearest_hero_idx(origin: types.Coord): int {
    var best_idx = -1;
    var best_dist = 999999;
    for idx in range(self.heroes.size()) {
      if !self.heroes[idx].is_alive() {
        continue;
      }
      let dist = origin.manhattan_distance(self.heroes[idx].pos);
      if dist < best_dist {
        best_dist = dist;
        best_idx = idx;
      }
    }
    return best_idx;
  }

  // Looks up an enemy slice index by its unique unit_id, or -1 if absent.
  func _find_enemy_idx_by_id(unit_id: int): int {
    for idx in range(self.enemies.size()) {
      if self.enemies[idx].unit_id == unit_id {
        return idx;
      }
    }
    return -1;
  }

  // Looks up a hero slice index by its unique unit_id, or -1 if absent.
  func _find_hero_idx_by_id(unit_id: int): int {
    for idx in range(self.heroes.size()) {
      if self.heroes[idx].unit_id == unit_id {
        return idx;
      }
    }
    return -1;
  }

  // Appends a timestamped CombatEvent to the encounter history.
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

  // Applies damage to an enemy, logs the hit, and clears its tile if slain.
  var func _apply_damage_to_enemy(enemy_idx: int, packet: types.DamagePacket,
                                  actor_name: String, label: String) {
    if enemy_idx < 0 || enemy_idx >= self.enemies.size() {
      return;
    }
    if !self.enemies[enemy_idx].is_alive() {
      return;
    }
    let target_id = self.enemies[enemy_idx].unit_id;
    let target_name = self.enemies[enemy_idx].name;
    let dealt = self.enemies[enemy_idx].take_damage(packet);
    self.total_damage += dealt;
    self._record_event(
      EventKind.BasicHit, packet.source_id, target_id, dealt,
      f"{actor_name} {label} {target_name} for {dealt}"
    );
    if !self.enemies[enemy_idx].is_alive() {
      let pos = copy self.enemies[enemy_idx].pos;
      self.board.clear_at(pos.col, pos.row);
      self._record_event(
        EventKind.Defeated, packet.source_id, target_id, 0,
        f"{target_name} defeated"
      );
    }
  }

  // Applies damage to a hero, logs the hit, and clears its board tile if slain.
  var func _apply_damage_to_hero(hero_idx: int, packet: types.DamagePacket,
                                 actor_name: String, label: String) {
    if hero_idx < 0 || hero_idx >= self.heroes.size() {
      return;
    }
    if !self.heroes[hero_idx].is_alive() {
      return;
    }
    let target_id = self.heroes[hero_idx].unit_id;
    let target_name = self.heroes[hero_idx].name;
    let dealt = self.heroes[hero_idx].take_damage(packet);
    self.total_damage += dealt;
    self._record_event(
      EventKind.BasicHit, packet.source_id, target_id, dealt,
      f"{actor_name} {label} {target_name} for {dealt}"
    );
    if !self.heroes[hero_idx].is_alive() {
      let pos = copy self.heroes[hero_idx].pos;
      self.board.clear_at(pos.col, pos.row);
      self._record_event(
        EventKind.Defeated, packet.source_id, target_id, 0,
        f"{target_name} defeated"
      );
    }
  }

  // Pushes a living enemy away from the hero side (increasing col) if the
  // destination tile is in bounds and unoccupied.
  var func _try_knockback_enemy(enemy_idx: int, push_dist: int) {
    if enemy_idx < 0 || !self.enemies[enemy_idx].is_alive() {
      return;
    }
    let cur = copy self.enemies[enemy_idx].pos;
    let next_col = cur.col + push_dist;
    if self.board.move_entry(cur.col, cur.row, next_col, cur.row) {
      self.enemies[enemy_idx].move_to(
        types.Coord { col = next_col, row = cur.row }
      );
    }
  }

  // Pushes a living hero back toward the hero side (decreasing col) if free.
  var func _try_knockback_hero(hero_idx: int, push_dist: int) {
    if hero_idx < 0 || !self.heroes[hero_idx].is_alive() {
      return;
    }
    let cur = copy self.heroes[hero_idx].pos;
    let next_col = cur.col - push_dist;
    if self.board.move_entry(cur.col, cur.row, next_col, cur.row) {
      self.heroes[hero_idx].move_to(
        types.Coord { col = next_col, row = cur.row }
      );
    }
  }

  // Dispatches a single yielded event from an active skill coroutine.
  var func _dispatch_cast_event(event: CombatEvent, actor_team: int,
                                skill_name: String, element: types.Element) {
    if event.kind == EventKind.SkillStrike {
      let packet = types.DamagePacket {
        amount = event.value,
        element = element,
        source_id = event.actor_id,
      };
      let label = f"casts {skill_name} on";
      if actor_team == 0 {
        let target_idx = self._find_enemy_idx_by_id(event.target_id);
        self._apply_damage_to_enemy(
          target_idx, packet, f"Unit#{event.actor_id}", label
        );
      } else {
        let target_idx = self._find_hero_idx_by_id(event.target_id);
        self._apply_damage_to_hero(
          target_idx, packet, f"Unit#{event.actor_id}", label
        );
      }
      return;
    }

    if event.kind == EventKind.Knockback {
      if actor_team == 0 {
        let target_idx = self._find_enemy_idx_by_id(event.target_id);
        self._try_knockback_enemy(target_idx, event.value);
      } else {
        let target_idx = self._find_hero_idx_by_id(event.target_id);
        self._try_knockback_hero(target_idx, event.value);
      }
    }
    self._record_event(
      event.kind, event.actor_id, event.target_id, event.value, event.summary
    );
  }

  // Steps every in-flight skill coroutine once and prunes completed casts.
  var func _step_active_casts() {
    var cast_idx = 0;
    while cast_idx < self.active_casts.size() {
      let actor_team = self.active_casts[cast_idx].actor_team;
      let skill_name = self.active_casts[cast_idx].skill_name;
      let element = self.active_casts[cast_idx].element;
      if let event ?= self.active_casts[cast_idx].stream.step() {
        self._dispatch_cast_event(event, actor_team, skill_name, element);
      }
      if self.active_casts[cast_idx].stream.is_done() {
        self.active_casts.remove(cast_idx);
      } else {
        cast_idx += 1;
      }
    }
  }

  // Chooses a single 4-directional step closing the larger axis gap first.
  func _compute_step_toward(from_pos: types.Coord,
                            target_pos: types.Coord): types.Coord {
    var next_col = from_pos.col;
    var next_row = from_pos.row;
    let delta_col = target_pos.col - from_pos.col;
    let delta_row = target_pos.row - from_pos.row;
    if math.abs(delta_col) >= math.abs(delta_row) {
      if delta_col > 0 {
        next_col += 1;
      } else if delta_col < 0 {
        next_col -= 1;
      }
    } else {
      if delta_row > 0 {
        next_row += 1;
      } else if delta_row < 0 {
        next_row -= 1;
      }
    }
    return types.Coord { col = next_col, row = next_row };
  }

  // Enqueues a new stackless skill coroutine for either a hero or enemy caster.
  var func _enqueue_skill_cast(actor_id: int, target_id: int, actor_team: int,
                               ability: SharedRef<catalog.AbilityDef>,
                               bonus_attack: int) {
    let skill_power = ability.base_power + bonus_attack;
    let stream = run_skill_sequence(
      actor_id, target_id, ability.name, skill_power,
      ability.windup_ticks, ability.knockback
    );
    self.active_casts.push(ActiveCast {
      actor_id = actor_id,
      target_id = target_id,
      actor_team = actor_team,
      skill_name = ability.name,
      element = ability.element,
      stream = move stream,
    });
  }

  // Moves a hero one tile toward its target and awards movement energy.
  var func _advance_hero(hero_idx: int, target_id: int,
                         target_pos: types.Coord) {
    let pos = copy self.heroes[hero_idx].pos;
    let next_pos = self._compute_step_toward(pos, target_pos);
    if self.board.move_entry(pos.col, pos.row, next_pos.col, next_pos.row) {
      self.heroes[hero_idx].move_to(next_pos);
      let hero_name = self.heroes[hero_idx].name;
      self._record_event(
        EventKind.Move, self.heroes[hero_idx].unit_id, target_id, 1,
        f"{hero_name} steps to ({next_pos.col},{next_pos.row})"
      );
    }
    self.heroes[hero_idx].gain_energy(15);
  }

  // Attempts to spend energy and start a hero's catalog ability cast.
  var func _try_hero_skill(hero_idx: int, target_id: int,
                           item_catalog: catalog.Catalog): bool {
    let skill_id = self.heroes[hero_idx].ability_id;
    guard let ability ?= item_catalog.get_ability(skill_id) else {
      return false;
    }
    if !self.heroes[hero_idx].spend_energy(ability.energy_cost) {
      return false;
    }
    self._enqueue_skill_cast(
      self.heroes[hero_idx].unit_id,
      target_id,
      0,
      ability,
      self.heroes[hero_idx].effective_attack()
    );
    return true;
  }

  // Executes a single hero's AI turn (advance, cast skill, or basic strike).
  var func _act_hero(hero_idx: int, item_catalog: catalog.Catalog,
                     var rng: rng_lib.Rng) {
    if !self.heroes[hero_idx].is_alive() {
      return;
    }
    let actor_id = self.heroes[hero_idx].unit_id;
    if self._is_casting(actor_id) {
      return;
    }
    let pos = copy self.heroes[hero_idx].pos;
    let target_idx = self._find_nearest_enemy_idx(pos);
    if target_idx < 0 {
      return;
    }

    let target_pos = copy self.enemies[target_idx].pos;
    let target_id = self.enemies[target_idx].unit_id;
    let in_range = pos.manhattan_distance(target_pos) <=
                   self.heroes[hero_idx].attack_range;
    let decision = evaluate_behavior(
      self.ai_tree, self.heroes[hero_idx].energy, in_range
    );

    if decision == ActionKind.Advance {
      self._advance_hero(hero_idx, target_id, target_pos);
      return;
    }
    if decision == ActionKind.CastSkill &&
       self._try_hero_skill(hero_idx, target_id, item_catalog) {
      return;
    }

    // BasicAttack fallback when energy is below the skill's specific cost.
    let is_crit = rng.chance(15);
    var raw = self.heroes[hero_idx].effective_attack();
    if is_crit {
      raw += math.floor(raw / 2) as int;
    }
    let packet = types.DamagePacket {
      amount = raw,
      element = self.heroes[hero_idx].weapon_element,
      source_id = actor_id,
      is_crit = is_crit,
    };
    let hero_name = self.heroes[hero_idx].name;
    self._apply_damage_to_enemy(target_idx, packet, hero_name, "strikes");
    self.heroes[hero_idx].gain_energy(25);
  }

  // Moves an enemy one tile toward its target and awards movement energy.
  var func _advance_enemy(enemy_idx: int, target_id: int,
                          target_pos: types.Coord) {
    let pos = copy self.enemies[enemy_idx].pos;
    let next_pos = self._compute_step_toward(pos, target_pos);
    if self.board.move_entry(pos.col, pos.row, next_pos.col, next_pos.row) {
      self.enemies[enemy_idx].move_to(next_pos);
      let enemy_name = self.enemies[enemy_idx].name;
      self._record_event(
        EventKind.Move, self.enemies[enemy_idx].unit_id, target_id, 1,
        f"{enemy_name} advances to ({next_pos.col},{next_pos.row})"
      );
    }
    self.enemies[enemy_idx].gain_energy(15);
  }

  // Attempts to spend energy and start an enemy's catalog ability cast.
  var func _try_enemy_skill(enemy_idx: int, target_id: int,
                            item_catalog: catalog.Catalog): bool {
    let skill_id = self.enemies[enemy_idx].ability_id;
    guard let ability ?= item_catalog.get_ability(skill_id) else {
      return false;
    }
    if !self.enemies[enemy_idx].spend_energy(ability.energy_cost) {
      return false;
    }
    self._enqueue_skill_cast(
      self.enemies[enemy_idx].unit_id,
      target_id,
      1,
      ability,
      self.enemies[enemy_idx].effective_attack()
    );
    return true;
  }

  // Executes a single enemy's AI turn (advance, cast skill, or basic hit).
  var func _act_enemy(enemy_idx: int, item_catalog: catalog.Catalog,
                      var rng: rng_lib.Rng) {
    if !self.enemies[enemy_idx].is_alive() {
      return;
    }
    let actor_id = self.enemies[enemy_idx].unit_id;
    if self._is_casting(actor_id) {
      return;
    }
    let pos = copy self.enemies[enemy_idx].pos;
    let target_idx = self._find_nearest_hero_idx(pos);
    if target_idx < 0 {
      return;
    }

    let target_pos = copy self.heroes[target_idx].pos;
    let target_id = self.heroes[target_idx].unit_id;
    let in_range = pos.manhattan_distance(target_pos) <= 1;
    let decision = evaluate_behavior(
      self.ai_tree, self.enemies[enemy_idx].energy, in_range
    );

    if decision == ActionKind.Advance {
      self._advance_enemy(enemy_idx, target_id, target_pos);
      return;
    }
    if decision == ActionKind.CastSkill &&
       self._try_enemy_skill(enemy_idx, target_id, item_catalog) {
      return;
    }

    let is_crit = rng.chance(10);
    var raw = self.enemies[enemy_idx].effective_attack();
    if is_crit {
      raw += math.floor(raw / 2) as int;
    }
    let packet = types.DamagePacket {
      amount = raw,
      element = types.Element.Physical,
      source_id = actor_id,
      is_crit = is_crit,
    };
    let enemy_name = self.enemies[enemy_idx].name;
    self._apply_damage_to_hero(target_idx, packet, enemy_name, "hits");
    self.enemies[enemy_idx].gain_energy(25);
  }
}

// Builds the default 3-leaf AI decision tree:
//   in_range? -> (energy >= skill_cost? -> CastSkill : BasicAttack) : Advance.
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

// Recursively evaluates a BehaviorNode tree for a unit's current energy and
// target range status, returning the chosen ActionKind.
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

// Returns the uppercase log tag corresponding to an EventKind variant.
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

// Stackless coroutine yielding Windup -> Strike -> optional Knockback events
// purely as value data so no borrows or RAII resources cross yield points.
func run_skill_sequence(actor_id: int, target_id: int, skill_name: String,
                        base_power: int, windup_ticks: int,
                        knockback: int): Coroutine<CombatEvent> {
  for step_idx in range(windup_ticks) {
    let step_num = step_idx + 1;
    yield CombatEvent {
      kind = EventKind.SkillWindup,
      actor_id = actor_id,
      target_id = target_id,
      value = step_num,
      summary = f"{skill_name}: channels skill ({step_num}/{windup_ticks})",
    };
  }

  yield CombatEvent {
    kind = EventKind.SkillStrike,
    actor_id = actor_id,
    target_id = target_id,
    value = base_power,
    summary = f"{skill_name}: unleashes skill",
  };

  if knockback > 0 {
    yield CombatEvent {
      kind = EventKind.Knockback,
      actor_id = actor_id,
      target_id = target_id,
      value = knockback,
      summary = f"{skill_name}: knocks target back {knockback} tile",
    };
  }
}
