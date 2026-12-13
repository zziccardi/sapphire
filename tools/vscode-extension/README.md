# VS Code extension

This directory contains the Visual Studio Code extension client for the **Sapphire** programming language. It interfaces with the Sapphire language server to provide rich, editor-level IDE support.

## Features

- **Semantic highlighting**: High-accuracy semantic coloring provided by the compiler frontend (resolving struct definitions, trait names, function calls, methods, parameters, and variable mutability/scopes).
- **Hover support**: Hovering over variables, fields, methods, or parameters displays their declared type signature and category in a detailed Markdown format.
- **Auto-completion**: Suggests dot-access members (struct/proto fields and methods, `String` methods, enum variants, imported module exports) as well as scope-level identifiers, keywords, types, and annotations.
- **Go-to-definition**: Jump directly to variable, function, struct, trait, enum, field, or imported declarations (`F12` / `Cmd+Click`).
- **Signature help**: Parameter hints, doc comments, and active parameter tracking inside function, constructor, and method calls.
- **Document symbols & outline**: Hierarchical symbols for VS Code's Outline view, Breadcrumbs, and Go to Symbol (`Cmd+Shift+O`).
- **Syntax highlighting**: Fast regex-based fallback coloring for structural keywords, types, strings, comments, and numbers.
- **Diagnostics & quick fixes**: Real-time syntax error, type error, semantic lint warning reporting, and one-click Quick Fix code actions.
- **Structural configuration**: Bracket matching and auto-closing pairs for parentheses, braces, brackets, and double quotes.

## Directory structure

- `src/extension.ts`: Client code that launches `sapphire lsp` and connects it to VS Code.
- `syntaxes/sapphire.tmLanguage.json`: Static TextMate syntax highlighter (generated from `grammar/Sapphire.g4`).
- `scripts/generate_grammar.py`: Python tool to rebuild the TextMate grammar file automatically when the compiler's ANTLR-based grammar changes.
- `test/`: Node.js built-in test suite (`extension.test.mjs`, `mock-state.mjs`, `mocks/`).
- `language-configuration.json`: Language behavior rules (brackets, comments).
- `tsconfig.json`: TypeScript compiler configuration.
- `package.json`: Extension settings, requirements, and configurations.

## Development & testing

### 1. Requirements
Ensure you have the following installed in your development environment:
- Node.js (v20+) and `npm`
- Python 3.12+ with the `sapphire` CLI (and `pygls`) available on `PATH` (or configured via `sapphire.lsp.path`)

### 2. Compile & test the extension
From this directory (`tools/vscode-extension`), run:

```bash
npm install
npm run compile
npm test          # Runs tests using Node.js built-in test runner (no third-party dependencies)
npm run coverage  # Runs native test coverage
```

### 3. Launching in debug mode
1. Open this directory (`tools/vscode-extension`) in VS Code and run `npm run compile`.
2. Press `F5` (or launch an Extension Development Host with `code --extensionDevelopmentPath=.`).
3. Open any Sapphire file (`.sp`) in the Extension Development Host window to test highlighting and compiler diagnostics.

## Packaging & installing locally

To install the extension permanently in your local VS Code instance:

1. **Package the extension** into a `.vsix` file:

   ```bash
   npx @vscode/vsce package
   ```

   This compiles the files and creates `sapphire-0.1.0.vsix` in this directory.

2. **Install the package**:
   * **Via CLI**:

     ```bash
     code --install-extension sapphire-0.1.0.vsix
     ```

   * **Via VS Code GUI**: Open the Command Palette (`Cmd+Shift+P`), select `Extensions: Install from VSIX...`, and choose the generated `.vsix` file.

## Extension settings

You can customize the extension behavior in your user or workspace settings (`settings.json`):

* `sapphire.lsp.path` (Default: `"sapphire"`): Path to the `sapphire` CLI executable used to launch the Language Server (`<path> lsp`).
* `sapphire.lsp.args` (Default: `["lsp"]`): Arguments passed to the `sapphire` executable when starting the Language Server (e.g. `["run", "sapphire", "lsp"]` with `pipenv`).
