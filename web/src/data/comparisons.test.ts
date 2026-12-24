import { describe, expect, it } from 'vitest';
import { DOC_LINK_MAP } from '../lib/markdown';
import { COMPARISON_PAGES } from './comparisons';
import { docFileExists } from './docs';

describe('comparison pages registry', () => {
  it('references existing comparison markdown files in docs/', () => {
    for (const comp of COMPARISON_PAGES) {
      expect(docFileExists(comp.file), `${comp.file} should exist in docs/`).toBe(true);
      expect(DOC_LINK_MAP[comp.file]).toBe(`/compare/${comp.slug}/`);
    }
  });

  it('uses unique slugs in alphabetical order by language', () => {
    const slugs = COMPARISON_PAGES.map((c) => c.slug);
    expect(new Set(slugs).size).toBe(slugs.length);
    const languages = COMPARISON_PAGES.map((c) => c.language);
    expect(languages).toEqual([
      'C++',
      'C#',
      'Go',
      'Lua',
      'Python',
      'Rust',
      'Swift',
      'TypeScript',
    ]);
  });

  it('provides concise, unique SEO titles and plain-text meta descriptions', () => {
    const titles = new Set<string>();
    const descriptions = new Set<string>();

    for (const comp of COMPARISON_PAGES) {
      expect(comp.seoTitle.length, `${comp.slug} seoTitle length`).toBeGreaterThan(20);
      expect(comp.seoTitle.length, `${comp.slug} seoTitle length`).toBeLessThanOrEqual(65);
      // Avoid repeating the brand name ("Sapphire ... | Sapphire").
      expect(comp.seoTitle.match(/Sapphire/g)?.length).toBe(1);
      expect(titles.has(comp.seoTitle), `duplicate seoTitle: ${comp.seoTitle}`).toBe(false);
      titles.add(comp.seoTitle);

      expect(comp.description.length, `${comp.slug} description length`).toBeGreaterThanOrEqual(110);
      expect(comp.description.length, `${comp.slug} description length`).toBeLessThanOrEqual(160);
      expect(comp.description, `${comp.slug} description should not contain backticks`).not.toContain('`');
      expect(descriptions.has(comp.description), `duplicate description: ${comp.slug}`).toBe(false);
      descriptions.add(comp.description);
    }
  });
});
