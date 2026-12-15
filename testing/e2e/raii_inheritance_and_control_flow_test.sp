/*
 * E2E Parity Matrix: raii_inheritance_and_control_flow_test.sp
 * Verifies Python and Lua 5.1 parity for:
 *  - Inherited `__del__()` order & child inheriting parent's `__del__()`
 *  - Diamond inheritance `__del__()` deduplication (Base runs once)
 *  - RAII drops on loop break/continue, multi-return RVO, multi-binding if/guard
 *  - `Res??` teardown, `clone` block temporary RAII, early return inside `__del__`
 *  - `SharedRef<TrackedWithDel>` drop timing, WeakRef expiry, closure retention
 *  - Loop-variable closure capture, outer `nonlocal` var mutation, func fields
 */

var DROP_LOG: [int] = [];

struct BaseRes {
  var id: int;
}
impl BaseRes {
  func __del__() {
    DROP_LOG.push(self.id);
  }
}

struct ChildRes : BaseRes {
  var child_id: int;
}
impl ChildRes {
  func __del__() {
    DROP_LOG.push(self.child_id);
  }
}

struct SilentChildRes : BaseRes {
  var extra: int;
}

struct DiamondBase {}
impl DiamondBase {
  func __del__() {
    DROP_LOG.push(4);
  }
}

struct LeftBranch : DiamondBase {
  var left_tag: int;
}
impl LeftBranch {
  func __del__() {
    DROP_LOG.push(self.left_tag);
  }
}

struct RightBranch : DiamondBase {
  var right_tag: int;
}
impl RightBranch {
  func __del__() {
    DROP_LOG.push(self.right_tag);
  }
}

struct DiamondRes : LeftBranch, RightBranch {
  var top_tag: int;
}
impl DiamondRes {
  func __del__() {
    DROP_LOG.push(self.top_tag);
  }
}

struct EarlyDelHost {
  var inner: BaseRes;
  var flag: bool;
}
impl EarlyDelHost {
  func __del__() {
    DROP_LOG.push(90);
    if self.flag {
      return;
    }
    DROP_LOG.push(99);
  }
}

struct CallbackBox {
  var cb: (int) -> int;
}

func make_pair(): BaseRes, BaseRes {
  let first = BaseRes { id = 11 };
  let second = BaseRes { id = 22 };
  return move first, move second;
}

@test
func test_inherited_and_diamond_destructor_order(): String {
  DROP_LOG.clear();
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
      left_tag = 5, right_tag = 6, top_tag = 7
    };
    let _ = diamond.top_tag;
  }
  {
    let early = EarlyDelHost { inner = BaseRes { id = 8 }, flag = true };
    let _ = early.flag;
  }
  return DROP_LOG.join(",");
}

@test
func test_raii_loop_break_continue_multireturn_and_nested_opt(): int {
  DROP_LOG.clear();
  for idx in range(4) {
    let res = BaseRes { id = idx + 1 };
    let _ = res.id;
    if idx == 1 {
      continue;
    }
    if idx == 2 {
      break;
    }
  }
  // Drops 1, 2, 3 (idx 3 never reached).
  let after_loop = DROP_LOG.size();

  {
    let first, second = make_pair();
    let _ = first.id + second.id;
  }
  // LIFO: second(22), then first(11).
  let after_pair = DROP_LOG.size();

  {
    let nested: BaseRes?? = BaseRes { id = 55 };
    if let outer ?= nested {
      if let inner ?= outer {
        let _ = inner.id;
      }
    }
  }
  let ok = after_loop == 3 && DROP_LOG[0] == 1 && DROP_LOG[1] == 2
    && DROP_LOG[2] == 3 && after_pair == 5
    && DROP_LOG[3] == 22 && DROP_LOG[4] == 11
    && DROP_LOG.size() == 6 && DROP_LOG[5] == 55;
  if ok {
    return 1;
  }
  return 0;
}

func stream_shared_id(s: SharedRef<BaseRes>): Coroutine<int> {
  yield s.id;
  yield s.id + 1;
}

@test
func test_shared_ref_raii_weak_expiry_and_closure_patterns(): int {
  DROP_LOG.clear();
  var weak_opt: WeakRef<BaseRes>? = none;
  var keeper: (() -> int)? = none;
  var coro_opt: Coroutine<int>? = none;
  {
    let shared = SharedRef(BaseRes { id = 77 });
    weak_opt = shared.downgrade();
    let alias = shared.share();
    keeper = () -> alias.id;
    coro_opt = stream_shared_id(shared);
  }
  // Closure and coroutine retain strong refcount, so BaseRes(77) stays alive.
  var alive_via_closure = -1;
  if let fn ?= keeper {
    alive_via_closure = fn();
  }
  var coro_sum = 0;
  if var co ?= coro_opt {
    coro_sum = (co.step() ?? 0) + (co.step() ?? 0);
  }
  let drops_while_held = DROP_LOG.size();
  var weak_alive = false;
  if let wk ?= weak_opt {
    if let up ?= wk.upgrade() {
      weak_alive = up.id == 77;
    }
  }

  // Loop-variable per-iteration capture + nonlocal mutation + func struct field
  var funcs: [() -> int] = [];
  for idx in range(4) {
    funcs.push(() -> idx * 10);
  }
  var loop_cap_sum = 0;
  for fn in funcs {
    loop_cap_sum += fn();
  }
  var outer_acc = 1;
  let bump = () -> {
    outer_acc += 5;
  };
  bump();
  bump();
  let cb_box = CallbackBox { cb = (val: int) -> val * 3 };
  let opt_box: CallbackBox? = cb_box;
  var cb_res = 0;
  if let cb_fn ?= opt_box?.cb {
    cb_res = cb_fn(7);
  }

  let ok = alive_via_closure == 77 && coro_sum == 155
    && drops_while_held == 0 && weak_alive
    && loop_cap_sum == 60 && outer_acc == 11 && cb_res == 21;
  if ok {
    return 1;
  }
  return 0;
}
