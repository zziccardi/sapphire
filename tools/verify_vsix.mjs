#!/usr/bin/env node
/**
 * Smoke-tests an unpacked VS Code extension (`.vsix`) directory to verify that
 * `vscode-languageclient` is bundled inside the archive and `out/extension.js`
 * loads cleanly exporting `activate` and `deactivate`.
 *
 * Usage: node tools/verify_vsix.mjs <unpacked-extension-dir>
 */

import fs from 'node:fs';
import Module from 'node:module';
import path from 'node:path';

const rawRoot = process.argv[2];
if (!rawRoot) {
  console.error('Usage: node tools/verify_vsix.mjs <unpacked-extension-dir>');
  process.exit(2);
}
const root = path.resolve(rawRoot);

const extEntry = path.join(root, 'out', 'extension.js');
const lcPkg = path.join(root, 'node_modules', 'vscode-languageclient', 'package.json');
if (!fs.existsSync(lcPkg)) {
  throw new Error('vscode-languageclient is missing from packaged .vsix archive');
}

const extRequire = Module.createRequire(extEntry);
const resolved = extRequire.resolve('vscode-languageclient/node');
if (!resolved.startsWith(path.join(root, 'node_modules') + path.sep)) {
  throw new Error(`vscode-languageclient/node resolved outside unpacked .vsix: ${resolved}`);
}

const origLoad = Module._load;
const vscodeStub = new Proxy(
  {},
  {
    get(_target, prop) {
      if (prop === '__esModule') return true;
      return class {};
    },
  },
);
Module._load = function patchedLoad(request, parent, isMain) {
  if (request === 'vscode') return vscodeStub;
  return origLoad.apply(this, [request, parent, isMain]);
};

const ext = extRequire(extEntry);
if (typeof ext.activate !== 'function' || typeof ext.deactivate !== 'function') {
  throw new Error('Packaged out/extension.js missing activate/deactivate exports');
}
console.log('VSIX smoke check passed:', resolved);
