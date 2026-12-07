"""A custom run loop preserves its provenance through Record, replay and Surface."""

import copy
import json
import time
from pathlib import Path

import pytest

from agentdeck import AgentDeck, AgentDeckConfig, Game, GameStatus, MockPlayer
from agentdeck.core.replay import ReplayEngine
from agentdeck.core.types import TurnContext
from agentdeck.spectators.match_surface import InMemorySink, MatchSurfaceProjector


class CustomChoiceGame(Game):
    instructions = "The last participant chooses KEEP to finish the match."
    allowed_actions = ["KEEP"]
    default_handshake_template = "{game_instructions}\n{handshake_controller_format}"

    def setup(self, players, seed):
        return {"done": False}

    def get_view(self, state, player):
        return copy.deepcopy(state)

    def update(self, state, player, action, *, rng):
        raise AssertionError("This Game resolves its decision inside run()")

    def status(self, state):
        return GameStatus(is_over=state["done"])

    def run(self, runtime, players):
        before = copy.deepcopy(runtime.initial_state)
        player = players[-1]
        context = TurnContext(
            match_id=runtime.match_id,
            turn_number=1,
            turn_index=0,
            player=player.name,
            started_at=time.time(),
            duration=0.0,
        )
        action = runtime.get_player_action(
            self.get_view(before, player.name), player, turn_context=context
        )
        after = {"done": True, "actor": player.name, "choice": action.action}
        runtime.record_turn(
            player=player.name,
            action=action,
            state_before=before,
            state_after=after,
            turn_context=context,
        )
        return after, runtime.events, False


class NamedCustomChoiceGame(CustomChoiceGame):
    mechanic = "custom_single_decision"


class Capture:
    def __init__(self):
        self.payloads = []

    def on_gameplay(self, event):
        self.payloads.append(copy.deepcopy(event.data))


@pytest.mark.parametrize(
    ("game_type", "mechanic"),
    [(CustomChoiceGame, "custom"), (NamedCustomChoiceGame, "custom_single_decision")],
)
@pytest.mark.parametrize("concurrency", [1, 2])
def test_custom_mechanic_live_record_replay_and_surface(tmp_path, game_type, mechanic, concurrency):
    capture, surface = Capture(), InMemorySink()
    config = AgentDeckConfig(run_dir=tmp_path, seed=42, concurrency=concurrency)
    with AgentDeck(
        session=config, spectators=[capture, MatchSurfaceProjector(sink=surface)]
    ) as deck:
        result = deck.play(
            game=game_type(),
            players=[MockPlayer("A", actions=["KEEP"]), MockPlayer("B", actions=["KEEP"])],
            matches=1,
        )[0]
        record_path = next(Path(deck.session.record_directory).glob("match_*.json"))

    payloads = capture.payloads
    assert len(payloads) == 1
    assert payloads[0]["mechanic"] == mechanic
    actor = payloads[0]["player"]
    assert actor in {"A", "B"}
    assert result.final_state == {"done": True, "actor": actor, "choice": "KEEP"}
    record_bytes = record_path.read_bytes()
    recorded = json.loads(record_bytes)
    assert [
        event["data"] for event in recorded["events"] if event["type"] == "gameplay"
    ] == payloads
    assert {frame["mechanic"] for frame in surface.document["frames"]} == {mechanic}

    for source in (result, recorded):
        replay, replay_surface = Capture(), InMemorySink()
        ReplayEngine(source).replay(
            spectators=[replay, MatchSurfaceProjector(sink=replay_surface)], speed=0
        )
        assert replay.payloads == payloads
        assert {frame["mechanic"] for frame in replay_surface.document["frames"]} == {mechanic}
    assert record_path.read_bytes() == record_bytes
