/**
 * VS Code extension entry point for Sapphire language support.
 *
 * Manages the `sapphire lsp` language-client lifecycle and serializes
 * `activate()`, configuration-change restarts, and `deactivate()` onto a
 * single promise queue so overlapping stop/start calls never orphan a server.
 */

import * as path from 'node:path';
import * as vscode from 'vscode';
import {
  type Executable,
  LanguageClient,
  type LanguageClientOptions,
  type ServerOptions,
} from 'vscode-languageclient/node';

let client: LanguageClient | undefined;
let disposed = false;
let lifecycleQueue: Promise<void> = Promise.resolve();

/** Resolves the workspace root or active file directory for `sapphire lsp`. */
function resolveServerCwd(): string | undefined {
  const workspaceFolders = vscode.workspace.workspaceFolders;
  if (workspaceFolders && workspaceFolders.length > 0) {
    return workspaceFolders[0].uri.fsPath;
  }
  const activeUri = vscode.window.activeTextEditor?.document?.uri;
  if (activeUri && activeUri.scheme === 'file' && activeUri.fsPath) {
    return path.dirname(activeUri.fsPath);
  }
  return undefined;
}

/** Stops the currently tracked client, swallowing shutdown errors cleanly. */
function stopCurrentClient(): Promise<void> {
  const activeClient = client;
  client = undefined;
  if (!activeClient) {
    return Promise.resolve();
  }
  return Promise.resolve(activeClient.stop()).catch(() => undefined);
}

/** Instantiates and starts a new LanguageClient from current VS Code settings. */
function startClient(
  watcher: vscode.FileSystemWatcher,
  outputChannel: vscode.LogOutputChannel,
): void {
  if (disposed) {
    return;
  }
  const config = vscode.workspace.getConfiguration('sapphire');
  const rawLspPath = config.get<string>('lsp.path', 'sapphire');
  const lspPath = rawLspPath.trim() || 'sapphire';
  const rawLspArgs = config.get<string[]>('lsp.args', ['lsp']);
  const lspArgs = Array.isArray(rawLspArgs) && rawLspArgs.length > 0 ? rawLspArgs : ['lsp'];
  const cwd = resolveServerCwd();

  const executable: Executable = {
    command: lspPath,
    args: lspArgs,
    options: cwd ? { cwd } : undefined,
  };

  const serverOptions: ServerOptions = {
    run: executable,
    debug: executable,
  };

  const clientOptions: LanguageClientOptions = {
    documentSelector: [
      { scheme: 'file', language: 'sapphire' },
      { scheme: 'untitled', language: 'sapphire' },
    ],
    outputChannel,
    synchronize: {
      fileEvents: watcher,
    },
  };

  const newClient = new LanguageClient(
    'sapphireLanguageServer',
    'Sapphire Language Server',
    serverOptions,
    clientOptions,
  );
  client = newClient;

  newClient.start().catch((error: unknown) => {
    // Only clear `client` if another restart has not already replaced it.
    if (client === newClient) {
      client = undefined;
    }
    const msg = error instanceof Error ? error.message : String(error);
    const invocation = `${lspPath} ${lspArgs.join(' ')}`.trim();
    const guidance =
      `Please ensure '${lspPath}' is installed on your system PATH ` +
      "or configure 'sapphire.lsp.path' in VS Code settings.";
    vscode.window.showErrorMessage(
      `Failed to start Sapphire Language Server ('${invocation}'): ` + `${msg}. ${guidance}`,
    );
  });

  outputChannel.appendLine('Sapphire Language Support extension is now active!');
}

/** Activates the Sapphire extension and wires configuration-change restarts. */
export function activate(context: vscode.ExtensionContext): void {
  disposed = false;
  lifecycleQueue = Promise.resolve();
  const watcher = vscode.workspace.createFileSystemWatcher('**/*.sp');
  const outputChannel = vscode.window.createOutputChannel('Sapphire Language Server', {
    log: true,
  });
  const configDisposable = vscode.workspace.onDidChangeConfiguration((e) => {
    if (
      e.affectsConfiguration('sapphire.lsp.path') ||
      e.affectsConfiguration('sapphire.lsp.args')
    ) {
      // Serialize stop -> start onto `lifecycleQueue` so a concurrent
      // `deactivate()` waits for teardown and skips spawning a stale client.
      lifecycleQueue = lifecycleQueue
        .then(() => stopCurrentClient())
        .then(() => {
          if (!disposed) {
            startClient(watcher, outputChannel);
          }
        });
    }
  });

  if (context && Array.isArray(context.subscriptions)) {
    context.subscriptions.push(watcher, outputChannel, configDisposable);
  }

  startClient(watcher, outputChannel);
}

/** Stops any active or pending language client when VS Code deactivates. */
export function deactivate(): Thenable<void> | undefined {
  disposed = true;
  lifecycleQueue = lifecycleQueue.then(() => stopCurrentClient());
  return lifecycleQueue;
}
