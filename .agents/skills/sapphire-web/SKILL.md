---
name: sapphire-web
description: >-
  Guidelines for the Sapphire Astro documentation and Pyodide playground site
  (web/), including routing, content sources, security/XSS hygiene, inline
  scripts, accessibility, and build verification.
---

# Sapphire website and playground guidelines (`web/`)

Use this skill when modifying the Astro site, docs renderer, or browser
Pyodide playground in `web/`. See also `web/AGENTS.md` and `docs/AGENTS.md`.

## 1. Stack, routing, and content sources

* **Stack**: Astro + Tailwind CSS v4 + Shiki + Pagefind, deployed to GitHub
  Pages at `https://sapphire-lang.org` (`web/astro.config.mjs`).
* **Routing**: Wrap internal links and asset paths with `withBase()` from
  `web/src/lib/url.ts`.
* **Single source of truth**: Docs come from `../docs/` (`src/data/docs.ts`),
  blog posts from `../docs/blog/<slug>.md` (`src/data/blog.ts`,
  `src/lib/frontmatter.ts`, `src/pages/blog/rss.xml.ts`), examples from
  `../samples/` (`src/data/examples.ts`), and homepage showcase snippets from
  `web/src/data/homepage_snippets.ts`. `DOC_LINK_MAP` in
  `web/src/lib/markdown.ts` is derived automatically from `DOC_PAGES` and
  `COMPARISON_PAGES`, and `SUPPORTED_LANGS` is derived from
  `web/src/lib/highlight.ts` (`REGISTERED_LANGS` + `LANG_ALIASES`).
* **Pyodide compiler bundle**: `predev` and `prebuild` run
  `web/scripts/bundle-compiler.mjs` to generate gitignored
  `web/public/sapphire-compiler.json` from all non-test `.py`, `.sp`, and
  `.lua` files under `sapphire/` (excluding `lsp/`, `mir/`, and `__pycache__/`).

## 2. Astro, scripts, and security hygiene

* **Astro whitespace**: Use explicit `{' '}` between inline text and adjacent
  tags (`<span>`, `<code>`) across newlines so Astro does not collapse spaces.
* **Client controllers and inline scripts**: Extract stateful browser logic
  (search, blog tag filtering, ARIA tab groups via
  `web/src/lib/tabs_controller.ts`, playground) out of `<script is:inline>` into
  unit-tested TypeScript controllers under `web/src/lib/*_controller.ts`,
  reusing `escapeHtml` and `sanitizeUrl` from `web/src/lib/url.ts` rather than
  duplicating inline sanitizers. Model browser DOM elements with minimal
  structural TypeScript interfaces (parameterizing
  `contains?: (node: TNode) => boolean` with `TNode = Node | null`) so Vitest
  tests run without adding `jsdom` while satisfying strict `astro check`
  diagnostics. For simple `<script is:inline>` blocks, remember Astro checks
  them as plain JavaScript—never use TypeScript annotations (`let x: T`) or
  `as` assertions inside them (`astro check` fails with `ts(8010)` /
  `ts(8016)`).
* **Markdown and XSS safety**:
  * Pass a replacement callback (`() => html`) to `String.prototype.replace`
    when inserting highlighted code so `$` patterns (`$$`, `$&`, `$'`) are
    never interpreted.
  * Escape `&` (`&amp;`) before `<`/`>` in Mermaid `<pre class="mermaid">`
    blocks, and escape `<` as `\u003c` in inline JSON `<script>` tags.
  * Sanitize `javascript:`/`data:`/`vbscript:` URIs, HTML attributes, and
    Pagefind `item.excerpt` HTML (preserving only `<mark>` tags); never strip
    HTML tags with a single-pass regex like `.replace(/<[^>]+>/g, '')` (reuse
    `stripHtmlTags` from `web/src/lib/markdown.ts`).
  * Keep registered fenced code languages in `web/src/lib/highlight.ts` aligned
    with `web/src/data/docs.test.ts`, `web/src/data/blog.test.ts`, `docs/*.md`,
    and `docs/blog/*.md` fences, guard async UI queries (e.g., Pagefind search)
    with a monotonic request ID to drop stale responses, and ensure
    `web/src/data/docs.test.ts`, `web/src/data/blog.test.ts`, and
    `web/src/data/examples.test.ts` fail loudly on unknown internal routes,
    missing anchors, or invalid `?sample=` slugs.
  * Keep external CDN assets (`mermaid` in
    `web/src/components/MermaidScript.astro`, Pyodide in
    `web/public/playground-worker.js`) version-pinned with SHA-384 SRI
    verification, keep `playground-worker.js` annotated with `// @ts-check`,
    and keep `playground-worker.js`'s `micropip.install(...)` specifier aligned
    with `pyproject.toml`.
* **Shared UI helpers**:
  * Render inline code entities in summary/catalog cards with `splitInlineCode`
    and strip backticks for `<meta name="description">` with `stripInlineCode`
    from `web/src/data/docs.ts` (avoid `set:html` for card copy).
  * Keep playground live highlighting (`web/src/lib/sapphire_highlight.ts`)
    aligned with `grammar/Sapphire.g4` and
    `tools/vscode-extension/syntaxes/sapphire.tmLanguage.json` (enforced by
    exact set equality in `generate_grammar_test.py`), and keep platform-aware
    shortcuts (`web/src/lib/playground_shortcuts.ts`) bound at the document
    level.

## 3. Verification

Run from `web/` (or via `pipenv run check-all` from the repo root):

```bash
npm run lint
npm test
npm run build
```

For targeted Vitest runs from the repo root, use
`npm --prefix web test -- <path>` (never `npx --prefix web vitest run ...`,
which leaves `process.cwd()` at the repo root and creates a stray root
`node_modules/.vite/` directory). Resolve fixture paths in `web/` tests
relative to `__dirname` rather than `process.cwd()`.

Verify all hardcoded Sapphire snippets (`web/src/data/homepage_snippets.ts`),
generated Lua previews (`web/src/data/examples.ts`), and Pyodide worker
execution against the real `bundle-compiler.mjs` bundle (compile errors, Lua
warnings, `SystemExit`, runtime tracebacks, and all `runnableInPlayground`
samples):

```bash
pipenv run python -m unittest sapphire/code_gen/web_snippets_test.py \
  sapphire/code_gen/transpiler_pyodide_compat_test.py
```
