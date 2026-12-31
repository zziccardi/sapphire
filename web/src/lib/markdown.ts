import fs from 'node:fs';
import path from 'node:path';
import { Marked, Renderer } from 'marked';
import { COMPARISON_PAGES } from '../data/comparisons';
import { DOC_PAGES } from '../data/docs';
import { highlightCode, LANG_ALIASES, REGISTERED_LANGS } from './highlight';
import { escapeHtml as escapeHtmlAttr, isUnsafeUri, withBase } from './url';

export interface TocHeading {
  depth: number;
  text: string;
  slug: string;
}

export interface RenderedMarkdown {
  html: string;
  headings: TocHeading[];
  title: string;
}

export interface MarkdownRenderOptions {
  /** Strip a single leading ATX `# Heading` when the page renders its own header. */
  stripLeadingH1?: boolean;
  /** Additional filename -> route mappings (e.g. sibling blog posts). */
  linkMap?: Record<string, string>;
}

/**
 * Derived filename -> site route map built directly from `DOC_PAGES` and
 * `COMPARISON_PAGES` so adding a doc or comparison page updates markdown link
 * rewriting automatically.
 */
export const DOC_LINK_MAP: Record<string, string> = Object.fromEntries([
  ...DOC_PAGES.map((page) => [page.file, `/docs/${page.slug}/`] as const),
  ...COMPARISON_PAGES.map((page) => [page.file, `/compare/${page.slug}/`] as const),
]);

const SUPPORTED_LANGS = new Set<string>([...REGISTERED_LANGS, ...Object.keys(LANG_ALIASES)]);

export function stripHtmlTags(input: string): string {
  let result = '';
  let tagDepth = 0;
  for (let i = 0; i < input.length; i++) {
    const ch = input[i];
    if (ch === '<') {
      tagDepth++;
    } else if (ch === '>') {
      if (tagDepth > 0) {
        tagDepth--;
      }
    } else if (tagDepth === 0) {
      result += ch;
    }
  }
  return result;
}

interface InlineToken {
  type?: string;
  text?: string;
  raw?: string;
  tokens?: InlineToken[];
}

function extractPlainTextFromTokens(tokens: InlineToken[]): string {
  // Keep codespan contents (e.g. `Ref<T>`, `Coroutine<T>`) verbatim while
  // stripping raw HTML tags across non-code text segments.
  let out = '';
  let textBuf = '';
  const flushText = () => {
    if (textBuf) {
      out += stripHtmlTags(textBuf);
      textBuf = '';
    }
  };
  const walk = (items: InlineToken[]) => {
    for (const token of items) {
      if (token.type === 'html') {
        continue;
      }
      if (token.type === 'codespan' && typeof token.text === 'string') {
        flushText();
        out += token.text;
      } else if (token.tokens && token.tokens.length > 0) {
        walk(token.tokens);
      } else if (typeof token.text === 'string') {
        textBuf += token.text;
      }
    }
  };
  walk(tokens);
  flushText();
  return out;
}

function slugifyPlain(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9_\s-]/g, '')
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-');
}

export function slugify(text: string): string {
  return slugifyPlain(stripHtmlTags(text));
}

