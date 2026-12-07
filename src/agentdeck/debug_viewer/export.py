"""Export a local standalone Debug viewer from immutable Recorder v2 matches."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from ..core.recorder import Recorder
from ..core.replay import ReplayEngine
from ..spectators.match_surface import InMemorySink, MatchSurfaceProjector

ROOT = Path(__file__).resolve().parent


def embedded(payload: object) -> str:
    """Escape JSON for a non-executable HTML script element."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def bind_frames(record: dict, surface: dict) -> list[int]:
    """Bind canonical frames only when their retained evidence matches the Record."""
    indexes = [i for i, event in enumerate(record["events"]) if event["type"] == "gameplay"]
    if surface["source"]["match_id"] != record["match_id"] or len(indexes) != len(
        surface["frames"]
    ):
        raise ValueError("Projection/source identity or frame count mismatch")
    for index, frame in zip(indexes, surface["frames"]):
        event = record["events"][index]
        for key in (
            "player",
            "action",
            "interaction",
            "state_before",
            "state_after",
            "turn_context",
            "step_kind",
            "decision_id",
            "decision_status",
        ):
            if frame.get(key) != event["data"].get(key):
                raise ValueError(f"Projection/source mismatch at events[{index}].data.{key}")
        if frame["source_event"]["timestamp"] != event["timestamp"]:
            raise ValueError(f"Projection/source timestamp mismatch at events[{index}]")
    return indexes


def bind_resolutions(record: dict, surface: dict) -> list[int]:
    """Bind joint transitions to exact source events without inventing decisions."""
    indexes = [i for i, event in enumerate(record["events"]) if event["type"] == "phase_resolved"]
    resolutions = surface.get("resolutions", [])
    if len(indexes) != len(resolutions):
        raise ValueError("Projection/source resolution count mismatch")
    for index, resolution in zip(indexes, resolutions):
        event = record["events"][index]
        for key, value in event["data"].items():
            if resolution.get(key) != value:
                raise ValueError(f"Projection/source mismatch at events[{index}].data.{key}")
        if resolution["source_event"]["timestamp"] != event["timestamp"]:
            raise ValueError(f"Projection/source timestamp mismatch at events[{index}]")
    return indexes


def export_debug(records, output) -> dict:
    """Export completed Recorder v2 files into one offline HTML (SPEC-DEBUG-VIEWER).

    The HTML contains the complete supplied Records. It is not a redacted export.
    Original files are never modified. No Games or provider clients are created.
    """
    paths = [Path(path) for path in records]
    output = Path(output)
    for path in paths:
        if path.resolve() == output.resolve() or (output.exists() and path.samefile(output)):
            raise ValueError("Debug output must not overwrite an input Record")
    inputs = [("", path.read_bytes().decode("utf-8"), str(path.resolve())) for path in paths]
    return _export_inputs(inputs, output)


def project_record(path: Path) -> dict:
    """Use the canonical replay/projector, without loading Game implementation."""
    raw_record = json.loads(path.read_text(encoding="utf-8"))
    record = Recorder.load_match(path)
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    ReplayEngine(record).replay(spectators=[projector], speed=0.0)
    if sink.document is None:
        raise ValueError("Record produced no completed Match Surface")
    document = sink.document
    # The loaded Record identifies the source, including legacy replay contexts.
    document["source"]["match_id"] = raw_record["match_id"]
    document["source"]["record_schema_version"] = record["schema_version"]
    if isinstance(raw_record.get("migration_provenance"), dict):
        document["source"]["provenance"] = raw_record["migration_provenance"]
    return document


