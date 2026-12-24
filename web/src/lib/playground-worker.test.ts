import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const WORKER_PATH = path.resolve(
  __dirname,
  '../../public/playground-worker.js',
);

function createWorkerHarness(options?: {
  bundleOk?: boolean;
  runResult?: Record<string, unknown>;
}) {
  const messages: Array<Record<string, unknown>> = [];
  const writtenFiles: Record<string, string> = {};
  const globalsMap = new Map<string, unknown>();

  const installedPackages: string[] = [];

  const mockPyodide = {
    loadPackage: async () => {},
    pyimport: () => ({
      install: async (pkg: string) => {
        installedPackages.push(pkg);
      },
    }),
    FS: {
      mkdirTree: () => {},
      writeFile: (filePath: string, content: string) => {
        writtenFiles[filePath] = content;
      },
    },
    globals: {
      set: (key: string, val: unknown) => {
        globalsMap.set(key, val);
      },
    },
    runPythonAsync: async (code: string) => {
      if (code.includes('json.dumps(')) {
        return JSON.stringify(
          options?.runResult ?? {
            ok: true,
            stdout: 'hello\n',
            stderr: '',
            pythonCode: 'print("hello")',
            luaCode: 'print("hello")',
          },
        );
      }
      return undefined;
    },
  };

  const fetchedRequests: Array<{ url: string; init?: Record<string, unknown> }> = [];

  const sandbox: Record<string, unknown> = {
    self: {
      postMessage: (msg: Record<string, unknown>) => {
        messages.push(msg);
      },
      onmessage: null,
    },
    Blob,
    URL: {
      createObjectURL: () => 'blob:pyodide-verified',
      revokeObjectURL: () => {},
    },
    importScripts: () => {},
    loadPyodide: async () => mockPyodide,
    fetch: async (url: string, init?: Record<string, unknown>) => {
      fetchedRequests.push({ url, init });
      if (url.endsWith('/pyodide.js')) {
        return {
          ok: true,
          status: 200,
          text: async () => '// mock pyodide',
        };
      }
      return {
        ok: options?.bundleOk ?? true,
        status: options?.bundleOk === false ? 404 : 200,
        json: async () => ({
          files: {
            'sapphire/code_gen/transpiler.py': '# mock',
          },
        }),
      };
    },
  };

  const script = fs.readFileSync(WORKER_PATH, 'utf-8');
  vm.runInNewContext(script, sandbox);

  const selfObj = sandbox.self as {
    onmessage: (event: { data: Record<string, unknown> }) => Promise<void>;
  };

  return {
    send: (data: Record<string, unknown>) => selfObj.onmessage({ data }),
    messages,
    writtenFiles,
    globalsMap,
    installedPackages,
    fetchedRequests,
  };
}

