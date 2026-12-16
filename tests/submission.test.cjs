'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const {execFileSync, spawnSync} = require('node:child_process');
const {generateKeyPairSync, sign} = require('node:crypto');

const root = path.resolve(__dirname, '..');
const read = rel => fs.readFileSync(path.join(root, rel), 'utf8');
const key = generateKeyPairSync('rsa', {modulusLength: 2048}).privateKey.export({type: 'pkcs8', format: 'pem'});

const sampleQuestion = (campus = 'gz', track = 'regular', en = 'How would you organize a research project effectively?') => ({
  version: 3, kind: 'question', campus, track, term: '2027 Fall', examStage: 'start',
  main: {en, cn: '如何有效组织一个研究项目？'}, subs: [], source: 'firsthand'
});
const sampleAdvice = () => ({
  phase: 'before', tags: ['exam-process'], title: '考前准备',
  body: '我会提前准备自己的研究项目简介，按照考试形式反复练习表达。'
});

function signedMarker(record, signatureOverride) {
  const encoded = Buffer.from(JSON.stringify(record)).toString('base64url');
  const signature = signatureOverride || sign('sha256', Buffer.from('HKUST-ELPA:submission:v3:' + encoded), key).toString('base64url');
  return `<!-- elpa-submission-v3:${encoded}:${signature} -->`;
}

function runRouting(record, options = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'elpa-routing-'));
  try {
    const eventFile = path.join(dir, 'event.json');
    const outputFile = path.join(dir, 'output');
    const body = options.body ?? signedMarker(record, options.signature);
    fs.writeFileSync(eventFile, JSON.stringify({issue: {number: 99, title: '[ELPA 投稿]', body}}));
    const result = spawnSync(process.execPath, [path.join(root, 'scripts/review-routing.cjs')], {
      env: {...process.env, GITHUB_EVENT_PATH: eventFile, GITHUB_OUTPUT: outputFile, ELPA_APP_PRIVATE_KEY: key},
      encoding: 'utf8'
    });
    return {...result, output: fs.existsSync(outputFile) ? fs.readFileSync(outputFile, 'utf8') : ''};
  } finally {
    fs.rmSync(dir, {recursive: true, force: true});
  }
}

function createImportFixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'elpa-v3-'));
  fs.mkdirSync(path.join(dir, 'question-bank'));
  fs.copyFileSync(path.join(root, 'question-bank', 'taxonomy.json'), path.join(dir, 'question-bank', 'taxonomy.json'));
  fs.writeFileSync(path.join(dir, 'question-bank', 'questions.json'), JSON.stringify({
    banks: {
      'GZ-R': {
        name: 'Guangzhou · Regular ELPA',
        items: [{
          num: 1,
          en: 'Describe and reflect upon your experience of undergraduate study.',
          cn: '描述并反思你的本科学习经历',
          subs: [],
          origin: 'historical'
        }]
      },
      'GZ-F': {name: 'Guangzhou · ELPA Fast Track', items: []},
      'HK-R': {name: 'Hong Kong · Regular ELPA', items: []},
      'HK-F': {name: 'Hong Kong · ELPA Fast Track', items: []}
    },
    historicalQuestionIds: ['GZ-R-0001']
  }, null, 2) + '\n');
  fs.writeFileSync(path.join(dir, 'question-bank', 'appearances.json'), '{}\n');
  fs.writeFileSync(path.join(dir, 'question-bank', 'advice.json'), '[]\n');
  for (const name of ['community-submissions.md', 'community-advice.md'])
    fs.writeFileSync(path.join(dir, 'question-bank', name), '# Reviewed\n');
  return {
    read: name => JSON.parse(fs.readFileSync(path.join(dir, 'question-bank', name), 'utf8')),
    text: name => fs.readFileSync(path.join(dir, 'question-bank', name), 'utf8'),
    run(data, number = 301, title = '[ELPA 投稿] [GZ/R] Reviewed') {
      const eventFile = path.join(dir, 'event.json');
      const outputFile = path.join(dir, 'output.txt');
      fs.writeFileSync(eventFile, JSON.stringify({issue: {number, title, body: signedMarker(data)}}));
      fs.writeFileSync(outputFile, '');
      const result = spawnSync(process.execPath, [path.join(root, 'scripts/import-completed-submission.cjs')], {
        cwd: dir, encoding: 'utf8',
        env: {...process.env, GITHUB_EVENT_PATH: eventFile, GITHUB_OUTPUT: outputFile, ELPA_APP_PRIVATE_KEY: key}
      });
      return {...result, outputs: fs.readFileSync(outputFile, 'utf8')};
    },
    close: () => fs.rmSync(dir, {recursive: true, force: true})
  };
}

