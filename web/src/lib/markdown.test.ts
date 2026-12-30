import { describe, expect, it } from 'vitest';
import { renderMarkdownString, rewriteMarkdownHref, slugify } from './markdown';

describe('markdown helpers', () => {
  it('slugifies headings consistently', () => {
    expect(slugify('Dual-Paradigm Code Reuse')).toBe('dual-paradigm-code-reuse');
    expect(slugify('Optionals (`T?`) & Guard')).toBe('optionals-t-guard');
  });

  it('rewrites relative doc links to Astro routes', () => {
    expect(rewriteMarkdownHref('SPEC.md#optionals')).toBe('/docs/spec/#optionals');
    expect(rewriteMarkdownHref('quickstart.md')).toBe('/docs/quickstart/');
    expect(rewriteMarkdownHref('design.md#deliberate-omissions-and-trade-offs')).toBe(
      '/docs/design/#deliberate-omissions-and-trade-offs',
    );
    expect(rewriteMarkdownHref('roadmap.md#native-aot-backend-roadmap')).toBe(
      '/docs/roadmap/#native-aot-backend-roadmap',
    );
    expect(rewriteMarkdownHref('compiler.md')).toBe('/docs/compiler/');
    expect(rewriteMarkdownHref('native_compiler.md')).toBe('/docs/native-compiler/');
    expect(rewriteMarkdownHref('mir_design.md#canonical-textual-format')).toBe(
      '/docs/mir-design/#canonical-textual-format',
    );
    expect(rewriteMarkdownHref('ai_agents.md#common-agent-pitfalls')).toBe('/docs/ai-agents/#common-agent-pitfalls');
    expect(rewriteMarkdownHref('host_interop.md#love2d-interop')).toBe('/docs/host-interop/#love2d-interop');
    expect(rewriteMarkdownHref('csharp_comparison.md')).toBe('/compare/csharp/');
    expect(rewriteMarkdownHref('go_comparison.md')).toBe('/compare/go/');
    expect(rewriteMarkdownHref('lua_comparison.md')).toBe('/compare/lua/');
    expect(rewriteMarkdownHref('python_comparison.md')).toBe('/compare/python/');
    expect(rewriteMarkdownHref('rust_comparison.md')).toBe('/compare/rust/');
    expect(rewriteMarkdownHref('typescript_comparison.md')).toBe('/compare/typescript/');
    expect(rewriteMarkdownHref('https://example.com')).toBe('https://example.com');
    expect(
      rewriteMarkdownHref('https://sapphire-lang.org/playground/?sample=arena_demo'),
    ).toBe('/playground/?sample=arena_demo');
    expect(
      rewriteMarkdownHref('https://zziccardi.github.io/sapphire/playground/?sample=arena_demo'),
    ).toBe('/playground/?sample=arena_demo');
  });

  it('strips nested or malformed HTML tags safely in slugify', () => {
    expect(slugify('<scr<script>ipt>Hello</script> World')).toBe('hello-world');
    expect(slugify('<span><b>Nested</b></span> Heading!')).toBe('nested-heading');
  });

  it('extracts headings and highlights Sapphire code blocks', async () => {
    const md = [
      '# Main Title',
      '## First Section',
      '## Using `Ref<T>` Safely',
      '## <scr<script>ipt>Alert</script> Ignored',
      'See [Spec](SPEC.md) for details.',
      '```sapphire',
      'let x: int = 42;',
      '```',
    ].join('\n');

    const result = await renderMarkdownString(md);
    expect(result.title).toBe('Main Title');
    expect(result.headings).toEqual([
      { depth: 2, text: 'First Section', slug: 'first-section' },
      { depth: 2, text: 'Using Ref<T> Safely', slug: 'using-reft-safely' },
      { depth: 2, text: 'Alert Ignored', slug: 'alert-ignored' },
    ]);
    expect(result.html).toContain('class="shiki');
    expect(result.html).toContain('href="/docs/spec/"');
  });

  it('preserves Coroutine<T> and __del__ heading slugs matching cross-doc anchors', async () => {
    const md = [
      '### Coroutines (`Coroutine<T>`)',
      '### Deterministic destructors (`__del__`)',
    ].join('\n');
    const result = await renderMarkdownString(md);
    expect(result.headings).toEqual([
      { depth: 3, text: 'Coroutines (Coroutine<T>)', slug: 'coroutines-coroutinet' },
      {
        depth: 3,
        text: 'Deterministic destructors (__del__)',
        slug: 'deterministic-destructors-__del__',
      },
    ]);
  });

  it('rewrites relative .py and .sp links to GitHub and sanitizes unsafe URIs', async () => {
    expect(rewriteMarkdownHref('src/parser/ast.py')).toBe(
      'https://github.com/zziccardi/sapphire/blob/main/src/parser/ast.py',
    );
    expect(rewriteMarkdownHref('../samples/overview.sp')).toBe(
      'https://github.com/zziccardi/sapphire/blob/main/samples/overview.sp',
    );
    expect(rewriteMarkdownHref('../sapphire/lsp/README.md')).toBe(
      'https://github.com/zziccardi/sapphire/blob/main/sapphire/lsp/README.md',
    );
    expect(rewriteMarkdownHref('../sapphire/lsp/README.md#architecture')).toBe(
      'https://github.com/zziccardi/sapphire/blob/main/sapphire/lsp/README.md#architecture',
    );
    expect(rewriteMarkdownHref('javascript:alert(1)')).toBe('#');
    expect(rewriteMarkdownHref('  JaVaScRiPt:alert(1)')).toBe('#');

    const md = '[bad](javascript:alert(1) "a\\" onmouseover=\\"x")';
    const result = await renderMarkdownString(md);
    expect(result.html).toContain('href="#"');
    expect(result.html).not.toContain('javascript:');
    expect(result.html).not.toContain('" onmouseover="');
  });

  it('renders json, c, txt fences and preserves $&, $$, and $\' inside code blocks', async () => {
    const md = [
      '```json',
      '{"pattern": "$& $$ $\' $` $1"}',
      '```',
      '```c',
      'int main(void) { return 0; }',
      '```',
      '```txt',
      'plain text $& ok',
      '```',
    ].join('\n');
    const result = await renderMarkdownString(md);
    expect(result.html).not.toContain('SAPPHIRE_CODE_BLOCK_');
    expect(result.html).toContain('$&#x26;');
    expect(result.html).toContain('$$');
    expect(result.html).toContain("$'");
    expect(result.html).toContain('$`');
    expect(result.html).toContain('plain text');
  });

  it('wraps Markdown tables in a scrollable container', async () => {
    const md = [
      '| Feature | Lua | Sapphire |',
      '| --- | --- | --- |',
      '| Types | Dynamic | Static |',
    ].join('\n');
    const result = await renderMarkdownString(md);
    expect(result.html).toContain('<div class="sapphire-table-wrap">');
    expect(result.html).toContain('<table>');
    expect(result.html).toContain('</table>\n</div>');
  });

  it('escapes &, <, and > inside mermaid code blocks', async () => {
    const md = [
      '```mermaid',
      'flowchart LR',
      '  A["A & B <T>"] --> C',
      '```',
    ].join('\n');
    const result = await renderMarkdownString(md);
    expect(result.html).toContain('<pre class="mermaid">');
    expect(result.html).toContain('A &amp; B &lt;T&gt;');
  });

  it('sanitizes vbscript, data, and control-character obfuscated URIs', () => {
    expect(rewriteMarkdownHref('vbscript:msgbox(1)')).toBe('#');
    expect(rewriteMarkdownHref('data:text/html,<script>alert(1)</script>')).toBe('#');
    expect(rewriteMarkdownHref('java\tscript:alert(1)')).toBe('#');
    expect(rewriteMarkdownHref('java\x00script:alert(1)')).toBe('#');
    expect(rewriteMarkdownHref('  \r\nDATA:text/plain,hi')).toBe('#');
  });

  it('disambiguates duplicate heading slugs deterministically', async () => {
    const md = [
      '# Doc',
      '## Overview',
      '## Overview',
      '### Overview',
    ].join('\n');
    const result = await renderMarkdownString(md);
    expect(result.headings.map((h) => h.slug)).toEqual([
      'overview',
      'overview-1',
      'overview-2',
    ]);
    expect(result.html).toContain('id="overview"');
    expect(result.html).toContain('id="overview-1"');
    expect(result.html).toContain('id="overview-2"');
  });

  it('strips a single leading H1 and resolves extra sibling link maps for blog posts', async () => {
    const blogLinks = { 'other-post.md': '/blog/other-post/' };
    expect(rewriteMarkdownHref('./other-post.md#details', blogLinks)).toBe(
      '/blog/other-post/#details',
    );
    expect(rewriteMarkdownHref('../ownership.md', blogLinks)).toBe('/docs/ownership/');

    const md = [
      '# Post Heading',
      '',
      '## Section One',
      '',
      'Read [Other](./other-post.md) and [Ownership](../ownership.md).',
    ].join('\n');
    const result = await renderMarkdownString(md, {
      stripLeadingH1: true,
      linkMap: blogLinks,
    });
    expect(result.title).toBe('Post Heading');
    expect(result.html).not.toContain('<h1');
    expect(result.html).toContain('<h2 id="section-one">Section One</h2>');
    expect(result.html).toContain('href="/blog/other-post/"');
    expect(result.html).toContain('href="/docs/ownership/"');
  });
});
