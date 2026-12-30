import { isUnsafeUri } from './url';

export const BLOG_TAGS = [
  'Releases',
  'Language design',
  'Compiler',
  'Game dev',
  'Tooling',
] as const;

export type BlogTag = (typeof BLOG_TAGS)[number];

export const DEFAULT_BLOG_AUTHOR = 'Sapphire contributors';

const ALLOWED_TAGS = new Set<string>(BLOG_TAGS);
const ALLOWED_KEYS = new Set([
  'title',
  'slug',
  'date',
  'updated',
  'summary',
  'author',
  'authorUrl',
  'tags',
  'draft',
]);
const SLUG_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

export interface BlogFrontmatter {
  title: string;
  slug: string;
  date: string;
  updated?: string;
  summary: string;
  author: string;
  authorUrl?: string;
  tags: BlogTag[];
  draft: boolean;
}

export interface ParsedBlogFrontmatter {
  data: BlogFrontmatter;
  body: string;
}

function unquoteScalar(raw: string, sourceLabel: string, key: string): string {
  const trimmed = raw.trim();
  if (trimmed.length >= 2 && trimmed.startsWith('"') && trimmed.endsWith('"')) {
    try {
      return JSON.parse(trimmed) as string;
    } catch {
      throw new Error(`${sourceLabel}: invalid double-quoted string for "${key}"`);
    }
  }
  if (trimmed.length >= 2 && trimmed.startsWith("'") && trimmed.endsWith("'")) {
    return trimmed.slice(1, -1).replace(/''/g, "'");
  }
  return trimmed;
}

