const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(require('node:path').join(__dirname, '../bootstrap.js'), 'utf8');

function regular(key, children = [], libraryID = 1) {
  return {
    id: key.charCodeAt(0), key, libraryID, itemType: 'report', deleted: false,
    library: { name: 'My Library' },
    isRegularItem: () => true, isAttachment: () => false, isTopLevelItem: () => true,
    getAttachments: () => children.map(child => child.id),
    toJSON: () => ({ key })
  };
}

function attachment(key, filename, { stored = true, snapshot = false, present = true, title = 'Full Text PDF', renameResult = true } = {}) {
  let item = {
    id: 1000 + key.charCodeAt(0), key, libraryID: 1, itemType: 'attachment', deleted: false, parentKey: 'P',
    attachmentFilename: filename, title, changed: false, saved: 0, renamedTo: null,
    library: { name: 'My Library' },
    isRegularItem: () => false, isAttachment: () => true, isTopLevelItem: () => false,
    isStoredFileAttachment: () => stored, isSnapshotAttachment: () => snapshot,
    getField(field) { return field === 'title' ? this.title : ''; },
    async getFilePathAsync() { return present ? `/storage/${key}/${this.attachmentFilename}` : false; },
    async renameAttachmentFile(name, overwrite, unique) {
      assert.equal(overwrite, false);
      assert.equal(unique, true);
      if (renameResult !== true) return renameResult;
      this.attachmentFilename = name;
      this.renamedTo = name;
      return true;
    },
    setAutoAttachmentTitle() { this.title = 'PDF'; this.changed = true; },
    hasChanged() { return this.changed; },
    async saveTx() { this.saved++; this.changed = false; },
    toJSON: () => ({ key })
  };
  return item;
}

