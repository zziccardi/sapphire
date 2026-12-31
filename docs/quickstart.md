# Quickstart

This guide gets you from installation to running standalone Sapphire programs,
native test suites, and Love2D applications with live hot-reloading.

If you plan to contribute to the Sapphire compiler or regenerate the ANTLR4
grammar, see the [contributor setup guide](development.md) instead.

## Installing the CLI

### Standalone prebuilt CLI (no Python required)

If you use Sapphire primarily for **Love2D / Lua**, static checking, or the
LSP server—and do not want to install Python 3.12+—download the prebuilt
standalone CLI archive for your platform (`windows-x86_64.zip`,
`macos-arm64.tar.gz`, or `linux-x86_64.tar.gz`) from
[GitHub releases](https://github.com/zziccardi/sapphire/releases), extract it,
and add the `sapphire/` directory to your `PATH` (or point the VS Code
extension's `sapphire.lsp.path` setting directly at `sapphire` /
`sapphire.exe`).

### Via Python (`uvx`, `pipx`, or `pip`)

If you already have Python 3.12 or newer (or `uv`), you can install or run the
CLI directly from PyPI:

```bash
# Run without a permanent install (requires uv)
uvx --from sapphire-lang sapphire --help

# Or install globally in an isolated environment
pipx install sapphire-lang
```

Or with `pip`:

```bash
pip install sapphire-lang
```

Verify the installation:

```bash
sapphire --help
```

## Installing the VS Code extension

Sapphire ships with a Language Server Protocol (LSP) server and VS Code
extension providing syntax highlighting, hover types, diagnostics,
autocompletion, go-to-definition, signature help, document symbols, semantic
tokens, and quick-fix code actions.

Install the extension from the
[Visual Studio Code Marketplace](https://marketplace.visualstudio.com/items?itemName=zziccardi.sapphire),
or from the command line:

```bash
code --install-extension zziccardi.sapphire
```

For offline installation, you can also download the `.vsix` package from the
[GitHub releases](https://github.com/zziccardi/sapphire/releases) page and
install it via `code --install-extension sapphire-<version>.vsix` or **Install
from VSIX...** in the Extensions pane.

## Your first Sapphire program

All executable logic in Sapphire lives inside functions, and standalone
programs start at `func main()`. Create a file named `hello.sp`:

```sapphire
struct Vector2 {
  var x: float = 0.0;
  var y: float = 0.0;
}

struct Player: Vector2 {
  let name: String;
  var health: int = 100;
}

impl Player {
  var func move_by(dx: float, dy: float) {
    self.x += dx;
    self.y += dy;
  }
}

func main() {
  var hero = Player { name = "Aria", x = 10.0, y = 20.0 };
  hero.move_by(dx = 5.0, dy = -3.0);
  print(f"{hero.name} is at ({hero.x}, {hero.y}) with {hero.health} HP");
}
```

Run it directly (transpiling to Python by default):

```bash
sapphire hello.sp
```

To compile and run against Lua 5.1 (requires `lua`, `luajit`, or `lua5.1` on
your `PATH`):

```bash
sapphire hello.sp -t lua
```

To compile and run as a native executable via LLVM AOT (`-t native` /
`-t llvm`), install `clang` plus the prebuilt native toolchain archive
(`sapphire-native` and `libsapphire_runtime.a`) for your platform from
[GitHub releases](https://github.com/zziccardi/sapphire/releases):

```bash
# Example for Linux x86_64 (use macos-arm64 on Apple Silicon)
mkdir -p ~/.local/share/sapphire/native
tar -xzf sapphire-native-v0.2.1-linux-x86_64.tar.gz \
  -C ~/.local/share/sapphire/native
```

The `sapphire` CLI automatically discovers `sapphire-native` and
`libsapphire_runtime.a` in `~/.local/share/sapphire/native` (or
`$XDG_DATA_HOME/sapphire/native`), on `PATH`, via `SAPPHIRE_NATIVE_BIN` /
`SAPPHIRE_RUNTIME_LIB`, or by building automatically with `cargo` inside a git
source checkout.

Once installed, compile and run natively:

```bash
sapphire hello.sp -t native
sapphire hello.sp -t native --release
```

To emit compiled artifacts without executing them:

```bash
# Emit Python
sapphire build hello.sp -o hello.py

# Emit Lua and a Source Map v3 sidecar (hello.lua.map)
sapphire build hello.sp -t lua -o hello.lua

# Emit an optimized native executable or textual LLVM 18 IR (.ll)
sapphire build hello.sp -t native --release -o hello
sapphire build hello.sp -t llvm -o hello.ll
```

By default, `sapphire run` (for Python, standalone Lua, and native AOT)
compiles into an ephemeral temporary directory so your source tree stays clean
unless you pass `-o`. The `love2d` target is an intentional exception: it emits
into the project directory so Love2D can load `main.lua` alongside `conf.lua`
and relative game assets.

## Running a Love2D project with live hot-reload

Sapphire includes typed Love2D bindings under `lib.love2d` and built-in dev
mode hot-reloading. Create a file named `game.sp`:

```sapphire
import lib.love2d.enums;
import lib.love2d.love2d;

@extern
var love: love2d.Love;

var box_x = 120.0;

@export("love.update")
func update(dt: float) {
  if love.keyboard.isDown(enums.KeyCode.Right) {
    box_x += 220.0 * dt;
  }
}

@export("love.draw")
func draw() {
  love.graphics.clear(r = 0.08, g = 0.1, b = 0.14);
  love.graphics.setColor(0.3, 0.75, 1.0);
  love.graphics.rectangle(enums.DrawMode.Fill,
                          x = box_x, y = 140.0,
                          width = 64.0, height = 64.0);
}
```

Launch it in Love2D with live hot-reloading enabled:

```bash
sapphire run game.sp -t love2d --dev
```

Because Love2D always boots `main.lua`, `-t love2d` emits `main.lua` alongside
`game.sp` by default (refusing to overwrite a hand-written `main.lua` unless
you pass `-o`). Saving changes to `game.sp` incrementally re-transpiles
`main.lua`, patches structs and prototypes in-place without losing live state,
and invokes any `@on_reload` lifecycle hooks. For full details on `@extern`,
`@export`, source maps, and Python interop, see
[Host interop and Love2D](host_interop.md).

## Type-checking and testing

Type-check a file and its transitive imports without generating code, or look
up any compiler diagnostic code:

```bash
sapphire check hello.sp
sapphire check game.sp -t lua --json
sapphire explain E_FROZEN_LVALUE
```

Write unit tests using `std.testing` with `@test` functions or `TestCase`
methods, then run the built-in test runner:

```bash
sapphire test
sapphire test -t lua
sapphire test -t native
sapphire test --json
```

See the [testing framework guide](testing.md) for assertions, fixtures, and
test suite structure.

## Next steps

* Read the [ownership, borrowing, and arenas guide](ownership.md) for a
  step-by-step walkthrough of mutability, scoped borrows, moves, and arenas.
* Read [Host interop and Love2D](host_interop.md) to bind external Lua or Python
  host APIs and use live hot-reloading.
* Explore the [language specification](SPEC.md) for structs, traits,
  prototypes, lexical arenas, optionals, and coroutines.
* Follow the [style guide](style_guide.md) for idiomatic Sapphire formatting
  and naming conventions.
* Browse the [standard library](stdlib.md) and
  [built-in types & functions](builtins.md).
* See [AI agents and human readability](ai_agents.md) for configuring AI coding
  agents with Sapphire's skill reference and JSON diagnostics loop.
