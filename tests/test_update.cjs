const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(require('node:path').join(__dirname, '../bootstrap.js'), 'utf8');
const OWN_ID = 'zotero-codex-bridge@juandodyk.local';
const XPI = '/repo/build/zotero-codex-bridge-0.2.4.xpi';

function compare(a, b) {
  let [x, y] = [a, b].map(v => v.split('.').map(Number));
  for (let i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
  return 0;
}

function bridge({ addon = { id: OWN_ID, version: '0.2.4' }, exists = true } = {}) {
  let state = { cancelled: false, installed: false };
  let install = {
    state: 3, addon,
    cancel() { state.cancelled = true; },
    async install() { state.installed = true; }
  };
  let context = vm.createContext({
    Zotero: {
      Libraries: { getAll: () => [] },
      Promise: { delay: async () => {} },
      File: { pathToFile: () => ({ exists: () => exists }) },
      logError: () => {}
    },
    ChromeUtils: { importESModule: () => ({
      AddonManager: { STATE_DOWNLOADED: 3, getInstallForFile: async () => install }
    })},
    Services: { vc: { compare } }
  });
  vm.runInContext(source, context);
  let endpoint = vm.runInContext(`new (createBridge("0.2.3", "${OWN_ID}", "test-token").Endpoint)()`, context);
  async function call(input) {
    let [, , body] = await endpoint.init({
      method: 'POST', headers: { 'x-codex-zotero-token': 'test-token' },
      data: { action: 'bridge.update', input }
    });
    await new Promise(resolve => setImmediate(resolve));
    return JSON.parse(body);
  }
  return { call, state };
}

test('installs a newer build of this plugin', async () => {
  let { call, state } = bridge();
  let response = await call({ path: XPI });
  assert.equal(response.ok, true);
  assert.equal(response.result.toVersion, '0.2.4');
  assert.equal(state.installed, true);
});

test('refuses an XPI for another plugin', async () => {
  let { call, state } = bridge({ addon: { id: 'evil@example.com', version: '9.0.0' } });
  let response = await call({ path: XPI });
  assert.match(response.error.message, /not this plugin/);
  assert.equal(state.installed, false);
  assert.equal(state.cancelled, true);
});

test('refuses a downgrade', async () => {
  let { call, state } = bridge({ addon: { id: OWN_ID, version: '0.2.2' } });
  assert.match((await call({ path: XPI })).error.message, /downgrade/);
  assert.equal(state.installed, false);
});

test('reinstalls the same version only when asked', async () => {
  let same = { id: OWN_ID, version: '0.2.3' };
  assert.match((await bridge({ addon: same }).call({ path: XPI })).error.message, /already installed/);
  let { call, state } = bridge({ addon: same });
  assert.equal((await call({ path: XPI, allowSameVersion: true })).ok, true);
  assert.equal(state.installed, true);
});

test('refuses paths that are not a bridge XPI', async () => {
  for (let path of ['relative/zotero-codex-bridge-1.xpi', '/tmp/other.xpi', '/tmp/zotero-codex-bridge-1.zip']) {
    assert.match((await bridge().call({ path })).error.message, /absolute path/);
  }
  assert.match((await bridge({ exists: false }).call({ path: XPI })).error.message, /not found/);
});
