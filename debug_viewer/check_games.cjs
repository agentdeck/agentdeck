/* Cross-Game regression acceptance for SPEC-DEBUG-VIEWER D1–D8.
 * Usage: node check_games.cjs bundle.html controlled-fixture.html
 * Historical input Records stay outside this test and are never executed. */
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
  const artifact = path.resolve(process.argv[2]);
  const output = path.dirname(artifact);
  const browser = await chromium.launch({
    executablePath: process.env.DEBUG_CHROMIUM_PATH || undefined,
    headless: true,
    args: ["--no-sandbox"],
  });
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1000 },
  });
  const errors = [],
    network = [],
    results = [],
    checks = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (/^https?:/.test(r.url())) network.push(r.url());
  });
  const base = pathToFileURL(artifact).href;
  async function open(url) {
    await page.goto(url);
    await page.waitForFunction(
      () => typeof matchData !== "undefined" && matchData?.record,
    );
  }
  try {
    await open(base);
    const entries = await page.evaluate(
      () => JSON.parse(POC_FILES["matches/manifest.json"]).matches,
    );
    for (const entry of entries) {
      await open(base + "?skin=debug&match=" + encodeURIComponent(entry.path));
      const result = await page.evaluate(() => {
        const r = matchData.record,
          problems = [];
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
        const same = (a, b) =>
          JSON.stringify(stable(a)) === JSON.stringify(stable(b));
        for (const [field, value] of [
          ["config", r.metadata?.game_config],
          ["version", r.metadata?.game_version],
        ]) {
          if (value === undefined) continue;
          const raw = document.querySelector('[data-game-source="' + field + '"] pre');
          if (!raw || !same(JSON.parse(raw.textContent), value))
            problems.push("original Game " + field);
        }
        const displayText = (v) =>
          v === undefined ? "Não registrado" : v === null ? "null" : v;
        let calls = 0,
          observations = 0;
        const checkCall = (event, key) => {
          const i = event.data.interaction || event.data,
            c = i.provider_call;
          const view = i.prompt_blocks?.find((b) => b.key === "game_view");
          if (view) {
            const el = document.querySelector(
              '[data-key="' + CSS.escape(key + "-observation") + '"] pre',
            );
            if (el?.textContent !== view.content)
              problems.push("observation " + key);
            observations++;
          }
          if (!c) return;
          calls++;
          for (const [suffix, value] of [
            ["request", c.sdk_request],
            ["response", c.sdk_response],
            ["attempts", c.attempts],
          ]) {
            if (value === undefined) continue;
            const el = document.querySelector(
              '[data-key="' + CSS.escape(key + "-" + suffix) + '"] pre',
            );
            if (!el || !same(JSON.parse(el.textContent), value))
              problems.push("call " + key + " " + suffix);
          }
          const actual = [
            ...document.querySelectorAll(
              '[data-key="' + CSS.escape(key + "-messages") + '"] article pre',
            ),
          ].map((n) => n.textContent);
          if (
            !same(
              actual,
              (c.composed_input?.messages || []).map((m) =>
                typeof m.content === "string"
                  ? m.content
                  : JSON.stringify(m.content, null, 2),
              ),
            )
          )
            problems.push("messages " + key);
          const context = document.querySelector(
            '[data-key="' + CSS.escape(key + "-messages") + '"]',
          );
          const instructions = c.composed_input?.instructions;
          if (typeof instructions === "string") {
            const node = context.querySelector(".debug-extra-instructions pre");
            if (!node || node.textContent !== instructions)
              problems.push("instructions " + key);
          } else if (instructions === null) {
            if (!context.querySelector(".debug-extra-instructions")?.textContent.includes("null"))
              problems.push("unset instructions " + key);
          }
          if (c.composed_input?.messages?.some((m) => m.role === "system")) {
            if (!context.textContent.includes("papel histórico: system"))
              problems.push("historical instruction role " + key);
          }
        };
        for (const frame of matchData.frames) {
          renderer.renderFrame(frame);
          const event = r.events[frame.sourceEventIndex],
            d = event.data;
          for (const [selector, key] of [
            ["#debug-state-before", "state_before"],
            ["#debug-state-after", "state_after"],
          ]) {
            if (
              !same(
                JSON.parse(document.querySelector(selector).textContent),
                d[key],
              )
            )
              problems.push(key);
          }
          for (const [selector, key] of [
            ["#debug-prompt-text", "prompt_text"],
            ["#debug-response-text", "response_text"],
          ]) {
            if (
              document.querySelector(selector).textContent !==
              displayText(d.interaction?.[key])
            )
              problems.push(key);
          }
          if (
            !same(
              JSON.parse(
                document.querySelector('[data-key="event-raw"] pre')
                  .textContent,
              ),
              event,
            )
          )
            problems.push("source event");
          const paths = [
            ...document.querySelectorAll(".debug-extra-deltas code"),
          ].map((n) => n.textContent);
          if (!same(paths, Object.keys(frame.surfaceFrame.state_delta)))
            problems.push("canonical delta paths");
          checkCall(event, "turn");
        }
        const prepared = r.events.filter(
          (e) => e.type === "player_handshake_complete",
        );
        prepared.forEach((event) => {
          const index = r.events.indexOf(event);
          const panel = document.querySelector(
            '.debug-extra-handshake[data-source-event-index="' + index + '"]',
          )?.closest('.debug-lifecycle-item');
          if (!panel) {
            problems.push("preparation panel for event " + index);
            return;
          }
          const texts = [
            ...panel.querySelectorAll(".debug-lifecycle-grid pre"),
          ].map((n) => n.textContent);
          if (
            !same(texts, [
              displayText(event.data.prompt_text),
              displayText(event.data.response_text),
            ])
          )
            problems.push("preparation text " + index);
          checkCall(event, "handshake-" + index);
        });
        const conclusions = r.events.filter((e) => e.type === "player_conclusion");
        conclusions.forEach((event) => {
          const index = r.events.indexOf(event);
          const panel = document.querySelector(
            '.debug-extra-conclusion[data-source-event-index="' + index + '"]',
          )?.closest('.debug-lifecycle-item');
          if (!panel) {
            problems.push("conclusion panel for event " + index);
            return;
          }
          const d = event.data;
          const prompt = Object.hasOwn(d, "prompt_text") ? d.prompt_text : d.prompt?.prompt_text;
          const reflection = Object.hasOwn(d, "reflection_text") ? d.reflection_text : d.reflection;
          const texts = [...panel.querySelectorAll(".debug-lifecycle-grid pre")].map((n) => n.textContent);
          if (!same(texts, [displayText(prompt), displayText(reflection === undefined ? d.response_text : reflection)]))
            problems.push("conclusion text " + index);
          checkCall(event, "conclusion-" + index);
        });
        let others = 0;
        r.events.forEach((event, index) => {
          if (event.type === "gameplay") return;
          DebugInspection.selectEvent(renderer, matchData, index, false);
          if (
            !same(
              JSON.parse(
                document.querySelector("#debug-selected-event pre").textContent,
              ),
              event,
            )
          )
            problems.push("event " + index);
          others++;
        });
        const scalarFacts = Object.fromEntries(
          [
            ...document.querySelectorAll("#debug-final-state-summary>dl>div"),
          ].map((n) => [
            n.querySelector("dt").textContent,
            n.querySelector("dd").textContent,
          ]),
        );
        for (const [key, value] of Object.entries(r.final_state)) {
          if (value !== null && typeof value === "object") continue;
          if (["_turn_count", "_first_player_idx"].includes(key)) continue;
          const displayed = value === true ? "Sim" : value === false ? "Não" : value === null ? "Sem valor (null)" : String(value);
          if (scalarFacts[key] !== displayed)
            problems.push("final field " + key);
        }
        const ids = [...document.querySelectorAll("[id]")].map((n) => n.id);
        if (new Set(ids).size !== ids.length)
          problems.push("duplicate DOM ids");
        return {
          game: r.game,
          matchId: r.match_id,
          frames: matchData.frames.length,
          preparations: prepared.length,
          conclusions: conclusions.length,
          calls,
          observations,
          events: r.events.length,
          otherEvents: others,
          problems,
          sha256: DebugEvidence.study.sources[matchData.embeddedFile].sha256,
          turns: matchData.frames.map((f) => f.turnNumber),
          links: matchData.frames.map((f) => ({
            event: f.sourceEventIndex,
            index: f.index,
            player: f.player,
          })),
          customEvent: r.events.findIndex(
            (e) =>
              ![
                "gameplay",
                "log",
                "player_handshake_start",
                "player_handshake_complete",
                "player_conclusion",
              ].includes(e.type),
          ),
        };
      });
      assert.deepEqual(result.problems, [], JSON.stringify(result));
      const raw = await page.evaluate(() => POC_FILES[matchData.embeddedFile]);
      assert.equal(hash(raw), result.sha256);
      // Every decision's generated URL must restore its source event and actor.
      for (const expected of result.links) {
        await page.evaluate(
          (index) =>
            DebugInspection.selectEvent(renderer, matchData, index, false),
          expected.event,
        );
        const url = page.url();
        assert.equal(
          new URL(url).searchParams.get("event"),
          String(expected.event),
        );
        await open(url);
        const actual = await page.evaluate(() => ({
          index: timeline.currentFrame,
          event: renderer._frame.sourceEventIndex,
          player: renderer._frame.player,
        }));
        assert.deepEqual(actual, expected);
      }
      if (result.customEvent >= 0) {
        await page.evaluate(
          (index) =>
            DebugInspection.selectEvent(renderer, matchData, index, false),
          result.customEvent,
        );
        await open(page.url());
        assert.equal(
          await page.locator("#debug-selected-event").isVisible(),
          true,
        );
        assert.equal(
          new URL(page.url()).searchParams.get("event"),
          String(result.customEvent),
        );
      }
      // Re-selecting the current frame after inspecting a non-gameplay event restores it.
      if (result.frames && result.otherEvents) {
        await page.evaluate(() => {
          timeline.seek(0);
          const other = matchData.record.events.findIndex(
            (e) => e.type !== "gameplay",
          );
          DebugInspection.selectEvent(renderer, matchData, other, false);
          DebugInspection.selectEvent(
            renderer,
            matchData,
            matchData.frames[0].sourceEventIndex,
            false,
          );
        });
        // The editorial presentation keeps exact states in progressive details.
        await page.locator("#debug-state-before").evaluate(n => {
          for (let p = n.parentElement; p; p = p.parentElement) if (p.tagName === "DETAILS") p.open = true;
        });
        assert.equal(
          await page.locator("#debug-state-before").isVisible(),
          true,
        );
        assert.equal(
          await page.locator("#debug-selected-event").isVisible(),
          false,
        );
      }
      await page.locator('.debug-section-nav [data-section="editorial-result"]').focus();
      await page.keyboard.press('Enter');
      assert.ok(
        await page.locator("#editorial-result").evaluate((n) => {
          const r = n.getBoundingClientRect();
          return r.top >= 0 && r.top < innerHeight;
        }),
      );
      if (!result.frames) {
        await open(base + "?match=" + encodeURIComponent(entry.path));
        assert.equal(
          await page.locator("#controls-turn").textContent(),
          "Record sem decisões de gameplay",
        );
        assert.equal(await page.locator("#btn-play").isDisabled(), true);
        assert.equal(
          await page.locator("#debug-state-before").isVisible(),
          false,
        );
        const reason = await page.evaluate(
          () => matchData.record.metadata?.match?.forfeit_reason,
        );
        if (reason)
          assert.ok(
            (await page.locator("#debug-empty-sequence").innerText()).includes(
              reason,
            ),
          );
      }
      await page.setViewportSize({ width: 390, height: 844 });
      // Open all details, including long provider payloads, rather than checking only the header.
      await page.evaluate(() =>
        document.querySelectorAll("details").forEach((n) => (n.open = true)),
      );
      result.mobileWidth = await page.evaluate(
        () => document.documentElement.scrollWidth,
      );
      assert.ok(
        result.mobileWidth <= 390,
        result.game + " overflow " + result.mobileWidth,
      );
      await page.screenshot({
        path: path.join(output, result.matchId + "-mobile.png"),
      });
      await page.setViewportSize({ width: 1440, height: 1000 });
      delete result.links;
      results.push(result);
      console.log(result.game + ": PASS (" + result.frames + " decisions)");
    }
    checks.push(
      "Exact evidence, canonical deltas, final fields, every gameplay link, custom events, zero decisions, navigation and expanded mobile details",
    );
    // Switch via the visible selector: no selection from the previous Record may leak.
    for (const entry of entries) {
      await page.selectOption("#match-select", entry.path);
      await page.waitForFunction(
        (file) => matchData.embeddedFile === file,
        entry.path,
      );
      const state = await page.evaluate(() => ({
        file: matchData.embeddedFile,
        event: new URL(location.href).searchParams.get("event"),
        expected: matchData.frames[0]?.sourceEventIndex ?? null,
      }));
      assert.equal(
        state.event,
        state.expected === null ? null : String(state.expected),
      );
    }
    checks.push(
      "Cross-Game selector resets event identity, including the zero-frame Record",
    );
    if (process.argv[3]) {
      const fixture = pathToFileURL(path.resolve(process.argv[3])).href;
      await open(fixture + "?match=matches%2Frecord-1.json&turn=20");
      assert.equal(
        await page.evaluate(() => timeline.currentFrame),
        1,
        "Legacy turn number is not a frame index",
      );
      await page.evaluate(() => timeline.seek(0));
      assert.equal(
        await page.locator("#debug-response-text").textContent(),
        "",
      );
      assert.equal(
        await page
          .locator("#debug-response-text")
          .getAttribute("data-recorded-empty"),
        "true",
      );
      const delta = await page.evaluate(
        () => matchData.frames[0].surfaceFrame.state_delta,
      );
      assert.deepEqual(
        Object.keys(delta).sort(),
        ["a.b", "a\\.b", "added", "items", "removed"].sort(),
      );
      assert.equal(delta.added.before_present, false);
      assert.equal(delta.removed.after_present, false);
      await page.locator(".debug-extra-deltas").evaluate(n => {
        for (let p = n.parentElement; p; p = p.parentElement) if (p.tagName === "DETAILS") p.open = true;
      });
      const rendered = await page.locator(".debug-extra-deltas").innerText();
      assert.match(rendered, /a\\\.b/);
      assert.match(rendered, /Ausente/);
      assert.equal(
        await page.locator("#debug-final-state-summary img").count(),
        0,
      );
      for (const [index, text] of [
        [1, "null"],
        [2, "Não registrado"],
        [3, "\nOriginal text\n"],
      ]) {
        await page.evaluate((n) => timeline.seek(n), index);
        assert.equal(
          await page.locator("#debug-response-text").textContent(),
          text,
        );
      }
      const prepared = await page
        .locator("#debug-handshake-list .debug-lifecycle-grid pre")
        .allTextContents();
      assert.deepEqual(prepared, ["\nPrepare\n", ""]);
      const friendly = await page.evaluate(() => {
        const rows = [...document.querySelectorAll("#debug-game > dl > div")];
        const value = (label) => rows.find((row) =>
          row.querySelector(":scope > dt").textContent === label,
        ).querySelector(":scope > dd");
        const config = value("Configuração registrada");
        const fields = [...config.querySelectorAll(":scope > dl > div")];
        const items = fields.find((field) => field.querySelector("dt").textContent === "items");
        return {
          version: value("Versão declarada").textContent,
          fields: Object.fromEntries(fields.map((field) => [
            field.querySelector(":scope > dt").textContent,
            field.querySelector(":scope > dd").textContent,
          ])),
          items: [...items.querySelectorAll("li")].map((item) => item.textContent),
          injectedElements: config.querySelectorAll("img, em").length,
        };
      });
      assert.equal(friendly.version, "Não declarada");
      for (const [field, value] of Object.entries({
        zero: "0", enabled: "Não", ready: "Sim", unknown: "Sem valor (null)",
        empty_text: "Texto vazio", empty_list: "Lista vazia",
        empty_object: "Nenhum campo registrado",
        text: "false is text\n<em>not markup</em>",
        "<img src=x onerror=alert(1)>": "escaped field name",
      })) assert.equal(friendly.fields[field], value, field);
      assert.deepEqual(friendly.items, ["WAIT", "WAIT"]);
      assert.equal(friendly.injectedElements, 0);
      await page.setViewportSize({ width: 390, height: 844 });
      await page.evaluate(() => document.querySelectorAll("#debug-game details").forEach((n) => n.open = true));
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= 390));
      await page.setViewportSize({ width: 1440, height: 1000 });
      checks.push("Readable Game values preserve zero, false, null, empty collections/text, duplicate list items, authored text and escaped field names; original JSON stays available");
      checks.push(
        "Controlled fixture: empty/null/missing text, preserved leading newlines, escaped delta paths, null versus absent fields, arrays, non-contiguous legacy turns and HTML escaping",
      );
    }
    assert.deepEqual(errors, []);
    assert.deepEqual(network, []);
    const report = {
      status: "PASS",
      artifact: {
        bytes: (await fs.stat(artifact)).size,
        sha256: hash(await fs.readFile(artifact)),
      },
      checks,
      records: results,
      totals: Object.fromEntries(
        [
          "frames",
          "preparations",
          "calls",
          "observations",
          "events",
          "otherEvents",
        ].map((key) => [key, results.reduce((sum, r) => sum + r[key], 0)]),
      ),
      limitations: [
        "Completed Recorder v2 inputs only; no live execution or provider calls.",
        "Chromium viewport tests, not physical mobile devices.",
        "Coverage is limited to the Player counts in the supplied Records; no multimodal or large-dataset certification.",
      ],
    };
    await fs.writeFile(
      path.join(output, "generality-validation.json"),
      JSON.stringify(report, null, 2) + "\n",
    );
    console.log(
      JSON.stringify({
        status: report.status,
        records: results.length,
        totals: report.totals,
      }),
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
