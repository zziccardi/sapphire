# Host interop and Love2D

Sapphire is designed to interoperate directly with external host runtimes—such
as Lua engines (including **Love2D**) and Python libraries—without FFI glue
code or runtime wrapper overhead.

Host bindings are declared purely in Sapphire using traits, structs, and two
compile-time annotations: `@extern` and `@export`.

## Core interop primitives

### Binding host globals with `@extern`

`@extern` binds a Sapphire variable to a global symbol or module provided by
the host runtime without emitting a local declaration. Extern declarations must
specify an explicit type and cannot have an initializer expression:

```sapphire
@extern
var love: Love;

@extern("wsgiref.simple_server")
var wsgiref: WsgiModule;
```

Passing a module path string (`@extern("pkg.mod")`) automatically imports that
host module and binds it to the Sapphire identifier on both Python
(`import pkg.mod as name`) and Lua 5.1 (`require("pkg.mod")` via
`_SP_RT._sapphire_require_extern`).

### Exporting callbacks and aliasing methods with `@export`

`@export("native.name")` controls the exact symbol emitted in generated code:

* **Host callbacks**: Placing `@export("love.update")` on a top-level function
  emits `function love.update(dt) ... end` directly in Lua, registering it as
  an engine callback with zero trampoline overhead. Concrete, non-optional
  mutable containers (`struct` non-proto, `[T]`, `[K: V]`) may be passed as
  `var` parameters (such as `@export("love.conf") func conf(var t: LoveConfig)`)
  when mutated in place without reassigning the parameter binding itself;
  primitive, optional, generic, or reassigned `var` parameters are rejected
  because host callers do not supply Sapphire reference boxes.
* **Trait method aliasing**: Placing `@export("draw")` on a trait method
  lets Sapphire expose clean, strongly typed overloads that all compile down to
  the same host API name.

### Trait-based host APIs and resource handles

Traits model external host modules and opaque runtime objects cleanly:

* **`static func`** methods on a trait represent module functions and transpile
  to Lua dot syntax (`love.graphics.rectangle(...)`).
* **Instance `func` / `var func`** methods omit `static` and transpile to Lua
  colon syntax (`image:getWidth()`), modeling opaque host resource handles.

```sapphire
trait Image {
  func getWidth(): float;
  func getHeight(): float;
}

trait Graphics {
  @export("draw")
  static func drawImageAt(image: Image, x: float = 0.0, y: float = 0.0);

  static func setColor(r: float, g: float, b: float, a: float = 1.0);
  static func newImage(path: String): Image;
}
```

## Love2D interop

Sapphire ships with modular, strongly typed Love2D bindings under `lib.love2d`
as a first-class example of host interoperability.

### Built-in `lib.love2d` modules

* `lib.love2d.love2d`: Master binding exporting `Love` (bound via
  `@extern var love: love2d.Love;`).
* `lib.love2d.audio`: `Audio` and `Source` playback and spatial audio controls.
* `lib.love2d.conf`: `LoveConfig`, `AudioConfig`, `WindowConfig`, and
  `ModulesConfig` structs for `@export("love.conf")`.
* `lib.love2d.data`: `ByteData`, `CompressedData`, `DataModule`, and typed
  compression/encoding helper functions.
* `lib.love2d.enums`: Typed string enums across all Love2D 11.x subsystems.
* `lib.love2d.event`: Engine lifecycle events such as `quit`.
* `lib.love2d.filesystem`: `Filesystem`, `File`, `FileData`, and `FileInfo` for
  save-directory and asset I/O.
* `lib.love2d.font`: `FontModule`, `Rasterizer`, and `GlyphData` for TrueType,
  BMFont, and image font rasterization.
* `lib.love2d.graphics`: `Graphics`, `Image`, `Canvas`, `Font`, `Quad`,
  `Shader`, `SpriteBatch`, `Mesh`, `ParticleSystem`, `Text`, `Color`, and
  `GraphicsStats`.
* `lib.love2d.image`: `ImageModule`, `ImageData`, and `CompressedImageData`.
* `lib.love2d.joystick`: `Joystick` and `JoystickModule` for gamepad/joystick
  polling, mappings, and vibration.
* `lib.love2d.keyboard`: Key/scancode polling, key repeat, and text input.
* `lib.love2d.math`: `Math`, `RandomGenerator`, `Transform`, `BezierCurve`,
  noise, triangulation, and color conversion helpers.
