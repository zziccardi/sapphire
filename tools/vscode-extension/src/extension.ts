import * as path from 'path';
import * as vscode from 'vscode';
import {
  LanguageClient,
  LanguageClientOptions,
  ServerOptions,
  Executable
} from 'vscode-languageclient/node';

let client: LanguageClient | undefined;
let disposed = false;
let lifecycleQueue: Promise<void> = Promise.resolve();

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

function stopCurrentClient(): Promise<void> {
  const activeClient = client;
  client = undefined;
  if (!activeClient) {
    return Promise.resolve();
  }
  return Promise.resolve(activeClient.stop()).catch(() => undefined);
}

function startClient(
  watcher: vscode.FileSystemWatcher,
  outputChannel: vscode.LogOutputChannel
): void {
  if (disposed) {
    return;
  }
  const config = vscode.workspace.getConfiguration('sapphire');
  const rawLspPath = config.get<string>('lsp.path', 'sapphire');
  const lspPath = rawLspPath.trim() || 'sapphire';
  const rawLspArgs = config.get<string[]>('lsp.args', ['lsp']);
  const lspArgs =
    Array.isArray(rawLspArgs) && rawLspArgs.length > 0 ? rawLspArgs : ['lsp'];
  const cwd = resolveServerCwd();

  const executable: Executable = {
    command: lspPath,
    args: lspArgs,
    options: cwd ? { cwd } : undefined
  };

  const serverOptions: ServerOptions = {
    run: executable,
    debug: executable
  };

  const clientOptions: LanguageClientOptions = {
    documentSelector: [
      { scheme: 'file', language: 'sapphire' },
      { scheme: 'untitled', language: 'sapphire' }
    ],
    outputChannel,
    synchronize: {
      fileEvents: watcher
    }
  };

  const newClient = new LanguageClient(
    'sapphireLanguageServer',
    'Sapphire Language Server',
    serverOptions,
    clientOptions
  );
  client = newClient;

  newClient.start().catch((error: unknown) => {
    if (client === newClient) {
      client = undefined;
    }
    const msg = error instanceof Error ? error.message : String(error);
    const invocation = `${lspPath} ${lspArgs.join(' ')}`.trim();
    vscode.window.showErrorMessage(
      `Failed to start Sapphire Language Server ('${invocation}'): ${msg}. Please ensure '${lspPath}' is installed on your system PATH or configure 'sapphire.lsp.path' in VS Code settings.`
    );
  });

  outputChannel.appendLine(
    'Sapphire Language Support extension is now active!'
  );
}

export function activate(context: vscode.ExtensionContext) {
  disposed = false;
  lifecycleQueue = Promise.resolve();
  const watcher = vscode.workspace.createFileSystemWatcher('**/*.sp');
  const outputChannel = vscode.window.createOutputChannel(
    'Sapphire Language Server',
    { log: true }
  );
  const configDisposable = vscode.workspace.onDidChangeConfiguration((e) => {
    if (
      e.affectsConfiguration('sapphire.lsp.path') ||
      e.affectsConfiguration('sapphire.lsp.args')
    ) {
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

export function deactivate(): Thenable<void> | undefined {
  disposed = true;
  if (!client) {
    return undefined;
  }
  lifecycleQueue = lifecycleQueue.then(() => stopCurrentClient());
  return lifecycleQueue;
}
