"""Approved collision and unknown-cost contract regressions."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from agentdeck import AgentDeck, AgentDeckConfig, FixedDamageGame, MockPlayer, Recorder
from agentdeck.core.recorder import APIUsageTracker
from agentdeck.core.types import Event, MatchResult


def start(recorder, match_id="match"):
    recorder.on_match_start(
        FixedDamageGame(),
        [MockPlayer("A"), MockPlayer("B")],
        match_id,
        context={"match_id": match_id, "batch_id": "batch"},
    )


def end(recorder, match_id="match", metadata=None):
    recorder.on_match_end(
        MatchResult("A", {"completed": True}, [], seed=1, metadata=metadata or {}),
        context={"match_id": match_id, "batch_id": "batch"},
    )


@pytest.mark.parametrize("interrupt", [False, True])
def test_replay_collision_preserves_original_before_any_callback(tmp_path, interrupt):
    observer = Recorder(tmp_path / "observed")
    config = AgentDeckConfig(
        run_dir=str(tmp_path / "runs"), max_turns=1, monitors=[], log_level=None, log_file_levels=[]
    )
    callbacks = []

    class Capture:
        def on_match_start(self, **kwargs):
            callbacks.append("started")
            if interrupt:
                raise KeyboardInterrupt()

    with AgentDeck(session=config, spectators=[observer]) as deck:
        deck.play([MockPlayer("A"), MockPlayer("B")], game=FixedDamageGame(), matches=1)
        path = next((tmp_path / "observed").glob("match_*.json"))
        before = path.read_bytes()
        with pytest.raises(FileExistsError):
            deck.replay(path=path, spectators=[Capture()], speed=0)
        assert path.read_bytes() == before
        assert callbacks == []
        assert observer._pending_events == []


def test_collision_does_not_buffer_events_into_next_match(tmp_path):
    recorder = Recorder(tmp_path)
    start(recorder)
    end(recorder)
    original = (tmp_path / "match.json").read_bytes()
    with pytest.raises(FileExistsError):
        start(recorder)
    event = Event(
        "player_handshake_complete",
        {"player": "A", "usage_info": {"cost": 9}},
        {"match_id": "match", "batch_id": "batch"},
    )
    recorder.on_player_handshake_start(event)
    recorder.on_player_handshake_complete(event)
    recorder.on_player_handshake_abort(event)
    end(recorder)
    start(recorder, "fresh")
    end(recorder, "fresh")
    fresh = json.loads((tmp_path / "fresh.json").read_text())
    assert fresh["events"] == []
    assert fresh["api_usage_summary"]["total_calls"] == 0
    assert fresh["api_usage_summary"]["coverage"]["calls"]["observed"] == 0
    assert fresh["api_usage_summary"]["coverage"]["cost"]["known_subtotal_usd"] == 0
    assert (tmp_path / "match.json").read_bytes() == original


def test_fresh_replay_destination_and_progressive_writes_still_work(tmp_path):
    recorder = Recorder(tmp_path / "source")
    start(recorder)
    path = tmp_path / "source" / "match.json"
    before = path.read_bytes()
    recorder.on_player_handshake_complete(
        Event(
            "player_handshake_complete",
            {"player": "A", "response_text": "READY"},
            {"match_id": "match", "batch_id": "batch"},
        )
    )
    assert path.read_bytes() != before
    end(recorder)
    source = path.read_bytes()
    from agentdeck.core.replay import ReplayEngine

    ReplayEngine(Recorder.load_match(path)).replay([Recorder(tmp_path / "derived")], speed=0)
    derived = Recorder.load_match(tmp_path / "derived" / "match.json")
    completed = [e for e in derived["events"] if e["type"] == "player_handshake_complete"]
    assert completed[0]["data"]["response_text"] == "READY"
    assert derived["final_state"] == json.loads(source)["final_state"]
    assert path.read_bytes() == source


def test_batch_collisions_and_mismatched_end_never_replace_existing(tmp_path, monkeypatch):
    recorder = Recorder(tmp_path)
    args = ("batch", FixedDamageGame(), [MockPlayer("A"), MockPlayer("B")], 1)
    recorder.on_batch_start(*args)
    with pytest.raises(ValueError, match="batch"):
        recorder.on_batch_end("other", [])
    assert not (tmp_path / "batch_other.json").exists()
    recorder.on_batch_end("batch", [])
    before = (tmp_path / "batch_batch.json").read_bytes()
    with pytest.raises(FileExistsError):
        recorder.on_batch_start(*args)
    recorder.on_batch_end("batch", [])
    assert (tmp_path / "batch_batch.json").read_bytes() == before
    target = tmp_path / "batch_fresh.json"
    original_write = recorder._atomic_write

    def competing_publish(path, payload, *, overwrite=True):
        if Path(path) == target and not overwrite:
            target.write_text('{"external":true}')
        return original_write(path, payload, overwrite=overwrite)

    monkeypatch.setattr(recorder, "_atomic_write", competing_publish)
    with pytest.raises(FileExistsError):
        recorder.on_batch_start("fresh", *args[1:])
    recorder.on_batch_end("fresh", [])
    assert recorder.current_batch is None
    assert target.read_text() == '{"external":true}'


def test_two_initial_publishers_leave_one_complete_record(tmp_path):
    barrier = Barrier(2)
    recorders = [Recorder(tmp_path), Recorder(tmp_path)]
    for recorder in recorders:
        original = recorder._atomic_write

        def synchronized(path, payload, *, overwrite=True, original=original):
            if not overwrite:
                barrier.wait(timeout=10)
            return original(path, payload, overwrite=overwrite)

        recorder._atomic_write = synchronized

    def publish(recorder):
        try:
            start(recorder)
            return True
        except FileExistsError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(publish, recorders))
    assert sorted(outcomes) == [False, True]
    winner, loser = recorders[outcomes.index(True)], recorders[outcomes.index(False)]
    end(winner)
    before = (tmp_path / "match.json").read_bytes()
    loser.on_player_handshake_complete(Event("player_handshake_complete", {"player": "B"}, {}))
    end(loser)
    assert (tmp_path / "match.json").read_bytes() == before
    assert json.loads(before)["final_state"] == {"completed": True}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["match.json"]


def test_record_usage_keeps_known_subtotal_through_unknown(tmp_path):
    recorder = Recorder(tmp_path)
    start(recorder)
    for cost in (0.2, None, 0.3):
        recorder.on_player_handshake_complete(
            Event(
                "player_handshake_complete",
                {"player": "A", "usage_info": {"cost": cost, "tokens": 3, "model": "fixture"}},
                {"match_id": "match", "batch_id": "batch"},
            )
        )
    end(
        recorder,
        metadata={
            "player_costs": {"A": None, "B": 0.0},
            "player_known_costs": {"A": 0.5, "B": 0.0},
            "cost": None,
            "known_cost_usd": 0.5,
        },
    )
    record = Recorder.load_match(tmp_path / "match.json")
    assert record["api_usage_summary"]["total_cost"] is None
    assert record["api_usage_summary"]["known_total_cost"] == pytest.approx(0.5)
    summaries = {p["name"]: p for p in record["metadata"]["player_summaries"]}
    assert summaries["A"]["total_cost"] is None
    assert summaries["A"]["known_total_cost"] == pytest.approx(0.5)
    assert summaries["B"]["total_cost"] == 0.0


def test_known_zero_cost_is_not_unknown():
    tracker = APIUsageTracker()
    tracker.record({"cost": 0.0, "tokens": 0})
    assert tracker.summary()["total_cost"] == 0.0
    assert tracker.summary()["known_total_cost"] == 0.0


def test_rejected_batch_cannot_contaminate_later_pre_match_buffer(tmp_path):
    recorder = Recorder(tmp_path)
    (tmp_path / "batch_taken.json").write_text('{"preserve":true}')
    game, players = FixedDamageGame(), [MockPlayer("A"), MockPlayer("B")]
    with pytest.raises(FileExistsError):
        recorder.on_batch_start("taken", game, players, 1)
    recorder.on_player_handshake_complete(
        Event(
            "player_handshake_complete",
            {"player": "A", "usage_info": {"cost": 9}},
            {"batch_id": "taken"},
        )
    )
    recorder.on_batch_start("fresh", game, players, 1)
    recorder.on_player_handshake_complete(
        Event(
            "player_handshake_complete",
            {"player": "A", "usage_info": {"cost": 0}},
            {"batch_id": "fresh"},
        )
    )
    recorder.on_match_start(game, players, "fresh-match", context={"batch_id": "fresh"})
    end(recorder, "fresh-match")
    record = Recorder.load_match(tmp_path / "fresh-match.json")
    assert len(record["events"]) == 1
    assert record["events"][0]["context"]["batch_id"] == "fresh"
    assert record["api_usage_summary"]["total_cost"] == 0


def test_uncertain_attempt_keeps_record_response_subtotal_without_claiming_total(tmp_path):
    recorder = Recorder(tmp_path)
    start(recorder)
    recorder.on_player_handshake_complete(
        Event(
            "player_handshake_complete",
            {"player": "A", "usage_info": {"cost": 0.2, "tokens": 3}},
            {"match_id": "match", "batch_id": "batch"},
        )
    )
    end(recorder, metadata={"cost": None, "known_cost_usd": 0.2})
    summary = Recorder.load_match(tmp_path / "match.json")["api_usage_summary"]
    assert summary["total_cost"] is None
    assert summary["known_total_cost"] == 0.2
    assert summary["total_calls"] == 1
    assert summary["total_tokens"] == 3