* `lib.love2d.mouse`: `Cursor` and `Mouse` for cursor management, system
  cursors, grabbing, and relative mode.
* `lib.love2d.physics`: `Physics`, `World`, `Body`, `Fixture`, `Contact`, and
  unified `Shape`/`Joint` handles.
* `lib.love2d.sound`: `Sound`, `SoundData`, and `Decoder` audio decoding APIs.
* `lib.love2d.system`: OS/CPU queries, clipboard, power info, and `openURL`.
* `lib.love2d.thread`: `ThreadModule`, `Thread`, and `Channel` for background
  worker threads and message queues.
* `lib.love2d.timer`: Frame delta time, FPS queries, and sleep helpers.
* `lib.love2d.touch`: Opaque `TouchId` handles and `Touch` queries.
* `lib.love2d.video`: `VideoModule` and `VideoStream` for Ogg Theora playback.
* `lib.love2d.window`: `Window`, `WindowFlags`, and `DisplayMode` controls.

> **Note on Love2D 11.5 vs. 12.0**: Built-in `lib.love2d.*` bindings target
> **Love2D 11.5** by default. When Love2D 12.0 stabilizes, breaking 12.0 API
> changes (such as updated texture/render-target APIs) will be introduced on an
> opt-in versioned binding track so existing 11.5 projects continue compiling
> without churn.

### Complete Love2D example

Because `lib.love2d` uses typed enums, named arguments, and compile-time checks,
typos in draw modes, key names, or argument types are caught before Love2D ever
launches:

```sapphire
import lib.love2d.enums;
import lib.love2d.love2d;

@extern
var love: love2d.Love;

let SPEED = 240.0;

var hero_x = 200.0;
let hero_y = 200.0;

@export("love.load")
func load() {
  love.graphics.setBackgroundColor(r = 0.08, g = 0.1, b = 0.15);
}

@export("love.update")
func update(dt: float) {
  if love.keyboard.isDown(enums.KeyCode.Left) ||
     love.keyboard.isDown(enums.KeyCode.A) {
    hero_x -= SPEED * dt;
  }
  if love.keyboard.isDown(enums.KeyCode.Right) ||
     love.keyboard.isDown(enums.KeyCode.D) {
    hero_x += SPEED * dt;
  }
}

@export("love.draw")
func draw() {
  love.graphics.clear(r = 0.08, g = 0.1, b = 0.15);
  love.graphics.setColor(0.9, 0.35, 0.45);
  love.graphics.circle(enums.DrawMode.Fill, hero_x, hero_y, radius = 24.0);
  love.graphics.setColor(1.0, 1.0, 1.0);
  love.graphics.print(f"FPS: {love.timer.getFPS()}", x = 12.0, y = 12.0);
}
```

Build and run with Love2D:

```bash
# Transpile to Lua 5.1 (emits main.lua and main.lua.map)
sapphire build samples/love2d_demo.sp -t lua -o main.lua
love .

# Release build without source maps or runtime demangler
sapphire build samples/love2d_demo.sp -t lua -o main.lua --no-sourcemap
```

> **Note on quad-less drawing**: Love2D rejects `nil` as argument #2 of
> `love.graphics.draw`. Use `drawImageAt` / `drawCanvasAt` when drawing without
> a `Quad`, and `drawImage` / `drawCanvas` only when passing a valid `Quad`.

> **Note on Love2D resource handle ownership**: Love2D resource handles
> (`Image`, `Quad`, `Canvas`, `Font`, `Cursor`, `Joystick`) and subsystem
> interfaces in `lib.love2d.*` are declared as `@extern trait`s—opaque `O(1)`
> reference-semantics host handles that copy directly without requiring `copy`
> and cannot be implemented by Sapphire `struct` or `proto` types. For headless
> `sapphire test -t lua` suites running without Love2D, bind a lightweight Lua
> mock module via `@extern("my_love_mock")` and assign it to
> `@extern var love: love2d.Love;`.

> **Note on headless testing with `@export("love.*")`**: In Lua 5.1,
> `@export("love.load")` emits a fail-fast top-level `function love.load(...)`
> binding at module load time, which errors if the module is imported under
> standalone headless `lua5.1` where global `love` is `nil`. Keep simulation
> and trait-abstracted rendering logic in separate modules (e.g.
> `visualizer.sp`) and isolate `@export("love.*")` callbacks in a thin host
> shell (e.g. `love_main.sp`) so headless tests run cleanly on both Python and
> Lua 5.1.

## Live hot-reloading and dev mode

