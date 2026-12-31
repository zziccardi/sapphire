# Documentation Guidelines (`docs/`)

- `docs/` is rendered directly by the Astro site in `web/` using `marked`
  (`web/src/lib/markdown.ts`), not Jekyll.
- Do **not** use Jekyll/Kramdown directives (`{: .no_toc }`, `{: .text-delta }`,
  `{:toc}`) or Jekyll-only HTML TOC blocks in `docs/*.md`; they render as
  literal text on the website.
- Table of contents navigation is generated automatically from `##` headings by
  `web/src/pages/docs/[slug].astro` (and `web/src/pages/compare/[slug].astro`).
- Relative links between docs (e.g. `SPEC.md`, `rust_comparison.md`) are
  rewritten to site routes via `DOC_LINK_MAP` in `web/src/lib/markdown.ts`,
  which is derived automatically from `DOC_PAGES` (`web/src/data/docs.ts`) and
  `COMPARISON_PAGES` (`web/src/data/comparisons.ts`); adding a page there
  generates routes, sidebar navigation, and link rewriting together.
- Keep language comparisons (`*_comparison.md`) focused strictly on comparing
  the languages themselves—not host frameworks (e.g. Love2D) or third-party
  dialects.
- Use `Lua 5.1` only in technical docs where the target version matters;
  otherwise refer simply to `Lua`.
- **No raw LaTeX in `docs/*.md`**: The Astro site does not render KaTeX, and
  `web/src/data/docs.test.ts` catches `$O(...)` inline math (`rawLatex`); avoid
  all inline or block `$...$` math and use backtick code spans (e.g. `` `O(1)` ``,
  `` `O(n)` ``) instead of `$O(1)$`.
- **Cross-platform heading anchors (GitHub + Astro)**: Avoid `&`, spaced
  slashes (` / `), or symbol-only tokens/punctuation (such as `` `??` ``,
  `...`, or `{ ... }`) in linked Markdown headings—use `and` instead of `&` or
  `/` and keep inline code in headings alphanumeric so anchor slugs resolve
  identically on both GitHub (which turns punctuation gaps into `--`) and Astro
  (which collapses `-+` to `-`). Always verify with `npm test` in `web/` (or
  check `web/src/data/docs.test.ts`) when editing docs.
- **Terminology**: Refer to Sapphire's memory-safety model as a
  **lifetime-annotation-free borrow checker** (or **local borrow checker** for
  short, sentence case, not title-cased like a proper noun), with **call-site
  exclusivity** (or **access exclusivity**) naming the overlapping-access rule
  inside it. Clearly distinguish Sapphire's **second-class** local borrows (no
  first-class `&'a T` / `T&` reference types in structs or return values) from
  Rust's first-class, lifetime-polymorphic borrow checker, and say
  **lifetime-annotation-free** rather than "lifetime-free" (resources still have
  lifetimes; they just do not require explicit annotations).
- **Release notes (`docs/releases/*.md`)**: Exempt from the 80-character line
  limit—keep each paragraph and bullet on a single unwrapped line because GitHub
  Releases renders single newlines as hard `<br>` breaks.
- **Blog posts (`docs/blog/<slug>.md`)**: Follow the YAML frontmatter template
  in `docs/blog/README.md` (only `title`, `date`, and `summary` are required;
  filenames use plain lowercase slugs without date prefixes). Relative links to
  docs (`../ownership.md`) and sibling posts (`./other-post.md`) are rewritten
  automatically for the website, and complete `sapphire` code fences are
  type-checked by `sapphire/code_gen/web_snippets_test.py` (annotate incomplete
  syntax excerpts with `sapphire fragment` or `sapphire no-check`).
- **Audience split (`ownership.md` vs. `SPEC.md`)**: Keep `docs/ownership.md`
  accurate to the compiler but approachable as an onboarding guide for
  programmers coming from garbage-collected / non-systems languages (Python,
  Lua, JavaScript, Go, Swift). Defer exhaustive corner cases and formal rules
  to `docs/SPEC.md`, which is the normative source of truth.

