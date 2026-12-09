export const MAX_SHARED_SOURCE_BYTES = 16 * 1024;
const HASH_PREFIX = '#code=';
const BASE64URL_RE = /^[A-Za-z0-9_-]+$/;

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

function base64ToBytes(base64: string): Uint8Array {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

export function encodePlaygroundCode(source: string): string | null {
  const bytes = new TextEncoder().encode(source);
  if (bytes.length > MAX_SHARED_SOURCE_BYTES) {
    return null;
  }
  return bytesToBase64(bytes)
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '');
}

export function decodePlaygroundCode(encoded: string): string | null {
  if (!encoded || !BASE64URL_RE.test(encoded)) {
    return null;
  }
  const maxEncodedLen = Math.ceil((MAX_SHARED_SOURCE_BYTES * 4) / 3) + 4;
  if (encoded.length > maxEncodedLen) {
    return null;
  }
  const padLen = (4 - (encoded.length % 4)) % 4;
  const standard = `${encoded.replace(/-/g, '+').replace(/_/g, '/')}${'='.repeat(padLen)}`;
  try {
    const bytes = base64ToBytes(standard);
    if (bytes.length > MAX_SHARED_SOURCE_BYTES) {
      return null;
    }
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    return null;
  }
}

export function buildShareHash(source: string): string | null {
  const encoded = encodePlaygroundCode(source);
  return encoded === null ? null : `${HASH_PREFIX}${encoded}`;
}

export function extractCodeFromHash(hash: string): string | null {
  if (!hash.startsWith(HASH_PREFIX)) {
    return null;
  }
  const payload = hash.slice(HASH_PREFIX.length);
  if (!payload) {
    return '';
  }
  return decodePlaygroundCode(payload);
}
