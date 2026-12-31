import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { renderDocFile, stripHtmlTags } from '../lib/markdown';
import { COMPARISON_PAGES } from './comparisons';
import { DOC_PAGES, docFileExists, splitInlineCode, stripInlineCode } from './docs';

const ALL_SITE_DOCS: Array<{ route: string; file: string }> = [
  ...DOC_PAGES.map((d) => ({ route: `/docs/${d.slug}/`, file: d.file })),
  ...COMPARISON_PAGES.map((c) => ({ route: `/compare/${c.slug}/`, file: c.file })),
];

const REGISTERED_FENCE_LANGS = new Set([
  '',
  'sapphire',
  'sp',
  'python',
  'py',
  'lua',
  'bash',
  'sh',
  'shell',
  'rust',
  'rs',
  'cpp',
  'c++',
  'csharp',
  'cs',
  'c#',
  'c',
  'go',
  'swift',
  'typescript',
  'ts',
  'json',
  'text',
  'txt',
  'mermaid',
]);

function githubHeadingSlug(rawHeading: string): string {
  // Preserve inline code span text verbatim (e.g. `Coroutine<T>`) while
  // stripping raw HTML tags outside backticks, matching GitHub's slugger
  // (which converts each space to '-' without collapsing consecutive hyphens).
  const plain = rawHeading
    .split(/(`[^`]*`)/)
    .map((segment) =>
      segment.startsWith('`') && segment.endsWith('`')
        ? segment.slice(1, -1)
        : stripHtmlTags(segment),
    )
    .join('');
  return plain
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9_\s-]/g, '')
    .replace(/ /g, '-');
}

function extractGithubHeadingIds(rawMarkdown: string): Set<string> {
  const ids = new Set<string>();
  const counts = new Map<string, number>();
  let inCodeFence = false;
  for (const line of rawMarkdown.split(/\r?\n/)) {
    if (line.startsWith('```')) {
      inCodeFence = !inCodeFence;
      continue;
    }
    if (inCodeFence) {
      continue;
    }
    const match = /^#{1,6}\s+(.+?)\s*$/.exec(line);
    const headingText = match?.[1];
    if (!headingText) {
      continue;
    }
    const base = githubHeadingSlug(headingText);
    const seen = counts.get(base) ?? 0;
    counts.set(base, seen + 1);
    ids.add(seen === 0 ? base : `${base}-${seen}`);
  }
  return ids;
}

