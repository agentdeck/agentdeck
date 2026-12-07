"""Negative acceptance for recording integrity; no real provider clients/calls."""

import copy
import json
from itertools import count, cycle
from types import SimpleNamespace

import pytest

import agentdeck.players.llm_player as llm_player

from agentdeck import (
    ActionOnlyController,
    AgentDeck,
    AgentDeckConfig,
    ConclusionPolicy,
    MockPlayer,
    Recorder,
    prepare_assembly,
    execute_prepared_assembly,
    AssemblyExecutionError,
)
from agentdeck.core.assembly import _usage_from_records, inspect_provider_call_custody
from agentdeck.core.types import MatchResult, MatchResults
from agentdeck.core.outcomes import statistics
from agentdeck.core.usage import UsageAccumulator, token_counts, journal_coverage
from agentdeck.games.examples.hangman import HangmanGame
from agentdeck.players import ClaudePlayer
from agentdeck.research.measure import _builtin_total_cost
from agentdeck.spectators.token_usage import TokenUsageTracker
from agentdeck.spectators.match_surface import MatchSurfaceProjector, InMemorySink


def run_fixture(
    tmp_path,
    monkeypatch,
    *,
    mode="missing",
    conclusion=False,
    recorder=None,
    fail_once=False,
    invalid_action=False,
):
    responses = []

    def init(self):
        self.index = 0

        def create(**kwargs):
            responses.append(self._active_phase)
            if fail_once and len(responses) == 1:
                raise ConnectionError("synthetic dispatched attempt with unknown outcome")
            text = "OK"
            if self._active_phase == "turn":
                text = "ACTION: " + "CAT"[self.index % 3]
                if invalid_action:
                    text = "I cannot choose a letter"
                self.index += 1
            usage = (
                None
                if mode == "missing"
                else SimpleNamespace(
                    input_tokens=0 if mode == "zero" else 10,
                    output_tokens=0 if mode == "zero" else 1,
                    cache_read_input_tokens=0,
                    cache_creation_input_tokens=0,
                )
            )
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text=text)],
                usage=usage,
                model=self.model,
                stop_reason="end_turn",
            )

        self.client = SimpleNamespace(messages=SimpleNamespace(create=create))

    monkeypatch.setattr(ClaudePlayer, "_initialize_client", init)
    tracker = TokenUsageTracker()
    sink = InMemorySink()
    surface = MatchSurfaceProjector(sink=sink)
    with AgentDeck(
        game=HangmanGame(word_list=["CAT"]),
        recorder=recorder,
        spectators=[tracker, surface],
        session=AgentDeckConfig(
            run_dir=tmp_path,
            seed=42,
            max_turns=6 if invalid_action else 100,
            provider_call_custody="durable",
            conclusion=ConclusionPolicy(enabled=conclusion),
            log_level=None,
            log_file_levels=[],
        ),
    ) as deck:
        player = ClaudePlayer(
            "P",
            api_key="synthetic",
            model="claude-sonnet-5",
            controller=ActionOnlyController(),
            max_retries=1,
            retry_delay=0,
        )
        result = deck.play([player])
    paths = sorted(tmp_path.glob("**/records/match_*.json"))
    records = [json.loads(p.read_text()) for p in paths]
    return responses, result, paths, records, tracker, surface


@pytest.mark.parametrize("mode", ["missing", "zero", "known"])
@pytest.mark.parametrize("conclusion", [False, True])
def test_received_response_accounting_reaches_consumers(tmp_path, monkeypatch, mode, conclusion):
    calls, results, paths, records, tracker, surface = run_fixture(
        tmp_path, monkeypatch, mode=mode, conclusion=conclusion
    )
    assert results.recording_health["status"] == "complete"
    assert len(paths) == 1
    assert len(calls) == (5 if conclusion else 4)
    record = records[0]
    coverage = record["api_usage_summary"]["coverage"]
    assert coverage["calls"]["observed"] == len(calls)
    assert coverage["attempts"]["observed"] == len(calls)
    assert record["api_usage_summary"]["total_calls"] == len(calls)
    assert tracker.get_summary()["coverage"] == coverage
    assert surface.document["economics"]["coverage"] == coverage
    batch = json.loads(next(tmp_path.glob("**/records/batch_*.json")).read_text())
    assert batch["metadata"]["usage_coverage"] == coverage
    assert _usage_from_records(paths)["coverage"] == coverage
    assert inspect_provider_call_custody(tmp_path)["usage"]["coverage"] == coverage
    projected = _builtin_total_cost(
        SimpleNamespace(records=[SimpleNamespace(payload=record, cell_id="one")])
    )[0]
    if mode == "missing":
        assert not coverage["cost"]["complete"]
        assert coverage["cost"]["total_usd"] is None
        assert coverage["tokens"]["total_tokens"]["total"] is None
        assert projected["status"] == "unavailable"
    else:
        assert coverage["cost"]["complete"]
        assert coverage["tokens"]["total_tokens"]["total"] == (
            0 if mode == "zero" else 11 * len(calls)
        )
        assert projected["status"] == "available"
        assert projected["value"] == pytest.approx(coverage["cost"]["total_usd"])


