/*
 * Phase 3 unit tests: multi-parent Hero delegation, qualified ancestor
 * dispatch, Combatant trait defaults, and generic SpatialGrid<T>.
 */

import std.testing as testing;
import samples.dungeon_autobattler.types as types;
import samples.dungeon_autobattler.catalog as catalog;
import samples.dungeon_autobattler.items as items;
import samples.dungeon_autobattler.units as units;
import samples.dungeon_autobattler.grid as grid_mod;

struct UnitsGridTestSuite {}

impl testing.TestCase for UnitsGridTestSuite {
  @test
  func test_multi_parent_hero_forwarding_and_ancestor_dispatch() {
    var arena = Arena();
    let cat = catalog.Catalog.create_default();
    let fiery = self.assert_not_none(cat.get_affix("Fiery"));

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
    var g = grid_mod.create_int_grid();
    self.expect_eq(g.width, 6);
    self.expect_eq(g.height, 4);
    self.expect_true(g.in_bounds(0, 0));
    self.expect_true(g.in_bounds(5, 3));
    self.expect_false(g.in_bounds(-1, 0));
    self.expect_false(g.in_bounds(6, 0));
    self.expect_false(g.in_bounds(0, 4));

    self.expect_true(g.set_at(1, 1, 101));
    self.expect_true(g.set_at(4, 2, 202));
    self.expect_false(g.set_at(9, 9, 999));
    self.expect_eq(g.count_occupied(), 2);

    let v = self.assert_not_none(g.get_at(1, 1));
    self.expect_eq(v, 101);
    self.expect_none(g.get_at(2, 2));

    // Collision: cannot move into an occupied tile.
    self.expect_false(g.move_entry(1, 1, 4, 2));
    // Valid move into an empty tile.
    self.expect_true(g.move_entry(1, 1, 2, 1));
    self.expect_false(g.is_occupied(1, 1));
    self.expect_eq(self.assert_not_none(g.get_at(2, 1)), 101);

    // Moving from an empty tile fails.
    self.expect_false(g.move_entry(0, 0, 0, 1));

    // Clearing prunes empty rows cleanly.
    self.expect_true(g.clear_at(2, 1));
    self.expect_eq(g.count_occupied(), 1);
  }

  @test
  func test_spatial_grid_unit_ref_and_nearest_query() {
    var board = grid_mod.create_unit_grid();
    board.set_at(0, 0, grid_mod.UnitRef { unit_id = 1, team = 0 });
    board.set_at(2, 1, grid_mod.UnitRef { unit_id = 2, team = 1 });
    board.set_at(5, 3, grid_mod.UnitRef { unit_id = 3, team = 1 });

    let origin = types.Coord { x = 0, y = 0 };
    let nearest = self.assert_not_none(
      board.nearest_occupied(origin, exclude_x = 0, exclude_y = 0)
    );
    self.expect_eq(nearest.x, 2);
    self.expect_eq(nearest.y, 1);

    let occupant = self.assert_not_none(board.get_at(2, 1));
    self.expect_eq(occupant.unit_id, 2);
    self.expect_eq(occupant.team, 1);

    self.expect_true(board.move_entry(2, 1, 1, 1));
    let moved = self.assert_not_none(board.get_at(1, 1));
    self.expect_eq(moved.unit_id, 2);
    self.expect_eq(board.occupied_coords().size(), 3);
  }
}
