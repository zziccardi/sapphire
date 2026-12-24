import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { buildCompilerBundle } from './bundle-compiler.mjs';

describe('Pyodide compiler bundle', () => {
  it('includes core compiler entrypoints and excludes tests and LSP', () => {
    const repoRoot = path.resolve(process.cwd(), '..');
    const bundle = buildCompilerBundle(repoRoot);

    expect(bundle.fileCount).toBeGreaterThan(20);
    expect(bundle.files['sapphire/code_gen/transpiler.py']).toBeDefined();
    expect(bundle.files['sapphire/semantics/type_checker.py']).toBeDefined();
    expect(bundle.files['sapphire/parser/gen/SapphireParser.py']).toBeDefined();
    expect(bundle.files['sapphire/code_gen/llvm_transpiler.py']).toBeUndefined();
    expect(bundle.files['sapphire/semantics/type_checker_basics_test.py']).toBeUndefined();
    expect(Object.keys(bundle.files).some((k) => k.startsWith('sapphire/lsp/'))).toBe(false);
    expect(Object.keys(bundle.files).some((k) => k.startsWith('sapphire/mir/'))).toBe(false);
  });

  it('includes stdlib (.py/.sp) and love2d (.sp) library modules', () => {
    const repoRoot = path.resolve(process.cwd(), '..');
    const bundle = buildCompilerBundle(repoRoot);

    expect(bundle.files['sapphire/lib/__init__.py']).toBeDefined();
    expect(bundle.files['sapphire/lib/std/__init__.py']).toBeDefined();
    for (const mod of ['fs', 'math', 'os', 'testing', 'time', 'utf8']) {
      expect(bundle.files[`sapphire/lib/std/${mod}.py`]).toBeDefined();
      expect(bundle.files[`sapphire/lib/std/${mod}.sp`]).toBeDefined();
    }

    expect(bundle.files['sapphire/lib/love2d/__init__.py']).toBeDefined();
    for (const mod of [
      'enums',
      'event',
      'graphics',
      'joystick',
      'keyboard',
      'love2d',
      'mouse',
      'timer',
    ]) {
      expect(bundle.files[`sapphire/lib/love2d/${mod}.sp`]).toBeDefined();
    }
  });

  it('runs as a standalone CLI script and writes valid JSON output', () => {
    const webDir = path.resolve(__dirname, '..');
    const scriptPath = path.resolve(__dirname, 'bundle-compiler.mjs');
    const outPath = path.resolve(webDir, 'public/sapphire-compiler.json');
    const stdout = execFileSync(process.execPath, [scriptPath], {
      cwd: webDir,
      encoding: 'utf-8',
    });
    expect(stdout).toContain('Bundled ');
    expect(fs.existsSync(outPath)).toBe(true);
    const parsed = JSON.parse(fs.readFileSync(outPath, 'utf-8'));
    expect(parsed.fileCount).toBe(Object.keys(parsed.files).length);
    expect(parsed.files['sapphire/code_gen/transpiler.py']).toBeDefined();
  });
});
