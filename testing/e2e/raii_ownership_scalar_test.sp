/*
 * E2E Test: raii_ownership_scalar_test.sp
 * Verifies cross-backend parity (Python, Lua 5.1, and Native LLVM AOT) for
 * scalar/struct RAII destructors, LIFO ordering, drop flags on conditional
 * moves, match moves, live reassignment, loop break/continue/reinit, borrowed
 * optional unwraps, inherited/diamond deduplicated destructors, early return
 * inside `__del__`, multi-return RVO, and custom `__copy__` + `__del__`.
 */

var drop_trace: int = 0;

// Appends a single-digit event tag (1..9) to `drop_trace` in chronological
// order so every test checks exact teardown ordering with scalar integers.
func record_drop(tag: int) {
  drop_trace = drop_trace * 10 + tag;
}

// Tracked RAII resource recording its `id` on destruction.
struct Tracer {
  var id: int;
}

impl Tracer {
  func __del__() {
    record_drop(self.id);
  }
}

// Base struct with `__del__` for single and diamond inheritance tests.
struct BaseRes {
  var id: int;
}

impl BaseRes {
  func __del__() {
    record_drop(self.id);
  }
}

// Derived struct defining its own `__del__` in addition to `BaseRes.__del__`.
struct ChildRes: BaseRes {
  var child_id: int;
}

impl ChildRes {
  func __del__() {
    record_drop(self.child_id);
  }
}

// Derived struct without its own `__del__` inheriting `BaseRes.__del__`.
struct SilentChildRes: BaseRes {
  var extra: int;
}

// Shared root of a diamond inheritance hierarchy (must run only once).
struct DiamondBase {}

impl DiamondBase {
  func __del__() {
    record_drop(4);
  }
}

// Left branch of the diamond hierarchy.
struct LeftBranch: DiamondBase {
  var left_tag: int;
}

impl LeftBranch {
  func __del__() {
    record_drop(self.left_tag);
  }
}

// Right branch of the diamond hierarchy.
struct RightBranch: DiamondBase {
  var right_tag: int;
}

impl RightBranch {
  func __del__() {
    record_drop(self.right_tag);
  }
}

// Concrete diamond struct inheriting from both `LeftBranch` and `RightBranch`.
struct DiamondRes: LeftBranch, RightBranch {
  var top_tag: int;
}

impl DiamondRes {
  func __del__() {
    record_drop(self.top_tag);
  }
}

// Host whose `__del__` returns early while owning a destructible field.
struct EarlyDelHost {
  var inner: BaseRes;
  var flag: bool;
}

impl EarlyDelHost {
  func __del__() {
    record_drop(9);
    if self.flag {
      return;
    }
    record_drop(1);
  }
}

// Resource supporting both explicit `copy` via `__copy__` and RAII `__del__`.
struct CopyableRes {
  var id: int;
}

impl CopyableRes {
  func __copy__(): CopyableRes {
    return CopyableRes { id = self.id + 3 };
  }

  func __del__() {
    record_drop(self.id);
  }
}

// Helper returning a computed value before LIFO cleanup runs.
func early_return_reads_before_drop(trigger: bool): int {
  let first = Tracer { id = 4 };
  let second = Tracer { id = 5 };
  if trigger {
    return second.id * 10 + first.id;
  }
  return 0;
}

// Helper exercising conditional `move` drop-flag synthesis.
func run_conditional_move(take: bool): int {
  drop_trace = 0;
  {
    let item = Tracer { id = 7 };
    if take {
      let moved = move item;
      let _ = moved.id;
      record_drop(1);
    }
    record_drop(2);
  }
  return drop_trace;
}

// Helper exercising `match` arm conditional `move`.
func run_match_move(code: int): int {
  drop_trace = 0;
  {
    let item = Tracer { id = 3 };
    let chosen = match code {
      1 -> move item,
      ... -> Tracer { id = 9 },
    };
    record_drop(chosen.id);
  }
  return drop_trace;
}

// Helper borrowing an optional RAII value via `guard let`.
func read_via_guard(opt: Tracer?): int {
  guard let borrowed ?= opt else {
    return 0;
  }
  return borrowed.id;
}

// Helper taking an immutable borrowed `Tracer` to test move-into-borrow.
func inspect_tracer(item: Tracer): int {
  return item.id;
}

// Helper overwriting a `var` RAII parameter to verify old-value teardown.
func overwrite_tracer(var item: Tracer, next_id: int) {
  item = Tracer { id = next_id };
}

// Helper returning two RAII structs via multi-return RVO.
func make_res_pair(): BaseRes, BaseRes {
  let first = BaseRes { id = 1 };
  let second = BaseRes { id = 2 };
  return move first, move second;
}

