import { describe, expect, it } from 'vitest';
import { highlightSapphireToHtml } from './sapphire_highlight';

describe('highlightSapphireToHtml', () => {
  it('highlights keywords, annotations, types, functions, numbers, and comments', () => {
    const code = [
      '// Sample',
      '@export("run")',
      'func greet(name: String, count: int = 2) {',
      '  print(f"Hi {name}: {count}");',
      '}',
    ].join('\n');
    const html = highlightSapphireToHtml(code);
    expect(html).toContain('<span class="hl-comment">// Sample</span>');
    expect(html).toContain('<span class="hl-annotation">@export</span>');
    expect(html).toContain('<span class="hl-keyword">func</span>');
    expect(html).toContain('<span class="hl-func">greet</span>');
    expect(html).toContain('<span class="hl-type">String</span>');
    expect(html).toContain('<span class="hl-type">int</span>');
    expect(html).toContain('<span class="hl-number">2</span>');
    expect(html).toContain('<span class="hl-func">print</span>');
    expect(html).toContain('<span class="hl-string">f&quot;</span>');
  });

  it('escapes HTML special characters to prevent XSS', () => {
    const html = highlightSapphireToHtml('var x: Ref<int> = "<script>alert(1)</script>";');
    expect(html).not.toContain('<script>');
    expect(html).toContain('&lt;script&gt;alert(1)&lt;/script&gt;');
    expect(html).toContain('<span class="hl-type">Ref</span>&lt;<span class="hl-type">int</span>&gt;');
  });

  it('appends a trailing space when code ends with a newline for textarea alignment', () => {
    expect(highlightSapphireToHtml('let x = 1;\n').endsWith('\n ')).toBe(true);
    expect(highlightSapphireToHtml('let x = 1;').endsWith(' ')).toBe(false);
  });
});
