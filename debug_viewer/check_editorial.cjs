/* Concept 02 acceptance: presentation navigation must resolve original evidence. */
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require(process.env.DEBUG_PLAYWRIGHT_MODULE || 'playwright');
(async()=>{
  const artifact = path.resolve(process.argv[2]), out = path.dirname(artifact);
  const browser = await chromium.launch({executablePath:process.env.DEBUG_CHROMIUM_PATH,args:['--no-sandbox']});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:1000},acceptDownloads:true});
    const errors=[], requests=[], checks=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('request',r=>{if(/^https?:/.test(r.url()))requests.push(r.url());});
    const base = pathToFileURL(artifact).href;
    async function open(url){await page.goto(url);await page.waitForFunction(()=>typeof renderer!=='undefined'&&renderer?._editorial);}
    await open(base+'?match=matches%2Frecord-10.json&skin=debug&event=5');
    assert.deepEqual(await page.locator('.editorial-chapter').evaluateAll(ns=>ns.map(n=>n.getAttribute('aria-label'))),['GAME','PLAYERS','EXECUTION','RESULT','SOURCES']);
    assert.ok(await page.locator('.agentdeck-logo').evaluate(n=>n.complete&&n.naturalWidth===160&&n.src.startsWith('data:image/png;base64,')));
    const original = await page.evaluate(()=>POC_FILES[matchData.embeddedFile]);
    const chosen = page.locator('.editorial-ribbon button').nth(4);
    await chosen.click();
    assert.equal(await page.evaluate(()=>timeline.currentFrame),4);
    const evidence = await page.evaluate(()=>{
      const f=matchData.frames[timeline.currentFrame],e=matchData.record.events[f.sourceEventIndex], i=e.data.interaction;
      return {index:f.sourceEventIndex,context:i.provider_call.composed_input,request:i.provider_call.sdk_request,response:i.provider_call.sdk_response,event:e,view:i.prompt_blocks.find(b=>b.key==='game_view').content,text:i.response_text};
    });
    assert.equal(await page.locator('.editorial-decision-row').nth(0).locator('pre').textContent(),evidence.view);
    assert.equal(await page.locator('.editorial-decision-row').nth(1).locator('.quoted-response').textContent(),evidence.text);
    for(const key of ['context','request','response','event']){
      await page.locator('[data-editorial-tab="'+key+'"]').click();
      assert.deepEqual(JSON.parse(await page.locator('#editorial-evidence').textContent()),evidence[key]);
      assert.equal(await page.evaluate(()=>timeline.currentFrame),4);
    }
    await page.locator('[data-editorial-tab="context"]').focus();
    await page.keyboard.press('ArrowRight');
    assert.equal(await page.locator('[role="tab"][aria-selected="true"]').getAttribute('data-editorial-tab'),'request');
    assert.equal(await page.evaluate(()=>timeline.currentFrame),4);
    assert.equal(await page.locator('[role="tab"][aria-selected="true"]').evaluate(n=>n===document.activeElement),true);
    await page.locator('#btn-next').click();
    assert.equal(await page.locator('[role="tab"][aria-selected="true"]').getAttribute('data-editorial-tab'),'request');
    assert.deepEqual(JSON.parse(await page.locator('#editorial-evidence').textContent()),await page.evaluate(()=>matchData.record.events[renderer._frame.sourceEventIndex].data.interaction.provider_call.sdk_request));
    checks.push('Ribbon, section controls, raw tabs and keyboard share exact source-event identity; technical tab survives a decision change.');
    await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async v=>window.__editorialCopied=v}}));
    await page.locator('[data-editorial-copy]').click();
    assert.equal(await page.evaluate(()=>window.__editorialCopied),await page.evaluate(()=>DebugEvidence.reference(matchData,renderer._frame)));
    const download = page.waitForEvent('download');
    await page.locator('[data-editorial-download]').click();
    assert.equal(await fs.readFile(await (await download).path(),'utf8'),original);
    const selectedURL=page.url(); await open(selectedURL);
    assert.equal(await page.evaluate(()=>renderer._frame.sourceEventIndex),Number(new URL(selectedURL).searchParams.get('event')));
    checks.push('Copy and download preserve evidence and original Record; reloaded link opens the same decision.');
    await page.evaluate(()=>DebugInspection.selectEvent(renderer,matchData,0,false));
    assert.equal(await page.locator('#editorial-decision').isVisible(),false);
    assert.equal(await page.locator('#debug-selected-event').isVisible(),true);
    await page.locator('.editorial-ribbon button').first().click();
    assert.equal(await page.locator('#editorial-decision').isVisible(),true);
    await page.evaluate(()=>{timeline.seek(timeline.totalFrames-1);timeline.play();timeline.pause();});
    assert.equal(await page.locator('.editorial-ribbon [aria-current="true"]').getAttribute('data-event-index'),'5');
    assert.equal(await page.locator('#progress-fill').evaluate(n=>n.style.width),'0%');
    checks.push('Preparation selection is distinct from gameplay; return and Replay restore the narrative and source together.');
    for(const width of [1440,768,390,320]){
      await page.setViewportSize({width,height:width>800?1000:844});
      await page.evaluate(()=>scrollTo(0,0));
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'overflow '+width);
      const player=await page.locator('#controls-container').evaluate(n=>({position:getComputedStyle(n).position,inExecution:!!n.closest('#editorial-execution')}));
      assert.ok(!['fixed','sticky'].includes(player.position)); assert.equal(player.inExecution,true);
      await page.screenshot({path:path.join(out,'editorial-'+width+'.png'),fullPage:true});
    }
    // Switching through the actual selector exercises renderer destruction and reconstruction.
    await page.selectOption('#match-select','matches/record-4.json');
    await page.waitForFunction(()=>matchData.frames.length===0);
    assert.equal(await page.locator('#editorial-decision').isVisible(),false);
    assert.equal(await page.locator('#btn-play').isDisabled(),true);
    await page.selectOption('#match-select','matches/record-9.json');
    await page.waitForFunction(()=>matchData.frames.length===26);
    const pair=await page.evaluate(()=>matchData.frames.filter(f=>f.turnNumber===matchData.frames[0].turnNumber).map(f=>f.sourceEventIndex));
    assert.ok(pair.length>1);
    for(const index of pair){await page.locator('.editorial-ribbon [data-event-index="'+index+'"]').click();assert.equal(new URL(page.url()).searchParams.get('event'),String(index));}
    await open(base+'?match=matches%2Frecord-9.json&skin=debug&turn=1');
    assert.match(await page.locator('.editorial-hero').innerText(),/Este link antigo identifica um turno/);
    checks.push('Desktop, tablet and mobile 390/320px fit; zero-decision and repeated-turn Games retain their semantics when switching matches.');
    if(process.argv[3]){
      await open(pathToFileURL(path.resolve(process.argv[3])).href);
      assert.equal(await page.locator('.debug-extra-player').count(),3);
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
      for(const n of await page.locator('.editorial-ribbon button').all()){await n.click();assert.equal(await page.locator('.editorial-ribbon [aria-current="true"]').count(),1);}
      checks.push('Three-Player Game retains all participant cards and exact decision selection.');
    }
    assert.deepEqual(errors,[]);assert.deepEqual(requests,[]);
    const receipt={status:'PASS',checks,errors,externalRequests:requests};
    await fs.writeFile(path.join(out,'editorial-validation.json'),JSON.stringify(receipt,null,2)+'\n');console.log(JSON.stringify(receipt));
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
