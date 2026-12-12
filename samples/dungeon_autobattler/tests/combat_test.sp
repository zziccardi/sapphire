/*
 * Unit tests for Ref<BehaviorNode> AI trees, Coroutine<CombatEvent>
 * multi-phase skill sequencing, and deterministic BattleEngine outcomes.
 */

import std.testing;

import samples.dungeon_autobattler.catalog;
import samples.dungeon_autobattler.combat;
import samples.dungeon_autobattler.items;
import samples.dungeon_autobattler.rng;
import samples.dungeon_autobattler.types;
import samples.dungeon_autobattler.units;

// Covers behavior tree evaluation, skill coroutines, and BattleEngine parity.
struct CombatTest {}

impl testing.TestCase for CombatTest {
  @test
  func test_behavior_node_ref_tree_decisions() {
    let ai_tree = combat.build_default_ai(40);

    // Out of range always advances regardless of energy.
    self.expect_eq(
      combat.evaluate_behavior(ai_tree, 100, false),
      combat.ActionKind.Advance
    );
    // In range with insufficient energy performs basic attack.
    self.expect_eq(
      combat.evaluate_behavior(ai_tree, 25, true),
      combat.ActionKind.BasicAttack
    );
    // In range with sufficient energy casts skill.
    self.expect_eq(
      combat.evaluate_behavior(ai_tree, 40, true),
      combat.ActionKind.CastSkill
    );
  }

  @test
  func test_skill_coroutine_multi_tick_sequence() {
    var stream = combat.run_skill_sequence(
      actor_id = 1,
      target_id = 10,
      skill_name = "Shield Bash",
      base_power = 28,
      windup_ticks = 2,
      knockback = 1
    );
    self.expect_false(stream.is_done());

    let windup_one = self.assert_not_none(stream.step());
    self.expect_eq(windup_one.kind, combat.EventKind.SkillWindup);
    self.expect_eq(windup_one.value, 1);
    self.expect_true(windup_one.summary.starts_with("Shield Bash:"));

    let windup_two = self.assert_not_none(stream.step());
    self.expect_eq(windup_two.kind, combat.EventKind.SkillWindup);
    self.expect_eq(windup_two.value, 2);

    let strike = self.assert_not_none(stream.step());
    self.expect_eq(strike.kind, combat.EventKind.SkillStrike);
    self.expect_eq(strike.value, 28);
    self.expect_true(strike.summary.starts_with("Shield Bash:"));

    let push = self.assert_not_none(stream.step());
    self.expect_eq(push.kind, combat.EventKind.Knockback);
    self.expect_eq(push.value, 1);
    self.expect_true(push.summary.starts_with("Shield Bash:"));

    // Next step completes the coroutine.
    self.expect_none(stream.step());
    self.expect_true(stream.is_done());
  }

  @test
  func test_deterministic_battle_engine_parity() {
    var arena = Arena();
    let default_cat = catalog.Catalog.create_default();

    let raider_tpl = items.EnemyTemplate.create_archetype(1, false, arena);
    let scout_tpl = items.EnemyTemplate.spawn_variant(
      raider_tpl, "Crypt Scout", -4, arena
    );

    let squad = units.create_default_squad();
    let enemies = [
      units.create_enemy_unit(
        101, raider_tpl, types.Coord { col = 4, row = 1 }
      ),
      units.create_enemy_unit(
        102, scout_tpl, types.Coord { col = 5, row = 2 }
      ),
    ];

    var rng_first = rng.Rng(42);
    var engine_first = combat.BattleEngine.create(squad, enemies);
    let out_first = engine_first.run_to_completion(default_cat, rng_first);

    var rng_second = rng.Rng(42);
    var engine_second = combat.BattleEngine.create(squad, enemies);
    let out_second = engine_second.run_to_completion(default_cat, rng_second);

    self.expect_true(out_first.heroes_won);
    self.expect_eq(out_first.heroes_won, out_second.heroes_won);
    self.expect_eq(out_first.ticks, out_second.ticks);
    self.expect_eq(out_first.total_damage, out_second.total_damage);
    self.expect_eq(out_first.surviving_heroes, out_second.surviving_heroes);
    self.expect_eq(out_first.event_count, out_second.event_count);
    self.expect_true(out_first.ticks > 0);
    self.expect_true(out_first.event_count > 0);

    // Event log summaries match entry-for-entry.
    for idx in range(engine_first.events.size()) {
      self.expect_eq(
        engine_first.events[idx].summary, engine_second.events[idx].summary
      );
    }
  }

