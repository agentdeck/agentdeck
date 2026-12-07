"""Public simultaneous Assembly -> Study -> Record -> Evidence -> Debug journey.

The OpenAI SDK boundary is an offline stub; normal GPTPlayer parsing, custody,
pricing, recording and replay remain active. No historical Record is modified.
"""

import hashlib
import json
import re
import socket
from types import SimpleNamespace

import pytest
import yaml

from agentdeck import (
    Recorder,
    ReplayEngine,
    StatsTracker,
    TokenUsageTracker,
    build_record_corpus,
    derive_evidence,
    execute_prepared_study,
    load_measure,
    load_study_execution,
    prepare_measure,
    prepare_study,
    select_study,
)
from agentdeck.debug_viewer import export_debug
from agentdeck.spectators.match_surface import InMemorySink, MatchSurfaceProjector

ASSEMBLY = """
from agentdeck import (
    ActionOnlyController, AgentDeckConfig, Assembly, AssemblyRun,
    ConclusionPolicy, GameStatus, GPTPlayer, PlayerFactory, SimultaneousGame,
)


class JointChoice(SimultaneousGame):
    instructions = "Choose A. Each round reveals all three choices together."
    allowed_actions = ["A"]
    default_handshake_template = "{game_instructions}\\n{handshake_controller_format}"

    def setup(self, players, seed):
        return {"round": 0, "revealed": []}

    def get_view(self, state, player):
        return {"round": state["round"], "revealed": state["revealed"], "player": player}

    def resolve_actions(self, state, actions, *, rng):
        state["revealed"].append({name: result.action for name, result in actions.items()})
        state["round"] += 1
        return state

    def status(self, state):
        return GameStatus(is_over=state["round"] == 2)


def create_assembly():
    return Assembly(runs=(AssemblyRun(
        name="joint-choice",
        game=JointChoice(),
        players=tuple(PlayerFactory(GPTPlayer, {
            "name": name,
            "model": "gpt-4o-mini",
            "controller": ActionOnlyController(),
            "max_retries": 0,
        }) for name in ("Ada", "Bea", "Cy")),
        matches=2,
        seed=73,
        session=AgentDeckConfig(
            max_turns=2,
            conclusion=ConclusionPolicy(enabled=False),
            provider_call_custody="durable",
            first_player_policy="fixed",
            log_level=None,
            log_file_levels=[],
        ),
    ),))
"""


