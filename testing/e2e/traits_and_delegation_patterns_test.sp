/*
 * E2E Test: traits_and_delegation_patterns_test.sp
 * Exercises real-world trait and struct-delegation combinations:
 *  - `var func` default method bodies on traits and multi-level overrides
 *  - Multi-return, optional-trait, trait-array, default-param, and
 *    self-referential trait methods
 *  - Delegated child struct passing `self` as an optional trait to an
 *    inherited base method, extra helper methods inside trait `impl` blocks,
 *    and `?.` calls on mutating `var func` trait methods
 */

trait Lifecycle {
  func tag(): int;

  var func on_enter(var log: [int]) {
    log.push(self.tag() * 10 + 1);
  }

  var func on_tick(delta: int, var log: [int]) {
    log.push(self.tag() * 10 + delta);
  }
}

struct DefaultScreen {
  var code: int = 1;
}

impl Lifecycle for DefaultScreen {
  func tag(): int {
    return self.code;
  }
}

struct BaseScreen {
  var code: int = 2;
  var ticks: int = 0;
}

impl Lifecycle for BaseScreen {
  func tag(): int {
    return self.code;
  }

  var func on_tick(delta: int, var log: [int]) {
    self.ticks += delta;
    log.push(self.code * 100 + self.ticks);
  }
}

struct MidScreen: BaseScreen {
  var bonus: int = 5;
}

impl Lifecycle for MidScreen {
  var func on_tick(delta: int, var log: [int]) {
    self.ticks += delta + self.bonus;
    log.push(self.code * 100 + self.ticks);
  }
}

struct LeafScreen: MidScreen {
  var mult: int = 2;
}

impl Lifecycle for LeafScreen {
  var func on_tick(delta: int, var log: [int]) {
    self.ticks += delta * self.mult + self.bonus;
    log.push(self.code * 100 + self.ticks);
  }
}

func drive_lifecycle(var item: Lifecycle, delta: int, var log: [int]) {
  item.on_enter(log);
  item.on_tick(delta, log);
}

@test
func test_trait_var_default_method_and_multilevel_override(): int {
  var log: [int] = [];
  var screens: [Lifecycle] = [
    DefaultScreen { code = 1 },
    BaseScreen { code = 2, ticks = 0 },
    MidScreen { code = 3, ticks = 0, bonus = 5 },
    LeafScreen { code = 4, ticks = 0, bonus = 5, mult = 2 },
  ];

  for i in range(screens.size()) {
    drive_lifecycle(screens[i], 3, log);
  }

  // Entries:
  // DefaultScreen: on_enter=11, on_tick(default)=13
  // BaseScreen:    on_enter(default)=21, on_tick=203
  // MidScreen:     on_enter(default)=31, on_tick=308
  // LeafScreen:    on_enter(default)=41, on_tick=411
  var sum = 0;
  for entry in log {
    sum += entry;
  }
  return sum;
}

trait Entry {
  func value(): int;
}

struct IntEntry {
  var amount: int;
}

impl Entry for IntEntry {
  func value(): int {
    return self.amount;
  }
}

trait Slot {
  func is_open(): bool;
}

struct DoorSlot {
  var open: bool;
}

impl Slot for DoorSlot {
  func is_open(): bool {
    return self.open;
  }
}

trait Service {
  func coords(): int, int;
  func find_slot(id: int): Slot?;
  func list_entries(): [Entry];
  func scale(val: int, factor: int = 2): int;
  func duplicate(): Service;
}

struct GridService {
  var origin_x: int;
  var origin_y: int;
  var entries: [IntEntry];
  var open_id: int;
}

impl Service for GridService {
  func coords(): int, int {
    return self.origin_x, self.origin_y;
  }

  func find_slot(id: int): Slot? {
    if id == self.open_id {
      return DoorSlot { open = true };
    }
    if id == self.open_id + 1 {
      return DoorSlot { open = false };
    }
    return none;
  }

  func list_entries(): [Entry] {
    var out: [Entry] = [];
    for item in self.entries {
      out.push(copy item);
    }
    return out;
  }

  func scale(val: int, factor: int = 2): int {
    return val * factor;
  }

  func duplicate(): Service {
    return GridService {
      origin_x = self.origin_x + 1,
      origin_y = self.origin_y + 2,
      entries = copy self.entries,
      open_id = self.open_id,
    };
  }
}

