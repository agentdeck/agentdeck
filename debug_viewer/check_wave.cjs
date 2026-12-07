/* Focused acceptance for the configuration/accounting/readability/replay wave. */
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require(process.env.DEBUG_PLAYWRIGHT_MODULE || 'playwright');
(async()=>{
  const artifact=path.resolve(process.argv[2]);
  const browser=await chromium.launch({executablePath:process.env.DEBUG_CHROMIUM_PATH,args:['--no-sandbox']});
  const page=await browser.newPage({viewport:{width:1440,height:1000}}), errors=[], checks=[];
  page.on('pageerror',e=>errors.push(e.message));
  async function open(record){
    await page.goto(pathToFileURL(artifact).href+'?skin=debug&match=matches%2Frecord-'+record+'.json&turn=1');
    await page.waitForFunction(()=>typeof timeline!=='undefined' && timeline && matchData?.record);
  }
  try {
    await open(10);
    const identity=await page.locator('.metadata-table').innerText();
    for(const label of ['SESSION ID','BATCH ID','AGENTDECK']) assert.ok(identity.toUpperCase().includes(label),label);
    const ids=await page.evaluate(()=>[matchData.record.metadata.session_id,matchData.record.batch_id,matchData.record.metadata.environment.agentdeck_version]);
    for(const id of ids) assert.ok(identity.includes(id),id);
    assert.equal(await page.evaluate(()=>DebugFormat.cost(1e-9)),"< US$ 0,0000001");
    assert.equal(await page.locator('[data-key="phase-A-handshake"]').count(),1);
    assert.equal(await page.locator('[data-key="phase-A-turn"]').count(),1);
    assert.equal(await page.locator('[data-key="phase-A-conclusion"]').count(),1);
    const before=await page.evaluate(()=>({source:POC_FILES[matchData.embeddedFile],hash:DebugEvidence.study.sources[matchData.embeddedFile].sha256}));
    const replay=await page.evaluate(()=>{
      timeline.seek(timeline.totalFrames-1);
      const last=progressFill.style.width;
      timeline.play(); timeline.pause();
      const first={index:timeline.currentFrame,percent:progressFill.style.width,event:renderer._frame.sourceEventIndex,label:controlsTurn.textContent,position:document.querySelector("[data-local-position]").textContent};
      timeline.seek(2); timeline.step(-1); timeline.step(-1);
      return {last,first,back:{index:timeline.currentFrame,percent:progressFill.style.width,event:renderer._frame.sourceEventIndex},expected:matchData.frames[0].sourceEventIndex};
    });
    assert.equal(replay.last,'100%'); assert.equal(replay.first.percent,'0%');
    assert.equal(replay.back.percent,'0%'); assert.equal(replay.first.index,0);
    assert.equal(replay.first.event,replay.expected); assert.equal(replay.back.event,replay.expected);
    assert.equal(replay.first.position,'1 de 7');
    assert.match(replay.first.label,/turno 1/i);
    assert.match(await page.locator('#btn-prev').innerText(),/Anterior/);
    assert.match(await page.locator('#btn-next').innerText(),/Próxima/);
    checks.push('Replay, previous and timeline share the same first decision, evidence and 0% position.');
    await page.locator('#debug-event-search').evaluate(n=>{for(let p=n.parentElement;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;});
    await page.locator('#debug-event-search').fill('no-such-occurrence');
    assert.equal(await page.locator('#debug-event-index [data-event-row]:not([hidden])').count(),0);
    const eventCount=await page.evaluate(()=>matchData.record.events.length);
    assert.equal(await page.locator('#debug-coverage [data-event-row]:not([hidden])').count(),eventCount);
    await page.locator('#debug-event-search').fill('');
    checks.push('Lifecycle filter leaves the complete source event list intact.');
    const accounting=await page.evaluate(()=>{
      const input={usage_breakdown:{input_tokens:1000,cache_read_tokens:400,output_tokens:100,reasoning_tokens:70,total_tokens:1100},cost_breakdown:{lines:[{category:'cache_read_tokens',tokens:400,rate_per_million:.075,cost:.00003}],total:null,known_subtotal:.00003,complete:false,catalog_date:'2026-10-27',tariff_model:'fixture',unknown_reasons:['fixture_missing_usage']}};
      const box=document.createElement('div');box.innerHTML=DebugEvidence.accounting(input);
      return box.textContent;
    });
    for(const text of ['Leitura de cache','Reasoning/thinking · incluído na saída','Incompleta','Desconhecido','2026-10-27']) assert.ok(accounting.includes(text),text);
    checks.push('Category details expose cache, inclusive reasoning, missing total, known subtotal and tariff identity.');
    assert.equal(await page.evaluate(()=>POC_FILES[matchData.embeddedFile]),before.source);
    const envCount=await page.getByText('Ambiente registrado',{exact:true}).count();
    assert.equal(envCount,1);
    await page.setViewportSize({width:390,height:844});
    await page.locator('#editorial-game').scrollIntoViewIfNeeded();
    const widths=await page.evaluate(()=>({screen:innerWidth,body:document.documentElement.scrollWidth}));
    assert.ok(widths.body<=widths.screen+1,JSON.stringify(widths));
    await page.screenshot({path:path.join(path.dirname(artifact),'wave-mobile.png')});
    await page.setViewportSize({width:1440,height:1000});
    await page.screenshot({path:path.join(path.dirname(artifact),'wave-desktop.png')});
    checks.push('390px viewport has no page overflow; Game remains readable independently of section playback.');
    await open(4); // no gameplay
    assert.equal(await page.locator('#btn-play').isDisabled(),true);
    assert.equal(await page.locator('#progress-fill').evaluate(e=>e.style.width),'0%');
    await open(3); // singleton
    const single=await page.evaluate(()=>{timeline.play();timeline.pause();return {total:timeline.totalFrames,frame:timeline.currentFrame,percent:progressFill.style.width};});
    assert.deepEqual(single,{total:1,frame:0,percent:'0%'});
    checks.push('Zero-decision and one-decision records have valid playback state.');
    assert.deepEqual(errors,[]);
    const result={status:'PASS',checks,errors};
    await fs.writeFile(path.join(path.dirname(artifact),'wave-validation.json'),JSON.stringify(result,null,2));
    console.log(JSON.stringify(result));
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
