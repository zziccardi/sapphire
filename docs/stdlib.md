# Standard library reference

This document provides a reference for Sapphire's standard-library modules,
their exported functions, types, semantics, and target platform behavior.

## Overview

Sapphire's standard library is bundled under the `sapphire/lib/` directory and
organized into the `std` namespace, alongside engine bindings such as
`lib.love2d`. Modules provide cross-backend parity across both Python and
Lua 5.1 runtime targets.

Standard library modules are imported using qualified import statements:

```sapphire
import std.fs;
import std.math;
import std.os;
import std.testing;
import std.time;
import std.utf8;
```

By default, Sapphire binds the terminal component of the import path directly
into scope (e.g. `import std.os;` binds `os`). The `as <alias>` clause is
optional and used primarily for abbreviations or to avoid name collisions:

```sapphire
import lib.love2d.graphics as gfx;
import std.math as m;
```

Module resolution checks the active toolchain distribution path, local
workspace directories, and installed `site-packages` packaging automatically.

### Error handling and fail-fast semantics

Sapphire omits throwable exceptions (`try`/`catch`/`throw`) in user code.
Standard-library APIs follow systems-language conventions (consistent across
Python, Lua, and the native Rust/LLVM backend):

* **Expected failure returns optionals or booleans**: Fallible operations return
  `T?` (e.g. `fs.read_file`, `math.sqrt`, `math.safe_div`, `math.log`,
  `os.get_env`, `utf8.size`, `utf8.offset`) or `bool` (e.g. `fs.write_file`,
  `fs.remove_file`).
* **Contract violations panic (fail-fast)**: Non-optional stdlib functions panic
  on invalid inputs across all backends rather than silently masking bugs—for
  example, `math.ceil`/`math.floor` on `NaN`, `±Inf`, or floats outside signed
  64-bit integer range `[-2^63, 2^63 - 1]`, `os.set_env` with empty keys or
  keys/values containing `=` or NUL bytes, and `time.sleep` with non-finite
  durations (`NaN`/`±Inf`).

## Filesystem module (`std.fs`)

The `std.fs` module provides basic filesystem read, write, existence checking,
and file removal operations.

### Exported functions

* `func read_file(path: String): String?`
  Reads the entire contents of a file at `path` as a UTF-8 string, preserving
  raw line endings (`\r\n` and `\n`) verbatim across backends. Returns `none` if
  the file does not exist or if a read error occurs.
* `func write_file(path: String, content: String): bool`
  Writes string content to a file at `path` (overwriting existing contents and
  preserving raw line endings verbatim). Returns `true` on success and `false`
  on failure.
* `func remove_file(path: String): bool`
  Deletes the file at `path`. Returns `true` on success and `false` if the file
  does not exist or cannot be removed.
* `func exists(path: String): bool`
  Checks whether a file or directory exists at `path`. Returns `true` if it
  exists, and `false` otherwise.

### Usage example

```sapphire
import std.fs;

func main() {
  let path = "config.txt";
  let ok = fs.write_file(path, "key=value");
  if !ok {
    print("Failed to write config file.");
    return;
  }

  if fs.exists(path) {
    guard let content ?= fs.read_file(path) else {
      print("Could not read file.");
      return;
    }
    print("Config contents: " + content);
    fs.remove_file(path);
  }
}
```

## Math module (`std.math`)

The `std.math` module provides generic mathematical functions for numeric
types (`int` and `float`), monomorphized automatically across backends.

### Exported functions

* `func abs<T>(x: T): T`
  Returns the absolute value of `x`. Panics on `INT64_MIN` on native 64-bit
  signed `i64` backends.
* `func sqrt<T>(x: T): float?`
  Computes the square root of `x`. Returns `none` if `x < 0`.
* `func min<T>(a: T, b: T): T`
  Returns the smaller of two numeric values `a` and `b`.
* `func max<T>(a: T, b: T): T`
  Returns the larger of two numeric values `a` and `b`.
* `func safe_div<T>(a: T, b: T): T?`
  Performs safe division. Returns `none` if the divisor `b == 0`.
* `func log<T>(x: T, base: float? = none): float?`
  Computes the logarithm of `x`. Defaults to the natural logarithm if `base` is
  omitted. Returns `none` if `x <= 0` or if the base is invalid (`<= 0` or `1`).
* `func pow<T>(base: T, exp: T): float`
  Computes `base` raised to the power of `exp`.
