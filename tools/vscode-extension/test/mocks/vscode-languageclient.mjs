import { mockState } from '../mock-state.mjs';

export class LanguageClient {
  constructor(id, name, serverOptions, clientOptions) {
    this.id = id;
    this.name = name;
    this.serverOptions = serverOptions;
    this.clientOptions = clientOptions;
    mockState.clientInstance = this;
  }

  start() {
    mockState.startCalled = true;
    mockState.startCount += 1;
    if (mockState.startError !== null) {
      return Promise.reject(mockState.startError);
    }
    if (mockState.startShouldFail) {
      return Promise.reject('Start failed mock');
    }
    return Promise.resolve();
  }

  stop() {
    mockState.stopCalled = true;
    mockState.stopCount += 1;
    const finish = () =>
      mockState.stopShouldFail
        ? Promise.reject(new Error('Stop failed mock'))
        : Promise.resolve();
    if (mockState.stopGate) {
      const gate = mockState.stopGate;
      mockState.stopGate = null;
      return gate.then(finish);
    }
    if (mockState.stopDelayMs > 0) {
      return new Promise((resolve) =>
        setTimeout(resolve, mockState.stopDelayMs)
      ).then(finish);
    }
    return finish();
  }
}
