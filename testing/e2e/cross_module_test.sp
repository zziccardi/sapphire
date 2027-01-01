/*
 * E2E Test: cross_module_test.sp
 * Tests aliased module imports, cross-module struct inheritance, cross-module
 * trait dispatch, qualified ancestor static dispatch, and imported enum keys.
 */

import testing.e2e.cross_module_base as base_lib;
import testing.e2e.cross_module_mid as mid_lib;

struct HeroActor: base_lib.BaseActor {
  var bonus: int = 5;
}

impl base_lib.Renderable for HeroActor {
  func render_score(): int {
    return base_lib.BaseActor.render_score(self) + self.bonus;
  }
}

@test
func test_cross_module_inheritance_trait_and_ancestor_dispatch(): int {
  let hero = HeroActor {
    base_power = 20,
    kind = base_lib.BaseKind.HERO,
    bonus = 7,
  };
  let weights: [base_lib.BaseKind: int] = {
    base_lib.BaseKind.HERO: 100,
    base_lib.BaseKind.FOE: 50,
  };
  let w = weights.get(hero.kind) ?? 0;
  // base_lib.read_render_score(hero) == 20 + 7 = 27; w == 100 -> 127
  return base_lib.read_render_score(hero) + w;
}

@extern
var shared_host: base_lib.HostEngine;

struct QuadService {}

impl base_lib.HostService for QuadService {
  static func scale(value: int): int {
    return value * 4;
  }
}

@test
func test_cross_module_extern_global_and_static_trait_dispatch(): int {
  shared_host = base_lib.HostEngine { service = QuadService {} };
  return base_lib.call_shared_host_service(9);
}

struct LeafActor: mid_lib.MidActor {
  var leaf_bonus: int = 1;
}

impl LeafActor {
  var func advance(delta: int) {
    mid_lib.MidActor.advance(self, delta);
    self.leaf_bonus += 3;
  }
}

impl base_lib.Renderable for LeafActor {
  func render_score(): int {
    return mid_lib.MidActor.render_score(self) + self.leaf_bonus;
  }
}

@test
func test_cross_module_three_level_flat_init_and_var_ancestor_dispatch(): int {
  var leaf = LeafActor {
    base_power = 10,
    kind = base_lib.BaseKind.HERO,
    mid_tier = 4,
    leaf_bonus = 2,
  };
  leaf.advance(3);
  // base_power=13, mid_tier=4+6=10, leaf_bonus=2+3=5 -> render_score=28
  return base_lib.read_render_score(leaf);
}

func run_cross_factory(factory: base_lib.CrossFactory, seed: int): int {
  return factory.build_code(seed);
}

@test
func test_cross_module_proto_alias_trait_unit_factory_and_coro(): int {
  var arena = Arena();
  let proto_base = mid_lib.CrossUnitProto { hp = 50, armor = 5 } in arena;
  var cloned = clone proto_base {
    self.hp = 40;
  };
  base_lib.apply_cross_damage(cloned, 15);
  let base_hp = proto_base.get_hp();
  let cloned_hp = cloned.get_hp();

  // Cross-module zero-field unit struct instantiated and passed as trait.
  let factory_score = run_cross_factory(mid_lib.ZeroFactory {}, 4);

  // Cross-module coroutine yielding copied cross-module struct.
  let steps = [
    base_lib.CrossStep { pos_x = 2, pos_y = 3 },
    base_lib.CrossStep { pos_x = 5, pos_y = 7 },
  ];
  var coro = mid_lib.stream_cross_steps(steps);
  var step_sum = 0;
  if let s1 ?= coro.step() {
    step_sum += s1.pos_x + s1.pos_y;
  }
  if let s2 ?= coro.step() {
    step_sum += s2.pos_x + s2.pos_y;
  }

  // base_hp=50, cloned_hp=30, factory_score=21, step_sum=17
  return base_hp * 10000 + cloned_hp * 100 + factory_score + step_sum;
}
