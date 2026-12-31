/**
 * Resolves an internal site path against Astro's configured BASE_URL
 * (e.g. "/sapphire/" in production or "/" in local overrides).
 */
export function withBase(path: string, base: string = import.meta.env.BASE_URL): string {
  const cleanBase = base.endsWith('/') ? base.slice(0, -1) : base;
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  if (!cleanBase || cleanBase === '/') {
    return cleanPath;
  }
  return `${cleanBase}${cleanPath}`;
}

/**
 * Strips the configured BASE_URL prefix from a pathname for active-nav checks.
 */
export function stripBase(pathname: string, base: string = import.meta.env.BASE_URL): string {
  const cleanBase = base.endsWith('/') ? base.slice(0, -1) : base;
  if (
    cleanBase &&
    cleanBase !== '/' &&
    (pathname === cleanBase || pathname.startsWith(`${cleanBase}/`))
  ) {
    const rest = pathname.slice(cleanBase.length);
    return rest.startsWith('/') ? rest : `/${rest}`;
  }
  return pathname || '/';
}

/**
 * Returns true when currentPath matches navHref or sits under its directory.
 */
export function isActiveNavPath(currentPath: string, navHref: string): boolean {
  const normCurrent = currentPath.endsWith('/') ? currentPath : `${currentPath}/`;
  const normHref = navHref.endsWith('/') ? navHref : `${navHref}/`;
  return normCurrent === normHref || normCurrent.startsWith(normHref);
}

/**
 * Escapes HTML special characters for safe text/attribute interpolation.
 */
export function escapeHtml(value: unknown): string {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

/**
 * Returns true when a URL uses a dangerous executable scheme.
 */
export function isUnsafeUri(href: string): boolean {
  // biome-ignore lint/suspicious/noControlCharactersInRegex: strip ASCII control characters before scheme check
  const normalized = href.replace(/[\u0000-\u001F\s]+/g, '').toLowerCase();
  return (
    normalized.startsWith('javascript:') ||
    normalized.startsWith('vbscript:') ||
    normalized.startsWith('data:')
  );
}

/**
 * Sanitizes a URL for safe use in href attributes, falling back to '#'.
 */
export function sanitizeUrl(url: unknown): string {
  const raw = String(url ?? '').trim();
  if (!raw || isUnsafeUri(raw)) {
    return '#';
  }
  return raw;
}
