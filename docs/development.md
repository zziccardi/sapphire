# Development

## Prerequisites

Make sure you have [Pipenv](https://pipenv.pypa.io/) installed. Install
dependencies by running:

```bash
pipenv install --dev
```

### Supported Python versions

Sapphire requires **Python 3.12 or newer** (`requires-python = ">=3.12"` in
`pyproject.toml`) and is tested in CI against Python **3.12**, **3.14**, and
**3.15**. Python 3.12 is intentionally kept as the minimum supported version
for three reasons:

* **Web playground runtime**: `web/public/playground-worker.js` runs Pyodide
  v0.27.5, which embeds CPython 3.12. Keeping 3.12 compatibility prevents
  accidental 3.13+/3.14+ syntax or stdlib changes from breaking the browser
  playground.
* **LTS and developer ergonomics**: Ubuntu 24.04 LTS ships Python 3.12 as its
  system `python3`, and CPython 3.12 receives security updates through October
  2028.
* **Transpiler floor**: The Python backend relies on PEP 701 nested-quote
  f-strings introduced in Python 3.12.

Revisit raising the minimum version only once Pyodide in `web/` and the
baseline Linux LTS move past 3.12, or when the transpiler adopts a newer
Python runtime feature.

## ANTLR

To use ANTLR to generate Python parser files for the grammar, run the following
from the project root:

```bash
pipenv run antlr
```

Which executes:

```bash
antlr -Dlanguage=Python3 -visitor -o sapphire/parser/gen -Xexact-output-dir \
    grammar/Sapphire.g4
```

This will create `SapphireLexer.py`, `SapphireParser.py`, `SapphireListener.py`,
and `SapphireVisitor.py` in `sapphire/parser/gen/`. These generated files are
tracked in Git and verified to be in sync with `grammar/Sapphire.g4` by CI.

## Installing the CLI as a package

You can install the `sapphire` CLI directly into your Python environment so it
can be executed from anywhere without prefixing `pipenv run`:

### Option A: Editable installation via Pipenv virtual environment

Inside `pipenv shell` (or with an active virtualenv):

```bash
pip install -e .
```

After installation, invoke the command directly:

```bash
sapphire run samples/overview.sp
sapphire build samples/overview.sp
```

### Option B: System-wide global CLI via pipx

To install `sapphire` as a global executable isolated from system Python:

```bash
pipx install -e .

# Now executable anywhere in your terminal:
sapphire samples/overview.sp
```

## Compilation and execution

The `sapphire` CLI tool provides convenient commands for compiling and
executing Sapphire programs across supported targets (`python`, `lua`,
`lua5.1`, `love2d`, `love`).

To compile and immediately run a Sapphire source file in one step (Python by
default, or Lua 5.1 via `-t lua`):

```bash
# Python target (default)
sapphire samples/overview.sp

# Lua 5.1 target (requires lua, luajit, or lua5.1 in PATH)
sapphire samples/overview.sp -t lua

# Or via Pipenv:
pipenv run sapphire samples/overview.sp -t lua
```

To transpile a Sapphire source file to Python (`.py`) or Lua (`.lua`) without
running it:

```bash
# Transpile to Python (.py)
sapphire build samples/overview.sp [-o custom_output.py]

# Transpile to Lua 5.1 (.lua) and disable source maps for release builds
sapphire build samples/overview.sp -t lua [-o custom_output.lua] [--no_sourcemap]

# Print detailed per-file compilation progress (supported by `build` and `run`)
sapphire build -v samples/overview.sp
```

Note: The high-level compilation driver function `transpile_file()` is
exported by `sapphire/code_gen/transpiler.py`. When `-o` targets an output path
outside the input file's directory tree, transitive project dependencies are
isolated under the target output directory and prebuilt `sapphire/lib/`
bindings are reused without modifying files in-place. Additional CLI commands
and flags include:

```bash
# Print CLI version
sapphire --version

# Parse source and print concrete parse tree
pipenv run sapphire parse samples/overview.sp

# Parse source and dump AST in JSON format
pipenv run sapphire dump-ast samples/overview.sp

# Run semantic analysis and type checking (including transitive imports):
pipenv run sapphire check samples/overview.sp

# Also validate target lowering (e.g. Lua) and emit structured JSON:
pipenv run sapphire check samples/overview.sp -t lua --json

# Check only the single file without traversing imported modules:
pipenv run sapphire check samples/overview.sp --no-transitive

# Run native Sapphire tests with filtering, JSON output, or no source maps:
pipenv run sapphire test --filter math -t lua --json --no_sourcemap

# Launch the Language Server Protocol (LSP) server over stdio:
pipenv run sapphire lsp
```

## Testing and verification

### Running unit and integration tests

Run the following to execute all Python compiler, LSP, and tooling unit tests
(including differential parity, LSP fuzzing, stdio JSON-RPC, golden diagnostic,
soundness matrix, and sample compilation tests):

```bash
# Serial unittest discovery
pipenv run test

# Parallel per-module runner (used by CI and fast local iteration)
pipenv run test-fast

# Static lint and type checks (ruff + pyright)
pipenv run lint
pipenv run typecheck
```

### Running native Sapphire E2E tests

Execute the native `.sp` test suites across both Python and Lua 5.1 backends
(pass `-j 0` to run `.sp` test files in parallel across available CPU cores):

```bash
pipenv run sapphire test -j 0
pipenv run sapphire test -t lua -j 0
```

### Verifying sample programs compilation

To exclusively verify that all demo programs in `samples/` compile cleanly
across both Python and Lua 5.1 target backends without writing artifacts to
disk:

```bash
pipenv run check-samples
```

## Test coverage

Run the following to execute all Python unit tests in parallel with statement +
branch coverage (enforcing the CI coverage floor and generating an HTML report
in `htmlcov/`):

```bash
pipenv run coverage
# Or skip HTML report generation (used by CI):
pipenv run coverage-ci
```

To measure Lua 5.1 line coverage across `sapphire/lib/std/*.lua` while running
the native Lua test suite (using Lua's built-in `debug.sethook`, no external
tools required):

```bash
pipenv run coverage-lua
```

Note that Python coverage requires each source directory to include an
`__init__.py` file.

## Packaging and distribution

### Building distribution packages

To build the source distribution (`.tar.gz`) and binary wheel (`.whl`) locally:

```bash
pip install build twine
python -m build
```

Verify that the package archives and README metadata render without errors:

```bash
twine check dist/*
```

This generates verified distribution artifacts under `dist/`:
* `dist/sapphire_lang-0.1.0-py3-none-any.whl`
* `dist/sapphire_lang-0.1.0.tar.gz`

Both packages bundle all standard library modules (`sapphire/lib/std/`), Love2D
engine bindings (`sapphire/lib/love2d/`), and runtime resources under the
`sapphire/` package namespace.

To publish the packages to PyPI (optional):

```bash
twine upload dist/*
```

### Packaging the VS Code extension

The Sapphire VS Code extension resides in `tools/vscode-extension`. To package
it into a `.vsix` archive locally:

```bash
cd tools/vscode-extension
npm ci
npm run compile
npx @vscode/vsce package --no-dependencies
```

This creates `tools/vscode-extension/sapphire-0.1.0.vsix`. Install the extension
into VS Code via:

```bash
code --install-extension tools/vscode-extension/sapphire-0.1.0.vsix
```

## Release workflow

Sapphire uses automated GitHub Actions workflows for continuous integration and
releases.

### Versioning convention

Releases adhere to [semantic versioning](https://semver.org/)
(`vMAJOR.MINOR.PATCH`). When releasing a new version:

1. Update the version string in `pyproject.toml` under `[project] version`.
2. Update the version string in `tools/vscode-extension/package.json`.
3. Update `CHANGELOG.md` and (optionally) add curated release notes at
   `docs/releases/vX.Y.Z.md`.
4. Commit the version bump:
   ```bash
   git commit -am "chore: bump version to v0.1.0"
   ```
5. Create and push an annotated Git tag:
   ```bash
   git tag -a v0.1.0 -m "Release v0.1.0"
   git push origin v0.1.0
   ```

### Release CI automation

Pushing a `v*` tag triggers `.github/workflows/release.yml`, which:
1. Runs the complete verification suite: ANTLR generated-parser and TextMate
   grammar sync checks, `pipenv run lint`, `pipenv run typecheck`, parallel
   Python unit/sample tests with coverage verification (`pipenv run
   coverage-ci`), and Sapphire native E2E test suites on both Python and Lua
   backends (with Lua stdlib coverage).
2. Builds the source distribution and wheel packages via `python -m build`,
   validates them with `twine check`, and smoke-tests installing and running
   the built wheel.
3. Compiles and packages the VS Code extension into a `.vsix` archive.
4. Publishes distribution packages directly to PyPI via Trusted Publishing.
5. Publishes a GitHub Release using curated release notes from
   `docs/releases/<tag>.md` when present (falling back to auto-generated
   release notes otherwise) and attaches the `.whl`, `.tar.gz`, and `.vsix`
   release artifacts.
