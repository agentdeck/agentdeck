const DebugFormat = {
  cost(value) {
    if (!Number.isFinite(value)) return "Desconhecido";
    if (value > 0 && value < 0.0000001) return "< US$ 0,0000001";
    return "US$ " + value.toLocaleString("pt-BR",{minimumFractionDigits:2,maximumFractionDigits:7});
  },
  date(value) {
    if (value === undefined || value === null) return "Não registrado";
    const d = new Date(typeof value === "number" ? value * 1000 : value);
    if (!Number.isFinite(d.getTime())) return String(value);
    return new Intl.DateTimeFormat("pt-BR", {dateStyle:"short", timeStyle:"medium"}).format(d) +
      " (" + new Intl.DateTimeFormat("pt-BR", {timeZoneName:"longOffset"}).formatToParts(d).find(p=>p.type==="timeZoneName").value + ")";
  },
  duration(seconds) {
    if (!Number.isFinite(seconds)) return "Não registrado";
    if (seconds < 60) return seconds.toLocaleString("pt-BR",{maximumFractionDigits:2}) + " s";
    return Math.floor(seconds/60).toLocaleString("pt-BR") + " min " + (seconds%60).toLocaleString("pt-BR",{maximumFractionDigits:2}) + " s";
  }
};
/* More preserved evidence within the original Debug composition. No inference or execution. */
const DebugEvidence = (() => {
  const study = JSON.parse(document.getElementById("poc-study").textContent);
  let roles = {};
  const esc = (value) =>
    String(value ?? "").replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );
  const json = (value) => JSON.stringify(value, null, 2);
  const present = (value) => value !== null && value !== undefined;
  // Applicability comes from preserved configuration/calls, never Player class names.
  function playerProviderBacked(record, id) {
    const config = record.metadata?.player_configs?.[id] || {};
    if (present(config.provider) || present(config.model)) return true;
    return (record.events || []).some((event) => event.data?.player === id &&
      [event.data, event.data?.interaction].some((interaction) =>
        present(interaction?.provider_call) || present(interaction?.usage_info?.model) ||
        present(interaction?.usage_info?.provider)));
  }
  function playerModel(record, id) {
    const config = record.metadata?.player_configs?.[id] || {};
    if (Object.hasOwn(config, "model")) return {value: config.model, recorded: true};
    // A call establishes applicability, not the missing requested configuration.
    return playerProviderBacked(record, id) ? {value: undefined, recorded: false} : null;
  }
  const text = (value) =>
    value === undefined
      ? "Não registrado"
      : value === null
        ? "null"
        : value === true
          ? "Sim"
          : value === false
            ? "Não"
            : typeof value === "object"
              ? json(value)
              : String(value);
  const number = (value, d = 0) =>
    present(value) && Number.isFinite(Number(value))
      ? Number(value).toLocaleString("pt-BR", {
          minimumFractionDigits: d,
          maximumFractionDigits: d,
        })
      : "Não registrado";
  const cost = DebugFormat.cost;
  const pre = (value) =>
    '<pre data-recorded-empty="' +
    (value === "") +
    '"><span>' +
    esc(typeof value === "string" ? value : json(value)) +
    "</span></pre>";
  const details = (key, title, content) =>
    '<details class="debug-extra-detail" data-key="' +
    esc(key) +
    '"><summary>' +
    esc(title) +
    "</summary><div>" +
    content +
    "</div></details>";
  const facts = (rows) =>
    '<dl class="debug-extra-facts">' +
    rows
      .map(
        ([k, v, status = v === undefined ? "unknown" : ""]) =>
          "<div><dt>" + esc(k) + '</dt><dd data-debug-status="' + esc(status) + '"' +
          (v !== null && typeof v === "object" ? ' class="debug-fact-code"' : "") +
          ">" + esc(text(v)) + "</dd></div>",
      )
      .join("") +
    "</dl>";
  const stats = (rows) =>
    '<div class="debug-extra-stats">' +
    rows
      .map(
        ([k, v, numeric = Number.isFinite(v), status = v === undefined ? "unknown" : ""]) =>
          '<div class="' + (numeric && typeof v === "string" ? "debug-stat-measure" : "") +
          '" data-debug-status="' + esc(status) + '"><small>' +
          esc(k) +
          "</small><strong" +
          (numeric ? "" : ' class="debug-stat-text"') +
          ">" +
          esc(text(v)) +
          "</strong></div>",
      )
      .join("") +
    "</div>";
  const role = (id) => present(id)
    ? "Player " + id + (roles[id] ? " · " + roles[id] : "")
    : "Sem ator individual registrado";
  const validationStatus = (value) => value === true ? "success" : value === false ? "error" : "unknown";
  const messages = (items) =>
    (items || [])
      .map(
        (m, i) =>
          '<article class="debug-extra-message"><h4>' +
          String(i + 1).padStart(2, "0") +
          " · " +
          (m.role === "system"
            ? "Instructions · papel histórico: system"
            : esc(m.role)) +
          "</h4>" +
          pre(m.content) +
          "</article>",
      )
      .join("");
  function composedContext(call) {
    const context = call.composed_input,
      args = call.sdk_request?.arguments || {};
    const nativeFields = [
      ["instructions", args],
      ["system", args],
      ["system_instruction", args.config],
    ]
      .filter(([field, object]) => object && Object.hasOwn(object, field))
      .map(([field]) =>
        field === "system_instruction"
          ? "arguments.config.system_instruction"
          : "arguments." + field,
      );
    let result =
      '<p class="debug-extra-note">Contexto preparado pelo AgentDeck. ' +
      "Instructions são instruções do Player; USER e ASSISTANT identificam mensagens. " +
      "USER não significa que o texto foi digitado por uma pessoa. " +
      "Confira o formato enviado ao provider em Argumentos exatos entregues ao SDK.</p>";
    if (nativeFields.length)
      result += facts([["Campo de instruções registrado no SDK", nativeFields.join(", ")]]);
    if (!context)
      return result + '<p class="debug-extra-note">Contexto composto não registrado.</p>';
    if (Object.hasOwn(context, "instructions")) {
      result +=
        '<div class="debug-extra-instructions"><h4>Instructions · instruções do Player</h4>' +
        (context.instructions === null
          ? '<p class="debug-extra-note">Sem instruções adicionais configuradas (null).</p>'
          : pre(context.instructions)) +
        "</div>";
    } else if (context.messages?.some((message) => message.role === "system")) {
      result +=
        '<p class="debug-extra-note">Neste Record anterior, as instruções foram registradas ' +
        'internamente com o papel system. O papel e a posição originais estão preservados ' +
        'abaixo; isso não afirma que o SDK recebeu uma mensagem system.</p>';
    } else {
      result += '<p class="debug-extra-note">Instructions não registradas separadamente neste Record.</p>';
    }
    return result + messages(context.messages);
  }
  function changes(frame) {
    // Paths, array granularity and field presence belong to the Core projector.
    return Object.entries(frame.surfaceFrame.state_delta).map(
      ([field, delta]) => ({
        field,
        ...delta,
        beforeAbsent: delta.before_present === false,
        afterAbsent: delta.after_present === false,
      }),
    );
  }
  function fill(element, html) {
    const open = new Map(
      [...element.querySelectorAll("details[data-key]")].map((el) => [
        el.dataset.key,
        el.open,
      ]),
    );
    const active = document.activeElement,
      key = element.contains(active)
        ? active.closest("[data-key]")?.dataset.key
        : null;
    element.innerHTML = html;
    element.querySelectorAll("details[data-key]").forEach((el) => {
      if (open.has(el.dataset.key)) el.open = open.get(el.dataset.key);
    });
    if (key)
      element
        .querySelector('[data-key="' + CSS.escape(key) + '"]>summary')
        ?.focus({ preventScroll: true });
  }
  function source(data) {
    return data.embeddedFile ? study.sources[data.embeddedFile] || null : null;
  }
  function url(data, frame) {
    const next = new URL(location.href);
    next.searchParams.set("skin", "debug");
    if (data.embeddedFile) next.searchParams.set("match", data.embeddedFile);
    else next.searchParams.delete("match");
    if (present(frame.turnNumber)) next.searchParams.set("turn", String(frame.turnNumber));
    else next.searchParams.delete("turn");
    next.searchParams.set("event", String(frame.sourceEventIndex));
    return next;
  }
  function syncURL(data, frame) {
    try {
      history.replaceState({}, "", url(data, frame));
    } catch {}
  }
  function reference(data, frame) {
    const event = data.record.events[frame.sourceEventIndex],
      d = event.data,
      i = d.interaction || {},
      call = i.provider_call,
      proof = source(data),
      view = i.prompt_blocks?.find((b) => b.key === "game_view");
    return [
      "AgentDeck Debug · Evidência registrada",
      "Partida: " +
        data.matchId +
        "\nDecisão: " +
        (frame.index + 1) +
        (present(frame.turnNumber) ? "\nTurno: " + text(frame.turnNumber) : "") +
        "\nAtor: " +
        role(frame.player) +
        "\nEvento: events[" +
        frame.sourceEventIndex +
        "]\nChamada: " +
        (call?.call_id || "Não registrada"),
      data.embeddedFile
        ? "Reabrir a seleção: " + url(data, frame).href
        : "Abrir o viewer: " +
          url(data, frame).href +
          "\nPara reencontrar esta seleção, carregue novamente este JSON e vá ao evento " +
          frame.sourceEventIndex +
          ". O arquivo carregado não é transportado pelo link.",
      "Fonte: " +
        (proof?.path || "JSON carregado pelo usuário") +
        "\nSHA-256 original: " +
        (proof?.sha256 || "Não disponível para este arquivo carregado"),
      "OBSERVAÇÃO TEXTUAL DO GAME\n" +
        (view ? text(view.content) : "Não incluída") +
        "\nRepresentação consultada: bloco textual game_view; nenhuma observação foi reconstruída.",
      ...(!view && Object.prototype.hasOwnProperty.call(i, "prompt_text")
        ? ["PROMPT DA INTERAÇÃO · TEXTO PRESERVADO\n" + text(i.prompt_text) +
           "\nFonte: interaction.prompt_text; não equivale à observação isolada nem ao contexto completo do provider."]
        : []),
      "CONTEXTO PREPARADO · INSTRUCTIONS E MENSAGENS\n" + text(call?.composed_input),
      "REQUISIÇÃO REGISTRADA NO SDK\n" + text(call?.sdk_request),
      "RESPOSTA REGISTRADA\n" + text(i.response_text),
      "INTERPRETAÇÃO / AÇÃO\n" + text(d.action),
      ...(frame.surfaceFrame.step_kind === "decision"
        ? ["COLETA SIMULTÂNEA\n" + json({
            decision_id: frame.surfaceFrame.decision_id,
            decision_status: frame.surfaceFrame.decision_status,
            phase_index: frame.surfaceFrame.phase_index,
            resolution_event: frame.resolution ? "events[" + frame.resolution.sourceEventIndex + "]" : null,
          }) + "\nA decisão coletada não é uma transição individual; a resolução conjunta é registrada separadamente."]
        : ["MUDANÇAS REGISTRADAS · PROJEÇÃO CANÔNICA\n" +
            json(frame.surfaceFrame.state_delta)]),
      "USO DESTA CHAMADA\n" +
        json({
          input_tokens: i.usage_info?.prompt_tokens,
          output_tokens: i.usage_info?.completion_tokens,
          cost_usd: i.usage_info?.cost,
          latency_ms: i.usage_info?.latency_ms,
        }),
    ].join("\n\n");
  }
  async function copyReference(data, frame, root) {
    const value = reference(data, frame),
      status = root.querySelector(".debug-copy-status");
    let ok = false;
    try {
      if (navigator.clipboard?.writeText) {
        await Promise.race([
          navigator.clipboard.writeText(value),
          new Promise((_, reject) =>
            setTimeout(() => reject(new Error("clipboard timeout")), 1200),
          ),
        ]);
        ok = true;
      }
    } catch {}
    if (!ok) {
      const input = document.createElement("textarea");
      input.value = value;
      input.style.cssText =
        "position:fixed;left:0;top:0;width:1px;height:1px;opacity:0";
      root.appendChild(input);
      input.select();
      try {
        ok = document.execCommand("copy");
      } catch {}
      input.remove();
    }
    status.textContent = ok
      ? "Evidência e referência copiadas. Cole na conversa."
      : "Selecione e copie a evidência abaixo.";
    if (!ok) {
      const fallback = root.querySelector(".debug-manual-copy");
      fallback.hidden = false;
      const area = fallback.querySelector("textarea");
      area.value = value;
      area.focus();
      area.select();
    }
  }
  function download(data) {
    const original = data.embeddedFile ? POC_FILES[data.embeddedFile] : null;
    const blob = new Blob([original || json(data.record)], {
        type: "application/json;charset=utf-8",
      }),
      href = URL.createObjectURL(blob),
      a = document.createElement("a");
    a.href = href;
    a.download = data.matchId + (original ? "" : ".export") + ".json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  }
  function phaseCards(data, id, config) {
    const events = data.record.events.filter(e=>e.data?.player===id);
    const policy = data.record.metadata?.execution_config?.conclusion;
    const originNames = {default:"Padrão do AgentDeck",custom:"Configurado pelo autor",disabled:"Sem template (desabilitado no Player)",game:"Template fornecido pelo Game"};
    return ["handshake","turn","conclusion"].map(phase=>{
      const effective = config.effective_templates?.[phase];
      const template = effective ? effective.template : config.templates?.[phase];
      const origin = effective?.origin || config.template_origins?.[phase];
      const observed = events.filter(e=>phase==="turn" ? e.type==="gameplay" || e.type==="player_action_parse_failed" : phase==="handshake" ? ["player_handshake_complete","player_handshake_abort"].includes(e.type) : e.type==="player_conclusion");
      const label = {handshake:"Handshake",turn:"Turno",conclusion:"Conclusion"}[phase];
      const enabled = phase==="conclusion" ? (policy ? policy.enabled ? "Habilitada · seleção: " + policy.mode : "Desabilitada pela política da sessão" : "Política não preservada neste Record") : "Controlada pelo fluxo de execução";
      return details("phase-"+id+"-"+phase, label + " · " + (observed.length ? observed.length + " ocorrência(s)" : "Nenhuma ocorrência registrada"),
        facts([["Política",enabled],["Origem do template",originNames[origin] || "Não preservada neste Record"]]) +
        "<h5>" + (effective ? "Template efetivo registrado" : "Template configurado no Player") + "</h5>" +
        (template===null ? '<p>Sem template configurado. Um prompt fornecido pelo Game pode ter precedência.</p>' : template===undefined ? '<p>Não preservado neste Record.</p>' : pre(template)) +
        '<p class="debug-extra-note">O template compõe uma mensagem. Instructions, histórico e argumentos completos ficam na chamada.</p>' +
        observed.map(e=>'<button data-event-index="'+data.record.events.indexOf(e)+'">Abrir ocorrência · evento '+data.record.events.indexOf(e)+'</button>').join(" "));
    }).join("");
  }
  const categoryNames={input_tokens:"Entrada total",input_uncached_tokens:"Entrada comum",cache_read_tokens:"Leitura de cache",cache_write_tokens:"Escrita de cache",cache_write_5m_tokens:"Escrita de cache · 5 min",cache_write_1h_tokens:"Escrita de cache · 1 h",cache_write_30m_tokens:"Escrita de cache · 30 min",cache_write_12h_tokens:"Escrita de cache · 12 h",output_tokens:"Saída total",reasoning_tokens:"Reasoning/thinking · incluído na saída",output_non_reasoning_tokens:"Demais tokens de saída",total_tokens:"Total de tokens",tool_input_tokens:"Entrada de ferramentas · incluída na entrada"};
  function accounting(u) {
    const b=u.usage_breakdown, c=u.cost_breakdown;
    const names=categoryNames;
    let html=b ? facts(Object.entries(b).map(([k,v])=>[names[k]||k,v===null ? "Não informado" : v])) : '<p>Detalhamento por categoria não preservado neste Record.</p>';
    if (!b && u.reasoning_usage) html+=facts([["Reasoning/thinking reportado · incluído na saída",u.reasoning_usage.tokens]]);
    if(c) html+='<div class="debug-table-wrap"><table><thead><tr><th>Categoria</th><th>Tokens</th><th>US$ / milhão</th><th>Custo estimado</th></tr></thead><tbody>'+c.lines.map(l=>'<tr><td>'+esc(names[l.category]||l.category)+'</td><td>'+esc(l.tokens===null ? "Não informado" : number(l.tokens))+'</td><td>'+esc(l.rate_per_million===null ? "Não registrada" : number(l.rate_per_million,6))+'</td><td>'+esc(cost(l.cost))+'</td></tr>').join('')+'</tbody></table></div>'+facts([["Total",cost(c.total)],["Subtotal conhecido",cost(c.known_subtotal)],["Cobertura",c.complete ? "Completa para as categorias registradas" : "Incompleta"],["Tabela de preços",c.catalog_date],["Modelo da tarifa",c.tariff_model]])+(c.unknown_reasons?.length?pre(c.unknown_reasons):'');
    else html+='<p class="debug-extra-note">Custo histórico: '+esc(u.cost_basis?.kind==='base_rate_estimate' ? "estimativa por tarifas básicas; cache e modificadores não foram calculados" : "decomposição de custo não preservada")+'.</p>';
    return html;
  }
  function configuration(data) {
    const r = data.record,
      m = r.metadata,
      run = study.manifest,
      summary = study.summary,
      proof = source(data),
      first = data.frames[0]?.stateBefore;
    const aggregate =
      proof && summary
        ? stats([
            ["Partidas do experimento", summary.matches],
            ["Vitórias de A · Direto", summary.players.A.wins],
            ["Vitórias de B · Com justificativa", summary.players.B.wins],
            ["Empates", summary.players.A.draws],
            ["Chamadas no conjunto", summary.total_calls],
            [
              "Custo do conjunto · estimativa",
              cost(summary.estimated_total_cost_usd),
              Number.isFinite(summary.estimated_total_cost_usd),
            ],
          ])
        : '<p class="debug-extra-note">Record independente: a configuração abaixo se refere a esta partida.</p>';
    const players = Object.entries(m.player_configs || {})
      .map(
        ([id, c]) =>
          '<section class="debug-extra-player"><h4>' +
          esc(role(id)) +
          "</h4>" +
          facts([
            ["Modelo solicitado", c.model, undefined, true],
            ["Provider", c.provider, undefined, true],
            ["Controller", c.controller?.type],
            ["Renderer", c.renderer?.name],
            ["Temperatura solicitada", Object.hasOwn(c, "temperature") ? c.temperature : c.config?.temperature, undefined, true],
            [
              "Limite de saída solicitado",
              Object.hasOwn(c, "max_tokens") ? c.max_tokens : c.config?.max_tokens,
              undefined,
              true,
            ],
            ["Política de contexto", c.context_policy?.id],
            ["Novas tentativas permitidas", c.retry_policy?.max_retries],
          ].filter(([, value, , requiresProvider]) => !requiresProvider || value !== undefined || playerProviderBacked(r, id))) +
          phaseCards(data, id, c) +
          details(
            "config-" + id,
            "Configuração completa, templates e políticas",
            pre(c),
          ) +
          "</section>",
      )
      .join("");
    return (
      '<summary>Configurações originais e metadados</summary><div class="debug-extra-config-body">' +
      aggregate +
      (proof && summary
        ? '<p class="debug-extra-note">Resultados do conjunto preservado. A jogada selecionada abaixo é um ponto de seu histórico.</p>'
        : '<p class="debug-extra-note">Configuração desta partida preservada.</p>') +
      facts([
        ["Partida", r.match_id],
        ["Seed", r.seed],
        ["Quem começou", m.match?.first_player?.name],
        ["Jogadas registradas", data.frames.length],
        ["Chamadas na partida", r.api_usage_summary?.total_calls],
        ["Duração da partida", DebugFormat.duration(r.duration_seconds)],
        ["Custo da partida · estimativa", cost(m.match?.cost)],
        ["Início registrado", DebugFormat.date(r.started_at)],
        ["Fim registrado", DebugFormat.date(r.ended_at)],
      ]) +
      '<div class="debug-extra-players">' +
      players +
      "</div>" +
      (proof && run
        ? details(
            "study-manifest",
            "Desenho experimental preservado",
            facts([
              ["Condições", "A: decisão direta · B: justificativa e ação"],
              [
                "Organização",
                run.matches + " partidas em " + run.matches / 2 + " pares",
              ],
              ["Posições", run.pairing_policy],
              ["Histórico", run.context_policy],
              ["Objetivo primário", run.primary_outcome],
            ]) + pre(run),
          )
        : "") +
      "</div>"
    );
  }
  function callDetails(event, key) {
    const d = event.data,
      i = d.interaction || d,
      call = i.provider_call,
      view = i.prompt_blocks?.find((b) => b.key === "game_view");
    const observation = view
      ? details(
          key + "-observation",
          "Observação textual apresentada pelo Game",
          pre(view.content) +
            '<p class="debug-extra-note">Bloco textual game_view preservado. Esta é a informação apresentada ao Player; o estado global pode conter informação privada adicional. Não reconstruímos a observação a partir do estado.</p>',
        )
      : '<p class="debug-extra-note">Observação textual game_view não incluída neste evento.</p>';
    if (!call)
      return (
        observation +
        '<p class="debug-extra-note">Não há chamada vinculada a este evento.</p>'
      );
    const u = i.usage_info || {},
      request = call.sdk_request || {},
      args = request.arguments || {},
      response = call.sdk_response || {},
      selection = call.context_selection || {};
    const scalarArgs = Object.fromEntries(
      Object.entries(args).filter(
        ([k, v]) =>
          !["input", "messages", "instructions", "system"].includes(k) &&
          (v === null || typeof v !== "object"),
      ),
    );
    const parts =
      stats([
        ["Modelo solicitado ao SDK", args.model],
        ["Modelo retornado", response.provider_model],
        ["Temperatura enviada", request.sdk === "ollama" ? args.options?.temperature : args.temperature],
        ["Limite de saída enviado", request.sdk === "ollama" ? args.options?.num_predict : args.max_output_tokens ?? args.max_tokens],
        ["Tokens de entrada", u.prompt_tokens],
        ["Tokens de saída", u.completion_tokens],
        [
          "Latência desta chamada",
          number(u.latency_ms, 1) + " ms",
          Number.isFinite(u.latency_ms),
        ],
        [
          "Custo desta chamada · estimativa",
          cost(u.cost),
          Number.isFinite(u.cost),
          Number.isFinite(u.cost) ? "" : "unknown",
        ],
      ]) +
      facts([
        ["Retorno completo", response.response_complete, response.response_complete === false ? "warning" : validationStatus(response.response_complete)],
        ["Finalização do provider", response.stop_reason],
        ["Tentativas registradas", call.attempts?.length],
        ["Política de histórico", selection.policy?.id],
        [
          "Mensagens anteriores disponíveis",
          selection.available_history_messages,
        ],
        ["Mensagens anteriores incluídas", selection.selected_history_messages],
        ["Parâmetros enviados", scalarArgs],
      ]);
    return (
      observation +
      parts +
      details(
        key + "-messages",
        "Contexto preparado: Instructions e mensagens desta chamada",
        composedContext(call),
      ) +
      details(
        key + "-request",
        "Argumentos exatos entregues ao SDK",
        pre(request),
      ) +
      details(
        key + "-response",
        "Resposta do SDK · campos preservados",
        pre(response),
      ) +
      details(
        key + "-history",
        "Histórico incluído e omitido",
        pre(selection),
      ) +
      details(
        key + "-attempts",
        "Tentativas e requisição de cada tentativa",
        pre(call.attempts),
      ) +
      details(
        key + "-cost",
        "Uso e base da estimativa de custo",
        accounting(u) + pre(u) +
          '<p class="debug-extra-note">Tokens e custo correspondem à resposta com uso registrado. Tentativas sem retorno podem deixar o custo da operação desconhecido. total_cost e total_tokens são cumulativos do Player.</p>',
      )
    );
  }
  class EnrichedDebugRenderer extends CombatDebugRenderer {
    destroy() {
      DebugEditorial.detach(this);
      super.destroy();
    }
    init(container, data) {
      super.init(container, data);
      if (!data.record) return;
      roles = data.embeddedFile ? study.labels || {} : {};
      this._extra = {};
      this._frame = null;
      const root = this._elements.root;
      const config = document.createElement("details");
      config.className = "debug-section debug-extra debug-extra-config";
      config.innerHTML = configuration(data);
      root.querySelector(".debug-header").after(config);
      const identity = document.createElement("div");
      identity.className = "debug-extra-identity";
      root.querySelector(".debug-frame-info").appendChild(identity);
      this._extra.identity = identity;
      const interpretation = document.createElement("section");
      interpretation.className = "debug-section debug-extra";
      interpretation.id = "debug-interpretation";
      root.querySelector(".debug-state-comparison").after(interpretation);
      this._extra.interpretation = interpretation;
      const call = document.createElement("section");
      call.className = "debug-section debug-extra";
      call.id = "debug-call-evidence";
      this._elements.promptContainer.after(call);
      this._extra.call = call;
      const sourceNode = document.createElement("section");
      sourceNode.className = "debug-section debug-extra";
      sourceNode.id = "debug-source-evidence";
      call.after(sourceNode);
      this._extra.source = sourceNode;
      this._enrichLifecycle();
      DebugInspection.attach(this, data);
      DebugEditorial.attach(this, data);
      root.addEventListener("click", (event) => {
        if (
          event.target.closest("summary,button") &&
          !event.target.closest("[data-local-play]") &&
          typeof timeline !== "undefined"
        )
          timeline?.pause();
        const button = event.target.closest("[data-evidence-action]");
        if (!button || !this._frame) return;
        if (button.dataset.evidenceAction === "copy")
          copyReference(data, this._frame, this._extra.source);
        if (button.dataset.evidenceAction === "download") download(data);
      });
    }
    _enrichLifecycle() {
      const r = this._matchData.record;
      for (const [phase, entries, list, label] of [
        ["handshake", this._matchData.lifecycle?.handshakes, this._elements.handshakeList, "preparação"],
        ["conclusion", this._matchData.lifecycle?.conclusions, this._elements.conclusionList, "conclusão"],
      ]) {
        const items = list.querySelectorAll(".debug-lifecycle-item");
        (entries || []).forEach((entry, index) => {
          const found = r.events[entry.sourceEventIndex];
          const body = items[index]?.querySelector(".debug-lifecycle-body");
          if (!found || found.data?.player !== entry.player || !body) return;
          const key = phase + "-" + entry.sourceEventIndex;
          const evidence = document.createElement("div");
          evidence.className = "debug-extra debug-extra-" + phase;
          evidence.dataset.sourceEventIndex = entry.sourceEventIndex;
          evidence.innerHTML =
            "<h4>Evidência de " + label + " · " +
            esc(role(entry.player)) +
            "</h4>" +
            callDetails(found, key);
          const context = evidence.querySelector(
            '[data-key="' +
              CSS.escape(key + "-messages") +
              '"]',
          );
          if (context) body.appendChild(context);
          body.appendChild(evidence);
        });
      }
    }
    renderFrame(frame) {
      super.renderFrame(frame);
      this._elements.victoryContainer.style.display = "none";
      if (!this._extra) return;
      this._frame = frame;
      const r = this._matchData.record,
        event = r.events[frame.sourceEventIndex],
        d = event.data,
        i = d.interaction || {},
        call = i.provider_call,
        action = d.action || {},
        a = action.metadata || {},
        u = i.usage_info || {},
        proof = source(this._matchData);
      this._extra.identity.innerHTML = facts([
        ["Condição", role(frame.player)],
        ["Modelo retornado", call?.sdk_response?.provider_model],
        ["Evento de origem", "events[" + frame.sourceEventIndex + "]"],
        [
          "Momento",
          "Antes e depois do evento " +
            frame.sourceEventIndex +
            (present(frame.turnNumber) ? " · turno " + text(frame.turnNumber) : "") +
            " · histórico selecionado",
        ],
      ]);
      const diff = changes(frame);
      fill(
        this._extra.interpretation,
        "<h3>Ação interpretada e aplicação registrada</h3>" +
          facts([
            ["Ação extraída", action.value],
            ["Seguiu o formato solicitado", a.contract_satisfied, validationStatus(a.contract_satisfied)],
            ["Ação reconhecida pelo Controller", a.validated, validationStatus(a.validated)],
            ["Como a ação foi identificada", a.resolution_method === "explicit_action_field" ? "Campo ACTION: da resposta" : a.resolution_method === "unresolved" ? "Ação não identificada" : a.resolution_method],
          ]) +
          '<div class="debug-extra-deltas">' +
          diff
            .map(
              (change) =>
                "<div><code>" +
                esc(change.field) +
                "</code><span>" +
                esc(change.beforeAbsent ? "Ausente" : text(change.before)) +
                "</span><b>→</b><span>" +
                esc(change.afterAbsent ? "Ausente" : text(change.after)) +
                "</span></div>",
            )
            .join("") +
          "</div>" +
          details(
            "action-raw",
            "Interpretação completa do Controller",
            pre(action) +
              '<p class="debug-extra-note">allowed_actions é o vocabulário aceito pelo Controller. As ações legais daquela situação estão na observação do Game.</p>',
          ),
      );
      fill(
        this._extra.call,
        "<h3>Informação do Player e contexto da chamada</h3>" +
          callDetails(event, "turn"),
      );
      fill(
        this._extra.source,
        "<h3>Fonte desta jogada</h3>" +
          facts([
            ["Record", r.match_id],
            ["Evento", "events[" + frame.sourceEventIndex + "]"],
            ["Call ID", call?.call_id],
            ["Response ID", call?.sdk_response?.response_id],
            ["SHA-256 do Record original", proof?.sha256],
            ["Origem", proof?.path ?? "JSON carregado pelo usuário"],
          ]) +
          details(
            "request-hashes",
            "Hashes da requisição e do contexto composto",
            pre({
              arguments_sha256: call?.sdk_request?.arguments_sha256,
              ordered_messages_sha256:
                call?.composed_input?.ordered_messages_sha256,
              composed_input_sha256:
                call?.composed_input?.composed_input_sha256,
            }),
          ) +
          details("event-raw", "Evento original completo", pre(event)) +
          '<div class="debug-evidence-actions"><button data-evidence-action="copy">Copiar evidência</button><button data-evidence-action="download">' +
          (proof ? "Baixar Record original" : "Exportar JSON carregado") +
          '</button></div><p class="debug-copy-status" role="status" aria-live="polite"></p><div class="debug-manual-copy" hidden><textarea readonly aria-label="Evidência para copiar"></textarea></div>',
      );
      if (!present(frame.prompt?.duration))
        this._elements.duration.textContent = "Não registrada";
      syncURL(this._matchData, frame);
      DebugInspection.onFrame(this, this._matchData, frame);
      DebugEditorial.onFrame(this, this._matchData, frame);
    }
    renderVictory(winner, finalState, outcome) {
      super.renderVictory(winner, finalState, outcome);
      if (!this._matchData.record) return;
      this._elements.winner.textContent =
        RecordLoader.teamOutcomeLabel(this._matchData.record.metadata?.match?.team_outcomes, finalState?.teams, winner) ||
        (winner === null ? "null · sem vencedor registrado" : text(winner));
      this._elements.victoryTitle.textContent = "Fim do Record preservado";
      const r = this._matchData.record;
      let extra =
        this._elements.victoryContainer.querySelector(".debug-extra-final");
      if (!extra) {
        extra = document.createElement("div");
        extra.className = "debug-extra debug-extra-final";
        this._elements.victoryContainer.appendChild(extra);
      }
      extra.innerHTML = facts([
        ["Jogadas na partida", this._matchData.frames.length],
        ["Chamadas na partida", r.api_usage_summary?.total_calls],
        ["Duração registrada", DebugFormat.duration(r.duration_seconds)],
        ["Custo da partida · estimativa", cost(r.metadata.match?.cost)],
        ["Encerramento registrado", DebugFormat.date(r.ended_at)],
      ]);
    }
  }
  Object.values(DEBUG_SURFACES).forEach((bundle) =>
    RendererRegistry.register(
      bundle.surface.match.game,
      "debug",
      EnrichedDebugRenderer,
    ),
  );
  const requestedSelection = new URL(location.href).searchParams;
  let firstLoad = true;
  function restoreSelection(data) {
    const selection = firstLoad ? requestedSelection : new URLSearchParams();
    firstLoad = false;
    const event = Number(selection.get("event"));
    if (
      selection.has("event") &&
      Number.isInteger(event) &&
      data.record.events[event]
    ) {
      DebugInspection.selectEvent(renderer, data, event, false);
      return;
    }
    if (!data.frames.length) {
      const url = new URL(location.href);
      url.searchParams.delete("turn");
      url.searchParams.delete("event");
      if (data.embeddedFile) url.searchParams.set("match", data.embeddedFile);
      history.replaceState({}, "", url);
      return;
    }
    // Old turn-only links resolve a recorded turn, never an array position.
    const matches = selection.has("turn")
      ? data.frames.filter(
          (f) => f.turnNumber === Number(selection.get("turn")),
        )
      : [];
    timeline.seek(matches[0]?.index ?? 0);
    if (matches.length > 1) {
      const notice = document.createElement("p");
      notice.className = "debug-extra-note";
      notice.textContent =
        "Este link antigo identifica um turno com " +
        matches.length +
        " decisões. Mostrando a primeira; selecione a decisão no índice. Os novos links identificam o evento exato.";
      renderer._elements.root.querySelector(".editorial-hero, .debug-header").append(notice);
    }
  }
  return { study, changes, reference, restoreSelection, accounting, callDetails, categoryNames, copyReference, download, playerModel, playerProviderBacked };
})();
