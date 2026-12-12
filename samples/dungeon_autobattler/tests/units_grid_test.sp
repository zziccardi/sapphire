/*
 * Unit tests for multi-parent Hero delegation, qualified ancestor dispatch,
 * Combatant trait defaults, and cross-module generic SpatialGrid<T>.
 */

import std.testing;

import samples.dungeon_autobattler.catalog;
import samples.dungeon_autobattler.grid;
import samples.dungeon_autobattler.items;
import samples.dungeon_autobattler.types;
import samples.dungeon_autobattler.units;

// Covers Hero/CombatUnit delegation and cross-module generic SpatialGrid<T>.
struct UnitsGridTest {}

impl testing.TestCase for UnitsGridTest {
  @test
  func test_multi_parent_hero_forwarding_and_ancestor_dispatch() {
    var arena = Arena();
    let default_cat = catalog.Catalog.create_default();
    let fiery = self.assert_not_none(default_cat.get_affix("Fiery"));

    let base_blade = items.ItemTemplate.create_weapon("Knight Sword", 5, arena);
    let fiery_blade = items.ItemTemplate.clone_with_affix(
      base_blade, fiery, arena
    );
    let plate = items.ItemTemplate.create_armor("Iron Plate", 4, 20, arena);

    var squad = units.create_default_squad();
    self.assert_eq(squad.size(), 3);

    // Equip weapon and armor via inherited EquipmentSlots methods.
    squad[0].equip_from_template(fiery_blade);
    squad[0].equip_from_template(plate);
    squad[0].apply_armor_hp_bonus();

    // Base atk (12) + Fiery Knight Sword (+9) = 21.
    self.expect_eq(squad[0].effective_attack(), 21);
    self.expect_eq(squad[0].total_def_bonus(), 4);
    self.expect_eq(squad[0].stats.max_hp, 130);
    self.expect_true(squad[0].equipment_summary().contains("Fiery Knight"));

    // Qualified ancestor dispatch: Hero.take_damage subtracts armor_def (4),
    // then delegates to CombatUnit.take_damage (defense 6, 15% Physical res).
    // Raw 30 -> reduced 26 -> mitigated 20 -> effective 20 * 85 / 100 = 17.
    let dealt = squad[0].take_damage(types.DamagePacket {
      amount = 30,
      element = types.Element.Physical,
    });
    self.expect_eq(dealt, 17);
    self.expect_eq(squad[0].get_hp(), 113);

    // Trait polymorphism via Combatant default methods.
    self.expect_true(squad[0].is_alive());
    let summary = units.unit_summary(squad[0]);
    self.expect_true(summary.contains("ALIVE"));
    self.expect_true(summary.contains("atk=21"));

    // Energy and healing forwarded from CombatUnit.
    squad[0].gain_energy(45);
    self.expect_true(squad[0].spend_energy(40));
    self.expect_false(squad[0].spend_energy(10));
    self.expect_eq(squad[0].heal(10), 10);
    self.expect_eq(squad[0].get_hp(), 123);
  }

  @test
  func test_spatial_grid_int_bounds_and_movement() {
    var int_grid = grid.SpatialGrid<int>();
    self.expect_eq(int_grid.width, 6);
    self.expect_eq(int_grid.height, 4);
    self.expect_true(int_grid.in_bounds(0, 0));
    self.expect_true(int_grid.in_bounds(5, 3));
    self.expect_false(int_grid.in_bounds(-1, 0));
    self.expect_false(int_grid.in_bounds(6, 0));
    self.expect_false(int_grid.in_bounds(0, 4));

    self.expect_true(int_grid.set_at(1, 1, 101));
    self.expect_true(int_grid.set_at(4, 2, 202));
    self.expect_false(int_grid.set_at(9, 9, 999));
    self.expect_eq(int_grid.count_occupied(), 2);

    let cell_value = self.assert_not_none(int_grid.get_at(1, 1));
    self.expect_eq(cell_value, 101);
    self.expect_none(int_grid.get_at(2, 2));

    // Collision: cannot move into an occupied tile.
    self.expect_false(int_grid.move_entry(1, 1, 4, 2));
    // Valid move into an empty tile.
    self.expect_true(int_grid.move_entry(1, 1, 2, 1));
    self.expect_false(int_grid.is_occupied(1, 1));
    self.expect_eq(self.assert_not_none(int_grid.get_at(2, 1)), 101);

    // Moving from an empty tile fails.
    self.expect_false(int_grid.move_entry(0, 0, 0, 1));

    // Clearing prunes empty rows cleanly.
    self.expect_true(int_grid.clear_at(2, 1));
    self.expect_eq(int_grid.count_occupied(), 1);
  }

