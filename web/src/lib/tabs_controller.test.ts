import { describe, expect, it, vi } from 'vitest';
import {
  bindTabGroup,
  resolveTabKeyIndex,
  type TabButtonLike,
  type TabPanelLike,
} from './tabs_controller';

function makeMockButton(
  attrName: string,
  target: string,
): TabButtonLike & {
  attrs: Record<string, string>;
  focused: boolean;
  trigger: (type: string, event?: unknown) => void;
} {
  const attrs: Record<string, string> = { [attrName]: target };
  const listeners: Record<string, Array<(event: unknown) => void>> = {};
  const button = {
    attrs,
    className: '',
    focused: false,
    getAttribute(name: string) {
      return attrs[name] ?? null;
    },
    setAttribute(name: string, value: string) {
      attrs[name] = value;
    },
    focus() {
      button.focused = true;
    },
    addEventListener(type: string, fn: (event: unknown) => void) {
      listeners[type] = listeners[type] ?? [];
      listeners[type].push(fn);
    },
    trigger(type: string, event: unknown = {}) {
      for (const fn of listeners[type] ?? []) {
        fn(event);
      }
    },
  };
  return button;
}

function makeMockPanel(attrName: string, target: string): TabPanelLike & { hidden: boolean } {
  const panel = {
    hidden: false,
    getAttribute(name: string) {
      return name === attrName ? target : null;
    },
    classList: {
      toggle(token: string, force?: boolean): boolean {
        if (token === 'hidden') {
          panel.hidden = force ?? !panel.hidden;
        }
        return panel.hidden;
      },
    },
  };
  return panel;
}

describe('resolveTabKeyIndex', () => {
  it('wraps ArrowRight/ArrowLeft and jumps on Home/End', () => {
    expect(resolveTabKeyIndex('ArrowRight', 0, 3)).toBe(1);
    expect(resolveTabKeyIndex('ArrowRight', 2, 3)).toBe(0);
    expect(resolveTabKeyIndex('ArrowLeft', 0, 3)).toBe(2);
    expect(resolveTabKeyIndex('Home', 2, 3)).toBe(0);
    expect(resolveTabKeyIndex('End', 0, 3)).toBe(2);
    expect(resolveTabKeyIndex('Enter', 1, 3)).toBe(-1);
    expect(resolveTabKeyIndex('ArrowRight', 0, 0)).toBe(-1);
  });
});

describe('bindTabGroup', () => {
  it('switches aria-selected, classes, and hidden panels on click and keyboard', () => {
    const b0 = makeMockButton('data-tab', 'a');
    const b1 = makeMockButton('data-tab', 'b');
    const b2 = makeMockButton('data-tab', 'c');
    const p0 = makeMockPanel('data-panel', 'a');
    const p1 = makeMockPanel('data-panel', 'b');
    const p2 = makeMockPanel('data-panel', 'c');

    bindTabGroup({
      buttons: [b0, b1, b2],
      panels: [p0, p1, p2],
      buttonAttr: 'data-tab',
      panelAttr: 'data-panel',
      activeClass: 'tab active',
      inactiveClass: 'tab inactive',
    });

    b1.trigger('click');
    expect(b0.attrs['aria-selected']).toBe('false');
    expect(b1.attrs['aria-selected']).toBe('true');
    expect(b1.className).toBe('tab active');
    expect(b0.className).toBe('tab inactive');
    expect(p0.hidden).toBe(true);
    expect(p1.hidden).toBe(false);
    expect(p2.hidden).toBe(true);

    const preventDefault = vi.fn();
    b1.trigger('keydown', { key: 'ArrowRight', preventDefault });
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(b2.focused).toBe(true);
    expect(b2.attrs['aria-selected']).toBe('true');
    expect(p2.hidden).toBe(false);
    expect(p1.hidden).toBe(true);

    b2.trigger('keydown', { key: 'Home', preventDefault });
    expect(b0.focused).toBe(true);
    expect(p0.hidden).toBe(false);
  });
});
