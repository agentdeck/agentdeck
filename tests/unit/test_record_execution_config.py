"""Effective configuration and mechanic-independent execution counts."""

import json
from types import SimpleNamespace

import pytest

from agentdeck import AgentDeck, AgentDeckConfig, FixedDamageGame, GPTPlayer, MockPlayer, Recorder
from agentdeck.controllers import ActionOnlyController
from agentdeck.core.console import _recorded_execution_counts
from agentdeck.core.session import ConclusionPolicy
from agentdeck.core.types import Event, EventType


@pytest.mark.parametrize("concurrency", [1, 2])
def test_new_records_preserve_resolved_session_settings_and_templates(tmp_path, concurrency):
    recorder = Recorder(output_dir=str(tmp_path / "records"))
    policy = ConclusionPolicy(enabled=False)
    with AgentDeck(
        game=FixedDamageGame(max_health=20, attack_damage=20),
        session=AgentDeckConfig(
            run_dir=str(tmp_path),
            seed=7,
            max_turns=13,
            concurrency=concurrency,
            conclusion=policy,
            monitors=[],
            log_level=None,
            log_file_levels=[],
        ),
        spectators=[recorder],
    ) as deck:
        result = deck.play([MockPlayer("A"), MockPlayer("B")], matches=2)
    records = list((tmp_path / "records").glob("match_*.json"))
    assert len(records) == 2
    for path in records:
        record = json.loads(path.read_text())
        config = record["metadata"]["execution_config"]
        assert config["max_turns"] == 13
        assert config["concurrency"] == concurrency
        assert config["conclusion"]["enabled"] is False
        assert record["metadata"]["match"]["decision_count"] == 1
        assert record["metadata"]["match"]["turns"] == 1
        a = record["metadata"]["player_configs"]["A"]
        assert a["template_origins"]["turn"] == "default"
        assert a["effective_templates"]["turn"]["template"] == a["templates"]["turn"]


def test_clone_preserves_default_and_custom_origin_and_game_override(monkeypatch):
    monkeypatch.setattr(GPTPlayer, "_initialize_client", lambda self: None)
    p = GPTPlayer(
        "A",
        model="gpt-4o-mini",
        api_key="fixture-key",
        controller=ActionOnlyController(),
        turn_template="Custom {game_view}",
        conclusion_template=None,
    )
    clone = p.clone()
    assert clone.describe()["template_origins"] == {
        "handshake": "default",
        "turn": "custom",
        "conclusion": "disabled",
    }
    config = Recorder()._get_player_configs(
        [clone], SimpleNamespace(default_handshake_template="Game {game_name}")
    )["A"]
    assert config["effective_templates"]["handshake"] == {
        "template": "Game {game_name}",
        "origin": "game",
    }
    assert config["templates"]["handshake"] != "Game {game_name}"
    assert p.describe()["template_origins"] == clone.describe()["template_origins"]


@pytest.mark.parametrize(
    "numbers, expected", [([], 0), ([1, 2, 3], 3), ([1, 1, 2, 2], 2), ([10, 20], 2), ([None], None)]
)
def test_decisions_and_turns_use_event_evidence_not_private_game_counters(numbers, expected):
    events = [
        Event(
            type=EventType.GAMEPLAY,
            data={"turn_context": {"turn_number": n}, "state_after": {"_turn_count": 999}},
            context={},
        )
        for n in numbers
    ]
    events.append(Event(type=EventType.LOG, data={}, context={}))
    assert _recorded_execution_counts(events) == {"decision_count": len(numbers), "turns": expected}


@pytest.mark.parametrize("preserved", [True, False])
def test_replay_carries_original_settings_without_filling_historical_gaps(preserved):
    from agentdeck.core.replay import ReplayEngine

    class Capture:
        def __init__(self):
            self.events = []

        def on_event(self, event):
            self.events.append(event)

    record = {
        "schema_version": "2.0",
        "events": [],
        "final_state": {},
        "metadata": {"session_id": "s", "batch_id": "b", "match_id": "m", "players": ["A"]},
    }
    original = {"max_turns": 7, "concurrency": 3, "conclusion": {"enabled": False}}
    if preserved:
        record["metadata"]["execution_config"] = original
    capture = Capture()
    ReplayEngine(record).replay([capture], speed=0)
    start = next(e for e in capture.events if e.type == "match_start")
    if preserved:
        assert start.data["execution_config"] == original
        assert start.data["execution_config"] is not original
    else:
        assert "execution_config" not in start.data
