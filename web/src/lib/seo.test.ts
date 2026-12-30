import { describe, expect, it } from 'vitest';
import type { BlogPostMeta } from '../data/blog';
import { COMPARISON_PAGES } from '../data/comparisons';
import { DOC_PAGES } from '../data/docs';
import {
  buildBlogIndexSchema,
  buildBlogPostSchema,
  buildCompareIndexSchema,
  buildComparisonArticleSchema,
  buildDocArticleSchema,
  buildWebsiteSchema,
  serializeJsonLd,
} from './seo';

const SITE = new URL('https://sapphire-lang.org/');

describe('SEO JSON-LD helpers', () => {
  it('escapes < as \\u003c in serializeJsonLd while keeping valid JSON', () => {
    const raw = serializeJsonLd({
      '@type': 'Thing',
      name: 'Ref<T> </script><script>alert(1)</script>',
    });
    expect(raw).not.toContain('<');
    expect(raw).toContain('\\u003c/script>');
    expect(JSON.parse(raw)).toEqual({
      '@type': 'Thing',
      name: 'Ref<T> </script><script>alert(1)</script>',
    });
  });

  it('builds CollectionPage, ItemList, and BreadcrumbList for /compare/', () => {
    const schema = buildCompareIndexSchema(
      COMPARISON_PAGES,
      'Compare Sapphire with other languages.',
      SITE,
    );
    expect(schema['@context']).toBe('https://schema.org');
    const graph = schema['@graph'] as Array<Record<string, unknown>>;
    expect(graph).toHaveLength(2);

    const collection = graph[0];
    expect(collection['@type']).toBe('CollectionPage');
    expect(collection.url).toBe('https://sapphire-lang.org/compare/');
    const itemList = collection.mainEntity as Record<string, unknown>;
    expect(itemList['@type']).toBe('ItemList');
    expect(itemList.numberOfItems).toBe(COMPARISON_PAGES.length);
    const items = itemList.itemListElement as Array<Record<string, unknown>>;
    expect(items[0]).toMatchObject({
      '@type': 'ListItem',
      position: 1,
      name: 'Sapphire vs. C++',
      url: 'https://sapphire-lang.org/compare/cpp/',
    });

    const breadcrumbs = graph[1];
    expect(breadcrumbs['@type']).toBe('BreadcrumbList');
    const crumbs = breadcrumbs.itemListElement as Array<Record<string, unknown>>;
    expect(crumbs).toHaveLength(2);
    expect(crumbs[1].item).toBe('https://sapphire-lang.org/compare/');
  });

  it('builds TechArticle and 3-level BreadcrumbList for /compare/[slug]/', () => {
    const rust = COMPARISON_PAGES.find((c) => c.slug === 'rust')!;
    const schema = buildComparisonArticleSchema(rust, SITE);
    const graph = schema['@graph'] as Array<Record<string, unknown>>;
    const article = graph[0];
    expect(article['@type']).toBe('TechArticle');
    expect(article.headline).toBe(rust.seoTitle);
    expect(article.description).toBe(rust.description);
    expect(article.url).toBe('https://sapphire-lang.org/compare/rust/');
    expect(article.about).toEqual([
      { '@type': 'ComputerLanguage', name: 'Sapphire', url: 'https://sapphire-lang.org/' },
      { '@type': 'ComputerLanguage', name: 'Rust' },
    ]);

    const breadcrumbs = graph[1];
    const crumbs = breadcrumbs.itemListElement as Array<Record<string, unknown>>;
    expect(crumbs.map((c) => c.item)).toEqual([
      'https://sapphire-lang.org/',
      'https://sapphire-lang.org/compare/',
      'https://sapphire-lang.org/compare/rust/',
    ]);
  });

  it('builds TechArticle with stripped inline code summary for /docs/[slug]/', () => {
    const builtins = DOC_PAGES.find((d) => d.slug === 'builtins')!;
    const schema = buildDocArticleSchema(builtins, SITE);
    const graph = schema['@graph'] as Array<Record<string, unknown>>;
    expect(graph[0]['@type']).toBe('TechArticle');
    expect(graph[0].url).toBe('https://sapphire-lang.org/docs/builtins/');
    expect(graph[0].description).not.toContain('`');
  });

  it('builds Blog, ItemList, and BreadcrumbList for /blog/ (empty and populated)', () => {
    const emptySchema = buildBlogIndexSchema([], 'Sapphire blog.', SITE);
    const emptyGraph = emptySchema['@graph'] as Array<Record<string, unknown>>;
    expect(emptyGraph[0]['@type']).toBe('Blog');
    expect((emptyGraph[0].mainEntity as Record<string, unknown>).numberOfItems).toBe(0);

    const post: BlogPostMeta = {
      title: 'Introducing Sapphire',
      slug: 'introducing-sapphire',
      file: 'introducing-sapphire.md',
      date: '2026-12-30',
      summary: 'A look at `Ref<T>` and arenas.',
      author: 'Sapphire contributors',
      tags: ['Releases'],
      draft: false,
      readingMinutes: 3,
    };
    const schema = buildBlogIndexSchema([post], 'Sapphire blog.', SITE);
    const graph = schema['@graph'] as Array<Record<string, unknown>>;
    const itemList = graph[0].mainEntity as Record<string, unknown>;
    expect(itemList.numberOfItems).toBe(1);
    const items = itemList.itemListElement as Array<Record<string, unknown>>;
    expect(items[0]).toMatchObject({
      '@type': 'ListItem',
      position: 1,
      name: 'Introducing Sapphire',
      description: 'A look at Ref<T> and arenas.',
      url: 'https://sapphire-lang.org/blog/introducing-sapphire/',
    });
  });

  it('builds BlogPosting and 3-level BreadcrumbList for /blog/[slug]/', () => {
    const post: BlogPostMeta = {
      title: 'Local borrow checking',
      slug: 'local-borrow-checking',
      file: 'local-borrow-checking.md',
      date: '2026-12-29',
      updated: '2026-12-30',
      summary: 'How `var` parameters stay safe without lifetime annotations.',
      author: 'Zach Ziccardi',
      authorUrl: 'https://github.com/zziccardi',
      tags: ['Language design', 'Compiler'],
      draft: false,
      readingMinutes: 6,
    };
    const schema = buildBlogPostSchema(post, SITE);
    const graph = schema['@graph'] as Array<Record<string, unknown>>;
    expect(graph[0]).toMatchObject({
      '@type': 'BlogPosting',
      headline: 'Local borrow checking',
      description: 'How var parameters stay safe without lifetime annotations.',
      datePublished: '2026-12-29',
      dateModified: '2026-12-30',
      author: {
        '@type': 'Person',
        name: 'Zach Ziccardi',
        url: 'https://github.com/zziccardi',
      },
      keywords: ['Language design', 'Compiler'],
      url: 'https://sapphire-lang.org/blog/local-borrow-checking/',
    });
    const crumbs = (graph[1].itemListElement as Array<Record<string, unknown>>).map(
      (c) => c.item,
    );
    expect(crumbs).toEqual([
      'https://sapphire-lang.org/',
      'https://sapphire-lang.org/blog/',
      'https://sapphire-lang.org/blog/local-borrow-checking/',
    ]);
  });

  it('builds WebSite and SoftwareApplication with GitHub sameAs on homepage', () => {
    const schema = buildWebsiteSchema('Sapphire description.', SITE);
    const graph = schema['@graph'] as Array<Record<string, unknown>>;
    expect(graph[0]['@type']).toBe('WebSite');
    expect(graph[0].url).toBe('https://sapphire-lang.org/');
    expect(graph[1]['@type']).toBe('SoftwareApplication');
    expect(graph[1].sameAs).toEqual(['https://github.com/zziccardi/sapphire']);
  });
});
