"""Durable, explicitly supported Match continuation (SPEC-CHECKPOINT)."""

from __future__ import annotations

# The supported codecs apply to exact concrete types; subclasses may add state.
# pylint: disable=unidiomatic-typecheck

import copy
import hashlib
import importlib.metadata
import json
import os
import sys
import tempfile
import time
from dataclasses import asdict, fields as dataclass_fields
from pathlib import Path
from typing import Any

from .provider_call_journal import FilesystemProviderCallJournal, _sync_directory
from .recorder import APIUsageTracker, MatchRecording, Recorder
from ..utils.usage import CategoryTotals
from .types import Event, RandomGenerator
from .usage import UsageAccumulator


class CheckpointError(RuntimeError):
    """A checkpoint cannot establish a safe, compatible continuation."""


def _encoded(value: Any) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CheckpointError(f"Checkpoint state must be strict JSON: {exc}") from exc


def _copy(value: Any) -> Any:
    return json.loads(_encoded(value))


def _digest(value: Any) -> str:
    return hashlib.sha256(_encoded(value)).hexdigest()


def _tuples(value: Any) -> Any:
    return tuple(_tuples(item) for item in value) if isinstance(value, list) else value


def _no_duplicates(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise CheckpointError(f"Duplicate checkpoint field: {key}")
        value[key] = item
    return value


def _source_identity() -> str:
    """Bind executable library sources, excluding caches and runtime outputs."""
    root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for directory in ("core", "players", "controllers", "renderers", "utils"):
        for path in sorted((root / directory).rglob("*.py")):
            name = path.relative_to(root).as_posix().encode()
            content = path.read_bytes()
            digest.update(len(name).to_bytes(8, "big") + name)
            digest.update(len(content).to_bytes(8, "big") + content)
    for directory in ("prompts", "config"):
        for path in sorted((root / directory).rglob("*")):
            if path.is_file() and path.suffix in {".txt", ".yaml", ".json"}:
                name, content = path.relative_to(root).as_posix().encode(), path.read_bytes()
                digest.update(len(name).to_bytes(8, "big") + name)
                digest.update(len(content).to_bytes(8, "big") + content)
    return digest.hexdigest()


def _number(value, *, integer=False, nullable=False):
    return (nullable and value is None) or (
        not isinstance(value, bool)
        and isinstance(value, int if integer else (int, float))
        and value >= 0
    )


def _validate_events(events, *, match_id):
    if not isinstance(events, list):
        raise CheckpointError("Malformed checkpoint event prefix")
    for event in events:
        if not isinstance(event, dict) or set(event) != {
            "type",
            "data",
            "context",
            "timestamp",
            "duration",
        }:
            raise CheckpointError("Malformed checkpoint event envelope")
        if (
            not isinstance(event["type"], str)
            or not isinstance(event["data"], dict)
            or not isinstance(event["context"], dict)
        ):
            raise CheckpointError("Malformed checkpoint event payload/context")
        if (
            event["context"].get("match_id") != match_id
            or not _number(event["timestamp"])
            or not _number(event["duration"], nullable=True)
        ):
            raise CheckpointError("Malformed checkpoint event identity/timing")
        if event["type"] == "match_end":
            raise CheckpointError("A completed Match cannot be a checkpoint boundary")
        if event["type"] == "gameplay":
            data = event["data"]
            if (
                not isinstance(data.get("state_before"), dict)
                or not isinstance(data.get("state_after"), dict)
                or not isinstance(data.get("turn_context"), dict)
                or not _number(data["turn_context"].get("turn_number"), integer=True)
            ):
                raise CheckpointError("Malformed checkpoint gameplay prefix")


def _usage_state(usage):
    state = asdict(usage)
    state["seen_call_ids"] = sorted(state["seen_call_ids"])
    for group in state["reasoning_by_provider_model"].values():
        for key in ("kinds", "sources"):
            group[key] = sorted(group[key])
    return state


def _record_accounting(record):
    """Rebuild call identities and coverage from the preserved canonical prefix."""
    accounting = UsageAccumulator()
    for event in record["events"]:
        accounting.observe(event["data"], match_id=record["match_id"])
    return accounting


def _restore_usage(state):
    state = copy.deepcopy(state)
    if set(state) != {field.name for field in dataclass_fields(APIUsageTracker)}:
        raise CheckpointError("Malformed checkpoint usage fields")
    for key in (
        "total_calls",
        "known_total_tokens",
        "reasoning_reported_tokens",
        "reasoning_reported_calls",
    ):
        if not _number(state[key], integer=True):
            raise CheckpointError(f"Malformed checkpoint usage counter: {key}")
    for key in ("total_tokens", "total_prompt_tokens", "total_completion_tokens"):
        if not _number(state[key], integer=True, nullable=True):
            raise CheckpointError(f"Malformed checkpoint usage counter: {key}")
    for key in ("total_cost", "total_latency_ms"):
        if not _number(state[key], nullable=True):
            raise CheckpointError(f"Malformed checkpoint usage value: {key}")
    if not _number(state["known_total_cost"]):
        raise CheckpointError("Malformed checkpoint known usage subtotal")
    category = state["category_totals"]
    if (
        not isinstance(category, dict)
        or set(category) != {"calls", "tokens", "costs"}
        or not _number(category["calls"], integer=True)
    ):
        raise CheckpointError("Malformed checkpoint usage categories")
    for kind in ("tokens", "costs"):
        if not isinstance(category[kind], dict):
            raise CheckpointError("Malformed checkpoint usage categories")
        for value in category[kind].values():
            if (
                not isinstance(value, dict)
                or set(value) != {"known_subtotal", "reported_calls"}
                or not _number(value["known_subtotal"])
                or not _number(value["reported_calls"], integer=True)
            ):
                raise CheckpointError("Malformed checkpoint usage category subtotal")
    if not isinstance(state["models_used"], dict) or any(
        not _number(value, integer=True) for value in state["models_used"].values()
    ):
        raise CheckpointError("Malformed checkpoint usage model counters")
    state["category_totals"] = CategoryTotals(**category)
    calls = state["seen_call_ids"]
    if (
        not isinstance(calls, list)
        or len(set(calls)) != len(calls)
        or any(not isinstance(call, str) for call in calls)
    ):
        raise CheckpointError("Malformed checkpoint usage call identities")
    state["seen_call_ids"] = set(calls)
    if not isinstance(state["reasoning_by_provider_model"], dict):
        raise CheckpointError("Malformed checkpoint reasoning usage")
    for group in state["reasoning_by_provider_model"].values():
        if not isinstance(group, dict) or set(group) != {
            "provider",
            "model",
            "reported_tokens",
            "reported_calls",
            "total_calls",
            "kinds",
            "sources",
        }:
            raise CheckpointError("Malformed checkpoint reasoning usage")
        if any(not isinstance(group[key], str) for key in ("provider", "model")) or any(
            not _number(group[key], integer=True)
            for key in ("reported_tokens", "reported_calls", "total_calls")
        ):
            raise CheckpointError("Malformed checkpoint reasoning counters")
        for key in ("kinds", "sources"):
            if not isinstance(group[key], list) or any(
                not isinstance(value, str) for value in group[key]
            ):
                raise CheckpointError("Malformed checkpoint reasoning provenance")
            group[key] = set(group[key])
    return APIUsageTracker(**state)


def _validate_player_state(player, saved):
    from ..players.mock import MockPlayer

    if not isinstance(saved, dict) or set(saved) != {"fields", "conversation"}:
        raise CheckpointError(f"Malformed checkpoint Player state: {player.name}")
    fields = saved["fields"]
    required = {"_local_history", "_last_exchange"}
    required |= (
        {"action_index"}
        if type(player) is MockPlayer
        else {
            "total_tokens",
            "total_cost",
            "known_total_cost",
            "_unknown_cost_calls",
            "response_times",
            "last_provider_call",
            "last_response",
            "last_usage_info",
        }
    )
    if (
        not isinstance(fields, dict)
        or not required <= set(fields)
        or set(fields) - set(_PLAYER_STATE)
    ):
        raise CheckpointError(f"Malformed checkpoint Player fields: {player.name}")
    if (
        fields["_local_history"] != []
        or not isinstance(fields["_last_exchange"], dict)
        or "handshake" not in fields["_last_exchange"]
    ):
        raise CheckpointError(f"Malformed checkpoint Player exchanges: {player.name}")
    exchange_fields = {
        "prompt_composition",
        "prompt_text",
        "prompt_blocks",
        "response_text",
        "controller_format",
        "controller_metadata",
        "renderer_output",
        "usage_info",
        "provider_call",
    }
    for phase, exchange in fields["_last_exchange"].items():
        if (
            phase not in {"handshake", "turn"}
            or not isinstance(exchange, dict)
            or set(exchange) != exchange_fields
        ):
            raise CheckpointError(f"Malformed checkpoint last exchange: {player.name}")
        if (
            any(
                not isinstance(exchange[key], str)
                for key in ("prompt_text", "response_text", "controller_format")
            )
            or not isinstance(exchange["prompt_blocks"], list)
            or not isinstance(exchange["controller_metadata"], dict)
            or not isinstance(exchange["renderer_output"], dict)
        ):
            raise CheckpointError(f"Malformed checkpoint last exchange payload: {player.name}")
        for key in ("usage_info", "provider_call"):
            if exchange[key] is not None and not isinstance(exchange[key], dict):
                raise CheckpointError(f"Malformed checkpoint last exchange {key}: {player.name}")
        if exchange["prompt_composition"] is not None and not isinstance(
            exchange["prompt_composition"], dict
        ):
            raise CheckpointError(f"Malformed checkpoint prompt composition: {player.name}")
    if type(player) is not MockPlayer:
        if (
            not _number(fields["known_total_cost"])
            or not isinstance(fields["last_response"], str)
            or not isinstance(fields["last_provider_call"], dict)
            or not isinstance(fields["last_usage_info"], dict)
        ):
            raise CheckpointError(f"Malformed checkpoint provider state: {player.name}")
        Recorder._normalize_usage_payload(fields["last_usage_info"])
    for key in ("action_index", "total_tokens", "_unknown_cost_calls", "last_retries"):
        if key in fields and (
            isinstance(fields[key], bool) or not isinstance(fields[key], int) or fields[key] < 0
        ):
            raise CheckpointError(f"Malformed checkpoint Player counter: {player.name}.{key}")
    for key in ("total_cost", "known_total_cost"):
        value = fields.get(key)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0
        ):
            raise CheckpointError(f"Malformed checkpoint Player cost: {player.name}.{key}")
    for key in ("response_times", "last_retry_durations", "last_attempt_durations"):
        if key in fields and (
            not isinstance(fields[key], list)
            or any(
                isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 for v in fields[key]
            )
        ):
            raise CheckpointError(f"Malformed checkpoint Player timing: {player.name}.{key}")
    conversation = saved["conversation"]
    if not isinstance(conversation, dict) or set(conversation) != {
        "history",
        "history_entries",
        "exchange_sequence",
    }:
        raise CheckpointError(f"Malformed checkpoint conversation: {player.name}")
    history, entries, sequence = (
        conversation[key] for key in ("history", "history_entries", "exchange_sequence")
    )
    if (
        not _number(sequence, integer=True)
        or not isinstance(history, list)
        or not isinstance(entries, list)
    ):
        raise CheckpointError(f"Malformed checkpoint conversation types: {player.name}")
    if sequence < 1 or len(history) != 2 * sequence or len(entries) != len(history):
        raise CheckpointError(f"Malformed checkpoint conversation sequence: {player.name}")
    for index, (message, entry) in enumerate(zip(history, entries)):
        role = "user" if index % 2 == 0 else "assistant"
        if (
            not isinstance(message, dict)
            or set(message) != {"role", "content"}
            or message["role"] != role
            or not isinstance(message["content"], str)
        ):
            raise CheckpointError(f"Malformed checkpoint history message: {player.name}")
        if not isinstance(entry, dict) or set(entry) != {
            "message_id",
            "exchange_id",
            "phase",
            "role",
            "content",
        }:
            raise CheckpointError(f"Malformed checkpoint history provenance: {player.name}")
        phase = entry["phase"]
        exchange_id = f"{phase}-{index // 2}"
        if (
            phase not in {"handshake", "turn"}
            or entry["exchange_id"] != exchange_id
            or entry["message_id"] != f"{exchange_id}-{role}"
            or any(entry[key] != message[key] for key in ("role", "content"))
        ):
            raise CheckpointError(f"Malformed checkpoint history provenance: {player.name}")


