# Sapphire blog posts (`docs/blog/`)

Blog posts are plain Markdown files stored in `docs/blog/<slug>.md` and
rendered automatically by the Astro website at `/blog/<slug>/` and
`/blog/rss.xml`. This `README.md` file is ignored by the blog loader.

## Adding a new post

1. Create `docs/blog/<slug>.md` using lowercase kebab-case (for example,
   `docs/blog/introducing-sapphire.md` publishes to
   `/blog/introducing-sapphire/`).
2. Copy the starter template below to the top of the file:

```markdown
---
title: Sentence-case post title
date: 2026-12-30
summary: One or two sentences describing the post. Supports `inline code`.
tags: [Releases, Tooling]
---

Opening paragraph in standard Markdown.

## First section

Link to [documentation](../ownership.md) or [another post](./other-post.md).
```

## Frontmatter fields

Only `title`, `date`, and `summary` are required. Unknown keys fail the website
build and unit tests loudly.

| Field | Required | Default / notes |
| --- | --- | --- |
| `title` | Yes | Sentence-case post title. |
| `date` | Yes | ISO `YYYY-MM-DD`; controls sorting, `<time>`, and RSS. |
| `summary` | Yes | Excerpt shown on `/blog/`, meta tags, and RSS. |
| `slug` | No | Defaults to the filename without `.md`. |
| `updated` | No | Optional ISO `YYYY-MM-DD` (must be on or after `date`). |
| `author` | No | Defaults to `Sapphire contributors`. |
| `authorUrl` | No | Optional `http(s)` author link. |
| `tags` | No | Defaults to `[]`. Allowed values listed below. |
| `draft` | No | Defaults to `false`. `true` hides the post from builds. |

Allowed tags (sentence case): `Releases`, `Language design`, `Compiler`,
`Game dev`, `Tooling`.

## Authoring notes

* Keep lines at or under 80 characters (except links) and use sentence case for
  headings.
* If you include a leading `# Title` so the raw file reads cleanly on GitHub,
  the website strips that single leading H1 because `/blog/<slug>/` renders
  the structured post header from frontmatter.
* Relative links to docs (`../ownership.md`, `../SPEC.md#optionals`) and
  sibling posts (`./other-post.md`) work both on GitHub and on the website.
* Complete `sapphire` fenced code blocks are parsed and type-checked by
  `sapphire/code_gen/web_snippets_test.py`. Tag intentionally incomplete syntax
  excerpts with `sapphire fragment` or `sapphire no-check`.
* Verify posts before committing with `npm test && npm run build` in `web/` and
  `pipenv run python -m unittest sapphire/code_gen/web_snippets_test.py`.
