"""Plan-bound disposable preflight uses native Players, never a substitute Game player."""

import json
from pathlib import Path
import socket

import pytest

from agentdeck import InteractionContractError, prepare_assembly, preflight_assembly

SOURCE = """
from agentdeck import (ChoiceGame, Choice, GameStatus, ActionOnlyController,
                       GPTPlayer, PlayerFactory, Assembly, AssemblyRun, AgentDeckConfig)
class Example(ChoiceGame):
    def on_action_parse_failure(self, player, error, turn_context):
        from agentdeck.core.types import ParseFailurePolicy
        return ParseFailurePolicy.ABORT_MATCH
    instructions = "Decide whether to spend or wait."
    def setup(self, players, seed):
        return {"stock": 2, "turn": 0}
    def get_view(self, state, player):
        return {"stock":state["stock"], "round":state["turn"]}
    def get_choices(self, view, player):
        return ([Choice("SPEND")] if view["stock"] else []) + [Choice("WAIT")]
    def update(self, state, player, action, *, rng):
        return {"stock":state["stock"]-(action.action=="SPEND"), "turn":state["turn"]+1}
    def status(self, state):
        return GameStatus(is_over=state["turn"]==3)
def create_assembly():
    return Assembly([AssemblyRun("example", Example(), [PlayerFactory(GPTPlayer,
        {"name":"A", "model":"offline-test", "controller":ActionOnlyController()})],
        seed=9, session=AgentDeckConfig(max_turns=9, log_level=None, log_file_levels=[]))])
"""


@pytest.fixture
def entry(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("No network in preflight fixture")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    directory = tmp_path / "source"
    directory.mkdir()
    path = directory / "assembly.py"
    path.write_text(SOURCE)
    return path


def test_initial_and_directed_late_history_do_not_change_prepared_sources(entry, tmp_path):
    plan = prepare_assembly(entry)
    a = preflight_assembly(entry, plan, output_root=tmp_path / "a")
    b = preflight_assembly(
        entry,
        plan,
        output_root=tmp_path / "b",
        scenarios=[{"name": "late-and-reset", "turns": 3, "matches": 2}],
    )
    assert a["status"] == b["status"] == "passed"
    assert len(a["scenarios"][0]["interactions"]) == 2
    captures = b["scenarios"][1]["interactions"]
    assert [len(i["sdk_request"]["arguments"]["input"]) for i in captures] == [1, 3, 5, 7] * 2
    assert all(i["sdk_request"]["assurance"] == "synthetic_sdk_not_dispatched" for i in captures)
    assert prepare_assembly(entry).plan_sha256 == plan.plan_sha256
    assert entry.read_text() == SOURCE
    assert b["scenarios"][1]["probe_outcomes"] == ["completed", "completed"]
    for item in b["scenarios"][1]["records"]:
        assert (tmp_path / "b" / item["path"]).is_file()


def test_wrong_plan_or_changed_sources_cannot_reuse_preflight(entry, tmp_path):
    plan = prepare_assembly(entry)
    entry.write_text(SOURCE.replace("spend or wait", "wait or spend"))
    with pytest.raises(InteractionContractError, match="identity"):
        preflight_assembly(entry, plan, output_root=tmp_path / "probe")


def test_invalid_directed_response_is_not_a_green_probe(entry, tmp_path):
    report = preflight_assembly(
        entry,
        prepare_assembly(entry),
        output_root=tmp_path / "probe",
        scenarios=[{"name": "bad", "responses": {"A": ["ACTION: ABSENT"]}}],
    )
    assert report["status"] == "failed"
    assert report["scenarios"][0]["status"] == "passed"
    assert report["scenarios"][1]["records"]
    assert report["scenarios"][1]["checks"] == []


def test_custom_or_legacy_is_explicitly_unverified(entry, tmp_path):
    entry.write_text(
        SOURCE.replace("    instructions =", "    interaction_protocol = None\n    instructions =")
    )
    report = preflight_assembly(entry, prepare_assembly(entry), output_root=tmp_path / "probe")
    assert report["status"] == "partial"
    assert report["scenarios"][0]["status"] == "not_supported"
    assert report["scenarios"][0]["interactions"] == []


def test_preflight_preserves_rejected_handshake(entry, tmp_path):
    entry.write_text(
        SOURCE.replace(
            "    instructions =",
            """    default_handshake_template = "{unclosed"
    instructions =""",
        )
    )
    report = preflight_assembly(entry, prepare_assembly(entry), output_root=tmp_path / "probe")
    assert report["status"] == "failed"
    assert (tmp_path / "probe/preflight-report.json").is_file()


# Reuse the actual SDK-boundary fixture, not a substitute participant.
from test_interaction_contracts import offline


def test_preflight_does_not_change_execution_rng_history_or_records(
    entry, tmp_path, offline, monkeypatch
):
    from agentdeck import execute_prepared_assembly, Recorder

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-placeholder")
    entry.write_text(
        SOURCE.replace(
            '"turn":state["turn"]+1}', '"turn":state["turn"]+1, "draw":rng.randint(0,999)}'
        )
    )
    plan = prepare_assembly(entry)
    execute_prepared_assembly(entry, plan, output_root=tmp_path / "before")
    assert len(offline) == 5  # explicitly configured default conclusion remains separate
    probe = preflight_assembly(
        entry,
        plan,
        output_root=tmp_path / "probe",
        scenarios=[{"name": "reset", "turns": 3, "matches": 2}],
    )
    assert probe["status"] == "passed"
    assert len(offline) == 5  # separate synthetic transport, not real execution captures
    execute_prepared_assembly(entry, plan, output_root=tmp_path / "after")
    assert len(offline) == 10
    assert [len(r[2]["arguments"]["input"]) for r in offline] == [1, 3, 5, 7, 9] * 2

    def states(name):
        record = Recorder.load_match(next((tmp_path / name).rglob("match_*.json")))
        return [e["data"]["state_after"] for e in record["events"] if e["type"] == "gameplay"]

    assert states("before") == states("after")


def test_ollama_preflight_uses_synthetic_sdk_without_credentials(entry, tmp_path):
    entry.write_text(SOURCE.replace("GPTPlayer", "OllamaPlayer"))
    report = preflight_assembly(entry, prepare_assembly(entry), output_root=tmp_path / "probe")
    assert report["status"] == "passed", report
    calls = report["scenarios"][0]["interactions"]
    assert len(calls) == 2
    assert all(call["sdk_request"]["method"] == "ollama.Client.chat" for call in calls)
    assert all(call["sdk_request"]["assurance"] == "synthetic_sdk_not_dispatched" for call in calls)
