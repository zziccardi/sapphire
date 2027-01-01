/*
 * Helper module for cross_module_test.sp.
 * Defines an enum, a trait, and a base struct for cross-module inheritance
 * and trait dispatch E2E verification.
 */

export {
  BaseActor,
  BaseKind,
  CrossDamageable,
  CrossFactory,
  CrossStep,
  HostEngine,
  HostService,
  Renderable,
  apply_cross_damage,
  call_shared_host_service,
  read_render_score,
}

enum BaseKind {
  HERO = "hero",
  FOE  = "foe",
}

trait Renderable {
  func render_score(): int;
}

@arena_safe
trait CrossDamageable {
  func get_hp(): int;
  var func apply_delta(delta: int);
}

trait CrossFactory {
  func build_code(seed: int): int;
}

struct CrossStep {
  var pos_x: int;
  var pos_y: int;
}

trait HostService {
  static func scale(value: int): int;
}

struct HostEngine {
  var service: HostService;
}

@extern
var shared_host: HostEngine;

struct BaseActor {
  var base_power: int = 10;
  var kind: BaseKind = BaseKind.HERO;
}

impl BaseActor {
  var func advance(delta: int) {
    self.base_power += delta;
  }
}

impl Renderable for BaseActor {
  func render_score(): int {
    return self.base_power;
  }
}

func read_render_score(r: Renderable): int {
  return r.render_score();
}

func apply_cross_damage(var target: CrossDamageable, delta: int) {
  target.apply_delta(delta);
}

func call_shared_host_service(value: int): int {
  return shared_host.service.scale(value);
}
