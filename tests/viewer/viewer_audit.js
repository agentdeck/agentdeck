/* Frozen viewer contract regressions: local DOM boundaries and concurrent loads. */
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const os = require('os');
const { execFileSync } = require('child_process');
const Timeline = require('../../viewer/js/timeline');
const DebugRenderer = require('../../viewer/renderers/fixed_damage/debug/renderer');
const RecordLoader = require('../../viewer/js/record-loader');
const RetroRenderer = require('../../viewer/renderers/fixed_damage/retro_jrpg_scene/renderer');

function element() {
  return {
    style: {}, dataset: {}, innerHTML: '', textContent: '', value: '', children: [], listeners: {},
    classList: { add() {}, remove() {}, toggle() {}, [Symbol.iterator]: function* () {} },
    addEventListener(name, callback) { this.listeners[name] = callback; }, setAttribute() {}, removeAttribute() {},
    appendChild(child) { this.children.push(child); },
    removeChild(child) { const index = this.children.indexOf(child); assert(index >= 0); this.children.splice(index, 1); },
    replaceChildren() { this.children = []; }, remove() {}, querySelector() { return element(); }
  };
}

function app() {
  const nodes = new Map();
  const document = {
    getElementById(id) { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); },
    querySelector() { return null; }, createElement: element,
    addEventListener() {}, body: element()
  };
  const window = {
    MatchMetadataUtils: require('../../viewer/js/match-metadata'),
    addEventListener() {}, matchMedia() { return { matches: false }; },
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    history: { replaceState() {} }, location: { search: '', pathname: '/' }
  };
  const context = vm.createContext({ document, window, console: { warn() {}, error() {} },
    URLSearchParams, RecordLoader, Timeline, setTimeout, clearTimeout });
  const source = fs.readFileSync(path.join(__dirname, '../../viewer/js/app.js'), 'utf8');
  vm.runInContext(source.replace(/\ninitApp\(\)\s*$/, ''), context);
  return { context, nodes, run(code) { return vm.runInContext(code, context); } };
}

async function testReplacementStopsOldTimeline() {
  const a = app();
  const old = new Timeline({ frames: [{ index: 0 }, { index: 1 }], winner: null });
  old.play();
  a.context.oldTimeline = old;
  a.run('timeline = oldTimeline; renderer = { destroy() {} }; destroyViewerRuntime()');
  const wasPlaying = old.isPlaying;
  old.pause(); // Clean up even when the regression assertion fails.
  assert.strictEqual(wasPlaying, false, 'replacing a match must stop its old timer');
}

async function testLatestSelectionWins() {
  const a = app();
  const pending = new Map();
  a.context.fetch = (url) => new Promise((resolve) => pending.set(url, resolve));
  a.context.RecordLoader = { load: (record) => record };
  a.context.loaded = [];
  a.run('initializeViewer = data => loaded.push(data.id); setCurrentMatchSource = () => {}; syncUrlState = () => {}');
  const first = a.run('loadFromUrl("first")');
  const second = a.run('loadFromUrl("second")');
  pending.get('second')({ ok: true, json: async () => ({ id: 'second' }) });
  await second;
  pending.get('first')({ ok: true, json: async () => ({ id: 'first' }) });
  await first;
  assert.deepStrictEqual(Array.from(a.context.loaded), ['second'], 'slow stale response must not replace newer selection');
}

async function testLatestUploadWinsOverPendingUrl() {
  const a = app();
  let resolveUrl;
  a.context.fetch = () => new Promise((resolve) => { resolveUrl = resolve; });
  a.context.RecordLoader = { load: x => x, loadFromFile: async () => ({ id: 'upload' }) };
  a.context.loaded = [];
  a.run('initializeViewer = data => loaded.push(data.id); setCurrentMatchSource = () => {}; syncUrlState = () => {}');
  const first = a.run('loadFromUrl("first")');
  await a.run('loadMatchFile({ name: "local.json" })');
  resolveUrl({ ok: true, json: async () => ({ id: 'first' }) });
  await first;
  assert.deepStrictEqual(Array.from(a.context.loaded), ['upload']);
}

