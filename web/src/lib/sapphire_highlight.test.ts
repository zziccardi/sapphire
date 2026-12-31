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
    expect(html).toContain(
      '<span class="hl-type">Ref</span>&lt;<span class="hl-type">int</span>&gt;',
    );
  });

  it('appends a trailing space when code ends with a newline for textarea alignment', () => {
    expect(highlightSapphireToHtml('let x = 1;\n').endsWith('\n ')).toBe(true);
    expect(highlightSapphireToHtml('let x = 1;').endsWith(' ')).toBe(false);
  });

  it('highlights block comments, f-string escaped braces, nested expressions, and floats', () => {
    const code = [
      '/* multi-line',
      '   comment */',
      'let msg = f"val={{ok}} {arr[0]}";',
      'let pi = 3.14;',
      'let opt: int? = none;',
    ].join('\n');
    const html = highlightSapphireToHtml(code);
    expect(html).toContain('<span class="hl-comment">/* multi-line\n   comment */</span>');
    expect(html).toContain('<span class="hl-number">3.14</span>');
    expect(html).toContain('<span class="hl-const">none</span>');
    expect(html).toContain('<span class="hl-number">0</span>');
  });

  it('stays in sync with core keywords and builtin types declared in grammar/Sapphire.g4', async () => {
    const fs = await import('node:fs');
    const path = await import('node:path');
    const g4Path = fs.existsSync(path.resolve(process.cwd(), '../grammar/Sapphire.g4'))
      ? path.resolve(process.cwd(), '../grammar/Sapphire.g4')
      : path.resolve(process.cwd(), 'grammar/Sapphire.g4');
    const g4 = fs.readFileSync(g4Path, 'utf-8');

    for (const kw of ['guard', 'match', 'yield', 'proto', 'clone', 'move', 'copy', 'export']) {
      expect(g4).toContain(`'${kw}'`);
      expect(highlightSapphireToHtml(`${kw} x`)).toContain(`<span class="hl-keyword">${kw}</span>`);
    }
    for (const ty of [
      'String',
      'Arena',
      'Ref',
      'SharedRef',
      'WeakRef',
      'Coroutine',
      'Dynamic',
      'Range',
    ]) {
      expect(highlightSapphireToHtml(`let v: ${ty};`)).toContain(
        `<span class="hl-type">${ty}</span>`,
      );
    }
  });
});
