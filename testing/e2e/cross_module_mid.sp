/*
 * Intermediate helper module for cross_module_test.sp.
 * Exercises 2-level cross-module delegation, module-level trait aliases,
 * cross-module proto + @arena_safe trait, zero-field unit struct factories,
 * and cross-module coroutines yielding copied structs.
 */

import testing.e2e.cross_module_base as base_lib;

export {
  AliasDamageable,
  CrossUnitProto,
  MidActor,
  ZeroFactory,
  stream_cross_steps,
}

let AliasDamageable = base_lib.CrossDamageable;

struct MidActor: base_lib.BaseActor {
  var mid_tier: int = 2;
}

impl MidActor {
  var func advance(delta: int) {
    base_lib.BaseActor.advance(self, delta);
    self.mid_tier += delta * 2;
  }
}

impl base_lib.Renderable for MidActor {
  func render_score(): int {
    return base_lib.BaseActor.render_score(self) + self.mid_tier;
  }
}

proto CrossUnitProto {
  var hp: int = 40;
  var armor: int = 3;
}

impl AliasDamageable for CrossUnitProto {
  func get_hp(): int {
    return self.hp;
  }

  var func apply_delta(delta: int) {
    let net = delta > self.armor ? delta - self.armor : 0;
    self.hp -= net;
  }
}

struct ZeroFactory {}

impl base_lib.CrossFactory for ZeroFactory {
  func build_code(seed: int): int {
    return seed * 5 + 1;
  }
}

func stream_cross_steps(
  steps: [base_lib.CrossStep]
): Coroutine<base_lib.CrossStep> {
  for i in range(steps.size()) {
    yield copy steps[i];
  }
}