async function testImportedTextStaysText() {
  const a = app();
  const payload = '<img src=x onerror="probe()">';
  a.context.payload = payload;
  a.run('displayMatchInfo({ game: payload, matchId: payload, players: [payload], seed: payload, frames: [] }, null)');
  assert(!a.nodes.get('info-grid').innerHTML.includes(payload), 'record metadata must not enter innerHTML unescaped');
  a.run('showError(payload)');
  assert(!a.nodes.get('error-container').innerHTML.includes(payload), 'load errors must remain text');
  a.run('localMatchEntries = [{ path: payload, label: payload }]; setMatchOptionsOnSelect(matchSelect)');
  assert(!a.nodes.get('match-select').innerHTML.includes(payload));
  a.run('currentHighlightMarkers = [{ turn: 1, frameIndex: 0, percent: 100, label: payload }]; renderHighlightMarkers()');
  assert(!a.nodes.get('progress-markers').innerHTML.includes(payload));
}

async function testDebugReplayClearsTerminalPanel() {
  const renderer = new DebugRenderer();
  renderer._container = {};
  renderer._elements = new Proxy({}, { get(target, key) { return target[key] ||= element(); } });
  renderer.renderVictory('A', {});
  assert.strictEqual(renderer._elements.victoryContainer.style.display, 'block');
  renderer.renderFrame({ index: 0, turnNumber: 1, player: 'A', action: 'ATTACK', stateBefore: {}, stateAfter: {} });
  assert.strictEqual(renderer._elements.victoryContainer.style.display, 'none');
}

async function testSchemaValidationIsExplicit() {
  for (const value of [null, [], 42]) {
    const result = RecordLoader.validate(value);
    assert.strictEqual(result.valid, false);
  }
  for (const version of [2.0, '1.3.invalid', true, {}]) {
    const result = RecordLoader.validate({ schema_version: version, match_id: 'm', game: 'FixedDamageGame', players: [], events: [] });
    assert.strictEqual(result.valid, false);
    assert(result.errors.some(error => /schema version/i.test(error)));
  }
}

async function testObjectActionsRemainRenderable() {
  const previousDocument = global.document;
  global.document = { createElement: element, createTextNode: text => ({ textContent: text }) };
  try {
    const renderer = new RetroRenderer();
    renderer._players = ['A', 'B'];
    renderer._elements = { detailEl: element(), actionEl: element() };
    const action = { move: 'ATTACK', target: 'B' };
    const frame = Object.freeze({ player: 'A', action: Object.freeze(action) });
    renderer._updateMessage(frame);
    assert.strictEqual(renderer._elements.actionEl.textContent, JSON.stringify(action));
  } finally { global.document = previousDocument; }
}

async function testHealthScaleUsesRecordedState() {
  const renderer = new RetroRenderer();
  renderer._matchData = { frames: [{ stateBefore: { health: { A: 40, B: 40 } }, stateAfter: { health: { A: 40, B: 20 } } }] };
  assert.strictEqual(renderer._resolveMaxHealth(), 40, 'recorded 40HP game must not be displayed as 40/100');
}

async function testRendererReinitDestroyAndImmutableInputs() {
  const previousDocument = global.document;
  const previousRaf = global.requestAnimationFrame;
  global.document = { createElement: element, createTextNode: text => ({ textContent: text }) };
  global.requestAnimationFrame = callback => callback();
  const freeze = value => {
    if (value && typeof value === 'object') { Object.values(value).forEach(freeze); Object.freeze(value); }
    return value;
  };
  try {
    for (const Renderer of [DebugRenderer, RetroRenderer]) {
      for (const game of ['FixedDamageGame', 'VariableDamageGame']) {
        const frame = { index: 0, turnNumber: 1, player: 'A', action: { move: 'ATTACK' },
          stateBefore: { health: { A: 40, B: 40 }, potions: { A: 1, B: 1 } },
          stateAfter: { health: { A: 40, B: 20 }, potions: { A: 1, B: 1 } } };
        const data = freeze({ matchId: 'm', game, players: ['A', 'B'], frames: [frame],
          finalState: frame.stateAfter, metadata: {}, lifecycle: {} });
        const snapshot = JSON.stringify(data);
        const renderer = new Renderer();
        const container = element();
        renderer.init(container, data);
        assert.strictEqual(container.children.length, 1);
        renderer.renderFrame(frame);
        renderer.renderVictory('A', data.finalState);
        renderer.setActiveHighlight({ label: 'Evidence', kind: 'smart_move' });
        renderer.init(container, data);
        assert.strictEqual(container.children.length, 1, 're-init must replace previous renderer root');
        renderer.renderFrame(frame);
        renderer.destroy();
        renderer.destroy();
        assert.strictEqual(container.children.length, 0, 'destroy must remove renderer DOM');
        assert.strictEqual(JSON.stringify(data), snapshot, 'rendering must preserve recorded evidence');
      }
    }
  } finally { global.document = previousDocument; global.requestAnimationFrame = previousRaf; }
}