func query_optional_service(svc: Service?, slot_id: int): int {
  if let slot ?= svc?.find_slot(slot_id) {
    return slot.is_open() ? 10 : 5;
  }
  return 0;
}

@test
func test_trait_multi_return_optional_array_default_and_self_return(): int {
  let svc: Service = GridService {
    origin_x = 4,
    origin_y = 7,
    entries = [IntEntry { amount = 10 }, IntEntry { amount = 25 }],
    open_id = 3,
  };
  let cx, cy = svc.coords();
  let dup = svc.duplicate();
  let dx, dy = dup.coords();

  var entry_sum = 0;
  for item in svc.list_entries() {
    entry_sum += item.value();
  }

  let s_def = svc.scale(6);
  let s_ov = svc.scale(6, 3);
  let q_open = query_optional_service(svc, 3);
  let q_closed = query_optional_service(svc, 4);
  let q_missing = query_optional_service(svc, 9);
  let q_none = query_optional_service(none, 3);

  // cx=4, cy=7, dx=5, dy=9 -> coord_sum = 25
  // entry_sum = 35, s_def = 12, s_ov = 18
  // q_open = 10, q_closed = 5, q_missing = 0, q_none = 0 -> q_sum = 15
  // Total = 25 + 35 + 12 + 18 + 15 = 105
  return cx + cy + dx + dy + entry_sum + s_def + s_ov + q_open + q_closed
    + q_missing + q_none;
}

@arena_safe
trait OverlayHook {
  func paint(offset_x: int, offset_y: int): int;
}

@arena_safe
trait PanelState {
  var func handle_action(code: int): int;
  func draw_panel(): int;
}

trait StepDriver {
  var func advance(delta: int);
  func read_total(): int;
}

struct AccumDriver {
  var total: int = 0;
}

impl StepDriver for AccumDriver {
  var func advance(delta: int) {
    self.total += delta;
  }

  func read_total(): int {
    return self.total;
  }
}

struct BasePanel {
  var offset_x: int = 3;
  var offset_y: int = 4;
  var driver: StepDriver? = none;
}

impl BasePanel {
  func render_with(hook: OverlayHook? = none): int {
    let base_score = self.offset_x * 10 + self.offset_y;
    let overlay_score = hook?.paint(self.offset_x, self.offset_y) ?? 0;
    return base_score + overlay_score;
  }

  var func tick_driver(delta: int) {
    self.driver?.advance(delta);
  }
}

struct ChildPanel: BasePanel {
  var tint: int = 5;
  var mode: int = 0;
}

impl OverlayHook for ChildPanel {
  func paint(offset_x: int, offset_y: int): int {
    return (offset_x + offset_y) * self.tint;
  }
}

impl PanelState for ChildPanel {
  // Helper method declared inside a trait impl block and invoked via `self`.
  var func apply_mode_step(step: int): int {
    self.mode += step;
    self.tick_driver(step * 2);
    return self.mode;
  }

  var func handle_action(code: int): int {
    return self.apply_mode_step(code);
  }

  func draw_panel(): int {
    return self.render_with(hook = self);
  }
}

@test
func test_delegated_self_as_optional_trait_and_opt_var_trait_call(): int {
  var active = ChildPanel {
    offset_x = 3,
    offset_y = 4,
    driver = AccumDriver { total = 10 },
    tint = 5,
    mode = 1,
  };
  var idle = ChildPanel {
    offset_x = 2,
    offset_y = 1,
    driver = none,
    tint = 2,
    mode = 0,
  };

  let m1 = active.handle_action(4);
  let m2 = idle.handle_action(3);
  let d1 = active.draw_panel();
  let d2 = idle.draw_panel();
  let drv_active = active.driver?.read_total() ?? -1;
  let drv_idle = idle.driver?.read_total() ?? 0;

  // active: m1=5, driver=10+8=18, d1=34+(7*5)=69
  // idle:   m2=3, driver=none(0), d2=21+(3*2)=27
  // (5+3)*1000 + (69+27)*10 + 18 + 0 = 8000 + 960 + 18 = 8978
  return (m1 + m2) * 1000 + (d1 + d2) * 10 + drv_active + drv_idle;
}
