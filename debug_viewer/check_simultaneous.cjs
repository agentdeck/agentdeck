/* Offline acceptance: exact per-decision evidence and a separate joint transition. */
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require(process.env.DEBUG_PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const root = path.resolve(process.argv[2]);
  const browser = await chromium.launch({executablePath: process.env.DEBUG_CHROMIUM_PATH,
    args: ['--no-sandbox', '--use-angle=swiftshader', '--enable-unsafe-swiftshader']});
  const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
  const errors = [], checks = [], failures = [];
  page.on('pageerror', error => errors.push(error.message));
  async function check(name, fn) {
    try {await fn(); checks.push(name);} catch (error) {failures.push({name, error: error.message});}
  }
  async function open(name) {
    await page.goto(pathToFileURL(path.join(root, name + '.html')).href);
    await page.waitForFunction(() => typeof renderer !== 'undefined' && renderer?._editorial);
  }
  try {
    await open('resolved');
    await check('Six decision frames and two separately sourced resolutions', async () => {
      assert.equal(await page.evaluate(() => matchData.frames.length), 6);
      assert.deepEqual(await page.evaluate(() => matchData.resolutions.map(r => r.sourceEventIndex)), [3, 7]);
      assert.equal(await page.locator('.editorial-ribbon button').count(), 6);
      assert.equal(await page.evaluate(() => matchData.frames.every(f => Object.keys(f.surfaceFrame.state_delta).length === 0)), true);
    });
    await check('Each collected response is individually navigable and not an applied no-op', async () => {
      for (let index = 0; index < 6; index++) {
        await page.locator('.editorial-ribbon button').nth(index).click();
        const expected = await page.evaluate(() => matchData.record.events[renderer._frame.sourceEventIndex].data.interaction.response_text);
        assert.equal(await page.locator('.quoted-response').textContent(), expected);
        const text = await page.locator('.editorial-narrative').innerText();
        assert.match(text, /Decisão coletada · resolução conjunta/);
        assert.doesNotMatch(text, /Nenhuma diferença|mudança de estado|0 de 0 alterações/);
        assert.equal(await page.locator('.editorial-narrative [data-event-index]').count(), 1);
      }
    });
    await check('Shared resolution exposes one canonical delta and links every selected decision', async () => {
      await page.locator('.editorial-ribbon button').first().click();
      await page.locator('.editorial-narrative [data-event-index]').click();
      assert.equal(new URL(page.url()).searchParams.get('event'), '3');
      const selected = page.locator('#debug-selected-event');
      assert.match(await selected.innerText(), /Resolução conjunta/);
      const phaseRow = selected.locator('dt').filter({hasText: /^Fase$/});
      assert.equal(await phaseRow.evaluate(el => el.nextElementSibling.textContent), '1');
      assert.match(await selected.innerText(), /não é atribuída a um Player individual/);
      assert.equal(await selected.locator('[data-event-index]').count(), 3);
      const details = selected.locator('details').filter({has: page.locator('summary', {hasText: 'Delta da resolução conjunta'})});
      await details.locator('summary').click();
      const projected = await page.evaluate(() => matchData.resolutions[0].state_delta);
      assert.deepEqual(JSON.parse(await details.locator('pre').textContent()), projected);
      await selected.locator('[data-event-index]').nth(1).click();
      assert.equal(await page.evaluate(() => renderer._frame.player), 'Bob');
    });
    await check('Exact evidence copy links the resolution without claiming an individual delta', async () => {
      const text = await page.evaluate(() => DebugEvidence.reference(matchData, renderer._frame));
      assert.match(text, /COLETA SIMULTÂNEA/);
      assert.match(text, /events\[3\]/);
      assert.doesNotMatch(text, /MUDANÇAS REGISTRADAS/);
    });
    await check('Neutral completion and recorded counts remain visible without a draw', async () => {
      const text = await page.locator('#editorial-result').innerText();
      assert.match(text, /completed/);
      assert.match(text, /resolved_phase_count/);
      assert.doesNotMatch(text, /empate|draw/i);
    });
    for (const width of [1440, 768, 390, 320]) {
      await page.setViewportSize({width, height: 1000});
      await check('Existing layout contains simultaneous content at ' + width, async () => {
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true);
      });
    }
    await open('unresolved');
    await check('Failed collection keeps earlier response and no invented transition', async () => {
      assert.equal(await page.evaluate(() => matchData.frames.length), 1);
      assert.equal(await page.evaluate(() => matchData.resolutions.length), 0);
      assert.equal(await page.locator('.quoted-response').textContent(), 'ACTION: A');
      const text = await page.locator('.editorial-narrative').innerText();
      assert.match(text, /Coleta sem resolução registrada/);
      assert.equal(await page.locator('.editorial-narrative [data-event-index]').count(), 0);
      assert.doesNotMatch(text, /Nenhuma diferença|mudança de estado/);
      assert.deepEqual(await page.evaluate(() => matchData.finalState), {round: 0, choices: {}});
    });
    await check('No browser exceptions', async () => assert.deepEqual(errors, []));
    await check('Failed-response phase uses canonical payload attribution', async () => {
      await page.goto(pathToFileURL(path.join(root, 'unresolved.html')).href + '?event=1');
      await page.waitForSelector('#debug-selected-event:not([hidden])');
      const phaseRow = page.locator('#debug-selected-event dt').filter({hasText: /^Fase$/});
      assert.equal(await phaseRow.evaluate(el => el.nextElementSibling.textContent), '1');
    });
  } finally {
    await browser.close();
    const report = {checks, failures, errors, external_provider_calls: 0};
    await fs.writeFile(path.join(root, 'debug-simultaneous-acceptance.json'), JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify(report, null, 2));
    if (failures.length) process.exitCode = 1;
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
