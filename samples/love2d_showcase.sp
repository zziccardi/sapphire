/*
 * Sapphire Love2D showcase sample for live hot-reloading, multi-parent struct
 * delegation, arena-scoped proto/clone tuning, and Source Map v3 crash
 * demangling.
 *
 * Run with live hot-reloading:
 *   sapphire run samples/love2d_showcase.sp -t love2d -o main.lua --dev
 *
 * Recording walkthrough:
 *   1. Move the hero with WASD / Arrow keys while patrolling drones bounce.
 *   2. Edit `DRONE_BASE_SPEED` (or `HERO_RADIUS`) and save: `@on_reload`
 *      re-applies the cloned `proto DroneSpec` speeds in place, live drones
 *      accelerate immediately, and hero/drone positions stay intact.
 *   3. Uncomment the out-of-bounds access in `update()` and save to see the
 *      demangled `.sp` filename and line snippet on Love2D's error screen.
 */

import lib.love2d.enums;
import lib.love2d.graphics;
import lib.love2d.love2d;

@extern
var love: love2d.LoveEngine;

// Tune these constants and save while running `--dev` to watch live reload:
let HERO_SPEED = 260.0;
let HERO_RADIUS = 20.0;
let DRONE_BASE_SPEED = 140.0;
let ELITE_SPEED_BONUS = 60.0;

let ARENA_LEFT = 50.0;
let ARENA_TOP = 70.0;
let ARENA_WIDTH = 700.0;
let ARENA_HEIGHT = 480.0;

struct Position {
  var x: float = 0.0;
  var y: float = 0.0;
}

struct Velocity {
  var vx: float = 1.0;
  var vy: float = 1.0;
}

// Multi-parent syntactic delegation: zero vtables, no slicing
struct Drone: Position, Velocity {
  var speed: float = 140.0;
  var radius: float = 12.0;
  var is_elite: bool = false;
}

impl Drone {
  var func step(dt: float) {
    self.x += self.vx * self.speed * dt;
    self.y += self.vy * self.speed * dt;

    let min_x = ARENA_LEFT + self.radius;
    let max_x = ARENA_LEFT + ARENA_WIDTH - self.radius;
    let min_y = ARENA_TOP + self.radius;
    let max_y = ARENA_TOP + ARENA_HEIGHT - self.radius;

    if self.x < min_x {
      self.x = min_x;
      self.vx = -self.vx;
    } else if self.x > max_x {
      self.x = max_x;
      self.vx = -self.vx;
    }

    if self.y < min_y {
      self.y = min_y;
      self.vy = -self.vy;
    } else if self.y > max_y {
      self.y = max_y;
      self.vy = -self.vy;
    }
  }
}

// Typed opt-in prototype for live archetype tuning inside a lexical Arena
proto DroneSpec {
  var speed: float = 140.0;
  var radius: float = 12.0;
}

func apply_drone_specs(var active_drones: [Drone]) {
  var arena = Arena();
  var base_spec = DroneSpec {
    speed = DRONE_BASE_SPEED,
    radius = 12.0,
  } in arena;
  let elite_spec = clone base_spec {
    self.radius = 18.0;  // Shadowed locally; `speed` delegates live to base
  };

  for var drone in active_drones {
    if drone.is_elite {
      drone.speed = elite_spec.speed + ELITE_SPEED_BONUS;
      drone.radius = elite_spec.radius;
    } else {
      drone.speed = base_spec.speed;
      drone.radius = base_spec.radius;
    }
  }
}

var drones: [Drone] = [];
var hero_x = 400.0;
var hero_y = 310.0;
var reload_count = 0;
var reload_banner_timer = 0.0;

@export("love.load")
func load() {
  love.graphics.setBackgroundColor(r = 0.08, g = 0.1, b = 0.14);
  drones = [
    Drone { x = 180.0, y = 180.0, vx = 1.0, vy = 0.75 },
    Drone { x = 580.0, y = 220.0, vx = -0.85, vy = 0.9 },
    Drone { x = 320.0, y = 440.0, vx = 0.7, vy = -1.0 },
    Drone { x = 520.0, y = 410.0, vx = -1.0, vy = -0.65, is_elite = true },
  ];
  apply_drone_specs(active_drones = drones);
}

@on_reload
func handle_reload() {
  reload_count += 1;
  reload_banner_timer = 2.5;
  apply_drone_specs(active_drones = drones);
}

