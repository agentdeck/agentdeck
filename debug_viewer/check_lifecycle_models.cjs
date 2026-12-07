/* SPEC-DEBUG-VIEWER D1/D3/D4/D6: lifecycle call identity, model and configuration scope.
 * Usage: node check_lifecycle_models.cjs /path/to/export-root
 * Uses fixtures/human_mock.html. All added calls/models are explicitly synthetic,
 * in-memory presentation cases; no provider, engine run or source Record mutation.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const {pathToFileURL} = require('node:url');
const {chromium} = require(process.env.DEBUG_PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const root = path.resolve(process.argv[2]);
  const artifact = path.join(root, 'fixtures/human_mock.html');
  const manifest = JSON.parse(await fs.readFile(path.join(root, 'fixtures/generality-inputs.json'), 'utf8'));
  const sourceFile = manifest.cases.human_mock.source;
  const sourceBefore = await fs.readFile(sourceFile, 'utf8');
  const checks = [], failures = [], errors = [], externalRequests = [], configurationCases = [];
  const browser = await chromium.launch({executablePath: process.env.DEBUG_CHROMIUM_PATH, args: ['--no-sandbox']});
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  page.on('pageerror', e => errors.push(e.message));
  page.on('request', r => {if (/^https?:/.test(r.url())) externalRequests.push(r.url());});
  await page.route(/^https?:/, route => route.abort());
  const sha = value => crypto.createHash('sha256').update(value).digest('hex');
  async function check(name, run) {
    try {await run(); checks.push(name);} catch (e) {failures.push({name, error: e.stack});}
  }
  async function open() {
    await page.goto(pathToFileURL(artifact).href);
    await page.waitForFunction(() => typeof renderer !== 'undefined' && renderer?._editorial);
  }
  async function install({events = [], config = {}, otherConfig = {}} = {}) {
    await open();
    return page.evaluate(({events, config, otherConfig}) => {
      timeline.pause();
      const data = {...matchData, record: structuredClone(matchData.record)};
      const record = data.record, [id, other] = record.players;
      // Fixture class names deliberately convey no provider applicability.
      record.metadata.player_configs[id] = {type: 'FixturePolicy', ...config};
      record.metadata.player_configs[other] = {type: 'FixturePolicy', ...otherConfig};
      for (const event of record.events) {
        for (const interaction of [event.data, event.data?.interaction]) {
          if (!interaction) continue;
          delete interaction.provider_call;
          delete interaction.usage_info;
        }
      }
      const added = events.map((spec, ordinal) => {
        const index = record.events.length;
        const phase = spec.phase || 'handshake';
        const kind = spec.kind || (phase === 'handshake' ? 'complete' : 'conclusion');
        const type = phase === 'handshake' ? 'player_handshake_' + kind : 'player_conclusion';
        const token = spec.token || phase + '-' + ordinal;
        const payload = {
          player: id,
          prompt_text: 'SYNTHETIC PROMPT ' + token,
          response_text: 'SYNTHETIC RESPONSE ' + token,
          ...(phase === 'handshake' ? {accepted: true} : {}),
          fixture_note: 'Synthetic browser fixture; never sent to a provider',
        };
        if (kind === 'start' || spec.responseKind === 'missing') delete payload.response_text;
        if (spec.evidence !== 'none') {
          if (spec.evidence === 'usage') payload.usage_info = {provider: 'synthetic-provider', model: 'synthetic-usage-only-model'};
          else {
            const args = {input: [{role: 'user', content: payload.prompt_text}]};
            const response = {response_text: payload.response_text, response_complete: true};
            if (Object.hasOwn(spec, 'requested')) args.model = spec.requested;
            if (Object.hasOwn(spec, 'returned')) response.provider_model = spec.returned;
            payload.provider_call = {
              call_id: 'synthetic-call-' + token,
              composed_input: {instructions: 'SYNTHETIC INSTRUCTIONS ' + token, messages: [{role: 'user', content: payload.prompt_text}]},
              sdk_request: {sdk: 'synthetic', method: 'synthetic.not_called', arguments: args},
              sdk_response: response,
            };
          }
        }
        record.events.push({type, timestamp: 1900000000 + ordinal, data: payload});
        return {index, phase, type, token};
      });
      data.lifecycle = RecordLoader._extractLifecycle(record.events);
      data.metadata = RecordLoader._normalizeMetadata(record.metadata);
      const Renderer = renderer.constructor;
      renderer.destroy(); matchData = data; renderer = new Renderer();
      renderer.init(viewerContainer, data); renderer.renderFrame(data.frames[0]);
      return {id, other, added};
    }, {events, config, otherConfig});
  }
  async function stat(node, label) {
    return node.locator('.debug-extra-stats > div').filter({has: page.locator('small', {hasText: new RegExp('^' + label + '$')})}).locator('strong').textContent();
  }
  async function configValue(node, label) {
    return node.locator('dl > div').filter({has: page.locator('dt', {hasText: new RegExp('^' + label + '$')})}).locator('dd').first().textContent();
  }
  async function selectExact(index) {
    // Use a real phase occurrence control rather than bypassing its event binding.
    const button = page.locator('#editorial-players .debug-extra-player button[data-event-index="' + index + '"]').first();
    await button.evaluate(n => {for (let p = n.parentElement; p; p = p.parentElement) if (p.tagName === 'DETAILS') p.open = true;});
    await button.click();
    assert.equal(new URL(page.url()).searchParams.get('event'), String(index));
    assert.equal(new URL(page.url()).searchParams.has('turn'), false);
    assert.equal(await page.locator('#editorial-decision').isVisible(), false);
    assert.equal(await page.locator('#debug-selected-event').isVisible(), true);
    assert.equal(await page.evaluate(() => timeline.isPlaying), false);
    const original = await page.evaluate(index => matchData.record.events[index], index);
    const raw = await page.locator('#debug-selected-event pre').first().textContent();
    assert.deepEqual(JSON.parse(raw), original);
    return page.locator('#debug-selected-event');
  }

  try {
    await open();
    await check('Export embeds the exact offline source Record', async () => {
      assert.equal(await page.evaluate(() => POC_FILES[matchData.embeddedFile]), sourceBefore);
      assert.equal(sha(sourceBefore), manifest.cases.human_mock.sha256);
    });
    const repeated = await install({config: {model: 'configured-only', provider: 'synthetic-provider'}, events: [
      {phase: 'handshake', kind: 'start', evidence: 'none', token: 'h1-start'},
      {phase: 'handshake', requested: 'handshake-requested-1', returned: 'handshake-returned-1', token: 'h1'},
      {phase: 'handshake', kind: 'start', evidence: 'none', token: 'h2-start'},
      {phase: 'handshake', requested: 'handshake-requested-2', returned: 'handshake-returned-2', token: 'h2'},
      {phase: 'conclusion', requested: 'conclusion-requested-1', returned: 'conclusion-returned-1', token: 'c1'},
      {phase: 'conclusion', requested: 'conclusion-requested-2', returned: 'conclusion-returned-2', token: 'c2'},
    ]});
    for (const entry of repeated.added.filter(e => !e.token.endsWith('-start'))) {
      await check(entry.token + ': repeated phase retains its own request, response and source event', async () => {
        const node = page.locator('.debug-extra-' + entry.phase + '[data-source-event-index="' + entry.index + '"]');
        assert.equal(await node.count(), 1);
        const suffix = entry.token.slice(1);
        const requested = entry.phase + '-requested-' + suffix;
        const returned = entry.phase + '-returned-' + suffix;
        assert.equal(await stat(node, 'Modelo solicitado ao SDK'), requested);
        assert.equal(await stat(node, 'Modelo retornado'), returned);
        const request = JSON.parse(await node.locator('[data-key="' + entry.phase + '-' + entry.index + '-request"] pre').textContent());
        assert.equal(request.arguments.model, requested);
        assert.equal(request.arguments.input[0].content, 'SYNTHETIC PROMPT ' + entry.token);
        const response = JSON.parse(await node.locator('[data-key="' + entry.phase + '-' + entry.index + '-response"] pre').textContent());
        assert.equal(response.provider_model, returned);
        assert.equal(response.response_text, 'SYNTHETIC RESPONSE ' + entry.token);
        const phaseBody = node.locator('..');
        assert.ok((await phaseBody.textContent()).includes('SYNTHETIC RESPONSE ' + entry.token));
        const selected = await selectExact(entry.index);
        assert.equal(await stat(selected, 'Modelo solicitado ao SDK'), requested);
        assert.equal(await stat(selected, 'Modelo retornado'), returned);
        assert.equal(await configValue(page.locator('.debug-extra-player').first(), 'Modelo solicitado'), 'configured-only');
      });
    }
    for (const phase of ['handshake', 'conclusion']) {
      for (const kind of ['missing', 'null', 'empty']) {
        const spec = {phase, token: phase + '-' + kind};
        if (kind !== 'missing') spec.requested = spec.returned = kind === 'null' ? null : '';
        const fixture = await install({config: {model: 'configured-does-not-fill-evidence', provider: 'synthetic-provider'}, events: [spec]});
        const index = fixture.added[0].index;
        await check(phase + ': ' + kind + ' call model remains distinct and never falls back to configuration', async () => {
          const node = page.locator('.debug-extra-' + phase + '[data-source-event-index="' + index + '"]');
          const expected = kind === 'missing' ? 'Não registrado' : kind === 'null' ? 'null' : '';
          assert.equal(await stat(node, 'Modelo solicitado ao SDK'), expected);
          assert.equal(await stat(node, 'Modelo retornado'), expected);
          const selected = await selectExact(index);
          assert.equal(await stat(selected, 'Modelo solicitado ao SDK'), expected);
          assert.equal(await stat(selected, 'Modelo retornado'), expected);
          const raw = await page.evaluate(index => matchData.record.events[index].data.provider_call, index);
          assert.equal(Object.hasOwn(raw.sdk_request.arguments, 'model'), kind !== 'missing');
          assert.equal(Object.hasOwn(raw.sdk_response, 'provider_model'), kind !== 'missing');
        });
      }
    }
    const interrupted = await install({events: [
      {phase: 'handshake', token: 'previous-complete', requested: 'previous-model', returned: 'previous-resolved'},
      {phase: 'handshake', kind: 'start', evidence: 'none', token: 'next-start'},
      {phase: 'handshake', kind: 'abort', evidence: 'none', responseKind: 'missing', token: 'next-abort'},
    ]});
    await check('A later aborted Handshake never inherits the previous occurrence response or call', async () => {
      const index = interrupted.added[2].index;
      const body = page.locator('.debug-extra-handshake[data-source-event-index="' + index + '"]').locator('..');
      assert.doesNotMatch(await body.textContent(), /SYNTHETIC RESPONSE previous-complete|previous-model|previous-resolved/);
      assert.match(await body.textContent(), /Não registrado/);
      const entry = await page.evaluate(index => matchData.lifecycle.handshakes.find(e => e.sourceEventIndex === index), index);
      assert.equal(entry.status, 'aborted');
      assert.equal(Object.hasOwn(entry, 'responseText') && entry.responseText !== undefined, false);
      const selected = await selectExact(index);
      assert.match(await selected.textContent(), /Não há chamada vinculada a este evento/);
    });
    for (const phase of ['handshake', 'conclusion']) {
      const fixture = await install({config: {model: 'configured-without-call'}, events: [{phase, evidence: 'none'}]});
      await check(phase + ': absent call evidence remains explicit despite a configured model', async () => {
        const index = fixture.added[0].index;
        const node = page.locator('.debug-extra-' + phase + '[data-source-event-index="' + index + '"]');
        assert.match(await node.textContent(), /Não há chamada vinculada a este evento/);
        assert.doesNotMatch(await node.textContent(), /Modelo solicitado ao SDK|Modelo retornado|configured-without-call/);
        const selected = await selectExact(index);
        assert.match(await selected.textContent(), /Não há chamada vinculada a este evento/);
      });
    }
    await install();
    await check('Provider-free Players have no unsupported model/provider/temperature/output-limit rows in technical summaries', async () => {
      for (const card of await page.locator('.debug-extra-player').all()) {
        const labels = await card.locator(':scope > dl dt').allTextContents();
        for (const label of ['Modelo solicitado', 'Provider', 'Temperatura solicitada', 'Limite de saída solicitado']) assert.ok(!labels.includes(label), labels.join(', '));
      }
      const labels = await page.locator('#debug-participants th[scope="row"]').allTextContents();
      for (const label of ['Modelo solicitado', 'Provider', 'Temperatura', 'Limite de saída']) assert.ok(!labels.some(v => v.trim() === label), labels.join(', '));
      assert.doesNotMatch(await page.locator('.hero .lead').textContent(), /modelo não registrado|Modelo solicitado/);
    });
    for (const phase of ['handshake', 'conclusion']) {
      for (const evidence of ['call', 'usage']) {
        const fixture = await install({events: [{phase, evidence, requested: 'actual-call-only', returned: 'resolved-call-only'}]});
        await check(phase + ': direct ' + evidence + ' evidence establishes applicability without inventing configured model', async () => {
          const lead = await page.locator('.hero .lead').textContent();
          assert.ok(lead.includes(fixture.id + ' (modelo não registrado)'), lead);
          assert.ok(!lead.includes(fixture.other + ' (modelo não registrado)'), lead);
          assert.doesNotMatch(lead, /actual-call-only|resolved-call-only|synthetic-usage-only-model/);
          assert.equal(await configValue(page.locator('.debug-extra-player').first(), 'Modelo solicitado'), 'Não registrado');
          const row = page.locator('#debug-participants tr').filter({has: page.locator('th[scope="row"]', {hasText: /^Modelo solicitado/})});
          assert.deepEqual(await row.locator('td').allTextContents(), ['Não registrado', '—']);
          assert.match(await page.locator('#debug-participants').textContent(), /—: sem configuração ou evidência de provedor registrada para este Player/);
          assert.ok(!(await page.locator('.debug-extra-player').nth(1).locator(':scope > dl dt').allTextContents()).includes('Modelo solicitado'));
        });
      }
    }
    for (const value of [null, '']) {
      await install({config: {model: value}});
      await check('Explicit configured model ' + JSON.stringify(value) + ' remains recorded without becoming missing', async () => {
        assert.equal(await configValue(page.locator('.debug-extra-player').first(), 'Modelo solicitado'), value === null ? 'null' : '');
        const row = page.locator('#debug-participants tr').filter({has: page.locator('th[scope="row"]', {hasText: /^Modelo solicitado/})});
        const cells = await row.locator('td').allTextContents();
        assert.match(cells[0], value === null ? /null/ : /Texto vazio/);
        assert.doesNotMatch(cells[0], /Não registrado|—/);
        assert.equal(cells[1], '—');
      });
    }
    // These are evidence-preservation cases, not executable Player settings.
    // Fixed expected values cover root precedence and nested fallback separately.
    for (const parameter of [
      {key: 'temperature', editorial: 'Temperatura', technical: 'Temperatura solicitada', comparison: 'Temperatura', value: 0.25, alternative: 0.75},
      {key: 'max_tokens', editorial: 'Máximo de tokens', technical: 'Limite de saída solicitado', comparison: 'Limite de saída', value: 128, alternative: 512},
    ]) {
      const variants = [
        {name: 'absent in both locations', expected: undefined},
        {name: 'nested null only', nested: null, expected: null},
        {name: 'nested zero only', nested: 0, expected: 0},
        {name: 'nested value only', nested: parameter.alternative, expected: parameter.alternative},
        {name: 'root null only', root: null, expected: null},
        {name: 'root null overrides nested value', root: null, nested: parameter.alternative, expected: null},
        {name: 'root zero only', root: 0, expected: 0},
        {name: 'root zero overrides nested value', root: 0, nested: parameter.alternative, expected: 0},
        {name: 'root value only', root: parameter.value, expected: parameter.value},
        {name: 'root value overrides nested value', root: parameter.value, nested: parameter.alternative, expected: parameter.value},
        {name: 'root value overrides nested null', root: parameter.value, nested: null, expected: parameter.value},
      ];
      for (const providerBacked of [true, false]) {
        await check(parameter.key + ': root/nested precedence preserves absent, null, zero and values across all Player summaries (' + (providerBacked ? 'provider evidence' : 'provider-free') + ')', async () => {
          const problems = [];
          for (const variant of variants) {
            const config = providerBacked ? {provider: 'synthetic-provider', model: 'synthetic-configured-model'} : {};
            if (Object.hasOwn(variant, 'root')) config[parameter.key] = variant.root;
            if (Object.hasOwn(variant, 'nested')) config.config = {[parameter.key]: variant.nested};
            const fixture = await install({config});
            const actual = await page.evaluate(({parameter, id}) => {
              const editorial = [...document.querySelector('.person').querySelectorAll('.kv')]
                .find(n => n.querySelector('.key').textContent === parameter.editorial);
              const technical = [...document.querySelector('.debug-extra-player').querySelectorAll(':scope > dl > div')]
                .find(n => n.querySelector('dt').textContent === parameter.technical);
              const comparison = [...document.querySelectorAll('#debug-participants tr')]
                .find(n => n.querySelector('th[scope="row"]')?.childNodes[0]?.textContent.trim() === parameter.comparison);
              return {
                editorial: editorial?.querySelector('.val').textContent ?? null,
                technical: technical?.querySelector('dd').textContent ?? null,
                comparison: comparison ? [...comparison.querySelectorAll('td')].map(n => n.textContent) : null,
                preservedConfig: JSON.parse(document.querySelector('[data-key="' + CSS.escape('config-' + id) + '"] pre').textContent),
              };
            }, {parameter, id: fixture.id});
            const recorded = variant.expected !== undefined;
            const expected = {
              editorial: recorded ? String(variant.expected) : null,
              technical: recorded ? String(variant.expected) : providerBacked ? 'Não registrado' : null,
              comparison: recorded || providerBacked
                ? [recorded ? variant.expected === null ? 'Sem valor (null)' : String(variant.expected) : 'Não registrado', '—']
                : null,
              preservedConfig: {type: 'FixturePolicy', ...config},
            };
            const name = parameter.key + ' / ' + (providerBacked ? 'provider' : 'provider-free') + ' / ' + variant.name;
            configurationCases.push({name, expected, actual});
            if (JSON.stringify(actual) !== JSON.stringify(expected)) problems.push({name, expected, actual});
          }
          assert.deepEqual(problems, [], JSON.stringify(problems));
        });
      }
    }
    await check('Synthetic tests preserve original embedded and filesystem Record bytes; no JS failures or network', async () => {
      assert.equal(await page.evaluate(() => POC_FILES[matchData.embeddedFile]), sourceBefore);
      assert.equal(await fs.readFile(sourceFile, 'utf8'), sourceBefore);
      assert.deepEqual(errors, []);
      assert.deepEqual(externalRequests, []);
    });
    const receipt = {
      status: failures.length ? 'FAIL' : 'PASS', checks, failures, errors, externalRequests, configurationCases,
      artifact, artifact_sha256: sha(await fs.readFile(artifact)), source_sha256: sha(sourceBefore),
      scope: 'Offline exported Human/Mock baseline plus explicitly synthetic in-memory lifecycle/model variants. No provider calls or engine execution; original sources unchanged.',
    };
    await fs.writeFile(path.join(root, 'lifecycle-model-validation.json'), JSON.stringify(receipt, null, 2) + '\n');
    console.log(JSON.stringify(receipt));
    if (failures.length) process.exitCode = 1;
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
