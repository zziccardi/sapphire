/**
 * Shared accessible ARIA tab-group controller used by the homepage showcase,
 * examples code-view switcher, and playground output tabs.
 *
 * Implements WAI-ARIA Tabs Pattern keyboard navigation (`ArrowLeft`,
 * `ArrowRight`, `Home`, `End`) with wrapping focus and `aria-selected` sync.
 */

export interface TabButtonLike {
  getAttribute(name: string): string | null;
  setAttribute(name: string, value: string): void;
  className: string;
  focus(): void;
  addEventListener(type: string, listener: (event: unknown) => void): void;
}

export interface TabPanelLike {
  getAttribute(name: string): string | null;
  classList: {
    toggle(token: string, force?: boolean): boolean | undefined;
  };
}

export interface TabGroupOptions {
  buttons: readonly TabButtonLike[];
  panels: readonly TabPanelLike[];
  buttonAttr: string;
  panelAttr: string;
  activeClass: string;
  inactiveClass: string;
}

export interface TabGroupHandle {
  activate(target: string): void;
}

/**
 * Computes the next tab index for WAI-ARIA horizontal tablist keyboard input,
 * returning `-1` when the key is not a tab-navigation command.
 */
export function resolveTabKeyIndex(key: string, currentIndex: number, total: number): number {
  if (total <= 0) {
    return -1;
  }
  if (key === 'ArrowRight') {
    return (currentIndex + 1) % total;
  }
  if (key === 'ArrowLeft') {
    return (currentIndex - 1 + total) % total;
  }
  if (key === 'Home') {
    return 0;
  }
  if (key === 'End') {
    return total - 1;
  }
  return -1;
}

/**
 * Binds click and keyboard listeners to a tablist and keeps `aria-selected`,
 * button classes, and panel `hidden` state synchronized.
 */
export function bindTabGroup(options: TabGroupOptions): TabGroupHandle {
  const { buttons, panels, buttonAttr, panelAttr, activeClass, inactiveClass } = options;

  const activate = (target: string): void => {
    for (const button of buttons) {
      const isActive = button.getAttribute(buttonAttr) === target;
      button.setAttribute('aria-selected', String(isActive));
      button.className = isActive ? activeClass : inactiveClass;
    }
    for (const panel of panels) {
      panel.classList.toggle('hidden', panel.getAttribute(panelAttr) !== target);
    }
  };

  buttons.forEach((button, index) => {
    button.addEventListener('click', () => {
      const target = button.getAttribute(buttonAttr);
      if (target !== null) {
        activate(target);
      }
    });
    button.addEventListener('keydown', (rawEvent: unknown) => {
      const event = rawEvent as { key?: string; preventDefault?: () => void };
      const nextIndex = resolveTabKeyIndex(event.key ?? '', index, buttons.length);
      if (nextIndex >= 0) {
        event.preventDefault?.();
        const nextButton = buttons[nextIndex];
        nextButton.focus();
        const target = nextButton.getAttribute(buttonAttr);
        if (target !== null) {
          activate(target);
        }
      }
    });
  });

  return { activate };
}