# Explicit supported Player fields; SDK clients, credentials and bindings are never saved.
_PLAYER_STATE = (
    "_local_history",
    "_last_exchange",
    "action_index",
    "total_tokens",
    "total_cost",
    "known_total_cost",
    "_unknown_cost_calls",
    "response_times",
    "last_provider_call",
    "last_response",
    "last_usage_info",
    "last_retries",
    "last_retry_durations",
    "last_attempt_durations",
)


def _player_state(player) -> dict[str, Any]:
    manager = player.conversation_manager
    return {
        "fields": {
            key: copy.deepcopy(getattr(player, key))
            for key in _PLAYER_STATE
            if hasattr(player, key)
        },
        "conversation": {
            "history": manager.history(),
            "history_entries": manager.history_entries(),
            "exchange_sequence": manager._exchange_sequence,
        },
    }


def _restore_player(player, saved) -> None:
    if not isinstance(saved, dict) or set(saved) != {"fields", "conversation"}:
        raise CheckpointError(f"Malformed checkpoint Player state: {player.name}")
    if not isinstance(saved["fields"], dict) or set(saved["fields"]) - set(_PLAYER_STATE):
        raise CheckpointError(f"Unsupported checkpoint Player fields: {player.name}")
    for key, value in saved["fields"].items():
        setattr(player, key, copy.deepcopy(value))
    history = saved["conversation"]
    manager = player.conversation_manager
    manager._history = copy.deepcopy(history["history"])
    manager._history_entries = copy.deepcopy(history["history_entries"])
    manager._exchange_sequence = history["exchange_sequence"]