@export("love.update")
func update(dt: float) {
  if love.keyboard.isDown(enums.KeyCode.Left) ||
     love.keyboard.isDown(enums.KeyCode.A) {
    hero_x -= HERO_SPEED * dt;
  }
  if love.keyboard.isDown(enums.KeyCode.Right) ||
     love.keyboard.isDown(enums.KeyCode.D) {
    hero_x += HERO_SPEED * dt;
  }
  if love.keyboard.isDown(enums.KeyCode.Up) ||
     love.keyboard.isDown(enums.KeyCode.W) {
    hero_y -= HERO_SPEED * dt;
  }
  if love.keyboard.isDown(enums.KeyCode.Down) ||
     love.keyboard.isDown(enums.KeyCode.S) {
    hero_y += HERO_SPEED * dt;
  }

  let min_hx = ARENA_LEFT + HERO_RADIUS;
  let max_hx = ARENA_LEFT + ARENA_WIDTH - HERO_RADIUS;
  let min_hy = ARENA_TOP + HERO_RADIUS;
  let max_hy = ARENA_TOP + ARENA_HEIGHT - HERO_RADIUS;
  if hero_x < min_hx {
    hero_x = min_hx;
  } else if hero_x > max_hx {
    hero_x = max_hx;
  }
  if hero_y < min_hy {
    hero_y = min_hy;
  } else if hero_y > max_hy {
    hero_y = max_hy;
  }

  if reload_banner_timer > 0.0 {
    reload_banner_timer -= dt;
    if reload_banner_timer < 0.0 {
      reload_banner_timer = 0.0;
    }
  }

  // Demo step 3: uncomment to trigger Love2D's demangled .sp crash screen:
  // let missing_drone = drones[99];

  for var drone in drones {
    drone.step(dt = dt);
  }
}

@export("love.draw")
func draw() {
  love.graphics.clear(r = 0.08, g = 0.1, b = 0.14);

  // Playing arena
  love.graphics.setColor(0.13, 0.18, 0.25);
  love.graphics.rectangle(enums.DrawMode.Fill, x = ARENA_LEFT, y = ARENA_TOP,
                          width = ARENA_WIDTH, height = ARENA_HEIGHT);
  love.graphics.setColor(0.28, 0.42, 0.58);
  love.graphics.rectangle(enums.DrawMode.Line, x = ARENA_LEFT, y = ARENA_TOP,
                          width = ARENA_WIDTH, height = ARENA_HEIGHT);

  // Draw patrolling drones
  for drone in drones {
    if drone.is_elite {
      love.graphics.setColor(0.95, 0.65, 0.2);
    } else {
      love.graphics.setColor(0.3, 0.78, 0.95);
    }
    love.graphics.circle(enums.DrawMode.Fill, drone.x, drone.y,
                         radius = drone.radius);
    love.graphics.setColor(1.0, 1.0, 1.0);
    love.graphics.circle(enums.DrawMode.Line, drone.x, drone.y,
                         radius = drone.radius);
  }

  // Draw hero
  love.graphics.setColor(0.92, 0.32, 0.44);
  love.graphics.circle(enums.DrawMode.Fill, hero_x, hero_y,
                       radius = HERO_RADIUS);
  love.graphics.setColor(1.0, 1.0, 1.0);
  love.graphics.circle(enums.DrawMode.Line, hero_x, hero_y,
                       radius = HERO_RADIUS);

  // HUD
  love.graphics.setColor(0.92, 0.95, 0.98);
  let hud = f"FPS: {love.timer.getFPS()} | "
            + f"Drone speed: {DRONE_BASE_SPEED} | Reloads: {reload_count}";
  love.graphics.print(hud, x = 50.0, y = 18.0);
  love.graphics.print(
      "Move: WASD / Arrows | Edit DRONE_BASE_SPEED & save (--dev)",
      x = 50.0, y = 40.0);

  if reload_banner_timer > 0.0 {
    love.graphics.setColor(0.18, 0.72, 0.48, 0.92);
    love.graphics.rectangle(enums.DrawMode.Fill, x = 220.0, y = 560.0,
                            width = 360.0, height = 28.0);
    love.graphics.setColor(0.05, 0.1, 0.08);
    let toast = f"Hot-reloaded #{reload_count} (hero & drone state preserved)";
    love.graphics.print(toast, x = 234.0, y = 567.0);
  }
}
