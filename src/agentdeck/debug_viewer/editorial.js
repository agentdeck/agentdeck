/* Concept 02 presentation; original inspectors and the Core projection own evidence. */
const DebugEditorial = (() => {
  const own = (v, k) => Object.prototype.hasOwnProperty.call(v || {}, k);
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
  const text = v => v === undefined ? 'Não registrado' : v === null ? 'null' : v === '' ? 'Texto vazio' : typeof v === 'object' ? JSON.stringify(v, null, 2) : String(v);
  const original = v => typeof v === 'string' ? v : text(v);
  const pre = v => '<pre class="raw-code">' + esc(original(v)) + '</pre>';
  const node = (tag, className, html='') => { const n=document.createElement(tag); n.className=className; n.innerHTML=html; return n; };
  const note = t => node('p','chapter-note',esc(t));
  function disclosure(title,...children) {
    const el=node('details','disclosure editorial-disclosure','<summary>'+esc(title)+'</summary>');
    const body=node('div','disclosure-body'); body.append(...children.filter(Boolean)); el.append(body); return el;
  }
  function chapter(root,id,number,label,title) {
    const el=node('section','chapter editorial-chapter','<aside class="chapter-marker"><span class="chapter-no">'+number+' /</span><span class="chapter-name">'+label+'</span></aside><div class="chapter-body editorial-body"><h2>'+title+'</h2></div>');
    el.id=id;el.setAttribute('aria-label',label.toUpperCase());root.append(el);return el.lastElementChild;
  }
  function excerpt(value,limit=230) {
    if(typeof value!=='string')return text(value);
    if(value.length<=limit)return value;
    const head=value.slice(0,limit),stop=head.search(/\s+\S*$/);
    return (stop>0 ? head.slice(0,stop) : head)+'…';
  }
  const short = v => {const s=typeof v==='string'?JSON.stringify(v):text(v);return s.length>90?s.slice(0,87)+'…':s;};
  const accent = (r,id) => ['#6b9cff','#a087ed','#6dc9b7','#e4b769'][Math.max(0,(r.players||[]).indexOf(id))%4];
  const config = (r,id) => r.metadata?.player_configs?.[id] || {};
  const modelInfo = (r,id) => DebugEvidence.playerModel(r,id);
  function description(r) {
    const declared=r.metadata?.game_config?.description ?? r.metadata?.game_description;
    if(typeof declared==='string'&&declared.trim())return declared;
    const ids=r.players||[],configs=ids.map(id=>config(r,id));
    const models=ids.map(id=>modelInfo(r,id));
    const controllers=[...new Set(configs.map(c=>c.controller?.type).filter(v=>typeof v==='string'))];
    let lead=ids.length?'Players: '+ids.map((id,index)=>{const m=models[index];return id+(m?' ('+(m.recorded?text(m.value):'modelo não registrado')+')':'');}).join(', ')+'.':'Players não registrados.';
    if(models.some(Boolean))lead+=' Modelos solicitados conforme a configuração registrada.';
    if(controllers.length)lead+=' '+(controllers.length>1?'Controllers registrados: ':'Controller registrado: ')+controllers.join(' e ')+'.';
    return lead;
  }
  function outcome(r,hero=false) {
    const teams=RecordLoader.teamOutcomeLabel(r.metadata?.match?.team_outcomes,r.final_state?.teams,r.winner);
    if(teams)return teams+(r.metadata?.match?.outcome==='truncated'?' · limite de execução atingido':'');
    if(r.winner!==undefined&&r.winner!==null)return hero?'Vencedor '+text(r.winner):'Player '+text(r.winner)+' venceu.';
    const declared=r.metadata?.match?.outcome;
    if(declared!==undefined&&declared!==null)return 'Encerramento: '+text(declared);
    // Literal reasons are not translated into inferred wins, draws or success.
    for(const key of ['reason','resolution']){
      const value=r.final_state?.[key];
      if(typeof value==='string'&&value.trim())return key+': '+excerpt(value,120);
    }
    return own(r,'final_state')&&r.final_state!==null?'Estado final registrado':'Desfecho não registrado';
  }
  const facts=rows=>node('dl','outcome-facts',rows.map(([key,value])=>'<div><dt><code>'+esc(key)+'</code></dt><dd>'+DebugInspection.readable(value)+'</dd></div>').join(''));
  function outcomeSummary(r) {
    const summary=node('div','outcome-summary');summary.setAttribute('data-outcome-summary','');
    const match=r.metadata?.match||{},rows=[['winner',r.winner]];
    for(const key of ['team_outcomes','outcome','truncated_by_max_turns','forfeit_reason','forfeiting_player','decision_count','turns','resolved_phase_count'])if(own(match,key))rows.push(['metadata.match.'+key,match[key]]);
    summary.append(note('Resultado do Match · campos do Record'),facts(rows),note('Estado final do Game · final_state'));
    const state=r.final_state;
    if(state===null||typeof state!=='object'||Array.isArray(state)){
      summary.append(facts([['final_state',state]]));return summary;
    }
    const scalar=value=>value===null||typeof value!=='object';
    const shortScalar=value=>scalar(value)&&String(value).length<=180;
    const compact=value=>shortScalar(value)||(value!==null&&typeof value==='object'&&Object.keys(value).length<=6&&Object.values(value).every(shortScalar));
    const fields=Object.entries(state).filter(([key])=>!['_turn_count','_first_player_idx'].includes(key));
    const visible=fields.filter(([,value])=>compact(value));
    summary.append(visible.length?facts(visible):note(fields.length?'Nenhum campo compacto neste estado.':'Nenhum campo do Game neste estado.'));
    const omitted=fields.length-visible.length;
    if(omitted)summary.append(node('p','chapter-note outcome-coverage','Prévia de '+visible.length+' de '+fields.length+' campos do Game. <a href="#editorial-final-details" data-section="editorial-final-details">Ver estado final integral</a>.'));
    return summary;
  }
  function instructions(r) {
    const groups=new Map();
    r.events.forEach((e,index)=>{const i=e.data?.interaction||e.data||{};(i.prompt_blocks||[]).filter(b=>b.key==='game_instructions').forEach(b=>{
      const key=JSON.stringify(b.content),g=groups.get(key)||{content:b.content,events:[],players:new Set()};
      g.events.push(index);if(e.data?.player!==undefined)g.players.add(e.data.player);groups.set(key,g);
    });});
    return [...groups.values()];
  }
  function gameContent(body,data,legacy) {
    const r=data.record,groups=instructions(r),declared=r.metadata?.game_config?.description ?? r.metadata?.game_description;
    const scope=groups.length>1?'Trecho da variante 1 de '+groups.length+' · Players '+([...groups[0].players].join(', ')||'não identificados'):'Trecho das instruções preservadas';
    const lead=typeof declared==='string'&&declared.trim()?declared:groups.length?excerpt(groups[0].content):'Descrição e instruções textuais não incluídas neste Record. Consulte a configuração preservada abaixo.';
    body.append(node('p','chapter-intro',esc(lead)));
    if(!(typeof declared==='string'&&declared.trim())&&groups.length)body.append(note(scope+'. Texto integral e variantes abaixo.'));
    const mechanics=[...new Set(data.surface.frames.map(f=>f.mechanic))],actions=r.metadata?.game_config?.allowed_actions;
    const facts=[['Mecânica',mechanics.map(v=>v==='turn_based'?'por turnos':v).join(', ')||'Não registrada'],['Regras',groups.length?groups.length+' variante(s) no Record':'Não incluídas'],['Ações',Array.isArray(actions)?actions.length+' declaradas':'Não registradas']];
    body.append(node('div','inline-facts',facts.map(([k,v])=>'<span><strong>'+esc(k)+'</strong> '+esc(v)+'</span>').join('')));
    const rules=disclosure('Consultar regras originais do Game');rules.id='editorial-rules';
    for(const [i,g]of groups.entries()){
      const section=node('section','rules-variant','<p class="chapter-note">'+(groups.length>1?'Variante '+(i+1)+' · ':'')+'Players '+esc([...g.players].join(', ')||'não identificados')+'</p><div class="source-text">'+esc(original(g.content))+'</div>');
      section.append(disclosure('Origem deste texto',node('div','',pre({field:'prompt_blocks.game_instructions',events:g.events,players:[...g.players]}))));
      rules.lastElementChild.append(section);
    }
    if(!groups.length)rules.lastElementChild.append(note('Nenhum bloco game_instructions preservado.'));
    // Keep the technical Game inspector, removing only its now separately presented rules prefix.
    legacy.querySelector(':scope > h3')?.remove();
    const vocabulary=[...legacy.children].find(n=>n.tagName==='DETAILS'&&n.querySelector('summary')?.textContent==='Vocabulário de ações do Game');
    while(vocabulary&&legacy.firstElementChild!==vocabulary)legacy.firstElementChild.remove();
    body.append(rules,disclosure('Implementação e configuração registradas',legacy));
  }
  function playerContent(body,data,players,comparison,handshake) {
    const r=data.record,ids=r.players||[];
    body.append(node('p','chapter-intro','O Controller define como cada resposta será interpretada. Compare as configurações preservadas de cada Player.'));
    const teams=own(r.metadata?.match,'team_outcomes')&&Array.isArray(r.final_state?.teams)?r.final_state.teams:[];
    if(teams.length){
      const formation=node('section','team-membership');formation.setAttribute('data-team-membership','');
      formation.append(node('h3','','Equipes registradas'),facts(teams.map(team=>[
        team.name&&team.name!==team.id?team.name+' ['+team.id+']':team.id,team.members
      ])),note('Afiliação preservada pelo Game. O resultado coletivo não classifica a contribuição ou a sobrevivência de cada integrante.'));
      body.append(formation);
    }
    const cards=node('div','two-people');
    for(const id of ids){const c=config(r,id),model=modelInfo(r,id),rows=[];
      if(model)rows.push(['Modelo solicitado',model.value]);
      if(own(c,'temperature')||own(c.config,'temperature'))rows.push(['Temperatura',own(c,'temperature')?c.temperature:c.config.temperature]);
      if(own(c,'max_tokens')||own(c.config,'max_tokens'))rows.push(['Máximo de tokens',own(c,'max_tokens')?c.max_tokens:c.config.max_tokens]);
      if(own(c,'context_policy'))rows.push(['Histórico',c.context_policy?.id]);
      const affiliation=teams.find(team=>Array.isArray(team.members)&&team.members.includes(id));
      if(affiliation)rows.push(['Equipe',affiliation.name&&affiliation.name!==affiliation.id?affiliation.name+' ['+affiliation.id+']':affiliation.id]);
      if(!rows.length)rows.push(['Tipo registrado',c.type]);
      const card=node('article','person','<div class="person-heading"><h3>Player '+esc(id)+'</h3></div><p class="controller">'+esc(c.controller?.type || 'Controller não registrado')+'</p>'+rows.map(([k,v])=>'<div class="kv"><span class="key">'+esc(k)+'</span><span class="val">'+esc(text(v))+'</span></div>').join(''));card.style.borderTopColor=accent(r,id);cards.append(card);
    }
    body.append(cards);
    if(ids.some(id=>modelInfo(r,id)))body.append(node('p','info-hint','Configurações solicitadas. Parâmetros efetivamente enviados e modelo retornado estão nas chamadas; não são inferidos a partir destes valores.'));
    body.append(disclosure('Ver configurações completas dos Players',players,comparison,handshake));
  }
  function compactUsage(events, terminalResponse) {
    const t=DebugInspection.totals(events, terminalResponse);
    return {calls:t.calls,tokens:!t.calls?'Sem uso vinculado':t.unknownTotals?'Desconhecido · subtotal '+t.tokens.toLocaleString('pt-BR'):t.tokens.toLocaleString('pt-BR'),cost:!t.calls?'Sem custo vinculado':t.unknownCost?'Desconhecido · subtotal '+DebugFormat.cost(t.cost):DebugFormat.cost(t.cost)};
  }
  function resultContent(body,data,legacy,conclusion) {
    const r=data.record;
    body.append(node('p','chapter-intro','O resultado preservado, sem reinterpretar estratégias ou inferir causas além dos eventos da partida.'));
    body.append(node('div','result-topline','<span class="result-main">'+esc(outcome(r))+'</span>'),outcomeSummary(r));
    const failed=r.metadata?.match?.failed_provider_response,call=failed?.provider_call;
    if(call) {
      const details=disclosure('Inspecionar a chamada e o uso registrados',node('div','',pre(failed)));
      details.id='debug-failed-provider-response';
      body.append(node('h3','', 'Resposta que o Player não pôde usar'),facts([
        ['Player',call.player],['Fase',call.phase],['Motivo',call.sdk_response?.projection_error],
        ['Texto retornado',call.sdk_response?.response_text]
      ]),details);
    }
    const groups=[...(r.players||[]).map(p=>['Player '+p,r.events.filter(e=>e.data?.player===p),call?.player===p?failed:null]),['Partida',r.events,failed]];
    const rows=groups.map(([label,events,terminal])=>{const t=compactUsage(events,terminal);return '<tr><td>'+esc(label)+'</td><td>'+t.calls+'</td><td>'+esc(t.tokens)+'</td><td class="right">'+esc(t.cost)+'</td></tr>';});
    body.append(node('div','metrics-wrap','<table class="metrics-table" aria-label="Consumo por Player"><thead><tr><th>Escopo</th><th>Chamadas vinculadas</th><th>Tokens</th><th class="right">Custo estimado</th></tr></thead><tbody>'+rows.join('')+'</tbody></table>'));
    const caption=note('Resumo das chamadas registradas, com as estimativas preservadas. Cobertura e subtotais indicam valores desconhecidos; não some as linhas dos Players à da partida.');caption.classList.add('usage-caption');body.append(caption);
    const full=disclosure('Estado final, consumo e tarifas registrados',legacy,conclusion);full.id='editorial-final-details';body.append(full);
  }
  function sourcesContent(body,data,coverage) {
    const r=data.record,proof=DebugEvidence.study.sources?.[data.embeddedFile];
    body.append(node('p','chapter-intro','Dados de uma execução preservada. Textos de chamadas, configurações e estados podem ser conferidos no Record original incorporado.'));
    const rows=[['Match ID',r.match_id],['Session ID',r.metadata?.session_id],['Batch ID',r.batch_id ?? r.metadata?.batch_id],['Seed',r.seed],['AgentDeck',r.metadata?.environment?.agentdeck_version],['Record SHA-256',proof?.sha256],['Schema',r.schema_version]];
    body.append(node('table','metadata-table',rows.map(([k,v])=>'<tr><th scope="row">'+esc(k)+'</th><td>'+esc(text(v))+'</td></tr>').join('')));
    body.append(note('O HTML contém o Record integral, inclusive contextos e respostas. Nenhuma chamada é executada durante a leitura.'));
    const full=node('pre','raw-code');full.textContent=data.embeddedFile?POC_FILES[data.embeddedFile]:JSON.stringify(r,null,2);
    body.append(disclosure('Consultar Record completo incorporado',full),disclosure('Ambiente, custódia, cobertura e todos os eventos',coverage));
  }
  function mountShell() {
    const header=document.querySelector('.container > header'),brand=header.querySelector('.editorial-brand');
    header.querySelector('p')?.remove();header.className='masthead';
    const match=document.querySelector('.global-control-match');match.firstChild.textContent='';match.className='select-wrap';
    const inner=node('div','shell'),right=node('div','masthead-right','<span class="pill-subtle">Debug local</span>');right.append(match);inner.append(brand,right);header.replaceChildren(inner);document.body.prepend(header);
    brand.className='brand';brand.querySelector('.editorial-wordmark').className='brand-name';brand.querySelector('.editorial-product').className='brand-caption';brand.querySelector('.brand-name').after(node('span','brand-divider'));
    const controls=document.getElementById('global-controls');
    const footer=node('footer','shell foot','<div class="upper">AgentDeck / Debug</div><div>Inspeção local · Offline</div>');
    const options=disclosure('Abrir outro Record / opções',controls);options.classList.add('file-options');footer.append(options);document.body.append(footer);
    document.getElementById('btn-upload-match').textContent='Abrir JSON';document.getElementById('btn-load-match').textContent='Recarregar partida';
    document.getElementById('match-select').setAttribute('aria-label','Escolher partida');
    // All identity fields from this legacy footer are represented in the chapter tables/raw Record.
    document.getElementById('match-info').hidden=true;

  }
  function revealSelection(ribbon) {
    const active=ribbon.querySelector('[aria-current="true"]');if(!active)return;
    const a=active.getBoundingClientRect(),r=ribbon.getBoundingClientRect();
    if(a.left<r.left+2)ribbon.scrollLeft-=r.left+2-a.left;
    else if(a.right>r.right-2)ribbon.scrollLeft+=a.right-r.right+2;
  }
  function attach(renderer,data) {
    const root=renderer._elements.root,r=data.record;root.classList.add('editorial');
    const get=s=>root.querySelector(s),nav=get('.debug-section-nav'),game=get('#debug-game'),configs=get('.debug-extra-config'),players=get('.debug-extra-players'),comparison=get('#debug-participants'),index=get('#debug-event-index'),selectedEvent=get('#debug-selected-event'),result=get('#debug-result'),coverage=get('#debug-coverage'),study=get('[data-key="study-manifest"]'),empty=get('#debug-empty-sequence'),handshake=get('#debug-handshake-container'),conclusion=get('#debug-conclusion-container');
    const technical=[get('.debug-frame-info'),renderer._inspection.chain,renderer._extra.call,renderer._elements.promptContainer,renderer._elements.reasoningContainer,renderer._extra.interpretation,get('.debug-state-comparison'),renderer._extra.source];
    root.replaceChildren();
    const hero=node('section','hero editorial-hero','<div class="eyebrow">Execution Record</div><div class="hero-title-row"><div><h1>'+esc(r.game)+'</h1><p class="lead">'+esc(description(r))+'</p></div><div class="hero-action"><button type="button" class="quiet-btn" data-editorial-download>↓ &nbsp; Baixar Record original</button></div></div>');
    const calls=r.api_usage_summary?.total_calls,stats=[['Decisões',data.frames.length],[calls===undefined?'Chamadas vinculadas':'Chamadas',calls===undefined?DebugInspection.totals(r.events,r.metadata?.match?.failed_provider_response).calls:calls],['Duração',DebugFormat.duration(r.duration_seconds)],['Resultado',outcome(r,true)]];
    hero.append(node('div','statsline',stats.map(([k,v])=>'<div class="stat"><span class="small-label">'+k+'</span><span class="number'+(k==='Resultado'&&r.winner!=null?' success':'')+'">'+esc(text(v))+'</span>'+(k==='Resultado'?'<a class="text-link-btn" href="#editorial-result" data-section="editorial-result">Ver desfecho ↓</a>':'')+'</div>').join('')),node('p','metadata-caption','Record '+esc(r.match_id)+' · AgentDeck '+esc(text(r.metadata?.environment?.agentdeck_version))+' · SHA-256 em Sources'));root.append(hero);
    const reference=node('a','text-link-btn selected-reference');reference.setAttribute('data-reference-target','');reference.hidden=true;hero.querySelector('.hero-action').append(reference);
    const links=['editorial-game','editorial-players','editorial-execution','editorial-result','editorial-sources'];
    [...nav.querySelectorAll('a')].forEach((link,i)=>{link.dataset.section=links[i];link.href='#'+links[i];});
    // Existing section shortcuts remain keyboard accessible without adding a second hero navigation.
    nav.classList.add('chapter-shortcuts');root.prepend(nav);
    const gameBody=chapter(root,links[0],'01','Game','O que estamos testando?');gameContent(gameBody,data,game);if(study)gameBody.append(study);
    // Preserve original aggregate/config metadata under its natural chapter, not repeated in Sources.
    gameBody.querySelector('details:last-of-type > .disclosure-body').append(configs);
    const playerBody=chapter(root,links[1],'02','Players','Quem está participando?');playerContent(playerBody,data,players,comparison,handshake);
    const execution=chapter(root,links[2],'03','Execution','Decisão a decisão.');execution.append(node('p','chapter-intro','Percorra as ações registradas. Selecione uma decisão para examinar as entradas, respostas e a transição preservadas.'));
    const preparations=r.events.filter(e=>e.type==='player_handshake_complete').length;
    const local=controlsContainer;local.style.display='flex';local.querySelector('[data-sequence-summary]').textContent=data.frames.length+' decisões · '+preparations+' preparações concluídas';
    const ribbon=node('nav','timeline-scroll editorial-ribbon',data.frames.map(f=>'<button class="event-button" style="--player-accent:'+(f.player!=null?accent(r,f.player):'var(--muted)')+'" type="button" data-event-index="'+f.sourceEventIndex+'" aria-label="Decisão '+(f.index+1)+(f.player!=null?', Player '+esc(f.player):', sem ator individual registrado')+(f.turnNumber!=null?', turno '+esc(f.turnNumber):'')+'"><span class="event-number">'+String(f.index+1).padStart(2,'0')+'</span><span class="event-who"><span class="who-dot"></span>'+esc(f.player??'Evento')+'</span></button>').join(''));ribbon.setAttribute('aria-label','Decisões da partida');
    local.querySelector('[data-playback-sequence]').replaceChildren(ribbon);execution.append(local);if(empty)execution.append(empty);
    const decision=node('section','decision editorial-decision','<div class="decision-kicker" data-decision-kicker></div><h3 class="decision-title" data-decision-title></h3><p class="decision-meta" data-decision-meta></p><div class="editorial-narrative"></div><div class="inspect editorial-inspector"><div class="inspect-heading"><h3>Inspeção técnica</h3><button type="button" class="quiet-btn" data-editorial-copy>Copiar evidência</button></div><div class="inspect-tabs" role="tablist" aria-label="Evidência da decisão">'+[['context','Contexto'],['request','SDK request'],['response','SDK response'],['event','Evento original']].map(([key,label],i)=>'<button type="button" role="tab" id="editorial-tab-'+key+'" aria-controls="editorial-evidence" aria-selected="'+!i+'" tabindex="'+(i?-1:0)+'" data-editorial-tab="'+key+'">'+label+'</button>').join('')+'</div><p class="inspect-explainer" data-tab-caption></p><pre class="raw-code" id="editorial-evidence" role="tabpanel" tabindex="0" aria-labelledby="editorial-tab-context"></pre><p class="debug-copy-status chapter-note" role="status"></p><div class="debug-manual-copy" hidden><textarea aria-label="Evidência para copiar" rows="10"></textarea></div></div>');decision.id='editorial-decision';decision.hidden=!data.frames.length;execution.append(decision);
    const allDetails=disclosure('Todos os detalhes e evidências desta decisão',...technical);allDetails.hidden=!data.frames.length;execution.append(allDetails,selectedEvent,disclosure('Percurso completo · preparação, decisões e conclusão',index));
    const resultBody=chapter(root,links[3],'04','Result','Como terminou?');resultContent(resultBody,data,result,conclusion);
    const sourceBody=chapter(root,links[4],'05','Sources','De onde vêm os dados?');sourcesContent(sourceBody,data,coverage);
    root.append(renderer._elements.victoryContainer);renderer._elements.victoryContainer.style.display='none';
    decision.tabIndex=-1;selectedEvent.tabIndex=-1;
    const ui=renderer._editorial={decision,ribbon,allDetails,local,reference,tab:'context',frame:null,event:null,timeline,observationExpanded:false};
    ui.resizeObserver=new ResizeObserver(()=>{revealSelection(ribbon);syncObservation(ui);});ui.resizeObserver.observe(ribbon);ui.resizeObserver.observe(decision);
    syncControls(renderer);
    root.addEventListener('click',e=>{
      if(e.target.closest('[data-editorial-download]'))DebugEvidence.download(data);
      if(e.target.closest('[data-editorial-copy]')&&ui.frame)DebugEvidence.copyReference(data,ui.frame,decision);
      if(e.target.closest('[data-reference-target]')){
        e.preventDefault();const target=ui.event!==null?selectedEvent:decision;
        if(!target.hidden){timeline.pause();target.scrollIntoView({block:'start'});target.focus({preventScroll:true});}
      }
      const toggle=e.target.closest('[data-observation-toggle]');if(toggle){
        ui.observationExpanded=!ui.observationExpanded;syncObservation(ui);
        const box=toggle.getBoundingClientRect();if(box.top<0||box.bottom>innerHeight)toggle.scrollIntoView({block:'nearest'});
      }
      const tab=e.target.closest('[data-editorial-tab]');if(tab){ui.tab=tab.dataset.editorialTab;updateTab(renderer,data);}
    });
    decision.addEventListener('keydown',e=>{const tabs=[...decision.querySelectorAll('[role="tab"]')],i=tabs.indexOf(e.target);if(i<0||!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;e.preventDefault();e.stopPropagation();const next=e.key==='Home'?0:e.key==='End'?tabs.length-1:(i+(e.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;tabs[next].focus();tabs[next].click();});
  }
  function syncControls(renderer) {
    if(!renderer._editorial)return;
    updateControls();updateProgress();
  }
  function syncReference(ui) {
    const frame=ui.frame,event=ui.event;
    ui.reference.hidden=event===null&&!frame;
    ui.reference.href=event!==null?'#debug-selected-event':'#editorial-decision';
    ui.reference.textContent=event!==null?'Ir ao evento '+event+' selecionado ↓':frame?'Ir à decisão '+(frame.index+1)+' · evento '+frame.sourceEventIndex+' ↓':'';
  }
  function syncObservation(ui) {
    const pre=ui.decision.querySelector('#editorial-observation'),toggle=ui.decision.querySelector('[data-observation-toggle]');if(!pre||!toggle)return;
    pre.classList.toggle('is-expanded',ui.observationExpanded);
    const label=toggle.dataset.observationToggle;
    toggle.setAttribute('aria-expanded',String(ui.observationExpanded));
    toggle.textContent=(ui.observationExpanded?'Recolher ':'Expandir ')+label;
    const overflow=pre.scrollHeight>pre.clientHeight+1;
    toggle.parentElement.hidden=!ui.observationExpanded&&!overflow;
    ui.decision.querySelector('[data-observation-hint]').textContent=ui.observationExpanded?'Texto integral à vista':'Há mais conteúdo abaixo';
  }
  function updateTab(renderer,data) {
    const {decision,frame,tab}=renderer._editorial;if(!frame)return;
    const event=data.record.events[frame.sourceEventIndex],call=event.data?.interaction?.provider_call;
    const values={context:call?.composed_input,request:call?.sdk_request,response:call?.sdk_response,event};
    const captions={context:'Composição registrada para esta chamada. Instructions e mensagens mantêm seus campos originais; o papel histórico “system” não implica envio direto desse papel ao SDK.',request:'Argumentos preservados no momento da chamada ao SDK. Requisições de cada tentativa estão nos detalhes completos.',response:'Resposta retornada pelo SDK e metadados preservados no Record.',event:'Evento original completo · events['+frame.sourceEventIndex+']'};
    decision.querySelectorAll('[role="tab"]').forEach(el=>{const active=el.dataset.editorialTab===tab;el.setAttribute('aria-selected',String(active));el.tabIndex=active?0:-1;});
    const panel=decision.querySelector('[role="tabpanel"]');panel.setAttribute('aria-labelledby','editorial-tab-'+tab);panel.textContent=original(values[tab]);panel.scrollTop=0;
    decision.querySelector('[data-tab-caption]').textContent=!call&&tab!=='event'?'Não há chamada ao provider vinculada a este evento. Esse fato não permite concluir se houve perda de dados. O evento original e a observação preservada continuam disponíveis.':captions[tab];
  }
  function onFrame(renderer,data,frame) {
    const ui=renderer._editorial;if(!ui)return;ui.frame=frame;ui.event=null;ui.decision.hidden=false;ui.allDetails.hidden=false;
    const event=data.record.events[frame.sourceEventIndex],i=event.data?.interaction||{},c=config(data.record,frame.player),view=i.prompt_blocks?.find(b=>b.key==='game_view'),delta=DebugEvidence.changes(frame);
    ui.decision.querySelector('[data-decision-kicker]').textContent='DECISÃO '+String(frame.index+1).padStart(2,'0')+' / '+String(data.frames.length).padStart(2,'0')+' · EVENTO '+frame.sourceEventIndex;
    ui.decision.querySelector('[data-decision-title]').textContent=frame.player!=null?'Player '+frame.player+' · '+(c.controller?.type||'Controller não registrado'):'Evento sem ator individual registrado';
    const seconds=event.data?.turn_context?.duration,duration=Number.isFinite(seconds)?(seconds*1000).toLocaleString('pt-BR',{maximumFractionDigits:0})+' ms':'Duração não registrada';
    const model=frame.player!=null?modelInfo(data.record,frame.player):null;
    ui.decision.querySelector('[data-decision-meta]').textContent=(frame.turnNumber!=null?(frame.surfaceFrame.step_kind==='decision'?'Fase ':'Turno ')+frame.turnNumber:'Evento '+frame.sourceEventIndex)+' · '+duration+(model?' · Modelo solicitado: '+text(model.value):'');
    const row=(label,content)=>'<div class="event-narrative editorial-decision-row"><span class="rail-label">'+label+'</span><div>'+content+'</div></div>';
    const recorded=(value,cls)=>'<div class="'+cls+'">'+esc(original(value))+'</div>'+(value===''?'<p class="chapter-note">Texto vazio registrado.</p>':'');
    const hasPrompt=own(i,'prompt_text'),inputValue=view?view.content:i.prompt_text;
    const inputTitle=view?'Observação apresentada pelo Game':hasPrompt&&i.prompt_text!==null?'Prompt completo preservado':'Informação da interação';
    const inputNote=view?'Esta é a representação game_view preservada, não uma reconstrução do estado privado.':hasPrompt&&i.prompt_text===null?'O campo prompt_text foi registrado como null; o recorte game_view também não está disponível.':hasPrompt?'Recorte game_view não registrado separadamente. Este é o texto composto para a interação; não equivale à observação isolada nem ao contexto completo de uma chamada ao provider.':'Observação e prompt textual não registrados neste evento.';
    const observation=view||hasPrompt?'<pre class="preview-code" id="editorial-observation" tabindex="0" aria-label="'+(view?'Observação':'Prompt')+' integral">'+esc(original(inputValue))+'</pre><div class="observation-actions" hidden><span class="chapter-note" data-observation-hint></span><button type="button" class="text-link-btn" data-observation-toggle="'+(view?'observação':'prompt')+'" aria-controls="editorial-observation" aria-expanded="false">Expandir '+(view?'observação':'prompt')+'</button></div>'+(inputValue===''?'<p class="chapter-note">Texto vazio registrado.</p>':''):'';
    const action=event.data?.action?.value,validation=event.data?.action?.metadata?.validated,collection=frame.surfaceFrame.step_kind==='decision',skipped=frame.surfaceFrame.decision_status==='skipped';
    const status=skipped?'Resposta não interpretada; slot pulado pela política':validation===true?'Ação reconhecida pelo Controller':validation===false?'Ação não reconhecida pelo Controller':frame.player!=null||i.controller_metadata!=null?'Reconhecimento pelo Controller não registrado':'';
    const sample=delta.slice(0,6),changes=sample.map(d=>'<div class="delta"><span class="delta-path">'+esc(d.field)+'</span><span class="delta-before">'+esc(d.beforeAbsent?'Campo ausente':short(d.before))+'</span><span>→</span><span class="delta-after">'+esc(d.afterAbsent?'Campo ausente':short(d.after))+'</span></div>').join('');
    const deltaNote='Prévia de '+sample.length+' de '+delta.length+' alterações canônicas; valores longos abreviados. Conteúdo integral abaixo.';
    const declared=frame.reasoning!=null&&frame.reasoning!==''&&!(typeof i.response_text==='string'&&i.response_text.includes(String(frame.reasoning)))?'<p class="info-hint">Justificativa declarada: '+esc(text(frame.reasoning))+'</p>':'';
    const collectionState=frame.resolution
      ? '<p class="chapter-note">Coleta concluída. A transição conjunta está registrada separadamente.</p><button type="button" class="text-link-btn" data-event-index="'+frame.resolution.sourceEventIndex+'">Ver resolução conjunta · evento '+frame.resolution.sourceEventIndex+'</button>'
      : '<p class="chapter-note">Coleta sem resolução registrada. Nenhuma transição conjunta foi registrada para esta fase.</p>';
    const collectionDetails='<h4>Decisão coletada · resolução conjunta</h4><p class="applied-action"><span class="action-code">'+esc(typeof action==='string'?excerpt(action,90):short(action))+'</span><span class="status-note">'+esc(status)+'</span></p>'+collectionState+'<details class="disclosure"><summary>Decisão e vínculo originais</summary><div class="disclosure-body">'+pre({action:event.data.action,decision_id:frame.surfaceFrame.decision_id,decision_status:frame.surfaceFrame.decision_status,phase_index:frame.surfaceFrame.phase_index})+'<p class="chapter-note">O estado preservado nesta coleta ainda não aplica a decisão. A mudança pertence à resolução do conjunto.</p></div></details>';
    const html=row('Recebeu','<h4>'+inputTitle+'</h4><p class="chapter-note">'+inputNote+'</p>'+observation)+row('Respondeu','<h4>'+(frame.player!=null?'Resposta original do Player':'Resposta registrada na interação')+'</h4>'+recorded(i.response_text,'quoted-response')+declared+(i.provider_call?.attempts?.length>1?'<p class="info-hint">'+i.provider_call.attempts.length+' tentativas registradas; contextos individuais nos detalhes completos.</p>':''))+row(collection?'Coleta':'Ação',collection?collectionDetails:'<h4>Ação registrada e mudança de estado</h4><p class="applied-action"><span class="action-code">'+esc(typeof action==='string'?excerpt(action,90):short(action))+'</span><span class="status-note">'+esc(status)+'</span></p><div class="delta-list">'+(changes||'<span class="chapter-note">Nenhuma diferença na projeção desta decisão.</span>')+'</div><p class="micro-summary">'+esc(deltaNote)+'</p><details class="disclosure"><summary>Ação e deltas completos · projeção canônica</summary><div class="disclosure-body">'+pre({action:event.data.action,state_delta:frame.surfaceFrame.state_delta})+'<p class="chapter-note">A validação de formato não confirma legalidade ou aplicação bem-sucedida. Consulte a transição e os eventos originais.</p></div></details>');
    ui.decision.querySelector('.editorial-narrative').innerHTML=html;
    ui.decision.querySelector('.debug-copy-status').textContent='';ui.decision.querySelector('.debug-manual-copy').hidden=true;
    ui.ribbon.querySelectorAll('button').forEach(b=>b.setAttribute('aria-current',String(Number(b.dataset.eventIndex)===frame.sourceEventIndex)));
    revealSelection(ui.ribbon);
    syncReference(ui);syncObservation(ui);updateTab(renderer,data);syncControls(renderer);
  }
  function onEvent(renderer,index) {const ui=renderer._editorial;if(!ui)return;ui.event=index;ui.decision.hidden=true;ui.allDetails.hidden=true;ui.ribbon.querySelectorAll('button').forEach(b=>b.setAttribute('aria-current','false'));syncReference(ui);syncControls(renderer);}
  function detach(renderer) {
    const ui=renderer._editorial;
    if(ui){ui.resizeObserver.disconnect();ui.local.style.display='none';document.querySelector('body > .container').append(ui.local);}
    renderer._editorial=null;
  }
  mountShell();return {attach,onFrame,onEvent,detach};
})();