def _validate_composition(console, game, players) -> dict[str, Any]:
    from .. import __version__
    from ..controllers import ActionOnlyController, ReasoningController
    from ..players import ClaudePlayer, GeminiPlayer, GPTPlayer, MockPlayer
    from ..renderers import TextRenderer
    from .mechanics.turn_based import TurnBasedGame
    from .prompt_builder import PromptBuilder

    if type(game).__dict__.get("CHECKPOINT_SUPPORT") != "canonical-state-v1":
        raise CheckpointError(
            f"Unsupported checkpoint Game {type(game).__name__}: its concrete class must "
            "declare CHECKPOINT_SUPPORT = 'canonical-state-v1'"
        )
    if type(game).run is not TurnBasedGame.run:
        raise CheckpointError("Checkpoint requires the built-in TurnBasedGame.run mechanic")
    if type(console.recorder) is not Recorder or console.recorder.collectors:
        raise CheckpointError("Checkpoint requires the standard Recorder without collectors")
    if console.config.concurrency != 1:
        raise CheckpointError("Checkpoint supports concurrency=1 only")
    game_version = game.describe_version()
    if not game_version.get("implementation_sha256"):
        raise CheckpointError("Checkpoint Game source identity is unavailable")
    for player in players:
        if type(player) not in {MockPlayer, GPTPlayer, ClaudePlayer, GeminiPlayer}:
            raise CheckpointError(f"Unsupported checkpoint Player: {type(player).__name__}")
        if type(player.controller) not in {ActionOnlyController, ReasoningController}:
            raise CheckpointError(f"Unsupported checkpoint controller for {player.name}")
        if type(player.renderer) is not TextRenderer:
            raise CheckpointError(f"Unsupported checkpoint renderer for {player.name}")
        builder = player.prompt_builder
        if (
            type(builder) is not PromptBuilder
            or builder._providers
            or getattr(builder, "_custom_compose_fn", None)
        ):
            raise CheckpointError(
                f"Unsupported checkpoint prompt callable/provider for {player.name}"
            )
        if any(callable(value) for value in player.describe()["templates"].values()):
            raise CheckpointError(f"Unsupported checkpoint prompt callable for {player.name}")
        if (
            type(player) is not MockPlayer
            and type(console.provider_call_journal) is not FilesystemProviderCallJournal
        ):
            raise CheckpointError(
                "Provider checkpoint requires FilesystemProviderCallJournal durable custody"
            )
    for component in [
        game,
        *players,
        *(p.controller for p in players),
        *(p.renderer for p in players),
    ]:
        if any(callable(value) for value in vars(component).values()):
            raise CheckpointError(
                f"Unsupported checkpoint instance callable: {type(component).__name__}"
            )
    sdk_distributions = {
        GPTPlayer: "openai",
        ClaudePlayer: "anthropic",
        GeminiPlayer: "google-genai",
    }
    sdk_versions = {}
    for player in players:
        distribution = sdk_distributions.get(type(player))
        if distribution is not None:
            try:
                sdk_versions[distribution] = importlib.metadata.version(distribution)
            except importlib.metadata.PackageNotFoundError as exc:
                raise CheckpointError(
                    f"Checkpoint provider SDK version unavailable: {distribution}"
                ) from exc
    console._validate_execution_components(game, players)
    policy = console.config
    return _copy(
        {
            "agentdeck_version": __version__,
            "python_version": list(sys.version_info[:3]),
            "provider_sdk_versions": sdk_versions,
            "execution_sources_sha256": _source_identity(),
            "game": game.describe(),
            "game_version": game_version,
            "players": [player.describe() for player in players],
            "execution": console._execution_configuration(),
            "fairness": {
                key: getattr(policy, key)
                for key in (
                    "pairing_policy",
                    "first_player_policy",
                    "fixed_first_player_index",
                    "unavailable_match_policy",
                )
            },
        }
    )