When iterating on interactive apps or games, launch with `--dev` to watch
project `.sp` files and reload changes live:

```bash
sapphire run samples/love2d_demo.sp -t love2d --dev
```

Unlike Python and standalone Lua runs—which compile into an ephemeral temporary
directory when `-o` is omitted so the source directory stays clean—the `love2d`
target emits `main.lua` into the source directory because Love2D launches the
directory (`love <dir>`) and resolves `conf.lua` and relative game assets
alongside `main.lua`. If a non-Sapphire `main.lua` already exists when running
another file (such as `game.sp`), Sapphire refuses to overwrite it unless `-o`
is passed explicitly. On Windows, macOS, and Linux, Sapphire automatically
locates `love` / `love.exe` across `PATH` and standard install directories; set
`LOVE_BIN` to point at a custom Love2D executable.

During a Lua / Love2D hot-reload (on Python and standalone Lua targets,
`--dev` re-transpiles and restarts the process instead of patching in place):

1. Sapphire detects modified `.sp` files and incrementally re-transpiles the
   project.
2. Top-level `let` constants re-evaluate on reload (so tuning constants take
   effect immediately), while top-level `var` bindings preserve existing
   runtime state across reloads.
3. Modified imported modules reload first and patch their cached export tables
   **in-place** before `main.lua` reloads, so callers holding module aliases see
   updated constants and functions immediately.
4. Existing struct and prototype metatables are patched **in-place**, updating
   method implementations without discarding live game or application state.
5. Functions annotated with `@on_reload` execute automatically on subsequent
   reloads (not on initial module startup) so you can refresh derived caches,
   log reload status, or tweak live parameters:

```sapphire
@on_reload
func handle_reload() {
  print("[Hot Reload] Updated logic while preserving live state.");
}
```

## Source maps and stack-trace demangling

Debugging transpiled code usually forces you to mentally map generated Lua line
numbers back to source files. Sapphire solves this automatically during Lua
builds:

1. **Standard Source Map v3 (`.lua.map`)**: Emitted alongside generated `.lua`
   files using Base64 VLQ mappings with embedded `sourcesContent` for IDE and
   debugger tooling.
2. **Embedded `_SP_LINE_MAP` demangler**: Translates runtime stack traces back
   to original `.sp` filenames, line numbers, and source snippets.
3. **Love2D error-screen hook**: Intercepts uncaught errors in Love2D so both
   terminal output and Love2D's graphical crash screen report your original
   `.sp` code rather than generated Lua lines.

Pass `--no-sourcemap` to strip both the `.lua.map` file and the runtime
demangler for compact release builds.

## Common Love2D callback signatures

Beyond `love.load`, `love.update`, `love.draw`, and `love.conf`, Love2D invokes
input and window lifecycle hooks as globals on `love`. Export them directly with
`@export("love.<callback>")`:

```sapphire
import lib.love2d.enums;

@export("love.keypressed")
func keypressed(key: enums.KeyCode, scancode: enums.Scancode, isrepeat: bool) {
  if key == enums.KeyCode.Escape {
    // Handle pause or quit
  }
}

@export("love.mousepressed")
func mousepressed(x: float, y: float, button: int, istouch: bool,
                  presses: int) {
  let _ = x + y + (button as float) + (presses as float);
  let _ = istouch;
}

@export("love.wheelmoved")
func wheelmoved(x: float, y: float) {
  let _ = x + y;
}

@export("love.resize")
func resize(width: int, height: int) {
  let _ = width + height;
}

@export("love.textinput")
func textinput(text: String) {
  let _ = text;
}

@export("love.focus")
func focus(focused: bool) {
  let _ = focused;
}

@export("love.quit")
func quit(): bool {
  return false;  // Return true to abort quitting
}
```

## Incremental Lua adoption and third-party libraries

You do not have to rewrite an existing Lua or Love2D project to adopt Sapphire.
Sapphire modules compile to standard Lua 5.1 modules that `return _M`, so plain
Lua code can `require()` Sapphire modules directly and Sapphire modules can
`require()` existing Lua libraries via `@extern("...")`.

### Calling Sapphire modules from existing Lua

Compile a Sapphire module to Lua (`sapphire build combat.sp -t lua`):

