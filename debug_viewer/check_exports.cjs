/* Two standalone exports share an origin but never another corpus's selection. */
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const { chromium } = require(process.env.DEBUG_PLAYWRIGHT_MODULE || 'playwright');

(async () => {
  const files = new Map([
    ['/a.html', await fs.readFile(process.argv[2])],
    ['/b.html', await fs.readFile(process.argv[3])],
  ]);
  const server = http.createServer((req, res) => {
    const file = files.get(new URL(req.url, 'http://localhost').pathname);
    res.writeHead(file ? 200 : 404, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(file || 'Not found');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const browser = await chromium.launch({ executablePath: process.env.DEBUG_CHROMIUM_PATH, args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const base = `http://127.0.0.1:${server.address().port}`;
    async function open(path) {
      await page.goto(base + path);
      await page.waitForFunction(() => typeof timeline !== 'undefined' && timeline && matchData?.record);
    }
    await open('/a.html?skin=debug');
    const last = await page.evaluate(() => JSON.parse(POC_FILES['matches/manifest.json']).matches.at(-1).path);
    await open('/a.html?skin=debug&match=' + encodeURIComponent(last));
    const selected = await page.evaluate(() => matchData.record.match_id);
    await open('/b.html?skin=debug');
    const other = await page.evaluate(() => ({ actual: matchData.embeddedFile, first: JSON.parse(POC_FILES['matches/manifest.json']).matches[0].path, id: matchData.record.match_id }));
    assert.equal(other.actual, other.first);
    assert.notEqual(other.id, selected);
    await open('/a.html?skin=debug');
    assert.equal(await page.evaluate(() => matchData.record.match_id), selected);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ status: 'PASS', first_export_match: selected, second_export_match: other.id, remembered_selection_restored: true, errors }));
  } finally {
    await browser.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
