import { describe, expect, it } from 'vitest';
import { getRunShortcutLabel, isApplePlatform, isRunShortcut } from './playground_shortcuts';

describe('playground shortcuts', () => {
  it('detects Apple platforms from userAgentData, platform, or userAgent', () => {
    expect(isApplePlatform({ userAgentData: { platform: 'macOS' } })).toBe(true);
    expect(isApplePlatform({ platform: 'MacIntel' })).toBe(true);
    expect(isApplePlatform({ userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)' })).toBe(
      true,
    );
    expect(isApplePlatform({ userAgentData: { platform: 'Windows' }, platform: 'Win32' })).toBe(
      false,
    );
    expect(isApplePlatform({ platform: 'Linux x86_64' })).toBe(false);
    expect(isApplePlatform(null)).toBe(false);
  });

  it('formats shortcut labels for Apple and non-Apple platforms', () => {
    expect(getRunShortcutLabel(true)).toBe('⌘+Enter');
    expect(getRunShortcutLabel(false)).toBe('Ctrl+Enter');
  });

  it('recognizes Cmd+Enter on macOS and Ctrl+Enter on Windows/Linux', () => {
    expect(isRunShortcut({ key: 'Enter', metaKey: true, ctrlKey: false })).toBe(true);
    expect(
      isRunShortcut({ key: 'Enter', code: 'NumpadEnter', metaKey: true, ctrlKey: false }),
    ).toBe(true);
    expect(isRunShortcut({ key: 'Enter', metaKey: false, ctrlKey: true })).toBe(true);
    expect(isRunShortcut({ key: 'Enter', metaKey: false, ctrlKey: false })).toBe(false);
    expect(isRunShortcut({ key: 'Enter', metaKey: true, ctrlKey: false, shiftKey: true })).toBe(
      false,
    );
    expect(isRunShortcut({ key: 'Enter', metaKey: true, ctrlKey: false, altKey: true })).toBe(
      false,
    );
    expect(isRunShortcut({ key: 'a', metaKey: true, ctrlKey: false })).toBe(false);
  });
});
