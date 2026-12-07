/* Match Surface owns gameplay; raw Records supply exact inspection evidence. */
const POC_FILES = JSON.parse(document.getElementById("poc-files").textContent);
const DEBUG_SURFACES = JSON.parse(
  document.getElementById("debug-surfaces").textContent,
);
const embeddedRecords = new WeakMap();
window.__POC_FILES__ = POC_FILES;
window.fetch = async (input) => {
  const url = new URL(
    typeof input === "string" ? input : input.url,
    location.href,
  );
  const at = url.pathname.lastIndexOf("/matches/");
  const path = decodeURIComponent(
    at >= 0 ? url.pathname.slice(at + 1) : url.pathname,
  );
  const raw = POC_FILES[path];
  const response = new Response(
    raw === undefined ? "Embedded file not found" : raw,
    { status: raw === undefined ? 404 : 200 },
  );
  if (raw !== undefined)
    response.json = async () => {
      const value = JSON.parse(raw);
      embeddedRecords.set(value, path);
      return value;
    };
  return response;
};
RecordLoader.load = function (record) {
  const file = embeddedRecords.get(record),
    bundle = DEBUG_SURFACES[file];
  if (!bundle)
    throw new Error(
      "Este JSON não tem uma projeção Match Surface vinculada. Gere o HTML com debug_viewer/build.py para inspecionar este Record; nenhum dado foi alterado.",
    );
  const surface = bundle.surface;
  const resolutions = (surface.resolutions || []).map((resolution, index) => ({
    ...resolution,
    sourceEventIndex: bundle.resolutionEventIndexes[index],
  }));
  const frames = surface.frames.map((f, index) => ({
    index,
    turnNumber: f.turn_context?.turn_number,
    player: f.player,
    action:
      typeof f.action?.value === "object"
        ? JSON.stringify(f.action.value)
        : f.action?.value,
    reasoning: f.action?.reasoning,
    stateBefore: f.state_before,
    stateAfter: f.state_after,
    timestamp: f.source_event.timestamp,
    sourceEventIndex: bundle.eventIndexes[index],
    surfaceFrame: f,
    resolution: f.step_kind === "decision"
      ? resolutions.find((resolution) => resolution.phase_index === f.phase_index &&
          resolution.decision_ids.includes(f.decision_id)) || null
      : null,
    prompt: {
      promptText: f.interaction?.prompt_text,
      responseText: f.interaction?.response_text,
      duration: f.economics?.latency_ms,
    },
  }));
  return {
    record,
    embeddedFile: file,
    surface,
    schemaVersion: record.schema_version,
    matchId: surface.match.match_id,
    game: surface.match.game,
    players: record.players,
    winner: surface.match.winner,
    seed: surface.match.seed,
    frames,
    resolutions,
    finalState: surface.match.final_state,
    metadata: RecordLoader._normalizeMetadata(record.metadata || {}),
    lifecycle: RecordLoader._extractLifecycle(record.events),
    outcome: record.metadata?.match?.outcome,
    teamOutcomes: Object.hasOwn(record.metadata?.match || {}, 'team_outcomes')
      ? { ...record.metadata.match.team_outcomes } : undefined,
    forfeitReason: record.metadata?.match?.forfeit_reason,
    forfeitingPlayer: record.metadata?.match?.forfeiting_player,
  };
};

// Raw uploads remain inspectable without introducing a browser-side projector.
document.getElementById("file-input").addEventListener(
  "change",
  async (event) => {
    event.stopImmediatePropagation();
    const file = event.target.files?.[0];
    if (!file) return;
    timeline?.pause();
    document.getElementById("debug-upload-evidence")?.remove();
    const panel = document.createElement("section");
    panel.id = "debug-upload-evidence";
    panel.className = "debug-section debug-extra debug-upload";
    const title = document.createElement("h2");
    title.textContent = "Arquivo avulso · evidência original";
    const info = document.createElement("p");
    const close = document.createElement("button");
    close.textContent = "Voltar à partida";
    close.onclick = () => panel.remove();
    panel.append(title, info, close);
    document.querySelector("header").after(panel);
    try {
      const raw = await file.text(),
        record = JSON.parse(raw);
      if (
        !record ||
        typeof record !== "object" ||
        !Array.isArray(record.events)
      )
        throw new Error("Esperado um Record JSON com events.");
      info.textContent =
        file.name +
        " · " +
        String(record.match_id || "ID ausente") +
        ". Conteúdo carregado sem vínculo com os Records embutidos. Para replay com projeção canônica, gere um HTML usando debug_viewer/build.py. A partida abaixo permanece a seleção anterior.";
      const pre = document.createElement("pre");
      pre.textContent = raw;
      panel.append(pre);
    } catch (error) {
      info.textContent = "Não foi possível inspecionar: " + error.message;
    }
    panel.scrollIntoView({ block: "start" });
  },
  true,
);
