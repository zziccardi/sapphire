/*
 * Phase 1 unit tests: deterministic PRNG, core types, and SharedRef/WeakRef
 * catalog behavior.
 */

import std.testing as testing;
import samples.dungeon_autobattler.rng as rng_mod;
import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.catalog as catalog;

struct CoreTestSuite {}

impl testing.TestCase for CoreTestSuite {
  @test
  func test_rng_minstd_sequence_determinism() {
    var gen_a = rng_mod.Rng(1);
    var gen_b = rng_mod.Rng(1);

    // Park-Miller MINSTD (a = 48271, m = 2147483647) starting from seed 1.
    let v1 = gen_a.next_int();
    let v2 = gen_a.next_int();
    let v3 = gen_a.next_int();
    self.expect_eq(v1, 48271);
    self.expect_eq(v2, 182605794);
    self.expect_eq(v3, 1291394886);

    self.expect_eq(gen_b.next_int(), v1);
    self.expect_eq(gen_b.next_int(), v2);
    self.expect_eq(gen_b.next_int(), v3);
    self.expect_eq(gen_a.state(), gen_b.state());
  }

  @test
  func test_rng_seed_normalization_and_helpers() {
    // Seed 0 normalizes to DEFAULT_SEED (1).
    var zero_rng = rng_mod.Rng(0);
    self.expect_eq(zero_rng.state(), rng_mod.Rng.DEFAULT_SEED);
    self.expect_eq(zero_rng.next_int(), 48271);

    // Negative seeds normalize into [1, MODULUS - 1].
    var neg_rng = rng_mod.Rng(-42);
    self.expect_true(neg_rng.state() > 0);
    self.expect_true(neg_rng.state() < rng_mod.Rng.MODULUS);

    // range_int stays within inclusive [low, high].
    var r = rng_mod.Rng(42);
    for i in range(0, 32) {
      let val = r.range_int(3, 7);
      self.expect_true(val >= 3);
      self.expect_true(val <= 7);
    }
    self.expect_eq(r.range_int(5, 5), 5);
    self.expect_eq(r.range_int(9, 2), 9);

    // chance boundary conditions.
    self.expect_false(r.chance(0));
    self.expect_false(r.chance(-10));
    self.expect_true(r.chance(100));
    self.expect_true(r.chance(150));
  }

  @test
  func test_coord_and_stats_resistance_bounds() {
    let a = types.Coord { x = 1, y = 2 };
    let b = types.Coord { x = 4, y = 0 };
    self.expect_eq(a.manhattan_distance(b), 5);
    self.expect_true(a.equals(types.Coord { x = 1, y = 2 }));
    self.expect_false(a.equals(b));

    var stats = types.Stats { hp = 80, max_hp = 80, atk = 14, defense = 6 };
    self.expect_eq(stats.max_energy, types.Stats.DEFAULT_MAX_ENERGY);
    self.expect_eq(stats.resistance_for(types.Element.Fire), 0);

    // Clamping upper and lower bounds on [int; 4] resistance array.
    stats.set_resistance(types.Element.Fire, 120);
    stats.set_resistance(types.Element.Frost, -90);
    stats.set_resistance(types.Element.Shadow, 25);

    self.expect_eq(stats.resistance_for(types.Element.Fire),
                   types.Stats.MAX_RES);
    self.expect_eq(stats.resistance_for(types.Element.Frost),
                   types.Stats.MIN_RES);
    self.expect_eq(stats.resistance_for(types.Element.Shadow), 25);
    self.expect_eq(stats.resistance_for(types.Element.Physical), 0);

    // Effective damage accounts for clamped resistances.
    // 20 * (100 - 75) / 100 = 5
    self.expect_eq(stats.effective_damage(20, types.Element.Fire), 5);
    // 20 * (100 - (-50)) / 100 = 30
    self.expect_eq(stats.effective_damage(20, types.Element.Frost), 30);
    // Minimum 1 damage for positive raw_amount, 0 for non-positive.
    self.expect_eq(stats.effective_damage(1, types.Element.Fire), 1);
    self.expect_eq(stats.effective_damage(0, types.Element.Physical), 0);

    let pkt = types.DamagePacket {
      amount = 15,
      element = types.Element.Shadow,
      is_crit = true,
    };
    self.expect_eq(pkt.amount, 15);
    self.expect_true(pkt.is_crit);
    self.expect_eq(types.element_name(pkt.element), "Shadow");
  }

  @test
  func test_catalog_shared_ref_and_weak_ref_lifecycle() {
    let cat = catalog.Catalog.create_default();
    self.expect_eq(cat.ability_count(), 4);
    self.expect_eq(cat.affix_count(), 4);

    let bash_ref = self.assert_not_none(cat.get_ability("shield_bash"));
    let bash_alias = bash_ref.share();
    self.expect_eq(bash_ref.name, "Shield Bash");
    self.expect_eq(bash_alias.base_power, 18);
    self.expect_eq(bash_alias.knockback, 1);

    let fiery = self.assert_not_none(cat.get_affix("Fiery"));
    self.expect_eq(fiery.atk_bonus, 4);
    self.expect_none(cat.get_ability("missing_skill"));

    // WeakRef observes live SharedRef and expires once the owner drops.
    var cache = catalog.TooltipCache {};
    cache.track("shield_bash", bash_ref);
    let live_tip = self.assert_not_none(cache.format_tooltip("shield_bash"));
    self.expect_true(live_tip.contains("Shield Bash"));

    {
      let temp_skill = SharedRef(catalog.AbilityDef {
        id = "temp_bolt",
        name = "Temp Bolt",
        element = types.Element.Frost,
        energy_cost = 10,
        base_power = 9,
        range = 2,
        windup_ticks = 1,
        knockback = 0,
        description = "Ephemeral test ability.",
      });
      cache.track("temp_bolt", temp_skill);
      let temp_tip = self.assert_not_none(cache.format_tooltip("temp_bolt"));
      self.expect_true(temp_tip.contains("Temp Bolt"));
    }

    // After temp_skill leaves scope, weak upgrade returns none.
    self.expect_none(cache.format_tooltip("temp_bolt"));
    let pruned = cache.prune_expired();
    self.expect_eq(pruned, 1);
    self.expect_eq(cache.size(), 1);
    self.expect_not_none(cache.format_tooltip("shield_bash"));
  }
}
