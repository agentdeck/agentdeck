"""Factories for producing structured game events."""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, cast

from .types import ActionResult, Event, EventContext, TurnContext


class EventFactory:
    """Build canonical event payloads for recordings and spectators."""

    _INTERACTION_METADATA_KEYS = {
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
        "prompt_composition",
        "call_id",
        "duration",
        "turn_number",
        "turn_context",
        "provider_call",
        "retries",
        "retry_durations",
        "attempt_durations",
    }

    def __init__(self, match_id: str):
        self.match_id = match_id

    @staticmethod
    def _public_state_snapshot(state: Dict[str, Any]) -> Dict[str, Any]:
        """Deep-copy game state while omitting engine-internal keys."""
        return {
            key: copy.deepcopy(value)
            for key, value in state.items()
            if not (isinstance(key, str) and key.startswith("_"))
        }

    def turn(
        self,
        *,
        mechanic: str = "turn_based",
        player: str,
        action: ActionResult,
        state_before: Dict[str, Any],
        state_after: Dict[str, Any],
        turn_context: TurnContext,
        prompt_blocks: Optional[List[Any]] = None,
    ) -> Event:
        """Create the standardized turn event payload."""
        if not isinstance(mechanic, str) or not mechanic.strip():
            raise ValueError("mechanic must be a non-empty string")
        metadata = copy.deepcopy(action.metadata) if action.metadata else {}
        action_metadata = {
            key: copy.deepcopy(value)
            for key, value in metadata.items()
            if key not in self._INTERACTION_METADATA_KEYS
        }
        serialized_prompt_blocks: List[Any]
        if prompt_blocks is not None:
            serialized_prompt_blocks = copy.deepcopy(
                [block.to_dict() if hasattr(block, "to_dict") else block for block in prompt_blocks]
            )
        else:
            serialized_prompt_blocks = copy.deepcopy(metadata.get("prompt_blocks", []))
        interaction = {
            "prompt_text": metadata.get("prompt_text", metadata.get("raw_prompt")),
            "prompt_blocks": serialized_prompt_blocks,
            "response_text": metadata.get(
                "response_text", metadata.get("raw_response", action.raw_response)
            ),
            "usage_info": copy.deepcopy(metadata.get("usage_info")),
            "renderer_output": copy.deepcopy(metadata.get("renderer_output")),
            "controller_format": metadata.get("controller_format"),
            "controller_metadata": copy.deepcopy(metadata.get("controller_metadata")),
            "template_id": metadata.get("template_id"),
            "prompt_composition": copy.deepcopy(metadata.get("prompt_composition")),
            "provider_call": copy.deepcopy(metadata.get("provider_call")),
            "retries": metadata.get("retries"),
            "retry_durations": copy.deepcopy(metadata.get("retry_durations")),
            "attempt_durations": copy.deepcopy(metadata.get("attempt_durations")),
        }
        turn_payload = {
            "match_id": self.match_id,
            "mechanic": mechanic,
            "phase_index": turn_context.phase_index,
            "player": player,
            "action": {
                "value": action.action,
                "reasoning": action.reasoning,
                "metadata": action_metadata,
            },
            "interaction": interaction,
            "state_before": self._public_state_snapshot(state_before),
            "state_after": self._public_state_snapshot(state_after),
            "turn_context": turn_context.to_dict(),
        }
        context: EventContext = cast(
            EventContext,
            {
                "match_id": self.match_id,
                "phase_index": turn_context.phase_index,
            },
        )
        return Event(type="gameplay", data=turn_payload, context=context)

    def decision(
        self,
        *,
        player: str,
        action: ActionResult,
        state: Dict[str, Any],
        turn_context: TurnContext,
        decision_id: str,
    ) -> Event:
        """Build a collected decision with the canonical interaction representation."""
        event = self.turn(
            player=player,
            action=action,
            state_before=state,
            state_after=state,
            turn_context=turn_context,
        )
        event.data.update(
            mechanic="simultaneous",
            step_kind="decision",
            decision_id=decision_id,
            decision_status="skipped" if (action.metadata or {}).get("_skip_turn") else "accepted",
        )
        return event

    def phase_resolution(
        self,
        *,
        phase_index: int,
        participants: List[str],
        decision_ids: List[str],
        skipped_players: List[str],
        state_before: Dict[str, Any],
        state_after: Dict[str, Any],
        rng_label: str,
    ) -> Event:
        """Build one joint transition without duplicating decision interactions."""
        return Event(
            type="phase_resolved",
            data={
                "mechanic": "simultaneous",
                "phase_index": phase_index,
                "participants": list(participants),
                "decision_ids": list(decision_ids),
                "skipped_players": list(skipped_players),
                "state_before": self._public_state_snapshot(state_before),
                "state_after": self._public_state_snapshot(state_after),
                "rng_label": rng_label,
            },
            context=cast(EventContext, {"match_id": self.match_id, "phase_index": phase_index}),
        )

    def custom(
        self,
        event_type: str,
        payload: Dict[str, Any],
        *,
        turn_context: Optional[TurnContext] = None,
    ) -> Event:
        """Attach shared metadata to arbitrary game events."""
        data = copy.deepcopy(payload)
        data.setdefault("match_id", self.match_id)
        if turn_context is not None:
            data.setdefault("turn_context", turn_context.to_dict())
        context_dict: Dict[str, Any] = {"match_id": self.match_id}
        if turn_context is not None:
            context_dict["phase_index"] = turn_context.phase_index
        context = cast(EventContext, context_dict)
        return Event(type=event_type, data=data, context=context)
