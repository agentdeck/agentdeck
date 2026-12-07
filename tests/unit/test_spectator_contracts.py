"""
Test suite for spectator contracts (StatsTracker, TokenUsageTracker, ProgressDisplay).

Tests verify SPEC-SPECTATOR v1.0.0 invariants:
- HC1-HC4: Duck-typed handlers, read-only, quick completion
- SS1-SS4: State management and reset behavior
- EI1-EI3: Error isolation, no execution mutations
"""

from unittest.mock import MagicMock, Mock

import pytest

from agentdeck.core.types import (
    ActionResult,
    Event,
    MatchResult,
)
from agentdeck.spectators.stats import StatsTracker
from agentdeck.spectators.token_usage import TokenUsageTracker


def make_event(event_type: str, data: dict) -> Event:
    """Helper to create Event with required context."""
    return Event(
        type=event_type, data=data, context={"session_id": "test-session", "match_id": "test-match"}
    )


def make_match_result(winner=None, final_state=None) -> MatchResult:
    """Helper to create MatchResult with required fields."""
    return MatchResult(
        winner=winner, final_state=final_state or {}, events=[], seed=42, metadata={"turns": 5}
    )


class TestStatsTracker:
    """Tests for StatsTracker spectator."""

    def test_init_default_state(self):
        """StatsTracker initializes with empty state."""
        tracker = StatsTracker()

        assert tracker.total_matches == 0
        assert tracker.draws == 0
        assert len(tracker.wins) == 0
        assert len(tracker.losses) == 0
        assert len(tracker.match_durations) == 0

    def test_init_with_dialogue_tracking(self):
        """StatsTracker can be configured to track dialogue."""
        tracker = StatsTracker(track_dialogue=True)
        assert tracker.track_dialogue is True
        assert tracker.dialogue_log == []

    def test_reset_clears_all_state(self):
        """reset() clears all accumulated statistics."""
        tracker = StatsTracker()

        # Add some state
        tracker.total_matches = 5
        tracker.wins["Alice"] = 3
        tracker.losses["Bob"] = 2
        tracker.draws = 1
        tracker.match_durations.append(10.0)

        # Reset
        tracker.reset()

        # Verify cleared
        assert tracker.total_matches == 0
        assert tracker.draws == 0
        assert len(tracker.wins) == 0
        assert len(tracker.losses) == 0
        assert len(tracker.match_durations) == 0

    def test_on_match_start_records_players(self):
        """on_match_start() records player names and start time."""
        tracker = StatsTracker()

        player1 = Mock()
        player1.name = "Alice"
        player2 = Mock()
        player2.name = "Bob"

        tracker.on_match_start(game=Mock(), players=[player1, player2], match_id="test-123")

        assert tracker.current_players == ["Alice", "Bob"]
        assert tracker.current_match_start is not None

    def test_on_gameplay_tracks_canonical_action(self):
        """on_gameplay() tracks actions from canonical GameplayEventData."""
        tracker = StatsTracker()

        action = {"value": "ATTACK", "reasoning": "Test", "metadata": {}}
        event = make_event("gameplay", {"player": "Alice", "action": action})

        tracker.on_gameplay(event)

        assert tracker.total_turns["Alice"] == 1
        actions_dict = tracker.actions.as_dict()
        assert "Alice" in actions_dict
        assert actions_dict["Alice"]["ATTACK"] == 1

    def test_on_gameplay_rejects_noncanonical_action(self):
        """on_gameplay() counts malformed noncanonical actions as UNKNOWN."""
        tracker = StatsTracker()

        event = make_event("gameplay", {"player": "Bob", "action": "DEFEND"})

        tracker.on_gameplay(event)

        assert tracker.total_turns["Bob"] == 1
        assert tracker.actions.as_dict()["Bob"]["UNKNOWN"] == 1

    def test_on_gameplay_ignores_missing_player(self):
        """on_gameplay() ignores events without player."""
        tracker = StatsTracker()

        event = make_event("gameplay", {"action": "ATTACK"})  # No player

        tracker.on_gameplay(event)

        assert len(tracker.total_turns) == 0

    def test_on_match_end_tracks_winner(self):
        """on_match_end() tracks wins and losses correctly."""
        tracker = StatsTracker()
        tracker.current_players = ["Alice", "Bob"]
        tracker.current_match_start = 0  # Set start time

        result = make_match_result(winner="Alice", final_state={"health": {"Alice": 50, "Bob": 0}})

        tracker.on_match_end(result)

        assert tracker.total_matches == 1
        assert tracker.wins["Alice"] == 1
        assert tracker.losses["Bob"] == 1
        assert tracker.draws == 0

    def test_on_match_end_tracks_draw(self):
        """on_match_end() tracks draws when no winner."""
        tracker = StatsTracker()
        tracker.current_players = ["Alice", "Bob"]
        tracker.current_match_start = 0

        result = make_match_result(winner=None, final_state={})

        tracker.on_match_end(result)

        assert tracker.total_matches == 1
        assert tracker.draws == 1
        assert tracker.wins["Alice"] == 0
        assert tracker.wins["Bob"] == 0

    def test_get_win_rate_calculation(self):
        """get_win_rate() calculates correctly."""
        tracker = StatsTracker()
        tracker.wins["Alice"] = 7
        tracker.losses["Alice"] = 3

        rate = tracker.get_win_rate("Alice")

        assert rate == 0.7

    def test_get_win_rate_zero_games(self):
        """get_win_rate() returns 0.0 for unknown player."""
        tracker = StatsTracker()

        rate = tracker.get_win_rate("Unknown")

        assert rate == 0.0

    def test_get_stats_comprehensive(self):
        """get_stats() returns comprehensive statistics."""
        tracker = StatsTracker()
        tracker.total_matches = 10
        tracker.draws = 2
        tracker.wins["Alice"] = 5
        tracker.losses["Alice"] = 3
        tracker.total_turns["Alice"] = 25
        tracker.match_durations = [1.0, 2.0, 3.0]

        stats = tracker.get_stats()

        assert stats["total_matches"] == 10
        assert stats["draws"] == 2
        assert "Alice" in stats["players"]
        assert stats["players"]["Alice"]["wins"] == 5
        assert stats["players"]["Alice"]["losses"] == 3
        assert stats["players"]["Alice"]["win_rate"] == 0.625
        assert "avg_match_duration" in stats

    def test_summaries_returns_get_stats(self):
        """summaries() returns same data as get_stats()."""
        tracker = StatsTracker()
        tracker.total_matches = 5

        assert tracker.summaries() == tracker.get_stats()

    def test_on_dialogue_turn_when_disabled(self):
        """on_dialogue_turn() does nothing when tracking disabled."""
        tracker = StatsTracker(track_dialogue=False)

        tracker.on_dialogue_turn(player="Alice", prompt="Test prompt", response="Test response")

        assert len(tracker.dialogue_log) == 0

    def test_on_dialogue_turn_when_enabled(self):
        """on_dialogue_turn() logs dialogue when enabled."""
        tracker = StatsTracker(track_dialogue=True)

        tracker.on_dialogue_turn(
            player="Alice",
            prompt="Test prompt",
            response="Test response",
            metadata={"model": "gpt-4"},
        )

        assert len(tracker.dialogue_log) == 1
        assert tracker.dialogue_log[0]["player"] == "Alice"
        assert tracker.dialogue_log[0]["prompt"] == "Test prompt"

    def test_print_summary_with_logger(self):
        """print_summary() uses logger when available."""
        logger = MagicMock()
        tracker = StatsTracker(logger=logger)
        tracker.total_matches = 1
        tracker.wins["Alice"] = 1
        tracker.total_turns["Alice"] = 5

        tracker.print_summary(use_logger=True)

        assert logger.info.called

    def test_log_summary_uses_logger(self):
        """log_summary() is alias for print_summary with logger."""
        logger = MagicMock()
        tracker = StatsTracker(logger=logger)
        tracker.total_matches = 1

        tracker.log_summary()

        assert logger.info.called