@pytest.mark.parametrize("fail_once", [False, True])
def test_provider_timing_survives_wall_clock_rollback(tmp_path, monkeypatch, fail_once):
    wall = cycle((100.002, 100.000))
    elapsed = count(10000, 10)
    unix_ns = 1764000000000000000
    monkeypatch.setattr(
        llm_player,
        "time",
        SimpleNamespace(
            time=lambda: next(wall),
            time_ns=lambda: unix_ns,
            monotonic=lambda: next(elapsed) / 1000,
            sleep=lambda _: None,
        ),
    )
    calls, _, _, records, _, _ = run_fixture(
        tmp_path, monkeypatch, mode="known", conclusion=True, fail_once=fail_once
    )
    record = records[0]
    summary = record["api_usage_summary"]
    assert len(calls) == 5 + int(fail_once)
    assert summary["total_calls"] == 5
    assert summary["total_tokens"] == 55
    assert summary["total_latency_ms"] == 50.0

    def all_attempts(value):
        if isinstance(value, dict):
            if {"started_at_unix_ns", "duration_ms", "outcome"} <= value.keys():
                yield value
            for child in value.values():
                yield from all_attempts(child)
        elif isinstance(value, list):
            for child in value:
                yield from all_attempts(child)

    attempts = list(all_attempts(record))
    assert attempts
    assert {attempt["duration_ms"] for attempt in attempts} == {10.0}
    assert {attempt["started_at_unix_ns"] for attempt in attempts} == {unix_ns}
    assert {attempt["outcome"] for attempt in attempts} == (
        {"completed", "failed"} if fail_once else {"completed"}
    )


def test_unknown_retry_consumption_does_not_disappear(tmp_path, monkeypatch):
    calls, _, paths, records, _, _ = run_fixture(
        tmp_path, monkeypatch, mode="known", fail_once=True
    )
    coverage = records[0]["api_usage_summary"]["coverage"]
    assert len(calls) == 5
    assert coverage["calls"]["observed"] == 4
    assert coverage["attempts"] == {
        "unit": "sdk_dispatches",
        "observed": 5,
        "outcome_unknown": 1,
        "coverage_complete": True,
    }
    assert coverage["cost"]["known_subtotal_usd"] > 0
    assert coverage["cost"]["total_usd"] is None
    assert _usage_from_records(paths)["coverage"]["cost"]["total_usd"] is None


def test_legacy_scalar_never_certifies_total_cost():
    record = {"metadata": {"match": {"cost": 0.0}}}
    before = copy.deepcopy(record)
    projected = _builtin_total_cost(
        SimpleNamespace(records=[SimpleNamespace(payload=record, cell_id="one")])
    )
    assert projected[0]["status"] == "unavailable"
    assert record == before


def test_parse_failure_keeps_received_call_and_usage(tmp_path, monkeypatch):
    calls, results, _, _, tracker, surface = run_fixture(
        tmp_path, monkeypatch, mode="known", invalid_action=True
    )
    # SKIP_TURN preserves Game state. Bound this fixture to six turns;
    # each failed parse and its sentinel gameplay share one call.
    assert len(calls) == 7 and results.recording_health["status"] == "complete"
    record = json.loads(next(tmp_path.glob("**/records/match_*.json")).read_text())
    coverage = record["api_usage_summary"]["coverage"]
    assert coverage["calls"]["observed"] == 7
    assert coverage["attempts"]["observed"] == 7
    assert coverage["cost"]["complete"] is True
    assert sum(e["type"] == "player_action_parse_failed" for e in record["events"]) == 6
    assert sum(e["type"] == "gameplay" for e in record["events"]) == 6
    assert inspect_provider_call_custody(tmp_path)["usage"]["coverage"] == coverage
    assert tracker.get_summary()["coverage"] == coverage
    assert surface.document["economics"]["coverage"] == coverage