function bridge({ items = {}, selected = [], pane = true, bookmarks } = {}) {
  let byID = Object.fromEntries(Object.values(items).map(item => [item.id, item]));
  let selections = [];
  let current = selected;
  for (let item of Object.values(items)) {
    if (item.isAttachment()) item.parentItem = items.P;
  }
  let context = vm.createContext({ Zotero: {
    LosslessOCRBookmarks: bookmarks,
    getActiveZoteroPane: () => pane && {
      getSelectedItems: () => current,
      getSelectedCollections: () => [],
      async selectItems(ids, options) {
        selections.push({ ids: [...ids], options });
        current = ids.map(id => byID[id]).filter(item => item.key !== 'H');
        return true;
      }
    },
    getMainWindow: () => ({ focus() {} }),
    Libraries: {
      userLibraryID: 1,
      get: id => [1, 2].includes(id) && { name: 'My Library', editable: true, filesEditable: true },
      getAll: () => [{ getDataLoaded: () => true }]
    },
    Promise: { delay: () => new Promise(() => {}) },
    Items: {
      get: id => byID[id],
      getByLibraryAndKeyAsync: async (libraryID, key) => items[key] || false
    },
    Attachments: {
      getFileBaseNameFromItem: parent => `Lovelace - 1843 - ${parent.key}`,
      getCorrectFileExtension: () => 'pdf'
    },
    File: { getExtension: path => path.split('.').pop() },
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
  return { call, selections };
}

test('select shows the given items and reports which were selected', async () => {
  let items = { A: regular('A'), H: regular('H') };
  let { call, selections } = bridge({ items });
  let response = await call('items.select', { items: [{ key: 'A' }, { key: 'H' }], inLibraryRoot: true });
  assert.equal(response.ok, true);
  assert.deepEqual(response.result.selected, ['A']);
  assert.deepEqual(response.result.notSelected, ['H']);
  assert.deepEqual(selections[0].ids, [items.A.id, items.H.id]);
  assert.equal(selections[0].options.inLibraryRoot, true);
});

test('select requires refs, one library, and an open window', async () => {
  let items = { A: regular('A'), B: regular('B', [], 2) };
  assert.match((await bridge({ items }).call('items.select', {})).error.message, /requires item or items/);
  assert.match((await bridge({ items }).call('items.select', { items: [{ key: 'A' }, { key: 'B' }] })).error.message,
    /different libraries/);
  assert.match((await bridge({ items, pane: false }).call('items.select', { item: { key: 'A' } })).error.message,
    /No Zotero window/);
});

test('rename dry run plans names for a parent\'s stored files only', async () => {
  let pdf = attachment('F', 'download.pdf');
  let linked = attachment('L', 'mine.pdf', { stored: false });
  let snap = attachment('S', 'page.html', { snapshot: true });
  let items = { P: regular('P', [pdf, linked, snap]), F: pdf, L: linked, S: snap };
  let { call } = bridge({ items });
  let response = await call('attachments.rename', { items: [{ key: 'P' }], dryRun: true });
  assert.equal(response.ok, true);
  assert.equal(response.result.length, 1);
  assert.equal(response.result[0].status, 'planned');
  assert.equal(response.result[0].newName, 'Lovelace - 1843 - P.pdf');
  assert.equal(pdf.attachmentFilename, 'download.pdf');
});

test('rename renames the file and resets a filename-like title', async () => {
  let pdf = attachment('F', 'download.pdf', { title: 'download' });
  let items = { P: regular('P', [pdf]), F: pdf };
  let response = await bridge({ items }).call('attachments.rename', { items: [{ key: 'F' }] });
  assert.equal(response.result[0].status, 'renamed');
  assert.equal(pdf.renamedTo, 'Lovelace - 1843 - P.pdf');
  assert.equal(pdf.title, 'PDF');
  assert.equal(pdf.saved, 1);
});

test('rename uses the selection, skips linked files, and reports failures', async () => {
  let done = attachment('D', 'Lovelace - 1843 - P.pdf');
  let linked = attachment('L', 'mine.pdf', { stored: false });
  let clash = attachment('C', 'other.pdf', { renameResult: -1 });
  let missing = attachment('M', 'offline.pdf', { present: false, title: 'Full Text PDF' });
  let items = { P: regular('P'), D: done, L: linked, C: clash, M: missing };
  let response = await bridge({ items, selected: [done, linked, clash, missing] }).call('attachments.rename', {});
  let status = Object.fromEntries(response.result.map(entry => [entry.key, entry.status]));
  assert.deepEqual(status, { D: 'unchanged', L: 'skipped', C: 'failed', M: 'renamed' });
  assert.equal(missing.attachmentFilename, 'Lovelace - 1843 - P.pdf');
  assert.equal(missing.title, 'Full Text PDF');
});

test('rename rejects top-level attachments and notes before renaming anything', async () => {
  let pdf = attachment('F', 'download.pdf');
  let note = { ...regular('N'), isRegularItem: () => false, isAttachment: () => false };
  let items = { P: regular('P', [pdf]), F: pdf, N: note };
  let response = await bridge({ items }).call('attachments.rename', { items: [{ key: 'F' }, { key: 'N' }] });
  assert.match(response.error.message, /neither a regular item nor a child attachment/);
  assert.equal(pdf.renamedTo, null);
});

test('bookmark preview and apply delegate only resolved Zotero items', async () => {
  const items = { A: regular('A'), B: regular('B') };
  const runs = [];
  const bookmarks = { async run(resolved, options) {
    runs.push([resolved.map(item => item.key), options.apply, options.choices]);
    return resolved.map(item => ({ key: item.key, status: 'preview' }));
  } };
  const { call } = bridge({ items, selected: [items.B], bookmarks });
  assert.equal((await call('attachments.bookmark', {})).ok, true);
  const choices = [{ id: 1, level: 1 }];
  assert.equal((await call('attachments.bookmark', { items: [{ key: 'A' }], apply: true, choices })).ok, true);
  assert.deepEqual(runs.map(run => JSON.parse(JSON.stringify(run))), [
    [['B'], false, null], [['A'], true, choices]
  ]);
  assert.match((await call('attachments.bookmark', { apply: 'yes' })).error.message, /apply must be true or false/);
  assert.match((await bridge().call('attachments.bookmark', {})).error.message, /Enable Lossless OCR/);
});

test('bookmark refresh is opt-in and checks extension support', async () => {
  const item = regular('A');
  const { call } = bridge({ items: { A: item }, bookmarks: {
    supportsRefresh: true,
    async run(resolved, options) { return [resolved[0].key, options.refresh, options.apply]; }
  } });
  assert.deepEqual((await call('attachments.bookmark', { items: [{ key: 'A' }], refresh: true })).result,
    ['A', true, false]);
  assert.match((await call('attachments.bookmark', { refresh: 'yes' })).error.message, /refresh must be true or false/);
  const older = bridge({ bookmarks: { run() { throw new Error("Should not run"); } } });
  assert.match((await older.call('attachments.bookmark', { refresh: true })).error.message, /1.9.4/);
});