class _CheckpointSession:
    """One writer claim and the complete safe boundary for one Match."""

    def __init__(self, console, game, players, *, checkpoint, resume, seed):
        self.console = console
        self.game = game
        self.players = players
        self.path = Path(checkpoint).expanduser().resolve()
        self.resume = resume
        self.seed = seed
        self.configuration = _validate_composition(console, game, players)
        self.saved: dict[str, Any] | None = None
        self._lock = None
        self._match_lock = None
        self._locked_match_id = None
        self.batch_id = None
        self._original_digest = None
        self._resume_source_record = None

    def __enter__(self):
        from ._execution_files import execution_lock

        self._lock = execution_lock(self.path.parent, lock_name=self.path.name + ".lock")
        try:
            self._lock.__enter__()
        except (OSError, ValueError) as exc:
            self._lock = None
            raise CheckpointError(
                f"Cannot claim checkpoint writer (another writer may be active): {self.path}"
            ) from exc
        try:
            if self.resume:
                self.saved = self._load()
                if isinstance(self.saved, dict) and self.saved.get("status") == "boundary":
                    runtime = self.saved.get("runtime")
                    if not isinstance(runtime, dict):
                        raise CheckpointError("Malformed checkpoint runtime identity")
                    self._claim_provider_match(runtime.get("match_id"))
                self._validate_resume()
                self._resume_source_record = self.saved["record_path"]
                self.batch_id = self.saved["batch_id"]
                self.seed = self.saved["runtime"]["seed"]
            else:
                if self.path.exists():
                    raise CheckpointError(f"Checkpoint already exists: {self.path}")
                self.seed = self.seed if self.seed is not None else self.console.session_state.seed
                self.batch_id = self.console._next_batch_id()
                self._write({"status": "initializing", "configuration": self.configuration})
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        try:
            if self._match_lock is not None:
                self._match_lock.__exit__(None, None, None)
                self._match_lock = None
        finally:
            if self._lock is not None:
                self._lock.__exit__(None, None, None)
                self._lock = None

    def _claim_provider_match(self, match_id):
        """Serialize the same paid Match even through distinct checkpoint copies."""
        from ._execution_files import execution_lock
        from ..players.mock import MockPlayer

        if all(type(player) is MockPlayer for player in self.players):
            return
        if not isinstance(match_id, str) or not match_id:
            raise CheckpointError("Malformed checkpoint Match identity")
        if self._match_lock is not None:
            if self._locked_match_id != match_id:
                raise CheckpointError("Checkpoint Match identity changed during execution")
            return
        journal = self.console.provider_call_journal
        if type(journal) is not FilesystemProviderCallJournal:
            raise CheckpointError("Provider checkpoint requires durable custody")
        key = hashlib.sha256(match_id.encode("utf-8")).hexdigest()
        claim = execution_lock(journal.directory, lock_name=f".checkpoint-match-{key}.lock")
        try:
            claim.__enter__()
        except (OSError, ValueError) as exc:
            raise CheckpointError(
                "Checkpoint Match writer is already active in its custody journal"
            ) from exc
        self._match_lock = claim
        self._locked_match_id = match_id

    def _write(self, payload):
        # Reject credentials at every persistence boundary, including initializing
        # and finalizing, before writing any artifact or authorizing more work.
        from .secrets import credential_values, redact

        credentials = credential_values(
            *(
                secret
                for player in self.players
                for secret in getattr(player, "_credential_values", ())
            )
        )
        if redact(payload, credentials) != payload:
            raise CheckpointError("Checkpoint state contains a credential and cannot be persisted")
        document = {"schema_version": "0.1", "payload": _copy(payload)}
        document["payload_sha256"] = _digest(document["payload"])
        temporary = None
        try:
            with tempfile.NamedTemporaryFile("wb", dir=self.path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(_encoded(document))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            temporary = None
            _sync_directory(self.path.parent)
        except OSError as exc:
            raise CheckpointError(f"Cannot persist checkpoint: {exc}") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _load(self):
        try:
            document = json.loads(
                self.path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicates
            )
            if not isinstance(document, dict) or document.get("schema_version") != "0.1":
                raise CheckpointError("Unsupported checkpoint schema")
            payload = document["payload"]
            if document.get("payload_sha256") != _digest(payload):
                raise CheckpointError("Checkpoint integrity digest mismatch")
            self._original_digest = document["payload_sha256"]
            return payload
        except (OSError, KeyError, ValueError, TypeError) as exc:
            raise CheckpointError(f"Cannot read checkpoint: {exc}") from exc

    def _journal(self, match_id):
        journal = self.console.provider_call_journal
        descriptor = journal.describe()
        if hasattr(journal, "directory"):
            descriptor["directory"] = str(journal.directory)
        entries = [
            entry for entry in journal.entries() if entry["intent"].get("match_id") == match_id
        ]
        return {"descriptor": descriptor, "entries": entries}

    def _validate_resume(self):
        saved = self.saved
        try:
            if not isinstance(saved, dict) or saved.get("status") != "boundary":
                raise CheckpointError(
                    f"Checkpoint is not resumable: status={saved.get('status') if isinstance(saved, dict) else 'malformed'}"
                )
            if saved["configuration"] != self.configuration:
                prior_configuration = saved["configuration"]
                differing = (
                    sorted(
                        key
                        for key in self.configuration
                        if prior_configuration.get(key) != self.configuration[key]
                    )
                    if isinstance(prior_configuration, dict)
                    else ["configuration"]
                )
                raise CheckpointError(
                    "Checkpoint configuration/source/runtime identity mismatch: "
                    + ", ".join(differing)
                )
            if self.seed is not None and self.seed != saved["runtime"]["seed"]:
                raise CheckpointError("Checkpoint seed mismatch")
            runtime = saved["runtime"]
            rng = RandomGenerator(runtime["seed"])
            rng.setstate(_tuples(runtime["rng_state"]))
            self.game.validate_state(copy.deepcopy(saved["game_state"]))
            turn = saved["game_state"]["_turn_count"]
            if isinstance(turn, bool) or not isinstance(turn, int) or turn < 1:
                raise CheckpointError("Malformed checkpoint turn position")
            names = [p.name for p in self.players]
            first_index = saved["game_state"].get("_first_player_idx")
            if not _number(first_index, integer=True) or first_index >= len(names):
                raise CheckpointError("Malformed checkpoint first Player position")
            if sorted(saved["ordered_players"]) != sorted(names) or set(saved["players"]) != set(
                names
            ):
                raise CheckpointError("Checkpoint Player state/order mismatch")
            if saved["record"]["match_id"] != runtime["match_id"]:
                raise CheckpointError("Checkpoint Record identity mismatch")
            for player in self.players:
                _validate_player_state(player, saved["players"][player.name])
            if not isinstance(runtime["events"], list) or not runtime["handshake_completed"]:
                raise CheckpointError("Malformed checkpoint lifecycle state")
            for event in runtime["events"]:
                Event(**event)
            usage = _restore_usage(saved["usage_state"])
            coverage = _record_accounting(saved["record"]).summary(complete=False)
            summary = usage.summary()
            summary["total_calls"] = max(
                summary.get("total_calls", 0), coverage["calls"]["observed"]
            )
            summary["coverage"] = coverage
            if summary != saved["record"].get("api_usage_summary", {}):
                raise CheckpointError("Checkpoint usage does not match its Record prefix")
            if not isinstance(saved["record"]["events"], list) or not isinstance(
                saved["record"]["metadata"], dict
            ):
                raise CheckpointError("Malformed checkpoint Record prefix")
            if (
                isinstance(runtime["seed"], bool)
                or not isinstance(runtime["seed"], int)
                or not _number(runtime["started_at"])
                or runtime["handshake_completed"] is not True
            ):
                raise CheckpointError("Malformed checkpoint runtime metadata")
            if (
                not isinstance(saved["batch_id"], str)
                or not saved["batch_id"]
                or not isinstance(saved["original_session_id"], str)
                or not isinstance(saved["record_path"], str)
            ):
                raise CheckpointError("Malformed checkpoint execution identity")
            if not isinstance(runtime["player_summaries"], list) or any(
                not isinstance(value, dict) for value in runtime["player_summaries"]
            ):
                raise CheckpointError("Malformed checkpoint Player summaries")
            if saved["player_order"] != [
                names.index(name) for name in saved["ordered_players"]
            ] or saved["order_source"] not in {"console", "game"}:
                raise CheckpointError("Malformed checkpoint Player ordering")
            for key in ("first_player", "first_player_info"):
                info = saved[key]
                if info is None and key == "first_player_info":
                    continue
                if not isinstance(info, dict) or set(info) != (
                    {"name", "index", "ordered_index"}
                    if key == "first_player"
                    else {"name", "index"}
                ):
                    raise CheckpointError("Malformed checkpoint first Player shape")
                if (
                    (key == "first_player" and info["ordered_index"] != 0)
                    or info["name"] not in names
                    or not _number(info["index"], integer=True)
                    or info["index"] >= len(names)
                ):
                    raise CheckpointError("Malformed checkpoint first Player metadata")
            if (
                not _number(saved["phase_index"], integer=True, nullable=True)
                or not isinstance(saved["retry_budget"], dict)
                or any(
                    not isinstance(key, str) or value is not True
                    for key, value in saved["retry_budget"].items()
                )
            ):
                raise CheckpointError("Malformed checkpoint mechanic bookkeeping")
            baseline = saved["cost_baseline"]
            expected = {player.name for player in self.players if hasattr(player, "total_cost")}
            if not isinstance(baseline, dict) or set(baseline) != expected:
                raise CheckpointError("Malformed checkpoint cost baseline Players")
            for value in baseline.values():
                if (
                    not isinstance(value, dict)
                    or set(value) != {"total_cost", "known_total_cost", "unknown_cost_calls"}
                    or not _number(value["total_cost"], nullable=True)
                    or not _number(value["known_total_cost"])
                    or not _number(value["unknown_cost_calls"], integer=True, nullable=True)
                ):
                    raise CheckpointError("Malformed checkpoint cost baseline")
            _validate_events(runtime["events"], match_id=runtime["match_id"])
            _validate_events(saved["record"]["events"], match_id=runtime["match_id"])
            metadata = saved["record"]["metadata"]
            if (
                any(not isinstance(metadata.get(key, {}), dict) for key in ("match", "context"))
                or not isinstance(metadata.get("continuations", []), list)
                or not isinstance(metadata.get("player_summaries", []), list)
                or any(
                    not isinstance(value, dict) for value in metadata.get("player_summaries", [])
                )
            ):
                raise CheckpointError("Malformed checkpoint Record metadata")
            self.console.recorder.preflight_match(runtime["match_id"])
            journal = self._journal(runtime["match_id"])
            if journal["descriptor"] != saved["custody"]["descriptor"]:
                raise CheckpointError(
                    "Checkpoint custody backend mismatch; reopen the original journal directory"
                )
            prior = {(e["call_id"], e["attempt_index"]): e for e in saved["custody"]["entries"]}
            current = {(e["call_id"], e["attempt_index"]): e for e in journal["entries"]}
            if len(prior) != len(saved["custody"]["entries"]) or len(current) != len(
                journal["entries"]
            ):
                raise CheckpointError("Duplicate checkpoint custody attempt identity")
            for key, entry in prior.items():
                if current.get(key) != entry:
                    raise CheckpointError(
                        f"Checkpoint included custody is missing or changed: {key[0]}/{key[1]}"
                    )
            for key, entry in current.items():
                if key not in prior and (
                    "dispatch" in entry
                    or entry["state"] in {"dispatch_started", "response_committed"}
                ):
                    raise CheckpointError(
                        f"Unsafe checkpoint recovery: provider call {key[0]}/{key[1]} is {entry['state']} after the saved boundary; no request was retried"
                    )
        except (KeyError, IndexError, AttributeError, TypeError, ValueError, OSError) as exc:
            raise CheckpointError(f"Malformed or incompatible checkpoint state: {exc}") from exc

    def runtime_and_order(self):
        from .console import MatchExecutionContext

        saved = self.saved
        data = saved["runtime"]
        rng = RandomGenerator(data["seed"])
        rng.setstate(_tuples(data["rng_state"]))
        runtime = MatchExecutionContext(
            match_id=data["match_id"],
            seed=data["seed"],
            rng=rng,
            started_at=data["started_at"],
            events=[Event(**event) for event in data["events"]],
            handshake_completed=data["handshake_completed"],
            player_summaries=copy.deepcopy(data["player_summaries"]),
        )
        by_name = {player.name: player for player in self.players}
        ordered = [by_name[name] for name in saved["ordered_players"]]
        return runtime, (
            ordered,
            saved["player_order"],
            saved["order_source"],
            saved["first_player"],
            saved["cost_baseline"],
        )

    def restore(self, runtime, infra_runtime, ordered_players):
        saved = self.saved
        for player in ordered_players:
            _restore_player(player, saved["players"][player.name])
            if hasattr(player, "controller") and hasattr(player.controller, "bind_game"):
                player.controller.bind_game(self.console.game)
        self.console._retry_budget = copy.deepcopy(saved["retry_budget"])
        self.console._current_phase_index = saved["phase_index"]
        self.console.first_player_info = copy.deepcopy(saved["first_player_info"])
        infra_runtime.initial_state = copy.deepcopy(saved["game_state"])
        self.console._execution_snapshot.initial_state = copy.deepcopy(saved["game_state"])
        record = saved["record"]
        recording = MatchRecording(
            match_id=record["match_id"],
            game_name=record["game"],
            players=record["players"],
            schema_version=record["schema_version"],
            metadata=copy.deepcopy(record["metadata"]),
            events=copy.deepcopy(record["events"]),
            seed=record["seed"],
        )
        recorder = self.console.recorder
        recorder.current_match = recording
        recorder.current_match_id = recording.match_id
        recorder.current_match_path = recorder._recording_path(recording.match_id)
        recorder._recording_rejected = False
        recording.usage = _restore_usage(saved["usage_state"])
        recording.accounting = _record_accounting(record)
        recording.metadata.setdefault("continuations", []).append(self.provenance())
        recorder._atomic_write(recorder.current_match_path, recording.to_dict(), overwrite=False)
        if recorder.current_batch is not None:
            # Resume does not emit MATCH_START again, but the receiving Batch must
            # retain its active Record reference before any further provider work.
            recorder.current_batch.match_attempts.append(
                {
                    "match_id": recording.match_id,
                    "filename": Path(recorder.current_match_path).name,
                    "started_at": record.get("started_at"),
                    "ended_at": None,
                    "reference_state": "mutable_path",
                    "continuation": self.provenance(),
                }
            )
            recorder._flush_current_batch()

    def provenance(self):
        return {
            "checkpoint": str(self.path),
            "resumed": self.resume,
            "checkpoint_sha256": self._original_digest,
            "source_record": self._resume_source_record,
            "session_id": self.console.session_state.session_id,
        }

    def capture(self, state):
        if _copy(state) != state:
            raise CheckpointError(
                "Game checkpoint state changes under JSON serialization; use string keys and JSON values"
            )
        snapshot = self.console._execution_snapshot
        runtime = snapshot.runtime
        self._claim_provider_match(runtime.match_id)
        recorder = self.console.recorder
        if recorder.current_match is None or recorder.current_match.match_id != runtime.match_id:
            raise CheckpointError("Checkpoint cannot capture a missing canonical Record")
        if recorder.current_match.metadata.get("recording_delivery", {}).get(
            "status"
        ) == "incomplete" or any(
            error.get("batch_id") == snapshot.batch.batch_id for error in recorder._delivery_errors
        ):
            raise CheckpointError("Checkpoint cannot capture a known incomplete Record")
        recorder._flush_current_match()
        payload = {
            "status": "boundary",
            "configuration": self.configuration,
            "game_state": state,
            "batch_id": snapshot.batch.batch_id,
            "original_session_id": (
                self.saved["original_session_id"]
                if self.saved
                else self.console.session_state.session_id
            ),
            "runtime": {
                "match_id": runtime.match_id,
                "seed": runtime.seed,
                "rng_state": runtime.rng.getstate(),
                "started_at": runtime.started_at,
                "events": [asdict(event) for event in runtime.events],
                "handshake_completed": runtime.handshake_completed,
                "player_summaries": runtime.player_summaries,
            },
            "ordered_players": [player.name for player in snapshot.players],
            "players": {player.name: _player_state(player) for player in snapshot.players},
            "player_order": snapshot.player_order,
            "order_source": snapshot.order_source,
            "first_player": snapshot.first_player,
            "cost_baseline": snapshot.cost_baseline,
            "first_player_info": self.console.first_player_info,
            "retry_budget": getattr(self.console, "_retry_budget", {}),
            "phase_index": self.console._current_phase_index,
            "custody": self._journal(runtime.match_id),
            "record": recorder.current_match.to_dict(),
            "record_path": recorder.current_match_path,
            "usage_state": _usage_state(recorder.current_match.usage),
        }
        self._write(payload)
        self.saved = _copy(payload)

    def begin_finalization(self):
        # No restart can mistake a partially executed conclusion/finalization
        # for a safe turn boundary, even when all Players are local mocks.
        payload = copy.deepcopy(self.saved) if self.saved else {"configuration": self.configuration}
        payload["status"] = "finalizing"
        self._write(payload)

    def complete(self, result):
        payload = copy.deepcopy(self.saved) if self.saved else {"configuration": self.configuration}
        payload.update(status="complete", completed_at=time.time(), final_state=result.final_state)
        self._write(payload)


__all__ = ["CheckpointError"]
