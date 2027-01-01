/*
 * E2E Test: control_flow_and_ergonomics_patterns_test.sp
 * Exercises control-flow, optional, match, multi-return, and collection
 * combinations:
 *  - Chained `else if let` / `else if var`, dependent multi-binding `if let`,
 *    `guard let` over `?.`, `if let` over `opt?.method()`, `a?.b ?? c?.d`,
 *    discarded mutating `?.` call, and `opt1 != opt2` equality
 *  - Statement `match` mixing expression & block arms, `match opt ?? ""`,
 *    multi-pattern enum `match` returning `none`, exhaustive enum `match`
 *    multi-yield, and stateful string `match` in `var func`
 *  - 4-value optional multi-return, 4-target reassignment, and `_` discards
 *  - Nested `[int: [int: bool]]` falsiness parity (`false` vs `none`),
 *    `for k, v in self.map`, f-string member access, `sort` expression lambda
 *    inside a method, and contextual keyword `static func switch`
 */

enum Heading {
  NORTH,
  SOUTH,
  EAST,
  WEST,
}

struct OptConfig {
  var primary: int? = none;
  var secondary: int? = none;
}

struct NodeWrap {
  var items: [int]?;
}

struct MutableBox {
  var count: int = 0;
}

impl MutableBox {
  var func bump(delta: int): bool {
    self.count += delta;
    return self.count > 0;
  }

  func compute(mult: int): int? {
    if mult <= 0 {
      return none;
    }
    return self.count * mult;
  }
}

struct BoxHolder {
  var box: MutableBox? = none;
}

struct OuterMeta {
  var inner: InnerMeta? = none;
}

struct InnerMeta {
  var preferred: String? = none;
  var fallback: String? = none;
}

func resolve_config(cfg: OptConfig): int {
  if let p ?= cfg.primary {
    return p * 10;
  } else if let s ?= cfg.secondary {
    return s;
  } else {
    return -1;
  }
}

func lookup_child(key: int): int? {
  if key == 5 {
    return 42;
  }
  return none;
}

func first_item_positive(nodes: [int: NodeWrap], id: int): int {
  guard let items ?= nodes.get(id)?.items; !items.empty() else {
    return -1;
  }
  return items[0];
}

func backtrack_sum(
  parents: [int: [int: int]],
  start_y: int,
  start_x: int
): int {
  var cur_y = start_y;
  var cur_x = start_x;
  var acc = 0;
  var steps = 0;
  while steps < 5 {
    guard let prev_x ?= parents.get(cur_y)?.get(cur_x) else {
      break;
    }
    acc += prev_x;
    cur_x = prev_x;
    steps += 1;
  }
  return acc;
}

@test
func test_else_if_let_dependent_if_let_guard_opt_chain_and_opt_eq(): int {
  let c1 = resolve_config(OptConfig { primary = 3, secondary = 9 });
  let c2 = resolve_config(OptConfig { primary = none, secondary = 7 });
  let c3 = resolve_config(OptConfig {});

  let seed: int? = 5;
  var dep_val = 0;
  if let k ?= seed; let found ?= lookup_child(k) {
    dep_val = found;
  }

  let nodes: [int: NodeWrap] = {
    1: NodeWrap { items = [11, 22] },
    2: NodeWrap { items = [] },
    3: NodeWrap { items = none },
  };
  let g1 = first_item_positive(nodes, 1);
  let g2 = first_item_positive(nodes, 2);
  let g3 = first_item_positive(nodes, 3);
  let g4 = first_item_positive(nodes, 9);

  let parents: [int: [int: int]] = {0: {3: 2, 2: 1}};
  let bt = backtrack_sum(parents, 0, 3);

  var holder = BoxHolder { box = MutableBox { count = 4 } };
  let _ = holder.box?.bump(6);
  var computed = 0;
  if let val ?= holder.box?.compute(2) {
    computed = val;
  }

  let meta: OuterMeta? = OuterMeta {
    inner = InnerMeta { preferred = none, fallback = "ok" },
  };
  let chosen = meta?.inner?.preferred ?? meta?.inner?.fallback ?? "miss";

  let h1: Heading? = Heading.NORTH;
  let h2: Heading? = Heading.SOUTH;
  let h3: Heading? = none;
  let h4: Heading? = none;
  var eq_score = 0;
  if h1 != h2 { eq_score += 1; }
  if h1 != h3 { eq_score += 2; }
  if h3 == h4 { eq_score += 4; }
  if h1 == Heading.NORTH { eq_score += 8; }

  // c1=30, c2=7, c3=-1 -> 36
  // dep_val=42, g1=11, g2=-1, g3=-1, g4=-1 -> g_sum=8, bt=2+1=3
  // computed=(4+6)*2=20, chosen.size()=2, eq_score=15
  // Total = 36 + 42 + 8 + 3 + 20 + 2 + 15 = 126
  return c1 + c2 + c3 + dep_val + g1 + g2 + g3 + g4 + bt + computed
    + chosen.size() + eq_score;
}

func parse_heading(raw: String?): Heading? {
  return match raw ?? "" {
    "n", "N" -> Heading.NORTH,
    "s", "S" -> Heading.SOUTH,
    "e", "E" -> Heading.EAST,
    "w", "W" -> Heading.WEST,
    ... -> none,
  };
}

func heading_delta(dir: Heading): int, int {
  return match dir {
    Heading.NORTH -> { yield 0, -1; },
    Heading.SOUTH -> { yield 0, 1; },
    Heading.EAST -> { yield 1, 0; },
    Heading.WEST -> { yield -1, 0; },
  };
}

struct ActionMachine {
  var armed: bool = false;
  var log_sum: int = 0;
}

