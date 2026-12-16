const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(require('node:path').join(__dirname, '../bootstrap.js'), 'utf8');

// A library whose item data finishes loading when finish() is called.
function loadingLibrary() {
  let loaded = false;
  let finish;
  let promise = new Promise(resolve => { finish = () => { loaded = true; resolve(); }; });
  return {
    library: {
      getDataLoaded: type => type === 'collection' || loaded,
      waitForDataLoad: () => promise
    },
    finish
  };
}

function bridge(library, { delay = () => new Promise(() => {}) } = {}) {
  let context = vm.createContext({ Zotero: {
    version: '10.0.5',
    getActiveZoteroPane: () => ({ getSelectedItems: () => [], getSelectedCollections: () => [] }),
    Libraries: { userLibraryID: 1, getAll: () => [library] },
    Promise: { delay },
    logError: () => {}
  }});
  vm.runInContext(source, context);
  let endpoint = vm.runInContext('new (createBridge("test", undefined, "test-token").Endpoint)()', context);
  return async (action) => {
    let [status, , body] = await endpoint.init({
      method: 'POST', headers: { 'x-codex-zotero-token': 'test-token' },
      data: { action, input: {} }
    });
    return { status, body: JSON.parse(body) };
  };
}

test('status answers immediately and reports that data is still loading', async () => {
  let { library } = loadingLibrary();
  let response = await bridge(library)('status');
  assert.equal(response.status, 200);
  assert.equal(response.body.result.ready, false);
});

test('requests wait until item data has loaded', async () => {
  let { library, finish } = loadingLibrary();
  let pending = bridge(library)('selection.get');
  let settled = false;
  pending.then(() => { settled = true; });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(settled, false);
  finish();
  let response = await pending;
  assert.equal(response.status, 200);
  assert.equal(response.body.ok, true);
});

test('requests fail with 503 if loading outlasts the cap', async () => {
  let { library } = loadingLibrary();
  let response = await bridge(library, { delay: async () => {} })('selection.get');
  assert.equal(response.status, 503);
  assert.equal(response.body.error.code, 'not_ready');
});

test('a release loads the local token and authenticates only with that token', async () => {
  const token = 'a'.repeat(64);
  const endpoints = {};
  const context = vm.createContext({
    Zotero: {
      debug: () => {},
      Server: { Endpoints: endpoints }
    },
    Services: { dirsvc: { get: () => ({ path: '/home/test' }) } },
    Components: { interfaces: { nsIFile: {} } },
    PathUtils: { join: (...parts) => parts.join('/') },
    IOUtils: { readUTF8: async file => {
      assert.equal(file, '/home/test/.codex/zotero-bridge-token');
      return token + '\n';
    } }
  });
  vm.runInContext(source, context);
  await vm.runInContext('startup({ version: "test" })', context);
  const endpoint = new endpoints['/codex/v1']();
  const request = value => endpoint.init({
    method: 'POST', headers: { 'x-codex-zotero-token': value }
  });
  assert.equal((await request('__CODEX_BRIDGE_TOKEN__'))[0], 401);
  assert.equal((await request(token))[0], 400); // Authentication passed; action required.

  vm.runInContext('shutdown()', context);
  context.IOUtils.readUTF8 = async () => 'invalid';
  await vm.runInContext('startup({ version: "test" })', context);
  assert.equal(endpoints['/codex/v1'], undefined);
});