* `func ceil<T>(x: T): int`
  Returns the smallest integer greater than or equal to `x`. Panics on `NaN`,
  `±Inf`, or floats outside signed 64-bit integer range `[-2^63, 2^63 - 1]`.
* `func floor<T>(x: T): int`
  Returns the largest integer less than or equal to `x`. Panics on `NaN`,
  `±Inf`, or floats outside signed 64-bit integer range `[-2^63, 2^63 - 1]`.

### Usage example

```sapphire
import std.math;

func main() {
  let root = math.sqrt(64.0) ?? 0.0;
  let clamped = math.min(100, math.max(10, 50));
  let quotient = math.safe_div(100, 4) ?? 0;
  print(f"Root: {root}, Clamped: {clamped}, Div: {quotient}");
}
```

## Operating system module (`std.os`)

The `std.os` module provides low-level operating system and process primitives.

### Exported functions

* `func args(): [String]`
  Returns command-line arguments passed to the current process. The first
  entry (`args()[0]`) contains the program or script name.
* `func get_env(name: String): String?`
  Retrieves the value of an environment variable. Returns `none` if the
  variable is unset.
* `func set_env(name: String, value: String)`
  Sets or updates the specified environment variable for the current process.
  Panics if `name` is empty or if `name` or `value` contains `=` or NUL bytes.
* `func exit(code: int = 0)`
  Terminates the current process immediately with the specified exit status.

### Usage example

```sapphire
import std.os;

func main() {
  let cmd_args = os.args();
  if cmd_args.size() > 1 {
    print("Received argument: " + cmd_args[1]);
  }

  os.set_env("APP_ENV", "production");
  guard let env_val ?= os.get_env("APP_ENV") else {
    os.exit(1);
    return;
  }
  print("Environment: " + env_val);
}
```

## Testing module (`std.testing`)

The `std.testing` module provides native test discovery, assertion primitives,
and test suite lifecycle management.

For comprehensive documentation on testing conventions, assertion helpers, and
the test runner, refer to [testing.md](testing.md).

### Key components

* `trait TestCase`: Defines optional `set_up()` and `tear_down()` hooks for
  stateful test suites.
* Fatal assertions (`assert_*`, `fail`): Abort test execution on failure
  (`assert_eq`, `assert_ne`, `assert_true`, `assert_false`, `assert_none`,
  `assert_not_none` — which returns the unwrapped `T`, `assert_almost_eq`, and
  `fail`).
* Soft assertions (`expect_*`): Record failure diagnostics while allowing the
  test case to continue execution.

### Usage example

```sapphire
import std.testing;

struct CalculatorTest {
  var count: int;
}

impl testing.TestCase for CalculatorTest {
  var func set_up() {
    self.count = 0;
  }

  var func tear_down() {}

  @test
  var func test_increment() {
    self.count = self.count + 1;
    self.assert_eq(self.count, 1, "Counter should be 1 after increment");
  }
}
```

## Time module (`std.time`)

The `std.time` module provides system epoch time querying and execution delay
primitives.

### Exported functions

* `func now(): float`
  Returns current system timestamp in seconds since the Unix Epoch (January 1,
  1970 UTC) as a floating-point number.
* `func sleep(seconds: float)`
  Suspends execution of the current thread or process for the given duration
  in fractional seconds. Panics on non-finite durations (`NaN` or `±Inf`). When
  running under the Love2D engine target, it delegates automatically to
  `love.timer.sleep`.

### Usage example

```sapphire
import std.time;

func main() {
  let start_time = time.now();
  time.sleep(0.05);
  let elapsed = time.now() - start_time;
  if elapsed >= 0.05 {
    print("Sleep completed successfully.");
  }
}
```

## UTF-8 module (`std.utf8`)

The `std.utf8` module provides character-aware UTF-8 string length, byte offset,
and slicing helpers.

### Exported functions

* `func size(s: String): int?`
  Returns the number of UTF-8 characters (codepoints) in `s`, or `none` if `s`
  is not valid UTF-8.
* `func offset(s: String, n: int, i: int? = none): int?`
  Returns the 1-based byte position where the `n`-th UTF-8 character encoding
  begins (starting from byte index `i`, defaulting to `1` when `n >= 0` and
  `len_bytes + 1` when `n < 0`), or `none` if out of range.
* `func sub(s: String, start_char: int, end_char: int? = none): String`
  Returns the 0-indexed half-open UTF-8 character slice
  `[start_char, end_char)`, supporting negative character indices.

