// @ts-check
/**
 * Dedicated Web Worker that boots Pyodide v0.27.5 with Subresource Integrity,
 * mounts the bundled Sapphire compiler into the virtual filesystem, and
 * compiles + executes Sapphire playground snippets off the main thread.
 *
 * @typedef {{
 *   loadPackage(name: string): Promise<void>;
 *   pyimport(name: string): { install(pkg: string): Promise<void> };
 *   FS: {
 *     mkdirTree(path: string): void;
 *     writeFile(path: string, data: string, opts: { encoding: string }): void;
 *   };
 *   globals: { set(name: string, value: unknown): void };
 *   runPythonAsync(code: string): Promise<string>;
 * }} PyodideInstance
 *
 * @typedef {{
 *   type: 'init';
 *   id?: number | string;
 *   bundleUrl: string;
 * } | {
 *   type: 'run';
 *   id?: number | string;
 *   source: string;
 * }} WorkerRequest
 */

/* global importScripts, loadPyodide */
/** @type {PyodideInstance | null} */
let pyodide = null;
/** @type {Promise<void> | null} */
let initPromise = null;

const PYODIDE_BASE_URL = 'https://cdn.jsdelivr.net/pyodide/v0.27.5/full/';
const PYODIDE_JS_URL = `${PYODIDE_BASE_URL}pyodide.js`;
const PYODIDE_JS_SRI = 'sha384-rm4QcPMX69sqmX2kWiJa3BF02sgdJkVyATWkw5NHAxBUAvmLXhToWZYaP2wCcyEe';

/** @returns {Promise<void>} */
async function loadVerifiedPyodideScript() {
  const resp = await fetch(PYODIDE_JS_URL, {
    integrity: PYODIDE_JS_SRI,
    mode: 'cors',
    credentials: 'omit',
  });
  if (!resp.ok) {
    throw new Error(`Failed to fetch Pyodide script (${resp.status})`);
  }
  const source = await resp.text();
  const blobUrl = URL.createObjectURL(new Blob([source], { type: 'text/javascript' }));
  try {
    importScripts(blobUrl);
  } finally {
    URL.revokeObjectURL(blobUrl);
  }
}

/**
 * @param {string} bundleUrl
 * @returns {Promise<void>}
 */
async function initPyodide(bundleUrl) {
  if (initPromise) return initPromise;
  initPromise = (async () => {
    try {
      self.postMessage({ type: 'status', message: 'Loading Pyodide WebAssembly runtime...' });
      await loadVerifiedPyodideScript();
      const loadPy = /** @type {(opts: { indexURL: string }) => Promise<PyodideInstance>} */ (
        /** @type {any} */ (globalThis).loadPyodide
      );
      const py = await loadPy({
        indexURL: PYODIDE_BASE_URL,
      });
      pyodide = py;

      self.postMessage({ type: 'status', message: 'Installing antlr4-python3-runtime...' });
      await py.loadPackage('micropip');
      const micropip = py.pyimport('micropip');
      await micropip.install('antlr4-python3-runtime>=4.13.0,<4.14.0');

      self.postMessage({ type: 'status', message: 'Mounting Sapphire compiler...' });
      const resp = await fetch(bundleUrl);
      if (!resp.ok) {
        throw new Error(`Failed to fetch compiler bundle (${resp.status})`);
      }
      const bundle = await resp.json();

      for (const [relPath, content] of Object.entries(bundle.files)) {
        const fullPath = `/sapphire/${relPath}`;
        const dir = fullPath.slice(0, fullPath.lastIndexOf('/'));
        py.FS.mkdirTree(dir);
        py.FS.writeFile(fullPath, String(content), { encoding: 'utf8' });
      }

      await py.runPythonAsync(`
import os, sys
# Mirror sapphire/cli/sapphire.py:_prepare_exec_env(): expose /sapphire
# (compiler), /sapphire/sapphire (lib.*), and /sapphire/sapphire/lib (std.*).
# Never add /sapphire/sapphire/lib/std directly so Python's math/os/time are
# not shadowed.
for _p in ('/sapphire/sapphire/lib', '/sapphire/sapphire', '/sapphire'):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.chdir('/sapphire')
from sapphire.code_gen.transpiler import transpile_file
`);

      self.postMessage({ type: 'ready' });
    } catch (err) {
      initPromise = null;
      pyodide = null;
      throw err;
    }
  })();
  return initPromise;
}

/**
 * @param {string} source
 * @returns {Promise<Record<string, unknown>>}
 */
async function compileAndRun(source) {
  if (!pyodide) {
    throw new Error('Pyodide is not initialized yet.');
  }
  pyodide.globals.set('_sapphire_source', source);
  const rawJson = await pyodide.runPythonAsync(`
import contextlib, importlib, io, json, os, sys, traceback
from sapphire.code_gen.transpiler import transpile_file

with open('/sapphire/playground.sp', 'w', encoding='utf-8') as f:
    f.write(_sapphire_source)

stdout_buf = io.StringIO()
stderr_buf = io.StringIO()
python_code = ''
lua_code = ''
ok = True

try:
    transpile_file('/sapphire/playground.sp', '/sapphire/out.py', target='python', quiet=True, raise_on_error=True, use_runtime_module=False)
    with open('/sapphire/out.py', 'r', encoding='utf-8') as f:
        python_code = f.read()
except Exception as exc:
    ok = False
    stderr_buf.write(f"Compilation Error (Python target):\\n{exc}\\n")

try:
    transpile_file('/sapphire/playground.sp', '/sapphire/out.lua', target='lua', quiet=True, raise_on_error=True, use_runtime_module=False)
    with open('/sapphire/out.lua', 'r', encoding='utf-8') as f:
        lua_code = f.read()
except Exception as exc:
    if ok:
        stderr_buf.write(f"Lua Transpilation Warning:\\n{exc}\\n")

if ok and python_code:
    importlib.invalidate_caches()
    _testing_mod = sys.modules.get('std.testing')
    if _testing_mod is not None and hasattr(_testing_mod, '_active_context'):
        _testing_mod._active_context = None
    exec_ns = {'__name__': '__main__', '__file__': '/sapphire/out.py'}
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        try:
            exec(compile(python_code, '/sapphire/out.py', 'exec'), exec_ns)
        except SystemExit as exc:
            code = exc.code
            if code not in (None, 0):
                ok = False
                if isinstance(code, str):
                    stderr_buf.write(f"{code}\\n")
                else:
                    stderr_buf.write(f"Process exited with code {code}\\n")
        except Exception:
            ok = False
            traceback.print_exc(file=stderr_buf)

json.dumps({
    'ok': ok,
    'stdout': stdout_buf.getvalue(),
    'stderr': stderr_buf.getvalue(),
    'pythonCode': python_code,
    'luaCode': lua_code,
})
`);
  return JSON.parse(rawJson);
}

self.onmessage = async (event) => {
  const data = event.data;
  const idField = data && data.id !== undefined ? { id: data.id } : {};
  try {
    if (data.type === 'init') {
      await initPyodide(data.bundleUrl);
    } else if (data.type === 'run') {
      const result = await compileAndRun(data.source);
      self.postMessage({ type: 'result', ...idField, ...result });
    }
  } catch (err) {
    self.postMessage({
      type: 'error',
      ...idField,
      error: err instanceof Error ? err.message : String(err),
    });
  }
};
