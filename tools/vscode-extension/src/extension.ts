import * as path from 'path';
import * as vscode from 'vscode';
import {
  LanguageClient,
  LanguageClientOptions,
  ServerOptions,
  Executable
} from 'vscode-languageclient/node';

let client: LanguageClient | undefined;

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

function startClient(
  watcher: vscode.FileSystemWatcher,
  outputChannel: vscode.OutputChannel
): void {
  const config = vscode.workspace.getConfiguration('sapphire');
  const lspPath = config.get<string>('lsp.path', 'sapphire');
  const cwd = resolveServerCwd();

  const executable: Executable = {
    command: lspPath,
    args: ['lsp'],
    options: cwd ? { cwd } : undefined
  };

  const serverOptions: ServerOptions = {
    run: executable,
    debug: executable
  };

  const clientOptions: LanguageClientOptions = {
    documentSelector: [{ scheme: 'file', language: 'sapphire' }],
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
    vscode.window.showErrorMessage(
      `Failed to start Sapphire Language Server ('${lspPath} lsp'): ${msg}. Please ensure '${lspPath}' is installed on your system PATH or configure 'sapphire.lsp.path' in VS Code settings.`
    );
  });

  outputChannel.appendLine(
    'Sapphire Language Support extension is now active!'
  );
}

export function activate(context: vscode.ExtensionContext) {
  const watcher = vscode.workspace.createFileSystemWatcher('**/*.sp');
  const outputChannel = vscode.window.createOutputChannel(
    'Sapphire Language Server'
  );
  const configDisposable = vscode.workspace.onDidChangeConfiguration((e) => {
    if (e.affectsConfiguration('sapphire.lsp.path')) {
      const prev = client;
      client = undefined;
      const restart = () => startClient(watcher, outputChannel);
      if (prev) {
        Promise.resolve(prev.stop()).finally(restart);
      } else {
        restart();
      }
    }
  });

  if (context && Array.isArray(context.subscriptions)) {
    context.subscriptions.push(watcher, outputChannel, configDisposable);
  }

  startClient(watcher, outputChannel);
}

export function deactivate(): Thenable<void> | undefined {
  if (!client) {
    return undefined;
  }
  const activeClient = client;
  client = undefined;
  return activeClient.stop();
}
