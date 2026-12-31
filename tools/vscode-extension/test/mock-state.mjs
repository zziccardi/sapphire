export const mockState = {
  workspaceFolders: undefined,
  activeTextEditor: undefined,
  configListeners: [],
  config: {
    'lsp.path': 'sapphire',
  },
  lastErrorMessage: '',
  clientInstance: null,
  startCalled: false,
  stopCalled: false,
  startCount: 0,
  stopCount: 0,
  startShouldFail: false,
  startError: null,
  stopShouldFail: false,
  stopDelayMs: 0,
  stopGate: null,
  outputChannel: null,
  outputLines: [],
  registeredCommands: {},
  createdTerminals: [],
  reset() {
    this.workspaceFolders = undefined;
    this.activeTextEditor = undefined;
    this.configListeners = [];
    this.config = {
      'lsp.path': 'sapphire',
    };
    this.lastErrorMessage = '';
    this.clientInstance = null;
    this.startCalled = false;
    this.stopCalled = false;
    this.startCount = 0;
    this.stopCount = 0;
    this.startShouldFail = false;
    this.startError = null;
    this.stopShouldFail = false;
    this.stopDelayMs = 0;
    this.stopGate = null;
    this.outputChannel = null;
    this.outputLines = [];
    this.registeredCommands = {};
    this.createdTerminals = [];
  },
};
