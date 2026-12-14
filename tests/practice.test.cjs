'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const read = rel => fs.readFileSync(path.join(root, rel), 'utf8');

function section(source, start, end) {
  const a = source.indexOf(start);
  const b = source.indexOf(end, a);
  assert.ok(a >= 0 && b > a, 'missing section ' + start);
  return source.slice(a, b);
}

test('all four-domain IDs survive JSON backup normalization while malformed keys are dropped', () => {
  const storage = read('assets/js/practice-storage.js');
  const code = section(storage, 'function normalizePayload(data) {', 'function snapshot()');
  const normalize = new Function('validRecord', code + ';return normalizePayload')(
    v => v !== null && typeof v === 'object' && !Array.isArray(v)
  );
  for (const id of ['GZ-R-0001', 'GZ-R-0029', 'GZ-F-0001', 'HK-R-0001', 'HK-F-0001']) {
    const got = normalize({statuses: {[id]: 'done'}, notes: {['qn-' + id]: 'kept', [id + '-1']: 'follow-up'}});
    assert.equal(got.statuses[id], 'done', id);
    assert.equal(got.notes['qn-' + id], 'kept', id);
    assert.equal(got.notes[id + '-1'], 'follow-up', id);
  }
  assert.deepEqual(Object.keys(normalize({statuses: {'../bad': 'done'}, notes: {'qn-<script>': 'x'}}).statuses), []);
});

test('feedback counts, ranking, follow-ups, alternatives, and latest-session splitting behave accurately', () => {
  const practice = read('assets/js/practice.js');
  const feedbackCode = section(practice, 'function feedbackCount(id){', 'function toggleTranslation(id,button){');
  const fixtures = {
    'GZ-F-0001': {num: 1, records: 1},
    'GZ-F-0002': {num: 2, records: 2},
    'GZ-R-0026': {num: 1, term: '2026 Fall'},
    'GZ-R-0001': {num: 1},
    'GZ-R-0038': {num: 52, origin: 'community', term: '2027 Fall'}
  };
  const arrivals = {
    'GZ-F-0001': [{issueNumber: 9}, {issueNumber: 9}, {issueNumber: 10}],
    'GZ-F-0002': [],
    'GZ-R-0026': [{issueNumber: 11}, {issueNumber: 12, intent: 'supplement'}],
    'GZ-R-0038': [
      {issueNumber: 301, intent: 'encounter', subs: [{en: 'What matters?', cn: ''}]},
      {issueNumber: 302, intent: 'supplement', alternatives: [{en: 'Could you explain this project?', cn: '你能解释这个项目吗？'}], subs: [{en: 'What changed?', cn: ''}]}
    ]
  };
  const funcs = new Function('questionById', 'appearancesFor', feedbackCode +
    ';return {feedbackCount,feedbackRanked,questionFollowups,questionAlternatives}')(
    id => fixtures[id], id => arrivals[id] || []
  );
  assert.equal(funcs.feedbackCount('GZ-F-0001'), 3);
  assert.equal(funcs.feedbackCount('GZ-R-0026'), 2);
  assert.equal(funcs.feedbackCount('GZ-R-0001'), 1);
  assert.equal(funcs.feedbackCount('GZ-R-0038'), 1);
  assert.deepEqual(funcs.questionFollowups('GZ-R-0038', {subs: [{en: 'Original prompt?', cn: ''}]}), [
    {en: 'Original prompt?', cn: ''}, {en: 'What matters?', cn: ''}, {en: 'What changed?', cn: ''}
  ]);
  assert.deepEqual(funcs.questionAlternatives('GZ-R-0038', {en: 'Original question'}), [
    {en: 'Could you explain this project?', cn: '你能解释这个项目吗？'}
  ]);
  assert.deepEqual(funcs.feedbackRanked(['GZ-F-0002', 'GZ-R-0001', 'GZ-F-0001', 'GZ-R-0026']),
    ['GZ-F-0001', 'GZ-F-0002', 'GZ-R-0026', 'GZ-R-0001']);

  const sessionCode = section(practice, 'function activeLatestTerm(){', 'function renderTOC() {');
  const records = {
    'Q-start': [{term: '2026 Fall', examStage: 'start'}],
    'Q-mid': [{term: '2026 Fall', examStage: 'mid'}],
    'Q-old': [{term: '2025 Fall', examStage: 'start'}]
  };
  const sessionFns = new Function('activePracticeIds', 'appearancesFor', 'elpaLatestTermForIds', 'elpaReportedTerms', 'ELPA_TAXONOMY',
    sessionCode + ';return {activeLatestSession,activeCurrentIds,activeArchivedIds};')(
    () => ['Q-start', 'Q-mid', 'Q-old'], id => records[id] || [], () => '2026 Fall',
    id => (records[id] || []).map(x => x.term), {examStages: {start: {zh: '开学阶段'}, mid: {zh: '学期中'}, end: {zh: '学期末'}}}
  );
  assert.deepEqual(sessionFns.activeLatestSession(), {term: '2026 Fall', stage: 'mid'});
  assert.deepEqual(sessionFns.activeCurrentIds(), ['Q-mid']);
  assert.deepEqual(sessionFns.activeArchivedIds(), ['Q-start', 'Q-old']);
});

test('local Chinese and English duplicate matching scores relevant questions without network', () => {
  const submit = read('assets/js/submit.js');
  const code = section(submit, 'const normMatch=s=>', 'function selectedDomain(){');
  const score = new Function(code + ';return matchScore')();
  const item = {
    en: 'How would you guide undergraduate students to use AI ethically?',
    cn: '作为助教，如何指导本科生合乎伦理地使用 AI？'
  };
  assert.ok(score(item, '如何指导本科生使用AI') >= 0.28);
  assert.ok(score(item, 'undergraduate students AI ethically') >= 0.28);
  assert.equal(score(item, 'interdisciplinary robotics curriculum'), 0);
});

function newTimerFixture() {
  const code = read('assets/js/practice-session.js');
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
  const document = {getElementById: el, querySelectorAll: () => [], addEventListener: (n, fn) => listeners.set('document:' + n, fn), hidden: false};
  const window = {confirm: () => true, matchMedia: () => ({matches: true}), addEventListener: (n, fn) => listeners.set('window:' + n, fn)};
  let clock = 100000;
  let notice = '';
  const api = new Function('document', 'window', 'Date', 'setInterval', 'clearInterval', 'setTimeout',
    'allPracticeIds', 'bankPages', 'matchingCards', 'applyFilters', 'setTip', 'PAGE_SIZE',
    code + ';return {tickTimer,drawPractice,read:()=>({timerRunning,timerMode,timerRemain,timerPhase,timerElapsed}),openTimerPanel};')(
    document, window, {now: () => clock}, () => 7, () => {}, () => {},
    () => ['GZ-R-0001'], {fall: 1, past: 1}, () => [card], () => {}, txt => { notice = txt; }, 8
  );
  const click = id => { const fn = listeners.get(id + ':click'); assert.ok(fn, 'missing click ' + id); fn(); };
  return {api, el, click, card, advance: ms => { clock += ms; }, notice: () => notice, leave: () => listeners.get('window:elpa:practice-leave')?.()};
}

test('practice timer handles draw, mock transitions, pause/resume, stopwatch, and leaving practice', () => {
  const f = newTimerFixture();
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
