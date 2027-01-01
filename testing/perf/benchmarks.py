"""Embedded Sapphire microbenchmark workloads for transpiler benchmarks."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BenchmarkSpec:
  """Definition of a single Sapphire microbenchmark."""

  name: str
  description: str
  source: str


BENCHMARKS: tuple[BenchmarkSpec, ...] = (
  BenchmarkSpec(
    name="struct_literal_init",
    description="Plain struct literal construction & field reads",
    source="""struct Vector2D {
  var x: float;
  var y: float;
}

func run_bench(): int {
  var acc = 0.0;
  for i in range(40000) {
    let v = Vector2D { x = i as float, y = 2.5 };
    acc += v.x + v.y;
  }
  return acc as int;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="struct_ctor_init",
    description="Struct with __init__ + default args construction",
    source="""struct Entity {
  var id: int;
  var x: float;
  var y: float;
  var hp: int;
}

impl Entity {
  func __init__(id: int, x: float, y: float, hp: int = 100) {
    self.id = id;
    self.x = x;
    self.y = y;
    self.hp = hp;
  }
}

func run_bench(): int {
  var acc = 0;
  for i in range(30000) {
    let e = Entity(id = i, x = 1.0, y = 2.0);
    acc += e.id + e.hp;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="proto_clone_read",
    description="Proto creation, cloning, override reads & nested CoW",
    source="""struct Stats {
  var atk: int;
  var def: int;
}

proto Unit {
  var id: int;
  var hp: int;
  var stats: Stats;
}

func run_bench(): int {
  var arena = Arena();
  var base = Unit {
    id = 0,
    hp = 50,
    stats = Stats { atk = 12, def = 4 },
  } in arena;
  var acc = 0;
  for i in range(10000) {
    var c = clone base {
      self.id = i;
    };
    acc += c.id + c.hp + c.stats.atk;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="arena_register",
    description="Arena.register + LIFO destroy at N = 2000",
    source="""proto Item {
  var id: int;
}

func run_bench(): int {
  var arena = Arena();
  var acc = 0;
  for i in range(2000) {
    let item = Item { id = i } in arena;
    acc += item.id;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="array_index_loop",
    description="Array<int> indexing, compound assign, for-in, push & sort",
    source="""func run_bench(): int {
  var arr: [int] = [];
  for i in range(2000) {
    arr.push((i * 37) % 1000);
  }
  var acc = 0;
  for r in range(15) {
    for i in range(arr.size()) {
      arr[i] += 1;
      acc += arr[i];
    }
    for v in arr {
      acc += v;
    }
  }
  arr.sort(in_place = true);
  acc += arr[0] + (arr.last() ?? 0);
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="array_value_copy",
    description="Array<int> & flat value struct copies on assignment",
    source="""struct Point {
  var x: float;
  var y: float;
}

func run_bench(): int {
  var nums: [int] = [];
  for i in range(400) {
    nums.push(i);
  }
  var pt = Point { x = 3.0, y = 4.0 };
  var acc = 0;
  for i in range(300) {
    let copied_arr = nums;
    let copied_pt = pt;
    acc += copied_arr[0] + copied_arr[399] + (copied_pt.x as int);
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="string_ops",
    description="String + chains, f-strings, size, slice, find & contains",
    source="""func run_bench(): int {
  var acc = 0;
  let hay = "alpha-beta-gamma-delta-epsilon";
  for i in range(4000) {
    let s = "p:" + "a" + "b" + "c";
    let f = f"id={i},s={s}";
    let sub = hay.slice(6, 16);
    if hay.contains("gamma") {
      acc += f.size() + sub.size();
    }
    if let pos ?= hay.find("delta") {
      acc += pos;
    }
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="std_utf8_ops",
    description="std.utf8 size, offset, and sub calls",
    source="""import std.utf8;

func run_bench(): int {
  var acc = 0;
  let text = "Hello, world! Sapphire UTF-8 test";
  for i in range(2000) {
    let n = utf8.size(text) ?? 0;
    let off = utf8.offset(text, 8) ?? 0;
    let sub = utf8.sub(text, 0, 12);
    acc += n + off + sub.size();
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="optionals_casts_div",
    description="Optional chaining ?., ??, as T?, int as float, int / & Map",
    source="""struct Inner {
  var value: int;
}

struct Outer {
  var child: Inner?;
}

func run_bench(): int {
  var m: [String: int] = {"a": 1, "b": 2, "c": 3};
  let box: Outer? = Outer { child = Inner { value = 42 } };
  var acc = 0;
  for i in range(20000) {
    let v = box?.child?.value ?? 0;
    let f = (i as float) + 1.5;
    let q = (i + 100) / 7;
    let opt_q = q as int?;
    if m.contains("b") {
      acc += v + (f as int) + (opt_q ?? 0) + m.size();
    }
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="raii_multi_return",
    description="RAII __del__ lifecycle, multi-return RVO & coroutine step",
    source="""struct Handle {
  var id: int;
}

impl Handle {
  func __del__() {
    self.id = -1;
  }
}

func make_pair(x: int): int, int {
  let h = Handle { id = x };
  return x + 1, x + 2;
}

func counter(n: int): Coroutine<int> {
  for i in range(n) {
    yield i;
  }
}

func run_bench(): int {
  var acc = 0;
  for i in range(10000) {
    let a, b = make_pair(i);
    acc += a + b;
  }
  var c = counter(5000);
  while !c.is_done() {
    if let v ?= c.step() {
      acc += v;
    }
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="composite_struct_copy",
    description="Specialized field-wise composite Struct._copy loop",
    source="""struct Stats {
  var hp: int = 20;
  var atk: int = 8;
}

struct Unit {
  var id: int = 0;
  var stats: Stats = Stats {};
  var tags: [int] = [];
}

func run_bench(): int {
  let base = Unit {
    id = 1,
    stats = Stats { hp = 30, atk = 12 },
    tags = [1, 2, 3],
  };
  var acc = 0;
  for i in range(10000) {
    var c = copy base;
    c.stats.hp += i % 5;
    acc += c.stats.hp + c.tags[0];
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="var_param_struct_mutate",
    description="Unboxed non-reassigned table/struct var parameter mutation",
    source="""struct Counter {
  var x: int = 0;
  var y: int = 0;
}

func step(var c: Counter, dx: int) {
  c.x += dx;
  c.y += 1;
}

func run_bench(): int {
  var c = Counter { x = 0, y = 0 };
  for i in range(40000) {
    step(c, i % 7);
  }
  return c.x + c.y;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="array_sort_lambda",
    description=(
      "Hoisted non-capturing lambda + closure-free array.sort(by=...)"
    ),
    source="""struct Entry {
  var y: int = 0;
  var x: int = 0;
}

func run_bench(): int {
  var acc = 0;
  for r in range(500) {
    var entries: [Entry] = [];
    for i in range(16) {
      entries.push(Entry { y = (16 - i + r) % 7, x = i });
    }
    entries.sort(
      by = (a: Entry, b: Entry) ->
        a.y != b.y
          ? (a.y < b.y ? -1 : 1)
          : (a.x < b.x ? -1 : (a.x > b.x ? 1 : 0)),
      in_place = true);
    acc += entries[0].y + entries[15].x;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="named_arg_reordered_init",
    description="Lifted out-of-order named-field struct literal (no FNEW IIFE)",
    source="""struct Rect {
  var x: int = 0;
  var y: int = 0;
  var w: int = 0;
  var h: int = 0;
}

func next_v(i: int): int {
  return i + 1;
}

func run_bench(): int {
  var acc = 0;
  for i in range(30000) {
    let r = Rect { h = next_v(i), w = 16, y = i, x = 0 };
    acc += r.h + r.w;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="map_iter_stateless",
    description="Stateless map iteration (for k, v in m) without keys() alloc",
    source="""func run_bench(): int {
  var m: [int: int] = {};
  for i in range(32) {
    m[i] = i * 3;
  }
  var acc = 0;
  for r in range(2000) {
    for k, v in m {
      acc += k + v;
    }
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="optionals_struct_chain",
    description=(
      "Data-dependent optional struct chaining ?., ??, and guard let"
    ),
    source="""struct Payload {
  var value: int;
  var bonus: int;
}

impl Payload {
  func score(mult: int): int {
    return self.value * mult + self.bonus;
  }
}

struct Node {
  var payload: Payload?;
  var fallback: int;
}

func eval_node(n: Node, mult: int): int {
  let direct = n.payload?.score(mult) ?? n.fallback;
  guard let p ?= n.payload; p.value > 25 else {
    return direct;
  }
  return direct + p.bonus;
}

func run_bench(): int {
  var state = 1234567;
  var acc = 0;
  for i in range(40000) {
    state = (state * 1103515 + 12345) % 65521;
    let payload: Payload? = (state % 3 != 0)
      ? Payload { value = state % 100, bonus = (i % 7) + 1 }
      : none;
    let node = Node { payload = payload, fallback = state % 13 };
    let s = eval_node(node, (state % 4) + 1);
    acc = (acc + s) % 1000000007;
    state = (state + s) % 65521;
  }
  return acc;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="struct_physics_step",
    description=(
      "Stateful 2D struct physics integration with var param mutation"
    ),
    source="""struct Vec2 {
  var x: float;
  var y: float;
}

struct Body {
  var pos: Vec2;
  var vel: Vec2;
  var drag: float;
}

func integrate_step(var body: Body, dt: float) {
  body.vel.y = body.vel.y - 9.81 * dt;
  body.vel.x = body.vel.x * body.drag;
  body.vel.y = body.vel.y * body.drag;
  body.pos.x = body.pos.x + body.vel.x * dt;
  body.pos.y = body.pos.y + body.vel.y * dt;
  if body.pos.y < 0.0 {
    body.pos.y = -body.pos.y;
    body.vel.y = -body.vel.y * 0.85 + 4.0;
  }
  if body.pos.x > 100.0 || body.pos.x < -100.0 {
    body.vel.x = -body.vel.x * 0.9;
  }
}

func run_bench(): int {
  var body = Body {
    pos = Vec2 { x = 0.0, y = 25.0 },
    vel = Vec2 { x = 12.5, y = 3.2 },
    drag = 0.9995,
  };
  for i in range(60000) {
    integrate_step(body, 0.016);
    if i % 500 == 0 {
      body.vel.x = body.vel.x + 1.25;
    }
  }
  let sx = (body.pos.x * 100.0) as int;
  let sy = (body.pos.y * 100.0) as int;
  let vx = (body.vel.x * 100.0) as int;
  let vy = (body.vel.y * 100.0) as int;
  return sx + sy + vx + vy;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="shared_ref_dispatch",
    description=(
      "Repeated field reads and method calls on SharedRef<T> and Ref<T>"
    ),
    source="""struct Config {
  var base: int;
  var scale: int;
}

impl Config {
  func eval(x: int): int {
    return x * self.scale + self.base;
  }
}

func run_bench(): int {
  let cfg = SharedRef(Config { base = 3, scale = 5 });
  var total = 0;
  for i in range(60000) {
    total = (total + cfg.eval(i % 97) + cfg.base) % 1000000007;
  }
  return total;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="sparse_grid_get_or_insert",
    description=(
      "2D sparse map population via get_or_insert and in-place for-var updates"
    ),
    source="""func run_bench(): int {
  var grid: [int: [int: int]] = {};
  for r in range(40) {
    var row = grid.get_or_insert(r, {});
    for c in range(40) {
      row[c] = r * 40 + c;
    }
  }
  var total = 0;
  for round in range(150) {
    for r in range(40) {
      var row = grid.get_or_insert(r, {});
      for c in range(40) {
        total = (total + row[c] + round) % 1000000007;
      }
    }
  }
  return total;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="proto_clone_read_dispatch",
    description=(
      "Cloned proto static method dispatch and chained read-only nested fields"
    ),
    source="""struct Stats {
  var hp: int;
  var atk: int;
}

proto UnitProto {
  var stats: Stats;
  var weight: int;
}

impl UnitProto {
  func score(mult: int): int {
    return self.stats.hp * mult + self.stats.atk + self.weight;
  }
}

func run_bench(): int {
  var arena = Arena();
  let base = UnitProto {
    stats = Stats { hp = 30, atk = 8 },
    weight = 2,
  } in arena;
  let clone_a = clone base {
    self.weight = 4;
  };
  var total = 0;
  for i in range(40000) {
    total = (
      total + clone_a.stats.hp + clone_a.score((i % 3) + 1)
    ) % 1000000007;
  }
  return total;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="coroutine_create_reset",
    description=(
      "Repeated coroutine creation, stepping, and zero-wrapper reset()"
    ),
    source="""func step_pair(a: int, b: int): Coroutine<int> {
  yield a + b;
  yield a * 2 + b;
}

func run_bench(): int {
  var total = 0;
  var co = step_pair(3, 7);
  for i in range(4000) {
    co.reset();
    let x = co.step() ?? 0;
    let y = co.step() ?? 0;
    total = (total + x + y + (i % 5)) % 1000000007;
  }
  return total;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="constructed_struct_init",
    description=(
      "Repeated __init__ struct construction with collection fields overwritten"
    ),
    source="""struct Record {
  var id: int = 0;
  var values: [int] = [];
  var meta: [String: int] = {};
  var tag: String = "default";
}

impl Record {
  func __init__(id: int, a: int, b: int) {
    self.id = id;
    self.values = [a, b];
    self.meta = {"sum": a + b};
  }
}

func run_bench(): int {
  var total = 0;
  for i in range(15000) {
    let rec = Record(i, i % 17, (i + 3) % 19);
    total = (total + rec.id + rec.values[0] + rec.meta["sum"]) % 1000000007;
  }
  return total;
}

export { run_bench }
""",
  ),
  BenchmarkSpec(
    name="const_literal_loop",
    description=(
      "Function-local immutable constant array/struct literals in a hot loop"
    ),
    source="""struct Delta {
  var dx: int;
  var dy: int;
}

func step_deltas(x: int, y: int): int {
  let dirs = [
    Delta { dx = 0, dy = -1 },
    Delta { dx = 0, dy = 1 },
    Delta { dx = -1, dy = 0 },
    Delta { dx = 1, dy = 0 },
  ];
  var acc = 0;
  for d in dirs {
    acc += (x + d.dx) * 3 + (y + d.dy);
  }
  for sign in [1, -1] {
    acc += sign;
  }
  return acc;
}

func run_bench(): int {
  var total = 0;
  for i in range(40000) {
    total = (total + step_deltas(i % 17, (i + 5) % 19)) % 1000000007;
  }
  return total;
}

export { run_bench }
""",
  ),
)

