import { describe, expect, it } from 'vitest';
import type { BlogPostMeta } from '../data/blog';
import { buildBlogRssXml, escapeXml, isoDateToRfc2822 } from './rss';

const SITE = new URL('https://sapphire-lang.org/');

describe('blog RSS 2.0 builder', () => {
  it('escapes XML entities and formats ISO dates as RFC 2822 UTC', () => {
    expect(escapeXml(`A & B <tag attr="1">'ok'</tag>`)).toBe(
      'A &amp; B &lt;tag attr=&quot;1&quot;&gt;&apos;ok&apos;&lt;/tag&gt;',
    );
    expect(isoDateToRfc2822('2026-12-30')).toBe('Wed, 30 Dec 2026 00:00:00 GMT');
  });

  it('emits a valid empty RSS channel when there are no published posts', () => {
    const xml = buildBlogRssXml([], { site: SITE });
    expect(xml).toContain('<?xml version="1.0" encoding="UTF-8"?>');
    expect(xml).toContain('<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">');
    expect(xml).toContain('<link>https://sapphire-lang.org/blog/</link>');
    expect(xml).toContain(
      '<atom:link href="https://sapphire-lang.org/blog/rss.xml" rel="self" type="application/rss+xml" />',
    );
    expect(xml).not.toContain('<item>');
    expect(xml).not.toContain('<lastBuildDate>');
  });

  it('emits escaped RSS items for published posts and excludes drafts', () => {
    const posts: BlogPostMeta[] = [
      {
        title: 'Sapphire 0.2.1 & `Ref<T>` ergonomics',
        slug: 'sapphire-0-2-1',
        file: 'sapphire-0-2-1.md',
        date: '2026-12-30',
        summary: 'Highlights for `Ref<T>` & Love2D "11.x" bindings.',
        author: 'Sapphire contributors',
        tags: ['Releases', 'Language design'],
        draft: false,
        readingMinutes: 4,
      },
      {
        title: 'Hidden draft',
        slug: 'hidden-draft',
        file: 'hidden-draft.md',
        date: '2026-12-31',
        summary: 'Should never appear.',
        author: 'Sapphire contributors',
        tags: ['Compiler'],
        draft: true,
        readingMinutes: 2,
      },
    ];

    const xml = buildBlogRssXml(posts, { site: SITE });
    expect(xml).toContain('<lastBuildDate>Wed, 30 Dec 2026 00:00:00 GMT</lastBuildDate>');
    expect(xml).toContain(
      '<title>Sapphire 0.2.1 &amp; `Ref&lt;T&gt;` ergonomics</title>',
    );
    expect(xml).toContain('<link>https://sapphire-lang.org/blog/sapphire-0-2-1/</link>');
    expect(xml).toContain(
      '<guid isPermaLink="true">https://sapphire-lang.org/blog/sapphire-0-2-1/</guid>',
    );
    expect(xml).toContain(
      '<description>Highlights for Ref&lt;T&gt; &amp; Love2D &quot;11.x&quot; bindings.</description>',
    );
    expect(xml).toContain('<category>Releases</category>');
    expect(xml).toContain('<category>Language design</category>');
    expect(xml).not.toContain('Hidden draft');
    expect(xml).not.toContain('hidden-draft');
  });
});