def test_local_players_have_zero_framework_calls_not_unknown(tmp_path):
    with AgentDeck(
        game=HangmanGame(word_list=["CAT"]),
        session=AgentDeckConfig(
            run_dir=tmp_path,
            conclusion=ConclusionPolicy(enabled=False),
            log_level=None,
            log_file_levels=[],
        ),
    ) as deck:
        result = deck.play([MockPlayer(name="P", actions=["C", "A", "T"])])
    record = json.loads(next(tmp_path.glob("**/records/match_*.json")).read_text())
    coverage = record["api_usage_summary"]["coverage"]
    assert result.recording_health["status"] == "complete"
    assert coverage["calls"]["observed"] == 0
    assert coverage["cost"]["complete"] is True
    assert coverage["cost"]["total_usd"] == 0
    assert coverage["scope"] == "framework_observed_provider_calls"


def test_pending_dispatch_does_not_become_complete_zero():
    coverage = journal_coverage(
        [
            {
                "call_id": "c",
                "attempt_index": 1,
                "state": "dispatch_started",
                "intent": {"match_id": "m", "player": "P"},
                "dispatch": {"sdk_request": {"method": "synthetic"}},
            }
        ]
    )
    assert coverage["calls"]["observed"] == 1
    assert coverage["calls"]["stream_complete"] is False
    assert coverage["attempts"]["outcome_unknown"] == 1
    assert coverage["cost"]["total_usd"] is None


def test_duplicate_and_partial_observations_keep_scope():
    accumulator = UsageAccumulator()
    call = {
        "match_id": "m1",
        "player": "A",
        "call_id": "same",
        "sdk_response": {"response_text": "OK"},
        "attempts": [{"sdk_request": {"method": "fake"}, "outcome": "completed"}],
    }
    usage = {
        "call_id": "same",
        "token_counts": token_counts(0, None),
        "cost_estimate": {"status": "partial", "known_subtotal_usd": 0.1, "total_usd": None},
    }
    data = {"provider_call": call, "usage_info": usage}
    accumulator.observe(data)
    accumulator.observe(data)  # lifecycle + duplicate projected event
    assert accumulator.summary()["calls"]["observed"] == 1
    call["match_id"] = "m2"
    accumulator.observe(data)  # same short ID in another Match is a separate call
    coverage = accumulator.summary()
    assert coverage["calls"]["observed"] == 2
    assert coverage["tokens"]["input_tokens"]["total"] == 0
    assert coverage["tokens"]["output_tokens"]["total"] is None
    assert coverage["cost"]["known_subtotal_usd"] == 0.2
    assert coverage["cost"]["total_usd"] is None


def test_positions_draws_and_incomplete_outcomes():
    def row(winner, **metadata):
        return MatchResult(
            winner=winner,
            final_state={},
            events=[],
            seed=42,
            metadata={"players": ["A", "B"], "first_player": {"name": "A"}, **metadata},
        )

    rows = [
        row("A"),
        row(None),
        row(None, outcome="unavailable"),
        row(None, truncated_by_max_turns=True),
        row(None, outcome="aborted", abort_reason="parse_failure"),
        row("B", outcome="forfeit"),
    ]
    observed = statistics(rows)
    a = observed["players"]["A"]
    assert a["slots_resolved"] == 6
    assert a["matches_played"] == 3
    assert a["as_first_player"] == {"played": 3, "wins": 1}
    assert a["draws"] == 1 and a["losses"] == 1
    assert a["win_rate"] == 1 / 3
    assert observed["outcomes"] == {"completed": 3, "unavailable": 1, "truncated": 1, "aborted": 1}


class RejectMatchWrites(Recorder):
    def _flush_current_match(self):
        raise OSError("synthetic recording failure")


