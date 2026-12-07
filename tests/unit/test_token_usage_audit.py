"""Coverage and uncertainty regressions for the public usage spectator."""

from unittest.mock import Mock

import pytest

from agentdeck.core.types import Event
from agentdeck.spectators.token_usage import TokenUsageTracker


def usage_event(usage):
    return Event(
        type="gameplay", data={"player": "Probe", "interaction": {"usage_info": usage}}, context={}
    )


def test_uc7_uc9_zero_usage_call_remains_in_reasoning_coverage():
    tracker = TokenUsageTracker()
    common = {
        "tokens": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cost": 0.0,
        "provider": "fixture",
        "model": "model",
    }
    tracker.on_gameplay(
        usage_event(
            {
                **common,
                "call_id": "reported",
                "reasoning_usage": {
                    "tokens": 0,
                    "kind": "thinking",
                    "source": "fixture.thinking",
                },
            }
        )
    )
    tracker.on_gameplay(usage_event({**common, "call_id": "missing"}))
    summary = tracker.get_summary()
    assert summary["total"]["calls"] == 2
    assert summary["total"]["cost"] == 0
    assert summary["reasoning_usage"]["reported_calls"] == 1
    assert summary["reasoning_usage"]["total_calls"] == 2
    assert summary["reasoning_usage"]["coverage_complete"] is False
    group = summary["reasoning_usage"]["by_provider_model"]["fixture/model"]
    assert group["reported_tokens"] == 0 and group["total_calls"] == 2


def test_existing_unknown_usage_does_not_become_zero_in_tracker_or_logs():
    logger = Mock()
    tracker = TokenUsageTracker(logger=logger)
    tracker.on_gameplay(usage_event({"call_id": "unknown", "model": "model", "cost": None}))
    tracker.on_gameplay(
        usage_event(
            {
                "call_id": "known",
                "model": "model",
                "tokens": 2,
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "cost": 0.1,
            }
        )
    )
    summary = tracker.get_summary()
    assert summary["total"]["calls"] == 2
    assert summary["total"]["cost"] is None
    assert summary["total"]["total_tokens"] is None
    assert summary["per_player"]["Probe"]["cost"] is None
    assert summary["per_model"]["model"]["cost"] is None
    assert tracker.get_average_cost_per_match(2) is None
    tracker.on_batch_end(batch_id="batch", results=[])
    logged = "\n".join(str(call.args[0]) for call in logger.info.call_args_list)
    assert "unknown" in logged
    logger.warning.assert_not_called()
    tracker.on_batch_start(batch_id="new", game=None, players=[], matches=1)
    assert tracker.get_summary()["total"]["cost"] == 0
    assert tracker.get_summary()["total"]["calls"] == 0


@pytest.mark.parametrize("bad", ["invalid", True, -1, float("nan"), float("inf")])
def test_malformed_usage_is_logged_without_partial_counter_mutation(bad):
    logger = Mock()
    tracker = TokenUsageTracker(logger=logger)
    tracker.on_gameplay(usage_event({"call_id": "same", "tokens": bad, "cost": 0.1}))
    logger.warning.assert_called_once()
    assert tracker.total_calls == 0
    tracker.on_gameplay(usage_event({"call_id": "same", "tokens": 1, "cost": 0.1}))
    assert tracker.total_calls == 1
    assert tracker.total_tokens == 1


@pytest.mark.parametrize("field", ["model", "provider", "provider_model", "call_id", "player"])
def test_malformed_identity_is_logged_before_counter_mutation(field):
    logger = Mock()
    tracker = TokenUsageTracker(logger=logger)
    usage = {"call_id": "same", "model": "model", "tokens": 1, "cost": 0.1}
    event = usage_event(usage)
    if field == "player":
        event.data["player"] = ["invalid"]
    else:
        usage[field] = ["invalid"]
    tracker.on_gameplay(event)
    logger.warning.assert_called_once()
    assert tracker.total_calls == 0
    assert tracker.total_tokens == 0
    assert tracker.total_cost == 0
    assert not tracker._seen_call_ids
