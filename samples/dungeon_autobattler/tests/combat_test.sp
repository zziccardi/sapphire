/*
 * Phase 4 unit tests: Ref<BehaviorNode> AI trees, Coroutine<CombatEvent>
 * multi-phase skill sequencing, and deterministic BattleEngine outcomes.
 */

import std.testing as testing;
import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.rng as rng_mod;
import samples.dungeon_autobattler.catalog as catalog;
import samples.dungeon_autobattler.items as items;
import samples.dungeon_autobattler.units as units;
import samples.dungeon_autobattler.combat as combat;

struct CombatTestSuite {}

impl testing.TestCase for CombatTestSuite {
  @test
  func test_behavior_node_ref_tree_decisions() {
    let ai = combat.build_default_ai(40);

    // Out of range always advances regardless of energy.
    self.expect_eq(
      combat.evaluate_behavior(ai, 100, false),
      combat.ActionKind.Advance
    );
    // In range with insufficient energy performs basic attack.
    self.expect_eq(
      combat.evaluate_behavior(ai, 25, true),
      combat.ActionKind.BasicAttack
    );
    // In range with sufficient energy casts skill.
    self.expect_eq(
      combat.evaluate_behavior(ai, 40, true),
      combat.ActionKind.CastSkill
    );
  }

  @test
  func test_skill_coroutine_multi_tick_sequence() {
    var co = combat.run_skill_sequence(
      actor_id = 1,
      target_id = 10,
      base_power = 28,
      windup_ticks = 2,
      knockback = 1
    );
    self.expect_false(co.is_done());

    let e1 = self.assert_not_none(co.step());
    self.expect_eq(e1.kind, combat.EventKind.SkillWindup);
    self.expect_eq(e1.value, 1);

    let e2 = self.assert_not_none(co.step());
    self.expect_eq(e2.kind, combat.EventKind.SkillWindup);
    self.expect_eq(e2.value, 2);

    let e3 = self.assert_not_none(co.step());
    self.expect_eq(e3.kind, combat.EventKind.SkillStrike);
    self.expect_eq(e3.value, 28);

    let e4 = self.assert_not_none(co.step());
    self.expect_eq(e4.kind, combat.EventKind.Knockback);
    self.expect_eq(e4.value, 1);

    // Next step completes the coroutine.
    self.expect_none(co.step());
    self.expect_true(co.is_done());
  }

  @test
  func test_deterministic_battle_engine_parity() {
    var arena = Arena();
    let cat = catalog.Catalog.create_default();

    let raider_tpl = items.EnemyTemplate.create_archetype(1, false, arena);
    let scout_tpl = items.EnemyTemplate.spawn_variant(
      raider_tpl, "Crypt Scout", -4, arena
    );

    let squad = units.create_default_squad();
    let enemies = [
      units.create_enemy_unit(101, raider_tpl, types.Coord { x = 4, y = 1 }),
      units.create_enemy_unit(102, scout_tpl, types.Coord { x = 5, y = 2 }),
    ];

    var rng_a = rng_mod.Rng(42);
    var engine_a = combat.BattleEngine.create(squad, enemies);
    let out_a = engine_a.run_to_completion(cat, rng_a);

    var rng_b = rng_mod.Rng(42);
    var engine_b = combat.BattleEngine.create(squad, enemies);
    let out_b = engine_b.run_to_completion(cat, rng_b);

    self.expect_true(out_a.heroes_won);
    self.expect_eq(out_a.heroes_won, out_b.heroes_won);
    self.expect_eq(out_a.ticks, out_b.ticks);
    self.expect_eq(out_a.total_damage, out_b.total_damage);
    self.expect_eq(out_a.surviving_heroes, out_b.surviving_heroes);
    self.expect_eq(out_a.event_count, out_b.event_count);
    self.expect_true(out_a.ticks > 0);
    self.expect_true(out_a.event_count > 0);

    // Event log summaries match entry-for-entry.
    for i in range(0, engine_a.events.size()) {
      self.expect_eq(engine_a.events[i].summary, engine_b.events[i].summary);
    }
  }
}
