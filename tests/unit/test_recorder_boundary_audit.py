"""Regression checks for Recorder aggregation and destination boundaries."""

import copy
import json
from pathlib import Path

import pytest

from agentdeck import FixedDamageGame, MockPlayer
from agentdeck.core.recorder import APIUsageTracker, Recorder
from agentdeck.core.types import Event


def make_recorder(tmp_path):
    recorder = Recorder(output_dir=tmp_path / "records")
    recorder.on_match_start(
        FixedDamageGame(),
        [MockPlayer("A"), MockPlayer("B")],
        match_id="safe",
        context={"batch_id": "batch"},
    )
    return recorder


@pytest.mark.parametrize(
    "field,value",
    [
        ("tokens", "10"),
        ("tokens", True),
        ("prompt_tokens", -1),
        ("completion_tokens", 1.5),
        ("cost", float("nan")),
        ("latency_ms", float("inf")),
        ("model", {"unexpected": "object"}),
        ("provider", ["unexpected"]),
        ("reasoning_usage", {"tokens": 2, "kind": "reasoning", "source": []}),
    ],
)
def test_usage_rejection_is_atomic(field, value):
    tracker = APIUsageTracker()
    tracker.record(
        {
            "tokens": 4,
            "prompt_tokens": 3,
            "completion_tokens": 1,
            "cost": 0.1,
            "latency_ms": 5,
            "model": "fixture",
        }
    )
    before = copy.deepcopy(vars(tracker))
    usage = {
        "tokens": 10,
        "prompt_tokens": 8,
        "completion_tokens": 2,
        "cost": 0.2,
        "latency_ms": 12,
        "model": "fixture",
    }
    usage[field] = value
    with pytest.raises(ValueError):
        tracker.record(usage)
    assert vars(tracker) == before


def test_invalid_semantic_usage_keeps_event_flush_and_does_not_poison_next_call(tmp_path, caplog):
    recorder = make_recorder(tmp_path)
    invalid = {
        "tokens": 10,
        "prompt_tokens": 8,
        "completion_tokens": 2,
        "cost": 0.1,
        "latency_ms": 12,
        "model": {"invalid": "object"},
    }
    event = Event(
        type="player_handshake_complete",
        data={"player": "A", "usage_info": invalid},
        context={"batch_id": "batch", "match_id": "safe"},
    )
    recorder.on_player_handshake_complete(event)
    path = Path(recorder.current_match_path)
    recorded = json.loads(path.read_text())
    assert recorded["events"][0]["data"]["usage_info"] == invalid
    assert recorded["api_usage_summary"]["total_calls"] == 0
    assert "total_tokens" not in recorded["api_usage_summary"]
    assert "total_cost" not in recorded["api_usage_summary"]
    assert recorded["api_usage_summary"]["coverage"]["calls"]["observed"] == 1
    assert recorded["api_usage_summary"]["coverage"]["cost"]["total_usd"] is None
    assert "usage" in caplog.text.lower()
    assert recorder.current_match.usage.total_calls == 0
    event.data["usage_info"] = {
        "tokens": 4,
        "prompt_tokens": 3,
        "completion_tokens": 1,
        "cost": 0,
        "latency_ms": 0,
        "model": "fixture",
    }
    recorder.on_player_handshake_complete(event)
    summary = json.loads(path.read_text())["api_usage_summary"]
    assert summary["total_calls"] == 1
    assert summary["total_tokens"] == 4
    assert summary["total_cost"] == 0


def test_unknown_usage_stays_unknown_and_zero_is_counted():
    tracker = APIUsageTracker()
    tracker.record(
        {
            "model": "fixture",
            "cost": 0,
            "tokens": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "latency_ms": 0,
        }
    )
    tracker.record({"model": None, "cost": None, "tokens": None, "latency_ms": None})
    result = tracker.summary()
    assert result["total_calls"] == 2
    assert result["total_tokens"] is None
    assert result["total_cost"] is None
    assert result["models_used"] == {"fixture": 1, "unknown": 1}


@pytest.mark.parametrize(
    "identifier", ["../escape", "x/../../escape", "ABSOLUTE_PATH", r"..\escape", "C:escape", ""]
)
@pytest.mark.parametrize("kind", ["match", "batch"])
def test_recording_identifiers_cannot_escape_output_or_mutate_active_state(
    tmp_path, identifier, kind
):
    recorder = make_recorder(tmp_path)
    if identifier == "ABSOLUTE_PATH":
        identifier = str(tmp_path / "outside")
    before = (
        recorder.current_match,
        recorder.current_match_id,
        recorder.current_match_path,
        recorder.current_batch,
    )
    files_before = sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))
    with pytest.raises(ValueError, match="identifier"):
        if kind == "match":
            recorder.on_match_start(
                FixedDamageGame(),
                [MockPlayer("A")],
                match_id=identifier,
                context={"batch_id": "batch"},
            )
        else:
            recorder.on_batch_start(identifier, FixedDamageGame(), [MockPlayer("A")], 1)
    assert (
        recorder.current_match,
        recorder.current_match_id,
        recorder.current_match_path,
        recorder.current_batch,
    ) == before
    assert sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*")) == files_before


def test_batch_end_rechecks_identifier_before_mutating_batch(tmp_path):
    recorder = Recorder(output_dir=tmp_path / "records")
    recorder.on_batch_start("safe", FixedDamageGame(), [MockPlayer("A")], 1)
    before = copy.deepcopy(recorder.current_batch)
    with pytest.raises(ValueError, match="identifier"):
        recorder.on_batch_end("x/../../escape", [])
    assert recorder.current_batch == before
    assert not (tmp_path / "escape.json").exists()
