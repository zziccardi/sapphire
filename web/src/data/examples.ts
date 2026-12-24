import fs from 'node:fs';
import path from 'node:path';

export type ExampleCategory =
  | 'Overview'
  | 'Host interop & game dev'
  | 'Memory & arenas'
  | 'Concurrency & control flow';

export interface GeneratedPreview {
  label: string;
  lang: 'lua' | 'python';
  code: string;
  note?: string;
}

export interface SampleExample {
  slug: string;
  file: string;
  title: string;
  category: ExampleCategory;
  description: string;
  runnableInPlayground: boolean;
  guideHref?: string;
  guideLabel?: string;
  generatedPreview?: GeneratedPreview;
}

const LOVE2D_GENERATED_LUA = `-- Emitted by: sapphire build samples/love2d_demo.sp -t lua -o main.lua
local enums = require("lib.love2d.enums")
local graphics = require("lib.love2d.graphics")
local love2d = require("lib.love2d.love2d")

local SPEED = 250.0
local hero_x = 200.0
local hero_y = 200.0

function love.load()
  love.graphics.setBackgroundColor(0.1, 0.1, 0.15)
end

function love.update(dt)
  if (love.keyboard.isDown(enums.KeyCode.Left) or love.keyboard.isDown(enums.KeyCode.A)) then
    hero_x = hero_x - (SPEED * dt)
  end
  if (love.keyboard.isDown(enums.KeyCode.Right) or love.keyboard.isDown(enums.KeyCode.D)) then
    hero_x = hero_x + (SPEED * dt)
  end
  if (love.keyboard.isDown(enums.KeyCode.Up) or love.keyboard.isDown(enums.KeyCode.W)) then
    hero_y = hero_y - (SPEED * dt)
  end
  if (love.keyboard.isDown(enums.KeyCode.Down) or love.keyboard.isDown(enums.KeyCode.S)) then
    hero_y = hero_y + (SPEED * dt)
  end
end

function love.draw()
  love.graphics.clear(0.1, 0.15, 0.2)
  love.graphics.setColor(0.2, 0.7, 0.5)
  love.graphics.rectangle(enums.DrawMode.Fill, 50.0, 50.0, 700.0, 500.0)
  love.graphics.setColor(0.9, 0.3, 0.4)
  love.graphics.circle(enums.DrawMode.Fill, hero_x, hero_y, 24.0)
  love.graphics.setColor(1.0, 1.0, 1.0)
  love.graphics.circle(enums.DrawMode.Line, hero_x, hero_y, 24.0)
  love.graphics.setColor(1.0, 1.0, 1.0)
  love.graphics.print(("FPS: " .. _SP_RT._tostring(love.timer.getFPS())), 10.0, 10.0)
  love.graphics.print("Move with WASD or Arrow Keys", 10.0, 30.0)
end`;

export const SAMPLE_EXAMPLES: SampleExample[] = [
  {
    slug: 'overview',
    file: 'overview.sp',
    title: 'Language overview',
    category: 'Overview',
    description:
      'A quick tour of structs, traits, opt-in prototypes, optionals, and guard clauses in one program.',
    runnableInPlayground: true,
  },
  {
    slug: 'love2d_demo',
    file: 'love2d_demo.sp',
    title: 'Love2D host bindings',
    category: 'Host interop & game dev',
    description:
      'Zero-overhead Love2D callbacks via @export("love.update") and typed lib.love2d.* bindings compiling straight to Lua.',
    runnableInPlayground: false,
    guideHref: '/docs/host-interop/',
    guideLabel: 'Host interop guide',
    generatedPreview: {
      label: 'Generated Lua',
      lang: 'lua',
      code: LOVE2D_GENERATED_LUA,
      note: 'Requires a local Love2D runtime to execute: run sapphire run samples/love2d_demo.sp -t love2d -o main.lua --dev.',
    },
  },
  {
    slug: 'arena_demo',
    file: 'arena_demo.sp',
    title: 'Scoped arenas & live prototypes',
    category: 'Memory & arenas',
    description:
      'Create live template objects (proto / clone) inside a scoped Arena with automatic isolation on nested edits.',
    runnableInPlayground: true,
  },
  {
    slug: 'multi_parent_delegation_demo',
    file: 'multi_parent_delegation_demo.sp',
    title: 'Struct composition (multi-parent delegation)',
    category: 'Overview',
    description:
      'Combine fields and methods from multiple structs (struct Player: Position, Health) cleanly at compile time.',
    runnableInPlayground: true,
  },
  {
    slug: 'python_interop',
    file: 'python_interop.sp',
    title: 'Python host interop (WSGI)',
    category: 'Host interop & game dev',
    description:
      'Call Python standard library modules (wsgiref.simple_server) directly with @extern and @export.',
    runnableInPlayground: false,
    guideHref: '/docs/host-interop/#python-host-interop',
    guideLabel: 'Host interop guide',
  },
  {
    slug: 'trait_subtyping_demo',
    file: 'trait_subtyping_demo.sp',
    title: 'Shared interfaces with traits',
    category: 'Overview',
    description:
      'Write functions and collections that work across multiple types using traits, with no runtime lookup overhead.',
    runnableInPlayground: true,
  },
  {
    slug: 'raii_resource_demo',
    file: 'raii_resource_demo.sp',
    title: 'Automatic resource cleanup (__del__)',
    category: 'Memory & arenas',
    description:
      'Clean up resources deterministically when values leave scope using __del__ destructors and move semantics.',
    runnableInPlayground: true,
  },
  {
    slug: 'coroutine_demo',
    file: 'coroutine_demo.sp',
    title: 'Pausable coroutines',
    category: 'Concurrency & control flow',
    description:
      'Pause and resume step-by-step logic with Coroutine<T>, .step(), .is_done(), and .reset().',
    runnableInPlayground: true,
  },
  {
    slug: 'match_demo',
    file: 'match_demo.sp',
    title: 'Pattern matching & enums',
    category: 'Concurrency & control flow',
    description:
      'Exhaustive match expressions over enums and tagged variants without exceptions.',
    runnableInPlayground: true,
  },
  {
    slug: 'game_loop',
    file: 'game_loop.sp',
    title: 'Simulation & game loop',
    category: 'Host interop & game dev',
    description:
      'Entity updates, prototypal blueprints, and deterministic frame stepping runnable directly in the playground.',
    runnableInPlayground: true,
  },
  {
    slug: 'sample_test',
    file: 'sample_test.sp',
    title: 'Native unit testing (@test)',
    category: 'Overview',
    description:
      'Test suites with std.testing, set_up/tear_down fixtures, and @test methods executed via sapphire test.',
    runnableInPlayground: false,
    guideHref: '/docs/testing/',
    guideLabel: 'Testing guide',
  },
];

export function readSampleSource(fileName: string): string {
  const samplesDir = fs.existsSync(path.resolve(process.cwd(), '../samples'))
    ? path.resolve(process.cwd(), '../samples')
    : path.resolve(process.cwd(), 'samples');
  const fullPath = path.resolve(samplesDir, fileName);
  return fs.readFileSync(fullPath, 'utf-8');
}