async function testManifestPromotionUsesOnlyPortableMetadata() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'agentdeck-viewer-'));
  try {
    fs.mkdirSync(path.join(root, 'scripts'));
    fs.mkdirSync(path.join(root, 'viewer/js'), { recursive: true });
    const matches = path.join(root, 'viewer/matches');
    fs.mkdirSync(matches);
    fs.copyFileSync(path.join(__dirname, '../../scripts/update_match_manifest.js'), path.join(root, 'scripts/update_match_manifest.js'));
    fs.copyFileSync(path.join(__dirname, '../../viewer/js/match-metadata.js'), path.join(root, 'viewer/js/match-metadata.js'));
    fs.writeFileSync(path.join(matches, 'manifest.json'), JSON.stringify({ matches: [
      { label: 'Keep B', path: 'matches/b.json' }, { label: 'Keep A', path: 'matches/a.json' }
    ] }));
    for (const name of ['a', 'b', 'c']) fs.writeFileSync(path.join(matches, name + '.json'), '{}');
    fs.writeFileSync(path.join(matches, 'b.meta.json'), JSON.stringify({ version: 1, subtitle: 'Sub', synopsis: 'Synopsis',
      highlights: [{ turn: 1, label: 'Event' }], transcript: [{ turn: 1, text: 'Excluded' }] }));
    fs.writeFileSync(path.join(matches, 'c.meta.json'), '{invalid');
    execFileSync(process.execPath, [path.join(root, 'scripts/update_match_manifest.js')], { stdio: 'pipe' });
    const result = JSON.parse(fs.readFileSync(path.join(matches, 'manifest.json'))).matches;
    assert.deepStrictEqual(result.map(x => [x.label, x.path]), [['Keep B', 'matches/b.json'], ['Keep A', 'matches/a.json'], ['C', 'matches/c.json']]);
    assert.deepStrictEqual(result[0], { label: 'Keep B', path: 'matches/b.json', subtitle: 'Sub', synopsis: 'Synopsis', highlights: [{ turn: 1, label: 'Event' }] });
    assert(!JSON.stringify(result).includes('Excluded'));
  } finally { fs.rmSync(root, { recursive: true, force: true }); }
}

async function testReselectCurrentMatchCancelsPendingOtherMatch() {
  for (const selector of ['match-select', 'mobile-match-select']) {
    const a = app();
    let finishSlow;
    a.context.fetch = () => new Promise(resolve => { finishSlow = resolve; });
    a.context.RecordLoader = { load: record => record };
    a.context.loaded = [];
    a.run('currentMatchSource = "B"; timeline = new Timeline({ frames: [{ index: 0 }], winner: null }); initializeViewer = data => loaded.push(data.id); setCurrentMatchSource = () => {}; syncUrlState = () => {}');
    const pending = a.run('loadFromUrl("A")');
    const picker = a.nodes.get(selector);
    picker.value = 'B';
    picker.listeners.change({ target: picker });
    finishSlow({ ok: true, json: async () => ({ id: 'A' }) });
    await pending;
    assert.deepStrictEqual(Array.from(a.context.loaded), [], selector + ': reselection of loaded B must invalidate pending A');
    assert.strictEqual(a.nodes.get('status-text').textContent, 'Ready');
  }
}

(async () => {
  let failures = 0;
  for (const test of [testReplacementStopsOldTimeline, testLatestSelectionWins, testLatestUploadWinsOverPendingUrl,
    testImportedTextStaysText, testDebugReplayClearsTerminalPanel, testSchemaValidationIsExplicit,
    testObjectActionsRemainRenderable, testHealthScaleUsesRecordedState,
    testRendererReinitDestroyAndImmutableInputs, testManifestPromotionUsesOnlyPortableMetadata,
    testReselectCurrentMatchCancelsPendingOtherMatch]) {
    try { await test(); console.log('PASS', test.name); }
    catch (error) { failures++; console.error('FAIL', test.name, error.message); }
  }
  process.exitCode = failures ? 1 : 0;
})();
