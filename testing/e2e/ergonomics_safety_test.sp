struct Fighter {
  var hp: int;
}

impl Fighter {
  var func boost(amount: int) {
    self.hp += amount;
  }
}

enum Direction {
  North,
  South,
}

proto Slime {
  var hp: int;
}

var g_boss = Fighter { hp = 50 };

func apply_fn(f: (int) -> int, x: int): int {
  return f(x);
}

func swap_hp(var a: Fighter, var b: Fighter) {
  let tmp = a.hp;
  a.hp = b.hp;
  b.hp = tmp;
}

func sum_with_boss(other: Fighter): int {
  return other.hp + g_boss.hp;
}

func make_labeler(prefix: String, dir: Direction): () -> String {
  let tag = prefix;
  let heading = dir;
  return () -> String {
    return f"{tag}:{heading as String}";
  };
}

@test
func test_constant_index_pairwise_mut(): int {
  var party = [Fighter { hp = 10 }, Fighter { hp = 35 }];
  swap_hp(party[0], party[1]);
  var slots: [String: Fighter] = {
    "left": Fighter { hp = 2 },
    "right": Fighter { hp = 8 },
  };
  swap_hp(slots["left"], slots["right"]);
  return party[0].hp * 100 + party[1].hp + slots["left"].hp;
}

@test
func test_escaping_closure_copyable_captures(): String {
  let fn = make_labeler("go", Direction.North);
  return fn();
}

@test
func test_readonly_global_and_method_with_hof(): int {
  let doubled = apply_fn(x -> x * 2, 5);
  let before = sum_with_boss(g_boss);
  g_boss.boost(doubled);
  return before + g_boss.hp;
}

@test
func test_same_scope_destructorless_arena_order(): int {
  var chosen: Slime? = none;
  var arena = Arena();
  chosen = Slime { hp = 77 } in arena;
  if let s ?= chosen {
    return s.hp;
  }
  return 0;
}

func skill_banner(label: String, power: int): Coroutine<String> {
  yield f"{label}:{power}";
  yield f"{label}:done";
}

struct CastSlot {
  var stream: Coroutine<String>?;
}

impl CastSlot {
  var func begin(raw_name: String, power: int) {
    let label = f"{raw_name}";
    let co = skill_banner(label, power);
    self.stream = move co;
  }
}

@test
func test_stored_coroutine_with_immutable_string_param(): String {
  var slot = CastSlot {};
  var name = "Nova";
  slot.begin(name, 25);
  name = "Mutated";
  if var co ?= slot.stream {
    let first = co.step() ?? "";
    let second = co.step() ?? "";
    return f"{first}|{second}";
  }
  return "";
}
