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
`lua5.1`, `love2d`, `love`, `native`, `llvm`).

To compile and immediately run a Sapphire source file in one step (Python by
default, Lua 5.1 via `-t lua`, or native AOT via `-t native`):

```bash
# Python target (default)
sapphire samples/overview.sp

# Lua 5.1 target (requires lua, luajit, or lua5.1 in PATH)
sapphire samples/overview.sp -t lua

# Native AOT target (requires Rust compiler/ workspace and clang in PATH)
sapphire samples/overview.sp -t native [--release]

# Or via Pipenv:
pipenv run sapphire samples/overview.sp -t native
```

To compile a Sapphire source file without running it:

```bash
# Transpile to Python (.py)
sapphire build samples/overview.sp [-o custom_output.py]

# Transpile to Lua 5.1 (.lua) and disable source maps for release builds
sapphire build samples/overview.sp -t lua [-o custom_output.lua] [--no-sourcemap]

# Compile to a native executable (-O0 default, -O2 with --release) or LLVM IR
sapphire build samples/overview.sp -t native [--release] [-o overview]
sapphire build samples/overview.sp -t llvm [-o overview.ll]

# Share a runtime module across builds (or emit only the runtime module)
sapphire build samples/overview.sp --runtime-module
sapphire build --emit-runtime-only _sapphire_runtime.py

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

# Lower source to Sapphire MIR (canonical text or .smir.json)
pipenv run sapphire dump-mir samples/overview.sp [--json]

# Run semantic analysis and type checking (including transitive imports):
pipenv run sapphire check samples/overview.sp

# Also validate target lowering (e.g. Lua or native MIR) and emit JSON:
pipenv run sapphire check samples/overview.sp -t lua --json
pipenv run sapphire check samples/overview.sp -t native --json

# Check only the single file without traversing imported modules:
pipenv run sapphire check samples/overview.sp --no-transitive

# Inspect detailed explanations for compiler diagnostic codes:
pipenv run sapphire explain E_FROZEN_LVALUE
pipenv run sapphire explain --list

# Run native Sapphire tests with filtering, JSON output, or no source maps:
pipenv run sapphire test --filter math -t lua --json --no-sourcemap
pipenv run sapphire test --filter math -t native --release

# Launch the Language Server Protocol (LSP) server over stdio:
pipenv run sapphire lsp
```

## Testing and verification

### Running unit and integration tests

Run the following to execute all Python compiler, LSP, website-snippet,
Pyodide-bundle, benchmark-parity, and tooling unit tests (including
differential parity, LSP fuzzing, stdio JSON-RPC, golden diagnostic, soundness
matrix, and sample compilation tests):

```bash
# Serial unittest discovery
pipenv run test

# Parallel per-module runner (used by CI and fast local iteration)
pipenv run test-fast

# Static lint and type checks (ruff + pyright across sapphire/, tools/, testing/)
pipenv run lint
pipenv run typecheck

# Run Python, Rust, Web, and VS Code checks together (--full adds native tests;
# pass --skip-rust, --skip-web, or --skip-vscode to skip optional toolchains)
pipenv run check-all
pipenv run check-all --full

# Fast inner-loop MIR/native compiler check (Rust + Python MIR + parity;
# supports --fixture <file.sp>, --func <name>, --asan, and --coverage-diff)
pipenv run check-mir --phase 7
pipenv run check-mir --fixture maps_test.sp --asan
pipenv run check-mir --phase 7 --coverage-diff
```

### Running native Sapphire E2E tests

Execute the native `.sp` test suites (`testing/e2e/*_test.sp` registered in
`testing/e2e/_expectations.py`, plus sample tests) across Python, Lua 5.1, and
native LLVM AOT backends (pass `-j 0` to run `.sp` test files in parallel
across available CPU cores):

