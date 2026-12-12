# Documentation Guidelines (`docs/`)

- `docs/` is rendered directly by the Astro site in `web/` using `marked`
  (`web/src/lib/markdown.ts`), not Jekyll.
- Do **not** use Jekyll/Kramdown directives (`{: .no_toc }`, `{: .text-delta }`,
  `{:toc}`) or Jekyll-only HTML TOC blocks in `docs/*.md`; they render as
  literal text on the website.
- Table of contents navigation is generated automatically from `##` headings by
  `web/src/pages/docs/[slug].astro` (and `web/src/pages/compare/[slug].astro`).
- Relative links between docs (e.g. `SPEC.md`, `rust_comparison.md`) are
  rewritten to site routes via `DOC_LINK_MAP` in `web/src/lib/markdown.ts`;
  when adding a new doc page, update both `DOC_LINK_MAP` and `DOC_PAGES` in
  `web/src/data/docs.ts` so routes and sidebar navigation are generated.
- Keep language comparisons (`*_comparison.md`) focused strictly on comparing
  the languages themselves—not host frameworks (e.g. Love2D) or third-party
  dialects.
- Use `Lua 5.1` only in technical docs where the target version matters;
  otherwise refer simply to `Lua`.
- **Cross-platform heading anchors (GitHub + Astro)**: Avoid `&`, spaced
  slashes (` / `), or extra punctuation (such as `...` or `{ ... }`) in linked
  Markdown headings—use `and` instead of `&` or `/` and keep inline code in
  headings concise so anchor slugs resolve identically on both GitHub (which
  turns ` / ` into `--`) and Astro (which collapses `-+` to `-`). Always verify
  with `npm test` in `web/` (or check both Astro and GitHub slug rules in
  `web/src/data/docs.test.ts`) when editing linked headings.
- **Terminology**: Refer to Sapphire's memory-safety model as **scope-bound
  exclusivity** (sentence case, not title-cased like a proper noun, and not
  "borrow-checking", which conflates it with Rust), and say
  **lifetime-annotation-free** rather than "lifetime-free" (resources still have
  lifetimes; they just do not require explicit annotations).
