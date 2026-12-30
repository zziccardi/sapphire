import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  BLOG_TAGS,
  type BlogFrontmatter,
  type BlogTag,
  parseBlogFrontmatter,
} from '../lib/frontmatter';
import {
  type RenderedMarkdown,
  renderMarkdownString,
  stripHtmlTags,
} from '../lib/markdown';

export { BLOG_TAGS, type BlogFrontmatter, type BlogTag };

const __dirname = path.dirname(fileURLToPath(import.meta.url));
export const DEFAULT_BLOG_DIR = path.resolve(__dirname, '../../../docs/blog');

const EXCLUDED_FILES = new Set(['readme.md', 'agents.md']);
const WORDS_PER_MINUTE = 220;

export interface BlogPostMeta extends BlogFrontmatter {
  file: string;
  readingMinutes: number;
}

export interface BlogPost extends BlogPostMeta {
  body: string;
}

/**
 * Estimates reading time in whole minutes from raw Markdown prose and code.
 */
export function estimateReadingMinutes(markdownBody: string): number {
  const withoutFences = markdownBody.replace(/```[^\n]*\n/g, ' ').replace(/```/g, ' ');
  const plain = stripHtmlTags(withoutFences)
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/[#*_~>`|]/g, ' ');
  const words = plain.trim().split(/\s+/).filter(Boolean).length;
  return Math.max(1, Math.ceil(words / WORDS_PER_MINUTE));
}

/**
 * Formats an ISO YYYY-MM-DD date in UTC so static builds render identically
 * across time zones.
 */
export function formatBlogDate(isoDate: string): string {
  const [year, month, day] = isoDate.split('-').map(Number);
  const dt = new Date(Date.UTC(year, month - 1, day));
  return new Intl.DateTimeFormat('en-US', {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    timeZone: 'UTC',
  }).format(dt);
}

/**
 * Loads all blog posts (including drafts) from `docs/blog/*.md`, sorted
 * newest-first by `date` with deterministic slug tie-breaking.
 */
export function loadBlogPosts(blogDir: string = DEFAULT_BLOG_DIR): BlogPost[] {
  if (!fs.existsSync(blogDir)) {
    return [];
  }

  const files = fs
    .readdirSync(blogDir)
    .filter((name) => name.endsWith('.md') && !EXCLUDED_FILES.has(name.toLowerCase()))
    .sort();

  const posts: BlogPost[] = [];
  const seenSlugs = new Map<string, string>();

  for (const file of files) {
    const fullPath = path.join(blogDir, file);
    const raw = fs.readFileSync(fullPath, 'utf-8');
    const defaultSlug = file.slice(0, -'.md'.length);
    const { data, body } = parseBlogFrontmatter(raw, defaultSlug, `docs/blog/${file}`);

    const existingFile = seenSlugs.get(data.slug);
    if (existingFile) {
      throw new Error(
        `Duplicate blog slug "${data.slug}" in docs/blog/${file} (already used by docs/blog/${existingFile})`,
      );
    }
    seenSlugs.set(data.slug, file);

    posts.push({
      ...data,
      file,
      readingMinutes: estimateReadingMinutes(body),
      body,
    });
  }

  posts.sort((a, b) => {
    const dateCmp = b.date.localeCompare(a.date);
    if (dateCmp !== 0) {
      return dateCmp;
    }
    return a.slug.localeCompare(b.slug);
  });

  return posts;
}

export function getPublishedBlogPosts(blogDir: string = DEFAULT_BLOG_DIR): BlogPost[] {
  return loadBlogPosts(blogDir).filter((post) => !post.draft);
}

export function getBlogPostBySlug(
  slug: string,
  blogDir: string = DEFAULT_BLOG_DIR,
): BlogPost | undefined {
  return getPublishedBlogPosts(blogDir).find((post) => post.slug === slug);
}

export function buildBlogLinkMap(posts: BlogPostMeta[]): Record<string, string> {
  const linkMap: Record<string, string> = {};
  for (const post of posts) {
    linkMap[post.file] = `/blog/${post.slug}/`;
  }
  return linkMap;
}

export async function renderBlogPost(
  post: BlogPost,
  allPublishedPosts: BlogPostMeta[],
): Promise<RenderedMarkdown> {
  return renderMarkdownString(post.body, {
    stripLeadingH1: true,
    linkMap: buildBlogLinkMap(allPublishedPosts),
  });
}
