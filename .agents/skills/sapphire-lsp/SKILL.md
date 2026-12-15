---
name: sapphire-lsp
description: >-
  Guidelines and invariants for the Sapphire Language Server (sapphire/lsp/)
  and VS Code extension (tools/vscode-extension/), including UTF-16 position
  mapping, workspace buffer isolation, cache lifecycle, and testing.
---

# Sapphire LSP and VS Code extension guidelines

Use this skill when modifying `sapphire/lsp/` or `tools/vscode-extension/`.

## 1. Server architecture and DI

* Always construct servers via `create_server(workspace=...)` rather than
  relying on a module-level server singleton.
* In unit tests, inject `workspace=FakeWorkspace(...)` from
  `testing/test_utils.py` into `SapphireLanguageServer` / `create_server()`
  instead of mocking `ls.protocol._workspace`.
* Never overwrite open workspace buffers from disk when resolving imports or
  refreshing documents.

## 2. Positions, spans, and syntax recovery

* Convert UTF-16 ↔ Unicode code-point columns at all LSP boundaries.
* Treat `end_column` as exclusive across parser spans, diagnostics, and LSP
  ranges.
* Clamp `<EOF>` syntax error spans to length `1`.
* Keep semantic tokens strictly non-overlapping and sorted.
* Resolve local declarations before globals in hover, completion, and
  go-to-definition providers.
* Use horizontal whitespace `[ \t]*` (never `\s*`) in receiver/call regexes
  so incomplete expressions on prior lines never merge across newlines.

## 3. Caching and invalidation

* Preserve valid semantic/token caches across transient syntax errors while
  the user is typing.
* Clear stale caches when a document becomes validly empty or closes
  (`did_close`).
* Evict non-open dependency caches on `did_change_watched_files`.
* Deduplicate multi-branch helpers shared across LSP providers (such as
  `resolve_member_chain` between completion and signature help) to keep
  behavior consistent and avoid fragmented branch coverage.

## 4. VS Code extension (`tools/vscode-extension/`)

* Keep `tools/vscode-extension/` compiled as CommonJS (`"module": "node16"`
  without `"type": "module"`) with `engines.vscode` compatible with
  `vscode-languageclient`.
* Keep `tools/vscode-extension/out/` untracked.
* Whenever `grammar/Sapphire.g4` changes, regenerate the TextMate grammar and
  run its drift test:

  ```bash
  python3 tools/vscode-extension/scripts/generate_grammar.py
  pipenv run python -m unittest discover -s tools/vscode-extension/scripts -p "*_test.py"
  ```

## 5. Verification

```bash
pipenv run lint && pipenv run typecheck
pipenv run python -m unittest discover -s sapphire/lsp -p "*_test.py"
pipenv run python -m unittest discover -s tools/vscode-extension/scripts -p "*_test.py"
npm test --prefix tools/vscode-extension
```
