import assert from 'node:assert/strict';
import Module, { createRequire } from 'node:module';
import { beforeEach, describe, it } from 'node:test';
import { mockState } from './mock-state.mjs';
import * as vscodeMock from './mocks/vscode.mjs';
import * as lcMock from './mocks/vscode-languageclient.mjs';

const require = createRequire(import.meta.url);

// Verify real CommonJS resolution of vscode-languageclient/node works without mocks.
const resolvedLanguageClientNode = require.resolve('vscode-languageclient/node');

// Intercept CommonJS require('vscode') and require('vscode-languageclient/node')
// when loading the compiled CommonJS extension bundle.
const origLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === 'vscode') {
    return vscodeMock;
  }
  if (request === 'vscode-languageclient/node') {
    return lcMock;
  }
  return origLoad.call(this, request, parent, isMain);
};

const { activate, buildLove2DCommand, deactivate, quoteShellArg } = require('../out/extension.js');

describe('extension.ts', () => {
  beforeEach(() => {
    mockState.reset();
  });

  it('resolves vscode-languageclient/node under real Node CommonJS', () => {
    assert.ok(resolvedLanguageClientNode.endsWith('lib/node/main.js'));
  });

  it('should handle deactivate with no active client', async () => {
    await deactivate();
    assert.equal(mockState.stopCalled, false);
  });

  it('should activate for single-file .sp without workspace folders', () => {
    mockState.activeTextEditor = {
      document: { uri: { scheme: 'file', fsPath: '/tmp/hello.sp' } },
    };
    activate({ subscriptions: [] });
    assert.equal(mockState.lastErrorMessage, '');
    assert.notEqual(mockState.clientInstance, null);
    assert.equal(mockState.clientInstance.serverOptions.run.options.cwd, '/tmp');
  });

  it('should activate with undefined cwd when no workspace or active file exists', () => {
    mockState.workspaceFolders = [];
    activate({ subscriptions: [] });
    assert.equal(mockState.lastErrorMessage, '');
    assert.notEqual(mockState.clientInstance, null);
    assert.equal(mockState.clientInstance.serverOptions.run.options, undefined);
  });

  it('should activate successfully with default sapphire CLI setting and register watcher', () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    const context = { subscriptions: [] };
    activate(context);
    assert.notEqual(mockState.clientInstance, null);
    assert.equal(mockState.clientInstance.serverOptions.run.command, 'sapphire');
    assert.deepEqual(mockState.clientInstance.serverOptions.run.args, ['lsp']);
    assert.equal(mockState.startCalled, true);
    assert.equal(context.subscriptions.length, 4);
    assert.equal(
      context.subscriptions[0],
      mockState.clientInstance.clientOptions.synchronize.fileEvents,
    );
    assert.equal(context.subscriptions[1], mockState.outputChannel);
    assert.equal(mockState.clientInstance.clientOptions.outputChannel, mockState.outputChannel);
    assert.deepEqual(mockState.outputLines, ['Sapphire Language Support extension is now active!']);
  });

  it('should activate successfully with custom executable path', () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    mockState.config['lsp.path'] = '/usr/local/bin/sapphire';
    activate({ subscriptions: [] });
    assert.notEqual(mockState.clientInstance, null);
    assert.equal(mockState.clientInstance.serverOptions.run.command, '/usr/local/bin/sapphire');
    assert.deepEqual(mockState.clientInstance.serverOptions.run.args, ['lsp']);
  });

  it('should clear client and show error message if LanguageClient fails to start', async () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    mockState.startShouldFail = true;
    activate({ subscriptions: [] });
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.equal(
      mockState.lastErrorMessage,
      "Failed to start Sapphire Language Server ('sapphire lsp'): Start failed mock. Please ensure 'sapphire' is installed on your system PATH or configure 'sapphire.lsp.path' in VS Code settings.",
    );
    await deactivate();
    assert.equal(mockState.stopCalled, false);
  });

  it('should format Error rejections as well as string rejections on start failure', async () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    mockState.startError = new Error('ENOENT spawn sapphire');
    activate({ subscriptions: [] });
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.ok(mockState.lastErrorMessage.includes('ENOENT spawn sapphire'));
  });

  it('should restart client when sapphire.lsp.path or sapphire.lsp.args changes and ignore unrelated configs', async () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    activate({ subscriptions: [] });
    const initialChannel = mockState.outputChannel;

    // Unrelated config change must NOT restart
    for (const listener of mockState.configListeners) {
      listener({ affectsConfiguration: (k) => k === 'editor.tabSize' });
    }
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.equal(mockState.stopCount, 0);

    // lsp.path change restarts
    mockState.config['lsp.path'] = '/custom/sapphire';
    for (const listener of mockState.configListeners) {
      listener({ affectsConfiguration: (k) => k === 'sapphire.lsp.path' });
    }
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.equal(mockState.stopCount, 1);
    assert.equal(mockState.clientInstance.serverOptions.run.command, '/custom/sapphire');
    assert.equal(mockState.clientInstance.clientOptions.outputChannel, initialChannel);

    // lsp.args change restarts
    mockState.config['lsp.args'] = ['lsp', '--stdio'];
    for (const listener of mockState.configListeners) {
      listener({ affectsConfiguration: (k) => k === 'sapphire.lsp.args' });
    }
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.equal(mockState.stopCount, 2);
    assert.deepEqual(mockState.clientInstance.serverOptions.run.args, ['lsp', '--stdio']);
  });

  it('should handle deactivate with active client', async () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    activate({ subscriptions: [] });
    const res = deactivate();
    assert.notEqual(res, undefined);
    await res;
    assert.equal(mockState.stopCalled, true);
    await deactivate();
    assert.equal(mockState.stopCount, 1);
  });

  it('should await in-flight async stop when deactivate runs mid-restart (race fix)', async () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    activate({ subscriptions: [] });

    let releaseStop;
    let stopResolved = false;
    mockState.stopGate = new Promise((resolve) => {
      releaseStop = () => {
        stopResolved = true;
        resolve();
      };
    });

    mockState.config['lsp.path'] = '/later/sapphire';
    for (const listener of mockState.configListeners) {
      listener({ affectsConfiguration: (k) => k === 'sapphire.lsp.path' });
    }
    // Let the restart enter stopCurrentClient() (clearing `client` while stop() is still pending)
    await new Promise((resolve) => setTimeout(resolve, 10));
    assert.equal(stopResolved, false);

    // deactivate() MUST wait for the in-flight stop rather than returning undefined early
    let deactivateFinished = false;
    const stopPromise = Promise.resolve(deactivate()).then(() => {
      deactivateFinished = true;
    });
    await new Promise((resolve) => setTimeout(resolve, 10));
    assert.equal(deactivateFinished, false);

    releaseStop();
    await stopPromise;
    assert.equal(deactivateFinished, true);
    // Must not spawn an orphaned client after deactivate
    assert.equal(mockState.clientInstance.serverOptions.run.command, 'sapphire');
  });

  it('should survive stop() rejections, rapid restarts, non-file editors, and repeated activate()', async () => {
    mockState.workspaceFolders = [];
    mockState.activeTextEditor = {
      document: { uri: { scheme: 'untitled', fsPath: '/ignored.sp' } },
    };
    activate({ subscriptions: [] });
    assert.equal(mockState.clientInstance.serverOptions.run.options, undefined);

    // Stop rejection should not poison lifecycleQueue
    mockState.stopShouldFail = true;
    mockState.config['lsp.path'] = '/first/sapphire';
    for (const listener of mockState.configListeners) {
      listener({ affectsConfiguration: (k) => k === 'sapphire.lsp.path' });
    }
    mockState.config['lsp.path'] = '/second/sapphire';
    for (const listener of mockState.configListeners) {
      listener({ affectsConfiguration: (k) => k === 'sapphire.lsp.path' });
    }
    await new Promise((resolve) => setTimeout(resolve, 25));
    assert.equal(mockState.clientInstance.serverOptions.run.command, '/second/sapphire');

    // Repeated activate resets state cleanly
    mockState.stopShouldFail = false;
    activate({ subscriptions: [] });
    assert.ok(mockState.startCount >= 3);
    await deactivate();
  });

  it('should fall back to sapphire on empty/whitespace lsp.path, support untitled buffers, and honor lsp.args', () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    mockState.config['lsp.path'] = '   ';
    mockState.config['lsp.args'] = ['run', 'sapphire', 'lsp'];
    activate({ subscriptions: [] });
    assert.equal(mockState.clientInstance.serverOptions.run.command, 'sapphire');
    assert.deepEqual(mockState.clientInstance.serverOptions.run.args, ['run', 'sapphire', 'lsp']);
    assert.deepEqual(mockState.clientInstance.clientOptions.documentSelector, [
      { scheme: 'file', language: 'sapphire' },
      { scheme: 'untitled', language: 'sapphire' },
    ]);
  });

  it('language-configuration.json omits single-quote pairs and guards double quotes', () => {
    const langCfg = require('../language-configuration.json');
    const autoOpens = langCfg.autoClosingPairs.map((p) => p.open);
    assert.ok(!autoOpens.includes("'"));
    const quotePair = langCfg.autoClosingPairs.find((p) => p.open === '"');
    assert.deepEqual(quotePair.notIn, ['string', 'comment']);
    const surroundOpens = langCfg.surroundingPairs.map((p) => p[0]);
    assert.ok(!surroundOpens.includes("'"));
  });

  it('buildLove2DCommand preserves wrapper prefix args and quotes paths with spaces', () => {
    assert.equal(quoteShellArg('/simple/path.sp'), '/simple/path.sp');
    assert.equal(quoteShellArg('/my game/main.sp'), '"/my game/main.sp"');
    assert.equal(
      buildLove2DCommand('sapphire', ['lsp'], '/work/game.sp'),
      'sapphire run /work/game.sp -t love2d --dev',
    );
    assert.equal(
      buildLove2DCommand('pipenv', ['run', 'sapphire', 'lsp'], '/my games/hero.sp'),
      'pipenv run sapphire run "/my games/hero.sp" -t love2d --dev',
    );
  });

  it('sapphire.runLove2D saves dirty .sp files and launches hot-reload terminal', async () => {
    let saved = false;
    mockState.activeTextEditor = {
      document: {
        uri: { scheme: 'file', fsPath: '/games/dungeon/main.sp' },
        isDirty: true,
        async save() {
          saved = true;
          return true;
        },
      },
    };
    activate({ subscriptions: [] });
    const handler = mockState.registeredCommands['sapphire.runLove2D'];
    assert.equal(typeof handler, 'function');
    await handler();
    assert.equal(saved, true);
    assert.equal(mockState.createdTerminals.length, 1);
    const term = mockState.createdTerminals[0];
    assert.equal(term.options.name, 'Sapphire Love2D');
    assert.equal(term.options.cwd, '/games/dungeon');
    assert.equal(term.shown, true);
    assert.deepEqual(term.sent, [
      { text: 'sapphire run /games/dungeon/main.sp -t love2d --dev', addNewLine: true },
    ]);
  });

  it('sapphire.runLove2D shows error when no saved .sp editor is active', async () => {
    mockState.activeTextEditor = {
      document: { uri: { scheme: 'file', fsPath: '/games/notes.md' }, isDirty: false },
    };
    activate({ subscriptions: [] });
    await mockState.registeredCommands['sapphire.runLove2D']();
    assert.equal(mockState.createdTerminals.length, 0);
    assert.equal(
      mockState.lastErrorMessage,
      'Open a saved Sapphire (.sp) file to run with Love2D.',
    );
  });
});
