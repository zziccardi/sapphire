// End-to-end cross-backend parity tests covering Lua 5.1 / LuaJIT lowering
// optimizations: smart-ref fast paths, proxy/optional elision, proto static
// dispatch and read-only chained reads, hoisted coroutines with multi-reset,
// __init__ overwritten default elision, and hoisted constant literals.

struct Stats {
  var hp: int;
  var atk: int;
}

impl Stats {
  func scaled(mult: int, bias: int = 0): int {
    return self.hp * mult + self.atk + bias;
  }

  var func boost(delta: int) {
    self.atk += delta;
  }
}

proto ProtoActor {
  var tag: String;
  var stats: Stats;
}

impl ProtoActor {
  func score(mult: int = 1): int {
    return self.stats.hp * mult + self.stats.atk;
  }

  var func hurt(dmg: int) {
    self.stats.hp -= dmg;
  }
}

proto BossActor: ProtoActor {
  var phase: int;
}

struct InitBucket {
  var items: [int] = [];
  var counts: [String: int] = {};
  var fallback: [int] = [9];
  var base_val: int = 10;
  var bonus: int = 2;
}

impl InitBucket {
  func __init__(seed: int) {
    assert(seed >= 0);
    let prev = self.base_val;
    self.items = [seed, prev];
    self.counts = {"seed": seed};
    self.base_val = prev + seed;
    self.bonus += 3;
  }
}

struct StepDelta {
  var dx: int;
  var dy: int;
}

func emit_opt_seq(a: int, mid: int?, b: int): Coroutine<int?> {
  yield a;
  yield mid;
  yield b;
}

func make_mutable_list(): [int] {
  let fresh = [2, 4, 6];
  return fresh;
}

@test
func test_smart_ref_direct_and_optional_reordered_calls(): int {
  let sr = SharedRef(Stats { hp = 12, atk = 5 });
  var unique = Ref(Stats { hp = 8, atk = 3 });
  let opt_sr: SharedRef<Stats>? = sr.share();
  let opt_none: SharedRef<Stats>? = none;

  unique.boost(4);
  unique.hp = 10;
  let a = sr.hp + sr.atk;
  let b = sr.scaled(2, bias = 1);
  let c = opt_sr?.scaled(bias = 3, mult = 2) ?? 0;
  let d = opt_sr?.atk ?? 0;
  let e = opt_none?.hp ?? 1;
  let f = unique.hp + unique.atk;
  return a + b + c + d + e + f;
}

@test
func test_proto_static_dispatch_ro_chain_and_cow_isolation(): int {
  var arena = Arena();
  var base = ProtoActor {
    tag = "base",
    stats = Stats { hp = 20, atk = 6 },
  } in arena;
  var cloned = clone base {};
  let boss = BossActor {
    tag = "boss",
    stats = Stats { hp = 40, atk = 10 },
    phase = 2,
  } in arena;

  let before = cloned.stats.hp + cloned.score(2) + boss.score();
  cloned.hurt(5);
  cloned.stats.atk = 9;
  let after =
      base.stats.hp + cloned.stats.hp + base.stats.atk + cloned.stats.atk;
  return before * 100 + after;
}

@test
func test_coroutine_hoisted_reset_and_init_default_elision(): int {
  var seq = emit_opt_seq(4, none, 9);
  let first = (seq.step() ?? none) ?? -1;
  let second = seq.step();
  let third = (seq.step() ?? none) ?? -1;
  let fourth = seq.step();
  seq.reset();
  let again = (seq.step() ?? none) ?? -1;
  let second_is_present = second != none ? 1 : 0;
  let fourth_is_done = fourth == none ? 1 : 0;

  let bucket = InitBucket(5);
  let bucket_sum = bucket.items[0] + bucket.items[1] +
      bucket.counts["seed"] + bucket.fallback[0] +
      bucket.base_val + bucket.bonus;
  return first * 1000 + third * 100 + again * 10 +
      second_is_present + fourth_is_done + bucket_sum;
}

@test
func test_hoisted_const_literals_and_returned_isolation(): int {
  let dirs = [
    StepDelta { dx = 0, dy = -1 },
    StepDelta { dx = 0, dy = 1 },
    StepDelta { dx = -1, dy = 0 },
    StepDelta { dx = 1, dy = 0 },
  ];
  var acc = 0;
  for d in dirs {
    acc += (3 + d.dx) * 10 + (4 + d.dy);
  }
  for sign in [2, -1] {
    acc += sign;
  }

  var first = make_mutable_list();
  first.push(8);
  let second = make_mutable_list();
  return acc * 100 + first.size() * 10 + second.size();
}
