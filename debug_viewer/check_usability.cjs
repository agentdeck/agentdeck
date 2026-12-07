/* SPEC-DEBUG-VIEWER: references, full observations and recorded outcomes.
 * Reuses completed exports. Synthetic variations below are presentation-only;
 * no Game/provider execution or original Record mutation is performed.
 * Usage: node check_usability.cjs games.html historical.html fixture-directory
 */
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const {pathToFileURL} = require('node:url');
const {chromium} = require(process.env.DEBUG_PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const artifact = path.resolve(process.argv[2]);
  const historical = process.argv[3] && path.resolve(process.argv[3]);
  const fixtures = process.argv[4] && path.resolve(process.argv[4]);
  const out = path.dirname(artifact), checks = [], failures = [], errors = [], network = [], coverage = [];
  const browser = await chromium.launch({executablePath: process.env.DEBUG_CHROMIUM_PATH, args: ['--no-sandbox']});
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  page.setDefaultTimeout(3000);
  page.on('pageerror', e => errors.push(e.message));
  page.on('request', r => {if (/^https?:/.test(r.url())) network.push(r.url());});
  async function check(name, run) {
    try {await run(); checks.push(name);} catch (e) {failures.push({name, error: e.message});}
  }
  async function open(record = 10, query = 'event=8', file = artifact) {
    const match = typeof record === 'number' ? 'matches/record-' + record + '.json' : record;
    await page.goto(pathToFileURL(file).href + '?skin=debug' + (match ? '&match=' + encodeURIComponent(match) : '') + (query ? '&' + query : ''));
    await page.waitForFunction(() => typeof renderer !== 'undefined' && renderer?._editorial && matchData?.record);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  }
  async function state() {
    return page.evaluate(() => ({
      event: renderer._editorial.event ?? renderer._editorial.frame?.sourceEventIndex,
      frame: timeline.currentFrame, playing: timeline.isPlaying,
      record: POC_FILES[matchData.embeddedFile], projection: JSON.stringify(matchData.surface),
    }));
  }
  async function primaryResult() {
    return page.locator('[data-outcome-summary]').textContent();
  }
  async function longObservation(target = page) {
    // Isolated presentation fixture: keep embedded Records/projections untouched.
    return target.evaluate(() => {
      const data = {...matchData, record: structuredClone(matchData.record)};
      const frame = renderer._editorial.frame;
      const block = data.record.events[frame.sourceEventIndex].data.interaction.prompt_blocks.find(b => b.key === 'game_view');
      block.content = 'Preserved arbitrary observation <literal> & text.\n'.repeat(60);
      const Renderer = renderer.constructor; renderer.destroy(); renderer = new Renderer();
      renderer.init(viewerContainer, data); renderer.renderFrame(frame);
      return block.content;
    });
  }
  async function reference() {
    const action = page.locator('[data-reference-target]');
    assert.equal(await action.count(), 1, 'one visible reference action');
    await page.evaluate(() => scrollTo({top: 0, behavior: 'instant'}));
    const geometry = await action.evaluate(n => {
      const r = n.getBoundingClientRect();
      return {width: r.width, height: r.height, viewport: innerWidth, right: r.right,
        clipped: getComputedStyle(n).clipPath, text: n.textContent, hidden: n.hidden};
    });
    assert.ok(geometry.width > 20 && geometry.height >= 24 && !geometry.hidden, JSON.stringify(geometry));
    assert.equal(geometry.clipped, 'none');
    assert.ok(geometry.right <= geometry.viewport + 1, JSON.stringify(geometry));
    const before = await state();
    await action.click();
    const after = await state();
    assert.equal(after.event, before.event);
    const target = page.locator(after.event === await page.evaluate(() => renderer._editorial.event)
      ? '#debug-selected-event' : '#editorial-decision');
    const destination = await target.evaluate(n => ({top: n.getBoundingClientRect().top,
      bottom: n.getBoundingClientRect().bottom, height: innerHeight, focus: n === document.activeElement || n.contains(document.activeElement)}));
    assert.ok(destination.top >= 0 && destination.top < destination.height * 0.6, JSON.stringify(destination));
    assert.equal(destination.focus, true, 'reference destination receives keyboard focus');
    assert.equal(new URL(page.url()).searchParams.get('event'), String(after.event));
    return geometry;
  }
  try {
    for (const width of [1440, 768, 390, 320]) {
      await page.setViewportSize({width, height: 900});
      await check('Moderate observations are complete on first reading at ' + width, async () => {
        for (const record of [2, 3, 7, 8, 9, 10]) {
          await open(record, record === 10 ? 'event=8' : '');
          const before = await state();
          const original = await page.evaluate(() => matchData.record.events[renderer._editorial.frame.sourceEventIndex].data.interaction.prompt_blocks.find(b => b.key === 'game_view').content);
          const observation = page.locator('#editorial-observation');
          const size = await observation.evaluate(n => ({height: n.clientHeight, content: n.scrollHeight}));
          assert.ok(size.content <= size.height + 1, 'Record ' + record + ': ' + JSON.stringify(size));
          assert.equal(await observation.textContent(), original);
          assert.equal(await page.locator('[data-observation-toggle]').isVisible(), false);
          assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
          assert.deepEqual(await state(), before);
          coverage.push({kind: 'initial-observation', record, width, ...size});
        }
      });
    }
    for (const width of [1440, 390]) {
      await page.setViewportSize({width, height: width === 390 ? 844 : 1000});
      await check('Explicit decision reference is visible and reaches exact evidence at ' + width, async () => {
        await open();
        assert.equal((await state()).event, 8);
        await reference();
        assert.equal(await page.locator('.editorial-ribbon [aria-current=true]').getAttribute('data-event-index'), '8');
      });
      await check('Observation expands and collapses without altering evidence at ' + width, async () => {
        await open();
        const original = await longObservation();
        const toggle = page.locator('[data-observation-toggle]');
        const before = await state();
        const observation = page.locator('.editorial-decision-row').first().locator('pre.preview-code');
        assert.equal(await observation.textContent(), original);
        assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
        const controlledId = await toggle.getAttribute('aria-controls');
        assert.ok(controlledId && await observation.getAttribute('id') === controlledId);
        const collapsed = await observation.evaluate(n => ({height: n.clientHeight, content: n.scrollHeight}));
        assert.ok(collapsed.content > collapsed.height, 'fixture observation actually overflows before expansion');
        await toggle.click();
        assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
        const expanded = await observation.evaluate(n => ({height: n.clientHeight, content: n.scrollHeight, width: innerWidth, scroll: document.documentElement.scrollWidth}));
        assert.ok(expanded.height >= expanded.content - 1, JSON.stringify(expanded));
        assert.ok(expanded.scroll <= expanded.width + 1, JSON.stringify(expanded));
        assert.equal(await observation.textContent(), original);
        assert.deepEqual(await state(), before);
        await toggle.click();
        assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
        assert.equal(await observation.textContent(), original);
        assert.deepEqual(await state(), before);
      });
      await check('Expansion preference survives decision changes and replay does not scroll at ' + width, async () => {
        await open();
        await longObservation();
        await page.locator('[data-observation-toggle]').click();
        await page.locator('#btn-next').click();
        assert.equal((await state()).event, 9);
        assert.equal(await page.locator('[data-observation-toggle]').getAttribute('aria-expanded'), 'true');
        assert.equal(await page.locator('.editorial-decision-row pre.preview-code').first().textContent(),
          await page.evaluate(() => matchData.record.events[9].data.interaction.prompt_blocks.find(b => b.key === 'game_view').content));
        await page.locator('#btn-prev').click();
        assert.equal((await state()).event, 8);
        assert.equal(await page.locator('[data-observation-toggle]').getAttribute('aria-expanded'), 'true');
        await page.locator('#controls-container').scrollIntoViewIfNeeded();
        const y = await page.evaluate(() => scrollY);
        const result = await primaryResult();
        await page.evaluate(() => document.querySelector('#btn-play').click());
        await page.waitForFunction(() => renderer._editorial.frame.sourceEventIndex > 8);
        await page.evaluate(() => document.querySelector('#btn-play').click());
        assert.ok(Math.abs(await page.evaluate(() => scrollY) - y) <= 2, 'playback must preserve the reading position');
        assert.equal(await primaryResult(), result, 'final outcome does not follow historical selection');
      });
    }
    await page.setViewportSize({width: 1440, height: 1000});
    await check('Opening without a reference keeps the contextual opening and exposes the current selection', async () => {
      await open(10, '');
      assert.equal(await page.evaluate(() => scrollY), 0);
      const event = (await state()).event;
      assert.ok(Number.isInteger(event));
      await reference(); assert.equal((await state()).event, event);
    });
    for (const item of [{record: 9, query: 'event=4', event: 4}, {record: 9, query: 'event=5', event: 5},
      {record: 9, query: 'turn=1', event: 4}, {record: 4, query: 'event=5', event: 5},
      {record: 3, query: 'event=6', event: 6}]) {
      await check('Reference ' + item.record + '/' + item.query + ' retains source identity including non-gameplay', async () => {
        await open(item.record, item.query); assert.equal((await state()).event, item.event); await reference();
        if (item.query === 'turn=1') assert.match(await page.locator('.editorial-hero').innerText(), /2 decisões/);
        if (item.record === 4) assert.equal(await page.locator('.editorial-ribbon button').count(), 0);
      });
    }
    await check('Reference and observation expansion are usable by keyboard without changing the technical tab', async () => {
      await open();
      await longObservation();
      await page.locator('[data-editorial-tab=event]').click();
      await page.locator('[data-reference-target]').focus(); await page.keyboard.press('Enter');
      assert.equal(await page.locator('#editorial-decision').evaluate(n => n === document.activeElement), true);
      const before = await state();
      await page.locator('[data-observation-toggle]').focus(); await page.keyboard.press('Space');
      assert.equal(await page.locator('[data-observation-toggle]').getAttribute('aria-expanded'), 'true');
      assert.equal(await page.locator('[data-editorial-tab=event]').getAttribute('aria-selected'), 'true');
      assert.deepEqual(await state(), before);
      await page.keyboard.press('Space');
      assert.equal(await page.locator('[data-observation-toggle]').getAttribute('aria-expanded'), 'false');
    });
    await check('Mobile touch reaches the selected evidence and expands its exact observation', async () => {
      const context = await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true});
      try {
        const mobile = await context.newPage();
        mobile.on('pageerror', e => errors.push(e.message));
        mobile.on('request', r => {if (/^https?:/.test(r.url())) network.push(r.url());});
        await mobile.goto(pathToFileURL(artifact).href + '?skin=debug&match=matches%2Frecord-10.json&event=8');
        await mobile.waitForFunction(() => typeof renderer !== 'undefined' && renderer?._editorial);
        const original = await longObservation(mobile);
        await mobile.locator('[data-reference-target]').tap();
        assert.equal(await mobile.locator('#editorial-decision').evaluate(n => n === document.activeElement), true);
        await mobile.locator('[data-observation-toggle]').tap();
        assert.equal(await mobile.locator('[data-observation-toggle]').getAttribute('aria-expanded'), 'true');
        assert.equal(await mobile.locator('#editorial-observation').textContent(), original);
        assert.ok(await mobile.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      } finally {await context.close();}
    });
    const expected = [
      {record: 1, fields: ['choice', 'BLUE', 'correct', 'score', 'done'], noDraw: true},
      {record: 5, fields: ['agreement', 'reason', 'accepted', 'utilities', 'Well', 'Mill', '12'], noDraw: true},
      {record: 6, fields: ['accepted', 'reason', 'agreement', 'price', '12'], noDraw: true},
      {record: 8, fields: ['energy', 'score', '18', 'done'], noDraw: true},
      {record: 9, fields: ['resolution', 'nocaute_simultaneo', 'hp', '0'], noDraw: true},
      {record: 4, fields: ['Bob', 'forfeit', 'parse_failure', 'resolution_status', 'invalid_response', 'winner', 'null', 'ended'], noDraw: true},
    ];
    for (const item of expected) await check('Recorded outcome fields are readable without JSON: Record ' + item.record, async () => {
      await open(item.record);
      const primary = await primaryResult();
      for (const field of item.fields) assert.ok(primary.includes(field), field + ' missing from primary result');
      if (item.noDraw) assert.doesNotMatch(primary, /\bEmpate\b/i, 'null or equal scores do not imply a viewer-classified draw');
      const raw = await page.evaluate(() => ({game: matchData.record.game, id: matchData.record.match_id, final: matchData.record.final_state}));
      coverage.push({record: item.record, game: raw.game, matchId: raw.id, fields: item.fields});
    });
    if (historical) await check('Historical draw is a recorded reason; evidence link preserves the historical export', async () => {
      await open('matches/match_a1ec699b.json', 'event=13', historical);
      assert.equal((await state()).event, 13); await reference();
      assert.ok((await primaryResult()).includes('draw'));
      const copied = await page.evaluate(() => DebugEvidence.reference(matchData, renderer._frame));
      assert.ok(copied.includes('historical.html'));
      assert.ok(copied.includes('event=13'));
    });
    await check('Arbitrary final fields preserve zero, false, null, empty text and escaped markup', async () => {
      await open();
      const before = await state();
      const payload = '<img src=x onerror="window.__outcomeExecuted=true">';
      const shown = await page.evaluate(payload => {
        const data = {...matchData, record: structuredClone(matchData.record)};
        data.record.winner = null; delete data.record.metadata.match.outcome;
        data.record.final_state = {arbitrary_count: 0, arbitrary_enabled: false, arbitrary_pending: null,
          arbitrary_annotation: '', arbitrary_markup: payload, arbitrary_list: [], arbitrary_object: {},
          arbitrary_map: {zero: 0, disabled: false, pending: null, blank: ''},
          nested_payload: {items: [{detail: 'kept in full state'}]},
          _turn_count: 27, _first_player_idx: 0};
        const Renderer = renderer.constructor; renderer.destroy(); renderer = new Renderer();
        renderer.init(viewerContainer, data); renderer.renderFrame(data.frames[0]);
        const root = document.querySelector('[data-outcome-summary]');
        return {text: root.textContent, fields: Object.fromEntries([...root.querySelectorAll('.outcome-facts > div')].map(n => [n.querySelector(':scope > dt').textContent, n.querySelector(':scope > dd').textContent]))};
      }, payload);
      assert.equal(shown.fields.arbitrary_count, '0');
      assert.equal(shown.fields.arbitrary_enabled, 'Não');
      assert.equal(shown.fields.arbitrary_pending, 'Sem valor (null)');
      assert.equal(shown.fields.arbitrary_annotation, 'Texto vazio');
      assert.equal(shown.fields.arbitrary_list, 'Lista vazia');
      assert.equal(shown.fields.arbitrary_object, 'Nenhum campo registrado');
      assert.equal(shown.fields.arbitrary_markup, payload);
      assert.ok(shown.fields.arbitrary_map.includes('zero0disabledNãopendingSem valor (null)blankTexto vazio'));
      assert.doesNotMatch(shown.text, /\bEmpate\b|\bvenceu\b|\bsucesso\b/i);
      assert.doesNotMatch(shown.text, /_turn_count|_first_player_idx/);
      assert.match(shown.text, /Prévia de \d+ de \d+ campos/);
      await page.locator('[data-outcome-summary] a').click();
      assert.equal(await page.locator('#editorial-final-details').getAttribute('open'), '');
      assert.equal(await page.locator('[data-outcome-summary] img').count(), 0);
      assert.equal(await page.evaluate(() => window.__outcomeExecuted), undefined);
      assert.equal((await state()).record, before.record);
      assert.equal((await state()).projection, before.projection);
    });
    for (const winner of ['absent', null, 0, '']) await check('Winner distinction is retained for ' + JSON.stringify(winner), async () => {
      await open();
      const shown = await page.evaluate(winner => {
        const data = {...matchData, record: structuredClone(matchData.record)};
        if (winner === 'absent') delete data.record.winner; else data.record.winner = winner;
        delete data.record.metadata.match.outcome;
        data.record.final_state = {score: 18, done: true};
        const Renderer = renderer.constructor; renderer.destroy(); renderer = new Renderer();
        renderer.init(viewerContainer, data); renderer.renderFrame(data.frames[0]);
        return {hero: document.querySelector('.editorial-hero').textContent,
          summary: document.querySelector('[data-outcome-summary]').textContent};
      }, winner);
      assert.doesNotMatch(shown.summary, /Empate/i);
      if (winner === 'absent') assert.match(shown.summary, /Não registrado/);
      else if (winner === null) assert.match(shown.summary, /null/);
      else if (winner === 0) assert.match(shown.hero, /Vencedor 0/);
      else assert.match(shown.summary, /Texto vazio/i);
    });
    for (const reason of ['absent', null, '']) await check('Absent/null/empty reason does not become an inferred outcome: ' + JSON.stringify(reason), async () => {
      await open();
      const shown = await page.evaluate(reason => {
        const data = {...matchData, record: structuredClone(matchData.record)};
        data.record.winner = null; delete data.record.metadata.match.outcome;
        data.record.final_state = {score: 0, done: false};
        if (reason !== 'absent') data.record.final_state.reason = reason;
        const Renderer = renderer.constructor; renderer.destroy(); renderer = new Renderer();
        renderer.init(viewerContainer, data); renderer.renderFrame(data.frames[0]);
        return {hero: document.querySelector('.editorial-hero').textContent,
          summary: document.querySelector('[data-outcome-summary]').textContent};
      }, reason);
      assert.match(shown.hero, /Estado final registrado/);
      assert.doesNotMatch(shown.summary, /Empate|venceu|sucesso/i);
      if (reason === null) assert.match(shown.summary, /reason[\s\S]*null/);
      else if (reason === '') assert.match(shown.summary, /reason[\s\S]*Texto vazio/i);
    });
    for (const variant of ['fallback', 'absent', 'empty', 'null', 'short']) await check('Observation expansion respects the recorded input kind: ' + variant, async () => {
      await open();
      const before = await state();
      const expected = await page.evaluate(variant => {
        const data = {...matchData, record: structuredClone(matchData.record)};
        const interaction = data.record.events[data.frames[0].sourceEventIndex].data.interaction;
        interaction.prompt_blocks = [];
        if (variant === 'absent') delete interaction.prompt_text;
        else interaction.prompt_text = variant === 'fallback' ? 'Whole composed prompt <preserved> & literal.\n'.repeat(30) : variant === 'empty' ? '' : variant === 'null' ? null : 'Short recorded prompt.';
        const Renderer = renderer.constructor; renderer.destroy(); renderer = new Renderer();
        renderer.init(viewerContainer, data); renderer.renderFrame(data.frames[0]);
        return interaction.prompt_text;
      }, variant);
      if (variant === 'absent') {
        assert.equal(await page.locator('#editorial-observation').count(), 0);
        assert.equal(await page.locator('[data-observation-toggle]').count(), 0);
      } else {
        assert.equal(await page.locator('#editorial-observation').textContent(), expected === null ? 'null' : expected);
        if (variant === 'fallback') {
          assert.match(await page.locator('[data-observation-toggle]').innerText(), /Expandir prompt/);
          await page.locator('[data-observation-toggle]').click();
          assert.equal(await page.locator('[data-observation-toggle]').getAttribute('aria-expanded'), 'true');
          assert.equal(await page.locator('#editorial-observation').textContent(), expected);
          assert.match(await page.locator('.editorial-decision-row').first().innerText(), /não equivale à observação isolada/);
        } else {
          assert.equal(await page.locator('[data-observation-toggle]').isVisible(), false, 'short or empty input needs no expansion control');
        }
      }
      assert.equal((await state()).record, before.record);
      assert.equal((await state()).projection, before.projection);
    });
    if (fixtures) await check('Eight provider-free Players retain exact observation and evidence navigation', async () => {
      await open(null, 'event=0', path.join(fixtures, 'eight_mock.html'));
      assert.equal(await page.locator('.person').count(), 8);
      const first = await page.evaluate(() => matchData.frames[0].sourceEventIndex);
      await open(null, 'event=' + first, path.join(fixtures, 'eight_mock.html'));
      await reference();
      const before = await state();
      await page.locator('#btn-next').click();
      const after = await state(); assert.equal(after.record, before.record); assert.equal(after.projection, before.projection);
      const expected = await page.evaluate(() => matchData.record.events[renderer._frame.sourceEventIndex].data.interaction.prompt_blocks.find(b => b.key === 'game_view').content);
      assert.equal(await page.locator('#editorial-observation').textContent(), expected);
      assert.doesNotMatch(await page.locator('[data-decision-meta]').innerText(), /Modelo solicitado/);
    });
    await check('Offline error-free inspection', async () => {assert.deepEqual(errors, []); assert.deepEqual(network, []);});
    const receipt = {status: failures.length ? 'FAIL' : 'PASS', checks, failures, errors, externalRequests: network, coverage,
      artifact: {path: artifact, sha256: crypto.createHash('sha256').update(await fs.readFile(artifact)).digest('hex')},
      scope: 'Offline browser presentation of preserved Records; no engine, providers or Games executed.'};
    await fs.writeFile(path.join(out, 'usability-validation.json'), JSON.stringify(receipt, null, 2) + '\n');
    console.log(JSON.stringify(receipt)); if (failures.length) process.exitCode = 1;
  } finally {await browser.close();}
})().catch(e => {console.error(e); process.exitCode = 1;});
