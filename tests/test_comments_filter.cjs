const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(require('node:path').join(__dirname, '../bootstrap.js'), 'utf8');

function element() {
  let classes = new Set(), listeners = {};
  return {
    attributes: {}, removed: false,
    set className(v) { v.split(' ').forEach(c => classes.add(c)); },
    classList: {
      toggle: (c, on) => on ? classes.add(c) : classes.delete(c),
      contains: c => classes.has(c)
    },
    setAttribute(k, v) { this.attributes[k] = v; },
    append() {},
    remove() { this.removed = true; },
    addEventListener(type, fn) { listeners[type] = fn; },
    click() { listeners.click(); }
  };
}

function setup(pref) {
  let state = { pref, sheets: new Set(), listeners: [], shown: [] };
  let service = {
    USER_SHEET: 1,
    sheetRegistered: uri => state.sheets.has(uri),
    loadAndRegisterSheet: uri => state.sheets.add(uri),
    unregisterSheet: uri => state.sheets.delete(uri)
  };
  let context = vm.createContext({
    Components: {
      classes: { '@mozilla.org/content/style-sheet-service;1': { getService: () => service } },
      interfaces: {}
    },
    Services: { io: { newURI: spec => spec } },
    Zotero: {
      Prefs: { get: () => state.pref, set: (name, value) => { state.pref = value; } },
      Reader: {
        _readers: [
          { _iframeWindow: null },
          { _iframeWindow: { document: { querySelectorAll: () => state.shown } } }
        ],
        registerEventListener: (type, handler) => state.listeners.push(handler),
        unregisterEventListener: (type, handler) => {
          state.listeners = state.listeners.filter(x => x !== handler);
        }
      }
    }
  });
  vm.runInContext(source, context);
  let filter = vm.runInContext('createCommentsFilter("id")', context);
  filter.start();
  function open() {
    state.listeners[0]({
      doc: { createElement: element, createElementNS: element },
      append: button => state.shown.push(button)
    });
    return state.shown.at(-1);
  }
  return { state, filter, open };
}

test('is on by default and toggles every open reader', () => {
  let { state, open } = setup(undefined);
  assert.equal(state.sheets.size, 1);
  let [a, b] = [open(), open()];
  assert.ok(a.classList.contains('active'));
  a.click();
  assert.equal(state.pref, false);
  assert.equal(state.sheets.size, 0);
  assert.ok(!b.classList.contains('active'));
  b.click();
  assert.equal(state.sheets.size, 1);
  assert.equal(a.attributes['aria-pressed'], 'true');
});

test('remembers being turned off', () => {
  let { state, open } = setup(false);
  assert.equal(state.sheets.size, 0);
  assert.ok(!open().classList.contains('active'));
});

test('stop removes the sheet, listener and buttons', () => {
  let { state, filter, open } = setup(true);
  let button = open();
  filter.stop();
  assert.equal(state.sheets.size, 0);
  assert.equal(state.listeners.length, 0);
  assert.ok(button.removed);
});
