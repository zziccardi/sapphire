export interface ClassListLike {
  toggle(token: string, force?: boolean): boolean;
}

export interface TagButtonLike {
  getAttribute(name: string): string | null;
  setAttribute(name: string, value: string): void;
  className: string;
}

export interface PostCardLike {
  getAttribute(name: string): string | null;
  classList: ClassListLike;
}

export interface StatusElementLike {
  textContent: string | null;
}

export interface EmptyStateElementLike {
  classList: ClassListLike;
}

export interface BlogFilterElements {
  buttons: TagButtonLike[];
  cards: PostCardLike[];
  emptyState: EmptyStateElementLike | null;
  statusRegion: StatusElementLike | null;
}

export interface BlogFilterOptions {
  activeClass: string;
  inactiveClass: string;
  onTagChange?: (tag: string) => void;
}

export interface BlogFilterController {
  selectTag(tag: string, options?: { syncUrl?: boolean }): number;
  applyQueryString(search: string): number;
  getSelectedTag(): string;
}

/**
 * Parses a pipe-delimited `data-blog-tags` attribute into individual tag names.
 */
export function parseCardTags(raw: string | null): string[] {
  if (!raw) {
    return [];
  }
  return raw
    .split('|')
    .map((part) => part.trim())
    .filter(Boolean);
}

/**
 * Builds the updated query string for a selected tag (`All` clears `?tag=`).
 */
export function buildTagQuerySearch(currentSearch: string, tag: string): string {
  const params = new URLSearchParams(currentSearch);
  if (!tag || tag === 'All') {
    params.delete('tag');
  } else {
    params.set('tag', tag);
  }
  const serialized = params.toString();
  return serialized ? `?${serialized}` : '';
}

/**
 * Stateful tag-filter controller for `/blog/`. Modeled over minimal structural
 * DOM interfaces so Vitest tests run without adding `jsdom`.
 */
export function createBlogFilterController(
  elements: BlogFilterElements,
  options: BlogFilterOptions,
): BlogFilterController {
  const validTags = new Set<string>(['All']);
  for (const btn of elements.buttons) {
    const tag = btn.getAttribute('data-blog-tag-btn');
    if (tag) {
      validTags.add(tag);
    }
  }

  let selectedTag = 'All';

  const selectTag = (rawTag: string, callOptions?: { syncUrl?: boolean }): number => {
    const target = validTags.has(rawTag) ? rawTag : 'All';
    selectedTag = target;

    for (const btn of elements.buttons) {
      const btnTag = btn.getAttribute('data-blog-tag-btn');
      const active = btnTag === target;
      btn.setAttribute('aria-pressed', String(active));
      btn.className = active ? options.activeClass : options.inactiveClass;
    }

    let visibleCount = 0;
    for (const card of elements.cards) {
      const tags = parseCardTags(card.getAttribute('data-blog-tags'));
      const visible = target === 'All' || tags.includes(target);
      card.classList.toggle('hidden', !visible);
      if (visible) {
        visibleCount++;
      }
    }

    elements.emptyState?.classList.toggle('hidden', visibleCount > 0);

    if (elements.statusRegion) {
      const noun = visibleCount === 1 ? 'post' : 'posts';
      elements.statusRegion.textContent =
        target === 'All'
          ? `Showing all ${visibleCount} ${noun}.`
          : `Showing ${visibleCount} ${noun} tagged ${target}.`;
    }

    if (callOptions?.syncUrl !== false) {
      options.onTagChange?.(target);
    }

    return visibleCount;
  };

  const applyQueryString = (search: string): number => {
    const params = new URLSearchParams(search);
    const requested = params.get('tag') ?? 'All';
    return selectTag(requested, { syncUrl: false });
  };

  return {
    selectTag,
    applyQueryString,
    getSelectedTag: () => selectedTag,
  };
}
