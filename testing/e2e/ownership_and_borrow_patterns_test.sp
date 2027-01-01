/*
 * E2E Test: ownership_and_borrow_patterns_test.sp
 * Exercises ownership, borrowing, and default-allocation combinations:
 *  - Fresh-per-call map-literal and struct-initializer parameter defaults
 *  - Struct field defaults calling static factories, arithmetic, and unary ops
 *  - `if var ... else` container insert-or-mutate and `if var` inside loops
 *    on sibling map-of-trait-arrays and stored mutating closures
 *  - NLL release inside `if var s ?= self.field` before calling `self.method()`
 *  - Multi-way split field borrows and multi-hop named `var opt: T? = none`
 *  - `SharedRef<T>` in enum/string maps with custom `__copy__()`, `?.share()`,
 *    and copying optional fields through `SharedRef` auto-deref
 *  - `copy` in array/map literals, `(copy opt) ?? []`, and `yield copy arr[i]`
 */

struct StepClock {
  var tick: int;
}

impl StepClock {
  static func create(): StepClock {
    return StepClock { tick = 10 };
  }
}

struct ScoringCfg {
  var weight: int = 3;
  var bonus: int = 2;
}

struct WorkerState {
  var clock: StepClock = StepClock.create();
  var span: int = 8 * 3;
  var cursor: int = -1;
}

func score_with_defaults(
  x: int,
  y: int,
  blocked: [int: [int: bool]] = {},
  cfg: ScoringCfg = ScoringCfg {}
): int {
  var local_blocked = copy blocked;
  var is_blocked = local_blocked.get(y)?.get(x) ?? false;
  if var row ?= local_blocked.get(y) {
    row[x] = true;
  } else {
    local_blocked[y] = {x: true};
  }
  let base = is_blocked ? 0 : cfg.weight * 10 + cfg.bonus;
  return base + local_blocked.size();
}

@test
func test_mutable_defaults_and_nonliteral_field_defaults(): int {
  // First call mutates its own copy of default `{}`; second call must see a
  // fresh empty default map and fresh ScoringCfg with zero cross-call aliasing.
  let r1 = score_with_defaults(1, 2);
  let r2 = score_with_defaults(1, 2);
  let r3 = score_with_defaults(
    1,
    2,
    blocked = {2: {1: true}},
    cfg = ScoringCfg { weight = 5, bonus = 1 }
  );

  var w1 = WorkerState {};
  w1.clock.tick += 5;
  w1.cursor = 7;
  let w2 = WorkerState {};

  // r1=33, r2=33, r3=1
  // w1.clock.tick=15, w2.clock.tick=10, w2.span=24, w2.cursor=-1
  return (r1 + r2 + r3) * 100 + w1.clock.tick + w2.clock.tick + w2.span
    + w2.cursor;
}

enum Topic {
  ALPHA = "alpha",
  BETA = "beta",
}

struct EventPayload {
  var amount: int;
  var tag: int? = none;
}

trait EventHandler {
  var func on_event(payload: EventPayload);
  func read_total(): int;
}

struct CountingHandler {
  var total: int = 0;
}

impl EventHandler for CountingHandler {
  var func on_event(payload: EventPayload) {
    self.total += payload.amount;
  }

  func read_total(): int {
    return self.total;
  }
}

struct DispatchSlot {
  var is_handler: bool;
  var index: int;
}

struct EventBroker {
  var callbacks: [Topic: [(EventPayload) -> void]] = {};
  var handlers: [Topic: [EventHandler]] = {};
  var order: [Topic: [DispatchSlot]] = {};
}

impl EventBroker {
  var func subscribe_cb(topic: Topic, cb: (EventPayload) -> void) {
    var idx = 0;
    if var list ?= self.callbacks.get(topic) {
      idx = list.size();
      list.push(cb);
    } else {
      self.callbacks[topic] = [cb];
    }

    let slot = DispatchSlot { is_handler = false, index = idx };
    if var seq ?= self.order.get(topic) {
      seq.push(slot);
    } else {
      self.order[topic] = [slot];
    }
  }

