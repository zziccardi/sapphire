import { describe, expect, it } from 'vitest';
import {
  DEFAULT_BLOG_AUTHOR,
  isValidIsoDate,
  parseBlogFrontmatter,
} from './frontmatter';

describe('blog frontmatter parser', () => {
  it('parses minimal required frontmatter with sensible defaults', () => {
    const raw = [
      '---',
      'title: Introducing Sapphire',
      'date: 2026-12-30',
      'summary: A first look at `Sapphire` and its design.',
      '---',
      '',
      'Hello world.',
    ].join('\n');

    const parsed = parseBlogFrontmatter(raw, 'introducing-sapphire');
    expect(parsed.data).toEqual({
      title: 'Introducing Sapphire',
      slug: 'introducing-sapphire',
      date: '2026-12-30',
      summary: 'A first look at `Sapphire` and its design.',
      author: DEFAULT_BLOG_AUTHOR,
      tags: [],
      draft: false,
    });
    expect(parsed.body).toBe('\nHello world.');
  });

  it('parses all optional fields, quoted strings, and block/inline tag arrays', () => {
    const rawInline = [
      '\uFEFF---',
      '# Leading comment',
      'title: "Sapphire 0.2.1: borrow checking & Love2D"',
      "slug: 'sapphire-0-2-1'",
      'date: 2026-12-29',
      'updated: 2026-12-30',
      'summary: "Ownership ergonomics and `lib.love2d` bindings."',
      "author: Zach's Team",
      'authorUrl: https://github.com/zziccardi',
      'tags: [Releases, "Language design", \'Tooling\']',
      'draft: true',
      '---',
      'Body text',
    ].join('\r\n');

    const parsedInline = parseBlogFrontmatter(rawInline, 'fallback');
    expect(parsedInline.data).toEqual({
      title: 'Sapphire 0.2.1: borrow checking & Love2D',
      slug: 'sapphire-0-2-1',
      date: '2026-12-29',
      updated: '2026-12-30',
      summary: 'Ownership ergonomics and `lib.love2d` bindings.',
      author: "Zach's Team",
      authorUrl: 'https://github.com/zziccardi',
      tags: ['Releases', 'Language design', 'Tooling'],
      draft: true,
    });
    expect(parsedInline.body).toBe('Body text');

    const rawBlock = [
      '---',
      'title: Compiler notes',
      'date: 2026-12-30',
      'summary: Notes on MIR lowering.',
      'tags:',
      '  - Compiler',
      '  - Game dev',
      'draft: false',
      '---',
      'Content',
    ].join('\n');

    const parsedBlock = parseBlogFrontmatter(rawBlock, 'compiler-notes');
    expect(parsedBlock.data.tags).toEqual(['Compiler', 'Game dev']);
    expect(parsedBlock.data.draft).toBe(false);
  });

  it('validates calendar dates strictly', () => {
    expect(isValidIsoDate('2026-12-30')).toBe(true);
    expect(isValidIsoDate('2024-02-29')).toBe(true);
    expect(isValidIsoDate('2026-02-29')).toBe(false);
    expect(isValidIsoDate('2026-13-01')).toBe(false);
    expect(isValidIsoDate('2026-1-5')).toBe(false);
  });

  it('rejects missing delimiters, required fields, unknown keys, and invalid values', () => {
    expect(() => parseBlogFrontmatter('# No frontmatter', 'test')).toThrow(
      /missing opening "---"/,
    );
    expect(() => parseBlogFrontmatter('---\ntitle: Unclosed\n', 'test')).toThrow(
      /missing closing "---"/,
    );
    expect(() =>
      parseBlogFrontmatter('---\ndate: 2026-12-30\nsummary: Hi\n---\n', 'test'),
    ).toThrow(/requires a non-empty "title"/);
    expect(() =>
      parseBlogFrontmatter('---\ntitle: Hi\ndate: 2026-12-30\n---\n', 'test'),
    ).toThrow(/requires a non-empty "summary"/);
    expect(() =>
      parseBlogFrontmatter('---\ntitle: Hi\ndate: 2026-02-30\nsummary: x\n---\n', 'test'),
    ).toThrow(/valid ISO "date"/);
    expect(() =>
      parseBlogFrontmatter(
        '---\ntitle: Hi\ndate: 2026-12-30\nupdated: 2026-12-20\nsummary: x\n---\n',
        'test',
      ),
    ).toThrow(/cannot precede "date"/);
    expect(() =>
      parseBlogFrontmatter(
        '---\ntitle: Hi\ndate: 2026-12-30\nsummary: x\nunknownKey: 1\n---\n',
        'test',
      ),
    ).toThrow(/unknown frontmatter key/);
    expect(() =>
      parseBlogFrontmatter(
        '---\ntitle: Hi\ndate: 2026-12-30\nsummary: x\nauthorUrl: javascript:alert(1)\n---\n',
        'test',
      ),
    ).toThrow(/authorUrl/);
    expect(() =>
      parseBlogFrontmatter(
        '---\ntitle: Hi\ndate: 2026-12-30\nsummary: x\ntags: [Unknown]\n---\n',
        'test',
      ),
    ).toThrow(/unknown tag/);
    expect(() =>
      parseBlogFrontmatter(
        '---\ntitle: Hi\ndate: 2026-12-30\nsummary: x\ntags: [Releases, Releases]\n---\n',
        'test',
      ),
    ).toThrow(/duplicate tag/);
    expect(() =>
      parseBlogFrontmatter(
        '---\ntitle: Hi\ndate: 2026-12-30\nsummary: x\nslug: Bad_Slug!\n---\n',
        'test',
      ),
    ).toThrow(/invalid slug/);
    expect(() =>
      parseBlogFrontmatter(
        '---\ntitle: Hi\ndate: 2026-12-30\nsummary: x\ndraft: maybe\n---\n',
        'test',
      ),
    ).toThrow(/"draft" must be true or false/);
  });
});