## Love2D game engine bindings (`lib.love2d`)

Sapphire provides first-class bindings for the Love2D framework under
`lib.love2d`. These bindings allow compiling Sapphire source directly to
Lua 5.1 / Love2D game packages.

### Submodules

* `lib.love2d.audio`: `Source` and `Audio` traits for playback, volume/pitch,
  looping, queueable buffers, and spatial audio.
* `lib.love2d.conf`: Typed configuration structs (`LoveConfig`, `AudioConfig`,
  `WindowConfig`, `ModulesConfig`) for `@export("love.conf")`.
* `lib.love2d.data`: `ByteData`, `CompressedData`, `DataModule`, and typed
  compression/encoding helpers (`compress_string`, `compress_to_data`,
  `decompress_string`, `decompress_data_to_string`, `decompress_data`,
  `encode_string`, `encode_to_data`, `decode_string`, `decode_to_data`).
* `lib.love2d.enums`: Typed string enums covering graphics, audio, filesystem,
  window, physics, data, image, keyboard (`KeyCode`, `Scancode`), gamepad
  (`GamepadButton`, `GamepadAxis`, `JoystickHat`), mouse (`CursorType`), and
  system (`PowerState`) constants.
* `lib.love2d.event`: Engine event triggers such as `quit`.
* `lib.love2d.filesystem`: `FileInfo`, `File`, `FileData`, and `Filesystem` for
  save-directory identity, file I/O, directory listings, and archive mounting.
* `lib.love2d.font`: `FontModule`, `Rasterizer`, and `GlyphData` for TrueType,
  BMFont, and image font rasterization.
* `lib.love2d.graphics`: `Canvas`, `Color`, `Font`, `Graphics`,
  `GraphicsStats`, `Image`, `Mesh`, `ParticleSystem`, `Quad`, `Shader`,
  `SpriteBatch`, and `Text` (including transform stack, scissor/stencil/blend
  modes, and additional geometry primitives).
* `lib.love2d.image`: `ImageData`, `CompressedImageData`, and `ImageModule` for
  pixel manipulation and image encoding.
* `lib.love2d.joystick`: `Joystick` and `JoystickModule` traits for gamepad
  buttons/axes, raw axes/hats, mappings, and haptic vibration.
* `lib.love2d.keyboard`: Key and scancode polling, key repeat, and text-input
  controls.
* `lib.love2d.love2d`: Master framework binding exporting `Love` (bound via
  `@extern var love: love2d.Love;`).
* `lib.love2d.math`: `RandomGenerator`, `Transform`, `BezierCurve`, `Math`
  noise, polygon triangulation/convexity, and byte/gamma color helpers.
* `lib.love2d.mouse`: `Cursor` and `Mouse` traits for cursor management, system
  cursors, mouse position, grabbing, and relative mode.
* `lib.love2d.physics`: Box2D `World`, `Body`, `Fixture`, `Contact`, unified
  `Shape` and `Joint` handles (discriminated via `getType()`), and `Physics`.
* `lib.love2d.sound`: `SoundData`, `Decoder`, and `Sound` traits for audio
  decoding and PCM sample access.
* `lib.love2d.system`: OS/CPU queries, clipboard access, power info, and URL
  opening.
* `lib.love2d.thread`: `ThreadModule`, `Thread`, and `Channel` traits for OS
  worker threads and thread-safe message queues.
* `lib.love2d.timer`: Frame delta time, FPS reporting, and timer sleeping.
* `lib.love2d.touch`: Opaque `TouchId` handles and `Touch` position/pressure
  queries.
* `lib.love2d.video`: `VideoModule` and `VideoStream` traits for Ogg Theora
  video playback.
* `lib.love2d.window`: `DisplayMode`, `WindowFlags`, and `Window` traits for
  display mode configuration, fullscreen, VSync, DPI scale, and message boxes.

### Usage example

```sapphire
import lib.love2d.enums;
import lib.love2d.love2d;

@extern
var love: love2d.Love;

@export("love.draw")
func draw() {
  love.graphics.setColor(r = 1.0, g = 1.0, b = 1.0, a = 1.0);
  love.graphics.rectangle(enums.DrawMode.Fill, 100.0, 100.0, 200.0, 150.0);
  love.graphics.print("Hello from Sapphire on Love2D!", 110.0, 120.0);
}
```
