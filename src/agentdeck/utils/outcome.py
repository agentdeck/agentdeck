"""Display declared match outcomes without inferring Game-specific results."""

from typing import Any, Mapping, Optional

TEAM_OUTCOMES = frozenset({"win", "loss", "draw", "success", "failure"})


def validate_team_outcomes(outcomes, *, winner=None, is_over=True) -> dict[str, str]:
    """Copy a declared team classification without inferring individual results."""
    if not isinstance(outcomes, Mapping):
        raise ValueError("team_outcomes must be a mapping of team IDs to outcomes")
    result = dict(outcomes)
    for team_id, outcome in result.items():
        if not isinstance(team_id, str) or not team_id.strip():
            raise ValueError("team_outcomes requires nonempty string team IDs")
        if not isinstance(outcome, str) or outcome not in TEAM_OUTCOMES:
            raise ValueError(
                f"Invalid outcome for team {team_id!r}: expected win, loss, draw, success or failure"
            )
    if result and not is_over:
        raise ValueError("team_outcomes may only be declared for a terminal Game status")
    if result and winner is not None:
        raise ValueError("team_outcomes cannot coexist with an individual winner")
    return result


def team_outcomes_from_metadata(metadata, *, winner=None) -> dict[str, str]:
    """Read the sole result authority; absence retains legacy winner semantics."""
    return validate_team_outcomes((metadata or {}).get("team_outcomes", {}), winner=winner)


def has_team_result_scope(result) -> bool:
    """Read explicit result scope, never infer it from a Game's arbitrary state.

    An empty map declares team scope without a terminal classification. Absence
    preserves historical semantics; an explicit scalar winner remains individual.
    """
    team_outcomes_from_metadata(result.metadata, winner=result.winner)
    return result.winner is None and "team_outcomes" in (result.metadata or {})


def summarize_team_outcomes(results) -> dict[str, dict[str, int]]:
    """Count explicit classifications; repeated IDs do not certify comparability."""
    counts: dict[str, dict[str, int]] = {}
    for result in results:
        for team_id, outcome in result.team_outcomes.items():
            team = counts.setdefault(team_id, {})
            team[outcome] = team.get(outcome, 0) + 1
    return counts


def outcome_label(winner: Optional[str], metadata: Optional[Mapping[str, Any]] = None) -> str:
    """Preserve legacy draws, while honoring explicit neutral/incomplete outcomes.

    A declared winner remains a known Game fact even if a later conclusion
    fails. The neutral completion marker does not classify a Game's domain
    result, which remains available in its final state.
    """
    teams = team_outcomes_from_metadata(metadata, winner=winner)
    if teams:
        return "; ".join(f"Team {team_id}: {outcome}" for team_id, outcome in teams.items())
    if winner is not None:
        return winner
    outcome = (metadata or {}).get("outcome")
    if outcome == "completed":
        return "No winner declared"
    if outcome == "truncated":
        return "No winner declared (limit reached)"
    if outcome in {"aborted", "unavailable", "execution_error", "handshake_rejected", "incomplete"}:
        return "Unresolved"
    return "No team outcome declared" if "team_outcomes" in (metadata or {}) else "Draw"
