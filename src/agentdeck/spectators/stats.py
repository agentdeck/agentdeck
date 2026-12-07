"""Statistics tracker spectator for AgentDeck."""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any, Dict, List, Optional

from ..core.base.spectator import Spectator
from ..core.types import Event, EventContext, MatchResult
from ..utils.outcome import has_team_result_scope
from .utils import CounterMap, DurationTracker


class StatsTracker(Spectator):
    """Tracks match, turn, and dialogue statistics for experiments."""

    def __init__(self, *, logger: Any = None, track_dialogue: bool = False) -> None:
        super().__init__(logger=logger)
        self.track_dialogue = track_dialogue
        self.actions = CounterMap()
        self.turn_durations = DurationTracker()
        self.reset()

    def reset(self):
        """Reset all statistics."""
        self.total_matches = 0
        self.wins = defaultdict(int)
        self.losses = defaultdict(int)
        self.draws = 0
        self.incomplete_matches = 0
        self.no_winner_matches = 0
        self.team_matches = 0
        self.team_outcome_counts: Dict[str, Dict[str, int]] = {}
        self._team_players = set()
        self._individual_players = set()
        self.decision_count = 0
        self.observed_phase_count = 0
        self.resolved_phase_count = 0
        self.skipped_decision_count = 0
        self._observed_phase_indexes = set()

        self.total_turns = defaultdict(int)

        self.match_durations = []

        self.current_match_start = None
        self.current_turn_start = None
        self.current_players = []
        self.dialogue_log: List[Dict[str, Any]] = []
        self.actions.clear()
        self.turn_durations.clear()

    def on_match_start(
        self, game, players, match_id=None, context: Optional[EventContext] = None, **kwargs
    ):
        """Track match start."""
        self.current_match_start = (context or {}).get("timestamp", time.time())
        self.current_turn_start = None  # Reset turn timing for new match
        self.current_players = [p.name for p in players]
        self._observed_phase_indexes = set()

    def on_gameplay(self, event: Event) -> None:
        """Track gameplay statistics."""
        data = event.data
        self.decision_count += 1
        collected = data.get("step_kind") == "decision"
        if collected and data["phase_index"] not in self._observed_phase_indexes:
            self._observed_phase_indexes.add(data["phase_index"])
            self.observed_phase_count += 1
        player = data.get("player")
        if player is None:
            return

        action_obj = data.get("action")
        if isinstance(action_obj, dict):
            action_record = str(action_obj.get("value", "UNKNOWN"))
        else:
            action_record = "UNKNOWN"

        if collected and data.get("decision_status") == "skipped":
            self.skipped_decision_count += 1
        else:
            self.actions.increment(player, action_record)
        self.total_turns[player] += 1

        turn_time = (data.get("turn_context") or {}).get("duration", event.duration)
        if isinstance(turn_time, (int, float)) and not isinstance(turn_time, bool):
            self.turn_durations.record(player, float(turn_time))

    def on_phase_resolved(self, event: Event) -> None:
        """Count the joint transition without attributing another Player action."""
        self.resolved_phase_count += 1

    def on_match_end(self, result: MatchResult, context: Optional[EventContext] = None):
        """Track match end statistics."""
        self.total_matches += 1

        # Track winner/loser
        incomplete = result.metadata.get("outcome") in {
            "aborted",
            "unavailable",
            "execution_error",
            "incomplete",
        }
        if incomplete:
            self.incomplete_matches += 1
        team_outcomes = result.team_outcomes
        if has_team_result_scope(result):
            self.team_matches += 1
            self._team_players.update(self.current_players)
            for team_id, outcome in team_outcomes.items():
                counts = self.team_outcome_counts.setdefault(team_id, {})
                counts[outcome] = counts.get(outcome, 0) + 1
            if not team_outcomes and not incomplete:
                self.no_winner_matches += 1
        else:
            self._individual_players.update(self.current_players)
            if result.winner:
                self.wins[result.winner] += 1
                for player in self.current_players:
                    if player != result.winner:
                        self.losses[player] += 1
            elif result.metadata.get("outcome") in {"completed", "truncated"}:
                self.no_winner_matches += 1
            elif not incomplete:
                self.draws += 1

        # Track match duration
        duration = result.metadata.get("duration_seconds", result.metadata.get("duration"))
        timestamp = (context or {}).get("timestamp")
        if duration is None and self.current_match_start is not None and timestamp is not None:
            duration = timestamp - self.current_match_start
        if isinstance(duration, (int, float)) and duration >= 0:
            self.match_durations.append(duration)

    def on_dialogue_turn(
        self,
        player: str,
        prompt: str,
        response: str,
        metadata: Optional[Dict[str, Any]] = None,
        turn_context: Optional[Dict[str, Any]] = None,
        context: Optional[EventContext] = None,
        **_: Any,
    ):
        if not self.track_dialogue:
            return

        spectator_context = self.context_from(context)
        self.dialogue_log.append(
            {
                "player": player,
                "prompt": prompt,
                "response": response,
                "metadata": metadata or {},
                "context": spectator_context,
                "turn_context": turn_context,
            }
        )

    def get_win_rate(self, player: str) -> Optional[float]:
        """Get win rate for a player."""
        if player in self._team_players and player not in self._individual_players:
            return None
        total = self.wins[player] + self.losses[player]
        if total == 0:
            return 0.0
        return self.wins[player] / total

    def get_stats(self) -> Dict[str, Any]:
        """Get statistics; phase counts cover explicitly tagged simultaneous facts."""
        stats = {
            "total_matches": self.total_matches,
            "draws": self.draws,
            "incomplete_matches": self.incomplete_matches,
            "no_winner_matches": self.no_winner_matches,
            "team_matches": self.team_matches,
            "teams": {team: dict(counts) for team, counts in self.team_outcome_counts.items()},
            "decision_count": self.decision_count,
            "observed_phase_count": self.observed_phase_count,
            "resolved_phase_count": self.resolved_phase_count,
            "skipped_decision_count": self.skipped_decision_count,
            "players": {},
        }

        # Compile per-player statistics
        # Include total_turns to capture players from drawn matches
        all_players = (
            set(self.wins.keys())
            | set(self.losses.keys())
            | set(self.total_turns.keys())
            | self._team_players
        )

        for player in all_players:
            player_stats = {
                "wins": self.wins[player],
                "losses": self.losses[player],
                "win_rate": self.get_win_rate(player),
                "total_turns": self.total_turns[player],
                "actions": self.actions.as_dict().get(player, {}),
                "avg_turn_time": self.turn_durations.average(player),
                "turn_durations": self.turn_durations.values(player),
            }
            stats["players"][player] = player_stats

        # Add timing statistics
        if self.match_durations:
            stats["avg_match_duration"] = sum(self.match_durations) / len(self.match_durations)
            stats["total_time"] = sum(self.match_durations)

        if self.track_dialogue:
            stats["dialogue_turns"] = len(self.dialogue_log)

        return stats

    def summaries(self) -> Dict[str, Any]:
        """Structured summary hook used by automation and tests."""
        return self.get_stats()

    def print_summary(self, use_logger: bool = True):
        """
        Print a formatted summary of statistics.

        Args:
            use_logger: If True, use logger. If False, print to stdout.
                       Allows explicit choice for when output is desired.
        """
        stats = self.get_stats()

        # Choose output method
        output = (
            self.logger.info
            if (use_logger and self.logger and hasattr(self.logger, "info"))
            else print
        )

        output("\n" + "=" * 50)
        output("MATCH STATISTICS")
        output("=" * 50)
        output(f"Total Matches: {stats['total_matches']}")
        output(f"Draws: {stats['draws']}")
        if stats["no_winner_matches"]:
            output(f"Matches without a declared winner: {stats['no_winner_matches']}")
        for team_id, counts in stats["teams"].items():
            outcome_counts = ", ".join(f"{outcome}: {count}" for outcome, count in counts.items())
            output(f"Team {team_id}: {outcome_counts}")
        if stats["observed_phase_count"] or stats["resolved_phase_count"]:
            output(f"Recorded decision slots: {stats['decision_count']}")
            output(f"Simultaneous phases observed: {stats['observed_phase_count']}")
            output(f"Simultaneous phases resolved: {stats['resolved_phase_count']}")
            output(f"Skipped decision slots: {stats['skipped_decision_count']}")

        if stats.get("avg_match_duration"):
            output(f"Avg Match Duration: {stats['avg_match_duration']:.2f}s")

        output("\n" + "-" * 50)
        output("PLAYER STATISTICS")
        output("-" * 50)

        for player, player_stats in stats["players"].items():
            output(f"\n{player}:")
            output(f"  Wins: {player_stats['wins']}")
            output(f"  Losses: {player_stats['losses']}")
            rate = player_stats["win_rate"]
            output(f"  Win Rate: {rate:.1%}" if rate is not None else "  Win Rate: Not applicable")
            output(f"  Total Turns: {player_stats['total_turns']}")

            if player_stats["avg_turn_time"]:
                output(f"  Avg Turn Time: {player_stats['avg_turn_time']:.3f}s")

            if player_stats["actions"]:
                output("  Actions Taken:")
                for action, count in player_stats["actions"].items():
                    output(f"    {action}: {count}")

        output("=" * 50)

    def log_summary(self):
        """Log summary using the logger (Rule of Silence compliant)."""
        self.print_summary(use_logger=True)

    def display_summary(self):
        """Explicitly display summary to stdout (when user wants output)."""
        self.print_summary(use_logger=False)
