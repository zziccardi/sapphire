import { escapeHtml, sanitizeUrl } from './url';

export interface SearchResultItem {
  url?: string;
  meta?: { title?: string };
  excerpt?: string;
}

export interface PagefindLike {
  init?: () => Promise<void> | void;
  search: (query: string) => Promise<{
    results: Array<{ data: () => Promise<SearchResultItem> }>;
  }>;
}

export interface SearchBoxElements<TNode = Node | null> {
  input: {
    value: string;
    setAttribute: (name: string, value: string) => void;
    contains?: (node: TNode) => boolean;
  } | null;
  resultsBox: {
    innerHTML: string;
    classList: {
      add: (cls: string) => void;
      remove: (cls: string) => void;
    };
    contains?: (node: TNode) => boolean;
  } | null;
  statusRegion: { textContent: string | null } | null;
}

/**
 * Safely sanitizes a Pagefind search excerpt so that all raw HTML is escaped
 * while preserving Pagefind's exact `<mark>` / `</mark>` highlight tags.
 */
export function sanitizeExcerpt(raw: unknown): string {
  const escaped = escapeHtml(raw);
  return escaped.replace(/&lt;mark&gt;/g, '<mark>').replace(/&lt;\/mark&gt;/g, '</mark>');
}

export function renderSearchResultsHtml(items: SearchResultItem[]): string {
  if (items.length === 0) {
    return '<p class="p-3 text-xs text-[var(--text-muted)]">No matching documentation found.</p>';
  }
  return items
    .map((item) => {
      const safeUrl = escapeHtml(sanitizeUrl(item.url));
      const safeTitle = escapeHtml(item.meta?.title || 'Documentation');
      const safeExcerpt = sanitizeExcerpt(item.excerpt || '');
      return `
            <a href="${safeUrl}" class="block rounded-lg p-2.5 hover:bg-[var(--bg-secondary)]">
              <div class="text-sm font-semibold text-[var(--text-primary)]">${safeTitle}</div>
              <div class="mt-0.5 line-clamp-2 text-xs text-[var(--text-secondary)]">${safeExcerpt}</div>
            </a>`;
    })
    .join('');
}

export function createSearchController<TNode = Node | null>(
  elements: SearchBoxElements<TNode>,
  loadPagefind: () => Promise<PagefindLike | null>,
) {
  let pagefindPromise: Promise<PagefindLike | null> | null = null;
  let latestSearchId = 0;

  function closeResults() {
    elements.resultsBox?.classList.add('hidden');
    elements.input?.setAttribute('aria-expanded', 'false');
  }

  async function ensurePagefind(): Promise<PagefindLike | null> {
    if (!pagefindPromise) {
      pagefindPromise = (async () => {
        const pf = await loadPagefind();
        if (pf && pf.init) {
          await pf.init();
        }
        return pf;
      })().catch(() => {
        pagefindPromise = null;
        return null;
      });
    }
    return pagefindPromise;
  }

  async function handleInput(): Promise<void> {
    const searchId = ++latestSearchId;
    const query = (elements.input?.value ?? '').trim();
    if (!query) {
      closeResults();
      if (elements.statusRegion) elements.statusRegion.textContent = '';
      return;
    }

    const pf = await ensurePagefind();
    if (searchId !== latestSearchId || !pf || !elements.resultsBox) return;

    const search = await pf.search(query);
    if (searchId !== latestSearchId) return;

    const top = await Promise.all(search.results.slice(0, 6).map((r) => r.data()));
    if (searchId !== latestSearchId) return;

    elements.resultsBox.innerHTML = renderSearchResultsHtml(top);
    if (elements.statusRegion) {
      elements.statusRegion.textContent =
        top.length === 0
          ? 'No matching documentation found.'
          : `${top.length} documentation ${top.length === 1 ? 'result' : 'results'} found.`;
    }
    elements.resultsBox.classList.remove('hidden');
    elements.input?.setAttribute('aria-expanded', 'true');
  }

  function handleKeydown(key: string) {
    if (key === 'Escape') {
      closeResults();
    }
  }

  function handleDocumentClick(target: TNode) {
    const inInput = elements.input?.contains ? elements.input.contains(target) : false;
    const inResults = elements.resultsBox?.contains ? elements.resultsBox.contains(target) : false;
    if (!inInput && !inResults) {
      closeResults();
    }
  }

  return {
    closeResults,
    ensurePagefind,
    handleInput,
    handleKeydown,
    handleDocumentClick,
  };
}
