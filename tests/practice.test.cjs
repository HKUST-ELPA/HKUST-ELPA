'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const read = rel => fs.readFileSync(path.join(root, rel), 'utf8');

function createStorageContext() {
  const store = new Map();
  const tips = [];
  const context = vm.createContext({
    window: {isSecureContext: false, addEventListener: () => {}},
    document: {getElementById: () => ({addEventListener: () => {}, click: () => {}, value: ''})},
    localStorage: {
      getItem: key => (store.has(key) ? store.get(key) : null),
      setItem: (key, val) => { store.set(key, String(val)); },
      removeItem: key => { store.delete(key); }
    },
    setTip: (text, kind) => tips.push({text, kind}),
    console: {warn: () => {}, error: () => {}},
    Promise,
    Date,
    Object,
    Array,
    JSON,
    Error
  });
  vm.runInContext(read('assets/js/practice-storage.js'), context, {filename: 'practice-storage.js'});
  return {context, store, tips};
}

test('practice storage normalizes all four-domain IDs, drops invalid keys, and roundtrips via localStorage', () => {
  const {context} = createStorageContext();
  const payload = {
    statuses: {
      'GZ-R-0001': 'done',
      'GZ-R-0029': 'doing',
      'GZ-F-0001': 'new',
      'HK-R-0001': 'done',
      'HK-F-0001': 'doing',
      '../bad': 'done',
      'GZ-R-0002': 'invalid-status'
    },
    notes: {
      'qn-GZ-R-0001': 'kept',
      'GZ-R-0001-1': 'follow-up',
      'qn-HK-F-0001': 'hk note',
      'qn-<script>': 'dropped'
    }
  };
  const clean = JSON.parse(JSON.stringify(context.normalizePayload(payload)));
  assert.deepEqual(clean.statuses, {
    'GZ-R-0001': 'done',
    'GZ-R-0029': 'doing',
    'GZ-F-0001': 'new',
    'HK-R-0001': 'done',
    'HK-F-0001': 'doing'
  });
  assert.deepEqual(clean.notes, {
    'qn-GZ-R-0001': 'kept',
    'GZ-R-0001-1': 'follow-up',
    'qn-HK-F-0001': 'hk note'
  });

  assert.equal(context.persistBrowser(clean), true);
  const restored = JSON.parse(JSON.stringify(context.restoreBrowser()));
  assert.deepEqual(restored.statuses, clean.statuses);
  assert.deepEqual(restored.notes, clean.notes);

  assert.throws(() => context.normalizePayload({statuses: []}));
});

function createTimerFixture() {
  const elements = new Map();
  const listeners = new Map();
  const cls = () => {
    const store = new Set();
    return {
      add: (...names) => names.forEach(name => store.add(name)),
      remove: (...names) => names.forEach(name => store.delete(name)),
      contains: name => store.has(name),
      toggle: (name, force) => {
        const target = force === undefined ? !store.has(name) : force;
        target ? store.add(name) : store.delete(name);
        return target;
      }
    };
  };
  const card = {dataset: {filterMatch: '1'}, classList: cls(), scrolled: 0, scrollIntoView() { this.scrolled++; }};
  const el = id => {
    if (id === 'q-GZ-R-0001') return card;
    if (!elements.has(id)) {
      elements.set(id, {
        classList: cls(), textContent: '', value: id === 'timerMin' ? '2' : '0', hidden: false,
        disabled: false, attributes: {}, setAttribute(k, v) { this.attributes[k] = v; },
        addEventListener(name, fn) { listeners.set(id + ':' + name, fn); },
        focus() { this.focused = true; }, contains() { return true; }
      });
    }
    return elements.get(id);
  };
  let clock = 100000;
  let notice = '';
  const context = vm.createContext({
    document: {getElementById: el, querySelectorAll: () => [], addEventListener: (n, fn) => listeners.set('document:' + n, fn), hidden: false},
    window: {confirm: () => true, matchMedia: () => ({matches: true}), addEventListener: (n, fn) => listeners.set('window:' + n, fn)},
    Date: {now: () => clock},
    setInterval: () => 7,
    clearInterval: () => {},
    setTimeout: () => {},
    allPracticeIds: () => ['GZ-R-0001'],
    bankPages: {fall: 1, past: 1},
    matchingCards: () => [card],
    applyFilters: () => {},
    setTip: txt => { notice = txt; },
    PAGE_SIZE: 8,
    Math
  });
  vm.runInContext(
    read('assets/js/practice-session.js') +
    '\n;globalThis.__api = {tickTimer, drawPractice, read: () => ({timerRunning, timerMode, timerRemain, timerPhase, timerElapsed})};',
    context,
    {filename: 'practice-session.js'}
  );
  const click = id => {
    const fn = listeners.get(id + ':click');
    assert.ok(fn, 'missing click ' + id);
    fn();
  };
  return {
    api: context.__api,
    el,
    click,
    card,
    advance: ms => { clock += ms; },
    notice: () => notice,
    leave: () => listeners.get('window:elpa:practice-leave')?.()
  };
}

test('practice timer handles draw, mock transitions, pause/resume, stopwatch, and leaving practice', () => {
  const f = createTimerFixture();
  f.click('practiceLauncher');
  assert.equal(f.el('timerPanel').classList.contains('show'), true);
  assert.equal(f.api.read().timerRunning, false);

  f.click('timerDrill');
  assert.equal(f.card.scrolled, 1);
  assert.equal(f.el('timerPanel').classList.contains('show'), false);
  assert.match(f.notice(), /已抽到/);

  f.click('practiceLauncher');
  f.click('timerStartPause');
  assert.equal(f.api.read().timerPhase, 'prep');
  f.advance(10000);
  f.api.tickTimer();
  f.click('timerStartPause');
  assert.equal(f.api.read().timerRunning, false);
  assert.equal(Math.round(f.api.read().timerRemain), 50);
  f.advance(25000);
  f.click('timerStartPause');
  f.advance(50000);
  f.api.tickTimer();
  assert.equal(f.api.read().timerPhase, 'speak');
  f.advance(120000);
  f.api.tickTimer();
  assert.equal(f.api.read().timerPhase, 'done');

  f.click('timerReset');
  f.click('tabStopwatch');
  f.click('timerStartPause');
  f.advance(4500);
  f.api.tickTimer();
  assert.equal(f.el('timerDisplay').textContent, '00:04');

  f.leave();
  assert.equal(f.api.read().timerRunning, false);
  assert.equal(f.el('timerPanel').classList.contains('show'), false);
});