@test
func test_lifo_nested_scopes_and_early_return_pre_capture(): int {
  drop_trace = 0;
  {
    let outer = Tracer { id = 1 };
    {
      let mid = Tracer { id = 2 };
      let inner = Tracer { id = 3 };
      let _ = mid.id + inner.id;
    }
    let _ = outer.id;
  }
  // Nested LIFO drops: 3, 2, 1.
  let early_val = early_return_reads_before_drop(true);
  // Early return reads 54 before dropping 5, then 4 -> drop_trace == 32154.
  return drop_trace * 100 + early_val;
}

@test
func test_conditional_move_drop_flag_taken_and_untaken(): int {
  // Taken: record(1), drop moved(7), record(2) -> 172.
  let taken = run_conditional_move(true);
  // Untaken: record(2), drop item(7) -> 27.
  let untaken = run_conditional_move(false);
  return taken * 100 + untaken;
}

@test
func test_match_move_drop_flag(): int {
  // code=1: record(3), drop chosen(3) -> 33.
  // code=2: record(9), drop chosen(9), drop item(3) -> 993.
  return run_match_move(1) * 1000 + run_match_move(2);
}

@test
func test_live_var_reassignment_and_self_read(): int {
  drop_trace = 0;
  var final_id = 0;
  {
    var item = Tracer { id = 2 };
    // Reads old `item.id` (2) before destroying old `2` and storing `7`.
    item = Tracer { id = item.id + 5 };
    overwrite_tracer(item = item, next_id = 8);
    final_id = item.id;
  }
  // Drops: old 2 (reassignment), old 7 (var param overwrite), final 8 -> 278.
  return drop_trace * 10 + final_id;
}

@test
func test_loop_break_continue_and_reinit_drop_flags(): int {
  drop_trace = 0;
  for i in range(4) {
    let elem = Tracer { id = i + 1 };
    let _ = elem.id;
    if i == 1 {
      continue;
    }
    if i == 2 {
      break;
    }
  }
  // Loop iterations drop 1, 2, 3 (i == 3 never entered).
  {
    var held = Tracer { id = 5 };
    for step in range(6, 8) {
      if step == 6 {
        let taken = move held;
        let _ = taken.id;
      }
      held = Tracer { id = step };
    }
  }
  // step=6: taken(5) drops, held=6 (no overwrite drop because moved).
  // step=7: overwrite drops old 6, stores 7; block exit drops 7 -> 123567.
  return drop_trace;
}

@test
func test_borrowed_optional_unwrap_and_nested_optional_drop(): int {
  drop_trace = 0;
  var guard_val = 0;
  {
    let opt: Tracer? = Tracer { id = 4 };
    if let borrowed ?= opt {
      record_drop(borrowed.id);
    }
    guard_val = read_via_guard(opt);
  }
  // Single drop of opt(4) after logging 4 -> 44.
  {
    let nested: Tracer?? = Tracer { id = 7 };
    let absent: Tracer?? = none;
    let _ = absent == none;
    if let outer ?= nested {
      if let inner ?= outer {
        record_drop(inner.id);
      }
    }
  }
  // Logs 7 then drops nested(7) once -> 4477, guard_val == 4 -> 44774.
  return drop_trace * 10 + guard_val;
}

@test
func test_move_into_borrowed_call_destroys_deterministically(): int {
  drop_trace = 0;
  {
    var first = Tracer { id = 3 };
    var second = Tracer { id = 7 };
    let seen = inspect_tracer(move first);
    record_drop(seen);
    let _ = second.id;
  }
  // `first` (3) drops right after `inspect_tracer`, then record(3), then `7`.
  return drop_trace;
}

@test
func test_inherited_diamond_fields_and_early_del_return(): int {
  drop_trace = 0;
  {
    let child = ChildRes { id = 1, child_id = 2 };
    let _ = child.id;
  }
  {
    let silent = SilentChildRes { id = 3, extra = 0 };
    let _ = silent.extra;
  }
  {
    let diamond = DiamondRes {
      left_tag = 5,
      right_tag = 6,
      top_tag = 7,
    };
    let _ = diamond.top_tag;
  }
  {
    let host = EarlyDelHost { inner = BaseRes { id = 8 }, flag = true };
    let _ = host.flag;
  }
  // Child(2,1), Silent(3), Diamond(7,6,4,5), EarlyDelHost(9,8) -> 213764598.
  return drop_trace;
}

@test
func test_multireturn_rvo_and_custom_copy_lifo(): int {
  drop_trace = 0;
  {
    let first, second = make_res_pair();
    let _ = first.id + second.id;
  }
  // Multi-return RVO drops in caller LIFO: second(2), then first(1).
  {
    let orig = CopyableRes { id = 4 };
    let dup = copy orig;
    let _ = dup.id;
  }
  // Custom copy creates id=7; LIFO drops dup(7), then orig(4) -> 2174.
  return drop_trace;
}
