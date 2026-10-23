const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(require('node:path').join(__dirname, '../bootstrap.js'), 'utf8');
const collection = key => ({ id: 1, key, libraryID: 1, name: key, version: 0 });

async function selection(pane) {
  const context = vm.createContext({ Zotero: {
    getActiveZoteroPane: () => pane,
    Libraries: { userLibraryID: 1, get: id => id === 1, getAll: () => [{ getDataLoaded: () => true }] },
    Promise: { delay: () => new Promise(() => {}) },
    logError: error => { throw error; }
  }});
  vm.runInContext(source, context);
  const endpoint = vm.runInContext('new (createBridge("test").Endpoint)()', context);
  const [status, , body] = await endpoint.init({
    method: 'POST', headers: { 'x-codex-zotero-token': '__CODEX_BRIDGE_TOKEN__' },
    data: { action: 'selection.get', input: {} }
  });
  assert.equal(status, 200);
  return JSON.parse(body).result;
}

test('Zotero 10 returns every selected collection without using the singular getter', async () => {
  for (const keys of [[], ['A'], ['A', 'B']]) {
    const result = await selection({
      getSelectedItems: () => [],
      getSelectedCollections: () => keys.map(collection),
      getSelectedCollection: () => { throw new Error('Removed singular getter'); }
    });
    assert.deepEqual(result.collections.map(value => value.key), keys);
    assert.equal(result.collection?.key ?? null, keys.length === 1 ? keys[0] : null);
  }
});

test('Zotero 9 falls back to the singular getter', async () => {
  for (const selected of [false, collection('A')]) {
    const result = await selection({ getSelectedItems: () => [], getSelectedCollection: () => selected });
    assert.equal(result.collections.length, selected ? 1 : 0);
    assert.equal(result.collection?.key ?? null, selected ? 'A' : null);
  }
});

test('selection is empty when no Zotero pane is active', async () => {
  assert.deepEqual(await selection(null), { items: [], collection: null, collections: [] });
});
