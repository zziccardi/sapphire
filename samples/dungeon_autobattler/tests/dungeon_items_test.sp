/*
 * Phase 2 unit tests: Arena-scoped proto CoW delegation, @arena_safe traits,
 * shrine mutations, and seeded FloorMap DAG connectivity.
 */

import std.testing as testing;
import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.rng as rng_mod;
import samples.dungeon_autobattler.catalog as catalog;
import samples.dungeon_autobattler.items as items;
import samples.dungeon_autobattler.dungeon as dungeon;

struct DungeonItemsTestSuite {}

impl testing.TestCase for DungeonItemsTestSuite {
  @test
  func test_proto_cow_isolation_and_live_delegation() {
    var arena = Arena();
    let cat = catalog.Catalog.create_default();
    let fiery = self.assert_not_none(cat.get_affix("Fiery"));

    var base_sword = items.ItemTemplate.create_weapon("Steel Blade", 6, arena);
    // Plain clone leaves all fields delegating to base_sword.
    var plain_clone = clone base_sword {} in arena;
    // Affix clone overrides affix_label, element, and atk_bonus, but leaves
    // def_bonus delegating to base_sword.
    var fiery_clone = items.ItemTemplate.clone_with_affix(
      base_sword, fiery, arena
    );

    self.expect_eq(plain_clone.atk_bonus, 6);
    self.expect_eq(fiery_clone.atk_bonus, 10);
    self.expect_eq(fiery_clone.element, types.Element.Fire);

    // Mutating a clone directly must not affect the base prototype.
    plain_clone.speed_bonus = 3;
    self.expect_eq(plain_clone.speed_bonus, 3);
    self.expect_eq(base_sword.speed_bonus, 0);

    // Shrine blessing mutates base_sword atk_bonus (+2) and element (Frost).
    // Plain clone inherits both; fiery_clone keeps its CoW-overridden values.
    items.apply_shrine_blessing(base_sword, 2, types.Element.Frost);
    self.expect_eq(base_sword.atk_bonus, 8);
    self.expect_eq(plain_clone.atk_bonus, 8);
    self.expect_eq(plain_clone.element, types.Element.Frost);
    self.expect_eq(fiery_clone.atk_bonus, 10);
    self.expect_eq(fiery_clone.element, types.Element.Fire);

    // Tempering base_sword def_bonus propagates to BOTH clones because neither
    // overrode def_bonus.
    items.apply_shrine_armor_temper(base_sword, 3);
    self.expect_eq(plain_clone.def_bonus, 3);
    self.expect_eq(fiery_clone.def_bonus, 3);

    // Sibling clones can be inspected via @arena_safe Inspectable trait.
    let s1 = items.inspect_summary(plain_clone);
    let s2 = items.inspect_summary(fiery_clone);
    self.expect_true(s1.contains("Plain Steel Blade"));
    self.expect_true(s2.contains("Fiery Steel Blade"));
  }

  @test
  func test_enemy_archetype_cloning_and_shrine_curse() {
    var arena = Arena();
    var base_raider = items.EnemyTemplate.create_archetype(1, false, arena);
    var scout = items.EnemyTemplate.spawn_variant(
      base_raider, "Goblin Scout", -5, arena
    );
    var brute = items.EnemyTemplate.spawn_variant(
      base_raider, "Goblin Brute", 15, arena
    );

    self.expect_eq(scout.hp, base_raider.hp - 5);
    self.expect_eq(brute.hp, base_raider.hp + 15);
    let initial_atk = base_raider.atk;

    // Cursing the base prototype boosts atk/defense on all unoverridden clones.
    items.apply_shrine_curse(base_raider, 4, 2);
    self.expect_eq(scout.atk, initial_atk + 4);
    self.expect_eq(brute.atk, initial_atk + 4);
    self.expect_eq(scout.defense, base_raider.defense);

    let desc = items.inspect_summary(brute);
    self.expect_true(desc.contains("Goblin Brute"));
  }

  @test
  func test_roll_affix_item_determinism() {
    var arena = Arena();
    let cat = catalog.Catalog.create_default();
    let base = items.ItemTemplate.create_weapon("Runed Axe", 7, arena);

    var rng_a = rng_mod.Rng(123);
    var rng_b = rng_mod.Rng(123);
    let loot_a = items.roll_affix_item(base, cat, rng_a, arena);
    let loot_b = items.roll_affix_item(base, cat, rng_b, arena);

    self.expect_eq(loot_a.affix_label, loot_b.affix_label);
    self.expect_eq(loot_a.atk_bonus, loot_b.atk_bonus);
    self.expect_eq(loot_a.element, loot_b.element);
  }

  @test
  func test_floor_map_generation_and_boss_connectivity() {
    // Test across multiple seeds that every floor has 6..8 rooms and reaches
    // the Boss room.
    for seed in range(1, 12) {
      var r = rng_mod.Rng(seed * 17);
      var floor = dungeon.FloorMap(seed, r);
      let count = floor.room_count();
      self.expect_true(count >= 6);
      self.expect_true(count <= 8);
      self.expect_true(floor.is_boss_reachable());

      let start = self.assert_not_none(floor.get_room(floor.start_id));
      self.expect_eq(start.kind, types.RoomKind.Combat);
      let boss = self.assert_not_none(floor.get_room(floor.boss_id));
      self.expect_eq(boss.kind, types.RoomKind.Boss);
    }

    // Verify deterministic layout and safe navigation helpers.
    var r1 = rng_mod.Rng(42);
    var r2 = rng_mod.Rng(42);
    var map1 = dungeon.FloorMap(1, r1);
    let map2 = dungeon.FloorMap(1, r2);
    self.expect_eq(map1.room_count(), map2.room_count());
    self.expect_eq(map1.boss_id, map2.boss_id);

    let next_from_start = map1.next_rooms(0);
    self.assert_true(next_from_start.size() >= 2);
    self.expect_true(map1.can_move(0, next_from_start[0]));
    self.expect_false(map1.can_move(0, map1.boss_id));
    self.expect_none(map1.get_room(999));

    self.expect_true(map1.mark_cleared(0));
    let cleared_start = self.assert_not_none(map1.get_room(0));
    self.expect_true(cleared_start.cleared);
    self.expect_false(map1.mark_cleared(999));
  }
}
