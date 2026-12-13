/*
 * Sample Sapphire program demonstrating arena-based memory management as
 * defined in docs/SPEC.md (Memory architecture, arenas, and smart references).
 *
 * Key features demonstrated:
 * 1. Explicit Arenas & RAII Destruction: Creating custom Arena instances whose
 *    lexical lifecycle automatically manages allocated proto objects.
 * 2. Stack Structs vs. Arena Protos: Standard structs live on the stack, while
 *    `proto` types are always allocated in an explicit mutable `Arena` via
 *    `Proto { ... } in arena` or `static func` arena factories.
 * 3. Clone Arena Propagation: Clones inheriting their prototype's arena by
 *    default, or overriding it via `clone ... in arena`.
 * 4. Scoped RAII Teardown: Instantiating temporary arenas in local scopes for
 *    transient proto allocations that are automatically freed upon scope exit.
 */

// 1. Standard structs (stack-allocated values)
struct Point {
  var x: float;
  var y: float;
}

impl Point {
  func __init__(x: float = 0.0, y: float = 0.0) {
    self.x = x;
    self.y = y;
  }

  var func translate(dx: float, dy: float) {
    self.x += dx;
    self.y += dy;
  }
}

struct Particle {
  var pos: Point;
  var lifetime: float;
}

impl Particle {
  func __init__(pos: Point, lifetime: float = 1.0) {
    self.pos = copy pos;
    self.lifetime = lifetime;
  }
}

// 2. Proto structures (always arena-allocated via literals or factories)
proto Entity {
  var name: String;
  var hp: int;
  var pos: Point;
}

proto Enemy: Entity {
  var damage: int = 10;
}

impl Enemy {
  static func create(var arena: Arena, name: String, hp: int, pos: Point,
                     damage: int = 10): Enemy {
    return Enemy {
      name = name,
      hp = hp,
      pos = copy pos,
      damage = damage,
    } in arena;
  }

  var func take_damage(amount: int) {
    self.hp -= amount;
    if self.hp < 0 {
      self.hp = 0;
    }
  }
}

// Proto structure inheriting layout from Entity
proto Boss: Entity {
  var phase: int = 1;
}

// Demonstration 1: Explicit Arenas, Proto Literals, & Clone Propagation
func demo_explicit_arenas(): int {
  // Instantiate explicit arenas with lexical lifecycles
  var level_arena = Arena();
  var combat_arena = Arena();

  // Standard struct allocated on the stack
  let spawn_point = Point(x = 100.0, y = 200.0);

  // Allocate a proto instance in level_arena via literal syntax
  let base_goblin = Enemy {
    name = "Goblin Archer",
    hp = 50,
    pos = copy spawn_point,
    damage = 12,
  } in level_arena;

  // Implicit clone arena propagation: minion inherits level_arena from base
  var minion = clone base_goblin {
    self.hp = 30;
  };

  // Explicit clone arena override: combat_goblin is targeted to combat_arena
  var combat_goblin = clone base_goblin {
    self.hp = 75;
  } in combat_arena;

  minion.take_damage(10);
  combat_goblin.take_damage(25);

  // Return combined remaining health
  return minion.hp + combat_goblin.hp;
}

// Demonstration 2: Scoped Temporary Arenas and RAII Cleanup
func demo_scoped_raii_cleanup(): float {
  var total_lifetime = 0.0;

  {
    // Local arena created within a nested block
    var temp_arena = Arena();

    let origin = Point(x = 5.0, y = 10.0);
    let p1 = Particle(pos = origin, lifetime = 1.5);
    let p2 = Particle(pos = origin, lifetime = 2.5);

    let temp_boss = Boss {
      name = "Dungeon Boss",
      hp = 500,
      pos = copy origin,
      phase = 1,
    } in temp_arena;

    total_lifetime = p1.lifetime + p2.lifetime;

    // Leaving this scope tears down temp_arena and frees temp_boss
    // automatically.
  }

  return total_lifetime;
}

// Demonstration 3: Static Factory Proto Allocation with Explicit Arena
func demo_factory_arena_allocation(): int {
  var dungeon_arena = Arena();
  let default_pos = Point(x = 0.0, y = 0.0);

  // Static factories accept `var arena: Arena` for computed proto creation
  let default_enemy = Enemy.create(dungeon_arena, name = "Default Skeleton",
                                   hp = 100, pos = default_pos);

  // Clones of default_enemy propagate into dungeon_arena automatically
  var cloned_skeleton = clone default_enemy {
    self.hp = 60;
  };

  cloned_skeleton.take_damage(15);

  return default_enemy.hp + cloned_skeleton.hp;
}

// Main demo orchestrator
func main(): int {
  let score1 = demo_explicit_arenas();
  let score2 = demo_factory_arena_allocation();
  let duration = demo_scoped_raii_cleanup();
  var result = score1 + score2;

  if duration > 3.0 {
    result += 10;
  }

  print(
    f"Arena demo complete: explicit={score1}, factory={score2}, "
    + f"total={result}"
  );
  return result;
}
