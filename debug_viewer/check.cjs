/* Acceptance for SPEC-DEBUG-VIEWER D1–D8. Playwright is a development dependency. */
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const crypto = require("node:crypto");
const { pathToFileURL } = require("node:url");
const { chromium } = require(
  process.env.DEBUG_PLAYWRIGHT_MODULE || "playwright",
);
const hash = (value) => crypto.createHash("sha256").update(value).digest("hex");

(async () => {
  const artifact = path.resolve(
    process.argv[2] || "build/debug-viewer/index.html",
  );
  const output = path.dirname(artifact);
  const browser = await chromium.launch({
    executablePath: process.env.DEBUG_CHROMIUM_PATH || undefined,
    headless: true,
    args: ["--no-sandbox"],
  });
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
    acceptDownloads: true,
  });
  const errors = [],
    requests = [],
    checks = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (/^https?:/.test(request.url())) requests.push(request.url());
  });
  const base = pathToFileURL(artifact).href;
  async function check(name, run) {
    await run();
    checks.push({ name, status: "PASS" });
  }
  async function reveal(selector) {
    await page.locator(selector).evaluate(n => {
      for (let p = n.parentElement; p; p = p.parentElement) if (p.tagName === "DETAILS") p.open = true;
    });
  }
  async function open() {
    await page.goto(
      base + "?match=matches/match_806b4fb3.json&skin=debug&turn=5",
    );
    await page.waitForFunction(
      () => typeof timeline !== "undefined" && timeline?.currentFrame === 4,
    );
  }
  try {
    await open();
    await check(
      "D1–D3: all canonical frames, source events and original messages remain exact",
      async () => {
        const evidence = await page.evaluate(async () => {
          let frames = 0,
            preparations = 0;
          const issues = [];
          const equal = (a, b) => JSON.stringify(a) === JSON.stringify(b);
          const stable = (v) =>
            v && typeof v === "object"
              ? Array.isArray(v)
                ? v.map(stable)
                : Object.fromEntries(
                    Object.keys(v)
                      .sort()
                      .map((k) => [k, stable(v[k])]),
                  )
              : v;
          const same = (a, b) => equal(stable(a), stable(b));
          for (const entry of JSON.parse(POC_FILES["matches/manifest.json"])
            .matches) {
            const original = POC_FILES[entry.path],
              record = await (await fetch(entry.path)).json(),
              data = RecordLoader.load(record);
            initializeViewer(data, entry);
            for (const frame of data.frames) {
              renderer.renderFrame(frame);
              const source = record.events[frame.sourceEventIndex];
              const i = source.data.interaction;
              if (
                !same(
                  JSON.parse(
                    document.querySelector("#debug-state-before").textContent,
                  ),
                  source.data.state_before,
                )
              )
                issues.push("before");
              if (
                !same(
                  JSON.parse(
                    document.querySelector("#debug-state-after").textContent,
                  ),
                  source.data.state_after,
                )
              )
                issues.push("after");
              if (
                document.querySelector("#debug-response-text").textContent !==
                i.response_text
              )
                issues.push("response");
              if (
                document.querySelector("#debug-prompt-text").textContent !==
                i.prompt_text
              )
                issues.push("prompt");
              if (!same(frame.surfaceFrame.interaction, i))
                issues.push("projected interaction");
              if (
                !same(
                  JSON.parse(
                    document.querySelector('[data-key="event-raw"] pre')
                      .textContent,
                  ),
                  source,
                )
              )
                issues.push("source");
              const actual = [
                ...document.querySelectorAll(
                  '[data-key="turn-messages"] article pre',
                ),
              ].map((n) => n.textContent);
              if (
                !same(
                  actual,
                  i.provider_call.composed_input.messages.map((m) => m.content),
                )
              )
                issues.push("messages");
              frames++;
            }
            const prepared = record.events.filter(
              (e) => e.type === "player_handshake_complete",
            );
            for (const event of prepared) {
              const index = record.events.indexOf(event);
              const panel = document.querySelector(
                '.debug-extra-handshake[data-source-event-index="' + index + '"]',
              )?.closest('.debug-lifecycle-item');
              if (!panel) {
                issues.push("preparation panel for event " + index);
                continue;
              }
              const d = event.data;
              const texts = [
                ...panel.querySelectorAll(".debug-lifecycle-grid pre"),
              ].map((n) => n.textContent);
              if (!same(texts, [d.prompt_text, d.response_text]))
                issues.push("preparation text");
              const key = "handshake-" + index;
              const request = document.querySelector(
                '[data-key="' + CSS.escape(key + "-request") + '"] pre',
              );
              if (
                !same(
                  JSON.parse(request.textContent),
                  d.provider_call.sdk_request,
                )
              )
                issues.push("preparation request");
              const messages = [
                ...document.querySelectorAll(
                  '[data-key="' +
                    CSS.escape(key + "-messages") +
                    '"] article pre',
                ),
              ].map((n) => n.textContent);
              if (
                !same(
                  messages,
                  d.provider_call.composed_input.messages.map((m) => m.content),
                )
              )
                issues.push("preparation messages");
              preparations++;
            }
            if (POC_FILES[entry.path] !== original)
              issues.push("mutated input");
          }
          return { frames, preparations, issues };
        });
        assert.deepEqual(evidence, {
          frames: 294,
          preparations: 80,
          issues: [],
        });
      },
    );
    await open();
    await check(
      "D6/D8: rules, participant differences and missing settings are discoverable",
      async () => {
        await reveal("#editorial-rules .source-text");
        assert.match(
          await page.locator("#editorial-rules").innerText(),
          /Choosing an occupied cell/,
        );
        await reveal("#debug-participants .config-difference");
        const difference = await page
          .locator("#debug-participants .config-difference")
          .innerText();
        assert.match(difference, /ActionOnlyController/);
        assert.match(difference, /ReasoningController/);
        const order = page.locator("#debug-participants details").first();
        await order.locator(":scope > summary").first().click();
        assert.match(
          await order.innerText(),
          /Limite de turnos configurado\s+Não preservado neste Record/,
        );
      },
    );
    await check(
      "D4/D7: unknown usage, zero costs, retry counts and Game legality remain distinct",
      async () => {
        const result = await page.evaluate(() => {
          const sample = (id, cost, attempts) => ({
            data: {
              interaction: {
                provider_call: {
                  call_id: id,
                  ...(attempts === undefined ? {} : { attempts }),
                },
                usage_info: {
                  cost,
                  prompt_tokens: 2,
                  completion_tokens: 3,
                  total_cost: 999,
                },
              },
            },
          });
          return {
            unknown: DebugInspection.totals([
              sample("a", null, [{}, {}]),
              sample("b", 0, undefined),
            ]),
            zero: DebugInspection.totals([sample("a", 0, [{}])]),
            uncertainRetry: DebugInspection.totals([sample("a", .001, [{outcome:"failed",sdk_request:{}},{outcome:"completed"}])]),
            legal: DebugInspection.transition({
              type: "gameplay",
              data: {
                action: { metadata: { validated: true } },
                state_before: {},
                state_after: { reason: "illegal_move" },
              },
            }),
          };
        });
        assert.equal(result.unknown.cost, 0);
        assert.equal(result.unknown.unknownCost, 1);
        assert.equal(result.unknown.attempts, 2);
        assert.equal(result.unknown.unknownAttempts, 1);
        assert.equal(result.zero.unknownCost, 0);
        assert.equal(result.uncertainRetry.unknownCost, 1);
        assert.equal(result.uncertainRetry.cost, .001);
        assert.equal(result.legal, "Transição registrada");
        await reveal("#debug-interpretation");
        assert.match(
          await page.locator("#debug-interpretation").innerText(),
          /não comprova.*legalidade/,
        );
      },
    );
    await check(
      "D5/D8: slowest turn and non-gameplay events select and reopen exact evidence",
      async () => {
        await reveal("#debug-slowest");
        await page.locator("#debug-slowest").click();
        assert.equal(
          await page.evaluate(() => timeline.currentFrame),
          await page.evaluate(
            () =>
              matchData.frames.reduce((best, f) =>
                matchData.record.events[f.sourceEventIndex].data.turn_context
                  .duration >
                matchData.record.events[best.sourceEventIndex].data.turn_context
                  .duration
                  ? f
                  : best,
              ).index,
          ),
        );
        await reveal("#debug-coverage");
        await page.getByText("Todos os eventos do Record",{exact:true}).click();
        await page.locator('#debug-coverage [data-event-index="4"]').click();
        assert.equal(
          await page.locator("#debug-selected-event").isVisible(),
          true,
        );
        assert.equal(
          await page.locator("#debug-call-evidence").isVisible(),
          false,
        );
        assert.equal(new URL(page.url()).searchParams.get("event"), "4");
        await page.reload();
        await page.waitForSelector("#debug-selected-event:not([hidden])");
        assert.match(
          await page.locator("#debug-selected-event h3").innerText(),
          /events\[4\]/,
        );
        await reveal('#debug-event-index [data-event-index="9"]');
        await page.locator('#debug-event-index [data-event-index="9"]').click();
        await reveal("#debug-call-evidence");
        assert.equal(new URL(page.url()).searchParams.get("turn"), "5");
        assert.equal(
          await page.locator("#debug-call-evidence").isVisible(),
          true,
        );
        await page.locator("#debug-event-search").fill("PLACE_6");
        assert.ok((await page.locator("[data-event-row]:visible").count()) > 0);
        await page.locator("#debug-event-search").fill("");
      },
    );
    await check(
      "D3/D5: focus, exact clipboard evidence, download and source identity",
      async () => {
        const summary = page.locator('[data-key="turn-messages"]>summary');
        await summary.click();
        await summary.focus();
        await page.evaluate(() => timeline.seek(3));
        assert.equal(
          await page.evaluate(
            () => document.activeElement.closest("[data-key]")?.dataset.key,
          ),
          "turn-messages",
        );
        await page.evaluate(() => timeline.seek(4));
        await page.evaluate(() =>
          Object.defineProperty(navigator, "clipboard", {
            configurable: true,
            value: { writeText: async (value) => (window.__copied = value) },
          }),
        );
        await page.locator('[data-evidence-action="copy"]').click();
        assert.equal(
          await page.evaluate(() => window.__copied),
          await page.evaluate(() =>
            DebugEvidence.reference(
              matchData,
              matchData.frames[timeline.currentFrame],
            ),
          ),
        );
        const waiting = page.waitForEvent("download");
        await page.locator('[data-evidence-action="download"]').click();
        const file = await waiting;
        const bytes = await fs.readFile(await file.path());
        assert.equal(
          hash(bytes),
          await page.evaluate(
            () => DebugEvidence.study.sources[matchData.embeddedFile].sha256,
          ),
        );
      },
    );
    await check(
      "D5: same-ID raw upload does not inherit a projection or provenance",
      async () => {
        const original = await page.evaluate(() =>
          JSON.parse(POC_FILES[matchData.embeddedFile]),
        );
        original.events[0].data.prompt_text =
          '<img src=x onerror="window.__unsafe=true">';
        await page.locator("#file-input").setInputFiles({
          name: "same-id.json",
          mimeType: "application/json",
          buffer: Buffer.from(JSON.stringify(original)),
        });
        await page.waitForSelector("#debug-upload-evidence pre");
        assert.equal(
          await page.locator("#debug-upload-evidence img").count(),
          0,
        );
        assert.equal(await page.evaluate(() => window.__unsafe), undefined);
        assert.match(
          await page.locator("#debug-upload-evidence").innerText(),
          /sem vínculo/,
        );
        assert.equal(
          await page
            .locator("#debug-upload-evidence [data-evidence-action]")
            .count(),
          0,
        );
        await page.locator("#debug-upload-evidence button").click();
      },
    );
    await open();
    await check(
      "D8: desktop and mobile fit, keyboard access and no modal navigation",
      async () => {
        await page.screenshot({
          path: path.join(output, "debug-desktop.png"),
          fullPage: true,
        });
        await page.setViewportSize({ width: 390, height: 844 });
        assert.ok(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
          ),
        );
        await page.locator('#debug-event-index [data-event-index="9"]').focus();
        await page.keyboard.press("Enter");
        assert.equal(await page.evaluate(() => timeline.currentFrame), 4);
        assert.equal(await page.locator("dialog[open]").count(), 0);
        await page.screenshot({
          path: path.join(output, "debug-mobile.png"),
          fullPage: true,
        });
      },
    );
    await check("D1: no page errors or network access", async () => {
      assert.deepEqual(errors, []);
      assert.deepEqual(requests, []);
    });
    const bytes = await fs.readFile(artifact);
    const report = {
      status: "PASS",
      checks,
      artifact: { bytes: bytes.length, sha256: hash(bytes) },
      limitations: [
        "Completed preserved Records; no live execution or provider calls.",
        "Chromium desktop/mobile viewport; no physical device or assistive-technology audit.",
        "Clipboard branch instrumented; native OS clipboard not asserted.",
      ],
    };
    await fs.writeFile(
      path.join(output, "validation.json"),
      JSON.stringify(report, null, 2) + "\n",
    );
    console.log(JSON.stringify(report));
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