  var func subscribe_handler(topic: Topic, move handler: EventHandler) {
    var idx = 0;
    if var list ?= self.handlers.get(topic) {
      idx = list.size();
      list.push(move handler);
    } else {
      self.handlers[topic] = [move handler];
    }

    let slot = DispatchSlot { is_handler = true, index = idx };
    if var seq ?= self.order.get(topic) {
      seq.push(slot);
    } else {
      self.order[topic] = [slot];
    }
  }

  var func publish(topic: Topic, payload: EventPayload) {
    if let seq ?= self.order.get(topic) {
      for slot in seq {
        if slot.is_handler {
          if var list ?= self.handlers.get(topic) {
            list[slot.index].on_event(payload);
          }
        } else if let cbs ?= self.callbacks.get(topic) {
          let cb = cbs[slot.index];
          cb(payload);
        }
      }
    }
  }
}

@test
func test_if_var_else_and_loop_trait_map_dispatch(): int {
  var cb_sum = 0;
  var broker = EventBroker {};

  broker.subscribe_handler(Topic.ALPHA, CountingHandler { total = 5 });
  broker.subscribe_cb(Topic.ALPHA, (payload) -> {
    if let t ?= payload.tag; t > 0 {
      cb_sum += payload.amount + t;
    }
  });
  broker.subscribe_handler(Topic.ALPHA, CountingHandler { total = 10 });

  broker.publish(Topic.ALPHA, EventPayload { amount = 4, tag = 2 });
  broker.publish(Topic.ALPHA, EventPayload { amount = 7, tag = none });

  var handler_sum = 0;
  if let list ?= broker.handlers.get(Topic.ALPHA) {
    for h in list {
      handler_sum += h.read_total();
    }
  }
  // handler[0] = 5+4+7 = 16, handler[1] = 10+4+7 = 21 -> handler_sum = 37
  // cb_sum = (4+2) = 6
  return handler_sum * 100 + cb_sum;
}

struct SessionCursor {
  var step: int = 0;
  var limit: int = 2;
}

impl SessionCursor {
  var func advance_step(): bool {
    if self.step < self.limit {
      self.step += 1;
      return true;
    }
    return false;
  }
}

struct SessionHost {
  var cursor: SessionCursor? = none;
  var reloads: int = 0;
}

impl SessionHost {
  var func reload_view() {
    self.reloads += 1;
  }

  var func advance(): int {
    if var cur ?= self.cursor {
      if cur.advance_step() {
        self.reload_view();
        return 1;
      }
      self.reload_view();
      return 2;
    }
    self.reload_view();
    return 0;
  }
}

struct StreamRng {
  var values: [int];
  var pos: int = 0;
}

impl StreamRng {
  var func next_val(): int {
    let idx = self.pos < self.values.size() ? self.pos : 0;
    self.pos += 1;
    return self.values[idx];
  }
}

func inner_roll(base: int, var stream: StreamRng? = none): int {
  if var s ?= stream {
    return base + s.next_val();
  }
  return base;
}

func outer_roll(base: int, var stream: StreamRng? = none): int {
  let first = inner_roll(base, stream = stream);
  let second = inner_roll(base, stream = stream);
  return first + second;
}

struct SubStore {
  var items: [int];
  var factor: int;
}

struct SplitCoordinator {
  var store: SubStore;
  var tally: int;
  var log: [int];
}

func combine_borrows(
  items: [int],
  store: SubStore,
  var tally: int,
  var log: [int]
): int {
  var sum = 0;
  for v in items {
    sum += v * store.factor;
  }
  tally += sum;
  log.push(tally);
  return tally;
}

impl SplitCoordinator {
  var func run_step(): int {
    return combine_borrows(
      self.store.items,
      self.store,
      self.tally,
      self.log
    );
  }
}

@test
func test_nll_if_var_self_field_split_borrows_and_opt_var_forward(): int {
  var host = SessionHost { cursor = SessionCursor { step = 0, limit = 1 } };
  let a1 = host.advance();
  let a2 = host.advance();
  host.cursor = none;
  let a3 = host.advance();

  var stream: StreamRng? = StreamRng { values = [3, 8], pos = 0 };
  let rolled = outer_roll(10, stream = stream);
  let fallback = outer_roll(10);

  var coord = SplitCoordinator {
    store = SubStore { items = [2, 3], factor = 4 },
    tally = 5,
    log = [],
  };
  let split_res = coord.run_step();

  // a1=1, a2=2, a3=0, reloads=3 -> host_part = 1+2+0+3 = 6
  // rolled = (10+3)+(10+8) = 31, fallback = 20
  // split_res = 5 + (2*4 + 3*4) = 25, log.size() = 1
  return host.reloads * 10000 + (a1 + a2 + a3) * 1000 + rolled * 10
    + fallback + split_res + coord.log.size();
}

