/* UI contract checks for Concept 02 fidelity. Mutations below are isolated presentation fixtures. */
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {chromium}=require(process.env.DEBUG_PLAYWRIGHT_MODULE||'playwright');
(async()=>{
 const artifact=path.resolve(process.argv[2]), base=pathToFileURL(artifact).href, checks=[],errors=[];
 const browser=await chromium.launch({executablePath:process.env.DEBUG_CHROMIUM_PATH,args:['--no-sandbox']});
 try{
 const p=await browser.newPage({viewport:{width:1440,height:1000}});p.on('pageerror',e=>errors.push(e.message));
 async function open(n=10){await p.goto(base+'?match=matches%2Frecord-'+n+'.json&event=8');await p.waitForFunction(()=>renderer?._editorial&&matchData?.frames);}
 await open();
 assert.match(await p.locator('[data-decision-title]').textContent(),/^Player B · ReasoningController$/);
 assert.match(await p.locator('[data-decision-kicker]').textContent(),/04 \/ 07 · EVENTO 8$/);
 for(const [name,expected] of [['prev',2],['next',3],['reset',0]]){
   await p.locator('[data-local-'+name+']').click();assert.equal(await p.evaluate(()=>timeline.currentFrame),expected);
   assert.equal(await p.locator('[data-local-position]').textContent(),`${expected+1} de 7`);
 }
 await p.locator('[data-local-seek]').fill('6');
 assert.equal(await p.evaluate(()=>timeline.currentFrame),6);
 assert.equal(await p.locator('#progress-fill').evaluate(n=>n.style.width),'100%');
 assert.equal(await p.locator('[data-local-next]').isDisabled(),true);
 await p.evaluate(()=>{document.querySelector('[data-local-play]').click();document.querySelector('[data-local-play]').click();});
 assert.equal(await p.evaluate(()=>timeline.currentFrame),0);
 assert.equal(await p.evaluate(()=>timeline.isPlaying),false);
 assert.equal(await p.locator('#progress-fill').evaluate(n=>n.style.width),'0%');
 assert.equal(await p.locator('[data-local-prev]').isDisabled(),true);
 assert.equal(await p.locator('[data-local-position]').textContent(),'1 de 7');
 assert.equal(await p.locator('.editorial-ribbon [aria-current=true]').getAttribute('data-event-index'),'5');
 checks.push('Local previous/next/seek/reset and Replay→immediate pause share the existing Timeline, exact event and section progress.');
 await p.locator('.local-playback').evaluate(n=>scrollTo({top:n.getBoundingClientRect().top+scrollY-40,behavior:'instant'}));
 const before=await p.evaluate(()=>scrollY);
 await p.locator('[data-local-play]').click();
 await p.waitForFunction(()=>timeline.currentFrame>0);
 assert.equal(await p.evaluate(()=>timeline.isPlaying),true);
 assert.ok(Math.abs((await p.evaluate(()=>scrollY))-before)<=2,'playback must not move the reading position');
 await p.locator('[data-local-play]').click();
 assert.equal(await p.evaluate(()=>timeline.isPlaying),false);
 // A source-only event must not leave stale decision evidence. A range move restores it.
 await p.evaluate(()=>DebugInspection.selectEvent(renderer,matchData,0,false));
 assert.equal(await p.locator('#editorial-decision').isVisible(),false);
 assert.equal(await p.locator('[data-local-position]').textContent(),'Evento 0');
 await p.locator('[data-local-seek]').fill('0');
 assert.equal(await p.locator('#editorial-decision').isVisible(),true);
 checks.push('Running playback keeps vertical reading position; selecting a non-gameplay event and returning restores one coherent selection.');
 // Recognition is independent of compliance with the entire requested response format (AP4).
 const recognition=await p.evaluate(()=>{
   const original=POC_FILES[matchData.embeddedFile],statuses=[];
   for(const metadata of [
     {validated:true,contract_satisfied:false},
     {validated:true,contract_satisfied:true},
     {validated:true},
     {validated:false,contract_satisfied:false},
     {contract_satisfied:true},
     {validated:null,contract_satisfied:false},
   ]){
     const record=structuredClone(matchData.record),f=matchData.frames[0];
     record.events[f.sourceEventIndex].data.action.metadata=metadata;
     DebugEditorial.onFrame(renderer,{...matchData,record},f);
     statuses.push(document.querySelector('.status-note').textContent);
   }
   return {statuses,unchanged:original===POC_FILES[matchData.embeddedFile]};
 });
 assert.equal(recognition.unchanged,true);
 assert.deepEqual(recognition.statuses,[
   'Ação reconhecida pelo Controller','Ação reconhecida pelo Controller',
   'Ação reconhecida pelo Controller','Ação não reconhecida pelo Controller',
   'Reconhecimento pelo Controller não registrado','Reconhecimento pelo Controller não registrado',
 ]);
 checks.push('Controller recognition never claims full format compliance; contract_satisfied remains independent, including false, absent and null metadata.');
 // Distinct contracts: controller validation, Game application, cost coverage.
 const fixture=await p.evaluate(()=>{
   const original=POC_FILES[matchData.embeddedFile],results=[];
   for(const mode of ['error','skip','unknown']){
     const record=structuredClone(matchData.record), f=matchData.frames[0],e=record.events[f.sourceEventIndex];
     e.data.action.metadata={validated:true};e.data.applied=false;
     if(mode==='error')e.data.application_error='illustrative failure';
     if(mode==='skip')e.data.skipped=true;
     if(mode==='unknown')delete e.data.applied;
     e.data.interaction.response_text=mode==='error'?'':mode==='skip'?null:false;
     e.data.interaction.prompt_blocks=[{key:'game_view',content:mode==='error'?'':mode==='skip'?null:false}];
     DebugEditorial.onFrame(renderer,{...matchData,record},f);
     results.push({mode,narrative:document.querySelector('.editorial-narrative').textContent,response:document.querySelector('.quoted-response').textContent});
   }
   return {results,unchanged:original===POC_FILES[matchData.embeddedFile]};
 });
 assert.equal(fixture.unchanged,true);
 assert.deepEqual(fixture.results.map(r=>r.response),['','null','false']);
 for(const r of fixture.results){assert.ok(!r.narrative.includes('APLICADO'));assert.match(r.narrative,/Ação registrada/);assert.match(r.narrative,/Validação de formato não confirma|validação de formato não confirma/);}
 checks.push('Isolated error/skip/unknown-application fixtures never claim success; empty/null/false remain distinct and original bytes are untouched.');
 await open(3);
 await p.locator('.editorial-ribbon button').first().click();
 assert.equal(await p.locator('[data-local-seek]').isDisabled(),true);
 assert.equal(await p.locator('[data-local-prev]').isDisabled(),true);
 assert.equal(await p.locator('[data-local-next]').isDisabled(),true);
 const conclusion=await p.evaluate(()=>matchData.record.events.findIndex(e=>e.type==='player_conclusion'));
 assert.ok(conclusion>=0);await p.evaluate(index=>DebugInspection.selectEvent(renderer,matchData,index,false),conclusion);
 assert.equal(await p.locator('#editorial-decision').isVisible(),false);
 await p.locator('[data-local-reset]').click();
 assert.equal(await p.locator('#editorial-decision').isVisible(),true);
 assert.match(await p.locator('[data-tab-caption]').textContent(),/Não há chamada ao provider vinculada/);
 assert.doesNotMatch(await p.locator('[data-tab-caption]').textContent(),/chamada perdida/);
 await open(4);
 for(const control of ['play','prev','next','reset','seek'])assert.equal(await p.locator('[data-local-'+control+']').isDisabled(),true);
 checks.push('Zero/one-decision and provider-free Games do not fabricate decisions or lost calls; Conclusion stays separate.');
 await open();
 const scopedRules=await p.evaluate(()=>{
   const data={...matchData,record:structuredClone(matchData.record)};
   const inputs=data.record.events.map(e=>e.data?.interaction||e.data||{});
   const target=inputs.flatMap(i=>i.prompt_blocks||[]).find(b=>b.key==='game_instructions');
   target.content='Illustrative variant for one Player only. '+ 'A long instruction. '.repeat(30);
   // Rebuilding only the renderer exercises the same scope grouping without altering source Records.
   const Renderer=renderer.constructor;renderer.destroy();renderer=new Renderer();renderer.init(viewerContainer,data);
   return {text:document.querySelector('#editorial-game').textContent,raw:document.querySelector('#editorial-rules').textContent};
 });
 assert.match(scopedRules.text,/Trecho da variante 1 de 2/);assert.match(scopedRules.raw,/Variante 2/);
 checks.push('Isolated differing-instructions fixture labels scope and exposes both full variants; no invented experiment purpose.');
 await open();
 for(const width of [1440,768,390,320]){
   await p.setViewportSize({width,height:width===1440?1000:844});
   assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'overflow '+width);
   await p.locator('[data-editorial-tab=context]').focus();
   const focus=await p.locator('[data-editorial-tab=context]').evaluate(n=>{const r=n.getBoundingClientRect();return {focused:n===document.activeElement,visible:r.top>=0&&r.bottom<=innerHeight,unobscured:n.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))};});
   assert.equal(focus.focused,true);assert.ok(focus.visible&&focus.unobscured,'technical tab focus is obscured '+width);
   await p.keyboard.press('ArrowRight');assert.equal(await p.locator('[data-editorial-tab=request]').evaluate(n=>n===document.activeElement),true);
 }
 checks.push('All four widths fit; focused technical controls remain unobscured and keyboard tabs preserve focus.');
 assert.deepEqual(errors,[]);
 const report={status:'PASS',checks,fixtureScope:'In-memory presentation-only mutations, never historical evidence or exports.',errors};
 await fs.writeFile(path.join(path.dirname(artifact),'fidelity-functional-validation.json'),JSON.stringify(report,null,2)+'\n');console.log(JSON.stringify(report));
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1;});
