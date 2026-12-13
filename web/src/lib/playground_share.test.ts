import { describe, expect, it } from 'vitest';
import {
  buildShareHash,
  decodePlaygroundCode,
  encodePlaygroundCode,
  extractCodeFromHash,
  MAX_SHARED_SOURCE_BYTES,
} from './playground_share';

describe('playground_share', () => {
  it('round-trips ASCII and Unicode Sapphire source through base64url', () => {
    const source = [
      'func main() {',
      '  let msg = "Hello, Sapphire — 💎 café";',
      '  print(f"{msg} ({1 + 2})");',
      '}',
    ].join('\n');

    const encoded = encodePlaygroundCode(source);
    expect(encoded).not.toBeNull();
    expect(encoded).toMatch(/^[A-Za-z0-9_-]+$/);
    expect(decodePlaygroundCode(encoded!)).toBe(source);

    const hash = buildShareHash(source);
    expect(hash?.startsWith('#code=')).toBe(true);
    expect(extractCodeFromHash(hash!)).toBe(source);
  });

  it('handles empty source and missing hash prefixes cleanly', () => {
    expect(buildShareHash('')).toBe('#code=');
    expect(extractCodeFromHash('#code=')).toBe('');
    expect(extractCodeFromHash('')).toBeNull();
    expect(extractCodeFromHash('#other=123')).toBeNull();
  });

  it('rejects oversized source payloads', () => {
    const tooBig = 'a'.repeat(MAX_SHARED_SOURCE_BYTES + 1);
    expect(encodePlaygroundCode(tooBig)).toBeNull();
    expect(buildShareHash(tooBig)).toBeNull();
    expect(decodePlaygroundCode('A'.repeat(MAX_SHARED_SOURCE_BYTES * 2))).toBeNull();
  });

  it('returns null for malformed base64url or invalid UTF-8 bytes', () => {
    expect(decodePlaygroundCode('not valid base64!')).toBeNull();
    expect(decodePlaygroundCode('a')).toBeNull();
    // 0xFF 0xFE is invalid UTF-8 (base64url: __4)
    expect(decodePlaygroundCode('__4')).toBeNull();
  });

  it('playground page resets presetSelect when restoring shared #code= snippets', async () => {
    const fs = await import('node:fs');
    const path = await import('node:path');
    const astroSrc = fs.readFileSync(
      path.resolve(__dirname, '../pages/playground/index.astro'),
      'utf-8',
    );
    expect(astroSrc).toContain('<option value="" disabled hidden>Custom snippet</option>');
    expect(astroSrc).toContain("presetSelect.value = matchingPreset ? matchingPreset.slug : '';");
  });
});
