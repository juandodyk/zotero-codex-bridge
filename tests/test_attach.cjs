const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(require('node:path').join(__dirname, '../bootstrap.js'), 'utf8');

function fakeItem(key, { itemType = 'report', deleted = false } = {}) {
  return {
    id: key.charCodeAt(0), key, libraryID: 1, version: 0, itemType, deleted,
    isRegularItem: () => !['attachment', 'note', 'annotation'].includes(itemType),
    toJSON() { return { key }; }
  };
}

function bridge({ items = {}, selected = [], failURL = null, filesEditable = true } = {}) {
  let trashed = [];
  let imports = [];
  let nextID = 100;
  let context = vm.createContext({ Zotero: {
    getActiveZoteroPane: () => ({ getSelectedItems: () => selected }),
    Libraries: {
      userLibraryID: 1,
      get: id => id === 1 && { name: 'My Library', editable: true, filesEditable },
      getAll: () => [{ getDataLoaded: () => true }]
    },
    Promise: { delay: () => new Promise(() => {}) },
    Items: {
      getByLibraryAndKeyAsync: async (libraryID, key) => items[key] || false,
      trashTx: async ids => { trashed.push(...ids); }
    },
    Attachments: {
      FIND_AVAILABLE_FILE_TYPES: ['application/pdf', 'application/epub+zip'],
      importFromURL: async options => {
        if (options.url === failURL) throw new Error('HTTP 403');
        imports.push(options);
        let attachment = fakeItem('Z', { itemType: 'attachment' });
        attachment.id = nextID++;
        return attachment;
      }
    },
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
  return { call, trashed, imports };
}

test('attach imports files under an existing item', async () => {
  let { call, imports } = bridge({ items: { A: fakeItem('A') } });
  let response = await call('item.attach', {
    item: { key: 'A' }, attachments: [{ url: 'https://example.edu/a.pdf' }]
  });
  assert.equal(response.ok, true);
  assert.equal(response.result.item.key, 'A');
  assert.equal(response.result.attachments.length, 1);
  assert.equal(imports[0].parentItemID, 'A'.charCodeAt(0));
});

test('attach without a ref uses the single selected item', async () => {
  let { call, imports } = bridge({ selected: [fakeItem('S')] });
  let response = await call('item.attach', { attachments: [{ url: 'https://example.edu/a.pdf' }] });
  assert.equal(response.ok, true);
  assert.equal(imports[0].parentItemID, 'S'.charCodeAt(0));
});

test('attach rejects non-regular, trashed, and empty requests', async () => {
  let items = { N: fakeItem('N', { itemType: 'note' }), D: fakeItem('D', { deleted: true }), A: fakeItem('A') };
  let { call, imports } = bridge({ items });
  let spec = [{ url: 'https://example.edu/a.pdf' }];
  assert.match((await call('item.attach', { item: { key: 'N' }, attachments: spec })).error.message, /regular parent/);
  assert.match((await call('item.attach', { item: { key: 'D' }, attachments: spec })).error.message, /in the Trash/);
  assert.match((await call('item.attach', { item: { key: 'A' }, attachments: [] })).error.message, /non-empty/);
  assert.match((await call('item.attach', { item: { key: 'A' }, attachments: [{}] })).error.message, /exactly one of/);
  assert.equal(imports.length, 0);
});

test('attach refuses libraries without file access', async () => {
  let { call } = bridge({ items: { A: fakeItem('A') }, filesEditable: false });
  let response = await call('item.attach', { item: { key: 'A' }, attachments: [{ url: 'https://example.edu/a.pdf' }] });
  assert.match(response.error.message, /Files cannot be added/);
});

test('a failed attachment trashes only the files added by the request', async () => {
  let { call, trashed } = bridge({ items: { A: fakeItem('A') }, failURL: 'https://example.edu/bad.pdf' });
  let response = await call('item.attach', { item: { key: 'A' }, attachments: [
    { url: 'https://example.edu/a.pdf' }, { url: 'https://example.edu/bad.pdf' }
  ]});
  assert.equal(response.ok, false);
  assert.match(response.error.message, /Attachment 1 failed; 1 attachment\(s\) added by this request were moved to Trash: HTTP 403/);
  assert.deepEqual(trashed, [100]);
});
