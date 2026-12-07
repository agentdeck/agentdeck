/* SPEC-DEBUG-VIEWER D1/D4/D5/D8: generic evidence, not a two-LLM template.
 * Build inputs with generality_fixture.py; this test never executes a provider.
 * Usage: node check_generality.cjs /path/to/fixture-directory
 */
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const {pathToFileURL} = require('node:url');
const {chromium} = require(process.env.DEBUG_PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const root = path.resolve(process.argv[2]);
  const inputs = JSON.parse(await fs.readFile(path.join(root, 'generality-inputs.json'), 'utf8'));
  const browser = await chromium.launch({executablePath: process.env.DEBUG_CHROMIUM_PATH, args: ['--no-sandbox']});
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  const checks = [], failures = [], errors = [], network = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('request', r => {if (/^https?:/.test(r.url())) network.push(r.url());});
  async function check(name, run) {
    try {await run(); checks.push(name);} catch (error) {failures.push({name, error: error.message});}
  }
  async function open(name, query = '') {
    await page.goto(pathToFileURL(path.join(root, name + '.html')).href + query);
    await page.waitForFunction(() => typeof renderer !== 'undefined' && renderer?._editorial);
  }
  async function narrative() {
    return page.locator('.editorial-decision-row').first().innerText();
  }
  try {
    for (const name of ['eight_mock', 'long_names', 'human_mock', 'custom_prompt', 'simultaneous']) {
      await open(name);
      const raw = await page.evaluate(() => POC_FILES[matchData.embeddedFile]);
      const source = await fs.readFile(inputs.cases[name].source, 'utf8');
      await check(name + ': embedded Record bytes and source hash remain exact', async () => {
        assert.equal(raw, source);
        if (inputs.cases[name].sha256) assert.equal(crypto.createHash('sha256').update(source).digest('hex'), inputs.cases[name].sha256);
      });
      for (const width of [1440, 768, 390, 320]) {
        await page.setViewportSize({width, height: 1000});
        await check(name + ': no page overflow at ' + width, async () => {
          const size = await page.evaluate(() => ({width: innerWidth, scroll: document.documentElement.scrollWidth}));
          assert.ok(size.scroll <= size.width + 1, JSON.stringify(size));
        });
      }
    }
    await open('eight_mock');
    await check('Eight provider-free Players remain individually navigable', async () => {
      const ids = await page.evaluate(() => matchData.record.players);
      assert.equal(ids.length, 8);
      assert.equal(await page.locator('.person').count(), 8);
      for (const [index, id] of ids.entries()) assert.ok((await page.locator('.person').nth(index).innerText()).includes(id));
      for (const button of await page.locator('.editorial-ribbon button').all()) {
        await button.click();
        const selected = await page.evaluate(() => ({id: renderer._frame.player, event: renderer._frame.sourceEventIndex, index: timeline.currentFrame}));
        assert.ok(ids.includes(selected.id));
        assert.equal(new URL(page.url()).searchParams.get('event'), String(selected.event));
        assert.ok((await page.locator('[data-decision-title]').innerText()).includes(selected.id));
      }
    });
    await check('Provider-free configuration does not imply a lost model', async () => {
      assert.doesNotMatch(await page.locator('[data-decision-meta]').innerText(), /Modelo solicitado|modelo não registrado/i);
      assert.doesNotMatch(await page.locator('#editorial-players .chapter-intro').innerText(), /Compare os modelos/);
    });
    await open('long_names');
    await check('Long identities are preserved completely, not truncated or replaced', async () => {
      const ids = await page.evaluate(() => matchData.record.players);
      for (const [i, id] of ids.entries()) assert.equal(await page.locator('.person h3').nth(i).textContent(), 'Player ' + id);
    });
    await open('human_mock');
    await check('Human and Mock Player decisions do not acquire model requirements', async () => {
      for (const button of await page.locator('.editorial-ribbon button').all()) {
        await button.click();
        assert.doesNotMatch(await page.locator('[data-decision-meta]').innerText(), /Modelo solicitado|modelo não registrado/i);
      }
    });
    await open('custom_prompt');
    await check('Custom composer shows the exact full prompt without claiming an isolated observation', async () => {
      const prompt = await page.evaluate(() => matchData.record.events[renderer._frame.sourceEventIndex].data.interaction.prompt_text);
      assert.equal(await page.locator('.editorial-decision-row').first().locator('pre').textContent(), prompt);
      assert.match(await narrative(), /Prompt completo preservado/);
      assert.match(await narrative(), /game_view não registrado separadamente/);
      assert.doesNotMatch(await narrative(), /Observação textual não registrada neste evento/);
      const copied = await page.evaluate(() => DebugEvidence.reference(matchData, renderer._frame));
      assert.ok(copied.includes('PROMPT DA INTERAÇÃO · TEXTO PRESERVADO\n' + prompt + '\nFonte: interaction.prompt_text;'));
      assert.match(copied, /não equivale à observação isolada nem ao contexto completo do provider/);
    });
    await open('simultaneous', '?turn=999&event=0');
    await check('Joint event does not invent a Player, Controller, model or turn', async () => {
      assert.equal(await page.evaluate(() => renderer._frame.turnNumber == null), true);
      const title = await page.locator('[data-decision-title]').innerText();
      const meta = await page.locator('[data-decision-meta]').innerText();
      assert.doesNotMatch(title, /Player null|Player undefined|Controller não registrado/);
      assert.doesNotMatch(meta, /Turno \d|Modelo solicitado/);
      assert.doesNotMatch(await page.locator('.editorial-narrative').innerText(), /Resposta original do Player|Reconhecimento pelo Controller não registrado/);
      assert.doesNotMatch(await page.locator('.editorial-ribbon').innerText(), /null|undefined/);
      assert.doesNotMatch(await page.locator('#controls-container').innerText(), /turno \d|turno null|turno undefined/i);
      await page.locator('.editorial-ribbon button').first().click();
      assert.equal(new URL(page.url()).searchParams.get('event'), '0');
      assert.equal(new URL(page.url()).searchParams.has('turn'), false);
      await page.locator('[data-editorial-tab="event"]').click();
      assert.deepEqual(JSON.parse(await page.locator('#editorial-evidence').textContent()), await page.evaluate(() => matchData.record.events[0]));
      assert.deepEqual(await page.evaluate(() => renderer._frame.surfaceFrame.action.value), {joint: 'SETTLE'});
      const selected = page.url();
      await page.goto(selected);
      await page.waitForFunction(() => typeof renderer !== 'undefined' && renderer?._editorial);
      assert.equal(await page.evaluate(() => renderer._frame.sourceEventIndex), 0);
      const ref = await page.evaluate(() => DebugEvidence.reference(matchData, renderer._frame));
      assert.doesNotMatch(ref, /Player:\s*(null|undefined)|Turno:\s*1\b/i);
    });
    // Metadata variations are presentation fixtures, never claims about real LLM calls.
    for (const [name, models] of [
      ['identical', ['model-a', 'model-a']],
      ['different', ['model-a', 'model-b']],
      ['missing', ['model-a', null]],
    ]) {
      await open('human_mock');
      await page.evaluate(models => {
        const data = {...matchData, record: structuredClone(matchData.record)};
        data.record.players.forEach((id, i) => {
          data.record.metadata.player_configs[id] = {name: id, type: 'LLMPlayer', module: 'fixture', provider: 'fixture', controller: {type: 'FixtureController'}};
          if (models[i] !== null) data.record.metadata.player_configs[id].model = models[i];
        });
        const Renderer = renderer.constructor;
        renderer.destroy(); matchData = data; renderer = new Renderer(); renderer.init(viewerContainer, data);
        renderer.renderFrame(data.frames[0]);
      }, models);
      await check(name + ': model identity remains associated with each Player', async () => {
        const ids = await page.evaluate(() => matchData.record.players);
        const lead = await page.locator('.hero .lead').innerText();
        assert.doesNotMatch(lead, /por todos/);
        for (let i = 0; i < ids.length; i++) {
          if (models[i] !== null) assert.ok(lead.includes(ids[i] + ' (' + models[i] + ')'), lead);
          else assert.ok(lead.includes(ids[i]) && /modelo não registrado/i.test(lead), lead);
        }
        if (models.includes(null)) {
          const frame = await page.evaluate(id => matchData.frames.find(f => f.player === id).sourceEventIndex, ids[1]);
          await page.locator('.editorial-ribbon [data-event-index="' + frame + '"]').click();
          assert.match(await page.locator('[data-decision-meta]').innerText(), /Modelo solicitado: Não registrado/);
        }
      });
    }
    for (const kind of ['empty', 'null', 'absent']) {
      await open('custom_prompt');
      await page.evaluate(kind => {
        const data = {...matchData, record: structuredClone(matchData.record)};
        const interaction = data.record.events[data.frames[0].sourceEventIndex].data.interaction;
        interaction.prompt_blocks = [];
        if (kind === 'absent') delete interaction.prompt_text;
        else interaction.prompt_text = kind === 'empty' ? '' : null;
        const Renderer = renderer.constructor;
        renderer.destroy(); matchData = data; renderer = new Renderer(); renderer.init(viewerContainer, data);
        renderer.renderFrame(data.frames[0]);
      }, kind);
      await check(kind + ': prompt fallback preserves empty/null/absent distinctions', async () => {
        const row = page.locator('.editorial-decision-row').first();
        const shown = await row.innerText();
        const copied = await page.evaluate(() => DebugEvidence.reference(matchData, renderer._frame));
        const promptLabel = 'PROMPT DA INTERAÇÃO · TEXTO PRESERVADO\n';
        if (kind === 'empty') {
          assert.equal(await row.locator('pre').textContent(), '');
          assert.match(shown, /Texto vazio registrado/);
          assert.ok(copied.includes(promptLabel + '\nFonte: interaction.prompt_text;'));
          assert.match(shown, /Prompt completo preservado/);
        } else if (kind === 'null') {
          assert.equal(await row.locator('pre').textContent(), 'null');
          assert.match(shown, /registrado como null/);
          assert.ok(copied.includes(promptLabel + 'null\nFonte: interaction.prompt_text;'));
          assert.doesNotMatch(shown, /Prompt completo preservado/);
        } else {
          assert.equal(await row.locator('pre').count(), 0);
          assert.ok(!copied.includes(promptLabel));
          assert.match(shown, /Observação e prompt textual não registrados/);
        }
      });
    }
    await check('No JavaScript errors or external HTTP requests', async () => {
      assert.deepEqual(errors, []); assert.deepEqual(network, []);
    });
    const receipt = {status: failures.length ? 'FAIL' : 'PASS', checks, failures, errors, externalRequests: network,
      scope: 'Five exported cases plus in-memory model metadata variations; no provider calls; simultaneous case is synthetic.'};
    await fs.writeFile(path.join(root, 'generality-regression.json'), JSON.stringify(receipt, null, 2) + '\n');
    console.log(JSON.stringify(receipt));
    if (failures.length) process.exitCode = 1;
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
