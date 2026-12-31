# Website Guidelines (`web/`)

- **Stack**: Astro + Tailwind CSS v4 + Shiki + Pagefind, deployed to GitHub Pages
  at `https://sapphire-lang.org` (`astro.config.mjs`).
- **Routing**: Always wrap internal links and asset paths with `withBase()` from
  `src/lib/url.ts`.
- **Content sources**: Docs come from `../docs/` (`src/data/docs.ts`), blog
  posts from `../docs/blog/<slug>.md` (`src/data/blog.ts`, with strict YAML
  frontmatter parsed by `src/lib/frontmatter.ts` and RSS served from
  `src/pages/blog/rss.xml.ts`), and examples from `../samples/`
  (`src/data/examples.ts`). Keep them as the single source of truth rather than
  duplicating content in `web/`.
- **Astro whitespace**: Use explicit `{' '}` between inline text and adjacent
  tags (`<span>`, `<code>`) across newlines so Astro does not collapse spaces.
- **Positioning & copy**: Use **sentence case** everywhere (headings, page
  titles, buttons, tabs, categories, and card titles), avoid comma splices,
  write **Quick start** as two words in UI copy (keeping `/docs/quickstart` as
  the route), include a period after **vs.** (`Sapphire vs. Rust`), and format
  code entities (`Ref<T>`, `@extern`, `guard`, `T?`, `lib.love2d`) in
  monospaced `<code>` spans across catalog and summary cards (stripping
  backticks for `<meta name="description">`). Lead with basic context
  ("statically typed general-purpose language") and plain-English developer
  outcomes before PL/compiler jargon (avoid leading landing/catalog cards with
  *vtable*, *monomorphization*, *RVO*, or *turbofish*; keep deep internals in
  `docs/`). Ensure lead code examples highlight Sapphire-distinctive features
  (e.g. multi-parent struct delegation, default/named args, implicit trait
  parameters) rather than looking like Rust with minor syntax tweaks. Use
  **lifetime-annotation-free borrow checker** (or **local borrow checker** for
  short, with **call-site exclusivity** for the overlapping-access rule) and
  **lifetime-annotation-free** (not "lifetime-free"). Brand integration
  generically as **host interop / host environments** with Love2D as one
  built-in example (never refer to Love2D as a language), and omit `5.1` from
  `Lua` in marketing/UI copy.
- **Nav, ordering & playground scope**: Keep top-level nav labels as nouns
  (`Docs`, `Examples`, `Comparisons`, `Blog`, `Playground`) and list language
  comparisons alphabetically (`C++`, `C#`, `Go`, `Lua`, `Python`, `Rust`,
  `Swift`, `TypeScript`).
  Keep `/playground` strictly for runnable programs; present non-runnable
  host-environment samples on `/examples` (e.g., with a generated-output
  toggle).
- **Layout, code panes & interactive controls**: Size desktop doc detail pages
  (`src/pages/docs/[slug].astro`), blog post pages
  (`src/pages/blog/[slug].astro`), and homepage code sections
  (`src/pages/index.astro`) wide enough that 80-character Sapphire code blocks
  render without horizontal scrolling. Ensure side-by-side code panes fill full
  height with `bg-[var(--bg-code)]` and `[&>pre]:flex-1` so shorter panes never
  expose mismatched surface backgrounds. Preserve the `@layer base` pointer
  cursor rule in `src/styles/global.css` (Tailwind v4 defaults buttons to
  `cursor: default`), and detect Apple platforms for keyboard shortcut badges
  and document-level handlers (`⌘+Enter` on macOS/iOS vs. `Ctrl+Enter`
  elsewhere). Keep user-facing language/tooling docs (like `testing.md`) under
  **Language reference** rather than **Compiler & contributing**.
- **Theme & diagrams**: Dark mode is controlled via `[data-theme="dark"]` on
  `<html>` with matching `color-scheme: light` / `dark` declarations so native
  scrollbars and form controls match the active theme. Dynamic client-side
  widgets (such as Mermaid diagrams via `src/components/MermaidScript.astro`)
  must observe `data-theme` changes and re-render accordingly.