class TestTokenUsageTracker:
    """Tests for TokenUsageTracker spectator."""

    def test_init_default_state(self):
        """TokenUsageTracker initializes with zero counters."""
        tracker = TokenUsageTracker()

        assert tracker.total_tokens == 0
        assert tracker.total_cost == 0.0
        assert tracker.total_calls == 0
        assert len(tracker.player_tokens) == 0

    def test_on_batch_start_resets_state(self):
        """on_batch_start() resets all counters (SS3)."""
        tracker = TokenUsageTracker()

        # Add some state
        tracker.total_tokens = 1000
        tracker.total_cost = 0.01
        tracker.total_calls = 5
        tracker.player_tokens["Alice"]["total_tokens"] = 500

        # Reset via batch start
        tracker.on_batch_start(batch_id="test-batch", game=Mock(), players=[], matches=10)

        # Verify reset
        assert tracker.total_tokens == 0
        assert tracker.total_cost == 0.0
        assert tracker.total_calls == 0
        assert len(tracker.player_tokens) == 0

    def test_on_gameplay_extracts_usage_info(self):
        """on_gameplay() extracts tokens from canonical interaction.usage_info."""
        tracker = TokenUsageTracker()

        event = make_event(
            "gameplay",
            {
                "player": "Alice",
                "action": {"value": "ATTACK", "reasoning": None, "metadata": {}},
                "interaction": {
                    "usage_info": {
                        "prompt_tokens": 100,
                        "completion_tokens": 50,
                        "tokens": 150,
                        "cost": 0.001,
                        "model": "gpt-4o-mini",
                    }
                },
            },
        )

        tracker.on_gameplay(event)

        assert tracker.total_tokens == 150
        assert tracker.total_prompt_tokens == 100
        assert tracker.total_completion_tokens == 50
        assert tracker.total_cost == 0.001
        assert tracker.total_calls == 1
        assert tracker.player_tokens["Alice"]["total_tokens"] == 150
        assert "gpt-4o-mini" in tracker.model_usage

    def test_on_gameplay_extracts_input_output_token_names(self):
        """on_gameplay() normalizes provider input/output token names."""
        tracker = TokenUsageTracker()

        event = make_event(
            "gameplay",
            {
                "player": "Bob",
                "action": {"value": "ATTACK", "reasoning": None, "metadata": {}},
                "interaction": {
                    "usage_info": {
                        "input_tokens": 80,
                        "output_tokens": 40,
                        "cost": 0.0005,
                        "model": "gpt-3.5-turbo",
                    }
                },
            },
        )

        tracker.on_gameplay(event)

        assert tracker.total_tokens == 120
        assert tracker.player_tokens["Bob"]["total_tokens"] == 120

    def test_on_gameplay_handles_canonical_dict_action(self):
        """on_gameplay() handles canonical dict action format."""
        tracker = TokenUsageTracker()

        event = make_event(
            "gameplay",
            {
                "player": "Alice",
                "action": {"value": "ATTACK", "reasoning": None, "metadata": {}},
                "interaction": {"usage_info": {"tokens": 100, "cost": 0.001, "model": "test"}},
            },
        )

        tracker.on_gameplay(event)

        assert tracker.total_tokens == 100

    def test_on_lifecycle_extracts_top_level_usage(self):
        """Lifecycle events use top-level usage_info."""
        tracker = TokenUsageTracker()

        event = make_event(
            "player_handshake_complete",
            {
                "player": "Alice",
                "usage_info": {
                    "prompt_tokens": 90,
                    "completion_tokens": 10,
                    "tokens": 100,
                    "cost": 0.001,
                    "model": "gpt-4o-mini",
                },
            },
        )

        tracker.on_player_handshake_complete(event)

        assert tracker.total_calls == 1
        assert tracker.total_tokens == 100
        assert tracker.player_tokens["Alice"]["total_tokens"] == 100

    def test_on_gameplay_ignores_top_level_usage_info(self):
        """Gameplay usage must live under interaction.usage_info."""
        tracker = TokenUsageTracker()

        event = make_event(
            "gameplay",
            {
                "player": "Bob",
                "action": {"value": "ATTACK", "reasoning": None, "metadata": {}},
                "usage_info": {
                    "prompt_tokens": 80,
                    "completion_tokens": 20,
                    "total_tokens": 100,
                    "cost": 0.0005,
                    "model": "gpt-4o-mini",
                    "call_id": "call-1",
                },
            },
        )

        tracker.on_gameplay(event)

        assert tracker.total_calls == 0
        assert tracker.total_tokens == 0

    def test_handshake_complete_counts_usage(self):
        """Handshake usage should be counted as a real provider call."""
        tracker = TokenUsageTracker()

        event = make_event(
            "player_handshake_complete",
            {
                "player": "Alice",
                "usage_info": {
                    "prompt_tokens": 100,
                    "completion_tokens": 2,
                    "tokens": 102,
                    "cost": 0.0001,
                    "model": "gpt-4o-mini",
                    "call_id": "hs-1",
                },
            },
        )

        tracker.on_player_handshake_complete(event)

        assert tracker.total_calls == 1
        assert tracker.total_tokens == 102
        assert tracker.player_tokens["Alice"]["total_tokens"] == 102

    def test_player_conclusion_counts_usage(self):
        """Conclusion usage should be counted in the final summary."""
        tracker = TokenUsageTracker()

        event = make_event(
            "player_conclusion",
            {
                "player": "Bob",
                "usage_info": {
                    "prompt_tokens": 70,
                    "completion_tokens": 15,
                    "tokens": 85,
                    "cost": 0.0002,
                    "model": "gpt-4o-mini",
                    "call_id": "c-1",
                },
            },
        )

        tracker.on_player_conclusion(event)

        assert tracker.total_calls == 1
        assert tracker.total_tokens == 85
        assert tracker.player_tokens["Bob"]["total_tokens"] == 85

    def test_deduplicates_same_call_id_across_events(self):
        """Repeated events for the same call_id should only count once."""
        tracker = TokenUsageTracker()

        usage = {
            "prompt_tokens": 60,
            "completion_tokens": 10,
            "tokens": 70,
            "cost": 0.0001,
            "model": "gpt-4o-mini",
            "call_id": "same-call",
        }

        tracker.on_player_handshake_complete(
            make_event("player_handshake_complete", {"player": "Alice", "usage_info": usage})
        )
        tracker.on_player_handshake_complete(
            make_event("player_handshake_complete", {"player": "Alice", "usage_info": usage})
        )

        assert tracker.total_calls == 1
        assert tracker.total_tokens == 70

    def test_on_gameplay_ignores_zero_tokens(self):
        """on_gameplay() ignores events with no tokens."""
        tracker = TokenUsageTracker()

        action = ActionResult(action="ATTACK", metadata={})
        event = make_event("gameplay", {"player": "Alice", "action": action})

        tracker.on_gameplay(event)

        assert tracker.total_calls == 0

    def test_on_gameplay_ignores_missing_player(self):
        """on_gameplay() ignores events without player."""
        tracker = TokenUsageTracker()

        event = make_event("gameplay", {"action": ActionResult(action="ATTACK")})

        tracker.on_gameplay(event)

        assert tracker.total_calls == 0

    def test_on_gameplay_handles_errors_silently(self):
        """on_gameplay() handles errors without raising (EI1)."""
        tracker = TokenUsageTracker()

        # Malformed event - data is None which will cause error
        event = Event(type="gameplay", data=None, context={"session_id": "test"})

        # Should not raise
        tracker.on_gameplay(event)

        assert tracker.total_calls == 0

    def test_on_batch_end_logs_summary(self):
        """on_batch_end() logs summary when calls exist."""
        logger = MagicMock()
        tracker = TokenUsageTracker(logger=logger)
        tracker.on_gameplay(
            make_event(
                "gameplay",
                {
                    "player": "Alice",
                    "interaction": {"usage_info": {"call_id": "observed-without-usage"}},
                },
            )
        )

        tracker.on_batch_end(batch_id="test-batch-123", results=[])

        assert logger.info.called
        output = "\n".join(str(call.args[0]) for call in logger.info.call_args_list)
        assert "Observed logical API calls: 1" in output
        assert "Token coverage complete: False" in output

    def test_on_batch_end_skips_when_no_calls(self):
        """on_batch_end() skips logging when no calls tracked."""
        logger = MagicMock()
        tracker = TokenUsageTracker(logger=logger)

        tracker.on_batch_end(batch_id="test-batch", results=[])

        assert not logger.info.called

    def test_get_summary_structure(self):
        """get_summary() returns properly structured data."""
        tracker = TokenUsageTracker()
        for index in range(10):
            tracker.on_gameplay(
                make_event(
                    "gameplay",
                    {
                        "player": "Alice" if index < 5 else "Bob",
                        "interaction": {
                            "usage_info": {
                                "call_id": f"call-{index}",
                                "prompt_tokens": 80,
                                "completion_tokens": 20,
                                "tokens": 100,
                                "cost": 0.001,
                                "model": "gpt-4",
                            }
                        },
                    },
                )
            )

        summary = tracker.get_summary()

        assert summary["total"]["calls"] == 10
        assert summary["total"]["total_tokens"] == 1000
        assert summary["total"]["cost"] == pytest.approx(0.01)
        assert "Alice" in summary["per_player"]
        assert "gpt-4" in summary["per_model"]
        # Legacy numeric observations alone do not certify pricing completeness.
        assert summary["coverage"]["cost"]["complete"] is False

    def test_reasoning_usage_summary_is_coverage_aware_by_provider_model(self):
        tracker = TokenUsageTracker()
        events = [
            make_event(
                "gameplay",
                {
                    "player": "Alice",
                    "action": {"value": "ATTACK", "reasoning": None, "metadata": {}},
                    "interaction": {
                        "usage_info": {
                            "prompt_tokens": 20,
                            "completion_tokens": 10,
                            "tokens": 30,
                            "provider": "anthropic",
                            "model": "claude-sonnet-5",
                            "call_id": "call-1",
                            "reasoning_usage": {
                                "tokens": 7,
                                "kind": "thinking",
                                "source": (
                                    "anthropic.messages.usage.output_tokens_details."
                                    "thinking_tokens"
                                ),
                            },
                        }
                    },
                },
            ),
            make_event(
                "gameplay",
                {
                    "player": "Alice",
                    "action": {"value": "ATTACK", "reasoning": None, "metadata": {}},
                    "interaction": {
                        "usage_info": {
                            "prompt_tokens": 18,
                            "completion_tokens": 4,
                            "tokens": 22,
                            "provider": "anthropic",
                            "model": "claude-sonnet-5",
                            "call_id": "call-2",
                        }
                    },
                },
            ),
        ]

        for event in events:
            tracker.on_gameplay(event)

        reasoning = tracker.get_summary()["reasoning_usage"]
        group = reasoning["by_provider_model"]["anthropic/claude-sonnet-5"]
        assert reasoning["reported_tokens"] == 7
        assert reasoning["reported_calls"] == 1
        assert reasoning["total_calls"] == 2
        assert reasoning["coverage_complete"] is False
        assert group["reported_calls"] == 1
        assert group["total_calls"] == 2
        assert group["coverage_complete"] is False

    def test_reasoning_usage_is_absent_when_no_call_reports_it(self):
        tracker = TokenUsageTracker()
        tracker.on_gameplay(
            make_event(
                "gameplay",
                {
                    "player": "Alice",
                    "action": {"value": "ATTACK", "reasoning": None, "metadata": {}},
                    "interaction": {
                        "usage_info": {
                            "prompt_tokens": 8,
                            "completion_tokens": 2,
                            "tokens": 10,
                            "provider": "openai",
                            "model": "gpt-4o-mini",
                        }
                    },
                },
            )
        )

        assert "reasoning_usage" not in tracker.get_summary()

    def test_get_average_cost_per_match(self):
        """get_average_cost_per_match() calculates correctly."""
        tracker = TokenUsageTracker()
        tracker.total_cost = 0.10

        avg = tracker.get_average_cost_per_match(10)

        assert avg == 0.01

    def test_get_average_cost_per_match_zero_matches(self):
        """get_average_cost_per_match() handles zero matches."""
        tracker = TokenUsageTracker()
        tracker.total_cost = 0.10

        avg = tracker.get_average_cost_per_match(0)

        assert avg == 0.0

    def test_multiple_gameplay_events_accumulate(self):
        """Multiple gameplay events accumulate correctly."""
        tracker = TokenUsageTracker()

        for i in range(3):
            event = make_event(
                "gameplay",
                {
                    "player": "Alice",
                    "action": {"value": "ATTACK", "reasoning": None, "metadata": {}},
                    "interaction": {
                        "usage_info": {"tokens": 100, "cost": 0.001, "model": "gpt-4o-mini"}
                    },
                },
            )
            tracker.on_gameplay(event)

        assert tracker.total_calls == 3
        assert tracker.total_tokens == 300
        assert tracker.total_cost == 0.003


class TestSpectatorUtils:
    """Tests for spectator utility classes."""

    def test_counter_map_operations(self):
        """CounterMap increments and retrieves correctly."""
        from agentdeck.spectators.utils import CounterMap

        counter = CounterMap()
        counter.increment("Alice", "ATTACK")
        counter.increment("Alice", "ATTACK")
        counter.increment("Alice", "DEFEND")

        data = counter.as_dict()
        assert data["Alice"]["ATTACK"] == 2
        assert data["Alice"]["DEFEND"] == 1

    def test_duration_tracker_operations(self):
        """DurationTracker records and averages correctly."""
        from agentdeck.spectators.utils import DurationTracker

        tracker = DurationTracker()
        tracker.record("Alice", 1.0)
        tracker.record("Alice", 2.0)
        tracker.record("Alice", 3.0)

        assert tracker.average("Alice") == 2.0
        assert tracker.values("Alice") == [1.0, 2.0, 3.0]

    def test_duration_tracker_unknown_player(self):
        """DurationTracker handles unknown player gracefully."""
        from agentdeck.spectators.utils import DurationTracker

        tracker = DurationTracker()

        assert tracker.average("Unknown") == 0.0
        assert tracker.values("Unknown") == []
