import { describe, expect, it } from 'vitest';
import {
  applyTabIndent,
  createPlaygroundController,
  type PlaygroundElements,
  type PlaygroundPreset,
  resolveInitialPlaygroundState,
  type WorkerLike,
} from './playground_controller';
import { buildShareHash } from './playground_share';

const PRESETS: PlaygroundPreset[] = [
  { slug: 'overview', title: 'Overview', source: 'func main() { print("one"); }\n' },
  { slug: 'arena', title: 'Arena', source: 'func main() { print("two"); }\n' },
];

function makeHarness() {
  let blurred = false;
  let replacedUrl = '';
  let clipboardText = '';
  let clipboardFail = false;
  const workers: Array<
    WorkerLike & { posted: Array<Record<string, unknown>>; terminated: boolean }
  > = [];
  const timers = new Map<number, () => void>();
  let nextTimerId = 1;

  const els: PlaygroundElements = {
    editor: {
      value: PRESETS[0].source,
      selectionStart: 0,
      selectionEnd: 0,
      scrollTop: 12,
      scrollLeft: 4,
      blur: () => {
        blurred = true;
      },
    },
    presetSelect: { value: '' },
    highlightPre: { scrollTop: 0, scrollLeft: 0 },
    highlightCode: { innerHTML: '' },
    runBtn: { disabled: true, title: '' },
    shareLabel: { textContent: 'Share' },
    statusDot: { className: '' },
    statusText: { textContent: '' },
    outOutput: { textContent: '' },
    outPython: { textContent: '' },
    outLua: { textContent: '' },
  };

  const controller = createPlaygroundController(PRESETS, els, {
    workerUrl: '/playground-worker.js',
    bundleUrl: 'https://sapphire-lang.org/sapphire-compiler.json',
    createWorker: () => {
      const w: WorkerLike & { posted: Array<Record<string, unknown>>; terminated: boolean } = {
        onerror: null,
        onmessage: null,
        posted: [],
        terminated: false,
        postMessage: (msg) => w.posted.push(msg),
        terminate: () => {
          w.terminated = true;
        },
      };
      workers.push(w);
      return w;
    },
    writeClipboard: async (text) => {
      if (clipboardFail) throw new Error('denied');
      clipboardText = text;
    },
    replaceUrl: (url) => {
      replacedUrl = url;
    },
    getOriginAndPath: () => ({ origin: 'https://sapphire-lang.org', pathname: '/playground' }),
    setTimer: (fn) => {
      const id = nextTimerId++;
      timers.set(id, fn);
      return id;
    },
    clearTimer: (id) => {
      timers.delete(id);
    },
  });

  return {
    controller,
    els,
    workers,
    timers,
    getBlurred: () => blurred,
    getReplacedUrl: () => replacedUrl,
    getClipboardText: () => clipboardText,
    setClipboardFail: (v: boolean) => {
      clipboardFail = v;
    },
  };
}

