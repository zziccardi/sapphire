/*
 * Unit tests for Arena-scoped proto CoW delegation, @arena_safe traits,
 * shrine mutations, and seeded FloorMap DAG connectivity.
 */

import std.testing;

import samples.dungeon_autobattler.catalog;
import samples.dungeon_autobattler.dungeon;
import samples.dungeon_autobattler.items;
import samples.dungeon_autobattler.rng;
import samples.dungeon_autobattler.types;

// Covers floor-tier proto CoW delegation, shrine effects, and DAG generation.
struct DungeonItemsTest {}

impl testing.TestCase for DungeonItemsTest {
  @test
  func test_proto_cow_isolation_and_live_delegation() {
    var arena = Arena();
    let default_cat = catalog.Catalog.create_default();
    let fiery = self.assert_not_none(default_cat.get_affix("Fiery"));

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
    items.apply_shrine_blessing(2, types.Element.Frost, base_sword);
    self.expect_eq(base_sword.atk_bonus, 8);
    self.expect_eq(plain_clone.atk_bonus, 8);
    self.expect_eq(plain_clone.element, types.Element.Frost);
    self.expect_eq(fiery_clone.atk_bonus, 10);
    self.expect_eq(fiery_clone.element, types.Element.Fire);

    // Tempering base_sword def_bonus propagates to BOTH clones because neither
    // overrode def_bonus.
    items.apply_shrine_armor_temper(3, base_sword);
    self.expect_eq(plain_clone.def_bonus, 3);
    self.expect_eq(fiery_clone.def_bonus, 3);

    // Sibling clones can be inspected via @arena_safe Inspectable trait.
    let plain_summary = items.inspect_summary(plain_clone);
    let fiery_summary = items.inspect_summary(fiery_clone);
    self.expect_true(plain_summary.contains("Plain Steel Blade"));
    self.expect_true(fiery_summary.contains("Fiery Steel Blade"));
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
    items.apply_shrine_curse(4, 2, base_raider);
    self.expect_eq(scout.atk, initial_atk + 4);
    self.expect_eq(brute.atk, initial_atk + 4);
    self.expect_eq(scout.defense, base_raider.defense);

    let desc = items.inspect_summary(brute);
    self.expect_true(desc.contains("Goblin Brute"));

    // Boss archetype scales differently and zero-delta spawn delegates hp live.
    var boss = items.EnemyTemplate.create_archetype(2, true, arena);
    self.expect_eq(boss.name, "Floor 2 Warden");
    self.expect_eq(boss.element, types.Element.Shadow);
    self.expect_eq(boss.ability_id, "shadow_bolt");
    let boss_clone = items.EnemyTemplate.spawn_variant(
      boss, "Warden Echo", 0, arena
    );
    self.expect_eq(boss_clone.hp, boss.hp);
    boss.hp += 10;
    self.expect_eq(boss_clone.hp, boss.hp);
  }

  @test
  func test_clone_with_all_affix_stat_overrides() {
    var arena = Arena();
    let default_cat = catalog.Catalog.create_default();
    var base_armor = items.ItemTemplate.create_armor(
      "Chain Mail", 5, 20, arena
    );

    let vampiric = self.assert_not_none(default_cat.get_affix("Vampiric"));
    let swift = self.assert_not_none(default_cat.get_affix("Swift"));
    let cursed = self.assert_not_none(default_cat.get_affix("Cursed"));

    let vamp_item = items.ItemTemplate.clone_with_affix(
      base_armor, vampiric, arena
    );
    let swift_item = items.ItemTemplate.clone_with_affix(
      base_armor, swift, arena
    );
    let cursed_item = items.ItemTemplate.clone_with_affix(
      base_armor, cursed, arena
    );

    self.expect_eq(vamp_item.hp_bonus, 35);
    self.expect_eq(vamp_item.atk_bonus, 2);
    self.expect_eq(swift_item.speed_bonus, 4);
    self.expect_eq(cursed_item.atk_bonus, 7);
    self.expect_eq(cursed_item.def_bonus, 3);
    self.expect_eq(cursed_item.hp_bonus, 10);

    // Base armor temper propagates to clones that did not override def_bonus,
    // while cursed_item preserves its own CoW def_bonus override.
    items.apply_shrine_armor_temper(2, base_armor);
    self.expect_eq(vamp_item.def_bonus, 7);
    self.expect_eq(swift_item.def_bonus, 7);
    self.expect_eq(cursed_item.def_bonus, 3);
  }

  @test
  func test_roll_affix_item_determinism() {
    var arena = Arena();
    let default_cat = catalog.Catalog.create_default();
    let base = items.ItemTemplate.create_weapon("Runed Axe", 7, arena);

    var rng_first = rng.Rng(123);
    var rng_second = rng.Rng(123);
    let loot_first = items.roll_affix_item(base, default_cat, rng_first, arena);
    let loot_second = items.roll_affix_item(
      base, default_cat, rng_second, arena
    );

    self.expect_eq(loot_first.affix_label, loot_second.affix_label);
    self.expect_eq(loot_first.atk_bonus, loot_second.atk_bonus);
    self.expect_eq(loot_first.element, loot_second.element);
  }

  @test
  func test_floor_map_generation_and_boss_connectivity() {
    // Verify across multiple seeds that every floor has 6..8 rooms and reaches
    // the Boss room.
    for seed in range(1, 12) {
      var floor_rng = rng.Rng(seed * 17);
      var floor = dungeon.FloorMap(seed, floor_rng);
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
    var rng_first = rng.Rng(42);
    var rng_second = rng.Rng(42);
    var map_first = dungeon.FloorMap(1, rng_first);
    let map_second = dungeon.FloorMap(1, rng_second);
    self.expect_eq(map_first.room_count(), map_second.room_count());
    self.expect_eq(map_first.boss_id, map_second.boss_id);

    let next_from_start = map_first.next_rooms(0);
    self.assert_true(next_from_start.size() >= 2);
    self.expect_true(map_first.can_move(0, next_from_start[0]));
    self.expect_false(map_first.can_move(0, map_first.boss_id));
    self.expect_false(map_first.can_move(999, 0));
    self.expect_true(map_first.next_rooms(999).empty());
    self.expect_none(map_first.get_room(-1));
    self.expect_none(map_first.get_room(999));

    // Layer 1 room 0 is always guaranteed to be a Shrine.
    let first_branch = self.assert_not_none(map_first.get_room(1));
    self.expect_eq(first_branch.kind, types.RoomKind.Shrine);

    self.expect_true(map_first.mark_cleared(0));
    let cleared_start = self.assert_not_none(map_first.get_room(0));
    self.expect_true(cleared_start.cleared);
    self.expect_false(map_first.mark_cleared(-1));
    self.expect_false(map_first.mark_cleared(999));
  }
}