def _export_inputs(inputs, output: Path, *, study=None, entries=None) -> dict:
    files = {}
    study = study if study is not None else {"sources": {}, "labels": {}}
    entries = entries if entries is not None else []
    if not inputs:
        raise ValueError("Supply completed Recorder v2 files")
    bundles: dict[str, dict[str, Any]] = {}
    ids: set[str] = set()
    with tempfile.TemporaryDirectory(prefix="agentdeck-debug-") as scratch:
        for _, (file, raw, source_path) in enumerate(inputs):
            record = json.loads(raw)
            if not isinstance(record, dict):
                raise ValueError("Debug export requires a Record JSON object")
            if record.get("schema_type") != "match" or record.get("schema_version") != "2.0":
                raise ValueError("Debug export requires Recorder v2 match inputs")
            if not record.get("ended_at") or not isinstance(record.get("final_state"), dict):
                raise ValueError(
                    "This exporter requires a preserved ended match and final_state; incomplete Records are not relabeled complete"
                )
            match_id = record["match_id"]
            if match_id in ids:
                raise ValueError(f"Duplicate match identity: {match_id}")
            ids.add(match_id)
            if not file:
                file = f"matches/record-{len(ids)}.json"
                entries.append(
                    {
                        "path": file,
                        "label": f"{record['game']} · {match_id}",
                        "synopsis": "Record preservado · exploração local",
                    }
                )
            if (
                file in study["sources"]
                and hashlib.sha256(raw.encode()).hexdigest() != study["sources"][file]["sha256"]
            ):
                raise ValueError(f"Baseline Record hash mismatch: {file}")
            path = Path(scratch) / f"record-{len(ids)}.json"
            path.write_bytes(raw.encode("utf-8"))
            surface = project_record(path)
            indexes = bind_frames(record, surface)
            resolution_indexes = bind_resolutions(record, surface)
            files[file] = raw
            bundles[file] = {
                "surface": surface,
                "eventIndexes": indexes,
                "resolutionEventIndexes": resolution_indexes,
            }
            study["sources"][file] = {
                "path": source_path,
                "sha256": hashlib.sha256(raw.encode()).hexdigest(),
                "record_schema": "2.0",
                "projection_schema": surface["schema_version"],
            }
    files["matches/manifest.json"] = json.dumps({"matches": entries}, ensure_ascii=False)
    assets = ROOT / "assets"
    html = (assets / "index.html").read_text(encoding="utf-8")
    logo = base64.b64encode((assets / "images/agentdeck-symbol.png").read_bytes()).decode("ascii")
    html = html.replace('src="images/agentdeck-symbol.png"', f'src="data:image/png;base64,{logo}"')
    html = html.replace("🎮 AgentDeck Replay Viewer", "AgentDeck Debug Viewer")
    html = html.replace(
        "<title>AgentDeck Replay Viewer</title>", "<title>AgentDeck Debug Viewer</title>"
    )
    html = html.replace(
        "Replay recorded AI-agent decisions and outcomes",
        "Game, configuração e evidência de cada decisão · Debug local",
    )
    html = re.sub(r"\s*<link[^>]+>", "", html)
    html = re.sub(r'\s*<script src="[^"]+"></script>', "", html)
    style = (assets / "css/base.css").read_text(encoding="utf-8") + (
        assets / "renderers/fixed_damage/debug/styles.css"
    ).read_text(encoding="utf-8")
    style += (ROOT / "enrichment.css").read_text(encoding="utf-8") + (
        ROOT / "inspection.css"
    ).read_text(encoding="utf-8")
    style += (ROOT / "editorial.css").read_text(encoding="utf-8")
    html = html.replace("</head>", "<style>" + style + "</style></head>")
    blocks = [
        f'<script id="{name}" type="application/json">{embedded(value)}</script>'
        for name, value in [("poc-files", files), ("poc-study", study), ("debug-surfaces", bundles)]
    ]
    scripts = [
        assets / name
        for name in [
            "js/record-loader.js",
            "js/timeline.js",
            "js/renderers/index.js",
            "js/match-metadata.js",
            "renderers/fixed_damage/debug/renderer.js",
        ]
    ]
    scripts += [
        ROOT / "adapter.js",
        ROOT / "inspection.js",
        ROOT / "enrichment.js",
        ROOT / "editorial.js",
        assets / "js/app.js",
    ]
    storage_scope = hashlib.sha256(embedded(files).encode("utf-8")).hexdigest()
    for path in scripts:
        code = path.read_text(encoding="utf-8")
        if path.name == "app.js":
            code = code.replace("'agentdeck.viewer.", f"'agentdeck.debug.{storage_scope}.")
            code = re.sub(
                r"const DEFAULT_MATCH_PATH = '[^']+'",
                "const DEFAULT_MATCH_PATH = '" + entries[0]["path"] + "'",
                code,
            )
            target = "  updateProgress()\n  updateStatus('Ready')\n}"
            if code.count(target) != 1:
                raise ValueError("Unsupported application initialization")
            code = code.replace(
                target,
                "  updateProgress()\n  updateStatus(data.frames.length ? 'Ready' : 'Record encerrado')\n  DebugEvidence.restoreSelection(data)\n}",
            )
        blocks.append("<script>" + code.replace("</script", "<\\/script") + "</script>")
    html = html.replace("</body>", "\n".join(blocks) + "\n</body>")
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=output.parent, suffix=".html")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(html)
        os.replace(temp, output)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return {
        "matches": len(ids),
        "frames": sum(len(b["surface"]["frames"]) for b in bundles.values()),
        "bytes": output.stat().st_size,
        "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
    }
