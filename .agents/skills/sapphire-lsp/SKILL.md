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

* Convert UTF-16 ↔ Unicode code-point columns at all LSP boundaries using the
  canonical helpers in `sapphire/lsp/positions.py` (`codepoint_to_utf16`,
  `utf16_to_codepoint`, `codepoint_span_to_utf16`, `to_utf16_col`, `cp_range`,
  `get_doc_line`); never duplicate UTF-16 wrappers in individual providers.
* Treat `end_column` as exclusive across parser spans, diagnostics, and LSP
  ranges.
* Clamp `<EOF>` syntax error spans to length `1`.
* Keep semantic tokens strictly non-overlapping and sorted.
* Resolve local declarations before globals in hover, completion, and
  go-to-definition providers.
* Use horizontal whitespace `[ \t]*` (never `\s*`) in receiver/call regexes
  so incomplete expressions on prior lines never merge across newlines.
* Route all comment, string, and nested f-string masking or cursor checks
  through `sapphire/lsp/lexer_utils.py` (`mask_document_lines`,
  `mask_comments_and_strings`, `is_in_comment_or_string`) rather than writing
  provider-local string/comment scanners.
* Drive LSP Quick Fixes in `code_action_provider.py` from `diagnostic.code` and
  typed `Diagnostic.data` payloads (`sapphire/common/diagnostics.py`) instead of
  scraping English diagnostic prose.
* Use `lsprotocol.types.CompletionItemKind` enum members (never raw integers)
  in `completion_provider.py`, and use `collections.deque` for BFS traversals.

## 3. Caching and invalidation

* Preserve valid semantic/token caches across transient syntax errors while
  the user is typing.
* Clear stale caches when a document becomes validly empty or closes
  (`did_close`).
* Evict non-open dependency caches on `did_change_watched_files`.
* Deduplicate multi-branch helpers shared across LSP providers (such as
  `resolve_member_chain` between completion and signature help) to keep
  behavior consistent and avoid fragmented branch coverage.
* Prefer Python `match`/`case` for multi-branch AST/symbol node classification
  in LSP providers, annotate subclass overrides (`SemanticTokensTypeChecker`,
  `NormalizedUriDict`) with `@typing.override`, and keep provider helpers
  within `tools/code_quality_test.py` size and complexity ceilings.

## 4. VS Code extension (`tools/vscode-extension/`)

* Keep `tools/vscode-extension/` compiled as CommonJS (`"module": "node16"`
  without `"type": "module"`) with `engines.vscode` compatible with
  `vscode-languageclient`.
* Keep `tools/vscode-extension/out/` untracked.
* Serialize `activate()`, config restarts, and `deactivate()` onto a single
  lifecycle queue so `deactivate()` during a pending restart never leaves an
  orphaned language client running; test with async-delayed `stop()`/`start()`
  mocks in `tools/vscode-extension/test/extension.test.mjs`.
* Whenever `grammar/Sapphire.g4` changes, regenerate the TextMate grammar and
  run its drift test (including regex match/reject cases and keyword sync with
  `web/src/lib/sapphire_highlight.ts`):

  ```bash
  python3 tools/vscode-extension/scripts/generate_grammar.py
  pipenv run python -m unittest discover -s tools/vscode-extension/scripts -p "*_test.py"
  ```

## 5. Testing and verification

* Test incremental ranged `didChange` edits (not only full-document sync) and
  live open-dependent revalidation on `did_save` / `did_change_watched_files`
  in `sapphire/lsp/server_stdio_test.py`.
* Test non-BMP UTF-16 positions (e.g., emoji before tokens) across all LSP
  providers (Hover, Completion, Signature, Definition, CodeAction,
  SemanticTokens).
* Keep comment, string, and nested f-string masking in
  `sapphire/lsp/lexer_utils.py` document-aware across multi-line `/* ... */`
  block comments and covered by `sapphire/lsp/lexer_utils_test.py`.
* Verify Quick Fixes survive reworded diagnostic prose via structured
  `Diagnostic.data` in `sapphire/lsp/code_action_provider_test.py`.
* Register every new LSP provider or request handler in
  `sapphire/lsp/lsp_fuzz_test.py`.

```bash
pipenv run lint && pipenv run typecheck
pipenv run python -m unittest discover -s sapphire/lsp -p "*_test.py"
pipenv run python -m unittest discover -s tools/vscode-extension/scripts -p "*_test.py"
npm --prefix tools/vscode-extension run lint && npm --prefix tools/vscode-extension test
```
