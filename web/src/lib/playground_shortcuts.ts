export interface PlatformNavigatorLike {
  platform?: string;
  userAgent?: string;
  userAgentData?: {
    platform?: string;
  };
}

export interface KeyEventLike {
  key: string;
  code?: string;
  metaKey: boolean;
  ctrlKey: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
}

const APPLE_PLATFORM_RE = /mac|iphone|ipad|ipod/i;

export function isApplePlatform(nav: PlatformNavigatorLike | undefined | null): boolean {
  if (!nav) return false;
  const candidate = nav.userAgentData?.platform || nav.platform || nav.userAgent || '';
  return APPLE_PLATFORM_RE.test(candidate);
}

export function getRunShortcutLabel(isApple: boolean): string {
  return isApple ? '⌘+Enter' : 'Ctrl+Enter';
}

export function isRunShortcut(event: KeyEventLike): boolean {
  if (event.altKey || event.shiftKey) return false;
  if (!event.metaKey && !event.ctrlKey) return false;
  return (
    event.key === 'Enter' ||
    event.code === 'Enter' ||
    event.code === 'NumpadEnter'
  );
}