def test_no_completed_games_is_not_a_zero_win_rate():
    rows = [
        MatchResult(
            winner=None,
            final_state={},
            events=[],
            seed=42,
            metadata={"players": ["A", "B"], "outcome": "unavailable"},
        )
    ]
    stats = statistics(rows)
    assert stats["players"]["A"]["matches_played"] == 0
    assert stats["players"]["A"]["win_rate"] is None
    results = MatchResults(rows)
    assert results.win_rates == {"A": None, "B": None}
    assert "(unavailable)" in results.summary and "0.0%" not in results.summary


def test_game_result_survives_failed_recording_without_reexecution(tmp_path, monkeypatch):
    calls, results, paths, _, _, _ = run_fixture(
        tmp_path,
        monkeypatch,
        mode="known",
        recorder=RejectMatchWrites(output_dir=str(tmp_path / "initial")),
    )
    assert len(calls) == 4 and len(results) == 1 and len(paths) == 1
    # Initial exclusive publication survives failed later flushes as partial evidence.
    assert json.loads(paths[0].read_text())["ended_at"] is None
    health = results.recording_health
    assert health["status"] == "incomplete"
    assert health["terminal_records"] == 0
    assert health["diagnostic_count"] > 0
    batch = json.loads(next(tmp_path.glob("**/records/batch_*.json")).read_text())
    assert batch["metadata"]["usage_coverage"]["cost"]["total_usd"] is None


def test_observer_failure_is_incomplete_even_if_final_files_exist(tmp_path, monkeypatch):
    class DropOneEvent(Recorder):
        dropped = False

        def on_gameplay(self, event):
            if not self.dropped:
                self.dropped = True
                raise RuntimeError("synthetic missing required event")
            return super().on_gameplay(event)

    calls, results, paths, _, _, _ = run_fixture(
        tmp_path,
        monkeypatch,
        mode="known",
        recorder=DropOneEvent(output_dir=str(tmp_path / "initial")),
    )
    assert len(calls) == 4 and len(paths) == 1
    recorded = json.loads(paths[0].read_text())
    assert len([e for e in recorded["events"] if e["type"] == "gameplay"]) == 2
    assert results.recording_health["status"] == "incomplete"
    coverage = recorded["api_usage_summary"]["coverage"]
    assert coverage["calls"]["stream_complete"] is False
    assert coverage["cost"]["total_usd"] is None
    assert (
        _builtin_total_cost(
            SimpleNamespace(records=[SimpleNamespace(payload=recorded, cell_id="one")])
        )[0]["status"]
        == "unavailable"
    )
    batch = json.loads(next(tmp_path.glob("**/records/batch_*.json")).read_text())
    assert batch["metadata"]["usage_coverage"]["cost"]["total_usd"] is None


def test_assembly_does_not_certify_recording_failure(tmp_path, monkeypatch):
    entrypoint = tmp_path / "assembly.py"
    entrypoint.write_text(
        """from agentdeck import Assembly,AssemblyRun,PlayerFactory,MockPlayer,AgentDeckConfig,ConclusionPolicy
from agentdeck.games.examples.hangman import HangmanGame
def create_assembly():
    return Assembly(runs=(AssemblyRun(name="local",game=HangmanGame(word_list=["CAT"]),players=(PlayerFactory(MockPlayer,{"name":"P","actions":["C","A","T"]}),),matches=1,seed=42,session=AgentDeckConfig(conclusion=ConclusionPolicy(enabled=False),log_level=None,log_file_levels=[])),))
"""
    )
    prepared = prepare_assembly(entrypoint)

    def reject(self):
        raise OSError("synthetic recording failure")

    monkeypatch.setattr(Recorder, "_flush_current_match", reject)
    with pytest.raises(AssemblyExecutionError, match="Recording delivery incomplete"):
        execute_prepared_assembly(entrypoint, prepared, output_root=tmp_path / "output")
    receipt = json.loads((tmp_path / "output" / "assembly-execution.json").read_text())
    assert receipt["complete"] is False
    assert receipt["runs"][0]["expected_matches"] == 1
    assert receipt["runs"][0]["record_count"] == 1
    partial = json.loads(next((tmp_path / "output").rglob("match_*.json")).read_text())
    assert partial["ended_at"] is None
    assert receipt["usage"]["coverage"]["cost"]["total_usd"] is None


def test_empty_inspection_is_not_proof_of_no_calls(tmp_path):
    inspected = inspect_provider_call_custody(tmp_path)
    assert inspected["usage"]["coverage"]["cost"]["total_usd"] is None