test('signed v3 payload routes to matching domain team and rejects tampering or invalid campus', () => {
  for (const campus of ['gz', 'hk']) {
    for (const track of ['regular', 'fast-track']) {
      const res = runRouting(sampleQuestion(campus, track));
      assert.equal(res.status, 0, res.stderr);
      assert.match(res.output, new RegExp(`team=${campus}-${track}-reviewers`));
      assert.match(res.output, new RegExp(`campus=${campus}`));
      assert.match(res.output, new RegExp(`track=${track}`));
    }
  }

  const foreign = Buffer.from(JSON.stringify(sampleQuestion('hk', 'fast-track'))).toString('base64url');
  const forged = `<!-- elpa-submission-v3:${foreign}:${Buffer.alloc(256).toString('base64url')} -->`;
  for (const body of [forged, '<!-- elpa-submission-v3:garbage:garbage -->', '<!-- elpa-submission-v2:garbage -->', '']) {
    const res = runRouting(sampleQuestion(), {body});
    assert.notEqual(res.status, 0);
    assert.doesNotMatch(res.output, /team=/);
  }
  for (const campus of ['nansha', 'clear-water-bay', null]) {
    assert.notEqual(runRouting(sampleQuestion(campus, 'regular')).status, 0);
  }
});

test('v3 importer allocates domain IDs, keeps question and advice in one domain, and is idempotent', () => {
  const f = createImportFixture();
  try {
    const before = f.read('questions.json').banks['GZ-R'].items.length;
    const r1 = f.run(sampleQuestion(), 301);
    assert.equal(r1.status, 0, r1.stderr);
    assert.match(r1.outputs, /recorded=true/);
    const gzItems = f.read('questions.json').banks['GZ-R'].items;
    assert.equal(gzItems.length, before + 1);
    const id = 'GZ-R-' + String(gzItems.at(-1).num).padStart(4, '0');
    assert.notEqual(id, 'GZ-R-0301');
    assert.equal(f.read('appearances.json')[id][0].issueNumber, 301);

    const originalAppearances = f.text('appearances.json');
    assert.equal(f.run(sampleQuestion(), 301).status, 0);
    assert.equal(f.text('appearances.json'), originalAppearances);
    assert.equal(f.run(sampleQuestion(), 302).status, 0);
    assert.equal(f.read('questions.json').banks['GZ-R'].items.length, before + 1);
    assert.deepEqual(f.read('appearances.json')[id].map(x => x.issueNumber), [301, 302]);

    const rHk = f.run({...sampleQuestion('hk', 'fast-track'), advice: sampleAdvice()}, 303);
    assert.equal(rHk.status, 0, rHk.stderr);
    assert.equal(f.read('questions.json').banks['HK-F'].items[0].num, 1);
    const advice = f.read('advice.json').find(a => a.issueNumber === 303);
    assert.equal(advice.id, 'HK-F-E-0001');
    assert.equal(advice.campus, 'hk');
    assert.equal(advice.track, 'fast-track');
    assert.equal(advice.questionId, 'HK-F-0001');

    const rHkNext = f.run({
      ...sampleQuestion('hk', 'fast-track', 'How do you manage tight deadlines in a team project?'),
      advice: sampleAdvice()
    }, 304);
    assert.equal(rHkNext.status, 0, rHkNext.stderr);
    assert.equal(f.read('questions.json').banks['HK-F'].items.at(-1).num, 2);
    const nextAdvice = f.read('advice.json').find(a => a.issueNumber === 304);
    assert.equal(nextAdvice.id, 'HK-F-E-0002');
    assert.equal(nextAdvice.campus, 'hk');
    assert.equal(nextAdvice.track, 'fast-track');
    assert.equal(nextAdvice.questionId, 'HK-F-0002');
  } finally {
    f.close();
  }
});

