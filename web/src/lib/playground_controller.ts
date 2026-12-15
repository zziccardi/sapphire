import { buildShareHash, extractCodeFromHash } from './playground_share';
import { highlightSapphireToHtml } from './sapphire_highlight';

export interface PlaygroundPreset {
  slug: string;
  title: string;
  source: string;
}

export interface WorkerMessage {
  type: string;
  id?: number;
  message?: string;
  ok?: boolean;
  stdout?: string;
  stderr?: string;
  pythonCode?: string;
  luaCode?: string;
  error?: string;
}

export interface InitialPlaygroundState {
  source: string;
  presetSlug: string;
}

/**
 * Resolves initial playground source and preset selection from `#code=` or
 * `?sample=`. Unknown `?sample=<slug>` values fall back cleanly to the first
 * preset rather than leaving the dropdown on the hidden empty option.
 */
export function resolveInitialPlaygroundState(
  presets: PlaygroundPreset[],
  hash: string,
  search: string,
  fallbackSource = '',
): InitialPlaygroundState {
  const defaultPreset = presets[0] ?? null;
  const sharedCode = extractCodeFromHash(hash);
  if (sharedCode !== null) {
    const matchingPreset = presets.find((p) => p.source === sharedCode);
    return {
      source: sharedCode,
      presetSlug: matchingPreset ? matchingPreset.slug : '',
    };
  }

  const params = new URLSearchParams(search);
  const sampleSlug = params.get('sample');
  if (sampleSlug) {
    const match = presets.find((p) => p.slug === sampleSlug);
    if (match) {
      return { source: match.source, presetSlug: match.slug };
    }
  }

  if (defaultPreset) {
    return { source: defaultPreset.source, presetSlug: defaultPreset.slug };
  }
  return { source: fallbackSource, presetSlug: '' };
}

/**
 * Inserts two-space indentation at the current selection range.
 */
export function applyTabIndent(
  value: string,
  selectionStart: number,
  selectionEnd: number,
): { value: string; cursor: number } {
  const nextValue = `${value.slice(0, selectionStart)}  ${value.slice(selectionEnd)}`;
  return { value: nextValue, cursor: selectionStart + 2 };
}

/**
 * Returns the updated preset dropdown value after an editor mutation, clearing
 * the active preset to `''` ("Custom snippet") whenever the text diverges.
 */
export function resolvePresetAfterEdit(
  presets: PlaygroundPreset[],
  currentSlug: string,
  editorValue: string,
): string {
  if (!currentSlug) return '';
  const current = presets.find((p) => p.slug === currentSlug);
  if (current && editorValue !== current.source) {
    return '';
  }
  return currentSlug;
}

export interface WorkerLike {
  onerror: ((event: { message?: string }) => void) | null;
  onmessage: ((event: { data: WorkerMessage }) => void) | null;
  postMessage: (msg: Record<string, unknown>) => void;
  terminate: () => void;
}

export interface PlaygroundElements {
  editor: {
    value: string;
    selectionStart: number;
    selectionEnd: number;
    scrollTop: number;
    scrollLeft: number;
    blur: () => void;
  } | null;
  presetSelect: { value: string } | null;
  highlightPre: { scrollTop: number; scrollLeft: number } | null;
  highlightCode: { innerHTML: string } | null;
  runBtn: { disabled: boolean; title: string } | null;
  shareLabel: { textContent: string | null } | null;
  statusDot: { className: string } | null;
  statusText: { textContent: string | null } | null;
  outOutput: { textContent: string | null } | null;
  outPython: { textContent: string | null } | null;
  outLua: { textContent: string | null } | null;
}

export interface PlaygroundEnv {
  workerUrl: string | null;
  bundleUrl: string;
  createWorker: (url: string) => WorkerLike;
  writeClipboard: (text: string) => Promise<void>;
  replaceUrl: (url: string) => void;
  getOriginAndPath: () => { origin: string; pathname: string };
  setTimer: (fn: () => void, ms: number) => number;
  clearTimer: (id: number) => void;
}