describe('playground_controller', () => {
  it('resolves #code=, valid ?sample=, unknown ?sample= fallback, and default preset', () => {
    const hash = buildShareHash('func custom() {}')!;
    expect(resolveInitialPlaygroundState(PRESETS, hash, '?sample=arena')).toEqual({
      source: 'func custom() {}',
      presetSlug: '',
    });

    const matchingHash = buildShareHash(PRESETS[1].source)!;
    expect(resolveInitialPlaygroundState(PRESETS, matchingHash, '')).toEqual({
      source: PRESETS[1].source,
      presetSlug: 'arena',
    });

    expect(resolveInitialPlaygroundState(PRESETS, '', '?sample=arena')).toEqual({
      source: PRESETS[1].source,
      presetSlug: 'arena',
    });

    // Unknown ?sample= must fall back cleanly to default preset (not hidden "")
    expect(resolveInitialPlaygroundState(PRESETS, '', '?sample=does-not-exist')).toEqual({
      source: PRESETS[0].source,
      presetSlug: 'overview',
    });
  });

  it('inserts 2-space Tab indent and resets preset dropdown to custom snippet', () => {
    expect(applyTabIndent('func main() {}', 5, 5)).toEqual({
      value: 'func   main() {}',
      cursor: 7,
    });

    const h = makeHarness();
    h.controller.initFromLocation('', '');
    expect(h.els.presetSelect!.value).toBe('overview');

    const prevented = h.controller.handleEditorKeydown('Tab');
    expect(prevented).toBe(true);
    expect(h.els.editor!.value.startsWith('  func main')).toBe(true);
    expect(h.els.presetSelect!.value).toBe('');

    expect(h.controller.handleEditorKeydown('Escape')).toBe(false);
    expect(h.getBlurred()).toBe(true);
  });

  it('handles share URL copy, clipboard failure fallback, and oversized snippets', async () => {
    const h = makeHarness();
    h.controller.initFromLocation('', '');
    await h.controller.handleShare();
    expect(h.getReplacedUrl()).toContain('#code=');
    expect(h.getClipboardText()).toBe(h.getReplacedUrl());
    expect(h.els.shareLabel!.textContent).toBe('Copied!');

    // Timer resets label back to Share
    for (const cb of h.timers.values()) cb();
    expect(h.els.shareLabel!.textContent).toBe('Share');

    h.setClipboardFail(true);
    await h.controller.handleShare();
    expect(h.els.shareLabel!.textContent).toBe('URL updated');

    h.els.editor!.value = 'a'.repeat(50_000);
    await h.controller.handleShare();
    expect(h.els.shareLabel!.textContent).toBe('Too large');
  });

  it('manages worker lifecycle, stale response dropping, crashes, and restarts', () => {
    const h = makeHarness();
    h.controller.initFromLocation('', '');
    h.controller.spawnWorker();
    expect(h.workers).toHaveLength(1);
    const w1 = h.workers[0];
    expect(w1.posted[0]).toEqual({
      type: 'init',
      bundleUrl: 'https://sapphire-lang.org/sapphire-compiler.json',
    });

    w1.onmessage?.({ data: { type: 'status', message: 'Loading Pyodide...' } });
    expect(h.els.statusText!.textContent).toBe('Loading Pyodide...');

    // Ready triggers initial auto-run
    w1.onmessage?.({ data: { type: 'ready' } });
    expect(h.controller.getState().isWorkerReady).toBe(true);
    expect(w1.posted).toHaveLength(2);
    const firstRunId = w1.posted[1].id as number;

    // Trigger second run; stale result from first run must be ignored
    h.els.presetSelect!.value = 'arena';
    h.controller.handlePresetChange();
    const secondRunId = w1.posted[2].id as number;
    expect(secondRunId).toBe(firstRunId + 1);

    w1.onmessage?.({
      data: { type: 'result', id: firstRunId, ok: true, stdout: 'STALE' },
    });
    expect(h.els.outOutput!.textContent).toBe('Running...');

    w1.onmessage?.({
      data: {
        type: 'result',
        id: secondRunId,
        ok: true,
        stdout: 'two\n',
        pythonCode: 'py()',
        luaCode: 'lua()',
      },
    });
    expect(h.els.outOutput!.textContent).toBe('two\n');
    expect(h.els.outPython!.textContent).toBe('py()');
    expect(h.els.outLua!.textContent).toBe('lua()');

    // Crash and restart terminates old worker and drops late messages from old worker
    w1.onerror?.({ message: 'OOM' });
    expect(h.els.statusText!.textContent).toBe('Worker crashed');
    expect(h.els.outOutput!.textContent).toBe('OOM');

    h.controller.handleRestart();
    expect(w1.terminated).toBe(true);
    expect(h.workers).toHaveLength(2);
    w1.onmessage?.({ data: { type: 'ready' } });
    expect(h.controller.getState().isWorkerReady).toBe(false);
  });
});
