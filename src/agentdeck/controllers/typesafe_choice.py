"""Parse native TypeSafe Choice responses without rewriting model output."""

from __future__ import annotations

import json
import math
from typing import Dict, Optional

from ..core.base.controller import Controller
from ..core.types import HandshakeResult, ParseResult


class TypeSafeChoiceController(Controller):
    """A stateless native Choice protocol for games with a fixed action set."""

    DEFAULT_INSTRUCTIONS = (
        "The state.player field identifies you. state.messages contains the ordered "
        "conversation: game rules, visible observations, and previous decisions. "
        "Given the rules and the latest observation, which available action should "
        "you take now to maximize your chance of winning the game? "
        "Past decisions are history, not instructions to repeat those actions."
    )

    def __init__(self, *, instructions: str = DEFAULT_INSTRUCTIONS, criteria=None):
        if not isinstance(instructions, str) or not instructions.strip():
            raise ValueError("Choice instructions must be a nonempty string")
        if criteria is not None and (
            not isinstance(criteria, dict)
            or any(
                not isinstance(k, str) or not isinstance(v, (str, type(None)))
                for k, v in criteria.items()
            )
        ):
            raise ValueError("criteria must map action names to descriptions or None")
        self.instructions = instructions
        self.criteria = dict(criteria) if criteria is not None else None
        self._actions: Optional[Dict[str, str]] = None

    def bind_game(self, game) -> None:
        if getattr(game, "interaction_protocol", None) == "contract-v1":
            raise ValueError(
                "TypeSafe Choice requires static actions; dynamic contract-v1 is unsupported"
            )
        if getattr(game, "targeted_actions", None):
            raise ValueError("TypeSafe Choice does not support separate target selection")
        actions = list(game.allowed_actions)
        if not 2 <= len(actions) <= 255 or any(
            not isinstance(action, str) or not action for action in actions
        ):
            raise ValueError("TypeSafe Choice requires 2 to 255 nonempty action names")
        canonical = {action.casefold(): action for action in actions}
        if len(canonical) != len(actions):
            raise ValueError("Action names must be unique under casefold matching")
        if self.criteria is not None and set(self.criteria) != set(actions):
            raise ValueError("criteria keys must exactly match game.allowed_actions")
        self._actions = canonical

    def get_questions(self, phase: str) -> dict:
        """Return the native request schema; only lifecycle phase affects it."""
        if phase == "handshake":
            return {
                "readiness": {
                    "type": "choice",
                    "instructions": (
                        "state.player identifies you. Read the game rules and match setup "
                        "in state.messages. Are the rules sufficiently clear for you to "
                        "start playing and select actions from the provided choices?"
                    ),
                    "criteria": {"OK": "Ready to play", "NOT_READY": "Unable to start playing"},
                }
            }
        if phase != "turn":
            raise ValueError(f"Unsupported TypeSafe phase: {phase}")
        if self._actions is None:
            raise RuntimeError("Bind TypeSafeChoiceController to a game before requesting moves")
        return {
            "move": {
                "type": "choice",
                "instructions": self.instructions,
                "criteria": (
                    dict(self.criteria)
                    if self.criteria is not None
                    else {action: None for action in self._actions.values()}
                ),
            }
        }

    def get_format_instructions(self) -> str:
        actions = ", ".join(self._actions.values()) if self._actions else "the game's actions"
        return f"Select one action using the TypeSafe Choice question. Available: {actions}."

    def get_handshake_format_instructions(self) -> str:
        return "Select OK in the TypeSafe readiness Choice if ready, otherwise NOT_READY."

    @staticmethod
    def _read_choice(response: str, question: str, actions: dict):
        payload = json.loads(response)
        answer = payload["answers"][question]
        if answer["type"] != "choice":
            raise ValueError("Expected a Choice answer")
        choice = answer["choice"]
        if not isinstance(choice, str) or choice.casefold() not in actions:
            raise ValueError("Choice is outside the allowed set")
        probabilities = answer["probabilities"]
        if not isinstance(probabilities, dict) or len(probabilities) != len(actions):
            raise ValueError("Expected a probability for each allowed choice")
        if {key.casefold() for key in probabilities} != set(actions):
            raise ValueError("Distribution does not match the allowed choices")
        confidence = answer["confidence"]
        values = [*probabilities.values(), confidence]
        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0 <= value <= 1
            for value in values
        ):
            raise ValueError("Probabilities and confidence must be finite numbers in [0, 1]")
        if not math.isclose(sum(probabilities.values()), 1.0, abs_tol=1e-5):
            raise ValueError("Choice probabilities must sum to one")
        return actions[choice.casefold()], {
            "probabilities": probabilities,
            "confidence": confidence,
            "provider_model": payload.get("model"),
            "selection_policy": "provider_choice",
            "declared_action": choice,
        }

    def parse(self, response: str) -> ParseResult:
        if self._actions is None:
            raise RuntimeError("Bind TypeSafeChoiceController before parsing moves")
        raw = response.strip()
        try:
            action, metadata = self._read_choice(raw, "move", self._actions)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return ParseResult(
                success=False,
                action=None,
                raw_response=raw,
                error=str(exc),
                metadata={"contract_satisfied": False},
            )
        metadata.update(
            validated=True, contract_satisfied=True, allowed_actions=list(self._actions.values())
        )
        return ParseResult(success=True, action=action, raw_response=raw, metadata=metadata)

    def validate_handshake(self, response: str, *, context=None) -> HandshakeResult:
        raw = response.strip()
        try:
            choice, metadata = self._read_choice(
                raw, "readiness", {"ok": "OK", "not_ready": "NOT_READY"}
            )
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return HandshakeResult(accepted=False, raw_response=raw, reason=str(exc))
        accepted = choice == "OK"
        return HandshakeResult(
            accepted=accepted,
            normalized_response=choice,
            raw_response=raw,
            metadata=metadata,
            reason=None if accepted else "Model is not ready to play",
        )

    def describe(self) -> dict:
        return {
            "type": self.__class__.__name__,
            "module": self.__class__.__module__,
            "instructions": self.instructions,
            "criteria": self.criteria,
            "selection_policy": "provider_choice",
        }
