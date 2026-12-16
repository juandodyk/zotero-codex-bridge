const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(require('node:path').join(__dirname, '../bootstrap.js'), 'utf8');

// A small library: a paper with a PDF and a note, and a second paper.
function library() {
  let items = {};
  let make = (id, key, itemType, fields = {}, { parent = null, creators = [], dateModified = '2026-01-01' } = {}) => {
    let item = {
      id, key, itemType, libraryID: 1, deleted: false, dateModified, fields,
      parentKey: parent?.key || false,
      get parentItem() { return parent || false; },
      isRegularItem: () => !['attachment', 'note', 'annotation'].includes(itemType),
      getField(name) { return this.fields[name] || ''; },
      getDisplayTitle() { return this.fields.title || ''; },
      getCreators: () => creators,
      getAttachments: () => Object.values(items).filter(c => c.parentKey === key && c.itemType === 'attachment').map(c => c.id),
      getNotes: () => Object.values(items).filter(c => c.parentKey === key && c.itemType === 'note').map(c => c.id),
      numAttachments() { return this.getAttachments().length; },
      numNotes() { return this.getNotes().length; },
      toJSON() { return { key, version: 7, itemType, ...this.fields, tags: [], collections: [], relations: {} }; }
    };
    items[id] = item;
    return item;
  };
  let paper = make(1, 'PAPER111', 'journalArticle',
    { title: 'Trade and Wages', date: '2024', DOI: '10.1000/abc', abstractNote: 'Long abstract' },
    { creators: [{ lastName: 'Smith' }, { lastName: 'Jones' }, { lastName: 'Li' }, { lastName: 'Wu' }], dateModified: '2026-01-02' });
  make(2, 'PDF22222', 'attachment', { title: 'PDF', contentType: 'application/pdf', linkMode: 'imported_file', filename: 'p.pdf', charset: '' },
    { parent: paper, dateModified: '2026-03-01' });
  make(3, 'NOTE3333', 'note', { note: '<p>First&nbsp;line</p><p>' + 'x'.repeat(400) + '</p>' }, { parent: paper });
  make(4, 'OTHER444', 'book', { title: 'Trade, and wages!', extra: 'DOI: 10.1000/abcd' }, { dateModified: '2026-02-01' });
  return items;
}

function bridge({ searchIDs = [], fieldIDs = [], collections = [] } = {}) {
  let items = library();
  let saved = [];
  let context = vm.createContext({ Zotero: {
    Libraries: { userLibraryID: 1, get: id => id === 1, getAll: () => [{ getDataLoaded: () => true }] },
    Promise: { delay: () => new Promise(() => {}) },
    Items: {
      get: id => items[id],
      getAsync: async ids => ids.map(id => items[id]),
      getByLibraryAndKeyAsync: async (libraryID, key) => Object.values(items).find(item => item.key === key)
    },
    ItemTypes: { getID: () => 1 },
    ItemFields: { getID: field => ({ DOI: 1, extra: 2, url: 3, ISBN: 4, title: 5, date: 6 })[field] },
    Collections: { getByLibrary: () => collections },
    DB: { columnQueryAsync: async () => fieldIDs },
    Search: class {
      constructor() { this.conditions = []; }
      addCondition(...condition) { this.conditions.push(condition); }
      async search() { return searchIDs; }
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
  return { call, items, saved };
}

test('search returns one-line summaries of top-level items with a total', async () => {
  let { call } = bridge({ searchIDs: [2, 3, 1, 4] });
  let { result } = await call('items.search', { query: 'trade' });
  assert.equal(result.total, 2);
  // Sorted by the top-level item's own modification date.
  assert.deepEqual(result.items.map(item => item.key), ['OTHER444', 'PAPER111']);
  assert.deepEqual(result.items[1], {
    key: 'PAPER111', itemType: 'journalArticle', title: 'Trade and Wages',
    creators: 'Smith, Jones, Li et al.', date: '2024', DOI: '10.1000/abc', attachments: 1, notes: 1
  });
});

test('search with full returns records without versions or empty lists', async () => {
  let { call } = bridge({ searchIDs: [1] });
  let { result } = await call('items.search', { query: 'trade', full: true, limit: 1 });
  let [item] = result.items;
  assert.equal(item.abstractNote, 'Long abstract');
  for (let field of ['version', 'tags', 'collections', 'relations', 'libraryID', 'id']) {
    assert.equal(field in item, false, field);
  }
});

test('get with children summarizes attachments and previews notes', async () => {
  let { call } = bridge();
  let { result } = await call('item.get', { item: { key: 'PAPER111' }, children: true });
  let [pdf, note] = result.children;
  assert.deepEqual(pdf, {
    key: 'PDF22222', itemType: 'attachment', title: 'PDF', contentType: 'application/pdf',
    linkMode: 'imported_file', filename: 'p.pdf'
  });
  assert.ok(note.note.startsWith('First line\nxxx'));
  assert.ok(note.note.endsWith('…'));
  assert.equal(note.noteLength, 411);
});

test('update returns only the changed fields', async () => {
  let { call, items } = bridge();
  let paper = items[1];
  paper.setField = (field, value) => { paper.fields = { ...paper.fields, [field]: value }; };
  paper.saveTx = async () => {};
  let { result } = await call('item.update', { item: { key: 'PAPER111' }, patch: { fields: { date: '2025' } } });
  assert.deepEqual(result, { key: 'PAPER111', changed: { date: ['2024', '2025'] } });
  let full = (await call('item.update', { item: { key: 'PAPER111' }, patch: { fields: { date: '2026' } }, full: true })).result;
  assert.equal(full.before.date, '2025');
  assert.equal(full.after.date, '2026');
});

test('find separates an exact DOI from a mention and matches titles loosely', async () => {
  let { call } = bridge({ fieldIDs: [1, 4], searchIDs: [1, 4] });
  let { result } = await call('items.find', { doi: 'https://doi.org/10.1000/ABC', title: 'Trade and wages' });
  assert.deepEqual(result.map(entry => [entry.key, entry.match]), [
    ['PAPER111', ['doi', 'title']],
    ['OTHER444', ['doi-mention', 'title']]
  ]);
  assert.match((await call('items.find', {})).error.message, /requires doi, isbn, or title/);
});

test('collections are an outline that can be cut, scoped, or filtered', async () => {
  let collections = [
    { key: 'ROOTAAAA', name: 'Research', parentKey: false },
    { key: 'TRADEBBB', name: 'Trade', parentKey: 'ROOTAAAA' },
    { key: 'TARIFFCC', name: 'Tariffs', parentKey: 'TRADEBBB' },
    { key: 'TEACHDDD', name: 'Teaching', parentKey: false }
  ].map(c => ({ ...c, libraryID: 1, deleted: false }));
  let { call } = bridge({ collections });
  let tree = input => call('collections.list', { format: 'tree', ...input }).then(response => response.result);
  assert.equal(await tree({}), 'ROOTAAAA Research\n  TRADEBBB Trade\n    TARIFFCC Tariffs\nTEACHDDD Teaching');
  assert.equal(await tree({ depth: 1 }), 'ROOTAAAA Research [+2]\nTEACHDDD Teaching');
  assert.equal(await tree({ under: 'TRADEBBB' }), 'TARIFFCC Tariffs');
  assert.equal(await tree({ match: 'tari' }), 'TARIFFCC Research/Trade/Tariffs');
  let flat = (await call('collections.list', {})).result;
  assert.deepEqual(flat[0], { key: 'ROOTAAAA', name: 'Research' });
});