function parseInlineArray(raw: string, sourceLabel: string, key: string): string[] {
  const inner = raw.slice(1, -1).trim();
  if (!inner) {
    return [];
  }
  const items: string[] = [];
  let current = '';
  let quote: '"' | "'" | null = null;
  let escaped = false;

  for (let i = 0; i < inner.length; i++) {
    const ch = inner[i];
    if (quote) {
      current += ch;
      if (escaped) {
        escaped = false;
      } else if (quote === '"' && ch === '\\') {
        escaped = true;
      } else if (ch === quote) {
        quote = null;
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      current += ch;
    } else if (ch === ',') {
      const value = unquoteScalar(current, sourceLabel, key);
      if (!value) {
        throw new Error(`${sourceLabel}: empty list entry in "${key}"`);
      }
      items.push(value);
      current = '';
    } else {
      current += ch;
    }
  }

  if (quote) {
    throw new Error(`${sourceLabel}: unterminated quoted string in "${key}"`);
  }
  const trailing = unquoteScalar(current, sourceLabel, key);
  if (!trailing) {
    throw new Error(`${sourceLabel}: empty trailing entry in "${key}"`);
  }
  items.push(trailing);
  return items;
}

export function isValidIsoDate(value: string): boolean {
  const match = ISO_DATE_RE.exec(value);
  if (!match) {
    return false;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const dt = new Date(Date.UTC(year, month - 1, day));
  return (
    dt.getUTCFullYear() === year &&
    dt.getUTCMonth() === month - 1 &&
    dt.getUTCDate() === day
  );
}

/**
 * Parses and strictly validates flat YAML frontmatter for a blog Markdown file.
 * Fails loudly at build/test time on missing required fields, unknown keys,
 * invalid calendar dates, unsafe URLs, or unrecognized tags.
 */
export function parseBlogFrontmatter(
  rawSource: string,
  defaultSlug: string,
  sourceLabel: string = defaultSlug,
): ParsedBlogFrontmatter {
  const normalized = rawSource.replace(/^\uFEFF/, '');
  const openMatch = /^---[ \t]*\r?\n/.exec(normalized);
  if (!openMatch) {
    throw new Error(`${sourceLabel}: missing opening "---" YAML frontmatter delimiter`);
  }

  const rest = normalized.slice(openMatch[0].length);
  const closeMatch = /\r?\n---[ \t]*(?:\r?\n|$)/.exec(rest);
  if (!closeMatch) {
    throw new Error(`${sourceLabel}: missing closing "---" YAML frontmatter delimiter`);
  }

  const headerBlock = rest.slice(0, closeMatch.index);
  const body = rest.slice(closeMatch.index + closeMatch[0].length);

  const rawValues = new Map<string, string | string[]>();
  const lines = headerBlock.split(/\r?\n/);

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim() || line.trimStart().startsWith('#')) {
      continue;
    }

    const kvMatch = /^([A-Za-z][A-Za-z0-9_]*):[ \t]*(.*)$/.exec(line);
    if (!kvMatch) {
      throw new Error(`${sourceLabel}: malformed frontmatter line: "${line}"`);
    }

    const key = kvMatch[1];
    const rawVal = kvMatch[2].trim();
    if (!ALLOWED_KEYS.has(key)) {
      throw new Error(`${sourceLabel}: unknown frontmatter key "${key}"`);
    }
    if (rawValues.has(key)) {
      throw new Error(`${sourceLabel}: duplicate frontmatter key "${key}"`);
    }

    if (rawVal === '') {
      // Collect an indented YAML block list (`- item`).
      const items: string[] = [];
      while (i + 1 < lines.length) {
        const nextLine = lines[i + 1];
        if (!nextLine.trim() || nextLine.trimStart().startsWith('#')) {
          i++;
          continue;
        }
        const itemMatch = /^[ \t]+-[ \t]+(.+?)[ \t]*$/.exec(nextLine);
        if (!itemMatch) {
          break;
        }
        items.push(unquoteScalar(itemMatch[1], sourceLabel, key));
        i++;
      }
      rawValues.set(key, items);
      continue;
    }

    if (rawVal.startsWith('[') && rawVal.endsWith(']')) {
      rawValues.set(key, parseInlineArray(rawVal, sourceLabel, key));
      continue;
    }

    rawValues.set(key, unquoteScalar(rawVal, sourceLabel, key));
  }

  const getString = (key: string): string | undefined => {
    const value = rawValues.get(key);
    if (value === undefined) return undefined;
    if (Array.isArray(value)) {
      throw new Error(`${sourceLabel}: "${key}" must be a scalar string, not a list`);
    }
    return value.trim();
  };

  const title = getString('title');
  if (!title) {
    throw new Error(`${sourceLabel}: frontmatter requires a non-empty "title"`);
  }

  const summary = getString('summary');
  if (!summary) {
    throw new Error(`${sourceLabel}: frontmatter requires a non-empty "summary"`);
  }

  const date = getString('date');
  if (!date || !isValidIsoDate(date)) {
    throw new Error(
      `${sourceLabel}: frontmatter requires a valid ISO "date" (YYYY-MM-DD), got "${date ?? ''}"`,
    );
  }

  const updated = getString('updated');
  if (updated !== undefined) {
    if (!isValidIsoDate(updated)) {
      throw new Error(
        `${sourceLabel}: frontmatter "updated" must be a valid ISO date (YYYY-MM-DD), got "${updated}"`,
      );
    }
    if (updated < date) {
      throw new Error(
        `${sourceLabel}: frontmatter "updated" (${updated}) cannot precede "date" (${date})`,
      );
    }
  }

  const slug = getString('slug') || defaultSlug;
  if (!SLUG_RE.test(slug)) {
    throw new Error(
      `${sourceLabel}: invalid slug "${slug}" (use lowercase letters, digits, and hyphens)`,
    );
  }

  const rawAuthor = getString('author');
  if (rawValues.has('author') && !rawAuthor) {
    throw new Error(`${sourceLabel}: frontmatter "author" cannot be empty`);
  }
  const author = rawAuthor || DEFAULT_BLOG_AUTHOR;

  const authorUrl = getString('authorUrl');
  if (authorUrl !== undefined) {
    if (
      !authorUrl ||
      isUnsafeUri(authorUrl) ||
      !(authorUrl.startsWith('https://') || authorUrl.startsWith('http://'))
    ) {
      throw new Error(
        `${sourceLabel}: frontmatter "authorUrl" must be an http(s) URL, got "${authorUrl}"`,
      );
    }
  }

  const rawDraft = getString('draft');
  let draft = false;
  if (rawDraft !== undefined) {
    if (rawDraft === 'true') {
      draft = true;
    } else if (rawDraft === 'false') {
      draft = false;
    } else {
      throw new Error(
        `${sourceLabel}: frontmatter "draft" must be true or false, got "${rawDraft}"`,
      );
    }
  }

  const rawTags = rawValues.get('tags');
  const tags: BlogTag[] = [];
  if (rawTags !== undefined) {
    if (!Array.isArray(rawTags)) {
      throw new Error(`${sourceLabel}: frontmatter "tags" must be a YAML list`);
    }
    const seen = new Set<string>();
    for (const tag of rawTags) {
      if (!ALLOWED_TAGS.has(tag)) {
        throw new Error(
          `${sourceLabel}: unknown tag "${tag}" (allowed: ${BLOG_TAGS.join(', ')})`,
        );
      }
      if (seen.has(tag)) {
        throw new Error(`${sourceLabel}: duplicate tag "${tag}"`);
      }
      seen.add(tag);
      tags.push(tag as BlogTag);
    }
  }

  return {
    data: {
      title,
      slug,
      date,
      ...(updated ? { updated } : {}),
      summary,
      author,
      ...(authorUrl ? { authorUrl } : {}),
      tags,
      draft,
    },
    body,
  };
}