test('v3 importer rejects cross-domain links, malformed records, and synthetic TEST ONLY submissions', () => {
  const f = createImportFixture();
  try {
    const before = f.text('questions.json');
    for (const data of [
      {...sampleQuestion('gz', 'regular'), linkedQuestionId: 'HK-R-0001', intent: 'encounter'},
      {...sampleQuestion(), linkedQuestionId: 'GZ-R-0001', intent: 'encounter'},
      {...sampleQuestion(), campus: 'nansha'},
      {...sampleQuestion(), campus: undefined},
      {...sampleQuestion(), version: 2},
      {...sampleQuestion(), main: {en: 'a', cn: 'b'}},
      {...sampleQuestion(), intent: 'supplement'}
    ]) {
      assert.notEqual(f.run(data, 305).status, 0);
    }
    assert.notEqual(f.run({...sampleQuestion(), advice: sampleAdvice()}, 306, '[ELPA 投稿] TEST ONLY').status, 0);
    assert.equal(f.text('questions.json'), before);
  } finally {
    f.close();
  }
});

test('canonical question bank integrity, query lookups, and JavaScript syntax pass', () => {
  const questions = JSON.parse(read('question-bank/questions.json'));
  const appearances = JSON.parse(read('question-bank/appearances.json'));
  const advice = JSON.parse(read('question-bank/advice.json'));
  const taxonomy = JSON.parse(read('question-bank/taxonomy.json'));

  assert.deepEqual(Object.keys(questions.banks), ['GZ-R', 'GZ-F', 'HK-R', 'HK-F']);
  const questionIds = new Set();
  for (const [key, bank] of Object.entries(questions.banks)) {
    for (const item of bank.items) {
      const id = key + '-' + String(item.num).padStart(4, '0');
      assert.ok(!questionIds.has(id), 'Duplicate question ' + id);
      assert.ok(typeof item.en === 'string' && item.en.trim(), 'Missing question text ' + id);
      assert.ok(!/^TEST ONLY(?:\b|\s*[-:])/i.test(item.en), 'Synthetic test question in public bank: ' + id);
      assert.ok(Array.isArray(item.subs));
      questionIds.add(id);
    }
  }
  assert.equal(new Set(questions.historicalQuestionIds).size, questions.historicalQuestionIds.length);
  for (const id of questions.historicalQuestionIds) assert.ok(questionIds.has(id), 'Unknown historical ID ' + id);
  for (const [id, entries] of Object.entries(appearances)) {
    assert.ok(questionIds.has(id), 'Unknown appearance ID ' + id);
    const issues = new Set();
    for (const entry of entries) {
      assert.match(entry.term, /^20\d{2} (Spring|Fall)$/);
      assert.ok(taxonomy.examStages[entry.examStage]);
      if (entry.issueNumber !== undefined) {
        assert.ok(Number.isSafeInteger(entry.issueNumber) && entry.issueNumber > 0 && !issues.has(entry.issueNumber));
        issues.add(entry.issueNumber);
      }
    }
  }
  const adviceIds = new Set();
  for (const entry of advice) {
    assert.ok(!adviceIds.has(entry.id) && entry.title && entry.body);
    assert.match(entry.id, /^(GZ|HK)-(R|F)-E-\d{4}$/);
    assert.ok(taxonomy.campuses[entry.campus] && taxonomy.tracks[entry.track] && taxonomy.advicePhases[entry.phase]);
    for (const tag of entry.tags) assert.ok(taxonomy.adviceTags[tag]);
    adviceIds.add(entry.id);
  }

  const context = vm.createContext({});
  vm.runInContext(
    'const BANKS=' + JSON.stringify(questions.banks) + ';\n' +
    'const HISTORICAL_QUESTION_IDS=' + JSON.stringify(questions.historicalQuestionIds) + ';\n' +
    'const ELPA_APPEARANCES=' + JSON.stringify(appearances) + ';\n' +
    read('assets/js/question-bank-queries.js'),
    context
  );
  const queryResult = JSON.parse(JSON.stringify(vm.runInContext(
    '({all:elpaAllPracticeIds(),current:elpaCurrentQuestionIds(),archived:elpaArchivedQuestionIds()})',
    context
  )));
  assert.equal(queryResult.all.length, questionIds.size);
  assert.equal(new Set([...queryResult.current, ...queryResult.archived]).size, queryResult.all.length);

  const jsFiles = ['data/submission-config.js'];
  for (const dir of ['assets/js', 'scripts', 'tests']) {
    for (const file of fs.readdirSync(path.join(root, dir))) {
      if (/\.(?:js|cjs)$/.test(file)) jsFiles.push(path.join(dir, file));
    }
  }
  for (const file of jsFiles) execFileSync(process.execPath, ['--check', file], {cwd: root, stdio: 'inherit'});
  execFileSync(process.execPath, ['--input-type=module', '--check'], {
    input: read('worker/src/index.js'), stdio: ['pipe', 'inherit', 'inherit']
  });
});
