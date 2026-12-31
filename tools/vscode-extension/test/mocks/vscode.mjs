import { mockState } from '../mock-state.mjs';

export const workspace = {
  getConfiguration: () => ({
    get: (key, defaultValue) =>
      mockState.config[key] !== undefined ? mockState.config[key] : defaultValue,
  }),
  createFileSystemWatcher: () => ({}),
  onDidChangeConfiguration: (listener) => {
    mockState.configListeners.push(listener);
    return { dispose: () => {} };
  },
  get workspaceFolders() {
    return mockState.workspaceFolders;
  },
};

export const commands = {
  registerCommand: (id, callback) => {
    mockState.registeredCommands[id] = callback;
    return { dispose: () => {} };
  },
};

export const window = {
  get activeTextEditor() {
    return mockState.activeTextEditor;
  },
  showErrorMessage: (msg) => {
    mockState.lastErrorMessage = msg;
  },
  createTerminal: (options) => {
    const term = {
      options,
      shown: false,
      sent: [],
      show(preserveFocus) {
        this.shown = true;
        this.preserveFocus = preserveFocus;
      },
      sendText(text, addNewLine) {
        this.sent.push({ text, addNewLine });
      },
      dispose: () => {},
    };
    mockState.createdTerminals.push(term);
    return term;
  },
  createOutputChannel: (name) => {
    const channel = {
      name,
      appendLine: (line) => {
        mockState.outputLines.push(line);
      },
      dispose: () => {},
    };
    mockState.outputChannel = channel;
    return channel;
  },
};