```bash
pipenv run sapphire test -j 0
pipenv run sapphire test -t lua -j 0
pipenv run sapphire test -t native -j 0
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
branch coverage across `sapphire/`, `tools/`, and `testing/` (enforcing the
`>=94%` CI coverage floor and generating an HTML report in `htmlcov/`). Using
Python 3.14 activates `coverage`'s PEP 669 `sysmon` core with full branch
support, matching CI and cutting instrumentation overhead dramatically:

```bash
pipenv run coverage
# Or skip HTML report generation (used by CI):
pipenv run coverage-ci
# Verify >=95% line coverage on added/modified Python lines vs origin/main:
pipenv run coverage-diff
# Fast targeted per-phase check (runs only test modules matching the diff):
pipenv run coverage-diff-fast
```

To measure Lua 5.1 line coverage across `sapphire/lib/std/*.lua` while running
the native Lua test suite (enforcing the `>=95%` coverage floor using Lua's
built-in `debug.sethook`, no external tools required):

```bash
pipenv run coverage-lua
```

To measure Rust compiler line coverage across `compiler/sapphire-*` (excluding
`*_test.rs`) and check PR diff coverage (`>=90%` on added/modified Rust lines;
requires `rustup component add llvm-tools-preview` and `cargo-llvm-cov`):

```bash
# Full E2E-merged coverage (enforces >=83% workspace & >=90% pure-Rust runtime):
pipenv run coverage-rust
# Fast unit-only local iteration (skips E2E sapphire-native runs):
pipenv run python -m tools.rust_coverage --mode unit
# Verify >=90% line coverage on added/modified Rust lines vs origin/main:
pipenv run coverage-rust-diff
```

Note that Python coverage requires each source directory to include an
`__init__.py` file.

## Packaging and distribution

### Building distribution packages

To build the source distribution (`.tar.gz`) and binary wheel (`.whl`) locally
(use `pipenv run python -m build`, since `pipenv run build` invokes the Sapphire
transpiler CLI):

```bash
pipenv run python -m build
```

Verify that the package archives and README metadata render without errors:

```bash
pipenv run twine check dist/*
```

This generates verified distribution artifacts under `dist/`:
* `dist/sapphire_lang-<version>-py3-none-any.whl`
* `dist/sapphire_lang-<version>.tar.gz`

Both packages bundle all standard library modules (`sapphire/lib/std/`), Love2D
engine bindings (`sapphire/lib/love2d/`), and runtime resources under the
`sapphire/` package namespace, while excluding `*_test.py` modules via
`setup.py`.

To publish the packages to PyPI manually (normal releases publish automatically
via Trusted Publishing in CI):

```bash
pipenv run twine upload dist/*
```

### Packaging the VS Code extension

The Sapphire VS Code extension resides in `tools/vscode-extension`. To test and
package it into a `.vsix` archive locally (bundling its `vscode-languageclient`
runtime dependency):

```bash
cd tools/vscode-extension
npm ci
npm test
npx --yes @vscode/vsce package
```

Do not pass `--no-dependencies` to `vsce package`: the extension requires
`vscode-languageclient` inside the `.vsix` archive to activate in VS Code.

This creates `tools/vscode-extension/sapphire-<version>.vsix`. Install the
extension into VS Code via:

```bash
code --install-extension tools/vscode-extension/sapphire-<version>.vsix
```

### Publishing to the VS Code Marketplace

Publishing the
[Sapphire extension](https://marketplace.visualstudio.com/items?itemName=zziccardi.sapphire)
to the Visual Studio Code Marketplace is performed **manually** rather than
inside `.github/workflows/release.yml`, so extension releases can be shipped
independently of compiler/language releases if needed.

1. Ensure `tools/vscode-extension/package.json` (`"version"`, `"publisher":
   "zziccardi"`), `tools/vscode-extension/package-lock.json`, and
   `tools/vscode-extension/CHANGELOG.md` are up to date.
2. Run the extension tests and verify packaging:
   ```bash
   cd tools/vscode-extension
   npm ci
   npm test
   npx --yes @vscode/vsce package
   ```
3. Publish to the Marketplace using a Visual Studio Marketplace Personal Access
   Token (PAT) with `Marketplace (Manage)` scope (created under your Azure
   DevOps organization and associated with the `zziccardi` publisher at
   `https://marketplace.visualstudio.com/manage`):
   ```bash
   npx --yes @vscode/vsce login zziccardi
   npx --yes @vscode/vsce publish
   ```
   Alternatively, upload the packaged `.vsix` file directly in the
   [Marketplace publisher portal](https://marketplace.visualstudio.com/manage).
   Remember to remove any local `*.vsix` artifact afterwards.

## Release workflow

Sapphire uses automated GitHub Actions workflows for continuous integration
(`.github/workflows/ci.yml`) and releases (`.github/workflows/release.yml`).

### Cutting a release

Releases adhere to [semantic versioning](https://semver.org/)
(`vMAJOR.MINOR.PATCH`). Follow these steps to cut a release:

1. **Bump the compiler version in synchronized locations** (validated strictly
   by `release.yml`):
   * `pyproject.toml` under `[project] version`
   * `compiler/Cargo.toml` under `[workspace.package] version` (and refresh
     `compiler/Cargo.lock` with
     `cargo check --manifest-path compiler/Cargo.toml`)
   * `sapphire/cli/sapphire.py` fallback string in `_get_cli_version()`
   * Only if the VS Code extension itself changed: also bump
     `tools/vscode-extension/package.json` (`"version"`), its lockfile
     (`cd tools/vscode-extension && npm install --package-lock-only`), and
     `tools/vscode-extension/CHANGELOG.md` so `release.yml` attaches the
     updated `.vsix`.
2. **Update release documentation**:
   * Update `CHANGELOG.md` with the version heading and release date.
   * Add or update curated release notes at `docs/releases/vX.Y.Z.md` (optional;
     if absent, GitHub auto-generates release notes). Keep paragraphs and list
     items unwrapped (one line each) in `docs/releases/*.md` because GitHub
     Releases renders single newlines as hard `<br>` breaks.
3. **Run local pre-release verification**:
   ```bash
   pipenv run check-all --full
   pipenv run coverage-ci
   pipenv run python -m build
   pipenv run twine check dist/*
   ```
   If you edited `grammar/Sapphire.g4`, also ensure `pipenv run antlr` and
   `python3 tools/vscode-extension/scripts/generate_grammar.py` produce no
   uncommitted diff. Clean up `dist/`, `build/`, and `sapphire_lang.egg-info/`
   after verifying.
4. **Commit and merge to `main`**:
   ```bash
   git commit -am "chore: release vX.Y.Z"
   git push origin main
   ```
   Wait for `.github/workflows/ci.yml` to pass on `main` across the full Python
   matrix (`3.12`, `3.14`, `3.15`), VS Code extension, and website jobs.
5. **Create and push an annotated Git tag**:
   ```bash
   git tag -a vX.Y.Z -m "Release vX.Y.Z"
   git push origin vX.Y.Z
   ```

### Release CI automation

Pushing a `v*` tag triggers `.github/workflows/release.yml`, which:
1. Validates that the tag (`vX.Y.Z`) matches `pyproject.toml`,
   `compiler/Cargo.toml` (`workspace.package.version`), and the CLI fallback
   version in `sapphire/cli/sapphire.py`, and checks whether
   `tools/vscode-extension/package.json` matches to decide whether to attach
   the `.vsix` asset.
2. Runs the verification suite across parallel jobs: ANTLR parser and TextMate
   grammar sync checks, `pipenv run lint`, `pipenv run typecheck`,
   `pipenv run coverage-ci`, `pipenv run sapphire test -j 0`,
   `pipenv run coverage-lua`, Rust `cargo fmt`/`clippy`/`test`,
   `tools/diff_compiler.py` parity checks (`--phase 0`, `e2e`, `7`) and
   `sapphire test -t native` (`-O0` and `-O2`) with `SAPPHIRE_VERIFY_LLVM_IR=1`,
   Linux ARM64 (`ubuntu-24.04-arm`) native verification, Miri (`cargo +nightly
   miri test -p sapphire-runtime`), and ASan+UBSan+MSan native E2E, sample
   parity, and `-O0`/`-O2`/`-O3` differential fuzzing.
3. Builds the source distribution and wheel via `python -m build`, validates
   them with `twine check dist/*`, and smoke-tests installing and running the
   built wheel across Python, Lua, `sapphire check --json`, `build -t love2d`,
   and `sapphire lsp` in an isolated virtualenv.
4. Builds release prebuilt native toolchain tarballs (`sapphire-native` and
   `libsapphire_runtime.a`) for Linux x86\_64 (built on `ubuntu-22.04` and
   smoke-tested with the wheel on `ubuntu-latest` / `clang` 18) and macOS ARM64
   (built and smoke-tested on `macos-latest`), plus standalone zero-Python CLI
   bundles (`sapphire-cli-<tag>-<target>.{tar.gz,zip}`) via
   `tools/build_standalone_cli.py` (PyInstaller `--onedir`) for Linux x86\_64,
   macOS ARM64, and Windows x86\_64, smoke-tested in isolated environments.
5. Runs VS Code extension tests (`npm test`), packages the `.vsix` archive via
   `npx --yes @vscode/vsce package`, smoke-tests that `vscode-languageclient`
   and `out/extension.js` load cleanly from the unpacked `.vsix`, and runs
   website tests and the Astro production build (`web/`).
6. Stages `.whl`, `.tar.gz`, prebuilt native toolchain archives, standalone CLI
   archives, and (when its version matches the tag) `.vsix`, generates and
   verifies `SHA256SUMS.txt`, and publishes a GitHub Release using curated
   release notes from `docs/releases/<tag>.md` when present (automatically
   marking `v0.*` and `-` pre-release tags as prereleases).
7. In a separate `publish-pypi` job scoped to the `pypi` GitHub environment,
   downloads the built `.whl` and `.tar.gz` artifacts and publishes them to PyPI
   via Trusted Publishing (`pypa/gh-action-pypi-publish@release/v1` using OIDC
   `id-token: write`, with no PyPI API token secrets required). This job only
   runs on `v*` tag pushes.

The workflow can also be triggered manually via `workflow_dispatch` with a
required `tag` input (e.g. `v0.2.0`) and a `dry_run` boolean input (defaulting
to `true`). When `dry_run` is `true`, the full verification, build, tarball
matrix, checksum, and smoke-test pipeline runs without creating a GitHub Release
or uploading to PyPI—allowing full rehearsal before tagging.
