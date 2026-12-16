import { describe, expect, it } from 'vitest';
import { renderDocFile } from '../lib/markdown';
import { DOC_PAGES } from './docs';
import { readSampleSource, SAMPLE_EXAMPLES } from './examples';

describe('curated sample examples', () => {
  it('all referenced sample files exist and contain Sapphire code', () => {
    for (const example of SAMPLE_EXAMPLES) {
      const source = readSampleSource(example.file);
      expect(source.trim().length, `${example.file} should not be empty`).toBeGreaterThan(20);
    }
  });

  it('uses unique slugs', () => {
    const slugs = SAMPLE_EXAMPLES.map((e) => e.slug);
    expect(new Set(slugs).size).toBe(slugs.length);
  });

  it('includes host-interop, delegation, and testing samples with valid previews', () => {
    const bySlug = new Map(SAMPLE_EXAMPLES.map((e) => [e.slug, e]));
    expect(bySlug.get('love2d_demo')?.generatedPreview?.lang).toBe('lua');
    expect(bySlug.get('love2d_demo')?.generatedPreview?.code).toContain('function love.update');
    expect(bySlug.get('love2d_demo')?.runnableInPlayground).toBe(false);
    expect(bySlug.get('python_interop')).toBeDefined();
    expect(bySlug.get('multi_parent_delegation_demo')?.runnableInPlayground).toBe(true);
    expect(bySlug.get('sample_test')).toBeDefined();
  });

  it('resolves every guideHref route and anchor against rendered docs', async () => {
    const routeToFile = new Map<string, string>([
      ...DOC_PAGES.map((d): [string, string] => [`/docs/${d.slug}`, d.file]),
      ['/compare/cpp', 'cpp_comparison.md'],
      ['/compare/csharp', 'csharp_comparison.md'],
      ['/compare/go', 'go_comparison.md'],
      ['/compare/lua', 'lua_comparison.md'],
      ['/compare/python', 'python_comparison.md'],
      ['/compare/rust', 'rust_comparison.md'],
      ['/compare/swift', 'swift_comparison.md'],
      ['/compare/typescript', 'typescript_comparison.md'],
    ]);
    const headingCache = new Map<string, Set<string>>();

    for (const example of SAMPLE_EXAMPLES) {
      if (!example.guideHref) continue;
      const [route, anchor] = example.guideHref.split('#');
      const docFile = routeToFile.get(route);
      expect(
        docFile,
        `Example "${example.slug}" guideHref "${example.guideHref}" points to unknown route "${route}"`,
      ).toBeDefined();
      if (anchor && docFile) {
        let headingIds = headingCache.get(route);
        if (!headingIds) {
          const rendered = await renderDocFile(docFile);
          headingIds = new Set(rendered.headings.map((h) => h.slug));
          headingCache.set(route, headingIds);
        }
        expect(
          headingIds.has(anchor),
          `Example "${example.slug}" guideHref "${example.guideHref}" points to missing anchor "#${anchor}"`,
        ).toBe(true);
      }
    }
  });
});