enum AssetKey {
  PANEL = "panel",
  ICON = "icon",
}

struct RectSpec {
  var width: int;
  var height: int;
}

struct AssetEntry {
  var label: String?;
  var bounds: RectSpec?;
  var weight: int;
}

struct AssetCache {
  var by_key: [AssetKey: SharedRef<AssetEntry>] = {};
  var by_name: [String: SharedRef<AssetEntry>] = {};
}

impl AssetCache {
  func __copy__(): AssetCache {
    var copied_keys: [AssetKey: SharedRef<AssetEntry>] = {};
    for k, v in self.by_key {
      copied_keys[k] = v.share();
    }
    var copied_names: [String: SharedRef<AssetEntry>] = {};
    for k, v in self.by_name {
      copied_names[k] = v.share();
    }
    return AssetCache { by_key = copied_keys, by_name = copied_names };
  }

  func fetch_by_name(name: String): SharedRef<AssetEntry>? {
    return self.by_name.get(name)?.share();
  }
}

func measure_asset(entry: SharedRef<AssetEntry>): int {
  guard let lbl ?= entry.label else {
    return -1;
  }
  let rect_copy = copy entry.bounds;
  let area = (rect_copy?.width ?? 0) * (rect_copy?.height ?? 0);
  return lbl.size() * 10 + area + entry.weight;
}

@test
func test_shared_ref_maps_custom_copy_opt_share_and_field_copy(): int {
  var cache = AssetCache {};
  let panel = SharedRef(AssetEntry {
    label = "box",
    bounds = RectSpec { width = 4, height = 5 },
    weight = 2,
  });
  cache.by_key[AssetKey.PANEL] = panel.share();
  cache.by_name["panel"] = move panel;

  if let shared_ref ?= cache.by_name.get("panel")?.share() {
    cache.by_name["alias"] = shared_ref.share();
  }

  let cloned_cache = copy cache;
  var score = 0;
  if let fetched ?= cloned_cache.fetch_by_name("alias") {
    score = measure_asset(fetched);
  }
  let weak_opt = cloned_cache.by_name.get("alias")?.downgrade();
  let upgraded_weight = weak_opt?.upgrade()?.weight ?? 0;
  let miss_val = cloned_cache.fetch_by_name("missing") == none ? 1 : 0;

  // label="box"(3)*10 + 4*5(20) + 2 = 52; upgraded_weight = 2; miss_val = 1
  return score * 100 + upgraded_weight * 10 + miss_val;
}

struct Waypoint {
  var x: int;
  var y: int;
}

func stream_waypoints(points: [Waypoint]): Coroutine<Waypoint> {
  for i in range(points.size()) {
    yield copy points[i];
  }
}

@test
func test_copy_in_literals_coalesce_and_coroutine_yield(): int {
  var origin = Waypoint { x = 3, y = 4 };
  var list = [copy origin];
  var table: [int: Waypoint] = {1: copy origin};
  origin.x = 99;

  var opt_arr: [int]? = [10, 20];
  var dup_arr = (copy opt_arr) ?? [];
  dup_arr.push(30);
  let empty_opt: [int]? = none;
  let fallback_arr = (copy empty_opt) ?? [];

  var src_points = [Waypoint { x = 1, y = 2 }, Waypoint { x = 5, y = 6 }];
  var coro = stream_waypoints(src_points);
  var first_x = 0;
  var step1 = coro.step();
  if var wp ?= step1 {
    first_x = wp.x;
    wp.x = 77;
  }
  var second_x = 0;
  if let wp ?= coro.step() {
    second_x = wp.x;
  }
  // Mutating the yielded copy must not affect src_points[0].x (still 1).
  let intact_ok = src_points[0].x == 1 && second_x == 5 ? 1 : 0;
  let opt_size = opt_arr?.size() ?? 0;
  return list[0].x * 1000 + table[1].x * 100 + dup_arr.size() * 10
    + opt_size + fallback_arr.size() + first_x + intact_ok;
}
