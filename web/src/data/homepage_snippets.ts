/**
 * Showcase code snippets displayed on the Sapphire homepage (`index.astro`).
 *
 * Verified continuously by `sapphire/code_gen/web_snippets_test.py` to ensure
 * every Sapphire sample compiles cleanly without warnings and the generated
 * Lua preview remains synchronized with `LuaTranspiler`.
 */

export interface ShowcaseTab {
  id: string;
  label: string;
  summary: string;
  code: string;
}

export const SHOWCASE_TABS: ShowcaseTab[] = [
  {
    id: 'traits',
    label: 'Structs & traits',
    summary:
      'Combine fields and methods from multiple structs, pass trait values without `&mut`/`dyn` boilerplate, and use named and default arguments—all checked at compile time with no runtime lookup overhead.',
    code: `struct Position {
  var x = 0.0;
  var y = 0.0;
}

impl Position {
  var func move_by(dx: float, dy: float) {
    self.x += dx;
    self.y += dy;
  }
}

struct Health {
  var hp = 100;
}

// Multi-parent delegation: Player gets fields & methods from both
struct Player: Position, Health {
  let name: String;
}

trait Damageable {
  var func take_damage(amount: int);
}

impl Damageable for Player {
  var func take_damage(amount: int) {
    self.hp = self.hp > amount ? self.hp - amount : 0;
  }
}

// Trait parameter with default & named args—no &mut or dyn needed
func strike(var target: Damageable, bonus: int = 0) {
  target.take_damage(amount = 15 + bonus);
}

func main() {
  var hero = Player { name = "Aria", x = 10.0, y = 20.0 };
  hero.move_by(dx = 4.0, dy = -2.0);  // Forwarded from Position
  strike(hero, bonus = 5);
  print(f"{hero.name} at ({hero.x}, {hero.y}): {hero.hp} HP");
}`,
  },
  {
    id: 'optionals',
    label: 'Optionals & guard',
    summary:
      'No throwable exceptions or surprise nil crashes. Use `?.` for optional chaining, `??` for fallback values, and `if let` or `guard` to unwrap safely.',
    code: `struct Weapon {
  let name: String;
  var damage: int;
}

impl Weapon {
  var func boost(bonus: int) {
    self.damage += bonus;
  }
}

struct Player {
  let name: String;
  var health: int;
  var weapon: Weapon? = none;
}

// Multi-hop optional chaining (?.) with nil-coalescing (??)
func describe_gear(player: Player?): String {
  let weapon = player?.weapon?.name ?? "Bare hands";
  let damage = player?.weapon?.damage ?? 1;
  return f"{weapon} ({damage} dmg)";
}

// guard unwraps into the outer scope with an inline condition
func heal(var target_opt: Player?, amount: int): bool {
  guard var target ?= target_opt; target.health > 0 else {
    print("Target is missing or defeated.");
    return false;
  }
  target.health += amount;
  target.weapon?.boost(bonus = 2);  // Skipped safely when weapon is none
  return true;
}

func main() {
  let blade = Weapon { name = "Frostblade", damage = 18 };
  var hero: Player? = Player { name = "Aria", health = 40, weapon = blade };
  let missing: Player? = none;

  let healed = heal(hero, amount = 25);
  if let active ?= hero; healed {
    print(f"{active.name}: {active.health} HP, {describe_gear(active)}");
  }
  print(f"Fallback: {describe_gear(missing)}");
}`,
  },
  {
    id: 'interop',
    label: 'Host interop & hot-reload',
    summary:
      'Bind Lua and Python host APIs directly with `@extern` and `@export`, and update running code in place with `@on_reload`.',
    code: `trait StrEncoder {
  @export("encode")
  func to_bytes(text: String, encoding: String = "utf-8"): String;
}

@extern
var str: StrEncoder;

@export("app.greet")
func greet(name: String): String {
  return str.to_bytes(f"Hello, {name}!");
}

@on_reload
func handle_reload() {
  print("[Hot Reload] Logic updated without resetting state.");
}`,
  },
  {
    id: 'proto',
    label: 'Prototypes & arenas',
    summary:
      'Opt-in live prototypes inside scoped `Arena`s: clones inherit live updates from a base template while isolating their own changes.',
    code: `proto Goblin {
  var health: int = 50;
  var speed: float = 4.0;
  let name: String;
}

func spawn_wave() {
  var arena = Arena();
  var base = Goblin { name = "Goblin" } in arena;
  let elite = clone base {
    self.health = 150;  // Local property shadowing
  };
  base.speed = 5.5;     // Live delegation: elite.speed is now 5.5
  print(f"{elite.name}: {elite.health} HP, speed {elite.speed}");
}  // arena & prototypes cleaned up deterministically`,
  },
  {
    id: 'raii',
    label: 'Cleanup & coroutines',
    summary:
      'Deterministic scope-exit cleanup via `__del__`, paired with statically typed `Coroutine<T>` generators for step-by-step logic.',
    code: `struct ScopedTimer {
  let label: String;
}

impl ScopedTimer {
  func __del__() {
    print(f"Finished: {self.label}");
  }
}

func ticker(): Coroutine<int> {
  var step: int = 0;
  while step < 3 {
    step += 1;
    yield step;
  }
}`,
  },
];

export const HOST_SAPPHIRE_CODE = `import lib.love2d.enums;
import lib.love2d.love2d;

@extern
var love: love2d.Love;

var hero_x = 200.0;

@export("love.update")
func update(dt: float) {
  if love.keyboard.isDown(enums.KeyCode.Right) {
    hero_x += 240.0 * dt;
  }
}

@export("love.draw")
func draw() {
  love.graphics.setColor(r = 0.3, g = 0.75, b = 1.0);
  love.graphics.circle(enums.DrawMode.Fill, x = hero_x, y = 180.0,
                       radius = 24.0);
}

@on_reload
func on_reload() {
  print("Hot-reloaded while preserving hero_x!");
}`;

export const HOST_LUA_CODE = `-- Direct Lua output emitted by Sapphire (zero wrapper overhead)
local enums = require("lib.love2d.enums")
local love2d = require("lib.love2d.love2d")

local hero_x = 200.0

function love.update(dt)
  if love.keyboard.isDown(enums.KeyCode.Right) then
    hero_x = hero_x + (240.0 * dt)
  end
end

function love.draw()
  love.graphics.setColor(0.3, 0.75, 1.0)
  love.graphics.circle(enums.DrawMode.Fill, hero_x, 180.0, 24.0)
end

function on_reload()
  print("Hot-reloaded while preserving hero_x!")
end`;

export const CLI_QUICKSTART_CODE = `# Install the Sapphire CLI
pipx install sapphire-lang

# Run standalone scripts on Python, Lua, or native LLVM
sapphire samples/overview.sp
sapphire samples/overview.sp -t lua
sapphire samples/overview.sp -t native --release  # requires native toolchain

# Run a Love2D project with live hot-reloading & source maps
sapphire run samples/love2d_demo.sp -t love2d -o main.lua --dev

# Type-check & run @test suites across Python, Lua, or native
sapphire check samples/overview.sp -t lua
sapphire test -t native`;
