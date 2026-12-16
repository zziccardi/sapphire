# Contributing to Sapphire

Thank you for your interest in contributing to Sapphire! For detailed
environment setup and compiler architecture notes, see
[docs/development.md](docs/development.md) and
[docs/compiler.md](docs/compiler.md).

## Getting started

1. Fork and clone the repository.
2. Install Python dependencies (Python 3.12+ and `pipenv`):

```bash
pipenv install --dev
```

3. Verify your environment by running the unit and native test suites:

```bash
pipenv run test-fast
pipenv run sapphire test -j 0
pipenv run sapphire test -t lua -j 0
```

## Making changes

* **Grammar edits**: If you modify `grammar/Sapphire.g4`, regenerate the
  committed ANTLR4 parser files before committing:
  ```bash
  pipenv run antlr
  ```
* **Syntax highlighting**: If you add keywords or change tokens, regenerate the
  TextMate grammar:
  ```bash
  python3 tools/vscode-extension/scripts/generate_grammar.py
  ```
* **Language semantics**: Update [docs/SPEC.md](docs/SPEC.md) (and
  [docs/ownership.md](docs/ownership.md), [docs/builtins.md](docs/builtins.md),
  or [docs/stdlib.md](docs/stdlib.md) when relevant) whenever language behavior
  changes.
* **Markdown style**: Keep lines at or under 80 characters (except URLs), use
  sentence case for headings, and avoid horizontal rules.
* **Sapphire style**: Follow [docs/style_guide.md](docs/style_guide.md) (2-space
  indentation, max 80-character lines, explicit semicolons).

## Pre-PR checklist

Run these checks locally before opening a pull request (or run
`pipenv run check-all --full` to cover Python, Web, and VS Code checks in one
command):

```bash
pipenv run lint
pipenv run typecheck
pipenv run coverage      # parallel unit tests + >=93% statement+branch gate
pipenv run coverage-lua  # native Lua tests + >=85% Lua stdlib coverage gate
pipenv run sapphire test -j 0
pipenv run check-samples
```

If you modified the VS Code extension (`tools/vscode-extension/`) or website
(`web/`), also run `npm test` (and `npm run build` for `web/`) in that
directory.