describe('playground-worker.js', () => {
  it('verifies Pyodide bootstrap script with Subresource Integrity', async () => {
    const harness = createWorkerHarness();
    await harness.send({ type: 'init', bundleUrl: '/bundle.json' });
    const pyodideReq = harness.fetchedRequests.find((r) =>
      r.url.endsWith('/pyodide.js'),
    );
    expect(pyodideReq).toBeDefined();
    expect(pyodideReq?.init?.integrity).toMatch(/^sha384-[A-Za-z0-9+/=]+$/);
    expect(pyodideReq?.init?.mode).toBe('cors');
  });

  it('pins antlr4-python3-runtime to match pyproject.toml', async () => {
    const pyproject = fs.readFileSync(
      path.resolve(__dirname, '../../../pyproject.toml'),
      'utf-8',
    );
    const match = pyproject.match(/"(antlr4-python3-runtime[^"]+)"/);
    expect(match).not.toBeNull();
    const expectedSpec = match![1];

    const harness = createWorkerHarness();
    await harness.send({ type: 'init', bundleUrl: '/bundle.json' });
    expect(harness.installedPackages).toContain(expectedSpec);
  });
  it('posts error when run is invoked before init', async () => {
    const harness = createWorkerHarness();
    await harness.send({ type: 'run', source: 'func main() {}' });
    expect(harness.messages).toEqual([
      { type: 'error', error: 'Pyodide is not initialized yet.' },
    ]);
  });

  it('initializes Pyodide, mounts bundle files, and runs Sapphire source', async () => {
    const harness = createWorkerHarness();
    await harness.send({ type: 'init', bundleUrl: '/bundle.json' });
    expect(harness.writtenFiles['/sapphire/sapphire/code_gen/transpiler.py']).toBe(
      '# mock',
    );
    expect(harness.messages.at(-1)).toEqual({ type: 'ready' });

    await harness.send({ type: 'run', source: 'func main() { print("hi"); }' });
    expect(harness.globalsMap.get('_sapphire_source')).toBe(
      'func main() { print("hi"); }',
    );
    expect(harness.messages.at(-1)).toEqual({
      type: 'result',
      ok: true,
      stdout: 'hello\n',
      stderr: '',
      pythonCode: 'print("hello")',
      luaCode: 'print("hello")',
    });
  });

  it('posts error when compiler bundle fetch fails', async () => {
    const harness = createWorkerHarness({ bundleOk: false });
    await harness.send({ type: 'init', bundleUrl: '/missing.json' });
    expect(harness.messages.at(-1)).toEqual({
      type: 'error',
      error: 'Failed to fetch compiler bundle (404)',
    });
  });

  it('echoes request id on result and error messages when provided', async () => {
    const harness = createWorkerHarness();
    await harness.send({ type: 'run', id: 7, source: 'func main() {}' });
    expect(harness.messages.at(-1)).toEqual({
      type: 'error',
      id: 7,
      error: 'Pyodide is not initialized yet.',
    });

    await harness.send({ type: 'init', bundleUrl: '/bundle.json' });
    await harness.send({ type: 'run', id: 8, source: 'func main() {}' });
    expect(harness.messages.at(-1)).toEqual({
      type: 'result',
      id: 8,
      ok: true,
      stdout: 'hello\n',
      stderr: '',
      pythonCode: 'print("hello")',
      luaCode: 'print("hello")',
    });
  });

  it('retries initialization cleanly after fetch failure and deduplicates subsequent init calls', async () => {
    let bundleFetchCalls = 0;
    const messages: Array<Record<string, unknown>> = [];
    const sandbox: Record<string, unknown> = {
      self: {
        postMessage: (msg: Record<string, unknown>) => messages.push(msg),
        onmessage: null,
      },
      Blob,
      URL: {
        createObjectURL: () => 'blob:pyodide-verified',
        revokeObjectURL: () => {},
      },
      importScripts: () => {},
      loadPyodide: async () => ({
        loadPackage: async () => {},
        pyimport: () => ({ install: async () => {} }),
        FS: { mkdirTree: () => {}, writeFile: () => {} },
        globals: { set: () => {} },
        runPythonAsync: async () => undefined,
      }),
      fetch: async (url: string) => {
        if (url.endsWith('/pyodide.js')) {
          return { ok: true, status: 200, text: async () => '// mock pyodide' };
        }
        bundleFetchCalls += 1;
        if (bundleFetchCalls === 1) {
          return { ok: false, status: 503, json: async () => ({ files: {} }) };
        }
        return { ok: true, status: 200, json: async () => ({ files: {} }) };
      },
    };
    const script = fs.readFileSync(WORKER_PATH, 'utf-8');
    vm.runInNewContext(script, sandbox);
    const send = (data: Record<string, unknown>) =>
      (sandbox.self as { onmessage: (e: { data: Record<string, unknown> }) => Promise<void> }).onmessage({ data });

    await send({ type: 'init', bundleUrl: '/bundle.json' });
    expect(messages.at(-1)).toEqual({
      type: 'error',
      error: 'Failed to fetch compiler bundle (503)',
    });

    await send({ type: 'init', bundleUrl: '/bundle.json' });
    expect(messages.at(-1)).toEqual({ type: 'ready' });
    expect(bundleFetchCalls).toBe(2);

    // Second init after ready must not re-fetch bundle
    await send({ type: 'init', bundleUrl: '/bundle.json' });
    expect(bundleFetchCalls).toBe(2);
    expect(messages.at(-1)).toEqual({ type: 'ready' });
  });
});
