import { describe, expect, it } from 'vitest';
import {
  createSearchController,
  renderSearchResultsHtml,
  sanitizeExcerpt,
  type PagefindLike,
  type SearchBoxElements,
  type SearchResultItem,
} from './search_controller';

function makeSearchElements() {
  const classes = new Set<string>(['hidden']);
  const attrs = new Map<string, string>();
  const els: SearchBoxElements<string> = {
    input: {
      value: '',
      setAttribute: (k, v) => attrs.set(k, v),
      contains: (node) => node === 'input',
    },
    resultsBox: {
      innerHTML: '',
      classList: {
        add: (c) => classes.add(c),
        remove: (c) => classes.delete(c),
      },
      contains: (node) => node === 'results',
    },
    statusRegion: { textContent: '' },
  };
  return { els, classes, attrs };
}

describe('search_controller', () => {
  it('sanitizes XSS payloads in excerpts while preserving Pagefind <mark> tags', () => {
    const safe = sanitizeExcerpt(
      'Scoped <mark>Arena</mark> <script>alert(1)</script><img src=x onerror=alert(2)>',
    );
    expect(safe).toContain('<mark>Arena</mark>');
    expect(safe).not.toContain('<script>');
    expect(safe).not.toContain('<img');
    expect(safe).toContain('&lt;script&gt;alert(1)&lt;/script&gt;');
  });

  it('escapes titles and neutralizes dangerous URLs in rendered results', () => {
    const html = renderSearchResultsHtml([
      {
        url: 'javascript:alert(1)',
        meta: { title: '<b>Arena</b>' },
        excerpt: 'Match <mark>Arena</mark> <svg onload=alert(1)>',
      },
    ]);
    expect(html).toContain('href="#"');
    expect(html).toContain('&lt;b&gt;Arena&lt;/b&gt;');
    expect(html).toContain('<mark>Arena</mark>');
    expect(html).not.toContain('<svg');
  });

  it('drops stale async search results using monotonic request IDs', async () => {
    const { els, classes, attrs } = makeSearchElements();
    let resolveFirst!: (items: SearchResultItem[]) => void;
    let resolveSecond!: (items: SearchResultItem[]) => void;

    const pf: PagefindLike = {
      search: (q) =>
        new Promise((resolve) => {
          const resolver = (items: SearchResultItem[]) =>
            resolve({ results: items.map((item) => ({ data: async () => item })) });
          if (q === 'first') resolveFirst = resolver;
          else resolveSecond = resolver;
        }),
    };

    const ctrl = createSearchController(els, async () => pf);

    els.input!.value = 'first';
    const p1 = ctrl.handleInput();
    await new Promise((resolve) => setTimeout(resolve, 0));

    els.input!.value = 'second';
    const p2 = ctrl.handleInput();
    await new Promise((resolve) => setTimeout(resolve, 0));

    resolveSecond([{ url: '/docs/spec', meta: { title: 'Spec' }, excerpt: 'Second' }]);
    await p2;
    expect(els.resultsBox!.innerHTML).toContain('Spec');
    expect(els.statusRegion!.textContent).toBe('1 documentation result found.');

    // Late first response must NOT overwrite newer second response
    resolveFirst([{ url: '/docs/old', meta: { title: 'Stale' }, excerpt: 'First' }]);
    await p1;
    expect(els.resultsBox!.innerHTML).toContain('Spec');
    expect(els.resultsBox!.innerHTML).not.toContain('Stale');
    expect(classes.has('hidden')).toBe(false);
    expect(attrs.get('aria-expanded')).toBe('true');

    // Escape and outside click dismiss results
    ctrl.handleKeydown('Escape');
    expect(classes.has('hidden')).toBe(true);
    expect(attrs.get('aria-expanded')).toBe('false');

    classes.delete('hidden');
    ctrl.handleDocumentClick('outside');
    expect(classes.has('hidden')).toBe(true);
  });

  it('retries Pagefind initialization after transient load failure and handles empty results', async () => {
    const { els, classes } = makeSearchElements();
    let attempts = 0;
    const ctrl = createSearchController(els, async () => {
      attempts += 1;
      if (attempts === 1) throw new Error('network error');
      return {
        search: async () => ({ results: [] }),
      };
    });

    els.input!.value = 'missing';
    await ctrl.handleInput();
    expect(attempts).toBe(1);
    expect(classes.has('hidden')).toBe(true);

    await ctrl.handleInput();
    expect(attempts).toBe(2);
    expect(els.resultsBox!.innerHTML).toContain('No matching documentation found.');
    expect(els.statusRegion!.textContent).toBe('No matching documentation found.');

    // Clearing input closes results and resets status
    els.input!.value = '   ';
    await ctrl.handleInput();
    expect(classes.has('hidden')).toBe(true);
    expect(els.statusRegion!.textContent).toBe('');
  });
});
