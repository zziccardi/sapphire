import type { BlogPostMeta } from '../data/blog';
import { stripInlineCode } from '../data/docs';
import { withBase } from './url';

const DEFAULT_SITE_URL = 'https://sapphire-lang.org/';
const DEFAULT_FEED_TITLE = 'Sapphire blog';
const DEFAULT_FEED_DESCRIPTION =
  'Release announcements, language design notes, and compiler updates for the Sapphire programming language.';

export interface BlogRssOptions {
  site?: URL | string;
  title?: string;
  description?: string;
}

export function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

export function isoDateToRfc2822(isoDate: string): string {
  const [year, month, day] = isoDate.split('-').map(Number);
  return new Date(Date.UTC(year, month - 1, day, 0, 0, 0)).toUTCString();
}

function resolveAbsoluteUrl(routePath: string, site?: URL | string): string {
  const baseUrl = site
    ? typeof site === 'string'
      ? site
      : site.href
    : DEFAULT_SITE_URL;
  return new URL(withBase(routePath), baseUrl).href;
}

/**
 * Generates a valid RSS 2.0 XML document for published Sapphire blog posts.
 * Filters out drafts as defense-in-depth and emits an empty `<channel>` when
 * no posts are published yet.
 */
export function buildBlogRssXml(
  posts: BlogPostMeta[],
  options: BlogRssOptions = {},
): string {
  const published = posts.filter((post) => !post.draft);
  const title = options.title ?? DEFAULT_FEED_TITLE;
  const description = options.description ?? DEFAULT_FEED_DESCRIPTION;
  const blogUrl = resolveAbsoluteUrl('/blog/', options.site);
  const feedUrl = resolveAbsoluteUrl('/blog/rss.xml', options.site);

  const lines: string[] = [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
    '  <channel>',
    `    <title>${escapeXml(title)}</title>`,
    `    <link>${escapeXml(blogUrl)}</link>`,
    `    <description>${escapeXml(description)}</description>`,
    '    <language>en-us</language>',
    `    <atom:link href="${escapeXml(feedUrl)}" rel="self" type="application/rss+xml" />`,
  ];

  if (published.length > 0) {
    lines.push(
      `    <lastBuildDate>${escapeXml(isoDateToRfc2822(published[0].date))}</lastBuildDate>`,
    );
  }

  for (const post of published) {
    const postUrl = resolveAbsoluteUrl(`/blog/${post.slug}/`, options.site);
    const plainSummary = stripInlineCode(post.summary);
    lines.push('    <item>');
    lines.push(`      <title>${escapeXml(post.title)}</title>`);
    lines.push(`      <link>${escapeXml(postUrl)}</link>`);
    lines.push(`      <guid isPermaLink="true">${escapeXml(postUrl)}</guid>`);
    lines.push(`      <pubDate>${escapeXml(isoDateToRfc2822(post.date))}</pubDate>`);
    lines.push(`      <description>${escapeXml(plainSummary)}</description>`);
    for (const tag of post.tags) {
      lines.push(`      <category>${escapeXml(tag)}</category>`);
    }
    lines.push('    </item>');
  }

  lines.push('  </channel>');
  lines.push('</rss>');
  return `${lines.join('\n')}\n`;
}
