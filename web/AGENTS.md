# Website Guidelines (`web/`)

- **Stack**: Astro + Tailwind CSS v4 + Shiki + Pagefind, deployed to GitHub Pages
  at `https://sapphire-lang.org` (`astro.config.mjs`).
- **Routing**: Always wrap internal links and asset paths with `withBase()` from
  `src/lib/url.ts`.
- **Content sources**: Docs come from `../docs/` (`src/data/docs.ts`) and
  examples from `../samples/` (`src/data/examples.ts`). Keep them as the single
  source of truth rather than duplicating content in `web/`.
- **Astro whitespace**: Use explicit `{' '}` between inline text and adjacent
  tags (`<span>`, `<code>`) across newlines so Astro does not collapse spaces.
- **Positioning & copy**: Lead with basic context ("statically typed
  general-purpose language") and plain-English developer outcomes before
  PL/compiler jargon (avoid leading landing/catalog cards with *vtable*,
  *monomorphization*, *RVO*, or *turbofish*; keep deep internals in `docs/`).
  Ensure lead code examples highlight Sapphire-distinctive features (e.g.
  multi-parent struct delegation, default/named args, implicit trait
  parameters) rather than looking like Rust with minor syntax tweaks. Use
  **Scope-Bound Exclusivity** (not "borrow-checking") and
  **lifetime-annotation-free** (not "lifetime-free"). Brand integration
  generically as **host interop / host environments** with Love2D as one
  built-in example (never refer to Love2D as a language), and omit `5.1` from
  `Lua` in marketing/UI copy.
- **Nav, ordering & Playground scope**: Keep top-level nav labels as nouns
  (`Docs`, `Examples`, `Comparisons`, `Playground`) and list language
  comparisons alphabetically (`C++`, `Lua`, `Rust`, `Swift`). Keep `/playground`
  strictly for runnable programs; present non-runnable host-environment samples
  on `/examples` (e.g., with a generated-output toggle).
- **Theme & Diagrams**: Dark mode is controlled via `[data-theme="dark"]` on
  `<html>` with matching `color-scheme: light` / `dark` declarations so native
  scrollbars and form controls match the active theme. Dynamic client-side
  widgets (such as Mermaid diagrams) must observe `data-theme` changes and
  re-render accordingly.
- **Accessibility & Contrast**: Keep `--accent-primary` (links, pills, focus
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
- **Inline scripts (`<script is:inline>`)**: Astro checks `<script is:inline>`
  blocks as plain JavaScript, not TypeScript—never use TypeScript type
  annotations (`let x: T`) or `as` assertions inside them (`astro check` fails
  with `ts(8010)` / `ts(8016)`).
- **Markdown & Security**: Always pass a replacement callback (`() => html`) to
  `String.prototype.replace` when inserting highlighted code blocks so `$`
  patterns (`$$`, `$&`, `$'`) are never interpreted. Escape `&` (`&amp;`)
  before `<`/`>` in Mermaid `<pre class="mermaid">` blocks, escape `<` as
  `\u003c` in inline JSON `<script>` tags, sanitize `javascript:`/`data:` URIs
  and HTML attributes, never strip HTML tags with a single-pass regex like
  `.replace(/<[^>]+>/g, '')` (triggers CodeQL
  `js/incomplete-multi-character-sanitization`—reuse `stripHtmlTags` from
  `src/lib/markdown.ts`), keep `src/lib/highlight.ts` registered languages
  aligned with `docs/*.md` fences, and guard async UI queries (e.g. Pagefind
  search) with a monotonic request ID to drop stale responses.
- **Verification**: Run `npm test` and `npm run build` in `web/` after changes
  (`predev`/`prebuild` runs `scripts/bundle-compiler.mjs` to generate gitignored
  `public/sapphire-compiler.json` for the Pyodide playground), and verify
  embedded Sapphire snippets (e.g., in `index.astro`) with
  `pipenv run sapphire check`.
