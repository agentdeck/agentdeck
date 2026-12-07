"""Observation contracts for collected decisions and their joint resolution."""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from agentdeck.core.types import Event, MatchResult
from agentdeck.monitors import ProgressMonitor
from agentdeck.spectators import MatchReporter, ProgressDisplay, StatsTracker, TokenUsageTracker
from agentdeck.spectators.match_surface import InMemorySink, MatchSurfaceProjector

PLAYERS = ["Ada", "Bea", "Cy"]


def decision(phase, player, *, skipped=False, cost=0.25):
    identity = f"phase-{phase}-{player}"
    return Event(
        type="gameplay",
        data={
            "mechanic": "simultaneous",
            "step_kind": "decision",
            "phase_index": phase,
            "decision_id": identity,
            "decision_status": "skipped" if skipped else "accepted",
            "player": player,
            "state_before": {"round": phase},
            "state_after": {"round": phase},
            "turn_context": {"turn_number": phase + 1, "duration": 0.1},
            "action": {
                "value": "__SKIP_TURN__" if skipped else "A",
                "reasoning": None,
                "metadata": {"parser_success": not skipped},
            },
            "interaction": {
                "prompt_text": f"Private view for {player}",
                "prompt_blocks": [],
                "response_text": "unparseable" if skipped else "ACTION: A",
                "usage_info": {
                    "call_id": identity,
                    "provider": "fixture",
                    "model": "offline",
                    "prompt_tokens": 10,
                    "completion_tokens": 2,
                    "tokens": 12,
                    "cost": cost,
                    "latency_ms": 100,
                },
                "provider_call": {"call_id": identity, "attempts": []},
            },
        },
        context={"match_id": "simultaneous", "phase_index": phase},
        timestamp=phase * 10.0 + PLAYERS.index(player),
    )


def resolution(phase, players=PLAYERS, *, skipped=()):
    return Event(
        type="phase_resolved",
        data={
            "mechanic": "simultaneous",
            "phase_index": phase,
            "participants": list(players),
            "decision_ids": [f"phase-{phase}-{player}" for player in players],
            "skipped_players": list(skipped),
            "state_before": {"round": phase},
            "state_after": {"round": phase + 1},
            "rng_label": f"simultaneous/phase/{phase}/resolve",
        },
        context={"match_id": "simultaneous", "phase_index": phase},
        timestamp=phase * 10.0 + 3,
    )


def finish(*, decisions=6, phases=2, resolved=2, outcome="completed"):
    return MatchResult(
        winner=None,
        final_state={"round": resolved},
        events=[],
        seed=42,
        metadata={
            "outcome": outcome,
            "decision_count": decisions,
            "turns": phases,
            "resolved_phase_count": resolved,
            "duration_seconds": 0.5,
        },
    )


def test_three_players_two_phases_keep_six_interactions_and_only_two_deltas():
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    projector.on_match_start("Fixture", [], match_id="simultaneous")
    events = []
    for phase in range(2):
        for player in PLAYERS:
            event = decision(phase, player)
            events.append(event)
            projector.on_gameplay(event)
        event = resolution(phase)
        events.append(event)
        projector.on_phase_resolved(event)
    original = copy.deepcopy(events)
    projector.on_match_end(finish())

    document = sink.document
    assert len(document["frames"]) == len(sink.frames) == 6
    assert len(document["resolutions"]) == 2
    assert all(frame["state_delta"] == {} for frame in document["frames"])
    assert [r["state_delta"] for r in document["resolutions"]] == [
        {"round": {"before": 0, "after": 1}},
        {"round": {"before": 1, "after": 2}},
    ]
    for joint in document["resolutions"]:
        linked = [f for f in document["frames"] if f["decision_id"] in joint["decision_ids"]]
        assert [f["player"] for f in linked] == PLAYERS
        assert all(f["phase_index"] == joint["phase_index"] for f in linked)
        assert all(f["step_kind"] == "decision" for f in linked)
        assert all(f["decision_status"] == "accepted" for f in linked)
        assert "interaction" not in joint and "economics" not in joint and "player" not in joint
        assert joint["source_event"]["type"] == "phase_resolved"
    expected_totals = {
        "total_calls": 6,
        "total_tokens": 72,
        "total_cost": 1.5,
        "known_total_cost": 1.5,
        "total_latency_ms": 600,
    }
    assert {key: document["economics"][key] for key in expected_totals} == expected_totals
    assert document["economics"]["scope"] == "match_all_phases"
    assert document["economics"]["coverage"]["calls"]["observed"] == 6
    assert document["economics"]["coverage"]["cost"]["complete"] is False
    document["resolutions"][0]["state_after"]["round"] = 999
    assert events == original
    assert sink.frames[0]["state_delta"] == {}


def test_partial_collection_keeps_unresolved_decision_and_cost_uncertainty():
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    for player in PLAYERS:
        projector.on_gameplay(decision(0, player))
    projector.on_phase_resolved(resolution(0))
    projector.on_gameplay(decision(1, "Ada", cost=None))
    projector.on_match_end(finish(decisions=4, resolved=1, outcome="execution_error"))

    document = sink.document
    assert len(document["frames"]) == 4
    assert len(document["resolutions"]) == 1
    unresolved = document["frames"][-1]
    assert not any(unresolved["decision_id"] in r["decision_ids"] for r in document["resolutions"])
    assert unresolved["interaction"]["response_text"] == "ACTION: A"
    assert document["match"]["final_state"] == {"round": 1}
    assert document["economics"]["total_cost"] is None
    assert document["economics"]["known_total_cost"] == 0.75