  @test
  func test_skill_sequence_without_windup_or_knockback_and_event_names() {
    var stream = combat.run_skill_sequence(
      actor_id = 3,
      target_id = 9,
      skill_name = "Quick Strike",
      base_power = 15,
      windup_ticks = 0,
      knockback = 0
    );
    let strike = self.assert_not_none(stream.step());
    self.expect_eq(strike.kind, combat.EventKind.SkillStrike);
    self.expect_eq(strike.value, 15);
    self.expect_eq(strike.summary, "Quick Strike: unleashes skill");
    self.expect_none(stream.step());
    self.expect_true(stream.is_done());

    self.expect_eq(combat.event_kind_name(combat.EventKind.Move), "MOVE");
    self.expect_eq(combat.event_kind_name(combat.EventKind.BasicHit), "HIT");
    self.expect_eq(
      combat.event_kind_name(combat.EventKind.SkillWindup), "WINDUP"
    );
    self.expect_eq(
      combat.event_kind_name(combat.EventKind.SkillStrike), "STRIKE"
    );
    self.expect_eq(
      combat.event_kind_name(combat.EventKind.Knockback), "KNOCKBACK"
    );
    self.expect_eq(
      combat.event_kind_name(combat.EventKind.Defeated), "DEFEATED"
    );
  }

  @test
  func test_battle_engine_skill_casts_knockback_and_enemy_victory() {
    let default_cat = catalog.Catalog.create_default();

    // 1. High-energy vanguard casts Shield Bash (windup + strike + knockback).
    var hero = units.Hero(
      unit_id = 1,
      name = "Gavin",
      unit_class = types.UnitClass.Vanguard,
      pos = types.Coord { col = 1, row = 1 },
      stats = types.Stats { hp = 120, max_hp = 120, atk = 10, defense = 5 },
      ability_id = "shield_bash",
      attack_range = 1
    );
    hero.gain_energy(60);

    let enemy = units.CombatUnit(
      unit_id = 10,
      name = "Dummy Raider",
      team = 1,
      pos = types.Coord { col = 2, row = 1 },
      stats = types.Stats { hp = 120, max_hp = 120, atk = 6, defense = 2 },
      ability_id = "shield_bash"
    );

    var rng_cast = rng.Rng(7);
    var cast_engine = combat.BattleEngine.create([hero], [enemy]);
    let cast_outcome = cast_engine.run_to_completion(default_cat, rng_cast);
    self.expect_true(cast_outcome.heroes_won);
    // Stepping an already-finished battle returns false without advancing.
    self.expect_false(cast_engine.step_tick(default_cat, rng_cast));

    var saw_windup = false;
    var saw_knockback = false;
    for event in cast_engine.events {
      if event.kind == combat.EventKind.SkillWindup {
        saw_windup = true;
      }
      if event.kind == combat.EventKind.Knockback {
        saw_knockback = true;
      }
    }
    self.expect_true(saw_windup);
    self.expect_true(saw_knockback);

    // 2. Overwhelming boss defeats a fragile hero and clears the hero's tile.
    let weak_hero = units.Hero(
      unit_id = 2,
      name = "Recruit",
      unit_class = types.UnitClass.Archer,
      pos = types.Coord { col = 1, row = 1 },
      stats = types.Stats {
        hp = 18, max_hp = 18, atk = 4, defense = 1, speed = 8,
      },
      ability_id = "flame_volley",
      attack_range = 2
    );
    var boss = units.CombatUnit(
      unit_id = 20,
      name = "Overlord",
      team = 1,
      pos = types.Coord { col = 2, row = 1 },
      stats = types.Stats {
        hp = 200, max_hp = 200, atk = 30, defense = 8, speed = 15,
      },
      ability_id = "shadow_bolt"
    );
    boss.gain_energy(60);

    var rng_loss = rng.Rng(9);
    var loss_engine = combat.BattleEngine.create([weak_hero], [boss]);
    let loss_outcome = loss_engine.run_to_completion(default_cat, rng_loss);
    self.expect_false(loss_outcome.heroes_won);
    self.expect_eq(loss_outcome.surviving_heroes, 0);
    self.expect_false(loss_engine.board.is_occupied(1, 1));
  }
}
