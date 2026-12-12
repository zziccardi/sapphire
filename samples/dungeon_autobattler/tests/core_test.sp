/*
 * Unit tests for deterministic PRNG, core domain types, and SharedRef/WeakRef
 * catalog behavior.
 */

import std.testing;

import samples.dungeon_autobattler.catalog;
import samples.dungeon_autobattler.rng;
import samples.dungeon_autobattler.types;

// Covers Rng determinism, Coord/Stats bounds, domain enums, and Catalog cache.
struct CoreTest {}

impl testing.TestCase for CoreTest {
  @test
  func test_rng_minstd_sequence_determinism() {
    var gen_first = rng.Rng(1);
    var gen_second = rng.Rng(1);

    // Park-Miller MINSTD (multiplier = 48271, modulus = 2147483647), seed 1.
    let step_one = gen_first.next_int();
    let step_two = gen_first.next_int();
    let step_three = gen_first.next_int();
    self.expect_eq(step_one, 48271);
    self.expect_eq(step_two, 182605794);
    self.expect_eq(step_three, 1291394886);

    self.expect_eq(gen_second.next_int(), step_one);
    self.expect_eq(gen_second.next_int(), step_two);
    self.expect_eq(gen_second.next_int(), step_three);
    self.expect_eq(gen_first.state(), gen_second.state());
  }

  @test
  func test_rng_seed_normalization_and_helpers() {
    // Seed 0 normalizes to DEFAULT_SEED (1).
    var zero_rng = rng.Rng(0);
    self.expect_eq(zero_rng.state(), rng.Rng.DEFAULT_SEED);
    self.expect_eq(zero_rng.next_int(), 48271);

    // Negative seeds normalize into [1, MODULUS - 1].
    var neg_rng = rng.Rng(-42);
    self.expect_true(neg_rng.state() > 0);
    self.expect_true(neg_rng.state() < rng.Rng.MODULUS);

    // range_int stays within inclusive [low, high].
    var sample_rng = rng.Rng(42);
    for _ in range(32) {
      let val = sample_rng.range_int(3, 7);
      self.expect_true(val >= 3);
      self.expect_true(val <= 7);
    }
    self.expect_eq(sample_rng.range_int(5, 5), 5);
    self.expect_eq(sample_rng.range_int(9, 2), 9);

    // chance boundary conditions.
    self.expect_false(sample_rng.chance(0));
    self.expect_false(sample_rng.chance(-10));
    self.expect_true(sample_rng.chance(100));
    self.expect_true(sample_rng.chance(150));
  }

  @test
  func test_coord_and_stats_resistance_bounds() {
    let origin = types.Coord { col = 1, row = 2 };
    let target = types.Coord { col = 4, row = 0 };
    self.expect_eq(origin.manhattan_distance(target), 5);
    self.expect_true(origin.equals(types.Coord { col = 1, row = 2 }));
    self.expect_false(origin.equals(target));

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

    // Effective damage accounts for clamped resistances:
    // 20 * (100 - 75) / 100 = 5, and 20 * (100 - (-50)) / 100 = 30.
    self.expect_eq(stats.effective_damage(20, types.Element.Fire), 5);
    self.expect_eq(stats.effective_damage(20, types.Element.Frost), 30);
    // Minimum 1 damage for positive raw_amount, 0 for non-positive.
    self.expect_eq(stats.effective_damage(1, types.Element.Fire), 1);
    self.expect_eq(stats.effective_damage(0, types.Element.Physical), 0);
    self.expect_eq(stats.effective_damage(-15, types.Element.Physical), 0);

    let packet = types.DamagePacket {
      amount = 15,
      element = types.Element.Shadow,
      is_crit = true,
    };
    self.expect_eq(packet.amount, 15);
    self.expect_true(packet.is_crit);
    self.expect_eq(types.element_name(packet.element), "Shadow");
  }

  @test
  func test_domain_enum_names_and_indices() {
    self.expect_eq(types.element_index(types.Element.Physical), 0);
    self.expect_eq(types.element_index(types.Element.Fire), 1);
    self.expect_eq(types.element_index(types.Element.Frost), 2);
    self.expect_eq(types.element_index(types.Element.Shadow), 3);

    self.expect_eq(types.element_name(types.Element.Physical), "Physical");
    self.expect_eq(types.element_name(types.Element.Fire), "Fire");
    self.expect_eq(types.element_name(types.Element.Frost), "Frost");
    self.expect_eq(types.element_name(types.Element.Shadow), "Shadow");

    self.expect_eq(types.unit_class_name(types.UnitClass.Vanguard), "Vanguard");
    self.expect_eq(types.unit_class_name(types.UnitClass.Archer), "Archer");
    self.expect_eq(types.unit_class_name(types.UnitClass.Arcanist), "Arcanist");
    self.expect_eq(types.unit_class_name(types.UnitClass.Cleric), "Cleric");

    self.expect_eq(types.room_kind_name(types.RoomKind.Combat), "Combat");
    self.expect_eq(types.room_kind_name(types.RoomKind.Treasure), "Treasure");
    self.expect_eq(types.room_kind_name(types.RoomKind.Shrine), "Shrine");
    self.expect_eq(types.room_kind_name(types.RoomKind.Boss), "Boss");

    self.expect_eq(types.affix_kind_name(types.AffixKind.Fiery), "Fiery");
    self.expect_eq(types.affix_kind_name(types.AffixKind.Vampiric), "Vampiric");
    self.expect_eq(types.affix_kind_name(types.AffixKind.Swift), "Swift");
    self.expect_eq(types.affix_kind_name(types.AffixKind.Cursed), "Cursed");
  }

  @test
  func test_catalog_shared_ref_and_weak_ref_lifecycle() {
    let default_cat = catalog.Catalog.create_default();
    self.expect_eq(default_cat.ability_count(), 4);
    self.expect_eq(default_cat.affix_count(), 4);

    let bash_ref = self.assert_not_none(default_cat.get_ability("shield_bash"));
    let bash_alias = bash_ref.share();
    self.expect_eq(bash_ref.name, "Shield Bash");
    self.expect_eq(bash_alias.base_power, 18);
    self.expect_eq(bash_alias.knockback, 1);

    let fiery = self.assert_not_none(default_cat.get_affix("Fiery"));
    self.expect_eq(fiery.atk_bonus, 4);
    self.expect_none(default_cat.get_ability("missing_skill"));
    self.expect_none(default_cat.get_affix("MissingAffix"));
    self.expect_true(bash_ref.summary().contains("Shield Bash [Physical]"));

    // WeakRef observes live SharedRef and expires once the owner drops.
    var cache = catalog.TooltipCache {};
    self.expect_none(cache.format_tooltip("untracked"));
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
