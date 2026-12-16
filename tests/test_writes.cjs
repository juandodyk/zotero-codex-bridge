const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(require('node:path').join(__dirname, '../bootstrap.js'), 'utf8');

function fakeItem(key, { failSave = false } = {}) {
  let item = {
    id: key.charCodeAt(0), key, libraryID: 1, version: 0, itemType: 'report',
    fields: {}, saved: {}, reloaded: false,
    toJSON() { return { key, ...this.saved }; },
    setField(field, value) { this.fields[field] = value; },
    async saveTx() {
      if (failSave) throw new Error('disk full');
      Object.assign(this.saved, this.fields);
    },
    async reload() { this.fields = {}; this.reloaded = true; }
  };
  return item;
}

function bridge({ items = {}, selected = [] } = {}) {
  let trashed = [];
  let context = vm.createContext({ Zotero: {
    getActiveZoteroPane: () => ({ getSelectedItems: () => selected }),
    Libraries: { userLibraryID: 1, get: id => id === 1, getAll: () => [{ getDataLoaded: () => true }] },
    Promise: { delay: () => new Promise(() => {}) },
    Items: {
      getByLibraryAndKeyAsync: async (libraryID, key) => items[key] || false,
      trashTx: async ids => { trashed.push(...ids); }
    },
    ItemTypes: { getID: type => type === 'report' ? 1 : false },
    ItemFields: { getID: field => ['title', 'date'].includes(field) ? 1 : false },
    logError: () => {}
  }});
  vm.runInContext(source, context);
  let endpoint = vm.runInContext('new (createBridge("test", undefined, "test-token").Endpoint)()', context);
  async function call(action, input) {
    let [, , body] = await endpoint.init({
      method: 'POST', headers: { 'x-codex-zotero-token': 'test-token' },
      data: { action, input }
    });
    return JSON.parse(body);
  }
  return { call, trashed };
}

test('trash without refs refuses a multi-item selection', async () => {
  let { call, trashed } = bridge({ selected: [fakeItem('A'), fakeItem('B')] });
  let response = await call('items.trash', {});
  assert.equal(response.ok, false);
  assert.match(response.error.message, /exactly one selected item; found 2/);
  assert.deepEqual(trashed, []);
});

test('trash without refs trashes a single selected item', async () => {
  let { call, trashed } = bridge({ selected: [fakeItem('A')] });
  assert.equal((await call('items.trash', {})).ok, true);
  assert.deepEqual(trashed, ['A'.charCodeAt(0)]);
});

test('batch update with an invalid entry saves nothing', async () => {
  let items = { A: fakeItem('A'), B: fakeItem('B') };
  let { call } = bridge({ items });
  let response = await call('items.update', { updates: [
    { item: { key: 'A' }, patch: { fields: { title: 'New' } } },
    { item: { key: 'B' }, patch: { fields: { bogus: 'x' } } }
  ]});
  assert.equal(response.ok, false);
  assert.match(response.error.message, /Update 1 is invalid; no items were changed/);
  assert.deepEqual(items.A.saved, {});
});

test('batch update names saved items when a later save fails', async () => {
  let items = { A: fakeItem('A'), B: fakeItem('B', { failSave: true }) };
  let { call } = bridge({ items });
  let response = await call('items.update', { updates: [
    { item: { key: 'A' }, patch: { fields: { title: 'New' } } },
    { item: { key: 'B' }, patch: { fields: { title: 'Other' } } }
  ]});
  assert.equal(response.ok, false);
  assert.match(response.error.message, /Update 1 \(item B\) failed after 1 item\(s\) were saved \[A\]: disk full/);
  assert.equal(items.A.saved.title, 'New');
  assert.equal(items.B.reloaded, true);
});
