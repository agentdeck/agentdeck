"""Immutable, opt-in participant protocol resolved for one offered interaction."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import uuid

from .types import PromptBlock, ProviderRequestError

PROTOCOL = "contract-v1"


class InteractionContractError(ProviderRequestError):
    """A local contract failure, never a reason to retry an external provider."""

    def __init__(self, message):
        super().__init__(
            message,
            diagnostic={
                "kind": "interaction_contract",
                "retryable": False,
                "dispatch": "not_started",
            },
        )


def canonical(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


@dataclass(frozen=True)
class Choice:
    action: str
    label: str = ""

    def __post_init__(self):
        if not isinstance(self.action, str) or not re.fullmatch(r"[A-Za-z0-9_\-]+", self.action):
            raise InteractionContractError("Choice.action must be an ACTION identifier")
        if not isinstance(self.label, str):
            raise InteractionContractError("Choice.label must be text")
        object.__setattr__(self, "action", self.action.upper())

    def as_dict(self):
        return {"action": self.action, "label": self.label}


@dataclass(frozen=True)
class ResponseContract:
    phase: str
    choices: tuple[Choice, ...] = ()
    protocol: str = PROTOCOL
    response_treatment: str = "native_action_only_v1"

    def __post_init__(self):
        object.__setattr__(self, "choices", tuple(self.choices))
        if self.response_treatment not in ("native_action_only_v1", "native_reasoning_v1"):
            raise InteractionContractError("Unsupported response treatment")
        if self.protocol != PROTOCOL or self.phase not in ("handshake", "turn"):
            raise InteractionContractError("Unsupported response contract")
        if any(not isinstance(c, Choice) for c in self.choices):
            raise InteractionContractError("Choices must be Choice declarations")
        if self.phase == "handshake" and self.choices:
            raise InteractionContractError("Acknowledgement cannot request gameplay choices")
        if self.phase == "turn" and not self.choices:
            raise InteractionContractError("A requested decision must offer at least one choice")
        actions = [c.action for c in self.choices]
        if len(actions) != len(set(actions)):
            raise InteractionContractError("Choice identifiers must be unique after normalization")

    @property
    def instruction(self):
        if self.phase == "handshake":
            from ..controllers.action_only import ActionOnlyController

            return ActionOnlyController().get_handshake_format_instructions()
        lines = ["Permitted attempts for this decision:"]
        # JSON quoting keeps authored labels distinct from the generated protocol syntax.
        lines.extend(
            f"- {c.action}: {json.dumps(c.label, ensure_ascii=False)}" for c in self.choices
        )
        if self.response_treatment == "native_reasoning_v1":
            lines.extend(
                [
                    "",
                    "Respond only with exactly these two fields:",
                    "REASONING: <your stated rationale>",
                    "ACTION: <action>",
                ]
            )
        else:
            lines.extend(["", "Respond only with exactly one line:", "ACTION: <action>"])
        return "\n".join(lines)

    @property
    def block(self):
        return f"[Current response contract: {self.phase}]\n{self.instruction}\n[/Current response contract]"

    def as_dict(self):
        return {
            "protocol": self.protocol,
            "phase": self.phase,
            "choices": [c.as_dict() for c in self.choices],
            "response_treatment": self.response_treatment,
            "instruction": self.instruction,
            "block": self.block,
        }

    @classmethod
    def from_dict(cls, value):
        result = cls(
            value["phase"],
            tuple(Choice(**c) for c in value["choices"]),
            value["protocol"],
            value["response_treatment"],
        )
        if result.as_dict() != value:
            raise InteractionContractError(
                "Response contract content does not match its declaration"
            )
        return result

    def validate_handshake(self, response, context=None):
        if self.phase != "handshake":
            raise InteractionContractError("Wrong response contract for acknowledgement")
        from ..controllers.action_only import ActionOnlyController

        return ActionOnlyController().validate_handshake(response, context=context)

    def parse(self, response):
        if self.phase != "turn":
            raise InteractionContractError("Wrong response contract for decision")
        # Reuse the native parsing semantics with a private, per-call vocabulary.
        # No mutable position is installed in the participant's Controller.
        from ..controllers.action_only import ActionOnlyController

        from ..controllers.reasoning import ReasoningController

        parser = (
            ReasoningController()
            if self.response_treatment == "native_reasoning_v1"
            else ActionOnlyController()
        )
        parser._allowed_actions = {c.action for c in self.choices}
        result = parser.parse(response)
        self.check_action(result)
        return result

    def check_action(self, result):
        if result.success and result.action not in {c.action for c in self.choices}:
            raise InteractionContractError(
                "Parser accepted a choice outside the offered interaction"
            )


@dataclass(frozen=True)
class ResolvedInteraction:
    interaction_id: str
    player: str
    match_id: str
    turn_number: int
    contract: ResponseContract
    _view_json: str

    @classmethod
    def create(cls, player, match_id, turn_number, view, contract):
        return cls(uuid.uuid4().hex, player, match_id, turn_number, contract, canonical(view))

    @property
    def view(self):
        return json.loads(self._view_json)

    def as_dict(self):
        content = {
            "player": self.player,
            "phase": self.contract.phase,
            "view": self.view,
            "contract": self.contract.as_dict(),
        }
        return {
            **content,
            "interaction_id": self.interaction_id,
            "match_id": self.match_id,
            "turn_number": self.turn_number,
            "content_sha256": hashlib.sha256(canonical(content).encode()).hexdigest(),
        }

    @classmethod
    def from_dict(cls, value):
        result = cls(
            value["interaction_id"],
            value["player"],
            value["match_id"],
            value["turn_number"],
            ResponseContract.from_dict(value["contract"]),
            canonical(value["view"]),
        )
        if result.as_dict() != value:
            raise InteractionContractError("Resolved interaction identity/content mismatch")
        return result

    def check_context(self, player, phase, match_id, turn_number):
        if (player, phase, match_id, turn_number) != (
            self.player,
            self.contract.phase,
            self.match_id,
            self.turn_number,
        ):
            raise InteractionContractError("Interaction belongs to another request")


def attach_interaction(bundle, interaction):
    """Append the mandatory phase block independently from authored placeholders."""
    bundle.text = bundle.text.rstrip() + "\n\n" + interaction.contract.block
    bundle.blocks.append(
        PromptBlock(
            key="response_contract",
            content=interaction.contract.block,
            metadata={"interaction_id": interaction.interaction_id},
        )
    )
    bundle.metadata.setdefault("blocks_rendered", []).append("response_contract")
    bundle.metadata.setdefault("composition", {})["interaction"] = interaction.as_dict()
    return bundle


def interaction_from_bundle(bundle):
    value = (bundle.metadata.get("composition") or {}).get("interaction")
    return ResolvedInteraction.from_dict(value) if value else None


def check_handshake_bundle(bundle, context):
    interaction = interaction_from_bundle(bundle)
    if (context.metadata or {}).get("interaction_protocol") == PROTOCOL:
        if interaction is None:
            raise InteractionContractError("Standard handshake omitted the resolved contract")
        interaction.check_context(context.player_name, "handshake", context.match_id, 0)
        check_prompt(bundle.text, interaction)
    return interaction


def check_prompt(text, interaction):
    if not text.endswith(interaction.contract.block):
        raise InteractionContractError(
            "Current response contract missing or changed in composed request"
        )


def sdk_current_text(method, arguments):
    """Read only the current user message, never a matching old history block."""
    if method == "openai.responses.create":
        entries = arguments.get("input", [])
    elif method in ("anthropic.messages.create", "ollama.Client.chat"):
        entries = arguments.get("messages", [])
    elif method == "google.genai.models.generate_content":
        entries = arguments.get("contents", [])
    else:
        raise InteractionContractError("SDK boundary is not supported for this contract")
    if not isinstance(entries, list) or not entries or entries[-1].get("role") != "user":
        raise InteractionContractError("Current SDK user message is missing")
    value = entries[-1].get("content", entries[-1].get("parts"))
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(
        isinstance(v, dict) and isinstance(v.get("text"), str) for v in value
    ):
        return "".join(v["text"] for v in value)
    raise InteractionContractError("Current SDK message shape is unsupported")


def phase_protocol(game, player, phase, session=None):
    """Native support is phase-specific; opt-in does not certify custom methods."""
    if getattr(game, "interaction_protocol", None) == PROTOCOL:
        return PROTOCOL  # Explicit standard declaration: missing support is an error.
    if getattr(session, "interaction_protocol", None) != PROTOCOL:
        return None
    # Supplying a vocabulary here would resolve twice. Turn support is inspected
    # using a disposable sentinel declaration, never installed on the controller.
    choices = (Choice("PROBE"),) if phase == "turn" else ()
    return PROTOCOL if player.controller.resolve_response_contract(phase, choices=choices) else None


def resolve_turn_interaction(game, player, view, context, session=None):
    if phase_protocol(game, player, "turn", session) != PROTOCOL:
        return None
    require_native_lifecycle(player, "turn")
    resolver = getattr(game, "get_choices", None)
    choices = (
        tuple(resolver(json.loads(canonical(view)), player.name))
        if callable(resolver)
        else tuple(Choice(action) for action in game.allowed_actions)
    )
    contract = player.controller.resolve_response_contract("turn", choices=choices)
    if contract is None:
        raise InteractionContractError(
            "Controller does not support the declared standard interaction"
        )
    return ResolvedInteraction.create(
        player.name, context.match_id, context.turn_number, view, contract
    )


def require_native_lifecycle(player, phase=None):
    from .base.player import Player
    from ..players.llm_player import LLMPlayer
    from ..players.human import HumanPlayer
    from .prompt_builder import PromptBuilder

    methods = (
        ("build_handshake_bundle", "execute_handshake")
        if phase == "handshake"
        else (
            ("decide",)
            if phase == "turn"
            else ("build_handshake_bundle", "execute_handshake", "decide")
        )
    )
    for name in methods:
        if getattr(getattr(player, name), "__func__", None) is not getattr(Player, name):
            raise InteractionContractError(f"Custom Player.{name} is outside standard coverage")
    if getattr(player.get_response, "__func__", None) not in (
        LLMPlayer.get_response,
        HumanPlayer.get_response,
    ):
        raise InteractionContractError("Custom response acquisition is outside standard coverage")
    if isinstance(player, LLMPlayer):
        from ..players import GPTPlayer, ClaudePlayer, GeminiPlayer, OllamaPlayer

        adapter = next(
            (
                cls
                for cls in (GPTPlayer, ClaudePlayer, GeminiPlayer, OllamaPlayer)
                if isinstance(player, cls)
            ),
            None,
        )
        if (
            adapter is None
            or getattr(player._make_api_call, "__func__", None) is not adapter._make_api_call
        ):
            raise InteractionContractError("Custom SDK dispatch is outside standard coverage")
        if (
            getattr(player._capture_sdk_request, "__func__", None)
            is not LLMPlayer._capture_sdk_request
        ):
            raise InteractionContractError("Custom SDK capture is outside standard coverage")
    if getattr(player.prompt_builder.compose, "__func__", None) is not PromptBuilder.compose:
        raise InteractionContractError("Custom prompt composition is outside standard coverage")


def check_action_result(result, interaction):
    if interaction is None:
        return
    if result.action not in {c.action for c in interaction.contract.choices}:
        raise InteractionContractError("Resolved action was not offered to this participant")
    recorded = ((result.metadata or {}).get("prompt_composition") or {}).get("interaction")
    if recorded != interaction.as_dict():
        raise InteractionContractError("Action result does not preserve its resolved interaction")
