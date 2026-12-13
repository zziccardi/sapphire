# Changelog

All notable changes to the **Sapphire** VS Code extension will be documented in
this file.

## [0.1.0] - 2026-12-18

Initial public release of the Sapphire VS Code extension.

### Added
* Static TextMate syntax highlighting (`source.sp`) and language configuration
  (bracket matching, auto-closing pairs, comments) for `.sp` files.
* Language Server Protocol (LSP) client launching `sapphire lsp` with
  configurable `sapphire.lsp.path` and `sapphire.lsp.args` settings.
* Semantic highlighting, hover types, autocompletion, go-to-definition,
  signature help, document symbols/outline, real-time diagnostics, and Quick
  Fix code actions powered by the Sapphire compiler frontend.