```sapphire
export {
  Unit,
  calc_damage,
  roll_hits,
}

struct Unit {
  var hp: int = 100;
  let name: String;
}

impl Unit {
  var func take_damage(amount: int) {
    self.hp = self.hp > amount ? self.hp - amount : 0;
  }
}

func calc_damage(attacker_atk: int, target: Unit): int {
  return target.hp > 0 ? attacker_atk : 0;
}

func roll_hits(base: int): [int] {
  return [base, base + 2, base + 5];
}
```

Then require and call it from your existing Love2D / Lua codebase:

```lua
local combat = require("combat")

-- Construct exported structs with `.init({ ... })` (named fields or positional)
local hero = combat.Unit.init({ name = "Aria", hp = 100 })
local dmg = combat.calc_damage(15, hero)
hero:take_damage(dmg)

-- Sapphire `[T]` arrays are backed by standard 1-indexed Lua tables
local hits = combat.roll_hits(10)
assert(hits[1] == 10 and hits[3] == 15)
```

Key Lua boundary rules to keep in mind:

* **Shared runtime (`_sapphire_runtime.lua`)**: Multi-module builds (or
  `--runtime-module`) emit a single `_sapphire_runtime.lua` file alongside the
  output and cache it in `_G._SP_RT`. Generated modules check for a colocated
  `_sapphire_runtime.lua` first and fall back to `require("_sapphire_runtime")`,
  which also works inside packed `.love` zip archives as long as
  `_sapphire_runtime.lua` sits at the archive root.
* **Mutability across the Lua boundary**: Struct methods (`hero:take_damage(15)`)
  and const-ref / value parameters (`combat.calc_damage(15, hero)`) accept plain
  Lua values directly. Plain exported functions with `var` parameters expect
  Sapphire's internal `{ value }` reference box unless they are exported as host
  callbacks (`@export("...")`, which keep concrete container `var` parameters
  unboxed when mutated in place).
* **0-indexed vs. 1-indexed arrays**: Sapphire `[T]` arrays are 0-indexed in
  `.sp` code (`arr[0]`), but compile to standard contiguous 1-indexed Lua tables
  at runtime (`arr[1]`). Dense arrays pass in both directions with zero
  conversion overhead; avoid passing sparse Lua tables with `nil` holes as
  Sapphire `[T]`.

### Wrapping third-party Lua and Love2D libraries

Bind any existing Lua library (such as `bump.lua`, `STI`, `anim8`, `flux`, or
`json.lua`) with `@extern("module.name")` and `@extern trait` declarations—no
Lua wrapper glue required:

```sapphire
// Typed binding for a bump.lua-style AABB collision world
@extern
trait BumpWorld {
  func add(item: String, x: float, y: float, w: float, h: float);

  // `move` is a Sapphire keyword, so alias it via @export("move").
  @export("move")
  func moveItem(item: String, goal_x: float, goal_y: float): float, float;
}

@extern
trait BumpModule {
  static func newWorld(cell_size: float = 64.0): BumpWorld;
}

@extern("bump")
var bump: BumpModule;

// Typed binding for a json.lua-style encoder/decoder
@extern
trait JsonModule {
  @export("encode")
  static func encodeScores(scores: [String: int]): String;

  @export("decode")
  static func decodeScores(raw: String): [String: int];
}

@extern("json")
var json: JsonModule;

func run_step(): float, float, String {
  let world = bump.newWorld(64.0);
  world.add("player", 0.0, 0.0, 16.0, 16.0);
  let nx, ny = world.moveItem("player", 12.0, 4.0);
  let payload = json.encodeScores({"score": 42});
  return nx, ny, payload;
}
```

## Python host interop

The same `@extern`, `@export`, and trait handle mechanics work natively on the
Python backend. For example, you can bind Python's `wsgiref.simple_server` and
export a typed WSGI callback:

```sapphire
trait BytesHandle {
  func decode(): String;
}

trait StrEncoder {
  @export("encode")
  func to_bytes(text: String, encoding: String = "utf-8"): BytesHandle;
}

@extern
var str: StrEncoder;

@export("app")
func wsgi_handler(
    environ: [String: String],
    start_response: (String, [[String]]) -> void): [BytesHandle] {
  let path = environ.get("PATH_INFO") ?? "/";
  start_response("200 OK", [["Content-Type", "text/plain; charset=utf-8"]]);
  return [str.to_bytes(f"Hello from Sapphire at {path}\n")];
}
```

See the full runnable example in `samples/python_interop.sp`, and consult
[Standard library](stdlib.md#love2d-game-engine-bindings-liblove2d) and
[Language specification](SPEC.md#host-runtime-interoperability-and-annotations) for
complete details.
