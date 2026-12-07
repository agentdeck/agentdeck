"""Explicit denominators for operational slots and completed-game statistics."""

from collections import Counter
from ..utils.outcome import has_team_result_scope, summarize_team_outcomes


def outcome(result):
    metadata = result.metadata or {}
    declared = metadata.get("outcome")
    if declared not in (None, "completed", "forfeit"):
        return str(declared)
    if metadata.get("truncated_by_max_turns"):
        return "truncated"
    if declared == "forfeit" and result.winner is None:
        return "unknown"
    return "completed"


def statistics(results):
    players = {}
    outcomes = Counter()
    for result in results:
        category = outcome(result)
        outcomes[category] += 1
        metadata = result.metadata or {}
        team_scope = has_team_result_scope(result)
        first = (metadata.get("first_player") or {}).get("name")
        for name in metadata.get("players", []):
            stats = players.setdefault(
                name,
                {
                    "slots_resolved": 0,
                    "matches_played": 0,
                    "individual_matches": 0,
                    "individual_slots": 0,
                    "wins": 0,
                    "losses": 0,
                    "draws": 0,
                    "unclassified": 0,
                    "win_rate": None,
                    "outcomes": {},
                    "total_turns_in_wins": 0,
                    "total_turns_in_losses": 0,
                    "as_first_player": {"played": 0, "wins": 0},
                },
            )
            stats["slots_resolved"] += 1
            if not team_scope:
                stats["individual_slots"] += 1
            stats["outcomes"][category] = stats["outcomes"].get(category, 0) + 1
            if category != "completed" and result.winner is None:
                continue
            stats["matches_played"] += 1
            if team_scope:
                continue
            stats["individual_matches"] += 1
            if first == name:
                stats["as_first_player"]["played"] += 1
            if result.winner == name:
                stats["wins"] += 1
                stats["total_turns_in_wins"] += metadata.get("turns", 0)
                if first == name:
                    stats["as_first_player"]["wins"] += 1
            elif result.winner is None:
                # An explicit completion marker describes execution, not a draw.
                key = "unclassified" if metadata.get("outcome") == "completed" else "draws"
                stats[key] += 1
            else:
                stats["losses"] += 1
                stats["total_turns_in_losses"] += metadata.get("turns", 0)
    for stats in players.values():
        stats["win_rate"] = (
            stats["wins"] / stats["individual_matches"] if stats["individual_matches"] else None
        )
    return {
        "total_matches": len(results),
        "completed_games": outcomes["completed"],
        "outcomes": dict(outcomes),
        "denominator": "completed_individual_games_or_declared_individual_winners",
        "players": players,
        "teams": summarize_team_outcomes(results),
    }