def test_untagged_historical_simultaneous_event_retains_its_delta():
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    event = decision(0, "Ada")
    for key in ("step_kind", "decision_id", "decision_status", "player"):
        event.data.pop(key)
    event.data["state_after"] = {"round": 1}
    projector.on_gameplay(event)
    projector.on_match_end(finish(decisions=1, phases=1, resolved=0))
    assert sink.document["frames"][0]["state_delta"] == {"round": {"before": 0, "after": 1}}
    assert sink.document["frames"][0]["player"] is None
    assert sink.document["resolutions"] == []


def test_collected_decision_cannot_claim_an_individual_transition():
    projector = MatchSurfaceProjector(sink=InMemorySink())
    event = decision(0, "Ada")
    event.data["state_after"] = {"round": 1}
    with pytest.raises(ValueError, match="unchanged committed snapshot"):
        projector.on_gameplay(event)


def test_resolution_data_obeys_existing_sink_redaction():
    sink = InMemorySink()

    def redact(payload):
        for joint in payload.get("resolutions", []):
            joint["state_after"] = {"redacted": True}
        return payload

    projector = MatchSurfaceProjector(sink=sink, redactor=redact)
    event = resolution(0)
    original = copy.deepcopy(event)
    projector.on_phase_resolved(event)
    projector.on_match_end(finish())
    assert sink.document["resolutions"][0]["state_after"] == {"redacted": True}
    assert event == original


def test_stats_count_slots_observed_phases_and_joint_commits_separately():
    tracker = StatsTracker()
    for match in range(2):
        tracker.on_match_start(None, [SimpleNamespace(name=p) for p in PLAYERS])
        for phase in range(2):
            for player in PLAYERS:
                tracker.on_gameplay(decision(phase, player, skipped=player == "Cy"))
            tracker.on_phase_resolved(resolution(phase, skipped=["Cy"]))
        tracker.on_match_end(finish())
    stats = tracker.get_stats()
    assert stats["decision_count"] == 12
    assert stats["observed_phase_count"] == stats["resolved_phase_count"] == 4
    assert stats["skipped_decision_count"] == 4
    assert stats["draws"] == 0 and stats["no_winner_matches"] == 2
    assert stats["players"]["Cy"]["total_turns"] == 4
    assert stats["players"]["Cy"]["actions"] == {}
    assert stats["players"]["Ada"]["actions"] == {"A": 4}


def test_parse_failure_and_skip_marker_count_one_call_and_one_skipped_slot():
    tracker = TokenUsageTracker()
    event = decision(0, "Ada", skipped=True)
    failure = Event(
        type="player_action_parse_failed",
        data={"player": "Ada", **copy.deepcopy(event.data["interaction"])},
        context=event.context,
    )
    tracker.on_player_action_parse_failed(failure)
    tracker.on_gameplay(event)
    tracker.on_event(resolution(0, players=["Ada"], skipped=["Ada"]))
    assert tracker.total_calls == 1
    assert tracker.total_tokens == 12
    assert tracker.total_cost == tracker.known_total_cost == 0.25
    sink = InMemorySink()
    projector = MatchSurfaceProjector(sink=sink)
    projector.on_gameplay(event)
    projector.on_phase_resolved(resolution(0, players=["Ada"], skipped=["Ada"]))
    projector.on_match_end(finish(decisions=1, phases=1, resolved=1))
    assert sink.document["frames"][0]["decision_status"] == "skipped"
    assert sink.document["economics"]["total_calls"] == 1


def test_reporter_waits_for_joint_transition_and_does_not_invent_first_actor():
    messages = []
    reporter = MatchReporter(logger=SimpleNamespace(info=messages.append))
    reporter.on_match_start(None, [SimpleNamespace(name=p) for p in PLAYERS])
    for player in PLAYERS:
        reporter.on_gameplay(decision(0, player, skipped=player == "Cy"))
    collected = "\n".join(messages)
    assert "First player" not in collected and "state change" not in collected
    assert "no parsed Game action" in collected
    reporter.on_phase_resolved(resolution(0, skipped=["Cy"]))
    reporter.on_match_end(finish(decisions=3, phases=1, resolved=1))
    output = "\n".join(messages)
    assert output.count("Joint state change:") == 1
    assert "round:0->1" in output
    assert "Decision slots: 3" in output and "Resolved phases: 1" in output
    assert "Draw" not in output


@pytest.mark.parametrize("outcome", ["completed", "truncated", "execution_error", "incomplete"])
def test_all_progress_consumers_preserve_neutral_or_incomplete_outcome(outcome, capsys):
    result = finish(outcome=outcome)
    tracker = StatsTracker()
    tracker.on_match_end(result)
    assert tracker.draws == 0
    assert tracker.incomplete_matches == (outcome in {"execution_error", "incomplete"})
    for cls in (MatchReporter, ProgressDisplay):
        messages = []
        cls(logger=SimpleNamespace(info=messages.append)).on_match_end(result)
        assert "Draw" not in "\n".join(messages)
        assert "resolved phases" in "\n".join(messages).lower()
    monitor = ProgressMonitor(mode="verbose")
    monitor.on_console_worker_complete(
        Event(
            type="console_worker_complete",
            data={"winner": None, "duration": 0.5, **result.metadata},
            context={},
        )
    )
    output = capsys.readouterr().out
    assert "Draw" not in output and "2 resolved phases" in output


def test_legacy_progress_completion_and_stats_still_preserve_draw(capsys):
    result = MatchResult(None, {}, [], 42, {})
    tracker = StatsTracker()
    tracker.on_match_end(result)
    assert tracker.draws == 1 and tracker.no_winner_matches == 0
    monitor = ProgressMonitor(mode="verbose")
    monitor.on_console_worker_complete(
        Event(
            type="console_worker_complete",
            data={"winner": None, "duration": 0},
            context={},
        )
    )
    assert "Draw" in capsys.readouterr().out
