/* SPEC-DEBUG-VIEWER §12: one in-flow history player, exact evidence selection.
 * Inputs are exported completed Records. No Game or provider executes here.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require(process.env.DEBUG_PLAYWRIGHT_MODULE || 'playwright');
(async () => {
  const artifact = path.resolve(process.argv[2]), out = path.dirname(artifact);
  const browser = await chromium.launch({executablePath:process.env.DEBUG_CHROMIUM_PATH,args:['--no-sandbox']});
  const page = await browser.newPage({viewport:{width:1440,height:1000}});
  const checks=[], failures=[], errors=[], network=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{if(/^https?:/.test(r.url()))network.push(r.url());});
  async function check(name, run) {try {await run();checks.push(name);} catch(e) {failures.push({name,error:e.message});}}
  async function open(record=10) {
    await page.goto(pathToFileURL(artifact).href+'?match=matches%2Frecord-'+record+'.json&event=8');
    await page.waitForFunction(()=>typeof renderer!=='undefined'&&renderer?._editorial&&timeline);
  }
  async function selection(index) {
    const state=await page.evaluate(()=>({index:timeline.currentFrame,playing:timeline.isPlaying,total:timeline.totalFrames,event:renderer._frame?.sourceEventIndex,expected:matchData.frames[timeline.currentFrame]?.sourceEventIndex,percent:parseFloat(progressFill.style.width)}));
    assert.equal(state.index,index);assert.equal(state.event,state.expected);
    assert.equal(new URL(page.url()).searchParams.get('event'),String(state.event));
    assert.equal(await page.locator('.editorial-ribbon [aria-current="true"]').getAttribute('data-event-index'),String(state.event));
    assert.equal(Number(await page.locator('[data-local-seek]').inputValue()),index);
    assert.ok(Math.abs(state.percent-(state.total<=1?0:index/(state.total-1)*100))<0.01);
    return state;
  }
  try {
    await open();
    const initialEvent=await page.evaluate(()=>renderer._frame.sourceEventIndex);
    for(const width of [1440,768,390,320]) {
      await page.setViewportSize({width,height:900});
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
      await check('One in-flow Execution player fits '+width+'px',async()=>{
        assert.equal(await page.locator('#controls-container').count(),1);
        const data=await page.locator('#controls-container').evaluate(n=>{const nodes=[];for(let v=n;v;v=v.parentElement)nodes.push(v);return {inExecution:!!n.closest('#editorial-execution'),positions:nodes.map(x=>getComputedStyle(x).position),width:innerWidth,scroll:document.documentElement.scrollWidth};});
        assert.equal(data.inExecution,true);assert.ok(!data.positions.includes('fixed')&&!data.positions.includes('sticky'));
        assert.ok(data.scroll<=data.width+1);
        const ribbon=await page.locator('.editorial-ribbon').evaluate(n=>{const r=n.getBoundingClientRect(),s=n.querySelector('[aria-current="true"]').getBoundingClientRect();return {left:r.left,right:r.right,activeLeft:s.left,activeRight:s.right};});
        assert.ok(ribbon.activeLeft>=ribbon.left-2&&ribbon.activeRight<=ribbon.right+2,JSON.stringify(ribbon));
        assert.equal(await page.evaluate(()=>renderer._frame.sourceEventIndex),initialEvent);
        await page.locator('#controls-container').scrollIntoViewIfNeeded();
        const before=await page.locator('#controls-container').evaluate(n=>({top:n.getBoundingClientRect().top,y:scrollY}));
        await page.evaluate(()=>scrollBy({top:120,behavior:'instant'}));
        const after=await page.locator('#controls-container').evaluate(n=>({top:n.getBoundingClientRect().top,y:scrollY}));
        assert.ok(Math.abs((before.top-after.top)-(after.y-before.y))<2,'player must move with the document');
      });
      if(width<=390)await check('Mobile touch controls remain usable at '+width+'px',async()=>{
        const sizes=await page.locator('#controls-container button, #controls-container select, #controls-container input[type=range]').evaluateAll(ns=>ns.map(n=>({tag:n.tagName,width:n.getBoundingClientRect().width,height:n.getBoundingClientRect().height,name:n.getAttribute('aria-label')||n.textContent||n.labels?.[0]?.textContent})));
        for(const n of sizes){assert.ok(n.width>=40&&n.height>=40,JSON.stringify(n));assert.ok(n.name?.trim(),JSON.stringify(n));}
      });
    }
    await page.setViewportSize({width:1440,height:1000});
    await open();
    await check('First/last are boundaries; previous/next are single decisions',async()=>{
      await page.locator('#btn-first').click();await selection(0);
      assert.equal(await page.locator('#btn-first').isDisabled(),true);assert.equal(await page.locator('#btn-prev').isDisabled(),true);
      await page.locator('#btn-next').click();await selection(1);
      await page.locator('#btn-last').click();await selection(6);
      assert.equal(await page.locator('#btn-next').isDisabled(),true);assert.equal(await page.locator('#btn-last').isDisabled(),true);
      await page.locator('#btn-prev').click();await selection(5);
    });
    await check('Replay followed by immediate pause selects first evidence at zero',async()=>{
      await page.locator('#btn-last').click();
      await page.evaluate(()=>{document.querySelector('#btn-play').click();document.querySelector('#btn-play').click();});
      assert.equal((await selection(0)).playing,false);
    });
    await check('Speed changes progression, not the current evidence; playback preserves reading position',async()=>{
      await page.locator('#speed-select').selectOption('2');assert.equal(await page.evaluate(()=>timeline.speed),2);await selection(0);
      await page.locator('#controls-container').scrollIntoViewIfNeeded();
      const y=await page.evaluate(()=>scrollY);
      await page.evaluate(()=>document.querySelector('#btn-play').click());
      await page.waitForFunction(()=>timeline.currentFrame>0);
      const changed=await page.evaluate(()=>{const before=timeline.currentFrame;document.querySelector('#speed-select').value='4';document.querySelector('#speed-select').dispatchEvent(new Event('change',{bubbles:true}));return {before,after:timeline.currentFrame,speed:timeline.speed,playing:timeline.isPlaying};});
      assert.equal(changed.before,changed.after);assert.equal(changed.speed,4);assert.equal(changed.playing,true);
      await page.evaluate(()=>document.querySelector('#btn-play').click());
      assert.ok(Math.abs((await page.evaluate(()=>scrollY))-y)<2);
    });
    await check('Holding the scrubber pauses immediately before its value changes',async()=>{
      if(await page.locator('#btn-first').isEnabled())await page.locator('#btn-first').click();
      await page.locator('#speed-select').selectOption('4');
      const slider=page.locator('[data-local-seek]');await slider.scrollIntoViewIfNeeded();const bounds=await slider.boundingBox();
      await page.locator('#btn-play').click();await page.mouse.move(bounds.x+8,bounds.y+bounds.height/2);await page.mouse.down();
      try {const held=await page.evaluate(()=>({frame:timeline.currentFrame,playing:timeline.isPlaying}));assert.equal(held.playing,false);await page.waitForTimeout(550);assert.equal(await page.evaluate(()=>timeline.currentFrame),held.frame);} finally {await page.mouse.up();}
    });
    await check('Scrubbing pauses and synchronizes exact source evidence',async()=>{
      if(await page.locator('#btn-first').isEnabled())await page.locator('#btn-first').click();
      await page.locator('#speed-select').selectOption('0.5');
      await page.evaluate(()=>{document.querySelector('#btn-play').click();const range=document.querySelector('[data-local-seek]');range.value='3';range.dispatchEvent(new Event('input',{bubbles:true}));});
      assert.equal((await selection(3)).playing,false);
      await page.locator('[data-editorial-tab="event"]').click();
      assert.deepEqual(JSON.parse(await page.locator('#editorial-evidence').textContent()),await page.evaluate(()=>matchData.record.events[renderer._frame.sourceEventIndex]));
    });
    await check('Focused range keeps native Arrow/Home/End keyboard semantics',async()=>{
      await page.locator('[data-local-seek]').focus();await page.keyboard.press('ArrowRight');await selection(4);
      await page.keyboard.press('Home');await selection(0);await page.keyboard.press('End');await selection(6);
    });
    await check('Focused play button toggles once; a select does not navigate decisions',async()=>{
      await page.locator('#btn-first').click();await page.locator('#btn-play').focus();await page.keyboard.press('Space');
      assert.equal(await page.evaluate(()=>timeline.isPlaying),true);await page.keyboard.press('Space');assert.equal(await page.evaluate(()=>timeline.isPlaying),false);
      const selected=await page.evaluate(()=>timeline.currentFrame);await page.locator('#speed-select').focus();await page.keyboard.press('ArrowDown');
      assert.equal(await page.evaluate(()=>timeline.currentFrame),selected);
    });
    await check('Playback shortcuts stay inside Execution',async()=>{
      if(await page.locator('#btn-first').isEnabled())await page.locator('#btn-first').click();
      await selection(0);
      await page.locator('#controls-container').focus();await page.keyboard.press('ArrowRight');await selection(1);
      await page.locator('#editorial-game').evaluate(n=>{n.tabIndex=-1;n.focus();});
      await page.keyboard.press('ArrowRight');await page.keyboard.press('Space');
      assert.equal((await selection(1)).playing,false);
    });
    await check('Inspecting a source-only event and returning does not leave stale evidence',async()=>{
      await page.evaluate(()=>DebugInspection.selectEvent(renderer,matchData,0,false));assert.equal(await page.locator('#editorial-decision').isVisible(),false);
      await page.locator('#btn-first').click();await selection(0);assert.equal(await page.locator('#editorial-decision').isVisible(),true);
    });
    await check('Switching Matches keeps one set of listeners and one player',async()=>{
      for(const record of [9,10,9,10]){await page.selectOption('#match-select','matches/record-'+record+'.json');await page.waitForFunction(n=>matchData.embeddedFile==='matches/record-'+n+'.json',record);assert.equal(await page.locator('#controls-container').count(),1);}
      if(await page.locator('#btn-first').isEnabled())await page.locator('#btn-first').click();
      await selection(0);await page.locator('#btn-next').click();await selection(1);
    });
    await check('Renderer reconstruction retains visible controls and exact selection',async()=>{
      const before=await page.evaluate(()=>timeline.currentFrame);
      await page.evaluate(()=>switchSkin(currentSkin));
      assert.equal(await page.locator('#controls-container').isVisible(),true);
      assert.equal(await page.locator('#controls-container').count(),1);
      assert.equal(await page.locator('#editorial-execution #controls-container').count(),1);
      await selection(before);
      await page.locator('#btn-next').click();await selection(before+1);
    });
    await open(9);
    await check('Shared turn numbers keep distinct source events during stepping',async()=>{
      await page.locator('#btn-first').click();const first=await page.evaluate(()=>({turnNumber:renderer._frame.turnNumber,sourceEventIndex:renderer._frame.sourceEventIndex}));
      await page.locator('#btn-next').click();const second=await page.evaluate(()=>({turnNumber:renderer._frame.turnNumber,sourceEventIndex:renderer._frame.sourceEventIndex}));
      assert.equal(first.turnNumber,second.turnNumber);assert.notEqual(first.sourceEventIndex,second.sourceEventIndex);await selection(1);
    });
    await open(4);
    await check('Empty Record has no playable or navigable decision',async()=>{
      for(const id of ['#btn-play','#btn-first','#btn-last','#btn-prev','#btn-next','#speed-select','[data-local-seek]'])assert.equal(await page.locator(id).isDisabled(),true,id);
      assert.equal(await page.locator('.editorial-ribbon button').count(),0);
      assert.equal(await page.locator('#progress-fill').evaluate(n=>n.style.width),'0%');
    });
    if(process.argv[3]){
      const fixtures=path.resolve(process.argv[3]);
      for(const name of ['custom_prompt','simultaneous']){
        await page.goto(pathToFileURL(path.join(fixtures,name+'.html')).href);await page.waitForFunction(()=>typeof renderer!=='undefined'&&renderer?._editorial);
        await check(name+': singleton cannot traverse or fabricate another decision',async()=>{
          assert.equal(await page.evaluate(()=>timeline.totalFrames),1);await selection(0);
          for(const id of ['#btn-prev','#btn-next','#btn-last','[data-local-seek]'])assert.equal(await page.locator(id).isDisabled(),true,id);
          if(name==='simultaneous'){assert.equal(new URL(page.url()).searchParams.has('turn'),false);assert.doesNotMatch(await page.locator('#controls-container').innerText(),/Player null|turno 1/i);}
        });
      }
    }
    await check('Offline and error-free browser inspection',async()=>{assert.deepEqual(errors,[]);assert.deepEqual(network,[]);});
    const receipt={status:failures.length?'FAIL':'PASS',checks,failures,errors,externalRequests:network,scope:'In-flow playback of preserved offline Records; fixture actorless case is synthetic.'};
    await fs.writeFile(path.join(out,'playback-validation.json'),JSON.stringify(receipt,null,2)+'\n');console.log(JSON.stringify(receipt));if(failures.length)process.exitCode=1;
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