def _write_study(root):
    root.mkdir()
    (root / "assembly.py").write_text(ASSEMBLY, encoding="utf-8")
    (root / "study.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "study": {
                    "id": "joint-choice-accounting",
                    "title": "Joint choice accounting fixture",
                    "question": "Can each simultaneous choice remain traceable through Research?",
                    "intent": "exploratory",
                },
                "phases": [{"id": "offline", "kind": "preflight"}],
                "execution_groups": [
                    {"id": "main", "phase": "offline", "entrypoint": "assembly.py"}
                ],
                "cells": [
                    {"id": "joint", "execution_group": "main", "assembly_run": "joint-choice"}
                ],
            }
        ),
        encoding="utf-8",
    )
    (root / "measures.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "measures": [
                    {
                        "id": "total-cost",
                        "implementation": {"builtin": "total-cost"},
                        "parameters": {},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return root / "study.yaml"


def _offline_sdk(monkeypatch, *, missing_cache_usage):
    import openai

    requests = []

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0
            self.count = 0
            self.responses = SimpleNamespace(create=self.create)

        def create(self, **request):
            slot = self.count % 3
            self.count += 1
            requests.append(request)
            usage = {
                "input_tokens": 1000,
                "output_tokens": 100,
                "total_tokens": 1100,
                "output_tokens_details": SimpleNamespace(reasoning_tokens=0),
            }
            if not (missing_cache_usage and slot == 2):
                usage["input_tokens_details"] = SimpleNamespace(
                    cached_tokens=0,
                    cache_write_tokens=0,
                )
            return SimpleNamespace(
                id=f"offline-response-{len(requests)}",
                model="gpt-4o-mini",
                status="completed",
                output_text="OK" if slot == 0 else "ACTION: A",
                output=[],
                usage=SimpleNamespace(**usage),
            )

    def no_network(*args, **kwargs):
        raise AssertionError("Simultaneous Research acceptance must stay offline")

    monkeypatch.setattr(openai, "OpenAI", Client)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-fixture")
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    return requests


def _embedded(html, identifier):
    content = re.search(
        rf'<script id="{identifier}" type="application/json">(.*?)</script>',
        html,
        re.S,
    )
    assert content is not None
    return json.loads(content[1])


@pytest.mark.integration
@pytest.mark.parametrize("missing_cache_usage", [False, True])
def test_simultaneous_study_preserves_costs_records_evidence_and_debug(
    tmp_path,
    monkeypatch,
    missing_cache_usage,
):
    requests = _offline_sdk(monkeypatch, missing_cache_usage=missing_cache_usage)
    manifest = _write_study(tmp_path / "study")
    prepared = prepare_study(manifest)
    assert prepared.total_matches == 2
    assert requests == []  # Public preparation has no Player/provider execution.
    execution = execute_prepared_study(
        manifest,
        prepared,
        select_study(prepared, all_groups=True),
        output_root=tmp_path / "runs",
    )
    assert execution.complete and len(execution.records) == 2
    assert len(requests) == 18  # Six handshakes and twelve decisions; no resolution call.
    assert (
        load_study_execution(execution.receipt_path).execution_sha256 == execution.execution_sha256
    )
    sources = {receipt.path: receipt.path.read_bytes() for receipt in execution.records}

    # Catalog rates for this declared fixture model: $0.15/M input, $0.60/M output.
    call_cost = (1000 * 0.15 + 100 * 0.60) / 1_000_000
    output_cost = 100 * 0.60 / 1_000_000
    total_known = (12 * call_cost + 6 * output_cost) if missing_cache_usage else 18 * call_cost
    receipt_usage = execution.as_dict()["usage"]
    assert receipt_usage["calls"] == 18 and receipt_usage["tokens"] == 18 * 1100
    if missing_cache_usage:
        assert receipt_usage["cost_usd"] is None
        assert receipt_usage["known_cost_usd"] == pytest.approx(total_known)
    else:
        assert receipt_usage["cost_usd"] == pytest.approx(total_known)
    assert execution.groups[0].known_cost_usd == pytest.approx(total_known)

    projections = {}
    for receipt in execution.records:
        assert hashlib.sha256(sources[receipt.path]).hexdigest() == receipt.record_sha256
        record = json.loads(sources[receipt.path])
        assert record["seed"] == receipt.effective_seed
        decisions = [e for e in record["events"] if e["type"] == "gameplay"]
        resolutions = [e for e in record["events"] if e["type"] == "phase_resolved"]
        assert len(decisions) == 6 and len(resolutions) == 2
        assert record["metadata"]["match"]["outcome"] == "completed"
        assert record["metadata"]["match"]["resolved_phase_count"] == 2
        assert record["final_state"]["round"] == 2 and record["winner"] is None
        assert record["api_usage_summary"]["total_calls"] == 9
        assert len({e["data"]["interaction"]["provider_call"]["call_id"] for e in decisions}) == 6
        for phase, joint in enumerate(resolutions):
            linked = [e for e in decisions if e["data"]["phase_index"] == phase]
            assert joint["data"]["decision_ids"] == [e["data"]["decision_id"] for e in linked]
            assert all(e["data"]["state_before"] == e["data"]["state_after"] for e in linked)
            assert not {"player", "action", "interaction", "usage_info"}.intersection(joint["data"])

        # Exercise real EventBus routing from disk into every consumer.
        sink = InMemorySink()
        stats, usage = StatsTracker(), TokenUsageTracker()
        ReplayEngine(Recorder.load_match(receipt.path)).replay(
            spectators=[MatchSurfaceProjector(sink=sink), stats, usage],
            speed=0,
        )
        surface = sink.document
        projections[receipt.match_id] = surface
        assert len(surface["frames"]) == 6 and len(surface["resolutions"]) == 2
        assert surface["economics"]["total_calls"] == 9  # Three handshakes and six decisions.
        assert all(frame["state_delta"] == {} for frame in surface["frames"])
        assert all(joint["state_delta"] for joint in surface["resolutions"])
        assert stats.get_stats()["decision_count"] == 6
        assert stats.get_stats()["resolved_phase_count"] == 2 and stats.draws == 0
        assert usage.total_calls == 9
        assert usage.known_total_cost == pytest.approx(total_known / 2)
        if missing_cache_usage:
            assert usage.total_cost is None
            assert surface["match"]["metadata"]["cost"] is None
            assert surface["match"]["metadata"]["known_cost_usd"] == pytest.approx(total_known / 2)
        else:
            assert usage.total_cost == pytest.approx(total_known / 2)
            assert surface["economics"]["total_cost"] == pytest.approx(9 * call_cost)
            assert surface["match"]["metadata"]["cost"] == pytest.approx(total_known / 2)

    corpus = build_record_corpus(prepared, cell_ids=["joint"], study_executions=[execution])
    assert corpus.complete and len(corpus.records) == 2
    assert {r.record_sha256 for r in corpus.records} == {r.record_sha256 for r in execution.records}
    measure = prepare_measure(load_measure(manifest.parent, "total-cost"))
    evidence = derive_evidence(prepared, measure, corpus)
    assert evidence.corpus_sha256 == corpus.corpus_sha256
    assert evidence.derivation_status == "complete"
    assert derive_evidence(prepared, measure, corpus).evidence_sha256 == evidence.evidence_sha256
    assert len(evidence.results) == 1
    if missing_cache_usage:
        assert evidence.results[0].status == "unavailable"
        assert "value" not in evidence.results[0].as_dict()
    else:
        assert evidence.results[0].status == "available"
        assert evidence.results[0].value == pytest.approx(total_known)

    artifact = tmp_path / "debug.html"
    exported = export_debug(list(sources), artifact)
    assert exported["matches"] == 2 and exported["frames"] == 12
    html = artifact.read_text(encoding="utf-8")
    bundles = _embedded(html, "debug-surfaces")
    raw_files = _embedded(html, "poc-files")
    for file, bundle in bundles.items():
        raw = json.loads(raw_files[file])
        assert bundle["surface"] == projections[raw["match_id"]]
        for index, frame in zip(bundle["eventIndexes"], bundle["surface"]["frames"]):
            assert raw["events"][index]["data"]["decision_id"] == frame["decision_id"]
        for index, joint in zip(bundle["resolutionEventIndexes"], bundle["surface"]["resolutions"]):
            assert raw["events"][index]["type"] == "phase_resolved"
            assert raw["events"][index]["data"]["decision_ids"] == joint["decision_ids"]
        source = next(
            content
            for content in sources.values()
            if json.loads(content)["match_id"] == raw["match_id"]
        )
        assert raw_files[file].encode("utf-8") == source
    assert len(requests) == 18  # Replay, derivation and export perform no new provider calls.
    assert all(path.read_bytes() == source for path, source in sources.items())