export function createPlaygroundController(
  presets: PlaygroundPreset[],
  els: PlaygroundElements,
  env: PlaygroundEnv,
) {
  let worker: WorkerLike | null = null;
  let isWorkerReady = false;
  let runSeq = 0;
  let shareResetTimer: number | null = null;

  function syncHighlight() {
    if (!els.editor || !els.highlightCode) return;
    els.highlightCode.innerHTML = highlightSapphireToHtml(els.editor.value);
  }

  function syncScroll() {
    if (!els.editor || !els.highlightPre) return;
    els.highlightPre.scrollTop = els.editor.scrollTop;
    els.highlightPre.scrollLeft = els.editor.scrollLeft;
  }

  function syncPresetSelection() {
    if (!els.editor || !els.presetSelect) return;
    els.presetSelect.value = resolvePresetAfterEdit(
      presets,
      els.presetSelect.value,
      els.editor.value,
    );
  }

  function initFromLocation(hash: string, search: string) {
    if (!els.editor) return;
    const initial = resolveInitialPlaygroundState(
      presets,
      hash,
      search,
      els.editor.value,
    );
    els.editor.value = initial.source;
    if (els.presetSelect) {
      els.presetSelect.value = initial.presetSlug;
    }
    syncHighlight();
  }

  function handleEditorInput() {
    syncHighlight();
    syncScroll();
    syncPresetSelection();
  }

  function handleEditorKeydown(key: string): boolean {
    if (!els.editor) return false;
    if (key === 'Tab') {
      const next = applyTabIndent(
        els.editor.value,
        els.editor.selectionStart,
        els.editor.selectionEnd,
      );
      els.editor.value = next.value;
      els.editor.selectionStart = els.editor.selectionEnd = next.cursor;
      syncHighlight();
      syncScroll();
      syncPresetSelection();
      return true;
    }
    if (key === 'Escape') {
      els.editor.blur();
      return false;
    }
    return false;
  }

  function flashShareLabel(text: string) {
    if (!els.shareLabel) return;
    els.shareLabel.textContent = text;
    if (shareResetTimer !== null) env.clearTimer(shareResetTimer);
    shareResetTimer = env.setTimer(() => {
      if (els.shareLabel) els.shareLabel.textContent = 'Share';
      shareResetTimer = null;
    }, 2000);
  }

  async function handleShare(): Promise<void> {
    if (!els.editor) return;
    const hash = buildShareHash(els.editor.value);
    if (hash === null) {
      flashShareLabel('Too large');
      return;
    }
    const { origin, pathname } = env.getOriginAndPath();
    const shareUrl = `${origin}${pathname}${hash}`;
    env.replaceUrl(shareUrl);
    try {
      await env.writeClipboard(shareUrl);
      flashShareLabel('Copied!');
    } catch {
      flashShareLabel('URL updated');
    }
  }

  function runCode() {
    if (!worker || !isWorkerReady || !els.editor || !els.runBtn || !els.outOutput) return;
    const seq = ++runSeq;
    els.runBtn.disabled = true;
    if (els.statusText) els.statusText.textContent = 'Compiling & running...';
    if (els.statusDot) els.statusDot.className = 'h-2 w-2 rounded-full bg-sky-400 animate-pulse';
    els.outOutput.textContent = 'Running...';
    worker.postMessage({ type: 'run', id: seq, source: els.editor.value });
  }

  function handlePresetChange() {
    if (!els.presetSelect || !els.editor) return;
    const match = presets.find((p) => p.slug === els.presetSelect!.value);
    if (!match) return;
    els.editor.value = match.source;
    syncHighlight();
    syncScroll();
    const { pathname } = env.getOriginAndPath();
    const nextUrl = `${pathname}?sample=${encodeURIComponent(match.slug)}`;
    env.replaceUrl(nextUrl);
    if (isWorkerReady) {
      runCode();
    }
  }

  function spawnWorker() {
    if (!env.workerUrl) return;
    if (worker) {
      worker.terminate();
    }
    runSeq += 1;
    isWorkerReady = false;
    if (els.runBtn) els.runBtn.disabled = true;
    if (els.statusText) els.statusText.textContent = 'Initializing WebAssembly...';
    if (els.statusDot) els.statusDot.className = 'h-2 w-2 rounded-full bg-amber-400';

    const w = env.createWorker(env.workerUrl);
    worker = w;

    w.onerror = (event) => {
      if (worker !== w) return;
      isWorkerReady = false;
      if (els.runBtn) els.runBtn.disabled = true;
      if (els.statusText) els.statusText.textContent = 'Worker crashed';
      if (els.statusDot) els.statusDot.className = 'h-2 w-2 rounded-full bg-rose-500';
      if (els.outOutput) {
        els.outOutput.textContent = event?.message || 'Playground worker crashed unexpectedly.';
      }
    };

    w.onmessage = (event) => {
      if (worker !== w) return;
      const msg = event.data;
      if (msg.type === 'status') {
        if (els.statusText && msg.message) els.statusText.textContent = msg.message;
      } else if (msg.type === 'ready') {
        isWorkerReady = true;
        if (els.statusText) els.statusText.textContent = 'Ready (Pyodide Wasm)';
        if (els.statusDot) els.statusDot.className = 'h-2 w-2 rounded-full bg-emerald-400';
        if (els.runBtn) els.runBtn.disabled = false;
        runCode();
      } else if (msg.type === 'result') {
        if (msg.id !== undefined && msg.id !== runSeq) return;
        if (els.runBtn) els.runBtn.disabled = !isWorkerReady;
        if (els.statusText) {
          els.statusText.textContent = msg.ok
            ? 'Execution succeeded'
            : 'Compilation / runtime error';
        }
        if (els.statusDot) {
          els.statusDot.className = msg.ok
            ? 'h-2 w-2 rounded-full bg-emerald-400'
            : 'h-2 w-2 rounded-full bg-rose-500';
        }
        if (els.outOutput) {
          const combined = [msg.stdout, msg.stderr].filter(Boolean).join('\n');
          els.outOutput.textContent = combined || '(Program exited with no output)';
        }
        if (els.outPython) els.outPython.textContent = msg.pythonCode || '// No Python output';
        if (els.outLua) els.outLua.textContent = msg.luaCode || '-- No Lua output';
      } else if (msg.type === 'error') {
        if (msg.id !== undefined && msg.id !== runSeq) return;
        if (els.runBtn) els.runBtn.disabled = !isWorkerReady;
        if (els.statusText) {
          els.statusText.textContent = isWorkerReady ? 'Worker error' : 'Initialization failed';
        }
        if (els.statusDot) els.statusDot.className = 'h-2 w-2 rounded-full bg-rose-500';
        if (els.outOutput) els.outOutput.textContent = msg.error || 'Unknown worker error.';
      }
    };

    w.postMessage({ type: 'init', bundleUrl: env.bundleUrl });
  }

  function handleRestart() {
    if (els.outOutput) els.outOutput.textContent = 'Restarting WebAssembly runtime...';
    spawnWorker();
  }

  return {
    initFromLocation,
    syncHighlight,
    syncScroll,
    handleEditorInput,
    handleEditorKeydown,
    handleShare,
    handlePresetChange,
    handleRestart,
    runCode,
    spawnWorker,
    getState: () => ({ isWorkerReady, runSeq, worker }),
  };
}
