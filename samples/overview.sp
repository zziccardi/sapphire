/*
 * Sample Sapphire program illustrating the core features of the language,
 * including traits, structs, initializers, optional safety, lambdas, and
 * control flow.
 */

// Global compile-time constant with inferred type (int)
let MAX_PLAYERS = 100;

// 1. Traits defining contracts
@arena_safe
trait Damageable {
  var func take_damage(amount: int);
}

// 2. Struct declarations (static inheritance & fields)
struct Position {
  var x: float;
  var y: float;
}

impl Position {
  func __init__(x: float, y: float) {
    self.x = x;
    self.y = y;
  }
}

proto Entity {
  var pos: Position;
  let id: int;
}

// Inherits Entity fields and behavior via syntactic delegation at
// compile-time
proto Character: Entity {
  var health: int;
  var max_health: int;
  let name: String;
}

// 3. Implementation block for Character
impl Character {
  // Static factory method for arena-allocated proto creation
  static func create(var arena: Arena, id: int, name: String,
                     max_hp: int = 100): Character {
    return Character {
      id = id,
      pos = Position(x = 0.0, y = 0.0),  // Named parameter call
      health = max_hp,
      max_health = max_hp,
      name = name,
    } in arena;
  }

  // Immutable method by default (cannot modify self)
  func get_health_ratio(): float {
    return self.health / self.max_health;
  }

  // Mutable method (explicitly declared with var func)
  var func heal(amount: int) {
    self.health += amount;
    if self.health > self.max_health {
      self.health = self.max_health;
    }
  }
}

// Implement trait for Character
impl Damageable for Character {
  var func take_damage(amount: int) {
    self.health -= amount;
    if self.health < 0 {
      self.health = 0;
    } else if self.health > self.max_health {
      self.health = self.max_health;
    } else {
      // Health is within bounds
    }
  }
}

// 4. Function showing parameter modes:
// - attacker: passed by constant reference (non-primitive)
// - defender: passed by mutable reference (var)
// - is_critical: passed by value (primitive) with default parameter
func execute_attack(attacker: Character, var defender: Character,
                    is_critical: bool = false): int {
  var base_damage = 15;
  if is_critical {
    base_damage *= 2;
  }

  // Trait method dispatch resolved statically
  defender.take_damage(base_damage);
  return base_damage;
}

// 5. Main entry demonstration function
func main() {
  var game_arena = Arena();

  // Variable declarations and type inference
  // Constant binding
  let player_one = Character.create(game_arena, id = 1, name = "Galahad");
  // Mutable binding
  var player_two = Character.create(game_arena, id = 2, name = "Lancelot",
                                    max_hp = 120);

  // Optionals and swift-style optional unwrapping
  var target_player: Character?;
  target_player = player_two;

  if var active_target ?= target_player {
    // active_target is unwrapped and guaranteed to be non-optional here
    let damage_dealt = execute_attack(attacker = player_one,
                                      defender = active_target,
                                      is_critical = true);
    print(f"{player_one.name} struck {active_target.name} for "
          + f"{damage_dealt} dmg "
          + f"({active_target.health}/{active_target.max_health} HP)");
    // Uncomment to see Scope-Bound Exclusivity catch aliasing at compile time:
    // execute_attack(attacker = active_target, defender = active_target);
  } else {
    print("No target selected");
  }

  // Dynamic prototypal inheritance via 'clone'
  var prototype_enemy = Character.create(game_arena, id = 99,
                                         name = "Goblin Minion",
                                         max_hp = 30);

  // Clone creates a live reference delegation back to prototype_enemy
  var active_clone = clone prototype_enemy {
    self.health = 25;  // Shadowed locally
  };

  // Live delegation: updates to unshadowed base fields reflect on clones
  prototype_enemy.max_health = 40;

  // Inspecting prototype chain (__proto__ is read-only and type T?)
  if let parent ?= active_clone.__proto__ {
    print(f"Clone '{active_clone.name}' (from '{parent.name}'): "
          + f"{active_clone.health}/{active_clone.max_health} HP");
  }

  // First-class functions and closures
  var damage_multiplier: (int) -> int = x -> x * 2;

  // Single-expression lambda with multiple arguments
  var sum_func: (int, int) -> int = (x, y) -> x + y;

  // Unary operators (arithmetic negation and prefix positive)
  let base_score = -50;
  let positive_adjustment = +10;

  // Implicit type-widening: assigning int to float and mixing in arithmetic
  var coord_x: float = 10;
  let mixed_result = coord_x + positive_adjustment;

  // Array literals & collection indexing
  let scores = [10, 20, 30];
  let first_score = scores[0];  // Array indexing

  // Loops: while loop (no parentheses around condition)
  var timer = 3;
  while timer > 0 {
    timer -= 1;
  }

  // Loops: for-in loop (implicitly constant loop variable)
  var doubled_total = 0;
  for score in scores {
    doubled_total = sum_func(doubled_total, damage_multiplier(score));
  }

  // Loops: for-in loop with var keyword (mutable loop variable)
  for var score in scores {
    score += 5;
  }

  print(f"Scores: first={first_score}, doubled_total={doubled_total}, "
        + f"mixed={mixed_result}");
}
