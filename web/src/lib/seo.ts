import type { BlogPostMeta } from '../data/blog';
import type { ComparisonPageMeta } from '../data/comparisons';
import { type DocPageMeta, stripInlineCode } from '../data/docs';
import { DEFAULT_BLOG_AUTHOR } from './frontmatter';
import { withBase } from './url';

export interface BreadcrumbItem {
  name: string;
  path: string;
}

export type JsonLdNode = Record<string, unknown>;

const DEFAULT_SITE_URL = 'https://sapphire-lang.org/';
const GITHUB_REPO_URL = 'https://github.com/zziccardi/sapphire';

/**
 * Serializes a JSON-LD object safely for inline <script type="application/ld+json">
 * embedding by escaping '<' as '\u003c' so '</script>' cannot break out of the tag.
 */
export function serializeJsonLd(data: JsonLdNode | JsonLdNode[]): string {
  return JSON.stringify(data).replace(/</g, '\\u003c');
}

function resolveSiteUrl(site?: URL | string): string {
  if (!site) return DEFAULT_SITE_URL;
  return typeof site === 'string' ? site : site.href;
}

function absoluteRouteUrl(routePath: string, site?: URL | string): string {
  return new URL(withBase(routePath), resolveSiteUrl(site)).href;
}

export function buildBreadcrumbSchema(
  items: BreadcrumbItem[],
  site?: URL | string,
): JsonLdNode {
  return {
    '@type': 'BreadcrumbList',
    itemListElement: items.map((item, idx) => ({
      '@type': 'ListItem',
      position: idx + 1,
      name: item.name,
      item: absoluteRouteUrl(item.path, site),
    })),
  };
}

export function buildCompareIndexSchema(
  comparisons: ComparisonPageMeta[],
  description: string,
  site?: URL | string,
): JsonLdNode {
  const pageUrl = absoluteRouteUrl('/compare/', site);
  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'CollectionPage',
        name: 'How Sapphire compares',
        description,
        url: pageUrl,
        mainEntity: {
          '@type': 'ItemList',
          numberOfItems: comparisons.length,
          itemListElement: comparisons.map((comp, idx) => ({
            '@type': 'ListItem',
            position: idx + 1,
            name: comp.label,
            description: comp.description,
            url: absoluteRouteUrl(`/compare/${comp.slug}/`, site),
          })),
        },
      },
      buildBreadcrumbSchema(
        [
          { name: 'Home', path: '/' },
          { name: 'Comparisons', path: '/compare/' },
        ],
        site,
      ),
    ],
  };
}

export function buildComparisonArticleSchema(
  comparison: ComparisonPageMeta,
  site?: URL | string,
): JsonLdNode {
  const pageUrl = absoluteRouteUrl(`/compare/${comparison.slug}/`, site);
  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'TechArticle',
        headline: comparison.seoTitle,
        name: comparison.label,
        description: comparison.description,
        url: pageUrl,
        mainEntityOfPage: pageUrl,
        isPartOf: {
          '@type': 'CollectionPage',
          name: 'Language comparisons',
          url: absoluteRouteUrl('/compare/', site),
        },
        about: [
          {
            '@type': 'ComputerLanguage',
            name: 'Sapphire',
            url: absoluteRouteUrl('/', site),
          },
          {
            '@type': 'ComputerLanguage',
            name: comparison.language,
          },
        ],
      },
      buildBreadcrumbSchema(
        [
          { name: 'Home', path: '/' },
          { name: 'Comparisons', path: '/compare/' },
          { name: comparison.label, path: `/compare/${comparison.slug}/` },
        ],
        site,
      ),
    ],
  };
}

export function buildDocArticleSchema(
  doc: DocPageMeta,
  site?: URL | string,
): JsonLdNode {
  const pageUrl = absoluteRouteUrl(`/docs/${doc.slug}/`, site);
  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'TechArticle',
        headline: doc.title,
        description: stripInlineCode(doc.summary),
        url: pageUrl,
        mainEntityOfPage: pageUrl,
      },
      buildBreadcrumbSchema(
        [
          { name: 'Home', path: '/' },
          { name: 'Documentation', path: '/docs/' },
          { name: doc.title, path: `/docs/${doc.slug}/` },
        ],
        site,
      ),
    ],
  };
}

export function buildBlogIndexSchema(
  posts: BlogPostMeta[],
  description: string,
  site?: URL | string,
): JsonLdNode {
  const pageUrl = absoluteRouteUrl('/blog/', site);
  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'Blog',
        name: 'Sapphire blog',
        description,
        url: pageUrl,
        mainEntity: {
          '@type': 'ItemList',
          numberOfItems: posts.length,
          itemListElement: posts.map((post, idx) => ({
            '@type': 'ListItem',
            position: idx + 1,
            name: post.title,
            description: stripInlineCode(post.summary),
            url: absoluteRouteUrl(`/blog/${post.slug}/`, site),
          })),
        },
      },
      buildBreadcrumbSchema(
        [
          { name: 'Home', path: '/' },
          { name: 'Blog', path: '/blog/' },
        ],
        site,
      ),
    ],
  };
}

export function buildBlogPostSchema(
  post: BlogPostMeta,
  site?: URL | string,
): JsonLdNode {
  const pageUrl = absoluteRouteUrl(`/blog/${post.slug}/`, site);
  const authorNode: JsonLdNode = {
    '@type': post.author === DEFAULT_BLOG_AUTHOR ? 'Organization' : 'Person',
    name: post.author,
    ...(post.authorUrl ? { url: post.authorUrl } : {}),
  };

  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'BlogPosting',
        headline: post.title,
        description: stripInlineCode(post.summary),
        datePublished: post.date,
        ...(post.updated ? { dateModified: post.updated } : {}),
        author: authorNode,
        ...(post.tags.length > 0 ? { keywords: post.tags } : {}),
        url: pageUrl,
        mainEntityOfPage: pageUrl,
        isPartOf: {
          '@type': 'Blog',
          name: 'Sapphire blog',
          url: absoluteRouteUrl('/blog/', site),
        },
      },
      buildBreadcrumbSchema(
        [
          { name: 'Home', path: '/' },
          { name: 'Blog', path: '/blog/' },
          { name: post.title, path: `/blog/${post.slug}/` },
        ],
        site,
      ),
    ],
  };
}

export function buildWebsiteSchema(
  description: string,
  site?: URL | string,
): JsonLdNode {
  const homeUrl = absoluteRouteUrl('/', site);
  return {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'WebSite',
        name: 'Sapphire',
        alternateName: 'Sapphire programming language',
        url: homeUrl,
        description,
      },
      {
        '@type': 'SoftwareApplication',
        name: 'Sapphire programming language',
        applicationCategory: 'DeveloperApplication',
        operatingSystem: 'Linux, macOS, Windows',
        url: homeUrl,
        description,
        license: 'https://www.apache.org/licenses/LICENSE-2.0',
        sameAs: [GITHUB_REPO_URL],
      },
    ],
  };
}
