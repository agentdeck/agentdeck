/* Private, reproducible reference/candidate screenshots. The original PoC stays an input, not a dependency. */
const fs=require('node:fs/promises'),path=require('node:path'),assert=require('node:assert/strict');
const {createHash}=require('node:crypto'),{pathToFileURL}=require('node:url');
const {chromium}=require(process.env.DEBUG_PLAYWRIGHT_MODULE||'playwright');
const hash=s=>createHash('sha256').update(s).digest('hex');
(async()=>{
 const reference=path.resolve(process.argv[2]),candidate=path.resolve(process.argv[3]),out=path.resolve(process.argv[4]);
 await fs.mkdir(out,{recursive:true});
 const report={reference_html_sha256:hash(await fs.readFile(reference)),candidate_html_sha256:hash(await fs.readFile(candidate)),visual_status:'REVISÃO HUMANA PENDENTE',captures:[]};
 assert.equal(report.reference_html_sha256,'7c50201d8109076adf4c5af30dacfd6d9675bf7e95c6a46cdd2c47837453be36','Unexpected approved reference');
 const browser=await chromium.launch({executablePath:process.env.DEBUG_CHROMIUM_PATH,args:['--no-sandbox']});
 try{
 for(const width of [1440,768,390,320])for(const kind of ['reference','candidate']){
 const p=await browser.newPage({viewport:{width,height:width===1440?1000:844},deviceScaleFactor:1});const errors=[];p.on('pageerror',e=>errors.push(e.message));
 await p.goto(pathToFileURL(kind==='reference'?reference:candidate).href+(kind==='candidate'?'?skin=debug&match=matches%2Frecord-10.json&event=8':''));
 if(kind==='reference'){await p.selectOption('#match-select','0');await p.locator('#timeline button').nth(3).click();await p.locator('[data-tab=context]').click();}
 else{await p.waitForSelector('#editorial-decision');await p.locator('[data-editorial-tab=context]').click();}
 await p.evaluate(async()=>{await document.fonts.ready;document.documentElement.style.scrollBehavior='auto';scrollTo({top:0,behavior:'instant'});});
 const state=await p.evaluate(k=>k==='reference'?{
  raw:JSON.parse(document.querySelector('#records-data').textContent).matches[0].raw,
  kicker:document.querySelector('#decision-kicker').textContent,title:document.querySelector('#decision-title').textContent,
  response:document.querySelector('.quoted-response').textContent,context:document.querySelector('#inspect-code').textContent,
  tab:document.querySelector('[data-tab][aria-selected=true]').dataset.tab
 }:{raw:POC_FILES[matchData.embeddedFile],kicker:document.querySelector('[data-decision-kicker]').textContent,title:document.querySelector('[data-decision-title]').textContent,response:document.querySelector('.quoted-response').textContent,context:document.querySelector('#editorial-evidence').textContent,tab:document.querySelector('[data-editorial-tab][aria-selected=true]').dataset.editorialTab,event:renderer._frame.sourceEventIndex},kind);
 state.record_sha256=hash(state.raw);state.match=JSON.parse(state.raw).match_id;delete state.raw;
 state.response_sha256=hash(state.response);delete state.response;state.context_sha256=hash(state.context);delete state.context;
 assert.equal(state.match,'match_85f7ea94');assert.equal(state.record_sha256,'e8aefba0bb819ba8a08d09f9ff2ad163165bc33dd6919e80242fbd9ea9eed589');
 assert.match(state.kicker,/DECISÃO 04 \/ 07\s+·\s+EVENTO 8/);assert.equal(state.tab,'context');
 assert.match(state.title,/Player B.*ReasoningController/);
 const selectors={shell:kind==='reference'?'main.shell':'body>.container',hero:'.hero',title:'.hero h1',lead:'.hero .lead',chapter:'.chapter',heading:'.chapter h2',player:'.person h3',decision:'.decision-title',controller:'.person .controller',observation:'.preview-code',response:'.quoted-response',inspection:'.inspect-heading h3',tab:'.inspect-tabs button',code:'.inspect .raw-code',result:'.result-main',sources:'.metadata-table'};
 const metrics=await p.evaluate(selectors=>Object.fromEntries(Object.entries(selectors).map(([k,s])=>{const n=document.querySelector(s),c=getComputedStyle(n),r=n.getBoundingClientRect();return[k,{x:r.x,width:r.width,height:r.height,fontSize:c.fontSize,lineHeight:c.lineHeight,fontWeight:c.fontWeight,fontFamily:c.fontFamily,paddingTop:c.paddingTop,paddingBottom:c.paddingBottom,paddingLeft:c.paddingLeft,paddingRight:c.paddingRight,gridColumns:c.gridTemplateColumns,gap:c.columnGap,marginBottom:c.marginBottom,maxHeight:c.maxHeight}]})),selectors);
 const full=`${kind}-${width}-full.png`;await p.screenshot({path:path.join(out,full),fullPage:true});
 const chapters={opening:null,game:kind==='reference'?'#game':'#editorial-game',players:kind==='reference'?'#players':'#editorial-players',execution:kind==='reference'?'#execution':'#editorial-execution',inspector:'.inspect',result:kind==='reference'?'#result':'#editorial-result',sources:kind==='reference'?'#sources':'#editorial-sources'};
 const files={full};
 for(const [name,selector]of Object.entries(chapters)){
   if(selector)await p.locator(selector).evaluate(n=>scrollTo({top:n.getBoundingClientRect().top+scrollY,behavior:'instant'}));else await p.evaluate(()=>scrollTo({top:0,behavior:'instant'}));
   const file=`${kind}-${width}-${name}.png`;
   // Viewport crops preserve the actual floating bar, typography and visible density at the same chapter boundary.
   await p.screenshot({path:path.join(out,file)});files[name]=file;
 }
 const shape=await p.evaluate(()=>({viewport:innerWidth,scrollWidth:document.documentElement.scrollWidth,height:document.documentElement.scrollHeight}));
 assert.ok(shape.scrollWidth<=width+1);assert.deepEqual(errors,[]);
 report.captures.push({kind,width,state,metrics,shape,files});await p.close();
 }
 report.geometry=report.captures.filter(c=>c.kind==='candidate').map(c=>{const r=report.captures.find(r=>r.kind==='reference'&&r.width===c.width);return{width:c.width,checks:[['shell','width'],['shell','paddingLeft'],['hero','paddingTop'],['hero','paddingBottom'],['title','fontSize'],['title','lineHeight'],['chapter','gridColumns'],['chapter','gap'],['heading','fontSize'],['controller','fontSize'],['player','lineHeight'],['decision','lineHeight'],['observation','fontSize'],['observation','maxHeight'],['response','fontSize'],['inspection','fontSize'],['tab','fontSize'],['code','fontSize'],['code','maxHeight']].map(([node,prop])=>({node,prop,reference:r.metrics[node][prop],candidate:c.metrics[node][prop],equal:r.metrics[node][prop]===c.metrics[node][prop]}))}});
 await fs.writeFile(path.join(out,'comparison.json'),JSON.stringify(report,null,2)+'\n');console.log(JSON.stringify({captures:report.captures.length,geometry:report.geometry.map(g=>({width:g.width,differences:g.checks.filter(x=>!x.equal)})),visual:report.visual_status}));
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1;});