impl ActionMachine {
  var func run_cmd(cmd: String): String {
    return match cmd {
      "ARM" -> {
        if !self.armed {
          self.armed = true;
          yield "ARMED";
        } else {
          yield "ALREADY";
        }
      },
      "FIRE" -> {
        if self.armed {
          self.log_sum += 10;
          yield "FIRED";
        } else {
          yield "SAFE";
        }
      },
      ... -> "UNKNOWN",
    };
  }

  var func add_log(delta: int) {
    self.log_sum += delta;
  }

  var func apply_heading(dir: Heading) {
    match dir {
      Heading.NORTH -> self.add_log(1),
      Heading.SOUTH -> self.add_log(2),
      Heading.EAST -> {
        self.log_sum += 3;
      },
      Heading.WEST -> {
        self.log_sum += 4;
      },
    };
  }
}

@test
func test_match_mixed_arms_coalesce_subject_and_stateful_yield(): int {
  let d_n = parse_heading("N");
  let d_bad = parse_heading(none);
  var dx = 0;
  var dy = 0;
  if let dir ?= d_n {
    dx, dy = heading_delta(dir);
  }
  let bad_bonus = d_bad == none ? 1 : 0;

  var machine = ActionMachine {};
  let s1 = machine.run_cmd("FIRE");
  let s2 = machine.run_cmd("ARM");
  let s3 = machine.run_cmd("ARM");
  let s4 = machine.run_cmd("FIRE");
  let s5 = machine.run_cmd("NOOP");
  machine.apply_heading(Heading.NORTH);
  machine.apply_heading(Heading.EAST);

  var label_score = 0;
  if s1 == "SAFE" { label_score += 1; }
  if s2 == "ARMED" { label_score += 2; }
  if s3 == "ALREADY" { label_score += 4; }
  if s4 == "FIRED" { label_score += 8; }
  if s5 == "UNKNOWN" { label_score += 16; }

  // dx=0, dy=-1, bad_bonus=1, log_sum=10+1+3=14, label_score=31
  return machine.log_sum * 100 + label_score + bad_bonus + dx - dy;
}

func compute_bounds(has_data: bool): int?, int?, int?, int? {
  if !has_data {
    return none, none, none, none;
  }
  return 1, 2, 10, 20;
}

func quad_values(base: int): int, int, int, int {
  return base + 1, base + 2, base + 3, base + 4;
}

func pair_values(): int, int {
  return 7, 13;
}

@test
func test_quad_multi_return_reassign_and_partial_discard(): int {
  let min_x, min_y, max_x, max_y = compute_bounds(true);
  let n1, n2, n3, n4 = compute_bounds(false);
  let none_ok = n1 == none && n2 == none && n3 == none && n4 == none ? 1 : 0;

  var a = 0;
  var b = 0;
  var c = 0;
  var d = 0;
  a, b, c, d = quad_values(10);

  let first_only, _ = pair_values();
  let _, second_only = pair_values();
  let _, _ = pair_values();

  // bounds: 1+2+10+20=33, quad: 11+12+13+14=50, pair: 7+13=20, none_ok=1
  return (min_x ?? 0) + (min_y ?? 0) + (max_x ?? 0) + (max_y ?? 0)
    + a + b + c + d + first_only + second_only + none_ok;
}

struct SortEntry {
  var rank: int;
  var sub: int;
  var label: String;
}

struct Catalog {
  var weights: [String: int];
  var entries: [SortEntry];
}

impl Catalog {
  func sum_weights(): int {
    var total = 0;
    for _k, v in self.weights {
      total += v;
    }
    return total;
  }

  var func sort_entries() {
    self.entries.sort(
      by = (left: SortEntry, right: SortEntry) -> left.rank != right.rank
        ? (left.rank < right.rank ? -1 : 1)
        : (left.sub < right.sub ? -1 : (left.sub > right.sub ? 1 : 0)),
      in_place = true
    );
  }
}

struct ModeRouter {}

impl ModeRouter {
  static func switch(code: int): int {
    return code * 3 + 1;
  }
}

@test
func test_bool_grid_member_map_iter_fstring_sort_and_switch_method(): int {
  var grid: [int: [int: bool]] = {
    0: {0: true, 1: false},
  };
  // Verify stored `false` is NOT conflated with missing `none`.
  let stored_true = grid.get(0)?.get(0) ?? false;
  let stored_false_coalesce_true = grid.get(0)?.get(1) ?? true;
  let missing_coalesce_true = grid.get(0)?.get(2) ?? true;
  var saw_stored_false = false;
  if let val ?= grid.get(0)?.get(1) {
    saw_stored_false = !val;
  }
  var grid_score = 0;
  if stored_true { grid_score += 1; }
  if !stored_false_coalesce_true { grid_score += 2; }
  if missing_coalesce_true { grid_score += 4; }
  if saw_stored_false { grid_score += 8; }

  var catalog = Catalog {
    weights = {"a": 4, "b": 6},
    entries = [
      SortEntry { rank = 2, sub = 1, label = "c" },
      SortEntry { rank = 1, sub = 5, label = "b" },
      SortEntry { rank = 1, sub = 2, label = "a" },
    ],
  };
  let weight_sum = catalog.sum_weights();
  catalog.sort_entries();

  let top = catalog.entries[0];
  let summary = f"{top.label}:{top.rank},{top.sub}";
  let fstr_ok = summary == "a:1,2" ? 1 : 0;
  let switched = ModeRouter.switch(7);

  // grid_score=15, weight_sum=10, fstr_ok=1, switched=22,
  // entries[0].sub=2, entries[1].sub=5, entries[2].rank=2
  return grid_score * 1000 + weight_sum * 10 + fstr_ok + switched
    + catalog.entries[0].sub + catalog.entries[1].sub + catalog.entries[2].rank;
}
