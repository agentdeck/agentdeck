"""Invalid renderer metadata fails before a turn call and remains recordable."""

import json

import pytest

from agentdeck import (
    AgentDeck,
    AgentDeckConfig,
    ConclusionPolicy,
    GameStatus,
    MockPlayer,
    RenderResult,
    TurnBasedGame,
)
from agentdeck.renderers import TextRenderer
from agentdeck.core.types import ParseFailurePolicy


class OneTurnGame(TurnBasedGame):
    instructions = "Choose WAIT."
    allowed_actions = ["WAIT"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def setup(self, players, seed):
        return {"done": False}

    def get_view(self, state, player):
        return dict(state)

    def update(self, state, player, action, *, rng):
        return {**state, "done": True}

    def status(self, state):
        return GameStatus(is_over=state["done"])

    def on_action_parse_failure(self, player_name, error, turn_context):
        return ParseFailurePolicy.ABORT_MATCH


class CountingMock(MockPlayer):
    def get_response(self, prompt):
        self.response_phases.append(self._active_phase)
        return super().get_response(prompt)


class InvalidMetadataRenderer(TextRenderer):
    def render(self, game_view, player, *, turn_context=None):
        return RenderResult(text="Choose WAIT", metadata={"tags": {"not-json"}})


def test_invalid_metadata_prevents_turn_response_and_preserves_failure_record(tmp_path):
    player = CountingMock("A", actions=["WAIT"], renderer=InvalidMetadataRenderer())
    player.response_phases = []
    config = AgentDeckConfig(
        run_dir=tmp_path,
        seed=31,
        concurrency=1,
        monitors=[],
        max_turns=2,
        conclusion=ConclusionPolicy(enabled=False),
    )
    with pytest.raises(TypeError, match="not JSON serializable"):
        with AgentDeck(game=OneTurnGame(), session=config) as deck:
            deck.play([player])

    assert player.response_phases == ["handshake"]
    records = list(tmp_path.rglob("match_*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text())
    assert record["metadata"]["match"]["outcome"] == "execution_error"
    assert record["final_state"]["done"] is False
    assert not any(event["type"] == "gameplay" for event in record["events"])
    assert any(event["type"] == "player_handshake_complete" for event in record["events"])