  @test
  func test_spatial_grid_unit_ref_and_nearest_query() {
    var unit_grid = grid.SpatialGrid<grid.UnitRef>();
    unit_grid.set_at(0, 0, grid.UnitRef { unit_id = 1, team = 0 });
    unit_grid.set_at(2, 1, grid.UnitRef { unit_id = 2, team = 1 });
    unit_grid.set_at(5, 3, grid.UnitRef { unit_id = 3, team = 1 });

    let origin = types.Coord { col = 0, row = 0 };
    let nearest = self.assert_not_none(
      unit_grid.nearest_occupied(origin, exclude_col = 0, exclude_row = 0)
    );
    self.expect_eq(nearest.col, 2);
    self.expect_eq(nearest.row, 1);

    let occupant = self.assert_not_none(unit_grid.get_at(2, 1));
    self.expect_eq(occupant.unit_id, 2);
    self.expect_eq(occupant.team, 1);

    self.expect_true(unit_grid.move_entry(2, 1, 1, 1));
    let moved = self.assert_not_none(unit_grid.get_at(1, 1));
    self.expect_eq(moved.unit_id, 2);
    self.expect_eq(unit_grid.occupied_coords().size(), 3);
  }

  @test
  func test_combat_unit_lifecycle_clamping_and_dead_state() {
    var squad = units.create_default_squad();
    var hero = copy squad[0];

    // Energy ignores non-positive gains, caps at max_energy, and resets.
    hero.gain_energy(-10);
    hero.gain_energy(0);
    self.expect_eq(hero.energy, 0);
    hero.gain_energy(500);
    self.expect_eq(hero.energy, hero.stats.max_energy);
    hero.reset_energy();
    self.expect_eq(hero.energy, 0);

    // sync_hp clamps to [0, max_hp]; heal ignores non-positive or dead units.
    hero.sync_hp(9999);
    self.expect_eq(hero.get_hp(), hero.stats.max_hp);
    self.expect_eq(hero.heal(-5), 0);
    self.expect_eq(hero.heal(0), 0);

    hero.sync_hp(-50);
    self.expect_eq(hero.get_hp(), 0);
    self.expect_false(hero.is_alive());
    self.expect_eq(hero.heal(50), 0);
    self.expect_true(units.unit_summary(hero).contains("DEAD("));
  }

  @test
  func test_spatial_grid_defaults_and_edge_cases() {
    var board = grid.SpatialGrid<grid.UnitRef>();
    self.expect_eq(board.width, grid.SpatialGrid.DEFAULT_WIDTH);
    self.expect_eq(board.height, grid.SpatialGrid.DEFAULT_HEIGHT);
    self.expect_true(board.in_bounds(0, 0));
    self.expect_false(board.in_bounds(6, 0));

    let ref_one = grid.UnitRef { unit_id = 1, team = 0 };
    self.expect_true(board.set_at(1, 2, ref_one));
    self.expect_true(board.is_occupied(1, 2));
    self.expect_eq(board.count_occupied(), 1);
    self.expect_eq(self.assert_not_none(board.get_at(1, 2)).unit_id, 1);

    // Same-tile move succeeds if occupied and fails if empty.
    self.expect_true(board.move_entry(1, 2, 1, 2));
    self.expect_false(board.move_entry(0, 0, 0, 0));
    self.expect_false(board.move_entry(-1, 0, 0, 0));
    self.expect_true(board.move_entry(1, 2, 2, 2));
    self.expect_false(board.is_occupied(1, 2));
    self.expect_true(board.clear_at(2, 2));
    self.expect_false(board.clear_at(2, 2));
    self.expect_false(board.clear_at(9, 9));
    self.expect_eq(board.count_occupied(), 0);

    // nearest_occupied returns none when only excluded cell or no cells exist.
    var single_grid = grid.SpatialGrid<int>();
    single_grid.set_at(2, 2, 7);
    self.expect_none(
      single_grid.nearest_occupied(
        types.Coord { col = 2, row = 2 }, exclude_col = 2, exclude_row = 2
      )
    );
  }
}
