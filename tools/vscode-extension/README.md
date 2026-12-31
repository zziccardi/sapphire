# Sapphire for Visual Studio Code

Official language support for the
[Sapphire programming language](https://sapphire-lang.org/) (`.sp` files) in
Visual Studio Code, powered by the Sapphire Language Server (`sapphire lsp`).

## Features

* **Semantic highlighting**: Compiler-backed semantic coloring for structs,
  protos, traits, enums, functions, methods, parameters, and variable
  mutability.
* **Diagnostics & Quick Fixes**: Real-time syntax errors, type, ownership,
  exclusivity, and arena diagnostics, static lint warnings, and one-click Quick
  Fix code actions.
* **Hover information**: Inspect declared types, signatures, and categories on
  hover.
* **Autocompletion**: Dot-access member suggestions (fields, methods, built-in
  `String`/collection/handle helpers, enum variants, module exports) alongside
  scope identifiers, keywords, types, and annotations.
* **Go to definition**: Jump to variable, function, struct, trait, enum, field,
  or imported declarations (`F12` / `Cmd+Click`).
* **Rename symbol**: Refactor variables, parameters (including named
  arguments), functions, structs, fields, methods, trait methods, enums,
  generic type parameters, import aliases, and exported symbols across the
  workspace (`F2` with preview via `Shift+Enter`).
* **Signature help**: Parameter hints, doc comments, and active parameter
  tracking inside function, constructor, and method calls.
* **Document symbols & outline**: Hierarchical outline, breadcrumbs, and Go to
  Symbol (`Cmd+Shift+O`).
* **Syntax highlighting & editing**: Fast TextMate fallback highlighting,
  bracket matching, and auto-closing pairs.
* **Love2D hot-reload launcher**: Run **Sapphire: Run Love2D (Hot Reload)** from
  the Command Palette on any `.sp` file to launch `sapphire run <file> -t love2d
  --dev` directly in an integrated terminal.

## Requirements

Static TextMate syntax highlighting works out of the box. For full IDE features
(diagnostics, semantic tokens, completion, hover, go-to-definition, rename
symbol, signature help, Quick Fixes), either download a prebuilt zero-Python
standalone CLI archive from
[GitHub releases](https://github.com/zziccardi/sapphire/releases), or install
the `sapphire-lang` CLI via Python 3.12+:

```bash
pipx install sapphire-lang
# or:
pip install sapphire-lang
```

Make sure `sapphire` is on your `PATH`, or point `sapphire.lsp.path` to the
executable in VS Code settings.

## Extension settings

Configure the language server in your user or workspace `settings.json`:

* `sapphire.lsp.path` (default: `"sapphire"`): Path or executable name for the
  Sapphire CLI (for example `"/usr/local/bin/sapphire"` or `"pipenv"`).
* `sapphire.lsp.args` (default: `["lsp"]`): Arguments passed to the executable
  to launch the Language Server (for example `["run", "sapphire", "lsp"]` when
  using `pipenv`).

## Links

* [Website and playground](https://sapphire-lang.org/)
* [Quick start guide](https://sapphire-lang.org/docs/quickstart)
* [Language specification](https://sapphire-lang.org/docs/spec)
* [GitHub repository and issues](https://github.com/zziccardi/sapphire)

## Contributing and local development

To build, test, or package this extension from source, see the
[contributor development guide](https://sapphire-lang.org/docs/development) in
the Sapphire repository.