- **Accessibility & contrast**: Keep `--accent-primary` (links, pills, focus
  rings) separate from `--accent-solid` / `--accent-solid-hover` (white-text
  buttons) so all text and muted captions meet WCAG AA (≥ 4.5:1) in both
  themes. Preserve the skip-to-content link (`#main-content`), `:focus-visible`
  outlines, and `prefers-reduced-motion` rules. Set `aria-current="page"` on
  active nav/sidebar links, use `role="group"` + `aria-pressed` for filter
  buttons (reserve `role="tablist"` for `role="tab"` / `role="tabpanel"` pairs
  with arrow-key navigation), mark decorative SVGs `aria-hidden="true"` with
  unique `<defs>` IDs per instance, use stretched heading links
  (`after:absolute after:inset-0`) for clickable cards, constrain `<select>`
  and flex children (`min-w-0 max-w-full`) to prevent mobile overflow, and
  provide `Escape` to leave Tab-indenting editors.
- **Client controllers & inline scripts**: Extract stateful browser logic (such
  as search, blog tag filtering, ARIA tab groups via
  `src/lib/tabs_controller.ts`, and playground orchestration) out of
  `<script is:inline>` into unit-tested TypeScript modules under
  `src/lib/*_controller.ts` reusing shared `escapeHtml`/`sanitizeUrl` helpers
  from `src/lib/url.ts` (never duplicate inline sanitizers). Keep homepage
  showcase snippets in `src/data/homepage_snippets.ts` rather than Astro
  frontmatter. For simple `<script is:inline>` blocks, remember Astro checks
  them as plain JavaScript—never use TypeScript type annotations (`let x: T`)
  or `as` assertions inside them (`astro check` fails with `ts(8010)` /
  `ts(8016)`).
- **Markdown & security**: Always pass a replacement callback (`() => html`) to
  `String.prototype.replace` when inserting highlighted code blocks so `$`
  patterns (`$$`, `$&`, `$'`) are never interpreted. Escape `&` (`&amp;`)
  before `<`/`>` in Mermaid `<pre class="mermaid">` blocks, escape `<` as
  `\u003c` in inline JSON `<script>` tags, sanitize `javascript:`/`data:` URIs
  and HTML attributes, never strip HTML tags with a single-pass regex like
  `.replace(/<[^>]+>/g, '')` (triggers CodeQL
  `js/incomplete-multi-character-sanitization`—reuse `stripHtmlTags` from
  `src/lib/markdown.ts`). `DOC_LINK_MAP` is derived automatically from
  `DOC_PAGES` + `COMPARISON_PAGES` and `SUPPORTED_LANGS` is derived from
  `src/lib/highlight.ts`'s `REGISTERED_LANGS`/`LANG_ALIASES` (keep
  `src/data/docs.test.ts` and `src/data/blog.test.ts` aligned with `docs/*.md`
  and `docs/blog/*.md` fences), guard async UI queries (e.g. Pagefind search)
  with a monotonic request ID to drop stale responses, and ensure
  `src/data/docs.test.ts`, `src/data/blog.test.ts`, and
  `src/data/examples.test.ts` fail loudly on unknown internal routes, missing
  anchors, or invalid `?sample=` slugs.
  Pin external CDN scripts (`mermaid` in `src/components/MermaidScript.astro`,
  Pyodide in `public/playground-worker.js`) to exact versions with SHA-384 SRI
  verification, keep `public/playground-worker.js` type-checked with
  `// @ts-check`, and keep `playground-worker.js`'s `micropip.install(...)`
  requirement aligned with `pyproject.toml`.
- **Verification**: Run `npm run lint` (Biome), `npm test`, and `npm run build`
  in `web/` after changes (`predev`/`prebuild` runs `scripts/bundle-compiler.mjs`
  to generate gitignored `public/sapphire-compiler.json` for the Pyodide
  playground). Keep all hardcoded `.sp` snippets
  (`src/data/homepage_snippets.ts`), blog post Sapphire blocks
  (`docs/blog/*.md`), and generated Lua previews (`src/data/examples.ts`)
  covered by `sapphire/code_gen/web_snippets_test.py`, and verify Pyodide
  worker behavior against the real `bundle-compiler.mjs` bundle (compile
  errors, Lua warnings, `SystemExit`, runtime tracebacks, and all
  `runnableInPlayground` samples) via
  `sapphire/code_gen/transpiler_pyodide_compat_test.py`.
