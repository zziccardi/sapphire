/*
 * E2E Test: real_world_patterns_test.sp
 * Exercises combined language features heavily used in real applications:
 * arena-backed protos implementing traits inside maps on move-only structs,
 * nested closures capturing self/locals, var + default params, multi-return
 * match yield, and optional coroutines stored on structs.
 */

@arena_safe
trait Combatant {
  func get_hp(): int;
  var func take_damage(dmg: int);
}

proto UnitProto {
  var hp: int;
  var defense: int;
}

impl Combatant for UnitProto {
  func get_hp(): int {
    return self.hp;
  }

  var func take_damage(dmg: int) {
    let net = dmg > self.defense ? dmg - self.defense : 0;
    self.hp -= net;
  }
}

struct BattleContext {
  var arena: Arena;
  var base_unit: UnitProto?;
  var enemies: [int: UnitProto];
}

struct BattleState {
  var ctx: BattleContext;
}

func apply_hit(var target: Combatant, dmg: int) {
  target.take_damage(dmg);
}

impl BattleContext {
  static func create(): BattleContext {
    var ctx = BattleContext {
      arena = Arena(),
      base_unit = none,
      enemies = {},
    };
    let base = UnitProto { hp = 50, defense = 5 } in ctx.arena;
    let clone_1 = clone base {
      self.hp = 40;
    };
    ctx.base_unit = base;
    ctx.enemies[1] = clone_1;
    return move ctx;
  }
}

@test
func test_arena_proto_trait_in_map_on_moved_struct(): int {
  var ctx = BattleContext.create();
  var state = BattleState { ctx = move ctx };
  if var foe ?= state.ctx.enemies.get(1) {
    apply_hit(foe, 15);
  }
  let foe_hp = state.ctx.enemies[1].get_hp();
  let base_hp = state.ctx.base_unit?.get_hp() ?? 0;
  // foe_hp = 40 - (15 - 5) = 30; base_hp stays 50 (CoW isolation)
  return base_hp * 100 + foe_hp;
}

struct Renderer {
  var offset: int;
}

impl Renderer {
  func run_with_overlay(
      scale: int, overlay: ((int, int) -> int)?): int {
    let base_val = self.offset * scale;
    let combined: (int, int) -> int = (x: int, y: int) -> {
      var acc = base_val + x + y;
      if let cb ?= overlay {
        acc += cb(x, y);
      }
      return acc;
    };
    return combined(3, 4);
  }
}

@test
func test_nested_closures_capturing_self_and_local(): int {
  let r = Renderer { offset = 10 };
  let bonus = 5;
  let with_cb = r.run_with_overlay(2, (x: int, y: int) -> x * y + bonus);
  let no_cb = r.run_with_overlay(2, none);
  // with_cb = (20 + 3 + 4) + (12 + 5) = 44; no_cb = 27
  return with_cb * 100 + no_cb;
}

struct Counter {
  var value: int;
}

func step_counter(
    delta: int, var acc: Counter,
    mult: int = 1, var bonus: Counter? = none): int {
  acc.value += delta * mult;
  if var b ?= bonus {
    b.value += delta;
  }
  return acc.value;
}

@test
func test_var_param_with_defaults(): int {
  var main_c = Counter { value = 10 };
  var extra_c: Counter? = Counter { value = 2 };
  let r1 = step_counter(3, main_c);
  let r2 = step_counter(4, main_c, 2, extra_c);
  let extra_val = extra_c?.value ?? 0;
  // r1 = 13, r2 = 21, extra_val = 6 -> 13 * 1000 + 21 * 10 + 6 = 13216
  return r1 * 1000 + r2 * 10 + extra_val;
}

enum WeaponKind {
  Sword,
  Bow,
  Staff,
}

func weapon_range(kind: WeaponKind, is_boosted: bool): int, int {
  let bonus = is_boosted ? match kind {
    WeaponKind.Bow -> 1,
    ... -> 0,
  } : 0;
  match kind {
    WeaponKind.Bow -> {
      return 2, 2 + bonus;
    },
    WeaponKind.Staff -> {
      return 1, 3;
    },
    ... -> {
      return 1, 1;
    },
  }
}

@test
func test_ternary_match_and_multi_return(): int {
  let min_b, max_b = weapon_range(WeaponKind.Bow, true);
  let min_s, max_s = weapon_range(WeaponKind.Sword, true);
  // 2 * 1000 + 3 * 100 + 1 * 10 + 1 = 2311
  return min_b * 1000 + max_b * 100 + min_s * 10 + max_s;
}

func make_step_coro(limit: int): Coroutine<int> {
  var i = 1;
  while i <= limit {
    yield i * 10;
    i += 1;
  }
}

struct TurnRunner {
  var coro: Coroutine<int>?;
}

impl TurnRunner {
  var func tick(): int {
    guard var c ?= self.coro else {
      return -1;
    }
    if let val ?= c.step() {
      return val;
    }
    self.coro = none;
    return 0;
  }
}

@test
func test_optional_coroutine_on_struct_guard_step(): int {
  var runner = TurnRunner { coro = make_step_coro(3) };
  let a = runner.tick();
  let b = runner.tick();
  let c = runner.tick();
  let done = runner.tick();
  let after = runner.tick();
  // 10 + 20 + 30 + 0 + (-1) = 59
  return a + b + c + done + after;
}
