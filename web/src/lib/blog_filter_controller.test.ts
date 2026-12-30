import { describe, expect, it } from 'vitest';
import {
  buildTagQuerySearch,
  createBlogFilterController,
  parseCardTags,
  type EmptyStateElementLike,
  type PostCardLike,
  type StatusElementLike,
  type TagButtonLike,
} from './blog_filter_controller';

function makeClassList() {
  const classes = new Set<string>();
  return {
    classes,
    toggle(token: string, force?: boolean): boolean {
      if (force === undefined) {
        if (classes.has(token)) {
          classes.delete(token);
          return false;
        }
        classes.add(token);
        return true;
      }
      if (force) {
        classes.add(token);
        return true;
      }
      classes.delete(token);
      return false;
    },
  };
}

function makeButton(tag: string): TagButtonLike & { attrs: Record<string, string> } {
  const attrs: Record<string, string> = {
    'data-blog-tag-btn': tag,
    'aria-pressed': tag === 'All' ? 'true' : 'false',
  };
  return {
    attrs,
    className: tag === 'All' ? 'active' : 'inactive',
    getAttribute(name: string) {
      return attrs[name] ?? null;
    },
    setAttribute(name: string, value: string) {
      attrs[name] = value;
    },
  };
}

function makeCard(tags: string[]): PostCardLike & { hidden: () => boolean } {
  const classList = makeClassList();
  const rawTags = tags.join('|');
  return {
    getAttribute(name: string) {
      return name === 'data-blog-tags' ? rawTags : null;
    },
    classList,
    hidden: () => classList.classes.has('hidden'),
  };
}

describe('blog filter controller', () => {
  it('parses pipe-delimited card tags and builds tag query strings', () => {
    expect(parseCardTags(null)).toEqual([]);
    expect(parseCardTags('Releases|Language design')).toEqual([
      'Releases',
      'Language design',
    ]);
    expect(buildTagQuerySearch('', 'Releases')).toBe('?tag=Releases');
    expect(buildTagQuerySearch('?tag=Releases&ref=home', 'All')).toBe('?ref=home');
    expect(buildTagQuerySearch('?tag=Releases', 'All')).toBe('');
  });

  it('filters cards, updates aria-pressed, announces results, and syncs URL', () => {
    const buttons = [makeButton('All'), makeButton('Releases'), makeButton('Compiler')];
    const cards = [
      makeCard(['Releases', 'Tooling']),
      makeCard(['Compiler']),
      makeCard(['Releases', 'Compiler']),
    ];
    const emptyClassList = makeClassList();
    const emptyState: EmptyStateElementLike = { classList: emptyClassList };
    const statusRegion: StatusElementLike = { textContent: '' };
    const synced: string[] = [];

    const controller = createBlogFilterController(
      { buttons, cards, emptyState, statusRegion },
      {
        activeClass: 'active',
        inactiveClass: 'inactive',
        onTagChange: (tag) => synced.push(tag),
      },
    );

    const releaseCount = controller.selectTag('Releases');
    expect(releaseCount).toBe(2);
    expect(controller.getSelectedTag()).toBe('Releases');
    expect(cards.map((c) => c.hidden())).toEqual([false, true, false]);
    expect(buttons.map((b) => b.attrs['aria-pressed'])).toEqual([
      'false',
      'true',
      'false',
    ]);
    expect(buttons.map((b) => b.className)).toEqual(['inactive', 'active', 'inactive']);
    expect(emptyClassList.classes.has('hidden')).toBe(true);
    expect(statusRegion.textContent).toBe('Showing 2 posts tagged Releases.');
    expect(synced).toEqual(['Releases']);

    const allCount = controller.selectTag('All');
    expect(allCount).toBe(3);
    expect(cards.map((c) => c.hidden())).toEqual([false, false, false]);
    expect(statusRegion.textContent).toBe('Showing all 3 posts.');
    expect(synced).toEqual(['Releases', 'All']);
  });

  it('applies ?tag= query strings without firing onTagChange and falls back on unknown tags', () => {
    const buttons = [makeButton('All'), makeButton('Language design')];
    const cards = [makeCard(['Language design']), makeCard(['Tooling'])];
    const emptyClassList = makeClassList();
    const statusRegion: StatusElementLike = { textContent: '' };
    const synced: string[] = [];

    const controller = createBlogFilterController(
      { buttons, cards, emptyState: { classList: emptyClassList }, statusRegion },
      {
        activeClass: 'active',
        inactiveClass: 'inactive',
        onTagChange: (tag) => synced.push(tag),
      },
    );

    expect(controller.applyQueryString('?tag=Language+design')).toBe(1);
    expect(controller.getSelectedTag()).toBe('Language design');
    expect(cards.map((c) => c.hidden())).toEqual([false, true]);
    expect(statusRegion.textContent).toBe('Showing 1 post tagged Language design.');
    expect(synced).toEqual([]);

    expect(controller.applyQueryString('?tag=Nonexistent')).toBe(2);
    expect(controller.getSelectedTag()).toBe('All');
    expect(cards.map((c) => c.hidden())).toEqual([false, false]);
  });

  it('reveals the empty state when a valid tag matches zero cards', () => {
    const buttons = [makeButton('All'), makeButton('Game dev')];
    const cards = [makeCard(['Releases'])];
    const emptyClassList = makeClassList();
    const statusRegion: StatusElementLike = { textContent: '' };

    const controller = createBlogFilterController(
      { buttons, cards, emptyState: { classList: emptyClassList }, statusRegion },
      { activeClass: 'active', inactiveClass: 'inactive' },
    );

    expect(controller.selectTag('Game dev')).toBe(0);
    expect(emptyClassList.classes.has('hidden')).toBe(false);
    expect(statusRegion.textContent).toBe('Showing 0 posts tagged Game dev.');
  });
});
