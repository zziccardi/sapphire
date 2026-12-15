/*
 * E2E Parity Matrix: coroutines_advanced_test.sp
 * Verifies Python and Lua 5.1 parity for:
 *  - Coroutine<void> with bare `yield;`, is_done(), reset()
 *  - Coroutine<int?> distinguishing yielded `none` from exhaustion (int??)
 *  - Instance (var func) & static coroutine methods on structs
 *  - Yielding coroutine lambdas & `yield` inside `match` statement arms
 *  - Scoped RAII cleanup between yields & stored coroutine retaining SharedRef
 */

var VOID_TICKS: int = 0;
var SCOPED_DROPS: int = 0;

struct ScopedGuard {
  var tag: int;
}
impl ScopedGuard {
  func __del__() {
    SCOPED_DROPS = SCOPED_DROPS * 10 + self.tag;
  }
}

struct SharedPayload {
  var value: int;
}
impl SharedPayload {
  func __del__() {
    SCOPED_DROPS += 1000;
  }
}

struct Ticker {
  var count: int;
}
impl Ticker {
  var func run_steps(limit: int): Coroutine<int> {
    var idx = 0;
    while idx < limit {
      self.count += 1;
      yield self.count;
      idx += 1;
    }
  }

  static func static_seq(start: int): Coroutine<int> {
    yield start;
    yield start + 10;
  }
}

func void_ticker(): Coroutine<void> {
  VOID_TICKS += 1;
  yield;
  VOID_TICKS += 10;
  yield;
  VOID_TICKS += 100;
}

func opt_stream(): Coroutine<int?> {
  yield 5;
  yield none;
  yield 9;
}

func match_yielder(mode: int): Coroutine<int> {
  match mode {
    1 -> {
      yield 11;
      yield 12;
    },
    ... -> {
      yield 21;
    },
  }
}

func raii_between_yields(): Coroutine<int> {
  {
    let guard_a = ScopedGuard { tag = 1 };
    let _ = guard_a.tag;
  }
  yield 10;
  {
    let guard_b = ScopedGuard { tag = 2 };
    let _ = guard_b.tag;
  }
  yield 20;
}

func hold_shared(payload: SharedRef<SharedPayload>): Coroutine<int> {
  yield payload.value;
  yield payload.value + 5;
}

@test
func test_coroutine_void_and_reset(): int {
  VOID_TICKS = 0;
  var co = void_ticker();
  co.step();
  let t1 = VOID_TICKS;
  co.step();
  let t2 = VOID_TICKS;
  co.step();
  let done1 = co.is_done();
  co.reset();
  let done_after_reset = co.is_done();
  co.step();
  if t1 == 1 && t2 == 11 && done1 && !done_after_reset && VOID_TICKS == 112 {
    return 1;
  }
  return 0;
}

@test
func test_coroutine_optional_element_vs_exhaustion(): int {
  var co = opt_stream();
  var s1 = -1;
  if let outer ?= co.step() {
    s1 = outer ?? -2;
  }
  var s2 = -1;
  if let outer ?= co.step() {
    if let val ?= outer {
      s2 = val;
    } else {
      s2 = 77;
    }
  }
  var s3 = -1;
  if let outer ?= co.step() {
    s3 = outer ?? -2;
  }
  var s4 = 0;
  if let _ ?= co.step() {
    s4 = 99;
  } else {
    s4 = 1;
  }
  if s1 == 5 && s2 == 77 && s3 == 9 && s4 == 1 {
    return 1;
  }
  return 0;
}

@test
func test_coroutine_methods_lambdas_match_and_raii(): int {
  var ticker = Ticker { count = 0 };
  var inst_co = ticker.run_steps(2);
  let i1 = inst_co.step() ?? 0;
  let i2 = inst_co.step() ?? 0;

  var stat_co = Ticker.static_seq(4);
  let st1 = stat_co.step() ?? 0;
  let st2 = stat_co.step() ?? 0;

  let make_lam = () -> Coroutine<int> {
    yield 3;
    yield 6;
  };
  var lam_co = make_lam();
  let l1 = lam_co.step() ?? 0;
  let l2 = lam_co.step() ?? 0;

  var match_co = match_yielder(1);
  let m1 = match_co.step() ?? 0;
  let m2 = match_co.step() ?? 0;

  SCOPED_DROPS = 0;
  var raii_co = raii_between_yields();
  let r1 = raii_co.step() ?? 0;
  let drops_mid = SCOPED_DROPS;
  let r2 = raii_co.step() ?? 0;
  let drops_end = SCOPED_DROPS;

  var stored_co: Coroutine<int>? = none;
  {
    let shared = SharedRef(SharedPayload { value = 40 });
    stored_co = hold_shared(shared.share());
  }
  let sh1 = stored_co?.step() ?? 0;
  let sh2 = stored_co?.step() ?? 0;

  let ok = i1 == 1 && i2 == 2 && ticker.count == 2
    && st1 == 4 && st2 == 14 && l1 == 3 && l2 == 6
    && m1 == 11 && m2 == 12
    && r1 == 10 && drops_mid == 1 && r2 == 20 && drops_end == 12
    && sh1 == 40 && sh2 == 45;
  if ok {
    return 1;
  }
  return 0;
}
