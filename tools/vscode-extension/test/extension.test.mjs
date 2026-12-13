import { describe, it, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import Module, { createRequire } from 'node:module';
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

const { activate, deactivate } = require('../out/extension.js');

describe('extension.ts', () => {
  beforeEach(() => {
    mockState.reset();
  });

  it('resolves vscode-languageclient/node under real Node CommonJS', () => {
    assert.ok(resolvedLanguageClientNode.endsWith('lib/node/main.js'));
  });

  it('should handle deactivate with no active client', () => {
    const res = deactivate();
    assert.equal(res, undefined);
  });

  it('should activate for single-file .sp without workspace folders', () => {
    mockState.activeTextEditor = {
      document: { uri: { scheme: 'file', fsPath: '/tmp/hello.sp' } }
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
    assert.equal(context.subscriptions.length, 3);
    assert.equal(
      context.subscriptions[0],
      mockState.clientInstance.clientOptions.synchronize.fileEvents
    );
    assert.equal(context.subscriptions[1], mockState.outputChannel);
    assert.equal(
      mockState.clientInstance.clientOptions.outputChannel,
      mockState.outputChannel
    );
    assert.deepEqual(mockState.outputLines, [
      'Sapphire Language Support extension is now active!'
    ]);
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
    // Wait for the start promise rejection to handle
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.equal(
      mockState.lastErrorMessage,
      "Failed to start Sapphire Language Server ('sapphire lsp'): Start failed mock. Please ensure 'sapphire' is installed on your system PATH or configure 'sapphire.lsp.path' in VS Code settings."
    );
    assert.equal(deactivate(), undefined);
  });

  it('should restart client when sapphire.lsp.path configuration changes', async () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    activate({ subscriptions: [] });
    const initialChannel = mockState.outputChannel;
    mockState.config['lsp.path'] = '/custom/sapphire';
    for (const listener of mockState.configListeners) {
      listener({ affectsConfiguration: (k) => k === 'sapphire.lsp.path' });
    }
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.equal(mockState.stopCalled, true);
    assert.equal(mockState.clientInstance.serverOptions.run.command, '/custom/sapphire');
    assert.equal(mockState.clientInstance.clientOptions.outputChannel, initialChannel);
  });

  it('should handle deactivate with active client', async () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    activate({ subscriptions: [] });
    const res = deactivate();
    assert.notEqual(res, undefined);
    await res;
    assert.equal(mockState.stopCalled, true);
    assert.equal(deactivate(), undefined);
  });

  it('should not spawn an orphaned client if deactivate runs during config restart', async () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    activate({ subscriptions: [] });
    mockState.config['lsp.path'] = '/later/sapphire';
    for (const listener of mockState.configListeners) {
      listener({ affectsConfiguration: (k) => k === 'sapphire.lsp.path' });
    }
    const stopPromise = deactivate();
    if (stopPromise) {
      await stopPromise;
    }
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.equal(mockState.clientInstance.serverOptions.run.command, 'sapphire');
    assert.equal(deactivate(), undefined);
  });

  it('should fall back to sapphire on empty/whitespace lsp.path, support untitled buffers, and honor lsp.args', () => {
    mockState.workspaceFolders = [{ uri: { fsPath: '/mock/workspace' } }];
    mockState.config['lsp.path'] = '   ';
    mockState.config['lsp.args'] = ['run', 'sapphire', 'lsp'];
    activate({ subscriptions: [] });
    assert.equal(mockState.clientInstance.serverOptions.run.command, 'sapphire');
    assert.deepEqual(mockState.clientInstance.serverOptions.run.args, [
      'run',
      'sapphire',
      'lsp'
    ]);
    assert.deepEqual(mockState.clientInstance.clientOptions.documentSelector, [
      { scheme: 'file', language: 'sapphire' },
      { scheme: 'untitled', language: 'sapphire' }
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
});
