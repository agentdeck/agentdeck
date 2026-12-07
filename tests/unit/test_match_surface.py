"""Tests for Match Surface projection spectator."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentdeck.core.types import Event, MatchResult
from agentdeck.spectators.match_surface import (
    InMemorySink,
    JsonArtifactSink,
    MatchSurfaceProjector,
)


class MockGame:
    pass


class MockPlayer:
    def __init__(self, name: str):
        self.name = name

    def get_summary(self):
        return {"name": self.name, "type": "MockPlayer"}


def test_surface_preserves_explicit_incomplete_recording_coverage():
    from agentdeck.core.usage import UsageAccumulator

    coverage = UsageAccumulator().summary(complete=False)
    result = MatchResult(
        winner=None,
        final_state={},
        events=[],
        seed=42,
        metadata={"usage_coverage": coverage, "cost_status": "unknown"},
    )
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    projector.on_match_start(MockGame(), [], "match-incomplete")
    projector.on_match_end(result)

    assert sink.document["economics"]["coverage"] == coverage
    assert sink.document["match"]["metadata"]["usage_coverage"] == coverage
    assert sink.document["match"]["metadata"]["cost_status"] == "unknown"
    sink.document["economics"]["coverage"]["calls"]["stream_complete"] = True
    assert coverage["calls"]["stream_complete"] is False


def _observed_call(call_id, *, player="Alice", cost=0.1, tokens=10, latency=10):
    return {
        "player": player,
        "usage_info": {
            "call_id": call_id,
            "cost": cost,
            "tokens": tokens,
            "latency_ms": latency,
            # A structured estimate has a separate basis; scalar projection
            # must preserve the recorded charge instead of repricing it.
            "cost_estimate": {"status": "known", "total_usd": 999, "known_subtotal_usd": 999},
        },
        "provider_call": {
            "match_id": "match-1",
            "player": player,
            "call_id": call_id,
            "attempts": [{"outcome": "completed", "sdk_request": {}}],
        },
    }


def test_surface_all_phase_economics_share_identity_and_live_progress():
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    projector.on_match_start(MockGame(), [], "match-1")
    handshake = Event("player_handshake_complete", _observed_call("h"), {"match_id": "match-1"})
    projector.on_player_handshake_complete(handshake)
    assert projector.document["economics"]["total_calls"] == 1
    assert projector.document["economics"]["total_cost"] == pytest.approx(0.1)

    turn = _gameplay_event()
    turn.data["interaction"].update(_observed_call("t", cost=0.2, tokens=20, latency=20))
    projector.on_player_action_parse_failed(turn)
    projector.on_gameplay(turn)
    assert projector.document["economics"]["total_calls"] == 2
    assert projector.document["economics"]["total_cost"] == pytest.approx(0.3)
    projector.on_player_conclusion(
        Event("player_conclusion", _observed_call("c", cost=0.3, tokens=30, latency=30), {})
    )
    # Equal local call IDs from different Players remain distinct.
    projector.on_player_handshake_complete(
        Event(
            "player_handshake_complete",
            _observed_call("h", player="Bob", cost=0.4, tokens=40, latency=40),
            {},
        )
    )
    projector.on_match_end(MatchResult(None, {}, [], seed=42, metadata={}))
    economics = sink.document["economics"]
    assert economics["scope"] == "match_all_phases"
    assert economics["total_calls"] == 4
    assert economics["total_tokens"] == 100
    assert economics["total_latency_ms"] == 100
    assert economics["total_cost"] == pytest.approx(1.0)
    assert economics["known_total_cost"] == pytest.approx(1.0)
    assert economics["coverage"]["cost"]["total_usd"] == 4 * 999
    assert sink.document["frames"][0]["economics"]["cost"] == 0.2


@pytest.mark.parametrize("returned_usage", [False, True])
def test_surface_failed_dispatch_preserves_known_subtotal_and_deduplicates_terminal(returned_usage):
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    projector.on_match_start(MockGame(), [], "match-1")
    projector.on_player_handshake_complete(
        Event("player_handshake_complete", _observed_call("h"), {})
    )
    failed = _observed_call("failed", cost=0.2, tokens=20, latency=20)
    failed["provider_call"]["attempts"].insert(
        0, {"outcome": "failed", "sdk_request": {"method": "create"}}
    )
    if not returned_usage:
        failed["usage_info"] = None
        failed["provider_call"]["attempts"].pop()
    projector.on_player_action_parse_failed(Event("player_action_parse_failed", failed, {}))
    projector.on_match_end(
        MatchResult(
            None, {}, [], seed=42, metadata={"failed_provider_response": failed, "cost": None}
        )
    )
    economics = sink.document["economics"]
    assert economics["total_calls"] == 2
    assert economics["total_cost"] is None
    assert economics["total_tokens"] is None
    assert economics["total_latency_ms"] is None
    assert economics["known_total_cost"] == pytest.approx(0.3 if returned_usage else 0.1)


def _gameplay_event() -> Event:
    return Event(
        type="gameplay",
        data={
            "match_id": "match-1",
            "mechanic": "turn_based",
            "phase_index": 0,
            "player": "Alice",
            "action": {
                "value": "ATTACK",
                "reasoning": "Finish the match.",
                "metadata": {"parser_success": True},
            },
            "interaction": {
                "prompt_text": "Take your turn.",
                "prompt_blocks": [{"role": "system", "content": "Take your turn."}],
                "response_text": "REASONING: Finish\nACTION: ATTACK",
                "usage_info": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "tokens": 15,
                    "cost": 0.0002,
                    "latency_ms": 123,
                },
                "renderer_output": {"template_id": "default"},
                "controller_format": "ACTION: <MOVE>",
                "controller_metadata": {"allowed": ["ATTACK", "POTION"]},
            },
            "state_before": {"health": {"Alice": 40, "Bob": 20}},
            "state_after": {"health": {"Alice": 40, "Bob": 0}},
            "turn_context": {"turn_number": 1, "phase_index": 0},
        },
        context={"match_id": "match-1", "phase_index": 0},
        timestamp=1000.0,
    )


def test_match_surface_projector_builds_decision_frame():
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)

    projector.on_match_start(MockGame(), [MockPlayer("Alice"), MockPlayer("Bob")], "match-1")
    projector.on_gameplay(_gameplay_event())
    projector.on_match_end(
        MatchResult(
            winner="Alice",
            final_state={"health": {"Alice": 40, "Bob": 0}},
            events=[],
            seed=42,
            metadata={"turns": 1},
        )
    )

    assert sink.document is not None
    document = sink.document
    assert document["schema_type"] == "match_surface"
    assert document["source"]["record_schema_version"] == "2.0"
    assert document["match"]["winner"] == "Alice"
    assert document["players"] == [
        {"name": "Alice", "type": "MockPlayer"},
        {"name": "Bob", "type": "MockPlayer"},
    ]

    frame = document["frames"][0]
    assert frame["phase_index"] == 0
    assert frame["action"]["value"] == "ATTACK"
    assert frame["interaction"]["response_text"] == "REASONING: Finish\nACTION: ATTACK"
    assert frame["state_delta"] == {"health.Bob": {"before": 20, "after": 0}}
    assert frame["economics"]["cost"] == 0.0002
    assert document["economics"]["total_calls"] == 1
    assert document["economics"]["total_tokens"] == 15


def test_match_surface_projector_rejects_old_gameplay_shape():
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    event = _gameplay_event()
    event.data["action"] = "ATTACK"

    with pytest.raises(ValueError, match="canonical action.value"):
        projector.on_gameplay(event)


def test_match_surface_redactor_runs_before_json_write(tmp_path: Path):
    sink = JsonArtifactSink(tmp_path)

    def redactor(document):
        redacted = dict(document)
        redacted["players"] = [{"name": "REDACTED"}]
        return redacted

    projector = MatchSurfaceProjector(sink=sink, redactor=redactor)
    projector.on_match_start(MockGame(), [MockPlayer("Alice")], "match-1")
    projector.on_gameplay(_gameplay_event())
    projector.on_match_end(
        MatchResult(winner="Alice", final_state={}, events=[], seed=1, metadata={"turns": 1})
    )

    artifact = tmp_path / "match-1.json"
    assert artifact.exists()
    payload = json.loads(artifact.read_text(encoding="utf-8"))
    assert payload["players"] == [{"name": "REDACTED"}]
    assert sink.last_path == artifact


def test_match_surface_marker_provider_isolated():
    class BrokenProvider:
        def markers_for_frame(self, frame):
            raise RuntimeError("boom")

    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink, marker_providers=[BrokenProvider()])
    projector.on_match_start(MockGame(), [MockPlayer("Alice")], "match-1")
    projector.on_gameplay(_gameplay_event())

    assert projector.diagnostics[0]["kind"] == "marker_provider_error"
    assert sink.frames[0]["markers"] == []


def test_match_surface_projects_handshake_and_agent_self_report():
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    projector.on_match_start(MockGame(), [MockPlayer("Alice")], "match-1")
    projector.on_player_handshake_start(
        Event(
            type="player_handshake_start",
            data={"player": "Alice", "prompt_text": "Acknowledge the rules."},
            context={"match_id": "match-1"},
            timestamp=10.0,
        )
    )
    projector.on_player_handshake_complete(
        Event(
            type="player_handshake_complete",
            data={"player": "Alice", "response_text": "OK"},
            context={"match_id": "match-1"},
            timestamp=11.0,
        )
    )
    projector.on_player_conclusion(
        Event(
            type="player_conclusion",
            data={"player": "Alice", "response_text": "I used a potion at low health."},
            context={"match_id": "match-1"},
            timestamp=12.0,
        )
    )
    projector.on_match_end(
        MatchResult(winner="Alice", final_state={}, events=[], seed=1, metadata={"turns": 0})
    )

    assert sink.document is not None
    assert sink.document["schema_version"] == "0.2"
    assert [entry["state"] for entry in sink.document["handshakes"]] == ["started", "accepted"]
    assert sink.document["conclusions"] == [
        {
            "player": "Alice",
            "state": "agent_self_report",
            "phase": "conclusion",
            "prompt_text": None,
            "prompt_blocks": None,
            "response_text": "I used a potion at low health.",
            "controller_metadata": None,
            "usage_info": None,
            "timestamp": 12.0,
        }
    ]


def test_match_surface_preserves_handshakes_emitted_before_match_start():
    """Replay lifecycle emits Handshake before MATCH_START (SPEC-REPLAY LC2)."""
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    projector.on_player_handshake_start(
        Event(
            type="player_handshake_start",
            data={"player": "Alice", "prompt_text": "Acknowledge the rules."},
            context={"match_id": "match-1"},
            timestamp=10.0,
        )
    )
    projector.on_player_handshake_complete(
        Event(
            type="player_handshake_complete",
            data={"player": "Alice", "response_text": "OK"},
            context={"match_id": "match-1"},
            timestamp=11.0,
        )
    )

    projector.on_match_start(MockGame(), [MockPlayer("Alice")], "match-1")
    projector.on_match_end(
        MatchResult(winner="Alice", final_state={}, events=[], seed=1, metadata={"turns": 0})
    )

    assert sink.document is not None
    assert sink.document["players"] == [{"name": "Alice", "type": "MockPlayer"}]
    assert [entry["state"] for entry in sink.document["handshakes"]] == ["started", "accepted"]


def test_match_surface_redacts_start_and_frame_emissions():
    sink = InMemorySink()

    def redactor(payload):
        payload.pop("interaction", None)
        if "players" in payload:
            payload["players"] = [{"name": "REDACTED"}]
        return payload

    projector = MatchSurfaceProjector(sink=sink, redactor=redactor)
    projector.on_match_start(MockGame(), [MockPlayer("Alice")], "match-1")
    projector.on_gameplay(_gameplay_event())

    assert sink.started["players"] == [{"name": "REDACTED"}]
    assert "interaction" not in sink.frames[0]
