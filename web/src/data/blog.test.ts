import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { stripHtmlTags } from '../lib/markdown';
import {
  DEFAULT_BLOG_DIR,
  estimateReadingMinutes,
  formatBlogDate,
  getBlogPostBySlug,
  getPublishedBlogPosts,
  loadBlogPosts,
  renderBlogPost,
} from './blog';
import { COMPARISON_PAGES } from './comparisons';
import { DOC_PAGES } from './docs';
import { SAMPLE_EXAMPLES } from './examples';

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

async function withTempBlogDir(
  files: Record<string, string>,
  fn: (dir: string) => void | Promise<void>,
): Promise<void> {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'sapphire-blog-test-'));
  try {
    for (const [name, content] of Object.entries(files)) {
      fs.writeFileSync(path.join(dir, name), content, 'utf-8');
    }
    await fn(dir);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

function githubHeadingSlug(rawHeading: string): string {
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

describe('blog data layer', () => {
  it('returns an empty list when the blog directory does not exist', () => {
    const missing = path.join(os.tmpdir(), 'sapphire-nonexistent-blog-dir');
    expect(loadBlogPosts(missing)).toEqual([]);
    expect(getPublishedBlogPosts(missing)).toEqual([]);
  });

  it('formats ISO dates deterministically in UTC and estimates reading time', () => {
    expect(formatBlogDate('2026-12-30')).toBe('December 30, 2026');
    expect(formatBlogDate('2026-01-01')).toBe('January 1, 2026');
    expect(estimateReadingMinutes('Short post.')).toBe(1);
    expect(estimateReadingMinutes('word '.repeat(500))).toBe(3);
  });

  it('loads, sorts newest-first, excludes README/drafts, and resolves sibling & doc links', async () => {
    await withTempBlogDir(
      {
        'README.md': '# Authoring guide (ignored)\n',
        'older-post.md': [
          '---',
          'title: Older post',
          'date: 2026-11-01',
          'summary: First post.',
          'tags: [Language design]',
          '---',
          '',
          '# Older post',
          '',
          '## Deep dive',
          '',
          'See [Ownership](../ownership.md) and [Newer](./newer-post.md#highlights).',
        ].join('\n'),
        'newer-post.md': [
          '---',
          'title: Newer post',
          'date: 2026-12-30',
          'summary: Second post.',
          'tags: [Releases, Tooling]',
          '---',
          '',
          '## Highlights',
          '',
          '```sapphire',
          'let x: int = 42;',
          '```',
        ].join('\n'),
        'wip-draft.md': [
          '---',
          'title: Draft post',
          'date: 2026-12-31',
          'summary: Not ready yet.',
          'draft: true',
          '---',
          '',
          'Draft body.',
        ].join('\n'),
      },
      async (dir) => {
        const all = loadBlogPosts(dir);
        expect(all.map((p) => p.slug)).toEqual(['wip-draft', 'newer-post', 'older-post']);

        const published = getPublishedBlogPosts(dir);
        expect(published.map((p) => p.slug)).toEqual(['newer-post', 'older-post']);
        expect(getBlogPostBySlug('wip-draft', dir)).toBeUndefined();
        expect(getBlogPostBySlug('older-post', dir)?.title).toBe('Older post');

        const renderedOlder = await renderBlogPost(published[1], published);
        expect(renderedOlder.html).not.toContain('<h1');
        expect(renderedOlder.html).toContain('href="/docs/ownership/"');
        expect(renderedOlder.html).toContain('href="/blog/newer-post/#highlights"');
        expect(renderedOlder.headings).toEqual([
          { depth: 2, text: 'Deep dive', slug: 'deep-dive' },
        ]);
      },
    );
  });

  it('throws loudly on duplicate slugs across files', async () => {
    await withTempBlogDir(
      {
        'a.md': '---\ntitle: A\nslug: shared\ndate: 2026-12-01\nsummary: A\n---\nBody',
        'b.md': '---\ntitle: B\nslug: shared\ndate: 2026-12-02\nsummary: B\n---\nBody',
      },
      (dir) => {
        expect(() => loadBlogPosts(dir)).toThrow(/Duplicate blog slug "shared"/);
      },
    );
  });

  it('validates all repository posts in docs/blog/ for fences, anchors, links, and raw LaTeX', async () => {
    const published = getPublishedBlogPosts(DEFAULT_BLOG_DIR);
    const knownDocRoutes = new Set([
      '/',
      '/docs/',
      '/examples/',
      '/compare/',
      '/blog/',
      '/playground/',
      ...DOC_PAGES.map((d) => `/docs/${d.slug}/`),
      ...COMPARISON_PAGES.map((c) => `/compare/${c.slug}/`),
      ...published.map((p) => `/blog/${p.slug}/`),
    ]);
    const validSampleSlugs = new Set(SAMPLE_EXAMPLES.map((s) => s.slug));

    const renderedPosts = new Map<
      string,
      { html: string; ids: Set<string>; githubIds: Set<string>; file: string }
    >();

    for (const post of published) {
      for (const match of post.body.matchAll(/^```([a-zA-Z0-9_+.-]*)/gm)) {
        const lang = (match[1] ?? '').trim().toLowerCase();
        expect(
          REGISTERED_FENCE_LANGS.has(lang),
          `Unsupported fenced language "${lang}" in docs/blog/${post.file}`,
        ).toBe(true);
      }

      const rendered = await renderBlogPost(post, published);
      const ids = new Set<string>();
      for (const idMatch of rendered.html.matchAll(/<h[1-6]\s+id="([^"]+)"/g)) {
        ids.add(idMatch[1]);
      }
      renderedPosts.set(`/blog/${post.slug}/`, {
        html: rendered.html,
        ids,
        githubIds: extractGithubHeadingIds(post.body),
        file: post.file,
      });
    }

    for (const [route, { html, ids, githubIds, file }] of renderedPosts.entries()) {
      expect(/\$O\([^)]+\)\$/.test(html), `Raw LaTeX in docs/blog/${file}`).toBe(false);

      for (const hrefMatch of html.matchAll(/<a\s+[^>]*href="([^"]+)"/g)) {
        const href = hrefMatch[1];
        if (
          href.startsWith('http://') ||
          href.startsWith('https://') ||
          href.startsWith('mailto:')
        ) {
          continue;
        }
        expect(
          /\.py($|#)|\.sp($|#)|\.md($|#)|^\.\.\//.test(href),
          `Unrewritten relative link "${href}" in docs/blog/${file}`,
        ).toBe(false);

        if (href.startsWith('#')) {
          const anchor = href.slice(1);
          if (anchor) {
            expect(ids.has(anchor), `Broken anchor ${href} in docs/blog/${file}`).toBe(true);
            expect(
              githubIds.has(anchor),
              `GitHub anchor mismatch ${href} in docs/blog/${file}`,
            ).toBe(true);
          }
          continue;
        }

        const hashIdx = href.indexOf('#');
        const routeAndQuery = hashIdx >= 0 ? href.slice(0, hashIdx) : href;
        const queryIdx = routeAndQuery.indexOf('?');
        const targetRoute = queryIdx >= 0 ? routeAndQuery.slice(0, queryIdx) : routeAndQuery;
        const anchor = hashIdx >= 0 ? href.slice(hashIdx + 1) : '';

        if (targetRoute.startsWith('/')) {
          expect(
            targetRoute.endsWith('/'),
            `Missing trailing slash in "${href}" (docs/blog/${file})`,
          ).toBe(true);
          expect(
            knownDocRoutes.has(targetRoute),
            `Unknown internal route "${href}" in docs/blog/${file} (${route})`,
          ).toBe(true);
          const targetBlog = renderedPosts.get(targetRoute);
          if (targetBlog && anchor) {
            expect(
              targetBlog.ids.has(anchor),
              `Broken cross-post anchor "${href}" in docs/blog/${file}`,
            ).toBe(true);
          }
          if (targetRoute === '/playground/' && queryIdx >= 0) {
            const sampleSlug = new URLSearchParams(
              routeAndQuery.slice(queryIdx + 1),
            ).get('sample');
            if (sampleSlug) {
              expect(
                validSampleSlugs.has(sampleSlug),
                `Unknown playground sample "${sampleSlug}" in docs/blog/${file}`,
              ).toBe(true);
            }
          }
        }
      }
    }
  });
});
