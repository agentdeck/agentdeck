"""Shared configuration checks and the Console-owned match-start snapshot.

This module never instantiates components or runs a Game to predict its output.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, fields
from enum import Enum
from typing import Any, Sequence

from .types import LogLevel


@dataclass(frozen=True)
class ConfigurationDiagnostic:
    code: str
    severity: str
    location: str
    message: str
    check_status: str = "failed"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class ConfigurationError(ValueError):
    """One or more configuration errors with machine-readable locations."""

    def __init__(self, diagnostics: Sequence[ConfigurationDiagnostic]) -> None:
        self.diagnostics = tuple(diagnostics)
        super().__init__("; ".join(f"{d.location}: {d.message}" for d in diagnostics))


def _integer(value: Any) -> bool:
    """Use the same integer domain as Assembly declarations and Record replay."""
    return isinstance(value, int) and not isinstance(value, bool)


def validate_seed(seed: int | None) -> None:
    if seed is not None and not _integer(seed):
        raise TypeError(f"'seed' must be an integer or None, got {type(seed).__name__}")


def validate_batch_numbers(matches: int, seed: int | None) -> None:
    """Reject invalid dispatch arguments before a Batch can be registered."""
    if not _integer(matches) or matches < 1:
        raise ValueError(f"'matches' must be >= 1 and an integer, got {matches!r}")
    validate_seed(seed)


def session_diagnostics(config: Any, *, location: str = "session") -> list[ConfigurationDiagnostic]:
    """All independent checks of the public session fields, shared with runtime."""
    result = []

    def require(ok: bool, code: str, field: str, message: str) -> None:
        if not ok:
            result.append(ConfigurationDiagnostic(code, "error", f"{location}.{field}", message))

    require(
        config.seed is None or _integer(config.seed),
        "invalid_seed",
        "seed",
        "seed must be an integer or None",
    )
    require(
        config.log_level is None or isinstance(config.log_level, LogLevel),
        "invalid_log_level",
        "log_level",
        "Expected LogLevel.INFO, LogLevel.DEBUG, or None (quiet console)",
    )
    if config.log_file_levels is not None:
        if not isinstance(config.log_file_levels, list):
            require(
                False,
                "invalid_log_file_levels",
                "log_file_levels",
                "Expected None or a list of LogLevel.INFO / LogLevel.DEBUG values; "
                "use [] to disable file logging",
            )
        else:
            for index, level in enumerate(config.log_file_levels):
                require(
                    isinstance(level, LogLevel),
                    "invalid_log_file_level",
                    f"log_file_levels[{index}]",
                    "Expected LogLevel.INFO or LogLevel.DEBUG",
                )

    require(
        getattr(config, "interaction_protocol", None) in (None, "contract-v1"),
        "invalid_interaction_protocol",
        "interaction_protocol",
        "Expected None or contract-v1",
    )
    require(
        _integer(config.concurrency) and config.concurrency >= 1,
        "invalid_concurrency",
        "concurrency",
        f"concurrency must be >= 1 and an integer, got {config.concurrency!r}. Use concurrency=1 for sequential execution.",
    )
    require(
        config.unavailable_match_policy in ("continue", "stop_batch"),
        "invalid_unavailable_policy",
        "unavailable_match_policy",
        "unavailable_match_policy must be one of ['continue', 'stop_batch']",
    )
    require(
        config.unavailable_match_policy != "stop_batch" or config.concurrency == 1,
        "stop_batch_concurrency",
        "concurrency",
        "unavailable_match_policy='stop_batch' requires concurrency=1 so no later Match has already started",
    )
    require(
        _integer(config.max_turns) and config.max_turns >= 1,
        "invalid_max_turns",
        "max_turns",
        "max_turns must be >= 1 and an integer",
    )
    require(
        config.provider_call_custody in ("volatile", "durable"),
        "invalid_custody",
        "provider_call_custody",
        "provider_call_custody must be 'volatile' or 'durable'",
    )
    require(
        config.pairing_policy in ("none", "paired_side_swap"),
        "invalid_pairing",
        "pairing_policy",
        "pairing_policy must be one of ['none', 'paired_side_swap']",
    )
    require(
        config.first_player_policy in ("random", "fixed", "alternating"),
        "invalid_first_player",
        "first_player_policy",
        "first_player_policy must be one of ['alternating', 'fixed', 'random']",
    )
    require(
        _integer(config.fixed_first_player_index) and config.fixed_first_player_index >= 0,
        "invalid_first_index",
        "fixed_first_player_index",
        "fixed_first_player_index must be >= 0 and an integer",
    )
    from .session import ConclusionPolicy

    if not isinstance(config.conclusion, ConclusionPolicy):
        require(False, "invalid_conclusion", "conclusion", "Expected a ConclusionPolicy")
        return result
    require(
        isinstance(config.conclusion.enabled, bool),
        "invalid_conclusion_enabled",
        "conclusion.enabled",
        "ConclusionPolicy.enabled must be a boolean",
    )
    require(
        config.conclusion.mode in ("all", "winner", "loser", "specific"),
        "invalid_conclusion",
        "conclusion.mode",
        "ConclusionPolicy.mode must be one of ['all', 'loser', 'specific', 'winner']",
    )
    require(
        config.conclusion.mode != "specific" or bool(config.conclusion.player),
        "missing_conclusion_player",
        "conclusion.player",
        "ConclusionPolicy.player is required when mode == 'specific'",
    )
    return result


def roster_diagnostics(
    config: Any, names: Sequence[str], *, location: str = "session"
) -> list[ConfigurationDiagnostic]:
    result = session_diagnostics(config, location=location)
    if not names or len(names) != len(set(names)):
        result.append(
            ConfigurationDiagnostic(
                "invalid_roster",
                "error",
                location,
                "Player roster must be non-empty with unique names",
            )
        )
    if config.pairing_policy == "paired_side_swap" and len(names) != 2:
        result.append(
            ConfigurationDiagnostic(
                "paired_roster_size",
                "error",
                f"{location}.pairing_policy",
                f"paired_side_swap requires exactly 2 players; observed {len(names)}",
            )
        )
    if (
        config.first_player_policy == "fixed"
        and _integer(config.fixed_first_player_index)
        and config.fixed_first_player_index >= len(names)
    ):
        result.append(
            ConfigurationDiagnostic(
                "fixed_index_out_of_range",
                "error",
                f"{location}.fixed_first_player_index",
                f"fixed_first_player_index={config.fixed_first_player_index} is outside roster of {len(names)} players",
            )
        )
    if (
        getattr(config.conclusion, "enabled", False) is True
        and config.conclusion.mode == "specific"
        and config.conclusion.player not in names
    ):
        result.append(
            ConfigurationDiagnostic(
                "unknown_conclusion_player",
                "error",
                f"{location}.conclusion.player",
                f"Conclusion player {config.conclusion.player!r} is not in the roster",
            )
        )
    return result


def ordering_conflict(config: Any) -> ConfigurationError:
    values = {
        name: getattr(config, name)
        for name in ("pairing_policy", "first_player_policy", "fixed_first_player_index")
    }
    return ConfigurationError(
        [
            ConfigurationDiagnostic(
                "ordering_authority_conflict",
                "error",
                "session.player_order",
                "Custom game.get_player_order() is incompatible with non-default console fairness policies. "
                f"Game returned an order while Console declares {values!r}. "
                "To use Game ordering, set pairing_policy='none', first_player_policy='random', "
                "fixed_first_player_index=0. To use Console ordering, make the Game hook return None. "
                "Matching orders do not remove the authority conflict.",
            )
        ]
    )


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def session_snapshot(config: Any) -> dict[str, Any]:
    """Portable policy values, without host paths or arbitrary Monitor objects."""
    result = {}
    for item in fields(config):
        if item.name in {"run_dir", "monitors"}:
            continue
        value = getattr(config, item.name)
        if item.name == "interaction_protocol" and value is None:
            continue
        if item.name == "conclusion":
            value = asdict(value)
        elif isinstance(value, Enum):
            value = value.value
        elif isinstance(value, list):
            value = [entry.value if isinstance(entry, Enum) else entry for entry in value]
        result[item.name] = value
    return json.loads(canonical_bytes(result))


def execution_configuration(
    *,
    game: Any,
    players: Sequence[Any],
    config: Any,
    seed: int,
    seed_source: str,
    base_seed: int | None,
    match_index: int,
    player_order: list[int],
    player_order_source: str,
    preparation: dict[str, Any] | None = None,
    producer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Capture public descriptors once, after the Console has bound components.

    Origin refers to the object supplying each value, not guessed caller syntax.
    Player.describe() remains responsible for excluding credentials.
    """
    game_default = getattr(game, "default_handshake_template", None)
    player_descriptions = {}
    for player in players:
        descriptor = player.describe()
        if hasattr(player, "describe_prompt_configuration"):
            selection = player.describe_prompt_configuration(game_default)
            descriptor["composition"] = selection
            descriptor["templates"] = {phase: item["text"] for phase, item in selection.items()}
            descriptor["effective_templates"] = {
                phase: {
                    "template": item["text"],
                    "origin": (
                        "game"
                        if item.get("origin", {}).get("kind") == "game_default"
                        else (
                            "unknown"
                            if item["kind"] == "dynamic_function"
                            else descriptor.get("template_origins", {}).get(phase, "unknown")
                        )
                    ),
                }
                for phase, item in selection.items()
            }
            descriptor["template_scope"] = (
                "native_builder_selection_at_match_start; actual_interactions_are_authoritative"
            )
        player_descriptions[player.name] = descriptor
    value = {
        "schema_version": 1,
        "phase": "match_start_before_handshake",
        "producer": producer,
        "session": session_snapshot(config),
        "game": game.describe(),
        "game_version": getattr(game, "_agentdeck_prepared_game_version", None)
        or game.describe_version(),
        "players": player_descriptions,
        "game_communication": {
            "instructions": getattr(game, "instructions", None),
            "default_handshake_template": game_default,
            "scope": "observed_at_match_start_not_future_interactions",
        },
        "resolution": {
            "match_index": match_index,
            "seed": seed,
            "base_seed": base_seed,
            "seed_source": seed_source,
            "player_order": list(player_order),
            "player_names": [player.name for player in players],
            "player_order_source": player_order_source,
        },
        "preparation": preparation,
        "origins": {
            "session": "resolved_session",
            "game": "game.describe",
            "players": "bound_player.describe_and_native_template_selection",
            "resolution": "console",
        },
        "limits": [
            "Caller-explicit versus constructor-default origin is not tracked.",
            "Custom components expose the configuration covered by their describe() contract.",
            "Host output paths and monitoring implementation state are excluded.",
            "Future prompts, decisions, per-call SDK arguments and provider-internal defaults are not static configuration.",
        ],
    }
    encoded = canonical_bytes(value)
    snapshot = json.loads(encoded)
    snapshot["sha256"] = hashlib.sha256(encoded).hexdigest()
    return snapshot
