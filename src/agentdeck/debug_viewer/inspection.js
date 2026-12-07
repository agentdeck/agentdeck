/* Information presentation only. Records and Core projections remain unchanged. */
const DebugInspection = (() => {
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
  const show = (value) =>
    value === undefined
      ? "Não registrado"
      : value === null
        ? "null"
        : typeof value === "object"
          ? JSON.stringify(value, null, 2)
          : String(value);
  const pre = (value) => "<pre><span>" + esc(show(value)) + "</span></pre>";
  const detail = (title, body) =>
    '<details class="debug-extra-detail"><summary>' +
    esc(title) +
    "</summary>" +
    body +
    "</details>";
  const fact = (rows, format = (value) => readable(value)) =>
    '<dl class="debug-extra-facts">' +
    rows
      .map(
        ([key, value]) =>
          "<div><dt>" +
          esc(key) +
          "</dt><dd>" +
          format(value, key) +
          "</dd></div>",
      )
      .join("") +
    "</dl>";
  function readable(value, { nullLabel = "Sem valor (null)", emptyObject = "Nenhum campo registrado" } = {}) {
    const empty = (label) => '<span class="debug-readable-empty">' + esc(label) + "</span>";
    if (value === undefined) return '<span data-debug-status="unknown">Não registrado</span>';
    if (value === null) return empty(nullLabel);
    if (value === "") return empty("Texto vazio");
    if (typeof value === "boolean") return value ? "Sim" : "Não";
    if (Array.isArray(value)) {
      if (!value.length) return empty("Lista vazia");
      const structured = value.some((item) => item !== null && typeof item === "object");
      return (
        '<ul class="debug-readable-list' + (structured ? " debug-readable-list-structured" : "") + '">' +
        value.map((item) => "<li>" + readable(item) + "</li>").join("") +
        "</ul>"
      );
    }
    if (typeof value === "object") {
      const entries = Object.entries(value);
      if (!entries.length) return empty(emptyObject);
      return (
        '<dl class="debug-readable-object">' +
        entries.map(([key, item]) =>
          "<div><dt><code>" + esc(key) + "</code></dt><dd>" + readable(item) + "</dd></div>",
        ).join("") +
        "</dl>"
      );
    }
    return '<span class="debug-readable-text">' + esc(value) + "</span>";
  }
  const own = (value, key) =>
    Object.prototype.hasOwnProperty.call(value || {}, key);
  const ms = (value) =>
    Number.isFinite(value)
      ? value.toLocaleString("pt-BR", { maximumFractionDigits: 1 }) + " ms"
      : "Não registrado";
  const cost = (value) => DebugFormat.cost(value);
  const interaction = (event) => event.data?.interaction || event.data || {};
  const call = (event) => interaction(event).provider_call;
  const note = (text) => '<p class="debug-extra-note">' + esc(text) + "</p>";
  const table = (headers, rows) =>
    '<div class="debug-table-wrap"><table><thead><tr>' +
    headers.map((h) => '<th scope="col">' + esc(h) + "</th>").join("") +
    "</tr></thead><tbody>" +
    rows.join("") +
    "</tbody></table></div>";
  function section(id, title, html) {
    const node = document.createElement("section");
    node.id = id;
    node.className = "debug-section debug-extra";
    node.innerHTML = "<h3>" + esc(title) + "</h3>" + html;
    return node;
  }
  function game(data) {
    const r = data.record,
      config = r.metadata?.game_config || {},
      version = r.metadata?.game_version || {};
    const blocks = new Map();
    r.events.forEach((e, index) =>
      (interaction(e).prompt_blocks || [])
        .filter((b) => b.key === "game_instructions")
        .forEach((b) => {
          const entry = blocks.get(b.content) || {
            content: b.content,
            sources: [],
          };
          entry.sources.push("events[" + index + "]");
          blocks.set(b.content, entry);
        }),
    );
    const mechanics = [...new Set(data.surface.frames.map((f) => f.mechanic))];
    return (
      "<h4>Regras e instruções comunicadas aos Players</h4>" +
      ([...blocks.values()]
        .map(
          (b) =>
            pre(b.content) +
            note("Instruções preservadas no Record") + detail("Origem das instruções", pre({campo:"prompt_blocks.game_instructions",eventos:b.sources})),
        )
        .join("") ||
        note("Instruções do Game não incluídas nos eventos deste Record.")) +
      detail(
        "Vocabulário de ações do Game",
        readable(config.allowed_actions) +
          note(
            "Esta lista mostra os comandos do Game. As regras e o estado da partida determinam quando cada comando pode ser usado.",
          ),
      ) +
      fact(
        [
          ["Game", r.game],
          ["Mecânica registrada", mechanics.length ? mechanics : undefined],
          ["Implementação declarada", config.name],
          ["Players", r.players],
          ["Versão declarada", version.declared_version],
          ["Configuração registrada", config.config],
        ],
        (value, key) => {
          if (key === "Players") return esc(value.join(", "));
          if (key === "Versão declarada") return readable(value, { nullLabel: "Não declarada" });
          if (key === "Configuração registrada")
            return readable(value, { emptyObject: "Nenhum parâmetro registrado" });
          if (key === "Implementação declarada")
            return readable(value) + (own(config, "module")
              ? '<small class="debug-readable-source">Módulo: ' + readable(config.module) + "</small>"
              : "");
          if (key === "Mecânica registrada" && Array.isArray(value))
            return readable(value.map((name) => name === "turn_based" ? "Por turnos" : name));
          return readable(value);
        },
      ) +
      detail(
        "Dados originais · Game, versão e estado inicial (JSON)",
        "<h4>Game · configuração e ações</h4>" +
          '<div data-game-source="config">' + pre(r.metadata?.game_config) + "</div>" +
          "<h4>Mecânicas nos frames preservados</h4>" + pre(mechanics) +
          "<h4>Identidade e versão</h4>" +
          '<div data-game-source="version">' + pre(r.metadata?.game_version) + "</div>" +
          "<h4>Estado inicial preservado</h4>" +
          pre(data.surface.frames[0]?.state_before) +
          note(
            "Estado anterior à primeira jogada registrada. Hashes identificam apenas o escopo declarado; instruções não comprovam a implementação das regras.",
          ),
      )
    );
  }
  function participants(data) {
    const r = data.record,
      configs = r.metadata?.player_configs || {},
      ids = Object.keys(configs);
    const rows = [
      ["Player", (c) => c.type],
      ["Provider", (c) => c.provider, true],
      ["Modelo solicitado", (c) => c.model, true],
      ["Controller", (c) => c.controller?.type],
      ["Renderer", (c) => c.renderer?.name],
      ["Temperatura", (c) => Object.hasOwn(c, "temperature") ? c.temperature : c.config?.temperature, true],
      ["Limite de saída", (c) => Object.hasOwn(c, "max_tokens") ? c.max_tokens : c.config?.max_tokens, true],
      ["Política de contexto", (c) => c.context_policy],
      ["Retries permitidos", (c) => c.retry_policy?.max_retries],
      ["Intervalo de retry (s)", (c) => c.retry_policy?.retry_delay],
      ["Timeout", (c) => c.timeout ?? c.config?.timeout],
      [
        "Esforço de raciocínio",
        (c) => c.reasoning_effort ?? c.config?.reasoning_effort,
        true,
      ],
      ["Template da mensagem do turno", (c) => c.templates?.turn],
      ["Template da mensagem de Conclusion", (c) => c.templates?.conclusion],
    ];
    let hasUnrecordedProviderCells = false;
    const html = rows.flatMap(([name, get, requiresProvider]) => {
      const values = ids.map((id) => get(configs[id])),
        applicable = ids.map((id, index) => !requiresProvider || values[index] !== undefined || DebugEvidence.playerProviderBacked(r, id)),
        different = new Set(values.map((value, index) => applicable[index] ? JSON.stringify(value) : "no-provider-evidence")).size > 1;
      if (!applicable.some(Boolean)) return [];
      if (applicable.some((value) => !value)) hasUnrecordedProviderCells = true;
      return (
        "<tr" +
        (different ? ' class="config-difference"' : "") +
        '><th scope="row">' +
        esc(name) +
        (different ? ' <span class="debug-tag">difere</span>' : "") +
        "</th>" +
        values.map((v, index) => "<td>" + (!applicable[index]
          ? '<span title="Sem configuração ou evidência de provedor registrada para este Player.">—</span>'
          : v===null && name.startsWith("Template") ? "Sem template configurado" : readable(v)) + "</td>").join("") +
        "</tr>"
      );
    });
    const config = r.metadata?.match || {};
    const execution = r.metadata?.execution_config || {};
    return (
      note(
        "Destaque = valores registrados diferentes. Campos ausentes não são preenchidos com defaults. Parâmetros enviados e modelo retornado ficam na chamada selecionada." +
        (hasUnrecordedProviderCells ? " —: sem configuração ou evidência de provedor registrada para este Player." : ""),
      ) +
      table(["Configuração", ...ids], html) +
      detail(
        "Ordem, alternância e configuração de execução",
        fact([
          ["Quem começou", config.first_player?.name],
          ["Ordem dos Players nesta partida", r.players?.join(", ")],
          ["Política de alternância", config.fairness_policy],
          ["Limite de turnos configurado", execution.max_turns ?? "Não preservado neste Record"],
          ["Concorrência configurada", execution.concurrency ?? "Não preservado neste Record"],
          ["Política de conclusão configurada", execution.conclusion ?? "Não preservada neste Record"],
        ]) +
          detail("Índices e configuração originais", pre({first_player:config.first_player,player_order:config.player_order,execution_config:r.metadata?.execution_config})),
      )
    );
  }
  function transition(event) {
    const d = event.data || {};
    if (event.type === "phase_resolved") return "Resolução conjunta registrada";
    if (event.type !== "gameplay") return "—";
    if (d.step_kind === "decision") return "Coleta; resolução separada";
    if (!own(d, "state_before") || !own(d, "state_after"))
      return "Transição não incluída";
    return "Transição registrada";
  }
  function indexHTML(data, technical = false) {
    const frames = new Map(
      data.frames.map((frame) => [frame.sourceEventIndex, frame]),
    );
    const rows = data.record.events.map((e, i) => {
      if (!technical && !["gameplay","phase_resolved","player_handshake_start","player_handshake_complete","player_handshake_abort","player_action_parse_failed","player_conclusion"].includes(e.type)) return "";
      if (!technical && e.type === "player_handshake_start") {
        const endings=data.record.events.filter(x=>["player_handshake_complete","player_handshake_abort"].includes(x.type) && x.data?.player===e.data?.player);
        const starts=data.record.events.filter(x=>x.type===e.type && x.data?.player===e.data?.player);
        if (starts.length===1 && endings.length===1 && endings[0].data?.prompt_text===e.data?.prompt_text) return "";
      }
      const d = e.data || {},
        c = call(e),
        u = interaction(e).usage_info || {},
        isTurn = e.type === "gameplay";
      const duration =
        isTurn && Number.isFinite(d.turn_context?.duration)
          ? ms(d.turn_context.duration * 1000)
          : ms(u.latency_ms);
      const label = isTurn
        ? "Decisão " + (frames.get(i)?.index + 1) + (d.turn_context?.turn_number != null ? " · turno " + show(d.turn_context.turn_number) : "")
        : ({phase_resolved:"Resolução conjunta · fase " + (d.phase_index + 1),player_handshake_start:"Handshake · início",player_handshake_complete:"Handshake · concluído",player_handshake_abort:"Handshake · interrompido",player_conclusion:"Conclusion",player_action_parse_failed:"Resposta não interpretada"}[e.type] || e.type);
      const action = isTurn
        ? show(d.action?.value)
        : e.type === "log"
          ? show(d.message)
          : show(d.normalized_response ?? d.response_text ?? "—");
      const occurrences = c
        ? "1 chamada · " +
          (Array.isArray(c.attempts) ? c.attempts.length : "?") +
          " tentativa(s)"
        : "Sem chamada vinculada";
      const status = ["player_handshake_abort", "player_action_parse_failed"].includes(e.type)
        ? "error"
        : e.type === "player_handshake_complete"
          ? d.accepted === true ? "success" : d.accepted === false ? "error" : ""
          : "";
      return (
        '<tr data-event-row="' +
        i +
        '"><td><button data-debug-status="' + status + '" data-event-index="' +
        i +
        '">' +
        esc(label) +
        "</button><small>events[" +
        i +
        "]</small></td><td>" +
        esc(d.player || "—") +
        "</td><td>" +
        esc(action) +
        "</td><td>" +
        esc(transition(e)) +
        (isTurn && d.step_kind !== "decision"
          ? "<small>" +
            esc(
              Object.keys(frames.get(i).surfaceFrame.state_delta).join(", ") ||
                "Sem diferença registrada",
            ) +
            "</small>"
          : "") +
        "</td><td>" +
        esc(occurrences) +
        "</td><td>" +
        esc(duration) +
        "</td></tr>"
      );
    });
    return (
      (technical ? '' : '<div class="debug-index-tools"><label>Buscar no percurso <input id="debug-event-search" placeholder="Player, ação ou etapa"></label><button id="debug-slowest">Decisão mais lenta</button></div>') +
      table(
        [
          technical ? "Evento do Record" : "Etapa / decisão",
          "Ator",
          "Ação / registro",
          "Transição / campos alterados",
          "Chamadas / tentativas",
          "Duração",
        ],
        rows,
      ) +
      note(
        "Ordem original do Record. Duração das jogadas = turn_context.duration; duração da preparação = latência da chamada. Uma transição pode incluir penalidade; ela não comprova que a ação era legal.",
      )
    );
  }
  function totals(events, terminalResponse) {
    const seen = new Set(),
      result = {
        calls: 0,
        attempts: 0,
        cost: 0,
        unknownCost: 0,
        input: 0,
        output: 0,
        tokens: 0,
        unknownTokens: 0,
        unknownTotals: 0,
        unknownAttempts: 0,
        categories: {},
        categoryCosts: {},
      };
    const sources = events.map(interaction);
    if (terminalResponse?.provider_call) sources.push(terminalResponse);
    for (const source of sources) {
      const c = source.provider_call;
      if (!c) continue;
      const identity = c.call_id || source;
      if (seen.has(identity)) continue;
      seen.add(identity);
      const u = source.usage_info || {};
      result.calls++;
      if (Array.isArray(c.attempts)) result.attempts += c.attempts.length;
      else result.unknownAttempts++;
      const uncertain = Array.isArray(c.attempts) && c.attempts.some(a=>a.outcome==="failed" && a.sdk_request!=null);
      if (uncertain && Number.isFinite(u.cost)) result.unknownCost++;
      if (Number.isFinite(u.cost)) result.cost += u.cost;
      else {
        result.unknownCost++;
        result.cost += u.cost_breakdown?.known_subtotal || 0;
      }
      const categories = u.usage_breakdown || (u.reasoning_usage ? {reasoning_tokens:u.reasoning_usage.tokens} : {});
      for (const [target, entries] of [[result.categories, Object.entries(categories)], [result.categoryCosts, (u.cost_breakdown?.lines || []).map(l=>[l.category,l.cost])]]) {
        for (const [key, value] of entries) {
          const item = target[key] ||= {sum:0, count:0};
          if (Number.isFinite(value)) { item.sum += value; item.count++; }
        }
      }
      const hasComponents = Number.isFinite(u.prompt_tokens) && Number.isFinite(u.completion_tokens);
      if (!hasComponents) result.unknownTokens++;
      if (Number.isFinite(u.prompt_tokens)) result.input += u.prompt_tokens;
      if (Number.isFinite(u.completion_tokens)) result.output += u.completion_tokens;
      if (Number.isFinite(u.tokens)) result.tokens += u.tokens;
      else if (hasComponents)
        result.tokens += u.prompt_tokens + u.completion_tokens;
      else {
        result.tokens += Number.isFinite(u.prompt_tokens) ? u.prompt_tokens : 0;
        result.tokens += Number.isFinite(u.completion_tokens) ? u.completion_tokens : 0;
        result.unknownTotals++;
      }
    }
    return result;
  }
  function categorySummary(t, costs=false) {
    const entries = Object.entries(costs ? t.categoryCosts : t.categories);
    if (!entries.length) return note("Detalhamento por categoria não preservado.");
    return fact(entries.map(([key,item])=>[DebugEvidence.categoryNames[key] || key,
      (item.count===t.calls ? "" : "Subtotal ") + (costs ? cost(item.sum) : item.sum.toLocaleString("pt-BR")) +
      " · cobertura " + item.count + "/" + t.calls + " chamadas"])) +
      (costs ? "" : note("Entrada e saída são totais inclusivos. Cache faz parte da entrada; reasoning faz parte da saída. Não some novamente essas categorias."));
  }
  function outcomeHTML(data) {
    const r = data.record,
      m = r.metadata?.match || {},
      final = r.final_state || {},
      failed = m.failed_provider_response,
      phase = failed?.provider_call?.phase,
      groups = [
        [
          "Preparação",
          r.events.filter((e) => e.type.startsWith("player_handshake")),
          phase === "handshake" ? failed : null,
        ],
        ["Jogadas", r.events.filter((e) => e.type === "gameplay"), phase === "turn" ? failed : null],
        ["Conclusão", r.events.filter((e) => e.type === "player_conclusion"), phase === "conclusion" ? failed : null],
        ...(r.players || []).map((p) => [
          "Player " + p,
          r.events.filter((e) => e.data?.player === p),
          failed?.provider_call?.player === p ? failed : null,
        ]),
        ["Partida", r.events, failed],
      ];
    const rows = groups.map(([name, events, terminal]) => {
      const t = totals(events, terminal);
      return (
        '<tr><th scope="row">' +
        esc(name) +
        "</th><td>" +
        t.calls +
        "</td><td>" +
        esc(
          t.unknownAttempts
            ? "Subtotal " +
                t.attempts +
                " · " +
                t.unknownAttempts +
                " chamada(s) sem tentativas preservadas"
            : t.attempts,
        ) +
        "</td><td>" +
        esc(
          t.calls
            ? t.unknownTokens
              ? "Subtotal " +
                t.input +
                " / " +
                t.output +
                " · " +
                t.unknownTokens +
                " chamada(s) com uso incompleto"
              : t.input + " / " + t.output
            : "Não aplicável",
        ) +
        detail("Categorias de tokens",categorySummary(t)) + "</td><td>" +
        esc(
          !t.calls
            ? "Não aplicável"
            : t.unknownCost
              ? "Total desconhecido · subtotal conhecido " +
                cost(t.cost) +
                " · " +
                t.unknownCost +
                " chamada(s) sem custo"
              : cost(t.cost),
        ) +
        detail("Custos por categoria",categorySummary(t,true)) + "</td></tr>"
      );
    });
    return (
      fact([
        ["Vencedor registrado", r.winner],
        ...(own(m, "team_outcomes")
          ? [["Resultados declarados por equipe", m.team_outcomes]]
          : []),
        ...(own(m, "outcome")
          ? [["Encerramento · classificação registrada", m.outcome]]
          : []),
        ...(own(m, "forfeit_reason")
          ? [["Motivo registrado", m.forfeit_reason]]
          : []),
        ...(own(m, "forfeiting_player")
          ? [["Player associado ao encerramento", m.forfeiting_player]]
          : []),
        ["Encerramento registrado", DebugFormat.date(r.ended_at)],
        ["Encerrada por limite de turnos", m.truncated_by_max_turns],
        ["Duração da partida", DebugFormat.duration(r.duration_seconds)],
      ]) +
      note(
        "Resultado final preservado, independente do turno histórico selecionado. Os campos abaixo pertencem a este Game; seus valores não implicam vitória, empate ou qualidade da decisão.",
      ) +
      '<div id="debug-final-state-summary"><h4>Estado final registrado</h4>' +
      fact(
        Object.entries(final).filter(
          ([key, value]) => !["_turn_count","_first_player_idx"].includes(key) && (value === null || typeof value !== "object"),
        ),
      ) +
      Object.entries(final)
        .filter(([, value]) => value !== null && typeof value === "object")
        .map(([key, value]) => detail(key, readable(value) + detail("JSON original", pre(value))))
        .join("") +
      (Object.keys(final).length ? "" : pre(final)) +
      detail("Controle interno da mecânica", fact(Object.entries(final).filter(([k])=>["_turn_count","_first_player_idx"].includes(k))) + note("Contadores internos não representam necessariamente a quantidade de decisões concluídas.")) +
      "</div>" +
      table(
        [
          "Escopo",
          "Chamadas",
          "Tentativas registradas",
          "Tokens entrada / saída",
          "Custo estimado",
        ],
        rows,
      ) +
      note(
        "Totais calculados das chamadas distintas incluídas: usage_info.cost, prompt_tokens e completion_tokens. Escopos se sobrepõem e não devem ser somados entre linhas. Uma chamada pode conter várias tentativas; uso e custo não são atribuídos a cada tentativa sem evidência.",
      ) +
      detail(
        "Totais originais e estado final",
        pre({ended_at:r.ended_at,duration_seconds:r.duration_seconds,match:r.metadata?.match,api_usage_summary:r.api_usage_summary,final_state:final}),
      )
    );
  }
  function coverage(data) {
    const r = data.record;
    return (
      fact([
        ["Record / schema", r.schema_type + " / " + r.schema_version],
        ["Sessão", r.metadata?.session_id],
        ["Lote", r.batch_id],
        ["Engine registrada", r.metadata?.environment?.agentdeck_version],
        ["Python registrado", r.metadata?.environment?.python_version],
        ["Seed da partida", r.seed],
        [
          "Projeção canônica",
          data.surface.schema_type + " / " + data.surface.schema_version,
        ],
      ]) +
      "<ul><li>Incluídos: Record original, projeção Match Surface, instruções, contexto e respostas preservados.</li><li>Calculados pelo viewer: diferenças de campos, destaque de configurações e subtotais de chamadas.</li><li>Arquivos externos: código do Game, script de execução e diário de custódia não são incorporados por este exportador.</li><li>Observação: o bloco textual game_view está acessível quando preservado. O viewer não reconstrói o objeto original a partir do estado.</li></ul>" +
      note(
        "Custódia durable declarada no Record não significa que os arquivos de custódia foram incluídos no HTML. git_info identifica o repositório do diretório de trabalho, conforme seu scope.",
      ) +
      detail(
        "Ambiente registrado",
        fact([["AgentDeck",r.metadata?.environment?.agentdeck_version],["Python",r.metadata?.environment?.python_version],["Repositório de trabalho na execução",r.metadata?.environment?.git_info?.repository ?? "Informações Git não disponíveis"]]) +
        note("Informações Git descrevem o repositório do diretório de trabalho do processo na execução.") + pre(r.metadata?.environment),
      )
    );
  }
  function attach(renderer, data) {
    const root = renderer._elements.root;
    const gameNode = section(
      "debug-game",
      "Game · regras e implementação",
      game(data),
    );
    root.querySelector(".debug-header").after(gameNode);
    const studyDesign = root.querySelector('[data-key="study-manifest"]');
    if (studyDesign) gameNode.before(studyDesign);
    const configs = document.createElement("details");
    configs.className = "debug-section debug-extra";
    configs.id = "debug-participants";
    configs.innerHTML =
      "<summary>Comparar configuração dos Players</summary>" +
      participants(data);
    gameNode.after(configs);
    const index = section(
      "debug-event-index",
      "Percurso da partida",
      indexHTML(data),
    );
    root.querySelector("#debug-handshake-container").after(index);
    const eventNode = section("debug-selected-event", "Evento selecionado", "");
    eventNode.hidden = true;
    index.after(eventNode);
    root.append(
      section(
        "debug-result",
        "Resultado e consumo da partida",
        outcomeHTML(data),
      ),
      section("debug-coverage", "Fontes e cobertura", coverage(data)),
    );
    root.querySelector("#debug-coverage").insertAdjacentHTML("beforeend", detail("Todos os eventos do Record", indexHTML(data, true)));
    const toolbar = document.createElement("nav");
    toolbar.className = "debug-section-nav";
    toolbar.setAttribute("aria-label", "Seções do Debug");
    toolbar.innerHTML = [
      ["debug-game", "Game"],
      ["debug-participants", "Players"],
      ["debug-event-index", "Percurso"],
      ["debug-result", "Resultado"],
      ["debug-coverage", "Fontes"],
    ]
      .map(
        ([id, name]) =>
          '<a href="#' + id + '" data-section="' + id + '">' + name + "</a>",
      )
      .join("");
    root.querySelector(".debug-header").append(toolbar);
    root.addEventListener("click", (event) => {
      const link = event.target.closest("[data-section]");
      if (link) {
        event.preventDefault();
        const target = root.querySelector("#" + link.dataset.section);
        if (target.tagName === "DETAILS") target.open = true;
        target.scrollIntoView({ block: "start" });
      }
      const selected = event.target.closest("[data-event-index]");
      if (!selected) return;
      timeline.pause();
      selectEvent(renderer, data, Number(selected.dataset.eventIndex), !selected.closest("#controls-container"));
    });
    root
      .querySelector("#debug-event-search")
      .addEventListener("input", (event) => {
        const q = event.target.value.toLocaleLowerCase();
        root
          .querySelectorAll("#debug-event-index [data-event-row]")
          .forEach(
            (row) =>
              (row.hidden = !row.textContent.toLocaleLowerCase().includes(q)),
          );
      });
    root.querySelector("#debug-slowest").addEventListener("click", () => {
      const turns = data.record.events
        .map((e, i) => ({ e, i }))
        .filter(
          (x) =>
            x.e.type === "gameplay" &&
            Number.isFinite(x.e.data.turn_context?.duration),
        );
      if (turns.length) {
        const selected = turns.reduce((a, b) =>
          a.e.data.turn_context.duration >= b.e.data.turn_context.duration
            ? a
            : b,
        );
        timeline.pause();
        root.querySelector("#debug-event-search").value = "";
        root
          .querySelectorAll("#debug-event-index [data-event-row]")
          .forEach((row) => (row.hidden = false));
        selectEvent(renderer, data, selected.i);
      }
    });
    renderer._inspection = { eventNode, index };
    // Keep the original layout, cap raw states and explain the distinct stages.
    root.querySelector("#debug-reasoning-container h3").textContent =
      "Justificativa declarada";
    const chain = document.createElement("p");
    chain.className = "debug-chain";
    chain.textContent =
      "Observação e contexto → resposta → interpretação → estado anterior e posterior";
    root.querySelector(".debug-frame-info").after(chain);
    // Reorder existing panels without splitting the before/after comparison.
    chain.after(
      renderer._extra.call,
      renderer._elements.promptContainer,
      renderer._elements.reasoningContainer,
      renderer._extra.interpretation,
      root.querySelector(".debug-state-comparison"),
      renderer._extra.source,
    );
    renderer._inspection.chain = chain;
    if (!data.frames.length) {
      turnNodes(renderer).forEach((node) => (node.hidden = true));
      const match = data.record.metadata?.match || {};
      root.querySelector(".debug-header").after(
        section(
          "debug-empty-sequence",
          "Nenhuma jogada aplicada",
          fact([
            ["Encerramento registrado", data.record.ended_at],
            ["Classificação registrada", match.outcome],
            ["Motivo registrado", match.forfeit_reason],
            ["Player associado", match.forfeiting_player],
          ]) +
            note(
              "Preparação, falhas e demais eventos preservados continuam disponíveis na sequência. O resultado e o estado final estão abaixo.",
            ),
        ),
      );
    }
  }
  function turnNodes(renderer) {
    const r = renderer._elements.root;
    return [
      r.querySelector(".debug-frame-info"),
      r.querySelector(".debug-state-comparison"),
      r.querySelector(".debug-chain"),
      renderer._extra.interpretation,
      renderer._elements.reasoningContainer,
      renderer._elements.promptContainer,
      renderer._extra.call,
      renderer._extra.source,
    ];
  }
  function selectEvent(renderer, data, index, scroll = true) {
    timeline.pause();
    const frame = data.frames.find((f) => f.sourceEventIndex === index);
    if (frame) {
      // A non-gameplay selection may have hidden the current frame.
      if (timeline.currentFrame === frame.index) timeline.reset();
      timeline.seek(frame.index);
      if (scroll)
        renderer._elements.root
          .querySelector("#editorial-decision, .debug-frame-info")
          .scrollIntoView({ block: "start" });
      return;
    }
    const event = data.record.events[index];
    if (!event) return;
    const resolution = data.resolutions?.find((entry) => entry.sourceEventIndex === index);
    const phaseIndex = event.data?.phase_index ?? event.context?.phase_index;
    const simultaneousPhase = resolution || event.data?.decision_id;
    const resolutionEvidence = resolution
      ? "<h4>Resolução conjunta</h4>" +
        fact([["Participantes", resolution.participants], ["Slots pulados", resolution.skipped_players]]) +
        "<p>Decisões vinculadas: " + resolution.decision_ids.map((id) => {
          const linked = data.frames.find((frame) => frame.surfaceFrame.decision_id === id);
          return linked ? '<button type="button" class="text-link-btn" data-event-index="' + linked.sourceEventIndex + '">Decisão ' + (linked.index + 1) + '</button>' : esc(id);
        }).join(" · ") + "</p>" +
        detail("Delta da resolução conjunta · projeção canônica", pre(resolution.state_delta)) +
        note("Esta única transição aplica o conjunto de decisões da fase; não é atribuída a um Player individual.")
      : "";
    turnNodes(renderer).forEach((n) => (n.hidden = true));
    renderer._elements.victoryContainer.style.display = "none";
    const node = renderer._inspection.eventNode;
    node.hidden = false;
    const position = document.getElementById("controls-turn");
    if (position) position.textContent = "Evento " + index + " · " + event.type;
    node.innerHTML =
      "<h3>" +
      esc(event.type) +
      " · events[" +
      index +
      "]</h3>" +
      fact([
        ...(resolution ? [] : [["Player", event.data?.player]]),
        ["Horário registrado", DebugFormat.date(event.timestamp)],
        [simultaneousPhase ? "Fase" : "Índice da fase (origem)", Number.isInteger(phaseIndex) && simultaneousPhase ? phaseIndex + 1 : phaseIndex],
      ]) +
      resolutionEvidence + detail("Evento original completo",pre(event)) + DebugEvidence.callDetails(event,"event-"+index) +
      note(
        resolution ? "Evento estrutural de resolução; respostas e uso permanecem nas decisões vinculadas." : "Evento original completo. Este evento não é uma jogada; não lhe atribuímos um frame de gameplay.",
      );
    renderer._elements.root
      .querySelectorAll("#debug-event-index [data-event-row]")
      .forEach((n) => {
        const selected = Number(n.dataset.eventRow) === index;
        n.classList.toggle("selected", selected);
        n.querySelector("button").setAttribute(
          "aria-current",
          String(selected),
        );
      });
    const url = new URL(location.href);
    if (data.embeddedFile) url.searchParams.set("match", data.embeddedFile);
    url.searchParams.set("skin", "debug");
    url.searchParams.set("event", String(index));
    url.searchParams.delete("turn");
    history.replaceState({}, "", url);
    DebugEditorial.onEvent(renderer, index);
    if (scroll) node.scrollIntoView({ block: "start" });
  }
  function onFrame(renderer, data, frame) {
    if (!renderer._inspection) return;
    turnNodes(renderer).forEach((n) => (n.hidden = false));
    renderer._inspection.eventNode.hidden = true;
    const d = data.record.events[frame.sourceEventIndex].data,
      t = d.turn_context || {};
    renderer._extra.identity.insertAdjacentHTML(
      "beforeend",
      fact([
        ["Índice da fase (origem)", d.phase_index],
        [
          "Duração do turno",
          ms(Number.isFinite(t.duration) ? t.duration * 1000 : undefined),
        ],
        [
          "Início / fim do turno",
          own(t, "started_at") ? [DebugFormat.date(t.started_at), DebugFormat.date(t.ended_at)] : undefined,
        ],
        [
          "RNG do turno",
          own(t, "rng_seed")
            ? { seed: t.rng_seed, label: t.rng_label }
            : undefined,
        ],
      ]),
    );
    renderer._elements.root
      .querySelectorAll("#debug-event-index [data-event-row]")
      .forEach((n) => {
        const selected = Number(n.dataset.eventRow) === frame.sourceEventIndex;
        n.classList.toggle("selected", selected);
        n.querySelector("button").setAttribute(
          "aria-current",
          selected ? "true" : "false",
        );
      });
    renderer._extra.interpretation.insertAdjacentHTML(
      "afterbegin",
      note(
        "Validação do Controller refere-se à interpretação/formato. A transição abaixo não comprova, por si só, legalidade ou qualidade da decisão.",
      ),
    );
  }
  return {
    attach,
    onFrame,
    selectEvent,
    totals,
    transition,
    game,
    participants,
    readable,
  };
})();
