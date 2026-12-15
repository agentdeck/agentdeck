#!/usr/bin/env python3
"""Migration utility for AgentDeck match records to Recorder v2.0.

Safe mode (default): use --output-dir to write derived records to a new
location. The originals are never touched.

Dangerous mode: --write rewrites records in place. Refused for paths under
viewer/matches/ unless --force is also supplied.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROOT = REPO_ROOT / "research/2026-04-27-agentic-edge-strategy-stack"

PROTECTED_DIRS = frozenset([REPO_ROOT / "viewer" / "matches"])

INTERACTION_METADATA_KEYS = {
    "raw_prompt",
    "prompt_text",
    "prompt_blocks",
    "raw_response",
    "response_text",
    "usage_info",
    "renderer_output",
    "controller_format",
    "controller_metadata",
    "prompt_length",
    "template_id",
    "call_id",
    "duration",
    "turn_number",
    "turn_context",
    "provider_call",
    "retries",
    "retry_durations",
    "attempt_durations",
}


def _copy(value: Any) -> Any:
    return copy.deepcopy(value)


def _clean_context(context: Any) -> Dict[str, Any]:
    if not isinstance(context, dict):
        return {}
    cleaned = dict(context)
    if "phase_index" not in cleaned and "turn_index" in cleaned:
        cleaned["phase_index"] = cleaned["turn_index"]
    cleaned.pop("turn_index", None)
    return cleaned


def _clean_turn_context(turn_context: Any, *, phase_index: int | None) -> Dict[str, Any]:
    if not isinstance(turn_context, dict):
        turn_context = {}
    cleaned = dict(turn_context)
    if "phase_index" not in cleaned:
        if phase_index is not None:
            cleaned["phase_index"] = phase_index
        elif "turn_index" in cleaned:
            cleaned["phase_index"] = cleaned["turn_index"]
    cleaned.pop("turn_index", None)
    return cleaned


def _metadata_without_interaction(metadata: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: _copy(value) for key, value in metadata.items() if key not in INTERACTION_METADATA_KEYS
    }


def _extract_action(data: Dict[str, Any], metadata: Dict[str, Any]) -> Dict[str, Any]:
    raw_action = data.get("action")
    action_metadata: Dict[str, Any] = {}

    if isinstance(raw_action, dict):
        value = raw_action.get("value", raw_action.get("action"))
        reasoning = raw_action.get("reasoning", data.get("reasoning"))
        raw_action_metadata = raw_action.get("metadata")
        if isinstance(raw_action_metadata, dict):
            action_metadata.update(_metadata_without_interaction(raw_action_metadata))
    else:
        value = raw_action
        reasoning = data.get("reasoning")

    action_metadata.update(_metadata_without_interaction(metadata))
    return {
        "value": value,
        "reasoning": reasoning,
        "metadata": action_metadata,
    }


def _extract_interaction(data: Dict[str, Any], metadata: Dict[str, Any]) -> Dict[str, Any]:
    prompt = data.get("prompt") if isinstance(data.get("prompt"), dict) else {}

    def present(*candidates):
        for mapping, key in candidates:
            if key in mapping:
                return _copy(mapping[key])
        return None

    interaction = {
        "prompt_text": present(
            (prompt, "prompt_text"), (metadata, "prompt_text"), (metadata, "raw_prompt")
        ),
        "prompt_blocks": _copy(
            prompt.get("prompt_blocks")
            if prompt.get("prompt_blocks") is not None
            else metadata.get("prompt_blocks", [])
        ),
        "response_text": present(
            (prompt, "response_text"),
            (metadata, "response_text"),
            (metadata, "raw_response"),
            (data, "response_text"),
            (data, "raw_response"),
        ),
        "usage_info": present((prompt, "usage_info"), (metadata, "usage_info")),
        "renderer_output": present((prompt, "renderer_output"), (metadata, "renderer_output")),
        "controller_format": present(
            (prompt, "controller_format"), (metadata, "controller_format")
        ),
        "controller_metadata": present(
            (prompt, "controller_metadata"), (metadata, "controller_metadata")
        ),
    }
    for key in (
        "call_id",
        "duration",
        "provider_call",
        "retries",
        "retry_durations",
        "attempt_durations",
    ):
        if prompt.get(key) is not None:
            interaction[key] = _copy(prompt[key])
        elif metadata.get(key) is not None:
            interaction[key] = _copy(metadata[key])
    return interaction


def _migrate_gameplay_event(event: Dict[str, Any]) -> Dict[str, Any]:
    migrated = _copy(event)
    data = migrated.get("data") or {}
    if not isinstance(data, dict):
        return migrated

    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    phase_index = data.get("phase_index", data.get("turn_index"))
    if phase_index is None:
        context = event.get("context") if isinstance(event.get("context"), dict) else {}
        phase_index = context.get("phase_index", context.get("turn_index"))

    migrated_data = {
        "match_id": data.get("match_id") or event.get("match_id"),
        "mechanic": data.get("mechanic", "turn_based"),
        "phase_index": phase_index,
        "player": data.get("player"),
        "action": _extract_action(data, metadata),
        "interaction": _extract_interaction(data, metadata),
        "state_before": _copy(data.get("state_before", {})),
        "state_after": _copy(data.get("state_after", {})),
        "turn_context": _clean_turn_context(data.get("turn_context"), phase_index=phase_index),
    }
    migrated["data"] = migrated_data
    migrated["context"] = _clean_context(migrated.get("context"))
    return migrated


def _migrate_lifecycle_event(event: Dict[str, Any]) -> Dict[str, Any]:
    migrated = _copy(event)
    data = migrated.get("data")
    if not isinstance(data, dict):
        return migrated

    prompt = data.get("prompt") if isinstance(data.get("prompt"), dict) else {}
    for key in (
        "prompt_text",
        "prompt_blocks",
        "response_text",
        "usage_info",
        "renderer_output",
        "controller_format",
        "controller_metadata",
    ):
        if key not in data and key in prompt:
            data[key] = _copy(prompt[key])
    for key in ("call_id", "duration"):
        if key not in data and key in prompt:
            data[key] = _copy(prompt[key])
    data.pop("prompt", None)
    if "turn_index" in data:
        data.setdefault("phase_index", data.pop("turn_index"))
    migrated["context"] = _clean_context(migrated.get("context"))
    return migrated


def _build_provenance(
    payload: Dict[str, Any],
    *,
    source_path: Optional[Path] = None,
) -> Dict[str, Any]:
    return {
        "source_schema_version": str(payload.get("schema_version", "unknown")),
        "source_match_id": payload.get("match_id"),
        "source_artifact": str(source_path.resolve()) if source_path else None,
        "migration_script": "scripts/migrate_agentic_edge_records_v2.py",
        "migration_target_schema": "2.0",
        "migrated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def migrate_match_payload(
    payload: Dict[str, Any],
    *,
    source_path: Optional[Path] = None,
) -> Dict[str, Any]:
    version = payload.get("schema_version")
    if version == "2.0":
        assert_canonical_v2(payload, source_path or Path("<memory>"))
        return _copy(payload)
    if not isinstance(version, str) or not version.startswith("1."):
        raise ValueError(f"Unsupported source schema version: {version!r}")
    migrated = _copy(payload)
    migrated["schema_version"] = "2.0"
    migrated["schema_type"] = "match"
    migrated["migration_provenance"] = _build_provenance(payload, source_path=source_path)

    events = []
    for event in migrated.get("events") or []:
        if not isinstance(event, dict):
            events.append(event)
            continue
        if event.get("type") == "gameplay":
            events.append(_migrate_gameplay_event(event))
        else:
            events.append(_migrate_lifecycle_event(event))
    migrated["events"] = events
    return migrated


def _event_semantics(event: Dict[str, Any]) -> Tuple[Any, ...]:
    data = event.get("data") or {}
    if event.get("type") == "gameplay":
        action = data.get("action")
        if isinstance(action, dict):
            action_value = action.get("value", action.get("action"))
            reasoning = action.get("reasoning", data.get("reasoning"))
        else:
            action_value = action
            reasoning = data.get("reasoning")
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        interaction = _extract_interaction(data, metadata)
        return (
            event.get("type"),
            data.get("player"),
            action_value,
            reasoning,
            data.get("state_before"),
            data.get("state_after"),
            interaction["prompt_text"],
            interaction["response_text"],
            interaction["usage_info"],
        )
    prompt = data.get("prompt") if isinstance(data.get("prompt"), dict) else {}
    return (
        event.get("type"),
        data.get("player"),
        data.get("prompt_text", prompt.get("prompt_text")),
        data.get("response_text", prompt.get("response_text")),
        data.get("usage_info", prompt.get("usage_info")),
    )


def _migrated_event_semantics(event: Dict[str, Any]) -> Tuple[Any, ...]:
    data = event.get("data") or {}
    if event.get("type") == "gameplay":
        action = data.get("action") or {}
        interaction = data.get("interaction") or {}
        return (
            event.get("type"),
            data.get("player"),
            action.get("value"),
            action.get("reasoning"),
            data.get("state_before"),
            data.get("state_after"),
            interaction.get("prompt_text"),
            interaction.get("response_text"),
            interaction.get("usage_info"),
        )
    return (
        event.get("type"),
        data.get("player"),
        data.get("prompt_text"),
        data.get("response_text"),
        data.get("usage_info"),
    )


def assert_lossless(original: Dict[str, Any], migrated: Dict[str, Any], path: Path) -> None:
    original_events = original.get("events") or []
    migrated_events = migrated.get("events") or []
    if len(original_events) != len(migrated_events):
        raise AssertionError(f"{path}: event count changed")
    for index, (before, after) in enumerate(zip(original_events, migrated_events)):
        if _event_semantics(before) != _migrated_event_semantics(after):
            raise AssertionError(f"{path}: semantic mismatch at event {index}")
        data = after.get("data") if isinstance(after, dict) else None
        context = after.get("context") if isinstance(after, dict) else None
        if isinstance(data, dict) and ("prompt" in data or "turn_index" in data):
            raise AssertionError(f"{path}: retired field remains in event {index}")
        if isinstance(context, dict) and "turn_index" in context:
            raise AssertionError(f"{path}: retired context field remains in event {index}")


def assert_canonical_v2(payload: Dict[str, Any], path: Path) -> None:
    if not isinstance(payload, dict) or payload.get("schema_version") != "2.0":
        raise AssertionError(f"{path}: expected schema_version 2.0")
    if not isinstance(payload.get("events"), list):
        raise AssertionError(f"{path}: expected events list")
    for index, event in enumerate(payload["events"]):
        if not isinstance(event, dict):
            raise AssertionError(f"{path}: event {index} is not an object")
        data = event.get("data")
        context = event.get("context")
        if isinstance(context, dict) and "turn_index" in context:
            raise AssertionError(f"{path}: retired context field remains in event {index}")
        if not isinstance(data, dict):
            raise AssertionError(f"{path}: event {index} data is not an object")
        if "prompt" in data or "turn_index" in data:
            raise AssertionError(f"{path}: retired field remains in event {index}")
        if event.get("type") == "gameplay":
            required = {
                "mechanic",
                "phase_index",
                "player",
                "action",
                "interaction",
                "state_before",
                "state_after",
                "turn_context",
            }
            missing = required - set(data)
            if missing:
                raise AssertionError(f"{path}: gameplay event {index} missing {sorted(missing)}")
            action = data.get("action")
            if not isinstance(action, dict) or not isinstance(action.get("value"), str):
                raise AssertionError(f"{path}: gameplay event {index} has noncanonical action")
            phase = data["phase_index"]
            if isinstance(phase, bool) or not isinstance(phase, int) or phase < 0:
                raise AssertionError(f"{path}: gameplay event {index} has invalid phase_index")
            for key in ("interaction", "state_before", "state_after", "turn_context"):
                if not isinstance(data[key], dict):
                    raise AssertionError(f"{path}: gameplay event {index} {key} must be an object")
            action_metadata = action.get("metadata")
            if isinstance(action_metadata, dict):
                duplicated = INTERACTION_METADATA_KEYS & set(action_metadata)
                if duplicated:
                    raise AssertionError(
                        f"{path}: gameplay event {index} action metadata duplicates {sorted(duplicated)}"
                    )


def iter_match_records(root: Path) -> Iterable[Path]:
    return sorted(root.rglob("match_*.json"))


def _is_protected(path: Path) -> bool:
    resolved = path.resolve()
    for protected in PROTECTED_DIRS:
        try:
            resolved.relative_to(protected.resolve())
            return True
        except ValueError:
            pass
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "records",
        nargs="*",
        type=Path,
        help="explicit record paths to migrate (alternative to --root)",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help=f"scan for match_*.json under this directory (default: {DEFAULT_ROOT})",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        dest="output_dir",
        help="write derived records here; originals are never modified (safe mode)",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="rewrite records in place (dangerous; refused for viewer/matches/ without --force)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="allow --write on protected paths such as viewer/matches/",
    )
    args = parser.parse_args()

    if args.output_dir and args.write:
        parser.error("--output-dir and --write are mutually exclusive")

    if args.records:
        paths = [Path(p) for p in args.records]
    elif args.root:
        paths = list(iter_match_records(args.root))
    else:
        paths = list(iter_match_records(DEFAULT_ROOT))

    if args.write and not args.force:
        protected = [p for p in paths if _is_protected(p)]
        if protected:
            names = ", ".join(str(p) for p in protected)
            print(
                f"ERROR: --write refused for protected path(s): {names}\n"
                "These are historical study artifacts. Use --output-dir to write derived "
                "records to a separate location, or pass --force to override."
            )
            return 1

    if args.output_dir:
        seen: set[str] = set()
        dupes: list[str] = []
        for p in paths:
            if p.name in seen:
                dupes.append(p.name)
            else:
                seen.add(p.name)
        if dupes:
            print(
                f"ERROR: output filename collision(s) in --output-dir: {', '.join(sorted(set(dupes)))}\n"
                "Two or more source records share the same filename. "
                "Resolve by passing explicit unique paths or organising inputs into separate directories."
            )
            return 1
        sources = {p.resolve() for p in paths}
        for path in paths:
            target = args.output_dir / path.name
            aliases_source = target.resolve() in sources or (
                target.exists()
                and any(source.exists() and target.samefile(source) for source in paths)
            )
            if aliases_source or _is_protected(target):
                print(
                    f"ERROR: --output-dir would overwrite a source or protected artifact: {target}. Choose a separate output directory."
                )
                return 1
        args.output_dir.mkdir(parents=True, exist_ok=True)

    migrated_count = 0
    already_current = 0
    failures = 0

    for path in paths:
        original = json.loads(path.read_text(encoding="utf-8"))
        try:
            if original.get("schema_version") == "2.0":
                assert_canonical_v2(original, path)
                already_current += 1
                continue
            migrated = migrate_match_payload(original, source_path=path)
            assert_lossless(original, migrated, path)
            assert_canonical_v2(migrated, path)
        except (AssertionError, ValueError) as exc:
            failures += 1
            print(f"ERROR: {path}: {exc}")
            continue
        migrated_count += 1
        serialized = json.dumps(migrated, indent=2, sort_keys=False, ensure_ascii=False) + "\n"
        if args.output_dir:
            out_path = args.output_dir / path.name
            _atomic_write(out_path, serialized)
            print(f"  derived: {path} -> {out_path}")
        elif args.write:
            _atomic_write(path, serialized)

    if args.output_dir:
        action = f"derived to {args.output_dir}"
    elif args.write:
        action = "migrated in place"
    else:
        action = "validated (dry run)"
    print(f"{action}: {migrated_count} records migrated; {already_current} already v2.0")
    return 1 if failures else 0


def _atomic_write(path: Path, text: str) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