export function rewriteMarkdownHref(href: string, extraLinkMap?: Record<string, string>): string {
  if (!href) {
    return '';
  }
  if (isUnsafeUri(href)) {
    return '#';
  }
  const PLAYGROUND_SITE_PREFIXES = [
    'https://sapphire-lang.org/playground/',
    'https://zziccardi.github.io/sapphire/playground/',
  ];
  for (const prefix of PLAYGROUND_SITE_PREFIXES) {
    if (href.startsWith(prefix)) {
      const suffix = href.slice(prefix.length);
      return withBase(`/playground/${suffix}`);
    }
  }
  if (
    href.startsWith('http://') ||
    href.startsWith('https://') ||
    href.startsWith('mailto:') ||
    href.startsWith('#')
  ) {
    return href;
  }
  const hashIdx = href.indexOf('#');
  const rawPath = hashIdx >= 0 ? href.slice(0, hashIdx) : href;
  const hash = hashIdx >= 0 ? href.slice(hashIdx + 1) : '';
  const baseName = path.basename(rawPath);
  const leavesDir = rawPath.startsWith('../');
  // Sibling links (e.g. `./other-post.md` in `docs/blog/`) check `extraLinkMap`
  // before `DOC_LINK_MAP`, while parent links (`../ownership.md`) resolve docs first.
  const mapped = leavesDir
    ? (DOC_LINK_MAP[baseName] ?? extraLinkMap?.[baseName])
    : (extraLinkMap?.[baseName] ?? DOC_LINK_MAP[baseName]);
  if (mapped) {
    return withBase(hash ? `${mapped}#${hash}` : mapped);
  }
  if (rawPath.endsWith('.sp') || rawPath.endsWith('.py') || rawPath.startsWith('../')) {
    const repoRel = rawPath.replace(/^(?:\.\.\/)+/, '').replace(/^\.\//, '');
    const suffix = hash ? `#${hash}` : '';
    return `https://github.com/zziccardi/sapphire/blob/main/${repoRel}${suffix}`;
  }
  return href;
}

function normalizeLang(lang?: string): string {
  const clean = (lang ?? 'text').trim().toLowerCase().split(/\s+/)[0];
  if (clean === 'sp') return 'sapphire';
  if (clean === 'py') return 'python';
  if (clean === 'sh' || clean === 'shell') return 'bash';
  if (clean === 'rs') return 'rust';
  if (clean === 'c++') return 'cpp';
  if (clean === 'txt') return 'text';
  return SUPPORTED_LANGS.has(clean) ? clean : 'text';
}

export async function renderMarkdownString(
  source: string,
  options: MarkdownRenderOptions = {},
): Promise<RenderedMarkdown> {
  const headings: TocHeading[] = [];
  const usedSlugs = new Map<string, number>();
  let title = '';
  let markdownSource = source;

  if (options.stripLeadingH1) {
    const leadingH1 = /^\s*#\s+(.+?)\s*(?:\r?\n|$)/.exec(markdownSource);
    if (leadingH1) {
      title = stripHtmlTags(leadingH1[1]).trim();
      markdownSource = markdownSource.slice(leadingH1[0].length);
    }
  }

  const codeBlocks: Array<{ token: string; code: string; lang: string }> = [];

  const marked = new Marked();
  marked.use({
    renderer: {
      heading({ tokens, depth }) {
        const text = this.parser.parseInline(tokens);
        const plainText = extractPlainTextFromTokens(tokens as InlineToken[]).trim();
        if (depth === 1 && !title) {
          title = plainText;
        }
        let slug = slugifyPlain(plainText) || 'section';
        const count = usedSlugs.get(slug) ?? 0;
        usedSlugs.set(slug, count + 1);
        if (count > 0) {
          slug = `${slug}-${count}`;
        }
        if (depth === 2 || depth === 3) {
          headings.push({ depth, text: plainText, slug });
        }
        return `<h${depth} id="${escapeHtmlAttr(slug)}">${text}</h${depth}>\n`;
      },
      code({ text, lang }) {
        const cleanLang = (lang ?? '').trim().toLowerCase();
        if (cleanLang === 'mermaid') {
          const escaped = text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
          return `<pre class="mermaid">${escaped}</pre>\n`;
        }
        const token = `<!--SAPPHIRE_CODE_BLOCK_${codeBlocks.length}-->`;
        codeBlocks.push({ token, code: text, lang: normalizeLang(lang) });
        return `${token}\n`;
      },
      link({ href, title: linkTitle, tokens }) {
        const text = this.parser.parseInline(tokens);
        const rewritten = rewriteMarkdownHref(href ?? '', options.linkMap);
        const safeHref = escapeHtmlAttr(rewritten);
        const titleAttr = linkTitle ? ` title="${escapeHtmlAttr(linkTitle)}"` : '';
        const external = rewritten.startsWith('http://') || rewritten.startsWith('https://');
        const relAttr = external ? ' target="_blank" rel="noopener noreferrer"' : '';
        return `<a href="${safeHref}"${titleAttr}${relAttr}>${text}</a>`;
      },
      table(token) {
        return `<div class="sapphire-table-wrap">\n${Renderer.prototype.table.call(this, token)}</div>\n`;
      },
    },
  });

  let html = await marked.parse(markdownSource);

  for (const block of codeBlocks) {
    const highlighted = await highlightCode(block.code, block.lang);
    html = html.replace(block.token, () => highlighted);
  }

  return { html, headings, title };
}

export async function renderDocFile(relativeDocPath: string): Promise<RenderedMarkdown> {
  const docsDir = fs.existsSync(path.resolve(process.cwd(), '../docs'))
    ? path.resolve(process.cwd(), '../docs')
    : path.resolve(process.cwd(), 'docs');
  const fullPath = path.resolve(docsDir, relativeDocPath);
  const content = fs.readFileSync(fullPath, 'utf-8');
  return renderMarkdownString(content);
}