describe('documentation registry', () => {
  it('all doc files exist in docs/', () => {
    for (const doc of DOC_PAGES) {
      expect(docFileExists(doc.file), `${doc.file} should exist in docs/`).toBe(true);
    }
  });

  it('uses unique slugs', () => {
    const slugs = DOC_PAGES.map((d) => d.slug);
    expect(new Set(slugs).size).toBe(slugs.length);
  });

  it('places testing framework under Language reference', () => {
    const testingDoc = DOC_PAGES.find((d) => d.slug === 'testing');
    expect(testingDoc?.group).toBe('Language reference');
  });

  it('parses and strips inline code spans in doc summaries', () => {
    expect(splitInlineCode('Use `Ref<T>` and `SharedRef<T>`.')).toEqual([
      { text: 'Use ', code: false },
      { text: 'Ref<T>', code: true },
      { text: ' and ', code: false },
      { text: 'SharedRef<T>', code: true },
      { text: '.', code: false },
    ]);
    expect(stripInlineCode('Use `Ref<T>` and `SharedRef<T>`.')).toBe(
      'Use Ref<T> and SharedRef<T>.',
    );
  });

  it('renders all site docs with valid internal anchors, rewritten repo links, and supported fences', async () => {
    const docsDir = fs.existsSync(path.resolve(process.cwd(), '../docs'))
      ? path.resolve(process.cwd(), '../docs')
      : path.resolve(process.cwd(), 'docs');

    const renderedByRoute = new Map<
      string,
      { html: string; ids: Set<string>; githubIds: Set<string>; file: string }
    >();

    for (const entry of ALL_SITE_DOCS) {
      const raw = fs.readFileSync(path.resolve(docsDir, entry.file), 'utf-8');
      for (const match of raw.matchAll(/^```([a-zA-Z0-9_+.-]*)/gm)) {
        const lang = (match[1] ?? '').trim().toLowerCase();
        expect(
          REGISTERED_FENCE_LANGS.has(lang),
          `Unsupported fenced language "${lang}" in docs/${entry.file}`,
        ).toBe(true);
      }

      const rendered = await renderDocFile(entry.file);
      const ids = new Set<string>();
      for (const idMatch of rendered.html.matchAll(/<h[1-6]\s+id="([^"]+)"/g)) {
        ids.add(idMatch[1]);
      }
      const githubIds = extractGithubHeadingIds(raw);
      renderedByRoute.set(entry.route, {
        html: rendered.html,
        ids,
        githubIds,
        file: entry.file,
      });
    }

    const brokenAnchors: string[] = [];
    const brokenGithubAnchors: string[] = [];
    const unrewrittenLinks: string[] = [];

    for (const [route, { html, ids, githubIds, file }] of renderedByRoute.entries()) {
      for (const hrefMatch of html.matchAll(/<a\s+[^>]*href="([^"]+)"/g)) {
        const href = hrefMatch[1];
        if (
          href.startsWith('http://') ||
          href.startsWith('https://') ||
          href.startsWith('mailto:')
        ) {
          continue;
        }
        if (/\.py($|#)|\.sp($|#)|\.md($|#)|^\.\.\//.test(href)) {
          unrewrittenLinks.push(`${file}: ${href}`);
        }
        if (href.startsWith('#')) {
          const anchor = href.slice(1);
          if (anchor && !ids.has(anchor)) {
            brokenAnchors.push(`${file} -> ${href}`);
          }
          if (anchor && !githubIds.has(anchor)) {
            brokenGithubAnchors.push(`${file} -> ${href}`);
          }
          continue;
        }
        const hashIdx = href.indexOf('#');
        const routeAndQuery = hashIdx >= 0 ? href.slice(0, hashIdx) : href;
        const queryIdx = routeAndQuery.indexOf('?');
        const targetRoute = queryIdx >= 0 ? routeAndQuery.slice(0, queryIdx) : routeAndQuery;
        const normalizedStatic =
          targetRoute.length > 1 && targetRoute.endsWith('/')
            ? targetRoute.slice(0, -1)
            : targetRoute;
        const anchor = hashIdx >= 0 ? href.slice(hashIdx + 1) : '';
        const isKnownStaticRoute =
          normalizedStatic === '/' ||
          normalizedStatic === '/docs' ||
          normalizedStatic === '/examples' ||
          normalizedStatic === '/compare' ||
          normalizedStatic === '/blog' ||
          normalizedStatic === '/playground';
        if (targetRoute.startsWith('/')) {
          if (!targetRoute.endsWith('/')) {
            brokenAnchors.push(`${file} (${route}) -> missing trailing slash in ${href}`);
          }
        }
        if (targetRoute.startsWith('/') && !isKnownStaticRoute) {
          const { getPublishedBlogPosts } = await import('./blog');
          const blogRoutes = new Set(getPublishedBlogPosts().map((p) => `/blog/${p.slug}/`));
          const target = renderedByRoute.get(targetRoute);
          if (!target && !blogRoutes.has(targetRoute)) {
            brokenAnchors.push(`${file} (${route}) -> unknown route ${href}`);
          } else if (target && anchor) {
            if (!target.ids.has(anchor)) {
              brokenAnchors.push(`${file} (${route}) -> ${href}`);
            }
            if (!target.githubIds.has(anchor)) {
              brokenGithubAnchors.push(`${file} (${route}) -> ${href}`);
            }
          }
        } else if (normalizedStatic === '/playground' && queryIdx >= 0) {
          const params = new URLSearchParams(routeAndQuery.slice(queryIdx + 1));
          const sampleSlug = params.get('sample');
          if (sampleSlug) {
            const { SAMPLE_EXAMPLES } = await import('./examples');
            const validSlugs = new Set(SAMPLE_EXAMPLES.map((s) => s.slug));
            if (!validSlugs.has(sampleSlug)) {
              brokenAnchors.push(`${file} (${route}) -> unknown playground sample ${href}`);
            }
          }
        }
      }
    }

    expect(unrewrittenLinks).toEqual([]);
    expect(brokenAnchors).toEqual([]);
    expect(
      brokenGithubAnchors,
      'anchors must match both Astro and GitHub heading slugs (avoid & or extra punctuation in linked headings)',
    ).toEqual([]);

    const rawLatex: string[] = [];
    for (const { html, file } of renderedByRoute.values()) {
      if (/\$O\([^)]+\)\$/.test(html)) {
        rawLatex.push(file);
      }
    }
    expect(rawLatex).toEqual([]);
  }, 30000);

  it('maps every public docs/*.md file in DOC_LINK_MAP without silent omissions', async () => {
    const fs = await import('node:fs');
    const path = await import('node:path');
    const { DOC_LINK_MAP } = await import('../lib/markdown');

    const docsDir = fs.existsSync(path.resolve(process.cwd(), '../docs'))
      ? path.resolve(process.cwd(), '../docs')
      : path.resolve(process.cwd(), 'docs');
    const internalExcluded = new Set(['AGENTS.md', 'README.md']);
    const unmapped = fs
      .readdirSync(docsDir)
      .filter((name) => name.endsWith('.md') && !internalExcluded.has(name))
      .filter((name) => !(name in DOC_LINK_MAP));
    expect(unmapped).toEqual([]);
  });
});
