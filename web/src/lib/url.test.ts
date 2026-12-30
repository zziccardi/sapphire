import { describe, expect, it } from 'vitest';
import { isActiveNavPath, stripBase, withBase } from './url';

describe('url helpers', () => {
  it('prepends non-root base paths cleanly', () => {
    expect(withBase('/docs', '/sapphire/')).toBe('/sapphire/docs');
    expect(withBase('playground', '/sapphire')).toBe('/sapphire/playground');
    expect(withBase('/', '/sapphire/')).toBe('/sapphire/');
  });

  it('handles root base paths without double slashes', () => {
    expect(withBase('/docs', '/')).toBe('/docs');
    expect(withBase('examples', '')).toBe('/examples');
  });

  it('strips base path from pathname for active nav matching', () => {
    expect(stripBase('/sapphire/docs/spec', '/sapphire/')).toBe('/docs/spec');
    expect(stripBase('/sapphire/', '/sapphire/')).toBe('/');
    expect(stripBase('/sapphire', '/sapphire/')).toBe('/');
    expect(stripBase('/sapphire-extra', '/sapphire/')).toBe('/sapphire-extra');
    expect(stripBase('/docs', '/')).toBe('/docs');
  });

  it('matches active nav paths with or without trailing slashes', () => {
    expect(isActiveNavPath('/compare/', '/compare/')).toBe(true);
    expect(isActiveNavPath('/compare', '/compare/')).toBe(true);
    expect(isActiveNavPath('/compare/rust/', '/compare/')).toBe(true);
    expect(isActiveNavPath('/compare-other/', '/compare/')).toBe(false);
    expect(isActiveNavPath('/docs/spec/', '/compare/')).toBe(false);
    expect(isActiveNavPath('/blog/', '/blog/')).toBe(true);
    expect(isActiveNavPath('/blog/introducing-sapphire/', '/blog/')).toBe(true);
    expect(isActiveNavPath('/blog-archive/', '/blog/')).toBe(false);
  });
});
